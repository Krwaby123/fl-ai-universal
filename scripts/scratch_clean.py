#!/usr/bin/env python3
"""Zero-dependency AI scratch hygiene helper for fl-ai-universal.

Mechanically enforces:
  1. Only the `<temp_root>/ai-scratch` subtree is ever enumerated; the Temp root,
     its ancestors and any tool dirs are never listed (root validation only
     queries their metadata). The optional `~/.config/fl-ai-universal/
     scratch_clean.json` is the only other file read; entry contents never are.
  2. Default strictly read-only report (never creates ai-scratch, lock files or
     config dirs), hard-capped at a 12 KB UTF-8 output budget. When --temp-root
     is omitted, Python's first tempfile.gettempdir() lookup may probe-write.
  3. `--apply` deletes ONLY expired top-level entries directly inside the
     strictly validated `<temp_root>/ai-scratch`.
  4. Effective age = max(mtime, birthtime, ctime) over every descendant (never
     atime); any scan cap hit or unreadable descendant is fail-safe ACTIVE.
  5. Symlinks / junctions / reparse points are never followed; offline cloud
     placeholders are never hydrated or deleted.
  6. Path placeholderization (`<TEMP>`, `~`) and basename-only sensitive-name
     redaction.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

sys.dont_write_bytecode = True

if sys.platform.startswith("win"):
    for _stream_name in ("stdout", "stderr"):
        _stream = getattr(sys, _stream_name, None)
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

REPO_NAME = "fl-ai-universal"
SCRATCH_DIR_NAME = "ai-scratch"
LOCK_FILENAME = ".scratch_clean.lock"
CONFIG_REL_PATH = Path(".config") / REPO_NAME / "scratch_clean.json"
CONFIG_DISPLAY = "~/.config/fl-ai-universal/scratch_clean.json"
MAX_CONFIG_BYTES = 65536

DEFAULT_TTL_DAYS = 3
DEFAULT_MAX_OUTPUT_BYTES = 12288
MIN_MAX_OUTPUT_BYTES = 512
EXIT_OK = 0
EXIT_LOCKED = 1
EXIT_USAGE = 2

SCRATCH_CHILD_MAX_ENTRIES = 200_000
SCRATCH_CHILD_MAX_DEPTH = 32
SCRATCH_CHILD_MAX_SECONDS = 15.0
SECTION1_MAX_ROWS = 100
WIN_LONG_PATH_THRESHOLD = 240

FILE_ATTRIBUTE_READONLY = 0x1
FILE_ATTRIBUTE_DIRECTORY = 0x10
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_SYMLINK = 0xA000000C

SENSITIVE_SUBSTRINGS = ("token", "secret", "credential", "cookie", "password", "auth")
SENSITIVE_SUFFIXES = (".pem", ".pfx", ".p12", ".key")
SENSITIVE_PREFIXES = ("id_rsa", "id_ed25519")
ALLOWED_CONFIG_KEYS = ("default_ttl_days",)

STATUS_EXPIRED = "EXPIRED"
STATUS_ACTIVE = "ACTIVE"
STATUS_SKIP_REPARSE = "SKIP-REPARSE"
STATUS_SKIP_OFFLINE = "SKIP-OFFLINE"
STATUS_SKIP_SCAN_CAP = "SKIP-SCAN-CAP"
STATUS_SKIP_UNREADABLE = "SKIP-UNREADABLE"

KIND_LINK = "LINK"
KIND_OFFLINE = "OFFLINE"
KIND_OTHER_REPARSE = "OTHER-REPARSE"


class ConfigError(ValueError):
    """Raised for malformed or invalid scratch_clean.json (always fatal)."""


@dataclass(frozen=True)
class ScanCaps:
    max_entries: int = SCRATCH_CHILD_MAX_ENTRIES
    max_depth: int = SCRATCH_CHILD_MAX_DEPTH
    max_seconds: float = SCRATCH_CHILD_MAX_SECONDS


@dataclass
class ScratchConfig:
    ttl_days: int | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ScratchRoot:
    temp_raw: Path
    resolved_temp: Path
    home_resolved: Path
    scratch: Path


@dataclass
class EntryScan:
    status: str
    kind: str
    size: int = 0
    file_count: int = 0
    effective_ts: float = 0.0
    has_offline: bool = False


@dataclass
class EntryReport:
    name: str
    display_name: str
    scan: EntryScan
    age_days: float


@dataclass
class ApplyStats:
    deleted_items: int = 0
    freed_bytes: int = 0
    recheck_skipped: int = 0
    locked_skipped: int = 0
    offline_skipped: int = 0
    error_skipped: int = 0


# ---------------------------------------------------------------------------
# Low-level path / stat helpers
# ---------------------------------------------------------------------------


def _norm_lexical(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _is_within_lexical(base: Path, candidate: Path) -> bool:
    base_norm = _norm_lexical(base)
    cand_norm = _norm_lexical(candidate)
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


def _classify_unsafe_stat(st: os.stat_result) -> str | None:
    """Return OFFLINE / LINK / OTHER-REPARSE for entries that must never be followed."""
    attrs = getattr(st, "st_file_attributes", 0) or 0
    reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
    # Offline/cloud placeholders first: they may also carry a reparse tag, and must
    # never be unlinked as if they were plain links (that would delete cloud data).
    if attrs & (FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS):
        return KIND_OFFLINE
    if stat.S_ISLNK(st.st_mode) or reparse_tag in (IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK):
        return KIND_LINK
    if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
        return KIND_OTHER_REPARSE
    return None


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        st = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return _classify_unsafe_stat(st) is not None


def _entry_ts(st: os.stat_result) -> float:
    """Effective timestamp: max(mtime, birthtime, ctime); atime is never used."""
    candidates = (st.st_mtime, getattr(st, "st_birthtime", None), st.st_ctime)
    return max(float(t) for t in candidates if t is not None)


def _expand_tilde(raw: str, home_resolved: Path) -> Path:
    """Expand a leading ~ against the (possibly overridden) home, never the real OS home."""
    if raw == "~":
        return home_resolved
    if raw.startswith(("~/", "~\\")):
        return home_resolved / raw[2:]
    return Path(raw)


def _win_long_path(path: Path | str, platform: str | None = None) -> str:
    platform = sys.platform if platform is None else platform
    raw = str(path)
    if platform != "win32":
        return raw
    normalized = os.path.normpath(raw) if raw.startswith("\\\\?\\") else os.path.abspath(raw)
    if normalized.startswith("\\\\?\\") or len(normalized) <= WIN_LONG_PATH_THRESHOLD:
        return normalized
    if normalized.startswith("\\\\"):
        return "\\\\?\\UNC\\" + normalized[2:]
    return "\\\\?\\" + normalized


def _unlink(path: str) -> None:
    os.unlink(path)


def _rmdir(path: str) -> None:
    os.rmdir(path)


def is_sensitive_name(name: str) -> bool:
    """Basename-only, case-insensitive credential-like name matcher (never reads contents)."""
    lowered = name.lower()
    if lowered == ".env" or lowered.startswith(".env."):
        return True
    if lowered.endswith(SENSITIVE_SUFFIXES):
        return True
    if lowered.startswith(SENSITIVE_PREFIXES):
        return True
    return any(token in lowered for token in SENSITIVE_SUBSTRINGS)


def _fmt_size(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{num} B"


def _fmt_age(age_days: float) -> str:
    return f"{age_days:.1f}d"


def _display_safe_name(name: str, limit: int = 60) -> str:
    cleaned = "".join(ch if ch.isprintable() else "?" for ch in name)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 3] + "..."


def _mask_path(path: Path, root: ScratchRoot) -> str:
    """Placeholderize any path: <TEMP>/..., ~/..., else <PATH> (never raw)."""
    for base, label in (
        (root.resolved_temp, "<TEMP>"),
        (root.temp_raw, "<TEMP>"),
        (root.home_resolved, "~"),
    ):
        if _is_within_lexical(base, path):
            rel = os.path.relpath(_norm_lexical(path), _norm_lexical(base))
            if rel in (".", ""):
                return label
            return f"{label}/{Path(rel).as_posix()}"
    return "<PATH>"


def cap_utf8_output(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    marker = f"\n... [OUTPUT CAPPED AT {max_bytes} BYTES]\n"
    keep = max(0, max_bytes - len(marker.encode("utf-8")))
    trimmed = raw[:keep].decode("utf-8", errors="ignore")
    if "\n" in trimmed:
        trimmed = trimmed.rsplit("\n", 1)[0]
    result = trimmed + marker
    if len(result.encode("utf-8")) > max_bytes:
        return raw[:max_bytes].decode("utf-8", errors="ignore")
    return result


# ---------------------------------------------------------------------------
# Config (read-only)
# ---------------------------------------------------------------------------


def load_config(home_dir: Path) -> ScratchConfig:
    cfg_path = home_dir / CONFIG_REL_PATH
    try:
        st = os.stat(cfg_path, follow_symlinks=False)
    except FileNotFoundError:
        return ScratchConfig()
    except OSError as exc:
        raise ConfigError(f"Cannot stat {CONFIG_DISPLAY} ({type(exc).__name__}).") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"{CONFIG_DISPLAY} is not a regular file.")
    if st.st_size > MAX_CONFIG_BYTES:
        raise ConfigError(f"{CONFIG_DISPLAY} exceeds {MAX_CONFIG_BYTES} bytes.")
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Malformed {CONFIG_DISPLAY} ({type(exc).__name__}).") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{CONFIG_DISPLAY} must contain a JSON object.")

    cfg = ScratchConfig()
    if "default_ttl_days" in data:
        ttl = data["default_ttl_days"]
        if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl < 1:
            raise ConfigError("default_ttl_days must be an integer >= 1.")
        cfg.ttl_days = ttl
    unknown = sorted(str(key) for key in data if key not in ALLOWED_CONFIG_KEYS)
    if unknown:
        shown = ", ".join(_display_safe_name(key, 40) for key in unknown[:10])
        more = f" (+{len(unknown) - 10} more)" if len(unknown) > 10 else ""
        cfg.warnings.append(
            f"[CONFIG-WARN] Ignoring unsupported key(s): {shown}{more} (never grants deletion rights)."
        )
    return cfg


# ---------------------------------------------------------------------------
# Root validation
# ---------------------------------------------------------------------------


def check_resolved_scratch(
    resolved_temp: Path,
    resolved_scratch: Path,
    home_resolved: Path,
    tool_repo_root: Path,
) -> None:
    """Pure lexical guard rails for the resolved ai-scratch directory (raises ValueError)."""
    if _is_fs_or_unc_root(resolved_temp) or _is_fs_or_unc_root(resolved_scratch):
        raise ValueError("Refusing filesystem/drive/UNC root as temp root or ai-scratch.")
    scratch_norm = _norm_lexical(resolved_scratch)
    if scratch_norm == _norm_lexical(home_resolved) or _norm_lexical(resolved_temp) == _norm_lexical(home_resolved):
        raise ValueError("Refusing home directory itself as temp root or ai-scratch.")
    if scratch_norm == _norm_lexical(resolved_temp):
        raise ValueError("Refusing ai-scratch that equals the temp root itself.")
    if len(resolved_scratch.parts) < 3:
        raise ValueError("Refusing ai-scratch less than two levels below the filesystem root.")
    if resolved_scratch.name.lower() != SCRATCH_DIR_NAME:
        raise ValueError(f"Refusing scratch directory whose final segment is not '{SCRATCH_DIR_NAME}'.")
    if _is_within_lexical(tool_repo_root, resolved_scratch) or _is_within_lexical(resolved_scratch, tool_repo_root):
        raise ValueError(f"Refusing ai-scratch overlapping the {REPO_NAME} tool repo.")


def validate_scratch_root(
    temp_root: str | Path,
    home_dir: str | Path,
    tool_repo_root: Path,
    *,
    platform: str | None = None,
) -> ScratchRoot:
    """Validate <temp_root>/ai-scratch strictly while tolerating OS-level symlink ancestors on POSIX."""
    platform = sys.platform if platform is None else platform
    home_resolved = Path(os.path.expanduser(str(home_dir))).resolve(strict=False)
    temp_raw = Path(os.path.abspath(_expand_tilde(str(temp_root), home_resolved)))
    placeholder_root = ScratchRoot(temp_raw, temp_raw, home_resolved, temp_raw / SCRATCH_DIR_NAME)

    # Lexical root check before any filesystem probe.
    if _is_fs_or_unc_root(temp_raw):
        raise ValueError("Refusing filesystem/drive/UNC root as temp root.")

    if platform == "win32":
        if _is_reparse_or_symlink(temp_raw):
            raise ValueError("Refusing symlink/junction/reparse point as temp root.")
    else:
        # POSIX: OS-level symlink ancestors (macOS /tmp, /var) are fine; a symlink
        # living inside $HOME is not.
        probe = temp_raw
        while _is_within_lexical(home_resolved, probe) and _norm_lexical(probe) != _norm_lexical(home_resolved):
            if _is_reparse_or_symlink(probe):
                raise ValueError(
                    f"Refusing temp root via symlink inside home ({_mask_path(probe, placeholder_root)})."
                )
            if probe.parent == probe:
                break
            probe = probe.parent

    resolved_temp = temp_raw.resolve(strict=False)
    if _is_fs_or_unc_root(resolved_temp):
        raise ValueError("Refusing filesystem/drive/UNC root as temp root.")
    ai_scratch = resolved_temp / SCRATCH_DIR_NAME
    if _is_reparse_or_symlink(temp_raw / SCRATCH_DIR_NAME) or _is_reparse_or_symlink(ai_scratch):
        raise ValueError("Refusing symlink/junction/reparse point as <TEMP>/ai-scratch.")
    resolved_scratch = ai_scratch.resolve(strict=False)
    check_resolved_scratch(resolved_temp, resolved_scratch, home_resolved, tool_repo_root)

    try:
        between = resolved_scratch.relative_to(resolved_temp).parts[:-1]
    except ValueError as exc:
        raise ValueError("Refusing ai-scratch that resolves outside the temp root.") from exc
    probe = resolved_temp
    for part in between:
        probe = probe / part
        if _is_reparse_or_symlink(probe):
            raise ValueError("Refusing ai-scratch below a symlink/junction component.")

    return ScratchRoot(temp_raw, resolved_temp, home_resolved, resolved_scratch)


# ---------------------------------------------------------------------------
# Section 1 scanning
# ---------------------------------------------------------------------------


def scan_entry(path: Path, caps: ScanCaps | None = None) -> EntryScan:
    """Scan one top-level ai-scratch entry without following links or hydrating placeholders."""
    caps = caps or ScanCaps()
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return EntryScan(status=STATUS_SKIP_UNREADABLE, kind="?")
    unsafe = _classify_unsafe_stat(st)
    if unsafe == KIND_OFFLINE:
        return EntryScan(status=STATUS_SKIP_OFFLINE, kind="FILE", effective_ts=_entry_ts(st))
    if unsafe is not None:
        return EntryScan(status=STATUS_SKIP_REPARSE, kind="LINK", effective_ts=_entry_ts(st))
    if not stat.S_ISDIR(st.st_mode):
        return EntryScan(
            status=STATUS_ACTIVE, kind="FILE", size=int(st.st_size), file_count=1, effective_ts=_entry_ts(st)
        )

    result = EntryScan(status=STATUS_ACTIVE, kind="DIR", effective_ts=_entry_ts(st))
    started = time.monotonic()
    seen = 0
    stack: list[tuple[Path, int]] = [(path, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            with os.scandir(_win_long_path(current)) as it:
                children = list(it)
        except OSError:
            result.status = STATUS_SKIP_UNREADABLE
            return result
        for child in children:
            seen += 1
            if seen > caps.max_entries or (time.monotonic() - started) > caps.max_seconds:
                result.status = STATUS_SKIP_SCAN_CAP
                return result
            try:
                cst = child.stat(follow_symlinks=False)
            except OSError:
                result.status = STATUS_SKIP_UNREADABLE
                return result
            result.effective_ts = max(result.effective_ts, _entry_ts(cst))
            child_unsafe = _classify_unsafe_stat(cst)
            if child_unsafe == KIND_OFFLINE:
                result.has_offline = True
                continue
            if child_unsafe is not None:
                continue
            if stat.S_ISDIR(cst.st_mode):
                if depth + 1 > caps.max_depth:
                    result.status = STATUS_SKIP_SCAN_CAP
                    return result
                stack.append((current / child.name, depth + 1))
            else:
                result.size += int(cst.st_size)
                result.file_count += 1
    return result


def _classify_age(scan: EntryScan, now: float, ttl_days: int) -> float:
    age_days = max(0.0, (now - scan.effective_ts) / 86400.0)
    if scan.status == STATUS_ACTIVE and age_days >= ttl_days:
        scan.status = STATUS_EXPIRED
    return age_days


def scan_scratch(scratch: Path, now: float, ttl_days: int, caps: ScanCaps | None = None) -> list[EntryReport]:
    reports: list[EntryReport] = []
    with os.scandir(_win_long_path(scratch)) as it:
        names = sorted(entry.name for entry in it if entry.name != LOCK_FILENAME)
    sensitive_index = 0
    for name in names:
        scan = scan_entry(scratch / name, caps)
        age_days = _classify_age(scan, now, ttl_days)
        if is_sensitive_name(name):
            sensitive_index += 1
            display = f"<sensitive-name #{sensitive_index}>"
        else:
            display = _display_safe_name(name)
        reports.append(EntryReport(name=name, display_name=display, scan=scan, age_days=age_days))
    reports.sort(key=lambda r: (r.scan.status != STATUS_EXPIRED, -r.scan.size, r.display_name))
    return reports


# ---------------------------------------------------------------------------
# --apply deletion engine
# ---------------------------------------------------------------------------


def _readonly_bit_set(st: os.stat_result) -> bool:
    attrs = getattr(st, "st_file_attributes", 0) or 0
    return bool(attrs & FILE_ATTRIBUTE_READONLY) or not (st.st_mode & stat.S_IWRITE)


def _remove_with_readonly_retry(
    path: Path, st: os.stat_result, remover: Callable[[str], None], stats: ApplyStats
) -> bool:
    target = _win_long_path(path)
    try:
        remover(target)
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        if not _readonly_bit_set(st):
            stats.locked_skipped += 1
            return False
        try:
            os.chmod(target, st.st_mode | stat.S_IWRITE)
        except OSError:
            stats.locked_skipped += 1
            return False
        try:
            remover(target)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            try:
                os.chmod(target, stat.S_IMODE(st.st_mode))
            except OSError:
                pass
            stats.locked_skipped += 1
            return False
    except OSError:
        stats.error_skipped += 1
        return False


def _remove_file(path: Path, st: os.stat_result, stats: ApplyStats) -> bool:
    if _remove_with_readonly_retry(path, st, _unlink, stats):
        stats.freed_bytes += int(st.st_size)
        return True
    return False


def _remove_link(path: Path, st: os.stat_result, stats: ApplyStats, platform: str | None = None) -> bool:
    """Remove the link itself only; never descend into or touch its target."""
    platform = sys.platform if platform is None else platform
    target = _win_long_path(path, platform)
    attrs = getattr(st, "st_file_attributes", 0) or 0
    try:
        if platform == "win32" and (attrs & FILE_ATTRIBUTE_DIRECTORY):
            _rmdir(target)
        else:
            _unlink(target)
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        stats.locked_skipped += 1
        return False
    except OSError:
        stats.error_skipped += 1
        return False


def _delete_dir(path: Path, stats: ApplyStats, depth: int = 0) -> bool:
    if depth > SCRATCH_CHILD_MAX_DEPTH:
        stats.error_skipped += 1
        return False
    try:
        with os.scandir(_win_long_path(path)) as it:
            names = [entry.name for entry in it]
    except OSError:
        stats.error_skipped += 1
        return False
    complete = True
    for name in names:
        child = path / name
        try:
            cst = os.stat(_win_long_path(child), follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError:
            stats.error_skipped += 1
            complete = False
            continue
        kind = _classify_unsafe_stat(cst)
        if kind == KIND_OFFLINE or kind == KIND_OTHER_REPARSE:
            stats.offline_skipped += 1
            complete = False
        elif kind == KIND_LINK:
            complete = _remove_link(child, cst, stats) and complete
        elif stat.S_ISDIR(cst.st_mode):
            complete = _delete_dir(child, stats, depth + 1) and complete
        else:
            complete = _remove_file(child, cst, stats) and complete
    if not complete:
        return False
    try:
        dst = os.stat(_win_long_path(path), follow_symlinks=False)
    except FileNotFoundError:
        return True
    except OSError:
        stats.error_skipped += 1
        return False
    return _remove_with_readonly_retry(path, dst, _rmdir, stats)


def _delete_candidate(
    root: ScratchRoot,
    report: EntryReport,
    now: float,
    ttl_days: int,
    caps: ScanCaps | None,
    stats: ApplyStats,
) -> None:
    path = root.scratch / report.name
    if report.name == LOCK_FILENAME or _norm_lexical(path) == _norm_lexical(root.scratch):
        return
    # TOCTOU re-verification right before deletion.
    try:
        top_st = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError:
        stats.recheck_skipped += 1
        return
    if _classify_unsafe_stat(top_st) is not None:
        stats.recheck_skipped += 1
        return
    rescan = scan_entry(path, caps)
    _classify_age(rescan, now, ttl_days)
    if rescan.status != STATUS_EXPIRED:
        stats.recheck_skipped += 1
        return
    if stat.S_ISDIR(top_st.st_mode):
        if _delete_dir(path, stats):
            stats.deleted_items += 1
    elif _remove_file(path, top_st, stats):
        stats.deleted_items += 1


def _acquire_lock(lock_path: Path, now: float) -> bool:
    try:
        fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return False
    try:
        created = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        os.write(fd, f"pid={os.getpid()}\ncreated_utc={created}\n".encode("utf-8"))
    finally:
        os.close(fd)
    return True


def _lock_age_text(lock_path: Path, now: float) -> str:
    try:
        st = os.stat(lock_path, follow_symlinks=False)
    except OSError:
        return "unknown"
    minutes = max(0.0, (now - st.st_mtime) / 60.0)
    return f"{minutes:.0f}m" if minutes < 120 else f"{minutes / 60.0:.1f}h"


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _header(mode: str, scratch_present: bool, partial: bool, ttl_days: int | str, max_bytes: int) -> str:
    return (
        f"[scratch_clean] Mode={mode} Scratch={'PRESENT' if scratch_present else 'ABSENT'} "
        f"Scan={'PARTIAL' if partial else 'COMPLETE'} TTL={ttl_days}d Budget={max_bytes}"
    )


def _section1_lines(reports: list[EntryReport]) -> list[str]:
    lines = ["== Section 1: Owned <TEMP>/ai-scratch (only EXPIRED top-level entries are deletable by --apply) =="]
    if not reports:
        lines.append("<TEMP>/ai-scratch is empty (0 B reclaimable).")
        return lines
    lines.append(f"  {'STATUS':<16} {'TYPE':<5} {'SIZE':>10} {'FILES':>7} {'AGE':>8}  NAME")
    for rep in reports[:SECTION1_MAX_ROWS]:
        scan = rep.scan
        lines.append(
            f"  {scan.status:<16} {scan.kind:<5} {_fmt_size(scan.size):>10} {scan.file_count:>7} "
            f"{_fmt_age(rep.age_days):>8}  {rep.display_name}"
        )
    if len(reports) > SECTION1_MAX_ROWS:
        lines.append(f"  ... {len(reports) - SECTION1_MAX_ROWS} more item(s) not listed")
    expired = [r for r in reports if r.scan.status == STATUS_EXPIRED]
    reclaim = sum(r.scan.size for r in expired)
    total = sum(r.scan.size for r in reports)
    lines.append(
        f"Reclaimable (EXPIRED): {_fmt_size(reclaim)} in {len(expired)} item(s); "
        f"total {len(reports)} item(s), {_fmt_size(total)}."
    )
    capped = sum(1 for r in reports if r.scan.status == STATUS_SKIP_SCAN_CAP)
    if capped:
        lines.append(
            f"Note: {capped} item(s) hit scan cap and were skipped for safety; inspect or remove manually if unwanted."
        )
    offline = sum(1 for r in reports if r.scan.has_offline)
    if offline:
        lines.append(f"Note: {offline} item(s) contain offline/cloud placeholders; they are never hydrated or deleted.")
    return lines


def run_clean(
    *,
    temp_root: str | Path,
    home_dir: str | Path,
    tool_repo_root: Path | None = None,
    apply: bool = False,
    older_than_days: int | None = None,
    max_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    now: float | None = None,
    caps: ScanCaps | None = None,
    platform: str | None = None,
    pre_delete_hook: Callable[[Path], None] | None = None,
) -> tuple[int, str]:
    """Build the (capped) report and optionally apply deletion; returns (exit_code, text)."""
    now = time.time() if now is None else now
    tool_repo_root = tool_repo_root or Path(__file__).resolve().parent.parent
    mode = "APPLY" if apply else "DRY-RUN"

    def finish(code: int, lines: list[str]) -> tuple[int, str]:
        return code, cap_utf8_output("\n".join(lines) + "\n", max_bytes)

    home_path = Path(os.path.expanduser(str(home_dir)))
    try:
        cfg = load_config(home_path)
    except ConfigError as exc:
        return finish(EXIT_USAGE, [_header(mode, False, False, "?", max_bytes), f"[CONFIG-ERROR] {exc}", "Nothing was deleted."])
    ttl_days = older_than_days if older_than_days is not None else (cfg.ttl_days or DEFAULT_TTL_DAYS)
    if ttl_days < 1:
        return finish(EXIT_USAGE, [_header(mode, False, False, ttl_days, max_bytes), "[ERROR] TTL days must be >= 1."])

    try:
        root = validate_scratch_root(temp_root, home_path, tool_repo_root, platform=platform)
    except ValueError as exc:
        return finish(
            EXIT_USAGE,
            [_header(mode, False, False, ttl_days, max_bytes), f"[ROOT-REJECTED] {exc}", "Nothing was scanned or deleted."],
        )

    body: list[str] = list(cfg.warnings)
    exit_code = EXIT_OK
    scratch_present = False
    partial = False
    reports: list[EntryReport] = []
    scan_failed = False
    try:
        sst = os.stat(root.scratch, follow_symlinks=False)
    except FileNotFoundError:
        body.append("[AI-SCRATCH=ABSENT] <TEMP>/ai-scratch does not exist (0 B reclaimable).")
    except OSError:
        body.append("[AI-SCRATCH=UNREADABLE] <TEMP>/ai-scratch could not be inspected; nothing scanned or deleted.")
    else:
        if stat.S_ISDIR(sst.st_mode) and _classify_unsafe_stat(sst) is None:
            scratch_present = True
        else:
            body.append(
                "[AI-SCRATCH=NOT-A-DIR] <TEMP>/ai-scratch exists but is not a plain directory; "
                "nothing scanned or deleted. Inspect it manually."
            )

    if scratch_present:
        lock_path = root.scratch / LOCK_FILENAME
        if apply:
            if not _acquire_lock(lock_path, now):
                body.append(
                    f"[LOCK-BUSY] <TEMP>/ai-scratch/{LOCK_FILENAME} exists (age={_lock_age_text(lock_path, now)}); "
                    "another scratch_clean --apply may be running. Refusing to delete; remove the lock manually "
                    "only after confirming no other run is active."
                )
                return finish(EXIT_LOCKED, [_header(mode, True, False, ttl_days, max_bytes), *body])
            stats = ApplyStats()
            try:
                try:
                    reports = scan_scratch(root.scratch, now, ttl_days, caps)
                except OSError:
                    scan_failed = True
                    body.append("[AI-SCRATCH=UNREADABLE] <TEMP>/ai-scratch could not be listed; nothing deleted.")
                for rep in reports:
                    if rep.scan.status != STATUS_EXPIRED:
                        continue
                    if pre_delete_hook is not None:
                        pre_delete_hook(root.scratch / rep.name)
                    _delete_candidate(root, rep, now, ttl_days, caps, stats)
            finally:
                try:
                    lock_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if not scan_failed:
                body.extend(_section1_lines(reports))
            body.append(
                f"[APPLY-SUMMARY] deleted_items={stats.deleted_items} freed_bytes={stats.freed_bytes} "
                f"recheck_skipped={stats.recheck_skipped} locked_skipped={stats.locked_skipped} "
                f"offline_skipped={stats.offline_skipped} error_skipped={stats.error_skipped}"
            )
        else:
            if os.path.lexists(lock_path):
                body.append(f"[LOCK] <TEMP>/ai-scratch/{LOCK_FILENAME} present (age={_lock_age_text(lock_path, now)}).")
            try:
                reports = scan_scratch(root.scratch, now, ttl_days, caps)
            except OSError:
                scan_failed = True
                body.append("[AI-SCRATCH=UNREADABLE] <TEMP>/ai-scratch could not be listed.")
            if not scan_failed:
                body.extend(_section1_lines(reports))
            if any(r.scan.status == STATUS_EXPIRED for r in reports):
                body.append("Dry-run only: nothing deleted. --apply requires owner trigger or owner confirmation (Rule 4).")
        partial = partial or any(r.scan.status == STATUS_SKIP_SCAN_CAP for r in reports)

    return finish(exit_code, [_header(mode, scratch_present, partial, ttl_days, max_bytes), *body])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Read-only report of <temp_root>/ai-scratch only (default; ancestors and tool dirs are never "
            "listed; reads optional ~/.config/fl-ai-universal/scratch_clean.json). --apply deletes ONLY "
            "expired top-level entries inside <temp_root>/ai-scratch."
        )
    )
    parser.add_argument("--apply", action="store_true", help="Opt-in deletion of expired ai-scratch entries.")
    parser.add_argument("--older-than-days", type=int, default=None, help="TTL in days (default 3 or config).")
    parser.add_argument("--temp-root", default=None, help="Temp root override (default: system temp dir; resolving it may probe-write once).")
    parser.add_argument("--home", default=None, help="Home dir override (default: current user home).")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_OUTPUT_BYTES, help="Output byte budget.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.older_than_days is not None and args.older_than_days < 1:
        parser.error("--older-than-days must be >= 1")
    if args.max_bytes < MIN_MAX_OUTPUT_BYTES:
        parser.error(f"--max-bytes must be >= {MIN_MAX_OUTPUT_BYTES}")
    code, text = run_clean(
        temp_root=args.temp_root if args.temp_root else tempfile.gettempdir(),
        home_dir=args.home if args.home else Path.home(),
        apply=args.apply,
        older_than_days=args.older_than_days,
        max_bytes=args.max_bytes,
    )
    out = text.replace("\r\n", "\n").encode("utf-8")
    sys.stdout.flush()
    sys.stdout.buffer.write(out)
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
