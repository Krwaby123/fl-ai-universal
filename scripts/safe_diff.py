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
     - Never runs `-w` on indentation-sensitive languages (.py, .yml, .yaml, Makefile...).
     - Truncated diffs retain all hunk headers (line ranges & function context) + drill-down cmd.
     - Automatically filters lockfiles, build artifacts, binaries, whitespace-only edits,
       oversized data files, and deleted-file bulk bodies while keeping the top manifest 100% transparent.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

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

INDENT_SENSITIVE_EXTS = {
    ".py", ".pyi", ".yml", ".yaml", ".pug", ".jade", ".haml", ".sass",
    ".coffee", ".nim", ".hs", ".mk",
}
INDENT_SENSITIVE_NAMES = {
    "makefile", "gnumakefile", "justfile",
}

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


@dataclass
class ChangeEntry:
    path: str
    status: str  # M, A, D, R, ??, etc.
    orig_path: str | None = None
    added: int | None = None
    deleted: int | None = None
    is_binary: bool = False
    file_size: int | None = None
    line_count: int | None = None
    line_count_capped: bool = False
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
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        if isinstance(data.get("max_bytes"), int) and data["max_bytes"] >= 512:
            cfg.max_bytes = data["max_bytes"]
        if isinstance(data.get("max_file_lines"), int) and data["max_file_lines"] >= 10:
            cfg.max_file_lines = data["max_file_lines"]
        if isinstance(data.get("max_new_bytes"), int) and data["max_new_bytes"] >= 512:
            cfg.max_new_bytes = data["max_new_bytes"]
        if isinstance(data.get("large_data_bytes"), int) and data["large_data_bytes"] >= 1024:
            cfg.large_data_bytes = data["large_data_bytes"]
        if isinstance(data.get("max_untracked_per_dir"), int) and data["max_untracked_per_dir"] >= 1:
            cfg.max_untracked_per_dir = data["max_untracked_per_dir"]
        extra = data.get("extra_ignore_globs")
        if isinstance(extra, list):
            cfg.extra_ignore_globs.extend(str(x) for x in extra if x)
    return cfg


def run_git(repo_root: Path, args: list[str], *, text: bool = True) -> subprocess.CompletedProcess:
    cmd = ["git", "-c", "core.quotepath=false", *args]
    if text:
        return subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    return subprocess.run(
        cmd,
        cwd=str(repo_root),
        capture_output=True,
        check=False,
    )


def find_git_root(start_dir: Path) -> Path | None:
    res = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(start_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res.returncode != 0:
        return None
    out = res.stdout.strip()
    return Path(out) if out else None


def has_git_head(repo_root: Path) -> bool:
    return run_git(repo_root, ["rev-parse", "--verify", "HEAD"]).returncode == 0


def normalize_rel_path(path_str: str) -> str:
    return path_str.replace("\\", "/").lstrip("./")


def format_size(num_bytes: int | None) -> str:
    if num_bytes is None:
        return "?"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def is_indent_sensitive(rel_path: str) -> bool:
    p = Path(rel_path)
    name_low = p.name.lower()
    if name_low in INDENT_SENSITIVE_NAMES:
        return True
    return p.suffix.lower() in INDENT_SENSITIVE_EXTS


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
    max_per_dir: int,
    extra_globs: list[str],
    no_filter: bool,
) -> list[ChangeEntry]:
    """Walk an untracked directory safely, pruning noise dirs and collapsing oversized dirs."""
    clean_dir = normalize_rel_path(dir_rel).rstrip("/")
    if not no_filter:
        noise = check_noise_path(clean_dir, extra_globs)
        if noise:
            return [ChangeEntry(path=clean_dir + "/", status="??", skip_reason=noise)]

    abs_dir = repo_root / clean_dir
    if not abs_dir.is_dir():
        return []

    results: list[ChangeEntry] = []
    per_dir_files: dict[str, list[str]] = {}
    collapsed_dirs: dict[str, int] = {}

    for root, dirs, files in os.walk(abs_dir):
        rel_root = normalize_rel_path(os.path.relpath(root, repo_root))
        if rel_root == ".":
            rel_root = ""
        # Prune noise subdirs in-place so os.walk never enters node_modules/dist/etc.
        pruned: list[str] = []
        for d in sorted(dirs):
            d_rel = f"{rel_root}/{d}" if rel_root else d
            if not no_filter and d.lower() in NOISE_DIR_NAMES:
                results.append(
                    ChangeEntry(path=d_rel + "/", status="??", skip_reason=f"NOISE-DIR({d})")
                )
            else:
                pruned.append(d)
        dirs[:] = pruned

        if len(files) > max_per_dir:
            folder_key = (rel_root or clean_dir).rstrip("/") + "/"
            collapsed_dirs[folder_key] = len(files)
            continue

        for fname in sorted(files):
            f_rel = f"{rel_root}/{fname}" if rel_root else fname
            per_dir_files.setdefault(rel_root, []).append(f_rel)

    for folder_key, count in sorted(collapsed_dirs.items()):
        results.append(
            ChangeEntry(
                path=folder_key,
                status="??",
                skip_reason=f"COLLAPSED({count} untracked files > {max_per_dir})",
                collapsed_count=count,
                priority=3,
            )
        )

    for _parent, flist in sorted(per_dir_files.items()):
        for f_rel in flist:
            results.append(ChangeEntry(path=f_rel, status="??"))
    return results


def parse_git_status_porcelain_z(
    repo_root: Path,
    cfg: Config,
    no_filter: bool,
) -> list[ChangeEntry]:
    res = run_git(repo_root, ["status", "--porcelain=v1", "-z", "-unormal"], text=False)
    if res.returncode != 0:
        return []
    raw = res.stdout
    if not raw:
        return []

    tokens = raw.split(b"\x00")
    entries: list[ChangeEntry] = []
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
                entries.extend(
                    expand_untracked_dir(
                        repo_root,
                        path,
                        cfg.max_untracked_per_dir,
                        cfg.extra_ignore_globs,
                        no_filter,
                    )
                )
            else:
                entries.append(ChangeEntry(path=path, status="??"))
        else:
            code = _compact_status_code(xy)
            entries.append(ChangeEntry(path=path, status=code, orig_path=orig_path))

    # Collapse top-level/shared-dir untracked files if many individual files sit in one dir.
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
    if base_spec is None:
        if not has_git_head(repo_root):
            return {}
        args = ["diff", "HEAD", "--numstat", "-z", "--ignore-cr-at-eol"]
    else:
        args = ["diff", base_spec, "--numstat", "-z", "--ignore-cr-at-eol"]

    res = run_git(repo_root, args, text=False)
    if res.returncode != 0 or not res.stdout:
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
    res = run_git(repo_root, ["diff", base_spec, "--name-status", "-z"], text=False)
    if res.returncode != 0 or not res.stdout:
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
        elif e.skip_reason is None and not e.path.endswith("/"):
            abs_p = repo_root / e.path
            size, is_bin, line_cnt, capped = inspect_disk_file(abs_p)
            e.file_size = size
            if is_bin:
                e.is_binary = True
            e.line_count = line_cnt
            e.line_count_capped = capped
            if e.is_binary and not no_filter:
                e.skip_reason = "BINARY"
            elif (
                not no_filter
                and Path(e.path).suffix.lower() in LARGE_DATA_EXTS
                and size is not None
                and size > cfg.large_data_bytes
            ):
                e.skip_reason = f"LARGE-DATA({format_size(size)})"

        enriched.append(e)

    enriched.sort(key=lambda item: (item.priority, item.path))
    return enriched


def get_tracked_diff(
    repo_root: Path,
    rel_path: str,
    base_spec: str | None,
    *,
    ignore_all_space: bool = False,
) -> str:
    diff_flags = ["--ignore-cr-at-eol", "-U3"]
    if ignore_all_space:
        diff_flags.append("-w")
    if base_spec is None:
        args = ["diff", "HEAD", *diff_flags, "--", rel_path]
    else:
        args = ["diff", base_spec, *diff_flags, "--", rel_path]
    res = run_git(repo_root, args, text=True)
    if res.returncode != 0:
        return ""
    return res.stdout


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
    if any(ch in val for ch in (" ", "\t", '"')):
        escaped = val.replace('"', '\\"')
        return f'"{escaped}"'
    return val


def build_drill_cmd(rel_path: str, lines_hint: str | None = None, repo_arg: str | None = None) -> str:
    script_ref = sys.argv[0] if (sys.argv and sys.argv[0].endswith("safe_diff.py")) else "scripts/safe_diff.py"
    parts = ["python", "-X", "utf8", _quote_arg(script_ref)]
    if repo_arg and repo_arg != ".":
        parts.extend(["--repo", _quote_arg(repo_arg)])
    parts.extend(["--file", _quote_arg(rel_path)])
    if lines_hint:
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
    suffix = f"\n... [TRUNCATED] Drill-down: {drill}" if (hit_cap or has_more) else ""
    full = f"=== {entry.status} {entry.path} ({line_desc}, {size_str}) ===\n{body}{suffix}\n"
    return full, stub


def render_tracked_diff_section(
    repo_root: Path,
    entry: ChangeEntry,
    base_spec: str | None,
    cfg: Config,
    repo_arg: str | None,
    has_head_commit: bool,
) -> tuple[str | None, str | None, str | None]:
    """Return (full_section, compact_stub, dynamic_skip_reason).

    For unborn repos (no HEAD yet), newly staged files fall back to safe file preview.
    """
    if base_spec is None and not has_head_commit:
        full, stub = render_untracked_or_new_section(repo_root, entry, cfg, repo_arg)
        return full, stub, None

    raw_diff = get_tracked_diff(repo_root, entry.path, base_spec, ignore_all_space=False)
    if not raw_diff.strip():
        return None, None, "NO-DIFF"

    indent_sensitive = is_indent_sensitive(entry.path)
    used_diff_w = False

    if not indent_sensitive:
        diff_w = get_tracked_diff(repo_root, entry.path, base_spec, ignore_all_space=True)
        if not diff_w.strip():
            return None, None, "WHITESPACE-ONLY"
        raw_lines_count = len(raw_diff.splitlines())
        diff_w_lines_count = len(diff_w.splitlines())
        if raw_lines_count > cfg.max_file_lines and diff_w_lines_count <= cfg.max_file_lines:
            raw_diff = diff_w
            used_diff_w = True

    diff_lines = raw_diff.splitlines()
    stat_tag = _format_stat_tag(entry)
    extra_tag = " [DIFF-W: formatting noise suppressed]" if used_diff_w else ""
    headers, total_hunks = extract_hunk_headers(raw_diff)
    first_line_hint = _extract_first_new_line_range(headers, cfg.max_file_lines)
    drill = build_drill_cmd(entry.path, first_line_hint, repo_arg)

    hunk_block = "\n".join(f"  {h}" for h in headers)
    if total_hunks > len(headers):
        hunk_block += f"\n  ... (+{total_hunks - len(headers)} more hunks)"

    stub_parts = [f"=== {entry.status} {entry.path}{stat_tag}{extra_tag} [TRUNCATED: {len(diff_lines)} diff lines] ==="]
    if hunk_block:
        stub_parts.append("Hunks:\n" + hunk_block)
    stub_parts.append(f"Drill-down: {drill}")
    stub = "\n".join(stub_parts) + "\n"

    if len(diff_lines) > cfg.max_file_lines:
        return stub, stub, None

    full = f"=== {entry.status} {entry.path}{stat_tag}{extra_tag} ===\n{raw_diff.rstrip()}\n"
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
    return f"  {entry.status:<2} {arrow}{meta}"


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
    if candidate.is_absolute():
        abs_path = candidate
        try:
            rel_path = normalize_rel_path(str(abs_path.relative_to(root)))
        except ValueError:
            rel_path = str(abs_path)
    else:
        rel_path = normalize_rel_path(file_arg)
        abs_path = root / rel_path
        if not abs_path.exists() and (target_dir / rel_path).exists():
            abs_path = target_dir / rel_path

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
        lines_out, last_read, hit_cap, has_more = read_file_lines_ranged(
            abs_path, start, clamped_end, budget
        )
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
        diff_text = get_tracked_diff(repo_root, rel_path, base_spec, ignore_all_space=False)
        if diff_text.strip():
            indent_sensitive = is_indent_sensitive(rel_path)
            used_w = False
            if not indent_sensitive:
                diff_w = get_tracked_diff(repo_root, rel_path, base_spec, ignore_all_space=True)
                if not diff_w.strip():
                    return 0, f"=== DIFF {rel_path} [WHITESPACE-ONLY] ===\n"
                if len(diff_text.splitlines()) > cfg.max_file_lines and len(diff_w.splitlines()) <= cfg.max_file_lines:
                    diff_text = diff_w
                    used_w = True
            diff_lines = diff_text.splitlines()
            if not include_deleted and not abs_path.exists():
                return 0, cap_utf8_output(
                    f"=== D {rel_path} ({len(diff_lines)} diff lines) [DELETED; pass --include-deleted to view] ===\n",
                    cfg.max_bytes,
                )
            tag = " [DIFF-W]" if used_w else ""
            if len(diff_lines) > cfg.max_file_lines:
                headers, total_hunks = extract_hunk_headers(diff_text)
                hint = _extract_first_new_line_range(headers, cfg.max_file_lines)
                drill = build_drill_cmd(rel_path, hint, repo_arg)
                out_lines = [
                    f"=== DIFF {rel_path}{tag} [TRUNCATED: {len(diff_lines)} lines > {cfg.max_file_lines}] ===",
                    "Hunks:",
                    *[f"  {h}" for h in headers],
                ]
                if total_hunks > len(headers):
                    out_lines.append(f"  ... (+{total_hunks - len(headers)} more hunks)")
                out_lines.append(f"Drill-down file lines: {drill}")
                out_lines.append(
                    f"Or raise cap: {build_drill_cmd(rel_path, None, repo_arg)} --max-file-lines {min(len(diff_lines), 500)}"
                )
                return 0, cap_utf8_output("\n".join(out_lines) + "\n", cfg.max_bytes)
            return 0, cap_utf8_output(
                f"=== DIFF {rel_path}{tag} ===\n{diff_text.rstrip()}\n",
                cfg.max_bytes,
            )

    # Fallback: safe preview of file on disk (e.g., untracked file or non-git directory).
    if not abs_path.is_file():
        return 2, f"[ERROR] File not found and no Git diff available: {file_arg}\n"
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
) -> str:
    is_range = base_spec is not None and ".." in base_spec
    has_head_commit = has_git_head(repo_root)

    if is_range:
        assert base_spec is not None
        entries = collect_base_range_entries(repo_root, base_spec)
    else:
        entries = parse_git_status_porcelain_z(repo_root, cfg, no_filter)
        if base_spec is not None:
            # Merge tracked diffs relative to --base <ref> with working tree untracked files.
            base_entries = collect_base_range_entries(repo_root, base_spec)
            untracked_only = [e for e in entries if e.status == "??"]
            entries = base_entries + untracked_only

    numstat = collect_numstat(repo_root, base_spec)
    entries = enrich_entries(repo_root, entries, numstat, cfg, no_filter, include_deleted)

    if not entries:
        scope = f"base={base_spec}" if base_spec else "working tree"
        return f"[safe_diff] Clean ({scope}): 0 changed or untracked files.\n"

    # Pre-render sections so dynamic skips (e.g. WHITESPACE-ONLY) reflect accurately in the manifest!
    rendered: list[tuple[ChangeEntry, str, str]] = []
    if not stat_only:
        for e in entries:
            if e.skip_reason is not None:
                continue
            if e.status == "??":
                full, stub = render_untracked_or_new_section(repo_root, e, cfg, repo_arg)
                rendered.append((e, full, stub))
            else:
                full, stub, dyn_skip = render_tracked_diff_section(
                    repo_root, e, base_spec, cfg, repo_arg, has_head_commit
                )
                if dyn_skip is not None:
                    e.skip_reason = dyn_skip
                elif full is not None and stub is not None:
                    rendered.append((e, full, stub))

    total_add = sum(e.added for e in entries if e.added is not None)
    total_del = sum(e.deleted for e in entries if e.deleted is not None)
    skipped_cnt = sum(1 for e in entries if e.skip_reason is not None)
    scope_desc = f"base={base_spec}" if base_spec else ("HEAD vs working tree" if has_head_commit else "unborn repo (no commits)")

    header_lines = [
        f"[safe_diff] Repo: {repo_root.name} | Scope: {scope_desc} | Budget: {format_size(cfg.max_bytes)}",
        f"Summary: {len(entries)} item(s) (+{total_add}/-{total_del}), {skipped_cnt} auto-skipped/collapsed",
        "Manifest (priority: source -> config -> tests -> docs):",
    ]
    for e in entries:
        header_lines.append(format_manifest_line(e))

    manifest_text = "\n".join(header_lines) + "\n"
    if stat_only:
        return cap_utf8_output(manifest_text, cfg.max_bytes)

    # Assemble body strictly within cfg.max_bytes.
    # Reserve space for a possible omitted-files footer.
    reserve_footer = 320
    output_parts = [manifest_text]
    used_bytes = len(manifest_text.encode("utf-8"))
    omitted: list[str] = []

    if used_bytes >= cfg.max_bytes:
        return cap_utf8_output(manifest_text, cfg.max_bytes)

    for e, full_sec, stub_sec in rendered:
        chunk_full = "\n" + full_sec
        chunk_stub = "\n" + stub_sec
        full_b = len(chunk_full.encode("utf-8"))
        stub_b = len(chunk_stub.encode("utf-8"))

        if used_bytes + full_b + reserve_footer <= cfg.max_bytes:
            output_parts.append(chunk_full)
            used_bytes += full_b
        elif used_bytes + stub_b + reserve_footer <= cfg.max_bytes:
            output_parts.append(chunk_stub)
            used_bytes += stub_b
        else:
            omitted.append(e.path)

    if omitted:
        shown = omitted[:10]
        extra = f" (+{len(omitted) - len(shown)} more)" if len(omitted) > len(shown) else ""
        footer = (
            f"\n[BUDGET REACHED: {format_size(cfg.max_bytes)}] Omitted {len(omitted)} file(s): "
            f"{', '.join(shown)}{extra}\n"
            f"Inspect any file with: {build_drill_cmd(shown[0], None, repo_arg)}\n"
        )
        output_parts.append(footer)

    return cap_utf8_output("".join(output_parts), cfg.max_bytes)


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
    args = parser.parse_args(argv)

    target_dir = Path(args.repo).resolve()
    if not target_dir.exists():
        sys.stderr.write(f"[ERROR] Path does not exist: {target_dir}\n")
        return 2

    repo_root = find_git_root(target_dir)
    cfg = load_config(repo_root)
    if args.max_bytes is not None:
        cfg.max_bytes = max(512, args.max_bytes)
    if args.max_file_lines is not None:
        cfg.max_file_lines = max(10, args.max_file_lines)
    if args.max_new_bytes is not None:
        cfg.max_new_bytes = max(512, args.max_new_bytes)
    if args.max_untracked_per_dir is not None:
        cfg.max_untracked_per_dir = max(1, args.max_untracked_per_dir)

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
            sys.stderr.write(output)
        else:
            sys.stdout.write(output)
        return code

    if repo_root is None:
        sys.stderr.write(
            f"[ERROR] Not a Git repository: {target_dir}. "
            "Pass --file <path> --lines 1:120 to safely preview a file outside Git.\n"
        )
        return 2

    if args.base and ".." not in args.base:
        verify = run_git(repo_root, ["rev-parse", "--verify", args.base])
        if verify.returncode != 0:
            sys.stderr.write(f"[ERROR] Unknown Git ref: {args.base}\n")
            return 2

    report = build_report(
        repo_root=repo_root,
        base_spec=args.base,
        stat_only=args.stat,
        no_filter=args.no_filter,
        include_deleted=args.include_deleted,
        cfg=cfg,
        repo_arg=args.repo,
    )
    sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
