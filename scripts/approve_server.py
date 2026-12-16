"""Approve servers and block people on a hosted copy.

Run with the operator's own AWS credentials (not the Lambda's):
    python scripts/approve_server.py approve 123456789012345678   # a server ID
    python scripts/approve_server.py revoke 123456789012345678
    python scripts/approve_server.py list
    python scripts/approve_server.py block-user 123456789012345678  # a Discord user ID
    python scripts/approve_server.py unblock-user 123456789012345678
    python scripts/approve_server.py list-blocked

Only the server ID and the approval date are stored. Before approving, check that the request
came from an admin of that server, that the server isn't age-restricted or aimed at children,
and that it doesn't use the bot in channels with health or other sensitive information.
Changes take effect within a minute.
"""

from __future__ import annotations

import argparse
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from discord_mcp import config  # noqa: E402
from discord_mcp.approvals import BLOCKED_USERS, COLLECTION, DynamoDBApprovals  # noqa: E402

ACTIONS = {
    "approve": ("add", COLLECTION),
    "revoke": ("remove", COLLECTION),
    "block-user": ("add", BLOCKED_USERS),
    "unblock-user": ("remove", BLOCKED_USERS),
}


def main(argv: list[str] | None = None, store: DynamoDBApprovals | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=[*ACTIONS, "list", "list-blocked"])
    parser.add_argument("id", nargs="?", help="Discord server ID or user ID")
    args = parser.parse_args(argv)
    store = store or DynamoDBApprovals(config.DYNAMODB_TABLE, config.AWS_REGION)
    if args.action in ("list", "list-blocked"):
        for id_ in store.list_ids(COLLECTION if args.action == "list" else BLOCKED_USERS):
            print(id_)
        return 0
    id_ = args.id or ""
    if not (id_.isdigit() and 15 <= len(id_) <= 21):
        parser.error("id must be a Discord ID (digits)")
    op, collection = ACTIONS[args.action]
    if op == "add":
        store.add(collection, id_, datetime.date.today().isoformat())
    else:
        store.remove(collection, id_)
    print(f"{args.action}: {id_}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
