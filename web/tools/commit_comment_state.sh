#!/usr/bin/env bash
set -euo pipefail
# No force push; all callers share the trusted publishing concurrency group.
git -C pages add -- .preview-state/pr/
if ! git -C pages diff --cached --quiet; then
    git -C pages commit -m "Update PR comment state"
    git -C pages push origin HEAD:refs/heads/gh-pages
fi
