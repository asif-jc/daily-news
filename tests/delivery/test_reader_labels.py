"""Readers get stable sections, and social labels only from addresses that really name a community or account."""

import unittest

from daily_news.analyse import TOPICS
from daily_news.delivery.reader_labels import SECTIONS, TOPIC_SECTIONS, section_for, social_label


class Sections(unittest.TestCase):
    def test_sections_keep_their_order(self):
        self.assertEqual(
            SECTIONS, ("New Zealand", "World", "Markets", "AI", "Software & Data", "Science", "Discoveries")
        )

    def test_every_analysis_topic_has_a_section(self):
        self.assertEqual({topic for topic, _ in TOPIC_SECTIONS}, set(TOPICS))
        self.assertLessEqual({section for _, section in TOPIC_SECTIONS}, set(SECTIONS))

    def test_topics_and_geography_choose_the_section(self):
        cases = (
            (["Politics"], ["NZ"], "New Zealand"),
            (["Economy"], ["New Zealand", "Australia"], "New Zealand"),
            (["AI"], ["Global", "NZ"], "AI"),
            (["Politics"], ["United States"], "World"),
            (["Economy", "Technology", "Conflict"], ["Global"], "World"),
            (["Environment"], ["Pacific"], "World"),
            (["Politics", "Economy"], ["Global"], "Markets"),
            (["Business"], [], "Markets"),
            (["Business", "Technology", "AI"], ["Global"], "AI"),
            (["Technology", "Business"], ["Global"], "Software & Data"),
            (["Technology", "Science"], ["Global"], "Science"),
            (["Unknown"], ["Global"], "Discoveries"),
        )
        for topics, geography, expected in cases:
            for ordered in (topics, topics[::-1]):
                with self.subTest(topics=ordered, geography=geography):
                    self.assertEqual(section_for({"topics": ordered, "geography": geography}), expected)

    def test_older_stories_may_lack_fields(self):
        cases = (
            ({}, "Discoveries"),
            ({"topics": None, "geography": None}, "Discoveries"),
            ({"topics": ["Science"]}, "Science"),
            ({"geography": ["NZ"]}, "New Zealand"),
        )
        for story, expected in cases:
            with self.subTest(story=story):
                self.assertEqual(section_for(story), expected)


class SocialLabels(unittest.TestCase):
    def test_social_links_name_their_community_or_account(self):
        cases = {
            "https://www.reddit.com/r/LocalLLaMA/comments/abc123/a_new_model/": "r/LocalLLaMA",
            "https://old.reddit.com/r/LocalLLaMA/new/?limit=5": "r/LocalLLaMA",
            "https://reddit.com/r/LocalLLaMA": "r/LocalLLaMA",
            "https://x.com/Example_1/status/1234567890123456789?s=20": "@Example_1",
            "https://X.com/example": "@example",
            "https://twitter.com/example/status/123/photo/1": "@example",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(social_label(url), expected)

    def test_other_and_unsafe_links_have_no_label(self):
        for url in (
            "",
            "not a link",
            "https://example.org/r/LocalLLaMA",
            "https://reddit.com.example.org/r/LocalLLaMA",
            "https://notreddit.com/r/LocalLLaMA",
            "https://example.org/?next=https://x.com/example",
            "https://x.com@example.org/example",
            "https://user:secret@x.com/example",
            "https://x.com:8443/example",
            "https://x.com:bad/example",
            "http://x.com/example",
            "javascript:alert(1)//x.com/example",
            "https://x.com\\@example.org/example",
            "https://x.com/example\n",
            "https://x.com/",
            "https://x.com/i/status/123",
            "https://x.com/Search?q=news",
            "https://x.com/name_that_is_too_long",
            "https://x.com/<script>",
            "https://x.com/example/status/abc",
            "https://x.com/ex%61mple",
            "https://www.reddit.com/",
            "https://www.reddit.com/r/",
            "https://www.reddit.com/r/one+two/",
            "https://www.reddit.com/r/LocalLLaMA/../other/",
            "https://www.reddit.com/user/example/",
        ):
            with self.subTest(url=url):
                self.assertIsNone(social_label(url))


if __name__ == "__main__":
    unittest.main()
