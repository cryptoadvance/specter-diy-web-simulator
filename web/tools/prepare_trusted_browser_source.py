#!/usr/bin/env python3
"""Copy only the validated PR's frozen src modules into the trusted base tree."""
from hashlib import sha256
from pathlib import Path, PurePosixPath
import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys


REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHA_RE = re.compile(r"^[a-f0-9]{40}$")
TREE_SHA_RE = re.compile(r"^[a-f0-9]{64}$")
MAX_SOURCE_MANIFEST_BYTES = 2_000_000


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _repository_from_remote(root: Path) -> str:
    remote = _git(root, "remote", "get-url", "origin").rstrip("/").removesuffix(".git")
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        r"(?P<repository>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
        remote,
    )
    if not match:
        raise ValueError("Checkout origin is not a GitHub repository URL")
    return match.group("repository")


def _checkout(root: Path, repository: str, commit: str, label: str) -> Path:
    if not REPOSITORY_RE.fullmatch(repository) or not SHA_RE.fullmatch(commit):
        raise ValueError(f"Invalid expected {label} repository or commit")
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"{label.capitalize()} checkout is missing or unsafe")
    root = root.resolve()
    if Path(_git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError(f"{label.capitalize()} path is not a repository root")
    if _git(root, "rev-parse", "HEAD") != commit:
        raise ValueError(f"{label.capitalize()} checkout does not match the validated commit")
    if _repository_from_remote(root).lower() != repository.lower():
        raise ValueError(f"{label.capitalize()} checkout does not match the validated repository")
    return root


def _file_records(root: Path) -> dict[str, dict[str, object]]:
    """Hash the Python-only frozen input tree, rejecting links and special files."""
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Frozen source directory is missing or unsafe")
    records: dict[str, dict[str, object]] = {}

    def walk_error(error: OSError) -> None:
        raise error

    for current, directories, filenames in os.walk(root, topdown=True, followlinks=False,
                                                   onerror=walk_error):
        current_path = Path(current)
        directories.sort()
        filenames.sort()
        for name in directories:
            path = current_path / name
            if path.is_symlink() or not path.is_dir():
                raise ValueError("Frozen source contains a symlink or non-directory")
        for name in filenames:
            path = current_path / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("Frozen source contains a symlink or non-file")
            if not stat.S_ISREG(path.lstat().st_mode) or path.suffix != ".py":
                raise ValueError("Frozen source may contain only regular Python files")
            relative = path.relative_to(root).as_posix()
            pure = PurePosixPath(relative)
            if (pure.is_absolute() or str(pure) != relative or
                    any(part in ("", ".", "..") for part in pure.parts)):
                raise ValueError("Frozen source contains an unsafe path")
            data = path.read_bytes()
            records[relative] = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
    if not records:
        raise ValueError("Frozen source tree is empty")
    return records


def _tree_sha256(records: dict[str, dict[str, object]]) -> str:
    canonical = json.dumps(records, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(canonical).hexdigest()


def _write_manifest(path: Path, value: dict) -> None:
    if path.is_symlink():
        raise ValueError("Frozen source manifest path is a symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    if temporary.is_symlink():
        raise ValueError("Temporary frozen source manifest path is a symlink")
    contents = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if len(contents) > MAX_SOURCE_MANIFEST_BYTES:
        raise ValueError("Frozen source manifest exceeds size limit")
    temporary.write_bytes(contents)
    os.replace(temporary, path)


def prepare(base_source: Path, pr_source: Path, manifest_path: Path,
            base_repository: str, base_sha: str,
            head_repository: str, head_sha: str) -> dict:
    """Overlay only PR Python modules; run the metadata generator from base."""
    base = _checkout(base_source, base_repository, base_sha, "base")
    head = _checkout(pr_source, head_repository, head_sha, "PR head")
    base_src = base / "src"
    head_src = head / "src"
    source_records = _file_records(head_src)
    # Check every trusted prerequisite before modifying the base checkout.
    generator = base / "tools" / "embed_git_info.py"
    if generator.is_symlink() or not generator.is_file():
        raise ValueError("Trusted source metadata generator is missing or unsafe")

    if base_src.is_symlink() or (base_src.exists() and not base_src.is_dir()):
        raise ValueError("Base frozen source path is unsafe")
    if base_src.exists():
        shutil.rmtree(base_src)
    base_src.mkdir()
    for relative, expected in source_records.items():
        source_file = head_src / PurePosixPath(relative)
        target_file = base_src / PurePosixPath(relative)
        data = source_file.read_bytes()
        if (len(data) != expected["bytes"] or
                sha256(data).hexdigest() != expected["sha256"]):
            raise ValueError("PR frozen source changed while it was being copied")
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_bytes(data)

    # This generator is from the exact validated base checkout. PR files are
    # never imported or executed; only the trusted generator creates git_info.py.
    environment = os.environ.copy()
    environment.pop("SPECTER_GIT_REPOSITORY", None)
    environment.pop("SPECTER_GIT_BRANCH", None)
    environment["SPECTER_GIT_COMMIT"] = head_sha
    subprocess.run([sys.executable, str(generator)], cwd=base, env=environment, check=True)

    final_records = _file_records(base_src)
    manifest = {
        "schema": 1,
        "source": {"repository": head_repository, "commit": head_sha},
        "path": "src",
        "files": final_records,
        "tree_sha256": _tree_sha256(final_records),
    }
    _write_manifest(manifest_path, manifest)
    return manifest


def validate_frozen_source(manifest_path: Path, source_dir: Path,
                           expected_repository: str, expected_commit: str) -> dict:
    """Verify the copied and generated source tree against its build record."""
    if (not REPOSITORY_RE.fullmatch(expected_repository) or
            not SHA_RE.fullmatch(expected_commit)):
        raise ValueError("Invalid expected frozen source repository or commit")
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("Frozen source manifest is missing or unsafe")
    if manifest_path.stat().st_size > MAX_SOURCE_MANIFEST_BYTES:
        raise ValueError("Frozen source manifest exceeds size limit")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or set(manifest) != {
            "schema", "source", "path", "files", "tree_sha256"}:
        raise ValueError("Malformed frozen source manifest")
    source = manifest["source"]
    if (type(manifest["schema"]) is not int or manifest["schema"] != 1 or
            manifest["path"] != "src" or
            not isinstance(source, dict) or
            source != {"repository": expected_repository, "commit": expected_commit}):
        raise ValueError("Frozen source manifest does not match the validated PR")
    records = manifest["files"]
    if not isinstance(records, dict) or not records:
        raise ValueError("Frozen source manifest has no files")
    for relative, record in records.items():
        pure = PurePosixPath(relative)
        if (not isinstance(relative, str) or pure.is_absolute() or str(pure) != relative or
                any(part in ("", ".", "..") for part in pure.parts) or
                pure.suffix != ".py" or not isinstance(record, dict) or
                set(record) != {"bytes", "sha256"} or
                type(record["bytes"]) is not int or record["bytes"] < 0 or
                not isinstance(record["sha256"], str) or
                not TREE_SHA_RE.fullmatch(record["sha256"])):
            raise ValueError("Malformed frozen source file record")
    expected_tree_sha = _tree_sha256(records)
    if manifest["tree_sha256"] != expected_tree_sha:
        raise ValueError("Frozen source manifest tree hash is invalid")
    actual_records = _file_records(source_dir)
    if actual_records != records:
        raise ValueError("Frozen source files do not match their recorded hashes")
    return {
        "repository": expected_repository,
        "commit": expected_commit,
        "path": "src",
        "file_count": len(records),
        "tree_sha256": expected_tree_sha,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-source", type=Path, required=True)
    parser.add_argument("--pr-source", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--base-repository", required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--head-repository", required=True)
    parser.add_argument("--head-sha", required=True)
    args = parser.parse_args()
    prepare(args.base_source, args.pr_source, args.manifest,
            args.base_repository, args.base_sha,
            args.head_repository, args.head_sha)


if __name__ == "__main__":
    main()
