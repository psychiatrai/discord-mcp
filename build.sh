#!/bin/bash
# Package the app for Lambda (arm64, Python 3.13) into build/.
set -euo pipefail
cd "$(dirname "$0")"
rm -rf build && mkdir build
# The Python 3.13 runtime is Amazon Linux 2023 (glibc 2.34), so wheels up to manylinux_2_34 work.
pip install --quiet --only-binary=:all: --python-version 3.13 \
  --platform manylinux_2_34_aarch64 --platform manylinux_2_28_aarch64 --platform manylinux2014_aarch64 \
  --target build --require-hashes -r requirements.txt
cp -r src/discord_mcp build/ && cp run.sh run-admin.sh build/
