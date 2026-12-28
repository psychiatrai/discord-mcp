"""Approve servers and block people on a hosted copy.

Run with the operator's own AWS credentials (not the Lambda's):
    python scripts/approve_server.py list-requests                  # pending requests
    python scripts/approve_server.py approve 123456789012345678   # a server ID
    python scripts/approve_server.py decline 123456789012345678
    python scripts/approve_server.py revoke 123456789012345678
    python scripts/approve_server.py list
    python scripts/approve_server.py block-user 123456789012345678  # a Discord user ID
    python scripts/approve_server.py unblock-user 123456789012345678
    python scripts/approve_server.py list-blocked

Stored: the server ID, its name (from the access request, or --name) and the date. The Request
access page checks that a request came from someone who manages the server; check that yourself
for a server that didn't use the page. list-requests also shows what the admin said the server is for,
which is deleted when you approve or decline. Approve unless the name or answer suggests something
that isn't allowed: a server that is age-restricted or aimed at children, or that would use the bot in
channels with health or other sensitive information. Revoke it if you learn otherwise.
Changes take effect within a minute.
"""

from __future__ import annotations

import argparse
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from discord_mcp import config  # noqa: E402
from discord_mcp.approvals import BLOCKED_USERS, COLLECTION, REQUESTS, DynamoDBApprovals  # noqa: E402

LISTS = {"list": COLLECTION, "list-blocked": BLOCKED_USERS, "list-requests": REQUESTS}
ACTIONS = {
    "approve": ("add", COLLECTION),
    "decline": ("remove", REQUESTS),
    "revoke": ("remove", COLLECTION),
    "block-user": ("add", BLOCKED_USERS),
    "unblock-user": ("remove", BLOCKED_USERS),
}


def main(argv: list[str] | None = None, store: DynamoDBApprovals | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=[*ACTIONS, *LISTS])
    parser.add_argument("id", nargs="?", help="Discord server ID or user ID")
    parser.add_argument("--name", help="Server name to show in lists (default: the name from its request)")
    args = parser.parse_args(argv)
    store = store or DynamoDBApprovals(config.DYNAMODB_TABLE, config.AWS_REGION)
    if args.action == "list-requests":
        for id_, name, purpose in store.requests():
            print("\t".join([id_, name or "No name", purpose or "No answer"]))
        return 0
    if args.action in LISTS:
        for id_, name in store.list_entries(LISTS[args.action]):
            print(f"{id_}\t{name}" if name else id_)
        return 0
    id_ = args.id or ""
    if not (id_.isdigit() and 15 <= len(id_) <= 21):
        parser.error("id must be a Discord ID (digits)")
    op, collection = ACTIONS[args.action]
    if op == "add":
        name = args.name or (store.name_of(REQUESTS, id_) if args.action == "approve" else None)
        store.add(collection, id_, datetime.date.today().isoformat(), name)
    else:
        store.remove(collection, id_)
    if args.action == "approve":
        store.remove(REQUESTS, id_)  # no longer pending
    print(f"{args.action}: {id_}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
