"""Retrieve the evidence behind every observation in a collected batch, or resume a retrieval that was interrupted.

Usage: news-retrieve run BATCH_ID --config FILE | news-retrieve resume EVIDENCE_ID | news-retrieve show EVIDENCE_ID
"""

import argparse
import contextlib
import json
import base64
import re
import signal
import subprocess
import sys
import threading
import time
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg
from bs4 import BeautifulSoup, Tag
from bs4.dammit import EncodingDetector, UnicodeDammit

from daily_news.storage import batches, evidence
from daily_news.collection.config import LOOPBACK_HOSTS
from daily_news.collection.download import MAX_ATTEMPTS, MAX_REDIRECTS, Download, refuse_address, request_once
from daily_news.curation.shared import milliseconds_since, run_command, sha256, storable, write_report

# Their listing already holds the full record, and several records can cite one page.
DIRECT_ROUTES = ("reddit", "x", "github_releases", "bls_cpi", "hugging_face_papers")
HTML_ROUTES = ("rss", "hacker_news")
RETRIEVED = ("eligible", "undated")
MAX_HOSTS_AT_ONCE = 8
# A host's own pages are fetched one by one. The second place is for redirects from other hosts.
MAX_REQUESTS_PER_HOST = 2
# For one page, with its redirects, retries and waits. A request that is stuck ends by its own timeout.
MAX_PAGE_SECONDS = 60
# For reading one page once it is downloaded, from its character set to its text.
MAX_READING_SECONDS = 20
# For one excerpt, and for all of a source together. One bad feed then leaves the excerpts of the others readable.
MAX_EXCERPT_SECONDS = 5
MAX_SOURCE_SECONDS = 30
# The parser's work for each piece of text grows with the tags open around it. One that is never closed stays open.
MAX_OPEN_TAGS = 2000
MIN_ARTICLE_CHARACTERS = 200
# Some publishers put the article's class on each paragraph. Only a quote or a table can be the whole article.
WHOLE = ":not(p, li, h2, h3, h4, pre)"
ARTICLE_SELECTORS = ("article", ".article-content" + WHOLE, ".post-content" + WHOLE, ".story-body" + WHOLE, "main")
PAGE_FURNITURE = "script, style, nav, header, footer, aside, form, iframe"
TEXT_BLOCKS = ("p", "li", "h2", "h3", "h4", "blockquote", "pre", "table")
BLOCKED_PAGE_PHRASES = ("access denied", "enable javascript", "verify you are human")
LATIN_1 = ("iso-8859-1", "iso8859-1", "iso_8859-1", "latin-1", "latin1")
DECLARED_CHARSET = re.compile(r"""charset\s*=\s*["']?([^\s"';,]+)""", re.IGNORECASE)
# Quotes, dashes, signs and accented letters, as an English page in UTF-8 has them. In another character set their bytes
# seldom stand alone, except after a capital, as in the Portuguese IRMÃ before a closing quote.
COMMON_IN_UTF_8 = re.compile("[\u2010-\u2026]|(?<![A-Z\ufffd])[\u00a0-\u00ff](?!\ufffd)")
# A word in another character set gives this. A character that was cut, or a stray quote, is only one invalid piece.
SEVERAL_INVALID = re.compile("\ufffd[^\\x00-\\x7f]*\ufffd")
# By the characters Python decodes invalid bytes to. Five bytes mean nothing in windows-1252 and become U+FFFD.
AS_WINDOWS_1252 = {0xDC00 + byte: bytes([byte]).decode("windows-1252", errors="replace") for byte in range(0x80, 0x100)}
TRACKING_PARAMETER = re.compile(r"utm_.*|fbclid|gclid|at_medium|at_campaign", re.IGNORECASE)
REPORT_FOLDER = Path(".local/evidence")


def load_policy(path: Path) -> dict:
    policy = tomllib.loads(path.read_text(encoding="utf-8"))
    hosts = policy.get("approved_hosts")
    if set(policy) != {"approved_hosts"} or not isinstance(hosts, list) or not hosts:
        raise ValueError("The retrieval policy needs approved_hosts, a list, and nothing else")
    for host in hosts:
        # A bare "com" would approve every host below it.
        if not isinstance(host, str) or not re.fullmatch(r"localhost|([a-z0-9-]+\.)+[a-z0-9-]+", host):
            raise ValueError(f"Approved host {host!r} must be a full host name in lowercase")
    return policy


# ========================================================================
# PUBLISHER PAGES
# ========================================================================


def canonical_url(url: str) -> str:
    """The identity of a page. Only what never selects another page is left out."""
    parts = urlsplit(url)
    # Bytes that are not UTF-8 stay as they are. As one replacement character, different pages would become the same.
    query = [
        (name, value)
        for name, value in parse_qsl(parts.query, keep_blank_values=True, errors="surrogateescape")
        if not TRACKING_PARAMETER.fullmatch(name)
    ]
    query.sort(key=lambda parameter: parameter[0])
    encoded_query = urlencode(query, errors="surrogateescape")
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), encoded_query, ""))


def fetch_pages(connection: psycopg.Connection, run: dict, invocation: int, urls: dict[str, str]) -> None:
    """Fetch and save each page, {canonical URL: address to ask for}. Hosts take turns side by side."""
    hosts, slots, stopped = {}, {}, threading.Event()
    for page_url, url in sorted(urls.items()):
        hosts.setdefault(urlsplit(url).hostname, []).append((page_url, url))

    def fetch_host(pages: list[tuple[str, str]]) -> None:
        with BoundedReader() as reader:
            for page_url, url in pages:
                if stopped.is_set():
                    return
                response, final_url = _fetch(connection, run, invocation, slots, page_url, url)
                text, error = None, response.error
                if not error:
                    try:
                        text, error = reader.run(MAX_READING_SECONDS, response)
                    except ReadingEnded as problem:
                        error = f"the page {problem}"
                evidence.save_page(connection, run["evidence_id"], page_url, final_url, text, error)

    with ThreadPoolExecutor(MAX_HOSTS_AT_ONCE) as pool:
        try:
            for finished in as_completed([pool.submit(fetch_host, pages) for pages in hosts.values()]):
                finished.result()
        finally:
            stopped.set()


def _fetch(
    connection: psycopg.Connection, run: dict, invocation: int, slots: dict, page_url: str, url: str
) -> tuple[Download, str]:
    """The last response and the address that gave it, after redirects and retries."""
    deadline = time.monotonic() + MAX_PAGE_SECONDS
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response, final_url = _follow(connection, run, invocation, slots, page_url, url, attempt, deadline)
        wait_seconds = response.wait_seconds(attempt)
        if not response.temporary or attempt == MAX_ATTEMPTS or time.monotonic() + wait_seconds > deadline:
            break
        time.sleep(wait_seconds)
    return response, final_url


def _follow(
    connection: psycopg.Connection, run: dict, invocation: int, slots: dict, page_url: str, url: str,
    attempt: int, deadline: float,
) -> tuple[Download, str]:
    approved_hosts = run["config"]["approved_hosts"]
    is_local = any(host in LOOPBACK_HOSTS for host in approved_hosts)
    refusal = refuse_address(url, is_local, approved_hosts, "the address is not approved")
    for _ in range(MAX_REDIRECTS + 1):
        if refusal:
            return refusal, url
        with slots.setdefault(urlsplit(url).hostname, threading.BoundedSemaphore(MAX_REQUESTS_PER_HOST)):
            request_id = evidence.start_request(connection, run["evidence_id"], invocation, page_url, attempt, url)
            started = time.monotonic()
            response = request_once(url, {}, deadline)
            outcome = "redirect" if response.redirect_url else response.error or "ok"
            evidence.finish_request(connection, request_id, outcome, milliseconds_since(started))
        if not response.redirect_url:
            return response, url
        url = storable(response.redirect_url)
        refusal = refuse_address(url, is_local, approved_hosts)
    return Download(error="too many redirects"), url


class ReadingEnded(Exception):
    """The child process ended before it answered. The message says why."""


class BoundedReader:
    """Reads markup in a child process that the system ends at a time limit. Python cannot end it itself: a single
    regular expression can run for hours, and no other thread runs meanwhile. The child serves until one reading ends it,
    and the next gets a new one. It starts as a new program, because a fork would copy the threads and the database
    connection."""

    process = None

    def __enter__(self) -> "BoundedReader":
        return self

    def __exit__(self, *_) -> None:
        self._stop()

    def run(self, seconds: float, source: Download | str):
        """Only pass data across the parser boundary. Article bodies can contain arbitrary bytes."""
        if not self.process:
            self._start()
        request = {"seconds": seconds}
        if isinstance(source, Download):
            request.update(body=base64.b64encode(source.body).decode("ascii"), content_type=source.content_type)
        else:
            request["markup"] = source
        try:
            self.process.stdin.write(json.dumps(request).encode() + b"\n")
            self.process.stdin.flush()
            return json.loads(self.process.stdout.readline())
        except (json.JSONDecodeError, OSError):
            too_slow = self._stop() == -signal.SIGALRM
            raise ReadingEnded("took too long to read" if too_slow else "could not be read") from None

    def _start(self) -> None:
        code = f"import sys; sys.path[:] = {sys.path!r}; from {__name__} import _serve; _serve()"
        # In a session of its own, Ctrl-C does not end the child, and the page is not saved as one that failed.
        self.process = subprocess.Popen(
            [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
        )
        if self.process.stdout.readline() != b"ready\n":
            self._stop()
            raise OSError("the process that reads pages did not start") from None

    def _stop(self) -> int | None:
        """End the child, if there is one, and return its exit code. One that was already ending keeps its own."""
        process, self.process = self.process, None
        if not process:
            return None
        process.kill()
        with contextlib.suppress(OSError):  # What the child did not take is still waiting to be sent.
            process.stdin.close()
        process.stdout.close()
        return process.wait()


def _serve() -> None:
    """The child's side. The alarm's default action ends the process, whatever Python is doing."""
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    answers = sys.stdout.buffer
    answers.write(b"ready\n")
    answers.flush()
    for line in sys.stdin.buffer:
        request = json.loads(line)
        signal.setitimer(signal.ITIMER_REAL, request["seconds"])
        if "markup" in request:
            answer = _plain_text(request["markup"])
        else:
            body = base64.b64decode(request["body"], validate=True)
            answer = read_article(Download(body=body, content_type=request["content_type"]))
        signal.setitimer(signal.ITIMER_REAL, 0)
        answers.write(json.dumps(answer).encode() + b"\n")
        answers.flush()


class NestedTooDeeply(Exception):
    """Not one of the parser's own errors, after which it would try the next encoding."""


class _Page(BeautifulSoup):
    def pushTag(self, tag: Tag) -> None:
        super().pushTag(tag)
        if len(self.tagStack) > MAX_OPEN_TAGS:
            raise NestedTooDeeply


def read_article(response: Download) -> tuple[str | None, str | None]:
    """The article's text, or None and why the page is of no use. Some pages take hours, so call it in a BoundedReader."""
    if response.content_type and "html" not in response.content_type.lower():
        return None, "the response is not a web page"
    response = replace(response, body=_mended_utf8(response))
    try:
        page = _Page(
            response.body, "html.parser", from_encoding=_encoding(response), exclude_encodings=_slow_charset(response.body)
        )
        furniture = _inside(page.select(PAGE_FURNITURE))
        found = (node for selector in ARTICLE_SELECTORS for node in page.select(selector) if id(node) not in furniture)
        # Taken out of the page, so that a block's parents end at the article.
        article = next(found, page).extract()
        blocks = _outermost_blocks(article)
        texts = (" ".join(text for text in block.strings if id(text) not in furniture) for block in blocks)
        text = "\n".join(filter(None, map(_one_line, texts)))
    except NestedTooDeeply:
        return None, "the page has too many open tags"
    except Exception as problem:  # A publisher can send anything, and must not stop the others.
        return None, f"the page could not be read: {type(problem).__name__}"
    if not text:
        return None, "the page has no article text"
    if any(phrase in text[:300].lower() for phrase in BLOCKED_PAGE_PHRASES):
        return None, "the page asks for a browser or blocks access"
    if len(text) < MIN_ARTICLE_CHARACTERS:
        return None, "the page has too little article text"
    return storable(text), None


def _mended_utf8(response: Download) -> bytes:
    """The body, with each invalid byte read as windows-1252 when a page declared as UTF-8 has only a few. For one such
    byte the parser would read the whole page in another character set."""
    _, byte_order_mark = EncodingDetector.strip_byte_order_mark(response.body)
    in_header = DECLARED_CHARSET.search(response.content_type)
    in_meta_tag = EncodingDetector.find_declared_encoding(response.body, is_html=True)
    charset = byte_order_mark or (in_header[1].lower() if in_header else in_meta_tag)
    if charset not in ("utf-8", "utf8") or not _is_mostly_utf8(response.body):
        return response.body
    return response.body.decode("utf-8", errors="surrogateescape").translate(AS_WINDOWS_1252).encode()


def _is_mostly_utf8(body: bytes) -> bool:
    """Whether only a few bytes are invalid. When the declaration is wrong, some letters are valid UTF-8 by chance, and
    the parser has to find the character set."""
    # A replacement character that the publisher sent is valid.
    text = body.replace("\ufffd".encode(), b"?").decode("utf-8", errors="replace")
    invalid = text.count("\ufffd")
    letters = sum(not character.isascii() for character in text) - invalid
    if letters >= 3 * invalid:
        return True
    return invalid <= max(letters, 10) and bool(COMMON_IN_UTF_8.search(text)) and not SEVERAL_INVALID.search(text)


def _inside(elements: list[Tag]) -> set[int]:
    """The id() of these elements and all they hold. Removing them one by one would take hours on a long flat page."""
    inside = set()
    for element in elements:
        if id(element) not in inside:
            inside.add(id(element))
            inside.update(map(id, element.descendants))
    return inside


def _encoding(response: Download) -> str | None:
    """What a browser would go by before the page's own meta tag. The parser passes over a name it does not know."""
    _, byte_order_mark = EncodingDetector.strip_byte_order_mark(response.body)
    declared = DECLARED_CHARSET.search(response.content_type)
    charset = declared[1].lower() if declared and not _is_punycode(declared[1]) else None
    in_meta_tag = EncodingDetector.find_declared_encoding(response.body, is_html=True)
    if in_meta_tag in LATIN_1 and not _can_decode(response.body, charset):
        charset = in_meta_tag
    # On the web these names mean windows-1252, which also has the curly quotes.
    return byte_order_mark or ("windows-1252" if charset in LATIN_1 else charset)


def _can_decode(body: bytes, charset: str | None) -> bool:
    # The parser knows more names than Python, such as x-sjis and cp-1251.
    codec = UnicodeDammit("").find_codec(charset) if charset else None
    try:
        return codec is not None and body.decode(codec) is not None
    except (LookupError, ValueError):
        return False


def _slow_charset(body: bytes) -> list[str]:
    """The name in the page's own meta tag, when the parser may not go by it."""
    markup, _ = EncodingDetector.strip_byte_order_mark(body)
    declared = EncodingDetector.find_declared_encoding(markup, is_html=True)
    return [declared] if declared and _is_punycode(declared) else []


def _is_punycode(charset: str) -> bool:
    """This is for domain names. Python also reads a page with it, in time that grows with the square of the length."""
    # Python and the parser both know a name in spite of extra signs, as in puny-code.
    return re.sub("[^a-z]", "", charset.lower()) == "punycode"


def _outermost_blocks(article: Tag) -> list[Tag]:
    """The text blocks that are in no other. Looking up each one's parents would take hours on a deeply nested page."""
    if article.name in TEXT_BLOCKS:
        return [article]
    blocks, inner = [], set()
    for block in article.find_all(TEXT_BLOCKS):
        if id(block) not in inner:
            blocks.append(block)
            inner.update(id(nested) for nested in block.find_all(TEXT_BLOCKS))
    return blocks


def _one_line(text: str) -> str:
    return " ".join(text.split())


# ========================================================================
# EVIDENCE PARTS
# ========================================================================


def needs_page(observation: dict, route: str) -> bool:
    if observation["eligibility"] not in RETRIEVED or route in DIRECT_ROUTES:
        return False
    # A Hacker News post without a link is its own source.
    return observation["url"] != observation["details"].get("discussion_url")


def build_parts(
    observations: list[dict], routes: dict[str, str], pages: dict[str, dict], reader: BoundedReader
) -> list[dict]:
    """One part per observation, in an order that does not depend on how the sources listed them."""
    parts, seen, seconds_left = [], set(), dict.fromkeys(routes, MAX_SOURCE_SECONDS)
    order = ("source_id", "observation_id", "content_sha256", "position")
    for observation in sorted(observations, key=lambda row: [row[name] for name in order]):
        route = routes[observation["source_id"]]
        page_url, reason, citation_url = None, None, observation["url"]
        if observation["eligibility"] not in RETRIEVED:
            outcome, text = "skipped", None
            reason = observation["invalid_reason"] or "the observation is outside the window"
        elif route == "bls_cpi" and observation["eligibility"] == "undated" and observation.get("change") == "unchanged":
            outcome, text, reason = "skipped", None, "unchanged undated CPI observation"
        elif not needs_page(observation, route):
            outcome, text = "direct", _direct_record(observation, route, reader, seconds_left)
        else:
            page_url = canonical_url(observation["url"])
            page = pages[page_url]
            if page["text"]:
                outcome, text, citation_url = "article", page["text"], page["final_url"]
            else:
                text, reason = _source_text(observation, route, reader, seconds_left) or None, page["error"]
                outcome = "fallback" if text else "unavailable"
                if text and route == "hacker_news":
                    # The excerpt came from the submitter. We could not read the linked article.
                    citation_url = observation["details"]["discussion_url"]
        identity = [observation["observation_id"], observation["content_sha256"], outcome, text]
        parts.append(
            {
                "part_id": sha256(identity),
                "source_id": observation["source_id"],
                "position": observation["position"],
                "observation_id": observation["observation_id"],
                "observation_sha256": observation["content_sha256"],
                "outcome": outcome,
                "reason": reason,
                "page_url": page_url,
                "shared": page_url in seen,
                "citation_url": citation_url,
                "text": text,
            }
        )
        if page_url:
            seen.add(page_url)
    return parts


def _source_text(observation: dict, route: str, reader: BoundedReader, seconds_left: dict[str, float]) -> str:
    """What the source itself said, as plain text, or as it was sent when that takes too long to read."""
    text = observation["text"]
    if not isinstance(text, str):  # A source can send anything here.
        return ""
    if route in HTML_ROUTES:
        source_id, started = observation["source_id"], time.monotonic()
        seconds = min(MAX_EXCERPT_SECONDS, seconds_left[source_id])
        if seconds > 0:
            with contextlib.suppress(ReadingEnded):
                text = reader.run(seconds, text)
            seconds_left[source_id] -= time.monotonic() - started
    return text.strip()


def _plain_text(markup: str) -> str:
    try:
        return _one_line(BeautifulSoup(markup, "html.parser").get_text(" "))
    except Exception:  # The parser fails in many ways, and one row must not stop the others.
        return markup  # Broken markup is still what the source said.


def _direct_record(observation: dict, route: str, reader: BoundedReader, seconds_left: dict[str, float]) -> str:
    details = [f"{name}: {value}" for name, value in sorted(observation["details"].items()) if value not in (None, "")]
    text = _source_text(observation, route, reader, seconds_left)
    return "\n".join(filter(None, [observation["title"], text, *details]))


# ========================================================================
# ONE RUN
# ========================================================================


def retrieve(connection: psycopg.Connection, evidence_id: str) -> dict:
    """Finish the retrieval and return its private report. A finished one is only reported on."""
    batches.lock_run(connection, evidence_id)
    run = evidence.get_run(connection, evidence_id)
    if not run["schema_version"]:
        batch = batches.read_batch(connection, run["batch_id"])
        routes = {source["id"]: source["route"] for source in batch["config"]["sources"]}
        invocation = evidence.start_invocation(connection, evidence_id)
        urls = {}
        for observation in batch["observations"]:
            if needs_page(observation, routes[observation["source_id"]]):
                page_url = canonical_url(observation["url"])
                # The publisher may not serve the canonical form, so one of the given ones is asked for.
                urls[page_url] = min(urls.get(page_url, observation["url"]), observation["url"])
        finished = evidence.read_pages(connection, evidence_id)
        batches.save_reuse(connection, evidence_id, invocation, len(finished))
        fetch_pages(
            connection, run, invocation, {page_url: url for page_url, url in urls.items() if page_url not in finished}
        )
        with BoundedReader() as reader:
            parts = build_parts(batch["observations"], routes, evidence.read_pages(connection, evidence_id), reader)
        evidence.commit_evidence(connection, evidence_id, invocation, parts)
    return build_report(connection, evidence_id)


def build_report(connection: psycopg.Connection, evidence_id: str) -> dict:
    result = evidence.read_evidence(connection, evidence_id)
    parts, requests = result["parts"], result["requests"]
    attempts = {(request["invocation"], request["page_url"], request["attempt"]) for request in requests}
    requested = {page_url for _, page_url, _ in attempts}
    return {
        **{name: result[name] for name in ("evidence_id", "batch_id", "version")},
        "invocations": evidence.read_invocations(connection, evidence_id),
        "totals": {
            "observations": len(parts),
            "outcomes": Counter(part["outcome"] for part in parts),
            "reasons": Counter(part["reason"] for part in parts if part["reason"]),
            "pages": len(result["pages"]),
            "shared": sum(part["shared"] and part["page_url"] in requested for part in parts),
            "requests": len(requests),
            "request_outcomes": Counter(request["outcome"] for request in requests),
            # The first attempt after each start is not a retry, and a redirect belongs to its attempt.
            "retries": len(attempts) - len({attempt[:2] for attempt in attempts}),
            "network_ms": sum(request["network_ms"] or 0 for request in requests),
        },
        "pages": result["pages"],
        "requests": requests,
    }


# ========================================================================
# PRIMARY EXECUTION
# ========================================================================


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Retrieve private evidence for a collected batch.")
    parser.add_argument("--env-file", default=".env", help="ignored file that sets NEWS_DATABASE_URL")
    parser.add_argument("--schema", default=batches.DEFAULT_SCHEMA, help="collector, or a test_ schema")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="retrieve a new version of a batch's evidence")
    run.add_argument("batch_id")
    run.add_argument("--config", type=Path, required=True, help="private TOML file with the approved hosts")
    resume = commands.add_parser("resume", help="finish an interrupted retrieval with its frozen settings")
    resume.add_argument("evidence_id")
    show = commands.add_parser("show", help="print committed evidence as JSON")
    show.add_argument("evidence_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)

    def work(dsn: str) -> int:
        if arguments.command == "show":
            print(json.dumps(evidence.open_evidence(dsn, arguments.evidence_id, arguments.schema), indent=2))
            return 0
        policy = load_policy(arguments.config) if arguments.command == "run" else None
        with batches.connect(dsn, arguments.schema) as connection:
            for component in ("evidence", "reused_work"):
                batches.create_tables(connection, arguments.schema, component)
            if policy:
                batches.read_batch(connection, arguments.batch_id)  # Refuses an unfinished or unknown batch.
                evidence_id = evidence.create_run(connection, arguments.batch_id, policy)
            else:
                evidence_id = arguments.evidence_id
            print(f"Retrieval {evidence_id}", file=sys.stderr, flush=True)
            report = retrieve(connection, evidence_id)
        path = write_report(REPORT_FOLDER, report["evidence_id"], report)
        summary = {name: report[name] for name in ("evidence_id", "batch_id", "version")}
        print(json.dumps({**summary, "outcomes": report["totals"]["outcomes"], "report": path}))
        return 0

    return run_command("Retrieval", arguments.env_file, work)
