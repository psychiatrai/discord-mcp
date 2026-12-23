"""Public pages that let MCP apps find this server before connecting (MCP Server Cards, SEP-2127).

- `<server URL>/server-card` describes the server and where to connect.
- `/.well-known/ai-catalog.json`, at the top of the host, points to that card.

Both are fixed, public and hold no user data, so any site may read them (CORS *) and caches may keep them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlsplit

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from discord_mcp.config import HOSTED_HOST, url_path

VERSION = "0.2.0"  # keep in step with pyproject.toml and server.json
NAME = "io.github.psychiatrai/discord-mcp"  # our hosted copy's name in the MCP Registry
TITLE = "Unofficial Discord MCP (by psychiatrai)"
SELF_HOSTED_TITLE = "Unofficial Discord MCP"
# A card's description is at most 100 characters. Ours says to ask for access first; whether that's needed on a
# self-hosted copy is up to whoever runs it.
DESCRIPTION = "Read and post in Discord from AI apps. A server admin must request access before it works."
SELF_HOSTED_DESCRIPTION = "Read Discord channels you can see, and post where admins allow it. Sign in with Discord."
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


def _host(base_url: str) -> str:
    return urlsplit(base_url).hostname or ""


def server_card(base_url: str) -> dict[str, Any]:
    """Our hosted copy uses its registry name. A self-hosted copy is named after its own host (reverse DNS),
    so it never claims to be ours."""
    host = _host(base_url)
    hosted = host == HOSTED_HOST
    return {
        "$schema": CARD_SCHEMA,
        "name": NAME if hosted else ".".join(reversed(host.split("."))) + "/discord",
        "version": VERSION,
        "title": TITLE if hosted else SELF_HOSTED_TITLE,
        "description": DESCRIPTION if hosted else SELF_HOSTED_DESCRIPTION,
        "websiteUrl": REPOSITORY,
        "repository": {"url": REPOSITORY, "source": "github"},
        "remotes": [{"type": "streamable-http", "url": f"{base_url}/mcp"}],
    }


def ai_catalog(base_url: str) -> dict[str, Any]:
    host = _host(base_url)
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


RESOURCE_NAME = "Unofficial Discord MCP"
PROTECTED_RESOURCE_PREFIX = "/.well-known/oauth-protected-resource"


class ResourceName:
    """Adds a human-readable `resource_name` (RFC 9728) to the protected-resource metadata, which FastMCP's
    OAuth proxy leaves out. Apps that read it can suggest that name for the connector's name instead of
    guessing one from the host name."""

    def __init__(self, app: ASGIApp, name: str = RESOURCE_NAME) -> None:
        self._app = app
        self._name = name

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(PROTECTED_RESOURCE_PREFIX):
            await self._app(scope, receive, send)
            return
        start: Message | None = None
        body = bytearray()

        async def named(message: Message) -> None:
            nonlocal start
            if message["type"] == "http.response.start":
                start = message
                return
            if message["type"] != "http.response.body" or start is None:
                await send(message)
                return
            body.extend(message.get("body", b""))
            if message.get("more_body"):
                return
            out = bytes(body)
            headers = MutableHeaders(raw=list(start["headers"]))
            if start["status"] == 200 and headers.get("content-type", "").startswith("application/json"):
                try:
                    document = json.loads(out)
                except ValueError:
                    document = None
                if isinstance(document, dict) and "resource_name" not in document:
                    document["resource_name"] = self._name
                    out = json.dumps(document, separators=(",", ":")).encode()
                    headers["content-length"] = str(len(out))
            await send({**start, "headers": headers.raw})
            await send({"type": "http.response.body", "body": out})

        await self._app(scope, receive, named)
