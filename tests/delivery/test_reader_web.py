"""The web reader keeps story links and evidence usable even without JavaScript."""

import unittest

from bs4 import BeautifulSoup

from daily_news.delivery.render import render_html


class WebReaderTests(unittest.TestCase):
    def setUp(self):
        self.urls = ["https://www.reddit.com/r/science/comments/abc/test/", "https://x.com/example/status/123"]
        self.story = {
            "event_id": "abc", "title": "Research <update>", "featured": True, "topics": ["Science"],
            "sources": [{"url": url, "source": "report"} for url in self.urls],
            "sections": [
                {"name": "lead", "question": None, "text": "An approved lead.", "citations": self.urls},
                {"name": "significance", "question": None, "text": "Another commenter reported a gap.",
                 "citations": self.urls[:1]},
            ],
        }
        self.snapshot = {"edition_id": "edition", "generated_at": "2026-12-31T03:00:00Z", "stories": [self.story]}

    def test_social_filters_use_both_sources_and_keep_the_original_links(self):
        html = render_html(self.snapshot, "")
        page = BeautifulSoup(html, "html.parser")
        self.assertEqual(page.article["data-group"], "Top Stories")
        self.assertEqual(page.article["data-topic"], "Science")
        self.assertEqual(page.article["data-social"], "reddit x")
        self.assertEqual(page.select_one("article h2 a")["href"], "archive/edition.html#story-abc")
        self.assertEqual(page.article.h2.text, self.story["title"])
        self.assertEqual([a.text for a in page.article.small.select("a")], ["r/science", "@example"])
        self.assertEqual([a["href"] for a in page.article.small.select("a")], self.urls)
        self.assertEqual(page.select_one(".reply").text, self.story["sections"][1]["text"])
        self.assertIsNotNone(page.select_one("svg.panorama"))
        self.assertEqual(render_html(self.snapshot, ""), html)

    def test_email_stays_script_free_and_has_a_permanent_story_link(self):
        page = BeautifulSoup(render_html(self.snapshot, "https://example.org/", email=True), "html.parser")
        self.assertFalse(page.select("script, button, input, svg"))
        self.assertEqual(page.article.a["href"], "https://example.org/archive/edition.html#story-abc")

    def test_byline_cannot_introduce_an_unchecked_url(self):
        self.story["sources"].insert(0, {"url": "javascript:alert(1)", "source": "report"})
        with self.assertRaises(ValueError):
            render_html(self.snapshot, "")
