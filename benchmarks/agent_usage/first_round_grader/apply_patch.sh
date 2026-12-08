#!/bin/sh
# Build the tree the app is graded from: the clean starter with the patch.
#
# This container runs only git, never the agent's code, so the host
# directory it writes to (/applied) is not writable by anything the agent
# wrote. /starter is the clean starter and /patch/changes.patch the agent's
# change (possibly empty). Exit status 97 means the patch did not apply.
set -eu

cp -R /starter/. /applied/
cd /applied

if [ -s /patch/changes.patch ]; then
    # git apply works outside a repository like `patch`, and it refuses paths
    # that leave the directory or pass through a symbolic link.
    if ! git apply --whitespace=nowarn /patch/changes.patch; then
        exit 97
    fi
fi

# The starter's own start command, whatever the patch did to start.sh: the
# agent cannot change how its app is started.
# rm first: the patch may have made start.sh a link or a folder.
rm -rf ./start.sh
cp /starter/start.sh ./start.sh

# The acceptance suite checks that a newly added static file is served.
if [ -n "${STATIC_PROBE:-}" ]; then
    printf 'acceptance static probe\n' >"static/$STATIC_PROBE"
fi
