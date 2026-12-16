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
