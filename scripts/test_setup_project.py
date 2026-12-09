#!/usr/bin/env python3
"""Unit tests for scripts/setup_project.py."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import setup_project as sp

REPO_ROOT = Path(__file__).resolve().parent.parent


class SetupProjectTest(unittest.TestCase):
    def test_fresh_project_dry_run_and_install_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "fczds"
            target.mkdir()

            # Dry run writes nothing
            dry_actions = sp.setup_project(REPO_ROOT, target, dry_run=True, stamp="2026-12-09")
            self.assertEqual(["CREATE", "CREATE"], [a.op for a in dry_actions])
            self.assertFalse((target / "AGENTS.md").exists())
            self.assertFalse((target / ".agents").exists())

            # Real install writes AGENTS.md (with resolved local path) + project-local skill
            actions = sp.setup_project(REPO_ROOT, target, stamp="2026-12-09")
            self.assertEqual(["CREATE", "CREATE"], [a.op for a in actions])

            agents_text = (target / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn(REPO_ROOT.as_posix(), agents_text)
            self.assertNotIn("<fl-ai-universal>", agents_text)
            self.assertIn("fl-ai-universal:full", agents_text)
            self.assertIn("2026-12-09", agents_text)

            skill_dst = target / ".agents" / "skills" / "human-sync-gate" / "SKILL.md"
            self.assertTrue(skill_dst.is_file())
            self.assertEqual(
                (REPO_ROOT / "skills" / "human-sync-gate" / "SKILL.md").read_bytes(),
                skill_dst.read_bytes(),
            )

            # Re-run is idempotent
            rerun = sp.setup_project(REPO_ROOT, target, stamp="2026-12-10")
            self.assertEqual(["SKIP", "SKIP"], [a.op for a in rerun])

    def test_existing_agents_preserves_content_and_appends_delimited_dated_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "existing_proj"
            target.mkdir()
            original = "# Existing Project Rules\n\n1. Never touch prod DB.\n"
            (target / "AGENTS.md").write_text(original, encoding="utf-8")

            actions = sp.setup_project(REPO_ROOT, target, stamp="2026-12-09")
            self.assertEqual(["APPEND", "CREATE"], [a.op for a in actions])

            after = (target / "AGENTS.md").read_text(encoding="utf-8")
            self.assertTrue(after.startswith(original))
            self.assertIn("---", after)
            self.assertIn("fl-ai-universal", after)
            self.assertIn("2026-12-09", after)
            self.assertIn("<!-- fl-ai-universal:start", after)
            self.assertIn("<!-- fl-ai-universal:end -->", after)
            self.assertIn(f"{REPO_ROOT.as_posix()}/scripts/safe_diff.py", after)
            self.assertIn(f"{REPO_ROOT.as_posix()}/multi-agent.md", after)

            # Re-run on next day is idempotent (no duplicate appended block)
            rerun = sp.setup_project(REPO_ROOT, target, stamp="2026-12-10")
            self.assertEqual(["SKIP", "SKIP"], [a.op for a in rerun])
            self.assertEqual(1, (target / "AGENTS.md").read_text(encoding="utf-8").count("<!-- fl-ai-universal:start"))

            # Switching to portable updates ONLY the managed block in place
            portable_run = sp.setup_project(REPO_ROOT, target, portable=True, stamp="2026-12-10")
            self.assertEqual(["UPDATE", "SKIP"], [a.op for a in portable_run])
            updated = (target / "AGENTS.md").read_text(encoding="utf-8")
            self.assertTrue(updated.startswith(original))
            self.assertIn("<fl-ai-universal>/scripts/safe_diff.py", updated)
            self.assertEqual(1, updated.count("<!-- fl-ai-universal:start"))

    def test_exclude_local_git_only_writes_info_exclude_and_never_touches_gitignore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "git_proj"
            (target / ".git" / "info").mkdir(parents=True)
            (target / ".gitignore").write_text("node_modules/\n", encoding="utf-8")

            actions = sp.setup_project(REPO_ROOT, target, exclude_local_git=True, stamp="2026-12-09")
            self.assertEqual(["CREATE", "CREATE", "APPEND"], [a.op for a in actions])

            # Shared .gitignore untouched
            self.assertEqual("node_modules/\n", (target / ".gitignore").read_text(encoding="utf-8"))
            exclude_txt = (target / ".git" / "info" / "exclude").read_text(encoding="utf-8")
            self.assertIn(".agents/skills/human-sync-gate/", exclude_txt)
            self.assertIn("AGENTS.md", exclude_txt)

            # Re-run does not duplicate exclude entries
            rerun = sp.setup_project(REPO_ROOT, target, exclude_local_git=True, stamp="2026-12-10")
            self.assertEqual(["SKIP", "SKIP", "SKIP"], [a.op for a in rerun])

    def test_refuses_self_target_and_missing_target(self) -> None:
        with self.assertRaises(ValueError):
            sp.setup_project(REPO_ROOT, REPO_ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist"
            with self.assertRaises(FileNotFoundError):
                sp.setup_project(REPO_ROOT, missing)


if __name__ == "__main__":
    unittest.main()
