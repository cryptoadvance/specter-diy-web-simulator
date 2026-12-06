#!/usr/bin/env python3
"""Tests for the isolated PR frozen-source overlay and its runtime provenance."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import unittest


TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from prepare_trusted_browser_source import prepare, validate_frozen_source
from package_trusted_runtime import package as package_runtime


BASE_REPOSITORY = "alice/specter-diy"
HEAD_REPOSITORY = "bob/specter-diy"
SIMULATOR_REPOSITORY = "alice/specter-diy-web-simulator"
SIMULATOR_SHA = "b" * 40


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], check=True,
                            capture_output=True, text=True)
    return result.stdout.strip()


def checkout(root: Path, repository: str, files: dict[str, str]) -> str:
    root.mkdir(parents=True)
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "remote", "add", "origin", f"https://github.com/{repository}.git")
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(root, "add", ".")
    subprocess.run(["git", "-C", str(root), "commit", "-m", "fixture"],
                   check=True, capture_output=True)
    return git(root, "rev-parse", "HEAD")


class TrustedBrowserSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / "base"
        self.pr = self.root / "pr"
        generator = """from pathlib import Path
import os
Path('src/git_info.py').write_text('COMMIT = ' + repr(os.environ['SPECTER_GIT_COMMIT']) + '\\n')
"""
        self.base_sha = checkout(self.base, BASE_REPOSITORY, {
            "src/apps/manager.py": "BASE = True\n",
            "tools/embed_git_info.py": generator,
            "f469-disco/micropython/py/obj.h": "trusted C source\n",
        })
        self.head_sha = checkout(self.pr, HEAD_REPOSITORY, {
            "src/apps/manager.py": "PR = True\n",
            "src/wallets/__init__.py": "\n",
            # This must never replace or run instead of the trusted generator.
            "tools/embed_git_info.py": "raise RuntimeError('PR script executed')\n",
        })
        self.manifest_path = self.root / "frozen-source.json"

    def prepare_fixture(self):
        return prepare(self.base, self.pr, self.manifest_path,
                       BASE_REPOSITORY, self.base_sha,
                       HEAD_REPOSITORY, self.head_sha)

    def test_only_pr_python_tree_is_overlaid_and_bound_to_the_head_sha(self):
        manifest = self.prepare_fixture()
        self.assertEqual(git(self.base, "rev-parse", "HEAD"), self.base_sha)
        self.assertEqual((self.base / "src/apps/manager.py").read_text(), "PR = True\n")
        self.assertFalse((self.base / "src/apps/obsolete.py").exists())
        self.assertEqual((self.base / "f469-disco/micropython/py/obj.h").read_text(),
                         "trusted C source\n")
        self.assertEqual((self.base / "src/git_info.py").read_text(),
                         f"COMMIT = '{self.head_sha}'\n")
        self.assertEqual(manifest["source"], {
            "repository": HEAD_REPOSITORY,
            "commit": self.head_sha,
        })
        self.assertEqual(manifest["path"], "src")
        self.assertIn("git_info.py", manifest["files"])
        self.assertEqual(
            validate_frozen_source(self.manifest_path, self.base / "src",
                                   HEAD_REPOSITORY, self.head_sha)["tree_sha256"],
            manifest["tree_sha256"],
        )

    def test_rejects_wrong_head_commit_before_changing_base_tree(self):
        with self.assertRaisesRegex(ValueError, "validated commit"):
            prepare(self.base, self.pr, self.manifest_path,
                    BASE_REPOSITORY, self.base_sha,
                    HEAD_REPOSITORY, "f" * 40)
        self.assertEqual((self.base / "src/apps/manager.py").read_text(), "BASE = True\n")

    def test_rejects_missing_trusted_generator_before_changing_base_tree(self):
        (self.base / "tools/embed_git_info.py").unlink()
        with self.assertRaisesRegex(ValueError, "generator is missing"):
            self.prepare_fixture()
        self.assertEqual((self.base / "src/apps/manager.py").read_text(), "BASE = True\n")

    def test_rejects_non_integer_manifest_schema(self):
        self.prepare_fixture()
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        manifest["schema"] = True
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "does not match the validated PR"):
            validate_frozen_source(self.manifest_path, self.base / "src",
                                   HEAD_REPOSITORY, self.head_sha)

    def test_rejects_non_python_frozen_input(self):
        (self.pr / "src/apps/payload.bin").write_bytes(b"not Python")
        git(self.pr, "add", "src/apps/payload.bin")
        subprocess.run(["git", "-C", str(self.pr), "commit", "-m", "add non-Python input"],
                       check=True, capture_output=True)
        self.head_sha = git(self.pr, "rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "only regular Python files"):
            self.prepare_fixture()
        self.assertEqual((self.base / "src/apps/manager.py").read_text(), "BASE = True\n")

    def test_rejects_symlink_in_pr_frozen_source(self):
        link = self.pr / "src/apps/linked.py"
        try:
            link.symlink_to(self.pr / "src/apps/manager.py")
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"Symlink creation unavailable: {error}")
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.prepare_fixture()
        self.assertEqual((self.base / "src/apps/manager.py").read_text(), "BASE = True\n")

    def test_runtime_package_rechecks_frozen_source_and_records_both_revisions(self):
        self.prepare_fixture()
        web = self.root / "web"
        source_sha = self.base_sha
        build_path = f"builds/{BASE_REPOSITORY}/{source_sha}/"
        build = web / build_path
        build.mkdir(parents=True)
        artifacts = {}
        for name in ("micropython.js", "micropython.wasm", "micropython.data"):
            data = f"{name}:trusted-base-build".encode()
            (build / name).write_bytes(data)
            artifacts[name] = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
        artifact_set = sha256("".join(artifacts[name]["sha256"]
                                   for name in sorted(artifacts)).encode()).hexdigest()
        (build / "build-info.json").write_text(json.dumps({
            "source": {"repository": BASE_REPOSITORY, "commit": source_sha},
            "simulator": {"repository": SIMULATOR_REPOSITORY, "commit": SIMULATOR_SHA},
            "artifacts": artifacts,
            "artifact_set_sha256": artifact_set,
        }), encoding="utf-8")
        (web / "browser").mkdir()
        (web / "browser/current.json").write_text(json.dumps({
            "build": build_path,
            "version": artifact_set[:16],
        }), encoding="utf-8")
        output = self.root / "runtime"
        runtime = package_runtime(web, output, {
            "base_repository": BASE_REPOSITORY,
            "base_sha": source_sha,
            "base_ref": "master",
            "simulator_repository": SIMULATOR_REPOSITORY,
            "simulator_sha": SIMULATOR_SHA,
            "head_repository": HEAD_REPOSITORY,
            "head_sha": self.head_sha,
        }, self.base / "src", self.manifest_path)
        self.assertEqual(runtime["frozen_source"]["repository"], HEAD_REPOSITORY)
        self.assertEqual(runtime["frozen_source"]["commit"], self.head_sha)
        self.assertEqual(runtime["base_sha"], source_sha)

        (self.base / "src/apps/manager.py").write_text("changed after manifest\n")
        with self.assertRaisesRegex(ValueError, "do not match their recorded hashes"):
            package_runtime(web, self.root / "runtime-again", {
                "base_repository": BASE_REPOSITORY,
                "base_sha": source_sha,
                "base_ref": "master",
                "simulator_repository": SIMULATOR_REPOSITORY,
                "simulator_sha": SIMULATOR_SHA,
                "head_repository": HEAD_REPOSITORY,
                "head_sha": self.head_sha,
            }, self.base / "src", self.manifest_path)

    def test_runtime_package_rejects_invalid_pr_identity(self):
        self.prepare_fixture()
        metadata = {
            "base_repository": BASE_REPOSITORY,
            "base_sha": self.base_sha,
            "base_ref": "master",
            "simulator_repository": SIMULATOR_REPOSITORY,
            "simulator_sha": SIMULATOR_SHA,
            "head_repository": HEAD_REPOSITORY,
            "head_sha": self.head_sha,
        }
        for key, value in (("head_repository", "invalid"), ("head_sha", "f" * 39)):
            with self.subTest(key=key):
                invalid = dict(metadata, **{key: value})
                with self.assertRaisesRegex(ValueError, f"Invalid {key}"):
                    package_runtime(self.root / "missing-web", self.root / "invalid-runtime",
                                    invalid, self.base / "src", self.manifest_path)


if __name__ == "__main__":
    unittest.main()
