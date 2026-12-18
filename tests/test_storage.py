import json
import os
import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import TupleRow

from jobhunter import storage_cli
from jobhunter.storage import (
    add_application,
    add_company,
    add_feedback,
    import_report,
    initialize,
)


@pytest.fixture
def db() -> Iterator[psycopg.Connection[TupleRow]]:
    dsn = os.environ.get("JOBHUNTER_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("JOBHUNTER_TEST_DATABASE_URL non configuree")
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT 1")
        try:
            yield conn
        finally:
            conn.rollback()


def report_file(path: Path) -> Path:
    report = {
        "report": {
            "summary": "Une piste",
            "recommendations": [
                {"source_id": "S1", "reason": "SIG", "to_verify": ["Salaire"]}
            ],
        },
        "sources": [
            {
                "source_id": f"S{i}",
                "title": f"Source {i}",
                "url": f"https://example.org/{i}",
                "snippet": "Texte",
                "retrieved_at": "2026-12-18T14:00:00+00:00",
                "estimated_published_date": None,
            }
            for i in (1, 2)
        ],
        "search_calls": 1,
        "notice": "A verifier",
    }
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


def test_import_feedback_and_manual_applications(
    db: psycopg.Connection[TupleRow], tmp_path: Path
) -> None:
    initialize(db)
    initialize(db)
    report = report_file(tmp_path / "report.json")
    run, count = import_report(db, report)
    assert count == 1
    assert import_report(db, report) == (run, 0)
    assert db.execute("SELECT count(*) FROM jobhunter.lead").fetchone() == (1,)
    lead = db.execute("SELECT id, url FROM jobhunter.lead").fetchone()
    assert lead is not None
    assert lead[1] == "https://example.org/1"
    add_feedback(db, lead[0], "not_interested", "Contrat inadapte")
    add_feedback(db, lead[0], "interested", None)
    assert db.execute("SELECT count(*) FROM jobhunter.feedback").fetchone() == (2,)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_feedback(db, -1, "interested", None)
    company = add_company(db, "Entreprise exemple")
    application = add_application(
        db, company, "spontaneous", date(2026, 12, 1), "envoyee", None, None, None
    )
    assert db.execute(
        "SELECT lead_id FROM jobhunter.application WHERE id = %s", (application,)
    ).fetchone() == (None,)
    with pytest.raises(psycopg.errors.CheckViolation):
        add_application(
            db, company, "offer", date(2026, 12, 1), "envoyee", None, None, None
        )


@pytest.mark.parametrize(
    "problem", ["unknown", "duplicate_recommendation", "duplicate_source"]
)
def test_invalid_report_is_rejected_without_partial_import(
    db: psycopg.Connection[TupleRow], tmp_path: Path, problem: str
) -> None:
    initialize(db)
    path = report_file(tmp_path / "report.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    if problem == "unknown":
        data["report"]["recommendations"][0]["source_id"] = "missing"
    elif problem == "duplicate_recommendation":
        data["report"]["recommendations"].append(data["report"]["recommendations"][0])
    else:
        data["sources"].append(data["sources"][0])
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        import_report(db, path)
    assert db.execute("SELECT count(*) FROM jobhunter.search_run").fetchone() == (0,)


def test_unknown_existing_schema_is_not_modified(
    db: psycopg.Connection[TupleRow],
) -> None:
    db.execute("CREATE SCHEMA jobhunter")
    with pytest.raises(ValueError, match="sans version connue"):
        initialize(db)
    assert db.execute("SELECT to_regclass('jobhunter.lead')").fetchone() == (None,)


def test_unknown_version_is_rejected(db: psycopg.Connection[TupleRow]) -> None:
    db.execute("CREATE SCHEMA jobhunter")
    db.execute("CREATE TABLE jobhunter.schema_version (version integer)")
    db.execute("INSERT INTO jobhunter.schema_version VALUES (99)")
    with pytest.raises(ValueError, match="non prise en charge"):
        initialize(db)
    assert db.execute("SELECT to_regclass('jobhunter.lead')").fetchone() == (None,)


def test_database_failure_rolls_back_import(
    db: psycopg.Connection[TupleRow], tmp_path: Path
) -> None:
    initialize(db)
    path = report_file(tmp_path / "report.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["report"]["recommendations"].append(
        {"source_id": "S2", "reason": "Autre", "to_verify": ["Lieu"]}
    )
    data["sources"][1]["retrieved_at"] = "invalid"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(psycopg.errors.InvalidDatetimeFormat):
        import_report(db, path)
    assert db.execute("SELECT count(*) FROM jobhunter.search_run").fetchone() == (0,)
    assert db.execute("SELECT count(*) FROM jobhunter.lead").fetchone() == (0,)


def test_cli_missing_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["jobhunter-store", "init"])
    assert storage_cli.main() == 1
    assert "JOBHUNTER_DATABASE_URL" in capsys.readouterr().err


def test_cli_does_not_expose_connection_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["jobhunter-store", "init"])
    env = tmp_path / ".env"
    env.write_text("JOBHUNTER_DATABASE_URL=postgresql://test:secret@localhost/db\n")
    env.chmod(0o600)

    def fail_connect(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError("secret")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    assert storage_cli.main() == 1
    assert "secret" not in capsys.readouterr().err
