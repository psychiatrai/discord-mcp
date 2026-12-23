"""The connector's icon, on the page where people connect and in the server's own description (MCP `icons`).

Kept inside the package and sent as a data: URI, so no page loads anything from another website. Only our own
hosted copy carries psychiatrai's logo; a self-hosted copy gets a plain speech bubble.
"""

from __future__ import annotations

import base64
from importlib.resources import files

from mcp.types import Icon

from discord_mcp.config import is_hosted


def _icon(name: str, mime_type: str, size: str) -> Icon:
    data = base64.b64encode((files("discord_mcp") / "icons" / name).read_bytes()).decode()
    return Icon(src=f"data:{mime_type};base64,{data}", mime_type=mime_type, sizes=[size])


HOSTED = _icon("psychiatrai.png", "image/png", "128x128")
SELF_HOSTED = _icon("self-hosted.svg", "image/svg+xml", "any")


def icon(public_url: str) -> Icon:
    return HOSTED if is_hosted(public_url) else SELF_HOSTED
