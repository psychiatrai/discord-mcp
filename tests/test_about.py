"""The note saying who runs the connector, on every page and in the server's description."""

from __future__ import annotations

import httpx
import pytest
from fastmcp import Client
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from discord_mcp import config, server
from discord_mcp.about import AboutNote
from tests.test_server import FAKE_SECRETS

HOSTED = "https://connectors.psychiatr.ai/discord"
ACCESS = config.access_note(HOSTED, by_request=True)


def test_only_our_own_host_says_psychiatrai_runs_it() -> None:
    assert config.about(HOSTED) == config.about(f"{HOSTED}/admin") == config.HOSTED_ABOUT
    assert "not part of the psychiatrai mental-health platform" in config.HOSTED_ABOUT
    for url in ("https://example.test/discord", "https://connectors.psychiatr.ai.example.test", ""):
        assert config.about(url) == config.SELF_HOSTED_ABOUT and "psychiatrai" not in config.about(url)


async def test_note_goes_on_html_only_and_keeps_the_length_right() -> None:
    async def page(request: object) -> HTMLResponse:
        return HTMLResponse("<html><body>hi</body></html>", status_code=403, headers={"x-kept": "1"})

    async def streamed(request: object) -> StreamingResponse:
        return StreamingResponse(iter(["<html><body>a", "b</bo", "dy></html>"]), media_type="text/html")

    async def data(request: object) -> JSONResponse:
        return JSONResponse({"text": "</body>"})

    app = Starlette(
        routes=[Route("/page", page), Route("/streamed", streamed), Route("/data", data)],
        middleware=[Middleware(AboutNote, text="Run by <us>")],
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.test") as c:
        r = await c.get("/page")
        assert r.status_code == 403 and r.headers["x-kept"] == "1"
        assert "hi<style>body{flex-direction:column}</style><footer" in r.text and "Run by &lt;us&gt;</footer></body></html>" in r.text
        assert int(r.headers["content-length"]) == len(r.content)
        assert "ab<style>" in (await c.get("/streamed")).text
        assert (await c.get("/data")).json() == {"text": "</body>"}


async def test_every_public_page_and_the_description_carry_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_MCP_SECRETS_JSON", FAKE_SECRETS)
    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "800000000000000001")
    monkeypatch.setattr(config, "BASE_URL", HOSTED)
    monkeypatch.setattr(config, "ALLOWED_GUILD_IDS", frozenset())
    app = server.create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://connectors.psychiatr.ai"
    ) as c:
        for path in (
            "/discord/request-access",
            "/discord/request-access/callback",
            "/discord/consent",  # FastMCP's own pages; without a sign-in to look up, so the database isn't called
            "/discord/auth/callback",
        ):
            r = await c.get(path, headers={"accept": "text/html"})
            assert r.headers["content-type"].startswith("text/html"), path
            assert config.HOSTED_ABOUT in r.text, path


async def test_server_description_and_instructions_carry_it() -> None:
    mcp = server.build(None, auth=None, about=config.HOSTED_ABOUT, access=ACCESS)  # type: ignore[arg-type]
    async with Client(mcp) as c:
        assert c.server_info and c.server_info.description == f"{ACCESS} {config.HOSTED_ABOUT}"
        assert c.instructions and c.instructions.startswith(ACCESS) and config.HOSTED_ABOUT in c.instructions


async def test_people_are_told_they_are_responsible_before_they_connect() -> None:
    """On FastMCP's real page, above the Allow button, once, and on no other page."""
    from fastmcp.server.auth.oauth_proxy.ui import create_consent_html

    html = create_consent_html("test-client", "https://claude.ai/api/mcp/auth_callback", ["identify"], "t", "c", client_name="Claude")

    async def page(request: object) -> HTMLResponse:
        return HTMLResponse(html)

    app = Starlette(
        routes=[Route("/discord/consent", page), Route("/discord/other", page)], middleware=[Middleware(AboutNote, text="x", access=ACCESS)]
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.test") as c:
        r = await c.get("/discord/consent")
        assert r.text.count("You're responsible for what your AI assistant reads on your account.") == 1
        assert r.text.index("responsible for what your AI assistant reads") < r.text.index("Allow Access</button>")
        link = f'<a href="{HOSTED}/request-access" target="_blank"'
        assert r.text.count("Access needed first") == r.text.count(link) == 1
        assert r.text.index(link) < r.text.index("Allow Access</button>")
        assert "https://www.anthropic.com/legal/aup" in r.text and int(r.headers["content-length"]) == len(r.content)
        other = (await c.get("/discord/other")).text
        assert "responsible for what your AI assistant reads" not in other and "Access needed first" not in other


def test_access_note_points_to_the_page_only_where_there_is_one() -> None:
    assert f"{HOSTED}/request-access" in ACCESS and "isn't enough" in ACCESS
    fixed = config.access_note("https://example.test", by_request=False)
    assert "request-access" not in fixed and "example.test" not in fixed


def test_every_listing_says_to_request_access_first() -> None:
    import json
    from pathlib import Path

    from discord_mcp import discovery

    root = Path(__file__).parent.parent
    card = discovery.server_card(HOSTED)
    assert "must request access" in card["description"]
    assert json.loads((root / "server.json").read_text())["description"] == card["description"]
    assert "request access" not in discovery.server_card("https://example.test")["description"]
    readme = (root / "README.md").read_text()
    assert readme.index("Ask for access before you connect") < readme.index("https://connectors.psychiatr.ai/discord/mcp")
