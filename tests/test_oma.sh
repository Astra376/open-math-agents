#!/usr/bin/env bash
# The full reference client uses an isolated working copy and loopback HTTP fixtures.
set -euo pipefail
cd "$(dirname "$0")/.."
exec node --test physics/tests/physics-cli.test.mjs
