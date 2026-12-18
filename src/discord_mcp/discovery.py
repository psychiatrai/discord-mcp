"""Public pages that let MCP apps find this server before connecting (MCP Server Cards, SEP-2127).

- `<server URL>/server-card` describes the server and where to connect.
- `/.well-known/ai-catalog.json`, at the top of the host, points to that card.

Both are fixed, public and hold no user data, so any site may read them (CORS *) and caches may keep them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from discord_mcp.config import url_path

VERSION = "0.2.0"  # keep in step with pyproject.toml and server.json
NAME = "io.github.psychiatrai/discord-mcp"
TITLE = "Discord connector (unofficial, by psychiatrai)"
# A card's description is at most 100 characters.
DESCRIPTION = "Read Discord channels you can see, and post where admins allow it. Sign in with Discord."
REPOSITORY = "https://github.com/psychiatrai/discord-mcp"
CARD_TYPE = "application/mcp-server-card+json"
CATALOG_TYPE = "application/ai-catalog+json"
CATALOG_PATH = "/.well-known/ai-catalog.json"
CARD_SCHEMA = "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"

CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET",
    "Access-Control-Allow-Headers": "Content-Type, If-None-Match",
    "Access-Control-Expose-Headers": "ETag",
}


def server_card(base_url: str) -> dict[str, Any]:
    return {
        "$schema": CARD_SCHEMA,
        "name": NAME,
        "version": VERSION,
        "title": TITLE,
        "description": DESCRIPTION,
        "websiteUrl": REPOSITORY,
        "repository": {"url": REPOSITORY, "source": "github"},
        "remotes": [{"type": "streamable-http", "url": f"{base_url}/mcp"}],
    }


def ai_catalog(base_url: str) -> dict[str, Any]:
    host = base_url.split("://", 1)[-1].split("/", 1)[0]
    return {
        "specVersion": "1.0",
        "entries": [
            {"identifier": f"urn:air:{host}:mcp:discord", "type": CARD_TYPE, "url": f"{base_url}/mcp/server-card"}
        ],
    }


def _page(document: dict[str, Any], media_type: str) -> Any:
    body = json.dumps(document, separators=(",", ":")).encode()
    etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
    headers = {**CORS, "Cache-Control": "public, max-age=3600", "ETag": etag}

    async def page(request: Request) -> Response:
        if request.method == "OPTIONS":
            return Response(status_code=204, headers={**CORS, "Access-Control-Max-Age": "86400"})
        if etag in request.headers.get("if-none-match", ""):
            return Response(status_code=304, headers=headers)
        return Response(body, media_type=media_type, headers=headers)

    return page


def card_page(base_url: str) -> Any:
    return _page(server_card(base_url), CARD_TYPE)


def catalog_page(base_url: str) -> Any:
    return _page(ai_catalog(base_url), CATALOG_TYPE)


def register(mcp: Any, base_url: str) -> None:
    """The card, next to the MCP endpoint. Also the catalog, when the server sits at the top of its host."""
    mcp.custom_route("/mcp/server-card", methods=["GET", "OPTIONS"])(card_page(base_url))
    if not url_path(base_url):
        mcp.custom_route(CATALOG_PATH, methods=["GET", "OPTIONS"])(catalog_page(base_url))


def catalog_route(base_url: str) -> Route:
    """The catalog at the top of the host, for a server served under a path such as /discord."""
    return Route(CATALOG_PATH, catalog_page(base_url), methods=["GET", "OPTIONS"])
