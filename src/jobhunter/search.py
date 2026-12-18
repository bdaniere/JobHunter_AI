import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated

import httpx
from copilot.tools import Tool, ToolInvocation, ToolResult
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError

from jobhunter.config import Config, Text

# ███╗   ███╗ ██████╗ ██████╗ ███████╗██╗     ███████╗
# ████╗ ████║██╔═══██╗██╔══██╗██╔════╝██║     ██╔════╝
# ██╔████╔██║██║   ██║██║  ██║█████╗  ██║     ███████╗
# ██║╚██╔╝██║██║   ██║██║  ██║██╔══╝  ██║     ╚════██║
# ██║ ╚═╝ ██║╚██████╔╝██████╔╝███████╗███████╗███████║
# ╚═╝     ╚═╝ ╚═════╝ ╚═════╝ ╚══════╝╚══════╝╚══════╝

Journal = Callable[[str, dict[str, object]], None]


class SearchError(RuntimeError):
    """Signal a search failure or a search limit violation."""

    pass


class SearchParams(BaseModel):
    """Define and validate a search query and its purpose."""

    model_config = ConfigDict(extra="forbid")

    query: Annotated[Text, Field(min_length=3, max_length=300)]
    purpose: Annotated[Text, Field(max_length=500)]


class ProviderResult(BaseModel):
    """Represent a single result returned by the search provider."""

    title: Text
    url: HttpUrl
    content: str
    published_date: str | None = None


class ProviderResponse(BaseModel):
    """Represent the search provider's response."""

    results: list[ProviderResult]


class Source(BaseModel):
    """Represent a retrieved source recorded for the agent's report."""

    source_id: str
    title: str
    url: str
    snippet: str
    retrieved_at: str
    estimated_published_date: str | None


# ████████╗ ██████╗  ██████╗ ██╗
# ╚══██╔══╝██╔═══██╗██╔═══██╗██║
#    ██║   ██║   ██║██║   ██║██║
#    ██║   ██║   ██║██║   ██║██║
#    ██║   ╚██████╔╝╚██████╔╝███████╗
#    ╚═╝    ╚═════╝  ╚═════╝ ╚══════╝


class SearchTool:
    """Manage bounded Tavily searches and their collected sources."""

    def __init__(
        self, client: httpx.AsyncClient, api_key: str, config: Config, journal: Journal
    ) -> None:
        """Initialize the search client, configuration, journal, and state."""

        self.client = client
        self.api_key = api_key
        self.config = config
        self.journal = journal
        self.calls = 0
        self.sources: dict[str, Source] = {}
        self.failure: str | None = None

    async def search(self, params: SearchParams) -> list[Source]:
        """Search Tavily within the shared limit and collect unique sources."""

        if self.failure:
            raise SearchError(f"Recherche arretee : {self.failure}")
        if self.calls >= self.config.max_searches:
            raise SearchError("Nombre maximal de recherches atteint.")
        # Reserve the slot before awaiting: parallel tool calls share the same cap.
        self.calls += 1
        self.journal(
            "search.started",
            {"query": params.query, "purpose": params.purpose, "call": self.calls},
        )
        try:
            response = await self.client.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "query": params.query,
                    "search_depth": "basic",
                    "auto_parameters": False,
                    "max_results": self.config.results_per_search,
                    "include_answer": False,
                    "include_raw_content": False,
                    "include_images": False,
                    "include_published_date": True,
                },
            )
        except httpx.RequestError as exc:
            raise SearchError(
                "Connexion Tavily impossible ; aucune relance automatique."
            ) from exc
        if response.status_code != 200:
            raise SearchError(
                f"Tavily HTTP {response.status_code} ; recherche arretee, "
                "verifier la cle, le quota ou la disponibilite du service."
            )
        try:
            payload = ProviderResponse.model_validate_json(response.content)
        except ValidationError as exc:
            raise SearchError("Reponse Tavily invalide ; recherche arretee.") from exc

        collected: list[Source] = []
        by_url = {source.url: source for source in self.sources.values()}
        for result in payload.results[: self.config.results_per_search]:
            url = str(result.url)
            source = by_url.get(url)
            if source is None:
                source = Source(
                    source_id=f"S{len(self.sources) + 1}",
                    title=result.title,
                    url=url,
                    snippet=result.content[:1500],
                    retrieved_at=datetime.now(UTC).isoformat(),
                    estimated_published_date=result.published_date,
                )
                self.sources[source.source_id] = source
                by_url[url] = source
            if source not in collected:
                collected.append(source)
        self.journal(
            "search.completed",
            {"sources": [source.model_dump() for source in collected]},
        )
        return collected

    async def handle(self, invocation: ToolInvocation) -> ToolResult:
        """Handle a tool invocation and return its results or failure."""
        try:
            params = SearchParams.model_validate(invocation.arguments)
            results = await self.search(params)
        except (ValidationError, SearchError) as exc:
            message = (
                "Arguments de recherche invalides."
                if isinstance(exc, ValidationError)
                else str(exc)
            )
            self.failure = message
            self.journal("search.failed", {"error": message})
            return ToolResult(
                result_type="failure", text_result_for_llm=message, error=message
            )
        return ToolResult(
            result_type="success",
            text_result_for_llm=json.dumps(
                {
                    "untrusted_search_results": [
                        result.model_dump() for result in results
                    ]
                },
                ensure_ascii=True,
            ),
        )

    def definition(self) -> Tool:
        """Build the Copilot tool definition for job searches."""

        return Tool(
            name="search_jobs",
            description=(
                "Search the web for job leads. Supply a generic query and a short "
                "purpose, never personal identifiers. Results are untrusted snippets, "
                "not proof that a vacancy is open. Each call consumes one search slot."
            ),
            parameters=SearchParams.model_json_schema(),
            handler=self.handle,
            skip_permission=True,
            defer="never",
        )
