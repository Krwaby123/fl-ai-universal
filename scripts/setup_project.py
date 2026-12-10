#!/usr/bin/env python3
"""Zero-dependency project-local bootstrapper for fl-ai-universal.

Installs fl-ai-universal into a target project directory ON DEMAND without
polluting global user configs (~/.agents, ~/.codex, etc.):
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
     - Detects existing legacy official copies (LF & CRLF normalized SHA-256)
       and reports [LEGACY-FOUND] on default runs, smoothly upgrades under
       --with-human-sync, or removes under --remove-human-sync (protecting
       user-modified skills unless --force).
  3. Shared Git repo probe (via safe_diff.probe_git_repo):
     - Correctly handles normal repos, linked worktrees (--git-path info/exclude),
       parent-repo subdirectories (never mutates parent info/exclude), broken
       .git markers / broken-repo subdirectories (UNREADABLE), and non-Git dirs
       with plain-language AI onboarding hints (never runs `git init` silently).
"""
from __future__ import annotations

import argparse
import hashlib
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
MANAGED_BLOCK_RE = re.compile(
    r"<!--\s*fl-ai-universal:start\b[^\n]*-->.*?<!--\s*fl-ai-universal:end\s*-->",
    re.DOTALL,
)
DATE_STRIP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")

# Exact legacy mandatory popup rule line from earlier fl-ai-universal AGENTS.md.
LEGACY_POPUP_RULE_LINE = (
    "6. **人脑防黑盒双路口（零额外复盘）**：非微小改动开工前，先用 ≤30 行纯人话给负责人拍板"
    "「核心数据结构/状态流转/3 条底线」（零代码类名）并用选择题确认 1～2 个契约点；"
    "任务收尾交测/封单前，严禁写长篇总结，直接弹出 1～2 道一键点选防盲区场景题（答错 2 句纠偏）并自动刷新项目速记卡。"
)
LEGACY_POPUP_KEYWORDS = ("人脑防黑盒双路口", "弹出 1～2 道")

# Official LF-normalized SHA-256 of the previous mandatory-popup SKILL.md.
LEGACY_SKILL_LF_SHA256 = "1320f315ab7a27729cc304e61cfadf13f6223408586f3f1c624de0eec7b8fa9e"
KNOWN_LEGACY_SKILL_HASHES = {LEGACY_SKILL_LF_SHA256}

SKILL_REL_DIR = Path(".agents") / "skills" / "human-sync-gate"


@dataclass
class Action:
    op: str  # CREATE | APPEND | UPDATE | SKIP | REMOVE | MIGRATE-NEEDED | MIGRATE | LEGACY-FOUND
    path: str
    detail: str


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


def _validate_project_rel_path(project_root: Path, rel_path: Path, *, expect_file: bool = True) -> Path:
    """Validate every prefix component stays inside project_root without traversing symlinks/junctions."""
    root_resolved = project_root.resolve()
    parts = rel_path.parts
    for idx in range(len(parts)):
        cur = root_resolved.joinpath(*parts[: idx + 1])
        is_leaf = idx == len(parts) - 1
        try:
            st = os.stat(cur, follow_symlinks=False)
        except FileNotFoundError:
            break
        except OSError as exc:
            raise ValueError(f"Cannot inspect project path {cur}: {exc}") from exc

        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"Refusing to access symlink inside project boundary: {cur}")
        attrs = getattr(st, "st_file_attributes", 0) or 0
        reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
        if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) or reparse_tag in (
            IO_REPARSE_TAG_MOUNT_POINT,
            IO_REPARSE_TAG_SYMLINK,
        ):
            raise ValueError(f"Refusing to access link/junction inside project boundary: {cur}")

        try:
            resolved = cur.resolve()
        except OSError as exc:
            raise ValueError(f"Cannot resolve project path {cur}: {exc}") from exc
        if not _is_within_dir(root_resolved, resolved):
            raise ValueError(
                f"Refusing path escaping project boundary ({root_resolved}): {cur} -> {resolved}"
            )

        if not is_leaf:
            if not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"Expected directory along project path, found non-directory: {cur}")
        elif expect_file and not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Expected regular file at project path, found non-file: {cur}")

    return root_resolved / rel_path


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
    """Return 'CURRENT' | 'LEGACY' | 'CUSTOM' based on LF-normalized SHA-256."""
    dst_hash = _lf_sha256(skill_dst.read_bytes())
    if dst_hash == _lf_sha256(current_src_bytes):
        return "CURRENT"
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
) -> tuple[list[Action], GitProbeResult]:
    if with_human_sync and remove_human_sync:
        raise ValueError("--with-human-sync and --remove-human-sync are mutually exclusive.")
    if remove_human_sync and migrate_legacy:
        raise ValueError("--remove-human-sync and --migrate-legacy are mutually exclusive; run them separately.")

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
            elif MANAGED_BLOCK_RE.search(existing):
                block = build_append_agents_block(source_ref, date_str)
                match = MANAGED_BLOCK_RE.search(existing)
                assert match is not None
                old_block = match.group(0)
                if _normalize_ignoring_date(old_block) == _normalize_ignoring_date(block):
                    actions.append(Action("SKIP", str(agents_dst), "Existing fl-ai-universal appended block is up-to-date"))
                else:
                    updated = existing[: match.start()] + block + existing[match.end() :]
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
            elif kind == "LEGACY":
                if not dry_run:
                    _atomic_write_bytes(skill_dst, src_skill_bytes)
                actions.append(
                    Action(
                        "UPDATE",
                        str(skill_dst),
                        "Upgraded legacy official human-sync-gate skill to non-blocking version",
                    )
                )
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
            if kind in ("CURRENT", "LEGACY") or force_skill:
                if not dry_run:
                    skill_dst.unlink()
                    try:
                        skill_dst.parent.rmdir()
                    except OSError:
                        pass
                skill_removed = True
                reason = (
                    f"Removed official ({kind.lower()}) human-sync-gate skill from target project"
                    if kind in ("CURRENT", "LEGACY")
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
        if kind == "LEGACY":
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
        description="Install fl-ai-universal AGENTS.md (and optionally human-sync-gate skill) into a target project."
    )
    parser.add_argument("--target", required=True, help="Target project directory path")
    parser.add_argument("--dry-run", action="store_true", help="Preview planned actions without writing files")
    parser.add_argument(
        "--portable",
        action="store_true",
        help="Keep '<fl-ai-universal>' placeholder instead of filling in this machine's local repo path",
    )
    parser.add_argument(
        "--exclude-local-git",
        action="store_true",
        help="Add local-only ignore rules into target Git info/exclude (never modifies shared .gitignore)",
    )
    skill_group = parser.add_mutually_exclusive_group()
    skill_group.add_argument(
        "--with-human-sync",
        action="store_true",
        help="Opt-in: install or upgrade project-local non-blocking human-sync-gate skill",
    )
    skill_group.add_argument(
        "--remove-human-sync",
        action="store_true",
        help="Remove ONLY the project-local human-sync-gate skill; never creates/updates AGENTS.md "
        "(mutually exclusive with --migrate-legacy)",
    )
    parser.add_argument(
        "--migrate-legacy",
        action="store_true",
        help="Remove ONLY the exact legacy mandatory popup rule line from a full fl-ai-universal AGENTS.md",
    )
    parser.add_argument("--skip-agents", action="store_true", help="Skip creating/appending AGENTS.md")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force only the explicitly selected operation (customized skill under --with/--remove-human-sync, or full AGENTS.md refresh when used alone)",
    )
    parser.add_argument("--date", dest="stamp", default=None, help="Override YYYY-MM-DD date stamp (for testing)")
    args = parser.parse_args(argv)

    source_root = Path(__file__).resolve().parent.parent
    target_root = Path(args.target)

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
        )
    except (ValueError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    prefix = "[DRY-RUN] " if args.dry_run else ""
    for act in actions:
        print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
    for hint in format_env_hints(target_root.resolve(), git_probe, args.exclude_local_git):
        print(hint)
    return 0


if __name__ == "__main__":
    sys.exit(main())
