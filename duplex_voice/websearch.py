"""Web search for the model that thinks: Amazon Bedrock AgentCore's Web Search API.

Nothing to set up on the AWS side: the search tool is AWS's own, and a signed-in
principal with ``bedrock-agentcore:InvokeWebSearch`` may call it. Billed per query.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

TOOL = {
    "name": "web_search",
    "description": "Web を検索して、上位の結果（題名、URL、本文の抜粋）を得る。新しい出来事、製品、数値など、確かでないことを確かめるのに使う。",
    "input_schema": {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "検索語。200字まで。"}},
        "required": ["query"],
    },
}
EXTRACT = 1200  # characters of each page handed to the model

_where: tuple[str, str | None] | None = None  # (region, profile); None: no web search
_client = None
_expires: datetime | None = None


def enable(region: str, profile: str | None) -> None:
    global _where
    _where = (region, profile)


def enabled() -> bool:
    return _where is not None


def _agentcore():
    """A client on what the AWS CLI would sign with, asked again shortly before that runs out."""
    global _client, _expires
    import boto3

    region, profile = _where
    now = datetime.now(timezone.utc)
    if _client is None or (_expires and now > _expires - timedelta(minutes=5)):
        from .aws import exported as export

        exported = export(profile)
        _expires = datetime.fromisoformat(exported["Expiration"]) if exported.get("Expiration") else None
        _client = boto3.client(
            "bedrock-agentcore", region_name=region, aws_access_key_id=exported["AccessKeyId"],
            aws_secret_access_key=exported["SecretAccessKey"], aws_session_token=exported.get("SessionToken"),
        )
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
