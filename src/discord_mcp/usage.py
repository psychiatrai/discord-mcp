"""Usage totals for the operator's dashboard: counts only, never message content.

Each tool call writes one line in CloudWatch's embedded metric format. CloudWatch turns it
into call counts by tool and outcome. The line carries IDs only: the server ID and the caller's
Discord user ID. Neither is a metric label: CloudWatch keeps metrics for 15 months, but logs only
for 30 days, so the dashboard builds its per-server figures from the logs. Server names are never logged.
"""

from __future__ import annotations

import json
import sys
import time

NAMESPACE = "DiscordMCP"


def record(tool: str, outcome: str, user_id: str | None, server_id: str | None) -> None:
    line: dict[str, object] = {"event": "tool_call", "Tool": tool, "Outcome": outcome, "Calls": 1}
    if user_id:
        line["user"] = user_id
    if server_id:
        line["ServerId"] = server_id
    line["_aws"] = {
        "Timestamp": int(time.time() * 1000),
        "CloudWatchMetrics": [
            {"Namespace": NAMESPACE, "Dimensions": [["Tool", "Outcome"]], "Metrics": [{"Name": "Calls", "Unit": "Count"}]}
        ],
    }
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()
