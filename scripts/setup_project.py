#!/usr/bin/env python3
"""Zero-dependency project-local & optional user-global bootstrapper for fl-ai-universal.

Supports two explicit modes (never mixes them; default is project-local on demand):
  A. Project-local mode (--target <dir>, default; never touches global configs):
     1. AGENTS.md (default):
        - If missing: copies fl-ai-universal/AGENTS.md with local paths filled in.
        - If already exists: NEVER overwrites user content; appends a clearly
          delimited dated block (divider + date + repo name + start/end markers),
          preserving exact LF/CRLF bytes outside the managed block.
        - Legacy full AGENTS.md containing the old mandatory popup rule triggers
          [MIGRATE-NEEDED]; --migrate-legacy removes ONLY the exact legacy rule
          line while keeping every remaining byte (including mixed LF/CRLF) intact.
     2. human-sync-gate skill (strictly OPT-IN via --with-human-sync):
        - Default install does NOT install any skill.
        - Detects older official copies by LF-normalized SHA-256 and reports
          [PREVIOUS-FOUND] or [LEGACY-FOUND] on default runs. Upgrades under
          --with-human-sync or removes under --remove-human-sync, protecting
          user-modified skills unless --force.
     3. Shared Git repo probe (via safe_diff.probe_git_repo):
        - Correctly handles normal repos, linked worktrees (--git-path info/exclude),
          parent-repo subdirectories (never mutates parent info/exclude), broken
          .git markers / broken-repo subdirectories (UNREADABLE), and non-Git dirs
          with plain-language AI onboarding hints (never runs `git init` silently).
  B. Opt-in global mode (--global / --remove-global):
     - Auto-detects ONLY already-installed AI tool config directories under $HOME
       (Antigravity plugin ~/.gemini/config/plugins/fl-ai-universal, Codex
       ~/.codex/AGENTS.md, Claude Code ~/.claude/CLAUDE.md, Gemini CLI
       ~/.gemini/GEMINI.md) and never creates hidden directories for uninstalled tools.
     - Appends a delimited managed block (never overwrites user rules), optionally
       registers global human-sync-gate skill (--with-human-sync), and supports
       clean byte-preserving uninstall (--remove-global).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

# Never emit .pyc/__pycache__ side effects while importing the shared probe helper.
sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from handoff import (  # noqa: E402
    DEFAULT_HANDOFF_DIR_NAME,
    clear_handoff_config,
    get_handoff_config_path,
    load_handoff_config,
    save_handoff_config,
    validate_handoff_root,
)
from safe_diff import FILE_ATTRIBUTE_REPARSE_POINT, GitProbeResult, probe_git_repo  # noqa: E402

IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_SYMLINK = 0xA000000C

if sys.platform.startswith("win"):
    for _stream_name in ("stdin", "stdout", "stderr"):
        _stream = getattr(sys, _stream_name, None)
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

REPO_NAME = "fl-ai-universal"
FULL_MARKER_PREFIX = "<!-- fl-ai-universal:full"
FULL_MARKER_LINE_RE = re.compile(r"^<!--\s*fl-ai-universal:full\b[^\r\n]*-->[ \t]*$")
MANAGED_START_LINE_RE = re.compile(r"^<!--\s*fl-ai-universal:start\b[^\r\n]*-->[ \t]*$")
MANAGED_END_LINE_RE = re.compile(r"^<!--\s*fl-ai-universal:end\s*-->[ \t]*$")
GLOBAL_SCOPE_RE = re.compile(r"(?:^|[|\s])scope\s*:\s*global(?=$|[|\s]|-->)")
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
MANAGED_BLOCK_RE = re.compile(
    r"^<!--\s*fl-ai-universal:start\b[^\r\n]*-->[ \t]*\r?\n.*?^<!--\s*fl-ai-universal:end\s*-->[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
DATE_STRIP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")

# Exact legacy mandatory popup rule line from earlier fl-ai-universal AGENTS.md.
LEGACY_POPUP_RULE_LINE = (
    "6. **人脑防黑盒双路口（零额外复盘）**：非微小改动开工前，先用 ≤30 行纯人话给负责人拍板"
    "「核心数据结构/状态流转/3 条底线」（零代码类名）并用选择题确认 1～2 个契约点；"
    "任务收尾交测/封单前，严禁写长篇总结，直接弹出 1～2 道一键点选防盲区场景题（答错 2 句纠偏）并自动刷新项目速记卡。"
)
LEGACY_POPUP_KEYWORDS = ("人脑防黑盒双路口", "弹出 1～2 道")

# Official LF-normalized SHA-256 of the legacy mandatory-popup SKILL.md.
LEGACY_SKILL_LF_SHA256 = "1320f315ab7a27729cc304e61cfadf13f6223408586f3f1c624de0eec7b8fa9e"
KNOWN_LEGACY_SKILL_HASHES = {LEGACY_SKILL_LF_SHA256}

# Official non-blocking SKILL.md before the Gate 1 goals-and-scope recap.
KNOWN_PREVIOUS_SKILL_HASHES = {"e07fe2484ed683c87531baac138c33e10c71c73a97d5f5da379750d225992510"}

SKILL_REL_DIR = Path(".agents") / "skills" / "human-sync-gate"

GLOBAL_TOOL_ORDER = ("antigravity", "codex", "claude", "gemini")
ANTIGRAVITY_PLUGIN_REL_DIR = Path(".gemini") / "config" / "plugins" / REPO_NAME
ANTIGRAVITY_NESTED_MANIFEST_RELS = (
    Path(".antigravity-plugin") / "plugin.json",
    Path(".gemini-plugin") / "plugin.json",
)
ANTIGRAVITY_PLUGIN_DISPLAY_NAME = "FL AI Universal"
ANTIGRAVITY_PLUGIN_DESCRIPTION = (
    "Minimal universal AI guardrails: 6 core behavior rules, context-safe diff workflow, "
    "and optional non-blocking human-sync-gate skill."
)
ANTIGRAVITY_PLUGIN_VERSION = "1.0.0"


@dataclass
class Action:
    op: str  # CREATE | APPEND | UPDATE | SKIP | REMOVE | MIGRATE-NEEDED | MIGRATE | LEGACY-FOUND | PREVIOUS-FOUND
    path: str
    detail: str


@dataclass(frozen=True)
class GlobalToolSpec:
    tool_id: str
    display_name: str
    detect_rel_dir: Path
    mode: str  # "antigravity_plugin" | "managed_file"
    rules_rel_path: Path
    skill_rel_path: Path | None
    plugin_rel_dir: Path | None = None


GLOBAL_TOOL_SPECS: dict[str, GlobalToolSpec] = {
    "antigravity": GlobalToolSpec(
        tool_id="antigravity",
        display_name="Antigravity",
        detect_rel_dir=Path(".gemini") / "config",
        mode="antigravity_plugin",
        rules_rel_path=ANTIGRAVITY_PLUGIN_REL_DIR / "rules" / "AGENTS.md",
        skill_rel_path=ANTIGRAVITY_PLUGIN_REL_DIR / "skills" / "human-sync-gate" / "SKILL.md",
        plugin_rel_dir=ANTIGRAVITY_PLUGIN_REL_DIR,
    ),
    "codex": GlobalToolSpec(
        tool_id="codex",
        display_name="Codex",
        detect_rel_dir=Path(".codex"),
        mode="managed_file",
        rules_rel_path=Path(".codex") / "AGENTS.md",
        skill_rel_path=Path(".codex") / "skills" / "human-sync-gate" / "SKILL.md",
    ),
    "claude": GlobalToolSpec(
        tool_id="claude",
        display_name="Claude Code",
        detect_rel_dir=Path(".claude"),
        mode="managed_file",
        rules_rel_path=Path(".claude") / "CLAUDE.md",
        skill_rel_path=Path(".claude") / "skills" / "human-sync-gate" / "SKILL.md",
    ),
    "gemini": GlobalToolSpec(
        tool_id="gemini",
        display_name="Gemini CLI",
        detect_rel_dir=Path(".gemini"),
        mode="managed_file",
        rules_rel_path=Path(".gemini") / "GEMINI.md",
        skill_rel_path=None,
    ),
}


def _format_cmd_path(path_str: str) -> str:
    """Wrap path in double quotes when it contains whitespace or quotes."""
    if any(ch in path_str for ch in (" ", "\t", '"')):
        escaped = path_str.replace('"', '\\"')
        return f'"{escaped}"'
    return path_str


def _lf_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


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


def _validate_rel_path(
    base_root: Path,
    rel_path: Path,
    *,
    boundary_label: str = "project",
    expect_file: bool = True,
) -> Path:
    """Validate every prefix component stays inside base_root without traversing symlinks/junctions."""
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

        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"Refusing to access symlink inside {boundary_label} boundary: {cur}")
        attrs = getattr(st, "st_file_attributes", 0) or 0
        reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
        if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) or reparse_tag in (
            IO_REPARSE_TAG_MOUNT_POINT,
            IO_REPARSE_TAG_SYMLINK,
        ):
            raise ValueError(f"Refusing to access link/junction inside {boundary_label} boundary: {cur}")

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
                raise ValueError(f"Expected regular file at {boundary_label} path, found non-file: {cur}")
        elif not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"Expected directory at {boundary_label} path, found non-directory: {cur}")

    return root_resolved / rel_path


def _validate_project_rel_path(project_root: Path, rel_path: Path, *, expect_file: bool = True) -> Path:
    return _validate_rel_path(project_root, rel_path, boundary_label="project", expect_file=expect_file)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def build_full_agents_content(template_text: str, source_ref: str, stamp: str) -> str:
    safe_diff_ref = _format_cmd_path(f"{source_ref}/scripts/safe_diff.py")
    multi_agent_ref = _format_cmd_path(f"{source_ref}/multi-agent.md")
    body = template_text.replace("<fl-ai-universal>/scripts/safe_diff.py", safe_diff_ref)
    body = body.replace("<fl-ai-universal>/multi-agent.md", multi_agent_ref)
    body = body.replace("<fl-ai-universal>", source_ref).rstrip("\r\n")
    return f"{body}\n\n<!-- fl-ai-universal:full | source: {REPO_NAME} | date: {stamp} -->\n"


def build_append_agents_block(source_ref: str, stamp: str) -> str:
    safe_diff_ref = _format_cmd_path(f"{source_ref}/scripts/safe_diff.py")
    multi_agent_ref = _format_cmd_path(f"{source_ref}/multi-agent.md")
    return (
        f"<!-- fl-ai-universal:start | source: {REPO_NAME} | date: {stamp} -->\n"
        "---\n\n"
        f"## {REPO_NAME} 接入补充（{stamp} · 来自 {REPO_NAME}）\n\n"
        f"1. **省上下文看改动**：查看当前工作区改动或跨模型复审统一执行 "
        f"`python -X utf8 {safe_diff_ref} --repo .`"
        "（严格只读不碰暂存区、12 KB 字节硬封顶；非 Git 目录自动降级为只读最近修改清单，坏仓报错不误判 Clean）。\n"
        f"2. **多模型协同联调（按需读取）**：仅进入多模型评审/编码接力时按需读取 "
        f"`{multi_agent_ref}`（日常单模型小改不预读）。\n"
        "<!-- fl-ai-universal:end -->"
    )


def build_global_rules_body(
    template_text: str,
    source_ref: str,
    *,
    handoff_dir: str | None = None,
) -> str:
    """Derive global user-level rules from AGENTS.md with project-overrides-global precedence."""
    safe_diff_ref = _format_cmd_path(f"{source_ref}/scripts/safe_diff.py")
    multi_agent_ref = _format_cmd_path(f"{source_ref}/multi-agent.md")
    handoff_script_ref = _format_cmd_path(f"{source_ref}/scripts/handoff.py")
    lines: list[str] = []
    for raw_line in template_text.splitlines():
        if raw_line.startswith("# ") or raw_line.startswith("> "):
            continue
        if raw_line.startswith("6. **本项目构建与测试命令**"):
            lines.append(
                "6. **项目规则优先**：具体项目的构建/测试命令及特殊协作流程以项目内 `AGENTS.md` 或 `README.md` 为准；"
                "若项目明确约定与本全局底线冲突，以项目规则为准。"
            )
            continue
        line = raw_line.replace("<fl-ai-universal>/scripts/safe_diff.py", safe_diff_ref)
        line = line.replace("<fl-ai-universal>/multi-agent.md", multi_agent_ref)
        line = line.replace("<fl-ai-universal>", source_ref)
        if handoff_dir and raw_line.startswith("5. "):
            handoff_dir_ref = _format_cmd_path(handoff_dir)
            suffix = (
                f"；本机仓外交接目录：`{handoff_dir_ref}`"
                f"（仅明确交接/评审时通过 `python -X utf8 {handoff_script_ref}` 读写，日常不碰）。"
            )
            line = (line[:-1] + suffix) if line.endswith("。") else (line + suffix)
        lines.append(line)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def build_global_plugin_agents_content(
    template_text: str,
    source_ref: str,
    stamp: str,
    *,
    handoff_dir: str | None = None,
) -> str:
    body = build_global_rules_body(template_text, source_ref, handoff_dir=handoff_dir)
    return (
        f"# {REPO_NAME} 全局通用底线\n\n"
        f"{body}\n\n"
        f"<!-- fl-ai-universal:full | scope: global | source: {REPO_NAME} | date: {stamp} -->\n"
    )


def build_global_managed_block(
    template_text: str,
    source_ref: str,
    stamp: str,
    *,
    handoff_dir: str | None = None,
) -> str:
    body = build_global_rules_body(template_text, source_ref, handoff_dir=handoff_dir)
    return (
        f"<!-- fl-ai-universal:start | scope: global | source: {REPO_NAME} | date: {stamp} -->\n"
        f"## {REPO_NAME} 全局通用底线（{stamp} · 来自 {REPO_NAME}）\n\n"
        f"{body}\n"
        "<!-- fl-ai-universal:end -->"
    )


def _official_antigravity_manifest_dict() -> dict[str, str]:
    return {
        "name": REPO_NAME,
        "displayName": ANTIGRAVITY_PLUGIN_DISPLAY_NAME,
        "description": ANTIGRAVITY_PLUGIN_DESCRIPTION,
        "version": ANTIGRAVITY_PLUGIN_VERSION,
    }


def build_antigravity_plugin_json() -> str:
    return json.dumps(_official_antigravity_manifest_dict(), ensure_ascii=False, indent=2) + "\n"


@dataclass(frozen=True)
class ManagedBlockSpan:
    start: int
    end_no_eol: int
    end_with_eol: int
    start_line: int
    end_line: int
    is_global: bool


def _read_utf8_strict(path: Path, label: str) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{label} is not valid UTF-8 ({path}): {exc}. Aborted before any writes to prevent partial changes."
        ) from exc


def _parse_managed_blocks(raw_text: str) -> tuple[list[ManagedBlockSpan], str | None]:
    """Parse standalone, properly paired, non-nested managed blocks outside fenced code blocks."""
    spans: list[ManagedBlockSpan] = []
    open_start: int | None = None
    open_line = 0
    open_is_global = False
    fence_char: str | None = None
    fence_len = 0
    fence_open_line = 0
    pos = 0

    for lineno, chunk in enumerate(raw_text.splitlines(keepends=True), start=1):
        line_no_eol = chunk.rstrip("\r\n")
        if fence_char is not None:
            stripped = line_no_eol.lstrip(" ")
            leading_spaces = len(line_no_eol) - len(stripped)
            if (
                leading_spaces <= 3
                and stripped.startswith(fence_char * fence_len)
                and stripped.strip(fence_char).strip(" \t") == ""
            ):
                fence_char = None
                fence_len = 0
                fence_open_line = 0
            pos += len(chunk)
            continue

        m_fence = FENCE_OPEN_RE.match(line_no_eol)
        if m_fence is not None:
            marker, info = m_fence.group(1), m_fence.group(2)
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                fence_open_line = lineno
                pos += len(chunk)
                continue

        if MANAGED_START_LINE_RE.match(line_no_eol):
            if open_start is not None:
                return [], f"Nested fl-ai-universal start marker at line {lineno} (unclosed start at line {open_line})"
            open_start = pos
            open_line = lineno
            open_is_global = bool(GLOBAL_SCOPE_RE.search(line_no_eol))
        elif MANAGED_END_LINE_RE.match(line_no_eol):
            if open_start is None:
                return [], f"Unmatched fl-ai-universal end marker at line {lineno}"
            spans.append(
                ManagedBlockSpan(
                    start=open_start,
                    end_no_eol=pos + len(line_no_eol),
                    end_with_eol=pos + len(chunk),
                    start_line=open_line,
                    end_line=lineno,
                    is_global=open_is_global,
                )
            )
            open_start = None
            open_line = 0
            open_is_global = False
        pos += len(chunk)

    if fence_char is not None:
        return [], f"Unclosed fenced code block starting at line {fence_open_line}"
    if open_start is not None:
        return [], f"Unclosed fl-ai-universal start marker at line {open_line}"
    return spans, None


def _trim_one_trailing_blank_eol(before: str) -> str:
    """Strip the single matching separator EOL added before a managed block without altering earlier bytes."""
    if before.endswith("\r\n\r\n"):
        return before[:-2]
    if before.endswith("\n\n"):
        return before[:-1]
    return before


def _remove_block_span(raw_text: str, span: ManagedBlockSpan) -> str:
    before = raw_text[: span.start]
    after = raw_text[span.end_with_eol :]
    if before == "" and after == "":
        return ""
    if before == "":
        return after
    trimmed_before = _trim_one_trailing_blank_eol(before)
    return trimmed_before + after


def _strip_managed_block(raw_text: str, *, require_global_scope: bool = True) -> tuple[str, int, str | None]:
    """Remove all valid managed blocks (scoped to global when require_global_scope=True) while preserving outer EOL bytes."""
    spans, err = _parse_managed_blocks(raw_text)
    if err is not None:
        return raw_text, 0, err
    targets = [s for s in spans if (s.is_global if require_global_scope else True)]
    if not targets:
        return raw_text, 0, None
    updated = raw_text
    for span in reversed(targets):
        updated = _remove_block_span(updated, span)
    return updated, len(targets), None


def _prune_empty_dirs(start_dir: Path, stop_at: Path) -> None:
    """Safely rmdir empty directories upward from start_dir up to (not including) stop_at."""
    cur = start_dir
    stop_norm = _norm_path(stop_at)
    while _norm_path(cur) != stop_norm and _is_within_dir(stop_at, cur):
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _parse_global_tools_arg(raw: str | None) -> list[str] | None:
    """Return None for auto-detection or an ordered deduplicated list of requested tool IDs."""
    if raw is None or raw.strip() == "" or raw.strip().lower() == "auto":
        return None
    seen: list[str] = []
    for part in raw.split(","):
        tok = part.strip().lower()
        if not tok:
            continue
        if tok == "auto":
            raise ValueError("--global-tools cannot combine 'auto' with explicit tool names.")
        if tok not in GLOBAL_TOOL_SPECS:
            valid = ", ".join(GLOBAL_TOOL_ORDER)
            raise ValueError(f"Unknown global tool '{tok}'. Supported values: auto, {valid}.")
        if tok not in seen:
            seen.append(tok)
    if not seen:
        return None
    return seen


def _is_official_antigravity_manifest(manifest_text: str) -> bool:
    try:
        data = json.loads(manifest_text)
    except Exception:
        return False
    return isinstance(data, dict) and data == _official_antigravity_manifest_dict()


def _has_full_marker_line(text: str) -> bool:
    return any(FULL_MARKER_LINE_RE.match(ln.rstrip("\r\n")) for ln in text.splitlines())


def _inspect_antigravity_plugin(
    plugin_dir: Path,
    rules_text: str | None,
    manifest_text: str | None,
    *,
    nested_manifest_exists: bool = False,
) -> str:
    """Classify Antigravity plugin directory ownership.

    Returns:
      - 'ABSENT': plugin_dir does not exist.
      - 'HOST_DIR_ONLY': plugin_dir exists without any manifest or rules/AGENTS.md (e.g. extra user files kept after uninstall).
      - 'MANAGED': clearly managed by fl-ai-universal.
      - 'UNMANAGED_CONFLICT': contains nested .antigravity-plugin/plugin.json or non-managed manifest/rules; must be protected.
    """
    if not plugin_dir.exists():
        return "ABSENT"
    if nested_manifest_exists:
        return "UNMANAGED_CONFLICT"
    if rules_text is None and manifest_text is None:
        return "HOST_DIR_ONLY"

    if rules_text is not None:
        spans, err = _parse_managed_blocks(rules_text)
        rules_managed = _has_full_marker_line(rules_text) or (err is None and any(s.is_global for s in spans))
        if not rules_managed:
            return "UNMANAGED_CONFLICT"
        if manifest_text is not None and not _is_official_antigravity_manifest(manifest_text):
            return "UNMANAGED_CONFLICT"
        return "MANAGED"

    # rules/AGENTS.md absent, root plugin.json present: require exact official manifest match.
    assert manifest_text is not None
    if _is_official_antigravity_manifest(manifest_text):
        return "MANAGED"
    return "UNMANAGED_CONFLICT"


def _plugin_has_extra_entries_no_follow(plugin_dir: Path, removed_paths: set[str], removed_raw_paths: list[Path]) -> bool:
    """Return True if plugin_dir contains any file, link, or dir that will not be pruned by this removal."""
    plugin_resolved = plugin_dir.resolve()
    plugin_norm = _norm_path(plugin_resolved)
    prunable_dirs: set[str] = set()
    for p in removed_raw_paths:
        cur = p.parent.resolve()
        while _norm_path(cur) != plugin_norm and _is_within_dir(plugin_resolved, cur):
            prunable_dirs.add(_norm_path(cur))
            cur = cur.parent

    for dirpath, dirnames, filenames in os.walk(plugin_dir, followlinks=False):
        dp = Path(dirpath)
        for fname in filenames:
            if _norm_path(dp / fname) not in removed_paths:
                return True
        for dname in list(dirnames):
            sub = dp / dname
            try:
                st = os.stat(sub, follow_symlinks=False)
            except OSError:
                return True
            attrs = getattr(st, "st_file_attributes", 0) or 0
            reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
            if (
                stat.S_ISLNK(st.st_mode)
                or (attrs & FILE_ATTRIBUTE_REPARSE_POINT)
                or reparse_tag in (IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK)
            ):
                dirnames.remove(dname)
                return True
            if _norm_path(sub) not in prunable_dirs:
                return True
    return False


def _rel_path_exists_no_follow(base_root: Path, rel_path: Path) -> bool:
    """Return True if rel_path exists (or any prefix is a symlink/reparse point) without following links."""
    cur = base_root
    for part in rel_path.parts:
        cur = cur / part
        try:
            st = os.stat(cur, follow_symlinks=False)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        attrs = getattr(st, "st_file_attributes", 0) or 0
        reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
        if (
            stat.S_ISLNK(st.st_mode)
            or (attrs & FILE_ATTRIBUTE_REPARSE_POINT)
            or reparse_tag in (IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK)
        ):
            return True
    return True


def _detect_global_tools(
    home_dir: Path,
    requested_tools: list[str] | None,
    *,
    for_remove: bool = False,
    skill_only: bool = False,
) -> tuple[list[GlobalToolSpec], list[Action]]:
    """Return (selected_specs, skip_actions_for_missing_explicit_tools)."""
    home_resolved = home_dir.resolve()
    selected: list[GlobalToolSpec] = []
    skips: list[Action] = []

    if requested_tools is not None:
        for tool_id in requested_tools:
            spec = GLOBAL_TOOL_SPECS[tool_id]
            detect_path = _validate_rel_path(
                home_resolved, spec.detect_rel_dir, boundary_label="home", expect_file=False
            )
            if not detect_path.is_dir():
                skips.append(
                    Action(
                        "SKIP",
                        str(detect_path),
                        f"{spec.display_name} config directory not found (skipped to avoid creating folders for uninstalled tools)",
                    )
                )
                continue
            selected.append(spec)
        return selected, skips

    # Auto-detect installed tools without creating directories for absent ones.
    antigravity_present = False
    for tool_id in GLOBAL_TOOL_ORDER:
        spec = GLOBAL_TOOL_SPECS[tool_id]
        if skill_only and spec.skill_rel_path is None:
            continue
        if not _rel_path_exists_no_follow(home_resolved, spec.detect_rel_dir):
            continue
        detect_path = _validate_rel_path(
            home_resolved, spec.detect_rel_dir, boundary_label="home", expect_file=False
        )
        if not detect_path.is_dir():
            continue

        if tool_id == "antigravity":
            antigravity_present = True
            selected.append(spec)
        elif tool_id == "gemini":
            # Avoid injecting a duplicate rule into ~/.gemini/GEMINI.md when only Antigravity is installed.
            settings_path = _validate_rel_path(
                home_resolved, Path(".gemini") / "settings.json", boundary_label="home", expect_file=True
            )
            gemini_md_path = _validate_rel_path(
                home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True
            )
            if for_remove:
                if gemini_md_path.is_file():
                    raw_md = _read_utf8_strict(gemini_md_path, "Gemini CLI global rule file")
                    spans, err = _parse_managed_blocks(raw_md)
                    has_global_or_corrupt = (err is not None) or any(s.is_global for s in spans)
                    if has_global_or_corrupt or not antigravity_present:
                        selected.append(spec)
                elif settings_path.is_file():
                    selected.append(spec)
            else:
                if settings_path.is_file() or (not antigravity_present and gemini_md_path.is_file()):
                    selected.append(spec)
        else:
            selected.append(spec)

    return selected, skips


def _sync_skill_file(
    skill_dst: Path,
    src_skill_bytes: bytes,
    *,
    scope_label: str,
    dry_run: bool,
    with_human_sync: bool,
    remove_human_sync: bool,
    force_skill: bool,
    prune_stop_dir: Path | None = None,
) -> tuple[list[Action], bool]:
    """Shared install/upgrade/uninstall/detect helper for human-sync-gate SKILL.md."""
    actions: list[Action] = []
    skill_exists = skill_dst.is_file()
    skill_removed = False

    if with_human_sync:
        if not skill_exists:
            if not dry_run:
                _atomic_write_bytes(skill_dst, src_skill_bytes)
            actions.append(
                Action("CREATE", str(skill_dst), f"Installed opt-in {scope_label} human-sync-gate skill (non-blocking)")
            )
        else:
            kind = _classify_existing_skill(skill_dst, src_skill_bytes)
            if kind == "CURRENT":
                actions.append(Action("SKIP", str(skill_dst), f"{scope_label.capitalize()} human-sync-gate skill already up-to-date"))
            elif kind in ("PREVIOUS", "LEGACY"):
                if not dry_run:
                    _atomic_write_bytes(skill_dst, src_skill_bytes)
                detail = (
                    f"Upgraded previous official non-blocking {scope_label} human-sync-gate skill"
                    if kind == "PREVIOUS"
                    else f"Upgraded legacy official {scope_label} human-sync-gate skill to non-blocking version"
                )
                actions.append(Action("UPDATE", str(skill_dst), detail))
            elif force_skill:
                if not dry_run:
                    _atomic_write_bytes(skill_dst, src_skill_bytes)
                actions.append(Action("UPDATE", str(skill_dst), f"Overwrote customized {scope_label} human-sync-gate skill (--force)"))
            else:
                actions.append(
                    Action(
                        "SKIP",
                        str(skill_dst),
                        f"Customized {scope_label} human-sync-gate skill differs from official versions (kept untouched; pass --force to overwrite)",
                    )
                )
    elif remove_human_sync:
        if not skill_exists:
            actions.append(Action("SKIP", str(skill_dst), f"No {scope_label} human-sync-gate skill installed"))
        else:
            kind = _classify_existing_skill(skill_dst, src_skill_bytes)
            official_skill = kind in ("CURRENT", "PREVIOUS", "LEGACY")
            if official_skill or force_skill:
                if not dry_run:
                    skill_dst.unlink()
                    if prune_stop_dir is not None:
                        _prune_empty_dirs(skill_dst.parent, prune_stop_dir)
                    else:
                        try:
                            skill_dst.parent.rmdir()
                        except OSError:
                            pass
                skill_removed = True
                reason = (
                    f"Removed official ({kind.lower()}) {scope_label} human-sync-gate skill"
                    if official_skill
                    else f"Removed customized {scope_label} human-sync-gate skill (--force)"
                )
                actions.append(Action("REMOVE", str(skill_dst), reason))
            else:
                actions.append(
                    Action(
                        "SKIP",
                        str(skill_dst),
                        f"Customized {scope_label} human-sync-gate skill protected (pass --force to remove)",
                    )
                )
    elif skill_exists:
        kind = _classify_existing_skill(skill_dst, src_skill_bytes)
        if kind == "PREVIOUS":
            actions.append(
                Action(
                    "PREVIOUS-FOUND",
                    str(skill_dst),
                    f"Previous official non-blocking {scope_label} human-sync-gate skill is installed; pass --with-human-sync to upgrade or --remove-human-sync to uninstall",
                )
            )
        elif kind == "LEGACY":
            actions.append(
                Action(
                    "LEGACY-FOUND",
                    str(skill_dst),
                    f"Detected legacy official auto-popup {scope_label} human-sync-gate skill; pass --remove-human-sync to uninstall or --with-human-sync to upgrade to non-blocking version",
                )
            )
        elif kind == "CURRENT":
            actions.append(
                Action(
                    "LEGACY-FOUND",
                    str(skill_dst),
                    f"{scope_label.capitalize()} human-sync-gate skill is already installed (non-blocking version); pass --remove-human-sync to uninstall if unwanted",
                )
            )
        else:
            actions.append(
                Action(
                    "LEGACY-FOUND",
                    str(skill_dst),
                    f"Detected customized {scope_label} human-sync-gate skill (untouched; review manually or pass --with-human-sync/--remove-human-sync with --force)",
                )
            )

    return actions, skill_removed


def _resolve_handoff_preflight(
    source_root: Path,
    home_resolved: Path,
    *,
    handoff_dir: str | None = None,
    clear_handoff_dir: bool = False,
    target_repo_root: Path | None = None,
) -> Path | None:
    """Pre-flight validate handoff_dir or read existing config without writing anything."""
    if handoff_dir is not None and clear_handoff_dir:
        raise ValueError("--handoff-dir and --clear-handoff-dir are mutually exclusive.")
    if clear_handoff_dir:
        # Validate config path boundary before any mutation.
        get_handoff_config_path(home_resolved)
        return None
    if handoff_dir is not None:
        validated = validate_handoff_root(
            handoff_dir,
            home_resolved,
            tool_repo_root=source_root,
            target_repo_root=target_repo_root,
        )
        get_handoff_config_path(home_resolved)
        return validated
    return load_handoff_config(home_resolved)


def _apply_handoff_config(
    home_resolved: Path,
    *,
    validated_handoff: Path | None,
    set_handoff: bool,
    clear_handoff_dir: bool,
    dry_run: bool,
) -> list[Action]:
    """Create/update or clear machine-local handoff config (never deletes user handoff files)."""
    actions: list[Action] = []
    if clear_handoff_dir:
        cfg_path, op = clear_handoff_config(home_resolved, dry_run=dry_run)
        if op == "REMOVE":
            actions.append(
                Action(
                    "REMOVE",
                    str(cfg_path),
                    "Cleared machine-local handoff directory config (preserved any existing handoff files)",
                )
            )
        else:
            actions.append(Action("SKIP", str(cfg_path), "No machine-local handoff directory config present"))
        return actions

    if set_handoff and validated_handoff is not None:
        if validated_handoff.exists():
            actions.append(
                Action("SKIP", str(validated_handoff), "Out-of-repo handoff root directory already exists")
            )
        else:
            if not dry_run:
                validated_handoff.mkdir(parents=True, exist_ok=True)
            actions.append(
                Action("CREATE", str(validated_handoff), "Created out-of-repo handoff root directory")
            )
        cfg_path, cfg_op = save_handoff_config(home_resolved, validated_handoff, dry_run=dry_run)
        if cfg_op == "CREATE":
            detail = f"Saved machine-local handoff directory config ({validated_handoff.as_posix()})"
        elif cfg_op == "UPDATE":
            detail = f"Updated machine-local handoff directory config ({validated_handoff.as_posix()})"
        else:
            detail = f"Machine-local handoff directory config already up-to-date ({validated_handoff.as_posix()})"
        actions.append(Action(cfg_op, str(cfg_path), detail))
    return actions


def _detect_installed_global_tools(home_resolved: Path) -> list[str]:
    """Return global tool IDs that already have an active, managed fl-ai-universal global installation."""
    installed: list[str] = []
    for tool_id in GLOBAL_TOOL_ORDER:
        spec = GLOBAL_TOOL_SPECS[tool_id]
        if not _rel_path_exists_no_follow(home_resolved, spec.detect_rel_dir):
            continue
        detect_dir = home_resolved / spec.detect_rel_dir
        try:
            st = os.stat(detect_dir, follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        if spec.mode == "antigravity_plugin":
            assert spec.plugin_rel_dir is not None
            try:
                _validate_rel_path(home_resolved, spec.plugin_rel_dir, boundary_label="home", expect_file=False)
                plugin_dir = home_resolved / spec.plugin_rel_dir
                if not plugin_dir.is_dir():
                    continue
                plugin_json_dst = _validate_rel_path(
                    home_resolved, spec.plugin_rel_dir / "plugin.json", boundary_label="home", expect_file=True
                )
                rules_dst = _validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True)
                nested_found = any(
                    _validate_rel_path(
                        home_resolved, spec.plugin_rel_dir / rel_nested, boundary_label="home", expect_file=True
                    ).is_file()
                    for rel_nested in ANTIGRAVITY_NESTED_MANIFEST_RELS
                )
                manifest_text = _read_utf8_strict(plugin_json_dst, "Antigravity plugin manifest") if plugin_json_dst.is_file() else None
                rules_text = _read_utf8_strict(rules_dst, "Antigravity global rules file") if rules_dst.is_file() else None
            except (ValueError, OSError):
                continue
            if rules_text is not None and _inspect_antigravity_plugin(
                plugin_dir, rules_text, manifest_text, nested_manifest_exists=nested_found
            ) == "MANAGED":
                installed.append(tool_id)
        else:
            try:
                rules_dst = _validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True)
                if not rules_dst.is_file():
                    continue
                rules_text = _read_utf8_strict(rules_dst, f"{spec.display_name} global rule file")
            except (ValueError, OSError):
                continue
            spans, parse_err = _parse_managed_blocks(rules_text)
            if parse_err is None and any(s.is_global for s in spans):
                installed.append(tool_id)
    return installed


def configure_handoff_standalone(
    source_root: Path,
    home_dir: Path,
    *,
    handoff_dir: str | None = None,
    clear_handoff_dir: bool = False,
    dry_run: bool = False,
    portable: bool = False,
    stamp: str | None = None,
) -> tuple[list[Action], Path | None, list[GlobalToolSpec]]:
    """Standalone opt-in, update, or clear for machine-local handoff dir (syncs any already-installed global rules)."""
    if handoff_dir is None and not clear_handoff_dir:
        raise ValueError("Either --handoff-dir or --clear-handoff-dir must be specified.")
    src = source_root.resolve()
    home_resolved = home_dir.resolve()
    if not home_resolved.is_dir():
        raise FileNotFoundError(f"Home directory does not exist: {home_resolved}")

    validated_handoff = _resolve_handoff_preflight(
        src,
        home_resolved,
        handoff_dir=handoff_dir,
        clear_handoff_dir=clear_handoff_dir,
    )
    actions = _apply_handoff_config(
        home_resolved,
        validated_handoff=validated_handoff,
        set_handoff=handoff_dir is not None,
        clear_handoff_dir=clear_handoff_dir,
        dry_run=dry_run,
    )
    installed_tools = _detect_installed_global_tools(home_resolved)
    synced_specs: list[GlobalToolSpec] = []
    if installed_tools:
        _, synced_specs = setup_global(
            src,
            home_resolved,
            tools=installed_tools,
            dry_run=dry_run,
            portable=portable,
            stamp=stamp,
            actions_out=actions,
            _effective_handoff_override=(True, validated_handoff),
        )
    return actions, validated_handoff, synced_specs


def setup_global(
    source_root: Path,
    home_dir: Path,
    *,
    tools: list[str] | None = None,
    dry_run: bool = False,
    portable: bool = False,
    with_human_sync: bool = False,
    remove_human_sync: bool = False,
    skip_agents: bool = False,
    force: bool = False,
    stamp: str | None = None,
    handoff_dir: str | None = None,
    clear_handoff_dir: bool = False,
    actions_out: list[Action] | None = None,
    _effective_handoff_override: tuple[bool, Path | None] | None = None,
) -> tuple[list[Action], list[GlobalToolSpec]]:
    """Install or update fl-ai-universal globally in detected AI tool directories."""
    if with_human_sync and remove_human_sync:
        raise ValueError("--with-human-sync and --remove-human-sync are mutually exclusive.")
    if handoff_dir is not None and clear_handoff_dir:
        raise ValueError("--handoff-dir and --clear-handoff-dir are mutually exclusive.")

    src = source_root.resolve()
    home_resolved = home_dir.resolve()
    if not home_resolved.is_dir():
        raise FileNotFoundError(f"Home directory does not exist: {home_resolved}")

    agents_src = src / "AGENTS.md"
    if not agents_src.is_file():
        raise FileNotFoundError(f"Source AGENTS.md not found: {agents_src}")
    skill_src = src / "skills" / "human-sync-gate" / "SKILL.md"
    if not skill_src.is_file():
        raise FileNotFoundError(f"Source skill not found: {skill_src}")

    template_text = agents_src.read_text(encoding="utf-8")
    src_skill_bytes = skill_src.read_bytes()
    date_str = stamp or date.today().isoformat()
    source_ref = f"<{REPO_NAME}>" if portable else src.as_posix()

    # Pure skill uninstall never modifies global rules or plugin.json.
    effective_skip_rules = skip_agents or remove_human_sync
    force_skill = force and (with_human_sync or remove_human_sync)
    force_rules = force and not (with_human_sync or remove_human_sync) and not effective_skip_rules
    skill_only_mode = effective_skip_rules and (with_human_sync or remove_human_sync)

    has_handoff_mutation = (handoff_dir is not None or clear_handoff_dir) and _effective_handoff_override is None
    if _effective_handoff_override is not None:
        resolved_handoff = _effective_handoff_override[1]
    elif not effective_skip_rules or has_handoff_mutation:
        resolved_handoff = _resolve_handoff_preflight(
            src,
            home_resolved,
            handoff_dir=handoff_dir,
            clear_handoff_dir=clear_handoff_dir,
        )
    else:
        resolved_handoff = None

    selected_specs, skip_actions = _detect_global_tools(
        home_resolved, tools, for_remove=False, skill_only=skill_only_mode
    )
    actions = actions_out if actions_out is not None else []
    actions.extend(skip_actions)
    if not selected_specs:
        if has_handoff_mutation:
            actions.extend(
                _apply_handoff_config(
                    home_resolved,
                    validated_handoff=resolved_handoff,
                    set_handoff=handoff_dir is not None,
                    clear_handoff_dir=clear_handoff_dir,
                    dry_run=dry_run,
                )
            )
        return actions, selected_specs

    # Pre-flight validation + strict UTF-8 decoding across ALL selected tools BEFORE any file write.
    validated: list[tuple[GlobalToolSpec, Path | None, Path | None, Path | None, str | None, str | None, list[str]]] = []
    for spec in selected_specs:
        rules_dst: Path | None = None
        plugin_json_dst: Path | None = None
        skill_dst: Path | None = None
        rules_text: str | None = None
        manifest_text: str | None = None
        nested_manifests_found: list[str] = []

        if spec.mode == "antigravity_plugin":
            assert spec.plugin_rel_dir is not None
            _validate_rel_path(home_resolved, spec.plugin_rel_dir, boundary_label="home", expect_file=False)
            plugin_dir = home_resolved / spec.plugin_rel_dir
            plugin_json_dst = _validate_rel_path(
                home_resolved, spec.plugin_rel_dir / "plugin.json", boundary_label="home", expect_file=True
            )
            for rel_nested in ANTIGRAVITY_NESTED_MANIFEST_RELS:
                nested_manifest_dst = _validate_rel_path(
                    home_resolved,
                    spec.plugin_rel_dir / rel_nested,
                    boundary_label="home",
                    expect_file=True,
                )
                if nested_manifest_dst.is_file():
                    nested_manifests_found.append(rel_nested.as_posix())
            if not effective_skip_rules or plugin_dir.exists():
                rules_dst = _validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True)
            if plugin_json_dst.is_file():
                manifest_text = _read_utf8_strict(plugin_json_dst, "Antigravity plugin manifest")
            if rules_dst is not None and rules_dst.is_file():
                rules_text = _read_utf8_strict(rules_dst, "Antigravity global rules file")
        else:
            if not effective_skip_rules:
                rules_dst = _validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True)
                if rules_dst.is_file():
                    rules_text = _read_utf8_strict(rules_dst, f"{spec.display_name} global rule file")

        if spec.skill_rel_path is not None:
            skill_dst = _validate_rel_path(home_resolved, spec.skill_rel_path, boundary_label="home", expect_file=True)

        validated.append((spec, rules_dst, plugin_json_dst, skill_dst, rules_text, manifest_text, nested_manifests_found))

    if has_handoff_mutation:
        actions.extend(
            _apply_handoff_config(
                home_resolved,
                validated_handoff=resolved_handoff,
                set_handoff=handoff_dir is not None,
                clear_handoff_dir=clear_handoff_dir,
                dry_run=dry_run,
            )
        )

    handoff_rule_ref = None if (portable or resolved_handoff is None) else resolved_handoff.as_posix()
    plugin_json_content = build_antigravity_plugin_json()
    plugin_rules_content = build_global_plugin_agents_content(
        template_text, source_ref, date_str, handoff_dir=handoff_rule_ref
    )
    managed_block = build_global_managed_block(
        template_text, source_ref, date_str, handoff_dir=handoff_rule_ref
    )

    for spec, rules_dst, plugin_json_dst, skill_dst, rules_text, manifest_text, nested_manifests_found in validated:
        if spec.mode == "antigravity_plugin":
            assert spec.plugin_rel_dir is not None and plugin_json_dst is not None
            plugin_dir = home_resolved / spec.plugin_rel_dir
            ownership = _inspect_antigravity_plugin(
                plugin_dir, rules_text, manifest_text, nested_manifest_exists=bool(nested_manifests_found)
            )

            if ownership == "UNMANAGED_CONFLICT":
                conflict_files = list(nested_manifests_found) + [
                    name
                    for name, present in (
                        ("plugin.json", manifest_text is not None),
                        ("rules/AGENTS.md", rules_text is not None),
                    )
                    if present
                ]
                if nested_manifests_found:
                    actions.append(
                        Action(
                            "SKIP",
                            str(plugin_dir),
                            f"Existing Antigravity plugin 'fl-ai-universal' uses nested manifest (protected even under --force; preserved {', '.join(conflict_files)})",
                        )
                    )
                    continue
                if not effective_skip_rules and not force_rules:
                    actions.append(
                        Action(
                            "SKIP",
                            str(plugin_dir),
                            f"Existing Antigravity plugin 'fl-ai-universal' is unmanaged (preserved {', '.join(conflict_files)}; pass --force to overwrite)",
                        )
                    )
                    continue
                if effective_skip_rules and not force_skill:
                    actions.append(
                        Action(
                            "SKIP",
                            str(skill_dst or plugin_dir),
                            "Skipped skill operation inside unmanaged Antigravity plugin directory (pass --force to override)",
                        )
                    )
                    continue

            # Ensure plugin.json exists whenever installing rules OR opt-in skill (Antigravity requires manifest to load skills),
            # but never overwrite an unmanaged plugin's manifest during a skill-only --force operation.
            need_manifest = (not effective_skip_rules) or (with_human_sync and ownership != "UNMANAGED_CONFLICT")
            if need_manifest:
                if manifest_text is None:
                    if not dry_run:
                        _atomic_write_bytes(plugin_json_dst, plugin_json_content.encode("utf-8"))
                    actions.append(Action("CREATE", str(plugin_json_dst), "Created Antigravity global plugin manifest"))
                elif manifest_text.replace("\r\n", "\n") == plugin_json_content:
                    if not effective_skip_rules:
                        actions.append(Action("SKIP", str(plugin_json_dst), "Antigravity plugin manifest already up-to-date"))
                else:
                    if not dry_run:
                        _atomic_write_bytes(plugin_json_dst, plugin_json_content.encode("utf-8"))
                    actions.append(Action("UPDATE", str(plugin_json_dst), "Updated Antigravity global plugin manifest"))

            if not effective_skip_rules:
                assert rules_dst is not None
                if rules_text is None:
                    if not dry_run:
                        _atomic_write_bytes(rules_dst, plugin_rules_content.encode("utf-8"))
                    actions.append(
                        Action("CREATE", str(rules_dst), f"Installed Antigravity global universal rules (source ref: {source_ref})")
                    )
                elif _normalize_ignoring_date(rules_text) == _normalize_ignoring_date(plugin_rules_content):
                    actions.append(Action("SKIP", str(rules_dst), "Antigravity global universal rules already up-to-date"))
                else:
                    if not dry_run:
                        _atomic_write_bytes(rules_dst, plugin_rules_content.encode("utf-8"))
                    actions.append(Action("UPDATE", str(rules_dst), "Updated Antigravity global universal rules"))

            if skill_dst is not None:
                skill_actions, _ = _sync_skill_file(
                    skill_dst,
                    src_skill_bytes,
                    scope_label="global (Antigravity)",
                    dry_run=dry_run,
                    with_human_sync=with_human_sync,
                    remove_human_sync=remove_human_sync,
                    force_skill=force_skill,
                    prune_stop_dir=plugin_dir,
                )
                actions.extend(skill_actions)
        else:
            # Shared user-level rule file (~/.codex/AGENTS.md, ~/.claude/CLAUDE.md, ~/.gemini/GEMINI.md)
            if not effective_skip_rules:
                assert rules_dst is not None
                if rules_text is None:
                    if not dry_run:
                        _atomic_write_bytes(rules_dst, (managed_block + "\n").encode("utf-8"))
                    actions.append(
                        Action(
                            "CREATE",
                            str(rules_dst),
                            f"Created {spec.display_name} global rule file with managed {REPO_NAME} block",
                        )
                    )
                else:
                    spans, parse_err = _parse_managed_blocks(rules_text)
                    if parse_err is not None:
                        actions.append(
                            Action(
                                "SKIP",
                                str(rules_dst),
                                f"Skipped {spec.display_name} global rules to protect user content: {parse_err}",
                            )
                        )
                    else:
                        global_spans = [s for s in spans if s.is_global]
                        if len(global_spans) == 1:
                            span = global_spans[0]
                            old_block = rules_text[span.start : span.end_no_eol]
                            if _normalize_ignoring_date(old_block) == _normalize_ignoring_date(managed_block):
                                actions.append(
                                    Action(
                                        "SKIP",
                                        str(rules_dst),
                                        f"{spec.display_name} global {REPO_NAME} block already up-to-date",
                                    )
                                )
                            else:
                                updated = rules_text[: span.start] + managed_block + rules_text[span.end_no_eol :]
                                if not dry_run:
                                    _atomic_write_bytes(rules_dst, updated.encode("utf-8"))
                                actions.append(
                                    Action(
                                        "UPDATE",
                                        str(rules_dst),
                                        f"Updated {spec.display_name} global {REPO_NAME} block in place (preserved all surrounding bytes)",
                                    )
                                )
                        elif len(global_spans) > 1:
                            # Consolidate duplicate historical global blocks cleanly without touching user lines.
                            updated = rules_text
                            for extra_span in reversed(global_spans[1:]):
                                updated = _remove_block_span(updated, extra_span)
                            first = global_spans[0]
                            updated = updated[: first.start] + managed_block + updated[first.end_no_eol :]
                            if not dry_run:
                                _atomic_write_bytes(rules_dst, updated.encode("utf-8"))
                            actions.append(
                                Action(
                                    "UPDATE",
                                    str(rules_dst),
                                    f"Consolidated {len(global_spans)} {REPO_NAME} global blocks into one up-to-date block",
                                )
                            )
                        elif rules_text.strip() == "":
                            if not dry_run:
                                _atomic_write_bytes(rules_dst, (managed_block + "\n").encode("utf-8"))
                            actions.append(
                                Action(
                                    "APPEND",
                                    str(rules_dst),
                                    f"Added managed {REPO_NAME} global block to empty {spec.display_name} rule file",
                                )
                            )
                        else:
                            # Always append one matching separator EOL when the file already ends with EOL,
                            # so uninstall can strip that exact separator without deleting user trailing blank lines.
                            if rules_text.endswith("\r\n"):
                                sep = "\r\n"
                            elif rules_text.endswith("\n"):
                                sep = "\n"
                            else:
                                sep = "\r\n\r\n" if "\r\n" in rules_text else "\n\n"
                            updated = f"{rules_text}{sep}{managed_block}\n"
                            if not dry_run:
                                _atomic_write_bytes(rules_dst, updated.encode("utf-8"))
                            actions.append(
                                Action(
                                    "APPEND",
                                    str(rules_dst),
                                    f"Preserved existing {spec.display_name} global rules and appended managed {REPO_NAME} block ({date_str})",
                                )
                            )

            if skill_dst is not None:
                skill_actions, _ = _sync_skill_file(
                    skill_dst,
                    src_skill_bytes,
                    scope_label=f"global ({spec.display_name})",
                    dry_run=dry_run,
                    with_human_sync=with_human_sync,
                    remove_human_sync=remove_human_sync,
                    force_skill=force_skill,
                    prune_stop_dir=home_resolved / spec.detect_rel_dir,
                )
                actions.extend(skill_actions)
            elif with_human_sync or remove_human_sync:
                actions.append(
                    Action(
                        "SKIP",
                        str(home_resolved / spec.detect_rel_dir),
                        f"{spec.display_name} does not use global SKILL.md folders (skipped skill step)",
                    )
                )

    return actions, selected_specs


def remove_global(
    source_root: Path,
    home_dir: Path,
    *,
    tools: list[str] | None = None,
    dry_run: bool = False,
    force: bool = False,
    actions_out: list[Action] | None = None,
) -> tuple[list[Action], list[GlobalToolSpec]]:
    """Cleanly remove global fl-ai-universal rules, Antigravity plugin, and official global skills."""
    src = source_root.resolve()
    home_resolved = home_dir.resolve()
    if not home_resolved.is_dir():
        raise FileNotFoundError(f"Home directory does not exist: {home_resolved}")

    skill_src = src / "skills" / "human-sync-gate" / "SKILL.md"
    if not skill_src.is_file():
        raise FileNotFoundError(f"Source skill not found: {skill_src}")
    src_skill_bytes = skill_src.read_bytes()

    selected_specs, skip_actions = _detect_global_tools(home_resolved, tools, for_remove=True)
    actions = actions_out if actions_out is not None else []
    actions.extend(skip_actions)
    handoff_cfg_path = get_handoff_config_path(home_resolved) if tools is None else None
    if not selected_specs:
        if handoff_cfg_path is not None and handoff_cfg_path.is_file():
            cfg_path, op = clear_handoff_config(home_resolved, dry_run=dry_run)
            if op == "REMOVE":
                actions.append(
                    Action(
                        "REMOVE",
                        str(cfg_path),
                        "Removed machine-local handoff directory config (preserved any existing handoff files)",
                    )
                )
        return actions, selected_specs

    # Pre-flight validation + strict UTF-8 decoding across ALL selected tools BEFORE any file mutation.
    validated: list[tuple[GlobalToolSpec, Path, Path | None, Path | None, str | None, str | None, list[str]]] = []
    for spec in selected_specs:
        rules_dst = _validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True)
        plugin_json_dst: Path | None = None
        manifest_text: str | None = None
        nested_manifests_found: list[str] = []
        if spec.plugin_rel_dir is not None:
            _validate_rel_path(home_resolved, spec.plugin_rel_dir, boundary_label="home", expect_file=False)
            plugin_json_dst = _validate_rel_path(
                home_resolved, spec.plugin_rel_dir / "plugin.json", boundary_label="home", expect_file=True
            )
            for rel_nested in ANTIGRAVITY_NESTED_MANIFEST_RELS:
                nested_manifest_dst = _validate_rel_path(
                    home_resolved,
                    spec.plugin_rel_dir / rel_nested,
                    boundary_label="home",
                    expect_file=True,
                )
                if nested_manifest_dst.is_file():
                    nested_manifests_found.append(rel_nested.as_posix())
            if plugin_json_dst.is_file():
                manifest_text = _read_utf8_strict(plugin_json_dst, "Antigravity plugin manifest")
        rules_text = (
            _read_utf8_strict(rules_dst, f"{spec.display_name} global rule file")
            if rules_dst.is_file()
            else None
        )
        skill_dst: Path | None = None
        if spec.skill_rel_path is not None:
            skill_dst = _validate_rel_path(home_resolved, spec.skill_rel_path, boundary_label="home", expect_file=True)
        validated.append((spec, rules_dst, plugin_json_dst, skill_dst, rules_text, manifest_text, nested_manifests_found))

    for spec, rules_dst, plugin_json_dst, skill_dst, rules_text, manifest_text, nested_manifests_found in validated:
        if spec.mode == "antigravity_plugin":
            assert spec.plugin_rel_dir is not None and plugin_json_dst is not None
            plugin_dir = home_resolved / spec.plugin_rel_dir
            ownership = _inspect_antigravity_plugin(
                plugin_dir, rules_text, manifest_text, nested_manifest_exists=bool(nested_manifests_found)
            )

            if ownership == "ABSENT":
                actions.append(Action("SKIP", str(plugin_dir), "No Antigravity global fl-ai-universal plugin installed"))
                continue

            if ownership == "UNMANAGED_CONFLICT":
                conflict_files = list(nested_manifests_found) + [
                    name
                    for name, present in (
                        ("plugin.json", manifest_text is not None),
                        ("rules/AGENTS.md", rules_text is not None),
                        ("skills/human-sync-gate/SKILL.md", skill_dst is not None and skill_dst.is_file()),
                    )
                    if present
                ]
                actions.append(
                    Action(
                        "SKIP",
                        str(plugin_dir),
                        f"Antigravity plugin 'fl-ai-universal' is unmanaged (protected even under --force; preserved {', '.join(conflict_files)})",
                    )
                )
                continue

            removed_paths: set[str] = set()
            removed_raw_paths: list[Path] = []
            if skill_dst is not None and skill_dst.is_file():
                skill_actions, skill_was_removed = _sync_skill_file(
                    skill_dst,
                    src_skill_bytes,
                    scope_label="global (Antigravity)",
                    dry_run=dry_run,
                    with_human_sync=False,
                    remove_human_sync=True,
                    force_skill=force,
                    prune_stop_dir=plugin_dir,
                )
                actions.extend(skill_actions)
                if skill_was_removed:
                    removed_paths.add(_norm_path(skill_dst))
                    removed_raw_paths.append(skill_dst)

            if ownership == "MANAGED":
                if rules_text is not None:
                    if not dry_run:
                        rules_dst.unlink()
                        _prune_empty_dirs(rules_dst.parent, plugin_dir)
                    removed_paths.add(_norm_path(rules_dst))
                    removed_raw_paths.append(rules_dst)
                    actions.append(Action("REMOVE", str(rules_dst), "Removed Antigravity global universal rules"))

                if manifest_text is not None:
                    if not dry_run:
                        plugin_json_dst.unlink()
                    removed_paths.add(_norm_path(plugin_json_dst))
                    removed_raw_paths.append(plugin_json_dst)
                    actions.append(Action("REMOVE", str(plugin_json_dst), "Removed Antigravity global plugin manifest"))
            elif not removed_paths:
                actions.append(
                    Action(
                        "SKIP",
                        str(plugin_dir),
                        "No managed Antigravity fl-ai-universal files found inside directory (kept user files untouched)",
                    )
                )
                continue

            if dry_run:
                if _plugin_has_extra_entries_no_follow(plugin_dir, removed_paths, removed_raw_paths):
                    actions.append(
                        Action(
                            "SKIP",
                            str(plugin_dir),
                            "Will keep plugin directory because extra user files or directories remain inside it",
                        )
                    )
            else:
                _prune_empty_dirs(plugin_dir, home_resolved / ".gemini" / "config")
                if plugin_dir.exists():
                    actions.append(
                        Action(
                            "SKIP",
                            str(plugin_dir),
                            "Kept plugin directory because extra user files or directories remain inside it",
                        )
                    )
        else:
            if rules_text is None:
                actions.append(Action("SKIP", str(rules_dst), f"No {spec.display_name} global rule file present"))
            else:
                cleaned, removed_count, parse_err = _strip_managed_block(rules_text, require_global_scope=True)
                if parse_err is not None:
                    actions.append(
                        Action(
                            "SKIP",
                            str(rules_dst),
                            f"Skipped {spec.display_name} global rules to protect user content: {parse_err}",
                        )
                    )
                elif removed_count == 0:
                    actions.append(
                        Action(
                            "SKIP",
                            str(rules_dst),
                            f"No managed global {REPO_NAME} block found in {spec.display_name} global rules (untouched)",
                        )
                    )
                elif cleaned == "":
                    if not dry_run:
                        rules_dst.unlink()
                    actions.append(
                        Action(
                            "REMOVE",
                            str(rules_dst),
                            f"Removed {spec.display_name} global rule file (contained only managed {REPO_NAME} block)",
                        )
                    )
                else:
                    if not dry_run:
                        _atomic_write_bytes(rules_dst, cleaned.encode("utf-8"))
                    suffix = f" ({removed_count} blocks)" if removed_count > 1 else ""
                    actions.append(
                        Action(
                            "UPDATE",
                            str(rules_dst),
                            f"Removed managed {REPO_NAME} block{suffix} from {spec.display_name} global rules (preserved all user content)",
                        )
                    )

            if skill_dst is not None and skill_dst.is_file():
                skill_actions, _ = _sync_skill_file(
                    skill_dst,
                    src_skill_bytes,
                    scope_label=f"global ({spec.display_name})",
                    dry_run=dry_run,
                    with_human_sync=False,
                    remove_human_sync=True,
                    force_skill=force,
                    prune_stop_dir=home_resolved / spec.detect_rel_dir,
                )
                actions.extend(skill_actions)

    if handoff_cfg_path is not None and handoff_cfg_path.is_file():
        cfg_path, op = clear_handoff_config(home_resolved, dry_run=dry_run)
        if op == "REMOVE":
            actions.append(
                Action(
                    "REMOVE",
                    str(cfg_path),
                    "Removed machine-local handoff directory config (preserved any existing handoff files)",
                )
            )

    return actions, selected_specs


def format_global_hints(
    selected_specs: list[GlobalToolSpec],
    *,
    is_remove: bool,
    dry_run: bool,
    actions: list[Action] | None = None,
) -> list[str]:
    hints: list[str] = []
    if not selected_specs:
        if is_remove:
            hints.append(
                "[GLOBAL-DETECT=NONE] 未在本机检测到已安装的全局配置目录（Antigravity / Codex / Claude Code / Gemini CLI），无需卸载。"
            )
        else:
            hints.append(
                "[GLOBAL-DETECT=NONE] 未在本机检测到支持自动全局配置的目录（Antigravity / Codex / Claude Code / Gemini CLI）。"
                "请用大白话告知用户：当前工具建议直接走「仅当前项目按需接入」（--target），或手工将极简 6 条规则粘贴到当前 AI 工具的全局规则设置中。"
            )
        return hints

    names = ", ".join(f"{s.display_name} ({s.tool_id})" for s in selected_specs)
    hints.append(f"[GLOBAL-DETECT=OK] 已探测到本机 AI 工具：{names}")
    action_list = actions or []
    conflict_skips = [
        a
        for a in action_list
        if a.op == "SKIP"
        and any(
            kw in a.detail.lower()
            for kw in ("unmanaged", "protect user content", "unclosed", "nested", "unmatched")
        )
    ]
    if conflict_skips:
        hints.append(
            f"[GLOBAL-WARN] 有 {len(conflict_skips)} 处检测到未托管冲突或损坏标记，已保护原文件未修改；请据实告知用户以上 [SKIP] 原因，勿宣称全部已生效。"
        )

    if is_remove:
        if dry_run:
            hints.append("[GLOBAL-TIP] 确认后去掉 --dry-run 执行，即可干净卸载全局规则与官方全局小助手（不会伤及用户原有规则）。")
        else:
            hints.append("[GLOBAL-TIP] 已完成全局卸载；如需改回按需模式，仅在需要的项目里执行 --target 即可。")
    else:
        antigravity_active = any(s.tool_id == "antigravity" for s in selected_specs) and any(
            (
                a.op in ("CREATE", "UPDATE")
                or (a.op == "SKIP" and "already up-to-date" in a.detail)
            )
            and "fl-ai-universal" in a.path.replace("\\", "/")
            and ".gemini/config/plugins" in a.path.replace("\\", "/")
            for a in action_list
        )
        if antigravity_active:
            hints.append(
                "[GLOBAL-ANTIGRAVITY] Antigravity 全局配置以独立插件安装（~/.gemini/config/plugins/fl-ai-universal），"
                "下次对话自动生效，也可在 Antigravity 插件列表中随时开关，或执行 --remove-global 一键彻底卸载。"
            )
        if dry_run:
            hints.append(
                "[GLOBAL-TIP] 全局模式默认只装 6 条极简底线（不装小助手）；如需顺手在全局注册防黑盒复习小助手请加 --with-human-sync，"
                "日后随时可用 --remove-global 一键干净卸载。"
            )
    return hints


def format_handoff_hints(
    home_dir: Path,
    *,
    handoff_dir_arg: str | None = None,
    clear_handoff_dir: bool = False,
    is_remove_global: bool = False,
    is_skill_uninstall: bool = False,
    dry_run: bool = False,
    actions: list[Action] | None = None,
    synced_specs: list[GlobalToolSpec] | None = None,
) -> list[str]:
    hints: list[str] = []
    action_list = actions or []
    if is_remove_global:
        removed_cfg = any(
            a.op == "REMOVE" and "handoff.json" in a.path.replace("\\", "/")
            for a in action_list
        )
        if removed_cfg:
            verb = "将一并清除" if dry_run else "已一并清除"
            hints.append(
                f"[HANDOFF=REMOVE] 本机跨模型交接目录配置{verb}（绝不删除你原有的交接文件夹与历史文档）。"
            )
        return hints

    if is_skill_uninstall:
        return hints

    if synced_specs:
        names = ", ".join(f"{s.display_name} ({s.tool_id})" for s in synced_specs)
        verb = "将同步刷新" if dry_run else "已同步刷新"
        hints.append(f"[HANDOFF-SYNC] {verb}本机已安装的全局规则（仅更新交接路径，不新装未启用工具）：{names}")

    if clear_handoff_dir:
        if dry_run:
            hints.append(
                "[HANDOFF=PREVIEW-CLEAR] 确认去掉 --dry-run 后，将清除本机交接目录配置并同步清理已装全局规则中的交接路径（绝不删除你的历史交接文件夹与文档）。"
            )
        else:
            hints.append(
                "[HANDOFF=CLEARED] 已清除本机交接目录配置（历史交接文件夹与文档完整保留；日后随时可用 --handoff-dir <目录或default> 重新开启）。"
            )
        return hints

    if handoff_dir_arg is not None:
        resolved_label = handoff_dir_arg
        for a in action_list:
            if "handoff.json" in a.path.replace("\\", "/") and "(" in a.detail and ")" in a.detail:
                resolved_label = a.detail.rsplit("(", 1)[-1].rstrip(")")
                break
        if dry_run:
            hints.append(
                f"[HANDOFF=PREVIEW] 确认去掉 --dry-run 后，将启用本机跨模型文件交接目录：{resolved_label}"
                "（仅保存于 ~/.config/fl-ai-universal/handoff.json，绝不写入项目仓 Git；日后随时可用 --handoff-dir 修改或 --clear-handoff-dir 取消）。"
            )
        else:
            hints.append(
                f"[HANDOFF=CONFIGURED] 本机跨模型文件交接目录已生效：{resolved_label}"
                "（日后随时可用 --handoff-dir <新路径> 修改，或 --clear-handoff-dir 取消，绝不删历史交接文档）。"
            )
        return hints

    try:
        configured = load_handoff_config(home_dir)
    except (ValueError, OSError) as exc:
        hints.append(
            f"[HANDOFF=ERROR] 检测到本机交接配置文件异常（{exc}）；可用 --handoff-dir <目录> 重建或 --clear-handoff-dir 清除。"
        )
        return hints

    if configured is not None:
        hints.append(
            f"[HANDOFF=CONFIGURED] 本机跨模型文件交接目录已配置：{configured.as_posix()}"
            "（日后随时可用 --handoff-dir <新路径> 修改，或 --clear-handoff-dir 取消）。"
        )
    else:
        hints.append(
            f"[HANDOFF=UNCONFIGURED] 可选功能未开启：本机尚未配置跨模型文件交接目录。"
            f"首次拉取/配置时请用 1 句大白话询问用户是否开启（默认建议 ~/{DEFAULT_HANDOFF_DIR_NAME}，也可自定义如 D:/ai-handoff；"
            "不需要可直接跳过、零额外开销，日后随时对 AI 说「帮我补配交接目录」或执行 --handoff-dir <目录或default> 即可补开）。"
        )
    return hints


def _normalize_ignoring_date(text: str) -> str:
    return DATE_STRIP_RE.sub("YYYY-MM-DD", text.replace("\r\n", "\n").strip())


def _find_legacy_popup_lines(raw_text: str) -> tuple[list[int], list[int]]:
    """Return (exact_match_line_numbers, keyword_only_line_numbers), 1-based."""
    exact_lines: list[int] = []
    keyword_lines: list[int] = []
    for idx, line in enumerate(raw_text.splitlines(keepends=False), start=1):
        if line == LEGACY_POPUP_RULE_LINE:
            exact_lines.append(idx)
        elif any(kw in line for kw in LEGACY_POPUP_KEYWORDS):
            keyword_lines.append(idx)
    return exact_lines, keyword_lines


def _remove_exact_legacy_popup_lines(raw_text: str) -> tuple[str, int]:
    """Remove ONLY lines matching exact LEGACY_POPUP_RULE_LINE while preserving all other bytes/EOLs."""
    chunks = raw_text.splitlines(keepends=True)
    kept: list[str] = []
    removed = 0
    for chunk in chunks:
        stripped = chunk.rstrip("\r\n")
        if stripped == LEGACY_POPUP_RULE_LINE:
            removed += 1
            continue
        kept.append(chunk)
    return "".join(kept), removed


def _classify_existing_skill(skill_dst: Path, current_src_bytes: bytes) -> str:
    """Return 'CURRENT' | 'PREVIOUS' | 'LEGACY' | 'CUSTOM' based on LF-normalized SHA-256."""
    dst_hash = _lf_sha256(skill_dst.read_bytes())
    if dst_hash == _lf_sha256(current_src_bytes):
        return "CURRENT"
    if dst_hash in KNOWN_PREVIOUS_SKILL_HASHES:
        return "PREVIOUS"
    if dst_hash in KNOWN_LEGACY_SKILL_HASHES:
        return "LEGACY"
    return "CUSTOM"


def setup_project(
    source_root: Path,
    target_root: Path,
    *,
    dry_run: bool = False,
    portable: bool = False,
    exclude_local_git: bool = False,
    with_human_sync: bool = False,
    remove_human_sync: bool = False,
    migrate_legacy: bool = False,
    skip_agents: bool = False,
    force: bool = False,
    stamp: str | None = None,
    probe: GitProbeResult | None = None,
    handoff_dir: str | None = None,
    clear_handoff_dir: bool = False,
    home_dir: Path | None = None,
) -> tuple[list[Action], GitProbeResult]:
    if with_human_sync and remove_human_sync:
        raise ValueError("--with-human-sync and --remove-human-sync are mutually exclusive.")
    if remove_human_sync and migrate_legacy:
        raise ValueError("--remove-human-sync and --migrate-legacy are mutually exclusive; run them separately.")
    if handoff_dir is not None and clear_handoff_dir:
        raise ValueError("--handoff-dir and --clear-handoff-dir are mutually exclusive.")

    src = source_root.resolve()
    dst = target_root.resolve()

    if _norm_path(dst) == _norm_path(src):
        raise ValueError(
            f"Refusing to install into {REPO_NAME} itself ({src}); pass another project directory via --target."
        )
    if not dst.is_dir():
        raise FileNotFoundError(f"Target project directory does not exist: {dst}")

    date_str = stamp or date.today().isoformat()
    source_ref = f"<{REPO_NAME}>" if portable else src.as_posix()
    actions: list[Action] = []

    has_handoff_mutation = handoff_dir is not None or clear_handoff_dir
    effective_home: Path | None = None
    validated_handoff: Path | None = None
    if has_handoff_mutation:
        effective_home = (home_dir if home_dir is not None else Path.home()).resolve()
        if not effective_home.is_dir():
            raise FileNotFoundError(f"Home directory does not exist: {effective_home}")
        validated_handoff = _resolve_handoff_preflight(
            src,
            effective_home,
            handoff_dir=handoff_dir,
            clear_handoff_dir=clear_handoff_dir,
            target_repo_root=dst,
        )

    # --remove-human-sync is a pure skill uninstall: never create/append/update/inspect AGENTS.md.
    effective_skip_agents = skip_agents or remove_human_sync

    # Pre-flight project-boundary validation before any read/write/unlink side effects.
    if not effective_skip_agents:
        agents_dst = _validate_project_rel_path(dst, Path("AGENTS.md"), expect_file=True)
    else:
        agents_dst = dst / "AGENTS.md"

    skill_boundary_error: str | None = None
    try:
        skill_dst = _validate_project_rel_path(dst, SKILL_REL_DIR / "SKILL.md", expect_file=True)
    except ValueError as exc:
        if with_human_sync or remove_human_sync:
            raise
        skill_dst = dst / SKILL_REL_DIR / "SKILL.md"
        skill_boundary_error = str(exc)

    # Scope --force strictly to the explicitly selected operation so forcing a skill action
    # never overwrites a customized AGENTS.md (and vice versa).
    force_skill = force and (with_human_sync or remove_human_sync)
    force_agents = force and not (with_human_sync or remove_human_sync) and not migrate_legacy and not effective_skip_agents

    git_probe = probe if probe is not None else probe_git_repo(dst)
    is_repo_root = (
        git_probe.status == "OK"
        and git_probe.repo_root is not None
        and _norm_path(git_probe.repo_root) == _norm_path(dst)
    )

    agents_existed_before = False if effective_skip_agents else agents_dst.is_file()

    # 1. AGENTS.md (create if missing; append/update delimited block or migrate legacy popup rule safely)
    if not effective_skip_agents:
        agents_src = src / "AGENTS.md"
        if not agents_src.is_file():
            raise FileNotFoundError(f"Source AGENTS.md not found: {agents_src}")
        template_text = agents_src.read_text(encoding="utf-8")

        if not agents_existed_before:
            new_content = build_full_agents_content(template_text, source_ref, date_str)
            if not dry_run:
                _atomic_write_bytes(agents_dst, new_content.encode("utf-8"))
            actions.append(
                Action("CREATE", str(agents_dst), f"Copied universal AGENTS.md (source ref: {source_ref})")
            )
        else:
            # Read raw bytes / UTF-8 without newline translation so mixed LF/CRLF outside managed edits stay exact.
            existing = agents_dst.read_bytes().decode("utf-8")
            if FULL_MARKER_PREFIX in existing:
                exact_lines, kw_lines = _find_legacy_popup_lines(existing)
                if exact_lines or kw_lines:
                    if migrate_legacy:
                        if exact_lines:
                            migrated, removed_cnt = _remove_exact_legacy_popup_lines(existing)
                            if not dry_run:
                                _atomic_write_bytes(agents_dst, migrated.encode("utf-8"))
                            extra = (
                                f" (keyword-only customized line(s) {kw_lines} kept untouched)"
                                if kw_lines
                                else ""
                            )
                            actions.append(
                                Action(
                                    "MIGRATE",
                                    str(agents_dst),
                                    f"Removed {removed_cnt} exact legacy popup rule line(s) {exact_lines}; preserved all other bytes{extra}",
                                )
                            )
                        else:
                            actions.append(
                                Action(
                                    "SKIP",
                                    str(agents_dst),
                                    f"Legacy popup keyword found on customized line(s) {kw_lines}; not auto-removed to protect user edits",
                                )
                            )
                    else:
                        all_hits = sorted(set(exact_lines + kw_lines))
                        actions.append(
                            Action(
                                "MIGRATE-NEEDED",
                                str(agents_dst),
                                f"Detected legacy mandatory popup rule on line(s) {all_hits}; confirm and re-run with --migrate-legacy to remove exact legacy line without touching custom rules",
                            )
                        )
                elif force_agents:
                    new_content = build_full_agents_content(template_text, source_ref, date_str)
                    if _normalize_ignoring_date(existing) != _normalize_ignoring_date(new_content):
                        if not dry_run:
                            _atomic_write_bytes(agents_dst, new_content.encode("utf-8"))
                        actions.append(Action("UPDATE", str(agents_dst), "Refreshed full fl-ai-universal AGENTS.md (--force)"))
                    else:
                        actions.append(Action("SKIP", str(agents_dst), "Already initialized from fl-ai-universal"))
                else:
                    actions.append(Action("SKIP", str(agents_dst), "Already initialized from fl-ai-universal"))
            else:
                proj_spans, proj_parse_err = _parse_managed_blocks(existing)
                if proj_parse_err is not None:
                    actions.append(
                        Action(
                            "SKIP",
                            str(agents_dst),
                            f"Skipped AGENTS.md to protect user content: {proj_parse_err}",
                        )
                    )
                elif proj_spans:
                    block = build_append_agents_block(source_ref, date_str)
                    span = proj_spans[0]
                    old_block = existing[span.start : span.end_no_eol]
                    if len(proj_spans) == 1 and _normalize_ignoring_date(old_block) == _normalize_ignoring_date(block):
                        actions.append(Action("SKIP", str(agents_dst), "Existing fl-ai-universal appended block is up-to-date"))
                    else:
                        updated = existing
                        for extra_span in reversed(proj_spans[1:]):
                            updated = _remove_block_span(updated, extra_span)
                        updated = updated[: span.start] + block + updated[span.end_no_eol :]
                        if not dry_run:
                            _atomic_write_bytes(agents_dst, updated.encode("utf-8"))
                        actions.append(
                            Action(
                                "UPDATE",
                                str(agents_dst),
                                "Updated managed fl-ai-universal block in place (preserved all surrounding bytes)",
                            )
                        )
                else:
                    block = build_append_agents_block(source_ref, date_str)
                    if existing == "" or existing.endswith("\n\n") or existing.endswith("\r\n\r\n"):
                        sep = ""
                    elif existing.endswith("\r\n"):
                        sep = "\r\n"
                    elif existing.endswith("\n"):
                        sep = "\n"
                    else:
                        sep = "\r\n\r\n" if "\r\n" in existing else "\n\n"
                    updated = f"{existing}{sep}{block}\n"
                    if not dry_run:
                        _atomic_write_bytes(agents_dst, updated.encode("utf-8"))
                    actions.append(
                        Action(
                            "APPEND",
                            str(agents_dst),
                            f"Preserved existing AGENTS.md and appended dated {REPO_NAME} section ({date_str})",
                        )
                    )

    # 2. Optional project-local Skill (.agents/skills/human-sync-gate/SKILL.md)
    skill_src = src / "skills" / "human-sync-gate" / "SKILL.md"
    if not skill_src.is_file():
        raise FileNotFoundError(f"Source skill not found: {skill_src}")
    src_skill_bytes = skill_src.read_bytes()
    skill_exists = False if skill_boundary_error is not None else skill_dst.is_file()
    skill_removed = False

    if skill_boundary_error is not None:
        actions.append(Action("SKIP", str(skill_dst), f"Skipped skill inspection: {skill_boundary_error}"))
    elif with_human_sync:
        if not skill_exists:
            if not dry_run:
                _atomic_write_bytes(skill_dst, src_skill_bytes)
            actions.append(
                Action("CREATE", str(skill_dst), "Installed opt-in project-local human-sync-gate skill (non-blocking)")
            )
        else:
            kind = _classify_existing_skill(skill_dst, src_skill_bytes)
            if kind == "CURRENT":
                actions.append(Action("SKIP", str(skill_dst), "Project-local human-sync-gate skill already up-to-date"))
            elif kind in ("PREVIOUS", "LEGACY"):
                if not dry_run:
                    _atomic_write_bytes(skill_dst, src_skill_bytes)
                detail = (
                    "Upgraded previous official non-blocking project-local human-sync-gate skill"
                    if kind == "PREVIOUS"
                    else "Upgraded legacy official human-sync-gate skill to non-blocking version"
                )
                actions.append(Action("UPDATE", str(skill_dst), detail))
            elif force_skill:
                if not dry_run:
                    _atomic_write_bytes(skill_dst, src_skill_bytes)
                actions.append(Action("UPDATE", str(skill_dst), "Overwrote customized human-sync-gate skill (--force)"))
            else:
                actions.append(
                    Action(
                        "SKIP",
                        str(skill_dst),
                        "Customized human-sync-gate skill differs from official versions (kept untouched; pass --force to overwrite)",
                    )
                )
    elif remove_human_sync:
        if not skill_exists:
            actions.append(Action("SKIP", str(skill_dst), "No project-local human-sync-gate skill installed"))
        else:
            kind = _classify_existing_skill(skill_dst, src_skill_bytes)
            official_skill = kind in ("CURRENT", "PREVIOUS", "LEGACY")
            if official_skill or force_skill:
                if not dry_run:
                    skill_dst.unlink()
                    try:
                        skill_dst.parent.rmdir()
                    except OSError:
                        pass
                skill_removed = True
                reason = (
                    f"Removed official ({kind.lower()}) human-sync-gate skill from target project"
                    if official_skill
                    else "Removed customized human-sync-gate skill (--force)"
                )
                actions.append(Action("REMOVE", str(skill_dst), reason))
            else:
                actions.append(
                    Action(
                        "SKIP",
                        str(skill_dst),
                        "Customized human-sync-gate skill protected (pass --force to remove)",
                    )
                )
    elif skill_exists:
        # Default run does not install/delete skills, but transparently surfaces any installed legacy/existing skill.
        kind = _classify_existing_skill(skill_dst, src_skill_bytes)
        if kind == "PREVIOUS":
            actions.append(
                Action(
                    "PREVIOUS-FOUND",
                    str(skill_dst),
                    "Previous official non-blocking project-local human-sync-gate skill is installed; pass --with-human-sync to upgrade or --remove-human-sync to uninstall",
                )
            )
        elif kind == "LEGACY":
            actions.append(
                Action(
                    "LEGACY-FOUND",
                    str(skill_dst),
                    "Detected legacy official auto-popup human-sync-gate skill; pass --remove-human-sync to uninstall or --with-human-sync to upgrade to non-blocking version",
                )
            )
        elif kind == "CURRENT":
            actions.append(
                Action(
                    "LEGACY-FOUND",
                    str(skill_dst),
                    "Project-local human-sync-gate skill is already installed (non-blocking version); pass --remove-human-sync to uninstall if unwanted",
                )
            )
        else:
            actions.append(
                Action(
                    "LEGACY-FOUND",
                    str(skill_dst),
                    "Detected customized project-local human-sync-gate skill (untouched; review manually or pass --with-human-sync/--remove-human-sync with --force)",
                )
            )

    # 3. Optional local-only git exclude (via shared probe; ONLY when target == repo_root)
    if exclude_local_git:
        if git_probe.status == "UNREADABLE":
            actions.append(
                Action(
                    "SKIP",
                    str(dst / ".git/info/exclude"),
                    f"Skipped writing exclude: Git repository is unreadable ({git_probe.reason})",
                )
            )
        elif git_probe.status != "OK" or git_probe.info_exclude is None:
            actions.append(
                Action("SKIP", str(dst / ".git/info/exclude"), f"Target is not a usable Git repository ({git_probe.status})")
            )
        elif not is_repo_root:
            actions.append(
                Action(
                    "SKIP",
                    str(git_probe.info_exclude),
                    f"Target is a subdirectory of parent Git repo ({git_probe.repo_root}); skipped modifying parent repo info/exclude",
                )
            )
        else:
            exclude_file = git_probe.info_exclude
            desired_entries: list[str] = []
            if not effective_skip_agents and not agents_existed_before:
                desired_entries.append("AGENTS.md")
            skill_will_exist = with_human_sync or (skill_exists and not skill_removed)
            if skill_will_exist:
                desired_entries.append(SKILL_REL_DIR.as_posix() + "/")

            existing_bytes = exclude_file.read_bytes() if exclude_file.is_file() else b""
            existing_text = existing_bytes.decode("utf-8", errors="replace")
            existing_lines = {ln.strip() for ln in existing_text.splitlines()}
            missing = [entry for entry in desired_entries if entry not in existing_lines]

            if not missing:
                actions.append(Action("SKIP", str(exclude_file), "Local git exclude entries already present"))
            else:
                header = f"# {REPO_NAME} local setup ({date_str})"
                addition = "\n".join([header, *missing]) + "\n"
                sep = "" if (not existing_text or existing_text.endswith("\n")) else "\n"
                new_text = f"{existing_text}{sep}{addition}"
                if not dry_run:
                    _atomic_write_bytes(exclude_file, new_text.encode("utf-8"))
                actions.append(
                    Action(
                        "APPEND",
                        str(exclude_file),
                        f"Added local-only git exclude entries ({', '.join(missing)}) without touching .gitignore",
                    )
                )

    if has_handoff_mutation and effective_home is not None:
        actions.extend(
            _apply_handoff_config(
                effective_home,
                validated_handoff=validated_handoff,
                set_handoff=handoff_dir is not None,
                clear_handoff_dir=clear_handoff_dir,
                dry_run=dry_run,
            )
        )

    return actions, git_probe


def format_env_hints(dst: Path, git_probe: GitProbeResult, exclude_local_git: bool) -> list[str]:
    hints: list[str] = []
    if git_probe.status == "OK" and git_probe.repo_root is not None:
        if _norm_path(git_probe.repo_root) != _norm_path(dst):
            hints.append(
                f"[VCS=OK-SUBDIR] 当前目录位于父级 Git 仓库 ({git_probe.repo_root}) 内；已自动跳过修改父仓 info/exclude。"
            )
        elif not exclude_local_git:
            hints.append(
                "[VCS=OK] Tip: 若目标项目是多人协作 Git 仓且不想把本地 AI 配置提交到远端，可附加 --exclude-local-git"
                "（仅写入本机 info/exclude，绝不改动团队 .gitignore）。"
            )
    elif git_probe.status == "NOT_A_REPO":
        hints.append(
            "[VCS=NOT_A_REPO] 给 AI 的白话提示（勿直接甩 Git 命令给小白用户）：当前文件夹尚未开启本地版本备份（时光机）。"
            "请用大白话询问用户是否需要开启本地备份（开了后 AI 改废文件可 1 秒还原，也能精确看到改了哪几行，仅存本机不上传网络）；"
            "绝不擅自 git init，且若用户同意开启，必须等首次 commit 实际保存成功后，才告知用户“已有可恢复版本”。"
            "若用户不需要，safe_diff.py 会自动按只读目录清单安全运行。"
        )
    elif git_probe.status == "NO_GIT_CLI":
        hints.append(
            "[VCS=NO_GIT_CLI] 给 AI 的白话提示：本机未安装 Git，请勿用 Git 术语吓唬用户；"
            "直接告知已启用纯文件夹安全预览模式（12 KB 预算防爆上下文，仅不含逐行 diff 与一键回退）。"
        )
    elif git_probe.status == "UNREADABLE":
        hints.append(
            f"[VCS=UNREADABLE] 检测到版本库状态异常或损坏（{git_probe.reason}），已跳过写入 info/exclude。"
            "请提醒用户先核查目录中的 .git 标记，不要误当成普通未建仓目录直接 git init。"
        )
    return hints


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install fl-ai-universal AGENTS.md (project-local by default, or opt-in user-global with clean uninstall)."
    )
    parser.add_argument("--target", default=None, help="Target project directory path (project-local mode)")
    scope_group = parser.add_mutually_exclusive_group()
    scope_group.add_argument(
        "--global",
        dest="global_install",
        action="store_true",
        help="Opt-in: install or update universal rules globally into detected AI tool configs (never creates dirs for uninstalled tools)",
    )
    scope_group.add_argument(
        "--remove-global",
        action="store_true",
        help="Cleanly remove global fl-ai-universal rules, Antigravity plugin, and official global skills without harming user rules",
    )
    parser.add_argument(
        "--global-tools",
        default=None,
        help="Comma-separated global tools (auto, antigravity, codex, claude, gemini); valid only with --global/--remove-global",
    )
    parser.add_argument(
        "--home",
        default=None,
        help="Override home directory for global mode (primarily for testing)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Preview planned actions without writing files")
    parser.add_argument(
        "--portable",
        action="store_true",
        help="Keep '<fl-ai-universal>' placeholder instead of filling in this machine's local repo path",
    )
    parser.add_argument(
        "--exclude-local-git",
        action="store_true",
        help="Add local-only ignore rules into target Git info/exclude (project-local mode only; never modifies shared .gitignore)",
    )
    skill_group = parser.add_mutually_exclusive_group()
    skill_group.add_argument(
        "--with-human-sync",
        action="store_true",
        help="Opt-in: install or upgrade non-blocking human-sync-gate skill (project-local or --global)",
    )
    skill_group.add_argument(
        "--remove-human-sync",
        action="store_true",
        help="Remove ONLY the human-sync-gate skill; never creates/updates rules (mutually exclusive with --migrate-legacy)",
    )
    parser.add_argument(
        "--migrate-legacy",
        action="store_true",
        help="Remove ONLY the exact legacy mandatory popup rule line from a full fl-ai-universal AGENTS.md (project-local mode only)",
    )
    parser.add_argument("--skip-agents", action="store_true", help="Skip creating/appending AGENTS.md / global rules")
    handoff_group = parser.add_mutually_exclusive_group()
    handoff_group.add_argument(
        "--handoff-dir",
        default=None,
        help="Opt-in: configure machine-local out-of-repo multi-agent handoff directory (path or 'default' for ~/.fl-ai-handoff); can run standalone, with --global, or with --target",
    )
    handoff_group.add_argument(
        "--clear-handoff-dir",
        action="store_true",
        help="Clear machine-local handoff directory config and strip handoff note from managed global rules (never deletes your handoff files)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force only the explicitly selected operation (customized skill under --with/--remove-human-sync, unmanaged plugin/full AGENTS.md refresh when used alone)",
    )
    parser.add_argument("--date", dest="stamp", default=None, help="Override YYYY-MM-DD date stamp (for testing)")
    args = parser.parse_args(argv)

    source_root = Path(__file__).resolve().parent.parent
    is_global_mode = bool(args.global_install or args.remove_global)
    has_handoff_action = args.handoff_dir is not None or args.clear_handoff_dir

    if args.remove_human_sync and has_handoff_action:
        print("[ERROR] --remove-human-sync cannot be combined with --handoff-dir or --clear-handoff-dir.", file=sys.stderr)
        return 2

    if is_global_mode:
        if args.target is not None:
            print("[ERROR] --target cannot be combined with --global or --remove-global; run project and global operations separately.", file=sys.stderr)
            return 2
        if args.exclude_local_git or args.migrate_legacy:
            print("[ERROR] --exclude-local-git and --migrate-legacy are project-local options and cannot be used with --global/--remove-global.", file=sys.stderr)
            return 2
        if args.remove_global and (args.with_human_sync or args.remove_human_sync or args.skip_agents or args.portable or has_handoff_action):
            print("[ERROR] --remove-global cannot be combined with --with-human-sync, --remove-human-sync, --skip-agents, --portable, --handoff-dir, or --clear-handoff-dir.", file=sys.stderr)
            return 2

        home_dir = Path(args.home) if args.home is not None else Path.home()
        prefix = "[DRY-RUN] " if args.dry_run else ""
        partial_actions: list[Action] = []
        try:
            requested_tools = _parse_global_tools_arg(args.global_tools)
            if args.remove_global:
                actions, selected_specs = remove_global(
                    source_root,
                    home_dir,
                    tools=requested_tools,
                    dry_run=args.dry_run,
                    force=args.force,
                    actions_out=partial_actions,
                )
            else:
                actions, selected_specs = setup_global(
                    source_root,
                    home_dir,
                    tools=requested_tools,
                    dry_run=args.dry_run,
                    portable=args.portable,
                    with_human_sync=args.with_human_sync,
                    remove_human_sync=args.remove_human_sync,
                    skip_agents=args.skip_agents,
                    force=args.force,
                    stamp=args.stamp,
                    handoff_dir=args.handoff_dir,
                    clear_handoff_dir=args.clear_handoff_dir,
                    actions_out=partial_actions,
                )
        except (ValueError, FileNotFoundError, OSError) as exc:
            for act in partial_actions:
                print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2

        for act in actions:
            print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
        for hint in format_global_hints(selected_specs, is_remove=args.remove_global, dry_run=args.dry_run, actions=actions):
            print(hint)
        for hint in format_handoff_hints(
            home_dir,
            handoff_dir_arg=args.handoff_dir,
            clear_handoff_dir=args.clear_handoff_dir,
            is_remove_global=args.remove_global,
            is_skill_uninstall=args.remove_human_sync,
            dry_run=args.dry_run,
            actions=actions,
        ):
            print(hint)
        return 0

    # Standalone handoff config mode (late opt-in, path update, or clear without re-running global/project wizard)
    if not args.target and has_handoff_action:
        if args.global_tools is not None:
            print("[ERROR] --global-tools requires --global or --remove-global.", file=sys.stderr)
            return 2
        if args.exclude_local_git or args.migrate_legacy or args.with_human_sync or args.skip_agents or args.force:
            print("[ERROR] Standalone --handoff-dir/--clear-handoff-dir only accepts --dry-run, --portable, --home, and --date.", file=sys.stderr)
            return 2

        home_dir = Path(args.home) if args.home is not None else Path.home()
        prefix = "[DRY-RUN] " if args.dry_run else ""
        try:
            actions, _, synced_specs = configure_handoff_standalone(
                source_root,
                home_dir,
                handoff_dir=args.handoff_dir,
                clear_handoff_dir=args.clear_handoff_dir,
                dry_run=args.dry_run,
                portable=args.portable,
                stamp=args.stamp,
            )
        except (ValueError, FileNotFoundError, OSError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2

        for act in actions:
            print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
        for hint in format_handoff_hints(
            home_dir,
            handoff_dir_arg=args.handoff_dir,
            clear_handoff_dir=args.clear_handoff_dir,
            dry_run=args.dry_run,
            actions=actions,
            synced_specs=synced_specs,
        ):
            print(hint)
        return 0

    # Project-local mode
    if args.global_tools is not None:
        print("[ERROR] --global-tools requires --global or --remove-global.", file=sys.stderr)
        return 2
    if args.home is not None and not has_handoff_action:
        print("[ERROR] --home requires --global, --remove-global, --handoff-dir, or --clear-handoff-dir.", file=sys.stderr)
        return 2
    if not args.target:
        print("[ERROR] --target is required unless --global, --remove-global, --handoff-dir, or --clear-handoff-dir is specified.", file=sys.stderr)
        return 2

    target_root = Path(args.target)
    home_dir = Path(args.home) if args.home is not None else Path.home()

    try:
        actions, git_probe = setup_project(
            source_root,
            target_root,
            dry_run=args.dry_run,
            portable=args.portable,
            exclude_local_git=args.exclude_local_git,
            with_human_sync=args.with_human_sync,
            remove_human_sync=args.remove_human_sync,
            migrate_legacy=args.migrate_legacy,
            skip_agents=args.skip_agents,
            force=args.force,
            stamp=args.stamp,
            handoff_dir=args.handoff_dir,
            clear_handoff_dir=args.clear_handoff_dir,
            home_dir=home_dir if has_handoff_action else None,
        )
    except (ValueError, FileNotFoundError, OSError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    prefix = "[DRY-RUN] " if args.dry_run else ""
    for act in actions:
        print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
    for hint in format_env_hints(target_root.resolve(), git_probe, args.exclude_local_git):
        print(hint)
    for hint in format_handoff_hints(
        home_dir,
        handoff_dir_arg=args.handoff_dir,
        clear_handoff_dir=args.clear_handoff_dir,
        is_skill_uninstall=args.remove_human_sync,
        dry_run=args.dry_run,
        actions=actions,
    ):
        print(hint)
    return 0


if __name__ == "__main__":
    sys.exit(main())
