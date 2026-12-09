#!/usr/bin/env python3
"""Zero-dependency project-local bootstrapper for fl-ai-universal.

Installs fl-ai-universal into a target project directory ON DEMAND without
polluting global user configs (~/.agents, ~/.codex, etc.):
  1. AGENTS.md:
     - If missing: copies fl-ai-universal/AGENTS.md with local paths filled in.
     - If already exists: NEVER overwrites; appends a clearly delimited block
       (divider + date + repo name + start/end markers) at the bottom.
       Re-running is idempotent and updates only inside the managed markers.
  2. .agents/skills/human-sync-gate/SKILL.md:
     - Installs the human-sync-gate skill locally inside the target project.
  3. Optional --exclude-local-git:
     - Adds local-only ignore rules to .git/info/exclude without touching
       the repository's shared .gitignore.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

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
BLOCK_START_RE = re.compile(r"<!--\s*fl-ai-universal:start\b[^\n]*-->")
BLOCK_END_RE = re.compile(r"<!--\s*fl-ai-universal:end\s*-->")
MANAGED_BLOCK_RE = re.compile(
    r"<!--\s*fl-ai-universal:start\b[^\n]*-->.*?<!--\s*fl-ai-universal:end\s*-->",
    re.DOTALL,
)
DATE_STRIP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


@dataclass
class Action:
    op: str  # CREATE | APPEND | UPDATE | SKIP
    path: str
    detail: str


def build_full_agents_content(template_text: str, source_ref: str, stamp: str) -> str:
    body = template_text.replace("<fl-ai-universal>", source_ref).rstrip("\r\n")
    return f"{body}\n\n<!-- fl-ai-universal:full | source: {REPO_NAME} | date: {stamp} -->\n"


def build_append_agents_block(source_ref: str, stamp: str) -> str:
    return (
        f"<!-- fl-ai-universal:start | source: {REPO_NAME} | date: {stamp} -->\n"
        "---\n\n"
        f"## {REPO_NAME} 接入补充（{stamp} · 来自 {REPO_NAME}）\n\n"
        f"1. **省上下文看改动**：查看当前工作区改动或跨模型复审统一执行 "
        f"`python -X utf8 {source_ref}/scripts/safe_diff.py --repo .`"
        "（只读不碰暂存区、12 KB 硬封顶，防超大文件与噪声爆上下文）。\n"
        f"2. **多模型协同联调（按需读取）**：仅进入多模型评审/编码接力时按需读取 "
        f"`{source_ref}/multi-agent.md`（日常单模型小改不预读）。\n"
        "3. **人脑防黑盒双路口**：非微小改动开工前先给 ≤30 行纯人话契约卡并点选拍板，"
        "封单前弹 1～2 道一键防盲区场景题（详见本项目 `.agents/skills/human-sync-gate/SKILL.md`）。\n"
        "<!-- fl-ai-universal:end -->"
    )


def _normalize_ignoring_date(text: str) -> str:
    return DATE_STRIP_RE.sub("YYYY-MM-DD", text.replace("\r\n", "\n").strip())


def resolve_git_info_exclude(target_root: Path) -> Path | None:
    dot_git = target_root / ".git"
    if dot_git.is_dir():
        return dot_git / "info" / "exclude"
    if dot_git.is_file():
        first = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        if first.lower().startswith("gitdir:"):
            raw_dir = first.split(":", 1)[1].strip()
            git_dir = Path(raw_dir)
            if not git_dir.is_absolute():
                git_dir = (target_root / git_dir).resolve()
            return git_dir / "info" / "exclude"
    return None


def setup_project(
    source_root: Path,
    target_root: Path,
    *,
    dry_run: bool = False,
    portable: bool = False,
    exclude_local_git: bool = False,
    skip_agents: bool = False,
    skip_skill: bool = False,
    force: bool = False,
    stamp: str | None = None,
) -> list[Action]:
    src = source_root.resolve()
    dst = target_root.resolve()

    if dst == src:
        raise ValueError(
            f"Refusing to install into {REPO_NAME} itself ({src}); pass another project directory via --target."
        )
    if not dst.is_dir():
        raise FileNotFoundError(f"Target project directory does not exist: {dst}")

    date_str = stamp or date.today().isoformat()
    source_ref = f"<{REPO_NAME}>" if portable else src.as_posix()
    actions: list[Action] = []

    agents_dst = dst / "AGENTS.md"
    agents_existed_before = agents_dst.is_file()

    # 1. AGENTS.md (create if missing; append clearly marked block if already exists)
    if not skip_agents:
        agents_src = src / "AGENTS.md"
        if not agents_src.is_file():
            raise FileNotFoundError(f"Source AGENTS.md not found: {agents_src}")
        template_text = agents_src.read_text(encoding="utf-8")

        if not agents_existed_before:
            new_content = build_full_agents_content(template_text, source_ref, date_str)
            if not dry_run:
                agents_dst.write_text(new_content, encoding="utf-8")
            actions.append(
                Action("CREATE", str(agents_dst), f"Copied universal AGENTS.md (source ref: {source_ref})")
            )
        else:
            existing = agents_dst.read_text(encoding="utf-8")
            if FULL_MARKER_PREFIX in existing:
                new_content = build_full_agents_content(template_text, source_ref, date_str)
                if force and _normalize_ignoring_date(existing) != _normalize_ignoring_date(new_content):
                    if not dry_run:
                        agents_dst.write_text(new_content, encoding="utf-8")
                    actions.append(Action("UPDATE", str(agents_dst), "Refreshed full fl-ai-universal AGENTS.md (--force)"))
                else:
                    actions.append(Action("SKIP", str(agents_dst), "Already initialized from fl-ai-universal"))
            elif MANAGED_BLOCK_RE.search(existing):
                block = build_append_agents_block(source_ref, date_str)
                old_block = MANAGED_BLOCK_RE.search(existing).group(0)
                if _normalize_ignoring_date(old_block) == _normalize_ignoring_date(block):
                    actions.append(Action("SKIP", str(agents_dst), "Existing fl-ai-universal appended block is up-to-date"))
                else:
                    updated = MANAGED_BLOCK_RE.sub(lambda _: block, existing, count=1)
                    if not dry_run:
                        agents_dst.write_text(updated, encoding="utf-8")
                    actions.append(
                        Action("UPDATE", str(agents_dst), "Updated managed fl-ai-universal block in place (kept user content)")
                    )
            else:
                block = build_append_agents_block(source_ref, date_str)
                sep = "\n\n" if existing.endswith("\n") else "\n\n"
                if existing.endswith("\n\n"):
                    sep = ""
                elif existing.endswith("\n"):
                    sep = "\n"
                elif existing == "":
                    sep = ""
                updated = f"{existing}{sep}{block}\n"
                if not dry_run:
                    agents_dst.write_text(updated, encoding="utf-8")
                actions.append(
                    Action(
                        "APPEND",
                        str(agents_dst),
                        f"Preserved existing AGENTS.md and appended dated {REPO_NAME} section ({date_str})",
                    )
                )

    # 2. Project-local Skill (.agents/skills/human-sync-gate/SKILL.md)
    if not skip_skill:
        skill_src = src / "skills" / "human-sync-gate" / "SKILL.md"
        if not skill_src.is_file():
            raise FileNotFoundError(f"Source skill not found: {skill_src}")
        skill_dst = dst / ".agents" / "skills" / "human-sync-gate" / "SKILL.md"
        src_bytes = skill_src.read_bytes()

        if not skill_dst.is_file():
            if not dry_run:
                skill_dst.parent.mkdir(parents=True, exist_ok=True)
                skill_dst.write_bytes(src_bytes)
            actions.append(Action("CREATE", str(skill_dst), "Installed project-local human-sync-gate skill"))
        else:
            if skill_dst.read_bytes() == src_bytes:
                actions.append(Action("SKIP", str(skill_dst), "Project-local human-sync-gate skill already up-to-date"))
            elif force:
                if not dry_run:
                    skill_dst.write_bytes(src_bytes)
                actions.append(Action("UPDATE", str(skill_dst), "Updated project-local human-sync-gate skill (--force)"))
            else:
                actions.append(
                    Action("SKIP", str(skill_dst), "Local skill differs from source (pass --force to overwrite)")
                )

    # 3. Optional local-only git exclude (.git/info/exclude)
    if exclude_local_git:
        exclude_file = resolve_git_info_exclude(dst)
        if exclude_file is None:
            actions.append(Action("SKIP", str(dst / ".git/info/exclude"), "Target is not a Git repository"))
        else:
            desired_entries = []
            if not skip_skill:
                desired_entries.append(".agents/skills/human-sync-gate/")
            if not skip_agents and not agents_existed_before:
                desired_entries.append("AGENTS.md")

            existing_text = exclude_file.read_text(encoding="utf-8", errors="replace") if exclude_file.is_file() else ""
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
                    exclude_file.parent.mkdir(parents=True, exist_ok=True)
                    exclude_file.write_text(new_text, encoding="utf-8")
                actions.append(
                    Action(
                        "APPEND",
                        str(exclude_file),
                        f"Added local-only git exclude entries ({', '.join(missing)}) without touching .gitignore",
                    )
                )

    return actions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install fl-ai-universal AGENTS.md and project-local skill into a target project on demand."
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
        help="Add local-only ignore rules into target .git/info/exclude (never modifies shared .gitignore)",
    )
    parser.add_argument("--skip-agents", action="store_true", help="Skip creating/appending AGENTS.md")
    parser.add_argument("--skip-skill", action="store_true", help="Skip installing project-local human-sync-gate skill")
    parser.add_argument("--force", action="store_true", help="Overwrite locally modified skill or refresh full AGENTS.md")
    parser.add_argument("--date", dest="stamp", default=None, help="Override YYYY-MM-DD date stamp (for testing)")
    args = parser.parse_args(argv)

    source_root = Path(__file__).resolve().parent.parent
    target_root = Path(args.target)

    try:
        actions = setup_project(
            source_root,
            target_root,
            dry_run=args.dry_run,
            portable=args.portable,
            exclude_local_git=args.exclude_local_git,
            skip_agents=args.skip_agents,
            skip_skill=args.skip_skill,
            force=args.force,
            stamp=args.stamp,
        )
    except (ValueError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    prefix = "[DRY-RUN] " if args.dry_run else ""
    for act in actions:
        print(f"{prefix}[{act.op}] {act.path} — {act.detail}")

    if not args.exclude_local_git and resolve_git_info_exclude(target_root.resolve()) is not None:
        print(
            "Tip: 若目标项目是多人协作 Git 仓且不想把本地 AI 配置提交到远端，可附加 --exclude-local-git "
            "（仅写入本机 .git/info/exclude，不改动团队 .gitignore）。"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
