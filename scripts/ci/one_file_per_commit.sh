#!/bin/sh
# Usage: one_file_per_commit.sh <commit range>
# Fails when a commit in the range, merges aside, changes more than one file
# outside tests/. A rename counts as two files: the old path and the new one.
set -eu
commits="$(git rev-list --no-merges "$1")"
failed=0
for commit in $commits; do
  outside="$(git -c core.quotepath=off diff-tree --root --no-commit-id --name-only -r "$commit" | grep -v '^tests/' || true)"
  if [ "$(printf '%s' "$outside" | grep -c .)" -gt 1 ]; then
    echo "FAIL $(git log -1 --format='%h %s' "$commit")"
    printf '%s\n' "$outside" | sed 's/^/       /'
    failed=$((failed + 1))
  fi
done
echo "$(printf '%s' "$commits" | grep -c . || true) commits checked in $1, $failed with more than one file outside tests/"
[ "$failed" -eq 0 ]
