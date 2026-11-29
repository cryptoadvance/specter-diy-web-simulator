#!/usr/bin/env python3
"""Reuse only confirmed, available previews after the per-PR workflow lock."""
from base64 import b64decode
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
import json
import os
import re

from validate_preview_request import parse_time


def api(path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = Request("https://api.github.com" + path, data=data, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "specter-preview-deduplication",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urlopen(request, timeout=15) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Oversized deduplication API response")
    return json.loads(raw)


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
        state createdAt headRefOid baseRefOid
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
    if (pr["state"] != "OPEN" or pr["headRefOid"] != request["head_sha"] or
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
                  force, status_enabled, token, request_fn=api):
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
    if status_enabled:
        jobs = request_fn(
            f"/repos/{repository}/actions/runs/{prior_id}/attempts/{prior_attempt}/jobs?per_page=100",
            token)
        if not any(j.get("name") == "Report Specter firmware build result" and
                   j.get("conclusion") == "success" for j in jobs["jobs"]):
            return False
    artifact_id = int(match.group(1))
    artifact = request_fn(f"/repos/{repository}/actions/artifacts/{artifact_id}", token)
    if (artifact.get("id") != artifact_id or artifact.get("expired") is not False or
            (artifact.get("workflow_run") or {}).get("id") != prior_id or
            parse_time(artifact["expires_at"]) <= datetime.now(timezone.utc)):
        return False
    return current_open_period(request, state, token, request_fn)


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
        os.environ.get("FIRMWARE_STATUS_ENABLED") == "true", os.environ["GH_TOKEN"])
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"duplicate={str(duplicate).lower()}\n")
    if duplicate:
        print("Identical successful preview already published; skipping duplicate build")


if __name__ == "__main__":
    main()
