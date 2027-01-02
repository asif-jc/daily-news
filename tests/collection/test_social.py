"""Public samples become attributed private evidence, even with a partial listing."""

import json
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from daily_news import collect, retrieve
from daily_news.collection import config, social


class Samples(unittest.TestCase):
    def test_signed_x_extraction_preserves_bounded_outbound_links_in_evidence(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Install the social extra to exercise Chromium")
        reader = Path(__file__).resolve().parents[2] / "deploy/02-browser/extension/reader.js"
        script = reader.read_text().split("const wait =", 1)[0]
        target = "https://example.org/full-path?a=1&b=2"
        with sync_playwright() as api:
            if not Path(api.chromium.executable_path).exists():
                self.skipTest("Install Chromium to exercise the extension")
            browser = api.chromium.launch(channel="chromium")
            page = browser.new_page()
            page.set_content(f"""
                <div data-testid="AppTabBar_Profile_Link"></div>
                <article><a href="/example/status/2138085313545457866"><time></time></a>
                <p data-testid="tweetText">Read <a href="{target}">example.org/…</a></p>
                <a href="{target}"></a><a href="https://user@example.org/"></a>
                <a href="https://example.org/{'a' * 2048}"></a>
                <article><a href="https://example.org/quote"></a></article>
                {''.join(f'<a href="https://example.org/{n}"></a>' for n in range(10))}
                </article>""")
            html = page.evaluate("() => {" + script + "return extract(location.href, 'x'); }")
            browser.close()
        row, = social.x_posts(social.BeautifulSoup(html, "html.parser"), "example")
        self.assertEqual(row["text"], "Read example.org/…")
        self.assertEqual(row["details"]["links"], [target] + [f"https://example.org/{n}" for n in range(7)])
        self.assertIn(target, retrieve._direct_record(row, "x", None, {}))

    def test_signed_queue_deduplicates_and_filters_other_accounts(self):
        source = dict(route="x", url="https://x.com/example", limit=10)
        card = '<article><a href="/example/status/2138085313545457866"></a><p data-testid="tweetText">News</p></article>'
        with TemporaryDirectory() as folder, patch.dict("os.environ", NEWS_BROWSER_QUEUE=folder):
            queue = Path(folder)

            def reply(_):
                request, = queue.glob("*.request")
                self.assertEqual(json.loads(request.read_bytes())["url"], source["url"])
                html = card * 2 + card.replace("example", "other")
                request.with_suffix(".result").write_text(json.dumps({"id": request.stem, "html": html}))

            with patch.object(social.time, "sleep", reply):
                row, = json.loads(social.capture(source).body)
            self.assertEqual(row["text"], "News")
            self.assertEqual(list(queue.iterdir()), [])
            with self.assertRaises(TimeoutError):
                social.read_listing(queue, source["url"], timeout=0)
            self.assertEqual(list(queue.iterdir()), [])

    def test_signed_gate_does_not_fall_back_to_anonymous(self):
        with patch.dict("os.environ", NEWS_BROWSER_QUEUE="queue"), patch.object(social, "read_listing", return_value=None):
            result = social.capture(dict(route="reddit", url="https://www.reddit.com/r/example/new/", limit=1))
            self.assertIn("sign-in", result.error)

    def test_each_entry_point_imports_in_a_fresh_process(self):
        for module in ("collection.config", "collection.download", "collection.social", "retrieve", "collect"):
            with self.subTest(module=module):
                subprocess.run([sys.executable, "-c", f"import daily_news.{module}"], check=True)

    def test_http_retries_use_collector_policy(self):
        for status, temporary in [(429, True), (503, True), (403, False), (404, False)]:
            with self.subTest(status=status):
                page = Mock()
                page.goto.return_value.status = status
                page.goto.return_value.headers = {"retry-after": "7"}
                response = social.sample(page, "x", "https://x.com/example", 5)
                self.assertEqual(response.temporary, temporary)
                self.assertEqual(response.wait_seconds(1), 7)
                page.goto.assert_called_once()

    def test_overlapping_cards_without_time(self):
        page = Mock()
        page.goto.return_value.status = 200
        page.title.return_value = "Account"
        card = '<article><a href="/example/status/2138085313545457866">Dec 30</a>Report<article>Quote</article></article>'
        page.content.side_effect = [card, card * 2, card.replace("example", "other"), card]
        result = social.sample(page, "x", "https://x.com/example", 10)
        row, = json.loads(result.body)
        self.assertEqual(row["text"], "Report")
        self.assertTrue(row["published_at"].startswith("2026-12-30T01:30:37"))
        run = dict(window_start=datetime(2026, 12, 30, tzinfo=timezone.utc),
                   window_end=datetime(2026, 12, 31, tzinfo=timezone.utc))
        item = collect._observe(row, run, "sample")
        observation = {**item, **item["record"], "position": 1, "source_id": "sample"}
        part, = retrieve.build_parts([observation], {"sample": "x"}, {}, None)
        self.assertEqual(part["outcome"], "direct")
        self.assertIn("example", part["text"])
        observation["eligibility"] = "outside_window"
        self.assertEqual(retrieve.build_parts([observation], {"sample": "x"}, {}, None)[0]["outcome"], "skipped")

    def test_reddit_reply_sample(self):
        page = Mock()
        page.goto.return_value.status = 200
        page.title.return_value = "Community"
        page.content.side_effect = [
            '<shreddit-post post-title="Update" permalink="/r/Example/comments/abc/news/" '
            'created-timestamp="2026-12-30T00:00:00Z" author="reporter"></shreddit-post>',
            '<shreddit-comment thingid="t1_reply" depth="0" author="writer">'
            '<p slot="comment">Context</p></shreddit-comment>',
        ]
        row, = json.loads(social.sample(page, "reddit", "https://www.reddit.com/r/Example/new/", 1).body)
        self.assertEqual(row["details"]["replies"]["t1_reply"]["parent"], "t3_abc")
        self.assertEqual(row["details"]["reply_sample"], "partial")

    def test_gate_stops_immediately(self):
        page = Mock()
        page.goto.return_value.status = 200
        page.title.return_value = "Reddit - Prove your humanity"
        result = social.sample(page, "reddit", "https://www.reddit.com/r/Example/new/", 10)
        self.assertIn("verification", result.error)
        self.assertFalse(result.temporary)
        page.goto.assert_called_once()

    def test_no_arbitrary_navigation_or_headers(self):
        for url in ("https://example.com/test", "https://x.com/example?foo", "https://x.com/example/status/123"):
            with self.assertRaises(ValueError):
                config._resolve_source(dict(id="test", route="x", url=url))
        with self.assertRaises(ValueError):
            config._resolve_source(dict(id="test", route="x", url="https://x.com/example", headers={"a": "b"}))


class SocialBatch(unittest.TestCase):
    def test_blocked_source_does_not_hide_sample_and_resume_reuses_it(self):
        from unittest.mock import patch
        from tests.collector_fixture import disposable_database, Operator
        from daily_news.storage import batches
        from daily_news.collection.routes import source_row

        with disposable_database() as dsn:
            if not dsn:
                self.skipTest("PostgreSQL required")
            operator = Operator(dsn)
            try:
                operator.write_registry(
                    '[[sources]]\nid="posts"\nroute="x"\nurl="https://x.com/example"\n'
                    '[[sources]]\nid="forum"\nroute="reddit"\nurl="https://www.reddit.com/r/Example/new/"\n'
                )
                row = source_row("1", "Update", "https://x.com/example/status/1", "Source report",
                                 published_at="2026-03-09T12:00:00+00:00")
                with batches.connect(dsn, operator.schema) as connection:
                    for component in ("batches", "reused_work"):
                        batches.create_tables(connection, operator.schema, component)
                    registry = config.load_config(operator.folder / "registry.toml")
                    run = batches.create_run(connection, registry, datetime(2026, 3, 9, 18, tzinfo=timezone.utc))
                    with patch.object(social, "capture", side_effect=[
                        social.Download(body=json.dumps([row]).encode()), social.Download(error="blocked")
                    ]) as capture:
                        first = collect.collect(connection, run)
                        self.assertEqual(first["status"], "partial")
                        self.assertEqual(collect.collect(connection, run)["batch_id"], first["batch_id"])
                        self.assertEqual(capture.call_count, 2)
                        batch = batches.read_batch(connection, first["batch_id"])
                        self.assertEqual(len(batch["observations"]), 1)
                        self.assertEqual({s["status"] for s in batch["sources"]}, {"partial", "failed"})
            finally:
                operator.close()
