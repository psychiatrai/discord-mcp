"""The bot's own notices: reminders to servers that never asked for access, and word that a server was approved.

Reminders: at most two short ones per join, posted by the daily clean-up in the server's system channel (where Discord puts its
own welcome messages): one soon after the bot joins and one about two days before it leaves. They ping nobody. The bot
never sends direct messages: Discord's Developer Policy (rule 5) wants a person's explicit permission first.

Approval: one notice, right after the operator approves the server (admin.py asks the clean-up function to post it), or on
the daily run after the bot is added, if that comes later.

The bot gets no permissions when it's added, so it can post only if @everyone can. When it can't, nothing is posted
and the operator page says so.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from discord_mcp.discord_api import NotFound, PostUnconfirmed, RateLimitedByDiscord, Rejected
from discord_mcp.reader import ALLOWED_SERVER_LEVELS

log = logging.getLogger("discord_mcp")

FIRST_UNTIL = timedelta(days=4)  # the first notice goes out on the first run after joining, or not at all after this
LAST_FROM = timedelta(days=5)
ANNOUNCE_WITHIN = timedelta(days=7)  # of the approval; servers approved long ago hear nothing
MAX_PER_RUN = 50
MAX_SECONDS = 90.0  # for a run's reminders, and again for its approval notices, so they can't use up the clean-up's time

GUIDE = "https://github.com/psychiatrai/discord-mcp#how-it-keeps-your-server-safe"

POSTED, NOT_POSTED, UNCLEAR = "posted", "not posted", "unclear"


class NoticeClient(Protocol):
    async def guild(self, guild_id: str) -> dict[str, Any]: ...

    async def channel(self, channel_id: str) -> dict[str, Any]: ...

    async def send_message(
        self, channel_id: str, content: str, reply_to: str | None = None, *, suppress_embeds: bool = False
    ) -> dict[str, Any]: ...


class ReminderStore(Protocol):
    async def has_request(self, guild_id: str) -> bool: ...

    def approved_on(self, guild_id: str) -> str | None: ...

    def claim_reminder(self, guild_id: str, stage: str, joined: datetime, date: str) -> bool: ...

    def finish_reminder(self, guild_id: str, stage: str, joined: datetime, date: str, outcome: str) -> None: ...


def stage(age: timedelta, grace: timedelta) -> str | None:
    """Which notice is due for a server the bot joined this long ago."""
    if timedelta(0) <= age < FIRST_UNTIL:
        return "first"
    return "last" if LAST_FROM <= age < grace else None


def notice(which: str, leaves_after: datetime, base_url: str) -> str:
    """Discord shows <t:...:D> as a date in each reader's own time zone and language."""
    ask = (
        "Someone who owns or manages the server can request access here. Each request is reviewed by hand:\n"
        f"<{base_url}/request-access>"
    )
    when = f"<t:{int(leaves_after.timestamp())}:D>"
    if which == "first":
        return (
            f"Thanks for adding this bot. It can't do anything here until this server is approved. {ask}\n"
            f"If the server isn't approved, the bot leaves after {when}. It will post one more reminder before then."
        )
    return (
        f"This server isn't approved yet, so this bot can't do anything here and leaves after {when}. {ask}\n"
        "This is the last reminder. If you don't need the bot, you can ignore this or remove it."
    )


def approval_notice(base_url: str) -> str:
    return (
        "This server is approved, so members can now use it from Claude or ChatGPT. Add this address there as a connector "
        f"and sign in with Discord:\n<{base_url}/mcp>\n"
        "You only get channels you can already see in Discord. Server admins choose which channels the bot can read and "
        f"post in: <{GUIDE}>"
    )


async def _post(client: NoticeClient, guild: dict[str, Any], text: str) -> str:
    try:
        channel_id = guild.get("system_channel_id")
        # The bot never posts in age-restricted places, as the terms say.
        if not channel_id or guild.get("nsfw_level") not in ALLOWED_SERVER_LEVELS:
            return NOT_POSTED
        if (await client.channel(str(channel_id))).get("nsfw"):
            return NOT_POSTED
        await client.send_message(str(channel_id), text, suppress_embeds=True)
    except PostUnconfirmed:
        return UNCLEAR
    except (NotFound, Rejected):  # the bot can't see the channel or post in it
        return NOT_POSTED
    return POSTED


async def remind(
    client: NoticeClient, store: ReminderStore, joined: dict[str, datetime], *, now: datetime, grace: timedelta, base_url: str
) -> dict[str, int]:
    """Post the notices that are due. joined has the unapproved servers the bot is still in. Never raises.

    Each notice is claimed in the store before it's posted, so a crash or a second run can lose one but never repeat it."""
    counts = {POSTED: 0, NOT_POSTED: 0, UNCLEAR: 0, "failed": 0}
    date = now.date().isoformat()

    async def run() -> None:
        # Those closest to leaving first, in case there are more than one run may post.
        for guild_id, when in sorted(joined.items(), key=lambda s: s[1]):
            which = stage(now - when, grace)
            if which is None:
                continue
            if sum(counts.values()) >= MAX_PER_RUN:
                return
            try:
                if await store.has_request(guild_id):
                    continue  # they asked, and it's our turn
                if not await asyncio.to_thread(store.claim_reminder, guild_id, which, when, date):
                    continue
                try:
                    guild = await client.guild(guild_id)
                except NotFound:
                    guild = {}
                outcome = await _post(client, guild, notice(which, when + grace, base_url))
                counts[outcome] += 1
                await asyncio.to_thread(store.finish_reminder, guild_id, which, when, date, outcome)
            except RateLimitedByDiscord:
                counts["failed"] += 1
                log.warning("reminders stopped: rate limited")
                return
            except Exception as exc:  # the store or Discord is unreachable: go on with the next server
                counts["failed"] += 1
                log.warning("reminder failed server=%s error=%s", guild_id, type(exc).__name__)

    try:
        await asyncio.wait_for(run(), MAX_SECONDS)
    except TimeoutError:
        log.warning("reminders stopped: out of time")
    log.info("reminders done %s", " ".join(f"{k.replace(' ', '_')}={v}" for k, v in counts.items()))
    return counts


async def announce(client: NoticeClient, store: ReminderStore, guild_id: str, *, now: datetime, base_url: str) -> str | None:
    """Tell a server it was approved, once per approval. None if there's nothing to say, or the bot isn't there yet."""
    day = await asyncio.to_thread(store.approved_on, guild_id)
    if not day:
        return None
    approved = datetime.fromisoformat(day).replace(tzinfo=UTC)
    if now - approved > ANNOUNCE_WITHIN:
        return None
    try:
        guild = await client.guild(guild_id)
    except NotFound:  # not added yet: the daily run looks again
        return None
    date = now.date().isoformat()
    if not await asyncio.to_thread(store.claim_reminder, guild_id, "approved", approved, date):
        return None
    outcome = await _post(client, guild, approval_notice(base_url))
    await asyncio.to_thread(store.finish_reminder, guild_id, "approved", approved, date, outcome)
    log.info("approval notice server=%s outcome=%s", guild_id, outcome.replace(" ", "_"))
    return outcome


async def announce_all(client: NoticeClient, store: ReminderStore, guild_ids: list[str], *, now: datetime, base_url: str) -> None:
    """The daily look at every approved server the bot is in. Never raises."""

    async def run() -> None:
        posts = 0
        for guild_id in guild_ids:
            try:
                posts += await announce(client, store, guild_id, now=now, base_url=base_url) is not None
            except RateLimitedByDiscord:
                log.warning("approval notices stopped: rate limited")
                return
            except Exception as exc:  # the store or Discord is unreachable: go on with the next server
                log.warning("approval notice failed server=%s error=%s", guild_id, type(exc).__name__)
            if posts >= MAX_PER_RUN:
                return

    try:
        await asyncio.wait_for(run(), MAX_SECONDS)
    except TimeoutError:
        log.warning("approval notices stopped: out of time")
