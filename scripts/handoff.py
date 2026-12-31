#!/usr/bin/env python3
"""Zero-dependency out-of-repo multi-agent handoff helper for fl-ai-universal.

Mechanically enforces:
  1. Strict directory confinement: NEVER reads, lists, or traverses above
     <handoff-dir> (preventing accidental access to drive roots like D:\\ or
     $HOME), and blocks symlink / Windows junction escape.
  2. Per-machine path resolution without polluting project Git repos:
       --dir > FL_AI_HANDOFF_DIR > ~/.config/fl-ai-universal/handoff.json > ~/.fl-ai-handoff
  3. Safe auto-creation on write (`next`), strictly read-only on `status`/`latest`/`read`.
  4. Global sequential append-only numbering (`01`, `02`, `03`, ...) that supports
     arbitrary multi-round review/fix loops without collisions or overwriting.
  5. 12 KB UTF-8 hard output budget (consistent with safe_diff.py).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Iterator

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from safe_diff import (  # noqa: E402
    FILE_ATTRIBUTE_OFFLINE,
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
    FILE_ATTRIBUTE_RECALL_ON_OPEN,
    FILE_ATTRIBUTE_REPARSE_POINT,
    cap_utf8_output,
    python_command,
    probe_git_repo,
)

IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_SYMLINK = 0xA000000C

if sys.platform.startswith("win"):
    for _stream_name in ("stdout", "stderr"):
        _stream = getattr(sys, _stream_name, None)
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

REPO_NAME = "fl-ai-universal"
DEFAULT_HANDOFF_DIR_NAME = ".fl-ai-handoff"
HANDOFF_CONFIG_REL_PATH = Path(".config") / REPO_NAME / "handoff.json"
HANDOFF_ENV_VAR = "FL_AI_HANDOFF_DIR"
TASK_META_FILENAME = ".handoff-meta.json"
TASK_LOCK_FILENAME = ".handoff.lock"
DEFAULT_MAX_OUTPUT_BYTES = 12288
SIZE_WARN_BYTES = 8192
MAX_META_BYTES = 65536

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATED_TASK_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([a-z0-9][a-z0-9_-]{0,47})$")
TASK_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
STAGE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
NUMBERED_MD_RE = re.compile(r"^(\d{2,})-(.+)\.md$", re.IGNORECASE)
REPLY_STAGE = {
    "impl": "codereview", "fix": "codereview",
    "plan": "review", "s3": "review", "gate": "review", "discuss": "discuss",
}
SIDE_DRAFT_RE = re.compile(r"^\d+-(?:ideas|third)-", re.IGNORECASE)


@dataclass(frozen=True)
class HandoffRootResolution:
    path: Path
    source: str  # "cli" | "env" | "config" | "default"


@dataclass(frozen=True)
class NumberedFile:
    seq: int
    name: str
    path: Path
    mtime: float
    size: int


@dataclass(frozen=True)
class TaskInfo:
    name: str
    path: Path
    repo: str | None
    created_at: str | None
    files: tuple[NumberedFile, ...]
    sort_mtime: float


def _norm_path(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _is_within_dir(base: Path, candidate: Path) -> bool:
    base_norm = _norm_path(base)
    cand_norm = _norm_path(candidate)
    try:
        return os.path.commonpath([base_norm, cand_norm]) == base_norm
    except ValueError:
        return False


def _is_fs_or_unc_root(path: Path) -> bool:
    try:
        if path.parent == path:
            return True
    except Exception:
        pass
    return len(path.parts) <= 1


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0) or 0
    reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
    if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) or reparse_tag in (
        IO_REPARSE_TAG_MOUNT_POINT,
        IO_REPARSE_TAG_SYMLINK,
    ):
        return True
    return False


def _is_unsafe_entry_stat(st: os.stat_result) -> str | None:
    if stat.S_ISLNK(st.st_mode):
        return "SYMLINK"
    attrs = getattr(st, "st_file_attributes", 0) or 0
    reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
    if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) or reparse_tag in (
        IO_REPARSE_TAG_MOUNT_POINT,
        IO_REPARSE_TAG_SYMLINK,
    ):
        return "REPARSE-POINT"
    if attrs & (
        FILE_ATTRIBUTE_OFFLINE
        | FILE_ATTRIBUTE_RECALL_ON_OPEN
        | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    ):
        return "OFFLINE"
    return None


def _validate_rel_inside_root(
    base_root: Path,
    rel_path: Path,
    *,
    boundary_label: str,
    expect_file: bool = True,
) -> Path:
    """Ensure every component of rel_path stays strictly inside base_root without symlinks/junctions."""
    if rel_path.is_absolute() or any(part in ("", ".", "..") for part in rel_path.parts):
        raise ValueError(f"Refusing unsafe relative path inside {boundary_label}: {rel_path}")
    root_resolved = base_root.resolve()
    parts = rel_path.parts
    for idx in range(len(parts)):
        cur = root_resolved.joinpath(*parts[: idx + 1])
        is_leaf = idx == len(parts) - 1
        try:
            st = os.stat(cur, follow_symlinks=False)
        except FileNotFoundError:
            break
        except OSError as exc:
            raise ValueError(f"Cannot inspect {boundary_label} path {cur}: {exc}") from exc

        unsafe = _is_unsafe_entry_stat(st)
        if unsafe is not None:
            raise ValueError(f"Refusing to access {unsafe.lower()} inside {boundary_label} boundary: {cur}")

        try:
            resolved = cur.resolve()
        except OSError as exc:
            raise ValueError(f"Cannot resolve {boundary_label} path {cur}: {exc}") from exc
        if not _is_within_dir(root_resolved, resolved):
            raise ValueError(
                f"Refusing path escaping {boundary_label} boundary ({root_resolved}): {cur} -> {resolved}"
            )

        if not is_leaf:
            if not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"Expected directory along {boundary_label} path, found non-directory: {cur}")
        elif expect_file:
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Expected regular file inside {boundary_label}, found non-file: {cur}")
        else:
            if not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"Expected directory inside {boundary_label}, found non-directory: {cur}")

    return root_resolved.joinpath(*parts)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def _task_write_lock(task_dir: Path) -> Iterator[None]:
    """Serialize allocation and publication. Keep the file so waiters lock the same object."""
    path = _validate_rel_inside_root(task_dir, Path(TASK_LOCK_FILENAME), boundary_label="handoff task")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # Both operating systems release this lock on close, including process exit.


def _create_file_exclusive(path: Path, data: bytes) -> None:
    """Create a brand-new file exclusively (append-only; NEVER overwrites existing files)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(str(path), flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except Exception:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _expand_handoff_input(raw: str, home_dir: Path) -> Path:
    stripped = raw.strip()
    if not stripped:
        raise ValueError("Handoff directory path cannot be empty.")
    if any(ch in stripped for ch in ("\x00", "\r", "\n")):
        raise ValueError("Handoff directory path contains invalid control characters.")
    if stripped.lower() == "default":
        return home_dir / DEFAULT_HANDOFF_DIR_NAME
    if stripped == "~":
        return home_dir
    if stripped.startswith("~/") or stripped.startswith("~\\"):
        return home_dir / stripped[2:]
    return Path(stripped)


def _format_cmd_path(path_str: str) -> str:
    if any(ch in path_str for ch in (" ", "\t", '"')):
        escaped = path_str.replace('"', '\\"')
        return f'"{escaped}"'
    return path_str


def validate_handoff_root(
    raw_or_path: str | Path,
    home_dir: Path,
    *,
    tool_repo_root: Path | None = None,
    target_repo_root: Path | None = None,
) -> Path:
    """Validate handoff root strictly against drive roots, $HOME, repos, and symlinks/junctions."""
    home_resolved = home_dir.resolve()
    if isinstance(raw_or_path, str):
        candidate = _expand_handoff_input(raw_or_path, home_resolved)
    else:
        candidate = raw_or_path

    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate

    # Reject if the candidate path itself (or its deepest existing parent when not yet created)
    # is a symlink or Windows junction.
    if _is_reparse_or_symlink(candidate):
        raise ValueError(f"Refusing to use symlink or junction as handoff directory: {candidate}")
    if not candidate.exists():
        probe_parent = candidate.parent
        while probe_parent != probe_parent.parent and not probe_parent.exists():
            probe_parent = probe_parent.parent
        if probe_parent != probe_parent.parent and _is_reparse_or_symlink(probe_parent):
            raise ValueError(f"Refusing handoff directory under symlink or junction parent: {probe_parent}")

    # Also reject if any existing non-OS ancestor suffix inside home_dir is a symlink/junction.
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise ValueError(f"Cannot resolve handoff directory {candidate}: {exc}") from exc

    if _is_fs_or_unc_root(resolved):
        raise ValueError(
            f"Refusing filesystem/drive/UNC root as handoff directory ({resolved}); "
            "use a dedicated subdirectory (e.g., D:/ai-handoff or ~/.fl-ai-handoff)."
        )

    if _norm_path(resolved) == _norm_path(home_resolved):
        raise ValueError(
            f"Refusing home directory itself as handoff directory ({resolved}); "
            "use a dedicated subdirectory such as ~/.fl-ai-handoff."
        )

    if tool_repo_root is not None:
        tool_resolved = tool_repo_root.resolve()
        if _is_within_dir(tool_resolved, resolved) or _is_within_dir(resolved, tool_resolved):
            raise ValueError(
                f"Refusing handoff directory overlapping {REPO_NAME} tool repo ({tool_resolved}): {resolved}"
            )

    if target_repo_root is not None:
        repo_resolved = target_repo_root.resolve()
        if _is_within_dir(repo_resolved, resolved):
            raise ValueError(
                f"Refusing in-repo handoff directory ({resolved}) inside target repo ({repo_resolved}); "
                "handoff directory must be outside the target code repository."
            )
        if _is_within_dir(resolved, repo_resolved):
            raise ValueError(
                f"Refusing handoff directory ({resolved}) that contains target repo ({repo_resolved}) as a subdirectory."
            )

    if resolved.exists():
        if _is_reparse_or_symlink(resolved):
            raise ValueError(f"Refusing symlink/junction handoff directory: {resolved}")
        if not resolved.is_dir():
            raise ValueError(f"Handoff path exists but is not a directory: {resolved}")

    return resolved


def get_handoff_config_path(home_dir: Path) -> Path:
    return _validate_rel_inside_root(
        home_dir,
        HANDOFF_CONFIG_REL_PATH,
        boundary_label="home",
        expect_file=True,
    )


def load_handoff_config(home_dir: Path) -> Path | None:
    """Read configured handoff directory from ~/.config/fl-ai-universal/handoff.json, or None if unset."""
    home_resolved = home_dir.resolve()
    if not home_resolved.is_dir():
        return None
    cfg_path = get_handoff_config_path(home_resolved)
    if not cfg_path.is_file():
        return None
    raw_bytes = cfg_path.read_bytes()
    if len(raw_bytes) > MAX_META_BYTES:
        raise ValueError(f"Handoff config file is unexpectedly large: {cfg_path}")
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid handoff config JSON in {cfg_path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("handoff_dir"), str) or not data["handoff_dir"].strip():
        raise ValueError(f"Invalid handoff config schema in {cfg_path}: missing non-empty 'handoff_dir'")
    return validate_handoff_root(data["handoff_dir"], home_resolved)


def save_handoff_config(
    home_dir: Path,
    handoff_root: Path,
    *,
    dry_run: bool = False,
) -> tuple[Path, str]:
    """Persist machine-local handoff_dir to ~/.config/fl-ai-universal/handoff.json.

    Returns (config_path, op) where op is CREATE | UPDATE | SKIP.
    """
    home_resolved = home_dir.resolve()
    cfg_path = get_handoff_config_path(home_resolved)
    payload_str = (
        json.dumps(
            {
                "version": 1,
                "handoff_dir": handoff_root.as_posix(),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    if cfg_path.is_file():
        existing = cfg_path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if existing == payload_str:
            return cfg_path, "SKIP"
        op = "UPDATE"
    else:
        op = "CREATE"
    if not dry_run:
        _atomic_write_bytes(cfg_path, payload_str.encode("utf-8"))
    return cfg_path, op


def clear_handoff_config(home_dir: Path, *, dry_run: bool = False) -> tuple[Path, str]:
    """Remove ~/.config/fl-ai-universal/handoff.json (NEVER deletes the handoff folder itself)."""
    home_resolved = home_dir.resolve()
    cfg_path = get_handoff_config_path(home_resolved)
    if not cfg_path.is_file():
        return cfg_path, "SKIP"
    if not dry_run:
        cfg_path.unlink()
        # Prune empty ~/.config/fl-ai-universal only (never touch ~/.config).
        stop_dir = home_resolved / ".config"
        cur = cfg_path.parent
        while _norm_path(cur) != _norm_path(stop_dir) and _is_within_dir(stop_dir, cur):
            try:
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent
    return cfg_path, "REMOVE"


def resolve_handoff_root(
    *,
    cli_dir: str | None = None,
    home_dir: Path | None = None,
    tool_repo_root: Path | None = None,
    target_repo_root: Path | None = None,
    env: dict[str, str] | None = None,
) -> HandoffRootResolution:
    home_resolved = (home_dir if home_dir is not None else Path.home()).resolve()
    env_map = os.environ if env is None else env

    if cli_dir is not None and cli_dir.strip():
        resolved = validate_handoff_root(
            cli_dir,
            home_resolved,
            tool_repo_root=tool_repo_root,
            target_repo_root=target_repo_root,
        )
        return HandoffRootResolution(resolved, "cli")

    env_val = (env_map.get(HANDOFF_ENV_VAR) or "").strip()
    if env_val:
        resolved = validate_handoff_root(
            env_val,
            home_resolved,
            tool_repo_root=tool_repo_root,
            target_repo_root=target_repo_root,
        )
        return HandoffRootResolution(resolved, "env")

    configured = load_handoff_config(home_resolved)
    if configured is not None:
        resolved = validate_handoff_root(
            configured,
            home_resolved,
            tool_repo_root=tool_repo_root,
            target_repo_root=target_repo_root,
        )
        return HandoffRootResolution(resolved, "config")

    default_path = validate_handoff_root(
        home_resolved / DEFAULT_HANDOFF_DIR_NAME,
        home_resolved,
        tool_repo_root=tool_repo_root,
        target_repo_root=target_repo_root,
    )
    return HandoffRootResolution(default_path, "default")


def resolve_repo_root(repo_arg: str | None) -> Path | None:
    if not repo_arg:
        return None
    candidate = Path(repo_arg).resolve()
    if not candidate.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {candidate}")
    probe = probe_git_repo(candidate)
    if probe.status == "OK" and probe.repo_root is not None:
        return probe.repo_root.resolve()
    return candidate


def _validate_single_segment(name: str, label: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise ValueError(f"{label} cannot be empty.")
    if any(sep in cleaned for sep in ("/", "\\", ":")) or cleaned in (".", "..") or ".." in cleaned:
        raise ValueError(f"Refusing unsafe {label} containing path traversal or separators: {name}")
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValueError(f"Refusing {label} containing control characters.")
    return cleaned


def _normalize_stage(raw: str) -> str:
    cleaned = raw.strip().lower()
    if not STAGE_RE.match(cleaned):
        raise ValueError(f"Invalid --stage '{raw}': use lowercase letters/digits/hyphens (e.g. plan, review, s3, impl, codereview).")
    return cleaned


def _normalize_model(raw: str) -> str:
    cleaned = raw.strip().lower()
    if not MODEL_RE.match(cleaned) or ".." in cleaned:
        raise ValueError(f"Invalid --model '{raw}': use lowercase letters/digits/._- (e.g. gemini, claude, gpt, codex).")
    return cleaned


def _normalize_slug(raw: str) -> str:
    cleaned = raw.strip().lower()
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", cleaned).strip("-_")
    if not cleaned or not TASK_SLUG_RE.match(cleaned):
        raise ValueError(f"Invalid --task slug '{raw}': use alphanumeric/hyphen/underscore characters.")
    return cleaned


def _list_numbered_files(task_dir: Path, *, strict: bool = False) -> list[NumberedFile]:
    root_resolved = task_dir.resolve()
    items: list[NumberedFile] = []
    try:
        entries = list(os.scandir(root_resolved))
    except OSError:
        if strict:
            raise
        return items
    for entry in entries:
        if entry.name.startswith("."):
            continue
        m = NUMBERED_MD_RE.match(entry.name)
        if not m:
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            if strict:
                raise
            continue
        if _is_unsafe_entry_stat(st) is not None or not stat.S_ISREG(st.st_mode):
            continue
        file_path = root_resolved / entry.name
        try:
            resolved = file_path.resolve()
        except OSError:
            if strict:
                raise
            continue
        if not _is_within_dir(root_resolved, resolved) or _norm_path(resolved.parent) != _norm_path(root_resolved):
            continue
        items.append(
            NumberedFile(
                seq=int(m.group(1)),
                name=entry.name,
                path=resolved,
                mtime=st.st_mtime,
                size=st.st_size,
            )
        )
    items.sort(key=lambda x: (x.seq, x.name.lower()))
    return items


def _read_task_meta(task_dir: Path) -> tuple[bool, str | None, str | None]:
    meta_path = task_dir / TASK_META_FILENAME
    invalid = f"Cannot verify task ownership from {meta_path}"
    try:
        st = os.stat(meta_path, follow_symlinks=False)
    except FileNotFoundError:
        return False, None, None
    except OSError as exc:
        raise ValueError(invalid) from exc
    if _is_unsafe_entry_stat(st) is not None or not stat.S_ISREG(st.st_mode) or st.st_size > MAX_META_BYTES:
        raise ValueError(invalid)
    try:
        data = json.loads(meta_path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(invalid) from exc
    if not isinstance(data, dict) or "repo" not in data:
        raise ValueError(invalid)
    repo = data["repo"]
    if repo is not None and (not isinstance(repo, str) or not repo.strip() or "\0" in repo):
        raise ValueError(invalid)
    created_at = data.get("created_at") if isinstance(data.get("created_at"), str) else None
    return True, repo, created_at


def _inspect_task_dir(root_resolved: Path, name: str, *, exact: bool = False) -> TaskInfo | None:
    """Inspect one direct child of the handoff root; None when missing, unsafe, or not a handoff task."""
    child = root_resolved / name
    try:
        st = os.stat(child, follow_symlinks=False)
    except OSError:
        return None
    if _is_unsafe_entry_stat(st) is not None or not stat.S_ISDIR(st.st_mode):
        return None
    try:
        child_resolved = child.resolve()
    except OSError:
        return None
    if not _is_within_dir(root_resolved, child_resolved) or _norm_path(child_resolved.parent) != _norm_path(root_resolved):
        return None
    try:
        has_meta, repo, created_at = _read_task_meta(child_resolved)
    except ValueError:
        # A damaged record is not a legacy folder. Isolate it from unrelated task lookups.
        if exact:
            raise
        return None
    files = _list_numbered_files(child_resolved)
    if not files and not has_meta:
        # Skip unrelated empty folders that have neither numbered handoff docs nor task metadata.
        return None
    return TaskInfo(
        name=name,
        path=child_resolved,
        repo=repo,
        created_at=created_at,
        files=tuple(files),
        sort_mtime=max((f.mtime for f in files), default=st.st_mtime),
    )


def _discover_tasks(handoff_root: Path, name_filter: Callable[[str], bool] | None = None) -> list[TaskInfo]:
    """Scan ONLY direct subdirectories of handoff_root (never touches handoff_root.parent).

    With name_filter, sibling folders whose names do not match are skipped before any of
    their files or metadata are read.
    """
    if not handoff_root.is_dir():
        return []
    root_resolved = handoff_root.resolve()
    tasks: list[TaskInfo] = []
    try:
        entries = list(os.scandir(root_resolved))
    except OSError as exc:
        raise ValueError(f"Cannot list handoff directory {root_resolved}: {exc}") from exc

    for entry in entries:
        if entry.name.startswith("."):
            continue
        if name_filter is not None and not name_filter(entry.name):
            continue
        info = _inspect_task_dir(root_resolved, entry.name)
        if info is not None:
            tasks.append(info)

    tasks.sort(key=lambda t: (t.sort_mtime, t.name), reverse=True)
    return tasks


def _locate_task_exact(handoff_root: Path, task_name: str) -> TaskInfo | None:
    """Look up one task folder by its exact name without listing the handoff root."""
    if not handoff_root.is_dir():
        return None
    task_dir = _validate_rel_inside_root(
        handoff_root,
        Path(task_name),
        boundary_label="handoff root",
        expect_file=False,
    )
    if not task_dir.is_dir():
        return None
    return _inspect_task_dir(handoff_root.resolve(), task_name, exact=True)


def _select_task(handoff_root: Path, selector: str, repo_root: Path | None = None) -> TaskInfo:
    """Resolve --task: an exact YYYY-MM-DD-<slug> folder is opened directly; a bare slug
    lists folder names only and reads just the matching candidates."""
    clean = _validate_single_segment(selector, "--task")
    if DATED_TASK_RE.match(clean.lower()):
        found = _locate_task_exact(handoff_root, clean)
        if found is None:
            raise ValueError(f"Task '{selector}' not found under handoff root (exact folder lookup).")
        _require_task_repo(found.repo, repo_root)
        return found
    lowered = clean.lower()
    suffix = f"-{lowered}"
    candidates = _discover_tasks(handoff_root, lambda name: name.lower() == lowered or name.lower().endswith(suffix))
    scoped = _repo_candidates(candidates, repo_root)
    if candidates and not scoped:
        raise ValueError(f"No task matching '{selector}' belongs to --repo.")
    return _match_task_selector(scoped, clean)


def _match_task_selector(tasks: list[TaskInfo], selector: str) -> TaskInfo:
    clean = _validate_single_segment(selector, "--task")
    exact = [t for t in tasks if t.name.lower() == clean.lower()]
    if len(exact) == 1:
        return exact[0]
    suffix = f"-{clean.lower()}"
    suffix_matches = [t for t in tasks if t.name.lower().endswith(suffix)]
    if len(suffix_matches) == 1:
        return suffix_matches[0]
    if len(suffix_matches) > 1:
        names = ", ".join(t.name for t in suffix_matches[:5])
        raise ValueError(f"Ambiguous --task '{selector}'; pass exact folder name: {names}")
    available = ", ".join(t.name for t in tasks[:5]) if tasks else "(none)"
    raise ValueError(f"Task '{selector}' not found under handoff root. Available recent tasks: {available}")


def _repo_matches(recorded_repo: str | None, repo_root: Path) -> bool:
    if not recorded_repo:
        return False
    return _norm_path(Path(recorded_repo)) == _norm_path(repo_root)


def _require_task_repo(recorded_repo: str | None, repo_root: Path | None) -> None:
    if repo_root is not None and recorded_repo and not _repo_matches(recorded_repo, repo_root):
        raise ValueError("--repo does not match the recorded task repository.")


def _repo_candidates(tasks: list[TaskInfo], repo_root: Path | None) -> list[TaskInfo]:
    """Prefer an explicit match, with legacy unrecorded folders as the only fallback."""
    if repo_root is None:
        return tasks
    matched = [t for t in tasks if _repo_matches(t.repo, repo_root)]
    return matched or [t for t in tasks if t.repo is None]


def _review_target(name: str, files: Iterable[NumberedFile]) -> NumberedFile:
    """Match an existing main draft by exact name without reading its contents."""
    item = next((f for f in files if f.name == name), None)
    if item is None:
        raise ValueError("--target must name an existing safe numbered file in this task.")
    parts = item.path.stem.split("-", 2)
    if len(parts) != 3 or parts[1] not in REPLY_STAGE or not MODEL_RE.fullmatch(parts[2]) or ".." in parts[2]:
        raise ValueError("--target must be a numbered impl, fix, plan, s3, gate or discuss draft.")
    return item


def _build_relay_cmd(
    tool_repo_root: Path,
    handoff_root: Path,
    target_file: Path,
    stage: str,
    next_seq_after: int,
    *,
    repo_root: Path | None = None,
    prev_file_name: str | None = None,
    reviewed: NumberedFile | None = None,
    later_main: tuple[str, ...] = (),
) -> str:
    del prev_file_name  # Retained for signature compatibility; do not nudge full reread of prior docs.
    if stage == "ideas":
        return (
            f"{target_file.as_posix()} 是想法稿，按需选读，不构成阻断、放行或新任务。"
            "接力沿用指定主稿的 [RELAY-CMD] 和原权限。"
        )

    root_ref = handoff_root.as_posix()
    repo_ref = repo_root.as_posix() if repo_root is not None else "<目标仓库路径>"
    multi_agent_ref = _format_cmd_path((tool_repo_root / "multi-agent.md").as_posix())
    read_scope = (
        f"请完整读取 {target_file.as_posix()}，历史稿按缺口补读。\n"
        f"先完整读 {multi_agent_ref} 第一至三章，按角色执行。"
    )
    boundary = f"不改前序交接文件，严禁读取/列举 {root_ref} 上层目录及无关目录。"
    if stage in ("review", "codereview"):
        # Returning a review does not imply that more work or a fix was authorized.
        return (
            f"{read_scope}\n"
            "交给原主写方核实，向负责人汇报，需复核时回给复审方。\n"
            "负责人本轮交办：无\n"
            "负责人转发即同意代拟的交办内容。门禁事项不代拟，转发不算批准，须等负责人明说。\n"
            "Git 授权不得代拟，换人或转发不转移专属授权。先核对原目标进展，做法存疑先验证关键假设，暂停依赖它的修改。\n"
            f"在 {repo_ref} 只处理未解除的 🔴 阻断项、待决分歧和本轮交办。待拍板事项先等决定，其他能做的先做完。\n"
            f"{boundary}\n"
            "新发现或建议同时写进聊天汇报和下一棒短卡。有新想法随稿简记，无新增不凑稿。"
        )

    if stage not in REPLY_STAGE and stage != "third":
        return (
            f"{read_scope}\n"
            f"阶段 {stage} 未登记。接收方仅可只读核对，向负责人报告，不写码、不落稿、不代拟交办。{boundary}"
        )

    handoff_ref = _format_cmd_path((tool_repo_root / "scripts" / "handoff.py").as_posix())
    repo_cmd = _format_cmd_path(repo_ref)
    scope = f"--dir {_format_cmd_path(root_ref)} --repo {repo_cmd} --task {_format_cmd_path(target_file.parent.name)}"
    if stage == "third":
        if reviewed is None:
            raise ValueError("third requires a validated --target.")
        _, source_stage, author = reviewed.path.stem.split("-", 2)
        reply_stage = REPLY_STAGE[source_stage]
        read = f"{python_command()} -X utf8 {handoff_ref} read {scope} --max-bytes 60000 --file"
        lines = [
            f"转给复审汇总方，严格只读目标仓库，汇总后只回主写方 {author}。{boundary}",
            "若你是本轮第三方，提醒误转并停下。若你是主写方，原因不明时先问是否误转。"
            "确认复审方不可用且无人接替时，按普通复审意见核实下列稿件，注明没有独立汇总及未覆盖范围，跳过汇总写稿命令。",
            f"先完整读 {multi_agent_ref} 第一至三章和“第三方参与”。按下列顺序指定读稿，截断就调大 --max-bytes 补读。"
            "先用 latest（不加 --read）看一遍文件名，下面没列出的主线稿按缺口补读，未解除的 🔴 带进汇总。",
            f"先核对受审主稿、原需求和当前版本：\n{read} {reviewed.name}",
        ]
    else:
        reply_stage = REPLY_STAGE[stage]
        role = "研讨" if reply_stage == "discuss" else "复审"
        lines = [
            read_scope,
            f"你是{role}方，严格只读目标仓库，仅新建本轮{role}稿，回给{'发起方' if role == '研讨' else '主写方'}。{boundary}",
        ]
    if reply_stage == "discuss":
        lines.append(f"只研讨，不写码。围绕争议和关键假设讨论，仅在质疑具体事实时抽查 {repo_ref}。")
    elif reply_stage == "codereview":
        safe_diff_ref = _format_cmd_path((tool_repo_root / "scripts" / "safe_diff.py").as_posix())
        lines.extend([
            "对照原需求核实验收和实际进展，独立复审改动，先查最可能推翻结论的反例。一并评估主写方新发现的问题或改动建议。",
            "核对范围。任务含提交须用 --base 加任务起点提交号，起点不明先补证。"
            "仅看未提交部分或无 Git 时才去掉 --base 及其参数。审指定版本见第三章。",
            f"{python_command()} -X utf8 {safe_diff_ref} --repo {repo_cmd} --base TASK_START_SHA",
            "有截断或遗漏按第三章补看，未核实的范围要明说。",
        ])
    else:
        lines.append(
            f"对照原需求评估问题、理由和改动建议，按需查 {repo_ref}。能留到实现后验证的写成验收项，不因此标红。"
        )
    if stage == "third":
        if later_main:
            lines.append("先按编号补读后续主线稿（替换上方 --file），保留未解除的 🔴，核对版本变化：" + "、".join(later_main))
        lines.extend([
            "先独立判断并留痕（授权内落稿，否则写在聊天里），再读第三方稿。已看过结论要说明，旧稿交办不沿用：",
            f"{read} {target_file.name}",
            "按最新实际版本逐条核实，写明采否依据、来源、分歧和未验项。不可投票解除红灯。仅交一份综合意见。",
        ])
    if reply_stage != "discuss":
        lines.extend([
            "分开判断能否放行和是否沿用当前做法。做法存疑先验证关键假设，不代拟相关续修。",
            "首行三选一：✅ 同意放行 / 🟡 带已知边界放行 / 🔴 暂不放行。",
            "主流程真漏洞或本轮放行关键条件在授权内仍无法核实，标 🔴 并按第一章写四要素。缺证不断言已有漏洞。",
            "未获批的门禁只停受影响步骤，待负责人拍板的事项单列并在聊天里说明。末尾附本轮未验项。",
        ])
    lines.extend([
        "【负责人已拍板豁免项】<按实填>。有新想法随稿简记，无新增不凑稿。",
        "有合规 UTF-8 草稿优先用 --input-file <草稿路径> 替换 --write-stdin，不用 Get-Content 转传。"
        "PowerShell 5.1 传正文先设 $OutputEncoding=[Text.UTF8Encoding]::new($false)。"
        f"核对首尾，编号以输出为准（预计 {next_seq_after:02d}）。",
        f"{python_command()} -X utf8 {handoff_ref} next {scope} --stage {reply_stage} --model <你的模型名> --write-stdin",
    ])
    return "\n".join(lines)


def _emit_capped(text: str, max_bytes: int) -> None:
    capped = cap_utf8_output(text, max_bytes)
    sys.stdout.write(capped)
    if not capped.endswith("\n"):
        sys.stdout.write("\n")


def cmd_status(args: argparse.Namespace, tool_repo_root: Path) -> int:
    home_dir = Path(args.home) if args.home else Path.home()
    repo_root = resolve_repo_root(args.repo)
    res = resolve_handoff_root(
        cli_dir=args.dir,
        home_dir=home_dir,
        tool_repo_root=tool_repo_root,
        target_repo_root=repo_root,
    )
    lines = [
        f"[HANDOFF-ROOT] {res.path.as_posix()}",
        f"[SOURCE={res.source.upper()}]",
        f"[EXISTS={'YES' if res.path.is_dir() else 'NO'}]",
    ]
    if repo_root is not None:
        lines.append(f"[REPO-FILTER] {repo_root.as_posix()}")

    tasks = _discover_tasks(res.path)
    if not tasks:
        lines.append("[HANDOFF=EMPTY] No handoff tasks found (read-only; no directory created).")
        _emit_capped("\n".join(lines) + "\n", args.max_bytes)
        return 0

    lines.append(f"[TASKS] {len(tasks)} task(s) (newest first):")
    for t in tasks[: args.limit]:
        latest_name = t.files[-1].name if t.files else "(no files)"
        repo_tag = t.repo if t.repo else "unrecorded"
        match_mark = " *" if (repo_root is not None and _repo_matches(t.repo, repo_root)) else ""
        lines.append(f"  - {t.name}{match_mark} | files={len(t.files)} | latest={latest_name} | repo={repo_tag}")
    _emit_capped("\n".join(lines) + "\n", args.max_bytes)
    return 0


def cmd_latest(args: argparse.Namespace, tool_repo_root: Path) -> int:
    home_dir = Path(args.home) if args.home else Path.home()
    repo_root = resolve_repo_root(args.repo)
    res = resolve_handoff_root(
        cli_dir=args.dir,
        home_dir=home_dir,
        tool_repo_root=tool_repo_root,
        target_repo_root=repo_root,
    )
    lines = [
        f"[HANDOFF-ROOT] {res.path.as_posix()}",
        f"[SOURCE={res.source.upper()}]",
    ]
    # An explicit --task is resolved by _select_task without a full sibling scan.
    tasks = [] if args.task else _discover_tasks(res.path)
    if not res.path.is_dir() or (not args.task and not tasks):
        lines.append("[HANDOFF=EMPTY] No handoff tasks found (read-only; no directory created).")
        _emit_capped("\n".join(lines) + "\n", args.max_bytes)
        return 0

    selected: TaskInfo | None = None
    match_mode = "LATEST"
    extra_candidates: list[TaskInfo] = []

    if args.task:
        selected = _select_task(res.path, args.task, repo_root)
        match_mode = "TASK-EXPLICIT"
    elif repo_root is not None:
        scoped = _repo_candidates(tasks, repo_root)
        if scoped:
            selected = scoped[0]
            match_mode = "REPO-EXACT" if selected.repo else "UNRECORDED-FALLBACK"
            extra_candidates = scoped[1:4]
        else:
            lines.append(f"[REPO-MATCH=NONE] No handoff task matches repo {repo_root.as_posix()}.")
            lines.append("[RECENT-OTHER-TASKS] Use the matching --repo to inspect one, or run `next` to start a new task:")
            for t in tasks[:5]:
                lines.append(f"  - {t.name} | repo={t.repo} | latest={t.files[-1].name if t.files else '(none)'}")
            _emit_capped("\n".join(lines) + "\n", args.max_bytes)
            return 0
    else:
        selected = tasks[0]
        extra_candidates = tasks[1:4]

    assert selected is not None
    next_seq = (selected.files[-1].seq + 1) if selected.files else 1
    lines.append(f"[MATCH={match_mode}]")
    lines.append(f"[TASK] {selected.name}")
    lines.append(f"[TASK-DIR] {selected.path.as_posix()}")
    lines.append(f"[REPO] {selected.repo or 'unrecorded'}")
    lines.append(f"[NEXT-SEQ] {next_seq:02d}")
    if selected.files:
        lines.append("[FILES]")
        for item in selected.files:
            lines.append(f"  - {item.name} ({item.size} B)")
        latest_file = selected.files[-1]
        lines.append(f"[LATEST-FILE] {latest_file.path.as_posix()}")
    else:
        latest_file = None
        lines.append("[FILES] (none)")
        lines.append("[LATEST-FILE] (none)")

    # Keep [FILES] ... [LATEST-FILE] intact for consumers that parse the list.
    main_file = next(
        (f for f in reversed(selected.files) if not SIDE_DRAFT_RE.match(f.name)), None
    )
    lines.append(f"[LATEST-MAIN] {main_file.name if main_file else '(none)'}")

    if extra_candidates:
        lines.append("[OTHER-RECENT-TASKS] " + ", ".join(t.name for t in extra_candidates))

    to_read = main_file if args.read_main else latest_file
    if (args.read or args.read_main) and to_read is not None:
        try:
            content = to_read.path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Latest handoff file is not valid UTF-8 ({to_read.path}): {exc}") from exc
        lines.append(f"\n=== CONTENT: {to_read.name} ===")
        lines.append(content)

    _emit_capped("\n".join(lines) + "\n", args.max_bytes)
    return 0


def cmd_read(args: argparse.Namespace, tool_repo_root: Path) -> int:
    home_dir = Path(args.home) if args.home else Path.home()
    repo_root = resolve_repo_root(args.repo)
    res = resolve_handoff_root(
        cli_dir=args.dir,
        home_dir=home_dir,
        tool_repo_root=tool_repo_root,
        target_repo_root=repo_root,
    )
    selected = _select_task(res.path, args.task, repo_root)
    file_name = _validate_single_segment(args.file, "--file")
    target_path = _validate_rel_inside_root(
        selected.path,
        Path(file_name),
        boundary_label="handoff task",
        expect_file=True,
    )
    if not target_path.is_file():
        raise FileNotFoundError(f"Handoff file not found: {target_path}")
    try:
        content = target_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Handoff file is not valid UTF-8 ({target_path}): {exc}") from exc

    header = "\n".join(
        [
            f"[HANDOFF-ROOT] {res.path.as_posix()}",
            f"[TASK] {selected.name}",
            f"[FILE] {target_path.as_posix()}",
            f"=== CONTENT: {file_name} ===",
        ]
    )
    _emit_capped(f"{header}\n{content}\n", args.max_bytes)
    return 0


def _read_draft(path: Path, repo_root: Path | None, handoff_root: Path) -> str:
    """Only accept an explicit local draft inside the project or its scratch directory."""
    if repo_root is None:
        raise ValueError("--input-file requires --repo.")
    path = path.absolute()
    if ".." in path.parts or path.drive.startswith("\\\\") or ":" in path.name:
        raise ValueError("Unsafe --input-file path.")
    # %TEMP% can use the short 8.3 name on Windows. Normalize only this known prefix,
    # never resolve a user-controlled link before checking each draft path component.
    temp_alias = Path(tempfile.gettempdir())
    temp = temp_alias.resolve()
    if path.is_relative_to(temp_alias):
        path = temp / path.relative_to(temp_alias)
    scratch = temp / "ai-scratch" / repo_root.name
    if path.is_relative_to(repo_root):
        base = repo_root
    elif path.is_relative_to(scratch):
        base = temp
    else:
        raise ValueError(f"--input-file must be inside {repo_root} or {scratch}.")
    if path.is_relative_to(handoff_root):
        raise ValueError("--input-file cannot read the handoff directory.")
    draft = _validate_rel_inside_root(base, path.relative_to(base), boundary_label="draft")
    if not draft.is_file() or draft.stat().st_nlink > 1:
        raise ValueError("--input-file requires a regular file without links.")
    return draft.read_bytes().decode("utf-8-sig")


def _read_payload(args: argparse.Namespace, repo_root: Path | None, handoff_root: Path) -> str | None:
    if not args.write_stdin and args.input_file is None:
        return None
    option = "--write-stdin" if args.write_stdin else "--input-file"
    try:
        if args.write_stdin:
            if hasattr(sys.stdin, "reconfigure"):
                sys.stdin.reconfigure(encoding="utf-8", errors="strict")
            text = sys.stdin.read()
        else:
            text = _read_draft(Path(args.input_file), repo_root, handoff_root)
    except UnicodeDecodeError as exc:
        raise ValueError(f"{option} requires valid UTF-8.") from exc
    if not text.replace("\ufeff", "").strip():
        raise ValueError(f"{option} requires non-empty text.")
    return text


def cmd_next(args: argparse.Namespace, tool_repo_root: Path) -> int:
    home_dir = Path(args.home) if args.home else Path.home()
    repo_root = resolve_repo_root(args.repo)
    res = resolve_handoff_root(
        cli_dir=args.dir,
        home_dir=home_dir,
        tool_repo_root=tool_repo_root,
        target_repo_root=repo_root,
    )

    stage = _normalize_stage(args.stage)
    model = _normalize_model(args.model)
    if stage == "third":
        if not args.target:
            raise ValueError("--stage third requires --target <main draft filename>.")
        if args.new_task or not DATED_TASK_RE.fullmatch(args.task or ""):
            raise ValueError("--stage third requires an existing exact --task YYYY-MM-DD-slug.")
        _validate_single_segment(args.target, "--target")
    elif args.target is not None:
        raise ValueError("--target is only valid with --stage third.")
    date_str = args.stamp or date.today().isoformat()
    if not DATE_RE.match(date_str):
        raise ValueError(f"Invalid --date '{date_str}': expected YYYY-MM-DD.")

    task_name: str
    reused_existing = False
    if args.task:
        clean_task = _validate_single_segment(args.task, "--task")
        if DATED_TASK_RE.match(clean_task.lower()):
            task_name = clean_task.lower()
        else:
            slug = _normalize_slug(clean_task)
            task_name = f"{date_str}-{slug}"
            if not args.new_task:
                suffix = f"-{slug}"
                candidates = _discover_tasks(res.path, lambda name: name.lower().endswith(suffix))
                scoped = _repo_candidates(candidates, repo_root)
                if scoped:
                    task_name = scoped[0].name

        # A generated date + slug may itself collide with another repository's task.
        existing = _locate_task_exact(res.path, task_name)
        if existing is not None:
            _require_task_repo(existing.repo, repo_root)
            if args.new_task:
                raise ValueError(f"Task directory already exists under --new-task: {existing.name}")
            reused_existing = True
        if stage == "third":
            if existing is None:
                raise ValueError("--stage third requires an existing task.")
            _review_target(args.target, existing.files)
    else:
        if args.new_task:
            raise ValueError("--new-task requires --task <slug>.")
        if repo_root is None:
            raise ValueError("Provide --task <slug-or-folder> (or --repo <dir> with an existing active task).")
        matched = [t for t in _discover_tasks(res.path) if _repo_matches(t.repo, repo_root)]
        if matched:
            task_name = matched[0].name
            reused_existing = True
        else:
            raise ValueError(
                f"No existing handoff task matches repo {repo_root.as_posix()}; pass --task <slug> to create one."
            )

    # Never hold the task lock while waiting for stdin. Invalid drafts consume no number.
    text = _read_payload(args, repo_root, res.path)
    payload = text.encode("utf-8") if text is not None else None
    created_root = not res.path.exists()
    if not args.dry_run:
        res.path.mkdir(parents=True, exist_ok=True)
    task_dir = _validate_rel_inside_root(
        res.path, Path(task_name), boundary_label="handoff root", expect_file=False
    )
    created_task = not task_dir.exists()
    if not args.dry_run:
        task_dir.mkdir(exist_ok=not args.new_task)
        task_dir = _validate_rel_inside_root(
            res.path, Path(task_name), boundary_label="handoff root", expect_file=False
        )

    written_status = "DRY-RUN" if args.dry_run else "NO"
    reviewed = None
    later_main = ()
    with contextlib.nullcontext() if args.dry_run else _task_write_lock(task_dir):
        # Another writer may have taken ownership while we waited for stdin or the lock.
        if repo_root is not None:
            _, recorded_repo, _ = _read_task_meta(task_dir)
            _require_task_repo(recorded_repo, repo_root)
        # The filename includes the model, so O_EXCL alone cannot protect the numeric prefix.
        existing_files = _list_numbered_files(task_dir, strict=True) if task_dir.is_dir() else []
        if stage == "third":
            reviewed = _review_target(args.target, existing_files)
            later_main = tuple(
                f.name for f in existing_files if f.seq > reviewed.seq and not SIDE_DRAFT_RE.match(f.name)
            )
        next_seq = existing_files[-1].seq + 1 if existing_files else 1
        target_file = _validate_rel_inside_root(
            task_dir, Path(f"{next_seq:02d}-{stage}-{model}.md"), boundary_label="handoff task"
        )
        if target_file.exists():
            raise ValueError(f"Refusing to overwrite existing handoff file: {target_file}")

        if not args.dry_run:
            meta_path = _validate_rel_inside_root(
                task_dir, Path(TASK_META_FILENAME), boundary_label="handoff task"
            )
            if not meta_path.is_file():
                meta_payload = {
                    "version": 1,
                    "task": task_name,
                    "repo": repo_root.as_posix() if repo_root is not None else None,
                    "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                _atomic_write_bytes(
                    meta_path, (json.dumps(meta_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                )
            if payload is not None:
                if reviewed is not None:
                    # Persist the validated target in the same exclusive write, even if the relay card is lost.
                    payload = f"受审主稿：{reviewed.name}\n\n".encode("utf-8") + payload
                _create_file_exclusive(target_file, payload)
                written_status = "YES"

    relay_cmd = _build_relay_cmd(
        tool_repo_root,
        res.path,
        target_file,
        stage,
        next_seq + 1,
        repo_root=repo_root,
        reviewed=reviewed,
        later_main=later_main,
    )
    lines = [
        f"[HANDOFF-ROOT] {res.path.as_posix()}",
        f"[SOURCE={res.source.upper()}]",
        f"[TASK] {task_name} ({'reused' if reused_existing else 'new'})",
        f"[TASK-DIR] {task_dir.as_posix()}",
        f"[NEXT-SEQ] {next_seq:02d}",
        f"[NEXT-FILE] {target_file.as_posix()}",
        f"[CREATED-ROOT={'YES' if created_root else 'NO'}] [CREATED-TASK={'YES' if created_task else 'NO'}] [WRITTEN={written_status}]",
    ]
    if reviewed is not None:
        lines.append(f"[REVIEW-TARGET] {reviewed.name}")
    if stage in ("impl", "fix"):
        lines.append("[给出稿方] 任务含提交时在稿中写明任务起点提交号，用它替换卡中 TASK_START_SHA，勿用当前 HEAD 代替。仅未提交或无 Git 则删掉 --base TASK_START_SHA。")
    if written_status == "YES" and text is not None:
        # Keep long lines from pushing the relay card past the output limit.
        body = text.replace("\ufeff", "").strip().splitlines()
        for tag, line in (("FIRST-LINE", body[0]), ("LAST-LINE", body[-1])):
            preview = line[:120] + ("…" if len(line) > 120 else "")
            lines.append(f"[{tag}] {preview}")
    if stage in ("discuss", "review", "codereview", "third"):
        lines.append("[给出稿方] 先在聊天用 3～5 条白话讲核心观点、分歧和影响，再给当前要转的一张卡。")
    if stage == "third":
        lines.append("[给出稿方] 标明汇总人，补齐邀请中的焦点、授权、豁免和第三方状态，不代拟交办。")
    if stage in ("review", "codereview"):
        lines.append("[给出稿方] 只在卡内代拟非门禁交办，不代拟 Git 授权。做法存疑不代拟相关续修，可交接取证。没交办保留“无”，在聊天里说明转发的含义。")
    lines.extend(["[RELAY-CMD]", relay_cmd])
    if payload is not None and len(payload) > SIZE_WARN_BYTES:
        print(
            f"[SIZE-WARN] Handoff payload is {len(payload)} bytes "
            f"(>{SIZE_WARN_BYTES} B; default read budget is {DEFAULT_MAX_OUTPUT_BYTES} B). "
            "Consider trimming to concise current conclusion + delta.",
            file=sys.stderr,
        )
    _emit_capped("\n".join(lines) + "\n", args.max_bytes)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Boundary-locked out-of-repo handoff helper for fl-ai-universal (never reads above <handoff-dir>)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--dir", default=None, help="Explicit handoff root directory (or 'default' for ~/.fl-ai-handoff)")
        p.add_argument("--home", default=None, help="Override home directory (primarily for testing)")
        p.add_argument("--repo", default=None, help="Target repository directory (for repo matching and out-of-repo validation)")
        p.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_OUTPUT_BYTES, help="UTF-8 output cap in bytes (default: 12288)")

    p_status = sub.add_parser("status", help="Read-only: show resolved handoff root and recent task folders")
    add_common(p_status)
    p_status.add_argument("--limit", type=int, default=10, help="Max tasks to display (default: 10)")

    p_latest = sub.add_parser("latest", help="Read-only: locate latest handoff task/file (matches --repo when provided)")
    add_common(p_latest)
    p_latest.add_argument("--task", default=None, help="Task folder name or slug suffix")
    read = p_latest.add_mutually_exclusive_group()
    read.add_argument("--read", action="store_true", help="Include latest file content (capped at --max-bytes)")
    read.add_argument("--read-main", action="store_true", help="Include latest main draft, skipping ideas and third")

    p_read = sub.add_parser("read", help="Read-only: read a specific file inside a handoff task directory")
    add_common(p_read)
    p_read.add_argument("--task", required=True, help="Task folder name or slug suffix")
    p_read.add_argument("--file", required=True, help="Exact filename inside the task directory")

    p_next = sub.add_parser("next", help="Allocate next sequential append-only handoff filename (auto-creates root/task dir unless --dry-run)")
    add_common(p_next)
    p_next.add_argument("--stage", required=True, help="Stage: impl, codereview, fix, gate, discuss, plan, review, ideas, third (requires --target), etc.")
    p_next.add_argument("--target", help="Only for third: exact main draft filename in the specified dated --task")
    p_next.add_argument("--model", required=True, help="Model slug: gemini, claude, gpt, codex, deepseek, etc.")
    p_next.add_argument("--task", default=None, help="Task slug or existing YYYY-MM-DD-<slug> folder name")
    p_next.add_argument("--new-task", action="store_true", help="Force creating a brand-new task folder")
    p_next.add_argument("--date", dest="stamp", default=None, help="Override YYYY-MM-DD date prefix (for testing)")
    p_next.add_argument("--dry-run", action="store_true", help="Preview path allocation without creating dirs or files")
    source = p_next.add_mutually_exclusive_group()
    source.add_argument("--write-stdin", action="store_true", help="Write non-empty UTF-8 stdin (never overwrites)")
    source.add_argument("--input-file", help="Write a UTF-8 draft from --repo or its temporary ai-scratch directory")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_bytes < 512:
        print("[ERROR] --max-bytes must be >= 512.", file=sys.stderr)
        return 2
    tool_repo_root = Path(__file__).resolve().parent.parent
    try:
        if args.command == "status":
            return cmd_status(args, tool_repo_root)
        if args.command == "latest":
            return cmd_latest(args, tool_repo_root)
        if args.command == "read":
            return cmd_read(args, tool_repo_root)
        if args.command == "next":
            return cmd_next(args, tool_repo_root)
        print(f"[ERROR] Unknown command: {args.command}", file=sys.stderr)
        return 2
    except (ValueError, FileNotFoundError, FileExistsError, OSError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
