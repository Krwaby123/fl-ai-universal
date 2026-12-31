"""Local protocol fixtures only. Shell runs only the bundled Python guard. No clients or real settings."""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import managed_hooks as hooks


class ManagedHooksTest(unittest.TestCase):
    root = Path(__file__).resolve().parent.parent

    def test_protocols_and_windows_paths(self):
        for tool, (rel, event, matcher) in hooks.HOOKS.items():
            with self.subTest(tool=tool):
                if hooks.supported(tool):
                    hooks.probe(self.root, tool)
                else:
                    with self.assertRaisesRegex(ValueError, "外壳"):
                        hooks.probe(self.root, tool)
                out, state = hooks.edit(Path("C:/my tools/中文"), tool, None, None)
                obj = json.loads(out)
                groups = obj[hooks.AGY_KEY if tool == "antigravity" else "hooks"]
                self.assertEqual(matcher, groups[event][0]["matcher"])
                command = groups[event][0]["hooks"][0]["command"]
                self.assertIn('"C:/my tools/中文/scripts/guard_diff_hook.py"', command)
                self.assertIn(f'--protocol {tool}', command)
                self.assertNotIn("中文", state.decode())

    def test_preserves_unrelated_bytes_and_manual_hooks(self):
        for tool in hooks.HOOKS:
            event = hooks.HOOKS[tool][1]
            for value in (None, b"{}\n", b'{\r\n "enabled" : true, "n":1.00\r\n}', b'{"hooks": { }}',
                          b'{"hooks":{"Other":[]}}',
                          ('{"hooks":{"' + event + '": [ ] }}').encode(),
                          ('{"hooks":{"' + event + '":[{"matcher":"X","hooks":[]}]},"other":"中文"}').encode()):
                with self.subTest(tool=tool, value=value):
                    installed = hooks.edit(self.root, tool, value, None)
                    self.assertEqual(installed, hooks.edit(self.root, tool, *installed))
                    self.assertEqual((value, None), hooks.edit(self.root, tool, *installed, remove=True))
                    raw, _ = installed
                    self.assertEqual((raw, None), hooks.edit(self.root, tool, raw, None, remove=True))
                    with self.assertRaisesRegex(ValueError, "手工"):
                        hooks.edit(self.root, tool, raw, None)

    def test_removal_after_user_edits_does_not_revert_settings(self):
        raw, receipt = hooks.edit(self.root, "claude", None, None)
        obj = json.loads(raw)
        obj["language"] = "zh"
        custom = {"matcher": "X", "hooks": [{"type": "command", "command": "my-command"}]}
        obj["hooks"]["PreToolUse"].insert(0, custom)
        changed = json.dumps(obj, indent=2).encode()
        restored, _ = hooks.edit(self.root, "claude", changed, receipt, remove=True)
        self.assertEqual({"hooks": {"PreToolUse": [custom]}, "language": "zh"}, json.loads(restored))

    def test_malformed_settings_and_customizations_are_protected(self):
        for bad in [b'[]', b'', b'{"hooks":1}', b'{"hooks":{"PreToolUse":null}}',
                    b'{"x":0,"x":1}', b'{"x":NaN}', b'{"disableAllHooks":true}', b'\xff']:
            with self.assertRaises(ValueError):
                hooks.edit(self.root, "codex", bad, None)
        raw, record = hooks.edit(self.root, "codex", None, None)
        rewritten = json.loads(raw)
        rewritten["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = "personal-command"
        for remove in (True, False):
            with self.assertRaises(ValueError):
                hooks.edit(self.root, "codex", json.dumps(rewritten).encode(), record, remove=remove)
            for altered in [raw.replace(b"Bash", b"Other"), raw.replace(b"guard_diff_hook", b"mine"), b'{"hooks": []}']:
                with self.assertRaises(ValueError):
                    hooks.edit(self.root, "codex", altered, record, remove=remove)
        with self.assertRaises(ValueError):
            hooks.edit(self.root / "new", "codex", raw, record)
        with self.assertRaises(ValueError):
            hooks.edit(self.root, "codex", raw, b"{}", remove=True)

    def test_shell_metacharacters_and_protocol_failure_stop_install(self):
        for name in ('x$HOME', "x\nfoo", 'k" a', 'x%TEMP%', 'a!b'):
            with self.assertRaises(ValueError):
                hooks.definition(self.root / name, "codex")
        with patch.object(hooks.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "{}"
            with self.assertRaises(ValueError):
                hooks.probe(self.root, "codex")
            command = hooks.definition(self.root, "codex")["hooks"][0]["command"]
            args = run.call_args.args[0]
            if os.name == "nt":
                self.assertIn("-Command", args)
                self.assertTrue(args[-1].startswith(command + "\n"))
            else:
                self.assertEqual(command, args)

    def test_missing_script_fails_open_in_target_shell(self):
        for tool in hooks.HOOKS:
            if hooks.supported(tool):
                with self.subTest(tool=tool):
                    p = hooks._run(self.root / "不存在 missing", tool, {})
                    self.assertEqual(0, p.returncode, p.stderr)
                    self.assertEqual({"decision": "allow"} if tool == "antigravity" else {},
                                     json.loads(p.stdout or "{}"))

    def test_legacy_upgrade_requires_intact_owned_group(self):
        for tool in hooks.HOOKS:
            before = b'{"personal":1.00}'
            original = hooks.definition(self.root, tool, legacy=True)
            with patch.object(hooks, "definition", return_value=original):
                raw, record = hooks.edit(self.root, tool, before, None)
            legacy = json.loads(record)
            legacy.pop("neighbors")
            record = json.dumps(legacy).encode()
            after = hooks.edit(self.root, tool, raw, record)
            self.assertIn(b"runpy.run_path", after[0])
            self.assertEqual((before, None), hooks.edit(self.root, tool, *after, remove=True))
            with self.assertRaises(ValueError):
                hooks.edit(self.root, tool, raw.replace(b"-I", b"-s"), record)
            with self.assertRaises(ValueError):
                hooks.edit(self.root, tool, raw, None)

    def test_deleted_entry_preserves_neighbors(self):
        for tool in hooks.HOOKS:
            event = hooks.HOOKS[tool][1]
            before = json.dumps({"hooks": {event: [{"matcher": "X", "hooks": []}]}}).encode()
            installed = hooks.edit(self.root, tool, before, None)
            self.assertEqual((before, None), hooks.edit(self.root, tool, before, installed[1], remove=True))
            self.assertEqual(installed, hooks.edit(self.root, tool, before, installed[1]))

    @unittest.skipUnless(os.name == "nt", "Codex Windows")
    def test_codex_wrapped_powershell_and_broken_probe(self):
        # Independently reproduce rust-v0.180.0 command_runner.rs around the stored command.
        with tempfile.TemporaryDirectory(prefix="中文 路径 ") as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            file = root / "scripts" / hooks.SCRIPT
            shutil.copyfile(self.root / "scripts" / hooks.SCRIPT, file)
            raw, _ = hooks.edit(root, "codex", None, None)
            command = json.loads(raw)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
            self.assertTrue(command.startswith('& "'))
            wrapped = command + "\nif ($?) { exit 0 }\nif ($LASTEXITCODE) { exit $LASTEXITCODE }\nexit 1"
            hooks.probe(root, "codex")
            with patch.object(hooks, "_command", return_value=command[2:]):
                with self.assertRaises(ValueError):
                    hooks.probe(root, "codex")
            for missing, cmd, decision in [(False, "git diff --stat", None), (False, "git diff", "deny"),
                                           (True, "git diff", None)]:
                if missing:
                    file.unlink()
                payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
                for shell in ("powershell.exe", "pwsh.exe"):
                    if not shutil.which(shell):
                        continue
                    with self.subTest(shell=shell, missing=missing, cmd=cmd):
                        result = subprocess.run([shell, "-NoProfile", "-Command", wrapped],
                                                input=payload.encode(), capture_output=True, timeout=20)
                        self.assertEqual(0, result.returncode, result.stderr)
                        out = json.loads(result.stdout or b"{}")
                        self.assertEqual(decision, out.get("hookSpecificOutput", {}).get("permissionDecision"))

    def test_non_utf8_shell_error_reports_probe_failure(self):
        # Exercise the real subprocess decoder, including Windows reader threads.
        import threading
        prefix = "& " if os.name == "nt" else ""
        command = (f'{prefix}"{sys.executable}" -I -B -c '
                   '"import sys;sys.stderr.buffer.write(bytes([255]));sys.exit(1)"')
        with patch.object(hooks, "_command", return_value=command), patch.object(threading, "excepthook") as error:
            with self.assertRaisesRegex(ValueError, "协议自检失败"):
                hooks.probe(self.root, "codex")
            error.assert_not_called()
