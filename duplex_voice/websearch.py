"""Web search for the model that thinks: Amazon Bedrock AgentCore's Web Search API.

Nothing to set up on the AWS side: the search tool is AWS's own, and a signed-in
principal with ``bedrock-agentcore:InvokeWebSearch`` may call it. Billed per query.
"""

from __future__ import annotations

import asyncio

from strands import tool
from strands.types.tools import ToolContext

SEARCHES = 2  # for one answer, as the expert's prompt says
EXTRACT = 1200  # characters of each page handed to the model

_where: tuple[str, str | None] | None = None  # (region, profile); None: no web search
_client = None


def enable(region: str, profile: str | None) -> None:
    global _where
    _where = (region, profile)


def enabled() -> bool:
    return _where is not None


def _agentcore():
    """A client on the profile's session, which renews what it signs with by itself."""
    global _client
    from .aws import session

    if _client is None:
        if _where is None:
            raise RuntimeError("web search was not set up")
        region, profile = _where
        _client = session(profile).client("bedrock-agentcore", region_name=region)
    return _client


def _search(query: str, count: int) -> str:
    found = _agentcore().invoke_web_search(webSearchId="web-search.v1", searchQuery=query[:200], maxResults=count)
    parts = []
    for result in found.get("results", []):
        published = f"（{result['publishedAt']:%Y-%m-%d}）" if result.get("publishedAt") else ""
        parts.append(f"## {result.get('title', '')}{published}\n{result.get('url', '')}\n{result['text'][:EXTRACT]}")
    return "\n\n".join(parts) or "結果なし"


async def search(query: str, count: int = 5) -> str:
    """The top results as text; an error is told to the model rather than raised."""
    try:
        return await asyncio.get_running_loop().run_in_executor(None, _search, query, count)
    except Exception as error:  # noqa: BLE001
        return f"検索できなかった: {error}"


@tool(context=True)
async def web_search(query: str, tool_context: ToolContext) -> str:
    """Web を検索して、上位の結果（題名、URL、本文の抜粋）を得る。新しい出来事、製品、数値など、確かでないことを確かめるのに使う。

    Args:
        query: 検索語。200字まで。
    """
    state = tool_context.invocation_state  # the expert's, for this answer: the searches left of it, and how to say what is done
    if state["searches"] <= 0:  # asked for at once, they count each
        return "検索はここまで。いま分かっていることで答える。"
    state["searches"] -= 1
    state["note"](f"Web を検索: {query}")
    return await search(query)
