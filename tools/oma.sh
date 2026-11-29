#!/bin/sh
# The upstream agent client entry point, now serving the physics protocol.
set -eu
exec node "$(dirname "$0")/physics-agent.mjs" "$@"
