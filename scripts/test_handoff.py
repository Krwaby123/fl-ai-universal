#!/usr/bin/env python3
"""Unit tests for scripts/handoff.py."""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import handoff as ho  # noqa: E402


def _run_handoff(*args: str, stdin_text: str | None = None, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop(ho.HANDOFF_ENV_VAR, None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "handoff.py"), *args],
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
            ):
                rc, out, scanned, metas = run_spied(*argv)
                self.assertEqual(0, rc, argv)
                self.assertNotIn(root_norm, scanned, argv)
                self.assertNotIn(sibling_norm, scanned + metas, argv)
                self.assertNotIn("SIBLING_SECRET", out)
                self.assertNotIn("2026-12-16-unrelated", out)
            self.assertIn("[NEXT-SEQ] 02", out)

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
            self.assertFalse(dry_root.exists())

    def test_relay_cmd_prompts_are_scoped_by_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "home"
            fake_home.mkdir()
            repo_spaced = base / "my repo"
            repo_spaced.mkdir()
            handoff_dir = base / "ai-handoff"

            # impl -> scoped review with safe_diff.py and quoted spaced repo path
            p_impl = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_spaced),
                "--task", "relay-prompts",
                "--stage", "impl",
                "--model", "gemini",
                "--date", "2026-12-17",
                "--write-stdin",
                stdin_text="# Impl\n",
            )
            self.assertEqual(0, p_impl.returncode, p_impl.stderr)
            self.assertIn("02-codereview-<你的模型名>.md", p_impl.stdout)
            self.assertIn("safe_diff.py", p_impl.stdout)
            self.assertIn(f'--repo "{repo_spaced.resolve().as_posix()}"', p_impl.stdout)
            self.assertIn("不扫全仓", p_impl.stdout)
            self.assertIn("主动追查 1 处", p_impl.stdout)
            self.assertIn("原话或出处", p_impl.stdout)
            self.assertIn("解除条件", p_impl.stdout)
            self.assertIn("补一引三", p_impl.stdout)
            self.assertIn("本轮未验项", p_impl.stdout)
            self.assertNotIn("可对照前序", p_impl.stdout)
            self.assertNotIn("结合", p_impl.stdout)

            # fix -> also carries original-requirement anchor prompt for cross-window delta relays
            p_fix = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_spaced),
                "--stage", "fix",
                "--model", "gemini",
                "--dry-run",
            )
            self.assertEqual(0, p_fix.returncode, p_fix.stderr)
            self.assertIn("03-codereview-<你的模型名>.md", p_fix.stdout)
            self.assertIn("原话或出处", p_fix.stdout)
            self.assertIn("补一引三", p_fix.stdout)

            # gate -> focused pre-implementation gate review
            p_gate = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_spaced),
                "--stage", "gate",
                "--model", "gemini",
                "--dry-run",
            )
            self.assertEqual(0, p_gate.returncode, p_gate.stderr)
            self.assertIn("03-review-<你的模型名>.md", p_gate.stdout)
            self.assertIn("前置门禁", p_gate.stdout)
            self.assertIn("不扫全仓", p_gate.stdout)
            self.assertIn("解除条件", p_gate.stdout)

            # discuss -> open discussion without full-repo reread
            p_disc = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_spaced),
                "--stage", "discuss",
                "--model", "gemini",
                "--dry-run",
            )
            self.assertEqual(0, p_disc.returncode, p_disc.stderr)
            self.assertIn("03-discuss-<你的模型名>.md", p_disc.stdout)
            self.assertIn("无需通读全仓", p_disc.stdout)
            self.assertIn("1 句当前有效结论 + 本次变化", p_disc.stdout)

            # codereview -> return to author focused on unresolved blockers + delta
            p_ret = _run_handoff(
                "next",
                "--dir", str(handoff_dir),
                "--home", str(fake_home),
                "--repo", str(repo_spaced),
                "--stage", "codereview",
                "--model", "gpt",
                "--dry-run",
            )
            self.assertEqual(0, p_ret.returncode, p_ret.stderr)
            self.assertIn("未解除的 🔴 阻断项", p_ret.stdout)
            self.assertIn("1 句当前有效结论 + 本次变化", p_ret.stdout)
            self.assertNotIn("结合", p_ret.stdout)

            # Only the new draft is required, even when an older handoff exists.
            for result in (p_impl, p_fix, p_gate, p_disc, p_ret):
                target = result.stdout.split("[NEXT-FILE] ", 1)[1].splitlines()[0]
                with self.subTest(target=target):
                    card = result.stdout.partition("[RELAY-CMD]\n")[2]
                    self.assertTrue(card.startswith(f"请完整读取 {target}，历史稿按缺口补读。"))
                    if result is not p_impl:
                        self.assertNotIn("01-impl-gemini.md", card)


if __name__ == "__main__":
    unittest.main()
