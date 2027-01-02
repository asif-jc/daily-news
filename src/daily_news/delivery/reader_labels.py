"""Name the section of a public story and the community or account behind a social link.

It reads only fields of `stories.public_snapshot`. Citation safety belongs to `render.citation_link`.
"""

import re

from daily_news.region import REGION, is_local

# ========================================================================
# SECTIONS
# ========================================================================

SECTIONS = (REGION, "World", "Markets", "AI", "Software & Data", "Science", "Discoveries")

# The first match wins, so the subject that defines a story comes before the ones that often accompany it.
TOPIC_SECTIONS = (
    ("Conflict", "World"),
    ("AI", "AI"),
    ("Science", "Science"),
    ("Technology", "Software & Data"),
    ("Economy", "Markets"),
    ("Business", "Markets"),
    ("Politics", "World"),
    ("Environment", "World"),
    ("Geography", "World"),
)


def section_for(story: dict) -> str:
    """One of SECTIONS. Older snapshots may lack topics or geography; a story without a known topic is a discovery."""
    geography = story.get("geography") or ()
    # A global story that also mentions the home region belongs with its subject.
    if "Global" not in geography and is_local(geography):
        return REGION
    topics = story.get("topics") or ()
    return next((section for topic, section in TOPIC_SECTIONS if topic in topics), "Discoveries")


# ========================================================================
# SOCIAL LINKS
# ========================================================================

# Matching the whole address leaves no room for credentials, ports or lookalike hosts.
REDDIT_LINK = re.compile(
    r"(?i:https://(?:www\.|old\.)?reddit\.com)/r/(\w{2,21})"
    r"(?:/comments/[a-z0-9]+(?:/[\w%-]+){0,2}|/(?:new|hot|top|rising))?/?(?:[?#][^\s\\]*)?",
    re.ASCII,
)
X_LINK = re.compile(
    r"(?i:https://(?:www\.|mobile\.)?(?:x|twitter)\.com)/(\w{1,15})"
    r"(?:/status/\d+(?:/(?:photo|video)/\d)?)?/?(?:[?#][^\s\\]*)?",
    re.ASCII,
)
# X serves its own pages at these paths, where an account name would be.
X_PAGES = frozenset(
    "compose explore hashtag home i intent jobs login logout messages notifications privacy"
    " search settings share signup tos"
    .split()
)


def social_label(url: str) -> str | None:
    """`r/community` or `@handle` as the address spells it, or None when it names neither."""
    if match := REDDIT_LINK.fullmatch(url):
        return f"r/{match[1]}"
    if (match := X_LINK.fullmatch(url)) and match[1].lower() not in X_PAGES:
        return f"@{match[1]}"
    return None
