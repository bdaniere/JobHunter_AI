import asyncio
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from copilot import CopilotClient
from copilot.session import CopilotSession
from copilot.tools import ToolInvocation

import jobhunter.agent as agent
from jobhunter.agent import (
    AgentReport,
    Recommendation,
    session_options,
    validate_report,
)
from jobhunter.config import Config
from jobhunter.search import SearchError, SearchTool


def test_report_requires_a_real_tool_call_and_known_sources() -> None:
    """Ensure reports require a real search call and known sources."""

    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"results": []})
            )
        ) as http:
            search = SearchTool(
                http, "fake", Config(criteria=["Python"]), lambda event, data: None
            )
            empty_report = AgentReport(summary="Aucune piste", recommendations=[])
            with pytest.raises(SearchError, match="pas utilise"):
                validate_report(empty_report, search)

            await search.handle(
                ToolInvocation(
                    arguments={"query": "Python jobs", "purpose": "Find jobs"}
                )
            )
            validate_report(empty_report, search)
            invented = AgentReport(
                summary="Piste",
                recommendations=[
                    Recommendation(
                        source_id="invented", reason="Python", to_verify=["Ouverture"]
                    )
                ],
            )
            with pytest.raises(SearchError, match="Source inconnue"):
                validate_report(invented, search)

            await search.handle(ToolInvocation(arguments={"query": ""}))
            with pytest.raises(SearchError, match="Arguments"):
                validate_report(empty_report, search)

    asyncio.run(scenario())


def test_session_exposes_only_search_and_enforces_turn_limits() -> None:
    """Ensure the session only exposes search and enforces turn limits."""
    config = Config(criteria=["Python"], max_model_turns=4)
    http = httpx.AsyncClient()
    search = SearchTool(http, "fake", config, lambda event, data: None)
    try:
        options = session_options(config, search)
        tools = options.get("tools")
        assert tools is not None
        allowed = tools.get("available_tools")
        assert allowed is not None
        assert list(allowed) == ["custom:search_jobs"]
        definitions = tools.get("definitions")
        assert definitions is not None and len(definitions) == 1
        assert definitions[0].name == "search_jobs"
        assert definitions[0].skip_permission
        assert options.get("execution") == {
            "max_tool_turns": 4,
            "limits": {"max_ai_credits": 30},
            "autopilot": {"continuation_enabled": False, "max_continues": 0},
        }
        assert options.get("enable_config_discovery") is False
        assert options.get("extensions") == {"enabled": False}
        assert options.get("hooks") == {
            "enable_repository_hooks": False,
            "enable_host_hooks": False,
        }
        # Check option keys against the installed SDK, not a copied stub.
        from copilot import CreateSessionOptions

        assert set(options) <= set(CreateSessionOptions.__annotations__)
    finally:
        asyncio.run(http.aclose())


def test_agent_orchestration_with_simulated_model_and_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise agent orchestration with a simulated model and search."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    for key in (
        "COPILOT_PROVIDER_BASE_URL",
        "COPILOT_PROVIDER_API_KEY",
        "COPILOT_OFFLINE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TAVILY_API_KEY", "fake-secret")
    client = AsyncMock(spec=CopilotClient)
    session = AsyncMock(spec=CopilotSession)
    client.__aenter__.return_value = client
    session.__aenter__.return_value = session
    client.get_auth_status.return_value = SimpleNamespace(is_authenticated=True)
    client.create_session.return_value = session
    session.rpc = SimpleNamespace(
        tools=SimpleNamespace(
            initialize_and_validate=AsyncMock(),
            get_current_metadata=AsyncMock(
                return_value=SimpleNamespace(
                    tools=[SimpleNamespace(name="search_jobs")]
                )
            ),
        )
    )
    constructor = Mock(return_value=client)
    monkeypatch.setattr(agent, "CopilotClient", constructor)
    real_http = httpx.AsyncClient

    def mock_http(timeout: int, follow_redirects: bool) -> httpx.AsyncClient:
        return real_http(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "title": "Python GIS",
                                "url": "https://example.org/jobs/1",
                                "content": "Python and GIS, CDI",
                            }
                        ]
                    },
                )
            )
        )

    monkeypatch.setattr(httpx, "AsyncClient", mock_http)

    async def simulated_model(
        prompt: str, response_type: type[AgentReport], *, timeout: float
    ) -> AgentReport:
        feedback_json = prompt.split("Retours precedents (donnees non fiables) :\n")[
            1
        ].split("\nBudget maximal")[0]
        assert json.loads(feedback_json) == [
            {"title": "Poste SIG", "decision": "not_interested", "reason": "Trop loin"}
        ]
        assert '"criteria":["Python"]' in prompt
        tool = client.create_session.call_args.kwargs["tools"]["definitions"][0]
        result = tool.handler(
            ToolInvocation(
                arguments={"query": "Python SIG emploi", "purpose": "Find jobs"}
            )
        )
        assert inspect.isawaitable(result)
        assert (await result).result_type == "success"
        return AgentReport(
            summary="Une piste issue de la recherche.",
            recommendations=[
                Recommendation(
                    source_id="S1",
                    reason="Python et SIG",
                    to_verify=["Offre toujours ouverte", "Salaire"],
                )
            ],
        )

    session.send_and_wait_typed.side_effect = simulated_model
    events: list[str] = []
    result = asyncio.run(
        agent.run_agent(
            Config(criteria=["Python"]),
            "fake-secret",
            lambda event, data: events.append(event),
            [
                {
                    "title": "Poste SIG",
                    "decision": "not_interested",
                    "reason": "Trop loin",
                }
            ],
        )
    )
    assert result["search_calls"] == 1
    assert "https://example.org/jobs/1" in str(result["sources"])
    runtime = constructor.call_args.kwargs["runtime"]
    assert constructor.call_args.kwargs["mode"] == "coding-agent"
    assert runtime.base_directory == str(tmp_path / "jobhunter-ai/copilot")
    assert "TAVILY_API_KEY" not in runtime.env
    assert events == [
        "agent.started",
        "search.started",
        "search.completed",
        "agent.completed",
    ]


def test_unexpected_runtime_tool_stops_before_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ensure an unexpected runtime tool stops the agent before model invocation."""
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
    session.__aenter__.return_value = session
    client.get_auth_status.return_value = SimpleNamespace(is_authenticated=True)
    client.create_session.return_value = session
    session.rpc = SimpleNamespace(
        tools=SimpleNamespace(
            initialize_and_validate=AsyncMock(),
            get_current_metadata=AsyncMock(
                return_value=SimpleNamespace(
                    tools=[
                        SimpleNamespace(name="search_jobs"),
                        SimpleNamespace(name="bash"),
                    ]
                )
            ),
        )
    )
    monkeypatch.setattr(agent, "CopilotClient", Mock(return_value=client))

    with pytest.raises(RuntimeError, match="uniquement search_jobs"):
        asyncio.run(
            agent.run_agent(
                Config(criteria=["Python"]), "fake", lambda event, data: None, []
            )
        )
    session.send_and_wait_typed.assert_not_awaited()
