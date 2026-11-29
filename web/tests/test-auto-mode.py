#!/usr/bin/env python3
"""Persistent approval pointer and managed comment regression tests."""
import json
from pathlib import Path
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
        self.command = {"issue_url": "https://api.github.com/repos/cryptoadvance/specter-diy/issues/42",
                        "body": "/build-auto", "user": {"login": "alice"},
                        "created_at": "2026-11-24T12:00:00Z", "updated_at": "2026-11-24T12:00:00Z"}
        self.card = {"id": 5, "issue_url": self.command["issue_url"], "user": {"login": "the-bot"},
                     "body": MARKER}
        self.calls = []
        self.reopened = []
        self.deleted = False
        self.pr_state = "OPEN"

    def api(self, method, path, token, data=None):
        self.calls.append((method, path))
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

if __name__ == "__main__":
    unittest.main()
