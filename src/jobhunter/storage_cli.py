import argparse
import json
import logging
from datetime import date
from pathlib import Path

import psycopg

from jobhunter.cli_logging import create_logger
from jobhunter.config import protected_dotenv
from jobhunter.storage import (
    add_application,
    add_company,
    add_feedback,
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
        add_feedback(conn, args.lead_id, args.decision, args.reason)
        logger.info("Decision enregistree.")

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
