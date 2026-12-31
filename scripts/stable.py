#!/usr/bin/env python3
"""Preview, publish or verify an immutable-by-convention local release. Never switch clients."""
from __future__ import annotations

import argparse
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parent.parent
# Publish only the distribution, never client configs, local scratch files or .git.
FILES = (
    "LICENSE", "README.md", "AI_SETUP.md", "AGENTS.md", "multi-agent.md", "templates/AGENTS.md",
    "scripts/README.md", "scripts/guard_diff_hook.py", "scripts/handoff.py",
    "scripts/safe_diff.py", "scripts/setup_project.py",
)
ONBOARD_FILES = ("CLAUDE.md", "GEMINI.md", "scripts/onboard.py", "scripts/managed_hooks.py",
                 "scripts/preflight.sh", "scripts/preflight.ps1")
FILES += ONBOARD_FILES
TESTS = tuple("scripts/test_" + Path(f).name for f in FILES if f.endswith(".py"))


def snapshot(source: Path, ref: str) -> tuple[str, dict[str, bytes]]:
    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=source, capture_output=True, check=True
        ).stdout

    commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode("ascii").strip()
    # Releases predating onboarding must still be exportable for rollback.
    names = FILES + TESTS
    if not git("ls-tree", "--name-only", commit, "--", "scripts/onboard.py", "scripts/managed_hooks.py"):
        names = tuple(name for name in names if name not in ONBOARD_FILES
                      and name not in ("scripts/test_onboard.py", "scripts/test_managed_hooks.py"))
    data = git("archive", "--format=zip", commit, "--", *names)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = {name: archive.read(name) for name in names}
    for name, content in files.items():
        if name.endswith(".py"):
            compile(content, name, "exec")
    return commit, files


def publish(source: Path, root: Path, ref: str, expected: str | None) -> Path:
    source, root = source.resolve(), root.resolve()
    if source == root or source in root.parents:
        raise ValueError("Use a release root outside the development checkout.")
    commit, files = snapshot(source, ref)
    dst = root / commit
    if expected is not None and expected != commit:
        raise ValueError("Commit changed since preview. Recheck the approved revision.")
    if dst.is_symlink() or dst.exists():
        # Never repair a modified release in place. Extra Python files could shadow imports.
        if dst.is_symlink() or not dst.is_dir() or dst.resolve() != dst:
            raise ValueError("Unsafe release directory.")
        for folder in (dst, dst / "scripts", dst / "templates"):
            if not folder.is_dir() or folder.is_symlink() or folder.resolve() != folder:
                raise ValueError(f"Unexpected release directory: {folder}")
            for entry in folder.iterdir():
                name = entry.relative_to(dst).as_posix()
                if name in ("scripts", "templates"):
                    continue
                if name == "scripts/__pycache__":
                    raise ValueError("Unexpected release entry: scripts/__pycache__. "
                                     "Use a clean release root and run tests with python -B.")
                if name not in files or entry.is_symlink() or not entry.is_file():
                    raise ValueError(f"Unexpected release entry: {entry}")
        if any((dst / name).read_bytes() != data for name, data in files.items()):
            raise ValueError("Modified release. Preserved existing files.")
        status = "VERIFIED"
    elif expected is None:
        status = "PREVIEW"
    else:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as temp:
            stage = Path(temp) / "release"
            for name, content in files.items():
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                if target.read_bytes() != content:
                    raise OSError(f"Release verification failed: {name}")
            # Windows can still hold a just-written script open. Never replace a release.
            for attempt in range(4):
                try:
                    stage.rename(dst)
                    break
                except PermissionError:
                    if sys.platform != "win32" or dst.exists() or attempt == 3:
                        raise
                    time.sleep(0.1 * (attempt + 1))
        status = "PUBLISHED"
    print(f"[STABLE={status}] {dst}\n[COMMIT] {commit}\n[CLIENTS=UNCHANGED]")
    return dst


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--root", type=Path, required=True, help="Separate directory containing versioned copies")
    parser.add_argument("--ref", required=True, help="Reviewed local commit or tag")
    parser.add_argument("--expect-commit", help="Publish only this full commit ID from preview. Default: read-only.")
    args = parser.parse_args()
    try:
        publish(ROOT, args.root, args.ref, args.expect_commit)
    except (ValueError, OSError, subprocess.CalledProcessError, zipfile.BadZipFile, KeyError, SyntaxError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
