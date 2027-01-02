"""The reader shows edition time in Auckland, including across daylight saving changes."""

import unittest
from urllib.parse import unquote
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from daily_news.delivery.render import render_html


class ReaderRefreshTests(unittest.TestCase):
    def test_web_header_and_icon(self):
        for generated, expected in [
            ("2026-12-30T22:18:49.744706+00:00", "31 December 2026, 11:18 am NZDT"),
            ("2026-06-30T13:05:00Z", "1 July 2026, 1:05 am NZST"),
            ("2026-07-01T00:01:00Z", "1 July 2026, 12:01 pm NZST"),
        ]:
            snapshot = dict(edition_id="sample", generated_at=generated, stories=[])
            for base in ("", "../"):
                with self.subTest(generated=generated, base=base):
                    doc = BeautifulSoup(render_html(snapshot, base), "html.parser")
                    self.assertEqual(doc.time["datetime"], generated)
                    self.assertEqual(doc.time.text, "Last refreshed " + expected)
                    icon, = doc.select('head link[rel="icon"]')
                    mime, data = icon["href"].split(",", 1)
                    self.assertEqual(mime, "data:image/svg+xml")
                    self.assertEqual(ElementTree.fromstring(unquote(data)).tag, "{http://www.w3.org/2000/svg}svg")

    def test_email_stays_date_only(self):
        snapshot = dict(edition_id="sample", generated_at="2026-06-30T13:05:00Z", stories=[])
        doc = BeautifulSoup(render_html(snapshot, "https://example.org/", email=True), "html.parser")
        self.assertIsNone(doc.find("link"))
        self.assertEqual(doc.time.text, "1 July 2026")
