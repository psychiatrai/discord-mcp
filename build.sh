#!/bin/bash
# Package the app for Lambda (arm64, Python 3.13) into build/.
set -euo pipefail
rm -rf build && mkdir build
pip install --quiet --platform manylinux2014_aarch64 --only-binary=:all: --python-version 3.13 \
  --target build "fastmcp>=4.2,<5" "py-key-value-aio[dynamodb]" httpx uvicorn "boto3>=1.43.115,<1.43.118"
cp -r src/discord_mcp build/ && cp run.sh build/
