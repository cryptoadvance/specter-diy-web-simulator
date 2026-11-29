#!/usr/bin/env bash
# Called only by trusted, serialized jobs; fetch one PR state, not preview blobs.
set -euo pipefail
[[ "$PR_NUMBER" =~ ^[1-9][0-9]{0,6}$ ]]
gh auth setup-git
remote="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY.git"
if git ls-remote --exit-code "$remote" refs/heads/gh-pages >/dev/null; then
    git clone --depth 1 --filter=blob:none --no-checkout --branch gh-pages --single-branch "$remote" pages
    git -C pages sparse-checkout set --no-cone "/.preview-state/pr/$PR_NUMBER.json"
    git -C pages checkout gh-pages
else
    rc=$?
    [[ "$rc" == 2 ]] || exit "$rc"
    git init -b gh-pages pages
    git -C pages remote add origin "$remote"
fi
git -C pages config user.name "github-actions[bot]"
git -C pages config user.email "41898282+github-actions[bot]@users.noreply.github.com"
