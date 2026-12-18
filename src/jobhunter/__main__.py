import argparse
import asyncio
import json
import logging
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from uuid import uuid4

import psycopg
from copilot import JsonRpcError

from jobhunter.agent import FeedbackContext, run_agent
from jobhunter.cli_logging import create_logger
from jobhunter.config import Config, protected_dotenv
from jobhunter.storage import recent_feedback

# ██╗   ██╗████████╗██╗██╗     ███████╗
# ██║   ██║╚══██╔══╝██║██║     ██╔════╝
# ██║   ██║   ██║   ██║██║     ███████╗
# ██║   ██║   ██║   ██║██║     ╚════██║
# ╚██████╔╝   ██║   ██║███████╗███████║
#  ╚═════╝    ╚═╝   ╚═╝╚══════╝╚══════╝


def tavily_api_key() -> str:
    """Return the Tavily API key from a protected .env file."""

    values = protected_dotenv()
    key = (values.get("TAVILY_API_KEY") or "").strip()
    if not key:
        raise ValueError("Cle TAVILY_API_KEY manquante dans le fichier .env.")
    return key


def load_feedback() -> list[FeedbackContext]:
    """Read feedback without modifying the configured database."""
    dsn = (protected_dotenv().get("JOBHUNTER_DATABASE_URL") or "").strip()
    if not dsn:
        raise ValueError("JOBHUNTER_DATABASE_URL manquante dans le fichier .env.")
    try:
        with psycopg.connect(dsn, connect_timeout=5) as conn:
            conn.read_only = True
            return recent_feedback(conn)
    except psycopg.Error as exc:
        raise RuntimeError(
            "Lecture des retours PostgreSQL impossible : verifier la connexion, "
            "les droits et l'initialisation du schema."
        ) from exc


def create_parser() -> argparse.ArgumentParser:
    """Create the command-line argument parser."""

    parser = argparse.ArgumentParser(description="Prototype agent Copilot + Tavily.")
    parser.add_argument("--config", type=Path, default=Path("config.local.json"))
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Valider sans connexion ni recherche.",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument(
        "--confirm-free-accounts",
        action="store_true",
        help="Confirmer Tavily gratuit sans PayGo et depenses Copilot bloquees a 0.",
    )
    return parser


def write_journal(
    run_dir: Path, logger: logging.Logger, event: str, data: dict[str, object]
) -> None:
    """Append an agent event to the run log and log it to the console."""
    entry = {"timestamp": datetime.now(UTC).isoformat(), "event": event, **data}
    line = json.dumps(entry, ensure_ascii=True)
    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as log:
        log.write(line + "\n")
    logger.info("%s", line)


# ███╗   ███╗ █████╗ ██╗███╗   ██╗
# ████╗ ████║██╔══██╗██║████╗  ██║
# ██╔████╔██║███████║██║██╔██╗ ██║
# ██║╚██╔╝██║██╔══██║██║██║╚██╗██║
# ██║ ╚═╝ ██║██║  ██║██║██║ ╚████║
# ╚═╝     ╚═╝╚═╝  ╚═╝╚═╝╚═╝  ╚═══╝


def main() -> int:
    """Run the command-line application and return its exit status."""

    logger = create_logger()
    parser = create_parser()
    args = parser.parse_args()

    try:
        config = Config.load(args.config)
        if args.check_config:
            logger.info("Configuration valide. Aucun appel reseau effectue.")
            return 0

        if not args.confirm_free_accounts:
            parser.error(
                "Verifier les comptes gratuits et le blocage des depenses "
                "Copilot, puis ajouter --confirm-free-accounts (voir README)."
            )
        api_key = tavily_api_key()
        run_dir = args.output_dir / (
            datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
        )
        run_dir.mkdir(parents=True, mode=0o700)
        journal = partial(write_journal, run_dir, logger)

        logger.info("Journal local : %s", run_dir)

        try:
            feedback = load_feedback()
            journal("feedback.loaded", {"count": len(feedback), "limit": 20})
            result = asyncio.run(run_agent(config, api_key, journal, feedback))
        except (OSError, ValueError, RuntimeError, TimeoutError, JsonRpcError) as exc:
            journal("agent.failed", {"error_type": type(exc).__name__})
            raise
        (run_dir / "report.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=True) + "\n", encoding="utf-8"
        )
        logger.info("Rapport valide : %s", run_dir / "report.json")
        return 0
    except (OSError, ValueError, RuntimeError, TimeoutError, JsonRpcError) as exc:
        logger.error("Echec : %s", exc)
        return 1


# ██╗      ██████╗  ██████╗ █████╗ ██╗
# ██║     ██╔═══██╗██╔════╝██╔══██╗██║
# ██║     ██║   ██║██║     ███████║██║
# ██║     ██║   ██║██║     ██╔══██║██║
# ███████╗╚██████╔╝╚██████╗██║  ██║███████╗
# ╚══════╝ ╚═════╝  ╚═════╝╚═╝  ╚═╝╚══════╝

if __name__ == "__main__":
    raise SystemExit(main())
