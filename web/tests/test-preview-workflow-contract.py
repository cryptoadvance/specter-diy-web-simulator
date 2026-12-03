#!/usr/bin/env python3
"""Static check for the service workflow's trust and ownership boundaries."""
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/preview.yml").read_text(encoding="utf-8")


def job(name):
    headings = list(re.finditer(r"^  ([A-Za-z0-9_-]+):$", WORKFLOW, re.MULTILINE))
    for index, heading in enumerate(headings):
        if heading.group(1) == name:
            end = headings[index + 1].start() if index + 1 < len(headings) else len(WORKFLOW)
            return WORKFLOW[heading.start():end]
    raise ValueError(f"workflow job not found: {name}")


class PreviewWorkflowContractTests(unittest.TestCase):
    def test_preview_jobs_use_the_verified_ubuntu_24_04_runner(self):
        for block in (
            job("validate"),
            job("report_firmware_pending"),
            job("build"),
            job("report_firmware_result"),
            job("trusted_runtime"),
            job("verify"),
            job("finalize"),
        ):
            with self.subTest(block=block.splitlines()[0]):
                self.assertIn("runs-on: ubuntu-24.04", block)

    def test_remote_service_dispatches_then_validates_live_pr(self):
        self.assertIn("workflow_dispatch:", WORKFLOW)
        self.assertNotIn("repository_dispatch:", WORKFLOW)
        self.assertIn("python3 web/tools/validate_preview_request.py", WORKFLOW)
        self.assertIn("DEFAULT_BRANCH:", WORKFLOW)
        for field in ("request_id", "base_repository", "base_sha", "base_ref",
                      "pr_number", "head_repository",
                      "head_sha", "head_ref", "source_updated_at"):
            self.assertIn(f"      {field}:", WORKFLOW)

    def test_untrusted_build_has_read_only_permissions_and_no_trusted_tests(self):
        build = job("build")
        self.assertIn("permissions:\n      contents: read", build)
        self.assertNotIn("contents: write", build)
        self.assertNotIn("actions: write", build)
        self.assertNotIn("pages: write", build)
        self.assertNotIn("id-token: write", build)
        self.assertNotIn("secrets.", build)
        self.assertIn("persist-credentials: false", build)
        self.assertIn("ref: ${{ needs.validate.outputs.head_sha }}", build)
        self.assertIn("nix develop -c make unix disco", build)
        self.assertIn("build-browser.sh", build)
        self.assertIn("test-browser-manifest.py", build)
        self.assertLess(
            build.index("write-browser-manifest.py"),
            build.index("test-browser-manifest.py"),
        )
        self.assertLess(
            build.index("test-browser-manifest.py"),
            build.index("Install firmware build dependencies"),
        )
        browser_builder = (ROOT / "web/browser/build-browser.sh").read_text()
        self.assertLess(
            browser_builder.index("write-browser-manifest.py"),
            browser_builder.index("test-browser-manifest.py"),
        )
        for trusted_test in ("test:browser", "test:provenance", "test:compat",
                             "test-network-policy.mjs", "test-usb-transport.mjs",
                             "go test ./..."):
            self.assertNotIn(trusted_test, build)

    def test_only_trusted_finalizer_holds_machine_user_token(self):
        finalize = job("finalize")
        self.assertIn("always()", finalize)
        self.assertIn("contents: write", finalize)
        self.assertIn("pages: write", finalize)
        self.assertIn("id-token: write", finalize)
        self.assertIn("python3 simulator/web/tools/publish_preview.py", finalize)
        self.assertIn("actions/deploy-pages@", finalize)
        self.assertIn("actions: write", finalize)
        self.assertIn("preview-publish-${{ github.repository }}", finalize)
        self.assertIn("queue: max", finalize)
        self.assertIn("needs.validate.outputs.base_repository == 'cryptoadvance/specter-diy'", finalize)
        self.assertIn("SPECTER_PREVIEW_BOT_TOKEN: ${{ secrets.SPECTER_PREVIEW_BOT_TOKEN }}", finalize)
        self.assertIn("SPECTER_PREVIEW_BOT_LOGIN: ${{ vars.SPECTER_PREVIEW_BOT_LOGIN }}", finalize)
        self.assertIn("python3 simulator/web/tools/report_preview.py", finalize)
        self.assertEqual(WORKFLOW.count("actions/create-github-app-token@"), 2)
        self.assertNotIn("permission-pull-requests: write", WORKFLOW)
        self.assertNotIn("SPECTER_PREVIEW_APP_", WORKFLOW)
        self.assertNotIn("issues: write", WORKFLOW)
        self.assertNotRegex(WORKFLOW, re.compile(r"^      pull-requests: write$", re.MULTILINE))
        status_jobs = (job("report_firmware_pending"), job("report_firmware_result"))
        for status_job in status_jobs:
            self.assertIn("environment: firmware-status", status_job)
            self.assertIn("actions/create-github-app-token@", status_job)
            self.assertIn("permission-statuses: write", status_job)
            self.assertIn("SPECTER_FIRMWARE_STATUS_APP_PRIVATE_KEY", status_job)
        non_status_jobs = (job("validate"), job("build"), job("trusted_runtime"),
                           job("verify"), finalize)
        for trusted_or_untrusted in non_status_jobs:
            self.assertNotIn("create-github-app-token", trusted_or_untrusted)
            self.assertNotIn("SPECTER_FIRMWARE_STATUS_APP_PRIVATE_KEY", trusted_or_untrusted)
        for job_without_machine_token in (
                job("validate"), *status_jobs, job("build"),
                job("trusted_runtime"), job("verify")):
            self.assertNotIn("SPECTER_PREVIEW_BOT_TOKEN", job_without_machine_token)
            self.assertNotIn("secrets.SPECTER_PREVIEW_BOT_TOKEN", job_without_machine_token)
        self.assertIn("actions: read", job("verify"))
        self.assertNotIn("repository: ${{ needs.validate.outputs.head_repository }}", finalize)
        self.assertNotIn("nix develop", finalize)
        self.assertNotIn("npm ", finalize)
        self.assertNotIn("node ", finalize)
        self.assertIn("python3 simulator/web/tools/prune_firmware_artifacts.py", finalize)
        self.assertLess(finalize.index("report_preview.py"),
                        finalize.index("prune_firmware_artifacts.py"))
        reporter = (ROOT / "web/tools/report_preview.py").read_text()
        self.assertIn('MARKER = "<!-- specter-web-simulator-preview -->"', reporter)
        self.assertIn("managed_comments(comments, expected_login)", reporter)
        self.assertIn('request_fn("DELETE",', reporter)
        self.assertIn('"PATCH", f"/repos/{repository}/issues/comments/', reporter)
        self.assertIn('"POST", f"/repos/{repository}/issues/{number}/comments"', reporter)
        self.assertIn("verify_machine_user(token, expected_login, request_fn)", reporter)
        self.assertIn("report_capacity_evictions", reporter)

    def test_trusted_javascript_uses_base_build_with_exact_pr_src_modules(self):
        runtime = job("trusted_runtime")
        self.assertIn("runs-on: ubuntu-24.04", runtime)
        self.assertIn("needs: [validate, report_firmware_pending]", runtime)
        self.assertIn("needs.report_firmware_pending.result == 'success'", runtime)
        self.assertIn("needs.report_firmware_pending.result == 'skipped'", runtime)
        self.assertIn("contents: read", runtime)
        self.assertNotIn("contents: write", runtime)
        self.assertNotIn("secrets.", runtime)
        self.assertIn("ref: ${{ needs.validate.outputs.base_sha }}", runtime)
        self.assertIn("repository: ${{ needs.validate.outputs.base_repository }}", runtime)
        self.assertIn("repository: ${{ needs.validate.outputs.head_repository }}", runtime)
        self.assertIn("ref: ${{ needs.validate.outputs.head_sha }}", runtime)
        self.assertIn("sparse-checkout-cone-mode: false", runtime)
        self.assertIn("            /src/", runtime)
        self.assertIn("submodules: false", runtime)
        self.assertIn("SIMULATOR_COMMIT: ${{ github.sha }}", runtime)
        self.assertIn("prepare_trusted_browser_source.py", runtime)
        self.assertIn("FROZEN_SOURCE_MANIFEST", runtime)
        self.assertNotIn("make unix disco", runtime)
        self.assertIn("SPECTER_GIT_COMMIT", (ROOT / "web/tools/prepare_trusted_browser_source.py").read_text())
        self.assertIn("frozen_source", (ROOT / "web/tools/package_trusted_runtime.py").read_text())
        self.assertIn("frozen_source", (ROOT / "web/tools/publish_preview.py").read_text())
        self.assertLess(
            runtime.index("prepare_trusted_browser_source.py"),
            runtime.index("Build trusted JavaScript against validated PR src modules"),
        )
        self.assertIn("package_trusted_runtime.py", runtime)
        self.assertNotIn("pip install", runtime)
        self.assertNotIn("requirements.txt", runtime)
        self.assertIn("name: trusted-micropython-runtime-${{ github.run_attempt }}", runtime)

        build = job("build")
        self.assertIn("package_browser.py", build)
        self.assertIn('ARTIFACTS = ("micropython.wasm", "micropython.data")',
                      (ROOT / "web/tools/package_browser.py").read_text())
        finalize = job("finalize")
        self.assertIn("needs: [validate, build, trusted_runtime, verify]", finalize)
        self.assertIn("name: ${{ needs.trusted_runtime.outputs.runtime_name }}", finalize)
        self.assertIn("replace_glue(extracted", (ROOT / "web/tools/publish_preview.py").read_text())

        verify = job("verify")
        self.assertIn("needs: [validate, build, trusted_runtime]", verify)
        self.assertIn("runs-on: ubuntu-24.04", verify)
        self.assertIn("actions: read", verify)
        self.assertIn("contents: read", verify)
        self.assertIn("pull-requests: read", verify)
        self.assertIn("ACTION: ${{ needs.validate.outputs.action }}", verify)
        self.assertNotIn("contents: write", verify)
        self.assertNotIn("pages: write", verify)
        self.assertNotIn("secrets.", verify)
        self.assertNotIn("repository: ${{ needs.validate.outputs.head_repository }}", verify)
        self.assertNotIn("requirements.txt", verify)
        self.assertNotIn("nix develop", verify)
        self.assertIn("python3 simulator/web/tools/publish_preview.py", verify)
        self.assertIn("*test-browser-manifest.py", verify)
        self.assertIn("test:browser", verify)
        self.assertIn("test-network-policy.mjs", verify)
        self.assertIn("test-usb-transport.mjs", verify)
        self.assertIn("go test ./...", verify)
        self.assertIn("needs.verify.result == 'success'", finalize)
        self.assertIn("!cancelled()", verify)
        self.assertIn("needs.build.result == 'success'", verify)
        self.assertIn("needs.trusted_runtime.result == 'success'", verify)

    def test_live_pr_metadata_fetch_is_authenticated_in_trusted_jobs(self):
        validate = job("validate")
        finalize = job("finalize")
        verify = job("verify")
        self.assertIn("pull-requests: read", validate)
        self.assertIn("GH_TOKEN: ${{ github.token }}", validate)
        self.assertIn("pull-requests: read", verify)
        self.assertIn("GH_TOKEN: ${{ github.token }}", verify)
        self.assertIn("pull-requests: read", finalize)
        self.assertIn("GH_TOKEN: ${{ github.token }}", finalize)
        request_tool = (ROOT / "web/tools/validate_preview_request.py").read_text()
        self.assertIn('headers["Authorization"] = f"Bearer {token}"', request_tool)

    def test_timeout_and_global_build_limits(self):
        build = job("build")
        runtime = job("trusted_runtime")
        finalize = job("finalize")
        self.assertIn("timeout-minutes: 180", build)
        for block, group in ((build, "preview-build-global-"),
                             (runtime, "preview-runtime-global-")):
            self.assertIn(group, block)
            self.assertIn("cancel-in-progress: false", block)
            self.assertIn("queue: max", block)
            self.assertIn("Revalidate queued request", block)
        self.assertIn("timeout-minutes: 10", finalize)
        self.assertLess(180, 210)

    def test_emsdk_is_pinned_and_summary_uses_printf(self):
        build = job("build")
        pin = (ROOT / ".preview-config/emsdk-commit").read_text().strip()
        self.assertRegex(pin, r"^[a-f0-9]{40}$")
        self.assertIn("fetch --depth 1 origin refs/tags/3.1.74", build)
        self.assertIn('rev-parse HEAD)" = "$(cat simulator/.preview-config/emsdk-commit)', build)
        self.assertIn("emsdk install 3.1.74", build)
        finalize = job("finalize")
        self.assertIn("printf 'Request:", finalize)
        self.assertNotRegex(finalize, r'echo\s+"[^\n]*`')

    def test_pr_preview_csp_removes_local_virtual_host_from_connect_sources(self):
        import sys
        tools_path = str(ROOT / "web/tools")
        if tools_path not in sys.path:
            sys.path.insert(0, tools_path)
        from preview_csp import restrict_preview_csp
        stable = (ROOT / "web/index.html").read_text(encoding="utf-8")
        preview = restrict_preview_csp(stable)
        stable_policy = re.search(
            r'http-equiv="Content-Security-Policy" content="([^"]+)', stable
        ).group(1)
        preview_policy = re.search(
            r'http-equiv="Content-Security-Policy" content="([^"]+)', preview
        ).group(1)
        self.assertIn("ws://127.0.0.1:8788", stable_policy)
        self.assertIn("connect-src 'self'", preview_policy)
        self.assertNotIn("127.0.0.1:8788", preview_policy)
        self.assertNotIn("localhost:8788", preview_policy)

    def test_production_reporting_does_not_silently_skip_missing_bot_config(self):
        reporter_step = WORKFLOW.split(
            "- name: Update the single machine-user preview comment", 1
        )[1].split("        env:", 1)[0]
        self.assertIn("steps.deployment.outcome == 'success'", reporter_step)
        self.assertNotIn("vars.SPECTER_PREVIEW_BOT_LOGIN != ''", reporter_step)
        self.assertIn("SPECTER_PREVIEW_BOT_TOKEN", WORKFLOW)
        self.assertIn("SPECTER_PREVIEW_BOT_LOGIN", WORKFLOW)

    def test_actions_are_immutable_and_virtual_host_pin_is_consistent(self):
        uses = re.findall(r"uses:\s+[^\s@]+@([^\s#]+)", WORKFLOW)
        self.assertTrue(uses)
        self.assertTrue(all(re.fullmatch(r"[a-f0-9]{40}", value) for value in uses), uses)
        pin = (ROOT / ".preview-config/virtual-host-commit").read_text().strip()
        self.assertEqual(pin, "3cf3ecd58a97da0f2cc4b7586ca33abf02f68372")
        self.assertIn(f"ref: {pin}", WORKFLOW)

    def test_preview_urls_are_per_attempt_and_only_latest_page_is_retained(self):
        publisher = (ROOT / "web/tools/publish_preview.py").read_text()
        self.assertIn('pages / "pr" / str(request["pr_number"]) / revision', publisher)
        self.assertIn('_remove_superseded_previews(pages, request["pr_number"], revision)', publisher)
        self.assertIn('"successful_previews": [] if effective == "deleted" else successful', publisher)
        self.assertIn('"latest_run_url": run_url', publisher)
        pruner = (ROOT / "web/tools/prune_pages.py").read_text()
        self.assertIn("PAGES_BUDGET_BYTES = 950_000_000", pruner)
        self.assertIn("_remove_tree(pages, pages / \"pr\" / str(pr_number))", pruner)
        self.assertIn("prune_pages.py", WORKFLOW)
        self.assertIn("report-capacity-evictions", WORKFLOW)
        self.assertIn("PAGES_DIR", WORKFLOW)
        self.assertIn('os.environ["PR_NUMBER"] / "-".join((os.environ["EXPECTED_SHA"], os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]))', WORKFLOW)
        self.assertIn('"$PAGES_DIR/pr/$PR_NUMBER/$HEAD_SHA-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"', WORKFLOW)
        self.assertIn("workflow_run_id", publisher)
        staging = (ROOT / "web/tools/stage_pages_site.py").read_text()
        self.assertIn('("pr", "status")', staging)
        self.assertNotIn(".preview-state", staging)

    def test_reruns_use_producer_attempt_artifact_names(self):
        for producer, output, prefix in (
                ("build", "browser_name", "browser-preview-payload"),
                ("trusted_runtime", "runtime_name", "trusted-micropython-runtime")):
            with self.subTest(producer=producer):
                name = prefix + "-${{ github.run_attempt }}"
                self.assertIn(f"{output}: {name}", job(producer))
                self.assertIn(f"name: {name}", job(producer))
                download = "name: ${{ needs." + producer + ".outputs." + output + " }}"
                for consumer in ("verify", "finalize"):
                    self.assertIn(download, job(consumer))
                    self.assertNotIn(f"name: {name}", job(consumer))
                self.assertNotIn(f"name: {prefix}\n", WORKFLOW)
        finalize = job("finalize")
        self.assertIn("name: github-pages-${{ github.run_attempt }}", finalize)
        self.assertIn("artifact_name: github-pages-${{ github.run_attempt }}", finalize)
        self.assertNotIn("overwrite: true", WORKFLOW)

    def test_only_latest_firmware_artifact_is_retained_per_pr(self):
        build = job("build")
        finalize = job("finalize")
        self.assertIn("retention-days: 90", build)
        self.assertIn("firmware_build_result: ${{ steps.record_firmware.outcome }}", build)
        self.assertIn(
            "name: ${{ steps.record_firmware.outputs.firmware_name }}",
            build,
        )
        self.assertIn("firmware_name: ${{ steps.record_firmware.outputs.firmware_name }}", build)
        self.assertIn("id: record_firmware", build)
        self.assertEqual(WORKFLOW.count("name: ${{ needs.build.outputs.firmware_name }}"), 2)
        self.assertNotIn("overwrite: true", build)
        self.assertIn("FIRMWARE_ARTIFACTS_TO_PRUNE", finalize)
        self.assertIn('"successful_previews": [] if effective == "deleted" else successful',
                      (ROOT / "web/tools/publish_preview.py").read_text())


if __name__ == "__main__":
    unittest.main()
