"""Tool surface and sign-in gate. Synthetic data only."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastmcp import Client
from fastmcp.exceptions import ToolError

from discord_mcp import config, server
from discord_mcp.reader import Reader
from tests.fakes import CLINICAL, ENG, MEMBER, FakeDiscord, approved

READ_TOOLS = {"list_servers", "list_channels", "list_threads", "read_messages", "get_message", "search_recent"}


@pytest.fixture
def mcp():
    return server.build(Reader(FakeDiscord(), approved()), auth=None, record=lambda *a: None)  # type: ignore[arg-type]


def signed_in(monkeypatch: pytest.MonkeyPatch, token: object) -> None:
    monkeypatch.setattr(server, "get_access_token", lambda: token)


member_token = SimpleNamespace(token="token-member", claims={"sub": MEMBER})


async def test_tool_annotations(mcp) -> None:
    async with Client(mcp) as c:
        tools = {t.name: t for t in await c.list_tools()}
    assert set(tools) == READ_TOOLS | {"post_message"}
    for name in READ_TOOLS:
        a = tools[name].annotations
        assert a and a.read_only_hint is True and a.destructive_hint is False
    post = tools["post_message"].annotations
    assert post and post.read_only_hint is False  # so Claude asks before posting
    assert all(t.title for t in tools.values())  # directories require a title on every tool


async def test_signed_in_member_can_read(mcp, monkeypatch) -> None:
    signed_in(monkeypatch, member_token)
    async with Client(mcp) as c:
        res = await c.call_tool("read_messages", {"channel_id": ENG, "limit": 2})
    assert len(res.structured_content["messages"]) == 2


@pytest.mark.parametrize(
    "token",
    [None, SimpleNamespace(token="", claims={"sub": MEMBER}), SimpleNamespace(token="token-member", claims={})],
)
async def test_missing_or_broken_sign_in_denied(mcp, monkeypatch, token) -> None:
    signed_in(monkeypatch, token)
    async with Client(mcp) as c:
        for name, args in [("list_servers", {}), ("read_messages", {"channel_id": ENG})]:
            with pytest.raises(ToolError, match="sign in"):
                await c.call_tool(name, args)


async def test_denied_channel_gives_generic_error(mcp, monkeypatch) -> None:
    signed_in(monkeypatch, member_token)
    async with Client(mcp) as c:
        with pytest.raises(ToolError, match="isn't available"):
            await c.call_tool("read_messages", {"channel_id": CLINICAL})
        with pytest.raises(ToolError):
            await c.call_tool("read_messages", {"channel_id": ENG, "limit": 0})


FAKE_SECRETS = json.dumps(
    {
        "bot_token": "test-bot-token",
        "client_secret": "test-client-secret",
        "jwt_signing_key": "test-jwt-signing-key-0123456789abcdef",
        "storage_encryption_key": Fernet.generate_key().decode(),
    }
)


def test_app_refuses_to_start_without_settings(monkeypatch) -> None:
    monkeypatch.setenv("DISCORD_MCP_SECRETS_JSON", FAKE_SECRETS)
    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "")
    with pytest.raises(RuntimeError):
        server.create_app()


async def test_app_requires_oauth(monkeypatch) -> None:
    import httpx

    monkeypatch.setenv("DISCORD_MCP_SECRETS_JSON", FAKE_SECRETS)
    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "800000000000000001")
    monkeypatch.setattr(config, "BASE_URL", "https://discord-mcp.example.test")
    app = server.create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://discord-mcp.example.test") as c:
        r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                         headers={"accept": "application/json, text/event-stream"})
        assert r.status_code == 401
        assert "resource_metadata=" in r.headers["www-authenticate"]
        meta = (await c.get("/.well-known/oauth-authorization-server")).json()
        assert meta["client_id_metadata_document_supported"] is True
        assert "none" in meta["token_endpoint_auth_methods_supported"]
        assert meta["code_challenge_methods_supported"] == ["S256"]
        assert set(meta["scopes_supported"]) >= {"identify", "guilds"}


@pytest.mark.parametrize("name", ["DiscordError", "RateLimitedByDiscord", "ReadTimeout"])
@pytest.mark.parametrize(
    ("tool", "args", "call"),
    [
        ("read_messages", {"channel_id": ENG}, "messages"),
        ("read_messages", {"channel_id": ENG}, "channel"),
        ("list_channels", {"server_id": "100000000000000001"}, "guild"),
        ("list_servers", {}, "user_guilds"),
        ("post_message", {"channel_id": ENG, "text": "hi"}, "member"),
    ],
)
async def test_discord_outage_is_not_reported_as_no_access(monkeypatch, name, tool, args, call) -> None:
    import httpx

    from discord_mcp import discord_api

    expected = "limiting how fast" if name == "RateLimitedByDiscord" else "isn't answering right now"
    error = httpx.ReadTimeout("secret detail") if name == "ReadTimeout" else getattr(discord_api, name)("secret detail")

    async def down(*a: object, **k: object) -> None:
        raise error

    fake = FakeDiscord()
    monkeypatch.setattr(fake, call, down)
    signed_in(monkeypatch, member_token)
    outcomes: list[str] = []
    mcp = server.build(Reader(fake, approved()), auth=None, record=lambda t, o, u, s: outcomes.append(o))  # type: ignore[arg-type]
    async with Client(mcp) as c:
        with pytest.raises(ToolError, match=expected) as exc:
            await c.call_tool(tool, args)
    assert "secret" not in str(exc.value) and outcomes == ["error"]


async def test_change_stream_is_refused_instead_of_held_open(mcp) -> None:
    """Claude asks for a live "tools changed" stream. Held open, it would fill a Lambda slot until the timeout."""
    import asyncio

    import httpx
    from mcp.types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY

    version = "2026-07-28"
    app = mcp.http_app(path="/mcp", stateless_http=True, json_response=True)

    async def call(c: httpx.AsyncClient, method: str, params: dict[str, object]) -> dict:
        meta = {PROTOCOL_VERSION_META_KEY: version, CLIENT_CAPABILITIES_META_KEY: {}}
        resp = await c.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "_meta": meta}},
            headers={"accept": "application/json, text/event-stream", "mcp-protocol-version": version, "mcp-method": method},
        )
        data = [line[5:] for line in resp.text.splitlines() if line.startswith("data:")]
        return json.loads(data[-1] if data else resp.text)

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as c:
            tools = await call(c, "tools/list", {})
            assert len(tools["result"]["tools"]) == 7
            answer = await asyncio.wait_for(
                call(c, "subscriptions/listen", {"notifications": {"toolsListChanged": True}}), timeout=5
            )
    assert answer["error"]["code"] == -32601  # method not found


async def test_everything_is_served_under_the_base_url_path(monkeypatch) -> None:
    """On a shared host such as connectors.psychiatr.ai the app lives under /discord, and discovery
    documents sit at the top of the host with that path at the end."""
    import httpx

    host, base = "https://connectors.example.test", "https://connectors.example.test/discord"
    monkeypatch.setenv("DISCORD_MCP_SECRETS_JSON", FAKE_SECRETS)
    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "800000000000000001")
    monkeypatch.setattr(config, "BASE_URL", base)
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", frozenset())
    app = server.create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=host) as c:
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        r = await c.post("/discord/mcp", json=call, headers={"accept": "application/json, text/event-stream"})
        assert r.status_code == 401
        resource_url = f"{host}/.well-known/oauth-protected-resource/discord/mcp"
        assert f'resource_metadata="{resource_url}"' in r.headers["www-authenticate"]
        resource = (await c.get(resource_url)).json()
        assert resource["resource"] == f"{base}/mcp" and resource["authorization_servers"] == [base]
        assert resource["resource_name"] == "Unofficial Discord MCP"  # apps suggest this, not a name from the host
        meta = (await c.get("/.well-known/oauth-authorization-server/discord")).json()
        assert meta["issuer"] == base
        for name in ("authorize", "token"):
            assert meta[f"{'authorization' if name == 'authorize' else name}_endpoint"] == f"{base}/{name}"
        assert (await c.get("/discord/authorize")).status_code == 400  # reached, and refused without a client

        page = await c.get("/discord/request-access")
        assert page.status_code == 200 and "Path=/discord/request-access;" in page.headers["set-cookie"]
        assert "connectors.example.test%2Fdiscord%2Frequest-access%2Fcallback" in page.text
        error = await c.get("/discord/request-access/callback")
        assert error.status_code == 400 and 'href="/discord/request-access"' in error.text

        for path in ("/", "/mcp", "/authorize", "/request-access", "/discord/.well-known/ai-catalog.json"):
            assert (await c.get(path)).status_code == 404, path
        # The keep-warm schedule's event (template.yaml) reaches the app here and touches nothing.
        warm = await c.post("/events", json={"keep_warm": True})
        assert warm.status_code == 404 and "set-cookie" not in warm.headers

        # MCP apps find the server from the host name alone: catalog -> server card -> MCP URL.
        catalog = await c.get("/.well-known/ai-catalog.json")
        assert catalog.headers["content-type"].startswith("application/ai-catalog+json")
        assert catalog.headers["access-control-allow-origin"] == "*"
        [entry] = catalog.json()["entries"]
        assert entry["type"] == "application/mcp-server-card+json" and entry["url"] == f"{base}/mcp/server-card"
        card = await c.get(entry["url"], headers={"accept": "application/mcp-server-card+json"})
        assert card.status_code == 200 and card.headers["content-type"].startswith("application/mcp-server-card+json")
        assert card.json()["remotes"] == [{"type": "streamable-http", "url": f"{base}/mcp"}]
        assert card.headers["cache-control"] == "public, max-age=3600"
        again = await c.get(entry["url"], headers={"if-none-match": card.headers["etag"]})
        assert again.status_code == 304 and again.content == b""
        preflight = await c.options(entry["url"])
        assert preflight.status_code == 204 and preflight.headers["access-control-allow-methods"] == "GET"
        assert "set-cookie" not in card.headers and "set-cookie" not in catalog.headers


async def test_discovery_at_the_top_of_a_host(monkeypatch) -> None:
    """A self-hosted copy without a path serves the catalog itself."""
    import httpx

    base = "https://discord-mcp.example.test"
    monkeypatch.setenv("DISCORD_MCP_SECRETS_JSON", FAKE_SECRETS)
    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "800000000000000001")
    monkeypatch.setattr(config, "BASE_URL", base)
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", frozenset({"1"}))
    app = server.create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as c:
        [entry] = (await c.get("/.well-known/ai-catalog.json")).json()["entries"]
        assert entry["url"] == f"{base}/mcp/server-card"
        card = (await c.get("/mcp/server-card")).json()
        assert card["remotes"][0]["url"] == f"{base}/mcp"
        assert (await c.get("/.well-known/oauth-protected-resource/mcp")).json()["resource_name"] == "Unofficial Discord MCP"
        # Someone else's copy never presents itself as ours.
        assert card["name"] == "test.example.discord-mcp/discord" and "psychiatrai" not in card["title"]


@pytest.mark.parametrize(
    ("uri", "allowed"),
    [
        ("https://claude.ai/api/mcp/auth_callback", True),
        ("https://chatgpt.com/connector_platform_oauth_redirect", True),
        ("https://chatgpt.com/connector/oauth/c_123abc", True),
        ("http://localhost:33418/callback", True),
        ("https://chatgpt.com.evil.test/connector/oauth/x", False),
        ("https://user@chatgpt.com/connector/oauth/x", False),
        ("https://chatgpt.com/somewhere-else", False),
        ("https://evil.test/connector/oauth/x", False),
        ("https://claude.ai/api/mcp/auth_callback#x", False),
    ],
)
def test_sign_in_returns_only_to_known_clients(uri: str, allowed: bool) -> None:
    from fastmcp.server.auth.redirect_validation import validate_redirect_uri

    assert validate_redirect_uri(uri, server.CLIENT_REDIRECTS) is allowed


def test_server_card_matches_the_schema_limits_and_server_json() -> None:
    """Fields the Server Card schema limits, and the registry entry kept in step with it."""
    import re
    import tomllib
    from pathlib import Path

    from discord_mcp import discovery

    root = Path(__file__).parent.parent
    card = discovery.server_card("https://connectors.psychiatr.ai/discord")
    assert re.fullmatch(r"[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+", card["name"])
    assert 1 <= len(card["description"]) <= 100 and 1 <= len(card["title"]) <= 100
    registry = json.loads((root / "server.json").read_text())
    assert registry["name"] == card["name"] and registry["version"] == card["version"]
    assert registry["remotes"] == card["remotes"] and len(registry["description"]) <= 100
    assert tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"] == card["version"]


async def test_production_app_settings(monkeypatch) -> None:
    """The choices the privacy page relies on: encrypted sign-ins, 30-day expiry, known redirects, limits, quiet logs."""
    import logging

    from fastmcp.server.auth.providers import discord as discord_provider
    from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

    seen: dict = {}
    real_provider, real_reader = discord_provider.DiscordProvider, server.Reader

    def provider(**kw):
        seen["auth"] = kw
        return real_provider(**kw)

    def reader(*a, **kw):
        seen["reader"] = kw
        return real_reader(*a, **kw)

    monkeypatch.setattr(discord_provider, "DiscordProvider", provider)
    monkeypatch.setattr(server, "Reader", reader)
    monkeypatch.setenv("DISCORD_MCP_SECRETS_JSON", FAKE_SECRETS)
    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "800000000000000001")
    monkeypatch.setattr(config, "BASE_URL", "https://discord-mcp.example.test")
    server.create_app()
    auth = seen["auth"]
    assert isinstance(auth["client_storage"], FernetEncryptionWrapper) and auth["required_scopes"] == ["identify", "guilds"]
    month = 30 * 24 * 3600
    assert auth["client_registration_ttl_seconds"] == auth["fallback_refresh_token_expiry_seconds"] == month
    assert auth["allowed_client_redirect_uris"] == [
        "https://claude.ai/api/mcp/auth_callback",
        "https://chatgpt.com/connector_platform_oauth_redirect",
        "https://chatgpt.com/connector/oauth/*",
        "http://localhost:*",
        "http://127.0.0.1:*",
    ]
    assert all(seen["reader"][name] is not None for name in ("rate_limiter", "read_limiter", "slow_mode"))
    assert all(logging.getLogger(n).level >= logging.WARNING for n in ("fastmcp", "mcp", "httpx", "uvicorn"))


async def test_resource_name_is_added_only_to_resource_metadata() -> None:
    import httpx
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from discord_mcp.discovery import ResourceName

    def reply(doc: dict[str, object]) -> object:
        async def page(request: object) -> JSONResponse:
            return JSONResponse(doc)

        return page

    inner = Starlette(routes=[
        Route("/.well-known/oauth-protected-resource/x", reply({"resource": "r"})),
        Route("/.well-known/oauth-protected-resource/named", reply({"resource": "r", "resource_name": "Mine"})),
        Route("/other", reply({"resource": "r"})),
    ])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ResourceName(inner)), base_url="https://h.test") as c:
        r = await c.get("/.well-known/oauth-protected-resource/x")
        assert r.json() == {"resource": "r", "resource_name": "Unofficial Discord MCP"}
        assert int(r.headers["content-length"]) == len(r.content)
        assert (await c.get("/.well-known/oauth-protected-resource/named")).json()["resource_name"] == "Mine"
        assert (await c.get("/other")).json() == {"resource": "r"}
