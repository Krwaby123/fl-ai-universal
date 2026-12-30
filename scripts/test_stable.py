"""Release isolation, upgrade and rollback use local fixtures only."""
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import setup_project as sp
import stable


class StableTest(unittest.TestCase):
    def test_publish_reverify_and_rollback_without_overwriting_a_release(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
            base = Path(temp).resolve()
            root, home = base / "stable releases", base / "home"
            (home / ".codex").mkdir(parents=True)
            files = {name: (stable.ROOT / name).read_bytes() for name in stable.FILES + stable.TESTS}
            old, new = "a" * 40, "b" * 40
            with mock.patch.object(stable, "snapshot", return_value=(old, files)) as snapshot:
                first = stable.publish(stable.ROOT, root, "release", None)
                self.assertFalse(root.exists())
                with self.assertRaises(ValueError):
                    stable.publish(stable.ROOT, root, "release", new)
                self.assertFalse(root.exists())
                stable.publish(stable.ROOT, root, "release", old)
                self.assertEqual(first, stable.publish(stable.ROOT, root, "release", old))
                sp.setup_global(first, home, tools=["codex"])
                rules = home / ".codex" / "AGENTS.md"
                initial = rules.read_bytes()
                snapshot.return_value = new, files
                with mock.patch.object(Path, "write_bytes", side_effect=OSError("disk full")):
                    with self.assertRaises(OSError):
                        stable.publish(stable.ROOT, root, "release", new)
                self.assertEqual([first], list(root.iterdir()))
                second = stable.publish(stable.ROOT, root, "release", new)
                self.assertEqual(initial, rules.read_bytes())
                for release in (second, first):
                    previous = rules.read_bytes()
                    preview = sp.update_managed(release, home, dry_run=True)
                    self.assertEqual("NEEDS-CONFIRM", preview.status)
                    with self.assertRaisesRegex(ValueError, "SOURCE-CHANGE"):
                        sp.update_managed(release, home, expect_plan=preview.plan_digest)
                    self.assertEqual(previous, rules.read_bytes())
                    sp.update_managed(release, home, expect_plan=preview.plan_digest, confirm_source_change=True)
                    self.assertIn(release.as_posix(), rules.read_text(encoding="utf-8"))
                    self.assertTrue((release / "scripts/guard_diff_hook.py").is_file())
                changed = second / "multi-agent.md"
                changed.write_bytes(b"local edit")
                with self.assertRaises(ValueError):
                    stable.publish(stable.ROOT, root, "release", new)
                self.assertEqual(b"local edit", changed.read_bytes())
                self.assertEqual(files["multi-agent.md"], (first / "multi-agent.md").read_bytes())

                snapshot.return_value = old, files
                cache = first / "scripts/__pycache__"
                cache.mkdir()
                with self.assertRaisesRegex(ValueError, "python -B"):
                    stable.publish(stable.ROOT, root, "release", old)
                self.assertTrue(cache.is_dir())
