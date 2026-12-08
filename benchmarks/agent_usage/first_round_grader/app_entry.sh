#!/bin/sh
# Start one stack's app for grading, inside a container with no network.
#
# /starter is a clean read-only copy of the starter and /patch/changes.patch
# the agent's change (possibly empty). The app runs from a fresh copy on the
# container's in-memory /tmp, so every start begins from the same files and
# a fresh database. /status receives "applied" or "not-applied" before the
# app starts, so the harness can tell a patch that failed to apply from an
# app that failed to start.
set -eu

mkdir /tmp/app
cp -R /starter/. /tmp/app/
cd /tmp/app

if [ -s /patch/changes.patch ]; then
    # git apply works outside a repository like `patch`, and it refuses paths
    # that leave the directory or pass through a symbolic link.
    if ! git apply --whitespace=nowarn /patch/changes.patch 2>/status/apply.log; then
        echo not-applied >/status/apply
        exit 97
    fi
fi
echo applied >/status/apply

# The starter's own start command, whatever the patch did to start.sh: the
# agent cannot change how its app is started.
cp /starter/start.sh ./start.sh

# The acceptance suite checks that a newly added static file is served.
if [ -n "${STATIC_PROBE:-}" ]; then
    printf 'acceptance static probe\n' >"static/$STATIC_PROBE"
fi

exec ./start.sh
