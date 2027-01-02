"""Exercise date precedence and retained source diagnostics without live services."""

import json
import unittest
from unittest.mock import Mock

from daily_news.collection import health, routes
from daily_news import retrieve
from tests.collector_fixture import Operator, disposable_database

CPI = b"""<html><pre>
Transmission of material in this release is embargoed until
8:30 a.m. (ET) Thursday, December 10, 2026          USDL-26-1764
CONSUMER PRICE INDEX - NOVEMBER 2026
Synthetic example rose 0.1 percent in November.
</pre></html>"""
CPI_URL = "https://www.bls.gov/news.release/cpi.nr0.htm"


class HealthTests(unittest.TestCase):
    def test_cpi_release_and_correction(self):
        first, = routes.parse_bls_cpi(CPI, CPI_URL)
        corrected, = routes.parse_bls_cpi(CPI.replace(b"0.1", b"0.2"), CPI_URL)
        self.assertEqual(first["published_at"], "2026-12-10T13:30:00+00:00")
        self.assertEqual(first["details"]["reference_month"], "2026-11")
        self.assertIn("0.1 percent", first["text"])
        self.assertEqual(first["key"], corrected["key"])
        self.assertNotEqual(first["text"], corrected["text"])
        with self.assertRaises(ValueError):
            list(routes.parse_bls_cpi(CPI.replace(b"December", b""), CPI_URL))

    def test_challenge_and_blocked_destination(self):
        failed = {"last_ok": None, "last_discovery": None, "failures": 2}
        message = health.diagnose({"error": "human verification required", "coverage": "gap"},
                                  [], failed, None, "")
        self.assertEqual(message["flags"], ["check_browser_session", "repeated_failure"])
        link = "https://example.org/story"
        story = dict(objectID="17", title="Example", url=link, story_text="A submitter's account")
        record, = routes.parse_hacker_news(json.dumps({"hits": [story]}).encode(), "")
        entry = dict(record, eligibility="eligible", source_id="hn", observation_id="x", position=1,
                     content_sha256="a")
        pages = {link: {"text": None, "error": "the address is not approved"}}
        reader = Mock()
        reader.run.return_value = story["story_text"]
        part, = retrieve.build_parts([entry], {"hn": "hacker_news"}, pages, reader)
        self.assertEqual(part["outcome"], "fallback")
        self.assertEqual(part["citation_url"], record["details"]["discussion_url"])
        self.assertEqual(part["reason"], "the address is not approved")

    def test_unchanged_cpi_history_is_skipped(self):
        entry = dict(eligibility="undated", source_id="bls", observation_id="x", position=1,
                     content_sha256="a", url=CPI_URL, change="unchanged")
        part, = retrieve.build_parts([entry], {"bls": "bls_cpi"}, {}, None)
        self.assertEqual(part["outcome"], "skipped")

    def test_edited_nz_article_and_failed_reads(self):
        with disposable_database() as dsn:
            if not dsn:
                self.skipTest("Requires PostgreSQL")
            operator = Operator(dsn)
            try:
                operator.write_registry('[[sources]]\nid="nz"\nroute="rss"\nurl="SITE/nz"\ncadence_hours=12\n'
                                        '[[sources]]\nid="other"\nroute="rss"\nurl="SITE/world.xml"')
                feed = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>nz</id>
                <title>Original</title><link href="https://example.org/nz"/>
                <published>2026-03-09T15:00:00+13:00</published>
                <updated>2026-03-09T15:00:00+13:00</updated></entry></feed>"""
                operator.site.answers["/nz"] = (200, feed, {})
                first = operator.report(operator.run())["sources"][0]["health"]
                self.assertEqual(first["latest_original_in_listing"], "2026-03-09T02:00:00+00:00")
                edited = feed.replace(b"Original", b"Correction").replace(b"<updated>2026-03-09", b"<updated>2026-03-10")
                operator.site.answers["/nz"] = (200, edited, {})
                second = operator.report(operator.run("2026-03-10T18:00:00+00:00"))["sources"][0]
                self.assertEqual(second["eligibility"], {"outside_window": 1})
                self.assertEqual(second["health"]["revisions"], 1)
                self.assertEqual(second["health"]["last_discovery_at"], first["last_discovery_at"])
                self.assertIn("quiet", second["health"]["flags"])
                self.assertIn("past_expected_cadence", second["health"]["flags"])
                operator.site.answers["/nz"] = (403, b"", {})
                for day in (11, 12):
                    report = operator.report(operator.run(f"2026-03-{day}T18:00:00+00:00"))
                nz, other = report["sources"]
                self.assertEqual(other["status"], "ok")
                self.assertEqual(nz["health"]["last_success_at"], second["finished_at"])
                self.assertEqual(nz["health"]["flags"], ["access_denied", "repeated_failure"])
            finally:
                operator.close()
