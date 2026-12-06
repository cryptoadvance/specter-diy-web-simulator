#!/usr/bin/env python3
"""Exercise the comment-state writer against local Git repos without network access."""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "commit_comment_state.sh"
REMOTE = "https://github.com/cryptoadvance/specter-diy-web-simulator.git"
GIT = shutil.which("git")


class CommentStateWriteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pages = self.root / "pages"
        self.git("init", "-b", "gh-pages", str(self.pages), cwd=self.root)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.test")
        self.git("remote", "add", "origin", REMOTE)
        self.state = self.pages / ".preview-state/pr/440.json"
        self.state.parent.mkdir(parents=True)
        self.state.write_text("{}\n")
        self.git("add", ".")
        self.git("commit", "-m", "initial")
        self.before = self.git("rev-parse", "HEAD").stdout.strip()
        self.state.write_text('{"comment_state": {}}\n')
        self.log = self.root / "push.log"
        shim = self.root / "git"
        shim.write_text('''#!/bin/bash
for arg in "$@"; do
    if [[ "$arg" == push ]]; then
        printf '%s\\n' "$@" > "$PUSH_LOG"
        exit 0
    fi
done
exec "$REAL_GIT" "$@"
''')
        shim.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}",
                        REAL_GIT=GIT, PUSH_LOG=str(self.log),
                        GITHUB_REPOSITORY="cryptoadvance/specter-diy-web-simulator",
                        GITHUB_REF="refs/heads/main", GITHUB_SERVER_URL="https://github.com",
                        PR_NUMBER="440")

    def git(self, *args, cwd=None):
        return subprocess.run([GIT, *args], cwd=cwd or self.pages, text=True,
                              check=True, capture_output=True)

    def writer(self, *args):
        return subprocess.run(["bash", str(SCRIPT), *args], cwd=self.root,
                              env=self.env, text=True, capture_output=True)

    def assert_rejected(self, *args):
        self.assertNotEqual(self.writer(*args).returncode, 0)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.git("rev-parse", "HEAD").stdout.strip(), self.before)

    def test_only_selected_state_and_pages_ref_are_written(self):
        result = self.writer("--single-pr")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("show", "--format=", "--name-only", "HEAD").stdout.strip(),
                         ".preview-state/pr/440.json")
        self.assertEqual(self.log.read_text().splitlines()[-3:],
                         ["push", "origin", "HEAD:refs/heads/gh-pages"])

    def test_wrong_ref_rejected(self):
        self.env["GITHUB_REF"] = "refs/heads/other"
        self.assert_rejected("--single-pr")

    def test_wrong_remote_rejected(self):
        self.git("remote", "set-url", "origin", "https://example.test/other.git")
        self.assert_rejected("--single-pr")

    def test_wrong_push_url_rejected(self):
        self.git("remote", "set-url", "--push", "origin", "https://example.test/other.git")
        self.assert_rejected("--single-pr")

    def test_multiple_push_urls_rejected(self):
        self.git("remote", "set-url", "--push", "origin", REMOTE)
        self.git("remote", "set-url", "--add", "--push", "origin", "https://example.test/other.git")
        self.assert_rejected("--single-pr")

    def test_no_changes_does_not_push(self):
        self.git("restore", str(self.state))
        self.assertEqual(self.writer("--single-pr").returncode, 0)
        self.assertFalse(self.log.exists())

    def test_invalid_pr_number_rejected(self):
        self.env["PR_NUMBER"] = "../other"
        self.assert_rejected("--single-pr")

    def test_unrelated_staged_changes_rejected(self):
        (self.pages / "unexpected.txt").write_text("no\n")
        self.git("add", "unexpected.txt")
        self.assert_rejected("--single-pr")

    def test_unrelated_staged_changes_rejected_by_publisher(self):
        (self.pages / "unexpected.txt").write_text("no\n")
        self.git("add", "unexpected.txt")
        self.assert_rejected()

    def test_publisher_can_save_multiple_pr_pointers(self):
        (self.state.parent / "441.json").write_text("{}\n")
        result = self.writer()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(self.git("show", "--format=", "--name-only", "HEAD").stdout.split()),
                         {".preview-state/pr/440.json", ".preview-state/pr/441.json"})


if __name__ == "__main__":
    unittest.main()
