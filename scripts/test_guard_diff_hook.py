#!/usr/bin/env python3
"""Unit tests for scripts/guard_diff_hook.py."""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
HOOK_SCRIPT = SCRIPTS_DIR / "guard_diff_hook.py"

sys.path.insert(0, str(SCRIPTS_DIR))
import guard_diff_hook as hook  # noqa: E402


def _run_hook(args: list[str], stdin_text: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(HOOK_SCRIPT), *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )


class CommandInspectionTests(unittest.TestCase):
    def test_blocks_raw_and_range_git_diff(self) -> None:
        blocked = [
            "git diff",
            "git.exe diff --cached",
            "git -c color.ui=false diff",
            'git -C "D:\\My Repo" diff',
            "git --no-pager diff HEAD",
            "git diff HEAD~1",
            "git diff main..HEAD",
            "git diff HEAD~2 HEAD",
            "git diff --exit-code",
            "git diff --exit-code 3eea59b 0154da9",
            "git diff HEAD~50 -- src",
            "git diff || head -50",
            "git diff | head -n -50",
            "git diff | head -50 && git diff",
            "(git diff)",
            "time git diff",
            "git show HEAD",
            "git -C repo show",
            "git show -p --stat HEAD",
            "git log -p",
            "git log --patch --stat",
            "git log -U3",
            "cat <<'EOF'\ngit diff\nEOF\ngit log -p",
            "git diff | wc -l",
            "git status && git diff",
            "git status\ngit diff",
            "git status\r\ngit diff --cached",
            "echo ok; git diff --staged",
            "GIT_PAGER=cat git diff",
            "GIT_OPTIONAL_LOCKS=0 git diff --cached",
            "LC_ALL=C git -C other diff HEAD",
            "A=1 B=2 git diff",
            "git diff # check what's changed",
            "git diff # use --stat",
            "echo ok # comment\ngit diff",
            '& "C:\\Program Files\\Git\\cmd\\git.exe" diff',
            "&git.exe diff",
            '&"C:\\Program Files\\Git\\cmd\\git.exe" diff',
        ]
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(hook.inspect_command(cmd), f"Expected block: {cmd}")

    def test_patch_veto_overrides_summary_flags(self) -> None:
        blocked = [
            "git diff --stat -p",
            "git diff -p --raw",
            "git diff --stat --binary",
            "git diff --stat -U3",
            "git diff --stat -U 3",
            "git diff --stat --unified=5",
            "git diff --stat --patch-with-stat",
            "git diff --raw --patch-with-raw",
            "git diff --name-only --word-diff",
            "git diff --stat -c",
            "git diff --stat --cc",
            "git diff --quiet --no-quiet",
            "git diff --cached --stat -p",
            "git diff --cached -- .",
        ]
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(hook.inspect_command(cmd), f"Expected patch-veto block: {cmd}")

    def test_allows_safe_summary_flags_and_non_diff_commands(self) -> None:
        allowed = [
            "git diff --quiet",
            "git diff --stat",
            "git diff --stat=120",
            "git diff --numstat",
            "git diff --shortstat",
            "git diff --name-only",
            "git diff --name-status",
            "git diff --summary",
            "git diff --check",
            "git diff --dirstat",
            "git diff --raw",
            "git diff --cached --stat",
            "git -c color.ui=false diff --stat",
            "git --git-dir /tmp/repo.git diff --stat",
            "git diff --cached -- src/main.py",
            "git -C repo --no-pager diff --name-only HEAD~1",
            "git status",
            "git log -n 5 --oneline",
            "git log --stat",
            "git log -p -- src/foo.py",
            "git show --no-patch HEAD",
            "git show -s --format=%H HEAD",
            "git show --stat",
            "git show HEAD:src/main.py",
            "git diff src/foo.py",
            "git diff HEAD~1 src/foo.py",
            "git diff HEAD~50 -- src/foo.py",
            "git diff | head -50",
            "git diff | head -n 50",
            "cat <<'EOF'\ngit diff\nEOF",
            "cat <<-EOF\r\n\tgit diff\r\n\tEOF\r\n",
            'echo "(git diff)"',
            'echo "git diff"',
            "echo ok # foo; git diff",
            "FOO=1 echo git diff",
            'git commit -m "fix git diff"',
            'python -X utf8 scripts/safe_diff.py --repo .',
        ]
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertIsNone(hook.inspect_command(cmd), f"Expected allow: {cmd}")

    def test_double_dash_pathspec_and_option_boundary(self) -> None:
        # Allowed: explicit non-broad paths after `--` (documented exception).
        self.assertIsNone(hook.inspect_command("git diff -- src/main.py"))
        self.assertIsNone(hook.inspect_command("git diff -- ./src/main.py"))
        self.assertIsNone(hook.inspect_command("git diff -- a/b/../c.py"))
        self.assertIsNone(hook.inspect_command("git diff -- file#1.txt"))
        self.assertIsNone(hook.inspect_command("git diff HEAD~1 -- AGENTS.md"))
        self.assertIsNone(hook.inspect_command("git diff -- scripts"))
        self.assertIsNone(hook.inspect_command("git diff --stat -- ."))

        # Blocked: broad/normalized/glob pathspecs after `--`, empty `--`, or summary flag name AFTER `--`.
        broad_cmds = [
            "git diff --",
            "git diff -- .",
            "git diff -- ./",
            "git diff -- ./.",
            "git diff -- ././",
            "git diff -- .\\.",
            "git diff -- scripts/..",
            "git diff -- a/b/../..",
            "git diff -- ..",
            "git diff -- ../other",
            "git diff -- /",
            "git diff -- //",
            "git diff -- *",
            "git diff -- '?????????'",
            "git diff -- [ab].py",
            "git diff -- :/",
            "git diff -- :(exclude)package-lock.json",
            "git diff -- . --stat",
            "git diff --stat -p -- .",
        ]
        for cmd in broad_cmds:
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(hook.inspect_command(cmd), f"Expected broad pathspec block: {cmd}")

    def test_deny_reasons_preserve_original_diff_semantics(self) -> None:
        self.assertNotIn("--base HEAD~1..", hook.inspect_command("git diff HEAD~1 Makefile") or "")
        staged = hook.inspect_command("git diff --cached")
        self.assertIsNotNone(staged)
        self.assertIn("git diff --cached --stat", staged or "")

        staged_repo_ref = hook.inspect_command("git -C other diff --cached HEAD~1")
        self.assertIsNotNone(staged_repo_ref)
        self.assertIn("git -C other diff --cached --stat HEAD~1", staged_repo_ref or "")

        ranged = hook.inspect_command("git diff main..HEAD")
        self.assertIsNotNone(ranged)
        self.assertIn("--base main..HEAD", ranged or "")

        two_refs = hook.inspect_command("git diff 3eea59b 0154da9")
        self.assertIsNotNone(two_refs)
        self.assertIn("--base 3eea59b..0154da9", two_refs or "")

        other_repo = hook.inspect_command('git -C "D:\\My Repo" diff')
        self.assertIsNotNone(other_repo)
        self.assertIn('--repo "D:\\My Repo"', other_repo or "")


class ProtocolTests(unittest.TestCase):
    def test_antigravity_protocol_allow_and_deny(self) -> None:
        deny_payload = json.dumps({
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git diff"}},
        })
        res = _run_hook(["--protocol", "antigravity"], deny_payload)
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertEqual(data.get("decision"), "deny")
        self.assertTrue(data.get("reason"))

        allow_payload = json.dumps({
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "run_command", "args": {"CommandLine": "git diff --stat"}},
        })
        res_ok = _run_hook(["--protocol", "antigravity"], allow_payload)
        self.assertEqual(res_ok.returncode, 0)
        self.assertEqual(json.loads(res_ok.stdout), {"decision": "allow"})

        other_tool = json.dumps({
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "read_file", "args": {"CommandLine": "git diff"}},
        })
        res_other = _run_hook(["--protocol", "antigravity"], other_tool)
        self.assertEqual(res_other.returncode, 0)
        self.assertEqual(json.loads(res_other.stdout), {"decision": "allow"})

    def test_claude_protocol_bash_and_windows_powershell(self) -> None:
        for tool_name in ("Bash", "PowerShell"):
            with self.subTest(tool_name=tool_name):
                payload = json.dumps({
                    "hook_event_name": "PreToolUse",
                    "tool_name": tool_name,
                    "tool_input": {"command": "git diff"},
                })
                res = _run_hook(["--protocol", "claude"], payload)
                self.assertEqual(res.returncode, 2)
                self.assertEqual(res.stdout, "")
                self.assertIn("safe_diff.py", res.stderr)

        ok_payload = json.dumps({
            "hook_event_name": "PreToolUse",
            "tool_name": "PowerShell",
            "tool_input": {"command": "git diff --stat"},
        })
        res_ok = _run_hook(["--protocol", "claude"], ok_payload)
        self.assertEqual(res_ok.returncode, 0)
        self.assertEqual(res_ok.stdout, "")
        self.assertEqual(res_ok.stderr, "")

        non_shell = json.dumps({
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"command": "git diff"},
        })
        self.assertEqual(_run_hook(["--protocol", "claude"], non_shell).returncode, 0)

    def test_codex_protocol_strict_three_field_schema(self) -> None:
        payload = json.dumps({
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git diff"},
        })
        res = _run_hook(["--protocol", "codex"], payload)
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertEqual(set(data.keys()), {"hookSpecificOutput"})
        inner = data["hookSpecificOutput"]
        self.assertEqual(
            set(inner.keys()),
            {"hookEventName", "permissionDecision", "permissionDecisionReason"},
        )
        self.assertEqual(inner["hookEventName"], "PreToolUse")
        self.assertEqual(inner["permissionDecision"], "deny")
        self.assertTrue(inner["permissionDecisionReason"])

        ok_payload = json.dumps({
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git status"},
        })
        res_ok = _run_hook(["--protocol", "codex"], ok_payload)
        self.assertEqual(res_ok.returncode, 0)
        self.assertEqual(res_ok.stdout, "")

        non_shell = json.dumps({
            "hook_event_name": "PreToolUse",
            "tool_name": "Read",
            "tool_input": {"command": "git diff"},
        })
        res_other = _run_hook(["--protocol", "codex"], non_shell)
        self.assertEqual(res_other.returncode, 0)
        self.assertEqual(res_other.stdout, "")

    def test_gemini_cli_protocol_no_continue_false(self) -> None:
        payload = json.dumps({
            "hook_event_name": "BeforeTool",
            "tool_name": "run_shell_command",
            "tool_input": {"command": "git diff"},
        })
        res = _run_hook(["--protocol", "gemini"], payload)
        self.assertEqual(res.returncode, 0)
        data = json.loads(res.stdout)
        self.assertEqual(set(data.keys()), {"decision", "reason"})
        self.assertEqual(data["decision"], "deny")
        self.assertNotIn("continue", data)

        ok_payload = json.dumps({
            "hook_event_name": "BeforeTool",
            "tool_name": "run_shell_command",
            "tool_input": {"command": "git diff --name-only"},
        })
        res_ok = _run_hook(["--protocol", "gemini"], ok_payload)
        self.assertEqual(res_ok.returncode, 0)
        self.assertEqual(json.loads(res_ok.stdout), {})

        non_shell = json.dumps({
            "hook_event_name": "BeforeTool",
            "tool_name": "read_file",
            "tool_input": {"command": "git diff"},
        })
        res_other = _run_hook(["--protocol", "gemini"], non_shell)
        self.assertEqual(res_other.returncode, 0)
        self.assertEqual(json.loads(res_other.stdout), {})

    def test_cli_check_mode_and_stdin_fallback(self) -> None:
        res_deny = _run_hook(["--check", "git diff"])
        self.assertEqual(res_deny.returncode, 2)
        self.assertIn("safe_diff.py", res_deny.stderr)

        res_allow = _run_hook(["--check", "git diff --stat"])
        self.assertEqual(res_allow.returncode, 0)

        res_stdin = _run_hook(["--protocol", "cli"], json.dumps({"command": "git diff"}))
        self.assertEqual(res_stdin.returncode, 2)


class FailOpenAndLifecycleTests(unittest.TestCase):
    def test_invalid_cli_args_and_malformed_inputs_never_exit_2(self) -> None:
        cases = [
            (["--unknown-flag"], ""),
            (["--protocol", "invalid-proto"], ""),
            (["--protocol", "auto"], ""),  # removed intentionally
            ([], ""),
            (["--protocol", "claude"], "{not json"),
            (["--protocol", "claude"], "[]"),
            (["--protocol", "claude"], json.dumps({"tool_name": "Bash", "tool_input": {"command": 'git diff "unclosed'}})),
            (["--protocol", "codex"], "{broken"),
            (["--protocol", "antigravity"], "{broken"),
            (["--protocol", "gemini"], "{broken"),
        ]
        for args, stdin_text in cases:
            with self.subTest(args=args, stdin=stdin_text):
                res = _run_hook(args, stdin_text)
                self.assertEqual(res.returncode, 0, f"Must fail-open with exit 0: {args} -> {res.stderr}")

        # Antigravity & Gemini still return valid allow JSON on malformed stdin.
        res_agy = _run_hook(["--protocol", "antigravity"], "{broken")
        self.assertEqual(json.loads(res_agy.stdout), {"decision": "allow"})
        res_gem = _run_hook(["--protocol", "gemini"], "{broken")
        self.assertEqual(json.loads(res_gem.stdout), {})

    def test_missing_script_path_demonstrates_python_exit_2_risk(self) -> None:
        # Verifies why docs must require unregistering hooks before deleting/moving the repo.
        missing = SCRIPTS_DIR / "_nonexistent_guard_diff_hook.py"
        res = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(missing), "--protocol", "claude"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(res.returncode, 2)

    def test_hook_script_stays_within_250_line_budget(self) -> None:
        line_count = len(HOOK_SCRIPT.read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(line_count, 250, f"guard_diff_hook.py exceeded 250 lines: {line_count}")


if __name__ == "__main__":
    unittest.main()
