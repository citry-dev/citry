#!/bin/sh
# Start one stack's app for grading, inside a container with no network.
#
# /app-src is the read-only tree apply_patch.sh built. The app runs from a
# fresh copy on the container's in-memory /tmp, so every start begins from
# the same files and start.sh creates a fresh database. The container has no
# writable mount from the host, so the app cannot leave anything behind.
set -eu

mkdir /tmp/app
cp -R /app-src/. /tmp/app/
cd /tmp/app
exec ./start.sh
