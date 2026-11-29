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
                              preview_url="https://example.test/preview/",
                              firmware_url=f"https://github.com/{REPO}/actions/runs/10/artifacts/20")])
        self.prior = dict(id=10, run_attempt=1, status="completed", conclusion="success",
                          path=".github/workflows/preview.yml", event="workflow_dispatch", head_sha=SIM)
        self.artifact = dict(id=20, expired=False, workflow_run={"id": 10},
                             expires_at="2099-01-01T00:00:00Z")
        self.jobs = {"jobs": [{"name": "Report Specter firmware build result", "conclusion": "success"}]}
        self.pr = dict(state="OPEN", createdAt="2026-10-01T00:00:00Z", headRefOid=HEAD,
                       baseRefOid=BASE, timelineItems={"nodes": []})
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
        if "/jobs?" in path:
            return self.jobs
        if path.endswith("/artifacts/20"):
            return self.artifact
        if path == "/graphql":
            return {"data": {"repository": {"pullRequest": self.pr}}}
        self.fail(f"unexpected API call: {path}")

    def check(self, force=False, attempt=1, status_enabled=True):
        return reuse_or_build(self.request, REPO, SIM, 11, attempt, force,
                              status_enabled, "token", self.api)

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

    def test_status_reporting_must_have_succeeded_when_enabled(self):
        self.jobs["jobs"][0]["conclusion"] = "skipped"
        self.assertFalse(self.check())
        self.assertTrue(self.check(status_enabled=False))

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
