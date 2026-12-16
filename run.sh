#!/bin/bash
# Lambda Web Adapter starts this; uvicorn serves the ASGI app on AWS_LWA_PORT.
exec python -m uvicorn --factory discord_mcp.server:create_app --host 127.0.0.1 --port "${AWS_LWA_PORT:-8080}" --no-access-log
