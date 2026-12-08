#!/bin/sh
# Export an attempt's change as one patch against the clean starter.
#
# /starter is the clean starter, /submission the agent's final workspace
# (read-only) and /out receives changes.patch and files.txt. The agent's own
# .git directory is never read: the agent could have rewritten its history.
# Instead this builds a new repository whose first commit is the starter, as
# the attempt's baseline commit was, and commits nothing else.
set -eu

# No configuration from outside this script: a fresh home, no system file.
export HOME=/tmp/home GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
mkdir -p "$HOME" /tmp/repo
cd /tmp/repo
git init -q
cp -R /starter/. .
git add -A
git -c user.name=Baseline -c user.email=baseline@localhost commit -qm Starter

# Replace the starter's files with the agent's final files. tar keeps
# symbolic links as links and leaves out every .git directory at any depth.
# A file tar cannot read (one the agent made unreadable) is left out, which
# the patch then shows as deleted; export-warnings.log says which.
find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +
tar -C /submission --exclude=.git -cf /tmp/submission.tar . 2>/out/export-warnings.log || true
tar -xf /tmp/submission.tar

# -A records new, changed and deleted files. Files that a .gitignore in the
# final tree names (the database, caches) stay out, as in a commit.
git add -A
git -c core.quotepath=off diff --cached --binary --full-index >/out/changes.patch
git -c core.quotepath=off diff --cached --name-status >/out/files.txt
