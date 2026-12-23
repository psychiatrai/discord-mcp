"""Daily clean-up: the bot leaves servers that weren't approved within 7 days of adding it.

Unapproved servers get nothing from the connector anyway. Leaving them keeps the bot's server
count for the servers that use it (Discord asks bots in 100 or more servers to verify), and gives
admins a week to request access after adding the bot.

Runs as its own small scheduled Lambda function (see template.yaml), not on the public URL.
It only reads the bot's server list, the bot's own join date in each server and the approval
records, and logs counts and server IDs, nothing else. It also saves the servers that are still
unapproved (ID and join day) for the operator page, which has no way to see them itself.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx

from discord_mcp.approvals import Approvals
from discord_mcp.discord_api import DiscordError

log = logging.getLogger("discord_mcp")

GRACE = timedelta(days=7)
MAX_LEAVES_PER_RUN = 50  # a bad approval store must not empty the bot out in one go


class BotClient(Protocol):
    async def all_bot_guilds(self) -> list[dict[str, Any]]: ...

    async def bot_user_id(self) -> str: ...

    async def member(self, guild_id: str, user_id: str) -> dict[str, Any]: ...

    async def leave_guild(self, guild_id: str) -> None: ...


def _joined(member: dict[str, Any]) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(member.get("joined_at")))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


async def leave_unapproved(
    client: BotClient,
    approvals: Approvals,
    now: datetime | None = None,
    save: Callable[[dict[str, str]], None] | None = None,
) -> dict[str, int]:
    """Leave servers that are still unapproved 7 days after the bot joined. Returns counts.
    save gets the unapproved servers it is still in: ID, and the day the bot joined ("" if unknown)."""
    waiting: dict[str, str] = {}
    now = now or datetime.now(UTC)
    counts = {"servers": 0, "approved": 0, "waiting": 0, "left": 0, "skipped": 0}
    bot_id = await client.bot_user_id()
    for guild in await client.all_bot_guilds():
        guild_id = str(guild.get("id", ""))
        counts["servers"] += 1
        try:
            if await approvals.is_approved(guild_id):
                counts["approved"] += 1
                continue
            joined = _joined(await client.member(guild_id, bot_id))
        except Exception:  # store or Discord unreachable: never leave on doubt
            log.warning("cleanup check failed server=%s", guild_id)
            counts["skipped"] += 1
            continue
        if joined is None or now - joined < GRACE:
            counts["waiting"] += 1
            waiting[guild_id] = joined.date().isoformat() if joined else ""
            continue
        if counts["left"] >= MAX_LEAVES_PER_RUN:
            counts["skipped"] += 1
            continue
        try:
            await client.leave_guild(guild_id)
        except (DiscordError, httpx.HTTPError):  # refused, or no answer: try again tomorrow
            log.warning("cleanup leave failed server=%s", guild_id)
            counts["skipped"] += 1
            continue
        counts["left"] += 1
        log.info("cleanup left server=%s", guild_id)
    if save:
        try:
            await asyncio.to_thread(save, waiting)
        except Exception as exc:  # only the operator page's list is out of date
            log.warning("cleanup list not saved error=%s", type(exc).__name__)
    log.info("cleanup done %s", " ".join(f"{k}={v}" for k, v in counts.items()))
    return counts


def handler(event: Any, context: Any) -> dict[str, int]:
    """Entry point for the scheduled Lambda function."""
    from discord_mcp import app_secrets, config
    from discord_mcp.approvals import DynamoDBApprovals, StaticApprovals
    from discord_mcp.discord_api import DiscordClient

    logging.basicConfig()  # does nothing on Lambda, which sets up its own handler
    log.setLevel(logging.INFO)  # only our own lines; library loggers stay at WARNING
    secrets = app_secrets.load_or_env()
    client = DiscordClient(secrets.bot_token)
    if config.ALLOWED_GUILD_IDS:  # no operator page, so nobody to show the list to
        return asyncio.run(leave_unapproved(client, StaticApprovals(config.ALLOWED_GUILD_IDS)))
    store = DynamoDBApprovals(config.DYNAMODB_TABLE, config.AWS_REGION)
    today = datetime.now(UTC).date().isoformat()
    return asyncio.run(leave_unapproved(client, store, save=lambda waiting: store.save_unapproved(waiting, today)))
