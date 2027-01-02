"""Private source trials should be replayable without a database or signed-in browser."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from daily_news import trial
from daily_news.collection.download import Download
from daily_news.collection.routes import source_row


def feed(keys):
    items = []
    for key in keys:
        date = "<pubDate>Fri, 01 Jan 2027 00:00:00 GMT</pubDate>" if key != "a" else ""
        items.append(f"<item><title>{key}</title><link>https://example.org/{key}</link>{date}</item>")
    return Download(body=('<rss version="2.0"><channel>' + "".join(items) + "</channel></rss>").encode())


class TrialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = self.root / "sample.toml"
        self.registry.write_text('[[sources]]\nid="feed"\nroute="rss"\nurl="https://example.org/rss"\n')
        patcher = patch.object(trial, "ROOT", self.root / "private")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folder = trial.ROOT / "demo"

    def test_two_passes_are_idempotent_and_measure_overlap(self):
        args = ["--trial", "demo", "--config", str(self.registry), "--pass"]
        with patch.object(trial, "download", side_effect=[feed("aabb"), feed("bc")]) as request:
            for number in ("1", "1", "2", "2"):
                trial.main([*args, number])
            self.assertEqual(request.call_count, 2)
        report = json.loads((self.folder / "comparison.json").read_text())["feed"]
        self.assertEqual([report[k] for k in ("shared", "missing", "new")], [1, 1, 1])
        self.assertEqual(report["captures"][0]["issues"]["undated"], 2)
        self.assertEqual(report["captures"][0]["duplicates"], 2)
        self.assertTrue(report["possible_gap"])
        self.assertEqual(set(self.root.iterdir()), {trial.ROOT, self.registry})
        self.registry.write_text(self.registry.read_text() + 'limit=1\n')
        with self.assertRaisesRegex(ValueError, "new trial"):
            trial.run(trial.load_config(self.registry), "demo", 2)

    def test_parser_failure_after_budget_is_still_reported(self):
        def malformed(body, url):
            yield source_row("1", "First", url, published_at="2026-01-01")
            yield source_row("2", "Second", url, published_at="2026-01-02")
            raise ValueError("private response")

        source = dict(trial.load_config(self.registry)["sources"][0], limit=1)
        with patch.dict(trial.ROUTES, rss=malformed), patch.object(trial, "download", return_value=feed("ab")):
            result = trial.capture(source)
        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(result["error"], "ValueError")
        self.assertEqual(trial.compare(result, result)["decision"], "investigate")

    def test_gate_stops_remaining_sources_and_repeated_invocations(self):
        self.registry.write_text('[[sources]]\nid="x"\nroute="x"\nurl="https://x.com/example"\n' + self.registry.read_text())
        config = trial.load_config(self.registry)
        with patch.object(trial.social, "capture", return_value=Download(error="human verification required")) as browser:
            with patch.object(trial, "download") as request:
                for number in (1, 2):
                    with self.assertRaisesRegex(ValueError, "verification"):
                        trial.run(config, "demo", number)
                request.assert_not_called()
                browser.assert_called_once()
        self.assertFalse((self.folder / "comparison.json").exists())

    def test_wrong_author_and_empty_body_are_never_accepted(self):
        source = dict(route="x", url="https://x.com/example", limit=5)
        row = source_row("123", "Title", "https://x.com/other/status/123", details={"author": "other"})
        with patch.object(trial.social, "capture", return_value=Download(body=json.dumps([row]).encode())):
            sample = trial.capture(source)
        result = trial.compare(sample, sample)
        self.assertEqual(result["decision"], "investigate")
        self.assertIn("different author", result["captures"][0]["issues"])
        self.assertIn("no body or primary link", result["captures"][0]["issues"])

    def test_reddit_uses_community_and_preserves_attribution(self):
        source = dict(route="reddit", url="https://www.reddit.com/r/example/new/", limit=5)
        row = source_row("abc", "Report", "https://www.reddit.com/r/Example/comments/abc/report/",
                         "Public report", "2026-01-01", details={"author": "writer"})
        result = trial.inspect_row(source, row)
        self.assertEqual(result["author"], "writer")
        self.assertEqual(result["flags"], [])
        row["url"] = "https://www.reddit.com/r/unrelated/comments/abc/report/"
        self.assertIn("different community or thread", trial.inspect_row(source, row)["flags"])
