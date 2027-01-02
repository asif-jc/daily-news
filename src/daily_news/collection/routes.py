"""Turn one downloaded response into source rows. Nothing here uses the network or the database.

Each parser yields rows in the order the source lists them, so rows read before a broken part survive.
"""

import io
import json
import re
from collections.abc import Iterator
from datetime import datetime, timezone
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import feedparser
from bs4 import BeautifulSoup

CPI_RELEASE_URL = "https://www.bls.gov/news.release/cpi.htm"
SNOWFLAKE_RELEASE_PATH = re.compile(r"/release-notes/(\d{4}|clients-drivers)/[^#]+$")
SNOWFLAKE_DATE = re.compile(r"\b[A-Z][a-z]{2} \d{2}, \d{4}\b")
# feedparser flags these although it read the whole feed.
HARMLESS_FEED_WARNINGS = (feedparser.CharacterEncodingOverride, feedparser.NonXMLContentType)


def source_row(
    key, title, url, text="", published_at=None, updated_at=None, details=None, metrics=None, invalid_reason=None
) -> dict:
    """`key` is the source's own identity for the row. `metrics` change without the content being revised."""
    return {
        "key": key,
        "title": title,
        "url": url,
        "text": text,
        "published_at": published_at,
        "updated_at": updated_at,
        "details": details or {},
        "metrics": metrics or {},
        "invalid_reason": invalid_reason,
    }


def utc_time(value: str | None) -> str | None:
    """An unreadable date leaves the row undated."""
    try:
        moment = datetime.fromisoformat(value or "")
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def full_address(page_url: str, link: str | None) -> str | None:
    """A malformed link is returned as it is, and marks its own row invalid later."""
    try:
        return link and urljoin(page_url, link)
    except ValueError:
        return link


def parse_rss(body: bytes, url: str) -> Iterator[dict]:
    # Given bytes, feedparser first tries them as the path of a local file.
    feed = feedparser.parse(io.BytesIO(body))
    if not feed.version:
        raise ValueError("the response is not an RSS or Atom feed")

    def feed_time(parts):
        return datetime(*parts[:6], tzinfo=timezone.utc).isoformat() if parts else None

    for entry in feed.entries:
        published_at = feed_time(entry.get("published_parsed"))
        yield source_row(
            entry.get("id") or entry.get("link") or f"{entry.get('title')} {published_at}",
            entry.get("title"),
            full_address(url, entry.get("link")),
            entry.get("summary", ""),
            published_at,
            feed_time(entry.get("updated_parsed")),
        )
    if feed.bozo and not isinstance(feed.bozo_exception, HARMLESS_FEED_WARNINGS):
        raise ValueError("the feed is malformed, so entries may be missing")


def parse_hacker_news(body: bytes, url: str) -> Iterator[dict]:
    for story in json.loads(body)["hits"]:
        discussion_url = f"https://news.ycombinator.com/item?id={story['objectID']}"
        yield source_row(
            story["objectID"],
            story.get("title"),
            story.get("url") or discussion_url,
            story.get("story_text") or "",
            utc_time(story.get("created_at")),
            details={"discussion_url": discussion_url},
            metrics={"points": story.get("points"), "comments": story.get("num_comments")},
        )


def parse_github_releases(body: bytes, url: str) -> Iterator[dict]:
    for release in json.loads(body):
        yield source_row(
            str(release["id"]),
            release.get("name") or release.get("tag_name"),
            release.get("html_url"),
            release.get("body") or "",
            utc_time(release.get("published_at")),
            utc_time(release.get("updated_at")),
            details={"tag": release.get("tag_name"), "prerelease": release.get("prerelease")},
        )


def parse_github_trending(body: bytes, url: str) -> Iterator[dict]:
    repositories = BeautifulSoup(body, "html.parser").select("article.Box-row")
    if not repositories:
        raise ValueError("no repositories were found on the page")
    for repository in repositories:
        path = repository.select_one("h2 a")["href"].strip("/")
        description = repository.select_one("p")
        language = repository.select_one("[itemprop=programmingLanguage]")
        stars = repository.select_one("span.float-sm-right")
        yield source_row(
            path,
            path,
            f"https://github.com/{path}",
            description.get_text(" ", strip=True) if description else "",
            details={"language": language.get_text(strip=True) if language else None},
            metrics={"stars": stars.get_text(" ", strip=True) if stars else None},
        )


def _cpi_release(body: bytes, url: str) -> dict:
    """Use the release embargo clock, never the month measured or the page's last edit."""
    pre = BeautifulSoup(body, "html.parser").find("pre")
    text = " ".join(pre.get_text(" ").split()) if pre else ""
    issued = re.search(
        r"embargoed until (\d{1,2}:\d{2}) ([ap])\.m\. \(ET\) \w+, (\w+ \d{1,2}, \d{4}) (USDL-\d{2}-\d+)",
        text, re.I,
    )
    title = re.search(r"CONSUMER PRICE INDEX\s*[-–]\s*([A-Z]+ \d{4})\b", text, re.I)
    if not issued or not title:
        raise ValueError("missing CPI release date, identifier or reference month")
    period = datetime.strptime(title[1].title(), "%B %Y").strftime("%Y-%m")
    eastern = datetime.strptime(f"{issued[3]} {issued[1]} {issued[2]}M", "%B %d, %Y %I:%M %p")
    published = eastern.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
    summary = text[title.end():].strip()
    if not re.search(r"\bpercent\b", summary, re.I):
        raise ValueError("missing CPI percentage summary")
    return source_row(
        f"{period}:{issued[4]}", title[0], url, summary[:8000], published.isoformat(),
        details={"reference_month": period, "release_id": issued[4]},
    )


def parse_bls_cpi(body: bytes, url: str) -> Iterator[dict]:
    if body.lstrip().startswith(b"<"):
        yield _cpi_release(body, url)
        return
    # Keep the series endpoint readable for legacy registries and interrupted runs.
    response = json.loads(body)
    if response["status"] != "REQUEST_SUCCEEDED":
        raise ValueError(f"BLS answered {response['status']}")
    for series in response["Results"]["series"]:
        for figure in series["data"]:
            value = str(figure.get("value"))
            yield source_row(
                f"{series['seriesID']}:{figure['year']}:{figure['period']}",
                f"{series['seriesID']} {figure.get('periodName')} {figure['year']}",
                CPI_RELEASE_URL,
                details={
                    "series": series["seriesID"],
                    "year": figure["year"],
                    "period": figure["period"],
                    "value": value,
                    "footnotes": "; ".join(note["text"] for note in figure.get("footnotes", []) if note.get("text")),
                },
                invalid_reason=None if re.fullmatch(r"-?\d+(\.\d+)?", value) else "the value is not a number",
            )


def parse_hugging_face_papers(body: bytes, url: str) -> Iterator[dict]:
    for item in json.loads(body):
        paper = item["paper"]
        # The day it was listed. The time in this field is always midnight.
        listed_on = (utc_time(paper.get("submittedOnDailyAt")) or "")[:10]
        yield source_row(
            paper["id"],
            paper.get("title"),
            f"https://huggingface.co/papers/{paper['id']}",
            paper.get("summary") or "",
            listed_on or utc_time(item.get("publishedAt")),
            details={"paper_published_at": utc_time(paper.get("publishedAt"))},
            metrics={"upvotes": paper.get("upvotes"), "comments": item.get("numComments")},
        )


def parse_snowflake_releases(body: bytes, url: str) -> Iterator[dict]:
    # Outside the article, the menu repeats the same releases.
    links = [
        link
        for link in BeautifulSoup(body, "html.parser").select("article a[href]")
        if SNOWFLAKE_RELEASE_PATH.search(link["href"])
    ]
    if not links:
        raise ValueError("no release notes were found on the page")
    for link in links:
        title = link.get_text(" ", strip=True)
        # A server release shows its first and last day. The last is when it was fully out.
        dates = SNOWFLAKE_DATE.findall(title)
        yield source_row(
            # One page holds a year of a driver's releases, so only the title tells those apart.
            f"{link['href']} {title}" if "/clients-drivers/" in link["href"] else link["href"],
            title,
            full_address(url, link["href"]),
            published_at=datetime.strptime(dates[-1], "%b %d, %Y").date().isoformat() if dates else None,
        )


def parse_sample(body: bytes, url: str) -> Iterator[dict]:
    yield from json.loads(body)


ROUTES = {
    "reddit": parse_sample,
    "x": parse_sample,
    "rss": parse_rss,
    "hacker_news": parse_hacker_news,
    "github_releases": parse_github_releases,
    "github_trending": parse_github_trending,
    "bls_cpi": parse_bls_cpi,
    "hugging_face_papers": parse_hugging_face_papers,
    "snowflake_releases": parse_snowflake_releases,
}
