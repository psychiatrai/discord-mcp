"""Which Discord servers may use this deployment, and which people are blocked.

A server admin asks for access; the operator approves the server ID on
the operator page (admin.py) or with scripts/approve_server.py. Servers that aren't approved get no access, even if the bot
was added to them. After a misuse report, the operator can also block one person's
Discord user ID. Admins ask for access on the Request access page (request_access.py),
which records a pending request. Stored: IDs, dates and, for servers, the server's name as
Discord gave it at request time (so the operator's list shows which ID is which). Logs and
the usage dashboard use IDs only.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Protocol

COLLECTION = "approved-server"
BLOCKED_USERS = "blocked-user"
REQUESTS = "server-request"  # pending requests from the Request access page
# One record, written by the daily clean-up: unapproved servers the bot is in (ID and the day it joined), and how
# many servers it couldn't check.
UNAPPROVED = "unapproved-servers"
UNAPPROVED_KEY = "latest"
UNAPPROVED_TTL_SECONDS = 3 * 24 * 3600  # an old list goes away if the clean-up stops running
# One record per notice the bot tried to post by itself (reminders.py): server ID, which notice, date, how it went.
REMINDERS = "access-reminder"
REMINDER_TTL_SECONDS = 14 * 24 * 3600  # longer than the 7 days a server has, so no notice is repeated
CACHE_SECONDS = 60.0


class Approvals(Protocol):
    async def is_approved(self, guild_id: str) -> bool: ...

    async def is_blocked_user(self, user_id: str) -> bool: ...


class StaticApprovals:
    """A fixed list, for tests and for self-hosters who set DISCORD_MCP_ALLOWED_GUILD_IDS."""

    def __init__(self, guild_ids: Iterable[str], blocked_user_ids: Iterable[str] = ()) -> None:
        self._ids = frozenset(guild_ids)
        self._blocked = frozenset(blocked_user_ids)

    async def is_approved(self, guild_id: str) -> bool:
        return guild_id in self._ids

    async def is_blocked_user(self, user_id: str) -> bool:
        return user_id in self._blocked


class DynamoDBApprovals:
    """Approved server IDs kept in the sign-in table. Answers are kept in memory for a minute."""

    def __init__(self, table: str, region: str, client: Any = None) -> None:
        if client is None:
            import boto3

            client = boto3.client("dynamodb", region_name=region)
        self._client = client
        self._table = table
        self._cache: dict[tuple[str, str], tuple[float, bool]] = {}

    @staticmethod
    def _key(collection: str, id_: str) -> dict[str, Any]:
        return {"collection": {"S": collection}, "key": {"S": id_}}

    def _get_sync(self, collection: str, id_: str) -> bool:
        item = self._client.get_item(TableName=self._table, Key=self._key(collection, id_), ConsistentRead=False)
        return "Item" in item

    async def has(self, collection: str, id_: str) -> bool:
        return await self._exists(collection, id_)

    async def _exists(self, collection: str, id_: str) -> bool:
        now = time.time()  # not monotonic(): that may stop while Lambda freezes an idle copy
        cached = self._cache.get((collection, id_))
        if cached and 0 <= now - cached[0] < CACHE_SECONDS:
            return cached[1]
        found = await asyncio.to_thread(self._get_sync, collection, id_)
        self._cache[(collection, id_)] = (now, found)
        return found

    async def is_approved(self, guild_id: str) -> bool:
        return await self._exists(COLLECTION, guild_id)

    def forget(self, collection: str, id_: str) -> None:
        """Drop a cached answer after a change made by this process."""
        self._cache.pop((collection, id_), None)

    async def is_blocked_user(self, user_id: str) -> bool:
        return await self._exists(BLOCKED_USERS, user_id)

    # --- operator actions (scripts/approve_server.py) ---

    def add(
        self, collection: str, id_: str, date: str, name: str | None = None, *, expires_at: int | None = None, purpose: str = ""
    ) -> None:
        """date is when it was added (YYYY-MM-DD). name is only kept for servers. expires_at (epoch
        seconds) lets DynamoDB delete the record, used for unanswered access requests. purpose is what the admin said the
        server is for; it's kept only with the request, so it goes when the request does."""
        item: dict[str, Any] = {**self._key(collection, id_), "added_on": {"S": date}}
        if expires_at is not None:
            item["ttl"] = {"N": str(expires_at)}
        if name and collection != BLOCKED_USERS:
            item["name"] = {"S": name[:100]}
        if purpose and collection == REQUESTS:
            item["purpose"] = {"S": purpose}
        self._client.put_item(TableName=self._table, Item=item)

    def name_of(self, collection: str, id_: str) -> str | None:
        item = self._client.get_item(TableName=self._table, Key=self._key(collection, id_)).get("Item") or {}
        name = item.get("name", {}).get("S")
        return str(name) if name else None

    def remove(self, collection: str, id_: str) -> None:
        self._client.delete_item(TableName=self._table, Key=self._key(collection, id_))

    # --- unapproved servers the bot is in: written by cleanup.py, shown on the operator page ---

    def save_unapproved(
        self, joined: dict[str, str], date: str, unchecked: int = 0, *, now: float | None = None
    ) -> None:
        """Replace the list. joined maps each server ID to the day the bot joined it (YYYY-MM-DD). unchecked is
        how many servers couldn't be checked, so may be missing from it."""
        self._client.put_item(
            TableName=self._table,
            Item={
                **self._key(UNAPPROVED, UNAPPROVED_KEY),
                "added_on": {"S": date},
                "servers": {"M": {id_: {"S": day} for id_, day in joined.items()}},
                "unchecked": {"N": str(unchecked)},
                "ttl": {"N": str(int(now or time.time()) + UNAPPROVED_TTL_SECONDS)},
            },
        )

    def unapproved(self) -> tuple[str, dict[str, str], int] | None:
        """(day it was checked, server ID to join day, how many couldn't be checked), or None without a recent check."""
        page = self._client.query(
            TableName=self._table,
            KeyConditionExpression="#c = :c",
            ExpressionAttributeNames={"#c": "collection"},
            ExpressionAttributeValues={":c": {"S": UNAPPROVED}},
        )
        for item in page.get("Items", []):
            if int(item["ttl"]["N"]) > time.time():  # DynamoDB can take days to delete an expired record
                servers = {id_: day["S"] for id_, day in item["servers"]["M"].items()}
                return item["added_on"]["S"], servers, int(item["unchecked"]["N"])
        return None

    # --- the bot's own notices: written by reminders.py, shown on the operator page ---

    async def has_request(self, guild_id: str) -> bool:
        return await self._exists(REQUESTS, guild_id)

    def _reminder(self, guild_id: str, stage: str, joined: datetime, date: str, outcome: str) -> dict[str, Any]:
        # The join time is in the key, so a server that adds the bot again later is reminded again.
        return {
            **self._key(REMINDERS, f"{guild_id}#{int(joined.timestamp())}#{stage}"),
            "added_on": {"S": date},
            "outcome": {"S": outcome},
            "ttl": {"N": str(int(time.time()) + REMINDER_TTL_SECONDS)},
        }

    def claim_reminder(self, guild_id: str, stage: str, joined: datetime, date: str) -> bool:
        """True once per server, join and stage; False if that notice was already tried."""
        try:
            self._client.put_item(
                TableName=self._table,
                Item=self._reminder(guild_id, stage, joined, date, "unclear"),  # stays so if we stop before finishing
                ConditionExpression="attribute_not_exists(#k)",
                ExpressionAttributeNames={"#k": "key"},
            )
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def finish_reminder(self, guild_id: str, stage: str, joined: datetime, date: str, outcome: str) -> None:
        self._client.put_item(TableName=self._table, Item=self._reminder(guild_id, stage, joined, date, outcome))

    def approved_on(self, guild_id: str) -> str | None:
        """The day a server was approved (YYYY-MM-DD), read fresh; None if it isn't approved."""
        found = self._client.get_item(TableName=self._table, Key=self._key(COLLECTION, guild_id), ConsistentRead=True)
        return str(found["Item"]["added_on"]["S"]) if "Item" in found else None

    def notices(self) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
        """The latest reminder and the latest approval notice, each as server ID to (date, how it went)."""
        reminders: dict[str, tuple[str, str]] = {}
        approvals: dict[str, tuple[str, str]] = {}
        for item in self._items(REMINDERS):
            guild_id, _, rest = item["key"]["S"].partition("#")
            out = approvals if rest.endswith("#approved") else reminders
            out[guild_id] = max(out.get(guild_id, ("", "")), (item["added_on"]["S"], item["outcome"]["S"]))
        return reminders, approvals

    def list_ids(self, collection: str) -> list[str]:
        return [id_ for id_, _ in self.list_entries(collection)]

    def list_entries(self, collection: str) -> list[tuple[str, str]]:
        """(ID, name) pairs; name is empty when none was saved."""
        return [(i["key"]["S"], i.get("name", {}).get("S", "")) for i in self._items(collection)]

    def requests(self) -> list[tuple[str, str, str]]:
        """(server ID, name, what the server is for) of each open request. Older requests have no answer."""
        return [
            (i["key"]["S"], i.get("name", {}).get("S", ""), i.get("purpose", {}).get("S", "")) for i in self._items(REQUESTS)
        ]

    def _items(self, collection: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "TableName": self._table,
            "KeyConditionExpression": "#c = :c",
            "ExpressionAttributeNames": {"#c": "collection"},
            "ExpressionAttributeValues": {":c": {"S": collection}},
            "ConsistentRead": True,  # a change just made shows at once
        }
        while True:
            page = self._client.query(**kwargs)
            out += page.get("Items", [])
            if "LastEvaluatedKey" not in page:
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
