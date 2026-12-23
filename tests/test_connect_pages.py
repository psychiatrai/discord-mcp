"""FastMCP's own pages, as the finished app serves them: our icon and wording, nothing of FastMCP's. These fail if a
FastMCP update changes the markup about.py replaces. Synthetic data only."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from fastmcp import Client

from discord_mcp import config, icon, server
from tests.test_server import FAKE_SECRETS

HOSTED = "https://connectors.psychiatr.ai/discord"
SELF_HOSTED = "https://mcp.example.test/discord"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
HTML = {"accept": "text/html"}
SIGN_IN = {
    "redirect_uri": CALLBACK, "response_type": "code", "state": "synthetic", "scope": "identify guilds",
    "code_challenge": "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU", "code_challenge_method": "S256",
}


@pytest.fixture(params=[HOSTED, SELF_HOSTED])
def base_url(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    from key_value.aio.stores.memory import MemoryStore

    monkeypatch.setenv("DISCORD_MCP_SECRETS_JSON", FAKE_SECRETS)
    monkeypatch.setattr("key_value.aio.stores.dynamodb.DynamoDBStore", lambda **_: MemoryStore())
    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "800000000000000001")
    monkeypatch.setattr(config, "BASE_URL", request.param)
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", frozenset())
    return str(request.param)


def browser(app: Any, base_url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url, headers=HTML)


async def connect_page(client: httpx.AsyncClient, base_url: str) -> httpx.Response:
    """What someone sees after adding the connector to an AI app, before they allow it."""
    registered = await client.post(
        f"{base_url}/register",
        json={"client_name": "Claude", "redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"},
    )
    query = {**SIGN_IN, "client_id": registered.json()["client_id"]}
    return await client.get(f"{base_url}/authorize", params=query, follow_redirects=True)


def assert_only_our_icon(page: str, base_url: str) -> None:
    ours, other = (icon.HOSTED, icon.SELF_HOSTED) if base_url == HOSTED else (icon.SELF_HOSTED, icon.HOSTED)
    assert re.findall(r'<img src="([^"]*)"', page) == [ours.src]
    assert other.src not in page and "fastmcp" not in page.lower()


async def test_connect_page_has_our_icon_and_wording(base_url: str) -> None:
    async with browser(server.create_app(), base_url) as c:
        r = await connect_page(c, base_url)
    assert r.status_code == 200 and int(r.headers["content-length"]) == len(r.content)
    assert_only_our_icon(r.text, base_url)
    tooltip = r.text.split('<span class="tooltip">')[1].split("</span>")[0]
    assert tooltip.startswith("This connector asks you before letting a new app connect.")
    assert re.findall(r'href="([^#"]*)', tooltip) == [
        "https://modelcontextprotocol.io/specification/2025-06-18/basic/security_best_practices"
    ]
    assert r.text.count("Why am I seeing this?") == 1
    # The notices and the form are still there, in this order.
    parts = ["Access needed first", "You're responsible for what your AI", '<form id="consentForm"', 'value="approve"', 'value="deny"']
    assert [r.text.count(p) for p in parts] == [1] * 5
    assert sorted(parts, key=r.text.index) == parts
    assert 'name="csrf_token"' in r.text and 'name="txn_id"' in r.text


async def test_error_pages_have_our_icon(base_url: str) -> None:
    async with browser(server.create_app(), base_url) as c:
        for path, says in (
            (f"/authorize?{urlencode({**SIGN_IN, 'client_id': 'unknown'})}", "was not found"),
            ("/auth/callback", "Missing authorization code"),
            ("/auth/callback?error=access_denied&state=unknown", "Authentication failed"),
            ("/auth/callback?code=x&state=unknown", "Invalid or expired authorization transaction"),
        ):
            r = await c.get(f"{base_url}{path}")
            assert says in r.text and r.status_code == 400, path
            assert_only_our_icon(r.text, base_url)
        r = await c.get(f"{base_url}/consent?txn_id=unknown")
        assert r.status_code == 400 and "fastmcp" not in r.text.lower()


async def test_apps_get_the_icon_from_the_server() -> None:
    for logo in (icon.HOSTED, icon.SELF_HOSTED):
        async with Client(server.build(None, auth=None, logo=logo)) as c:  # type: ignore[arg-type]
            assert c.server_info and c.server_info.icons == [logo]


def test_only_our_own_host_gets_the_logo_and_icons_stay_small() -> None:
    assert icon.icon(HOSTED) is icon.HOSTED
    for url in (SELF_HOSTED, "https://connectors.psychiatr.ai.example.test", ""):
        assert icon.icon(url) is icon.SELF_HOSTED
    # Sent every time an app connects.
    assert all(i.src.startswith("data:image/") and len(i.src) < 10_000 for i in (icon.HOSTED, icon.SELF_HOSTED))
