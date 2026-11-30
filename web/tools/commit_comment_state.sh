#!/usr/bin/env bash
set -euo pipefail
# All callers share the trusted publishing concurrency group. Never force-push.
[[ "$GITHUB_REPOSITORY" == "cryptoadvance/specter-diy-web-simulator" ]]
[[ "$GITHUB_REF" == "refs/heads/main" && "$GITHUB_SERVER_URL" == "https://github.com" ]]
[[ "$PR_NUMBER" =~ ^[1-9][0-9]{0,6}$ ]]
[[ "$(git -C pages remote get-url --push --all origin)" == "https://github.com/cryptoadvance/specter-diy-web-simulator.git" ]]
state=".preview-state/pr/"
if [[ $# != 0 ]]; then
    [[ $# == 1 && "$1" == "--single-pr" ]]
    state+="$PR_NUMBER.json"
    [[ -f "pages/$state" && ! -L "pages/$state" ]]
fi
git -C pages add -- "$state"
changed=$(git -C pages diff --cached --name-only --no-renames)
[[ -n "$changed" ]] || exit 0
while IFS= read -r path; do
    [[ "$path" =~ ^\.preview-state/pr/[1-9][0-9]{0,6}\.json$ && "$path" == "$state"* ]]
done <<< "$changed"
git -C pages commit -m "Update PR comment state"
GIT_TERMINAL_PROMPT=0 git -C pages -c credential.helper= \
    -c 'credential.helper=!gh auth git-credential' push origin HEAD:refs/heads/gh-pages
