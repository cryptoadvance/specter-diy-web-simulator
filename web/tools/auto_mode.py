#!/usr/bin/env python3
"""Update the bot's auto-mode display; dispatcher independently authorizes builds."""
import re
import os
import sys
from pathlib import Path
from datetime import datetime, timezone
from urllib.error import HTTPError

from report_preview import (TARGET_REPOSITORY, api, verify_machine_user,
                            find_managed_comments, comment_state, replace_managed_comment)
from publish_preview import _write_json
from validate_preview_request import SHA_RE, validate_request

MARKER = re.compile(r"<!-- specter-auto-mode:([1-9][0-9]*) -->")
BLOCK = re.compile(r"\n?<!-- specter-auto-begin -->\n.*?\n<!-- specter-auto-end -->\n?", re.DOTALL)
LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}\Z")


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp lacks timezone")
    return parsed.astimezone(timezone.utc)


def valid_approval(number, comment_id, token, request_fn=api, *, expected_created_at=None):
    """Read the source command for display; this does not authorize a build."""
    if type(number) is not int or number <= 0 or type(comment_id) is not int or comment_id <= 0:
        raise ValueError("invalid PR or comment ID")
    try:
        comment = request_fn("GET", f"/repos/{TARGET_REPOSITORY}/issues/comments/{comment_id}", token)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(comment, dict) or comment.get("id") != comment_id or comment.get("issue_url") != (
            f"https://api.github.com/repos/{TARGET_REPOSITORY}/issues/{number}"):
        return None
    if (comment.get("body") or "").strip().lower() != "/build-auto":
        return None
    created = timestamp(comment.get("created_at", ""))
    if (created != timestamp(comment.get("updated_at", "")) or
            (expected_created_at is not None and created != timestamp(expected_created_at))):
        return None
    username = (comment.get("user") or {}).get("login", "")
    if not isinstance(username, str) or not LOGIN.fullmatch(username):
        return None
    query = """query($number:Int!) { repository(owner:"cryptoadvance",name:"specter-diy") {
      pullRequest(number:$number) { state createdAt timelineItems(last:1,itemTypes:[REOPENED_EVENT]) {
        nodes { ... on ReopenedEvent { createdAt } } } } } }"""
    result = request_fn("POST", "/graphql", token, {"query": query, "variables": {"number": number}})
    if not isinstance(result, dict) or result.get("errors"):
        raise ValueError("cannot verify PR open period")
    try:
        pr = result["data"]["repository"]["pullRequest"]
        if pr["state"] != "OPEN":
            return None
        epoch = timestamp(pr["createdAt"])
        events = pr["timelineItems"]["nodes"]
        if len(events) > 1:
            raise ValueError("invalid reopen history")
        if events:
            epoch = max(epoch, timestamp(events[0]["createdAt"]))
    except (KeyError, TypeError) as exc:
        raise ValueError("cannot verify PR open period") from exc
    return username if created > epoch else None


def render_status(number, comment_id, username, created_at=None):
    if not LOGIN.fullmatch(username):
        raise ValueError("invalid approver")
    status = (f"**Build mode:** Auto · Approved by "
            f"[@{username}](https://github.com/{TARGET_REPOSITORY}/pull/{number}#issuecomment-{comment_id})\n"
            f"<!-- specter-auto-mode:{comment_id} -->")
    if created_at:
        timestamp(created_at)
        status += f"\n<!-- specter-auto-created:{created_at} -->"
    return status


def update_mode(number, comment_id, mode, token, bot_login, request_fn=api, *, pages):
    """Persist the pointer before updating its non-authoritative display."""
    if mode not in ("set", "clear"):
        raise ValueError("invalid update mode")
    if type(comment_id) is not int or comment_id <= 0:
        raise ValueError("invalid comment ID")
    verify_machine_user(token, bot_login, request_fn)
    path, record, index = comment_state(pages, number)
    previous = index.get("approval")
    if previous is not None:
        if (not isinstance(previous, dict) or type(previous.get("comment_id")) is not int or
                previous["comment_id"] <= 0 or type(previous.get("active")) is not bool):
            raise ValueError("invalid stored approval")
        timestamp(previous["created_at"])

    if mode == "set":
        approver = valid_approval(number, comment_id, token, request_fn)
        if not approver:
            return "invalid-approval"
        try:
            source = request_fn("GET", f"/repos/{TARGET_REPOSITORY}/issues/comments/{comment_id}", token)
        except HTTPError as exc:
            if exc.code == 404:
                return "invalid-approval"
            raise
        created_at = source["created_at"]
        order = (timestamp(created_at), comment_id)
        if previous:
            old_order = (timestamp(previous["created_at"]), previous["comment_id"])
            if order < old_order or (order == old_order and not previous["active"]):
                return "superseded"
        index["approval"] = {"comment_id": comment_id, "created_at": created_at, "active": True}
    else:
        if not previous or previous["comment_id"] != comment_id:
            return "superseded"
        index["approval"] = {**previous, "active": False}
        approver = None

    _write_json(pages, path, record)
    cards = find_managed_comments(TARGET_REPOSITORY, number, bot_login, token, index, request_fn)
    card = min(cards, key=lambda item: item["id"]) if cards else None
    if not card and mode == "clear":
        return "disabled"
    body = card["body"] if card else "**Specter PR Build**\n\n<!-- specter-web-simulator-preview -->"
    body = BLOCK.sub("\n", body).rstrip()
    if approver:
        body += "\n\n<!-- specter-auto-begin -->\n" + render_status(
            number, comment_id, approver, created_at) + "\n<!-- specter-auto-end -->"
    else:
        body += "\n\n<!-- specter-auto-begin -->\n**Build mode:** No auto approval\n<!-- specter-auto-end -->"
    # replace_managed_comment preserves old display blocks for build reports;
    # remove that block here because this operation explicitly changes it.
    if card:
        if body != card["body"]:
            result = request_fn("PATCH", f"/repos/{TARGET_REPOSITORY}/issues/comments/{card['id']}",
                                token, {"body": body})
            if (not isinstance(result, dict) or result.get("id") != card["id"] or
                    (result.get("user") or {}).get("login") != bot_login):
                raise ValueError("bot comment update was not confirmed")
        index["bot_comment_id"] = card["id"]
    else:
        replace_managed_comment(TARGET_REPOSITORY, number, [], bot_login, token,
                                body, request_fn, state=index)
    _write_json(pages, path, record)
    return "auto" if approver else "disabled"


def catch_up(number, comment_id, original_sha, pages, read_token, dispatch_token,
             run_id, run_attempt, request_fn=api, *, original_base_sha="", permission_token):
    """After the state push, reconcile changed revisions using live authorization."""
    if (type(number) is not int or not 1 <= number <= 9999999 or
            type(comment_id) is not int or comment_id <= 0 or
            not SHA_RE.fullmatch(original_sha) or
            (original_base_sha and not SHA_RE.fullmatch(original_base_sha))):
        raise ValueError("invalid catch-up identity")
    _, _, index = comment_state(pages, number)
    approval = index.get("approval")
    if (not isinstance(approval, dict) or approval.get("active") is not True or
            approval.get("comment_id") != comment_id):
        return "superseded"
    pr = request_fn("GET", f"/repos/{TARGET_REPOSITORY}/pulls/{number}", read_token)
    if pr.get("state") != "open" or pr.get("draft") is not False:
        return "inactive"
    head, base = pr["head"], pr["base"]
    sha = head["sha"]
    if sha == original_sha and (not original_base_sha or base["sha"] == original_base_sha):
        return "unchanged"
    # The pointer alone is not authorization. Recheck the command, open epoch,
    # creation timestamp and the approver's current repository permission.
    approver = valid_approval(number, comment_id, read_token, request_fn,
                              expected_created_at=approval["created_at"])
    if not approver:
        return "invalid-approval"
    if not permission_token:
        raise ValueError("missing repository-permission token")
    try:
        permission = request_fn("GET", f"/repos/{TARGET_REPOSITORY}/collaborators/{approver}/permission",
                                permission_token)
    except HTTPError as exc:
        if exc.code == 404:
            return "invalid-approval"
        raise
    if permission.get("permission") not in ("write", "maintain", "admin"):
        return "invalid-approval"
    simulator = "cryptoadvance/specter-diy-web-simulator"
    inputs = {
        "request_id": f"specter-pr-{number}-{sha}-{run_id}-{run_attempt}",
        "action": "build", "pr_number": str(number), "base_repository": TARGET_REPOSITORY,
        "base_sha": base["sha"], "base_ref": base["ref"], "head_sha": sha,
        "head_repository": head["repo"]["full_name"], "head_ref": head["ref"],
        "source_updated_at": pr["updated_at"],
    }
    # Reuse the preview's normal identity and live-PR validation contract.
    validate_request(inputs, simulator, read_token, lambda *_: pr)
    request_fn("POST", f"/repos/{simulator}/actions/workflows/preview.yml/dispatches",
               dispatch_token, {"ref": "main", "inputs": inputs})
    return "dispatched"


if __name__ == "__main__":
    if os.environ.get("GITHUB_REPOSITORY", "").lower() != "cryptoadvance/specter-diy-web-simulator":
        raise ValueError("auto-mode reporter must run in the production simulator")
    number, comment_id = int(os.environ["PR_NUMBER"]), int(os.environ["COMMENT_ID"])
    pages = Path(os.environ["PAGES_DIR"])
    token = os.environ["SPECTER_PREVIEW_BOT_TOKEN"]
    if sys.argv[1:] == ["--catch-up"]:
        print(catch_up(number, comment_id, os.environ["APPROVED_HEAD_SHA"], pages, token,
                       os.environ["GH_TOKEN"], os.environ["GITHUB_RUN_ID"],
                       os.environ["GITHUB_RUN_ATTEMPT"],
                       original_base_sha=os.environ.get("APPROVED_BASE_SHA", ""),
                       permission_token=os.environ["SPECTER_PERMISSION_TOKEN"]))
    elif not sys.argv[1:]:
        print(update_mode(number, comment_id, os.environ["AUTO_MODE_ACTION"], token,
                          os.environ["SPECTER_PREVIEW_BOT_LOGIN"], pages=pages))
    else:
        raise ValueError("unknown auto-mode command")
