"""Discord's channel permission algorithm, as a pure function.

Follows https://docs.discord.com/developers/topics/permissions ("Permission Overwrites"):
base = @everyone role | member roles; owner and ADMINISTRATOR get everything;
then @everyone overwrite, role overwrites (deny then allow), member overwrite.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

ADMINISTRATOR = 1 << 3
VIEW_CHANNEL = 1 << 10
READ_MESSAGE_HISTORY = 1 << 16
ALL = (1 << 64) - 1

SEND_MESSAGES = 1 << 11
EMBED_LINKS = 1 << 14
SEND_MESSAGES_IN_THREADS = 1 << 38
BYPASS_SLOWMODE = 1 << 52  # since 23 February 2026 the Manage permissions no longer skip slow mode

READ = VIEW_CHANNEL | READ_MESSAGE_HISTORY
POST = VIEW_CHANNEL | SEND_MESSAGES
POST_IN_THREAD = VIEW_CHANNEL | SEND_MESSAGES_IN_THREADS


def to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def channel_permissions(
    *,
    guild_id: str,
    owner_id: str | None,
    user_id: str,
    member_role_ids: Iterable[str],
    roles: Mapping[str, Any],
    overwrites: Iterable[Mapping[str, Any]],
) -> int:
    """Return the member's permission bits in one channel.

    `roles` maps role ID to its permission string. The @everyone role has the guild's ID.
    """
    if owner_id is not None and user_id == owner_id:
        return ALL
    member_roles = set(member_role_ids)
    perms = to_int(roles.get(guild_id))
    for role_id in member_roles:
        perms |= to_int(roles.get(role_id))
    if perms & ADMINISTRATOR:
        return ALL

    by_id = {str(o.get("id")): o for o in overwrites}
    everyone = by_id.get(guild_id)
    if everyone:
        perms &= ~to_int(everyone.get("deny"))
        perms |= to_int(everyone.get("allow"))

    deny = allow = 0
    for role_id in member_roles:
        o = by_id.get(role_id)
        if o and o.get("type") == 0:
            deny |= to_int(o.get("deny"))
            allow |= to_int(o.get("allow"))
    perms &= ~deny
    perms |= allow

    member = by_id.get(user_id)
    if member and member.get("type") == 1:
        perms &= ~to_int(member.get("deny"))
        perms |= to_int(member.get("allow"))
    return perms


def has(perms: int, needed: int) -> bool:
    return perms & needed == needed


def can_read(perms: int) -> bool:
    return has(perms, READ)
