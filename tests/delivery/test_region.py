"""Check a separate installation without leaking regional settings into other tests."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class RegionalReader(unittest.TestCase):
    def test_ireland_workspace(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / ".local"
            config.mkdir()
            (config / "region.json").write_text('{"name":"Ireland","code":"IE","timezone":"Europe/Dublin"}')
            subprocess.run([sys.executable, "-c", """
from daily_news.delivery.reader_labels import section_for
from daily_news.delivery.render import refresh_label
from daily_news.curation.attribution import primary_beat
from daily_news.freshness import HOME_ZONE

assert str(HOME_ZONE) == "Europe/Dublin"
assert section_for({"geography":["IE"]}) == "Ireland"
assert section_for({"geography":["NZ"]}) != "Ireland"
assert primary_beat({}, {"geography":["Ireland"]}, None) == "nz"
assert "1 July 2026, 1:30 am" in refresh_label({"generated_at":"2026-07-01T00:30:00Z"})
"""], cwd=folder, env={k:v for k,v in os.environ.items() if k != "NEWS_TIMEZONE"}, check=True)

    def test_root_icon_matches_packaged_reader(self):
        from daily_news.delivery.render import FAVICON
        self.assertEqual(FAVICON, (Path(__file__).parents[2] / "favicon.svg").read_text().strip())
