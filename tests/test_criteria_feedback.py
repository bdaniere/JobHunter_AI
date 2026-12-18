import asyncio
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import psycopg
import pytest
from copilot import CopilotClient
from copilot.session import CopilotSession
from filelock import FileLock
from pydantic import ValidationError

from jobhunter import criteria_feedback, storage_cli
from jobhunter.cli_logging import create_logger
from jobhunter.config import Config
from jobhunter.criteria_feedback import CriterionProposal, proposed_config, save_config


def proposal(
    action: str, index: int | None = None, text: str | None = None
) -> CriterionProposal:
    return CriterionProposal.model_validate(
        {"action": action, "index": index, "text": text, "explanation": "Explication"}
    )


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            proposal("add", text="PySpark a apprendre"),
            ["Python", "PySpark a apprendre"],
        ),
        (proposal("replace", 1, "SIG Python"), ["SIG Python"]),
        (proposal("none"), None),
    ],
)
def test_proposal_validates_and_preserves_other_configuration(
    change: CriterionProposal, expected: list[str] | None
) -> None:
    snapshot = b'{"criteria":["Python"],"max_searches":2}'
    result = proposed_config(snapshot, change)
    if expected is None:
        assert result is None
    else:
        assert json.loads(result or b"") == {"criteria": expected, "max_searches": 2}


@pytest.mark.parametrize(
    "change",
    [
        proposal("add", text="Python"),
        proposal("replace", 3, "SIG"),
        proposal("remove", 1),
        proposal("add", 1, "SIG"),
    ],
)
def test_invalid_proposals_cannot_be_applied(change: CriterionProposal) -> None:
    with pytest.raises((ValueError, ValidationError)):
        proposed_config(b'{"criteria":["Python"]}', change)


def test_proposal_rejects_non_integer_index() -> None:
    with pytest.raises(ValidationError):
        CriterionProposal.model_validate(
            {"action": "remove", "index": True, "text": None, "explanation": "x"}
        )


def test_save_refuses_stale_config_and_preserves_permissions(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    original = b'{"criteria":["Python"]}'
    path.write_bytes(original)
    path.chmod(0o600)
    updated = proposed_config(original, proposal("add", text="SIG"))
    assert updated is not None
    path.write_bytes(b'{"criteria":["Another"]}')
    with pytest.raises(ValueError, match="modifiee"):
        save_config(path, original, updated)
    assert path.read_bytes() == b'{"criteria":["Another"]}'
    assert set(tmp_path.iterdir()) <= {path, tmp_path / ".config.json.lock"}
    path.write_bytes(original)
    save_config(path, original, updated)
    assert Config.load(path).criteria == ["Python", "SIG"]
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def test_concurrent_saves_reject_stale_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only one concurrent save based on the same snapshot can succeed."""
    path = tmp_path / "config.json"
    original = b'{"criteria":["Python"]}'
    first_update = b'{"criteria":["Python", "GIS"]}'
    second_update = b'{"criteria":["Python", "SQL"]}'
    path.write_bytes(original)
    replace_started = threading.Event()
    release_replace = threading.Event()
    second_started = threading.Event()
    real_replace = os.replace

    def delayed_replace(src: Path, dst: Path) -> None:
        replace_started.set()
        if not release_replace.wait(timeout=5):
            raise TimeoutError("Timed out waiting to replace the configuration")
        real_replace(src, dst)

    monkeypatch.setattr(criteria_feedback.os, "replace", delayed_replace)

    def second_save() -> None:
        second_started.set()
        save_config(path, original, second_update)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(save_config, path, original, first_update)
        try:
            assert replace_started.wait(timeout=5)
            second = executor.submit(second_save)
            assert second_started.wait(timeout=5)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.25)
        finally:
            release_replace.set()
        first.result(timeout=5)
        with pytest.raises(ValueError, match="modifiee"):
            second.result(timeout=5)
    assert path.read_bytes() == first_update


def test_save_waits_for_lock_from_another_process(tmp_path: Path) -> None:
    """Wait for a sidecar lock held by another process before replacing the file."""
    path = tmp_path / "config.json"
    path.write_bytes(b"original")
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from jobhunter.criteria_feedback import save_config\n"
        "sys.stdout.write('ready\\n')\n"
        "sys.stdout.flush()\n"
        "save_config(Path(sys.argv[1]), b'original', b'updated')\n"
    )
    with FileLock(tmp_path / ".config.json.lock"):
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == "ready\n"
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.25)
            assert path.read_bytes() == b"original"
        except BaseException:
            process.kill()
            process.communicate()
            raise
    _, stderr = process.communicate(timeout=5)
    assert process.returncode == 0, stderr
    assert path.read_bytes() == b"updated"


@pytest.mark.parametrize(
    ("answers", "called", "applied"),
    [(["n"], False, False), (["o", "n"], True, False), (["o", "o"], True, True)],
)
def test_review_requires_both_confirmations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answers: list[str],
    called: bool,
    applied: bool,
) -> None:
    path = tmp_path / "config.json"
    original = b'{"criteria":["Python"]}'
    path.write_bytes(original)
    responses = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt: next(responses))
    monkeypatch.setattr(
        storage_cli,
        "get_feedback",
        lambda conn, feedback_id: ("SIG", "interested", "SIG"),
    )
    agent = AsyncMock(return_value=proposal("add", text="SIG souhaite"))
    monkeypatch.setattr(storage_cli, "propose_criterion", agent)
    storage_cli.review_feedback(MagicMock(), 1, path, create_logger())
    assert agent.await_count == int(called)
    assert (path.read_bytes() != original) is applied
    if applied:
        assert Config.load(path).criteria == ["Python", "SIG souhaite"]


def test_feedback_stays_recorded_when_proposal_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "config.json"
    original = b'{"criteria":["Python"]}'
    config.write_bytes(original)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "jobhunter-store",
            "feedback",
            "4",
            "interested",
            "--config",
            str(config),
        ],
    )
    monkeypatch.setattr(
        storage_cli, "protected_dotenv", lambda: {"JOBHUNTER_DATABASE_URL": "fake"}
    )
    connect = MagicMock()
    monkeypatch.setattr(psycopg, "connect", connect)
    add_feedback = Mock(return_value=7)
    monkeypatch.setattr(storage_cli, "add_feedback", add_feedback)
    monkeypatch.setattr(
        storage_cli, "get_feedback", lambda conn, ident: ("SIG", "interested", None)
    )
    monkeypatch.setattr("builtins.input", lambda prompt: "o")
    monkeypatch.setattr(
        storage_cli, "propose_criterion", AsyncMock(side_effect=TimeoutError)
    )
    assert storage_cli.main() == 1
    add_feedback.assert_called_once()
    assert config.read_bytes() == original
    output = capsys.readouterr()
    assert "Decision 7 enregistree" in output.out
    assert "review-feedback 7" in output.out
    assert "Echec de la proposition Copilot" in output.err


@pytest.mark.parametrize("tools", [[], [SimpleNamespace(name="bash")]])
def test_proposal_session_has_no_tools_and_sends_only_selected_feedback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tools: list[object]
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    for key in (
        "COPILOT_PROVIDER_BASE_URL",
        "COPILOT_PROVIDER_API_KEY",
        "COPILOT_OFFLINE",
    ):
        monkeypatch.delenv(key, raising=False)
    client = AsyncMock(spec=CopilotClient)
    session = AsyncMock(spec=CopilotSession)
    client.__aenter__.return_value = client
    client.get_auth_status.return_value = SimpleNamespace(is_authenticated=True)
    client.create_session.return_value = session
    session.__aenter__.return_value = session
    session.rpc = SimpleNamespace(
        tools=SimpleNamespace(
            initialize_and_validate=AsyncMock(),
            get_current_metadata=AsyncMock(return_value=SimpleNamespace(tools=tools)),
        )
    )
    session.send_and_wait_typed.return_value = proposal("none")
    monkeypatch.setattr(criteria_feedback, "CopilotClient", Mock(return_value=client))

    async def run() -> CriterionProposal:
        return await criteria_feedback.propose_criterion(
            Config(criteria=["Python"]), "Poste SIG", "not_interested", "PySpark"
        )

    if tools:
        with pytest.raises(RuntimeError, match="outils"):
            asyncio.run(run())
        session.send_and_wait_typed.assert_not_awaited()
    else:
        assert asyncio.run(run()).action == "none"
        options = client.create_session.call_args.kwargs
        assert list(options["tools"]["available_tools"]) == []
        payload = json.loads(session.send_and_wait_typed.await_args.args[0])
        assert payload["feedback"] == {
            "title": "Poste SIG",
            "decision": "not_interested",
            "reason": "PySpark",
        }
