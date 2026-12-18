import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from uuid import uuid4

from copilot import JsonRpcError
from dotenv import dotenv_values

from jobhunter.agent import run_agent
from jobhunter.config import Config

# ██╗   ██╗████████╗██╗██╗     ███████╗
# ██║   ██║╚══██╔══╝██║██║     ██╔════╝
# ██║   ██║   ██║   ██║██║     ███████╗
# ██║   ██║   ██║   ██║██║     ╚════██║
# ╚██████╔╝   ██║   ██║███████╗███████║
#  ╚═════╝    ╚═╝   ╚═╝╚══════╝╚══════╝


def tavily_api_key() -> str:
    """Return the Tavily API key from a protected .env file."""

    try:
        with Path(".env").open(encoding="utf-8") as file:
            if os.name == "posix" and os.fstat(file.fileno()).st_mode & 0o077:
                raise ValueError(
                    "Permissions de .env trop ouvertes. Executer : chmod 600 .env"
                )
            values = dotenv_values(stream=file, interpolate=False)
    except FileNotFoundError:
        values = {}

    key = (values.get("TAVILY_API_KEY") or "").strip()
    if not key:
        raise ValueError("Cle TAVILY_API_KEY manquante dans le fichier .env.")
    return key


def create_logger() -> logging.Logger:
    """Create a CLI logger that separates normal output from errors."""

    logger = logging.Logger("jobhunter.cli", level=logging.INFO)
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.addFilter(lambda record: record.levelno < logging.ERROR)
    logger.addHandler(stdout_handler)
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.ERROR)
    logger.addHandler(stderr_handler)
    return logger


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
            result = asyncio.run(run_agent(config, api_key, journal))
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
