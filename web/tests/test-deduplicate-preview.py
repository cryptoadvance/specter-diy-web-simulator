#!/usr/bin/env python3
"""Regression tests for the trusted preview reuse decision."""
from base64 import b64encode
from copy import deepcopy
from pathlib import Path
import json
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from deduplicate_preview import reuse_or_build

REPO = "cryptoadvance/specter-diy-web-simulator"
HEAD, BASE, SIM = "a" * 40, "b" * 40, "c" * 40
TIME = "2026-11-20T10:00:00Z"


class DeduplicationTests(unittest.TestCase):
    def setUp(self):
        self.request = dict(action="build", pr_number=440, head_sha=HEAD,
                            head_repository="fork/specter-diy", head_ref="feature",
                            base_repository="cryptoadvance/specter-diy",
                            base_sha=BASE, base_ref="master")
        self.state = dict(status="success", latest_action="build", latest_source_sha=HEAD,
                          head_repository=self.request["head_repository"], head_ref="feature",
                          base_repository=self.request["base_repository"], base_sha=BASE,
                          base_ref="master", simulator_repository=REPO, simulator_sha=SIM,
                          workflow_run_id=10, run_attempt=1, latest_request_id="original",
                          latest_source_updated_at=TIME,
                          successful_previews=[dict(head_sha=HEAD, simulator_sha=SIM,
                              source_repository=self.request["head_repository"], request_id="original",
                              workflow_run_id=10, run_attempt=1, source_updated_at=TIME,
                              preview_url=f"https://cryptoadvance.github.io/specter-diy-web-simulator/pr/440/{HEAD}-10-1/",
                              firmware_url=f"https://github.com/{REPO}/actions/runs/10/artifacts/20")])
        self.prior = dict(id=10, run_attempt=1, status="completed", conclusion="success",
                          path=".github/workflows/preview.yml", event="workflow_dispatch", head_sha=SIM)
        self.artifact = dict(id=20, expired=False, workflow_run={"id": 10},
                             expires_at="2099-01-01T00:00:00Z")
        self.pr = dict(state="OPEN", isDraft=False, createdAt="2026-10-01T00:00:00Z", headRefOid=HEAD,
                       baseRefOid=BASE, timelineItems={"nodes": []})
        self.status = dict(sha=HEAD, statuses=[dict(
            context="specter/firmware-build", state="success",
            target_url=f"https://github.com/{REPO}/actions/runs/10",
            creator={"login": "specter-firmware-status[bot]"})])
        preview = self.state["successful_previews"][0]
        self.public_status = dict(status="success", pr_number=440, source_sha=HEAD,
                                  source_repository=self.request["head_repository"],
                                  request_id="original", preview_url=preview["preview_url"],
                                  firmware_url=preview["firmware_url"],
                                  successful_previews=[deepcopy(preview)])
        self.pointer = dict(build=f"builds/fork/specter-diy/{HEAD}/", version="d" * 16)
        self.info = dict(source=dict(repository="fork/specter-diy", commit=HEAD),
                         simulator=dict(repository=REPO, commit=SIM),
                         artifact_set_sha256="d" * 64)
        self.page_unavailable = False
        self.calls = []
        self.unavailable = False

    def api(self, path, token, body=None):
        self.calls.append(path)
        if self.unavailable:
            raise OSError("API unavailable")
        if "/contents/" in path:
            raw = json.dumps(self.state).encode()
            return dict(type="file", path=".preview-state/pr/440.json", encoding="base64",
                        size=len(raw), content=b64encode(raw).decode())
        if path.endswith("/runs/10"):
            return self.prior
        if path.endswith(f"/commits/{HEAD}/status?per_page=100"):
            return self.status
        if path.endswith("/artifacts/20"):
            return self.artifact
        if path == "/graphql":
            return {"data": {"repository": {"pullRequest": self.pr}}}
        self.fail(f"unexpected API call: {path}")

    def page(self, url):
        self.calls.append(url)
        if self.page_unavailable:
            raise OSError("Pages unavailable")
        if url.endswith("/status/pr/440.json?verify_run=11"):
            return self.public_status
        if url.endswith("/browser/current.json?verify_run=11"):
            return self.pointer
        if url.endswith("/build-info.json?verify_run=11"):
            return self.info
        self.fail(f"unexpected Pages request: {url}")

    def check(self, force=False, attempt=1, status_enabled=True, **kwargs):
        return reuse_or_build(self.request, REPO, SIM, 11, attempt, force,
                              status_enabled, "token", self.api, page_fn=self.page, **kwargs)

    def test_identical_published_build_is_reused(self):
        self.assertTrue(self.check())

    def test_delete_force_and_rerun_do_not_reuse(self):
        self.assertFalse(self.check(force=True))
        self.assertFalse(self.check(attempt=2))
        self.request["action"] = "delete"
        self.assertFalse(self.check())
        self.assertEqual(self.calls, [])

    def test_identity_changes_require_build(self):
        for key in ("head_sha", "head_repository", "head_ref", "base_sha", "base_ref"):
            original = deepcopy(self.request)
            self.request[key] = "changed"
            self.assertFalse(self.check(), key)
            self.request = original
        self.state["simulator_sha"] = "d" * 40
        self.assertFalse(self.check())

    def test_failure_cancellation_and_eviction_require_build(self):
        for status in ("failure", "cancelled", "deleted", "capacity-evicted"):
            self.state["status"] = status
            self.assertFalse(self.check(), status)

    def test_state_written_before_failed_deployment_is_not_reused(self):
        for conclusion in ("failure", "cancelled", None):
            self.prior["conclusion"] = conclusion
            self.assertFalse(self.check())
        self.prior["conclusion"] = "success"
        self.prior["run_attempt"] = 2
        self.assertFalse(self.check())

    def test_expired_or_missing_artifact_is_not_reused(self):
        self.artifact["expired"] = True
        self.assertFalse(self.check())
        self.artifact["expired"] = False
        self.artifact["expires_at"] = "2000-01-01T00:00:00Z"
        self.assertFalse(self.check())
        self.artifact = {}
        self.assertFalse(self.check())

    def test_reopened_or_changed_pr_is_not_reused(self):
        self.pr["timelineItems"]["nodes"] = [{"createdAt": TIME}]
        self.assertFalse(self.check())
        self.pr["timelineItems"]["nodes"] = []
        self.pr["headRefOid"] = "d" * 40
        self.assertFalse(self.check())

    def test_reuse_requires_only_five_github_requests_and_three_pages_reads(self):
        self.assertTrue(self.check())
        self.assertEqual(len([path for path in self.calls if path.startswith("/")]), 5)
        self.assertEqual(len([path for path in self.calls if path.startswith("https://")]), 3)
        self.assertFalse(any("/jobs?" in path for path in self.calls))

    def test_current_firmware_status_must_match_expected_reporter_and_run(self):
        original = deepcopy(self.status)
        for key, value in (
            ("state", "pending"), ("state", "failure"), ("state", "error"),
            ("target_url", f"https://github.com/{REPO}/actions/runs/99"),
            ("creator", {"login": "other-app[bot]"}),
        ):
            self.status = deepcopy(original)
            self.status["statuses"][0][key] = value
            self.assertFalse(self.check(), key)
        self.status = dict(sha=HEAD, statuses=[])
        self.assertFalse(self.check())
        self.assertTrue(self.check(status_enabled=False))

    def test_configured_status_app_and_exact_sha(self):
        self.status["statuses"][0]["creator"]["login"] = "custom-status[bot]"
        self.assertFalse(self.check())
        self.assertTrue(self.check(status_bot_login="custom-status[bot]"))
        self.status["sha"] = "e" * 40
        self.assertFalse(self.check(status_bot_login="custom-status[bot]"))

    def test_public_status_must_match_current_published_result(self):
        for key, value in (("status", "capacity-evicted"), ("request_id", "stale"),
                           ("source_sha", "e" * 40), ("successful_previews", [])):
            original = deepcopy(self.public_status)
            self.public_status[key] = value
            self.assertFalse(self.check(), key)
            self.public_status = original

    def test_missing_or_mismatched_public_preview_requires_build(self):
        self.page_unavailable = True
        self.assertFalse(self.check())
        self.page_unavailable = False
        self.pointer["build"] = "builds/wrong/"
        self.assertFalse(self.check())
        self.pointer["build"] = f"builds/fork/specter-diy/{HEAD}/"
        self.info["simulator"]["commit"] = "e" * 40
        self.assertFalse(self.check())

    def test_noncanonical_preview_url_is_never_fetched(self):
        self.state["successful_previews"][0]["preview_url"] = "https://example.test/"
        self.assertFalse(self.check())
        self.assertFalse(any(url.startswith("https://") for url in self.calls))

    def test_draft_is_not_reused(self):
        self.pr["isDraft"] = True
        self.assertFalse(self.check())

    def test_lookup_failure_means_build_not_skip(self):
        self.unavailable = True
        self.assertFalse(self.check())

    def test_workflow_gates_all_expensive_and_reporting_jobs(self):
        workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/preview.yml").read_text()
        self.assertIn("group: preview-pr-" + "$" + "{{ inputs.pr_number }}", workflow)
        self.assertIn("queue: max", workflow)
        self.assertEqual(workflow.count("needs.validate.outputs.duplicate == 'false'"), 6)


if __name__ == "__main__":
    unittest.main()
