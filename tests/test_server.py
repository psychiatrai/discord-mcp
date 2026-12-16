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

    error = httpx.ReadTimeout("secret detail") if name == "ReadTimeout" else getattr(discord_api, name)("secret detail")

    async def down(*a: object, **k: object) -> None:
        raise error

    fake = FakeDiscord()
    monkeypatch.setattr(fake, call, down)
    signed_in(monkeypatch, member_token)
    outcomes: list[str] = []
    mcp = server.build(Reader(fake, approved()), auth=None, record=lambda t, o, u, s: outcomes.append(o))  # type: ignore[arg-type]
    async with Client(mcp) as c:
        with pytest.raises(ToolError, match="isn't answering right now") as exc:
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

        for path in ("/", "/mcp", "/authorize", "/request-access"):
            assert (await c.get(path)).status_code == 404, path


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
        "https://claude.ai/api/mcp/auth_callback", "http://localhost:*", "http://127.0.0.1:*",
    ]
    assert all(seen["reader"][name] is not None for name in ("rate_limiter", "read_limiter", "slow_mode"))
    assert all(logging.getLogger(n).level >= logging.WARNING for n in ("fastmcp", "mcp", "httpx", "uvicorn"))
