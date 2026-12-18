"""The CloudFront function in template.yaml: only our own paths and cookies get through. Runs it with Node."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest

NODE = shutil.which("node")
TEMPLATE = (Path(__file__).parent.parent / "template.yaml").read_text()

PLATFORM = "platform_session"  # a cookie another site set for the whole domain
PUBLIC = {"ra_state", "__Host-MCP_CONSENT_STATE_ab12", "__Host-MCP_APPROVED_CLIENTS"}
OPERATOR = "__Host-admin"


def edge(uri: str) -> dict[str, Any]:
    """What the function passes on for a request that carries every kind of cookie."""
    if NODE is None:
        pytest.skip("needs Node")
    m = re.search(r"FunctionCode: \|\n(.*?)\n\n  \w", TEMPLATE, re.S)
    assert m
    names = [PLATFORM, OPERATOR, *PUBLIC, "x__Host-admin", "ra_state2"]
    event = {"request": {"method": "GET", "uri": uri, "cookies": {n: {"value": "1"} for n in names}}}
    script = f"{textwrap.dedent(m.group(1))}\nconsole.log(JSON.stringify(handler({json.dumps(event)})));"
    result: dict[str, Any] = json.loads(subprocess.run([NODE, "-e", script], capture_output=True, check=True).stdout)
    return result


@pytest.mark.parametrize(
    "uri",
    [
        "/discord/mcp", "/discord/authorize", "/discord/request-access/callback",
        "/.well-known/oauth-protected-resource/discord/mcp", "/.well-known/oauth-authorization-server/discord",
        "/discord/administrator",  # not the operator page, so never its cookie
        "/.well-known/ai-catalog.json", "/discord/mcp/server-card",
    ],
)
def test_public_paths_get_only_the_public_cookies(uri: str) -> None:
    request = edge(uri)
    assert request["uri"] == uri and set(request["cookies"]) == PUBLIC


@pytest.mark.parametrize("uri", ["/discord/admin", "/discord/admin/callback"])
def test_operator_page_gets_only_its_own_cookie(uri: str) -> None:
    assert set(edge(uri)["cookies"]) == {OPERATOR}


def test_trailing_slash_is_dropped() -> None:
    assert edge("/discord/admin/")["uri"] == "/discord/admin"


@pytest.mark.parametrize(
    "uri", ["/", "", "/discord", "/mcp", "/discordx/mcp", "/.env", "/.well-known/openid-configuration", "/x/discord/mcp",
            "/.well-known/ai-catalog.jsonx", "/.well-known/ai-catalog",
            "/discord/%61dmin", "/discord//admin", "/discord/x/../admin", "/discord/admin/..", "/discord/./admin"]
)
def test_everything_else_stops_at_the_edge(uri: str) -> None:
    assert edge(uri) == {"statusCode": 404, "statusDescription": "Not Found"}


def edge_response(headers: dict[str, str]) -> dict[str, Any]:
    """What the viewer-response function sends back for a response with these headers."""
    if NODE is None:
        pytest.skip("needs Node")
    m = re.search(r"EdgeResponseFunction:.*?FunctionCode: \|\n(.*?)\n\n  \w", TEMPLATE, re.S)
    assert m
    event = {"response": {"statusCode": 401, "headers": {k: {"value": v} for k, v in headers.items()}}}
    script = f"{textwrap.dedent(m.group(1))}\nconsole.log(JSON.stringify(handler({json.dumps(event)})));"
    result: dict[str, Any] = json.loads(subprocess.run([NODE, "-e", script], capture_output=True, check=True).stdout)
    return result


def test_sign_in_header_is_restored_for_mcp_clients() -> None:
    challenge = 'Bearer resource_metadata="https://connectors.example.test/.well-known/oauth-protected-resource/discord/mcp"'
    headers = edge_response({"x-amzn-remapped-www-authenticate": challenge, "content-type": "application/json"})["headers"]
    assert headers["www-authenticate"] == {"value": challenge}
    assert "x-amzn-remapped-www-authenticate" not in headers and headers["content-type"] == {"value": "application/json"}


def test_responses_without_the_header_are_unchanged() -> None:
    assert edge_response({"content-type": "text/html"})["headers"] == {"content-type": {"value": "text/html"}}
    both = edge_response({"www-authenticate": "Bearer a", "x-amzn-remapped-www-authenticate": "Bearer b"})["headers"]
    assert both["www-authenticate"] == {"value": "Bearer a"}
