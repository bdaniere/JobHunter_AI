import hashlib
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Literal, LiteralString, cast

import psycopg
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from jobhunter.agent import AgentReport, FeedbackContext
from jobhunter.search import Source

# ███╗   ███╗ ██████╗ ██████╗ ███████╗██╗     ███████╗
# ████╗ ████║██╔═══██╗██╔══██╗██╔════╝██║     ██╔════╝
# ██╔████╔██║██║   ██║██║  ██║█████╗  ██║     ███████╗
# ██║╚██╔╝██║██║   ██║██║  ██║██╔══╝  ██║     ╚════██║
# ██║ ╚═╝ ██║╚██████╔╝██████╔╝███████╗███████╗███████║
# ╚═╝     ╚═╝ ╚═════╝ ╚═════╝ ╚══════╝╚══════╝╚══════╝


class SearchReport(BaseModel):
    """Represent a validated search report and its sources for import."""

    model_config = ConfigDict(extra="forbid")

    report: AgentReport
    sources: list[Source]
    search_calls: int = Field(gt=0)
    notice: str


# ███████╗ ██████╗██╗  ██╗███████╗███╗   ███╗ █████╗
# ██╔════╝██╔════╝██║  ██║██╔════╝████╗ ████║██╔══██╗
# ███████╗██║     ███████║█████╗  ██╔████╔██║███████║
# ╚════██║██║     ██╔══██║██╔══╝  ██║╚██╔╝██║██╔══██║
# ███████║╚██████╗██║  ██║███████╗██║ ╚═╝ ██║██║  ██║
# ╚══════╝ ╚═════╝╚═╝  ╚═╝╚══════╝╚═╝     ╚═╝╚═╝  ╚═╝


def initialize(conn: psycopg.Connection[TupleRow]) -> None:
    """Apply the initial schema atomically; refuse unrecognized versions."""

    # The packaged schema is trusted SQL, not user-provided input.
    schema = cast(  # type: ignore[redundant-cast]
        LiteralString,
        files("jobhunter").joinpath("schema.sql").read_text(encoding="utf-8"),
    )
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (72838470972301,))
        namespace = conn.execute("SELECT to_regnamespace('jobhunter')").fetchone()
        version_table = conn.execute(
            "SELECT to_regclass('jobhunter.schema_version')"
        ).fetchone()
        if version_table is not None and version_table[0] is not None:
            versions = conn.execute(
                "SELECT version FROM jobhunter.schema_version ORDER BY version"
            ).fetchall()
            if versions != [(1,)]:
                raise ValueError(f"Version de schema non prise en charge : {versions}")
            return
        if namespace is not None and namespace[0] is not None:
            raise ValueError(
                "Le schema jobhunter existe deja sans version connue ; "
                "initialisation refusee."
            )
        conn.execute(schema, prepare=False)
        conn.execute("INSERT INTO jobhunter.schema_version(version) VALUES (1)")


# ██╗███╗   ███╗██████╗  ██████╗ ██████╗ ████████╗
# ██║████╗ ████║██╔══██╗██╔═══██╗██╔══██╗╚══██╔══╝
# ██║██╔████╔██║██████╔╝██║   ██║██████╔╝   ██║
# ██║██║╚██╔╝██║██╔═══╝ ██║   ██║██╔══██╗   ██║
# ██║██║ ╚═╝ ██║██║     ╚██████╔╝██║  ██║   ██║
# ╚═╝╚═╝     ╚═╝╚═╝      ╚═════╝ ╚═╝  ╚═╝   ╚═╝


def import_report(conn: psycopg.Connection[TupleRow], path: Path) -> tuple[int, int]:
    """Import only recommended sources; reimporting identical bytes is idempotent."""

    content = path.read_bytes()
    parsed = SearchReport.model_validate_json(content)
    sources = {source.source_id: source for source in parsed.sources}
    if len(sources) != len(parsed.sources):
        raise ValueError("Identifiants de sources dupliques dans le rapport.")
    recommended_ids = [item.source_id for item in parsed.report.recommendations]
    if len(set(recommended_ids)) != len(recommended_ids):
        raise ValueError("Recommandations dupliquees dans le rapport.")
    if any(source_id not in sources for source_id in recommended_ids):
        raise ValueError("Une recommandation reference une source inconnue.")
    urls = [sources[source_id].url for source_id in recommended_ids]
    if len(set(urls)) != len(urls):
        raise ValueError("Plusieurs recommandations referencent la meme URL.")

    digest = hashlib.sha256(content).hexdigest()
    with conn.transaction():
        row = conn.execute(
            """INSERT INTO jobhunter.search_run (report_sha256, summary, search_calls)
               VALUES (%s, %s, %s)
               ON CONFLICT (report_sha256) DO NOTHING RETURNING id""",
            (digest, parsed.report.summary, parsed.search_calls),
        ).fetchone()
        if row is None:
            previous = conn.execute(
                "SELECT id FROM jobhunter.search_run WHERE report_sha256 = %s",
                (digest,),
            ).fetchone()
            if previous is None:
                raise RuntimeError("Import concurrent introuvable ; recommencer.")
            return int(previous[0]), 0
        run_id = int(row[0])
        for item in parsed.report.recommendations:
            source = sources[item.source_id]
            lead = conn.execute(
                """INSERT INTO jobhunter.lead (url) VALUES (%s)
                   ON CONFLICT (url) DO UPDATE SET url = EXCLUDED.url RETURNING id""",
                (source.url,),
            ).fetchone()
            if lead is None:
                raise RuntimeError("La piste importee est introuvable.")
            conn.execute(
                """INSERT INTO jobhunter.recommendation
                   (run_id, lead_id, source_id, title, snippet, retrieved_at,
                    estimated_published_date, reason, to_verify)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    run_id,
                    lead[0],
                    source.source_id,
                    source.title,
                    source.snippet,
                    source.retrieved_at,
                    source.estimated_published_date,
                    item.reason,
                    Jsonb(item.to_verify),
                ),
            )
        return run_id, len(recommended_ids)


# ██████╗ ███████╗ ██████╗ ██████╗ ██████╗ ██████╗ ███████╗
# ██╔══██╗██╔════╝██╔════╝██╔═══██╗██╔══██╗██╔══██╗██╔════╝
# ██████╔╝█████╗  ██║     ██║   ██║██████╔╝██║  ██║███████╗
# ██╔══██╗██╔══╝  ██║     ██║   ██║██╔══██╗██║  ██║╚════██║
# ██║  ██║███████╗╚██████╗╚██████╔╝██║  ██║██████╔╝███████║
# ╚═╝  ╚═╝╚══════╝ ╚═════╝ ╚═════╝ ╚═╝  ╚═╝╚═════╝ ╚══════╝


def recent_feedback(conn: psycopg.Connection[TupleRow]) -> list[FeedbackContext]:
    """Return the latest decision for each of the 20 most recently reviewed leads."""
    rows = conn.execute(
        """SELECT r.title, f.decision, f.reason
           FROM (
               SELECT DISTINCT ON (lead_id)
                      lead_id, decision, reason, created_at, id
               FROM jobhunter.feedback
               ORDER BY lead_id, created_at DESC, id DESC
           ) f
           JOIN LATERAL (
               SELECT title FROM jobhunter.recommendation
               WHERE lead_id = f.lead_id ORDER BY run_id DESC LIMIT 1
           ) r ON true
           ORDER BY f.created_at DESC, f.id DESC
           LIMIT 20"""
    ).fetchall()
    return [{"title": row[0], "decision": row[1], "reason": row[2]} for row in rows]


def add_feedback(
    conn: psycopg.Connection[TupleRow],
    lead_id: int,
    decision: Literal["interested", "not_interested"],
    reason: str | None,
) -> None:
    """Record a manual decision and optional reason for a lead."""

    with conn.transaction():
        conn.execute(
            "INSERT INTO jobhunter.feedback (lead_id, decision, reason) "
            "VALUES (%s,%s,%s)",
            (lead_id, decision, reason),
        )


def add_company(conn: psycopg.Connection[TupleRow], name: str) -> int:
    """Create a company and return its database identifier."""

    with conn.transaction():
        row = conn.execute(
            "INSERT INTO jobhunter.company (name) VALUES (%s) RETURNING id", (name,)
        ).fetchone()
        if row is None:
            raise RuntimeError("Entreprise non creee.")
        return int(row[0])


def add_application(
    conn: psycopg.Connection[TupleRow],
    company_id: int,
    application_type: Literal["spontaneous", "offer"],
    applied_on: date,
    status: str,
    lead_id: int | None,
    notes: str | None,
    next_follow_up: date | None,
) -> int:
    """Record a manual application and return its database identifier."""

    with conn.transaction():
        row = conn.execute(
            """INSERT INTO jobhunter.application
               (company_id, application_type, applied_on, status, lead_id, notes,
                next_follow_up) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (
                company_id,
                application_type,
                applied_on,
                status,
                lead_id,
                notes,
                next_follow_up,
            ),
        ).fetchone()
        if row is None:
            raise RuntimeError("Candidature non creee.")
        return int(row[0])
