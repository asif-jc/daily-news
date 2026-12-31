"""Render one public snapshot as a web page and as an email. Nothing here uses the network or the database."""

from collections.abc import Sequence
from datetime import datetime
from html import escape
from ipaddress import ip_address
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

HOME_ZONE = ZoneInfo("Pacific/Auckland")
# The lead needs no heading, and an explanation has its question.
HEADINGS = {"lead": None, "update": "What is new", "significance": "Why it matters"}


def edition_date(snapshot: dict) -> str:
    return f"{datetime.fromisoformat(snapshot['generated_at']).astimezone(HOME_ZONE):%-d %B %Y}"


def refresh_label(snapshot: dict) -> str:
    local = datetime.fromisoformat(snapshot["generated_at"]).astimezone(HOME_ZONE)
    return f"Last refreshed {local:%-d %B %Y, %-I:%M} {local.strftime('%p').lower()} {local:%Z}"


def edition_path(snapshot: dict) -> str:
    return f"archive/{snapshot['edition_id']}.html"


def story_anchor(story: dict) -> str:
    return "story-" + quote(story["event_id"], safe="")


def section_heading(section: dict) -> str | None:
    return section["question"] or HEADINGS[section["name"]]


def citation_link(url: str) -> str:
    """Keep evidence links on public HTTP destinations when rendering them."""
    address = urlsplit(url)
    host = (address.hostname or "").rstrip(".").lower()
    if (address.scheme not in {"http", "https"} or not host or address.username is not None
            or address.password is not None or address.port not in (None, 80, 443) or "\\" in url):
        raise ValueError("A citation has an unsafe address")
    try:
        ip = ip_address(host)
    except ValueError:
        if "." not in host or host.endswith((".local", ".localhost", ".internal", ".ts.net")):
            raise ValueError("A citation has a private hostname") from None
    else:
        if not ip.is_global:
            raise ValueError("A citation has a private address")
    return url


FAVICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#102b46"/>'
    '<path fill="white" d="M5 6h22v4H5zM5 13h10v8H5zM18 13h9v3h-9zM18 18h9v3h-9zM5 24h22v2H5z"/>'
    '</svg>'
)


def render_html(
    snapshot: dict, base_url: str, earlier: Sequence[dict] = (), *, email: bool = False
) -> str:
    """The whole edition. `base_url` leads to the top of the site, from a page of the site or from an email."""
    date = edition_date(snapshot)
    icon = ""
    timestamp = date
    if not email:
        icon = f'<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{quote(FAVICON)}">\n'
        timestamp = refresh_label(snapshot)
    page_url = base_url + edition_path(snapshot)
    stories = []
    for story in snapshot["stories"]:
        anchor = escape(story_anchor(story))
        names = {source["url"]: source["source"] for source in story["sources"]}
        parts = [f'<h2><a href="{escape(page_url)}#{anchor}">{escape(story["title"])}</a></h2>']
        for section in story["sections"]:
            if heading := section_heading(section):
                parts.append(f"<h3>{escape(heading)}</h3>")
            links = ", ".join(f'<a href="{escape(citation_link(url))}">{escape(names[url])}</a>' for url in section["citations"])
            parts += [f"<p>{escape(section['text'])}</p>", f"<p><small>Sources: {links}</small></p>"]
        stories.append("\n".join([f'<article id="{anchor}">', *parts, "</article>"]))
    articles, navigation = "\n".join(stories), ""
    if earlier:
        links = "".join(
            f'<li><a href="{escape(base_url + edition_path(old))}">{edition_date(old)}</a></li>\n' for old in earlier
        )
        navigation = f"<nav>\n<h2>Earlier editions</h2>\n<ul>\n{links}</ul>\n</nav>\n"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Daily News, {date}</title>
{icon}</head>
<body>
<header>
<h1>Daily News</h1>
<p><time datetime="{escape(snapshot["generated_at"])}">{timestamp}</time></p>
</header>
<main>
{articles}
</main>
{navigation}</body>
</html>
"""


def render_text(snapshot: dict, base_url: str) -> str:
    """The same edition as plain text, for the email."""
    blocks = [f"Daily News\n{edition_date(snapshot)}"]
    for number, story in enumerate(snapshot["stories"], start=1):
        blocks.append(f"{number}. {story['title']}\n{base_url}{edition_path(snapshot)}#{story_anchor(story)}")
        for section in story["sections"]:
            heading = section_heading(section)
            lines = [heading] if heading else []
            blocks.append("\n".join([*lines, section["text"], "Sources:", *section["citations"]]))
    return "\n\n".join(blocks) + "\n"
