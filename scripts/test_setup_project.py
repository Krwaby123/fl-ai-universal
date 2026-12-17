#!/usr/bin/env python3
"""Unit tests for scripts/setup_project.py."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_diff
import setup_project as sp

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
SKILL_SRC = REPO_ROOT / "skills" / "human-sync-gate" / "SKILL.md"

# Released non-blocking SKILL.md before the Gate 1 recap, frozen to test its real hash.
PREVIOUS_SKILL_LF = """\
---
name: human-sync-gate
description: >-
  Optional project-local helper for human mental-model retention without ever
  blocking unattended runs: shows a concise <=30-line plain-language contract
  card during interactive planning sign-off, and runs a 15-second clickable
  2-question scenario check (via ask_question) plus cheat-sheet sync ONLY when
  explicitly requested by the user. Never auto-pops blocking questions during
  coding or task closeout.
---

# Human Sync Gate（可选 · 防黑盒人脑沉淀小助手）

Core principle: **Keep the human owner in control of data/state mental models without ever freezing unattended or continuous tasks.**

## Hard Non-Blocking Red Lines

1. **Strictly opt-in**: Not installed by default (`setup_project.py --with-human-sync` to install, `--remove-human-sync` to uninstall).
2. **NEVER auto-pop during coding or task closeout**: Do **not** call `ask_question` automatically when finishing implementation, running tests, or closing a task — you cannot tell whether the user stepped away from the screen. Always finish execution cleanly.
3. **Zero typing friction when explicitly invoked**: When the user asks to review/quiz, use `ask_question` (clickable choices, 15 seconds) — never dump a 400-line code walkthrough or force essay answers.
4. **Skip trivial work**: Ignore typo fixes, formatting tweaks, or 1–5 line obvious patches.

---

## Gate 1: Interactive Planning Contract Card (Non-Blocking Text)

During an interactive design/planning turn where you are **already waiting for the user to approve a plan** (e.g., right after `/grill-me`) on a non-trivial feature:

1. Include **1 concise screen (<= 30 non-empty lines, zero code class/file names like `ServiceImpl`/`Mapper.xml`)** covering only:
   - **核心数据与状态枚举**：核心实体/表/结构、中文状态名与码值（标明新增或废弃项）；
   - **对象一生流转**：5～8 行纯中文箭头，标出合法流转、拦截点与不可逆终态；
   - **绝不许破的 3 条底线**：最容易出事故或返工的不变量。
   - *(If the project uses `01-需求与设计.md`, write this into its top `### 0.1 30秒人话契约卡` section.)*
2. Wait naturally for the user's go-ahead — do not add extra blocking modal rounds if the user already gave clear approval to proceed.

---

## Gate 2: Explicit-Only 15-Second Review Quiz + Auto-Note Sync

Trigger **ONLY when the user explicitly invokes it** (e.g., “考我两题” / “过一下 `human-sync-gate`” / “帮我复习并刷速记”):

1. Do **NOT** write a long walkthrough first. Immediately call `ask_question` with **2 realistic scenario questions** (15 seconds total):
   - Focus strictly on **state transitions, enum meaning, cross-module side effects, or \"what happens when step X fails / stakeholder asks Y\"** — never ask syntax trivia.
   - Keep options crisp (3–4 short options each); omit `(Recommended)` on quiz items so the answer isn't leaked.
2. Right after the user clicks:
   - **Correct answer**: 1 short line confirming it — move on immediately.
   - **Wrong answer**: max **2～3 sentences** plain-language explanation + exact underlying field/enum/rule.
3. **Zero-effort auto-sedimentation**:
   - If the project has a living cheat sheet (e.g., `状态枚举速查卡.md` or `业务逻辑速记.md`), update it with **3～5 incremental lines** covering newly added enums/boundaries and any blind spot missed above, pruning superseded old rules in place.
""".encode("utf-8")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")


def _create_dir_link(link_path: Path, target_path: Path) -> bool:
    if sys.platform.startswith("win"):
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            return True
    if hasattr(os, "symlink"):
        try:
            os.symlink(target_path, link_path, target_is_directory=True)
            return True
        except (OSError, NotImplementedError):
            return False
    return False


def _synthetic_legacy_skill_lf() -> bytes:
    return (
        b"---\n"
        b"name: human-sync-gate\n"
        b"description: Legacy auto-popup skill fixture.\n"
        b"---\n\n"
        b"# Legacy Human Sync Gate\n"
        b"Trigger right before closing a task and call ask_question.\n"
    )


class SetupProjectTest(unittest.TestCase):
    def test_default_install_only_agents_no_skill_and_opt_in_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "fresh"
            target.mkdir()

            dry, _ = sp.setup_project(REPO_ROOT, target, dry_run=True, stamp="2026-12-10")
            self.assertEqual(["CREATE"], [a.op for a in dry])
            self.assertFalse((target / "AGENTS.md").exists())
            self.assertFalse((target / ".agents").exists())

            actions, probe = sp.setup_project(REPO_ROOT, target, stamp="2026-12-10")
            self.assertEqual(["CREATE"], [a.op for a in actions])
            self.assertEqual("NOT_A_REPO", probe.status)
            self.assertFalse((target / ".git").exists())

            agents_text = (target / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn(REPO_ROOT.as_posix(), agents_text)
            self.assertNotIn("<fl-ai-universal>", agents_text)
            self.assertNotIn("人脑防黑盒双路口", agents_text)
            self.assertIn("fl-ai-universal:full", agents_text)
            self.assertFalse((target / ".agents").exists())

            rerun, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-11")
            self.assertEqual(["SKIP"], [a.op for a in rerun])

            # Mutually exclusive flags rejected cleanly.
            with self.assertRaises(ValueError):
                sp.setup_project(REPO_ROOT, target, with_human_sync=True, remove_human_sync=True)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(SCRIPTS_DIR / "setup_project.py"),
                    "--target",
                    str(target),
                    "--with-human-sync",
                    "--remove-human-sync",
                ],
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(0, proc.returncode)

    def test_dry_run_writes_zero_bytes_and_no_pycache_in_source_or_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_copy = Path(tmp) / "src_repo"
            shutil.copytree(REPO_ROOT / "scripts", src_copy / "scripts", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            shutil.copytree(REPO_ROOT / "skills", src_copy / "skills")
            shutil.copy2(REPO_ROOT / "AGENTS.md", src_copy / "AGENTS.md")
            target = Path(tmp) / "target_proj"
            target.mkdir()

            before_src = sorted(str(p.relative_to(src_copy)) for p in src_copy.rglob("*"))
            before_dst = sorted(str(p.relative_to(target)) for p in target.rglob("*"))

            env = dict(os.environ)
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            env.pop("PYTHONPYCACHEPREFIX", None)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(src_copy / "scripts" / "setup_project.py"),
                    "--target",
                    str(target),
                    "--dry-run",
                ],
                capture_output=True,
                env=env,
                cwd=str(tmp),
                check=False,
            )
            self.assertEqual(0, proc.returncode, proc.stderr.decode("utf-8", "replace"))
            after_src = sorted(str(p.relative_to(src_copy)) for p in src_copy.rglob("*"))
            after_dst = sorted(str(p.relative_to(target)) for p in target.rglob("*"))
            self.assertEqual(before_src, after_src)
            self.assertEqual(before_dst, after_dst)

    def test_legacy_appended_block_mixed_eol_updates_in_place_preserving_outer_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "legacy_append"
            target.mkdir()
            before_bytes = b"# Existing Project\r\n\n1. Custom rule A\r\n2. Custom rule B\n\n"
            old_block = (
                "<!-- fl-ai-universal:start | source: fl-ai-universal | date: 2026-12-09 -->\n"
                "---\n\n"
                "## fl-ai-universal 接入补充（2026-12-09 · 来自 fl-ai-universal）\n\n"
                "3. **人脑防黑盒双路口**：旧版强制弹窗。\n"
                "<!-- fl-ai-universal:end -->"
            ).encode("utf-8")
            after_bytes = b"\r\n# Footer kept byte-exact\r\n"
            (target / "AGENTS.md").write_bytes(before_bytes + old_block + after_bytes)

            actions, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-10")
            self.assertEqual(["UPDATE"], [a.op for a in actions])
            updated_bytes = (target / "AGENTS.md").read_bytes()
            self.assertTrue(updated_bytes.startswith(before_bytes))
            self.assertTrue(updated_bytes.endswith(after_bytes))
            self.assertNotIn("人脑防黑盒双路口".encode("utf-8"), updated_bytes)

            rerun, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-11")
            self.assertEqual(["SKIP"], [a.op for a in rerun])

    def test_legacy_skill_lf_and_crlf_detection_upgrade_removal_and_custom_protection(self) -> None:
        self.assertEqual(64, len(sp.LEGACY_SKILL_LF_SHA256))
        legacy_lf = _synthetic_legacy_skill_lf()
        legacy_crlf = legacy_lf.replace(b"\n", b"\r\n")
        legacy_hash = sp._lf_sha256(legacy_lf)
        self.assertEqual(legacy_hash, sp._lf_sha256(legacy_crlf))

        with mock.patch.object(sp, "KNOWN_LEGACY_SKILL_HASHES", sp.KNOWN_LEGACY_SKILL_HASHES | {legacy_hash}):
            for label, payload in (("LF", legacy_lf), ("CRLF", legacy_crlf)):
                with self.subTest(eol=label), tempfile.TemporaryDirectory() as tmp:
                    target = Path(tmp) / f"proj_{label}"
                    skill_path = target / sp.SKILL_REL_DIR / "SKILL.md"
                    skill_path.parent.mkdir(parents=True)
                    skill_path.write_bytes(payload)

                    # Default run surfaces [LEGACY-FOUND] without deleting or upgrading.
                    acts_def, _ = sp.setup_project(REPO_ROOT, target, skip_agents=True, stamp="2026-12-10")
                    self.assertEqual(["LEGACY-FOUND"], [a.op for a in acts_def])
                    self.assertEqual(payload, skill_path.read_bytes())

                    # --with-human-sync smoothly upgrades legacy official skill to new non-blocking copy.
                    acts_up, _ = sp.setup_project(
                        REPO_ROOT, target, skip_agents=True, with_human_sync=True, stamp="2026-12-10"
                    )
                    self.assertEqual(["UPDATE"], [a.op for a in acts_up])
                    self.assertEqual(SKILL_SRC.read_bytes(), skill_path.read_bytes())

                    # --remove-human-sync --dry-run only prints plan without deleting.
                    acts_rm_dry, _ = sp.setup_project(
                        REPO_ROOT, target, skip_agents=True, remove_human_sync=True, dry_run=True
                    )
                    self.assertEqual(["REMOVE"], [a.op for a in acts_rm_dry])
                    self.assertTrue(skill_path.is_file())

                    # Real --remove-human-sync removes only target project's skill file.
                    acts_rm, _ = sp.setup_project(REPO_ROOT, target, skip_agents=True, remove_human_sync=True)
                    self.assertEqual(["REMOVE"], [a.op for a in acts_rm])
                    self.assertFalse(skill_path.exists())
                    self.assertTrue(SKILL_SRC.is_file())

        # User-customized skill is protected on both --with-human-sync and --remove-human-sync without --force.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "custom_skill"
            skill_path = target / sp.SKILL_REL_DIR / "SKILL.md"
            skill_path.parent.mkdir(parents=True)
            custom_bytes = b"# My Custom Skill\nDo my own thing.\n"
            skill_path.write_bytes(custom_bytes)

            acts_w, _ = sp.setup_project(REPO_ROOT, target, skip_agents=True, with_human_sync=True)
            self.assertEqual(["SKIP"], [a.op for a in acts_w])
            self.assertEqual(custom_bytes, skill_path.read_bytes())

            acts_r, _ = sp.setup_project(REPO_ROOT, target, skip_agents=True, remove_human_sync=True)
            self.assertEqual(["SKIP"], [a.op for a in acts_r])
            self.assertEqual(custom_bytes, skill_path.read_bytes())

    def test_previous_official_skill_lf_and_crlf_across_project_and_global_modes(self) -> None:
        self.assertIn(sp._lf_sha256(PREVIOUS_SKILL_LF), sp.KNOWN_PREVIOUS_SKILL_HASHES)
        current_skill = SKILL_SRC.read_bytes()
        codex_skill = Path(".codex") / "skills" / "human-sync-gate" / "SKILL.md"
        project_skill = sp.SKILL_REL_DIR / "SKILL.md"

        for scope, rel_path in (("project", project_skill), ("global", codex_skill)):
            for eol in (b"\n", b"\r\n"):
                with self.subTest(scope=scope, eol=eol), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp).resolve()
                    skill_path = root / rel_path
                    skill_path.parent.mkdir(parents=True)
                    previous_skill = PREVIOUS_SKILL_LF.replace(b"\n", eol)
                    skill_path.write_bytes(previous_skill)

                    if scope == "project":
                        sync = partial(sp.setup_project, REPO_ROOT, root, skip_agents=True)
                    else:
                        sync = partial(sp.setup_global, REPO_ROOT, root, tools=["codex"], skip_agents=True)

                    scan, _ = sync()
                    self.assertEqual(["PREVIOUS-FOUND"], [action.op for action in scan])
                    self.assertIn("Previous official non-blocking", scan[0].detail)
                    self.assertEqual(previous_skill, skill_path.read_bytes())

                    upgrade, _ = sync(with_human_sync=True)
                    self.assertEqual(["UPDATE"], [action.op for action in upgrade])
                    self.assertEqual(current_skill, skill_path.read_bytes())

                    skill_path.write_bytes(previous_skill)
                    removal_plan, _ = sync(remove_human_sync=True, dry_run=True)
                    self.assertEqual(["REMOVE"], [action.op for action in removal_plan])
                    self.assertEqual(previous_skill, skill_path.read_bytes())

                    removal, _ = sync(remove_human_sync=True)
                    self.assertEqual(["REMOVE"], [action.op for action in removal])
                    self.assertFalse(skill_path.parent.exists())
                    skill_path.parent.mkdir(parents=True)

                    if scope == "global":
                        skill_path.write_bytes(previous_skill)
                        removal, _ = sp.remove_global(REPO_ROOT, root, tools=["codex"])
                        self.assertIn(("REMOVE", str(skill_path)), [(action.op, action.path) for action in removal])
                        self.assertFalse(skill_path.parent.exists())
                        skill_path.parent.mkdir(parents=True)

                    custom_skill = previous_skill + b"Owner's additional instructions." + eol
                    skill_path.write_bytes(custom_skill)
                    for operation in ("with_human_sync", "remove_human_sync"):
                        actions, _ = sync(**{operation: True})
                        self.assertEqual(["SKIP"], [action.op for action in actions])
                        self.assertEqual(custom_skill, skill_path.read_bytes())

                    if scope == "global":
                        removal, _ = sp.remove_global(REPO_ROOT, root, tools=["codex"])
                        self.assertIn(("SKIP", str(skill_path)), [(action.op, action.path) for action in removal])
                        self.assertEqual(custom_skill, skill_path.read_bytes())

    def test_skill_status_detail_carries_machine_readable_kind_in_both_scopes(self) -> None:
        legacy_lf = _synthetic_legacy_skill_lf()
        variants = (
            ("CURRENT", "LEGACY-FOUND", SKILL_SRC.read_bytes()),
            ("PREVIOUS", "PREVIOUS-FOUND", PREVIOUS_SKILL_LF),
            ("LEGACY", "LEGACY-FOUND", legacy_lf),
            ("CUSTOM", "LEGACY-FOUND", b"# My Custom Skill\nDo my own thing.\n"),
        )
        codex_skill = Path(".codex") / "skills" / "human-sync-gate" / "SKILL.md"
        project_skill = sp.SKILL_REL_DIR / "SKILL.md"
        with mock.patch.object(sp, "KNOWN_LEGACY_SKILL_HASHES", sp.KNOWN_LEGACY_SKILL_HASHES | {sp._lf_sha256(legacy_lf)}):
            for scope, rel_path in (("project", project_skill), ("global", codex_skill)):
                for kind, label, payload in variants:
                    with self.subTest(scope=scope, kind=kind), tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp).resolve()
                        skill_path = root / rel_path
                        skill_path.parent.mkdir(parents=True)
                        skill_path.write_bytes(payload)
                        if scope == "project":
                            scan, _ = sp.setup_project(REPO_ROOT, root, skip_agents=True, dry_run=True)
                        else:
                            scan, _ = sp.setup_global(REPO_ROOT, root, tools=["codex"], skip_agents=True, dry_run=True)
                        self.assertEqual([label], [action.op for action in scan])
                        self.assertTrue(scan[0].detail.startswith(f"kind={kind}; "), scan[0].detail)
                        self.assertEqual(payload, skill_path.read_bytes())

    def test_worktree_parent_subdir_and_broken_repo_subdir_exclude_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1. Normal repo + linked worktree + subdirectory
            main_repo = base / "main_repo"
            main_repo.mkdir()
            _init_git_repo(main_repo)
            (main_repo / "README.md").write_text("# hi\n", encoding="utf-8")
            (main_repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
            _git(main_repo, "add", ".")
            _git(main_repo, "commit", "-m", "init")

            # Subdirectory inside valid parent repo must NOT modify parent info/exclude.
            sub = main_repo / "packages" / "sub"
            sub.mkdir(parents=True)
            sub_acts, sub_probe = sp.setup_project(
                REPO_ROOT, sub, exclude_local_git=True, stamp="2026-12-10"
            )
            self.assertEqual("OK", sub_probe.status)
            self.assertEqual(["CREATE", "SKIP"], [a.op for a in sub_acts])
            parent_exclude = (main_repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
            self.assertNotIn("AGENTS.md", parent_exclude)

            # Linked worktree must write to common info/exclude resolved by --git-path info/exclude.
            wt = base / "wt_branch"
            _git(main_repo, "worktree", "add", "-b", "wt-test", str(wt))
            try:
                wt_acts, wt_probe = sp.setup_project(
                    REPO_ROOT, wt, exclude_local_git=True, stamp="2026-12-10"
                )
                self.assertEqual("OK", wt_probe.status)
                self.assertEqual(["CREATE", "APPEND"], [a.op for a in wt_acts])
                self.assertIsNotNone(wt_probe.info_exclude)
                assert wt_probe.info_exclude is not None
                self.assertEqual(
                    sp._norm_path(main_repo / ".git" / "info" / "exclude"),
                    sp._norm_path(wt_probe.info_exclude),
                )
                self.assertIn("AGENTS.md", wt_probe.info_exclude.read_text(encoding="utf-8"))
                self.assertEqual("node_modules/\n", (wt / ".gitignore").read_text(encoding="utf-8"))
            finally:
                _git(main_repo, "worktree", "remove", "--force", str(wt))

            # 2. Broken repo (empty .git) and its subdirectory both classify as UNREADABLE and skip exclude.
            bad_repo = base / "bad_repo"
            (bad_repo / ".git").mkdir(parents=True)
            bad_sub = bad_repo / "sub"
            bad_sub.mkdir()
            for p in (bad_repo, bad_sub):
                acts_b, probe_b = sp.setup_project(REPO_ROOT, p, exclude_local_git=True, stamp="2026-12-10")
                self.assertEqual("UNREADABLE", probe_b.status)
                self.assertEqual(["CREATE", "SKIP"], [a.op for a in acts_b])
                hints = "\n".join(sp.format_env_hints(p, probe_b, True))
                self.assertIn("VCS=UNREADABLE", hints)
                self.assertNotIn("时光机", hints)
                self.assertFalse((bad_repo / ".git" / "info" / "exclude").exists())

    def test_paths_with_spaces_quoted_and_no_git_cli_hint(self) -> None:
        spaced = "D:/My Tools/fl-ai-universal"
        block = sp.build_append_agents_block(spaced, "2026-12-10")
        self.assertIn(f'"{spaced}/scripts/safe_diff.py"', block)
        self.assertIn(f'"{spaced}/multi-agent.md"', block)

        full = sp.build_full_agents_content((REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8"), spaced, "2026-12-10")
        self.assertIn(f'"{spaced}/scripts/safe_diff.py"', full)
        self.assertIn(f'"{spaced}/multi-agent.md"', full)

        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain"
            plain.mkdir()
            with mock.patch.object(safe_diff.subprocess, "run", side_effect=FileNotFoundError("no git")):
                _acts, probe = sp.setup_project(REPO_ROOT, plain, stamp="2026-12-10")
            self.assertEqual("NO_GIT_CLI", probe.status)
            hints = "\n".join(sp.format_env_hints(plain, probe, False))
            self.assertIn("VCS=NO_GIT_CLI", hints)
            self.assertFalse((plain / ".git").exists())

    def test_refuses_self_target_and_missing_target(self) -> None:
        with self.assertRaises(ValueError):
            sp.setup_project(REPO_ROOT, REPO_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist"
            with self.assertRaises(FileNotFoundError):
                sp.setup_project(REPO_ROOT, missing)

    def test_boundary_check_blocks_junction_escape_for_install_upgrade_and_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside_agents"
            ext_skill = outside / "skills" / "human-sync-gate" / "SKILL.md"
            ext_skill.parent.mkdir(parents=True)
            ext_bytes = SKILL_SRC.read_bytes()
            ext_skill.write_bytes(ext_bytes)

            target = base / "proj"
            target.mkdir()
            agents_path = target / "AGENTS.md"
            agents_orig = b"# Custom Project AGENTS\n"
            agents_path.write_bytes(agents_orig)

            if not _create_dir_link(target / ".agents", outside):
                self.skipTest("neither Windows junction nor symlink creation permitted")

            # --remove-human-sync (dry-run & real) and --with-human-sync (dry-run & real) must ALL fail with exit 2
            # without planning [REMOVE]/[CREATE]/[UPDATE] or modifying external skill or local AGENTS.md.
            for flags in (
                ["--remove-human-sync", "--dry-run"],
                ["--remove-human-sync", "--force"],
                ["--with-human-sync", "--dry-run"],
                ["--with-human-sync", "--force"],
            ):
                with self.subTest(flags=flags):
                    proc = subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            "-X",
                            "utf8",
                            str(SCRIPTS_DIR / "setup_project.py"),
                            "--target",
                            str(target),
                            *flags,
                        ],
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(2, proc.returncode, proc.stdout.decode("utf-8", "replace"))
                    self.assertNotIn(b"[REMOVE]", proc.stdout)
                    self.assertNotIn(b"[UPDATE]", proc.stdout)
                    self.assertIn(b"[ERROR]", proc.stderr)
                    self.assertTrue(ext_skill.is_file())
                    self.assertEqual(ext_bytes, ext_skill.read_bytes())
                    self.assertEqual(agents_orig, agents_path.read_bytes())

            # Default run (without --with/--remove-human-sync) refuses traversing external .agents and never emits LEGACY-FOUND.
            acts_def, _ = sp.setup_project(REPO_ROOT, target, skip_agents=True, stamp="2026-12-10")
            self.assertEqual(["SKIP"], [a.op for a in acts_def])
            self.assertNotIn("LEGACY-FOUND", [a.op for a in acts_def])
            self.assertEqual(ext_bytes, ext_skill.read_bytes())

            # Nested parent junction (.agents/skills -> outside/skills) is also blocked.
            target2 = base / "proj_nested"
            (target2 / ".agents").mkdir(parents=True)
            if _create_dir_link(target2 / ".agents" / "skills", outside / "skills"):
                with self.assertRaises(ValueError):
                    sp.setup_project(REPO_ROOT, target2, remove_human_sync=True, dry_run=True)
                with self.assertRaises(ValueError):
                    sp.setup_project(REPO_ROOT, target2, with_human_sync=True, dry_run=True)
                self.assertEqual(ext_bytes, ext_skill.read_bytes())

    def test_force_scope_limited_to_explicit_operation_preserves_custom_agents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "custom_proj"
            target.mkdir()

            # Initialize from universal template, then customize build command in AGENTS.md.
            sp.setup_project(REPO_ROOT, target, stamp="2026-12-09")
            agents_path = target / "AGENTS.md"
            custom_agents_text = agents_path.read_text(encoding="utf-8").replace(
                "<按当前项目替换为真实构建 / 单测 / lint 命令>",
                "`pytest -q --strict`",
            )
            custom_agents_bytes = custom_agents_text.encode("utf-8")
            agents_path.write_bytes(custom_agents_bytes)

            skill_path = target / sp.SKILL_REL_DIR / "SKILL.md"
            skill_path.parent.mkdir(parents=True)
            custom_skill_bytes = b"# Customized Human Sync Skill\nMy own rules.\n"
            skill_path.write_bytes(custom_skill_bytes)

            # 1. --remove-human-sync --force --dry-run must NOT list [UPDATE] AGENTS.md.
            dry_rm, _ = sp.setup_project(
                REPO_ROOT, target, remove_human_sync=True, force=True, dry_run=True, stamp="2026-12-10"
            )
            self.assertEqual(["REMOVE"], [a.op for a in dry_rm])
            self.assertEqual(custom_agents_bytes, agents_path.read_bytes())
            self.assertTrue(skill_path.is_file())

            # 2. Real --remove-human-sync --force removes customized skill while leaving AGENTS.md byte-identical.
            real_rm, _ = sp.setup_project(
                REPO_ROOT, target, remove_human_sync=True, force=True, stamp="2026-12-10"
            )
            self.assertEqual(["REMOVE"], [a.op for a in real_rm])
            self.assertFalse(skill_path.exists())
            self.assertEqual(custom_agents_bytes, agents_path.read_bytes())

            # 3. --with-human-sync --force overwrites customized skill while leaving AGENTS.md byte-identical.
            skill_path.parent.mkdir(parents=True, exist_ok=True)
            skill_path.write_bytes(custom_skill_bytes)
            real_up, _ = sp.setup_project(
                REPO_ROOT, target, with_human_sync=True, force=True, stamp="2026-12-10"
            )
            self.assertEqual(["SKIP", "UPDATE"], [a.op for a in real_up])
            self.assertEqual(SKILL_SRC.read_bytes(), skill_path.read_bytes())
            self.assertEqual(custom_agents_bytes, agents_path.read_bytes())

            # 4. --force alone refreshes full AGENTS.md without overwriting customized SKILL.md.
            skill_path.write_bytes(custom_skill_bytes)
            solo_force, _ = sp.setup_project(REPO_ROOT, target, force=True, stamp="2026-12-10")
            self.assertEqual(["UPDATE", "LEGACY-FOUND"], [a.op for a in solo_force])
            self.assertEqual(custom_skill_bytes, skill_path.read_bytes())
            self.assertNotIn("pytest -q --strict", agents_path.read_text(encoding="utf-8"))

    def test_remove_human_sync_never_touches_agents_or_writes_empty_project(self) -> None:
        current_skill_bytes = SKILL_SRC.read_bytes()
        user_agents = b"# My Rules\r\n\n1. Never touch prod.\n2. Keep mixed EOL intact.\r\n"
        custom_skill = b"# My Custom Skill\nOwn rules.\n"

        # Scenario A1: user-written AGENTS.md (no markers) + customized skill, with --force.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "user_agents"
            target.mkdir()
            (target / "AGENTS.md").write_bytes(user_agents)
            skill_path = target / sp.SKILL_REL_DIR / "SKILL.md"
            skill_path.parent.mkdir(parents=True)
            skill_path.write_bytes(custom_skill)

            dry, _ = sp.setup_project(
                REPO_ROOT, target, remove_human_sync=True, force=True, dry_run=True, stamp="2026-12-10"
            )
            self.assertEqual(["REMOVE"], [a.op for a in dry])
            self.assertEqual(user_agents, (target / "AGENTS.md").read_bytes())
            self.assertTrue(skill_path.is_file())

            real, _ = sp.setup_project(
                REPO_ROOT, target, remove_human_sync=True, force=True, stamp="2026-12-10"
            )
            self.assertEqual(["REMOVE"], [a.op for a in real])
            self.assertFalse(skill_path.exists())
            self.assertEqual(user_agents, (target / "AGENTS.md").read_bytes())

        # Scenario A2: user-written AGENTS.md + official skill, no --force.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "user_agents_official_skill"
            target.mkdir()
            (target / "AGENTS.md").write_bytes(user_agents)
            skill_path = target / sp.SKILL_REL_DIR / "SKILL.md"
            skill_path.parent.mkdir(parents=True)
            skill_path.write_bytes(current_skill_bytes)

            acts, _ = sp.setup_project(REPO_ROOT, target, remove_human_sync=True, stamp="2026-12-10")
            self.assertEqual(["REMOVE"], [a.op for a in acts])
            self.assertFalse(skill_path.exists())
            self.assertEqual(user_agents, (target / "AGENTS.md").read_bytes())

        # Scenario B: stale appended managed block + official skill must NOT trigger [UPDATE].
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "stale_block"
            target.mkdir()
            stale_agents = (
                "# Project\r\n\r\n"
                "<!-- fl-ai-universal:start | source: fl-ai-universal | date: 2020-01-01 -->\n"
                "---\n\n"
                "## fl-ai-universal 接入补充（2020-01-01 · 来自 fl-ai-universal）\n\n"
                "1. 旧内容。\n"
                "<!-- fl-ai-universal:end -->\n"
            ).encode("utf-8")
            (target / "AGENTS.md").write_bytes(stale_agents)
            skill_path = target / sp.SKILL_REL_DIR / "SKILL.md"
            skill_path.parent.mkdir(parents=True)
            skill_path.write_bytes(current_skill_bytes)

            acts, _ = sp.setup_project(REPO_ROOT, target, remove_human_sync=True, stamp="2026-12-10")
            self.assertEqual(["REMOVE"], [a.op for a in acts])
            self.assertFalse(skill_path.exists())
            self.assertEqual(stale_agents, (target / "AGENTS.md").read_bytes())

        # Scenario C: empty project (no AGENTS.md, no skill) must plan nothing and write zero files.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "empty_project"
            target.mkdir()

            dry, _ = sp.setup_project(REPO_ROOT, target, remove_human_sync=True, dry_run=True, stamp="2026-12-10")
            self.assertEqual(["SKIP"], [a.op for a in dry])
            real, _ = sp.setup_project(REPO_ROOT, target, remove_human_sync=True, stamp="2026-12-10")
            self.assertEqual(["SKIP"], [a.op for a in real])
            self.assertEqual([], list(target.rglob("*")))

    def test_global_auto_detect_and_clean_uninstall_across_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            (fake_home / ".gemini" / "config").mkdir(parents=True)
            (fake_home / ".codex").mkdir(parents=True)
            (fake_home / ".claude").mkdir(parents=True)

            codex_orig = b"# My Codex Rules\r\n1. Always keep tests green.\r\n"
            codex_agents = fake_home / ".codex" / "AGENTS.md"
            codex_agents.write_bytes(codex_orig)

            # 1. --global --dry-run detects Antigravity, Codex, Claude without duplicating Gemini CLI, and writes nothing.
            dry_acts, dry_specs = sp.setup_global(REPO_ROOT, fake_home, dry_run=True, stamp="2026-12-11")
            self.assertEqual(["antigravity", "codex", "claude"], [s.tool_id for s in dry_specs])
            self.assertFalse((fake_home / ".gemini" / "config" / "plugins").exists())
            self.assertFalse((fake_home / ".claude" / "CLAUDE.md").exists())
            self.assertFalse((fake_home / ".gemini" / "GEMINI.md").exists())
            self.assertEqual(codex_orig, codex_agents.read_bytes())
            self.assertTrue(any(a.op == "CREATE" for a in dry_acts))
            self.assertTrue(any(a.op == "APPEND" for a in dry_acts))

            # 2. Real --global installs rules only (NO skill by default) with project-override precedence.
            acts, specs = sp.setup_global(REPO_ROOT, fake_home, stamp="2026-12-11")
            self.assertEqual(["antigravity", "codex", "claude"], [s.tool_id for s in specs])

            plugin_dir = fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR
            plugin_json = plugin_dir / "plugin.json"
            plugin_rules = plugin_dir / "rules" / "AGENTS.md"
            plugin_skill = plugin_dir / "skills" / "human-sync-gate" / "SKILL.md"
            claude_md = fake_home / ".claude" / "CLAUDE.md"

            self.assertTrue(plugin_json.is_file())
            self.assertTrue(plugin_rules.is_file())
            self.assertFalse(plugin_skill.exists())
            self.assertFalse((fake_home / ".codex" / "skills").exists())
            self.assertFalse((fake_home / ".claude" / "skills").exists())
            self.assertFalse((fake_home / ".gemini" / "GEMINI.md").exists())

            rules_text = plugin_rules.read_text(encoding="utf-8")
            self.assertIn("项目规则优先", rules_text)
            self.assertNotIn("<按当前项目替换为真实构建 / 单测 / lint 命令>", rules_text)
            self.assertIn("fl-ai-universal:full | scope: global", rules_text)

            codex_after = codex_agents.read_bytes()
            self.assertTrue(codex_after.startswith(codex_orig))
            self.assertIn(b"fl-ai-universal:start | scope: global", codex_after)
            self.assertTrue(claude_md.is_file())

            # 3. Re-running with a different date is idempotent (all SKIP).
            acts_again, _ = sp.setup_global(REPO_ROOT, fake_home, stamp="2026-12-12")
            self.assertTrue(all(a.op == "SKIP" for a in acts_again), acts_again)

            # 4. Opt-in --global --with-human-sync installs global skills across supporting tools.
            skill_acts, _ = sp.setup_global(REPO_ROOT, fake_home, with_human_sync=True, stamp="2026-12-11")
            self.assertEqual(3, sum(1 for a in skill_acts if a.op == "CREATE" and a.path.endswith("SKILL.md")))
            self.assertEqual(SKILL_SRC.read_bytes(), plugin_skill.read_bytes())
            self.assertEqual(SKILL_SRC.read_bytes(), (fake_home / ".codex" / "skills" / "human-sync-gate" / "SKILL.md").read_bytes())
            self.assertEqual(SKILL_SRC.read_bytes(), (fake_home / ".claude" / "skills" / "human-sync-gate" / "SKILL.md").read_bytes())

            # 5. --remove-global cleanly removes Antigravity plugin, restores Codex byte-for-byte, removes pure-managed Claude file & skills.
            rm_acts, _ = sp.remove_global(REPO_ROOT, fake_home)
            self.assertTrue(any(a.op == "REMOVE" for a in rm_acts))
            self.assertFalse(plugin_dir.exists())
            self.assertEqual(codex_orig, codex_agents.read_bytes())
            self.assertFalse((fake_home / ".codex" / "skills" / "human-sync-gate").exists())
            self.assertFalse(claude_md.exists())
            self.assertFalse((fake_home / ".claude" / "skills" / "human-sync-gate").exists())

    def test_global_preserves_user_files_mixed_eol_and_unmanaged_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            (fake_home / ".gemini" / "config").mkdir(parents=True)
            (fake_home / ".codex").mkdir(parents=True)
            (fake_home / ".gemini" / "settings.json").write_text("{}\n", encoding="utf-8")

            # Scenario A: Codex file has user rules both BEFORE (mixed CRLF+LF) and AFTER the managed block.
            codex_agents = fake_home / ".codex" / "AGENTS.md"
            before_user = b"# Top Rules\r\nKeep CRLF here.\r\nAnd trailing LF line.\n"
            codex_agents.write_bytes(before_user)
            sp.setup_global(REPO_ROOT, fake_home, tools=["codex", "gemini"], with_human_sync=True, stamp="2026-12-11")

            after_user = b"\n# Bottom Rules\nAdded after install.\n"
            codex_agents.write_bytes(codex_agents.read_bytes() + after_user)

            # Gemini CLI got global block in ~/.gemini/GEMINI.md and cleanly skipped SKILL.md.
            gemini_md = fake_home / ".gemini" / "GEMINI.md"
            self.assertTrue(gemini_md.is_file())

            # Pure --global --remove-human-sync never modifies Codex rules.
            codex_before_rm_skill = codex_agents.read_bytes()
            rm_skill_acts, _ = sp.setup_global(REPO_ROOT, fake_home, tools=["codex"], remove_human_sync=True, stamp="2026-12-11")
            self.assertEqual(["REMOVE"], [a.op for a in rm_skill_acts])
            self.assertEqual(codex_before_rm_skill, codex_agents.read_bytes())
            self.assertFalse((fake_home / ".codex" / "skills" / "human-sync-gate").exists())

            # --remove-global removes managed block while preserving exact bytes (both CRLF and LF) of top & bottom sections.
            sp.remove_global(REPO_ROOT, fake_home, tools=["codex", "gemini"])
            self.assertEqual(before_user + after_user, codex_agents.read_bytes())
            self.assertFalse(gemini_md.exists())

            # Scenario B: Antigravity plugin with an extra user file keeps the extra file on --remove-global (both dry-run and real).
            sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], with_human_sync=True, stamp="2026-12-11")
            plugin_dir = fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR
            extra_user_file = plugin_dir / "my_notes.md"
            extra_user_file.write_text("do not delete me\n", encoding="utf-8")

            dry_rm, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["antigravity"], dry_run=True)
            self.assertTrue(any(a.op == "SKIP" and "extra user files" in a.detail for a in dry_rm), dry_rm)
            self.assertTrue((plugin_dir / "rules" / "AGENTS.md").is_file())

            real_rm, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["antigravity"])
            self.assertTrue(any(a.op == "SKIP" and "extra user files" in a.detail for a in real_rm), real_rm)
            self.assertFalse((plugin_dir / "rules" / "AGENTS.md").exists())
            self.assertFalse((plugin_dir / "plugin.json").exists())
            self.assertEqual("do not delete me\n", extra_user_file.read_text(encoding="utf-8"))

            # Scenario C: Unmanaged user plugin sharing the same folder name is protected by default.
            extra_user_file.unlink()
            (plugin_dir / "rules").mkdir(parents=True, exist_ok=True)
            custom_plugin_rules = b"# My Own Unmanaged Plugin\n"
            (plugin_dir / "rules" / "AGENTS.md").write_bytes(custom_plugin_rules)

            acts_prot, _ = sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            self.assertEqual(["SKIP"], [a.op for a in acts_prot])
            self.assertEqual(custom_plugin_rules, (plugin_dir / "rules" / "AGENTS.md").read_bytes())

            rm_prot, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["antigravity"])
            self.assertEqual(["SKIP"], [a.op for a in rm_prot])
            self.assertEqual(custom_plugin_rules, (plugin_dir / "rules" / "AGENTS.md").read_bytes())

    def test_global_rejects_symlink_junction_escape_and_cli_conflicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside_secret"
            outside.mkdir()
            outside_agents = outside / "AGENTS.md"
            outside_bytes = b"# Sensitive Outside File\n"
            outside_agents.write_bytes(outside_bytes)

            # 1. Symlink / Windows junction on ~/.codex must be rejected even under --dry-run.
            fake_home = base / "home_link"
            fake_home.mkdir()
            if _create_dir_link(fake_home / ".codex", outside):
                with self.assertRaises(ValueError):
                    sp.setup_global(REPO_ROOT, fake_home, dry_run=True, stamp="2026-12-11")
                with self.assertRaises(ValueError):
                    sp.remove_global(REPO_ROOT, fake_home, dry_run=True)
                self.assertEqual(outside_bytes, outside_agents.read_bytes())

            # 2. Empty home directory (no AI tools installed) exits 0 with GLOBAL-DETECT=NONE and creates nothing.
            empty_home = base / "empty_home"
            empty_home.mkdir()
            proc_empty = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-X",
                    "utf8",
                    str(SCRIPTS_DIR / "setup_project.py"),
                    "--global",
                    "--dry-run",
                    "--home",
                    str(empty_home),
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(0, proc_empty.returncode, proc_empty.stderr.decode("utf-8", "replace"))
            self.assertIn(b"[GLOBAL-DETECT=NONE]", proc_empty.stdout)
            self.assertEqual([], list(empty_home.rglob("*")))

            # 3. Explicit --global-tools codex on absent ~/.codex skips safely without creating ~/.codex.
            skip_acts, skip_specs = sp.setup_global(REPO_ROOT, empty_home, tools=["codex"], stamp="2026-12-11")
            self.assertEqual([], skip_specs)
            self.assertEqual(["SKIP"], [a.op for a in skip_acts])
            self.assertEqual([], list(empty_home.rglob("*")))

            # 4. Conflicting CLI combinations must exit 2 before any writes.
            proj = base / "proj"
            proj.mkdir()
            bad_invocations = [
                ["--global", "--target", str(proj), "--home", str(empty_home)],
                ["--remove-global", "--target", str(proj), "--home", str(empty_home)],
                ["--global", "--exclude-local-git", "--home", str(empty_home)],
                ["--remove-global", "--with-human-sync", "--home", str(empty_home)],
                ["--target", str(proj), "--global-tools", "codex"],
                ["--global", "--global-tools", "unknown_ide", "--home", str(empty_home)],
            ]
            for extra_args in bad_invocations:
                proc = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"), *extra_args],
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(2, proc.returncode, f"Expected exit 2 for {extra_args}, got {proc.returncode}")
                self.assertIn(b"[ERROR]", proc.stderr)
            self.assertEqual([], list(empty_home.rglob("*")))
            self.assertEqual([], list(proj.rglob("*")))

    def test_global_marker_integrity_inline_refs_and_duplicate_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            (fake_home / ".codex").mkdir(parents=True)
            codex_agents = fake_home / ".codex" / "AGENTS.md"

            # 1. Unclosed start marker protects user rules during both --global and --remove-global.
            corrupt_bytes = (
                "<!-- fl-ai-universal:start | scope: global | date: 2025-01-01 -->\n"
                "# Important User Rules\nNever delete this.\n"
            ).encode("utf-8")
            codex_agents.write_bytes(corrupt_bytes)

            acts_in, _ = sp.setup_global(REPO_ROOT, fake_home, tools=["codex"], stamp="2026-12-11")
            self.assertEqual(["SKIP"], [a.op for a in acts_in])
            self.assertIn("Unclosed", acts_in[0].detail)
            self.assertEqual(corrupt_bytes, codex_agents.read_bytes())

            acts_rm, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["codex"])
            self.assertEqual(["SKIP"], [a.op for a in acts_rm])
            self.assertEqual(corrupt_bytes, codex_agents.read_bytes())

            # 2. Inline marker references are NOT matched as managed blocks.
            inline_bytes = (
                "# Docs Note\n"
                "Mention `<!-- fl-ai-universal:start | scope: global -->` and `<!-- fl-ai-universal:end -->` inline.\n"
            ).encode("utf-8")
            codex_agents.write_bytes(inline_bytes)
            acts_app, _ = sp.setup_global(REPO_ROOT, fake_home, tools=["codex"], stamp="2026-12-11")
            self.assertEqual(["APPEND"], [a.op for a in acts_app])
            acts_un, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["codex"])
            self.assertEqual(["UPDATE"], [a.op for a in acts_un])
            self.assertEqual(inline_bytes, codex_agents.read_bytes())

            # 3. Multiple complete global blocks are all removed in one --remove-global while preserving user middle & project-scoped block.
            dup_bytes = (
                "<!-- fl-ai-universal:start | scope: global | source: fl-ai-universal | date: 2025-01-01 -->\n"
                "old block 1\n"
                "<!-- fl-ai-universal:end -->\n\n"
                "# User Middle\nKeep me.\n\n"
                "<!-- fl-ai-universal:start | source: fl-ai-universal | date: 2025-02-01 -->\n"
                "project-scoped reference block\n"
                "<!-- fl-ai-universal:end -->\n\n"
                "<!-- fl-ai-universal:start | scope: global | source: fl-ai-universal | date: 2025-03-01 -->\n"
                "old block 2\n"
                "<!-- fl-ai-universal:end -->\n"
            ).encode("utf-8")
            codex_agents.write_bytes(dup_bytes)
            acts_rm_dup, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["codex"])
            self.assertEqual(["UPDATE"], [a.op for a in acts_rm_dup])
            after_dup = codex_agents.read_text(encoding="utf-8")
            self.assertNotIn("old block 1", after_dup)
            self.assertNotIn("old block 2", after_dup)
            self.assertIn("# User Middle\nKeep me.", after_dup)
            self.assertIn("project-scoped reference block", after_dup)

    def test_global_antigravity_ownership_skill_only_and_empty_subdir_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            (fake_home / ".gemini" / "config").mkdir(parents=True)
            plugin_dir = fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR

            # 1. Custom plugin sharing name + displayName (different version/description) is protected even under --remove-global --force.
            plugin_dir.mkdir(parents=True)
            custom_manifest = (
                '{\n  "name": "fl-ai-universal",\n  "displayName": "FL AI Universal",\n'
                '  "description": "My own custom plugin",\n  "version": "9.9.9"\n}\n'
            ).encode("utf-8")
            (plugin_dir / "plugin.json").write_bytes(custom_manifest)
            (plugin_dir / "skills" / "human-sync-gate").mkdir(parents=True)
            custom_skill = b"# My Custom Skill Inside Custom Plugin\n"
            (plugin_dir / "skills" / "human-sync-gate" / "SKILL.md").write_bytes(custom_skill)

            dry_rm, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["antigravity"], dry_run=True)
            self.assertEqual(["SKIP"], [a.op for a in dry_rm])
            real_rm_force, specs_rm = sp.remove_global(REPO_ROOT, fake_home, tools=["antigravity"], force=True)
            self.assertEqual(["SKIP"], [a.op for a in real_rm_force])
            self.assertEqual(custom_manifest, (plugin_dir / "plugin.json").read_bytes())
            self.assertEqual(custom_skill, (plugin_dir / "skills" / "human-sync-gate" / "SKILL.md").read_bytes())

            # Hint must warn on unmanaged conflict and NOT claim Antigravity rules are active.
            conflict_acts, conflict_specs = sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            self.assertEqual(["SKIP"], [a.op for a in conflict_acts])
            hints = sp.format_global_hints(conflict_specs, is_remove=False, dry_run=False, actions=conflict_acts)
            self.assertTrue(any("[GLOBAL-WARN]" in h for h in hints), hints)
            self.assertFalse(any("[GLOBAL-ANTIGRAVITY]" in h for h in hints), hints)

            # Clean test dir for next scenarios.
            (plugin_dir / "skills" / "human-sync-gate" / "SKILL.md").unlink()
            (plugin_dir / "skills" / "human-sync-gate").rmdir()
            (plugin_dir / "skills").rmdir()
            (plugin_dir / "plugin.json").unlink()
            plugin_dir.rmdir()

            # 2. --global --skip-agents --with-human-sync creates manifest + skill, and both pure skill remove & --remove-global work.
            sk_acts, _ = sp.setup_global(
                REPO_ROOT, fake_home, tools=["antigravity"], skip_agents=True, with_human_sync=True, stamp="2026-12-11"
            )
            self.assertTrue((plugin_dir / "plugin.json").is_file())
            self.assertTrue((plugin_dir / "skills" / "human-sync-gate" / "SKILL.md").is_file())
            self.assertFalse((plugin_dir / "rules" / "AGENTS.md").exists())
            self.assertEqual(["CREATE", "CREATE"], [a.op for a in sk_acts])

            pure_rm_sk, _ = sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], remove_human_sync=True, stamp="2026-12-11")
            self.assertEqual(["REMOVE"], [a.op for a in pure_rm_sk])
            self.assertFalse((plugin_dir / "skills" / "human-sync-gate" / "SKILL.md").exists())
            self.assertTrue((plugin_dir / "plugin.json").is_file())

            # Re-add skill, then --remove-global removes manifest + skill + plugin_dir cleanly.
            sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], skip_agents=True, with_human_sync=True, stamp="2026-12-11")
            sp.remove_global(REPO_ROOT, fake_home, tools=["antigravity"])
            self.assertFalse(plugin_dir.exists())

            # 3. Uninstall leaving an empty user subdir reports retention in BOTH dry-run and real run, and subsequent --global reinstalls cleanly.
            sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            empty_user_dir = plugin_dir / "my_empty_folder"
            empty_user_dir.mkdir()

            dry_sub, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["antigravity"], dry_run=True)
            self.assertTrue(any(a.op == "SKIP" and "extra user files or directories" in a.detail for a in dry_sub), dry_sub)
            real_sub, _ = sp.remove_global(REPO_ROOT, fake_home, tools=["antigravity"])
            self.assertTrue(any(a.op == "SKIP" and "extra user files or directories" in a.detail for a in real_sub), real_sub)
            self.assertTrue(empty_user_dir.is_dir())
            self.assertFalse((plugin_dir / "plugin.json").exists())

            # Reinstalling after uninstall with leftover user dir succeeds without false unmanaged conflict.
            reinstall_acts, reinstall_specs = sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            self.assertEqual(["CREATE", "CREATE"], [a.op for a in reinstall_acts])
            self.assertTrue((plugin_dir / "plugin.json").is_file())
            self.assertTrue((plugin_dir / "rules" / "AGENTS.md").is_file())
            self.assertTrue(empty_user_dir.is_dir())
            ok_hints = sp.format_global_hints(reinstall_specs, is_remove=False, dry_run=False, actions=reinstall_acts)
            self.assertTrue(any("[GLOBAL-ANTIGRAVITY]" in h for h in ok_hints), ok_hints)

    def test_global_preflight_non_utf8_zero_partial_writes_and_pure_skill_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            (fake_home / ".gemini" / "config").mkdir(parents=True)
            (fake_home / ".codex").mkdir(parents=True)
            cp1252_codex = fake_home / ".codex" / "AGENTS.md"
            cp1252_bytes = b"# Regra: caf\xe9\n"
            cp1252_codex.write_bytes(cp1252_bytes)

            # 1. Non-UTF-8 Codex rule aborts BEFORE creating Antigravity plugin files (exit 2, zero partial writes).
            proc_in = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-X",
                    "utf8",
                    str(SCRIPTS_DIR / "setup_project.py"),
                    "--global",
                    "--home",
                    str(fake_home),
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(2, proc_in.returncode, proc_in.stdout.decode("utf-8", "replace"))
            self.assertIn(b"[ERROR]", proc_in.stderr)
            self.assertNotIn(b"Traceback", proc_in.stderr)
            self.assertFalse((fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR).exists())
            self.assertEqual(cp1252_bytes, cp1252_codex.read_bytes())

            # 2. Install Antigravity alone, then --remove-global across both aborts BEFORE deleting Antigravity files.
            sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            plugin_rules = fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR / "rules" / "AGENTS.md"
            self.assertTrue(plugin_rules.is_file())
            proc_rm = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-X",
                    "utf8",
                    str(SCRIPTS_DIR / "setup_project.py"),
                    "--remove-global",
                    "--home",
                    str(fake_home),
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(2, proc_rm.returncode)
            self.assertIn(b"[ERROR]", proc_rm.stderr)
            self.assertTrue(plugin_rules.is_file())
            self.assertEqual(cp1252_bytes, cp1252_codex.read_bytes())

            # 3. Pure --global --remove-human-sync is NOT blocked when unrelated Codex AGENTS.md OR Gemini GEMINI.md is a directory.
            cp1252_codex.unlink()
            cp1252_codex.mkdir()
            (fake_home / ".gemini" / "GEMINI.md").mkdir()
            codex_skill = fake_home / ".codex" / "skills" / "human-sync-gate" / "SKILL.md"
            codex_skill.parent.mkdir(parents=True)
            codex_skill.write_bytes(SKILL_SRC.read_bytes())
            rm_sk_acts, _ = sp.setup_global(REPO_ROOT, fake_home, remove_human_sync=True, stamp="2026-12-11")
            self.assertTrue(any(a.op == "REMOVE" and a.path.endswith("SKILL.md") for a in rm_sk_acts), rm_sk_acts)
            self.assertFalse(codex_skill.exists())
            self.assertTrue(cp1252_codex.is_dir())
            self.assertTrue((fake_home / ".gemini" / "GEMINI.md").is_dir())

    def test_global_roundtrip_blank_lines_fenced_examples_nested_manifest_and_empty_rules_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Trailing blank lines (LF & mixed CRLF+LF) and trailing whitespace appended after block are preserved byte-for-byte.
            home1 = base / "home_bytes"
            (home1 / ".codex").mkdir(parents=True)
            codex_md = home1 / ".codex" / "AGENTS.md"
            for sample in (b"solo\n\n", b"top\r\nbottom\n\n", b"top\r\nbottom\r\n\r\n"):
                codex_md.write_bytes(sample)
                sp.setup_global(REPO_ROOT, home1, tools=["codex"], stamp="2026-12-11")
                sp.remove_global(REPO_ROOT, home1, tools=["codex"])
                self.assertEqual(sample, codex_md.read_bytes(), f"Byte mismatch for {sample!r}")

            # Whitespace-only content appended after the managed block is preserved on uninstall.
            codex_md.write_bytes(b"solo\n")
            sp.setup_global(REPO_ROOT, home1, tools=["codex"], stamp="2026-12-11")
            codex_md.write_bytes(codex_md.read_bytes() + b"\t \r\n")
            sp.remove_global(REPO_ROOT, home1, tools=["codex"])
            self.assertEqual(b"solo\n\t \r\n", codex_md.read_bytes())

            # Pure block + trailing user whitespace keeps the whitespace and does NOT delete the file.
            codex_md.unlink()
            sp.setup_global(REPO_ROOT, home1, tools=["codex"], stamp="2026-12-11")
            codex_md.write_bytes(codex_md.read_bytes() + b"\t \r\n")
            sp.remove_global(REPO_ROOT, home1, tools=["codex"])
            self.assertEqual(b"\t \r\n", codex_md.read_bytes())

            # 2. Fenced code block examples, 4-space indented code examples, and `scope: global-example` are NOT overwritten or deleted;
            #    an unclosed fenced code block is safely skipped without appending unremovable blocks.
            fenced_example = (
                "# Tutorial\n\n"
                "```markdown\n"
                "<!-- fl-ai-universal:start | scope: global | date: 2025-01-01 -->\n"
                "example body\n"
                "<!-- fl-ai-universal:end -->\n"
                "```\n\n"
                "    <!-- fl-ai-universal:start | scope: global | date: 2025-01-02 -->\n"
                "    indented example body\n"
                "    <!-- fl-ai-universal:end -->\n\n"
                "<!-- fl-ai-universal:start | scope: global-example | date: 2025-01-01 -->\n"
                "near-match scope body\n"
                "<!-- fl-ai-universal:end -->\n"
            ).encode("utf-8")
            codex_md.write_bytes(fenced_example)
            acts_f, _ = sp.setup_global(REPO_ROOT, home1, tools=["codex"], stamp="2026-12-11")
            self.assertEqual(["APPEND"], [a.op for a in acts_f])
            self.assertIn(b"example body", codex_md.read_bytes())
            self.assertIn(b"indented example body", codex_md.read_bytes())
            self.assertIn(b"near-match scope body", codex_md.read_bytes())
            acts_fu, _ = sp.remove_global(REPO_ROOT, home1, tools=["codex"])
            self.assertEqual(["UPDATE"], [a.op for a in acts_fu])
            self.assertEqual(fenced_example, codex_md.read_bytes())

            unclosed_fence = b"# User Notes\n\n```python\nprint('still open')\n"
            codex_md.write_bytes(unclosed_fence)
            acts_uf1, specs_uf = sp.setup_global(REPO_ROOT, home1, tools=["codex"], stamp="2026-12-11")
            self.assertEqual(["SKIP"], [a.op for a in acts_uf1])
            self.assertIn("Unclosed fenced code block", acts_uf1[0].detail)
            self.assertEqual(unclosed_fence, codex_md.read_bytes())
            uf_hints = sp.format_global_hints(specs_uf, is_remove=False, dry_run=False, actions=acts_uf1)
            self.assertTrue(any("[GLOBAL-WARN]" in h for h in uf_hints), uf_hints)

            # 3. Antigravity plugins using either official nested manifest (`.antigravity-plugin` or `.gemini-plugin`) are protected.
            for idx, nested_rel in enumerate(sp.ANTIGRAVITY_NESTED_MANIFEST_RELS):
                home_nested = base / f"home_nested_{idx}"
                (home_nested / ".gemini" / "config").mkdir(parents=True)
                pdir = home_nested / sp.ANTIGRAVITY_PLUGIN_REL_DIR
                nested_manifest = pdir / nested_rel
                nested_manifest.parent.mkdir(parents=True)
                nested_bytes = b'{"name": "fl-ai-universal", "version": "1.0.0"}\n'
                nested_manifest.write_bytes(nested_bytes)
                custom_sk = pdir / "skills" / "human-sync-gate" / "SKILL.md"
                custom_sk.parent.mkdir(parents=True)
                custom_sk_bytes = b"# Custom Skill Under Nested Plugin\n"
                custom_sk.write_bytes(custom_sk_bytes)

                acts_ni, specs_ni = sp.setup_global(REPO_ROOT, home_nested, tools=["antigravity"], stamp="2026-12-11")
                self.assertEqual(["SKIP"], [a.op for a in acts_ni])
                self.assertFalse((pdir / "plugin.json").exists())
                self.assertFalse((pdir / "rules" / "AGENTS.md").exists())
                ni_hints = sp.format_global_hints(specs_ni, is_remove=False, dry_run=False, actions=acts_ni)
                self.assertFalse(any("[GLOBAL-ANTIGRAVITY]" in h for h in ni_hints), ni_hints)
                self.assertTrue(any("[GLOBAL-WARN]" in h for h in ni_hints), ni_hints)

                acts_nr, _ = sp.remove_global(REPO_ROOT, home_nested, tools=["antigravity"], force=True)
                self.assertEqual(["SKIP"], [a.op for a in acts_nr])
                self.assertEqual(nested_bytes, nested_manifest.read_bytes())
                self.assertEqual(custom_sk_bytes, custom_sk.read_bytes())

            # 4. Root manifest with extra legal fields (author/disabled) is NOT treated as official manifest.
            home3 = base / "home_extra_fields"
            (home3 / ".gemini" / "config").mkdir(parents=True)
            pdir3 = home3 / sp.ANTIGRAVITY_PLUGIN_REL_DIR
            pdir3.mkdir(parents=True)
            ext_manifest_dict = dict(sp._official_antigravity_manifest_dict())
            ext_manifest_dict["author"] = "someone-else"
            ext_manifest_dict["disabled"] = True
            ext_manifest_bytes = (sp.json.dumps(ext_manifest_dict, indent=2) + "\n").encode("utf-8")
            (pdir3 / "plugin.json").write_bytes(ext_manifest_bytes)
            acts_er, _ = sp.remove_global(REPO_ROOT, home3, tools=["antigravity"])
            self.assertEqual(["SKIP"], [a.op for a in acts_er])
            self.assertEqual(ext_manifest_bytes, (pdir3 / "plugin.json").read_bytes())

            # 5. Skill-only Antigravity install + user empty `rules/` dir: dry-run and real uninstall both report retention.
            home4 = base / "home_empty_rules"
            (home4 / ".gemini" / "config").mkdir(parents=True)
            pdir4 = home4 / sp.ANTIGRAVITY_PLUGIN_REL_DIR
            sp.setup_global(
                REPO_ROOT, home4, tools=["antigravity"], skip_agents=True, with_human_sync=True, stamp="2026-12-11"
            )
            (pdir4 / "rules").mkdir()
            dry_er, _ = sp.remove_global(REPO_ROOT, home4, tools=["antigravity"], dry_run=True)
            self.assertTrue(any(a.op == "SKIP" and "extra user files or directories" in a.detail for a in dry_er), dry_er)
            real_er, _ = sp.remove_global(REPO_ROOT, home4, tools=["antigravity"])
            self.assertTrue(any(a.op == "SKIP" and "extra user files or directories" in a.detail for a in real_er), real_er)
            self.assertTrue((pdir4 / "rules").is_dir())
            self.assertFalse((pdir4 / "plugin.json").exists())

    def test_handoff_dir_global_late_opt_in_update_clear_and_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            (fake_home / ".gemini" / "config").mkdir(parents=True)
            (fake_home / ".codex").mkdir(parents=True)
            (fake_home / ".claude").mkdir(parents=True)  # Present, but NOT installed globally initially!

            custom_handoff = base / "my-handoff-a"
            custom_handoff_b = base / "my-handoff-b"

            # 1. Initial --global --dry-run reports [HANDOFF=UNCONFIGURED] without writing anything.
            p_probe = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--global", "--global-tools", "antigravity,codex", "--home", str(fake_home), "--dry-run",
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_probe.returncode, p_probe.stderr)
            self.assertIn("[HANDOFF=UNCONFIGURED]", p_probe.stdout)
            self.assertFalse((fake_home / ".config").exists())

            # 2. User installs --global WITHOUT handoff first (only Antigravity + Codex).
            p_init = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--global", "--global-tools", "antigravity,codex", "--home", str(fake_home),
                    "--date", "2026-12-14",
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_init.returncode, p_init.stderr)
            ag_rules = fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR / "rules" / "AGENTS.md"
            codex_rules = fake_home / ".codex" / "AGENTS.md"
            claude_rules = fake_home / ".claude" / "CLAUDE.md"
            self.assertTrue(ag_rules.is_file())
            self.assertTrue(codex_rules.is_file())
            self.assertFalse(claude_rules.exists())
            self.assertNotIn("handoff.py", ag_rules.read_text(encoding="utf-8"))
            self.assertNotIn("handoff.py", codex_rules.read_text(encoding="utf-8"))

            # 3. Later, user opts in via standalone --handoff-dir --dry-run (no files created yet).
            p_late_dry = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--handoff-dir", str(custom_handoff), "--home", str(fake_home), "--dry-run",
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_late_dry.returncode, p_late_dry.stderr)
            self.assertIn("[HANDOFF=PREVIEW]", p_late_dry.stdout)
            self.assertIn("[HANDOFF-SYNC]", p_late_dry.stdout)
            self.assertFalse(custom_handoff.exists())
            self.assertFalse((fake_home / ".config" / "fl-ai-universal" / "handoff.json").exists())

            # 4. Execute standalone --handoff-dir: creates dir + handoff.json, updates ONLY installed global tools (NOT Claude!).
            p_late = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--handoff-dir", str(custom_handoff), "--home", str(fake_home), "--date", "2026-12-14",
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_late.returncode, p_late.stderr)
            self.assertIn("[HANDOFF=CONFIGURED]", p_late.stdout)
            self.assertTrue(custom_handoff.is_dir())
            self.assertTrue((fake_home / ".config" / "fl-ai-universal" / "handoff.json").is_file())
            self.assertIn(custom_handoff.resolve().as_posix(), ag_rules.read_text(encoding="utf-8"))
            self.assertIn(custom_handoff.resolve().as_posix(), codex_rules.read_text(encoding="utf-8"))
            self.assertFalse(claude_rules.exists(), "Standalone --handoff-dir must NOT install into uninstalled tools")

            # Put a historical handoff file inside custom_handoff to ensure it is NEVER deleted.
            history_file = custom_handoff / "2026-12-14-demo" / "01-plan-gemini.md"
            history_file.parent.mkdir(parents=True)
            history_file.write_text("# Important History\n", encoding="utf-8")

            # 5. Routine --global upgrade without --handoff-dir MUST preserve existing configured handoff path.
            p_upgrade = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--global", "--global-tools", "antigravity,codex", "--home", str(fake_home), "--date", "2026-12-15",
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_upgrade.returncode, p_upgrade.stderr)
            self.assertIn("[HANDOFF=CONFIGURED]", p_upgrade.stdout)
            self.assertIn(custom_handoff.resolve().as_posix(), ag_rules.read_text(encoding="utf-8"))

            # 6. Change handoff directory via standalone --handoff-dir <new_path>.
            p_change = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--handoff-dir", str(custom_handoff_b), "--home", str(fake_home), "--date", "2026-12-15",
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_change.returncode, p_change.stderr)
            self.assertTrue(custom_handoff_b.is_dir())
            self.assertIn(custom_handoff_b.resolve().as_posix(), ag_rules.read_text(encoding="utf-8"))
            self.assertTrue(history_file.is_file(), "Changing handoff dir must preserve old directory and files")

            # 7. Standalone --clear-handoff-dir removes config & strips global Rule 5 note, keeping user folders intact.
            p_clear = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--clear-handoff-dir", "--home", str(fake_home), "--date", "2026-12-15",
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_clear.returncode, p_clear.stderr)
            self.assertIn("[HANDOFF=CLEARED]", p_clear.stdout)
            self.assertFalse((fake_home / ".config" / "fl-ai-universal" / "handoff.json").exists())
            self.assertNotIn("handoff.py", ag_rules.read_text(encoding="utf-8"))
            self.assertNotIn("handoff.py", codex_rules.read_text(encoding="utf-8"))
            self.assertTrue(history_file.is_file())
            self.assertTrue(custom_handoff_b.is_dir())

            # 8. Re-enable with 'default' (~/.fl-ai-handoff), then test partial vs full --remove-global.
            p_def = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--handoff-dir", "default", "--home", str(fake_home),
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_def.returncode, p_def.stderr)
            default_dir = fake_home / ".fl-ai-handoff"
            self.assertTrue(default_dir.is_dir())
            default_note = default_dir / "keep.md"
            default_note.write_text("keep me\n", encoding="utf-8")

            # Partial --remove-global --global-tools codex keeps handoff.json for Antigravity.
            p_rm_partial = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--remove-global", "--global-tools", "codex", "--home", str(fake_home),
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_rm_partial.returncode, p_rm_partial.stderr)
            self.assertTrue((fake_home / ".config" / "fl-ai-universal" / "handoff.json").is_file())

            # Full --remove-global removes handoff.json while keeping ~/.fl-ai-handoff files intact.
            p_rm_full = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--remove-global", "--home", str(fake_home),
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_rm_full.returncode, p_rm_full.stderr)
            self.assertIn("[HANDOFF=REMOVE]", p_rm_full.stdout)
            self.assertFalse((fake_home / ".config" / "fl-ai-universal" / "handoff.json").exists())
            self.assertTrue(default_note.is_file())

    def test_handoff_dir_project_mode_isolation_and_bad_cli_combinations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            proj = base / "my-proj"
            proj.mkdir()
            ext_handoff = base / "ext-handoff"

            # Project mode + --handoff-dir saves config under $HOME and NEVER writes personal path into project AGENTS.md.
            p_proj = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--target", str(proj), "--handoff-dir", str(ext_handoff), "--home", str(fake_home),
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_proj.returncode, p_proj.stderr)
            self.assertTrue(ext_handoff.is_dir())
            self.assertTrue((fake_home / ".config" / "fl-ai-universal" / "handoff.json").is_file())
            proj_agents = (proj / "AGENTS.md").read_text(encoding="utf-8")
            self.assertNotIn("ext-handoff", proj_agents, "Project AGENTS.md must stay free of personal handoff paths")

            # Dangerous handoff dirs & conflicting CLI combinations must exit 2 before writes.
            fs_root = Path(base.anchor) if base.anchor else Path("/")
            bad_cmds = [
                ["--target", str(proj), "--handoff-dir", str(proj / "inside"), "--home", str(fake_home)],
                ["--handoff-dir", str(fs_root), "--home", str(fake_home)],
                ["--handoff-dir", "~", "--home", str(fake_home)],
                ["--remove-global", "--handoff-dir", str(ext_handoff), "--home", str(fake_home)],
                ["--global", "--remove-human-sync", "--handoff-dir", str(ext_handoff), "--home", str(fake_home)],
                ["--handoff-dir", str(ext_handoff), "--clear-handoff-dir", "--home", str(fake_home)],
                ["--handoff-dir", str(ext_handoff), "--global-tools", "codex", "--home", str(fake_home)],
                ["--target", str(proj), "--home", str(fake_home)],
            ]
            for extra in bad_cmds:
                proc = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"), *extra],
                    text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
                )
                self.assertEqual(2, proc.returncode, f"Expected exit 2 for {extra}, got {proc.returncode}: {proc.stdout}")



class GeneratedRulesBudgetTest(unittest.TestCase):
    """Byte budgets + key-content checks for every generated rules artifact (fixed inputs, LF, UTF-8).

    Budgets only catch growth; the per-artifact content checks catch silently dropped guardrails.
    Fixed paths keep results independent of the real install location.
    """

    SOURCE_REF = "/fixture/fl-ai-universal"
    HANDOFF_DIR = "/fixture/ai-handoff"
    STAMP = "2026-01-01"
    # Post-slimming measurements: full 1855 / append 674 / global 1858 / global+handoff 2029 bytes (x1.1, ceil).
    BUDGETS = {"full": 2041, "append": 742, "global": 2044, "global_handoff": 2232}

    def _artifacts(self) -> dict[str, str]:
        template = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        return {
            "full": sp.build_full_agents_content(template, self.SOURCE_REF, self.STAMP),
            "append": sp.build_append_agents_block(self.SOURCE_REF, self.STAMP),
            "global": sp.build_global_managed_block(template, self.SOURCE_REF, self.STAMP),
            "global_handoff": sp.build_global_managed_block(
                template, self.SOURCE_REF, self.STAMP, handoff_dir=self.HANDOFF_DIR
            ),
        }

    def _numbered(self, text: str) -> list[str]:
        return [line.split(".", 1)[0] for line in text.splitlines() if line[:1].isdigit() and line[1:3] == ". "]

    def test_generated_rules_stay_within_budget_and_keep_key_content(self) -> None:
        for name, text in self._artifacts().items():
            with self.subTest(artifact=name):
                size = len(text.replace("\r\n", "\n").encode("utf-8"))
                self.assertLessEqual(size, self.BUDGETS[name], f"{name} grew to {size} bytes")
                self.assertIn(f"{self.SOURCE_REF}/scripts/safe_diff.py", text)
                self.assertIn(f"{self.SOURCE_REF}/multi-agent.md", text)
                if name == "append":
                    self.assertEqual(["1", "2"], self._numbered(text))
                    continue
                self.assertEqual(["1", "2", "3", "4", "5", "6"], self._numbered(text))
                for keyword in ("Git 边界", "git add .", "ai-scratch", "git status --short", "--stat"):
                    self.assertIn(keyword, text)
                if name.startswith("global"):
                    self.assertIn("项目规则优先", text)
                    self.assertNotIn("本项目构建与测试命令", text)
                else:
                    self.assertIn("本项目构建与测试命令", text)
                if name == "global_handoff":
                    self.assertIn(self.HANDOFF_DIR, text)
                else:
                    self.assertNotIn(self.HANDOFF_DIR, text)

if __name__ == "__main__":
    unittest.main()
