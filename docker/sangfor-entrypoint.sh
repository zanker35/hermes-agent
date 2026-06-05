#!/bin/sh
set -eu

export HOME="${HERMES_HOME:-/opt/data}"

/opt/hermes/docker/stage2-hook.sh

cd /opt/data

if [ $# -eq 0 ]; then
    exec gosu hermes /opt/hermes/.venv/bin/hermes
fi

if command -v "$1" >/dev/null 2>&1; then
    exec gosu hermes "$@"
fi

exec gosu hermes /opt/hermes/.venv/bin/hermes "$@"
