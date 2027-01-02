"""A fake Pages site and a fake Gmail, and readers of what a person receives."""

import os
import re
import smtplib
from unittest import mock
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from daily_news import publish
from tests.collection.test_retrieval import SITE

OWNER, APP_PASSWORD = "owner@private.example", "synthetic-app-password"
SETTINGS = {"NEWS_PUBLIC_URL": SITE, "NEWS_EMAIL_ADDRESS": OWNER, "NEWS_EMAIL_APP_PASSWORD": APP_PASSWORD}


class FakeGmail:
    """In place of smtplib.SMTP_SSL. Raises these exceptions when it is asked to log in, send or quit."""

    def __init__(self):
        self.failures, self.taken, self.tried = {}, [], []

    def __call__(self, host, port, **options):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._fail("quit")

    def _fail(self, step):
        if step in self.failures:
            raise self.failures[step]

    def login(self, address, app_password):
        self._fail("login")

    def send_message(self, message):
        self.tried.append(message)
        self._fail("send")
        self.taken.append(message)

    def patch(self):
        return mock.patch.object(smtplib, "SMTP_SSL", self)


def release_files(case, edition_id):
    """{path: text} of what was exported."""
    folder = case.operator.folder / publish.RELEASE_FOLDER / edition_id
    return {path.relative_to(folder).as_posix(): path.read_text() for path in folder.rglob("*") if path.is_file()}


def deploy(case, files):
    """Pages serves these files."""
    case.model.answers.update({f"{SITE}/{path}": [(200, text.encode(), {})] for path, text in files.items()})


def publish_and_send(case, edition_id, gmail):
    """The files of the site, and the message."""
    with gmail.patch(), mock.patch.dict(os.environ, SETTINGS):
        case.command(publish, "export", edition_id)
        files = release_files(case, edition_id)
        deploy(case, files)
        case.command(publish, "verify", edition_id)
        case.command(publish, "send", edition_id)
    (message,) = gmail.taken
    return files, message


def read_html(html, page_url):
    """The date and the stories, with the addresses that their links lead to from this page."""
    page = BeautifulSoup(html, "html.parser")
    stories = []
    for article in page.select("main > article"):
        link = article.select_one("h2 > a")
        address = urljoin(page_url, link["href"])
        assert address.endswith("#" + article["id"])
        sections, heading = [], None
        for element in article.find_all(["h3", "p"], recursive=False):
            if element.name == "h3":
                heading = element.get_text()
            elif element.small:
                sections[-1][2].extend(source["href"] for source in element.select("a"))
            else:
                sections.append((heading, element.get_text(), []))
                heading = None
        stories.append({"title": link.get_text(), "link": address, "sections": sections})
    return {"date": page.select_one("header time").get_text(), "stories": stories}


def read_text(text):
    (_, date), *blocks = (block.split("\n") for block in text.strip().split("\n\n"))
    stories = []
    for lines in blocks:
        if number := re.match(r"(\d+)\. ", lines[0]):
            assert int(number[1]) == len(stories) + 1
            stories.append({"title": lines[0][number.end():], "link": lines[1], "sections": []})
        else:
            place = lines.index("Sources:")
            *heading, body = lines[:place]
            stories[-1]["sections"].append((heading[0] if heading else None, body, lines[place + 1:]))
    return {"date": date, "stories": stories}
