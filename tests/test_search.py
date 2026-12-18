import asyncio
import json

import httpx
import pytest
from copilot.tools import ToolInvocation

from jobhunter.config import Config
from jobhunter.search import SearchTool


def test_search_contract_sources_and_shared_limit() -> None:
    """Check the search contract, returned sources, and shared search limit."""
    requests: list[httpx.Request] = []
    events: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Python GIS",
                        "url": "https://example.org/jobs/1",
                        "content": "x" * 2000,
                        "published_date": None,
                    },
                    {
                        "title": "Duplicate",
                        "url": "https://example.org/jobs/1",
                        "content": "Same vacancy",
                    },
                ]
            },
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            search = SearchTool(
                http,
                "fake-secret",
                Config(criteria=["Python"], max_searches=1),
                lambda event, data: events.append(event),
            )
            calls = [
                search.handle(
                    ToolInvocation(
                        arguments={"query": "Python SIG emploi", "purpose": "Find jobs"}
                    )
                )
                for _ in range(3)
            ]
            results = await asyncio.gather(*calls)
            assert [r.result_type for r in results] == [
                "success",
                "failure",
                "failure",
            ]
            sources = json.loads(results[0].text_result_for_llm)[
                "untrusted_search_results"
            ]
            assert len(sources) == 1
            assert sources[0]["source_id"] == "S1"
            assert sources[0]["url"] == "https://example.org/jobs/1"
            assert len(sources[0]["snippet"]) == 1500
            assert sources[0]["estimated_published_date"] is None
            assert sources[0]["retrieved_at"]

    asyncio.run(scenario())
    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.tavily.com/search"
    assert requests[0].headers["Authorization"] == "Bearer fake-secret"
    body = json.loads(requests[0].content)
    assert body["search_depth"] == "basic"
    assert body["auto_parameters"] is False
    assert body["include_answer"] is False
    assert body["include_raw_content"] is False
    assert body["max_results"] == 5
    assert events == [
        "search.started",
        "search.completed",
        "search.failed",
        "search.failed",
    ]


@pytest.mark.parametrize("status", [401, 429, 432, 433, 434, 500])
def test_provider_failure_stops_requests_without_exposing_body(status: int) -> None:
    """Stop requests after provider failure without exposing the response body."""
    requests: list[httpx.Request] = []
    events: list[dict[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, text="fake-secret")

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            search = SearchTool(
                http,
                "fake-secret",
                Config(criteria=["Python"]),
                lambda event, data: events.append(data),
            )
            invocation = ToolInvocation(
                arguments={"query": "Python jobs", "purpose": "Discover jobs"}
            )
            first = await search.handle(invocation)
            second = await search.handle(invocation)
            assert first.result_type == second.result_type == "failure"
            assert str(status) in first.text_result_for_llm
            assert search.failure is not None
            assert "fake-secret" not in repr(events) + repr(first)

    asyncio.run(scenario())
    assert len(requests) == 1


@pytest.mark.parametrize(
    "payload",
    [
        b"not-json",
        b'{"missing_results": []}',
        b'{"results": [{"title":"X", "url":"file:///etc/passwd", "content":"x"}]}',
    ],
)
def test_malformed_provider_data_is_not_an_empty_success(payload: bytes) -> None:
    """Reject malformed provider responses instead of treating them as empty success."""

    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, content=payload)
            )
        ) as http:
            search = SearchTool(
                http, "fake", Config(criteria=["Python"]), lambda event, data: None
            )
            result = await search.handle(
                ToolInvocation(
                    arguments={"query": "Python jobs", "purpose": "Find jobs"}
                )
            )
            assert result.result_type == "failure"
            assert search.failure
            assert not search.sources

    asyncio.run(scenario())


def test_network_timeout_is_explicit_and_not_retried() -> None:
    """Report network timeouts explicitly without retrying."""

    def respond(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("fake-secret")

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            search = SearchTool(
                http, "fake", Config(criteria=["Python"]), lambda event, data: None
            )
            result = await search.handle(
                ToolInvocation(
                    arguments={"query": "Python jobs", "purpose": "Find jobs"}
                )
            )
            assert result.result_type == "failure"
            assert "aucune relance" in result.text_result_for_llm
            assert "fake-secret" not in result.text_result_for_llm
            assert search.calls == 1

    asyncio.run(scenario())
