#!/usr/bin/env python3
"""Unit tests for scripts/safe_diff.py using isolated temporary Git repositories."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import safe_diff


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_repo(repo: Path) -> None:
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "core.autocrlf", "false")


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = safe_diff.main(argv)
    return code, out.getvalue(), err.getvalue()


@contextmanager
def _timeout_repo():
    tmp = tempfile.TemporaryDirectory()
    try:
        repo = Path(tmp.name)
        _init_repo(repo)
        yield repo
    finally:
        # A surviving Git child can hold its working directory open on Windows.
        # Wait only during teardown, outside the timeout assertions.
        deadline = time.monotonic() + 12
        while True:
            try:
                tmp.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 32 or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)


def _make_link(src_link: Path, dst_target: Path) -> bool:
    if sys.platform.startswith("win"):
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(src_link), str(dst_target)],
            capture_output=True,
            check=False,
        )
        if proc.returncode == 0:
            return True
    if hasattr(os, "symlink"):
        try:
            os.symlink(dst_target, src_link, target_is_directory=True)
            return True
        except (OSError, NotImplementedError):
            return False
    return False


class SafeDiffTests(unittest.TestCase):
    def test_root_dotfiles_and_dot_directories_keep_their_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            rules = repo / ".gitignore"
            rules.write_bytes(b"*.local\n")
            _git(repo, "add", ".gitignore")
            _git(repo, "commit", "-m", "init")
            rules.write_bytes(b"*.local\n*.private\n")
            (repo / "gitignore").write_bytes(b"distinct file\n")
            work = repo / ".github" / "workflows"
            work.mkdir(parents=True)
            (work / "build.yml").write_bytes(b"name: test\n")

            code, out, err = _run_cli(["--repo", tmp])
            self.assertEqual(0, code, err)
            self.assertIn("Scan=COMPLETE", out)
            self.assertIn(" M .gitignore (+1/-0)", out)
            self.assertIn("+*.private", out)
            self.assertIn("?? gitignore", out)
            self.assertIn("1: distinct file", out)
            self.assertIn("?? .github/workflows/build.yml", out)
            self.assertIn("1: name: test", out)
            code, out, err = _run_cli(["--repo", tmp, "--file", ".//.gitignore", "--lines", "1:2"])
            self.assertEqual(0, code, err)
            self.assertIn("2: *.private", out)
            self.assertNotIn("distinct file", out)
            for invalid in ("../outside", ".//../outside", "gitignore/../../outside"):
                code, out, err = _run_cli(["--repo", tmp, "--file", invalid, "--lines", "1:2"])
                self.assertEqual(2, code, out)
                self.assertIn("Expected a path relative", err)

    def test_git_ignored_siblings_are_excluded_before_collapse_or_any_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / ".gitignore").write_bytes(b"*.local\n!visible.local\nprivate/\n")
            (repo / ".git" / "info" / "exclude").write_bytes(b"*.machine\n")
            src = repo / "src"
            (src / "private").mkdir(parents=True)
            (src / "visible.local").write_bytes(b"kept by negation\n")
            hidden = ["dev.local", "config.machine", "private/test.py"]
            for rel in hidden:
                (src / rel).write_bytes(b"FAKE_IGNORED_VALUE\n")
            nested = src / "nested"
            nested.mkdir()
            (nested / ".gitignore").write_bytes(b"*.private\n")
            (nested / "dev.private").write_bytes(b"FAKE_IGNORED_VALUE\n")
            for flags in ([], ["--no-filter"], ["--stat"]):
                with self.subTest(flags=flags), mock.patch.object(
                    safe_diff, "inspect_disk_file", wraps=safe_diff.inspect_disk_file
                ) as inspect:
                    code, out, err = _run_cli(["--repo", tmp, "--max-untracked-per-dir", "1", *flags])
                    self.assertEqual(0, code, err)
                    self.assertIn("Scan=COMPLETE", out)
                    self.assertIn("?? src/visible.local", out)
                    self.assertIn("?? src/nested/.gitignore", out)
                    self.assertNotIn("COLLAPSED", out)
                    if "--stat" not in flags:
                        self.assertIn("1: kept by negation", out)
                    inspected = {call.args[0].resolve() for call in inspect.call_args_list}
                    for rel in [*hidden, "nested/dev.private"]:
                        self.assertNotIn("src/" + rel, out)
                        self.assertNotIn((src / rel).resolve(), inspected)
                    self.assertNotIn("FAKE_IGNORED_VALUE", out)

    def test_unverified_untracked_expansion_never_previews_or_reports_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "src").mkdir()
            (repo / "src" / "test.py").write_bytes(b"never preview\n")
            real_run_git = safe_diff.run_git
            for rc, stdout, stderr in (
                (128, b"", b"fatal: unavailable"),
                (1, b"", b"warning: unreadable ignore file"),
                (0, b"./src/unknown\0", b""),
                (0, b"./src/test.py", b""),
            ):
                def broken_check(repo_root, args, **kwargs):
                    if args[0] == "check-ignore":
                        return subprocess.CompletedProcess(args, rc, stdout, stderr)
                    return real_run_git(repo_root, args, **kwargs)

                with self.subTest(rc=rc, stdout=stdout), mock.patch.object(
                    safe_diff, "run_git", side_effect=broken_check
                ), mock.patch.object(safe_diff, "inspect_disk_file") as inspect:
                    code, out, err = _run_cli(["--repo", tmp, "--no-filter"])
                    self.assertEqual(2, code, err)
                    self.assertIn("check-ignore", err)
                    self.assertEqual("", out)
                    inspect.assert_not_called()

    def test_limited_reports_do_not_render_omitted_files(self) -> None:
        for prefix in ("src/", "src/main/java/com/example/business/reports/"):
            paths = [f"{prefix}M{i:03}.java" for i in range(300)]
            changes = [safe_diff.ChangeEntry(path=path, status="M", xy=" M") for path in paths]
            with self.subTest(prefix=prefix), mock.patch.object(
                safe_diff, "parse_git_status_porcelain_z", return_value=changes
            ), mock.patch.object(safe_diff, "collect_numstat", return_value={p: (1, 1, False) for p in paths}), \
                    mock.patch.object(safe_diff, "has_git_head", return_value=True), \
                    mock.patch.object(safe_diff, "get_tracked_diff", return_value="@@ -1 +1 @@\n-old\n+new\n") as diff, \
                    mock.patch.object(safe_diff, "inspect_disk_file") as disk:
                report = safe_diff.build_report(Path.cwd(), None, False, False, False,
                                                safe_diff.Config(), ".", safe_diff.ScanState())
                self.assertLessEqual(len(report.encode()), 12288)
                self.assertIn("[COVERAGE]", report)
                self.assertIn("300 item(s)", report)
                self.assertLess(diff.call_count, 100)
                disk.assert_not_called()
                if prefix == "src/":
                    self.assertIn("+new", report)
                    self.assertIn("[BUDGET REACHED", report)
                    self.assertIn(paths[-1], report)
                else:
                    diff.assert_not_called()
                    self.assertIn("[MANIFEST TRUNCATED]", report)
                    self.assertIn("--stat --max-bytes", report)

    def test_partial_report_retains_verified_files_and_marks_failed_bodies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            for name in ("a.py", "b.py"):
                (repo / name).write_bytes(b"before\n")
            _git(repo, "add", "a.py", "b.py")
            _git(repo, "commit", "-m", "base")
            for name in ("a.py", "b.py"):
                (repo / name).write_bytes(b"after\n")
            (repo / "local").mkdir()
            (repo / "local/settings.txt").write_bytes(b"UNVERIFIED_VALUE")
            real = safe_diff.get_tracked_diff

            def timeout(root, path, base, renamed_from=None):
                if path == "a.py":
                    raise safe_diff.GitCommandError("timeout")
                return real(root, path, base, renamed_from)

            with mock.patch.object(safe_diff, "_filter_expanded_untracked",
                                   side_effect=safe_diff.GitCommandError("unverified")), \
                    mock.patch.object(safe_diff, "get_tracked_diff", side_effect=timeout):
                rc, out, err = _run_cli(["--repo", tmp])
            self.assertEqual(0, rc, err)
            self.assertIn("Scan=PARTIAL", out)
            self.assertIn("UNVERIFIED", out)
            self.assertNotIn("UNVERIFIED_VALUE", out)
            self.assertNotIn("settings.txt", out)
            self.assertIn("DIFF-FAILED", out)
            self.assertIn("+after", out)
            self.assertIn("full=1 partial=0 not-shown=1", out)

    def test_sample_covers_distinct_hunks_and_is_not_counted_as_complete(self) -> None:
        diff = "".join(f"@@ -{i} +{i} @@ method{i}\n-old{i}\n+new{i}\n" for i in range(1, 10))
        entries = [safe_diff.ChangeEntry(name, "M") for name in ("a.java", "b.java")]
        with mock.patch.object(safe_diff, "get_tracked_diff", side_effect=[diff, "+[TRUNCATED]\n"]), \
                mock.patch.object(safe_diff, "has_git_head", return_value=True), \
                mock.patch.object(safe_diff, "parse_git_status_porcelain_z", return_value=entries), \
                mock.patch.object(safe_diff, "collect_numstat", return_value={}):
            full = safe_diff.build_report(Path.cwd(), None, False, False, False,
                                          safe_diff.Config(max_file_lines=10), ".", safe_diff.ScanState())
        self.assertIn("full=1 partial=1 not-shown=0", full)
        self.assertIn("TRUNCATED", full)
        self.assertIn("[SAMPLE", full)
        for number in (1, 5, 9):
            self.assertIn(f"+new{number}", full)

    def test_empty_status_with_warnings_does_not_imply_clean(self) -> None:
        warning = subprocess.CompletedProcess(["git"], 0, b"", b"unreadable directory")
        with mock.patch.object(safe_diff, "run_git", return_value=warning), \
                mock.patch.object(safe_diff, "has_git_head", return_value=True), \
                mock.patch.object(safe_diff, "collect_numstat", return_value={}):
            report = safe_diff.build_report(Path.cwd(), None, False, False, False,
                                            safe_diff.Config(), ".", safe_diff.ScanState())
        self.assertIn("Scan=PARTIAL", report)
        self.assertIn("[UNVERIFIED]", report)
        self.assertNotIn("Clean", report)

    def test_repo_budget_cannot_raise_local_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".agents").mkdir(parents=True)
            user = Path(tmp) / "home"
            (user / ".ai-tools").mkdir(parents=True)
            cfg = repo / ".agents/safe_diff.json"
            cfg.write_bytes(b'{"max_bytes":9000000,"max_file_lines":900000}')
            with mock.patch.object(Path, "home", return_value=user):
                self.assertEqual(12288, safe_diff.load_config(repo).max_bytes)
                self.assertEqual(150, safe_diff.load_config(repo).max_file_lines)
                (user / ".ai-tools/safe_diff.json").write_bytes(b'{"max_bytes":20000}')
                self.assertEqual(20000, safe_diff.load_config(repo).max_bytes)
                cfg.write_bytes(b'{"max_bytes":900}')
                self.assertEqual(900, safe_diff.load_config(repo).max_bytes)

    def test_unstaged_modify_and_untracked_without_touching_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            app = repo / "app.py"
            app.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
            _git(repo, "add", "app.py")
            _git(repo, "commit", "-m", "init")

            app.write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
            (repo / "helper.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")

            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertIn("app.py", out)
            self.assertIn("helper.py", out)
            self.assertIn("return 'hello'", out)
            self.assertIn("   M app.py", out)
            self.assertNotIn("[STAGED]", out)
            self.assertIn("1: def add(a, b):", out)

            # Strictly read-only: staging area must remain untouched.
            staged = _git(repo, "diff", "--cached", "--name-only").stdout.strip()
            self.assertEqual(staged, "")

    def test_mixed_index_and_worktree_keep_both_columns_even_when_net_diff_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            app = repo / "app.py"
            app.write_bytes(b"base\n")
            _git(repo, "add", "app.py")
            _git(repo, "commit", "-m", "init")
            app.write_bytes(b"staged\n")
            (repo / "new.py").write_bytes(b"new\n")
            _git(repo, "add", "app.py", "new.py")
            app.write_bytes(b"base\n")
            for flags in ([], ["--stat"]):
                code, out, err = _run_cli(["--repo", str(repo), *flags])
                self.assertEqual(0, code, err)
                self.assertIn("  MM app.py", out)
                self.assertIn("  A  new.py", out)
                self.assertIn("[STAGED]", out)
                self.assertIn("git diff --cached --stat", out)
                if not flags:
                    self.assertIn("MM app.py ([NO-DIFF])", out)
            self.assertEqual("staged\n", _git(repo, "show", ":app.py").stdout)

    def test_10000_line_untracked_python_file_truncated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "init.txt").write_text("base\n", encoding="utf-8")
            _git(repo, "add", "init.txt")
            _git(repo, "commit", "-m", "init")

            huge_lines = [f"x_{i} = {i}  # padding line for size check" for i in range(1, 10001)]
            (repo / "huge_script.py").write_text("\n".join(huge_lines) + "\n", encoding="utf-8")

            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertLessEqual(len(out.encode("utf-8")), safe_diff.DEFAULT_MAX_BYTES)
            self.assertIn("huge_script.py", out)
            self.assertIn("10000 lines", out)
            self.assertIn("[TRUNCATED", out)
            self.assertIn("--lines", out)
            self.assertNotIn("x_5000 = 5000", out)

    def test_tracked_bracket_filename_selects_only_that_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            route = "app/[id]/page.tsx"
            other = "app/i/page.tsx"
            for path in (route, other):
                (repo / path).parent.mkdir(parents=True)
                (repo / path).write_bytes(b"old\n")
            _git(repo, "add", "app")
            _git(repo, "commit", "-m", "routes")
            (repo / route).write_bytes(b"new route\n")
            (repo / other).write_bytes(b"unrelated page\n")
            code, out, err = _run_cli(["--repo", tmp, "--file", route])
            self.assertEqual(0, code, err)
            self.assertIn("+new route", out)
            self.assertNotIn(other, out)
            self.assertNotIn("unrelated page", out)
            self.assertIn('--file "app/[id]/page.tsx"', safe_diff.build_drill_cmd(route))
            code, out, err = _run_cli(["--repo", tmp])
            self.assertEqual(0, code, err)
            self.assertEqual(1, out.count("+unrelated page"))

    def test_git_timeout_allows_child_to_finish(self) -> None:
        with _timeout_repo() as repo:
            marker = repo / "finished"
            start = time.monotonic()
            with self.assertRaisesRegex(safe_diff.GitCommandError, "timed out"):
                safe_diff.run_git(repo, ["-c", "alias.slow=!sleep 5; echo done > finished", "slow"], timeout=2)
            self.assertLess(time.monotonic() - start, 4)
            self.assertFalse(marker.exists())
            deadline = time.monotonic() + 7
            while time.monotonic() < deadline and not (marker.exists() and marker.stat().st_size):
                time.sleep(0.05)
            self.assertTrue(marker.exists(), "Git's child was stopped before finishing")
            self.assertEqual("done", marker.read_text(encoding="utf-8").strip())

    def test_git_timeout_with_inherited_pipes_keeps_destination_patch(self) -> None:
        with _timeout_repo() as repo:
            _git(repo, "commit", "--allow-empty", "-m", "base")
            (repo / "new.txt").write_bytes(b"visible evidence\n")
            _git(repo, "add", "new.txt")
            expected = _git(repo, "diff", "HEAD", "--", "new.txt").stdout
            run = safe_diff.run_git
            elapsed = []

            def slow_lookup(root, args, **kwargs):
                if "--name-status" not in args:
                    return run(root, args, **kwargs)
                start = time.monotonic()
                try:
                    return run(root, ["-c", "alias.slow=!sleep 8", "slow"], timeout=1)
                except safe_diff.GitCommandError as exc:
                    elapsed.append(time.monotonic() - start)
                    self.assertIn("timed out", str(exc))
                    raise

            with mock.patch.object(safe_diff, "run_git", side_effect=slow_lookup):
                code, out, err = _run_cli(["--repo", str(repo), "--file", "new.txt"])
            self.assertEqual(0, code, err)
            self.assertIn(expected, out)
            self.assertIn("[UNVERIFIED] Rename source", out)
            self.assertEqual(1, len(elapsed))
            self.assertLess(elapsed[0], 5, "waited for a descendant to close the Git pipes")

    def test_single_file_survives_unrelated_name_status_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "good.py").write_bytes(b"value = 1\n")
            (repo / "old.txt").write_bytes(b"unchanged\n" * 20)
            _git(repo, "add", "good.py", "old.txt")
            _git(repo, "commit", "-m", "base")
            (repo / "good.py").write_bytes(b"value = 2\n")
            _git(repo, "mv", "old.txt", "new.txt")
            for base in (None, "HEAD~1..HEAD"):
                if base:
                    _git(repo, "commit", "-am", "rename and edit")
                args = ["--repo", tmp] + (["--base", base] if base else [])
                with mock.patch.object(safe_diff, "collect_base_range_entries",
                                       side_effect=safe_diff.GitCommandError("git diff timed out")) as names:
                    for file in ("good.py", "new.txt"):
                        with self.subTest(base=base, file=file):
                            expected = _git(repo, "diff", base or "HEAD", "--", file).stdout
                            code, out, err = _run_cli([*args, "--file", file])
                            self.assertEqual(0, code, err)
                            self.assertIn(expected, out)
                            if file == "good.py":
                                names.assert_not_called()
                                self.assertNotIn("UNVERIFIED", out)
                            else:
                                names.assert_called_once()
                                self.assertIn("[UNVERIFIED] Rename source", out)
                                code, out, err = _run_cli([*args, "--file", file, "--max-file-lines", "10"])
                                self.assertEqual(0, code, err)
                                self.assertIn("[UNVERIFIED] Rename source", out)
                                self.assertIn("[TRUNCATED:", out)

    def test_rename_edits_match_git_in_overview_file_and_drill_down(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            old, new = "old [id].txt", "new [id].txt"
            tail = b"".join(f"unchanged line {i}\n".encode() for i in range(18))
            (repo / old).write_bytes(b"old one\nold two\nold three\n" + tail)
            _git(repo, "add", old)
            _git(repo, "commit", "-m", "original")
            _git(repo, "mv", old, new)
            (repo / new).write_bytes(b"new one\nnew two\nnew three\nnew four\n" + tail)

            for base in (None, "HEAD", "HEAD~1..HEAD"):
                if base == "HEAD":
                    _git(repo, "add", new)
                elif base:
                    _git(repo, "commit", "-m", "rename and edit")
                    (repo / new).unlink()  # The historical destination need not still exist.
                else:
                    self.assertTrue(_git(repo, "status", "--porcelain").stdout.startswith("RM "))
                scope = base or "HEAD"
                paths = ("--", old, new)
                stats = _git(repo, "--literal-pathspecs", "diff", scope, "--numstat", *paths).stdout
                self.assertEqual(f"4\t3\t{old} => {new}\n", stats)
                patch = _git(repo, "--literal-pathspecs", "diff", scope, "-U3", "--no-color", *paths).stdout
                self.assertIn(f"rename from {old}\nrename to {new}\n", patch)
                self.assertIn("-old one\n-old two\n-old three\n+new one\n+new two\n+new three\n+new four", patch)
                args = ["--repo", tmp] + (["--base", base] if base else [])
                for flags in ([], ["--file", new]):
                    with self.subTest(scope=base, flags=flags):
                        code, out, err = _run_cli([*args, *flags])
                        self.assertEqual(0, code, err)
                        self.assertNotIn("--- /dev/null", out)
                        self.assertIn(patch, out)
                        if not flags:
                            self.assertIn("full=1 partial=0 not-shown=0", out)
                            self.assertIn("(+4/-3)", out)
                if base != "HEAD":
                    with self.subTest(truncated=base):
                        code, out, err = _run_cli([*args, "--max-file-lines", "10"])
                        self.assertEqual(0, code, err)
                        self.assertIn("full=0 partial=1 not-shown=0", out)
                        self.assertNotIn("--lines", out)
                        prefix = f"--base {base} " if base else ""
                        self.assertIn(f'{prefix}--file "{new}" --max-file-lines {len(patch.splitlines())}', out)

    def test_pure_rename_is_metadata_only_and_addition_stays_new(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "before.txt").write_bytes(b"unchanged body\n")
            _git(repo, "add", "before.txt")
            _git(repo, "commit", "-m", "original")
            _git(repo, "mv", "before.txt", "after.txt")
            (repo / "extra.txt").write_bytes(b"brand new\n")
            _git(repo, "add", "extra.txt")
            for flags in ([], ["--file", "after.txt"]):
                with self.subTest(flags=flags):
                    code, out, err = _run_cli(["--repo", tmp, *flags])
                    self.assertEqual(0, code, err)
                    self.assertIn("rename from before.txt\nrename to after.txt", out)
                    self.assertNotIn("unchanged body", out)
                    self.assertEqual(0 if flags else 1, out.count("--- /dev/null"))
                    if not flags:
                        self.assertIn("+brand new", out)

    def test_crlf_only_changes_are_counted_and_visible_even_in_truncated_diffs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            script = repo / "run.sh"
            before = b"#!/bin/sh\necho ok\necho done\n"
            script.write_bytes(before)
            _git(repo, "add", "run.sh")
            _git(repo, "commit", "-m", "LF")
            script.write_bytes(before.replace(b"\n", b"\r\n"))
            for flags in ([], ["--file", "run.sh"], ["--file", "run.sh", "--max-file-lines", "10"]):
                code, out, err = _run_cli(["--repo", tmp, *flags])
                self.assertEqual(0, code, err)
                self.assertNotIn("[NO-DIFF]", out)
                self.assertIn("[CRLF -0/+3]", out)
                if not flags:
                    self.assertIn(" M run.sh (+3/-3)", out)
                if "--max-file-lines" in flags:
                    self.assertIn("[TRUNCATED:", out)
            _git(repo, "add", "run.sh")
            _git(repo, "commit", "-m", "CRLF")
            script.write_bytes(before)
            code, out, err = _run_cli(["--repo", tmp, "--max-file-lines", "10"])
            self.assertEqual(0, code, err)
            self.assertIn("[CRLF -3/+0]", out)
            self.assertIn("[TRUNCATED:", out)

    def test_python_indentation_bug_is_never_hidden(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            py_file = repo / "logic.py"
            py_file.write_text(
                "def check(items):\n"
                "    for item in items:\n"
                "        if item > 0:\n"
                "            return True\n"
                "    return False\n",
                encoding="utf-8",
            )
            _git(repo, "add", "logic.py")
            _git(repo, "commit", "-m", "init")

            # Change ONLY indentation of `return False` (severe Python logic bug!).
            py_file.write_text(
                "def check(items):\n"
                "    for item in items:\n"
                "        if item > 0:\n"
                "            return True\n"
                "        return False\n",
                encoding="utf-8",
            )

            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertNotIn("WHITESPACE-ONLY", out)
            self.assertIn("-    return False", out)
            self.assertIn("+        return False", out)

    def test_whitespace_changes_are_always_shown(self) -> None:
        # Whitespace inside literals can change semantics; it must never be hidden.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            java_file = repo / "Demo.java"
            java_file.write_text(
                "public class Demo {\n"
                "    String run() {\n"
                "        return \"a b\";\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            _git(repo, "add", "Demo.java")
            _git(repo, "commit", "-m", "init")

            java_file.write_text(
                "public class Demo {\n"
                "      String run() {\n"
                "        return \"ab\";\n"
                "      }\n"
                "}  \n",
                encoding="utf-8",
            )

            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertNotIn("WHITESPACE-ONLY", out)
            self.assertIn('+        return "ab";', out)
            self.assertIn("+      String run() {", out)
            self.assertIn("+}  \n", out)  # trailing spaces on the last diff line survive

            code, out, err = _run_cli(["--repo", str(repo), "--file", "Demo.java"])
            self.assertEqual(code, 0, err)
            self.assertNotIn("WHITESPACE-ONLY", out)
            self.assertIn('-        return "a b";', out)
            self.assertIn('+        return "ab";', out)
            self.assertIn("+}  \n", out)

    def test_large_modified_diff_preserves_hunk_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            lines = ["def func_alpha():"]
            lines += [f"    a = {i}" for i in range(100)]
            lines += ["", "def func_beta():"]
            lines += [f"    b = {i}" for i in range(100)]
            big = repo / "service.py"
            big.write_text("\n".join(lines) + "\n", encoding="utf-8")
            _git(repo, "add", "service.py")
            _git(repo, "commit", "-m", "init")

            new_lines = ["def func_alpha():"]
            new_lines += [f"    a = {i + 1000}" for i in range(100)]
            new_lines += ["", "def func_beta():"]
            new_lines += [f"    b = {i + 2000}" for i in range(100)]
            big.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

            code, out, err = _run_cli(["--repo", str(repo), "--max-file-lines", "50"])
            self.assertEqual(code, 0, err)
            self.assertIn("[TRUNCATED:", out)
            self.assertIn("Hunks:", out)
            self.assertIn("@@ ", out)
            self.assertIn("Drill-down:", out)
            self.assertNotIn("a = 1050", out)

    def test_deleted_large_file_skipped_unless_included(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            old_file = repo / "legacy.py"
            old_file.write_text("\n".join(f"line_{i} = {i}" for i in range(250)) + "\n", encoding="utf-8")
            _git(repo, "add", "legacy.py")
            _git(repo, "commit", "-m", "init")

            old_file.unlink()

            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertIn("legacy.py", out)
            self.assertIn("DELETED-BODY-SKIPPED", out)
            self.assertNotIn("line_100 = 100", out)

            code2, out2, err2 = _run_cli(["--repo", str(repo), "--include-deleted", "--file", "legacy.py"])
            self.assertEqual(code2, 0, err2)
            self.assertIn("legacy.py", out2)
            self.assertIn("Hunks:", out2)

            sub = repo / "sub"
            sub.mkdir()
            (sub / old_file.name).write_bytes(b"unrelated\n")
            args = ["--repo", str(sub), "--file", old_file.name]
            code, out, err = _run_cli([*args, "--include-deleted"])
            self.assertEqual(0, code, err)
            self.assertIn("Hunks:", out)
            code, out, err = _run_cli([*args, "--lines", "1:1"])
            self.assertEqual(0, code, err)
            self.assertIn("unrelated", out)

    def test_noise_filters_and_untracked_dir_collapse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "base.txt").write_text("ok\n", encoding="utf-8")
            _git(repo, "add", "base.txt")
            _git(repo, "commit", "-m", "init")

            # Noise files
            (repo / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
            (repo / "blob.dat").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00IHDR")
            (repo / "dump.csv").write_text("a,b,c\n" * 4500, encoding="utf-8")
            # Small config JSON must NOT be filtered as large data!
            (repo / "settings.json").write_text('{"debug": true}\n', encoding="utf-8")
            # Collapse counts all visible siblings before skipping binaries.
            spam_dir = repo / "spam_assets"
            spam_dir.mkdir()
            for idx in range(35):
                extension = "txt" if idx < 30 else "png"
                (spam_dir / f"item_{idx:02d}.{extension}").write_text("hi\n", encoding="utf-8")

            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertIn("LOCKFILE", out)
            self.assertIn("BINARY", out)
            self.assertIn("LARGE-DATA", out)
            self.assertIn("COLLAPSED(35 untracked files", out)
            # Small config json is displayed
            self.assertIn('"debug": true', out)
            self.assertNotIn("item_15.txt", out)

    def test_total_byte_budget_and_priority_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "init.txt").write_text("init\n", encoding="utf-8")
            _git(repo, "add", "init.txt")
            _git(repo, "commit", "-m", "init")

            (repo / "core_logic.py").write_text(
                "\n".join(f"core_val_{i} = 'important_business_rule_{i}'" for i in range(30)) + "\n",
                encoding="utf-8",
            )
            (repo / "test_core_logic.py").write_text(
                "\n".join(f"assert_case_{i} = 'verbose_test_payload_{i}'" for i in range(40)) + "\n",
                encoding="utf-8",
            )
            (repo / "NOTES.md").write_text(
                "\n".join(f"doc paragraph {i} with filler text" for i in range(40)) + "\n",
                encoding="utf-8",
            )

            budget = 2200
            code, out, err = _run_cli(["--repo", str(repo), "--max-bytes", str(budget)])
            self.assertEqual(code, 0, err)
            self.assertLessEqual(len(out.encode("utf-8")), budget)
            # Core source should appear in full body before tests/docs get truncated or omitted.
            self.assertIn("core_val_0 = 'important_business_rule_0'", out)
            self.assertLess(out.index("core_logic.py"), out.index("test_core_logic.py"))
            self.assertLess(out.index("test_core_logic.py"), out.index("NOTES.md"))

    def test_chinese_filenames_displayed_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            cn_dir = repo / "中文目录"
            cn_dir.mkdir()
            cn_file = cn_dir / "示例脚本.py"
            cn_file.write_text("value = 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            cn_file.write_text("value = 2\n", encoding="utf-8")

            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertIn("中文目录/示例脚本.py", out)
            self.assertNotIn("\\344", out)
            self.assertIn("+value = 2", out)

    def test_file_previews_stay_inside_git_and_non_git_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            outside = base / "outside.txt"
            outside.write_bytes(b"external fixture\n")
            for name in ("plain", "git"):
                root = base / name
                root.mkdir()
                if name == "git":
                    _init_repo(root)
                inside = root / "ok.txt"
                inside.write_bytes(b"allowed fixture\n")
                for options in ([], ["--lines", "1:1"]):
                    args = ["--repo", str(root), *options, "--file"]
                    for file in (outside, root / ".." / outside.name):
                        with self.subTest(file=file, options=options), \
                                mock.patch.object(safe_diff, "inspect_disk_file") as inspect:
                            code, out, err = _run_cli([*args, str(file)])
                            self.assertEqual(2, code, err)
                            self.assertEqual("", out)
                            inspect.assert_not_called()
                    code, out, err = _run_cli([*args, str(inside)])
                    self.assertEqual(0, code, err)
                    self.assertIn("allowed fixture", out)

    def test_absolute_file_under_linked_ancestor_keeps_root_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp).resolve()
            parent = top / "real" / "nested"
            repo = parent / "project"
            repo.mkdir(parents=True)
            if not _make_link(top / "alias", parent) or not _make_link(repo / "outside", top):
                self.skipTest("directory links unavailable")
            alias = top / "alias" / repo.name
            file = repo / "good.py"
            file.write_bytes(b"before\n")
            args = ["--repo", str(alias), "--file", str(alias / file.name)]
            code, out, err = _run_cli([*args, "--lines", "1:1"])
            self.assertEqual(0, code, err)
            self.assertIn("before", out)
            _init_repo(repo)
            _git(repo, "add", file.name)
            _git(repo, "commit", "-m", "base")
            file.unlink()
            code, out, err = _run_cli([*args, "--include-deleted"])
            self.assertEqual(0, code, err)
            self.assertIn("-before", out)
            with mock.patch.object(safe_diff, "inspect_disk_file") as inspect, \
                    mock.patch.object(safe_diff, "get_tracked_diff") as diff:
                for path in (alias / "outside" / "alias" / repo.name / "bad", alias / ".." / "bad"):
                    code, out, err = _run_cli(["--repo", str(repo), "--file", str(path)])
                    self.assertEqual(2, code, out)
                    self.assertEqual("", out)
                inspect.assert_not_called()
                diff.assert_not_called()

    def test_file_paths_keep_temp_alias_and_check_the_suffix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("plain", "git"):
                root = Path(tmp) / name
                root.mkdir()
                inside = root / "note.txt"
                inside.write_bytes(b"old line\n")
                if name == "git":
                    _init_repo(root)
                    _git(root, "add", inside.name)
                    _git(root, "commit", "-m", "base")
                inside.write_bytes(b"new line\n")
                sub = root / "sub"
                sub.mkdir()
                for options in ([], ["--lines", "1:1"]):
                    for target, file in ((root, inside), (root, inside.resolve()), (root, inside.name),
                                         (sub if name == "git" else root.resolve(), inside)):
                        with self.subTest(target=target, file=file, options=options):
                            code, out, err = _run_cli(["--repo", str(target), "--file", str(file), *options])
                            self.assertEqual(0, code, err)
                            self.assertIn("new line", out)
                            self.assertEqual(name == "git" and not options, "-old line" in out)
                    for file in (sub / ".." / inside.name, root / ".." / name / inside.name):
                        with mock.patch.object(safe_diff, "inspect_disk_file") as inspect:
                            code, out, err = _run_cli(["--repo", str(root), "--file", str(file), *options])
                            self.assertEqual(2, code, err)
                            self.assertEqual("", out)
                            inspect.assert_not_called()

    def test_file_symlink_is_rejected_before_disk_or_patch_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            file = repo / "link.txt"
            file.write_bytes(b"do not open")
            # Windows may require elevation to create a file symlink.
            target = file.resolve()
            original = Path.is_symlink
            with mock.patch.object(Path, "is_symlink", lambda p: p == target or original(p)), \
                    mock.patch.object(safe_diff, "inspect_disk_file") as inspect, \
                    mock.patch.object(safe_diff, "get_tracked_diff") as diff:
                for options in ([], ["--lines", "1:1"]):
                    code, out, err = _run_cli(["--repo", tmp, "--file", str(file), *options])
                    self.assertEqual(2, code, out)
                    self.assertIn("Unsafe file path [SYMLINK]", err)
                    self.assertEqual("", out)
                inspect.assert_not_called()
                diff.assert_not_called()

    def test_offline_file_skipped_for_explicit_and_automatic_previews(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)
            offline = repo / "offline.txt"
            offline.write_bytes(b"do not open")
            (repo / "ok.txt").write_bytes(b"visible fixture")
            original = safe_diff._check_unsafe_entry

            def check(path, **kwargs):
                return "OFFLINE" if Path(path) == offline else original(path, **kwargs)

            with mock.patch.object(safe_diff, "_check_unsafe_entry", side_effect=check), \
                    mock.patch.object(safe_diff, "inspect_disk_file", wraps=safe_diff.inspect_disk_file) as inspect:
                code, out, err = _run_cli(["--repo", tmp, "--file", offline.name])
                self.assertEqual(2, code, out)
                self.assertIn("OFFLINE", err)
                code, out, err = _run_cli(["--repo", tmp, "--file", str(Path(tmp) / offline.name),
                                           "--lines", "1:1"])
                self.assertEqual(2, code, out)
                self.assertIn("OFFLINE", err)
                inspect.assert_not_called()
                code, out, err = _run_cli(["--repo", tmp, "--no-filter"])
                self.assertEqual(0, code, err)
                self.assertIn("Scan=PARTIAL", out)
                self.assertIn("SKIPPED/OFFLINE", out)
                self.assertIn("visible fixture", out)
                self.assertNotIn("do not open", out)
                inspect.assert_called_once_with(repo / "ok.txt")

    def test_single_file_ranged_read_clamping_and_non_git_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plain_dir = Path(tmp)
            huge = plain_dir / "big.py"
            huge.write_text("\n".join(f"row_{i} = {i}" for i in range(1, 2001)) + "\n", encoding="utf-8")

            # Exact range works outside Git.
            code, out, err = _run_cli(["--repo", str(plain_dir), "--file", "big.py", "--lines", "1500:1505"])
            self.assertEqual(code, 0, err)
            self.assertIn("1500: row_1500 = 1500", out)
            self.assertIn("1505: row_1505 = 1505", out)
            self.assertNotIn("1506: row_1506", out)
            self.assertIn("--lines 1506:", out)

            # Oversized range request is clamped safely.
            code2, out2, err2 = _run_cli(
                ["--repo", str(plain_dir), "--file", "big.py", "--lines", "1:2000", "--max-file-lines", "20"]
            )
            self.assertEqual(code2, 0, err2)
            self.assertIn("[CLAMPED to 20 lines]", out2)
            self.assertIn("20: row_20 = 20", out2)
            self.assertNotIn("21: row_21", out2)

    def test_stat_only_and_commit_range_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            f = repo / "calc.py"
            f.write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "calc.py")
            _git(repo, "commit", "-m", "c1")

            f.write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "calc.py")
            _git(repo, "commit", "-m", "c2")

            # Uncommitted untracked file should NOT appear in commit-range mode (HEAD~1..HEAD).
            (repo / "scratch.py").write_text("tmp = 99\n", encoding="utf-8")

            code, out, err = _run_cli(["--repo", str(repo), "--base", "HEAD~1..HEAD"])
            self.assertEqual(code, 0, err)
            self.assertIn("calc.py", out)
            self.assertIn("+x = 2", out)
            self.assertNotIn("scratch.py", out)

            # --stat outputs manifest only, no diff body.
            code2, out2, err2 = _run_cli(["--repo", str(repo), "--stat"])
            self.assertEqual(code2, 0, err2)
            self.assertIn("scratch.py", out2)
            self.assertNotIn("tmp = 99", out2)

    def test_unborn_repo_and_base_ref(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            # 0 commits (unborn HEAD)
            (repo / "fresh.py").write_text("print('new project')\n", encoding="utf-8")
            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertIn("unborn repo", out)
            self.assertIn("fresh.py", out)
            self.assertIn("print('new project')", out)

            # Commit 1 and Commit 2, then test --base HEAD~1
            _git(repo, "add", "fresh.py")
            _git(repo, "commit", "-m", "c1")
            (repo / "fresh.py").write_text("print('v2')\n", encoding="utf-8")
            _git(repo, "add", "fresh.py")
            _git(repo, "commit", "-m", "c2")

            code2, out2, err2 = _run_cli(["--repo", str(repo), "--base", "HEAD~1"])
            self.assertEqual(code2, 0, err2)
            self.assertIn("base=HEAD~1", out2)
            self.assertIn("+print('v2')", out2)


    def test_utf8_byte_budget_keeps_ascii_status_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            long_dir = Path(tmp) / ("测" * 60)  # non-ASCII path, still below Windows MAX_PATH
            long_dir.mkdir()
            (long_dir / "note.txt").write_text("hello\n", encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(Path(safe_diff.__file__)),
                    "--repo",
                    str(long_dir),
                    "--max-bytes",
                    "512",
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            self.assertLessEqual(len(proc.stdout), 512)
            self.assertTrue(proc.stdout.startswith(b"[safe_diff] Mode=NON-GIT"))

    def test_history_distinguishes_file_to_symlink_from_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            _init_repo(repo)
            for name in ("rules", "gone"):
                (repo / name).write_bytes(b"old content\n")
            _git(repo, "add", "rules", "gone")
            _git(repo, "commit", "-m", "files")
            # Record a real Git symlink even on Windows without symlink privileges.
            (repo / "rules").write_bytes(b"target")
            oid = _git(repo, "hash-object", "-w", "rules").stdout.strip()
            _git(repo, "update-index", "--cacheinfo", "120000," + oid + ",rules")
            _git(repo, "rm", "gone")
            _git(repo, "commit", "-m", "replace and delete")
            base = "HEAD~1..HEAD"
            expected = _git(repo, "diff", base, "--", "rules").stdout
            self.assertIn("deleted file mode", expected)
            self.assertIn("new file mode 120000", expected)
            original = safe_diff._check_unsafe_entry

            def check(path, **kwargs):
                if path in (repo / "rules", repo / "gone"):
                    return "SYMLINK"
                return original(path, **kwargs)

            with mock.patch.object(safe_diff, "_check_unsafe_entry", side_effect=check):
                args = ["--repo", tmp, "--base", base, "--file"]
                code, out, err = _run_cli([*args, "rules"])
                self.assertEqual(0, code, err)
                self.assertIn(expected, out)
                code, out, err = _run_cli([*args, "gone"])
                self.assertEqual(0, code, err)
                self.assertIn("[DELETED;", out)
                self.assertNotIn("-old content", out)

    def test_deleted_child_of_directory_replaced_by_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            folder = repo / "conf"
            folder.mkdir()
            (folder / "a.json").write_bytes(b"{}\n")
            _git(repo, "add", "conf")
            _git(repo, "commit", "-m", "folder")
            _git(repo, "rm", "-r", "conf")
            folder.write_bytes(b"now a file\n")
            _git(repo, "add", "conf")
            for base in (None, "HEAD~1..HEAD"):
                if base:
                    _git(repo, "commit", "-m", "replace folder")
                with self.subTest(base=base):
                    args = ["--repo", tmp, "--file", "conf/a.json", "--include-deleted"]
                    code, out, err = _run_cli(args + (["--base", base] if base else []))
                    self.assertEqual(0, code, err)
                    self.assertIn("-{}", out)
                    self.assertNotIn("now a file", out)

    def test_only_commit_ranges_allow_linked_or_offline_worktree_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp).resolve()
            repo = top / "repo"
            folder = repo / "dir"
            folder.mkdir(parents=True)
            _init_repo(repo)
            for version in (b"before\n", b"after\n"):
                (folder / "file").write_bytes(version)
                (repo / "offline").write_bytes(version)
                _git(repo, "add", "dir/file", "offline")
                _git(repo, "commit", "-m", version.decode().strip())
            folder.rename(top / "outside")
            (top / "outside" / "file").write_bytes(b"private worktree data\n")
            if not _make_link(folder, top / "outside"):
                self.skipTest("directory links unavailable")
            original = safe_diff._check_unsafe_entry

            def check(path, **kwargs):
                return "OFFLINE" if path == repo / "offline" else original(path, **kwargs)

            with mock.patch.object(safe_diff, "_check_unsafe_entry", side_effect=check), \
                    mock.patch.object(safe_diff, "inspect_disk_file") as inspect:
                for file in ("dir/file", "offline"):
                    args = ["--repo", str(repo), "--file", file]
                    for opts in ([], ["--lines", "1:1"], ["--base", "HEAD"]):
                        with mock.patch.object(safe_diff, "get_tracked_diff") as diff:
                            code, out, err = _run_cli([*args, *opts])
                            self.assertEqual(2, code, out)
                            self.assertIn("Unsafe file path", err)
                            diff.assert_not_called()
                    for base in ("HEAD~1..HEAD", "HEAD~1...HEAD"):
                        with self.subTest(file=file, base=base):
                            code, out, err = _run_cli([*args, "--base", base])
                            self.assertEqual(0, code, err)
                            self.assertIn("-before\n+after", out)
                            self.assertNotIn("private worktree data", out)
                inspect.assert_not_called()

    def test_empty_base_diff_never_falls_back_to_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "demo.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
            _git(repo, "add", "demo.py")
            _git(repo, "commit", "-m", "init")
            code, out, err = _run_cli(
                ["--repo", str(repo), "--base", "HEAD..HEAD", "--file", "demo.py"]
            )
            self.assertEqual(code, 0, err)
            self.assertIn("[NO-CHANGES]", out)
            self.assertIn("base=HEAD..HEAD", out)
            self.assertNotIn("def hello", out)

    def test_base_drill_commands_keep_the_comparison_instead_of_reading_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            demo = repo / "demo.py"
            for version in ("old", "new"):
                # More than 500 diff lines, but still well under the byte budget.
                demo.write_bytes((f"{version}\n" * 275).encode())
                _git(repo, "add", "demo.py")
                _git(repo, "commit", "-m", version)
            demo.write_bytes(b"worktree only\n")
            args = ["--repo", tmp, "--base", "HEAD~1..HEAD", "--max-file-lines", "10"]
            for flags in ([], ["--file", "demo.py"]):
                code, out, err = _run_cli([*args, *flags])
                self.assertEqual(0, code, err)
                self.assertIn("[TRUNCATED:", out)
                self.assertNotIn("--lines", out)
                cmd = next(line for line in out.splitlines() if "--file demo.py" in line)
                self.assertIn("--base HEAD~1..HEAD", cmd)
                self.assertIn("--max-file-lines", cmd)
                # Run the suggested comparison, independently of the current checkout.
                replay = cmd[cmd.index("--base "):].split()
                code, body, err = _run_cli(["--repo", tmp, *replay])
                self.assertEqual(0, code, err)
                self.assertIn("+new", body)
                self.assertNotIn("worktree only", body)

            code, out, err = _run_cli([*args, "--max-bytes", "800"])
            self.assertEqual(0, code, err)
            self.assertIn("[BUDGET REACHED", out)
            self.assertIn("--base HEAD~1..HEAD --file demo.py", out)
            code, out, err = _run_cli(
                ["--repo", tmp, "--base", "HEAD~1", "--max-file-lines", "10", "--file", "demo.py"]
            )
            self.assertEqual(0, code, err)
            self.assertIn("--base HEAD~1 --file demo.py", out)
            self.assertNotIn("--lines", out)

    def test_base_validation_precedes_file_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plain = Path(tmp) / "plain"
            plain.mkdir()
            (plain / "note.txt").write_text("line1\n", encoding="utf-8")
            code, _out, err = _run_cli(
                ["--repo", str(plain), "--base", "HEAD", "--file", "note.txt", "--lines", "1:1"]
            )
            self.assertEqual(code, 2)
            self.assertIn("--base requires a Git repository", err)

            repo = Path(tmp) / "repo"
            repo.mkdir()
            _init_repo(repo)
            (repo / "note.txt").write_text("line1\n", encoding="utf-8")
            _git(repo, "add", "note.txt")
            _git(repo, "commit", "-m", "init")

            code2, _out2, err2 = _run_cli(
                ["--repo", str(repo), "--base", "no-such-ref", "--file", "note.txt"]
            )
            self.assertEqual(code2, 2)
            self.assertIn("Unknown Git ref", err2)

            code3, _out3, err3 = _run_cli(
                ["--repo", str(repo), "--base", "HEAD", "--file", "note.txt", "--lines", "1:1"]
            )
            self.assertEqual(code3, 2)
            self.assertIn("cannot be combined", err3)

    def test_missing_git_cli_degrades_to_non_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("hello\n", encoding="utf-8")
            with mock.patch.object(safe_diff.subprocess, "run", side_effect=FileNotFoundError("no git")):
                code, out, err = _run_cli(["--repo", str(root)])
            self.assertEqual(code, 0, err)
            self.assertIn("Mode=NON-GIT", out)
            self.assertIn("a.txt", out)

    def test_broken_repo_markers_are_unreadable_not_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Standalone broken repo: empty .git directory.
            bad = base / "bad_repo"
            bad.mkdir()
            (bad / ".git").mkdir()
            (bad / "note.txt").write_text("line1\nline2\n", encoding="utf-8")
            code, out, err = _run_cli(["--repo", str(bad)])
            self.assertEqual(code, 2)
            self.assertNotIn("Clean", out)
            self.assertNotIn("Clean", err)
            # Disk reading still works for explicit ranges.
            code_f, out_f, err_f = _run_cli(
                ["--repo", str(bad), "--file", str(bad / "note.txt"), "--lines", "1:1"]
            )
            self.assertEqual(code_f, 0, err_f)
            self.assertIn("line1", out_f)
            # Broken repo subdirectory is also UNREADABLE.
            sub = bad / "sub"
            sub.mkdir()
            code_sub, _out_sub, _err_sub = _run_cli(["--repo", str(sub)])
            self.assertEqual(code_sub, 2)

            # Nested empty .git inside a valid parent repo.
            parent = base / "parent"
            parent.mkdir()
            _init_repo(parent)
            (parent / "seed.txt").write_text("seed\n", encoding="utf-8")
            _git(parent, "add", "seed.txt")
            _git(parent, "commit", "-m", "init")
            nested = parent / "deep"
            nested.mkdir()
            (nested / ".git").mkdir()
            code_nested, _out_n, _err_n = _run_cli(["--repo", str(nested)])
            self.assertEqual(code_nested, 2)

    def test_scandir_permission_error_root_fails_and_subdir_marks_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            sub = root / "locked"
            sub.mkdir(parents=True)
            (root / "a.txt").write_text("x\n", encoding="utf-8")
            (sub / "hidden.txt").write_text("y\n", encoding="utf-8")
            real_scandir = os.scandir

            # 1. Root directory PermissionError must return exit 2 (explicit failure).
            root_norm = os.path.normcase(str(root.resolve()))

            def fail_root(path):
                if os.path.normcase(str(Path(path).resolve())) == root_norm:
                    raise PermissionError("root denied")
                return real_scandir(path)

            with mock.patch.object(safe_diff.os, "scandir", side_effect=fail_root):
                code_r, _out_r, err_r = _run_cli(["--repo", str(root)])
            self.assertEqual(code_r, 2)
            self.assertIn("Cannot read target directory", err_r)

            # 2. Subdirectory PermissionError skips subdir and marks Scan=PARTIAL with exit 0.
            sub_norm = os.path.normcase(str(sub.resolve()))

            def fail_sub(path):
                if os.path.normcase(str(Path(path).resolve())) == sub_norm:
                    raise PermissionError("sub denied")
                return real_scandir(path)

            with mock.patch.object(safe_diff.os, "scandir", side_effect=fail_sub):
                code_s, out_s, err_s = _run_cli(["--repo", str(root)])
            self.assertEqual(code_s, 0, err_s)
            self.assertIn("Mode=NON-GIT Scan=PARTIAL", out_s)
            self.assertIn("a.txt", out_s)
            self.assertNotIn("hidden.txt", out_s)

    def test_git_index_bytes_unchanged_after_touch_and_raw_stdout_cap_1312(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            for i in range(12):
                (repo / f"mod_{i}.py").write_text(f"def fn_{i}():\n    return {i}\n" * 8, encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            # Touch mtime without changing contents; .git/index bytes must stay strictly identical.
            touched = repo / "mod_0.py"
            st = touched.stat()
            os.utime(touched, (st.st_atime + 60, st.st_mtime + 60))
            index_before = (repo / ".git" / "index").read_bytes()

            code, out, err = _run_cli(["--repo", str(repo), "--stat"])
            self.assertEqual(code, 0, err)
            self.assertIn("Mode=GIT Scan=COMPLETE", out)
            self.assertEqual(index_before, (repo / ".git" / "index").read_bytes())

            # Modify several files and verify raw redirected stdout bytes <= 1312 on Windows.
            for i in range(6):
                (repo / f"mod_{i}.py").write_text(f"def fn_{i}():\n    return {i + 100}\n" * 10, encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(Path(safe_diff.__file__)),
                    "--repo",
                    str(repo),
                    "--max-bytes",
                    "1312",
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            self.assertLessEqual(len(proc.stdout), 1312)
            self.assertTrue(proc.stdout.startswith(b"[safe_diff] Mode=GIT"))

    def test_git_status_128_never_reports_clean_and_opaque_untracked_dir_marks_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "a.py")
            _git(repo, "commit", "-m", "init")

            real_run_git = safe_diff.run_git

            def fail_status(repo_root, args, **kwargs):
                if args and args[0] == "status":
                    return subprocess.CompletedProcess(["git", *args], 128, b"", b"fatal: simulated index error")
                return real_run_git(repo_root, args, **kwargs)

            with mock.patch.object(safe_diff, "run_git", side_effect=fail_status):
                code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 2)
            self.assertNotIn("Clean", out)
            self.assertIn("git status failed", err)

            # Simulate ?? opaque/ untracked directory where scandir fails: never report Clean.
            opaque = repo / "opaque"
            opaque.mkdir()
            (opaque / "secret.py").write_text("y = 2\n", encoding="utf-8")
            real_scandir = os.scandir
            opaque_norm = os.path.normcase(str(opaque.resolve()))

            def fail_opaque(path):
                if os.path.normcase(str(Path(path).resolve())) == opaque_norm:
                    raise PermissionError("opaque denied")
                return real_scandir(path)

            with mock.patch.object(safe_diff.os, "scandir", side_effect=fail_opaque):
                code2, out2, err2 = _run_cli(["--repo", str(repo), "--stat"])
            self.assertEqual(code2, 0, err2)
            self.assertIn("Mode=GIT Scan=PARTIAL", out2)
            self.assertNotIn("Clean (", out2)
            self.assertIn("opaque/", out2)

    def test_single_file_permission_error_and_fs_root_refusal_and_missing_git_file_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "plain"
            root.mkdir()
            secret = root / "locked.txt"
            secret.write_text("line1\nline2\n", encoding="utf-8")

            # Missing git CLI still allows --file --lines cleanly.
            with mock.patch.object(safe_diff.subprocess, "run", side_effect=FileNotFoundError("no git")):
                code_ok, out_ok, err_ok = _run_cli(
                    ["--repo", str(root), "--file", "locked.txt", "--lines", "1:1"]
                )
            self.assertEqual(code_ok, 0, err_ok)
            self.assertIn("1: line1", out_ok)

            # PermissionError in ranged file reader returns exit 2 without Traceback.
            with mock.patch.object(safe_diff, "read_file_lines_ranged", side_effect=PermissionError("no access")):
                code_p, _out_p, err_p = _run_cli(
                    ["--repo", str(root), "--file", "locked.txt", "--lines", "1:1"]
                )
            self.assertEqual(code_p, 2)
            self.assertIn("Cannot read file", err_p)
            self.assertNotIn("Traceback", err_p)

            # Filesystem/drive root is refused in NON-GIT mode.
            drive_root = Path(root.anchor)
            code_root, _out_root, err_root = _run_cli(["--repo", str(drive_root)])
            self.assertEqual(code_root, 2)
            self.assertIn("Refusing to scan", err_root)

    def test_non_git_metadata_only_no_gitignore_read_office_and_recent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (root / ".gitignore").write_text("*.txt\n!a.txt\n", encoding="utf-8")
            (root / "a.txt").write_text("keep me\n", encoding="utf-8")
            (root / "b.txt").write_text("also keep\n", encoding="utf-8")
            (root / "keep.py").write_text("print(1)\n", encoding="utf-8")
            (root / "report.docx").write_bytes(b"PK\x03\x04fake")
            nm = root / "node_modules"
            nm.mkdir()
            (nm / "lib.js").write_text("x\n", encoding="utf-8")

            root_norm = os.path.normcase(str(root.resolve()))
            opened_in_target: list[str] = []
            real_open = open
            real_path_open = Path.open

            def _record_if_inside(path_obj) -> None:
                try:
                    cand = os.path.normcase(str(Path(os.fspath(path_obj)).resolve()))
                except (TypeError, OSError):
                    return
                try:
                    if os.path.commonpath([root_norm, cand]) == root_norm:
                        opened_in_target.append(cand)
                except ValueError:
                    pass

            def spy_open(file, *args, **kwargs):
                _record_if_inside(file)
                return real_open(file, *args, **kwargs)

            def spy_path_open(self_path, *args, **kwargs):
                _record_if_inside(self_path)
                return real_path_open(self_path, *args, **kwargs)

            with mock.patch("builtins.open", side_effect=spy_open), mock.patch.object(
                Path, "open", spy_path_open
            ):
                code, out, err = _run_cli(["--repo", str(root), "--recent-minutes", "30"])
                code_nf, out_nf, err_nf = _run_cli(["--repo", str(root), "--no-filter"])

            self.assertEqual([], opened_in_target, f"NON-GIT mode unexpectedly opened files: {opened_in_target}")
            self.assertEqual(code, 0, err)
            self.assertIn("Mode=NON-GIT Scan=COMPLETE", out)
            self.assertIn("a.txt", out)
            self.assertIn("b.txt", out)
            self.assertIn("keep.py", out)
            self.assertIn("report.docx", out)
            self.assertIn("[OFFICE/DOC]", out)
            self.assertIn("[FILTERED]", out)
            self.assertNotIn("node_modules/lib.js", out)

            self.assertEqual(code_nf, 0, err_nf)
            self.assertIn("a.txt", out_nf)
            self.assertIn("node_modules/lib.js", out_nf)

            bad_code, _bad_out, bad_err = _run_cli(["--repo", str(root), "--recent-minutes", "0"])
            self.assertEqual(bad_code, 2)
            self.assertIn("positive integer", bad_err)

    def test_entry_time_and_depth_caps_preserve_collected_files_and_flag_partial(self) -> None:
        original_budget = safe_diff.ScanBudget
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "many"
            root.mkdir()
            for i in range(5):
                (root / f"f{i}.txt").write_text("x\n", encoding="utf-8")

            # Entry cap preserves the 2 already-scanned files instead of dropping them.
            with mock.patch.object(safe_diff, "ScanBudget", lambda: original_budget(max_entries=2)):
                code, out, err = _run_cli(["--repo", str(root)])
            self.assertEqual(code, 0, err)
            self.assertIn("Scan=PARTIAL", out)
            self.assertIn("entry-cap", out)
            self.assertNotIn("(no scannable files)", out)
            file_rows = [ln for ln in out.splitlines() if ln.startswith("  F ")]
            self.assertEqual(2, len(file_rows), out)

            # Time cap also preserves already-collected files before exiting scan.
            class _TimedOutAfterTwo(original_budget):
                def __init__(self) -> None:
                    super().__init__()
                    self._checks = 0

                def over_time(self) -> bool:
                    self._checks += 1
                    if self._checks > 2:
                        self.hit_time_cap = True
                        return True
                    return False

            with mock.patch.object(safe_diff, "ScanBudget", _TimedOutAfterTwo):
                code_t, out_t, err_t = _run_cli(["--repo", str(root)])
            self.assertEqual(code_t, 0, err_t)
            self.assertIn("Scan=PARTIAL", out_t)
            self.assertIn("time-cap", out_t)
            self.assertNotIn("(no scannable files)", out_t)
            file_rows_t = [ln for ln in out_t.splitlines() if ln.startswith("  F ")]
            self.assertEqual(2, len(file_rows_t), out_t)

        # Git untracked dir truncation also preserves scanned subset + marks directory truncated.
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "git_cap"
            repo.mkdir()
            _init_repo(repo)
            (repo / "seed.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "add", "seed.py")
            _git(repo, "commit", "-m", "init")
            big = repo / "bigdir"
            big.mkdir()
            for i in range(5):
                (big / f"u{i}.py").write_text(f"v = {i}\n", encoding="utf-8")
            with mock.patch.object(safe_diff, "ScanBudget", lambda: original_budget(max_entries=2)):
                code_g, out_g, err_g = _run_cli(["--repo", str(repo), "--stat"])
            self.assertEqual(code_g, 0, err_g)
            self.assertIn("Mode=GIT Scan=PARTIAL", out_g)
            self.assertIn("[SCAN-TRUNCATED]", out_g)
            untracked_files = [ln for ln in out_g.splitlines() if "?? bigdir/u" in ln]
            self.assertEqual(2, len(untracked_files), out_g)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "deep"
            nested = root / "a" / "b" / "c"
            nested.mkdir(parents=True)
            (nested / "leaf.txt").write_text("x\n", encoding="utf-8")
            with mock.patch.object(safe_diff, "ScanBudget", lambda: original_budget(max_depth=1)):
                code2, out2, err2 = _run_cli(["--repo", str(root)])
            self.assertEqual(code2, 0, err2)
            self.assertIn("Scan=PARTIAL", out2)
            self.assertIn("depth-cap", out2)

    def test_symlink_or_windows_junction_is_not_traversed_and_direct_repo_link_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            outside = Path(tmp) / "outside"
            root.mkdir()
            outside.mkdir()
            (outside / "leak.txt").write_text("secret\n", encoding="utf-8")
            link_path = root / "link_dir"

            if not _make_link(link_path, outside):
                self.skipTest("neither Windows junction nor symlink creation permitted")

            (root / "keep.txt").write_text("ok\n", encoding="utf-8")
            code, out, err = _run_cli(["--repo", str(root)])
            self.assertEqual(code, 0, err)
            self.assertIn("Mode=NON-GIT Scan=PARTIAL", out)
            self.assertIn("keep.txt", out)
            self.assertNotIn("leak.txt", out)

            # Passing the junction/symlink directly as --repo (with or without trailing slash) must be refused BEFORE .resolve().
            for direct_arg in (str(link_path), str(link_path) + os.sep):
                code_d, out_d, err_d = _run_cli(["--repo", direct_arg])
                self.assertEqual(code_d, 2, out_d)
                self.assertNotIn("Scan=COMPLETE", out_d)
                self.assertNotIn("leak.txt", out_d)
                self.assertIn("link/offline placeholder", err_d)

            for file in ("link_dir/leak.txt", str(link_path / "leak.txt")):
                code, out, err = _run_cli(["--repo", str(root), "--file", file, "--lines", "1:1"])
                self.assertEqual(2, code, out)
                self.assertIn("Unsafe file path", err)
                self.assertEqual("", out)

            # Direct link pointing to a Git repo is also refused at CLI entry.
            git_target = Path(tmp) / "git_real"
            git_target.mkdir()
            _init_repo(git_target)
            (git_target / "a.py").write_text("x = 1\n", encoding="utf-8")
            git_link = Path(tmp) / "git_link"
            if _make_link(git_link, git_target):
                code_gl, out_gl, err_gl = _run_cli(["--repo", str(git_link)])
                self.assertEqual(code_gl, 2, out_gl)
                self.assertIn("link/offline placeholder", err_gl)


if __name__ == "__main__":
    unittest.main()
