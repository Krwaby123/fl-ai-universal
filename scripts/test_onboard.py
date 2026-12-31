"""End-to-end setup in disposable homes. Only the bundled Python guard is run."""
import contextlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import onboard as ob
import setup_project as sp


class OnboardTest(unittest.TestCase):
    def test_dependency_probe_without_any_python(self):
        script = ob.ROOT / "scripts"
        if os.name == "nt":
            shell = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
            check = [shell, "-NoProfile", "-NonInteractive", "-File", str(script / "preflight.ps1")]
        else:
            check = ["/bin/sh", str(script / "preflight.sh")]
        result = subprocess.run(check, env=dict(os.environ, PATH=str(self.home)), cwd=self.home,
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("[GIT=MISSING]", result.stdout)
        self.assertIn("[PYTHON=MISSING]", result.stdout)
        self.assertEqual([], list(self.codex.iterdir()))
        self.assertFalse(self.config.exists())

    @unittest.skipIf(os.name == "nt", "POSIX interpreter selection")
    def test_posix_preflight_python_only_python3_only_and_old_python3(self):
        def check(*, ok):
            result = subprocess.run(["/bin/sh", str(ob.ROOT / "scripts/preflight.sh")],
                                    env=dict(os.environ, PATH=str(self.home)), cwd=self.home,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(0 if ok else 1, result.returncode, result.stderr)
            self.assertIn("[GIT=OK]", result.stdout)
            return result.stdout

        (self.home / "git").symlink_to(shutil.which("git"))
        self.assertIn("[PYTHON=MISSING]", check(ok=False))
        py3 = self.home / "python3"
        py3.symlink_to(sys.executable)
        self.assertIn("[PYTHON=python3]", check(ok=True))
        py3.unlink()
        py3.write_text("#!/bin/sh\necho old\n")
        py3.chmod(0o700)
        self.assertIn("[PYTHON=MISSING]", check(ok=False))
        (self.home / "python").symlink_to(sys.executable)
        self.assertIn("[PYTHON=python]", check(ok=True))
        result = subprocess.run([str(self.home / "python"), "-B", str(ob.ROOT / "scripts/onboard.py"),
                                 "--home", str(self.home), "--tools", "codex", "--dry-run"],
                                env=dict(os.environ, PATH=str(self.home)), capture_output=True, text=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)
        with patch("safe_diff.shutil.which", side_effect=lambda n: str(self.home / n)):
            self.assertEqual("python", sp.python_command())

    def test_discovery_guides_cover_intents_and_exceptions(self):
        for name in ("README.md", "AGENTS.md", "CLAUDE.md", "GEMINI.md"):
            self.assertIn("AI_SETUP.md", (ob.ROOT / name).read_text("utf-8"))
        guide = (ob.ROOT / "AI_SETUP.md").read_text("utf-8")
        cases = {
            "首次使用": ("帮我拉取", "帮我下载", "帮我安装", "clone 下来用用"),
            "不改客户端": ("只下载，别配置", "仅拉代码"),
            "不触发接入": ("怎么安装", "能不能下载", "评审"),
            "不补装": ("已有安装", "下载最新版"),
        }
        for action, examples in cases.items():
            for example in examples:
                self.assertTrue(any(example in line and action in line for line in guide.splitlines()), example)
        self.assertIn("scripts/onboard.py --tools codex --dry-run",
                      (ob.ROOT / "scripts/README.md").read_text("utf-8"))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.codex = self.home / ".codex"
        self.codex.mkdir()
        self.rules = self.codex / "AGENTS.md"
        self.settings = self.codex / "hooks.json"
        self.config = ob.handoff.get_handoff_config_path(self.home)
        # Clearing and restoring the whole Windows environment loses empty Git config values.
        for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "FL_AI_HANDOFF_DIR"):
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ.pop(key))

    def cli(self, *args, tools="codex", status=0):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = ob.main(["--home", str(self.home), "--tools", tools, *args])
        self.assertEqual(status, rc, buf.getvalue())
        return buf.getvalue()

    def digest(self, *args, tools="codex"):
        output = self.cli("--dry-run", *args, tools=tools)
        return re.search(r"PLAN-DIGEST=([0-9a-f]{64})", output)[1]

    def apply(self, *args, tools="codex"):
        token = self.digest(*args, tools=tools)
        return self.cli(*args, "--expect-plan", token, tools=tools)

    def test_fresh_profile_explicit_scope_check_and_uninstall(self):
        self.rules.write_bytes(b"Personal instructions\r\n")
        token = self.digest()
        self.assertEqual([self.codex, self.rules], list(self.home.rglob("*")))
        (self.home / ".claude").mkdir()
        out = self.cli("--expect-plan", token)
        self.assertIn("[CHECK=FILES-OK]", out)
        self.assertIn("[TRUST=CHECK]", out)
        self.assertIn("[PROBE=OK]", out)
        self.assertEqual([], list((self.home / ".claude").iterdir()))
        self.assertTrue(self.settings.is_file())
        rules = self.rules.read_text("utf-8")
        for token in ("multi-agent.md", "handoff.py", "safe_diff.py", "Git 边界", "Personal instructions", "检查生效按工具仓该手册特例"):
            self.assertIn(token, rules)
        root = self.home / ".fl-ai-handoff"
        self.assertEqual(root, ob.handoff.load_handoff_config(self.home))
        (root / "history.md").write_text("keep")
        self.assertIn("[CHECK=FILES-OK]", self.cli("--check"))
        before = self.settings.read_bytes()
        self.apply()
        self.assertEqual(before, self.settings.read_bytes())
        self.assertEqual(1, self.rules.read_text("utf-8").count("fl-ai-universal:start"))
        with self.assertRaisesRegex(ValueError, "onboard.py"):
            sp.remove_global(self.home, dry_run=True)
        self.apply("--remove")
        self.assertEqual(b"Personal instructions\r\n", self.rules.read_bytes())
        self.assertFalse(self.settings.exists())
        self.assertTrue((root / "history.md").is_file())
        self.assertTrue(self.config.is_file())

    def test_all_clients_use_fixtures_and_only_their_own_protocol(self):
        (self.home / ".claude").mkdir()
        (self.home / ".gemini/config").mkdir(parents=True)
        tools = "codex,claude,gemini,antigravity"
        result = self.apply(tools=tools)
        self.assertEqual(3 if os.name == "nt" else 4, result.count("[PROBE=OK]"))
        self.assertIn("[SHARED]", result)
        for tool, spec in sp.GLOBAL_TOOL_SPECS.items():
            self.assertTrue((self.home / spec.rules_rel_path).is_file())
            hook = self.home / ob.hooks.HOOKS[tool][0]
            if os.name == "nt" and tool == "claude":
                self.assertIn("[HOOK=SKIPPED]", result)
                self.assertFalse(hook.exists())
                continue
            self.assertIn("--protocol " + tool, hook.read_text("utf-8"))
        self.apply("--remove-hooks", tools="codex")
        self.assertTrue(self.rules.is_file())
        self.assertFalse(self.settings.exists())
        self.apply("--remove", tools=tools)
        for tool, spec in sp.GLOBAL_TOOL_SPECS.items():
            self.assertFalse((self.home / spec.rules_rel_path).exists())
            self.assertFalse((self.home / ob.hooks.HOOKS[tool][0]).exists())

    def test_config_is_preserved_and_options_dont_install_skipped_parts(self):
        self.assertIn("PENDING", self.cli("--check", status=1))
        self.apply("--no-hook", "--no-handoff")
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.config.exists())
        self.assertNotIn("handoff.py", self.rules.read_text("utf-8"))
        custom = self.home / "my handoff"
        sp.configure_handoff_standalone(ob.ROOT, self.home, handoff_dir=str(custom))
        keep = self.config.read_bytes()
        self.apply()
        self.assertEqual(keep, self.config.read_bytes())
        self.assertIn(custom.as_posix(), self.rules.read_text("utf-8"))
        self.assertFalse((self.home / ".fl-ai-handoff").exists())

    def test_override_custom_profiles_and_missing_clients_stop_before_writes(self):
        self.assertIn("未找到", self.cli("--dry-run", tools="codex,claude", status=2))
        self.assertIn("明确", self.cli("--dry-run", tools="auto", status=2))
        for env, tool in (("CODEX_HOME", "codex"), ("CLAUDE_CONFIG_DIR", "claude"), ("GEMINI_CLI_HOME", "gemini")):
            os.environ[env] = str(self.home / "custom")
            try:
                self.assertIn(env, self.cli("--dry-run", tools=tool, status=2))
            finally:
                del os.environ[env]
        (self.codex / "AGENTS.override.md").write_text("override")
        self.assertIn("override", self.cli("--dry-run", status=2))
        self.assertFalse(self.rules.exists())
        self.assertFalse(self.settings.exists())
        self.assertFalse(self.config.exists())

    def test_stale_plan_or_protocol_failure_protects_entire_install(self):
        token = self.digest()
        self.settings.write_bytes(b'{"keep": 1}\r\n')
        self.assertIn("PLAN-STALE", self.cli("--expect-plan", token, status=2))
        token = self.digest()
        self.assertIn("PLAN-STALE", self.cli("--expect-plan", token, "--no-hook", status=2))
        with patch.object(ob.hooks, "probe", side_effect=ValueError("probe failed")):
            self.assertIn("probe failed", self.cli("--expect-plan", token, status=2))
        self.assertFalse(self.rules.exists())
        self.assertFalse(self.config.exists())
        self.assertEqual(b'{"keep": 1}\r\n', self.settings.read_bytes())
        self.apply()
        token = self.digest("--remove")
        self.rules.write_bytes(b"new personal text\n" + self.rules.read_bytes())
        self.assertIn("PLAN-STALE", self.cli("--remove", "--expect-plan", token, status=2))
        self.assertTrue(self.settings.is_file())

    def test_edit_during_probe_stops_before_writes(self):
        token = self.digest()
        with patch.object(ob.hooks, "probe", side_effect=lambda *_: self.settings.write_bytes(b'{"late":1}')):
            self.assertIn("[PLAN-STALE]", self.cli("--expect-plan", token, status=2))
        self.assertEqual(b'{"late":1}', self.settings.read_bytes())
        self.assertFalse(self.rules.exists())
        self.assertFalse(self.config.exists())

    def test_failed_receipt_does_not_strand_an_unowned_hook(self):
        self.settings.write_bytes(b'{"personal":true}\n')
        token = self.digest()
        write = sp._atomic_write_bytes

        def fail_record(path, data):
            if path == self.home / sp.hook_record("codex"):
                raise OSError("simulated failure")
            write(path, data)

        with patch.object(sp, "_atomic_write_bytes", side_effect=fail_record):
            out = self.cli("--expect-plan", token, status=2)
        self.assertIn("[RESTORED]", out)
        self.assertIn("[PARTIAL]", out)
        self.assertEqual(b'{"personal":true}\n', self.settings.read_bytes())
        self.assertTrue(self.rules.is_file())
        self.apply()

    def test_conflict_or_edited_hook_never_overwritten(self):
        self.settings.write_text('{"hooks": []}')
        self.assertIn("保留", self.cli("--dry-run", status=2))
        self.assertFalse(self.rules.exists())
        self.settings.write_text('{}')
        self.apply()
        original = self.rules.read_bytes()
        self.rules.write_bytes(original.replace(b"safe_diff.py", b"mine.py"))
        self.assertIn("USER-MODIFIED", self.cli("--dry-run", status=2))
        self.rules.write_bytes(original + original)
        self.assertIn("MULTI-BLOCK", self.cli("--dry-run", status=2))
        self.rules.write_bytes(original)
        changed = self.settings.read_bytes().replace(b"Bash", b"Other")
        self.settings.write_bytes(changed)
        self.assertIn("保留", self.cli("--dry-run", "--remove", status=2))
        self.assertEqual(changed, self.settings.read_bytes())
        self.assertEqual(original, self.rules.read_bytes())

    def test_existing_inline_hook_and_link_are_not_silently_modified(self):
        inline = self.codex / "config.toml"
        inline.write_text("[features]\nhooks = false\n")
        self.assertIn("已关闭", self.cli("--dry-run", status=2))
        self.digest("--no-hook")
        inline.write_text('[[hooks.PreToolUse.hooks]]\ncommand="python guard_diff_hook.py"')
        self.assertIn("config.toml", self.cli("--dry-run", status=2))
        inline.write_text("")
        outside = self.home / "outside"
        outside.write_text("{}")
        try:
            self.settings.symlink_to(outside)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.cli("--dry-run", status=2)
        self.assertEqual("{}", outside.read_text())

    def test_python3_rule_refresh_does_not_switch_source(self):
        with patch.object(sp, "python_command", return_value="python"):
            sp.setup_global(ob.ROOT, self.home)
        with patch.object(sp, "python_command", return_value="python3"):
            self.apply()
            text = self.rules.read_text("utf-8")
            self.assertEqual(2, text.count("python3 -X utf8 "))
            self.assertIn("[CHECK=FILES-OK]", self.cli("--check"))
        with patch.object(sp, "python_command", return_value="python"):
            self.assertEqual("CLEAN", sp.update_managed(ob.ROOT, self.home, dry_run=True).status)

    def test_missing_entry_repair_and_cleanup(self):
        record = self.home / sp.hook_record("codex")
        self.apply()
        self.settings.unlink()
        self.assertIn("HOOK=CHANGE", self.cli("--dry-run"))
        self.assertIn("PENDING", self.cli("--check", status=1))
        self.apply()
        self.assertTrue(self.settings.exists())
        self.settings.unlink()
        self.assertIn("HOOK=ABSENT", self.cli("--remove-hooks", "--dry-run"))
        self.apply("--remove-hooks")
        self.assertFalse(record.exists())
        self.assertTrue(self.rules.exists())
        self.apply()
        self.settings.unlink()
        self.apply("--remove")
        self.assertFalse(record.exists())
        self.assertFalse(self.rules.exists())

    def test_missing_client_cleanup_in_both_uninstallers(self):
        record = self.home / sp.hook_record("codex")
        self.apply()
        shutil.rmtree(self.codex)
        self.apply("--remove")
        self.assertFalse(record.exists())
        self.assertFalse(self.codex.exists())
        self.codex.mkdir()
        (self.home / ".gemini").mkdir()
        self.apply(tools="codex,gemini")
        (self.home / ".gemini/settings.json").unlink()
        shutil.rmtree(self.codex)
        sp.remove_global(self.home, dry_run=True)
        self.assertTrue(record.exists())
        sp.remove_global(self.home)
        self.assertFalse((self.home / sp.hook_record("gemini")).exists())
        self.assertFalse(record.exists())
        self.assertFalse(self.codex.exists())

    def test_location_and_preview(self):
        out = self.cli("--dry-run")
        for name in ("首发支持 Codex", "实验支持", "/hooks", "Review hooks", "Settings > Hooks",
                     "1 hook", "Trust all and continue", "来源不明先停下", "[HOOK-COMMAND]", "guard_diff_hook.py"):
            self.assertIn(name, out)
        with patch.object(ob, "ROOT", self.home / "tools"):
            self.assertIn("临时目录", self.cli("--dry-run", status=2))
            (self.home / ".git").write_text("gitdir: elsewhere")
            self.assertIn("其他 Git 仓", self.cli("--dry-run", status=2))
        self.assertFalse(self.config.exists())

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell")
    def test_windowsapps_python(self):
        alias = self.home / "WindowsApps"
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(Path(sys.executable).parent)],
                       capture_output=True, check=True)
        self.addCleanup(os.rmdir, alias)
        ps = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
        env = dict(os.environ, PATH=str(alias))
        result = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-File", str(ob.ROOT / "scripts/preflight.ps1")],
                                env=env, capture_output=True, text=True, timeout=20)
        self.assertIn("[PYTHON=python]", result.stdout, result.stderr)
        self.assertIn("[PYTHON=python] ready", self.inline_check(alias))

    def inline_check(self, directory):
        docs = (ob.ROOT / "scripts/README.md").read_text("utf8")
        check = docs.split("```powershell\n", 1)[1].split("\n```", 1)[0]
        script = (ob.ROOT / "scripts/preflight.ps1").read_text("utf8")
        self.assertIn(check.split("\n", 1)[1], script)
        env = dict(os.environ, PATH=os.pathsep.join([str(directory), str(Path(shutil.which("git")).parent)]))
        ps = shutil.which("powershell.exe")
        result = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Restricted",
                                 "-Command", check], env=env, capture_output=True, timeout=25)
        self.assertIn(b"git version", result.stdout, result.stderr)
        return result.stdout.decode("utf-8")

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell")
    def test_restricted_policy_rejects_placeholder(self):
        stub = self.home / "WindowsApps"
        stub.mkdir()
        (stub / "python.exe").write_bytes(b"")
        self.assertIn("[PYTHON=MISSING]", self.inline_check(stub))

    @unittest.skipUnless(os.name == "nt", "Windows shell selection")
    def test_windows_existing_claude_hook_requires_detach(self):
        (self.home / ".claude").mkdir()
        settings = self.home / ".claude/settings.json"
        entry, state = ob.hooks.edit(ob.ROOT, "claude", None, None)
        settings.write_bytes(entry)
        record = self.home / sp.hook_record("claude")
        record.parent.mkdir(parents=True)
        record.write_bytes(state)
        self.assertIn("--remove-hooks", self.cli("--dry-run", tools="claude", status=2))
        self.apply("--remove-hooks", tools="claude")
        self.assertFalse(settings.exists())
        self.assertIn("HOOK=SKIPPED", self.cli("--dry-run", tools="claude"))

    def test_unknown_same_matcher_kept_on_full_removal(self):
        for standalone in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                (home / ".codex").mkdir()
                plan = ob.preview(home, ["codex"], "install")
                ob._apply(home, plan)
                settings = home / ".codex/hooks.json"
                record = home / sp.hook_record("codex")
                original = record.read_bytes()
                other = b'{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"command":"other"}]}]}}'
                settings.write_bytes(other)
                with self.assertRaises(ob.hooks.AmbiguousHook):
                    ob.preview(home, ["codex"], "remove-hooks")
                if standalone:
                    actions, _ = sp.remove_global(home)
                else:
                    plan = ob.preview(home, ["codex"], "remove")
                    actions = plan.actions
                    ob._apply(home, plan)
                self.assertTrue(any("可能仍生效" in action.detail for action in actions))
                self.assertFalse((home / ".codex/AGENTS.md").exists())
                self.assertEqual(original, record.read_bytes())
                with self.assertRaises(ob.hooks.AmbiguousHook) as caught:
                    ob.preview(home, ["codex"], "install")
                for part in (str(settings), str(record), "--no-hook"):
                    self.assertIn(part, str(caught.exception))
                alternative = ob.preview(home, ["codex"], "install", guard=False)
                self.assertNotIn(settings, alternative.writes)
                self.assertNotIn(record, alternative.writes)
                self.assertEqual(other, settings.read_bytes())

    def test_first_use_and_live_check_contract(self):
        readme = (ob.ROOT / "README.md").read_text("utf8")
        guide = (ob.ROOT / "AI_SETUP.md").read_text("utf8")
        scripts = (ob.ROOT / "scripts/README.md").read_text("utf8")
        start = readme.split("## 遇到问题", 1)[0]
        self.assertEqual(["1", "2", "3"], re.findall(r"(?m)^([0-9])\. ", start))
        self.assertIn("帮我拉取 https://github.com/Krwaby123/fl-ai-universal", start)
        self.assertIn("检查 fl-ai-universal 是否生效", start)
        self.assertIn("检查 fl-ai-universal 是否生效", guide.split("## 一、", 1)[0])
        check = guide.split("### 检查是否生效", 1)[1].split("### B.", 1)[0]
        last = -1
        for marker in ("自动加载", "onboard.py --tools codex --check", "唯一例外",
                       "git rev-parse --show-toplevel", "git status --porcelain", "工作区不干净",
                       "`git diff`", "blocked", "正常返回且无输出", "模型自己拒绝"):
            pos = check.index(marker)
            self.assertGreater(pos, last)
            last = pos
        trust = scripts.split("### 信任 Hook", 1)[1].split("### 按需卸载", 1)[0]
        for marker in ("Hooks need review", "1 hook", "Trust all and continue", "先停下核对",
                       "命令行备用", "/hooks", "桌面版（界面未实测）", "Settings > Hooks"):
            self.assertIn(marker, trust)
