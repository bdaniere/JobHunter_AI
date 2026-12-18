import os
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock

import psycopg
import pytest
from pydantic import ValidationError

from jobhunter.__main__ import main, tavily_api_key
from jobhunter.config import Config
from jobhunter.search import SearchError


@pytest.mark.parametrize(
    "changes",
    [
        {"max_searches": 0},
        {"max_searches": 6},
        {"max_searches": True},
        {"max_model_turns": 0},
        {"results_per_search": 21},
        {"criteria": ["   "]},
        {"criteria": []},
        {"unexpected": True},
    ],
)
def test_config_rejects_invalid_limits_and_criteria(changes: dict[str, object]) -> None:
    """Reject invalid configuration limits and criteria."""
    with pytest.raises(ValidationError):
        Config.model_validate({"criteria": ["Python"], **changes})


def test_config_check_is_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify that checking the configuration makes no network calls."""
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setattr(
        sys, "argv", ["jobhunter", "--config", str(config), "--check-config"]
    )
    monkeypatch.chdir(tmp_path)
    assert main() == 0
    assert "Aucun appel reseau" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == [config]


def test_live_run_requires_cost_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Require cost confirmation before a live run."""
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["jobhunter", "--config", str(config)])
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert not (tmp_path / "output").exists()


def test_failed_run_keeps_failure_log_without_success_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep the failure log without producing a success report after a failed run."""
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("TAVILY_API_KEY=fake-secret\n", encoding="utf-8")
    env_file.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["jobhunter", "--config", str(config), "--confirm-free-accounts"],
    )
    monkeypatch.setattr(
        "jobhunter.__main__.run_agent",
        AsyncMock(side_effect=SearchError("Tavily HTTP 432")),
    )
    monkeypatch.setattr("jobhunter.__main__.load_feedback", lambda: [])
    assert main() == 1
    logs = list((tmp_path / "output").glob("*/events.jsonl"))
    assert len(logs) == 1
    assert '"event": "agent.failed"' in logs[0].read_text(encoding="utf-8")
    assert not list((tmp_path / "output").glob("*/report.json"))
    captured = capsys.readouterr()
    assert "Echec : Tavily HTTP 432" in captured.err
    assert "fake-secret" not in captured.err + captured.out


def test_run_logs_events_and_report_to_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Log agent events and the report location to stdout."""
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("TAVILY_API_KEY=file-secret\n", encoding="utf-8")
    env_file.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["jobhunter", "--config", str(config), "--confirm-free-accounts"]
    )

    async def run_with_event(
        config: Config,
        key: str,
        journal: Callable[[str, dict[str, object]], None],
        feedback: list[object],
    ) -> dict[str, str]:
        assert feedback == []
        journal("agent.started", {})
        return {"report": "ok"}

    monkeypatch.setattr("jobhunter.__main__.load_feedback", lambda: [])
    monkeypatch.setattr("jobhunter.__main__.run_agent", run_with_event)
    assert main() == 0

    captured = capsys.readouterr()
    assert "Journal local :" in captured.out
    assert '"event": "agent.started"' in captured.out
    assert "Rapport valide :" in captured.out
    assert captured.err == ""
    event_log = next((tmp_path / "output").glob("*/events.jsonl"))
    assert '"event": "agent.started"' in event_log.read_text(encoding="utf-8")


@pytest.mark.parametrize("environment_key", [None, "", "environment-secret"])
def test_run_uses_dotenv_key_without_loading_other_variables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    environment_key: str | None,
) -> None:
    """Use the dotenv key and ignore other variables, including an environment key."""
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TAVILY_API_KEY=file-secret\nJOBHUNTER_TEST_OTHER=not-loaded\n",
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("JOBHUNTER_TEST_OTHER", raising=False)
    if environment_key is None:
        monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    else:
        monkeypatch.setenv("TAVILY_API_KEY", environment_key)
    monkeypatch.setattr(
        sys, "argv", ["jobhunter", "--config", str(config), "--confirm-free-accounts"]
    )
    agent = AsyncMock(return_value={"report": "ok"})
    monkeypatch.setattr("jobhunter.__main__.run_agent", agent)
    monkeypatch.setattr("jobhunter.__main__.load_feedback", lambda: [])

    assert main() == 0
    awaited = agent.await_args
    assert awaited is not None
    assert awaited.args[1] == "file-secret"
    assert "JOBHUNTER_TEST_OTHER" not in os.environ
    output = capsys.readouterr()
    assert "file-secret" not in output.out + output.err
    assert "environment-secret" not in output.out + output.err
    assert "secret" not in next((tmp_path / "output").glob("*/report.json")).read_text()


@pytest.mark.parametrize(
    "dotenv_content",
    [None, "OTHER=value\n", "TAVILY_API_KEY=\n"],
)
def test_missing_tavily_key_raises_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dotenv_content: str | None,
) -> None:
    """Reject missing or empty dotenv keys even if an environment key exists."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TAVILY_API_KEY", "environment-secret")
    if dotenv_content is not None:
        env_file = tmp_path / ".env"
        env_file.write_text(dotenv_content, encoding="utf-8")
        env_file.chmod(0o600)

    with pytest.raises(ValueError, match="TAVILY_API_KEY manquante"):
        tavily_api_key()


def test_missing_dotenv_key_stops_cli_before_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report a missing dotenv key without starting the agent."""
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TAVILY_API_KEY", "environment-secret")
    monkeypatch.setattr(
        sys, "argv", ["jobhunter", "--config", str(config), "--confirm-free-accounts"]
    )
    agent = AsyncMock()
    monkeypatch.setattr("jobhunter.__main__.run_agent", agent)

    assert main() == 1
    assert "TAVILY_API_KEY manquante dans le fichier .env" in capsys.readouterr().err
    agent.assert_not_awaited()
    assert not (tmp_path / "output").exists()


def test_database_failure_stops_before_agent_without_exposing_dsn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text(
        "TAVILY_API_KEY=fake\nJOBHUNTER_DATABASE_URL=postgresql://test:secret@host/db\n",
        encoding="utf-8",
    )
    env_file.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["jobhunter", "--config", str(config), "--confirm-free-accounts"]
    )
    agent = AsyncMock()
    monkeypatch.setattr("jobhunter.__main__.run_agent", agent)

    def fail_connect(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError("secret")

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    assert main() == 1
    agent.assert_not_awaited()
    captured = capsys.readouterr()
    assert "Lecture des retours PostgreSQL impossible" in captured.err
    assert "secret" not in captured.err + captured.out
    assert not list((tmp_path / "output").glob("*/report.json"))


def test_missing_database_url_stops_before_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("TAVILY_API_KEY=fake\n", encoding="utf-8")
    env_file.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["jobhunter", "--config", str(config), "--confirm-free-accounts"]
    )
    agent = AsyncMock()
    monkeypatch.setattr("jobhunter.__main__.run_agent", agent)

    assert main() == 1
    agent.assert_not_awaited()
    assert "JOBHUNTER_DATABASE_URL manquante" in capsys.readouterr().err


def test_search_passes_feedback_without_logging_its_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("TAVILY_API_KEY=fake\n", encoding="utf-8")
    env_file.chmod(0o600)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["jobhunter", "--config", str(config), "--confirm-free-accounts"]
    )
    feedback = [{"title": "Poste", "decision": "interested", "reason": "Texte prive"}]
    monkeypatch.setattr("jobhunter.__main__.load_feedback", lambda: feedback)
    agent = AsyncMock(return_value={"report": "ok"})
    monkeypatch.setattr("jobhunter.__main__.run_agent", agent)

    assert main() == 0
    assert agent.await_args is not None
    assert agent.await_args.args[3] == feedback
    captured = capsys.readouterr()
    assert "Texte prive" not in captured.out + captured.err
    journal = next((tmp_path / "output").glob("*/events.jsonl")).read_text()
    assert '"event": "feedback.loaded", "count": 1, "limit": 20' in journal
    assert "Texte prive" not in journal


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions required")
def test_insecure_dotenv_permissions_fail_before_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reject insecure dotenv permissions before starting the agent."""
    config = tmp_path / "config.json"
    config.write_text('{"criteria":["Python"]}', encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("TAVILY_API_KEY=file-secret\n", encoding="utf-8")
    env_file.chmod(0o644)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setattr(
        sys, "argv", ["jobhunter", "--config", str(config), "--confirm-free-accounts"]
    )
    agent = AsyncMock()
    monkeypatch.setattr("jobhunter.__main__.run_agent", agent)

    assert main() == 1
    assert "chmod 600 .env" in capsys.readouterr().err
    agent.assert_not_awaited()
    assert not (tmp_path / "output").exists()
