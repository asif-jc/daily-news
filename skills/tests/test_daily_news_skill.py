"""Run the daily-news skill's script as a user would, against the installed news-* commands.

Boundary: no feed, database or model is used. The stages have their own tests in tests/.
Set NEWS_BIN to the folder of the commands when they are not on PATH.
"""

# ========================================================================
# IMPORTS & CONFIGURATION
# ========================================================================

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent / "daily-news"
SCRIPT = SKILL / "scripts" / "daily_news_local.py"
NEWS_BIN = os.environ.get("NEWS_BIN") or os.path.dirname(shutil.which("news-collect") or "")
SECRET = "secret-value"


# ========================================================================
# TESTS
# ========================================================================


class SkillTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.workspace = self.root / "my news"

    def run_script(self, *arguments, **settings):
        environment = {name: value for name, value in os.environ.items() if not name.startswith("NEWS_")}
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, arguments)],
            env={**environment, **settings}, capture_output=True, text=True,
        )

    def validate(self, **settings):
        return self.run_script("validate", self.workspace, "--bin", NEWS_BIN, **settings)

    def create(self, ready=True):
        self.assertEqual(self.run_script("setup", self.workspace).returncode, 0)
        if ready:
            (self.workspace / ".env").write_text(
                f"NEWS_DATABASE_URL=postgresql://user:{SECRET}@db.invalid/news\n"
                "NEWS_LLM_BASE_URL=http://model.invalid/v1\nNEWS_LLM_MODEL=model\nNEWS_DEPLOY_PAGES=0\n"
            )

    def assert_only_failure(self, result, check, message):
        failures = [line for line in result.stdout.splitlines() if line.startswith("FAIL")]
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(len(failures), 1, result.stdout)
        self.assertIn(f"FAIL {check}: ", failures[0])
        self.assertIn(message, failures[0])

    def test_setup_is_private_and_never_overwrites(self):
        self.create(ready=False)
        self.assertEqual((self.workspace / ".env").stat().st_mode & 0o777, 0o600)
        (self.workspace / ".local/profile.json").write_text("mine")
        (self.workspace / ".env").unlink()
        result = self.run_script("setup", self.workspace)
        self.assertEqual(result.returncode, 1)
        self.assertEqual((self.workspace / ".local/profile.json").read_text(), "mine")
        self.assertFalse((self.workspace / ".env").exists())

    def test_setup_refuses_files_that_git_would_track(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.assertEqual(self.run_script("setup", self.workspace).returncode, 1)
        self.assertFalse(self.workspace.exists())
        (self.root / ".gitignore").write_text(".env\n.local/\n")
        self.assertEqual(self.run_script("setup", self.workspace).returncode, 0)

    def test_setup_uses_another_region(self):
        region = self.root / "region"
        shutil.copytree(SKILL / "assets/region-ireland", region)
        profile = json.loads((region / "profile.json").read_text())
        (region / "profile.json").write_text(json.dumps({**profile, "id": "chile"}))
        self.assertEqual(self.run_script("setup", self.workspace, "--region", region).returncode, 0)
        self.assertEqual(json.loads((self.workspace / ".local/profile.json").read_text())["id"], "chile")
        (region / "history.json").unlink()
        other = self.root / "other"
        self.assertEqual(self.run_script("setup", other, "--region", region).returncode, 1)
        self.assertFalse(other.exists())

    def test_missing_commands_fail(self):
        self.create()
        result = self.run_script("validate", self.workspace, "--bin", self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("news-collect", result.stdout)

    @unittest.skipUnless(NEWS_BIN, "needs the installed news-* commands")
    def test_validate_accepts_the_example_and_shows_no_secret(self):
        self.create()
        before = sorted(self.workspace.rglob("*"))
        # A server address in the shell must not reach the commands.
        result = self.validate(PGHOSTADDR="127.0.0.1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertEqual(sorted(self.workspace.rglob("*")), before)

    @unittest.skipUnless(NEWS_BIN, "needs the installed news-* commands")
    def test_validate_names_settings_to_fill_in(self):
        self.create(ready=False)
        self.assert_only_failure(self.validate(), "settings", "NEWS_DATABASE_URL, NEWS_LLM_BASE_URL, NEWS_LLM_MODEL")

    @unittest.skipUnless(NEWS_BIN, "needs the installed news-* commands")
    def test_validate_refuses_live_deployment(self):
        self.create()
        self.assert_only_failure(self.validate(NEWS_DEPLOY_PAGES="1"), "settings", "NEWS_DEPLOY_PAGES")

    @unittest.skipUnless(NEWS_BIN, "needs the installed news-* commands")
    def test_validate_finds_each_broken_file(self):
        self.create()
        broken = {
            "region.json": ('{"code":"IE"}', "timezone"),
            "collector.toml": ('[[sources]]\nid = "a"\nroute = "rss"\nurl = "http://example.com/feed"\n', "https"),
            "evidence.toml": ('approved_hosts = ["com"]\n', "full host name"),
            "profile.json": ('{"id": "a"}', "version"),
            "history.json": ('{"stories": [{"event_id": "a"}]}', "title"),
        }
        for name, (text, message) in broken.items():
            with self.subTest(name):
                path = self.workspace / ".local" / name
                good = path.read_text()
                path.write_text(text)
                self.assert_only_failure(self.validate(), name, message)
                path.unlink()
                self.assert_only_failure(self.validate(), name, "No such file")
                path.write_text(good)


# ========================================================================
# PRIMARY EXECUTION
# ========================================================================

if __name__ == "__main__":
    unittest.main()
