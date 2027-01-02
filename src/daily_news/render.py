"""Render one public snapshot as a web page and as an email. Nothing here uses the network or the database."""

from collections.abc import Sequence
from datetime import datetime
from html import escape
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from .panorama import panorama
from .reader_labels import SECTIONS, section_for, social_label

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


SOURCE_NAMES = {
    "bbc-world": "BBC News", "al-jazeera-english": "Al Jazeera", "cna-latest": "CNA",
    "hugging-face-daily-papers": "Hugging Face Papers", "rnz-new-zealand-headlines": "RNZ",
    "dbt-releases": "dbt", "nasa": "NASA", "ieee-spectrum": "IEEE Spectrum",
}


def source_name(source):
    name = source["source"]
    return social_label(source["url"]) or SOURCE_NAMES.get(name, name.replace("-", " ").title())


def story_bar(story):
    topic = escape(section_for(story))
    sources = story["sources"]
    first = sources[0]
    label = social_label(first["url"])
    route = ""
    if label:
        route = "reddit" if label.startswith("r/") else "x"
    platforms = set()
    for source in sources:
        identity = social_label(source["url"])
        if identity:
            platforms.add("reddit" if identity.startswith("r/") else "x")
    origin = escape(source_name(first))
    url = escape(citation_link(first["url"]))
    words = sum(len(part["text"].split()) for part in story["sections"])
    group = "Top Stories" if story.get("featured") else topic
    context = {"reddit": "Reddit discussion", "x": "X post"}.get(route)
    marker = f"<span>{context}</span>" if context else ""
    return (
        f'<article id="{escape(story_anchor(story))}" data-topic="{topic}" data-group="{group}" '
        f'data-social="{" ".join(sorted(platforms))}" data-origin="{route}">'
        f'<div class="byline"><b>{topic}</b><a href="{url}">{origin}</a>'
        f'{marker}'
        f'<span>{max(1, (words + 219) // 220)} min read</span></div>'
    )


def reader_page(snapshot, base_url, earlier, icon, articles):
    css = Path(__file__).with_name("reader.css").read_text()
    script = Path(__file__).with_name("reader.js").read_text()
    archive = "".join(
        f'<a href="{escape(base_url + edition_path(old))}">{refresh_label(old).removeprefix("Last refreshed ")}</a>'
        for old in earlier
    )
    editions = (f'<details id="archive"><summary>Archive</summary><div>{archive}</div></details>'
                if archive else f'<a class="latest" href="{escape(base_url or "./")}">Latest edition</a>')
    topics = "".join(f'<button>{escape(label)}</button>' for label in ("Top Stories", *SECTIONS))
    return f"""<!doctype html>
<html lang="en-NZ">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Daily News, {edition_date(snapshot)}</title>
{icon}<style>{css}</style>
</head>
<body id="top">
<header>
<div><h1>Daily News</h1><time datetime="{escape(snapshot['generated_at'])}">{refresh_label(snapshot)}</time></div>
<div class="tools">{editions}<button id="theme" class="js" aria-label="Dark theme" aria-pressed="false"></button></div>
</header>
<div class="scene" aria-hidden="true">{panorama()}</div>
<div id="browse" class="toolbar js">
<nav aria-label="Reading list"><button aria-pressed="true">All Stories</button><button>Reddit</button><button>X</button><button>Saved</button></nav>
<div class="tools"><input id="search" type="search" placeholder="Search stories" aria-label="Search stories and sources">
<button id="compact" aria-pressed="false">Headlines</button></div>
</div>
<div class="layout">
<aside class="js"><strong>Sections</strong><div id="topics">{topics}</div>
<a href="#top">Back to top ↑</a></aside>
<main>
<div id="empty" role="status" hidden></div>
{articles}
</main>
</div>
<a class="jump js" href="#browse" hidden>Sections ↑</a>
<footer>Daily News · {len(snapshot["stories"])} stories · Auckland time <a href="#top">Back to top ↑</a></footer>
<script>{script}</script>
</body></html>
"""


def render_html(
    snapshot: dict, base_url: str, earlier: Sequence[dict] = (), *, email: bool = False
) -> str:
    """The whole edition. `base_url` leads to the top of the site, from a page of the site or from an email."""
    date = edition_date(snapshot)
    icon = ""
    if not email:
        icon = f'<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{quote(FAVICON)}">\n'
    page_url = base_url + edition_path(snapshot)
    stories = []
    for story in snapshot["stories"]:
        anchor = escape(story_anchor(story))
        names = {source["url"]: source["source"] if email else source_name(source) for source in story["sources"]}
        parts = [f'<h2><a href="{escape(page_url)}#{anchor}">{escape(story["title"])}</a></h2>']
        for section in story["sections"]:
            if heading := section_heading(section):
                parts.append(f"<h3>{escape(heading)}</h3>")
            links = ", ".join(f'<a href="{escape(citation_link(url))}">{escape(names[url])}</a>' for url in section["citations"])
            text = section["text"]
            reply = not email and text.lower().startswith(("another commenter ", "a commenter ", "one commenter "))
            style = ' class="reply"' if reply else ""
            parts += [f"<p{style}>{escape(text)}</p>", f"<p><small>Sources: {links}</small></p>"]
        opening = f'<article id="{anchor}">' if email else story_bar(story)
        stories.append("\n".join([opening, *parts, "</article>"]))
    articles = "\n".join(stories)
    if not email:
        return reader_page(snapshot, base_url, earlier, icon, articles)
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
<p><time datetime="{escape(snapshot["generated_at"])}">{date}</time></p>
</header>
<main>
{articles}
</main>
</body>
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
