#!/usr/bin/env python3
"""Unit tests for scripts/handoff.py."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import handoff as ho  # noqa: E402


def _run_handoff(
    *args: str,
    stdin_text: str | None = None,
    env_extra: dict[str, str] | None = None,
    script_dir: Path = SCRIPTS_DIR,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop(ho.HANDOFF_ENV_VAR, None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(script_dir / "handoff.py"), *args],
        input=stdin_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        env=env,
        check=False,
    )


def _create_dir_link(link_path: Path, target_dir: Path) -> bool:
    """Create a directory symlink (or Windows NTFS junction fallback); returns False if OS denies both."""
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
        return True
    except OSError:
        if os.name == "nt":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
                capture_output=True,
                check=False,
            )
            return proc.returncode == 0 and link_path.exists()
        return False


class HandoffTest(unittest.TestCase):
    def test_four_level_root_resolution_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            cfg_dir = base / "from-config"
            env_dir = base / "from-env"
            cli_dir = base / "from-cli"

            # 4. Default fallback (~/.fl-ai-handoff)
            res_default = ho.resolve_handoff_root(home_dir=fake_home, tool_repo_root=REPO_ROOT, env={})
            self.assertEqual("default", res_default.source)
            self.assertEqual((fake_home / ho.DEFAULT_HANDOFF_DIR_NAME).resolve(), res_default.path)

            # 3. Config file overrides default
            ho.save_handoff_config(fake_home, cfg_dir.resolve())
            res_cfg = ho.resolve_handoff_root(home_dir=fake_home, tool_repo_root=REPO_ROOT, env={})
            self.assertEqual("config", res_cfg.source)
            self.assertEqual(cfg_dir.resolve(), res_cfg.path)

            # 2. Environment variable overrides config
            res_env = ho.resolve_handoff_root(
                home_dir=fake_home,
                tool_repo_root=REPO_ROOT,
                env={ho.HANDOFF_ENV_VAR: str(env_dir)},
            )
            self.assertEqual("env", res_env.source)
            self.assertEqual(env_dir.resolve(), res_env.path)

            # 1. Explicit CLI --dir overrides env & config
            res_cli = ho.resolve_handoff_root(
                cli_dir=str(cli_dir),
                home_dir=fake_home,
                tool_repo_root=REPO_ROOT,
                env={ho.HANDOFF_ENV_VAR: str(env_dir)},
            )
            self.assertEqual("cli", res_cli.source)
            self.assertEqual(cli_dir.resolve(), res_cli.path)

            # Special keyword 'default' and '~/' expansion
            res_kw = ho.resolve_handoff_root(cli_dir="default", home_dir=fake_home, tool_repo_root=REPO_ROOT, env={})
            self.assertEqual((fake_home / ho.DEFAULT_HANDOFF_DIR_NAME).resolve(), res_kw.path)
            res_tilde = ho.resolve_handoff_root(cli_dir="~/my-relay", home_dir=fake_home, tool_repo_root=REPO_ROOT, env={})
            self.assertEqual((fake_home / "my-relay").resolve(), res_tilde.path)

    def test_validate_handoff_root_blocks_dangerous_locations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            projects = base / "projects"
            repo_a = projects / "repo-a"
            repo_a.mkdir(parents=True)

            fs_root = Path(base.anchor) if base.anchor else Path("/")

            bad_cases = [
                str(fs_root),                      # Drive / filesystem root (e.g., D:\ or /)
                "~",                               # $HOME itself
                str(fake_home),                    # $HOME itself by absolute path
                str(REPO_ROOT),                    # Tool repo itself
                str(REPO_ROOT / "sub-handoff"),    # Inside tool repo
                str(repo_a),                       # Target repo itself
                str(repo_a / "handoff"),           # Inside target repo
                str(projects),                     # Parent dir containing target repo
            ]
            for bad in bad_cases:
                with self.subTest(bad=bad):
                    with self.assertRaises(ValueError):
                        ho.validate_handoff_root(
                            bad,
                            fake_home,
                            tool_repo_root=REPO_ROOT,
                            target_repo_root=repo_a,
                        )

    def test_readonly_commands_never_create_missing_root_or_leak_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            # Sibling secret sitting in handoff_root's parent directory (simulating D:\secret-folder)
            secret_sibling = base / "TOP_SECRET_PARENT_SIBLING"
            secret_sibling.mkdir()
            (secret_sibling / "passwords.txt").write_text("DO_NOT_READ", encoding="utf-8")

            missing_handoff = base / "ai-handoff"

            for cmd in ("status", "latest"):
                proc = _run_handoff(cmd, "--dir", str(missing_handoff), "--home", str(fake_home))
                self.assertEqual(0, proc.returncode, proc.stderr)
                self.assertIn("[HANDOFF=EMPTY]", proc.stdout)
                self.assertNotIn("TOP_SECRET_PARENT_SIBLING", proc.stdout)
                self.assertFalse(missing_handoff.exists(), f"{cmd} must never create missing handoff dir")

            # next --dry-run also creates nothing
            proc_dry = _run_handoff(
                "next",
                "--dir", str(missing_handoff),
                "--home", str(fake_home),
                "--task", "demo",
                "--stage", "plan",
                "--model", "gemini",
                "--dry-run",
            )
            self.assertEqual(0, proc_dry.returncode, proc_dry.stderr)
            self.assertIn("[WRITTEN=DRY-RUN]", proc_dry.stdout)
            self.assertFalse(missing_handoff.exists())

    def test_multi_round_append_only_flow_and_ten_plus_numbering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            repo_a = base / "repo-a"
            repo_a.mkdir()
            handoff_dir = base / "ai-handoff"
            secret_sibling = base / "PARENT_DRIVE_PRIVATE"
            secret_sibling.mkdir()

            # Round 1 plan: auto-creates missing handoff root & task folder and writes 01-plan-gemini.md
            p1 = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_a),
                "--task", "Multimodal Media Sense",
                "--stage", "plan",
                "--model", "gemini",
                "--date", "2026-12-14",
                "--write-stdin",
                stdin_text="# Plan v1\nInitial draft.\n",
            )
            self.assertEqual(0, p1.returncode, p1.stderr)
            self.assertIn("[NEXT-SEQ] 01", p1.stdout)
            self.assertIn("[WRITTEN=YES]", p1.stdout)
            self.assertIn("[RELAY-CMD]", p1.stdout)
            self.assertNotIn("PARENT_DRIVE_PRIVATE", p1.stdout)

            task_dir = handoff_dir / "2026-12-14-multimodal-media-sense"
            self.assertTrue((task_dir / "01-plan-gemini.md").is_file())
            self.assertTrue((task_dir / ho.TASK_META_FILENAME).is_file())

            # Latest --repo <repo_a> --read finds exact repo match without --task
            p_latest = _run_handoff(
                "latest",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_a),
                "--read",
            )
            self.assertEqual(0, p_latest.returncode, p_latest.stderr)
            self.assertIn("[MATCH=REPO-EXACT]", p_latest.stdout)
            self.assertIn("[NEXT-SEQ] 02", p_latest.stdout)
            self.assertIn("Initial draft.", p_latest.stdout)
            self.assertNotIn("PARENT_DRIVE_PRIVATE", p_latest.stdout)

            # Simulate 3-round review + impl + review/fix loop up to sequence 10 (omitting --task, reusing --repo)
            stages = [
                ("review", "claude"),
                ("plan", "gemini"),
                ("review", "claude"),
                ("plan", "gemini"),
                ("review", "claude"),
                ("impl", "gemini"),
                ("codereview", "claude"),
                ("fix", "gemini"),
                ("codereview", "claude"),
            ]
            for expected_seq, (stage, model) in enumerate(stages, start=2):
                p = _run_handoff(
                    "next",
                    "--dir", str(handoff_dir),
                    "--home", str(fake_home),
                    "--repo", str(repo_a),
                    "--stage", stage,
                    "--model", model,
                    "--date", "2026-12-14",
                    "--write-stdin",
                    stdin_text=f"Step {expected_seq:02d} {stage} by {model}\n",
                )
                self.assertEqual(0, p.returncode, p.stderr)
                self.assertIn(f"[NEXT-SEQ] {expected_seq:02d}", p.stdout)
                self.assertTrue((task_dir / f"{expected_seq:02d}-{stage}-{model}.md").is_file())

            # Read historical 01 file specifically and test output byte cap
            p_read = _run_handoff(
                "read",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--task", "multimodal-media-sense",
                "--file", "01-plan-gemini.md",
            )
            self.assertEqual(0, p_read.returncode, p_read.stderr)
            self.assertIn("Initial draft.", p_read.stdout)

            # Big file must be cleanly capped at --max-bytes
            big_text = "A" * 5000 + "\n"
            p_big = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_a),
                "--stage", "notes",
                "--model", "gemini",
                "--write-stdin",
                stdin_text=big_text,
            )
            self.assertEqual(0, p_big.returncode, p_big.stderr)
            p_capped = _run_handoff(
                "latest",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_a),
                "--read",
                "--max-bytes", "1024",
            )
            self.assertEqual(0, p_capped.returncode, p_capped.stderr)
            self.assertLessEqual(len(p_capped.stdout.encode("utf-8")), 1025)

    def test_multi_repo_isolation_and_unrecorded_manual_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            repo_a = base / "repo-a"
            repo_b = base / "repo-b"
            repo_c = base / "repo-c"
            for r in (repo_a, repo_b, repo_c):
                r.mkdir()
            handoff_dir = base / "ai-handoff"

            # Repo A creates task first, Repo B creates task second
            self.assertEqual(
                0,
                _run_handoff(
                    "next", "--dir", str(handoff_dir), "--home", str(fake_home),
                    "--repo", str(repo_a), "--task", "task-a", "--stage", "plan", "--model", "gemini",
                    "--date", "2026-12-13", "--write-stdin", stdin_text="Plan A\n",
                ).returncode,
            )
            self.assertEqual(
                0,
                _run_handoff(
                    "next", "--dir", str(handoff_dir), "--home", str(fake_home),
                    "--repo", str(repo_b), "--task", "task-b", "--stage", "plan", "--model", "gemini",
                    "--date", "2026-12-14", "--write-stdin", stdin_text="Plan B\n",
                ).returncode,
            )

            # Repo A latest returns Repo A's task, NOT Repo B's newer task
            p_a = _run_handoff("latest", "--dir", str(handoff_dir), "--home", str(fake_home), "--repo", str(repo_a), "--read")
            self.assertEqual(0, p_a.returncode, p_a.stderr)
            self.assertIn("[TASK] 2026-12-13-task-a", p_a.stdout)
            self.assertIn("Plan A", p_a.stdout)
            self.assertNotIn("Plan B", p_a.stdout)

            # Repo C (no tasks) does NOT silently return Repo B's plan
            p_c = _run_handoff("latest", "--dir", str(handoff_dir), "--home", str(fake_home), "--repo", str(repo_c), "--read")
            self.assertEqual(0, p_c.returncode, p_c.stderr)
            self.assertIn("[REPO-MATCH=NONE]", p_c.stdout)
            self.assertNotIn("Plan B", p_c.stdout)

            # Manually created folder without .handoff-meta.json still works cleanly
            manual_root = base / "manual-handoff"
            manual_task = manual_root / "2026-12-14-manual"
            manual_task.mkdir(parents=True)
            (manual_task / "01-plan-gemini.md").write_text("Manual plan\n", encoding="utf-8")
            p_man = _run_handoff("latest", "--dir", str(manual_root), "--home", str(fake_home), "--repo", str(repo_c), "--read")
            self.assertEqual(0, p_man.returncode, p_man.stderr)
            self.assertIn("[MATCH=UNRECORDED-FALLBACK]", p_man.stdout)
            self.assertIn("Manual plan", p_man.stdout)

    def test_repo_conflict_blocks_explicit_reads_and_writes_before_allocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, repo_a, repo_b = base / "handoff", base / "a", base / "b"
            repo_a.mkdir()
            repo_b.mkdir()
            task = "2026-12-28-export"
            folder = root / task
            folder.mkdir(parents=True)
            (folder / ho.TASK_META_FILENAME).write_text(json.dumps({"repo": repo_a.as_posix()}), encoding="utf-8")
            (folder / "01-impl-one.md").write_bytes(b"A-only")
            before = {p.name: p.read_bytes() for p in folder.iterdir()}
            common = ("--dir", str(root), "--home", str(base / "home"), "--repo", str(repo_b))
            write = ("next", "--date", "2026-12-28", "--model", "two", "--write-stdin")
            for selector in (task, "export"):
                for flags in (
                    ("latest", "--read-main"),
                    ("read", "--file", "01-impl-one.md"),
                    (*write, "--stage", "codereview"),
                    (*write, "--stage", "plan", "--dry-run"),
                    (*write, "--stage", "impl", "--new-task"),
                ):
                    with self.subTest(selector=selector, flags=flags):
                        out, err = io.StringIO(), io.StringIO()
                        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                                mock.patch.object(sys, "stdin", io.StringIO("B-only")):
                            rc = ho.main([*flags, *common, "--task", selector])
                        self.assertEqual(2, rc)
                        self.assertIn("--repo", err.getvalue())
                        self.assertNotIn("A-only", out.getvalue() + err.getvalue())
                        self.assertEqual(before, {p.name: p.read_bytes() for p in folder.iterdir()})

    def test_damaged_repo_record_never_becomes_an_unrecorded_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, task = base / "handoff", "2026-12-28-export"
            folder = root / task
            folder.mkdir(parents=True)
            meta = folder / ho.TASK_META_FILENAME
            (folder / "01-impl-one.md").write_bytes(b"not for another repo")
            manual = root / "2026-12-27-manual"
            manual.mkdir()
            (manual / "01-plan-one.md").write_bytes(b"legacy")
            for broken in (b'{"repo":', b'{}', b'{"repo":42}'):
                with self.subTest(broken=broken):
                    meta.write_bytes(broken)
                    self.assertEqual([manual.name], [t.name for t in ho._discover_tasks(root)])
                    with self.assertRaisesRegex(ValueError, "ownership"):
                        ho._select_task(root, task, base / "other")
                    with self.assertRaisesRegex(ValueError, "ownership"):
                        ho._read_task_meta(folder)
                    self.assertEqual(broken, meta.read_bytes())

    def test_same_slug_uses_own_repo_or_creates_a_distinct_dated_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, repo_a, repo_b = base / "handoff", base / "a", base / "b"
            common = ("--dir", str(root), "--home", str(base / "home"), "--task", "export")
            for repo, stamp in ((repo_a, "2026-12-27"), (repo_b, "2026-12-28")):
                repo.mkdir()
                result = _run_handoff("next", *common, "--repo", str(repo), "--date", stamp,
                                      "--stage", "impl", "--model", "one", "--write-stdin", stdin_text=repo.name)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn(f"[TASK] {stamp}-export (new)", result.stdout)
                self.assertEqual(repo.name, (root / f"{stamp}-export" / "01-impl-one.md").read_text(encoding="utf-8"))

            # Ambiguous without a repo. An explicit repo must pick the right one even if older.
            for flags in (("read", "--file", "01-impl-one.md"), ("latest", "--read")):
                result = _run_handoff(*flags, *common, "--repo", str(repo_a))
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("[TASK] 2026-12-27-export", result.stdout)
                self.assertTrue(result.stdout.strip().endswith("\na"))
            result = _run_handoff("next", *common, "--repo", str(repo_a), "--stage", "review", "--model", "two",
                                  "--write-stdin", stdin_text="A review")
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("[TASK] 2026-12-27-export (reused)", result.stdout)
            self.assertFalse((root / "2026-12-28-export" / "02-review-two.md").exists())

    def test_write_rechecks_repo_after_another_writer_claims_manual_task(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = base / "repo"
            repo.mkdir()
            original_lock = ho._task_write_lock

            @contextlib.contextmanager
            def lock_after_competing_writer(folder: Path):
                with original_lock(folder):
                    (folder / ho.TASK_META_FILENAME).write_text(json.dumps({"repo": str(base / "other")}), encoding="utf-8")
                    yield

            for stage in ("codereview", "third"):
                task = f"2026-12-28-{stage}"
                folder = base / "handoff" / task
                folder.mkdir(parents=True)
                (folder / "01-impl-one.md").write_bytes(b"manual")
                args = ["next", "--dir", str(folder.parent), "--home", str(base / "home"), "--repo", str(repo),
                        "--task", task, "--stage", stage, "--model", "two", "--write-stdin"]
                if stage == "third":
                    args.extend(["--target", "01-impl-one.md"])
                with self.subTest(stage=stage), mock.patch.object(ho, "_task_write_lock", lock_after_competing_writer), \
                        mock.patch.object(sys, "stdin", io.StringIO("review")), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(2, ho.main(args))
                    self.assertIn("--repo", err.getvalue())
                    self.assertTrue((folder / ho.TASK_META_FILENAME).is_file())
                    self.assertEqual(["01-impl-one.md"], [p.name for p in folder.glob("*.md")])

    def test_explicit_task_lookup_never_reads_unrelated_siblings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            handoff_dir = base / "ai-handoff"
            for name, body in (("2026-12-17-target", "TARGET_BODY"), ("2026-12-16-unrelated", "SIBLING_SECRET")):
                task = handoff_dir / name
                task.mkdir(parents=True)
                (task / "01-impl-gemini.md").write_text(body + "\n", encoding="utf-8")
                (task / ho.TASK_META_FILENAME).write_text('{"version": 1, "repo": "x"}', encoding="utf-8")
            root_norm = os.path.normcase(str(handoff_dir.resolve()))
            sibling_norm = os.path.normcase(str((handoff_dir / "2026-12-16-unrelated").resolve()))
            common = ("--dir", str(handoff_dir), "--home", str(fake_home))

            def run_spied(*argv: str) -> tuple[int, str, list[str], list[str]]:
                out = io.StringIO()
                with mock.patch.object(ho.os, "scandir", wraps=os.scandir) as scan_spy, mock.patch.object(
                    ho, "_read_task_meta", wraps=ho._read_task_meta
                ) as meta_spy, contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    rc = ho.main(list(argv))
                scanned = [os.path.normcase(str(Path(c.args[0]).resolve())) for c in scan_spy.call_args_list]
                metas = [os.path.normcase(str(Path(c.args[0]).resolve())) for c in meta_spy.call_args_list]
                return rc, out.getvalue(), scanned, metas

            # Exact YYYY-MM-DD-<slug> folder: the handoff root itself is never listed.
            for argv in (
                ("read", *common, "--task", "2026-12-17-target", "--file", "01-impl-gemini.md"),
                ("latest", *common, "--task", "2026-12-17-target", "--read"),
                ("next", *common, "--task", "2026-12-17-target", "--stage", "codereview", "--model", "claude", "--dry-run"),
                ("next", *common, "--task", "2026-12-17-target", "--stage", "third", "--model", "claude",
                 "--target", "01-impl-gemini.md", "--dry-run"),
            ):
                rc, out, scanned, metas = run_spied(*argv)
                self.assertEqual(0, rc, argv)
                self.assertNotIn(root_norm, scanned, argv)
                self.assertNotIn(sibling_norm, scanned + metas, argv)
                self.assertNotIn("SIBLING_SECRET", out)
                self.assertNotIn("2026-12-16-unrelated", out)
            self.assertIn("[NEXT-SEQ] 02", out)
            self.assertNotIn("TARGET_BODY", out)
            self.assertFalse((handoff_dir / "2026-12-17-target" / ho.TASK_LOCK_FILENAME).exists())

            # Bare slug: names are listed, but unrelated siblings are never opened.
            for argv in (
                ("read", *common, "--task", "target", "--file", "01-impl-gemini.md"),
                ("next", *common, "--task", "target", "--stage", "codereview", "--model", "claude", "--dry-run"),
            ):
                rc, out, scanned, metas = run_spied(*argv)
                self.assertEqual(0, rc, argv)
                self.assertNotIn(sibling_norm, scanned + metas, argv)
                self.assertNotIn("2026-12-16-unrelated", out)
            self.assertIn("[TASK] 2026-12-17-target (reused)", out)

            # Missing exact task fails cleanly without listing what else exists.
            rc, out, scanned, _ = run_spied("read", *common, "--task", "2026-12-18-missing", "--file", "01-impl-gemini.md")
            self.assertEqual(2, rc)
            self.assertNotIn(root_norm, scanned)

            # Exact lookup still refuses a task folder that is a link pointing outside the root.
            outside_dir = base / "outside-secret"
            outside_dir.mkdir()
            (outside_dir / "01-plan-secret.md").write_text("SECRET_DATA\n", encoding="utf-8")
            if _create_dir_link(handoff_dir / "2099-01-01-evil-link", outside_dir):
                for argv in (
                    ("read", *common, "--task", "2099-01-01-evil-link", "--file", "01-plan-secret.md"),
                    ("latest", *common, "--task", "2099-01-01-evil-link", "--read"),
                    ("next", *common, "--task", "2099-01-01-evil-link", "--stage", "plan", "--model", "gemini", "--dry-run"),
                ):
                    proc = _run_handoff(*argv)
                    self.assertEqual(2, proc.returncode, argv)
                    self.assertNotIn("SECRET_DATA", proc.stdout)

    def test_traversal_and_symlink_escape_are_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            handoff_dir = base / "ai-handoff"
            task_dir = handoff_dir / "2026-12-14-safe"
            task_dir.mkdir(parents=True)
            (task_dir / "01-plan-gemini.md").write_text("Safe plan\n", encoding="utf-8")
            outside_dir = base / "outside-secret"
            outside_dir.mkdir()
            (outside_dir / "01-plan-secret.md").write_text("SECRET_DATA\n", encoding="utf-8")

            # Traversal arguments fail with exit 2
            for bad_args in (
                ("read", "--dir", str(handoff_dir), "--home", str(fake_home), "--task", "../outside-secret", "--file", "01-plan-secret.md"),
                ("read", "--dir", str(handoff_dir), "--home", str(fake_home), "--task", "2026-12-14-safe", "--file", "../../outside-secret/01-plan-secret.md"),
                ("next", "--dir", str(handoff_dir), "--home", str(fake_home), "--task", "../escape", "--stage", "plan", "--model", "gemini"),
                ("next", "--dir", str(handoff_dir), "--home", str(fake_home), "--task", "safe", "--stage", "../bad", "--model", "gemini"),
                ("next", "--dir", str(handoff_dir), "--home", str(fake_home), "--task", "safe", "--stage", "plan", "--model", "../bad"),
            ):
                proc = _run_handoff(*bad_args)
                self.assertEqual(2, proc.returncode, f"Expected exit 2 for {bad_args}, got {proc.returncode}")
                self.assertNotIn("SECRET_DATA", proc.stdout)

            # Directory link inside handoff_dir pointing outside is skipped on latest & rejected on read
            evil_task_link = handoff_dir / "2099-01-01-evil-link"
            if _create_dir_link(evil_task_link, outside_dir):
                p_lat = _run_handoff("latest", "--dir", str(handoff_dir), "--home", str(fake_home), "--read")
                self.assertEqual(0, p_lat.returncode, p_lat.stderr)
                self.assertIn("[TASK] 2026-12-14-safe", p_lat.stdout)
                self.assertNotIn("SECRET_DATA", p_lat.stdout)

                # Using symlink/junction itself as handoff root is rejected
                evil_root_link = base / "evil-handoff-root"
                if _create_dir_link(evil_root_link, outside_dir):
                    p_root = _run_handoff("status", "--dir", str(evil_root_link), "--home", str(fake_home))
                    self.assertEqual(2, p_root.returncode)
                    # Creating new subdir under symlink/junction parent is also rejected
                    p_sub = _run_handoff("next", "--dir", str(evil_root_link / "child"), "--home", str(fake_home), "--task", "t", "--stage", "plan", "--model", "gemini")
                    self.assertEqual(2, p_sub.returncode)

    def test_blank_stdin_is_rejected_before_creating_anything(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, repo, root = base / "home", base / "repo", base / "handoff"
            home.mkdir()
            repo.mkdir()
            for body in ("", " \t\n　", "\ufeff\n", "\n\ufeff\n", "\ufeff \t\ufeff"):
                with self.subTest(body=body):
                    result = _run_handoff(
                        "next", "--dir", str(root), "--home", str(home), "--repo", str(repo),
                        "--task", "2026-12-27-empty", "--stage", "fix", "--model", "gpt",
                        "--write-stdin", stdin_text=body,
                    )
                    self.assertEqual(2, result.returncode)
                    self.assertIn("--write-stdin requires non-empty", result.stderr)
                    self.assertNotIn("[WRITTEN=YES]", result.stdout)
                    self.assertFalse(root.exists())

    def test_invalid_utf8_is_rejected_before_creating_anything(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, repo, root = base / "home", base / "repo", base / "handoff"
            home.mkdir()
            repo.mkdir()
            # A valid title must not hide a malformed byte later in the input.
            result = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "handoff.py"),
                 "next", "--dir", str(root), "--home", str(home), "--repo", str(repo),
                 "--task", "2026-12-27-invalid", "--stage", "fix", "--model", "gpt", "--write-stdin"],
                input=b"# Fix\n\xff\xfe\x80\n", capture_output=True,
            )
            self.assertEqual(2, result.returncode)
            self.assertIn(b"--write-stdin requires valid UTF-8", result.stderr)
            self.assertEqual(b"", result.stdout)
            self.assertFalse(root.exists())

    def test_write_echoes_first_and_last_nonblank_lines_without_changing_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, repo, root = base / "home", base / "repo", base / "handoff"
            home.mkdir()
            repo.mkdir()
            task = "2026-12-27-preview"
            cases = (("🟡 带已知边界放行", "本轮未验项：无"), ("# Fix", "????"), ("?? ???????", "�"))
            for seq, (first, last) in enumerate(cases, 1):
                with self.subTest(first=first):
                    body = f"\n{first}\n第二行只存盘\n{last}\n \t\n"
                    result = _run_handoff(
                        "next", "--dir", str(root), "--home", str(home), "--repo", str(repo),
                        "--task", task, "--stage", "review", "--model", "claude",
                        "--write-stdin", stdin_text=body,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    header, marker, card = result.stdout.partition("[RELAY-CMD]\n")
                    self.assertIn("[WRITTEN=YES]", header)
                    self.assertIn(f"[FIRST-LINE] {first}\n[LAST-LINE] {last}\n", header)
                    self.assertTrue(marker and card.startswith("请完整读取"))
                    self.assertNotIn("第二行只存盘", result.stdout)
                    self.assertEqual(body.encode(), (root / task / f"{seq:02d}-review-claude.md").read_bytes())

    def test_input_file_preserves_utf8_body_and_skips_shell_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo, root = base / "my repo", base / "handoff"
            repo.mkdir()
            task = "2026-12-27-file"
            common = ("next", "--dir", str(root), "--repo", str(repo), "--task", task,
                      "--stage", "fix", "--model", "gpt", "--home", str(base / "home"))
            env = {key: str(base) for key in ("TEMP", "TMP", "TMPDIR")}
            scratch = base / "ai-scratch" / repo.name
            scratch.mkdir(parents=True)
            body = "# Code Review\r\n中文正文，保留问号 ???\r\nUnverified: none".encode()
            for seq, folder in enumerate((repo, scratch), 1):
                source = folder / "中文 草稿.md"
                original = (b"\xef\xbb\xbf" if seq == 1 else b"") + body
                source.write_bytes(original)
                args = (*common, "--input-file", str(source))
                preview = _run_handoff(*args, "--dry-run", env_extra=env)
                self.assertEqual(0, preview.returncode, preview.stderr)
                self.assertNotIn("[FIRST-LINE]", preview.stdout)
                target = root / task / f"{seq:02d}-fix-gpt.md"
                self.assertFalse(target.exists())
                result = _run_handoff(*args, env_extra=env)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("[FIRST-LINE] # Code Review\n[LAST-LINE] Unverified: none", result.stdout)
                self.assertEqual(body, target.read_bytes())
                self.assertEqual(original, source.read_bytes())

    def test_input_file_rejects_invalid_or_out_of_scope_drafts_before_allocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo, root = base / "repo", base / "handoff"
            repo.mkdir()
            args = ("next", "--dir", str(root), "--repo", str(repo), "--task", "2026-12-27-file",
                    "--stage", "fix", "--model", "gpt", "--input-file")
            source = repo / "draft.md"
            outside = base / "outside"
            outside.mkdir()
            secret = outside / source.name
            secret.write_bytes(b"OUTSIDE_BODY")
            bad = [(str(secret),), (str(repo),), (str(source), "--write-stdin")]
            if _create_dir_link(repo / "link", outside):
                bad.append((str(repo / "link" / source.name),))
            for payload in (b"", b"# OK\n\xff", "\n\ufeff \t\n".encode()):
                source.write_bytes(payload)
                result = _run_handoff(*args, str(source))
                self.assertEqual(2, result.returncode)
                self.assertIn("--input-file requires", result.stderr)
                self.assertFalse(root.exists())
            source.write_text("valid", encoding="utf-8")
            for extra in bad:
                with self.subTest(extra=extra):
                    result = _run_handoff(*args, *extra)
                    self.assertEqual(2, result.returncode)
                    self.assertNotIn("OUTSIDE_BODY", result.stdout + result.stderr)
                    self.assertFalse(root.exists())

    def test_concurrent_writers_recheck_numbers_after_lock_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=2) as pool:
            base = Path(tmp).resolve()
            task = "2026-12-27-concurrent"
            folder = base / "handoff" / task
            folder.mkdir(parents=True)
            (folder / "01-impl-gpt.md").write_bytes(b"original")
            common = ("next", "--dir", str(folder.parent), "--home", str(base / "home"),
                      "--task", task, "--stage", "codereview", "--write-stdin")
            with ho._task_write_lock(folder):
                # Launch two real CLIs while a third writer still owns the task.
                jobs = {name: pool.submit(_run_handoff, *common, "--model", name, stdin_text=name)
                        for name in ("claude", "gemini")}
                with self.assertRaises(TimeoutError):
                    jobs["claude"].result(timeout=0.5)
                self.assertFalse(jobs["gemini"].done())
                (folder / "02-ideas-gpt.md").write_bytes(b"intervening")
            numbers = []
            for name, job in jobs.items():
                result = job.result(timeout=15)
                self.assertEqual(0, result.returncode, result.stderr)
                written = Path(result.stdout.partition("[NEXT-FILE] ")[2].splitlines()[0])
                self.assertEqual(name.encode(), written.read_bytes())
                numbers.append(written.name.split("-")[0])
            self.assertEqual(["03", "04"], sorted(numbers))
            self.assertEqual(b"original", (folder / "01-impl-gpt.md").read_bytes())
            self.assertEqual(b"intervening", (folder / "02-ideas-gpt.md").read_bytes())

    def test_write_stdin_size_warn_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            repo_a = base / "repo-a"
            repo_a.mkdir()
            handoff_dir = base / "ai-handoff"

            # Exactly 8192 bytes: no warning
            exact_payload = "x" * ho.SIZE_WARN_BYTES
            p_exact = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_a),
                "--task", "size-check",
                "--stage", "impl",
                "--model", "gemini",
                "--date", "2026-12-17",
                "--write-stdin",
                stdin_text=exact_payload,
            )
            self.assertEqual(0, p_exact.returncode, p_exact.stderr)
            self.assertNotIn("[SIZE-WARN]", p_exact.stderr)
            self.assertNotIn("[SIZE-WARN]", p_exact.stdout)
            preview = "x" * 120 + "…"
            self.assertIn(f"[FIRST-LINE] {preview}\n[LAST-LINE] {preview}\n[RELAY-CMD]", p_exact.stdout)
            written_exact = handoff_dir / "2026-12-17-size-check" / "01-impl-gemini.md"
            self.assertEqual(ho.SIZE_WARN_BYTES, len(written_exact.read_bytes()))

            # 8193 bytes (multi-byte UTF-8 > 8192 B): non-blocking stderr warning, file still written intact
            over_payload = "中" * (ho.SIZE_WARN_BYTES // 3 + 1)
            self.assertGreater(len(over_payload.encode("utf-8")), ho.SIZE_WARN_BYTES)
            p_over = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_a),
                "--stage", "fix",
                "--model", "gemini",
                "--date", "2026-12-17",
                "--write-stdin",
                stdin_text=over_payload,
            )
            self.assertEqual(0, p_over.returncode)
            self.assertIn("[SIZE-WARN]", p_over.stderr)
            self.assertIn(f">{ho.SIZE_WARN_BYTES} B", p_over.stderr)
            self.assertNotIn("[SIZE-WARN]", p_over.stdout)
            written_over = handoff_dir / "2026-12-17-size-check" / "02-fix-gemini.md"
            self.assertEqual(over_payload, written_over.read_text(encoding="utf-8"))

            # --dry-run --write-stdin > 8192 B also warns on stderr without creating files
            dry_root = base / "dry-handoff"
            p_dry = _run_handoff(
                "next",
                "--dir", str(dry_root),
                "--home", str(fake_home),
                "--repo", str(repo_a),
                "--task", "dry-big",
                "--stage", "impl",
                "--model", "gemini",
                "--dry-run",
                "--write-stdin",
                stdin_text="y" * (ho.SIZE_WARN_BYTES + 1),
            )
            self.assertEqual(0, p_dry.returncode)
            self.assertIn("[SIZE-WARN]", p_dry.stderr)
            self.assertNotRegex(p_dry.stdout, r"(?m)^\[(?:FIRST|LAST)-LINE\]")
            self.assertNotIn("y" * 120, p_dry.stdout)
            self.assertFalse(dry_root.exists())

    def _relay_next_args(self, card: str, script: Path, root: Path, repo: Path, task: str, stage: str) -> list[str]:
        # Parse only the proposed CLI, never the surrounding prose. Check all arguments before using them.
        commands = re.findall(r'^(?:python3?|py -3) -X utf8 .+ next .+ --write-stdin$', card, re.MULTILINE)
        self.assertEqual(1, len(commands), card)
        args = shlex.split(commands[0])
        prefix = [*ho.python_command().split(), "-X", "utf8", script.as_posix()]
        self.assertEqual(prefix, args[:len(prefix)])
        self.assertEqual(
            ["next", "--dir", root.as_posix(), "--repo", repo.as_posix(), "--task", task,
             "--stage", stage, "--model", "<你的模型名>", "--write-stdin"],
            args[len(prefix):],
        )
        self.assertNotRegex(card, r"\d+-(?:codereview|review|discuss)-<你的模型名>\.md")
        self.assertIn("编号以输出为准", card)
        return args[len(prefix):]

    def test_relay_cmd_prompts_are_scoped_by_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, repo, root = base / "home", base / "my repo", base / "my handoff"
            home.mkdir()
            repo.mkdir()
            task = "2026-12-17-relay-prompts"
            common = ("--dir", str(root), "--home", str(home), "--repo", str(repo))
            for stage, target_stage in (
                ("impl", "codereview"), ("fix", "codereview"), ("gate", "review"),
                ("plan", "review"), ("s3", "review"), ("discuss", "discuss"), ("review", None), ("codereview", None),
            ):
                with self.subTest(stage=stage):
                    # Resolve a slug on first write, then reuse this task by repo for the previews.
                    is_main = stage == "impl"
                    flags = (
                        ("--task", "relay-prompts", "--date", "2026-12-17", "--write-stdin")
                        if is_main else ("--dry-run",)
                    )
                    result = _run_handoff(
                        "next", *common, "--stage", stage, "--model", "gemini", *flags,
                        stdin_text="# Impl\n" if is_main else None,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    target = result.stdout.partition("[NEXT-FILE] ")[2].splitlines()[0]
                    card = result.stdout.partition("[RELAY-CMD]\n")[2]
                    self.assertTrue(card.startswith(f"请完整读取 {target}，历史稿按缺口补读。"))
                    if not is_main:
                        self.assertNotIn("01-impl-gemini.md", card)
                    self.assertIn((REPO_ROOT / "multi-agent.md").as_posix(), card)
                    self.assertIn("第一至三章", card)
                    self.assertIn("不改前序交接文件", card)
                    self.assertIn(f"严禁读取/列举 {root.as_posix()} 上层目录及无关目录", card)
                    self.assertIn("无新增不凑稿", card)
                    if stage in ("discuss", "review", "codereview"):
                        self.assertIn("3～5 条", result.stdout.partition("[RELAY-CMD]")[0])
                    if not target_stage:
                        header = result.stdout.split("[RELAY-CMD]")[0]
                        self.assertIn("[给出稿方]", header)
                        self.assertIn("不代拟相关续修，可交接取证", header)
                        self.assertIn("不代拟 Git 授权", header)
                        self.assertNotIn("[给出稿方]", card)
                        self.assertNotIn("无则删", card)
                        self.assertIn("负责人本轮交办：无", card.splitlines())
                        self.assertIn("转发即同意代拟的交办内容", card)
                        self.assertIn("门禁事项不代拟，转发不算批准", card)
                        self.assertIn("未解除的 🔴", card)
                        self.assertIn("Git 授权不得代拟，换人或转发不转移专属授权", card)
                        self.assertIn("做法存疑先验证关键假设，暂停依赖它的修改", card)
                        self.assertIn("其他能做的先做完", card)
                        self.assertIn("下一棒短卡", card)
                        self.assertNotIn(" next ", card)
                        continue

                    self._relay_next_args(card, SCRIPTS_DIR / "handoff.py", root, repo, task, target_stage)
                    self.assertIn("PowerShell 5.1", card)
                    self.assertIn("不用 Get-Content", card)
                    self.assertIn("预计 02" if is_main else "预计 03", card)
                    self.assertIn("严格只读目标仓库", card)
                    self.assertIn("负责人已拍板豁免项", card)
                    self.assertIn("--input-file", card)
                    if stage == "discuss":
                        self.assertIn("仅新建本轮研讨稿", card)
                        self.assertNotIn("首行三选一", card)
                        continue
                    self.assertIn("仅新建本轮复审稿", card)
                    self.assertIn("对照原需求", card)
                    if target_stage == "review":
                        self.assertIn("验收项", card)
                        self.assertNotIn("safe_diff.py", card)
                    else:
                        self.assertIn(f'--repo "{repo.as_posix()}"', card)
                        self.assertIn("safe_diff.py", card)
                        self.assertIn("任务起点提交号", result.stdout.partition("[RELAY-CMD]")[0])
                        self.assertIn("起点不明先补证", card)
                        self.assertIn("反例", card)
                        self.assertIn("新发现", card)

    def test_third_card_survives_intervening_review_fix_and_long_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo, root, task = base / "my repo", base / "my handoff", "2026-12-28-third"
            repo.mkdir()
            common = ("--dir", str(root), "--home", str(base / "home"), "--repo", str(repo), "--task", task)

            def run(*args: str, body: str = "") -> str:
                result = _run_handoff(*args, *common, stdin_text=body)
                self.assertEqual(0, result.returncode, result.stderr)
                return result.stdout

            def write(stage: str, model: str, body: str, *args: str) -> str:
                return run("next", "--stage", stage, "--model", model, *args, "--write-stdin", body=body)

            write("impl", "writer-a", "原方案")
            main = "01-impl-writer-a.md"
            write("codereview", "reviewer", "🔴 导出有遗漏")
            write("ideas", "writer-a", "以后再看")
            write("third", "early", "旧分稿", "--target", main)
            write("fix", "writer-a", "修复待核")
            feedback = "独立意见" * 1500 + "末尾证据"
            out = write("third", "peer", feedback, "--target", main)
            header, _, card = out.partition("[RELAY-CMD]\n")
            self.assertIn(f"[REVIEW-TARGET] {main}", header)
            self.assertEqual((f"受审主稿：{main}\n\n" + feedback).encode("utf-8"),
                             (root / task / "06-third-peer.md").read_bytes())
            self.assertIn("3～5 条", header)
            self.assertIn("复审汇总方", card)
            self.assertIn("只回主写方 writer-a", card)
            self.assertIn("没有独立汇总", card)
            self.assertIn("未覆盖范围", card)
            self.assertIn("safe_diff.py", card)
            self.assertNotIn("负责人本轮交办", card)
            self.assertNotIn("独立意见", card)
            self.assertNotIn("03-ideas", card)
            self.assertNotIn("04-third", card)
            self.assertIn("02-codereview-reviewer.md、05-fix-writer-a.md", card)
            self.assertLess(card.index(main), card.index("02-codereview"))
            self.assertLess(card.index("先独立判断"), card.index("06-third-peer.md"))
            self.assertIn("未解除的 🔴", card)

            # Check the two exact reads before replaying them in an otherwise blank session.
            commands = re.findall(r"^(?:python3?|py -3) -X utf8 .+ read .+$", card, re.MULTILINE)
            self.assertEqual(2, len(commands))
            for command, name, tail in zip(commands, (main, "06-third-peer.md"), ("原方案", "末尾证据")):
                args = shlex.split(command)
                prefix = [*ho.python_command().split(), "-X", "utf8", (SCRIPTS_DIR / "handoff.py").as_posix()]
                self.assertEqual([*prefix, "read",
                                  "--dir", root.as_posix(), "--repo", repo.as_posix(), "--task", task,
                                  "--max-bytes", "60000", "--file", name], args)
                read = _run_handoff(*args[len(prefix):], "--home", str(base / "home"))
                self.assertEqual(0, read.returncode, read.stderr)
                self.assertTrue(read.stdout.strip().endswith(tail))
            self.assertIn("=== CONTENT: 05-fix-writer-a.md ===", run("latest", "--read-main"))
            self.assertIn("=== CONTENT: 06-third-peer.md ===", run("latest", "--read"))
            args = self._relay_next_args(card, SCRIPTS_DIR / "handoff.py", root, repo, task, "codereview")
            reply = _run_handoff(*(a if a != "<你的模型名>" else "reviewer" for a in args),
                                 "--home", str(base / "home"), stdin_text="🔴 02 的阻断仍待核实")
            self.assertEqual(0, reply.returncode, reply.stderr)
            self.assertIn("07-codereview-reviewer.md", reply.stdout)
            self.assertIn("交给原主写方", reply.stdout)

    def test_third_stage_routing_and_unknown_read_only(self) -> None:
        root = Path("handoff")
        for stage, reply in (("discuss", "discuss"), ("plan", "review"), ("s3", "review"),
                             ("gate", "review"), ("impl", "codereview"), ("fix", "codereview")):
            with self.subTest(stage=stage):
                path = root / "task" / f"01-{stage}-author.md"
                reviewed = ho.NumberedFile(1, path.name, path, 0, 10)
                card = ho._build_relay_cmd(REPO_ROOT, root, path.with_name("02-third-peer.md"),
                                           "third", 3, reviewed=reviewed)
                self.assertIn(f"--stage {reply} --model", card)
                self.assertNotIn("先按编号补读", card)
                self.assertIn("先用 latest（不加 --read）看一遍文件名，下面没列出的主线稿按缺口补读，未解除的 🔴 带进汇总。", card)
                self.assertEqual("首行三选一" in card, reply != "discuss")
        for stage in ("walkthrough", "summary", "relay"):
            card = ho._build_relay_cmd(REPO_ROOT, root, root / "task" / f"01-{stage}-a.md", stage, 2)
            self.assertIn("只读", card)
            self.assertNotIn("只处理未解除", card)
            self.assertNotIn("负责人本轮交办", card)
            self.assertNotIn(" next ", card)

    def test_third_invalid_target_never_creates_task_lock_or_draft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, task = base / "handoff", "2026-12-28-rejected"
            folder = root / task
            folder.mkdir(parents=True)
            for name in ("01-ideas-a.md", "02-third-b.md", "03-codereview-c.md", "04-discuss-a.md"):
                (folder / name).write_text("私人正文", encoding="utf-8")
            (folder / "05-impl-a.md").mkdir()
            (root / "06-plan-a.md").write_text("outside", encoding="utf-8")
            other_repo = base / "other-repo"
            other_repo.mkdir()
            (folder / ho.TASK_META_FILENAME).write_text('{"repo":"different"}', encoding="utf-8")
            try:
                (folder / "07-plan-a.md").symlink_to(root / "06-plan-a.md")
            except OSError:
                pass
            before = set(root.rglob("*"))
            for flags in (
                ("--task", task, "--stage", "third"),
                ("--task", task, "--stage", "impl", "--target", "04-discuss-a.md"),
                ("--task", "rejected", "--stage", "third", "--target", "04-discuss-a.md"),
                ("--task", "2026-12-28-absent", "--stage", "third", "--target", "04-discuss-a.md"),
                ("--task", task, "--stage", "third", "--target", "04-discuss-a.md", "--repo", str(other_repo)),
                *(("--task", task, "--stage", "third", "--target", name) for name in (
                    "../06-plan-a.md", "06-plan-a.md", "01-ideas-a.md", "02-third-b.md",
                    "03-codereview-c.md", "05-impl-a.md", "07-plan-a.md")),
            ):
                with self.subTest(flags=flags), contextlib.redirect_stderr(io.StringIO()) as err:
                    with mock.patch.object(sys, "stdin", io.StringIO("不应写入")):
                        rc = ho.main(["next", "--dir", str(root), "--home", str(base / "home"),
                                      "--model", "reviewer", "--write-stdin", *flags])
                    self.assertEqual(2, rc)
                    self.assertNotIn("私人正文", err.getvalue())
                    self.assertEqual(before, set(root.rglob("*")))
            # A file disappearing after preflight must still be rejected before publication.
            name = "04-discuss-a.md"
            original_list = ho._list_numbered_files

            def lose_target(path: Path, *, strict: bool = False):
                files = original_list(path, strict=strict)
                return [f for f in files if not strict or f.name != name]

            with mock.patch.object(ho, "_list_numbered_files", side_effect=lose_target), \
                    mock.patch.object(sys, "stdin", io.StringIO("不应写入")), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(2, ho.main(["next", "--dir", str(root), "--home", str(base / "home"),
                                             "--task", task, "--model", "peer", "--stage", "third",
                                             "--target", name, "--write-stdin"]))
            self.assertEqual(before | {folder / ho.TASK_LOCK_FILENAME}, set(root.rglob("*")))

    def test_review_cards_keep_both_blockers_and_link_to_detailed_checks(self) -> None:
        root = Path("handoff")
        for stage in ("impl", "fix", "plan", "gate", "s3"):
            with self.subTest(stage=stage):
                card = ho._build_relay_cmd(REPO_ROOT, root, root / "task" / f"01-{stage}-gpt.md", stage, 2)
                for light in ("✅ 同意放行", "🟡 带已知边界放行", "🔴 暂不放行"):
                    self.assertIn(light, card)
                self.assertRegex(card, r"主流程真漏洞或本轮放行关键条件在授权内仍无法核实，标 🔴")
                self.assertIn("缺证不断言已有漏洞", card)
                self.assertIn("待负责人拍板", card)
                self.assertIn("本轮未验项", card)
                self.assertIn("分开判断能否放行和是否沿用当前做法", card)
                self.assertIn("不代拟相关续修", card)
                if stage in ("impl", "fix"):
                    self.assertIn("核实验收和实际进展", card)

        # These details belong to the required reading, not to every forwarded card.
        rules = (REPO_ROOT / "multi-agent.md").read_text(encoding="utf-8").split("## 四、")[0]
        for token in ("[COVERAGE]", "OUTPUT CAPPED", "--max-bytes", "--max-file-lines", "Mode=GIT", "Scan=COMPLETE",
                      "缺什么证据", "为何拿不到", "补到什么结果", "其他模型点头无效", "不得降为备注",
                      "不在中途弹窗提问", "新发现或建议同时写进下一棒短卡"):
            self.assertIn(token, rules)

    def test_review_card_command_covers_committed_and_pending_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "review repo"
            repo.mkdir()
            env = dict(os.environ, GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_GLOBAL=os.devnull)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                    cwd=repo, env=env, encoding="utf-8",
                ).strip()

            git("init", "-q")
            people = repo / "people.py"
            people.write_text("result = people\n", encoding="utf-8")
            git("add", people.name)
            git("commit", "-qm", "start")
            base = git("rev-parse", "HEAD")
            people.write_text("result = people[:1]\n", encoding="utf-8")
            git("commit", "-qam", "regression")
            for stage in ("impl", "fix"):
                with self.subTest(stage=stage):
                    if stage == "fix":
                        (repo / "note.txt").write_text("pending change\n", encoding="utf-8")
                    card = ho._build_relay_cmd(REPO_ROOT, root, root / f"01-{stage}-a.md", stage, 2, repo_root=repo)
                    line, = (line for line in card.splitlines() if "safe_diff.py" in line)
                    argv = shlex.split(line)
                    launcher = ho.python_command().split()
                    self.assertEqual(launcher, argv[:len(launcher)])
                    args = argv[len(launcher):]
                    self.assertEqual(
                        ["-X", "utf8", (SCRIPTS_DIR / "safe_diff.py").as_posix(),
                         "--repo", repo.as_posix(), "--base", "TASK_START_SHA"], args,
                    )
                    args[-1] = base
                    output = subprocess.check_output(
                        [sys.executable, "-B", *args],
                        cwd=repo, env=env, encoding="utf-8",
                    )
                    self.assertIn("+result = people[:1]", output)
                    self.assertIn(f"full={2 if stage == 'fix' else 1} partial=0 not-shown=0", output)
                    if stage == "fix":
                        self.assertIn("pending change", output)

    def test_direction_and_permission_wording_in_required_chapters(self) -> None:
        rules = (REPO_ROOT / "multi-agent.md").read_text(encoding="utf-8")
        common, relay = rules.split("## 二、", 1)
        for token in ("联调总轮数不限", "双方一致也要复核方向", "下一步什么结果会改变判断",
                      "授权内取证和独立工作继续", "未解除的真阻断不自动放行"):
            self.assertIn(token, common)
        for token in ("有同类失败就附前稿名或出处", "暂停还须写恢复条件", "继续或暂停的理由"):
            self.assertIn(token, common)
        for token in ("仅负责人明确授权的执行方", "提交不含推送", "换人或转发不转移专属授权", "Mode=NON-GIT", "缺基线可验当前行为",
                      "不代拟相关续修"):
            self.assertIn(token, relay)

    def test_same_card_allocates_at_write_time_even_with_intervening_ideas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, repo, root = base / "home", base / "test repo", base / "test handoff"
            tools = base / "test tools" / "scripts"
            home.mkdir()
            repo.mkdir()
            tools.mkdir(parents=True)
            for name in ("handoff.py", "safe_diff.py"):
                shutil.copyfile(SCRIPTS_DIR / name, tools / name)
            task = "2026-12-17-ideas"
            common = ("--dir", str(root), "--repo", str(repo), "--task", task)

            def run(*args: str, body: str = "") -> str:
                result = _run_handoff(*args, "--home", str(home), script_dir=tools, stdin_text=body)
                self.assertEqual(0, result.returncode, result.stderr)
                return result.stdout

            def write(stage: str, body: str) -> str:
                output = run("next", *common, "--stage", stage, "--model", "gpt", "--write-stdin", body=body)
                return output.partition("[RELAY-CMD]\n")[2]

            card = write("ideas", "before")
            self.assertIn("01-ideas-gpt.md", card)
            self.assertIn("按需选读", card)
            self.assertIn("不构成阻断、放行或新任务", card)
            self.assertIn("沿用指定主稿", card)
            self.assertNotIn("请完整读取", card)
            self.assertNotIn("未解除的 🔴", card)
            self.assertNotIn("--write-stdin", card)
            only_ideas = run("latest", *common, "--read-main")
            self.assertIn("[LATEST-MAIN] (none)", only_ideas)
            self.assertNotIn("=== CONTENT:", only_ideas)
            main = write("impl", "main")
            self.assertIn("02-impl-gpt.md", main)
            self.assertIn(f'"{(tools / "safe_diff.py").as_posix()}" --repo "{repo.as_posix()}"', main)
            self.assertIn("预计 03", main)
            self.assertNotIn("01-ideas-gpt.md", main)
            self.assertIn("=== CONTENT: 02-impl-gpt.md ===\nmain", run("latest", *common, "--read"))
            args = self._relay_next_args(main, tools / "handoff.py", root, repo, task, "codereview")

            # Both reviewers receive exactly the same card. An extra note already took its estimated number.
            write("ideas", "after")
            latest = run("latest", *common, "--read")
            self.assertIn("=== CONTENT: 03-ideas-gpt.md ===\nafter", latest)
            self.assertIn("[LATEST-MAIN] 02-impl-gpt.md", latest)
            main_only = run("latest", *common, "--read-main")
            self.assertIn("[NEXT-SEQ] 04", main_only)
            self.assertIn("=== CONTENT: 02-impl-gpt.md ===\nmain", main_only)
            self.assertNotIn("\nafter", main_only)
            for seq, model in ((4, "claude"), (5, "gemini")):
                output = run(*(model if arg == "<你的模型名>" else arg for arg in args), body=model)
                self.assertIn(f"{seq:02d}-codereview-{model}.md", output)
            expected = {
                "01-ideas-gpt.md": "before", "02-impl-gpt.md": "main", "03-ideas-gpt.md": "after",
                "04-codereview-claude.md": "claude", "05-codereview-gemini.md": "gemini",
            }
            self.assertEqual(expected, {p.name: p.read_text(encoding="utf-8") for p in (root / task).glob("*.md")})
            self.assertIn("=== CONTENT: 05-codereview-gemini.md ===\ngemini", run("latest", *common, "--read"))


if __name__ == "__main__":
    unittest.main()
