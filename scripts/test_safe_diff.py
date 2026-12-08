#!/usr/bin/env python3
"""Unit tests for scripts/safe_diff.py using isolated temporary Git repositories."""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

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


class SafeDiffTests(unittest.TestCase):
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
            self.assertIn("1: def add(a, b):", out)

            # Strictly read-only: staging area must remain untouched.
            staged = _git(repo, "diff", "--cached", "--name-only").stdout.strip()
            self.assertEqual(staged, "")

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

    def test_java_whitespace_only_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            java_file = repo / "Demo.java"
            java_file.write_text(
                "public class Demo {\n"
                "    int run() {\n"
                "        return 1;\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            _git(repo, "add", "Demo.java")
            _git(repo, "commit", "-m", "init")

            # Whitespace-only reformat in brace language.
            java_file.write_text(
                "public class Demo {\n"
                "      int run() {\n"
                "            return 1;\n"
                "      }\n"
                "}\n",
                encoding="utf-8",
            )

            code, out, err = _run_cli(["--repo", str(repo)])
            self.assertEqual(code, 0, err)
            self.assertIn("Demo.java", out)
            self.assertIn("WHITESPACE-ONLY", out)
            self.assertNotIn("return 1;", out)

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
            # Oversized untracked dir should collapse
            spam_dir = repo / "spam_assets"
            spam_dir.mkdir()
            for idx in range(35):
                (spam_dir / f"item_{idx:02d}.txt").write_text("hi\n", encoding="utf-8")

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


if __name__ == "__main__":
    unittest.main()
