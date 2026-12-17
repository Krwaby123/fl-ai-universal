#!/usr/bin/env python3
"""Unit tests for scripts/scratch_clean.py (isolated TemporaryDirectory fixtures only)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import scratch_clean as sc  # noqa: E402

DAY = 86400.0
OLD_TS = 1577836800.0  # 2020-01-01T00:00:00Z
GENERIC_PATH_PARTS = {
    "users", "appdata", "local", "temp", "tmp", "home", "var", "folders", "private",
    "claude", "codex", "gemini", "trae", "cursor", "deepseek", "scratchpad",
}
# Fixed product words that legitimately appear in output text (e.g. "<TEMP>/ai-scratch", config path,
# repo-overlap refusal); a fixture parent that happens to contain them must not be flagged as a leak.
# Full-path checks in assert_no_leak still catch any real path disclosure.
FIXED_OUTPUT_TOKENS = {sc.SCRATCH_DIR_NAME, sc.REPO_NAME}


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
            return proc.returncode == 0 and os.path.lexists(link_path)
        return False


def _backdate(path: Path, ts: float = OLD_TS) -> None:
    os.utime(path, (ts, ts))


class ScratchFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.raw_base = Path(self._tmp.name)
        self.base = self.raw_base.resolve()
        self.temp = self.base / "temp"
        self.home = self.base / "home"
        self.temp.mkdir()
        self.home.mkdir()
        self.scratch = self.temp / "ai-scratch"

    def tearDown(self) -> None:
        for root, dirs, files in os.walk(self.base):
            for name in dirs + files:
                try:
                    os.chmod(os.path.join(root, name), stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
                except OSError:
                    pass
        self._tmp.cleanup()

    # -- helpers --------------------------------------------------------
    def run_clean(self, **kwargs: object) -> tuple[int, str]:
        kwargs.setdefault("temp_root", self.temp)
        kwargs.setdefault("home_dir", self.home)
        kwargs.setdefault("tool_repo_root", REPO_ROOT)
        return sc.run_clean(**kwargs)  # type: ignore[arg-type]

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [
                sys.executable, "-B", "-X", "utf8", str(SCRIPTS_DIR / "scratch_clean.py"),
                "--temp-root", str(self.temp), "--home", str(self.home), *args,
            ],
            capture_output=True,
            check=False,
        )

    def write_config(self, payload: object | str) -> None:
        cfg = self.home / ".config" / "fl-ai-universal" / "scratch_clean.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")

    def make_owned_dir(self, name: str = "proj-a", files: int = 2) -> Path:
        d = self.scratch / name
        d.mkdir(parents=True, exist_ok=True)
        for i in range(files):
            (d / f"f{i}.txt").write_text("x" * 10, encoding="utf-8")
        return d

    def assert_no_leak(self, out: str) -> None:
        for raw in {str(self.raw_base), str(self.base), self.base.as_posix(), str(self.home), str(self.temp)}:
            self.assertNotIn(raw, out)
        for part in self.base.parts[1:]:
            if len(part) < 3 or part.lower() in GENERIC_PATH_PARTS or part.lower() in FIXED_OUTPUT_TOKENS:
                continue
            self.assertNotIn(part, out)


class ReadOnlyAndBudgetTest(ScratchFixture):
    def test_missing_scratch_stays_absent_in_dry_run_and_apply(self) -> None:
        for extra in ([], ["--apply"]):
            proc = self.run_cli(*extra)
            out = proc.stdout.decode("utf-8")
            self.assertEqual(0, proc.returncode, out + proc.stderr.decode("utf-8", "replace"))
            self.assertIn("Scratch=ABSENT", out.splitlines()[0])
            self.assertIn("[AI-SCRATCH=ABSENT] <TEMP>/ai-scratch does not exist (0 B reclaimable).", out)
            self.assertFalse(self.scratch.exists())
            self.assertFalse((self.home / ".config").exists())
            self.assert_no_leak(out)

    def test_scratch_not_a_dir_is_reported_distinctly(self) -> None:
        # B2: a regular file named ai-scratch is NOT-A-DIR, never ABSENT/empty, and never touched.
        self.scratch.write_text("not a dir", encoding="utf-8")
        for apply in (False, True):
            with self.subTest(apply=apply):
                code, out = self.run_clean(apply=apply, now=time.time() + 30 * DAY)
                self.assertEqual(0, code, out)
                self.assertIn("Scratch=ABSENT", out.splitlines()[0])
                self.assertIn("[AI-SCRATCH=NOT-A-DIR]", out)
                self.assertNotIn("[AI-SCRATCH=ABSENT]", out)
                self.assertNotIn("is empty", out)
                self.assertNotIn("[APPLY-SUMMARY]", out)
                self.assertTrue(self.scratch.is_file())
        self.assertFalse((self.temp / sc.LOCK_FILENAME).exists())

    def test_scratch_stat_error_is_unreadable_only(self) -> None:
        # B2: stat OSError on ai-scratch reports UNREADABLE without a contradictory ABSENT line.
        owned = self.make_owned_dir()
        real_stat = os.stat
        target = os.path.normcase(str(self.scratch))

        def flaky_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
            if os.path.normcase(str(path)) == target and kwargs.get("follow_symlinks") is False:
                raise PermissionError("denied")
            return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

        # Validate first with the real stat, then fail only the run_clean presence probe.
        root = sc.validate_scratch_root(self.temp, self.home, REPO_ROOT)
        with mock.patch.object(sc, "validate_scratch_root", return_value=root), \
                mock.patch.object(sc.os, "stat", side_effect=flaky_stat):
            code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
        self.assertEqual(0, code, out)
        self.assertIn("[AI-SCRATCH=UNREADABLE]", out)
        self.assertNotIn("[AI-SCRATCH=ABSENT]", out)
        self.assertNotIn("is empty", out)
        self.assertTrue(owned.is_dir())

    def test_scratch_listing_error_skips_section1_body(self) -> None:
        # B2: scan_scratch OSError must not be followed by "is empty (0 B reclaimable)".
        owned = self.make_owned_dir()
        for apply in (False, True):
            with self.subTest(apply=apply):
                with mock.patch.object(sc, "scan_scratch", side_effect=PermissionError("denied")):
                    code, out = self.run_clean(apply=apply, now=time.time() + 30 * DAY)
                self.assertEqual(0, code, out)
                self.assertIn("[AI-SCRATCH=UNREADABLE] <TEMP>/ai-scratch could not be listed", out)
                self.assertNotIn("is empty", out)
                self.assertNotIn("== Section 1", out)
                if apply:
                    self.assertIn("[APPLY-SUMMARY] deleted_items=0", out)
                self.assertTrue(owned.is_dir())
                self.assertFalse((self.scratch / sc.LOCK_FILENAME).exists())

    def test_dry_run_never_deletes_expired_items(self) -> None:
        owned = self.make_owned_dir()
        code, out = self.run_clean(now=time.time() + 5 * DAY)
        self.assertEqual(0, code, out)
        self.assertTrue(out.startswith("[scratch_clean] Mode=DRY-RUN Scratch=PRESENT Scan=COMPLETE TTL=3d Budget=12288"))
        self.assertIn("EXPIRED", out)
        self.assertIn("Dry-run only: nothing deleted.", out)
        self.assertTrue(owned.is_dir())
        self.assertFalse((self.scratch / sc.LOCK_FILENAME).exists())

    def test_output_budget_is_hard_capped(self) -> None:
        self.scratch.mkdir()
        for i in range(300):
            (self.scratch / f"entry-with-a-fairly-long-descriptive-name-{i:04d}.log").write_text("y", encoding="utf-8")
        proc = self.run_cli("--max-bytes", "1024")
        self.assertEqual(0, proc.returncode)
        self.assertLessEqual(len(proc.stdout), 1024)
        self.assertIn(b"OUTPUT CAPPED AT 1024 BYTES", proc.stdout)
        proc_default = self.run_cli()
        self.assertLessEqual(len(proc_default.stdout), 12288)
        self.assertNotIn(b"\r\n", proc_default.stdout)

    def test_cli_rejects_invalid_ttl_and_budget(self) -> None:
        self.assertEqual(2, self.run_cli("--older-than-days", "0").returncode)
        self.assertEqual(2, self.run_cli("--max-bytes", "100").returncode)
        code, out = self.run_clean(older_than_days=0)
        self.assertEqual(2, code)
        self.assertIn("TTL days must be >= 1", out)


class AgeAndCapTest(ScratchFixture):
    def test_deep_new_file_keeps_old_dir_active(self) -> None:
        vnow = time.time() + 5 * DAY
        owned = self.make_owned_dir("deep-proj")
        deep_dir = owned / "a" / "b" / "c"
        deep_dir.mkdir(parents=True)
        deep_file = deep_dir / "fresh.txt"
        deep_file.write_text("new", encoding="utf-8")
        for p in [owned, *owned.rglob("*")]:
            _backdate(p)
        _backdate(deep_file, vnow)
        code, out = self.run_clean(apply=True, now=vnow)
        self.assertEqual(0, code, out)
        self.assertIn("ACTIVE", out)
        self.assertIn("deleted_items=0", out)
        self.assertTrue(deep_file.exists())

    def test_backdated_mtime_stays_active_via_birthtime_or_ctime(self) -> None:
        owned = self.make_owned_dir("backdated")
        for p in [owned, *owned.rglob("*")]:
            _backdate(p)
        code, out = self.run_clean(apply=True)
        self.assertEqual(0, code, out)
        self.assertIn("deleted_items=0", out)
        self.assertTrue(owned.is_dir())

    def test_truly_expired_dir_is_deleted_and_lock_released(self) -> None:
        owned = self.make_owned_dir("expired")
        loose = self.scratch / "loose.txt"
        loose.write_text("abc", encoding="utf-8")
        code, out = self.run_clean(apply=True, now=time.time() + 5 * DAY)
        self.assertEqual(0, code, out)
        self.assertIn("[APPLY-SUMMARY] deleted_items=2 freed_bytes=23 recheck_skipped=0", out)
        self.assertFalse(owned.exists())
        self.assertFalse(loose.exists())
        self.assertTrue(self.scratch.is_dir())
        self.assertFalse((self.scratch / sc.LOCK_FILENAME).exists())

    def test_ttl_boundary_uses_older_than_days(self) -> None:
        owned = self.make_owned_dir("ttl")
        code, out = self.run_clean(apply=True, older_than_days=10, now=time.time() + 5 * DAY)
        self.assertEqual(0, code)
        self.assertIn("TTL=10d", out.splitlines()[0])
        self.assertTrue(owned.exists())

    def test_over_entry_cap_is_skip_scan_cap_and_preserved(self) -> None:
        owned = self.make_owned_dir("huge", files=10)
        code, out = self.run_clean(apply=True, now=time.time() + 5 * DAY, caps=sc.ScanCaps(max_entries=5))
        self.assertEqual(0, code, out)
        self.assertIn("SKIP-SCAN-CAP", out)
        self.assertIn("Note: 1 item(s) hit scan cap and were skipped for safety", out)
        self.assertIn("Scan=PARTIAL", out.splitlines()[0])
        self.assertTrue(owned.is_dir())

    def test_over_depth_cap_is_skip_scan_cap(self) -> None:
        owned = self.make_owned_dir("deep", files=0)
        (owned / "l1" / "l2" / "l3").mkdir(parents=True)
        code, out = self.run_clean(apply=True, now=time.time() + 5 * DAY, caps=sc.ScanCaps(max_depth=1))
        self.assertIn("SKIP-SCAN-CAP", out)
        self.assertTrue((owned / "l1" / "l2" / "l3").is_dir())


class RootValidationTest(ScratchFixture):
    def test_rejects_unsafe_roots_lexically(self) -> None:
        anchor = Path(os.path.abspath(os.sep))
        cases = [
            (anchor, anchor / "ai-scratch", "root"),
            (self.home, self.home / "ai-scratch", "home"),
            (self.temp, self.temp, "temp root itself"),
            (anchor / "q", anchor / "ai-scratch", "two levels"),
            (self.temp, self.temp / "other", "final segment"),
            (REPO_ROOT, REPO_ROOT / "ai-scratch", "tool repo"),
        ]
        for resolved_temp, resolved_scratch, expected in cases:
            with self.subTest(expected=expected):
                with self.assertRaises(ValueError) as ctx:
                    sc.check_resolved_scratch(resolved_temp, resolved_scratch, self.home, REPO_ROOT)
                self.assertIn(expected, str(ctx.exception))
        # ai-scratch that is an ancestor of the tool repo
        fake_repo = self.base / "x" / "ai-scratch" / "repo"
        with self.assertRaises(ValueError):
            sc.check_resolved_scratch(self.base / "x", self.base / "x" / "ai-scratch", self.home, fake_repo)

    def test_validate_rejects_fs_root_home_and_repo(self) -> None:
        anchor = os.path.abspath(os.sep)
        for temp_root in (anchor, self.home, REPO_ROOT):
            with self.subTest(temp_root=str(temp_root)):
                with self.assertRaises(ValueError):
                    sc.validate_scratch_root(temp_root, self.home, REPO_ROOT)
        code, out = self.run_clean(temp_root=self.home, apply=True)
        self.assertEqual(2, code)
        self.assertIn("[ROOT-REJECTED]", out)
        self.assert_no_leak(out)
        self.assertFalse((REPO_ROOT / "ai-scratch").exists())

    def test_rejects_symlinked_ai_scratch_root(self) -> None:
        elsewhere = self.base / "elsewhere"
        elsewhere.mkdir()
        victim = elsewhere / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        if not _create_dir_link(self.scratch, elsewhere):
            self.skipTest("OS denied both symlink and junction creation")
        with self.assertRaises(ValueError):
            sc.validate_scratch_root(self.temp, self.home, REPO_ROOT)
        code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
        self.assertEqual(2, code)
        self.assertIn("[ROOT-REJECTED]", out)
        self.assertTrue(victim.exists())

    def test_posix_os_symlink_ancestor_tolerance(self) -> None:
        real_temp = self.base / "real-temp"
        real_temp.mkdir()
        os_link = self.base / "os-tmp-link"
        home_link = self.home / "home-tmp-link"
        if not (_create_dir_link(os_link, real_temp) and _create_dir_link(home_link, real_temp)):
            self.skipTest("OS denied both symlink and junction creation")
        root = sc.validate_scratch_root(os_link, self.home, REPO_ROOT, platform="linux")
        self.assertEqual(real_temp.resolve() / "ai-scratch", root.scratch)
        with self.assertRaises(ValueError):
            sc.validate_scratch_root(home_link, self.home, REPO_ROOT, platform="linux")
        with self.assertRaises(ValueError):
            sc.validate_scratch_root(os_link, self.home, REPO_ROOT, platform="win32")


class ConfigTest(ScratchFixture):
    def test_config_ttl_and_legacy_extra_report_dirs(self) -> None:
        # Removed key extra_report_dirs: any value is warned + ignored (exit 0), never validated or enumerated.
        extra = self.base / "extra-dir"
        extra.mkdir()
        keep = extra / "keep.txt"
        keep.write_text("keep", encoding="utf-8")
        for idx, legacy_value in enumerate(("x", [str(extra)])):
            for apply in (False, True):
                with self.subTest(legacy_value=legacy_value, apply=apply):
                    self.write_config({"default_ttl_days": 4, "extra_report_dirs": legacy_value})
                    owned = self.make_owned_dir(f"proj-{idx}-{int(apply)}")
                    code, out = self.run_clean(apply=apply, now=time.time() + 30 * DAY)
                    self.assertEqual(0, code, out)
                    self.assertIn("TTL=4d", out.splitlines()[0])
                    self.assertIn("[CONFIG-WARN] Ignoring unsupported key(s): extra_report_dirs", out)
                    self.assertNotIn("extra-dir", out)
                    self.assertTrue(keep.exists())
                    self.assertEqual(not apply, owned.exists())
                    self.assert_no_leak(out)

    def test_malformed_or_invalid_config_fails_cleanly(self) -> None:
        owned = self.make_owned_dir()
        for payload in ("{not json", {"default_ttl_days": "3"}, {"default_ttl_days": 0}, [1]):
            with self.subTest(payload=payload):
                self.write_config(payload)
                code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
                self.assertEqual(2, code)
                self.assertIn("[CONFIG-ERROR]", out)
                self.assertTrue(owned.is_dir())
                self.assert_no_leak(out)

    def test_tilde_expands_against_home_override(self) -> None:
        # B1: "~" in --temp-root must resolve under --home, never the real OS home.
        home_resolved = self.home.resolve()
        self.assertEqual(home_resolved, sc._expand_tilde("~", home_resolved))
        self.assertEqual(home_resolved / "a" / "b", sc._expand_tilde("~/a/b", home_resolved))
        self.assertEqual(home_resolved / "a", sc._expand_tilde("~\\a", home_resolved))
        self.assertEqual(Path("~other/x"), sc._expand_tilde("~other/x", home_resolved))
        self.assertEqual(Path("rel/~"), sc._expand_tilde("rel/~", home_resolved))

        root = sc.validate_scratch_root("~/iso-temp", self.home, REPO_ROOT)
        self.assertEqual((self.home / "iso-temp").resolve(), root.resolved_temp)
        self.assertEqual((self.home / "iso-temp").resolve() / "ai-scratch", root.scratch)

    def test_unknown_keys_warn_and_never_grant_deletion(self) -> None:
        victim = self.base / "victim"
        victim.mkdir()
        (victim / "data.bin").write_text("v", encoding="utf-8")
        self.write_config({"delete_paths": [str(victim)], "default_ttl_days": 3})
        code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
        self.assertEqual(0, code, out)
        self.assertIn("[CONFIG-WARN] Ignoring unsupported key(s): delete_paths", out)
        self.assertTrue((victim / "data.bin").exists())


class PrivacyTest(ScratchFixture):
    def test_sensitive_names_redacted_and_contents_never_emitted(self) -> None:
        self.scratch.mkdir()
        (self.scratch / "my_secret_token.json").write_text("SUPERSECRETVALUE", encoding="utf-8")
        (self.scratch / ".env.local").write_text("API_KEY=LEAKME", encoding="utf-8")
        (self.scratch / "plain-notes").mkdir()
        (self.temp / "api_credentials.txt").write_text("ROOTSECRET", encoding="utf-8")
        code, out = self.run_clean(now=time.time() + 2 * DAY)
        self.assertEqual(0, code, out)
        self.assertIn("<sensitive-name #1>", out)
        self.assertIn("<sensitive-name #2>", out)
        self.assertIn("plain-notes", out)
        for leaked in ("my_secret_token", ".env.local", "SUPERSECRETVALUE", "LEAKME", "api_credentials", "ROOTSECRET"):
            self.assertNotIn(leaked, out)
        self.assert_no_leak(out)

    def test_leak_check_tolerates_fixed_tokens_but_not_unique_segments(self) -> None:
        # Fixture parents may contain the fixed words ai-scratch / fl-ai-universal (e.g. a session dir
        # under <TEMP>/ai-scratch/fl-ai-universal/); normal text must pass, real path parts must still fail.
        fake_base = Path(self.base.anchor) / "x" / sc.SCRATCH_DIR_NAME / sc.REPO_NAME / "uniqsessiondir"
        with mock.patch.object(self, "base", fake_base), mock.patch.object(self, "raw_base", fake_base), \
                mock.patch.object(self, "home", fake_base / "home"), mock.patch.object(self, "temp", fake_base / "temp"):
            self.assert_no_leak(
                "[AI-SCRATCH=ABSENT] <TEMP>/ai-scratch does not exist (0 B reclaimable).\n"
                f"[CONFIG-ERROR] Malformed {sc.CONFIG_DISPLAY} (JSONDecodeError).\n"
                f"[ROOT-REJECTED] Refusing ai-scratch overlapping the {sc.REPO_NAME} tool repo."
            )
            with self.assertRaises(AssertionError):
                self.assert_no_leak("leaked: uniqsessiondir")
            with self.assertRaises(AssertionError):
                self.assert_no_leak(f"leaked: {fake_base}")

    def test_sensitive_matcher(self) -> None:
        positives = [".env", ".ENV.prod", "server.pem", "a.PFX", "b.p12", "c.key", "id_rsa.pub", "id_ed25519",
                     "github_token", "MySecret", "credentials.json", "cookies.sqlite", "password.txt", "oauth.json"]
        negatives = ["notes.md", "env.txt", "keyboard.log", "build"]
        for name in positives:
            self.assertTrue(sc.is_sensitive_name(name), name)
        for name in negatives:
            self.assertFalse(sc.is_sensitive_name(name), name)

    def test_lock_conflict_message_is_placeholderized(self) -> None:
        owned = self.make_owned_dir()
        lock = self.scratch / sc.LOCK_FILENAME
        lock.write_text("pid=1\n", encoding="utf-8")
        code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
        self.assertEqual(1, code)
        self.assertIn("[LOCK-BUSY] <TEMP>/ai-scratch/.scratch_clean.lock exists (age=", out)
        self.assertTrue(owned.is_dir())
        self.assertTrue(lock.exists())
        self.assert_no_leak(out)
        lock.unlink()
        code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
        self.assertEqual(0, code, out)
        self.assertFalse(owned.exists())
        self.assertFalse(lock.exists())


class DeletionSafetyTest(ScratchFixture):
    def test_toctou_fresh_write_before_delete_is_rechecked(self) -> None:
        vnow = time.time() + 5 * DAY
        owned = self.make_owned_dir("racy")

        def hook(path: Path) -> None:
            fresh = path / "fresh.txt"
            fresh.write_text("new", encoding="utf-8")
            os.utime(fresh, (vnow, vnow))

        code, out = self.run_clean(apply=True, now=vnow, pre_delete_hook=hook)
        self.assertEqual(0, code, out)
        self.assertIn("deleted_items=0", out)
        self.assertIn("recheck_skipped=1", out)
        self.assertTrue((owned / "fresh.txt").exists())

    def test_top_level_link_is_skip_reparse_and_preserved(self) -> None:
        external = self.base / "external"
        external.mkdir()
        keep = external / "keep.txt"
        keep.write_text("keep", encoding="utf-8")
        self.scratch.mkdir()
        link = self.scratch / "toplink"
        if not _create_dir_link(link, external):
            self.skipTest("OS denied both symlink and junction creation")
        code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
        self.assertEqual(0, code, out)
        self.assertIn("SKIP-REPARSE", out)
        self.assertTrue(os.path.lexists(link))
        self.assertTrue(keep.exists())

    def test_nested_link_is_unlinked_without_touching_target(self) -> None:
        external = self.base / "external"
        external.mkdir()
        keep = external / "keep.txt"
        keep.write_text("keep", encoding="utf-8")
        owned = self.make_owned_dir("with-link")
        if not _create_dir_link(owned / "inner-link", external):
            self.skipTest("OS denied both symlink and junction creation")
        code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
        self.assertEqual(0, code, out)
        self.assertIn("deleted_items=1", out)
        self.assertFalse(os.path.lexists(owned))
        self.assertTrue(keep.exists())

    def test_remove_link_dispatch_and_classification_mock(self) -> None:
        stats = sc.ApplyStats()
        dir_link = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=sc.FILE_ATTRIBUTE_DIRECTORY | sc.FILE_ATTRIBUTE_REPARSE_POINT,
                                   st_reparse_tag=sc.IO_REPARSE_TAG_MOUNT_POINT)
        file_link = SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0, st_reparse_tag=0)
        with mock.patch.object(sc, "_rmdir") as m_rmdir, mock.patch.object(sc, "_unlink") as m_unlink:
            self.assertTrue(sc._remove_link(self.base / "j", dir_link, stats, platform="win32"))
            self.assertTrue(sc._remove_link(self.base / "s", file_link, stats, platform="linux"))
        self.assertEqual(1, m_rmdir.call_count)
        self.assertEqual(1, m_unlink.call_count)
        self.assertEqual(sc.KIND_LINK, sc._classify_unsafe_stat(dir_link))
        cloud = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=sc.FILE_ATTRIBUTE_REPARSE_POINT | sc.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
                                st_reparse_tag=0x9000001A)
        self.assertEqual(sc.KIND_OFFLINE, sc._classify_unsafe_stat(cloud))
        other = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=sc.FILE_ATTRIBUTE_REPARSE_POINT, st_reparse_tag=0x80000013)
        self.assertEqual(sc.KIND_OTHER_REPARSE, sc._classify_unsafe_stat(other))

    def test_read_only_file_is_cleared_and_deleted(self) -> None:
        owned = self.make_owned_dir("ro")
        ro = owned / "readonly.txt"
        ro.write_text("ro", encoding="utf-8")
        os.chmod(ro, stat.S_IREAD)
        code, out = self.run_clean(apply=True, now=time.time() + 30 * DAY)
        self.assertEqual(0, code, out)
        self.assertIn("deleted_items=1", out)
        self.assertIn("locked_skipped=0", out)
        self.assertFalse(owned.exists())

    def test_read_only_mode_restored_when_retry_fails(self) -> None:
        self.scratch.mkdir()
        ro = self.scratch / "stuck.txt"
        ro.write_text("ro", encoding="utf-8")
        os.chmod(ro, stat.S_IREAD)
        st = os.stat(ro, follow_symlinks=False)
        stats = sc.ApplyStats()
        with mock.patch.object(sc, "_unlink", side_effect=PermissionError("locked")):
            self.assertFalse(sc._remove_file(ro, st, stats))
        self.assertEqual(1, stats.locked_skipped)
        self.assertEqual(0, stats.freed_bytes)
        self.assertTrue(ro.exists())
        self.assertFalse(os.stat(ro).st_mode & stat.S_IWRITE)

    def test_win_long_path_helper(self) -> None:
        short = "C:\\x\\y"
        self.assertEqual(short, sc._win_long_path(short, platform="win32"))
        long_path = "C:\\" + "\\".join(["d" * 50] * 6)
        self.assertTrue(sc._win_long_path(long_path, platform="win32").startswith("\\\\?\\C:\\"))
        prefixed = "\\\\?\\" + long_path
        self.assertEqual(prefixed, sc._win_long_path(prefixed, platform="win32"))
        self.assertEqual("/a/b", sc._win_long_path("/a/b", platform="linux"))


def _norm_scandir_arg(path: object) -> str:
    raw = os.fspath(path)  # type: ignore[arg-type]
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return os.path.normcase(os.path.abspath(raw))


def _is_under(child: str, root: str) -> bool:
    try:
        return os.path.commonpath([child, root]) == root
    except ValueError:
        return False


class VendorIsolationTest(ScratchFixture):
    def test_vendor_temp_and_tool_dirs_are_never_enumerated(self) -> None:
        vendor_temp = self.temp / "codex-artifact-session-abc"
        vendor_temp.mkdir()
        (vendor_temp / "blob.bin").write_text("v", encoding="utf-8")
        (self.temp / "orphan.tmp").write_text("o", encoding="utf-8")
        sqlite = self.home / ".codex" / "sessions" / "foo.sqlite"
        sqlite.parent.mkdir(parents=True)
        sqlite.write_text("db", encoding="utf-8")
        external = self.base / "legacy-external-dir"
        external.mkdir()
        (external / "outside-file.txt").write_text("e", encoding="utf-8")
        self.write_config({"extra_report_dirs": [str(external)]})
        for p in (vendor_temp, vendor_temp / "blob.bin", sqlite):
            _backdate(p)

        scratch_root = _norm_scandir_arg(self.scratch)
        forbidden = [_norm_scandir_arg(p) for p in (self.temp, self.home / ".codex", external)]
        real_scandir = os.scandir
        for apply in (False, True):
            with self.subTest(apply=apply):
                owned = self.make_owned_dir(f"proj-{int(apply)}")
                recorded: list[str] = []

                def recording_scandir(path: object = ".") -> object:
                    recorded.append(_norm_scandir_arg(path))
                    return real_scandir(path)  # type: ignore[arg-type]

                with mock.patch.object(sc.os, "scandir", side_effect=recording_scandir):
                    code, out = self.run_clean(apply=apply, now=time.time() + 30 * DAY)
                self.assertEqual(0, code, out)
                # Must have enumerated the owned root (guards against an empty record passing vacuously).
                self.assertIn(scratch_root, recorded)
                for path in recorded:
                    self.assertTrue(_is_under(path, scratch_root), f"enumerated outside ai-scratch: {path}")
                for bad in forbidden:
                    self.assertNotIn(bad, recorded)
                self.assertIn("[CONFIG-WARN] Ignoring unsupported key(s): extra_report_dirs", out)
                for absent in ("Section 2", "Section 3", "~/.codex", "codex-artifact-session-abc",
                               "foo.sqlite", "orphan.tmp", "legacy-external-dir", "outside-file"):
                    self.assertNotIn(absent, out)
                self.assertTrue((vendor_temp / "blob.bin").exists())
                self.assertTrue(sqlite.exists())
                self.assertTrue((self.temp / "orphan.tmp").exists())
                self.assertTrue((external / "outside-file.txt").exists())
                self.assertEqual(not apply, owned.exists())
                self.assert_no_leak(out)


if __name__ == "__main__":
    unittest.main()
