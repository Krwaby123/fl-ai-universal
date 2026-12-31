#!/usr/bin/env python3
"""Zero-dependency, context-budgeted Git diff & file preview tool for AI workflows.

Design goals:
  1. Cross-repo universal: run against any Git repository (--repo <path>, default cwd)
     without requiring project-specific docs or copying scripts into the target repo.
  2. Strictly read-only: never modifies the Git index (never runs `git add`).
  3. Full visibility: covers unstaged changes, staged changes, and untracked new files
     (`??`), plus committed ranges via `--base <ref>`.
  4. Physical context-budget guardrails:
     - Hard total byte cap (default 12 KB) and per-file line/byte caps.
     - Truncated diffs retain all hunk headers (line ranges & function context) + drill-down cmd.
     - Automatically filters lockfiles, build artifacts, binaries,
       oversized data files, and deleted-file bulk bodies while keeping the top manifest 100% transparent.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


def python_command() -> str:
    """Prefer the interpreter that actually ran, even when another command is stale."""
    names = ("python", "python3") if os.name == "nt" else ("python3", "python")
    for name in names:
        binary = shutil.which(name)
        try:
            if binary and os.path.samefile(binary, sys.executable):
                return name
        except OSError:
            continue
    if os.name == "nt" and shutil.which("py"):
        return "py -3"
    return next((n for n in names if shutil.which(n)), names[0])


if sys.platform.startswith("win"):
    for _stream_name in ("stdin", "stdout", "stderr"):
        _stream = getattr(sys, _stream_name, None)
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


DEFAULT_MAX_BYTES = 12288          # 12 KB (~3,000 tokens)
DEFAULT_MAX_FILE_LINES = 150       # per-file diff / preview line cap
DEFAULT_MAX_NEW_BYTES = 6144       # 6 KB raw size cap for auto-previewing untracked files
DEFAULT_LARGE_DATA_BYTES = 20480   # 20 KB cap before data files (.json/.csv/.sql/...) become noise
DEFAULT_MAX_UNTRACKED_PER_DIR = 30
DEFAULT_MAX_HUNK_HEADERS = 25
LINE_SCAN_IO_CAP_BYTES = 2 * 1024 * 1024  # 2 MB cap for exact line counting

LOCK_FILENAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock",
    "poetry.lock", "pipfile.lock", "uv.lock", "pdm.lock", "cargo.lock",
    "go.sum", "composer.lock", "gemfile.lock", "flake.lock", "gradle.lockfile",
    "packages.lock.json", "mix.lock", "pubspec.lock", "podfile.lock",
}

NOISE_DIR_NAMES = {
    ".git", "node_modules", "dist", "build", "target", "__pycache__",
    ".venv", "venv", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".tox", ".gradle", ".idea", ".next", ".nuxt", "coverage", "htmlcov",
    ".terraform", ".cache", "out",
}

BINARY_AND_MINIFIED_SUFFIXES = (
    ".min.js", ".min.css", ".map",
    ".pyc", ".pyo", ".class", ".jar", ".war", ".ear",
    ".exe", ".dll", ".so", ".dylib", ".o", ".obj", ".a", ".lib", ".bin", ".wasm",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff", ".svgz",
    ".pdf", ".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".bz2", ".xz",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".db", ".sqlite", ".sqlite3", ".parquet", ".pkl", ".pickle", ".npy", ".npz",
    ".h5", ".pt", ".pth", ".onnx", ".xls", ".xlsx", ".doc", ".docx", ".ppt", ".pptx",
)

LARGE_DATA_EXTS = {
    ".csv", ".tsv", ".jsonl", ".ndjson", ".json", ".sql", ".xml", ".log",
}

CONFIG_EXTS = {
    ".sql", ".json", ".yml", ".yaml", ".toml", ".xml", ".properties", ".ini", ".cfg", ".conf", ".env",
}
CONFIG_NAMES = {
    "dockerfile", "makefile", "gnumakefile", "justfile", "cmakelists.txt",
    "pom.xml", "build.gradle", "build.gradle.kts", "pyproject.toml", "package.json",
}
DOC_EXTS = {".md", ".rst", ".txt", ".adoc"}

# Office / document binaries keep metadata rows in NON-GIT mode (never silently dropped).
OFFICE_NON_GIT_EXTS = {".docx", ".xlsx", ".xls", ".doc", ".pptx", ".ppt", ".pdf"}

# Windows reparse/offline attribute flags (used to skip junctions, links and cloud placeholders).
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_UNSAFE_ATTR_MASK = (
    FILE_ATTRIBUTE_REPARSE_POINT
    | FILE_ATTRIBUTE_OFFLINE
    | FILE_ATTRIBUTE_RECALL_ON_OPEN
    | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)

DEFAULT_SCAN_MAX_ENTRIES = 2000
DEFAULT_SCAN_MAX_DEPTH = 8
DEFAULT_SCAN_MAX_SECONDS = 5.0


class GitCommandError(RuntimeError):
    """Raised when a *required* read-only Git query fails (must never be masked as Clean)."""


@dataclass
class GitProbeResult:
    status: str  # OK | NO_GIT_CLI | NOT_A_REPO | UNREADABLE
    repo_root: Path | None = None
    info_exclude: Path | None = None
    reason: str | None = None


@dataclass
class ScanBudget:
    max_entries: int = DEFAULT_SCAN_MAX_ENTRIES
    max_depth: int = DEFAULT_SCAN_MAX_DEPTH
    max_seconds: float = DEFAULT_SCAN_MAX_SECONDS
    seen_entries: int = 0
    skipped_unreadable: int = 0
    skipped_special: int = 0
    hit_entry_cap: bool = False
    hit_depth_cap: bool = False
    hit_time_cap: bool = False
    started_at: float = field(default_factory=time.monotonic)
    filtered: dict[str, int] = field(default_factory=dict)

    def over_time(self) -> bool:
        if time.monotonic() - self.started_at > self.max_seconds:
            self.hit_time_cap = True
            return True
        return False

    def add_filtered(self, kind: str, count: int = 1) -> None:
        self.filtered[kind] = self.filtered.get(kind, 0) + count

    @property
    def partial(self) -> bool:
        return bool(
            self.hit_entry_cap
            or self.hit_depth_cap
            or self.hit_time_cap
            or self.skipped_unreadable > 0
            or self.skipped_special > 0
        )


@dataclass
class DiskItem:
    rel_path: str
    is_dir: bool = False
    size: int | None = None
    mtime: float | None = None
    office: bool = False
    skip_reason: str | None = None
    collapsed_count: int | None = None


@dataclass
class ScanState:
    partial: bool = False
    warning: str = ""
    budget: ScanBudget = field(default_factory=lambda: ScanBudget())


@dataclass
class ChangeEntry:
    path: str
    status: str  # M, A, D, R, ??, etc.
    xy: str | None = None  # Original index/worktree columns for tracked paths in git status.
    orig_path: str | None = None
    added: int | None = None
    deleted: int | None = None
    is_binary: bool = False
    file_size: int | None = None
    line_count: int | None = None
    line_count_capped: bool = False
    body_truncated: bool = False
    skip_reason: str | None = None
    priority: int = 0
    collapsed_count: int | None = None


@dataclass
class Config:
    max_bytes: int = DEFAULT_MAX_BYTES
    max_file_lines: int = DEFAULT_MAX_FILE_LINES
    max_new_bytes: int = DEFAULT_MAX_NEW_BYTES
    large_data_bytes: int = DEFAULT_LARGE_DATA_BYTES
    max_untracked_per_dir: int = DEFAULT_MAX_UNTRACKED_PER_DIR
    extra_ignore_globs: list[str] = field(default_factory=list)


def load_config(repo_root: Path | None) -> Config:
    cfg = Config()
    candidates: list[Path] = [Path.home() / ".ai-tools" / "safe_diff.json"]
    if repo_root is not None:
        candidates.append(repo_root / ".agents" / "safe_diff.json")
    for layer, path in enumerate(candidates):
        if layer and repo_root is not None and _unsafe_below(repo_root, path):
            continue
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        # Local preferences set the ceiling. A reviewed repository may only lower it.
        for key, minimum in (("max_bytes", 512), ("max_file_lines", 10), ("max_new_bytes", 512),
                             ("large_data_bytes", 1024), ("max_untracked_per_dir", 1)):
            value = data.get(key)
            if type(value) is int and value >= minimum:
                setattr(cfg, key, min(value, getattr(cfg, key)) if layer else value)
        extra = data.get("extra_ignore_globs")
        if isinstance(extra, list):
            cfg.extra_ignore_globs.extend(str(x) for x in extra if x)
    return cfg


def run_git(
    repo_root: Path,
    args: list[str],
    *,
    text: bool = True,
    timeout: float = 15.0,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess:
    """Run a strictly read-only Git command; convert launch/timeout failures to GitCommandError."""
    cmd = [
        "git",
        "--no-optional-locks",
        "-c",
        "diff.autoRefreshIndex=false",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.quotepath=false",
        *args,
    ]
    kwargs: dict = {"cwd": str(repo_root), "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if text:
        kwargs.update(text=True, encoding="utf-8", errors="replace")
    try:
        if os.name != "nt":
            return subprocess.run(cmd, input=input_bytes, timeout=timeout, **kwargs)

        # On Windows run() drains pipes without a deadline after killing Git.
        # A fetch can inherit both pipes. Let communicate's reader threads close
        # them instead of waiting for EOF again in run() or Popen.__exit__().
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if input_bytes is not None else None, **kwargs)
        try:
            stdout, stderr = proc.communicate(input_bytes, timeout=timeout)
        except BaseException:
            proc.kill()
            proc.wait(timeout=1)
            raise
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    except FileNotFoundError as exc:
        raise GitCommandError("git executable not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitCommandError(f"git {args[0]} timed out after {timeout}s") from exc
    except OSError as exc:
        raise GitCommandError(f"failed to launch git {args[0]}: {exc}") from exc


def _norm_path(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _git_ceiling_dirs() -> set[str]:
    raw = os.environ.get("GIT_CEILING_DIRECTORIES", "")
    out: set[str] = set()
    for part in raw.split(os.pathsep):
        part = part.strip()
        if not part:
            continue
        out.add(_norm_path(Path(part)))
    return out


def _dotgit_marker(directory: Path) -> tuple[bool, bool]:
    """Return (has_git_marker, unreadable) for `directory/.git` without following symlinks."""
    try:
        dotgit = directory / ".git"
        if dotgit.is_symlink() or dotgit.exists():
            return True, False
        return False, False
    except OSError:
        return False, True


def probe_git_repo(start_dir: Path, timeout: float = 5.0) -> GitProbeResult:
    """Single-shot read-only repository probe that never masks a broken repo as NOT_A_REPO."""
    cmd = [
        "git",
        "--no-optional-locks",
        "-c",
        "core.fsmonitor=false",
        "rev-parse",
        "--show-toplevel",
        "--path-format=absolute",
        "--git-path",
        "info/exclude",
    ]
    try:
        res = subprocess.run(
            cmd,
            cwd=str(start_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return GitProbeResult("NO_GIT_CLI", reason="git executable not found on PATH")
    except subprocess.TimeoutExpired:
        return GitProbeResult("UNREADABLE", reason="git rev-parse timed out")
    except OSError as exc:
        return GitProbeResult("UNREADABLE", reason=f"git rev-parse failed: {exc}")

    if res.returncode == 0:
        lines = [ln for ln in (res.stdout or "").splitlines()]
        if not lines or not lines[0].strip():
            return GitProbeResult("UNREADABLE", reason="empty rev-parse output")
        repo_root = Path(lines[0].strip())
        info_exclude = None
        if len(lines) > 1 and lines[1].strip():
            info_exclude = Path(lines[1].strip())
        # From start_dir up to (excluding) repo_root: any Git-skipped .git marker is unsafe.
        root_norm = _norm_path(repo_root)
        cur = start_dir
        while True:
            if _norm_path(cur) == root_norm:
                break
            has_marker, unreadable = _dotgit_marker(cur)
            if unreadable:
                return GitProbeResult(
                    "UNREADABLE", repo_root, info_exclude, reason=f"cannot inspect {cur}"
                )
            if has_marker:
                return GitProbeResult(
                    "UNREADABLE",
                    repo_root,
                    info_exclude,
                    reason=f"Git-skipped .git marker at {cur / '.git'}",
                )
            if cur.parent == cur:
                break
            cur = cur.parent
        return GitProbeResult("OK", repo_root=repo_root, info_exclude=info_exclude)

    stderr = res.stderr or ""
    if "not a git repository" not in stderr.lower():
        return GitProbeResult("UNREADABLE", reason=stderr.strip() or "git rev-parse failed")

    # `not a git repository`: walk start_dir and all ancestors for a broken/skipped .git marker.
    ceilings = _git_ceiling_dirs()
    cur = start_dir
    while True:
        if _norm_path(cur) in ceilings:
            break
        has_marker, unreadable = _dotgit_marker(cur)
        if unreadable:
            return GitProbeResult("UNREADABLE", reason=f"cannot inspect {cur}")
        if has_marker:
            return GitProbeResult("UNREADABLE", reason=f"broken .git marker at {cur / '.git'}")
        if cur.parent == cur:
            break
        cur = cur.parent
    return GitProbeResult("NOT_A_REPO", reason="not a git repository")


def find_git_root(start_dir: Path) -> Path | None:
    """Compatibility wrapper: return repo root only when probe reports a clean OK."""
    res = probe_git_repo(start_dir)
    return res.repo_root if res.status == "OK" else None


def _check_unsafe_entry(path_or_entry, *, allow_missing: bool = False) -> str | None:
    """Return a skip reason for symlinks/junctions/offline placeholders, else None."""
    try:
        if isinstance(path_or_entry, os.DirEntry):
            if path_or_entry.is_symlink():
                return "SYMLINK"
            st = path_or_entry.stat(follow_symlinks=False)
        else:
            if Path(path_or_entry).is_symlink():
                return "SYMLINK"
            st = os.stat(path_or_entry, follow_symlinks=False)
    except (FileNotFoundError, NotADirectoryError):
        return None if allow_missing else "UNREADABLE"
    except OSError:
        return "UNREADABLE"
    attrs = getattr(st, "st_file_attributes", 0) or 0
    if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
        return "REPARSE-POINT"
    if attrs & (
        FILE_ATTRIBUTE_OFFLINE
        | FILE_ATTRIBUTE_RECALL_ON_OPEN
        | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    ):
        return "OFFLINE"
    return None


def _unsafe_below(root: Path, path: Path, *, allow_missing: bool = False) -> str | None:
    """Check each component before following it. Deleted Git paths can be absent."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        return "OUTSIDE-ROOT"
    if ".." in relative.parts:
        return "OUTSIDE-ROOT"
    current = root
    for part in relative.parts:
        current = current / part
        reason = _check_unsafe_entry(current, allow_missing=allow_missing)
        if reason:
            return reason
    return None


def _is_nongit_binary(name: str) -> bool:
    low = name.lower()
    return any(low.endswith(suffix) for suffix in BINARY_AND_MINIFIED_SUFFIXES)


def _matches_extra_globs(rel_path: str, is_dir: bool, patterns: list[str]) -> bool:
    name = rel_path.rsplit("/", 1)[-1]
    for raw in patterns:
        pat = raw.strip()
        if not pat:
            continue
        dir_only = pat.endswith("/")
        clean = pat.rstrip("/")
        if dir_only and not is_dir:
            continue
        if "/" in clean:
            if fnmatch.fnmatch(rel_path, clean) or rel_path == clean or rel_path.startswith(clean + "/"):
                return True
        else:
            if fnmatch.fnmatch(name, clean) or fnmatch.fnmatch(rel_path, clean):
                return True
    return False


def _scan_dir(
    abs_dir: Path,
    base_rel: str,
    cfg: Config,
    budget: ScanBudget,
    out: list[DiskItem],
    depth: int,
    *,
    ignore_patterns: list[str] | None = None,
    no_filter: bool = False,
    emit_skips: bool = True,
    raise_on_root_error: bool = False,
    defer_collapse: bool = False,
) -> None:
    """Shared bounded `os.scandir` walker (NON-GIT listing + untracked-dir expansion)."""
    if depth > budget.max_depth:
        budget.hit_depth_cap = True
        out.append(DiskItem(rel_path=base_rel, is_dir=True, skip_reason="[SCAN-TRUNCATED-DEPTH]"))
        return

    files: list[tuple[str, str, os.stat_result]] = []
    subdirs: list[tuple[Path, str]] = []
    scan_error: OSError | None = None
    try:
        with os.scandir(abs_dir) as it:
            for entry in it:
                if budget.seen_entries >= budget.max_entries:
                    budget.hit_entry_cap = True
                    break
                if budget.over_time():
                    break
                budget.seen_entries += 1
                rel = f"{base_rel}/{entry.name}" if base_rel else entry.name
                unsafe = _check_unsafe_entry(entry)
                if unsafe:
                    budget.skipped_special += 1
                    if emit_skips:
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            is_dir = False
                        out.append(DiskItem(rel_path=rel, is_dir=is_dir, skip_reason=f"[SKIPPED/{unsafe}]"))
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    budget.skipped_unreadable += 1
                    continue
                if not no_filter and ignore_patterns and _matches_extra_globs(rel, is_dir, ignore_patterns):
                    budget.add_filtered("ignored")
                    if emit_skips:
                        out.append(DiskItem(rel_path=rel, is_dir=is_dir, skip_reason="IGNORED(extra_ignore_globs)"))
                    continue
                if is_dir:
                    if not no_filter and entry.name.lower() in NOISE_DIR_NAMES:
                        budget.add_filtered("noise-dir")
                        if emit_skips:
                            out.append(DiskItem(rel_path=rel, is_dir=True, skip_reason=f"NOISE-DIR({entry.name})"))
                    else:
                        subdirs.append((Path(entry.path), rel))
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    budget.skipped_unreadable += 1
                    continue
                files.append((entry.name, rel, st))
    except (PermissionError, OSError) as exc:
        if raise_on_root_error and depth == 0:
            raise
        scan_error = exc
        budget.skipped_unreadable += 1

    if defer_collapse:
        # Git mode filters ignored paths first, then collapses groups before classifying
        # individual lockfiles/binaries in enrich_entries, as in the non-Git path below.
        out.extend(DiskItem(rel_path=rel) for _, rel, _ in files)
    elif len(files) > cfg.max_untracked_per_dir:
        out.append(
            DiskItem(
                rel_path=base_rel,
                is_dir=True,
                skip_reason=f"COLLAPSED({len(files)} untracked files > {cfg.max_untracked_per_dir})",
                collapsed_count=len(files),
            )
        )
    else:
        for name, rel, st in files:
            low = name.lower()
            if not no_filter and low in LOCK_FILENAMES:
                budget.add_filtered("lockfile")
                if emit_skips:
                    out.append(DiskItem(rel_path=rel, size=st.st_size, mtime=st.st_mtime, skip_reason="LOCKFILE"))
                continue
            if Path(name).suffix.lower() in OFFICE_NON_GIT_EXTS:
                out.append(DiskItem(rel_path=rel, size=st.st_size, mtime=st.st_mtime, office=True))
                continue
            if not no_filter and _is_nongit_binary(name):
                budget.add_filtered("binary")
                if emit_skips:
                    out.append(
                        DiskItem(rel_path=rel, size=st.st_size, mtime=st.st_mtime, skip_reason="BINARY/MINIFIED")
                    )
                continue
            out.append(DiskItem(rel_path=rel, size=st.st_size, mtime=st.st_mtime))

    if scan_error is not None:
        out.append(DiskItem(rel_path=base_rel, is_dir=True, skip_reason="[SKIPPED/UNREADABLE]"))
        return

    for sub_path, rel in subdirs:
        if budget.hit_entry_cap or budget.hit_time_cap:
            break
        if budget.seen_entries >= budget.max_entries:
            budget.hit_entry_cap = True
            break
        if budget.over_time():
            break
        _scan_dir(
            sub_path,
            rel,
            cfg,
            budget,
            out,
            depth + 1,
            ignore_patterns=ignore_patterns,
            no_filter=no_filter,
            emit_skips=emit_skips,
            raise_on_root_error=False,
            defer_collapse=defer_collapse,
        )


def has_git_head(repo_root: Path) -> bool:
    return run_git(repo_root, ["rev-parse", "--verify", "HEAD"]).returncode == 0


def normalize_rel_path(path_str: str) -> str:
    path = path_str.replace(os.sep, "/")
    while path.startswith("./"):
        path = path[2:].lstrip("/")
    return path


def format_size(num_bytes: int | None) -> str:
    if num_bytes is None:
        return "?"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def is_test_path(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path).lower()
    parts = norm.split("/")
    name = parts[-1]
    if any(seg in ("test", "tests", "__tests__", "spec", "specs") for seg in parts[:-1]):
        return True
    if name.startswith("test_") or name.endswith("_test.py") or name.endswith("_test.go"):
        return True
    if ".test." in name or ".spec." in name:
        return True
    stem = Path(name).stem
    if stem.endswith("test") or stem.endswith("tests") or stem.endswith("spec"):
        if Path(name).suffix in (".java", ".kt", ".cs", ".ts", ".tsx", ".js", ".jsx", ".py", ".rb", ".php"):
            return True
    return False


def classify_priority(rel_path: str) -> int:
    norm = normalize_rel_path(rel_path)
    p = Path(norm)
    name_low = p.name.lower()
    ext_low = p.suffix.lower()
    if is_test_path(norm):
        return 2
    if ext_low in DOC_EXTS or name_low.startswith(("readme", "changelog", "license")):
        return 3
    if ext_low in CONFIG_EXTS or name_low in CONFIG_NAMES:
        return 1
    return 0


def check_noise_path(rel_path: str, extra_globs: Iterable[str]) -> str | None:
    norm = normalize_rel_path(rel_path)
    parts = [seg for seg in norm.split("/") if seg]
    if not parts:
        return None
    for seg in parts[:-1]:
        if seg.lower() in NOISE_DIR_NAMES:
            return f"NOISE-DIR({seg})"
    if parts[-1].lower() in NOISE_DIR_NAMES:
        return f"NOISE-DIR({parts[-1]})"
    name_low = parts[-1].lower()
    if name_low in LOCK_FILENAMES:
        return "LOCKFILE"
    for suffix in BINARY_AND_MINIFIED_SUFFIXES:
        if name_low.endswith(suffix):
            return "BINARY/MINIFIED"
    for pattern in extra_globs:
        if fnmatch.fnmatch(norm, pattern) or fnmatch.fnmatch(parts[-1], pattern):
            return f"IGNORED({pattern})"
    return None


def inspect_disk_file(abs_path: Path) -> tuple[int | None, bool, int | None, bool]:
    """Return (file_size, is_binary, line_count, line_count_capped) without loading huge files."""
    if not abs_path.is_file():
        return None, False, None, False
    try:
        size = abs_path.stat().st_size
    except OSError:
        return None, False, None, False

    try:
        with abs_path.open("rb") as fh:
            head = fh.read(1024)
            if b"\x00" in head:
                return size, True, None, False
            if size == 0:
                return 0, False, 0, False
            if size > LINE_SCAN_IO_CAP_BYTES:
                return size, False, None, True
            newlines = head.count(b"\n")
            last_byte = head[-1:]
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                newlines += chunk.count(b"\n")
                last_byte = chunk[-1:]
            line_count = newlines if last_byte == b"\n" else newlines + 1
            return size, False, line_count, False
    except OSError:
        return size, False, None, False


def expand_untracked_dir(
    repo_root: Path,
    dir_rel: str,
    cfg: Config,
    no_filter: bool,
    scan_state: "ScanState",
) -> list[ChangeEntry]:
    """Expand an untracked directory with the shared bounded scandir walker.

    Never silently drops an unreadable/over-budget directory: an explicit marker entry is kept
    and Scan is flagged PARTIAL so the report can never masquerade as Clean.
    """
    clean_dir = normalize_rel_path(dir_rel).rstrip("/")
    if not no_filter:
        noise = check_noise_path(clean_dir, cfg.extra_ignore_globs)
        if noise:
            return [ChangeEntry(path=clean_dir + "/", status="??", skip_reason=noise)]

    abs_dir = repo_root / clean_dir
    unsafe = _unsafe_below(repo_root, abs_dir)
    if unsafe:
        scan_state.partial = True
        return [ChangeEntry(path=clean_dir + "/", status="??", skip_reason=f"[SKIPPED/{unsafe}]")]

    if not abs_dir.is_dir():
        scan_state.partial = True
        return [ChangeEntry(path=clean_dir + "/", status="??", skip_reason="[SKIPPED/UNREADABLE]")]

    budget = scan_state.budget
    items: list[DiskItem] = []
    _scan_dir(
        abs_dir,
        "",
        cfg,
        budget,
        items,
        0,
        ignore_patterns=list(cfg.extra_ignore_globs),
        no_filter=no_filter,
        emit_skips=True,
        defer_collapse=True,  # Exclude Git-ignored siblings before counting visible files.
    )

    entries: list[ChangeEntry] = []
    for item in items:
        if item.rel_path:
            path = f"{clean_dir}/{item.rel_path}"
        else:
            path = clean_dir
        if item.is_dir and not path.endswith("/"):
            path += "/"
        entries.append(
            ChangeEntry(
                path=path,
                status="??",
                skip_reason=item.skip_reason,
                collapsed_count=item.collapsed_count,
                priority=3 if item.collapsed_count is not None else 0,
            )
        )

    if budget.partial:
        scan_state.partial = True
        if (budget.hit_entry_cap or budget.hit_time_cap) or not any(e.skip_reason is None for e in entries):
            entries.append(
                ChangeEntry(path=clean_dir + "/", status="??", skip_reason="[SCAN-TRUNCATED]")
            )

    if not entries:
        scan_state.partial = True
        entries.append(
            ChangeEntry(path=clean_dir + "/", status="??", skip_reason="[SKIPPED/UNREADABLE]")
        )
    return entries


def _filter_expanded_untracked(repo_root: Path, entries: list[ChangeEntry]) -> list[ChangeEntry]:
    """Filter the bounded walker results in one Git query, before any file body is read."""
    if not entries:
        return []
    # Prefix literal filenames with ./ so a leading colon is never pathspec magic.
    names = {os.fsencode("./" + e.path): e.path for e in entries}
    res = run_git(
        repo_root,
        ["check-ignore", "-z", "--stdin"],
        text=False,
        input_bytes=b"\0".join(names) + b"\0",
    )
    # Without --verbose Git reports only ignored paths, respecting negated rules.
    # Warnings (e.g. unreadable ignore files) also mean we cannot trust the result.
    if res.returncode == 1 and not res.stdout and not res.stderr:
        return entries
    if res.returncode != 0 or res.stderr or not res.stdout.endswith(b"\0"):
        raise GitCommandError(f"git check-ignore failed (exit {res.returncode}); refusing unverified previews")
    ignored = set(res.stdout[:-1].split(b"\0"))
    if not ignored.issubset(names):
        raise GitCommandError("Unexpected git check-ignore output; refusing unverified previews")
    ignored_paths = {names[key] for key in ignored}
    return [e for e in entries if e.path not in ignored_paths]


def parse_git_status_porcelain_z(
    repo_root: Path,
    cfg: Config,
    no_filter: bool,
    scan_state: ScanState,
) -> list[ChangeEntry]:
    res = run_git(repo_root, ["status", "--porcelain=v1", "-z", "-unormal"], text=False)
    if res.returncode != 0:
        detail = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise GitCommandError(f"git status failed (exit {res.returncode}): {detail}")
    if res.stderr:
        scan_state.partial = True
        scan_state.warning = "[UNVERIFIED] git status issued warnings. Check repository access."
    raw = res.stdout
    if not raw:
        return []

    tokens = raw.split(b"\x00")
    entries: list[ChangeEntry] = []
    expanded: list[ChangeEntry] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok:
            continue
        if len(tok) < 4:
            continue
        xy = tok[:2].decode("ascii", errors="replace")
        path = normalize_rel_path(tok[3:].decode("utf-8", errors="replace"))
        orig_path: str | None = None
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            if i < len(tokens) and tokens[i]:
                orig_path = normalize_rel_path(tokens[i].decode("utf-8", errors="replace"))
            i += 1

        if xy == "??":
            if path.endswith("/"):
                expanded.extend(
                    expand_untracked_dir(repo_root, path, cfg, no_filter, scan_state)
                )
            else:
                entries.append(ChangeEntry(path=path, status="??"))
        else:
            code = _compact_status_code(xy)
            entries.append(ChangeEntry(path=path, status=code, orig_path=orig_path, xy=xy))

    try:
        if res.stderr and (expanded or any(e.status == "??" for e in entries)):
            raise GitCommandError("git status warnings prevent verification of untracked files")
        visible = _filter_expanded_untracked(repo_root, expanded)
    except GitCommandError as exc:
        # Ignore rules could not be verified. Never substitute a raw disk preview.
        if res.stderr:
            entries = [e for e in entries if e.status != "??"]
        if not entries:
            raise
        scan_state.partial = True
        scan_state.warning = f"[UNVERIFIED] {exc}. Unverified untracked paths omitted."
        visible = []
    if expanded and not visible:
        # Git reported an untracked directory, but its contents could not be confirmed.
        scan_state.partial = True
    entries.extend(visible)
    return _collapse_grouped_untracked(entries, cfg.max_untracked_per_dir)


def _compact_status_code(xy: str) -> str:
    x, y = xy[0], xy[1]
    if "U" in xy or xy in ("AA", "DD"):
        return "U"
    if x == "R" or y == "R":
        return "R"
    if x == "D" or y == "D":
        return "D"
    if x == "A":
        return "A"
    if "M" in xy:
        return "M"
    return xy.strip() or "M"


def _collapse_grouped_untracked(entries: list[ChangeEntry], max_per_dir: int) -> list[ChangeEntry]:
    by_dir: dict[str, list[ChangeEntry]] = {}
    others: list[ChangeEntry] = []
    for e in entries:
        if e.status == "??" and e.skip_reason is None and not e.path.endswith("/"):
            parent = str(Path(e.path).parent).replace("\\", "/")
            by_dir.setdefault(parent, []).append(e)
        else:
            others.append(e)

    final: list[ChangeEntry] = list(others)
    for parent, group in sorted(by_dir.items()):
        if len(group) > max_per_dir:
            display_dir = "./" if parent in ("", ".") else parent.rstrip("/") + "/"
            final.append(
                ChangeEntry(
                    path=display_dir,
                    status="??",
                    skip_reason=f"COLLAPSED({len(group)} untracked files > {max_per_dir})",
                    collapsed_count=len(group),
                    priority=3,
                )
            )
        else:
            final.extend(group)
    return final


def collect_numstat(repo_root: Path, base_spec: str | None) -> dict[str, tuple[int | None, int | None, bool]]:
    """Return {path: (added, deleted, is_binary)} from `git diff --numstat -z`."""
    if base_spec is None and not has_git_head(repo_root):
        return {}
    args = ["diff", base_spec or "HEAD", "--numstat", "-z", "--no-ext-diff", "--no-textconv"]

    res = run_git(repo_root, args, text=False)
    if res.returncode != 0:
        detail = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise GitCommandError(f"git diff --numstat failed (exit {res.returncode}): {detail}")
    if not res.stdout:
        return {}

    out: dict[str, tuple[int | None, int | None, bool]] = {}
    tokens = res.stdout.split(b"\x00")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if not tok:
            continue
        parts = tok.split(b"\t", 2)
        if len(parts) < 3:
            continue
        add_b, del_b, path_b = parts
        if path_b == b"":
            # Rename format with -z: "<add>\t<del>\t\0<old>\0<new>\0"
            if i + 1 < len(tokens):
                path_b = tokens[i + 1]
                i += 2
            else:
                break
        path_str = normalize_rel_path(path_b.decode("utf-8", errors="replace"))
        if add_b == b"-" or del_b == b"-":
            out[path_str] = (None, None, True)
        else:
            try:
                out[path_str] = (int(add_b), int(del_b), False)
            except ValueError:
                out[path_str] = (None, None, False)
    return out


def collect_base_range_entries(repo_root: Path, base_spec: str) -> list[ChangeEntry]:
    """Collect entries for `--base <ref>` or `--base A..B` using `git diff --name-status -z`."""
    res = run_git(
        repo_root,
        ["diff", base_spec, "--name-status", "-z", "--no-ext-diff", "--no-textconv"],
        text=False,
    )
    if res.returncode != 0:
        detail = (res.stderr or b"").decode("utf-8", errors="replace").strip()
        raise GitCommandError(f"git diff --name-status failed (exit {res.returncode}): {detail}")
    if not res.stdout:
        return []
    tokens = res.stdout.split(b"\x00")
    entries: list[ChangeEntry] = []
    i = 0
    while i < len(tokens):
        status_b = tokens[i]
        i += 1
        if not status_b:
            continue
        status_str = status_b.decode("ascii", errors="replace")
        code = status_str[0]
        if code in ("R", "C"):
            if i + 1 >= len(tokens):
                break
            orig = normalize_rel_path(tokens[i].decode("utf-8", errors="replace"))
            new_p = normalize_rel_path(tokens[i + 1].decode("utf-8", errors="replace"))
            i += 2
            entries.append(ChangeEntry(path=new_p, status=code, orig_path=orig))
        else:
            if i >= len(tokens):
                break
            p = normalize_rel_path(tokens[i].decode("utf-8", errors="replace"))
            i += 1
            entries.append(ChangeEntry(path=p, status=code))
    return entries


def enrich_entries(
    repo_root: Path,
    entries: list[ChangeEntry],
    numstat: dict[str, tuple[int | None, int | None, bool]],
    cfg: Config,
    no_filter: bool,
    include_deleted: bool,
) -> list[ChangeEntry]:
    dedup: dict[str, ChangeEntry] = {}
    for e in entries:
        if e.path in dedup:
            # Prefer tracked status over untracked if somehow both appeared.
            if dedup[e.path].status == "??" and e.status != "??":
                dedup[e.path] = e
        else:
            dedup[e.path] = e

    enriched: list[ChangeEntry] = []
    for e in dedup.values():
        e.priority = classify_priority(e.path)
        if e.path in numstat:
            add_n, del_n, is_bin = numstat[e.path]
            e.added = add_n
            e.deleted = del_n
            if is_bin:
                e.is_binary = True

        if e.skip_reason is None and not no_filter:
            noise = check_noise_path(e.path, cfg.extra_ignore_globs)
            if noise:
                e.skip_reason = noise

        if e.status == "D":
            if e.skip_reason is None and not include_deleted:
                e.skip_reason = "DELETED-BODY-SKIPPED"
        elif e.skip_reason is None and not no_filter:
            if e.is_binary:
                e.skip_reason = "BINARY"
            elif Path(e.path).suffix.lower() in LARGE_DATA_EXTS:
                try:
                    path = repo_root / e.path
                    size = None if _unsafe_below(repo_root, path) else path.stat().st_size
                except OSError:
                    size = None
                if size is not None and size > cfg.large_data_bytes:
                    e.skip_reason = f"LARGE-DATA({format_size(size)})"

        enriched.append(e)

    enriched.sort(key=lambda item: (item.priority, item.path))
    return enriched


def get_tracked_diff(
    repo_root: Path, rel_path: str, base_spec: str | None, renamed_from: str | None = None,
) -> str:
    # A filename from Git's manifest is a literal, even when it contains brackets or wildcards.
    # Limiting the pathspec to the destination turns a rename into a whole-file addition.
    paths = [renamed_from, rel_path] if renamed_from else [rel_path]
    args = [
        "--literal-pathspecs", "diff", base_spec or "HEAD", "-U3", "--no-color",
        "--no-ext-diff", "--no-textconv", "--", *paths,
    ]
    res = run_git(repo_root, args, text=False)
    if res.returncode != 0:
        detail = res.stderr.decode("utf-8", errors="replace").strip()
        raise GitCommandError(f"git diff failed (exit {res.returncode}): {detail}")
    return res.stdout.decode("utf-8", errors="replace")


def _crlf_tag(lines: list[str]) -> str:
    """Count CRLF on changed lines before stdout normalizes line endings."""
    added = deleted = 0
    for i, line in enumerate(lines):
        if not line.endswith("\r\n"):
            continue
        if i + 1 < len(lines) and lines[i + 1].startswith("\\ "):
            continue  # Git supplied the LF before its "No newline at end of file" marker.
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            deleted += 1
    return f" [CRLF -{deleted}/+{added}]" if added or deleted else ""


def extract_hunk_headers(diff_text: str, max_headers: int = DEFAULT_MAX_HUNK_HEADERS) -> tuple[list[str], int]:
    headers = [ln for ln in diff_text.splitlines() if ln.startswith("@@ ")]
    total = len(headers)
    return headers[:max_headers], total


def read_file_lines_ranged(
    abs_path: Path,
    start_line: int,
    end_line: int,
    max_bytes: int,
) -> tuple[list[str], int, bool, bool]:
    """Read 1-based inclusive [start_line, end_line] with hard byte cap.

    Returns (formatted_lines, last_line_read, hit_byte_cap, has_more_lines).
    """
    formatted: list[str] = []
    used_bytes = 0
    hit_cap = False
    has_more = False
    last_read = start_line - 1

    with abs_path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, raw_line in enumerate(fh, start=1):
            if idx < start_line:
                continue
            if idx > end_line:
                has_more = True
                break
            clean = raw_line.rstrip("\r\n")
            entry = f"{idx}: {clean}"
            entry_bytes = len(entry.encode("utf-8")) + 1
            if formatted and used_bytes + entry_bytes > max_bytes:
                hit_cap = True
                has_more = True
                break
            formatted.append(entry)
            used_bytes += entry_bytes
            last_read = idx
    return formatted, last_read, hit_cap, has_more


def _quote_arg(val: str) -> str:
    if any(ch in val for ch in (" ", "\t", '"', "[", "]", "*", "?")):
        escaped = val.replace('"', '\\"')
        return f'"{escaped}"'
    return val


def build_drill_cmd(
    rel_path: str,
    lines_hint: str | None = None,
    repo_arg: str | None = None,
    *,
    base_spec: str | None = None,
    include_deleted: bool = False,
    diff_lines: int | None = None,
) -> str:
    script_ref = sys.argv[0] if (sys.argv and sys.argv[0].endswith("safe_diff.py")) else "scripts/safe_diff.py"
    parts = [python_command(), "-X", "utf8", _quote_arg(script_ref)]
    if repo_arg and repo_arg != ".":
        parts.extend(["--repo", _quote_arg(repo_arg)])
    if base_spec is not None:
        parts.extend(["--base", _quote_arg(base_spec)])
    parts.extend(["--file", _quote_arg(rel_path)])
    if include_deleted:
        parts.append("--include-deleted")
    if diff_lines is not None:
        # Historical comparisons have no --lines fallback. The byte cap still applies.
        parts.extend(["--max-file-lines", str(diff_lines)])
    if lines_hint and base_spec is None:
        parts.extend(["--lines", lines_hint])
    return " ".join(parts)


def render_untracked_or_new_section(
    repo_root: Path,
    entry: ChangeEntry,
    cfg: Config,
    repo_arg: str | None,
) -> tuple[str, str]:
    """Return (full_section, compact_stub) for an untracked or unborn-repo new file."""
    abs_path = repo_root / entry.path
    size = entry.file_size
    lines = entry.line_count
    size_str = format_size(size)
    if entry.line_count_capped:
        line_desc = f">{format_size(LINE_SCAN_IO_CAP_BYTES)}"
    elif lines is not None:
        line_desc = f"{lines} lines"
    else:
        line_desc = "? lines"

    drill = build_drill_cmd(entry.path, f"1:{min(cfg.max_file_lines, 120)}", repo_arg)
    stub = (
        f"=== {entry.status} {entry.path} ({line_desc}, {size_str}) [TRUNCATED] ===\n"
        f"Drill-down: {drill}\n"
    )

    if entry.is_binary:
        msg = f"=== {entry.status} {entry.path} ({size_str}) [BINARY] ===\n"
        return msg, msg

    exceeds_size = size is not None and size > cfg.max_new_bytes
    exceeds_lines = entry.line_count_capped or (lines is not None and lines > cfg.max_file_lines)
    if exceeds_size or exceeds_lines:
        reason = (
            f"exceeds new-file limit ({cfg.max_file_lines} lines / {format_size(cfg.max_new_bytes)})"
        )
        truncated = (
            f"=== {entry.status} {entry.path} ({line_desc}, {size_str}) [TRUNCATED: {reason}] ===\n"
            f"Drill-down: {drill}\n"
        )
        return truncated, truncated

    preview_lines, _last, hit_cap, has_more = read_file_lines_ranged(
        abs_path, 1, cfg.max_file_lines, cfg.max_new_bytes
    )
    body = "\n".join(preview_lines)
    entry.body_truncated = hit_cap or has_more
    suffix = f"\n... [TRUNCATED] Drill-down: {drill}" if entry.body_truncated else ""
    full = f"=== {entry.status} {entry.path} ({line_desc}, {size_str}) ===\n{body}{suffix}\n"
    return full, stub


def _hunk_samples(lines: list[str]) -> str:
    """Sample changed lines across the patch, retaining the hunk that each came from."""
    starts = [i for i, line in enumerate(lines) if line.startswith("@@ ")]
    if not starts:
        return ""
    samples = []
    for n in sorted({0, len(starts) // 2, len(starts) - 1}):
        begin = starts[n]
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        pair = {}
        for i in range(begin + 1, end):
            sign = lines[i][:1]
            if sign in ("+", "-"):
                pair.setdefault(sign, lines[i].rstrip("\r\n"))
                if len(pair) == 2:
                    break
        if pair:
            samples.extend([lines[begin].rstrip(), *pair.values()])
    if not samples:
        return ""
    return "[SAMPLE: non-contiguous, not a full patch]\n" + "".join(
        (line if len(line) <= 140 else line[:137] + "...") + "\n" for line in samples
    )


def render_tracked_diff_section(
    repo_root: Path,
    entry: ChangeEntry,
    base_spec: str | None,
    cfg: Config,
    repo_arg: str | None,
    has_head_commit: bool,
    include_deleted: bool = False,
) -> tuple[str | None, str | None, str | None]:
    """Return (full_section, compact_stub, dynamic_skip_reason).

    For unborn repos (no HEAD yet), newly staged files fall back to safe file preview.
    """
    if base_spec is None and not has_head_commit:
        full, stub = render_untracked_or_new_section(repo_root, entry, cfg, repo_arg)
        return full, stub, None

    renamed_from = entry.orig_path if entry.status == "R" else None
    raw_diff = get_tracked_diff(repo_root, entry.path, base_spec, renamed_from)
    if not raw_diff.strip():
        return None, None, "NO-DIFF"

    diff_lines = raw_diff.splitlines(keepends=True)
    stat_tag = _format_stat_tag(entry) + _crlf_tag(diff_lines)
    headers, total_hunks = extract_hunk_headers(raw_diff)
    # --lines reads disk and cannot reproduce history or the old side of a rename.
    keep_diff = base_spec is not None or renamed_from is not None
    first_line_hint = None if keep_diff else _extract_first_new_line_range(headers, cfg.max_file_lines)
    drill = build_drill_cmd(
        entry.path, first_line_hint, repo_arg, base_spec=base_spec, include_deleted=include_deleted,
        diff_lines=len(diff_lines) if keep_diff and len(diff_lines) > cfg.max_file_lines else None,
    )

    hunk_block = "\n".join(f"  {h}" for h in headers)
    if total_hunks > len(headers):
        hunk_block += f"\n  ... (+{total_hunks - len(headers)} more hunks)"

    stub_parts = [f"=== {entry.status} {entry.path}{stat_tag} [TRUNCATED: {len(diff_lines)} diff lines] ==="]
    if hunk_block:
        stub_parts.append("Hunks:\n" + hunk_block)
    stub_parts.append(f"Drill-down: {drill}")
    stub = "\n".join(stub_parts) + "\n"

    if len(diff_lines) > cfg.max_file_lines:
        entry.body_truncated = True
        return stub + _hunk_samples(diff_lines), stub, None

    body = raw_diff.rstrip("\r\n")  # keep trailing spaces on the last diff line
    full = f"=== {entry.status} {entry.path}{stat_tag} ===\n{body}\n"
    return full, stub, None


def _format_stat_tag(entry: ChangeEntry) -> str:
    if entry.added is not None and entry.deleted is not None:
        return f" (+{entry.added}/-{entry.deleted})"
    if entry.file_size is not None:
        return f" ({format_size(entry.file_size)})"
    return ""


def _extract_first_new_line_range(headers: list[str], max_lines: int) -> str:
    for h in headers:
        # Format: @@ -a,b +c,d @@ ...
        parts = h.split()
        for part in parts:
            if part.startswith("+"):
                spec = part[1:]
                start_s = spec.split(",", 1)[0]
                if start_s.isdigit():
                    start = max(1, int(start_s))
                    span = min(max_lines, 120)
                    return f"{start}:{start + span - 1}"
    return f"1:{min(max_lines, 120)}"


def format_manifest_line(entry: ChangeEntry) -> str:
    arrow = f"{entry.orig_path} -> {entry.path}" if entry.orig_path else entry.path
    meta_parts: list[str] = []
    if entry.added is not None and entry.deleted is not None:
        meta_parts.append(f"+{entry.added}/-{entry.deleted}")
    elif entry.status == "??" and entry.collapsed_count is None:
        if entry.line_count_capped:
            meta_parts.append(f">{format_size(LINE_SCAN_IO_CAP_BYTES)}")
        elif entry.line_count is not None:
            meta_parts.append(f"{entry.line_count} lines")
        if entry.file_size is not None:
            meta_parts.append(format_size(entry.file_size))
    if entry.skip_reason:
        meta_parts.append(f"[{entry.skip_reason}]")
    meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
    return f"  {entry.xy or entry.status:<2} {arrow}{meta}"


def parse_line_range(spec: str) -> tuple[int, int]:
    cleaned = spec.strip()
    if ":" in cleaned:
        left, right = cleaned.split(":", 1)
    elif "-" in cleaned:
        left, right = cleaned.split("-", 1)
    else:
        n = int(cleaned)
        if n < 1:
            raise ValueError("line number must be >= 1")
        return n, n
    start = int(left) if left.strip() else 1
    end = int(right) if right.strip() else start + DEFAULT_MAX_FILE_LINES - 1
    if start < 1 or end < start:
        raise ValueError("invalid line range")
    return start, end


def _relative_file_path(root: Path, path: Path) -> Path | None:
    if path.is_relative_to(root):
        return path.relative_to(root)
    if ".." in path.parts:
        return None
    # Aliases above the root may change the number of components. Stop at the
    # first matching directory so _unsafe_below sees the entire original suffix.
    for parent in reversed(path.parents):
        try:
            if parent.samefile(root):
                return path.relative_to(parent)
        except OSError:
            return None
    return None


def handle_single_file_mode(
    target_dir: Path,
    repo_root: Path | None,
    file_arg: str,
    lines_arg: str | None,
    base_spec: str | None,
    cfg: Config,
    repo_arg: str | None,
    include_deleted: bool,
) -> tuple[int, str]:
    root = repo_root if repo_root is not None else target_dir
    candidate = Path(file_arg)
    absolute = candidate.is_absolute()
    if absolute:
        candidate = _relative_file_path(root, candidate)
        if candidate is None:
            return 2, f"[ERROR] File is outside the target directory: {file_arg}\n"
    if candidate.anchor or ".." in candidate.parts:
        return 2, f"[ERROR] Expected a path relative to the target directory: {file_arg}\n"

    abs_path = root / candidate
    unsafe = _unsafe_below(root, abs_path, allow_missing=True)
    # Only a validated commit range can supply a patch without the worktree.
    history_only = repo_root is not None and lines_arg is None and base_spec is not None and ".." in base_spec
    if unsafe and not (history_only and unsafe in ("SYMLINK", "REPARSE-POINT", "OFFLINE")):
        return 2, f"[ERROR] Unsafe file path [{unsafe}]: {file_arg}\n"
    # Only disk reads fall back to the --repo subdirectory. A missing root-relative
    # file can still have a deletion diff even when a same-named file exists there.
    if lines_arg and not absolute and target_dir != root and not abs_path.exists():
        fallback = target_dir / candidate
        unsafe = _unsafe_below(root, fallback, allow_missing=True)
        if unsafe:
            return 2, f"[ERROR] Unsafe file path [{unsafe}]: {file_arg}\n"
        if fallback.exists():
            abs_path = fallback
    rel_path = abs_path.relative_to(root).as_posix()

    # Explicit --lines always does safe bounded file reading (works in Git & non-Git dirs).
    if lines_arg is not None:
        if not abs_path.is_file():
            return 2, f"[ERROR] File not found: {file_arg}\n"
        try:
            start, end = parse_line_range(lines_arg)
        except ValueError:
            return 2, f"[ERROR] Invalid --lines range: {lines_arg} (expected START:END)\n"

        size, is_bin, total_lines, capped = inspect_disk_file(abs_path)
        if is_bin:
            return 0, f"=== FILE {rel_path} ({format_size(size)}) [BINARY] ===\n"

        requested_span = end - start + 1
        clamped_end = min(end, start + cfg.max_file_lines - 1)
        clamped_note = ""
        if requested_span > cfg.max_file_lines:
            clamped_note = f" [CLAMPED to {cfg.max_file_lines} lines]"

        header = (
            f"=== FILE {rel_path} lines {start}:{clamped_end}"
            f" (total: {'?' if capped else total_lines}, {format_size(size)}){clamped_note} ===\n"
        )
        budget = max(256, cfg.max_bytes - len(header.encode("utf-8")) - 128)
        try:
            lines_out, last_read, hit_cap, has_more = read_file_lines_ranged(
                abs_path, start, clamped_end, budget
            )
        except (PermissionError, OSError) as exc:
            return 2, f"[ERROR] Cannot read file {rel_path}: {exc}\n"
        body = "\n".join(lines_out)
        footer = ""
        if hit_cap or has_more or clamped_end < end:
            next_start = max(last_read + 1, start + 1)
            next_end = next_start + min(cfg.max_file_lines, 120) - 1
            drill = build_drill_cmd(rel_path, f"{next_start}:{next_end}", repo_arg)
            footer = f"\n... [MORE LINES AVAILABLE] Next: {drill}\n"
        else:
            footer = "\n"
        return 0, cap_utf8_output(header + body + footer, cfg.max_bytes)

    # Without --lines: if inside a Git repo and the file has a tracked diff, show its diff first.
    if repo_root is not None and (base_spec is not None or has_git_head(repo_root)):
        # Keep ordinary patches independent of failures elsewhere in the repo.
        diff_text = get_tracked_diff(repo_root, rel_path, base_spec)
        renamed_from = None
        warning = ""
        if diff_text.partition("\n")[2].startswith("new file mode "):
            try:
                changes = collect_base_range_entries(repo_root, base_spec or "HEAD")
                entry = next((e for e in changes if e.path == rel_path), None)
                if entry is None or (entry.status == "R" and not entry.orig_path):
                    raise GitCommandError("destination missing from name-status")
                if entry.status == "R":
                    patch = get_tracked_diff(repo_root, rel_path, base_spec, entry.orig_path)
                    if not patch.strip():
                        raise GitCommandError("empty rename patch")
                    diff_text = patch
                    renamed_from = entry.orig_path
            except GitCommandError:
                warning = "[UNVERIFIED] Rename source unknown. Showing destination-only patch.\n"
        if not diff_text.strip() and base_spec is not None:
            # Explicit --base with zero changes: never fall back to reading the on-disk file.
            return 0, f"=== DIFF {rel_path} (base={base_spec}) [NO-CHANGES] ===\n"
        if diff_text.strip():
            diff_lines = diff_text.splitlines(keepends=True)
            eol_tag = _crlf_tag(diff_lines)
            # A type change emits a deletion AND an addition for the same path.
            # Never follow an unsafe worktree path to classify a historical deletion.
            deleted_only = "\ndeleted file mode " in diff_text and "\nnew file mode " not in diff_text
            if (not include_deleted and not renamed_from and not warning
                    and (deleted_only if unsafe else not abs_path.exists())):
                return 0, cap_utf8_output(
                    f"=== D {rel_path} ({len(diff_lines)} diff lines) [DELETED; pass --include-deleted to view] ===\n",
                    cfg.max_bytes,
                )
            if len(diff_lines) > cfg.max_file_lines:
                headers, total_hunks = extract_hunk_headers(diff_text)
                out_lines = [
                    f"=== DIFF {rel_path}{eol_tag} [TRUNCATED: {len(diff_lines)} lines > {cfg.max_file_lines}] ===",
                    "Hunks:",
                    *[f"  {h}" for h in headers],
                ]
                if total_hunks > len(headers):
                    out_lines.append(f"  ... (+{total_hunks - len(headers)} more hunks)")
                if base_spec is None and not renamed_from:
                    hint = _extract_first_new_line_range(headers, cfg.max_file_lines)
                    out_lines.append(f"Drill-down file lines: {build_drill_cmd(rel_path, hint, repo_arg)}")
                drill = build_drill_cmd(
                    rel_path, repo_arg=repo_arg, base_spec=base_spec, include_deleted=include_deleted,
                    diff_lines=len(diff_lines),
                )
                out_lines.append(("Raise cap: " if base_spec or renamed_from else "Or raise cap: ") + drill)
                preview = "\n".join(out_lines) + "\n" + _hunk_samples(diff_lines)
                return 0, cap_utf8_output(warning + preview, cfg.max_bytes)
            body = diff_text.rstrip("\r\n")  # keep trailing spaces on the last diff line
            return 0, cap_utf8_output(
                f"{warning}=== DIFF {rel_path}{eol_tag} ===\n{body}\n",
                cfg.max_bytes,
            )

    # Explicit range mode checks the selected disk path, including a subdirectory fallback.
    return handle_single_file_mode(
        target_dir,
        repo_root,
        file_arg,
        f"1:{cfg.max_file_lines}",
        base_spec,
        cfg,
        repo_arg,
        include_deleted,
    )


def cap_utf8_output(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    marker = f"\n... [OUTPUT CAPPED AT {max_bytes} BYTES]\n"
    marker_bytes = marker.encode("utf-8")
    keep = max(0, max_bytes - len(marker_bytes))
    trimmed = raw[:keep].decode("utf-8", errors="ignore")
    # Avoid cutting in the middle of a line when possible.
    if "\n" in trimmed:
        trimmed = trimmed.rsplit("\n", 1)[0]
    result = trimmed + marker
    if len(result.encode("utf-8")) > max_bytes:
        return raw[:max_bytes].decode("utf-8", errors="ignore")
    return result


def build_report(
    repo_root: Path,
    base_spec: str | None,
    stat_only: bool,
    no_filter: bool,
    include_deleted: bool,
    cfg: Config,
    repo_arg: str | None,
    scan_state: ScanState,
) -> str:
    is_range = base_spec is not None and ".." in base_spec
    has_head_commit = has_git_head(repo_root)

    if is_range:
        assert base_spec is not None
        entries = collect_base_range_entries(repo_root, base_spec)
    else:
        entries = parse_git_status_porcelain_z(repo_root, cfg, no_filter, scan_state)
        if base_spec is not None:
            # Merge tracked diffs relative to --base <ref> with working tree untracked files.
            base_entries = collect_base_range_entries(repo_root, base_spec)
            untracked_only = [e for e in entries if e.status == "??"]
            entries = base_entries + untracked_only

    numstat = collect_numstat(repo_root, base_spec)
    entries = enrich_entries(repo_root, entries, numstat, cfg, no_filter, include_deleted)

    scan_tag = "PARTIAL" if (scan_state.partial or scan_state.budget.partial) else "COMPLETE"
    status_line = (
        f"[safe_diff] Mode=GIT Scan={scan_tag} Diff=AVAILABLE Budget={cfg.max_bytes}\n"
    )

    if not entries:
        if scan_tag == "PARTIAL":
            return (
                status_line
                + (scan_state.warning + "\n" if scan_state.warning else "")
                + "[safe_diff] [SCAN-PARTIAL] Cannot confirm all untracked paths.\n"
            )
        scope = f"base={base_spec}" if base_spec else "working tree"
        return (
            status_line
            + f"[safe_diff] Clean ({scope}): 0 changed or untracked files.\n"
        )

    total_add = sum(e.added for e in entries if e.added is not None)
    total_del = sum(e.deleted for e in entries if e.deleted is not None)
    scope_desc = f"base={base_spec}" if base_spec else ("HEAD vs working tree" if has_head_commit else "unborn repo (no commits)")

    header_lines = [
        f"[safe_diff] Repo: {repo_root.name} | Scope: {scope_desc} | Budget: {format_size(cfg.max_bytes)}",
        f"Summary: {len(entries)} item(s) (+{total_add}/-{total_del})",
    ]
    if any(e.xy and e.xy[0] != " " and e.status != "U" for e in entries):
        header_lines.append(
            "[STAGED] XY = index/worktree. Staged changes may be hidden even with [NO-DIFF]. "
            "Review separately in this repo: git diff --cached --stat"
        )
    if scan_state.warning:
        header_lines.append(scan_state.warning)
    prefix = status_line + "\n".join(header_lines) + "\n"
    manifest = [format_manifest_line(e) for e in entries]

    def heading(full: int, partial: int) -> str:
        unseen = len(entries) - full - partial
        return (prefix + f"[COVERAGE] full={full} partial={partial} not-shown={unseen} (manifest items)\n"
                + "Manifest (priority: source -> config -> tests -> docs):\n" + "\n".join(manifest) + "\n")

    initial = heading(0, 0)
    used = len(initial.encode("utf-8"))
    if used > cfg.max_bytes:
        more = f"[MANIFEST TRUNCATED] Repeat with --stat --max-bytes {used + 256} for all names.\n"
        return cap_utf8_output(initial.replace("Manifest (priority:", more + "Manifest (priority:", 1), cfg.max_bytes)
    if stat_only:
        return initial

    # Keep room for a continuation command. Avoid per-file subprocesses when the list alone fills the page.
    available = cfg.max_bytes - used - 320
    chunks: list[str] = []
    full_count = partial_count = 0
    omitted: list[ChangeEntry] = []
    for i, e in enumerate(entries):
        if e.skip_reason is not None:
            continue
        if available < 80:
            omitted.extend(item for item in entries[i:] if not item.skip_reason)
            break
        try:
            if e.status == "??" or (base_spec is None and not has_head_commit):
                path = repo_root / e.path
                unsafe = _unsafe_below(repo_root, path)
                if unsafe:
                    e.skip_reason = f"SKIPPED/{unsafe}"
                else:
                    e.file_size, e.is_binary, e.line_count, e.line_count_capped = inspect_disk_file(path)
                    if e.is_binary:
                        e.skip_reason = "BINARY"
                    else:
                        full, stub = render_untracked_or_new_section(repo_root, e, cfg, repo_arg)
            else:
                full, stub, e.skip_reason = render_tracked_diff_section(
                    repo_root, e, base_spec, cfg, repo_arg, has_head_commit, include_deleted
                )
        except (GitCommandError, OSError) as exc:
            e.skip_reason = "DIFF-FAILED" if isinstance(exc, GitCommandError) else "READ-FAILED"
        if e.skip_reason not in (None, "BINARY", "NO-DIFF"):
            scan_state.partial = True
            prefix = prefix.replace("Scan=COMPLETE", "Scan=PARTIAL", 1)
        updated = format_manifest_line(e)
        available -= len(updated.encode("utf-8")) - len(manifest[i].encode("utf-8"))
        manifest[i] = updated
        if e.skip_reason is not None:
            continue
        assert full is not None and stub is not None
        for section in (full, stub):
            cost = 1 + len(section.encode("utf-8"))
            if cost <= available:
                chunks.append("\n" + section)
                available -= cost
                if section is stub or e.body_truncated:
                    partial_count += 1
                else:
                    full_count += 1
                break
        else:
            omitted.extend(item for item in entries[i:] if not item.skip_reason)
            break

    output_parts = [heading(full_count, partial_count), *chunks]
    if omitted:
        first = omitted[0]
        drill = build_drill_cmd(
            first.path, repo_arg=repo_arg, base_spec=base_spec if first.status != "??" else None,
            include_deleted=include_deleted,
        )
        output_parts.append(f"\n[BUDGET REACHED: {format_size(cfg.max_bytes)}] Omitted {len(omitted)} file(s). "
                            f"First: {drill}\n")

    return cap_utf8_output("".join(output_parts), cfg.max_bytes)


def _is_fs_or_unc_root(path: Path) -> str | None:
    try:
        if path.parent == path:
            return "filesystem/UNC root"
    except Exception:
        pass
    if len(path.parts) <= 1:
        return "filesystem/UNC root"
    return None


def _fmt_mtime(mtime: float | None) -> str:
    if mtime is None:
        return "?"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))


def _emit_stdout(text: str, max_bytes: int) -> None:
    normalized = text.replace("\r\n", "\n")
    final = cap_utf8_output(normalized, max_bytes)
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(final.encode("utf-8"))
        buf.flush()
    else:
        sys.stdout.write(final)


def validate_base_ref(repo_root: Path, base_spec: str) -> tuple[bool, str]:
    """Verify every non-empty endpoint of a ref/range before touching the working tree."""
    if "..." in base_spec:
        left, right = base_spec.split("...", 1)
        refs = [r.strip() for r in (left, right) if r.strip()]
    elif ".." in base_spec:
        left, right = base_spec.split("..", 1)
        refs = [r.strip() for r in (left, right) if r.strip()]
    else:
        refs = [base_spec.strip()] if base_spec.strip() else []
    if not refs:
        return False, f"Invalid Git ref: {base_spec!r}"
    for ref in refs:
        res = run_git(repo_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
        if res.returncode != 0:
            return False, f"Unknown Git ref: {ref}"
    return True, ""


def build_non_git_report(
    target_dir: Path,
    cfg: Config,
    recent_minutes: int | None,
    repo_arg: str | None,
    no_filter: bool = False,
) -> tuple[int, str]:
    root_err = _is_fs_or_unc_root(target_dir)
    if root_err:
        return 2, f"[ERROR] Refusing to scan {root_err}: {target_dir} (pass a concrete subdirectory).\n"
    unsafe = _check_unsafe_entry(target_dir)
    if unsafe:
        return 2, f"[ERROR] Target is a link/offline placeholder [{unsafe}]: {target_dir}\n"

    budget = ScanBudget()
    items: list[DiskItem] = []
    # Strictly metadata-only scan: never open/read file bodies (such as .gitignore) inside target_dir.
    ignore_patterns = [] if no_filter else list(cfg.extra_ignore_globs)
    try:
        _scan_dir(
            target_dir,
            "",
            cfg,
            budget,
            items,
            0,
            ignore_patterns=ignore_patterns,
            no_filter=no_filter,
            emit_skips=False,
            raise_on_root_error=True,
        )
    except (PermissionError, OSError) as exc:
        return 2, f"[ERROR] Cannot read target directory {target_dir}: {exc}\n"

    markers = [it for it in items if it.mtime is None]
    regular = [it for it in items if it.mtime is not None]
    if recent_minutes is not None:
        cutoff = time.time() - recent_minutes * 60.0
        regular = [it for it in regular if (it.mtime or 0.0) >= cutoff]
    regular.sort(key=lambda it: (it.mtime or 0.0, it.rel_path), reverse=True)
    items = markers + regular

    scan_tag = "PARTIAL" if budget.partial else "COMPLETE"
    lines = [
        f"[safe_diff] Mode=NON-GIT Scan={scan_tag} Diff=UNAVAILABLE Budget={cfg.max_bytes}",
        f"[safe_diff] Dir: {target_dir.name} | Scope: filesystem scan (sorted by recent mtime, read-only metadata) | Budget: {format_size(cfg.max_bytes)}",
        "说明: 非 Git 目录仅按修改时间倒序列出实际扫描到的文件元数据（不读正文、不数行，无法计算逐行 diff）；",
        f"钻取示例: {build_drill_cmd('<path>', '1:120', repo_arg)}",
        "Manifest:",
    ]
    if budget.partial:
        bits = []
        if budget.hit_entry_cap:
            bits.append("entry-cap")
        if budget.hit_depth_cap:
            bits.append("depth-cap")
        if budget.hit_time_cap:
            bits.append("time-cap")
        if budget.skipped_unreadable:
            bits.append(f"unreadable={budget.skipped_unreadable}")
        if budget.skipped_special:
            bits.append(f"links/offline={budget.skipped_special}")
        lines.append(
            "[SCAN-PARTIAL] truncated by: "
            + (", ".join(bits) or "unreadable/links")
            + ". Ordering and counts cover only the scanned subset; drill down with --file --lines for exact content."
        )
    if recent_minutes is not None:
        lines.append(
            f"[RECENT] only entries modified within the last {recent_minutes} minute(s), sorted by mtime desc; "
            "coverage limited to the scanned subset."
        )
    if budget.filtered:
        parts = [f"{kind}={count}" for kind, count in sorted(budget.filtered.items())]
        lines.append(
            "[FILTERED] " + ", ".join(parts) + " (noise dirs / lockfiles / binaries / extra_ignore_globs dropped)"
        )
    if not items:
        lines.append("  (no scannable files)")
    for it in items:
        path = it.rel_path + ("/" if it.is_dir else "")
        if it.skip_reason:
            lines.append(f"  {it.skip_reason} {path}")
            continue
        tag = " [OFFICE/DOC]" if it.office else ""
        lines.append(f"  F {path} ({format_size(it.size)}, {_fmt_mtime(it.mtime)}){tag}")
    return 0, cap_utf8_output("\n".join(lines) + "\n", cfg.max_bytes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Context-budgeted, read-only Git diff & file preview tool for AI workflows."
    )
    parser.add_argument("--repo", default=".", help="Target repository directory (default: current directory)")
    parser.add_argument("--stat", action="store_true", help="Output only the manifest summary without diff bodies")
    parser.add_argument("--base", default=None, help="Compare against a Git ref or range (e.g. HEAD~1, main, main..HEAD)")
    parser.add_argument("--file", dest="target_file", default=None, help="Inspect a single file (diff or bounded preview)")
    parser.add_argument("--lines", default=None, help="1-based line range START:END (use with --file)")
    parser.add_argument("--include-deleted", action="store_true", help="Include deleted file diff bodies")
    parser.add_argument("--no-filter", action="store_true", help="Disable noise filters (byte/line caps still apply)")
    parser.add_argument("--max-bytes", type=int, default=None, help=f"Hard total output byte cap (default: {DEFAULT_MAX_BYTES})")
    parser.add_argument("--max-file-lines", type=int, default=None, help=f"Per-file line cap (default: {DEFAULT_MAX_FILE_LINES})")
    parser.add_argument("--max-new-bytes", type=int, default=None, help=f"Untracked file raw byte cap (default: {DEFAULT_MAX_NEW_BYTES})")
    parser.add_argument("--max-untracked-per-dir", type=int, default=None, help=f"Collapse dir with >N untracked files (default: {DEFAULT_MAX_UNTRACKED_PER_DIR})")
    parser.add_argument("--recent-minutes", type=int, default=None, help="NON-GIT mode: only show entries modified within the last N minutes")
    args = parser.parse_args(argv)

    # Inspect raw target BEFORE .resolve() so direct symlinks/junctions/offline placeholders cannot bypass checks.
    raw_abs = Path(os.path.abspath(args.repo))
    try:
        os.stat(raw_abs, follow_symlinks=False)
    except FileNotFoundError:
        sys.stderr.write(f"[ERROR] Path does not exist: {raw_abs}\n")
        return 2
    except OSError as exc:
        sys.stderr.write(f"[ERROR] Cannot inspect path {raw_abs}: {exc}\n")
        return 2

    unsafe_entry = _check_unsafe_entry(raw_abs)
    if unsafe_entry:
        sys.stderr.write(
            f"[ERROR] Target is a link/offline placeholder [{unsafe_entry}]: {raw_abs}\n"
        )
        return 2

    target_dir = raw_abs.resolve()
    if not target_dir.is_dir():
        sys.stderr.write(f"[ERROR] Target is not a directory: {target_dir}\n")
        return 2

    if args.recent_minutes is not None and args.recent_minutes <= 0:
        sys.stderr.write("[ERROR] --recent-minutes must be a positive integer\n")
        return 2

    probe = probe_git_repo(target_dir)
    repo_root = probe.repo_root if probe.status == "OK" else None
    cfg = load_config(repo_root)
    if args.max_bytes is not None:
        cfg.max_bytes = max(512, args.max_bytes)
    if args.max_file_lines is not None:
        cfg.max_file_lines = max(10, args.max_file_lines)
    if args.max_new_bytes is not None:
        cfg.max_new_bytes = max(512, args.max_new_bytes)
    if args.max_untracked_per_dir is not None:
        cfg.max_untracked_per_dir = max(1, args.max_untracked_per_dir)

    try:
        # --base validation must happen before --file dispatch (bad ref / bad combination never touches disk).
        if args.base is not None:
            if probe.status != "OK" or repo_root is None:
                sys.stderr.write(
                    "[ERROR] --base requires a Git repository; this path is not a usable repo.\n"
                )
                return 2
            if args.lines is not None:
                sys.stderr.write("[ERROR] --base cannot be combined with --lines\n")
                return 2
            ok, msg = validate_base_ref(repo_root, args.base)
            if not ok:
                sys.stderr.write(f"[ERROR] {msg}\n")
                return 2

        if args.target_file:
            code, output = handle_single_file_mode(
                target_dir=target_dir,
                repo_root=repo_root,
                file_arg=args.target_file,
                lines_arg=args.lines,
                base_spec=args.base,
                cfg=cfg,
                repo_arg=args.repo,
                include_deleted=args.include_deleted,
            )
            if code != 0:
                sys.stderr.write(output.replace("\r\n", "\n"))
            else:
                _emit_stdout(output, cfg.max_bytes)
            return code

        if probe.status == "UNREADABLE":
            sys.stderr.write(
                f"[ERROR] Version control repository is unreadable: {probe.reason or target_dir}. "
                "Repo-level queries are refused; use --file <path> --lines 1:120 for safe disk reads.\n"
            )
            return 2

        if probe.status == "OK" and repo_root is not None:
            report = build_report(
                repo_root=repo_root,
                base_spec=args.base,
                stat_only=args.stat,
                no_filter=args.no_filter,
                include_deleted=args.include_deleted,
                cfg=cfg,
                repo_arg=args.repo,
                scan_state=ScanState(),
            )
            _emit_stdout(report, cfg.max_bytes)
            return 0

        # NOT_A_REPO / NO_GIT_CLI: read-only NON-GIT degradation (never silently Clean).
        code, output = build_non_git_report(
            target_dir, cfg, args.recent_minutes, args.repo, no_filter=args.no_filter
        )
        if code != 0:
            sys.stderr.write(output.replace("\r\n", "\n"))
        else:
            _emit_stdout(output, cfg.max_bytes)
        return code
    except GitCommandError as exc:
        sys.stderr.write(f"[ERROR] {exc}\n")
        return 2
    except (PermissionError, OSError) as exc:
        sys.stderr.write(f"[ERROR] File/disk access failed: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
