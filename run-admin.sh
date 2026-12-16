#!/bin/bash
# Lambda Web Adapter starts this for the operator page (admin.py), a separate function from the public server.
exec python -m uvicorn --factory discord_mcp.admin:create_app --host 127.0.0.1 --port "${AWS_LWA_PORT:-8080}" --no-access-log
