#!/usr/bin/env python3
"""Persistent approval pointer and managed comment regression tests."""
import json
from pathlib import Path
import re
import sys
import unittest
from tempfile import TemporaryDirectory
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import auto_mode as auto
from report_preview import MARKER, find_managed_comments

class AutoModeTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.pages = Path(self.temp.name)
        self.path = self.pages / ".preview-state/pr/42.json"
        self.path.parent.mkdir(parents=True)
        self.command = {"id": 123, "issue_url": "https://api.github.com/repos/cryptoadvance/specter-diy/issues/42",
                        "body": "/build-auto", "user": {"login": "alice"},
                        "created_at": "2026-11-24T12:00:00Z", "updated_at": "2026-11-24T12:00:00Z"}
        self.card = {"id": 5, "issue_url": self.command["issue_url"], "user": {"login": "the-bot"},
                     "body": MARKER}
        self.calls = []
        self.token_calls = []
        self.permission_calls = []
        self.reopened = []
        self.deleted = False
        self.pr_state = "OPEN"
        self.permission = "write"
        self.pr = {"number": 42, "state": "open", "draft": False,
                   "head": {"sha": "b" * 40, "ref": "feature", "repo": {"full_name": "alice/specter-diy"}},
                   "base": {"sha": "c" * 40, "ref": "master", "repo": {"full_name": auto.TARGET_REPOSITORY}},
                   "updated_at": "2026-11-24T12:01:00Z"}
        self.dispatches = []

    def api(self, method, path, token, data=None):
        self.calls.append((method, path))
        self.token_calls.append((method, path, token))
        if path.endswith("/pulls/42"):
            return self.pr
        if path.endswith("/collaborators/alice/permission"):
            self.permission_calls.append(token)
            return {"permission": self.permission}
        if path.endswith("/actions/workflows/preview.yml/dispatches"):
            self.dispatches.append((token, data))
            return None
        if path == "/user":
            return {"type": "User", "login": "the-bot"}
        if path.endswith("/issues/comments/123"):
            if self.deleted:
                raise HTTPError(path, 404, "missing", None, None)
            return self.command
        if path == "/graphql":
            return {"data": {"repository": {"pullRequest": {"state": self.pr_state,
                    "createdAt": "2026-11-20T12:00:00Z", "timelineItems": {"nodes": self.reopened}}}}}
        if path.endswith("/issues/comments/5"):
            if method == "PATCH":
                self.card["body"] = data["body"]
            return self.card
        if "/issues/42/comments?" in path:
            return [self.card]
        self.fail(path)

    def update(self, mode="set"):
        return auto.update_mode(42, 123, mode, "token", "the-bot", self.api, pages=self.pages)

    def stored(self):
        return json.loads(self.path.read_text())["comment_state"]

    def test_before_first_build_and_direct_lookup(self):
        self.assertEqual(self.update(), "auto")
        self.assertEqual(self.stored()["bot_comment_id"], 5)
        self.assertTrue(self.stored()["approval"]["active"])
        self.assertIn("specter-auto-mode:123", self.card["body"])
        self.calls.clear()
        self.update()
        self.assertFalse(any("/issues/42/comments?" in path for _, path in self.calls))

    def test_deleted_edited_wrong_pr_or_reopened_is_invalid(self):
        self.deleted = True
        self.assertEqual(self.update(), "invalid-approval")
        self.deleted = False
        self.command["updated_at"] = "2026-11-24T12:01:00Z"
        self.assertEqual(self.update(), "invalid-approval")
        self.command["updated_at"] = self.command["created_at"]
        self.reopened = [{"createdAt": "2026-11-24T12:01:00Z"}]
        self.assertEqual(self.update(), "invalid-approval")
        self.reopened = []
        self.command["issue_url"] += "0"
        self.assertEqual(self.update(), "invalid-approval")

    def test_revocation_tombstone_prevents_delayed_set(self):
        self.update()
        self.assertEqual(self.update("clear"), "disabled")
        self.assertFalse(self.stored()["approval"]["active"])
        self.assertEqual(self.update(), "superseded")

    def test_wrong_card_cannot_be_modified(self):
        self.update()
        self.card["issue_url"] += "0"
        self.calls.clear()
        with self.assertRaises(ValueError):
            self.update()
        self.assertFalse(any(method == "PATCH" for method, _ in self.calls))

    def catch_up(self, sha="a" * 40, base_sha="c" * 40):
        return auto.catch_up(42, 123, sha, self.pages, "token", "dispatch-token",
                             "11", "1", self.api, original_base_sha=base_sha,
                             permission_token="permission-token")

    def test_changed_head_after_persist_is_dispatched_once(self):
        self.update()
        self.assertEqual(self.catch_up(), "dispatched")
        self.assertEqual(self.permission_calls, ["permission-token"])
        self.assertIn(("GET", "/repos/cryptoadvance/specter-diy/pulls/42", "token"), self.token_calls)
        self.assertIn(("GET", "/repos/cryptoadvance/specter-diy/collaborators/alice/permission",
                       "permission-token"), self.token_calls)
        token, data = self.dispatches[0]
        self.assertEqual(token, "dispatch-token")
        self.assertEqual(data["ref"], "main")
        self.assertEqual(data["inputs"]["head_sha"], "b" * 40)
        self.assertEqual(data["inputs"]["request_id"], "specter-pr-42-" + "b" * 40 + "-11-1")
        self.assertNotIn("force_rebuild", data["inputs"])

    def test_changed_base_with_unchanged_head_dispatches(self):
        self.update()
        self.assertEqual(self.catch_up("b" * 40, "a" * 40), "dispatched")
        self.assertEqual(len(self.dispatches), 1)
        self.assertEqual(self.dispatches[0][1]["inputs"]["base_sha"], "c" * 40)
        self.assertEqual(self.dispatches[0][1]["inputs"]["head_sha"], "b" * 40)

    def test_catch_up_after_failed_display_update(self):
        def fail_display(method, path, token, data=None):
            if method == "PATCH" and path.endswith("/issues/comments/5"):
                raise HTTPError(path, 503, "unavailable", None, None)
            return self.api(method, path, token, data)

        with self.assertRaises(HTTPError):
            auto.update_mode(42, 123, "set", "token", "the-bot", fail_display,
                             pages=self.pages)
        self.assertTrue(self.stored()["approval"]["active"])
        self.assertEqual(self.card["body"], MARKER)
        self.assertEqual(self.catch_up(), "dispatched")
        self.assertEqual(len(self.dispatches), 1)
        self.assertEqual(self.dispatches[0][1]["inputs"]["head_sha"], "b" * 40)

    def workflow_jobs(self):
        workflow = (Path(__file__).resolve().parents[2] /
                    ".github/workflows/auto-mode.yml").read_text(encoding="utf-8")
        update_job, catch_up_job = workflow.split("\n  catch-up:\n")
        return update_job, catch_up_job

    def test_catch_up_job_is_gated_and_runs_after_display_failure(self):
        _, catch_up_job = self.workflow_jobs()
        self.assertIn("needs: update\n", catch_up_job)
        condition = catch_up_job.split("if: >-", 1)[1].split("runs-on:", 1)[0]
        self.assertEqual(
            " ".join(condition.split()),
            "${{ !cancelled() && "
            "github.repository == 'cryptoadvance/specter-diy-web-simulator' && "
            "github.ref == format('refs/heads/{0}', github.event.repository.default_branch) && "
            "vars.SPECTER_PERMISSION_APP_CLIENT_ID != '' && "
            "inputs.action == 'set' && inputs.head_sha != '' }}",
        )
        # The job reads the state persisted by `update` instead of trusting it.
        self.assertIn("bash web/tools/checkout_comment_state.sh", catch_up_job)
        self.assertIn("group: preview-publish-${{ github.repository }}\n", catch_up_job)

    def test_update_job_persists_state_and_warns_without_catch_up(self):
        update_job, _ = self.workflow_jobs()
        self.assertIn("bash web/tools/commit_comment_state.sh --single-pr\n", update_job)
        self.assertIn("inputs.head_sha != '' && vars.SPECTER_PERMISSION_APP_CLIENT_ID == '' }}", update_job)
        self.assertIn("comment /build on the PR", update_job)

    def test_catch_up_step_runs_the_script_with_its_inputs(self):
        _, catch_up_job = self.workflow_jobs()
        self.assertIn("      PR_NUMBER: ${{ inputs.pr_number }}\n", catch_up_job)
        self.assertIn("      PAGES_DIR: ${{ github.workspace }}/pages\n", catch_up_job)
        step = catch_up_job.split("- name: Catch up if the PR head changed", 1)[1]
        self.assertNotIn("if:", step)
        self.assertIn("run: python3 web/tools/auto_mode.py --catch-up\n", step)
        self.assertEqual(dict(re.findall(r"^          ([A-Z_]+): (.+)$", step, re.MULTILINE)), {
            "COMMENT_ID": "${{ inputs.comment_id }}",
            "APPROVED_HEAD_SHA": "${{ inputs.head_sha }}",
            "APPROVED_BASE_SHA": "${{ inputs.base_sha }}",
            "SPECTER_PREVIEW_BOT_TOKEN": "${{ secrets.SPECTER_PREVIEW_BOT_TOKEN }}",
            "SPECTER_PERMISSION_TOKEN": "${{ steps.permission-token.outputs.token }}",
            "GH_TOKEN": "${{ github.token }}",
        })

    def test_workflow_isolates_app_key_in_least_privilege_job(self):
        update_job, catch_up_job = self.workflow_jobs()
        self.assertNotIn("environment:", update_job)
        self.assertNotIn("SPECTER_PERMISSION_APP_PRIVATE_KEY", update_job)
        # The key that can write commit statuses must never be used here.
        self.assertNotIn("FIRMWARE_STATUS", update_job + catch_up_job)
        self.assertNotIn("actions: write", update_job)
        self.assertIn("environment: permission-reader\n", catch_up_job)
        permissions = re.search(r"\n    permissions:\n((?:      .*\n)+)", catch_up_job).group(1)
        self.assertEqual(re.findall(r"^      ([a-z-]+): (\w+)", permissions, re.MULTILINE),
                         [("contents", "read"), ("actions", "write")])
        app_step = catch_up_job.split("- name: Create read-only Specter repository permission token", 1)[1]
        app_step, catch_up_step = app_step.split("- name: Catch up if the PR head changed", 1)
        self.assertIn("owner: cryptoadvance", app_step)
        self.assertIn("repositories: specter-diy", app_step)
        self.assertIn("client-id: ${{ vars.SPECTER_PERMISSION_APP_CLIENT_ID }}\n", app_step)
        self.assertIn("private-key: ${{ secrets.SPECTER_PERMISSION_APP_PRIVATE_KEY }}\n", app_step)
        self.assertEqual(re.findall(r"(permission-[a-z-]+): (\w+)", app_step),
                         [("permission-metadata", "read")])
        self.assertIn("SPECTER_PERMISSION_TOKEN: ${{ steps.permission-token.outputs.token }}", catch_up_step)

    def test_permission_api_failure_and_missing_token_never_dispatch(self):
        self.update()

        def forbidden(method, path, token, data=None):
            if "/collaborators/" in path:
                self.assertEqual(token, "permission-token")
                raise HTTPError(path, 403, "forbidden", None, None)
            return self.api(method, path, token, data)

        with self.assertRaises(HTTPError):
            auto.catch_up(42, 123, "a" * 40, self.pages, "token", "dispatch-token",
                          "11", "1", forbidden, original_base_sha="c" * 40,
                          permission_token="permission-token")
        with self.assertRaisesRegex(ValueError, "missing repository-permission token"):
            auto.catch_up(42, 123, "a" * 40, self.pages, "token", "dispatch-token",
                          "11", "1", self.api, original_base_sha="c" * 40,
                          permission_token="")
        self.assertEqual(self.dispatches, [])

    def test_permission_lookup_404_is_rejected_without_dispatch(self):
        self.update()

        def not_found(method, path, token, data=None):
            if "/collaborators/" in path:
                raise HTTPError(path, 404, "not found", None, None)
            return self.api(method, path, token, data)

        self.assertEqual(auto.catch_up(
            42, 123, "a" * 40, self.pages, "token", "dispatch-token", "11", "1",
            not_found, original_base_sha="c" * 40, permission_token="permission-token"),
            "invalid-approval")
        self.assertEqual(self.dispatches, [])

    def test_unchanged_head_does_not_dispatch(self):
        self.update()
        self.assertEqual(self.catch_up("b" * 40), "unchanged")
        self.assertEqual(self.dispatches, [])

    def test_revoked_permission_edited_or_deleted_command_does_not_dispatch(self):
        self.update()
        self.permission = "read"
        self.assertEqual(self.catch_up(), "invalid-approval")
        self.permission = "write"
        self.command["updated_at"] = "2026-11-24T12:02:00Z"
        self.assertEqual(self.catch_up(), "invalid-approval")
        self.command["updated_at"] = self.command["created_at"]
        self.deleted = True
        self.assertEqual(self.catch_up(), "invalid-approval")
        self.assertEqual(self.dispatches, [])

    def test_closed_draft_reopened_or_superseded_does_not_dispatch(self):
        self.update()
        self.pr["state"] = "closed"
        self.assertEqual(self.catch_up(), "inactive")
        self.pr["state"] = "open"
        self.pr["draft"] = True
        self.assertEqual(self.catch_up(), "inactive")
        self.pr["draft"] = False
        self.reopened = [{"createdAt": "2026-11-24T12:01:00Z"}]
        self.assertEqual(self.catch_up(), "invalid-approval")
        self.update("clear")
        self.assertEqual(self.catch_up(), "superseded")
        self.assertEqual(self.dispatches, [])

if __name__ == "__main__":
    unittest.main()
