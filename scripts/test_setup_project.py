#!/usr/bin/env python3
"""Unit tests for scripts/setup_project.py."""
from __future__ import annotations

import hashlib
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

# A real official release of the retired human-sync-gate skill; its hash must stay in RETIRED_SKILL_LF_SHA256.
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


def setUpModule() -> None:
    # Even a project-only install takes a per-home writer lock. Isolate subprocesses too.
    home = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(home.cleanup)
    env = mock.patch.dict(os.environ, HOME=home.name, USERPROFILE=home.name)
    env.start()
    unittest.addModuleCleanup(env.stop)


class SetupProjectTest(unittest.TestCase):
    def test_config_writers_share_one_gate_and_previews_never_acquire_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, project = base / "home", base / "repo"
            project.mkdir()
            (home / ".codex").mkdir(parents=True)
            with mock.patch.object(sp, "_acquire_target_locks", wraps=sp._acquire_target_locks) as lock:
                operations = (
                    (sp.setup_global, (REPO_ROOT, home), {}),
                    (sp.setup_project, (REPO_ROOT, project), {"home_dir": home}),
                    (sp.configure_handoff_standalone, (REPO_ROOT, home), {"handoff_dir": "default"}),
                    (sp.update_managed, (REPO_ROOT, home), {"target_root": project}),
                    (sp.remove_global, (home,), {}),
                )
                for op, args, kw in operations:
                    with self.subTest(operation=op.__name__):
                        lock.reset_mock()
                        op(*args, **kw, dry_run=True)
                        lock.assert_not_called()
                        op(*args, **kw)
                        self.assertEqual((home, [home / sp.LOCK_REL_DIR / "config-writer"]),
                                         lock.call_args_list[0].args)
                        self.assertEqual(2 if op == sp.update_managed else 1, lock.call_count)

    def test_team_full_and_append_are_portable_and_have_a_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            for variant in ("full", "append"):
                project = base / variant
                project.mkdir()
                rules = project / "AGENTS.md"
                if variant == "append":
                    rules.write_bytes(b"Team rules\n")
                sp.setup_project(REPO_ROOT, project, portable=True, home_dir=base)
                body = rules.read_text(encoding="utf-8")
                self.assertNotIn(REPO_ROOT.as_posix(), body)
                for token in ("mode: portable", "占位符", "<fl-ai-universal>/scripts/safe_diff.py",
                              "git status --short", "暂存", "盲读大文件"):
                    self.assertIn(token, body)
                self.assertEqual("UP-TO-DATE", sp.update_managed(
                    REPO_ROOT, base, include_global=False, target_root=project, dry_run=True
                ).status)

    def test_default_install_only_agents_and_retired_flags_rejected(self) -> None:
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

            # Retired flags and abbreviations are rejected by argparse before any write.
            agents_before = (target / "AGENTS.md").read_bytes()
            for retired in (
                ["--with-human-sync"],
                ["--remove-human-sync"],
                ["--skip-agents"],
                ["--date", "2026-12-12"],
                ["--dry"],
            ):
                with self.subTest(flags=retired):
                    proc = subprocess.run(
                        [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"), "--target", str(target), *retired],
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(2, proc.returncode)
                    self.assertEqual(agents_before, (target / "AGENTS.md").read_bytes())
                    self.assertFalse((target / ".agents").exists())

    def test_dry_run_writes_zero_bytes_and_no_pycache_in_source_or_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_copy = Path(tmp) / "src_repo"
            shutil.copytree(REPO_ROOT / "scripts", src_copy / "scripts", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            (src_copy / "templates").mkdir()
            shutil.copy2(REPO_ROOT / sp.TEMPLATE_REL_PATH, src_copy / sp.TEMPLATE_REL_PATH)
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
            # 1. An authentic historical 3eea59b (2026-12-09) block upgrades in place preserving outer bytes verbatim.
            official_old_block = sp._render_legacy_append_v1(REPO_ROOT.as_posix(), "2026-12-09").encode("utf-8")
            after_bytes = b"\r\n# Footer kept byte-exact\r\n"
            (target / "AGENTS.md").write_bytes(before_bytes + official_old_block + after_bytes)

            actions, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-10")
            self.assertEqual(["UPDATE"], [a.op for a in actions])
            updated_bytes = (target / "AGENTS.md").read_bytes()
            self.assertTrue(updated_bytes.startswith(before_bytes))
            self.assertTrue(updated_bytes.endswith(after_bytes))
            self.assertNotIn("人脑防黑盒双路口".encode("utf-8"), updated_bytes)
            self.assertIn(b"sha256:", updated_bytes)

            rerun, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-11")
            self.assertEqual(["SKIP"], [a.op for a in rerun])

            # 2. A customized / abbreviated legacy block is protected (USER-MODIFIED, zero writes).
            custom_old_block = (
                "<!-- fl-ai-universal:start | source: fl-ai-universal | date: 2026-12-09 -->\n"
                "---\n\n"
                "## fl-ai-universal 接入补充（2026-12-09 · 来自 fl-ai-universal）\n\n"
                "3. **人脑防黑盒双路口**：用户自定义改写。\n"
                "<!-- fl-ai-universal:end -->"
            ).encode("utf-8")
            custom_payload = before_bytes + custom_old_block + after_bytes
            (target / "AGENTS.md").write_bytes(custom_payload)
            prot, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-11")
            self.assertEqual(["SKIP"], [a.op for a in prot])
            self.assertIn("USER-MODIFIED", prot[0].detail)
            self.assertEqual(custom_payload, (target / "AGENTS.md").read_bytes())

    def test_retired_skill_cleanup_is_hash_gated_across_scopes(self) -> None:
        self.assertEqual(3, len(sp.RETIRED_SKILL_LF_SHA256))
        self.assertIn(sp._lf_sha256(PREVIOUS_SKILL_LF), sp.RETIRED_SKILL_LF_SHA256)
        custom = PREVIOUS_SKILL_LF + b"Owner's additional instructions.\n"
        codex_skill_rel = Path(".codex") / "skills" / "human-sync-gate" / "SKILL.md"

        for eol in (b"\n", b"\r\n"):
            with self.subTest(eol=eol), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                skill = home / codex_skill_rel
                skill.parent.mkdir(parents=True)
                official_bytes = PREVIOUS_SKILL_LF.replace(b"\n", eol)
                custom_bytes = custom.replace(b"\n", eol)
                skill.write_bytes(official_bytes)

                # --global only reports an official copy: no REMOVE in preview or real run, bytes untouched.
                for dry in (True, False):
                    acts, _ = sp.setup_global(REPO_ROOT, home, tools=["codex"], dry_run=dry)
                    ops = [(a.op, a.path) for a in acts]
                    self.assertIn(("RETIRED-FOUND", str(skill)), ops)
                    self.assertNotIn(("REMOVE", str(skill)), ops)
                    self.assertEqual(official_bytes, skill.read_bytes())

                # A customized copy survives --remove-global.
                skill.write_bytes(custom_bytes)
                acts, _ = sp.remove_global(home, tools=["codex"])
                self.assertIn(("SKIP", str(skill)), [(a.op, a.path) for a in acts])
                self.assertEqual(custom_bytes, skill.read_bytes())

                # --remove-global removes an official copy (no source SKILL.md needed).
                skill.write_bytes(official_bytes)
                acts, _ = sp.remove_global(home, tools=["codex"])
                self.assertIn(("REMOVE", str(skill)), [(a.op, a.path) for a in acts])
                self.assertFalse((home / ".codex" / "skills").exists())

        # Project mode only reports a retired copy and never modifies it.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "proj"
            skill = target / sp.RETIRED_SKILL_PROJECT_REL
            skill.parent.mkdir(parents=True)
            skill.write_bytes(PREVIOUS_SKILL_LF)
            acts, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-10")
            self.assertEqual(["CREATE", "RETIRED-FOUND"], [a.op for a in acts])
            self.assertEqual(PREVIOUS_SKILL_LF, skill.read_bytes())

    def test_local_exclude_after_install_preserves_bytes_and_only_ignores_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_git_repo(repo)
            exclude = repo / ".git/info/exclude"
            original = "我的日志.log\r\n*.bak".encode("gbk")
            exclude.write_bytes(original)
            sp.setup_project(REPO_ROOT, repo)
            (repo / "module").mkdir()
            (repo / "module/AGENTS.md").write_bytes(b"module rules")

            preview, _ = sp.setup_project(REPO_ROOT, repo, exclude_local_git=True, dry_run=True)
            self.assertEqual("APPEND", preview[-1].op)
            self.assertEqual(original, exclude.read_bytes())
            actions, _ = sp.setup_project(REPO_ROOT, repo, exclude_local_git=True)
            self.assertEqual(preview, actions)
            installed = exclude.read_bytes()
            self.assertTrue(installed.startswith(original + b"\n"))
            self.assertTrue(installed.endswith(b"\n/AGENTS.md\n"))
            self.assertEqual("AGENTS.md\n", _git(repo, "check-ignore", "--", "AGENTS.md").stdout)
            self.assertEqual("?? module/AGENTS.md\n", _git(repo, "status", "--short", "-uall").stdout)
            again, _ = sp.setup_project(REPO_ROOT, repo, exclude_local_git=True)
            self.assertEqual("SKIP", again[-1].op)
            self.assertIn("already ignores", again[-1].detail)
            self.assertEqual(installed, exclude.read_bytes())

    def test_local_exclude_does_not_modify_tracked_or_explicitly_included_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_git_repo(repo)
            exclude = repo / ".git/info/exclude"
            original = exclude.read_bytes()
            rules = repo / "AGENTS.md"
            team = b"# Team rules\r\n"
            rules.write_bytes(team)
            (repo / ".gitignore").write_bytes(b"!/AGENTS.md\n")
            for reason in ("explicitly included", "already tracked"):
                if reason == "already tracked":
                    _git(repo, "add", "--", "AGENTS.md")
                for preview in (True, False):
                    with self.subTest(reason=reason, preview=preview):
                        acts, _ = sp.setup_project(REPO_ROOT, repo, exclude_local_git=True, dry_run=preview)
                        self.assertEqual(["SKIP"], [a.op for a in acts])
                        self.assertIn(reason, acts[0].detail)
                        self.assertEqual(team, rules.read_bytes())
                        self.assertEqual(original, exclude.read_bytes())
            # The ordinary project install remains available without the local-only option.
            acts, _ = sp.setup_project(REPO_ROOT, repo)
            self.assertEqual("APPEND", acts[0].op)
            self.assertTrue(rules.read_bytes().startswith(team))

    def test_local_exclude_recognizes_tracked_case_alias_on_insensitive_filesystems(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_git_repo(repo)
            lower = repo / "agents.md"
            lower.write_bytes(b"team rules")
            _git(repo, "add", "--", "agents.md")
            aliases_root = (repo / "AGENTS.md").is_file()
            acts, _ = sp.setup_project(REPO_ROOT, repo, exclude_local_git=True)
            if aliases_root:
                self.assertEqual(["SKIP"], [a.op for a in acts])
                self.assertIn("already tracked", acts[0].detail)
            else:
                self.assertEqual(["CREATE", "APPEND"], [a.op for a in acts])
            self.assertEqual(b"team rules", lower.read_bytes())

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
        template = (REPO_ROOT / sp.TEMPLATE_REL_PATH).read_text(encoding="utf-8")
        block = sp.build_append_agents_block(spaced, "2026-12-10", template_text=template)
        self.assertIn(f'"{spaced}/scripts/safe_diff.py"', block)
        self.assertIn(f'"{spaced}/multi-agent.md"', block)

        full = sp.build_full_agents_content(template, spaced, "2026-12-10")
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
            self.assertIn("无 Git 时按清单和可用基线核对", (plain / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertFalse((plain / ".git").exists())

    def test_v111_project_rules_upgrade_preserves_user_changes(self) -> None:
        old = next(t for v, _, _, _, t in sp.HISTORICAL_TEMPLATES if v == "b5833ae")
        self.assertEqual(hashlib.sha256(old.encode()).hexdigest(),
                         "58c1ec9600cd4bd8e8a1c040b3676c0225c77e246d3742ae059b1b14c5590e40")
        current = (REPO_ROOT / sp.TEMPLATE_REL_PATH).read_text(encoding="utf-8")
        source = "D:/My Tools/releases/" + "a" * 40

        def evaluate(raw: str):
            return sp._evaluate_project_agents_update(
                raw, current_repo_posix=source, template_text=current, stamp="2027-01-01",
                allow_multi_consolidate=False, allow_markerless_official=True,
            )

        managed = sp.build_full_agents_content(old, source, "2026-12-29").replace(
            "<按当前项目替换为真实构建 / 单测 / lint 命令>", "make test"
        )
        for raw in (old, managed):
            with self.subTest(managed=raw == managed):
                op, updated, _, _ = evaluate(raw)
                self.assertEqual("UPDATE", op)
                self.assertIn("提交、推送须负责人分别授权", updated)
                self.assertIn("无 Git 时按清单和可用基线核对", updated)
                self.assertEqual("UP-TO-DATE", evaluate(updated)[3])
                self.assertEqual(("SKIP", None), evaluate(raw.replace("Git 边界", "个人规则"))[:2])
        self.assertIn("make test", evaluate(managed)[1])

    def test_refuses_self_target_and_missing_target(self) -> None:
        with self.assertRaises(ValueError):
            sp.setup_project(REPO_ROOT, REPO_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist"
            with self.assertRaises(FileNotFoundError):
                sp.setup_project(REPO_ROOT, missing)

    def test_retired_skill_probe_never_follows_links_out_of_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside = base / "outside_agents"
            ext_skill = outside / "skills" / "human-sync-gate" / "SKILL.md"
            ext_skill.parent.mkdir(parents=True)
            ext_skill.write_bytes(PREVIOUS_SKILL_LF)

            target = base / "proj"
            target.mkdir()
            if not _create_dir_link(target / ".agents", outside):
                self.skipTest("neither Windows junction nor symlink creation permitted")
            projects = [target]
            nested = base / "proj_nested"
            (nested / ".agents").mkdir(parents=True)
            if _create_dir_link(nested / ".agents" / "skills", outside / "skills"):
                projects.append(nested)

            for proj in projects:
                with self.subTest(project=proj.name):
                    acts, _ = sp.setup_project(REPO_ROOT, proj, stamp="2026-12-10")
                    self.assertEqual(["CREATE"], [a.op for a in acts])
                    self.assertEqual(PREVIOUS_SKILL_LF, ext_skill.read_bytes())

    def test_force_refreshes_full_agents_copy_only_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "custom_proj"
            target.mkdir()
            sp.setup_project(REPO_ROOT, target, stamp="2026-12-09")
            agents_path = target / "AGENTS.md"
            custom_agents_bytes = (
                agents_path.read_text(encoding="utf-8")
                .replace("<按当前项目替换为真实构建 / 单测 / lint 命令>", "`pytest -q --strict`")
                .encode("utf-8")
            )
            agents_path.write_bytes(custom_agents_bytes)

            keep, _ = sp.setup_project(REPO_ROOT, target, stamp="2026-12-10")
            self.assertEqual(["SKIP"], [a.op for a in keep])
            self.assertEqual(custom_agents_bytes, agents_path.read_bytes())

            refresh, _ = sp.setup_project(REPO_ROOT, target, force=True, stamp="2026-12-10")
            self.assertEqual(["UPDATE"], [a.op for a in refresh])
            self.assertNotIn("pytest -q --strict", agents_path.read_text(encoding="utf-8"))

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
            self.assertIn("fl-ai-universal:start | scope: global", rules_text)
            self.assertIn("sha256:", rules_text)

            codex_after = codex_agents.read_bytes()
            self.assertTrue(codex_after.startswith(codex_orig))
            self.assertIn(b"fl-ai-universal:start | scope: global", codex_after)
            self.assertTrue(claude_md.is_file())

            # 3. Re-running with a different date is idempotent (all SKIP).
            acts_again, _ = sp.setup_global(REPO_ROOT, fake_home, stamp="2026-12-12")
            self.assertTrue(all(a.op == "SKIP" for a in acts_again), acts_again)

            # 4. Official retired skills left by older versions are cleaned up by --remove-global.
            for skill in (
                plugin_skill,
                fake_home / ".codex" / "skills" / "human-sync-gate" / "SKILL.md",
                fake_home / ".claude" / "skills" / "human-sync-gate" / "SKILL.md",
            ):
                skill.parent.mkdir(parents=True)
                skill.write_bytes(PREVIOUS_SKILL_LF)

            # 5. --remove-global cleanly removes Antigravity plugin, restores Codex byte-for-byte, removes pure-managed Claude file & skills.
            rm_acts, _ = sp.remove_global(fake_home)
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
            sp.setup_global(REPO_ROOT, fake_home, tools=["codex", "gemini"], stamp="2026-12-11")

            after_user = b"\n# Bottom Rules\nAdded after install.\n"
            codex_agents.write_bytes(codex_agents.read_bytes() + after_user)

            # Gemini CLI got its global block in ~/.gemini/GEMINI.md.
            gemini_md = fake_home / ".gemini" / "GEMINI.md"
            self.assertTrue(gemini_md.is_file())

            # --remove-global removes managed block while preserving exact bytes (both CRLF and LF) of top & bottom sections.
            sp.remove_global(fake_home, tools=["codex", "gemini"])
            self.assertEqual(before_user + after_user, codex_agents.read_bytes())
            self.assertFalse(gemini_md.exists())

            # Scenario B: Antigravity plugin with an extra user file keeps the extra file on --remove-global (both dry-run and real).
            sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            plugin_dir = fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR
            extra_user_file = plugin_dir / "my_notes.md"
            extra_user_file.write_text("do not delete me\n", encoding="utf-8")

            dry_rm, _ = sp.remove_global(fake_home, tools=["antigravity"], dry_run=True)
            self.assertTrue(any(a.op == "SKIP" and "extra user files" in a.detail for a in dry_rm), dry_rm)
            self.assertTrue((plugin_dir / "rules" / "AGENTS.md").is_file())

            real_rm, _ = sp.remove_global(fake_home, tools=["antigravity"])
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

            rm_prot, _ = sp.remove_global(fake_home, tools=["antigravity"])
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
                    sp.remove_global(fake_home, dry_run=True)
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
                ["--remove-global", "--force", "--home", str(empty_home)],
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

            acts_rm, _ = sp.remove_global(fake_home, tools=["codex"])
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
            acts_un, _ = sp.remove_global(fake_home, tools=["codex"])
            self.assertEqual(["UPDATE"], [a.op for a in acts_un])
            self.assertEqual(inline_bytes, codex_agents.read_bytes())

            # 3. Paired markers alone do not establish ownership. Keep ambiguous files byte-for-byte.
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
            for dry in (True, False):
                acts_rm_dup, _ = sp.remove_global(fake_home, tools=["codex"], dry_run=dry)
                self.assertEqual(["SKIP"], [a.op for a in acts_rm_dup])
                self.assertIn("MULTI-BLOCK", acts_rm_dup[0].detail)
                self.assertEqual(dup_bytes, codex_agents.read_bytes())

            # With a single verified global block, the middle text and project-scoped block still survive.
            outside = dup_bytes[dup_bytes.index(b"# User Middle") : dup_bytes.rindex(b"<!-- fl-ai-universal:start")]
            codex_agents.write_bytes(outside)
            sp.setup_global(REPO_ROOT, fake_home, tools=["codex"])
            acts_rm, _ = sp.remove_global(fake_home, tools=["codex"])
            self.assertEqual(["UPDATE"], [a.op for a in acts_rm])
            self.assertEqual(outside, codex_agents.read_bytes())

    def test_uninstall_protects_modified_and_ambiguous_global_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            for tool in ("codex", "claude", "gemini"):
                (home / sp.GLOBAL_TOOL_SPECS[tool].detect_rel_dir).mkdir()
            template = (REPO_ROOT / sp.TEMPLATE_REL_PATH).read_text(encoding="utf-8")
            block = sp.build_global_managed_block(template, REPO_ROOT.as_posix(), "2026-12-15")
            cases = [
                ("codex", block.replace("实跑举证", "我的验证规范"), "USER-MODIFIED"),
                ("claude", block.replace("sha256:", "note: custom | sha256:"), "USER-MODIFIED"),
                ("gemini", block + "\n\n" + block, "MULTI-BLOCK"),
            ]
            for tool, content, code in cases:
                with self.subTest(tool=tool):
                    rules = home / sp.GLOBAL_TOOL_SPECS[tool].rules_rel_path
                    original = (content + "\n").encode("utf-8")
                    rules.write_bytes(original)
                    for dry in (True, False):
                        acts, specs = sp.remove_global(home, tools=[tool], dry_run=dry)
                        self.assertEqual(["SKIP"], [a.op for a in acts])
                        self.assertIn(code, acts[0].detail)
                        self.assertEqual(original, rules.read_bytes())
                        hints = sp.format_global_hints(specs, is_remove=True, dry_run=dry, actions=acts)
                        self.assertTrue(any("[GLOBAL-WARN]" in h for h in hints))
                        self.assertFalse(any("干净卸载" in h or "已完成全局卸载" in h for h in hints))

    def test_uninstall_requires_exact_legacy_global_block_or_plugin_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            (home / ".codex").mkdir()
            (home / ".gemini" / "config").mkdir(parents=True)
            sp.setup_global(REPO_ROOT, home, tools=["antigravity"])
            plugin = home / sp.ANTIGRAVITY_PLUGIN_REL_DIR
            rules = plugin / "rules" / "AGENTS.md"
            manifest = plugin / "plugin.json"
            manifest_bytes = manifest.read_bytes()
            skill = plugin / "skills" / "human-sync-gate" / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_bytes(PREVIOUS_SKILL_LF)
            shared = home / ".codex" / "AGENTS.md"
            modern = rules.read_text(encoding="utf-8")
            template = next(t for v, _, _, _, t in sp.HISTORICAL_TEMPLATES if v == "501c7f0")
            shared_block = sp._render_legacy_global_block(
                template, REPO_ROOT.as_posix(), "2026-12-17", handoff_dir=None, handoff_style="aad18f0"
            )
            legacy = sp._render_legacy_global_plugin_full(
                template, "<fl-ai-universal>", "2026-12-17", handoff_dir=None, handoff_style="aad18f0"
            )
            marker = legacy.splitlines()[-1]
            edited = shared_block.replace("<!-- fl-ai-universal:end -->", "Keep this!\n<!-- fl-ai-universal:end -->")
            shared.write_bytes(edited.encode("utf-8"))
            for content in (
                modern.replace("实跑举证", "我的验证规范"),
                modern + marker + "\n",
                legacy + "\n# My own notes\n",
                f"# Tutorial\n~~~md\n{marker}\n~~~\n",
                f"# Custom plugin\n{marker}\n",
            ):
                with self.subTest(content=content[:28]):
                    original = content.encode("utf-8")
                    rules.write_bytes(original)
                    for dry in (True, False):
                        acts, _ = sp.remove_global(home, dry_run=dry)
                        self.assertEqual(["SKIP", "SKIP"], [a.op for a in acts])
                        self.assertEqual(edited.encode("utf-8"), shared.read_bytes())
                        self.assertEqual(original, rules.read_bytes())
                        self.assertEqual(manifest_bytes, manifest.read_bytes())
                        self.assertEqual(PREVIOUS_SKILL_LF, skill.read_bytes())

            # A verified block does not grant ownership of a different plugin's manifest or skill.
            rules.write_bytes(modern.encode("utf-8"))
            custom_manifest = b'{"name":"fl-ai-universal","author":"local"}'
            manifest.write_bytes(custom_manifest)
            for dry in (True, False):
                acts, _ = sp.remove_global(home, tools=["antigravity"], dry_run=dry)
                self.assertEqual(["SKIP"], [a.op for a in acts])
                self.assertEqual(modern.encode("utf-8"), rules.read_bytes())
                self.assertEqual(custom_manifest, manifest.read_bytes())
                self.assertEqual(PREVIOUS_SKILL_LF, skill.read_bytes())

            manifest.write_bytes(manifest_bytes)
            shared.write_bytes(("# Mine\r\n\r\n" + shared_block + "\n").encode("utf-8"))
            rules.write_bytes(("\ufeff" + legacy.replace("\n", "\r\n")).encode("utf-8"))
            preview, _ = sp.remove_global(home, dry_run=True)
            self.assertTrue(rules.is_file())
            applied, _ = sp.remove_global(home)
            self.assertEqual(preview, applied)
            self.assertFalse(plugin.exists())
            self.assertEqual(b"# Mine\r\n", shared.read_bytes())

    def test_global_antigravity_ownership_retired_skill_and_empty_subdir_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            (fake_home / ".gemini" / "config").mkdir(parents=True)
            plugin_dir = fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR

            # 1. Custom plugin sharing name + displayName (different version/description) is protected on --remove-global.
            plugin_dir.mkdir(parents=True)
            custom_manifest = (
                '{\n  "name": "fl-ai-universal",\n  "displayName": "FL AI Universal",\n'
                '  "description": "My own custom plugin",\n  "version": "9.9.9"\n}\n'
            ).encode("utf-8")
            (plugin_dir / "plugin.json").write_bytes(custom_manifest)
            (plugin_dir / "skills" / "human-sync-gate").mkdir(parents=True)
            custom_skill = b"# My Custom Skill Inside Custom Plugin\n"
            (plugin_dir / "skills" / "human-sync-gate" / "SKILL.md").write_bytes(custom_skill)

            dry_rm, _ = sp.remove_global(fake_home, tools=["antigravity"], dry_run=True)
            self.assertEqual(["SKIP"], [a.op for a in dry_rm])
            real_rm, _ = sp.remove_global(fake_home, tools=["antigravity"])
            self.assertEqual(["SKIP"], [a.op for a in real_rm])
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

            # 2. Managed plugin carrying an official retired skill: --global only reports it, --remove-global cleans everything.
            sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            plugin_skill = plugin_dir / "skills" / "human-sync-gate" / "SKILL.md"
            plugin_skill.parent.mkdir(parents=True)
            plugin_skill.write_bytes(PREVIOUS_SKILL_LF)
            up_acts, _ = sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            self.assertEqual(["SKIP", "SKIP", "RETIRED-FOUND"], [a.op for a in up_acts])
            self.assertEqual(PREVIOUS_SKILL_LF, plugin_skill.read_bytes())
            sp.remove_global(fake_home, tools=["antigravity"])
            self.assertFalse(plugin_dir.exists())

            # 3. Uninstall leaving an empty user subdir reports retention in BOTH dry-run and real run, and subsequent --global reinstalls cleanly.
            sp.setup_global(REPO_ROOT, fake_home, tools=["antigravity"], stamp="2026-12-11")
            empty_user_dir = plugin_dir / "my_empty_folder"
            empty_user_dir.mkdir()

            dry_sub, _ = sp.remove_global(fake_home, tools=["antigravity"], dry_run=True)
            self.assertTrue(any(a.op == "SKIP" and "extra user files or directories" in a.detail for a in dry_sub), dry_sub)
            real_sub, _ = sp.remove_global(fake_home, tools=["antigravity"])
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

    def test_global_preflight_non_utf8_zero_partial_writes(self) -> None:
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


    def test_global_roundtrip_blank_lines_fenced_examples_and_nested_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Trailing blank lines (LF & mixed CRLF+LF) and trailing whitespace appended after block are preserved byte-for-byte.
            home1 = base / "home_bytes"
            (home1 / ".codex").mkdir(parents=True)
            codex_md = home1 / ".codex" / "AGENTS.md"
            for sample in (b"solo\n\n", b"top\r\nbottom\n\n", b"top\r\nbottom\r\n\r\n"):
                codex_md.write_bytes(sample)
                sp.setup_global(REPO_ROOT, home1, tools=["codex"], stamp="2026-12-11")
                sp.remove_global(home1, tools=["codex"])
                self.assertEqual(sample, codex_md.read_bytes(), f"Byte mismatch for {sample!r}")

            # Whitespace-only content appended after the managed block is preserved on uninstall.
            codex_md.write_bytes(b"solo\n")
            sp.setup_global(REPO_ROOT, home1, tools=["codex"], stamp="2026-12-11")
            codex_md.write_bytes(codex_md.read_bytes() + b"\t \r\n")
            sp.remove_global(home1, tools=["codex"])
            self.assertEqual(b"solo\n\t \r\n", codex_md.read_bytes())

            # Pure block + trailing user whitespace keeps the whitespace and does NOT delete the file.
            codex_md.unlink()
            sp.setup_global(REPO_ROOT, home1, tools=["codex"], stamp="2026-12-11")
            codex_md.write_bytes(codex_md.read_bytes() + b"\t \r\n")
            sp.remove_global(home1, tools=["codex"])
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
            acts_fu, _ = sp.remove_global(home1, tools=["codex"])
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

                acts_nr, _ = sp.remove_global(home_nested, tools=["antigravity"])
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
            acts_er, _ = sp.remove_global(home3, tools=["antigravity"])
            self.assertEqual(["SKIP"], [a.op for a in acts_er])
            self.assertEqual(ext_manifest_bytes, (pdir3 / "plugin.json").read_bytes())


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

            # Official retired skills left by an older version must survive every handoff/upgrade step below.
            official_crlf = PREVIOUS_SKILL_LF.replace(b"\n", b"\r\n")
            retired_skills = [
                fake_home / sp.ANTIGRAVITY_PLUGIN_REL_DIR / "skills" / "human-sync-gate" / "SKILL.md",
                fake_home / ".codex" / "skills" / "human-sync-gate" / "SKILL.md",
            ]
            for skill in retired_skills:
                skill.parent.mkdir(parents=True)
                skill.write_bytes(official_crlf)

            def assert_skills_untouched(proc: subprocess.CompletedProcess) -> None:
                for skill in retired_skills:
                    self.assertNotIn(f"[REMOVE] {skill}", proc.stdout)
                    self.assertEqual(official_crlf, skill.read_bytes())

            # 3. Later, user opts in via standalone --handoff-dir --dry-run (no files created yet).
            p_late_dry = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--handoff-dir", str(custom_handoff), "--home", str(fake_home), "--dry-run",
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_late_dry.returncode, p_late_dry.stderr)
            assert_skills_untouched(p_late_dry)
            self.assertIn("[HANDOFF=PREVIEW]", p_late_dry.stdout)
            self.assertIn("[HANDOFF-SYNC]", p_late_dry.stdout)
            self.assertEqual(2, p_late_dry.stdout.count("[RETIRED-FOUND]"))
            self.assertFalse(custom_handoff.exists())
            self.assertFalse((fake_home / ".config" / "fl-ai-universal" / "handoff.json").exists())

            # 4. Execute standalone --handoff-dir: creates dir + handoff.json, updates ONLY installed global tools (NOT Claude!).
            p_late = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--handoff-dir", str(custom_handoff), "--home", str(fake_home),
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_late.returncode, p_late.stderr)
            assert_skills_untouched(p_late)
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
                    "--global", "--global-tools", "antigravity,codex", "--home", str(fake_home),
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_upgrade.returncode, p_upgrade.stderr)
            assert_skills_untouched(p_upgrade)
            self.assertIn("[HANDOFF=CONFIGURED]", p_upgrade.stdout)
            self.assertIn(custom_handoff.resolve().as_posix(), ag_rules.read_text(encoding="utf-8"))

            # 6. Change handoff directory via standalone --handoff-dir <new_path>.
            p_change = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--handoff-dir", str(custom_handoff_b), "--home", str(fake_home),
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_change.returncode, p_change.stderr)
            assert_skills_untouched(p_change)
            self.assertTrue(custom_handoff_b.is_dir())
            self.assertIn(custom_handoff_b.resolve().as_posix(), ag_rules.read_text(encoding="utf-8"))
            self.assertTrue(history_file.is_file(), "Changing handoff dir must preserve old directory and files")

            # 7. Standalone --clear-handoff-dir removes config & strips global Rule 5 note, keeping user folders intact.
            p_clear = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--clear-handoff-dir", "--home", str(fake_home),
                ],
                text=True, encoding="utf-8", errors="replace", capture_output=True, check=False,
            )
            self.assertEqual(0, p_clear.returncode, p_clear.stderr)
            assert_skills_untouched(p_clear)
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
            assert_skills_untouched(p_def)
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
            self.assertFalse(retired_skills[1].exists())
            self.assertEqual(official_crlf, retired_skills[0].read_bytes())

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
            self.assertFalse(retired_skills[0].exists())

    def test_project_mode_reports_global_overlap_only_when_global_installed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            (fake_home / ".claude").mkdir(parents=True)
            proj = base / "my-proj"
            proj.mkdir()
            cmd = [
                sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                "--target", str(proj), "--home", str(fake_home), "--dry-run",
            ]
            run = dict(text=True, encoding="utf-8", errors="replace", capture_output=True, check=False)

            p_before = subprocess.run(cmd, **run)
            self.assertEqual(0, p_before.returncode, p_before.stderr)
            self.assertNotIn("[GLOBAL-OVERLAP]", p_before.stdout)

            p_global = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--global", "--global-tools", "claude", "--home", str(fake_home),
                ],
                **run,
            )
            self.assertEqual(0, p_global.returncode, p_global.stderr)

            p_after = subprocess.run(cmd, **run)
            self.assertEqual(0, p_after.returncode, p_after.stderr)
            self.assertIn("[GLOBAL-OVERLAP]", p_after.stdout)
            self.assertIn("Claude Code", p_after.stdout)
            self.assertFalse((proj / "AGENTS.md").exists(), "--dry-run must stay zero-write")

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
    # Fixed ceilings leave about one short clarification (64–85 UTF-8 bytes) beyond 9e17eee.
    # Do not move them with each edit. Plugins share the corresponding global limits.
    BUDGETS = {"full": 2702, "append": 1400, "global": 2660, "global_handoff": 2820}
    BODY_BUDGETS = {"full": 2430, "append": 1210, "global": 2480, "global_handoff": 2640}

    def _artifacts(self) -> dict[str, str]:
        template = (REPO_ROOT / sp.TEMPLATE_REL_PATH).read_text(encoding="utf-8")
        return {
            "full": sp.build_full_agents_content(template, self.SOURCE_REF, self.STAMP),
            "append": sp.build_append_agents_block(self.SOURCE_REF, self.STAMP, template_text=template),
            "global": sp.build_global_managed_block(template, self.SOURCE_REF, self.STAMP),
            "plugin": sp.build_global_plugin_agents_content(template, self.SOURCE_REF, self.STAMP),
            "plugin_handoff": sp.build_global_plugin_agents_content(
                template, self.SOURCE_REF, self.STAMP, handoff_dir=self.HANDOFF_DIR
            ),
            "global_handoff": sp.build_global_managed_block(
                template, self.SOURCE_REF, self.STAMP, handoff_dir=self.HANDOFF_DIR
            ),
        }

    def _numbered(self, text: str) -> list[str]:
        return [line.split(".", 1)[0] for line in text.splitlines() if line[:1].isdigit() and line[1:3] == ". "]

    def test_generated_rules_stay_within_budget(self) -> None:
        for name, text in self._artifacts().items():
            with self.subTest(artifact=name):
                lf_text = text.replace("\r\n", "\n")
                size = len(lf_text.encode("utf-8"))
                budget = name.replace("plugin", "global")
                self.assertLessEqual(size, self.BUDGETS[budget], f"{name} grew to {size} bytes")
                body_only = "\n".join(
                    ln for ln in lf_text.splitlines() if not ln.lstrip().startswith("<!-- fl-ai-universal:")
                )
                body_size = len(body_only.encode("utf-8"))
                self.assertLessEqual(body_size, self.BODY_BUDGETS[budget], f"{name} body grew to {body_size} bytes")

    def test_shared_principle_is_complete_and_present_once(self) -> None:
        template = (REPO_ROOT / sp.TEMPLATE_REL_PATH).read_text(encoding="utf-8")
        title = "**能力与成本权衡**"
        (principle,) = [p for p in template.split("\n\n") if p.startswith(title)]
        self.assertTrue(principle.startswith(title + "：先在授权范围内把任务做对，再降低完成整件事的成本"))
        for phrase in (
            "证据不够就继续读和验", "发现问题或有更好方案时",
            "开工前会影响做法的先列出供评估", "开工后先做完能做的，再随汇报说明理由",
            "独立判断、执行和验证", "再减少冗余", "实际场景或典型反例", "条件、例外或证据",
        ):
            self.assertIn(phrase, principle)
        for name, text in self._artifacts().items():
            with self.subTest(artifact=name):
                self.assertEqual(1, text.count(title))
                self.assertIn(principle, text)

    def test_append_rejects_missing_or_duplicate_principle(self) -> None:
        template = (REPO_ROOT / sp.TEMPLATE_REL_PATH).read_text(encoding="utf-8")
        for broken in (template.replace(sp.PRINCIPLE_PREFIX, ""), sp.PRINCIPLE_PREFIX + " extra\n\n" + template):
            with self.assertRaisesRegex(ValueError, "能力与成本权衡"):
                sp.build_append_agents_block(self.SOURCE_REF, self.STAMP, template_text=broken)

    def test_generated_rules_keep_key_content(self) -> None:
        for name, text in self._artifacts().items():
            with self.subTest(artifact=name):
                self.assertIn(f"{self.SOURCE_REF}/scripts/safe_diff.py", text)
                self.assertIn(f"{self.SOURCE_REF}/multi-agent.md", text)
                self.assertIn("无 Git 时按清单和可用基线核对", text)
                if name == "append":
                    self.assertIn("缺脚本且 Git 可用时", text)
                    self.assertEqual(["1", "2"], self._numbered(text))
                    continue
                self.assertEqual(["1", "2", "3", "4", "5", "6"], self._numbered(text))
                self.assertIn("**Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`", text)
                self.assertIn("只改当前目标范围", text)
                self.assertIn("只删本会话自建的临时项", text)
                self.assertIn("严禁整根或通配删除 `ai-scratch` 与系统临时目录", text)
                self.assertIn("git status --short", text)
                self.assertIn("按第 5 条查杂文件", text)
                self.assertIn("缺脚本或查杂文件用 `git status --short`", text)
                self.assertIn("提交、推送须负责人分别授权", text)
                self.assertIn("--stat", text)
                self.assertIn("未真实执行构建、校验或测试不得宣称", text)
                self.assertIn("结论须附具体命令与真实输出", text)
                self.assertIn("已获批准不再追问", text)
                self.assertIn("不可逆删除、改共享或线上环境配置、执行有外部业务副作用的脚本或任务前，先列出影响范围并获确认", text)
                if name.startswith(("global", "plugin")):
                    self.assertIn("项目规则优先", text)
                    self.assertIn("核对 origin，仓址不明先问", text)
                    self.assertEqual(text.count("在开发仓拉取后重读并遵循其 `AI_SETUP.md`"), 1)
                    self.assertNotIn("本项目构建与测试命令", text)
                else:
                    self.assertNotIn("AI_SETUP.md", text)
                    self.assertIn("本项目构建与测试命令", text)
                if name.endswith("_handoff"):
                    self.assertIn(self.HANDOFF_DIR, text)
                else:
                    self.assertNotIn(self.HANDOFF_DIR, text)


class LosslessUpdateTest(unittest.TestCase):
    """Exhaustive boundary tests for lossless --update, forward-replay, plan-digest, locking, and SKILL.md."""

    # Resolve temp roots like setup does so Windows 8.3 aliases never enter fixtures or expected paths.
    def _make_fake_source(self, base: Path, *, rule4_extra: str = "") -> Path:
        src = base / "src_repo"
        (src / "templates").mkdir(parents=True)
        tmpl = (REPO_ROOT / sp.TEMPLATE_REL_PATH).read_text(encoding="utf-8")
        if rule4_extra:
            tmpl = tmpl.replace("已获批准不再追问；", f"已获批准不再追问（{rule4_extra}）；")
        (src / "templates" / "AGENTS.md").write_text(tmpl, encoding="utf-8")
        return src

    def test_handoff_source_conflict_stops_before_any_client_or_config_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            pin = self._make_fake_source(base / "fixed release")
            home, old, new = base / "home", base / "old", base / "new"
            (home / ".codex").mkdir(parents=True)
            (home / ".gemini/config").mkdir(parents=True)
            # A writable plugin comes first, the conflicting Codex block comes last.
            sp.setup_global(REPO_ROOT, home, tools=["antigravity"], handoff_dir=str(old))
            sp.setup_global(pin, home, tools=["codex"])
            paths = [sp.get_handoff_config_path(home), home / ".codex/AGENTS.md",
                     home / sp.ANTIGRAVITY_PLUGIN_REL_DIR / "rules/AGENTS.md"]
            before = [p.read_bytes() for p in paths]
            for source, conflict in ((REPO_ROOT, "Codex"), (pin, "Antigravity")):
                for options in ({"handoff_dir": str(new)}, {"clear_handoff_dir": True}):
                    for dry in (True, False):
                        with self.subTest(source=source, options=options, dry=dry):
                            with self.assertRaisesRegex(ValueError, conflict + ": SOURCE-CHANGE"):
                                sp.configure_handoff_standalone(source, home, dry_run=dry, **options)
                            self.assertFalse(new.exists())
                            self.assertEqual(before, [p.read_bytes() for p in paths])

            (home / ".claude").mkdir()
            partial = []
            with self.assertRaisesRegex(ValueError, "SOURCE-CHANGE"):
                sp.setup_global(REPO_ROOT, home, tools=["claude", "codex"], handoff_dir=str(new),
                                actions_out=partial)
            self.assertFalse(partial)
            self.assertFalse((home / ".claude/CLAUDE.md").exists())
            self.assertFalse(new.exists())
            self.assertEqual(before, [p.read_bytes() for p in paths])

            project = base / "project"
            project.mkdir()
            sp.setup_project(pin, project, home_dir=home)
            agents = project / "AGENTS.md"
            initial = agents.read_bytes()
            with self.assertRaisesRegex(ValueError, "SOURCE-CHANGE"):
                sp.setup_project(REPO_ROOT, project, home_dir=home, clear_handoff_dir=True)
            self.assertEqual(initial, agents.read_bytes())
            self.assertEqual(before, [p.read_bytes() for p in paths])

    def test_global_write_failure_reports_only_completed_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "home"
            (home / ".codex").mkdir(parents=True)
            (home / ".claude").mkdir()
            tools = ["codex", "claude"]
            sp.setup_global(REPO_ROOT, home, tools=tools)
            claude = home / ".claude/CLAUDE.md"
            before = claude.read_bytes()
            write = sp._atomic_write_bytes

            def fail_second(path, data):
                if path == claude:
                    raise OSError("disk full")
                write(path, data)

            completed = []
            with mock.patch.object(sp, "_atomic_write_bytes", side_effect=fail_second):
                with self.assertRaisesRegex(OSError, "disk full"):
                    sp.setup_global(REPO_ROOT, home, tools=tools, handoff_dir="default", actions_out=completed)
            self.assertEqual([str(home / ".codex/AGENTS.md")], [a.path for a in completed if a.op == "UPDATE"])
            self.assertEqual(before, claude.read_bytes())
            _, _, synced = sp.configure_handoff_standalone(REPO_ROOT, home, handoff_dir="default")
            self.assertEqual(["claude"], [s.tool_id for s in synced])

    def test_handoff_sync_lists_only_changed_rule_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            (home / ".codex").mkdir(parents=True)
            (home / ".claude").mkdir()
            sp.setup_global(REPO_ROOT, home, tools=["codex", "claude"])
            rules = home / ".codex/AGENTS.md"
            custom = rules.read_bytes().replace(b"Git ", b"My Git ", 1)
            rules.write_bytes(custom)
            for options in ({"handoff_dir": str(base / "handoff")}, {"clear_handoff_dir": True}):
                for dry, expected in ((True, ["claude"]), (False, ["claude"]), (False, [])):
                    actions, _, synced = sp.configure_handoff_standalone(REPO_ROOT, home, dry_run=dry, **options)
                    self.assertEqual(expected, [s.tool_id for s in synced])
                    hints = sp.format_handoff_hints(home, actions=actions, synced_specs=synced, dry_run=dry)
                    sync = [h for h in hints if "[HANDOFF-SYNC]" in h]
                    self.assertEqual(len(expected), len(sync))
                    self.assertNotIn("Codex", "".join(sync))
                    self.assertEqual(custom, rules.read_bytes())

    def test_runtime_switch_requires_separate_consent_and_exact_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            old = self._make_fake_source(base / "fixed release")
            new = self._make_fake_source(base / "dev")
            home, project = base / "home", base / "project"
            (home / ".codex").mkdir(parents=True)
            (home / ".gemini/config").mkdir(parents=True)
            project.mkdir()
            tools = ["codex", "antigravity"]
            sp.setup_global(old, home, tools=tools)
            rules = home / ".codex/AGENTS.md"
            plugin = home / ".gemini/config/plugins/fl-ai-universal/rules/AGENTS.md"
            agents = project / "AGENTS.md"
            agents.write_text("# User\n", encoding="utf-8")
            sp.setup_project(old, project, home_dir=home)
            kwargs = dict(target_root=project, tools=tools)
            files = (rules, plugin, agents)
            before = [f.read_bytes() for f in files]
            self.assertEqual("UP-TO-DATE", sp.update_managed(old, home, dry_run=True, **kwargs).status)
            plan = sp.update_managed(new, home, dry_run=True, **kwargs)
            self.assertEqual("NEEDS-CONFIRM", plan.status)
            self.assertEqual({str(f) for f in files}, {a.path for a in plan.actions if a.op == "SWITCH-PENDING"})
            for flag in (False, True):
                with self.assertRaisesRegex(ValueError, "SOURCE-CHANGE"):
                    sp.update_managed(new, home, expect_plan=plan.plan_digest, confirm_delete=flag, **kwargs)
            with self.assertRaises(ValueError):
                sp.update_managed(new, home, confirm_source_change=True, **kwargs)
            with self.assertRaises(sp.StalePlanError):
                sp.update_managed(new, home, confirm_source_change=True, expect_plan="0"*64, **kwargs)
            sp.setup_global(new, home, tools=tools)
            self.assertEqual(before, [f.read_bytes() for f in files])
            for source in (new, old):
                plan = sp.update_managed(source, home, dry_run=True, **kwargs)
                result = sp.update_managed(source, home, expect_plan=plan.plan_digest, confirm_source_change=True, **kwargs)
                self.assertEqual("CLEAN", result.status)
                for f in files:
                    self.assertIn(source.as_posix(), f.read_text(encoding="utf-8"))
                self.assertTrue(agents.read_bytes().startswith(b"# User"))

    def test_appended_project_tracks_principle_from_selected_template(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            src = self._make_fake_source(base)
            home, project = base / "home", base / "project"
            home.mkdir()
            project.mkdir()
            agents = project / "AGENTS.md"
            outer = b"\xef\xbb\xbf# Project\r\n\r\n"
            agents.write_bytes(outer)
            template = src / sp.TEMPLATE_REL_PATH
            text = template.read_text(encoding="utf-8")
            template.write_text(text.replace(sp.PRINCIPLE_PREFIX, sp.PRINCIPLE_PREFIX + "V1"), encoding="utf-8")
            sp.setup_project(src, project, portable=True, home_dir=home)
            before = agents.read_bytes()
            self.assertIn((sp.PRINCIPLE_PREFIX + "V1").encode(), before)

            template.write_text(text.replace(sp.PRINCIPLE_PREFIX, sp.PRINCIPLE_PREFIX + "V2"), encoding="utf-8")
            preview = sp.update_managed(src, home, include_global=False, target_root=project, dry_run=True)
            self.assertEqual("CLEAN", preview.status)
            self.assertEqual(before, agents.read_bytes())
            applied = sp.update_managed(src, home, include_global=False, target_root=project, expect_plan=preview.plan_digest)
            self.assertEqual("CLEAN", applied.status)
            updated = agents.read_bytes()
            self.assertTrue(updated.startswith(outer))
            self.assertIn(b"mode: portable", updated)
            self.assertEqual(1, updated.count(sp.PRINCIPLE_PREFIX.encode()))
            self.assertIn((sp.PRINCIPLE_PREFIX + "V2").encode(), updated)
            self.assertNotIn(b"V1", updated)
            rerun = sp.update_managed(src, home, include_global=False, target_root=project)
            self.assertEqual("UP-TO-DATE", rerun.status)
            self.assertEqual(updated, agents.read_bytes())

            custom = updated.replace(b"V2", b"mine")
            agents.write_bytes(custom)
            skipped = sp.update_managed(src, home, include_global=False, target_root=project)
            self.assertEqual("NEEDS-CONFIRM", skipped.status)
            self.assertEqual(custom, agents.read_bytes())

    def test_blocker1_mixed_path_legacy_block_and_portable_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            home.mkdir()
            proj = base / "proj"
            proj.mkdir()

            # 1. Mixed-path counterexample: cmd1 uses <fl-ai-universal>, cmd2 uses local repo path -> zero writes!
            mixed_legacy = (
                "# Team Project\n\n"
                "<!-- fl-ai-universal:start | source: fl-ai-universal | date: 2026-12-10 -->\n"
                "---\n\n"
                "## fl-ai-universal 接入补充（2026-12-10 · 来自 fl-ai-universal）\n\n"
                "1. **省上下文看改动**：查看当前工作区改动或跨模型复审统一执行 "
                "`python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`"
                "（严格只读不碰暂存区、12 KB 字节硬封顶；非 Git 目录自动降级为只读最近修改清单，坏仓报错不误判 Clean）。\n"
                "2. **多模型协同联调（按需读取）**：仅进入多模型评审/编码接力时按需读取 "
                f"`{REPO_ROOT.as_posix()}/multi-agent.md`（日常单模型小改不预读）。\n"
                "<!-- fl-ai-universal:end -->\n"
            ).encode("utf-8")
            agents = proj / "AGENTS.md"
            agents.write_bytes(mixed_legacy)

            res_mixed = sp.update_managed(REPO_ROOT, home, target_root=proj, include_global=False, stamp="2026-12-19")
            self.assertEqual("NEEDS-CONFIRM", res_mixed.status)
            self.assertTrue(any(a.op == "SKIP" and "USER-MODIFIED" in a.detail for a in res_mixed.actions), res_mixed.actions)
            self.assertEqual(mixed_legacy, agents.read_bytes())

            # 2. Pure portable legacy block updates in place and PRESERVES portable mode (never injects local path).
            portable_legacy = (
                "# Portable Repo\n\n"
                + sp._render_legacy_append_v1("<fl-ai-universal>", "2026-12-09")
                + "\n"
            ).encode("utf-8")
            agents.write_bytes(portable_legacy)
            res_port = sp.update_managed(REPO_ROOT, home, target_root=proj, include_global=False, stamp="2026-12-19")
            self.assertEqual("CLEAN", res_port.status)
            updated_text = agents.read_text(encoding="utf-8")
            self.assertIn("mode: portable", updated_text)
            self.assertIn("<fl-ai-universal>/scripts/safe_diff.py", updated_text)
            self.assertNotIn(REPO_ROOT.as_posix(), updated_text)

            # 3. Tampering ONLY header mode: portable -> local (body unchanged) must fail sha256 & coherence -> zero writes!
            tampered_mode = updated_text.replace("mode: portable", "mode: local", 1).encode("utf-8")
            agents.write_bytes(tampered_mode)
            res_tamper = sp.update_managed(REPO_ROOT, home, target_root=proj, include_global=False, stamp="2026-12-20")
            self.assertEqual("NEEDS-CONFIRM", res_tamper.status)
            self.assertTrue(any(a.op == "SKIP" and "USER-MODIFIED" in a.detail for a in res_tamper.actions))
            self.assertEqual(tampered_mode, agents.read_bytes())

            # 4. Adding a custom note inside start or end marker line -> zero writes!
            tampered_start = updated_text.replace(" -->\n---", " | my-note -->\n---", 1).encode("utf-8")
            agents.write_bytes(tampered_start)
            res_hdr = sp.update_managed(REPO_ROOT, home, target_root=proj, include_global=False, stamp="2026-12-20")
            self.assertEqual("NEEDS-CONFIRM", res_hdr.status)
            self.assertEqual(tampered_start, agents.read_bytes())

            tampered_end = updated_text.replace("<!-- fl-ai-universal:end -->", "<!-- fl-ai-universal:end | keep -->").encode("utf-8")
            agents.write_bytes(tampered_end)
            res_end = sp.update_managed(REPO_ROOT, home, target_root=proj, include_global=False, stamp="2026-12-20")
            self.assertEqual("NEEDS-CONFIRM", res_end.status)
            self.assertEqual(tampered_end, agents.read_bytes())

    def test_partial_update_recovery_after_second_replace_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            for tool in ("codex", "claude"):
                (home / f".{tool}").mkdir(parents=True)
            src = self._make_fake_source(base / "v1")
            sp.setup_global(src, home, tools=["codex", "claude"])
            newer = self._make_fake_source(base / "v2", rule4_extra="新版强化")
            (src / sp.TEMPLATE_REL_PATH).write_bytes((newer / sp.TEMPLATE_REL_PATH).read_bytes())
            preview = sp.update_managed(src, home, dry_run=True)
            first, second = [t for t in preview.targets if t.op == "UPDATE"]
            original = second.path.read_bytes()
            replace = sp.os.replace

            def fail_second(tmp_path, dest):
                if dest == second.path:
                    raise PermissionError("second target locked")
                return replace(tmp_path, dest)

            with mock.patch.object(sp.os, "replace", side_effect=fail_second):
                with self.assertRaisesRegex(PermissionError, "second target locked"):
                    sp.update_managed(src, home, expect_plan=preview.plan_digest)
            self.assertEqual(first.new_bytes, first.path.read_bytes())
            self.assertEqual(original, second.path.read_bytes())
            self.assertFalse(list(second.path.parent.glob(second.path.name + ".*.tmp")))
            with self.assertRaises(sp.StalePlanError):
                sp.update_managed(src, home, expect_plan=preview.plan_digest)

            second.path.write_bytes(b"# User notes\n\n" + original)
            retry = sp.update_managed(src, home, dry_run=True)
            self.assertEqual([second.path], [t.path for t in retry.targets if t.op == "UPDATE"])
            sp.update_managed(src, home, expect_plan=retry.plan_digest)
            self.assertEqual(first.new_bytes, first.path.read_bytes())
            self.assertEqual(b"# User notes\n\n" + second.new_bytes, second.path.read_bytes())
            self.assertEqual("UP-TO-DATE", sp.update_managed(src, home, dry_run=True).status)

    def test_blocker2_stale_plan_aborts_whole_batch_and_never_overwrites_outer_edits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            (home / ".codex").mkdir(parents=True)
            (home / ".claude").mkdir(parents=True)
            proj = base / "proj"
            proj.mkdir()

            src_v1 = self._make_fake_source(base / "v1")
            src_v2 = self._make_fake_source(base / "v2", rule4_extra="新版强化")
            # Keep same path by updating src_v1's template after initial install so source_ref matches!
            sp.setup_global(src_v1, home, tools=["codex", "claude"], stamp="2026-12-10")
            codex_md = home / ".codex" / "AGENTS.md"
            claude_md = home / ".claude" / "CLAUDE.md"
            proj_md = proj / "AGENTS.md"
            codex_md.write_bytes(b"# User A\n\n" + codex_md.read_bytes())
            sp.setup_project(src_v1, proj, stamp="2026-12-10")

            # Upgrade source template in place to v2.
            (src_v1 / "templates" / "AGENTS.md").write_text(
                (src_v2 / "templates" / "AGENTS.md").read_text(encoding="utf-8"), encoding="utf-8"
            )

            # Installation already took the writer lock. Preview must not create any further locks.
            lock_files = set((home / sp.LOCK_REL_DIR).iterdir())
            dry = sp.update_managed(src_v1, home, target_root=proj, dry_run=True, stamp="2026-12-19")
            self.assertEqual("CLEAN", dry.status)
            self.assertEqual(lock_files, set((home / sp.LOCK_REL_DIR).iterdir()))

            # 2. Modify ONLY the LAST target's outer content (rule 6 in proj/AGENTS.md) before apply -> WHOLE BATCH zero writes!
            codex_before = codex_md.read_bytes()
            claude_before = claude_md.read_bytes()
            proj_edited = proj_md.read_text(encoding="utf-8").replace(
                "<按当前项目替换为真实构建 / 单测 / lint 命令>", "`cargo test`"
            ).encode("utf-8")
            proj_md.write_bytes(proj_edited)

            with self.assertRaises(sp.StalePlanError):
                sp.update_managed(src_v1, home, target_root=proj, expect_plan=dry.plan_digest, stamp="2026-12-19")
            self.assertEqual(codex_before, codex_md.read_bytes(), "First target must stay untouched when last target is stale")
            self.assertEqual(claude_before, claude_md.read_bytes())
            self.assertEqual(proj_edited, proj_md.read_bytes())

            # 3. Re-preview after edit, then external editor DELETES the managed block from Codex -> must NOT resurrect!
            dry2 = sp.update_managed(src_v1, home, target_root=proj, dry_run=True, stamp="2026-12-19")
            codex_user_only = b"# User B only (deleted managed block)\n"
            codex_md.write_bytes(codex_user_only)
            with self.assertRaises(sp.StalePlanError):
                sp.update_managed(src_v1, home, target_root=proj, expect_plan=dry2.plan_digest, stamp="2026-12-19")
            self.assertEqual(codex_user_only, codex_md.read_bytes())
            self.assertEqual(claude_before, claude_md.read_bytes())
            self.assertEqual(proj_edited, proj_md.read_bytes())

            # 4. Fresh preview + apply now updates Claude & Project ONLY, leaves Codex user-only untouched (never re-appends!).
            dry3 = sp.update_managed(src_v1, home, target_root=proj, dry_run=True, stamp="2026-12-19")
            self.assertEqual("CLEAN", dry3.status)
            applied = sp.update_managed(src_v1, home, target_root=proj, expect_plan=dry3.plan_digest, stamp="2026-12-19")
            self.assertEqual("CLEAN", applied.status)
            self.assertEqual(codex_user_only, codex_md.read_bytes())
            self.assertIn("新版强化", claude_md.read_text(encoding="utf-8"))
            self.assertIn("新版强化", proj_md.read_text(encoding="utf-8"))
            self.assertIn("`cargo test`", proj_md.read_text(encoding="utf-8"))

    def test_fork1b_confirmed_delete_and_stale_abort_on_edited_retired_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            (home / ".codex").mkdir(parents=True)
            proj = base / "proj"
            proj.mkdir()

            global_skill = home / ".codex" / "skills" / "human-sync-gate" / "SKILL.md"
            proj_skill = proj / sp.RETIRED_SKILL_PROJECT_REL
            for sk in (global_skill, proj_skill):
                sk.parent.mkdir(parents=True)
                sk.write_bytes(PREVIOUS_SKILL_LF)

            # 1. Preview explicitly lists official retired skill files AND every ancestor dir that will become empty.
            dry = sp.update_managed(REPO_ROOT, home, target_root=proj, dry_run=True, stamp="2026-12-19")
            self.assertEqual("NEEDS-CONFIRM", dry.status)
            pending_files = [t.path for t in dry.targets if t.op == "DELETE-PENDING" and not t.is_dir]
            pending_dirs = [t.path for t in dry.targets if t.op == "DELETE-PENDING" and t.is_dir]
            self.assertEqual({global_skill.resolve(), proj_skill.resolve()}, set(pending_files))
            self.assertEqual(
                {
                    (home / ".codex" / "skills" / "human-sync-gate").resolve(),
                    (home / ".codex" / "skills").resolve(),
                    (proj / ".agents" / "skills" / "human-sync-gate").resolve(),
                    (proj / ".agents" / "skills").resolve(),
                    (proj / ".agents").resolve(),
                },
                set(pending_dirs),
            )
            self.assertEqual(7, sum(1 for a in dry.actions if a.op == "DELETE-PENDING"))
            self.assertTrue(global_skill.is_file() and proj_skill.is_file())

            # 2. --confirm-delete without --expect-plan is rejected.
            with self.assertRaises(ValueError):
                sp.update_managed(REPO_ROOT, home, target_root=proj, confirm_delete=True, stamp="2026-12-19")

            # 3. Apply WITHOUT --confirm-delete keeps retired skills and dirs untouched.
            keep_res = sp.update_managed(REPO_ROOT, home, target_root=proj, expect_plan=dry.plan_digest, stamp="2026-12-19")
            self.assertEqual("NEEDS-CONFIRM", keep_res.status)
            self.assertTrue(global_skill.is_file() and proj_skill.is_file())

            # 4. If user edits proj_skill BEFORE confirming deletion -> StalePlanError, ZERO deletes!
            edited_skill = PREVIOUS_SKILL_LF + b"\n# My custom checklist\n"
            proj_skill.write_bytes(edited_skill)
            with self.assertRaises(sp.StalePlanError):
                sp.update_managed(
                    REPO_ROOT, home, target_root=proj, expect_plan=dry.plan_digest, confirm_delete=True, stamp="2026-12-19"
                )
            self.assertTrue(global_skill.is_file())
            self.assertEqual(edited_skill, proj_skill.read_bytes())

            # 5. Fresh preview lists ONLY global_skill + its 2 prunable dirs; confirmed delete removes ONLY those 3!
            dry2 = sp.update_managed(REPO_ROOT, home, target_root=proj, dry_run=True, stamp="2026-12-19")
            self.assertEqual(1, sum(1 for t in dry2.targets if t.op == "DELETE-PENDING" and not t.is_dir))
            self.assertEqual(2, sum(1 for t in dry2.targets if t.op == "DELETE-PENDING" and t.is_dir))
            sp.update_managed(
                REPO_ROOT, home, target_root=proj, expect_plan=dry2.plan_digest, confirm_delete=True, stamp="2026-12-19"
            )
            self.assertFalse(global_skill.exists())
            self.assertFalse((home / ".codex" / "skills").exists())
            self.assertEqual(edited_skill, proj_skill.read_bytes())

            # 6. Sibling moved away between preview and apply changes prunable dir set -> StalePlanError, ZERO deletes!
            global_skill.parent.mkdir(parents=True)
            global_skill.write_bytes(PREVIOUS_SKILL_LF)
            sibling = home / ".codex" / "skills" / "other-skill" / "SKILL.md"
            sibling.parent.mkdir(parents=True)
            sibling.write_text("# Keep me\n", encoding="utf-8")

            dry_sib = sp.update_managed(REPO_ROOT, home, tools=["codex"], dry_run=True, stamp="2026-12-19")
            sib_dirs = {t.path for t in dry_sib.targets if t.op == "DELETE-PENDING" and t.is_dir}
            self.assertEqual({(home / ".codex" / "skills" / "human-sync-gate").resolve()}, sib_dirs)
            self.assertNotIn((home / ".codex" / "skills").resolve(), sib_dirs)

            # User moves sibling away before apply -> skills/ would now become prunable -> MUST abort PLAN-STALE!
            sibling.unlink()
            sibling.parent.rmdir()
            with self.assertRaises(sp.StalePlanError):
                sp.update_managed(
                    REPO_ROOT, home, tools=["codex"], expect_plan=dry_sib.plan_digest, confirm_delete=True, stamp="2026-12-19"
                )
            self.assertTrue(global_skill.is_file(), "Must not delete file when prunable dir set drifted")
            self.assertTrue((home / ".codex" / "skills").is_dir())

            # Reverse drift: preview includes skills/ as prunable, then sibling is added before apply -> MUST abort PLAN-STALE!
            dry_prunable = sp.update_managed(REPO_ROOT, home, tools=["codex"], dry_run=True, stamp="2026-12-19")
            self.assertIn(
                (home / ".codex" / "skills").resolve(),
                {t.path for t in dry_prunable.targets if t.op == "DELETE-PENDING" and t.is_dir},
            )
            sibling.parent.mkdir(parents=True)
            sibling.write_text("# Added after preview\n", encoding="utf-8")
            with self.assertRaises(sp.StalePlanError):
                sp.update_managed(
                    REPO_ROOT, home, tools=["codex"], expect_plan=dry_prunable.plan_digest, confirm_delete=True, stamp="2026-12-19"
                )
            self.assertTrue(global_skill.is_file())
            self.assertTrue(sibling.is_file())

            # 7. 3A status check: 1 customized retired SKILL.md + 1 updatable rule MUST return NEEDS-CONFIRM (never CLEAN!).
            src_v = self._make_fake_source(base / "repo_3a")
            tmpl_501 = dict((v, t) for v, _, _, _, t in sp.HISTORICAL_TEMPLATES)["501c7f0"]
            codex_md = home / ".codex" / "AGENTS.md"
            codex_md.write_bytes(
                sp._render_legacy_global_block(tmpl_501, src_v.as_posix(), "2026-12-17", handoff_dir=None, handoff_style="aad18f0").encode("utf-8")
                + b"\n"
            )
            global_skill.write_bytes(edited_skill)
            dry_3a = sp.update_managed(src_v, home, tools=["codex"], dry_run=True, stamp="2026-12-19")
            self.assertEqual("NEEDS-CONFIRM", dry_3a.status)
            self.assertTrue(any(a.op == "SKIP" and "USER-MODIFIED" in a.detail and str(global_skill) == a.path for a in dry_3a.actions))
            self.assertTrue(any(a.op == "UPDATE" and str(codex_md) == a.path for a in dry_3a.actions))
            self.assertEqual(edited_skill, global_skill.read_bytes())

    def test_fork2a_legacy_full_prefix_migration_second_update_and_2b_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            home.mkdir()
            src = self._make_fake_source(base / "repo")
            tmpl_501 = dict((v, t) for v, _, _, _, t in sp.HISTORICAL_TEMPLATES)["501c7f0"]

            # 1. Legacy 501c7f0 full file with customized rule 6 + custom footer + UTF-8 BOM + CRLF.
            proj1 = base / "proj_legacy_ok"
            proj1.mkdir()
            legacy_full_text = sp._render_legacy_project_full(tmpl_501, src.as_posix(), "2026-12-17", format_cmd=True)
            legacy_custom_rule6 = legacy_full_text.replace(
                "<按当前项目替换为真实构建 / 单测 / lint 命令>", "`npm test && npm run lint`"
            ).replace(
                "\n\n<!-- fl-ai-universal:full",
                "\n\n## Project Extra\nKeep this exact footer.\n\n<!-- fl-ai-universal:full",
            )
            raw_bom_crlf = (sp.UTF8_BOM + legacy_custom_rule6.replace("\n", "\r\n")).encode("utf-8")
            (proj1 / "AGENTS.md").write_bytes(raw_bom_crlf)

            r1 = sp.update_managed(src, home, target_root=proj1, include_global=False, stamp="2026-12-19")
            self.assertEqual("CLEAN", r1.status)
            after1_bytes = (proj1 / "AGENTS.md").read_bytes()
            self.assertTrue(after1_bytes.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM must be preserved")
            after1 = after1_bytes.decode("utf-8")
            self.assertIn("scope: project-full", after1)
            self.assertIn("`npm test && npm run lint`", after1)
            self.assertIn("## Project Extra\r\nKeep this exact footer.", after1)

            # Second update when template changes again MUST hit managed block first (NOT legacy full branch!).
            (src / "templates" / "AGENTS.md").write_text(
                (src / "templates" / "AGENTS.md").read_text(encoding="utf-8").replace("已获批准不再追问；", "已获批准不再追问（二版）；"),
                encoding="utf-8",
            )
            r2 = sp.update_managed(src, home, target_root=proj1, include_global=False, stamp="2026-12-20")
            self.assertEqual("CLEAN", r2.status)
            after2 = (proj1 / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("已获批准不再追问（二版）", after2)
            self.assertIn("`npm test && npm run lint`", after2)
            self.assertIn("Keep this exact footer.", after2)

            # 2. Fallback 2B: editing even 1 word inside rules 1..5 of legacy full -> SKIP, zero writes!
            proj2 = base / "proj_legacy_edited_r3"
            proj2.mkdir()
            edited_r3 = legacy_custom_rule6.replace("不做目标外重构", "不做任何重构").encode("utf-8")
            (proj2 / "AGENTS.md").write_bytes(edited_r3)
            r_mod = sp.update_managed(src, home, target_root=proj2, include_global=False, stamp="2026-12-19")
            self.assertEqual("NEEDS-CONFIRM", r_mod.status)
            self.assertEqual(edited_r3, (proj2 / "AGENTS.md").read_bytes())

            # 3. No full marker + identical rules 1..5 prefix + custom rule 6 -> NEVER taken over (zero writes)!
            proj3 = base / "proj_no_marker"
            proj3.mkdir()
            no_marker = legacy_custom_rule6.split("\n\n<!-- fl-ai-universal:full")[0].encode("utf-8") + b"\n"
            (proj3 / "AGENTS.md").write_bytes(no_marker)
            r_nomark = sp.update_managed(src, home, target_root=proj3, include_global=False, stamp="2026-12-19")
            self.assertEqual("UP-TO-DATE", r_nomark.status)
            self.assertEqual(no_marker, (proj3 / "AGENTS.md").read_bytes())

            # 4. 100% untouched markerless raw official template copy -> upgrades cleanly!
            proj4 = base / "proj_raw_copy"
            proj4.mkdir()
            raw_copy = sp._render_template_paths(tmpl_501, "<fl-ai-universal>", format_cmd=True).encode("utf-8")
            (proj4 / "AGENTS.md").write_bytes(raw_copy)
            r_raw = sp.update_managed(src, home, target_root=proj4, include_global=False, stamp="2026-12-19")
            self.assertEqual("CLEAN", r_raw.status)
            self.assertIn("mode: portable", (proj4 / "AGENTS.md").read_text(encoding="utf-8"))

    def test_antigravity_per_file_authority_outer_user_rules_and_handoff_purity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            (home / ".gemini" / "config").mkdir(parents=True)
            (home / ".codex").mkdir(parents=True)
            (home / ".claude").mkdir(parents=True)
            src = self._make_fake_source(base / "repo")

            sp.setup_global(src, home, tools=["antigravity", "codex"], stamp="2026-12-10")
            plugin_dir = home / sp.ANTIGRAVITY_PLUGIN_REL_DIR
            ag_manifest = plugin_dir / "plugin.json"
            ag_rules = plugin_dir / "rules" / "AGENTS.md"
            codex_rules = home / ".codex" / "AGENTS.md"

            # 1. Reformat plugin.json whitespace (still equal dict) & append user rules outside Antigravity managed block.
            compact_manifest = sp.json.dumps(sp._official_antigravity_manifest_dict(), ensure_ascii=False).encode("utf-8") + b"\n"
            ag_manifest.write_bytes(compact_manifest)
            user_tail = b"\n## My Extra Antigravity Rules\nAlways keep this.\n"
            ag_rules.write_bytes(ag_rules.read_bytes() + user_tail)

            # Update template -> updates ONLY inside managed block, preserves user_tail & compact plugin.json!
            (src / "templates" / "AGENTS.md").write_text(
                (src / "templates" / "AGENTS.md").read_text(encoding="utf-8").replace("已获批准不再追问；", "已获批准不再追问（AG更新）；"),
                encoding="utf-8",
            )
            res = sp.update_managed(src, home, stamp="2026-12-19")
            self.assertEqual("CLEAN", res.status)
            self.assertEqual(compact_manifest, ag_manifest.read_bytes(), "Equal-dict plugin.json must not be reformatted")
            self.assertTrue(ag_rules.read_bytes().endswith(user_tail))
            self.assertIn("AG更新", ag_rules.read_text(encoding="utf-8"))
            self.assertFalse((home / ".claude" / "CLAUDE.md").exists(), "--update must not install into absent Claude")

            # 2. --remove-global strips ONLY managed block from Antigravity rules/AGENTS.md and preserves user_tail!
            rm_acts, _ = sp.remove_global(home, tools=["antigravity"])
            self.assertTrue(any(a.op == "UPDATE" and str(ag_rules) == a.path for a in rm_acts), rm_acts)
            self.assertEqual(user_tail, ag_rules.read_bytes())

            # 3. Antigravity plugin with ONLY plugin.json (rules/AGENTS.md deleted): --update must NOT recreate rules!
            ag_rules.unlink()
            ag_manifest.write_bytes(sp.build_antigravity_plugin_json().encode("utf-8"))
            res_missing = sp.update_managed(src, home, tools=["antigravity"], stamp="2026-12-19")
            self.assertEqual("UP-TO-DATE", res_missing.status)
            self.assertFalse(ag_rules.exists(), "--update must never recreate deleted rules/AGENTS.md")

            # 4. Standalone --handoff-dir sync must NOT overwrite user-modified Codex block or recreate Antigravity rules!
            modified_codex = codex_rules.read_text(encoding="utf-8").replace("Git 边界", "我的 Git 规则").encode("utf-8")
            codex_rules.write_bytes(modified_codex)
            handoff_dir = base / "my-handoff"
            h_acts, _, _ = sp.configure_handoff_standalone(src, home, handoff_dir=str(handoff_dir), stamp="2026-12-19")
            self.assertTrue(any(a.op == "SKIP" and "USER-MODIFIED" in a.detail for a in h_acts), h_acts)
            self.assertEqual(modified_codex, codex_rules.read_bytes())
            self.assertFalse(ag_rules.exists())

    def test_future_skill_dual_fingerprint_update_and_retire_boundaries(self) -> None:
        fm_v1 = "---\nname: demo-skill\ndescription: v1 desc\n---"
        fm_v2 = "---\nname: demo-skill\ndescription: v2 desc\n---"
        body_v1 = "# Demo\n\n1. Step A.\n"
        body_v2 = "# Demo\n\n1. Step A (v2).\n"

        # 1. Pure official managed skill updates both frontmatter and body.
        sk_v1 = sp.build_managed_skill_content(fm_v1, body_v1, mode="local", stamp="2026-12-10")
        op, updated, _ = sp.evaluate_skill_update(sk_v1, new_frontmatter_lf=fm_v2, new_body_lf=body_v2, stamp="2026-12-19")
        self.assertEqual("UPDATE", op)
        assert updated is not None
        self.assertIn("description: v2 desc", updated)
        self.assertIn("Step A (v2).", updated)
        # Idempotent on next day.
        op_same, _, _ = sp.evaluate_skill_update(updated, new_frontmatter_lf=fm_v2, new_body_lf=body_v2, stamp="2026-12-20")
        self.assertEqual("SKIP", op_same)

        # 2. User edits frontmatter description AND adds outer notes -> update preserves BOTH, only updates managed body!
        custom_fm_sk = sk_v1.replace("description: v1 desc", "description: my custom trigger") + "\n## My Notes\nKeep me.\n"
        op2, updated2, _ = sp.evaluate_skill_update(custom_fm_sk, new_frontmatter_lf=fm_v2, new_body_lf=body_v2, stamp="2026-12-19")
        self.assertEqual("UPDATE", op2)
        assert updated2 is not None
        self.assertIn("description: my custom trigger", updated2)
        self.assertIn("Step A (v2).", updated2)
        self.assertIn("## My Notes\nKeep me.\n", updated2)
        # Subsequent v3 update STILL preserves user's custom frontmatter!
        op3, updated3, _ = sp.evaluate_skill_update(
            updated2, new_frontmatter_lf="---\nname: demo-skill\ndescription: v3 desc\n---", new_body_lf="# Demo\n\n1. Step v3.\n", stamp="2026-12-20"
        )
        self.assertEqual("UPDATE", op3)
        assert updated3 is not None
        self.assertIn("description: my custom trigger", updated3)
        self.assertIn("Step v3.", updated3)

        # 3. User edits INSIDE body block -> SKIP USER-MODIFIED!
        edited_body = sk_v1.replace("1. Step A.", "1. My custom step.")
        op_mod, upd_mod, detail_mod = sp.evaluate_skill_update(edited_body, new_frontmatter_lf=fm_v2, new_body_lf=body_v2, stamp="2026-12-19")
        self.assertEqual("SKIP", op_mod)
        self.assertIsNone(upd_mod)
        self.assertIn("USER-MODIFIED", detail_mod)

        # 4. User deleted our managed block completely, leaving only their own skill content -> untouched, never re-injected!
        user_only_skill = "---\nname: demo-skill\ndescription: my own\n---\n\n# Completely Mine\n"
        op_own, upd_own, _ = sp.evaluate_skill_update(user_only_skill, new_frontmatter_lf=fm_v2, new_body_lf=body_v2, stamp="2026-12-19")
        self.assertEqual("SKIP", op_own)
        self.assertIsNone(upd_own)

        # 5. Retire rules (Fork 1B): pure official -> DELETE-PENDING; ANY customization (fm / body / outer / user-only) -> SKIP!
        self.assertEqual("DELETE-PENDING", sp.evaluate_skill_retire(sk_v1, retired_legacy_lf_sha256=frozenset())[0])
        self.assertEqual("SKIP", sp.evaluate_skill_retire(custom_fm_sk, retired_legacy_lf_sha256=frozenset())[0])
        self.assertEqual("SKIP", sp.evaluate_skill_retire(edited_body, retired_legacy_lf_sha256=frozenset())[0])
        self.assertEqual("SKIP", sp.evaluate_skill_retire(sk_v1 + "\n# User tail\n", retired_legacy_lf_sha256=frozenset())[0])
        self.assertEqual("SKIP", sp.evaluate_skill_retire(user_only_skill, retired_legacy_lf_sha256=frozenset())[0])

    def test_update_cli_rejections_moved_block_multiblock_and_lock_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            (home / ".codex").mkdir(parents=True)
            proj = base / "proj"
            proj.mkdir()

            # 1. Invalid CLI combinations must exit 2 with zero writes.
            bad_cmds = [
                ["--update", "--home", str(home)],
                ["--update", "--force", "--home", str(home)],
                ["--update", "--portable", "--home", str(home)],
                ["--update", "--confirm-delete", "--home", str(home)],
                ["--update", "--dry-run", "--expect-plan", "0" * 64, "--home", str(home)],
                ["--update", "--global-tools", "none", "--home", str(home)],
                ["--update", "--exclude-local-git", "--target", str(proj), "--home", str(home)],
                ["--target", str(proj), "--expect-plan", "0" * 64],
            ]
            for extra in bad_cmds:
                proc = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"), *extra],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                )
                self.assertEqual(2, proc.returncode, f"Expected exit 2 for {extra}, got {proc.returncode}: {proc.stdout}")

            # 2. Moved valid managed block (moved to top of file) updates in place preserving bottom user rules.
            src = self._make_fake_source(base / "repo")
            sp.setup_global(src, home, tools=["codex"], stamp="2026-12-10")
            codex_md = home / ".codex" / "AGENTS.md"
            codex_md.write_text(codex_md.read_text(encoding="utf-8") + "\n# User Bottom Rules\n", encoding="utf-8")
            (src / "templates" / "AGENTS.md").write_text(
                (src / "templates" / "AGENTS.md").read_text(encoding="utf-8").replace("已获批准不再追问；", "已获批准不再追问（移动测试）；"),
                encoding="utf-8",
            )
            res_move = sp.update_managed(src, home, tools=["codex"], stamp="2026-12-19")
            self.assertEqual("CLEAN", res_move.status)
            moved_text = codex_md.read_text(encoding="utf-8")
            self.assertTrue(moved_text.startswith("<!-- fl-ai-universal:start"))
            self.assertIn("移动测试", moved_text)
            self.assertTrue(moved_text.endswith("\n# User Bottom Rules\n"))

            # 3. Multiple managed blocks in --update -> SKIP MULTI-BLOCK, zero writes!
            single_block = sp.build_global_managed_block((src / "templates" / "AGENTS.md").read_text(encoding="utf-8"), src.as_posix(), "2026-12-19")
            dup_content = (single_block + "\n\n# Middle\n\n" + single_block + "\n").encode("utf-8")
            codex_md.write_bytes(dup_content)
            res_multi = sp.update_managed(src, home, tools=["codex"], stamp="2026-12-20")
            self.assertEqual("NEEDS-CONFIRM", res_multi.status)
            self.assertTrue(any(a.op == "SKIP" and "MULTI-BLOCK" in a.detail for a in res_multi.actions))
            self.assertEqual(dup_content, codex_md.read_bytes())

            # 4. CLI end-to-end --update --dry-run -> parse [PLAN-DIGEST] -> --update --expect-plan!
            (proj / "AGENTS.md").write_bytes(
                ("# Project\n\n" + sp._render_legacy_append_v1(REPO_ROOT.as_posix(), "2026-12-09") + "\n").encode("utf-8")
            )
            p_dry = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--update", "--global-tools", "none", "--target", str(proj), "--home", str(home), "--dry-run",
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(0, p_dry.returncode, p_dry.stderr)
            self.assertIn("[UPDATE-STATUS=CLEAN]", p_dry.stdout)
            digest_line = [ln for ln in p_dry.stdout.splitlines() if ln.startswith("[PLAN-DIGEST=")][0]
            digest = digest_line.split("=", 1)[1].rstrip("]")

            p_apply = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--update", "--global-tools", "none", "--target", str(proj), "--home", str(home), "--expect-plan", digest,
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(0, p_apply.returncode, p_apply.stderr)
            self.assertIn("[UPDATE-STATUS=CLEAN]", p_apply.stdout)
            self.assertNotIn("人脑防黑盒双路口", (proj / "AGENTS.md").read_text(encoding="utf-8"))

            # Reusing the stale digest now must exit 2 with [PLAN-STALE].
            p_stale = subprocess.run(
                [
                    sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "setup_project.py"),
                    "--update", "--global-tools", "none", "--target", str(proj), "--home", str(home), "--expect-plan", digest,
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            self.assertEqual(2, p_stale.returncode)
            self.assertIn("[PLAN-STALE]", p_stale.stderr)

    def test_legacy_antigravity_full_migration_multiblock_edited_second_and_lock_serialization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home = base / "home"
            (home / ".gemini" / "config").mkdir(parents=True)
            (home / ".codex").mkdir(parents=True)
            src = self._make_fake_source(base / "repo")
            tmpl_501 = dict((v, t) for v, _, _, _, t in sp.HISTORICAL_TEMPLATES)["501c7f0"]

            # 1. Untouched legacy Antigravity rules/AGENTS.md (fl-ai-universal:full) migrates cleanly; customized one skips!
            plugin_dir = home / sp.ANTIGRAVITY_PLUGIN_REL_DIR
            (plugin_dir / "rules").mkdir(parents=True)
            (plugin_dir / "plugin.json").write_text(sp.build_antigravity_plugin_json(), encoding="utf-8")
            ag_rules = plugin_dir / "rules" / "AGENTS.md"
            legacy_ag = sp._render_legacy_global_plugin_full(
                tmpl_501, src.as_posix(), "2026-12-17", handoff_dir=None, handoff_style="aad18f0"
            )
            custom_ag = (legacy_ag + "\n# User appended rule\n").encode("utf-8")
            ag_rules.write_bytes(custom_ag)
            res_ag_custom = sp.update_managed(src, home, tools=["antigravity"], stamp="2026-12-19")
            self.assertEqual("NEEDS-CONFIRM", res_ag_custom.status)
            self.assertEqual(custom_ag, ag_rules.read_bytes())

            ag_rules.write_bytes(legacy_ag.encode("utf-8"))
            res_ag_ok = sp.update_managed(src, home, tools=["antigravity"], stamp="2026-12-19")
            self.assertEqual("CLEAN", res_ag_ok.status)
            self.assertIn("fl-ai-universal:start | scope: global", ag_rules.read_text(encoding="utf-8"))
            self.assertIn("sha256:", ag_rules.read_text(encoding="utf-8"))

            # 2. Multi-block under --global where block 2 was edited by user -> SKIP USER-MODIFIED, block 2 NOT deleted!
            cur_tmpl = (src / "templates" / "AGENTS.md").read_text(encoding="utf-8")
            valid_block = sp.build_global_managed_block(cur_tmpl, src.as_posix(), "2026-12-10")
            edited_block2 = valid_block.replace("实跑举证", "我的验证规范")
            codex_md = home / ".codex" / "AGENTS.md"
            two_blocks = (valid_block + "\n\n# Mid\n\n" + edited_block2 + "\n").encode("utf-8")
            codex_md.write_bytes(two_blocks)
            acts_g, _ = sp.setup_global(src, home, tools=["codex"], stamp="2026-12-19")
            self.assertEqual(["SKIP"], [a.op for a in acts_g])
            self.assertIn("USER-MODIFIED", acts_g[0].detail)
            self.assertEqual(two_blocks, codex_md.read_bytes())

            # 3. Cross-process exclusive target lock serializes two concurrent writers cleanly.
            codex_md.write_bytes(
                sp._render_legacy_global_block(tmpl_501, src.as_posix(), "2026-12-17", handoff_dir=None, handoff_style="aad18f0").encode("utf-8")
                + b"\n"
            )
            lock_holder_code = "\n".join(
                [
                    "import pathlib, sys, time",
                    f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})",
                    "import setup_project as sp",
                    f"home = pathlib.Path({str(home)!r}).resolve()",
                    f"target = pathlib.Path({str(codex_md)!r}).resolve()",
                    "with sp._acquire_target_locks(home, [target]):",
                    "    print('LOCKED', flush=True)",
                    "    time.sleep(0.4)",
                ]
            )
            import time as _time
            with subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", "-c", lock_holder_code],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
            ) as holder:
                assert holder.stdout is not None and holder.stderr is not None
                line = holder.stdout.readline().strip()
                if line != "LOCKED":
                    self.fail(f"Expected LOCKED from lock holder, got {line!r}; stderr={holder.stderr.read()!r}")
                t0 = _time.monotonic()
                res_locked = sp.update_managed(src, home, tools=["codex"], stamp="2026-12-19")
                elapsed = _time.monotonic() - t0
                holder.wait(timeout=10)
                self.assertEqual(0, holder.returncode, holder.stderr.read())
                self.assertEqual("CLEAN", res_locked.status)
                self.assertGreaterEqual(elapsed, 0.25, "update_managed must block until external lock holder releases")
            self.assertIn("sha256:", codex_md.read_text(encoding="utf-8"))

if __name__ == "__main__":
    unittest.main()
