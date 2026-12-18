import argparse
import asyncio
import json
import logging
from datetime import date
from pathlib import Path

import psycopg
from copilot import JsonRpcError

from jobhunter.cli_logging import create_logger
from jobhunter.config import Config, protected_dotenv
from jobhunter.criteria_feedback import propose_criterion, proposed_config, save_config
from jobhunter.storage import (
    add_application,
    add_company,
    add_feedback,
    get_feedback,
    import_report,
    initialize,
)

# ██╗   ██╗████████╗██╗██╗     ███████╗
# ██║   ██║╚══██╔══╝██║██║     ██╔════╝
# ██║   ██║   ██║   ██║██║     ███████╗
# ██║   ██║   ██║   ██║██║     ╚════██║
# ╚██████╔╝   ██║   ██║███████╗███████║
#  ╚═════╝    ╚═╝   ╚═╝╚══════╝╚══════╝


def create_parser() -> argparse.ArgumentParser:
    """Create the argument parser for storage commands."""

    parser = argparse.ArgumentParser(description="Stockage PostgreSQL explicite.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Initialiser le schema dans la base dediee.")
    import_cmd = commands.add_parser(
        "import", help="Importer les recommandations d'un rapport."
    )
    import_cmd.add_argument("report", type=Path)
    commands.add_parser("list", help="Afficher les pistes recommandees.")
    feedback = commands.add_parser(
        "feedback", help="Enregistrer une decision manuelle."
    )
    feedback.add_argument("lead_id", type=int)
    feedback.add_argument("decision", choices=["interested", "not_interested"])
    feedback.add_argument("--reason")
    feedback.add_argument("--config", type=Path, default=Path("config.local.json"))
    commands.add_parser("feedback-history", help="Afficher l'historique des decisions.")
    review = commands.add_parser(
        "review-feedback", help="Relancer la proposition pour un feedback enregistre."
    )
    review.add_argument("feedback_id", type=int)
    review.add_argument("--config", type=Path, default=Path("config.local.json"))
    company = commands.add_parser(
        "company", help="Ajouter une entreprise manuellement."
    )
    company.add_argument("name")
    application = commands.add_parser(
        "application", help="Ajouter une candidature manuelle."
    )
    application.add_argument("company_id", type=int)
    application.add_argument("--type", choices=["spontaneous", "offer"], required=True)
    application.add_argument("--date", type=date.fromisoformat, required=True)
    application.add_argument("--status", required=True)
    application.add_argument("--lead-id", type=int)
    application.add_argument("--notes")
    application.add_argument("--follow-up", type=date.fromisoformat)
    return parser


def confirm(message: str) -> bool:
    try:
        return input(message).strip().lower() in {"o", "oui"}
    except EOFError:
        return False


def review_feedback(
    conn: psycopg.Connection,
    feedback_id: int,
    config_path: Path,
    logger: logging.Logger,
) -> None:
    """Propose and, only after approval, save a change from one recorded feedback."""
    if not confirm(
        "Envoyer ce feedback et les criteres a Copilot ? "
        "Verifiez que les depenses supplementaires sont bloquees. [o/N] "
    ):
        logger.info("Proposition annulee ; configuration inchangee.")
        return
    title, decision, reason = get_feedback(conn, feedback_id)
    config_path = config_path.resolve(strict=True)
    snapshot = config_path.read_bytes()
    config = Config.model_validate_json(snapshot)
    try:
        proposal = asyncio.run(propose_criterion(config, title, decision, reason))
    except (JsonRpcError, TimeoutError) as exc:
        raise RuntimeError("Echec de la proposition Copilot ; reessayez.") from exc
    updated = proposed_config(snapshot, proposal)
    logger.info("Explication : %s", proposal.explanation)
    if updated is None:
        logger.info("Aucune modification proposee.")
        return
    if proposal.index is not None:
        logger.info("Avant : %s", config.criteria[proposal.index - 1])
    if proposal.text is not None:
        logger.info("Apres : %s", proposal.text)
    else:
        logger.info("Apres : suppression du critere.")
    if not confirm("Appliquer cette modification au fichier de configuration ? [o/N] "):
        logger.info("Proposition refusee ; configuration inchangee.")
        return
    save_config(config_path, snapshot, updated)
    logger.info("Configuration mise a jour : %s", config_path)


def execute_command(
    conn: psycopg.Connection, args: argparse.Namespace, logger: logging.Logger
) -> None:
    """Execute the requested storage command and display its result."""

    if args.command == "init":
        initialize(conn)
        logger.info("Schema PostgreSQL initialise.")

    elif args.command == "import":
        run_id, count = import_report(conn, args.report)
        logger.info("Recherche %s : %s recommandations importees.", run_id, count)

    elif args.command == "feedback":
        feedback_id = add_feedback(conn, args.lead_id, args.decision, args.reason)
        from shlex import join

        retry_command = join(
            [
                "jobhunter-store",
                "review-feedback",
                str(feedback_id),
                "--config",
                str(args.config),
            ]
        )
        logger.info(
            "Decision %s enregistree. Pour reessayer : %s",
            feedback_id,
            retry_command,
        )
        review_feedback(conn, feedback_id, args.config, logger)

    elif args.command == "review-feedback":
        review_feedback(conn, args.feedback_id, args.config, logger)

    elif args.command == "feedback-history":
        rows = conn.execute(
            """SELECT id, lead_id, decision, reason FROM jobhunter.feedback
               ORDER BY id DESC"""
        ).fetchall()
        for feedback_id, lead_id, decision, reason in rows:
            logger.info(
                "%s",
                json.dumps(
                    {
                        "id": feedback_id,
                        "lead_id": lead_id,
                        "decision": decision,
                        "reason": reason,
                    },
                    ensure_ascii=False,
                ),
            )

    elif args.command == "company":
        logger.info("Entreprise %s creee.", add_company(conn, args.name))

    elif args.command == "application":
        application_id = add_application(
            conn,
            args.company_id,
            args.type,
            args.date,
            args.status,
            args.lead_id,
            args.notes,
            args.follow_up,
        )
        logger.info("Candidature %s enregistree.", application_id)

    elif args.command == "list":
        rows = conn.execute(
            """SELECT l.id, l.url, r.title, r.reason, r.to_verify,
                      f.decision, f.reason
               FROM jobhunter.lead l
               JOIN LATERAL (
                   SELECT * FROM jobhunter.recommendation
                   WHERE lead_id = l.id ORDER BY run_id DESC LIMIT 1
               ) r ON true
               LEFT JOIN LATERAL (
                   SELECT decision, reason FROM jobhunter.feedback
                   WHERE lead_id = l.id
                   ORDER BY created_at DESC, id DESC LIMIT 1
               ) f ON true ORDER BY l.id"""
        ).fetchall()

        for row in rows:
            logger.info(
                "%s",
                json.dumps(
                    dict(
                        zip(
                            (
                                "id",
                                "url",
                                "title",
                                "reason",
                                "to_verify",
                                "decision",
                                "feedback_reason",
                            ),
                            row,
                            strict=True,
                        )
                    ),
                    ensure_ascii=False,
                ),
            )


# ███╗   ███╗ █████╗ ██╗███╗   ██╗
# ████╗ ████║██╔══██╗██║████╗  ██║
# ██╔████╔██║███████║██║██╔██╗ ██║
# ██║╚██╔╝██║██╔══██║██║██║╚██╗██║
# ██║ ╚═╝ ██║██║  ██║██║██║ ╚████║
# ╚═╝     ╚═╝╚═╝  ╚═╝╚═╝╚═╝  ╚═══╝


def main() -> int:
    """Run the storage CLI and return its exit status."""

    logger = create_logger()
    parser = create_parser()
    args = parser.parse_args()

    try:
        dsn = (protected_dotenv().get("JOBHUNTER_DATABASE_URL") or "").strip()
        if not dsn:
            raise ValueError("JOBHUNTER_DATABASE_URL manquante dans le fichier .env.")
        with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as conn:
            execute_command(conn, args, logger)
        return 0

    except psycopg.Error as exc:
        logger.error(
            "Echec PostgreSQL (%s) : "
            "verifier la connexion, les droits et les donnees saisies.",
            exc.sqlstate or type(exc).__name__,
        )
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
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
