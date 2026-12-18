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

# Ship compiled bytecode. Lambda's code folder is read-only, so without it Python compiles every module again on
# each cold start (about twice as slow). It must be compiled by Python 3.13, the runtime's version. unchecked-hash
# because the zip doesn't keep exact file times; build/ is rebuilt from scratch each time.
PY313="$(command -v python3.13 || true)"
if [ -z "$PY313" ] && command -v uv >/dev/null; then PY313="$(uv python find 3.13 2>/dev/null || true)"; fi
if [ -n "$PY313" ] && "$PY313" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 13))'; then
  "$PY313" -m compileall -q -f -j 0 --invalidation-mode unchecked-hash build \
    || echo "warning: some files did not compile; Python compiles those at start-up instead" >&2
else
  echo "warning: Python 3.13 not found (python3.13 or uv), so cold starts will be slower" >&2
fi
