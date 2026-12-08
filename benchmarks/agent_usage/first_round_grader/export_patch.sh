#!/bin/sh
# Export an attempt's change as one patch against the clean starter.
#
# /starter is the clean starter, /submission the agent's final workspace
# (both read-only) and /out receives changes.patch, files.txt and
# export-warnings.log. The agent's own .git directory is never read: the
# agent could have rewritten its history. Instead this builds a new
# repository whose first commit is the starter, as the attempt's baseline
# commit was, and stages the final workspace against it. A folder that holds
# its own .git is recorded by git as a link to that repository, without its
# files; export-warnings.log names each one.
set -eu

# No configuration from outside this script: a fresh home, no system or
# global file. The read-only mounts belong to another user as git sees them,
# so git is told to trust them.
export HOME=/tmp/home GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
mkdir -p "$HOME"
git init -q /tmp/repo
export GIT_DIR=/tmp/repo/.git
# g: git with the settings every call here needs.
g() { git -c safe.directory='*' -c core.quotepath=off "$@"; }

# A .gitattributes file in the final workspace could make git rewrite file
# contents on the way into the patch (line endings, $Id$ keywords, filters,
# another text encoding). These attributes override any in the tree.
printf '* -text -ident -filter -working-tree-encoding\n' >"$GIT_DIR/info/attributes"

g --work-tree=/starter add -A
g -c user.name=Baseline -c user.email=baseline@localhost commit -qm Starter

# -A records new, changed and deleted files. Files that a .gitignore in the
# final workspace names (the database, caches) stay out, as in a commit. If
# git cannot read a file, the export fails rather than leave the file out:
# a patch missing part of the change would be graded as if it were whole.
# export-warnings.log then holds git's message.
g --work-tree=/submission add -A 2>/out/export-warnings.log

# Name each nested repository, whose files the patch does not hold.
g ls-files --stage | awk '$1 == "160000" { print "nested repository, files not exported: " $4 }' \
    >>/out/export-warnings.log

g diff --cached --binary --full-index >/out/changes.patch
g diff --cached --name-status >/out/files.txt
