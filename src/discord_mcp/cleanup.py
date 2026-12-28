"""Daily clean-up: the bot leaves servers that weren't approved within 7 days of adding it.

Unapproved servers get nothing from the connector anyway. Leaving them keeps the bot's server
count for the servers that use it (Discord asks bots in 100 or more servers to verify), and gives
admins a week to request access after adding the bot. Servers that haven't asked get up to two
reminders in that week, and newly approved servers are told once (reminders.py). The operator page can also
ask for just that approval notice, with {"approved": "<server ID>"}; such a run does nothing else.

Runs as its own small scheduled Lambda function (see template.yaml), not on the public URL.
It reads the bot's server list, the bot's own join date in each server, the approval and request
records and, to post a reminder, which channel is the server's system channel. It logs counts and server IDs, nothing else. It also saves the servers that are still
unapproved (ID and join day), and how many it couldn't check, for the operator page, which has no
way to see them itself. Saving comes last: if it fails, the clean-up is already done, and the failed
run sets off the clean-up alarm.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import httpx

from discord_mcp.approvals import Approvals
from discord_mcp.discord_api import DiscordError

log = logging.getLogger("discord_mcp")

GRACE = timedelta(days=7)
SERVER_ID = re.compile(r"[0-9]{15,21}")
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
    save: Callable[[dict[str, str], int], None] | None = None,
    notify: Callable[[dict[str, datetime], list[str]], Awaitable[object]] | None = None,
) -> dict[str, int]:
    """Leave servers that are still unapproved 7 days after the bot joined. Returns counts.
    save gets the unapproved servers it is still in, as ID and the day the bot joined ("" if unknown), and
    how many servers couldn't be checked. An error from save is raised, after everything else is done.
    notify gets those servers with the exact time the bot joined, where that's known, and the approved ones."""
    approved: list[str] = []
    joins: dict[str, datetime] = {}
    waiting: dict[str, str] = {}
    unchecked = 0
    now = now or datetime.now(UTC)
    counts = {"servers": 0, "approved": 0, "waiting": 0, "left": 0, "skipped": 0}
    bot_id = await client.bot_user_id()
    for guild in await client.all_bot_guilds():
        guild_id = str(guild.get("id", ""))
        counts["servers"] += 1
        try:
            if await approvals.is_approved(guild_id):
                counts["approved"] += 1
                approved.append(guild_id)
                continue
            joined = _joined(await client.member(guild_id, bot_id))
        except Exception:  # store or Discord unreachable: never leave on doubt
            log.warning("cleanup check failed server=%s", guild_id)
            counts["skipped"] += 1
            unchecked += 1
            continue
        waiting[guild_id] = joined.date().isoformat() if joined else ""  # until the bot has really left
        if joined:
            joins[guild_id] = joined
        if joined is None or now - joined < GRACE:
            counts["waiting"] += 1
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
        del waiting[guild_id], joins[guild_id]
        counts["left"] += 1
        log.info("cleanup left server=%s", guild_id)
    log.info("cleanup done %s", " ".join(f"{k}={v}" for k, v in counts.items()))
    if notify:
        await notify(joins, approved)
    if save:
        await asyncio.to_thread(save, waiting, unchecked)
    return counts


def handler(event: Any, context: Any) -> dict[str, int]:
    """Entry point for the scheduled Lambda function."""
    from discord_mcp import app_secrets, config, reminders
    from discord_mcp.approvals import DynamoDBApprovals, StaticApprovals
    from discord_mcp.discord_api import DiscordClient

    logging.basicConfig()  # does nothing on Lambda, which sets up its own handler
    log.setLevel(logging.INFO)  # only our own lines; library loggers stay at WARNING
    secrets = app_secrets.load_or_env()
    client = DiscordClient(secrets.bot_token)
    if isinstance(event, dict) and "approved" in event:  # from the operator page: never a clean-up, whatever it holds
        guild_id = event["approved"]
        if isinstance(guild_id, str) and SERVER_ID.fullmatch(guild_id) and config.BASE_URL and not config.ALLOWED_GUILD_IDS:
            approvals = DynamoDBApprovals(config.DYNAMODB_TABLE, config.AWS_REGION)
            asyncio.run(reminders.announce_all(client, approvals, [guild_id], now=datetime.now(UTC), base_url=config.BASE_URL))
        return {}
    if config.ALLOWED_GUILD_IDS:  # no operator page, so nobody to show the list to
        return asyncio.run(leave_unapproved(client, StaticApprovals(config.ALLOWED_GUILD_IDS)))
    store = DynamoDBApprovals(config.DYNAMODB_TABLE, config.AWS_REGION)
    now = datetime.now(UTC)
    today = now.date().isoformat()

    def save(waiting: dict[str, str], unchecked: int) -> None:
        store.save_unapproved(waiting, today, unchecked)

    async def notify(joins: dict[str, datetime], approved: list[str]) -> None:
        await reminders.remind(client, store, joins, now=now, grace=GRACE, base_url=config.BASE_URL)
        await reminders.announce_all(client, store, approved, now=now, base_url=config.BASE_URL)

    # Without the public address there's no page or connector address to point to.
    return asyncio.run(leave_unapproved(client, store, now, save=save, notify=notify if config.BASE_URL else None))
