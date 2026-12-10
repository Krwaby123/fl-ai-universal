#!/usr/bin/env python3
"""Unit tests for scripts/setup_project.py."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_diff
import setup_project as sp

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
SKILL_SRC = REPO_ROOT / "skills" / "human-sync-gate" / "SKILL.md"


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

    def test_legacy_full_agents_mixed_eol_exact_migration_preserves_other_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "legacy_full"
            target.mkdir()
            prefix_bytes = (
                "# AGENTS.md（全领域通用极简模板）\r\n"
                "\r\n"
                "1. **Git 边界**：保留原样。\n"
                "5. **省上下文看改动**：`safe_diff.py`。\r\n"
            ).encode("utf-8")
            legacy_line_bytes = (sp.LEGACY_POPUP_RULE_LINE + "\r\n").encode("utf-8")
            suffix_bytes = (
                "7. **本项目构建与测试命令**：`mvn test -Dcustom=1`\n"
                "\r\n"
                "<!-- fl-ai-universal:full | source: fl-ai-universal | date: 2026-12-09 -->\n"
            ).encode("utf-8")
            original_bytes = prefix_bytes + legacy_line_bytes + suffix_bytes
            (target / "AGENTS.md").write_bytes(original_bytes)

            # Default run reports MIGRATE-NEEDED without mutating a single byte.
            acts_default, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-10")
            self.assertEqual(["MIGRATE-NEEDED"], [a.op for a in acts_default])
            self.assertEqual(original_bytes, (target / "AGENTS.md").read_bytes())

            # --migrate-legacy removes ONLY the exact legacy line; every remaining byte stays identical!
            acts_mig, _ = sp.setup_project(REPO_ROOT, target, migrate_legacy=True, stamp="2026-12-10")
            self.assertEqual(["MIGRATE"], [a.op for a in acts_mig])
            self.assertEqual(prefix_bytes + suffix_bytes, (target / "AGENTS.md").read_bytes())

            # Customized line merely containing keyword is NOT deleted even with --migrate-legacy.
            custom_bytes = (
                "# AGENTS.md\r\n"
                "6. **人脑防黑盒双路口**：我自己的定制流程\n"
                "<!-- fl-ai-universal:full | source: fl-ai-universal | date: 2026-12-09 -->\n"
            ).encode("utf-8")
            (target / "AGENTS.md").write_bytes(custom_bytes)
            acts_custom, _ = sp.setup_project(REPO_ROOT, target, migrate_legacy=True, stamp="2026-12-10")
            self.assertEqual(["SKIP"], [a.op for a in acts_custom])
            self.assertEqual(custom_bytes, (target / "AGENTS.md").read_bytes())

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

        # Scenario D: --remove-human-sync + --migrate-legacy is explicitly rejected with zero writes.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "conflict"
            target.mkdir()
            with self.assertRaises(ValueError):
                sp.setup_project(REPO_ROOT, target, remove_human_sync=True, migrate_legacy=True)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-X",
                    "utf8",
                    str(SCRIPTS_DIR / "setup_project.py"),
                    "--target",
                    str(target),
                    "--remove-human-sync",
                    "--migrate-legacy",
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(2, proc.returncode, proc.stdout.decode("utf-8", "replace"))
            self.assertIn(b"[ERROR]", proc.stderr)
            self.assertEqual([], list(target.rglob("*")))


if __name__ == "__main__":
    unittest.main()
