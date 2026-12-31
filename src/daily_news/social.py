"""Bounded samples of public pages. A visible card never proves timeline completeness."""

import json
import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from .download import Download
from .routes import source_row, utc_time

TARGETS = {
    "reddit": r"https://www\.reddit\.com/r/([A-Za-z0-9_]{2,21})/new/",
    "x": r"https://x\.com/([A-Za-z0-9_]{1,15})",
}


def target(route, url):
    match = re.fullmatch(TARGETS[route], url)
    if not match:
        raise ValueError(f"Invalid {route} public listing URL")
    return match[1].lower()


def x_posts(soup, handle):
    for card in soup.select("article"):
        if card.find_parent("article") or card.select_one('[data-testid="placementTracking"]'):
            continue
        for quote in card.select("article"):
            quote.decompose()
        link = card.find("a", href=re.compile(r"^/\w+/status/\d{15,20}$"))
        if not link or link["href"].split("/")[1].lower() != handle:
            continue
        key = link["href"].split("/")[-1]
        # Signed-out cards may omit time. X snowflakes encode milliseconds since their own epoch.
        stamp = datetime.fromtimestamp(((int(key) >> 22) + 1288834974657) / 1000, timezone.utc)
        body = card.select_one('[data-testid="tweetText"]')
        if body:
            text = body.get_text(" ", strip=True)
        else:
            for node in card.select("button,footer,script,style"):
                node.decompose()
            label = link.get_text(" ", strip=True)
            text = card.get_text(" ", strip=True).partition(label)[2].strip() if label else ""
        if text:
            links = [a["href"] for a in card.select('a[href^="https://"]')]
            yield source_row(key, text[:160], "https://x.com" + link["href"], text[:8000],
                             stamp.isoformat(), details={"author": handle, "links": links, "native_id": key})


def reddit_posts(soup, community):
    for card in soup.select("shreddit-post[post-title][permalink]"):
        path = card["permalink"]
        match = re.fullmatch(r"/r/(\w+)/comments/([a-z0-9]+)/(?:[\w%-]+/?)?", path)
        stamp = utc_time(card.get("created-timestamp"))
        if not match or match[1].lower() != community or not stamp or card.has_attr("promoted"):
            continue
        body = card.select_one('[slot="text-body"], [slot="post-body"]')
        details = {"author": card.get("author"), "native_id": match[2], "reply_sample": "not sampled"}
        if card.get("post-type") == "link" and card.get("content-href", "").startswith("https://"):
            details["link"] = card["content-href"]
        yield source_row(match[2], card["post-title"], "https://www.reddit.com" + path,
                         body.get_text(" ", strip=True)[:8000] if body else "", stamp, details=details)


def comments(soup, key):
    replies = {}
    for card in soup.select("shreddit-comment[thingid]"):
        body = card.select_one('[slot="comment"]')
        if body and body.find_parent("shreddit-comment") is card:
            parent = card.get("parentid") or ("t3_" + key if card.get("depth") == "0" else None)
            replies[card["thingid"]] = dict(parent=parent, author=card.get("author"),
                                             text=body.get_text(" ", strip=True)[:1500])
        if len(replies) == 30:
            break
    return replies


def sample(page, route, url, limit):
    name = target(route, url)
    response = page.goto(url, wait_until="domcontentloaded", timeout=20000)
    if not response or response.status >= 400:
        return Download(error=f"listing HTTP {response.status if response else 'unavailable'}")
    parse = reddit_posts if route == "reddit" else x_posts
    items = {}
    for step in range(4):
        page.wait_for_timeout(8500 if not step else 2000)
        if "prove your humanity" in page.title().lower():
            return Download(error="human verification required")
        soup = BeautifulSoup(page.content(), "html.parser")
        for row in parse(soup, name):
            items[row["key"]] = row
        if not items or len(items) >= limit or step == 3:
            break
        page.evaluate("window.scrollTo(0,document.body.scrollHeight)")
    if not items:
        return Download(error="no readable public cards or login required")
    rows = list(items.values())
    if route == "reddit":
        for row in rows[:min(limit, 3)]:
            try:
                response = page.goto(row["url"], wait_until="domcontentloaded", timeout=12000)
                page.wait_for_timeout(2000)
                if not response or response.status >= 400 or "prove your humanity" in page.title().lower():
                    row["details"]["reply_sample"] = "blocked"
                    break
                replies = comments(BeautifulSoup(page.content(), "html.parser"), row["key"])
                row["details"].update(reply_sample="partial" if replies else "unavailable", replies=replies)
            except Exception:
                row["details"]["reply_sample"] = "failed"
                break
    return Download(body=json.dumps(rows).encode())


def capture(source):
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as api:
            browser = api.chromium.launch(headless=False)
            try:
                page = browser.new_page(accept_downloads=False, service_workers="block")
                return sample(page, source["route"], source["url"], source["limit"])
            finally:
                browser.close()
    except ImportError:
        return Download(error="install the social extra and Chromium")
    except Exception as error:
        return Download(error=f"browser unavailable or navigation failed ({type(error).__name__})")
