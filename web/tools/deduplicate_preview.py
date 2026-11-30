#!/usr/bin/env python3
"""Reuse only confirmed, available previews after the per-PR workflow lock."""
from base64 import b64decode
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener
import json
import os
import re

from validate_preview_request import parse_time, preview_revision


STATUS_CONTEXT = "specter/firmware-build"
DEFAULT_STATUS_BOT = "specter-firmware-status[bot]"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirect())


def read_json(request, limit):
    with OPENER.open(request, timeout=15) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Oversized deduplication response")
    return json.loads(raw)


def api(path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    return read_json(Request("https://api.github.com" + path, data=data, headers={
        "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
        "Content-Type": "application/json", "User-Agent": "specter-preview-deduplication",
        "X-GitHub-Api-Version": "2022-11-28",
    }), 1024 * 1024)


def public_json(url):
    # Never send a GitHub token to Pages; the shared opener forbids redirects.
    return read_json(Request(url, headers={"Accept": "application/json", "Cache-Control": "no-cache"}), 64 * 1024)


def current_firmware_status(request, repository, prior_id, token, request_fn, bot_login):
    # The combined endpoint returns the latest status per context, not history.
    result = request_fn(
        f"/repos/{request['base_repository']}/commits/{request['head_sha']}/status?per_page=100",
        token)
    matches = [item for item in result["statuses"] if item.get("context") == STATUS_CONTEXT]
    return (result.get("sha") == request["head_sha"] and len(matches) == 1 and
            matches[0].get("state") == "success" and
            matches[0].get("target_url") == f"https://github.com/{repository}/actions/runs/{prior_id}" and
            (matches[0].get("creator") or {}).get("login", "").lower() == bot_login.lower())


def published_preview_available(request, repository, simulator_sha, state, preview, run_id, page_fn):
    owner, name = repository.split("/", 1)
    site = f"https://{owner.lower()}.github.io/{name}/"
    revision = preview_revision(request["head_sha"], preview["workflow_run_id"], preview["run_attempt"])
    preview_url = site + f"pr/{request['pr_number']}/{revision}/"
    if preview["preview_url"] != preview_url:
        return False
    # Construct every URL independently of public data. A unique query reduces
    # the likelihood of reusing a stale cached response after eviction.
    suffix = f"?verify_run={run_id}"
    status = page_fn(site + f"status/pr/{request['pr_number']}.json" + suffix)
    expected = {
        "status": "success", "pr_number": request["pr_number"],
        "source_sha": request["head_sha"], "source_repository": request["head_repository"],
        "request_id": state["latest_request_id"], "preview_url": preview_url,
        "firmware_url": preview["firmware_url"], "successful_previews": [preview],
    }
    if any(status.get(key) != value for key, value in expected.items()):
        return False
    build = f"builds/{request['head_repository']}/{request['head_sha']}/"
    pointer = page_fn(preview_url + "browser/current.json" + suffix)
    if pointer.get("build") != build:
        return False
    info = page_fn(preview_url + build + "build-info.json" + suffix)
    digest = info.get("artifact_set_sha256")
    return (info.get("source", {}).get("repository", "").lower() == request["head_repository"].lower() and
            info.get("source", {}).get("commit") == request["head_sha"] and
            info.get("simulator", {}).get("repository", "").lower() == repository.lower() and
            info.get("simulator", {}).get("commit") == simulator_sha and
            isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) is not None and
            pointer.get("version") == digest[:16])


def read_state(repository, number, token, request_fn):
    path = f".preview-state/pr/{number}.json"
    item = request_fn(f"/repos/{repository}/contents/{path}?ref=gh-pages", token)
    if (item.get("type") != "file" or item.get("path") != path or
            item.get("encoding") != "base64" or type(item.get("size")) is not int or
            not 0 < item["size"] <= 64 * 1024 or
            not isinstance(item.get("content"), str) or len(item["content"]) > 96 * 1024):
        raise ValueError("Invalid preview state")
    raw = b64decode(item["content"].replace("\n", ""), validate=True)
    if len(raw) != item["size"]:
        raise ValueError("Invalid preview state size")
    return json.loads(raw)


def current_open_period(request, state, token, request_fn):
    owner, name = request["base_repository"].split("/", 1)
    query = """query($owner:String!,$name:String!,$number:Int!) {
      repository(owner:$owner,name:$name) { pullRequest(number:$number) {
        state isDraft createdAt headRefOid baseRefOid
        timelineItems(last:1,itemTypes:[REOPENED_EVENT]) {
          nodes { ... on ReopenedEvent { createdAt } }
        }
      } }
    }"""
    result = request_fn("/graphql", token, {"query": query, "variables": {
        "owner": owner, "name": name, "number": request["pr_number"]}})
    if result.get("errors"):
        return False
    pr = result["data"]["repository"]["pullRequest"]
    if (pr["state"] != "OPEN" or pr["isDraft"] is not False or
            pr["headRefOid"] != request["head_sha"] or
            pr["baseRefOid"] != request["base_sha"]):
        return False
    events = pr["timelineItems"]["nodes"]
    if not isinstance(events, list) or len(events) > 1:
        return False
    built_at = parse_time(state["latest_source_updated_at"])
    # Equality at a reopen boundary is ambiguous (second precision).
    return (built_at >= parse_time(pr["createdAt"]) and
            (not events or built_at > parse_time(events[0]["createdAt"])))


def already_built(request, repository, simulator_sha, run_id, run_attempt,
                  force, status_enabled, token, request_fn=api, *, page_fn=public_json,
                  status_bot_login=DEFAULT_STATUS_BOT):
    if request["action"] != "build" or force or run_attempt > 1:
        return False
    state = read_state(repository, request["pr_number"], token, request_fn)
    expected = {
        "status": "success", "latest_action": "build",
        "latest_source_sha": request["head_sha"],
        "head_repository": request["head_repository"],
        "head_ref": request["head_ref"],
        "base_repository": request["base_repository"],
        "base_sha": request["base_sha"], "base_ref": request["base_ref"],
        "simulator_repository": repository, "simulator_sha": simulator_sha,
    }
    if not isinstance(state, dict) or any(state.get(k) != v for k, v in expected.items()):
        return False
    prior_id = state.get("workflow_run_id")
    prior_attempt = state.get("run_attempt")
    if (type(prior_id) is not int or prior_id <= 0 or prior_id == run_id or
            type(prior_attempt) is not int or prior_attempt <= 0):
        return False
    previews = state.get("successful_previews")
    if not isinstance(previews, list) or len(previews) != 1:
        return False
    preview = previews[0]
    if (not isinstance(preview, dict) or preview.get("preview_evicted") is True or
            not isinstance(preview.get("preview_url"), str) or not preview["preview_url"] or
            preview.get("head_sha") != request["head_sha"] or
            preview.get("source_repository") != request["head_repository"] or
            preview.get("simulator_sha") != simulator_sha or
            preview.get("request_id") != state.get("latest_request_id") or
            preview.get("workflow_run_id") != prior_id or preview.get("run_attempt") != prior_attempt or
            preview.get("source_updated_at") != state.get("latest_source_updated_at")):
        return False
    firmware_url = preview.get("firmware_url")
    if not isinstance(firmware_url, str):
        return False
    match = re.fullmatch(
        rf"https://github\.com/{re.escape(repository)}/actions/runs/{prior_id}/artifacts/([1-9][0-9]*)",
        firmware_url)
    if not match:
        return False

    # State is written before Pages deployment; require a successful run too.
    prior = request_fn(f"/repos/{repository}/actions/runs/{prior_id}", token)
    if (prior.get("id") != prior_id or prior.get("run_attempt") != prior_attempt or
            prior.get("status") != "completed" or prior.get("conclusion") != "success" or
            prior.get("path") != ".github/workflows/preview.yml" or
            prior.get("event") != "workflow_dispatch" or prior.get("head_sha") != simulator_sha):
        return False
    check_status = status_enabled and request["base_repository"] == "cryptoadvance/specter-diy"
    artifact_id = int(match.group(1))
    artifact = request_fn(f"/repos/{repository}/actions/artifacts/{artifact_id}", token)
    if (artifact.get("id") != artifact_id or artifact.get("expired") is not False or
            (artifact.get("workflow_run") or {}).get("id") != prior_id or
            parse_time(artifact["expires_at"]) <= datetime.now(timezone.utc)):
        return False
    return (published_preview_available(request, repository, simulator_sha, state, preview, run_id, page_fn) and
            current_open_period(request, state, token, request_fn) and
            (not check_status or current_firmware_status(
                request, repository, prior_id, token, request_fn, status_bot_login)))


def reuse_or_build(*args, **kwargs):
    try:
        return already_built(*args, **kwargs)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        # Only previously validated requests reach this optimization.
        print(f"Preview reuse unavailable ({type(exc).__name__}); building")
        return False


def main():
    request = json.loads(Path("validated-request.json").read_text(encoding="utf-8"))
    duplicate = reuse_or_build(
        request, os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"],
        int(os.environ["GITHUB_RUN_ID"]), int(os.environ["GITHUB_RUN_ATTEMPT"]),
        os.environ.get("FORCE_REBUILD") == "true",
        os.environ.get("FIRMWARE_STATUS_ENABLED") == "true", os.environ["GH_TOKEN"],
        status_bot_login=os.environ.get("FIRMWARE_STATUS_BOT_LOGIN") or DEFAULT_STATUS_BOT)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"duplicate={str(duplicate).lower()}\n")
    if duplicate:
        print("Identical successful preview already published; skipping duplicate build")


if __name__ == "__main__":
    main()
