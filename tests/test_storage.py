import json
import os
import sys
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, Mock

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
    recent_feedback,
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


def test_recent_feedback_uses_latest_decision_per_lead_and_limits_count(
    db: psycopg.Connection[TupleRow],
) -> None:
    initialize(db)
    assert recent_feedback(db) == []
    db.execute(
        "INSERT INTO jobhunter.search_run (report_sha256, summary, search_calls) "
        "VALUES ('test', 'test', 1)"
    )
    db.execute(
        "INSERT INTO jobhunter.lead (url) "
        "SELECT 'https://example.org/' || n FROM generate_series(1, 22) AS n"
    )
    db.execute(
        """INSERT INTO jobhunter.recommendation
           (run_id, lead_id, source_id, title, snippet, retrieved_at, reason, to_verify)
           SELECT 1, id, 'S' || id, 'Title ' || id, 'text', now(), 'reason', '[]'
           FROM jobhunter.lead ORDER BY id"""
    )
    db.execute(
        "INSERT INTO jobhunter.feedback (lead_id, decision, reason) "
        "SELECT id, 'interested', 'initial' FROM jobhunter.lead ORDER BY id"
    )
    add_feedback(db, 1, "not_interested", "Updated")
    feedback = recent_feedback(db)
    assert len(feedback) == 20
    assert feedback[0] == {
        "title": "Title 1",
        "decision": "not_interested",
        "reason": "Updated",
    }
    assert [item["title"] for item in feedback[1:]] == [
        f"Title {i}" for i in range(22, 3, -1)
    ]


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
    captured = capsys.readouterr()
    assert "Echec PostgreSQL (OperationalError)" in captured.err
    assert "secret" not in captured.err + captured.out
    assert captured.out == ""


@pytest.mark.parametrize(
    ("arguments", "operation", "result", "expected_args", "expected_output"),
    [
        (["init"], "initialize", None, (), "Schema PostgreSQL initialise."),
        (
            ["import", "report.json"],
            "import_report",
            (7, 2),
            (Path("report.json"),),
            "Recherche 7 : 2 recommandations importees.",
        ),
        (
            ["feedback", "4", "interested", "--reason", "test"],
            "add_feedback",
            None,
            (4, "interested", "test"),
            "Decision enregistree.",
        ),
        (["company", "Example"], "add_company", 5, ("Example",), "Entreprise 5 creee."),
        (
            [
                "application",
                "5",
                "--type",
                "offer",
                "--date",
                "2026-12-01",
                "--status",
                "sent",
                "--lead-id",
                "4",
                "--notes",
                "note",
                "--follow-up",
                "2026-12-02",
            ],
            "add_application",
            6,
            (5, "offer", date(2026, 12, 1), "sent", 4, "note", date(2026, 12, 2)),
            "Candidature 6 enregistree.",
        ),
    ],
)
def test_cli_dispatches_storage_commands(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    operation: str,
    result: object,
    expected_args: tuple[object, ...],
    expected_output: str,
) -> None:
    """Execute each storage operation with parsed arguments and report its result."""
    conn = MagicMock()
    connect = MagicMock()
    connect.return_value.__enter__.return_value = conn
    monkeypatch.setattr(
        storage_cli,
        "protected_dotenv",
        lambda: {"JOBHUNTER_DATABASE_URL": "postgresql://localhost/test"},
    )
    monkeypatch.setattr(psycopg, "connect", connect)
    action = Mock(return_value=result)
    monkeypatch.setattr(storage_cli, operation, action)
    monkeypatch.setattr(sys, "argv", ["jobhunter-store", *arguments])

    assert storage_cli.main() == 0
    action.assert_called_once_with(conn, *expected_args)
    connect.assert_called_once_with(
        "postgresql://localhost/test", connect_timeout=5, autocommit=True
    )
    captured = capsys.readouterr()
    assert captured.out.strip() == expected_output
    assert captured.err == ""


def test_cli_list_outputs_recommendations_as_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Display each stored recommendation as a JSON object."""
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [
        (4, "https://example.org", "Developer", "Python", ["Salaire"], None, None)
    ]
    connect = MagicMock()
    connect.return_value.__enter__.return_value = conn
    monkeypatch.setattr(
        storage_cli,
        "protected_dotenv",
        lambda: {"JOBHUNTER_DATABASE_URL": "postgresql://localhost/test"},
    )
    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(sys, "argv", ["jobhunter-store", "list"])

    assert storage_cli.main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "id": 4,
        "url": "https://example.org",
        "title": "Developer",
        "reason": "Python",
        "to_verify": ["Salaire"],
        "decision": None,
        "feedback_reason": None,
    }
