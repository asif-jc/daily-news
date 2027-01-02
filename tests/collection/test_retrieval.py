"""Retrieval, from a batch the collector saved to the evidence a later process reads."""

import contextlib
import gzip
import io
import json
import os
import shutil
import signal
import socket
import threading
import time
import tracemalloc
import unittest
import zlib
from collections import Counter
from pathlib import Path
from unittest import mock

import psycopg
import requests
import urllib3

from daily_news.storage import batches
from daily_news.collection import download
from daily_news.curation import model
from daily_news import retrieve
from daily_news.storage.batches import open_batch
from tests.collector_fixture import RECORDED_BATCH, Operator, disposable_database

ROOT = Path(__file__).parents[2]
ARTICLE = (ROOT / "tests/fixtures/evidence/article.html").read_bytes()
ARTICLE_TEXT = (
    "What happened\n"
    "A synthetic council met on Monday & agreed to publish its whole plan before the end of the month.\n"
    "The plan covers three invented towns.\n"
    "It costs nothing, because none of them exist.\n"
    "The synthetic mayor said that readers should be able to check every figure for themselves."
)
SITE = "https://publisher.example"


def setUpModule():
    global DSN
    database = disposable_database()
    DSN = database.__enter__()
    unittest.addModuleCleanup(database.__exit__, None, None, None)
    if DSN is None:
        raise unittest.SkipTest("Set NEWS_TEST_DATABASE_URL, or install PostgreSQL")


class FakeTransport:
    """Answers for every host below .example, in place of the network. `answers` holds one list for each address."""

    def __init__(self):
        self.answers, self.requested, self.pause_seconds = {}, [], 0
        self.active, self.most_active, self.lock = Counter(), Counter(), threading.Lock()
        self.real_lookup = socket.getaddrinfo

    def send(self, adapter, request, **_):
        host = request.url.split("/")[2]
        with self.lock:
            self.requested.append(request.url)
            self.active[host] += 1
            self.most_active[host] = max(self.most_active[host], self.active[host])
            answers = self.answers.get(request.url) or [(200, ARTICLE, {})]
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
        time.sleep(self.pause_seconds)
        with self.lock:
            self.active[host] -= 1
        if isinstance(answer, BaseException):
            raise answer
        status, body, headers = answer
        raw = urllib3.HTTPResponse(io.BytesIO(body), headers, status, preload_content=False)
        return adapter.build_response(request, raw)

    def look_up(self, host, *arguments, **options):
        if not str(host).endswith(".example"):
            return self.real_lookup(host, *arguments, **options)
        address = "10.0.0.1" if host.startswith("internal.") else "1.1.1.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]


def page(text, **headers):
    return 200, f"<main><p>{text}</p></main>".encode(), headers


def moved(url):
    return 302, b"", {"Location": url}


def feed(items):
    entries = "".join(
        f"<item><guid>{url}</guid><title>Story</title><link>{url}</link><description>{text}</description>"
        "<pubDate>Mon, 09 Mar 2026 10:00:00 GMT</pubDate></item>"
        for url, text in items
    )
    return f'<rss version="2.0"><channel><title>Synthetic</title>{entries}</channel></rss>'.encode()


def atom_feed(url, text):
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom"><title>Synthetic</title>'
        f'<entry><id>{url}</id><title>Story</title><link href="{url}"/><summary>{text}</summary>'
        "<published>2026-03-09T10:00:00Z</published></entry></feed>"
    ).encode()


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.operator = Operator(DSN)
        self.addCleanup(self.operator.close)
        self.transport = transport = FakeTransport()
        for patch in (
            mock.patch.object(requests.adapters.HTTPAdapter, "send", lambda *a, **k: transport.send(*a, **k)),
            mock.patch.object(socket, "getaddrinfo", transport.look_up),
            mock.patch.dict(os.environ, {"NEWS_DATABASE_URL": DSN}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.approve("publisher.example", "stories.example", "docs.example", "github.com")

    def approve(self, *hosts):
        (self.operator.folder / "evidence.toml").write_text(f"approved_hosts = {json.dumps(hosts)}")

    def collect(self, **sources):
        """A batch in which each source lists these (URL, text) pairs, or answers with this feed."""
        registry = ""
        for name, items in sources.items():
            registry += f'[[sources]]\nid = "{name}"\nroute = "rss"\nurl = "SITE/{name}.xml"\n'
            self.operator.site.answers[f"/{name}.xml"] = (200, items if isinstance(items, bytes) else feed(items), {})
        self.operator.write_registry(registry)
        return self.operator.run()["batch_id"]

    def command(self, *arguments, exit_code=0):
        self.errors = io.StringIO()
        with (
            contextlib.chdir(self.operator.folder),
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(self.errors),
        ):
            code = retrieve.main(["--schema", self.operator.schema, *arguments])
        self.assertEqual(code, exit_code, self.errors.getvalue())
        return json.loads(output.getvalue()) if output.getvalue() else None

    def retrieve(self, batch_id):
        return self.command("run", batch_id, "--config", "evidence.toml")

    def show(self, summary):
        return self.command("show", summary["evidence_id"])

    def totals(self, summary):
        return json.loads((self.operator.folder / summary["report"]).read_text())["totals"]

    def test_the_collected_fixture_becomes_attributable_evidence(self):
        batch_id = self.operator.run()["batch_id"]
        batch = open_batch(DSN, batch_id, self.operator.schema)
        self.assertEqual(self.operator.comparable(batch), json.loads(RECORDED_BATCH.read_text()))
        summary = self.retrieve(batch_id)
        parts = self.show(summary)["parts"]

        def rows_of(rows, digest):
            return sorted((row["source_id"], row["position"], row["observation_id"], row[digest]) for row in rows)

        self.assertEqual(rows_of(parts, "observation_sha256"), rows_of(batch["observations"], "content_sha256"))
        self.assertEqual(
            sorted(self.transport.requested),
            [
                "https://docs.example/release-notes/2026/9_10",
                "https://docs.example/release-notes/clients-drivers/synthetic-2026",
                "https://github.com/example/first",
                "https://github.com/example/second",
                SITE + "/note",
                SITE + "/shared",
                "https://stories.example/3",
                "https://stories.example/5",
            ],
        )
        markets, world = [part for part in parts if part["page_url"] == SITE + "/shared"]
        self.assertEqual((markets["source_id"], world["source_id"]), ("markets", "world"))
        self.assertEqual((markets["shared"], world["shared"]), (False, True))
        self.assertNotEqual(markets["part_id"], world["part_id"])
        for part in (markets, world):
            self.assertEqual((part["outcome"], part["text"]), ("article", ARTICLE_TEXT))

        figures = [part for part in parts if part["source_id"] == "cpi" and part["outcome"] == "direct"]
        self.assertEqual({part["citation_url"] for part in figures}, {"https://www.bls.gov/news.release/cpi.htm"})
        self.assertEqual(len({part["part_id"] for part in figures}), 3)
        self.assertEqual(
            sorted(line for part in figures for line in part["text"].splitlines() if line.startswith("value")),
            ["value: 100.900", "value: 101.000", "value: 101.500"],
        )
        self.assertEqual(summary["outcomes"], {"article": 9, "direct": 6, "skipped": 5})
        self.assertFalse({part["part_id"] for part in parts} & {part["observation_id"] for part in parts})

    def test_the_evidence_still_reconciles_when_the_model_is_offline(self):
        batch_id = self.operator.run()["batch_id"]
        evidence = self.show(self.retrieve(batch_id))
        self.transport.answers["https://model.example/v1/chat/completions"] = [requests.ConnectionError()]
        settings = {"NEWS_LLM_BASE_URL": "https://model.example/v1", "NEWS_LLM_MODEL": "synthetic"}
        part = next(part for part in evidence["parts"] if part["text"])
        with (
            mock.patch.dict(os.environ, settings),
            mock.patch.object(model, "time", mock.Mock(wraps=time, sleep=mock.Mock())),
            self.assertRaises(model.ModelError) as stopped,
        ):
            model.complete_json(
                DSN, "synthetic", [{"role": "user", "content": part["text"]}], lambda answer: None,
                run_id=evidence["evidence_id"], item_id=part["part_id"], prompt_version="1", schema=self.operator.schema,
            )
        self.assertEqual(stopped.exception.outcome, "transport")

        self.assertEqual(self.show(evidence), evidence)
        batch = open_batch(DSN, batch_id, self.operator.schema)
        self.assertEqual(self.operator.comparable(batch), json.loads(RECORDED_BATCH.read_text()))
        self.assertEqual(
            {(row["source_id"], row["position"]): row["observation_sha256"] for row in evidence["parts"]},
            {(row["source_id"], row["position"]): row["content_sha256"] for row in batch["observations"]},
        )
        with batches.connect(DSN, self.operator.schema) as connection:
            attempts = connection.execute(
                "SELECT part_id, model_attempts.outcome FROM model_attempts"
                " JOIN evidence_parts ON evidence_id = run_id AND part_id = item_id"
            ).fetchall()
        self.assertEqual(attempts, [{"part_id": part["part_id"], "outcome": "transport"}] * 3)

    def test_failures_keep_each_source_excerpt_whatever_the_order(self):
        answers = {
            "/gone": (404, b"", {}),
            "/elsewhere": moved("https://unapproved.example/story"),
            "/internal": moved("https://internal.publisher.example/story"),
            "/plain": moved("http://publisher.example/story"),
            "/followed": moved("https://www.publisher.example/story"),
            "/empty": (200, b"<html><body><div></div></body></html>", {}),
            "/blocked": page("Please enable JavaScript to go on. " * 20),
            "/short": page("Too short."),
            "/file": (200, b"%PDF", {"Content-Type": "application/pdf"}),
        }
        self.transport.answers = {SITE + path: [answer] for path, answer in answers.items()}
        refused = [
            "https://unapproved.example/a",
            "https://notpublisher.example/b",
            "http://publisher.example/c",
            "https://127.0.0.1/d",
        ]
        alpha = [(url, f"Alpha on {url}") for url in [*(SITE + path for path in answers), *refused]]
        beta_html = "&lt;p&gt;Beta &lt;b&gt;on&lt;/b&gt; gone&lt;/p&gt;"
        beta = [(SITE + "/gone?utm_source=beta", beta_html), (SITE + "/short", "")]

        def replay(alpha, beta):
            self.transport.requested.clear()
            evidence = self.show(self.retrieve(self.collect(alpha=alpha, beta=beta)))
            self.assertEqual(
                sorted(self.transport.requested),
                sorted([*(SITE + path for path in answers), "https://www.publisher.example/story"]),
            )
            self.assertEqual(len(evidence["requests"]), len(self.transport.requested))
            return [{name: value for name, value in part.items() if name != "position"} for part in evidence["parts"]]

        parts = replay(alpha, beta)
        # The same row, so the same identity, although the batch lists it elsewhere.
        self.assertEqual(replay(alpha[::-1], beta[::-1]), parts)

        reasons = {part["page_url"].removeprefix(SITE): part["reason"] for part in parts}
        self.assertEqual(
            reasons,
            {
                "/gone": "HTTP 404",
                "/elsewhere": "redirect to an address that is not allowed",
                "/internal": "redirect to an address that is not allowed",
                "/plain": "redirect to an address that is not allowed",
                "/followed": None,
                "/empty": "the page has no article text",
                "/blocked": "the page asks for a browser or blocks access",
                "/short": "the page has too little article text",
                "/file": "the response is not a web page",
                **dict.fromkeys(refused, "the address is not approved"),
            },
        )
        followed = next(part for part in parts if part["outcome"] == "article")
        self.assertEqual(followed["citation_url"], "https://www.publisher.example/story")
        for part in parts:
            if part["source_id"] == "alpha" and part is not followed:
                self.assertEqual((part["outcome"], part["text"]), ("fallback", f"Alpha on {part['citation_url']}"))
        beta_parts = {part["page_url"]: part for part in parts if part["source_id"] == "beta"}
        gone, short = beta_parts[SITE + "/gone"], beta_parts[SITE + "/short"]
        self.assertEqual((gone["outcome"], gone["text"], gone["shared"]), ("fallback", "Beta on gone", True))
        self.assertEqual(gone["citation_url"], SITE + "/gone?utm_source=beta")
        self.assertEqual((short["outcome"], short["text"]), ("unavailable", None))

    def test_an_interrupted_run_resumes_and_a_later_version_leaves_it_readable(self):
        first, second = SITE + "/1", SITE + "/2"
        batch_id = self.collect(alpha=[(first, "One"), (second, "Two")])
        batch = open_batch(DSN, batch_id, self.operator.schema)
        busy = (503, b"", {"Retry-After": "0"})
        self.transport.answers = {first: [busy, (200, ARTICLE, {})], second: [KeyboardInterrupt(), (200, ARTICLE, {})]}
        with self.assertRaises(KeyboardInterrupt):
            self.retrieve(batch_id)
        evidence_id = self.errors.getvalue().split()[1]
        self.command("show", evidence_id, exit_code=2)

        summary = self.command("resume", evidence_id)
        self.assertEqual(self.transport.requested, [first, first, second, second])
        evidence = self.show(summary)
        self.assertEqual(
            [(row["invocation"], row["url"], row["attempt"], row["outcome"]) for row in evidence["requests"]],
            [(1, first, 1, "HTTP 503"), (1, first, 2, "ok"), (1, second, 1, "interrupted"), (2, second, 1, "ok")],
        )
        totals = self.totals(summary)
        self.assertEqual((totals["requests"], totals["retries"], totals["pages"]), (4, 1, 2))
        self.assertEqual(totals["request_outcomes"], {"HTTP 503": 1, "interrupted": 1, "ok": 2})
        self.assertEqual(self.command("resume", evidence_id), summary)
        self.assertEqual(len(self.transport.requested), 4)

        self.transport.answers = {first: [(404, b"", {})]}
        later = self.show(self.retrieve(batch_id))
        self.assertEqual((evidence["version"], later["version"]), (1, 2))
        self.assertEqual(sorted(part["outcome"] for part in later["parts"]), ["article", "fallback"])
        self.assertEqual(self.show(summary), evidence)

        def input_identity(result):
            return result["batch_id"], [(row["observation_id"], row["observation_sha256"]) for row in result["parts"]]

        self.assertEqual(input_identity(later), input_identity(evidence))
        self.assertEqual(open_batch(DSN, batch_id, self.operator.schema), batch)

    def test_a_page_that_is_slow_to_read_ends_at_the_limit_and_is_not_fetched_again(self):
        # In the first the search for a character set is slow, in the second the parser. Both take many seconds.
        charsets, tags = b"<metaxcharset=" * 8000, b"<br>" * 40_000 + b"</p>" * 40_000
        urls = [f"{SITE}/{number}" for number in range(5)]
        self.transport.answers = {
            urls[0]: [(200, charsets, {})],
            urls[1]: [(200, tags, {})],
            urls[2]: [(200, b"<div>" * 2001, {})],
            urls[4]: [KeyboardInterrupt(), (200, ARTICLE, {})],
        }
        elsewhere = "https://stories.example/1"
        batch_id = self.collect(alpha=[(url, f"Alpha on {url}") for url in [*urls, elsewhere]])
        started = time.monotonic()
        with mock.patch.object(retrieve, "MAX_READING_SECONDS", 1), self.assertRaises(KeyboardInterrupt):
            self.retrieve(batch_id)
        self.assertLess(time.monotonic() - started, 6)
        evidence_id = self.errors.getvalue().split()[1]

        self.transport.requested.clear()
        parts = {part["page_url"]: part for part in self.show(self.command("resume", evidence_id))["parts"]}
        self.assertEqual(self.transport.requested, [urls[4]])
        slow, nested = "the page took too long to read", "the page has too many open tags"
        for url, reason in ((urls[0], slow), (urls[1], slow), (urls[2], nested)):
            self.assertEqual(
                [parts[url][name] for name in ("outcome", "reason", "text", "citation_url")],
                ["fallback", reason, f"Alpha on {url}", url],
            )
        for url in (urls[3], urls[4], elsewhere):
            self.assertEqual((parts[url]["outcome"], parts[url]["text"]), ("article", ARTICLE_TEXT))

    def test_excerpts_that_are_slow_to_read_are_kept_as_sent(self):
        slow = "&lt;div&gt;&lt;p&gt;x&lt;/p&gt;\n" * 20_000  # Reading one to the end takes seconds.
        plain = "&lt;p&gt;Read &lt;b&gt;in&lt;/b&gt; time&lt;/p&gt;"
        many = [f"{SITE}/many/{number}" for number in range(4)]
        one, beside, elsewhere = SITE + "/one", SITE + "/beside", SITE + "/elsewhere"
        self.transport.answers = {url: [(404, b"", {})] for url in [*many, one, beside, elsewhere]}
        batch_id = self.collect(
            alpha=[(url, slow) for url in many], beta=[(one, slow), (beside, plain)], gamma=[(elsewhere, plain)]
        )
        started = time.monotonic()
        with (
            mock.patch.object(retrieve, "MAX_EXCERPT_SECONDS", 0.5),
            mock.patch.object(retrieve, "MAX_SOURCE_SECONDS", 1),
        ):
            parts = {part["page_url"]: part for part in self.show(self.retrieve(batch_id))["parts"]}
        self.assertLess(time.monotonic() - started, 10)  # Without a limit, 17 seconds.
        self.assertEqual({(part["outcome"], part["reason"]) for part in parts.values()}, {("fallback", "HTTP 404")})
        sent = {row["url"]: row["text"] for row in open_batch(DSN, batch_id, self.operator.schema)["observations"]}
        for url in [*many, one]:
            self.assertIn("<div>", sent[url])
            self.assertEqual(parts[url]["text"], sent[url].strip())
        for url in (beside, elsewhere):
            self.assertEqual(parts[url]["text"], "Read in time")

    def test_requests_to_one_host_and_retries_are_bounded(self):
        self.approve("publisher.example", "a.example", "b.example", "c.example")
        items = [(f"{SITE}/{number}", "") for number in range(4)]
        for host in "abc":
            url = f"https://{host}.example/moved"
            items.append((url, ""))
            self.transport.answers[url] = [moved(f"{SITE}/{host}")]
        self.transport.answers[SITE + "/0"] = [(503, b"", {"Retry-After": "0"})]
        self.transport.answers[SITE + "/1"] = [(503, b"", {"Retry-After": "20"})]
        self.transport.pause_seconds = 0.1
        batch_id = self.collect(alpha=items)
        with mock.patch.object(retrieve, "MAX_PAGE_SECONDS", 10):
            totals = self.totals(self.retrieve(batch_id))
        self.assertEqual(self.transport.most_active["publisher.example"], 2)
        self.assertEqual(self.transport.requested.count(SITE + "/0"), 3)
        self.assertEqual(self.transport.requested.count(SITE + "/1"), 1)  # The wait would not fit.
        self.assertEqual((totals["requests"], totals["retries"]), (len(self.transport.requested), 2))

    def test_odd_rows_and_addresses_do_not_stop_the_others(self):
        long_url = SITE + "/" + "".join(f"{number:x}" for number in range(3000))
        similar = [(f"{SITE}/story.php?{query}", "") for query in ("1", "2", "t=caf%E9", "t=caf%E8")]
        loop, digits = SITE + "/loop", SITE + "/digits"
        # More digits than Python agrees to read. In an RSS feed they would already stop the collector.
        reference = "#" + "9" * 5000 + ";"
        self.transport.answers = {
            loop: [moved(loop)],
            SITE + "/bad": [moved("https://[bad")],
            digits: [(404, b"", {})],
        }
        batch_id = self.collect(
            alpha=[(long_url, ""), *similar, (loop, "&lt;![odd[ text"), (SITE + "/bad", "")],
            beta=atom_feed(digits, "&amp;" + reference),
        )
        parts = {part["citation_url"]: part for part in self.show(self.retrieve(batch_id))["parts"]}
        for url in (long_url, *(url for url, _ in similar)):
            self.assertEqual((parts[url]["outcome"], parts[url]["shared"]), ("article", False))
        self.assertEqual((parts[loop]["reason"], parts[SITE + "/bad"]["reason"]), ("too many redirects", "ValueError"))
        self.assertEqual(parts[loop]["text"], "<![odd[ text")
        self.assertEqual((parts[digits]["outcome"], parts[digits]["text"]), ("fallback", "&" + reference))

    def test_committed_evidence_refuses_changes(self):
        self.retrieve(self.collect(alpha=[(SITE + "/1", "One")]))
        with psycopg.connect(DSN, autocommit=True, options=f"-c search_path={self.operator.schema}") as connection:
            for table in ("evidence_runs", "evidence_requests", "evidence_pages", "evidence_parts", "evidence"):
                for statement in (
                    f"UPDATE {table} SET evidence_id = evidence_id",
                    f"DELETE FROM {table}",
                    f"TRUNCATE {table} CASCADE",
                ):
                    with self.subTest(statement), self.assertRaisesRegex(psycopg.errors.RaiseException, "cannot change"):
                        connection.execute(statement)

    def test_an_unknown_batch_or_an_unclear_policy_is_refused(self):
        batch_id = self.collect(alpha=[(SITE + "/1", "One")])
        self.command("run", self.operator.schema.ljust(36, "0"), "--config", "evidence.toml", exit_code=2)
        self.command("run", "00000000-0000-0000-0000-000000000000", "--config", "evidence.toml", exit_code=2)
        for policy in ("", 'approved_hosts = ["com"]', 'approved_hosts = ["a.example"]\nother = 1'):
            (self.operator.folder / "evidence.toml").write_text(policy)
            self.command("run", batch_id, "--config", "evidence.toml", exit_code=2)
        self.assertEqual(self.transport.requested, [])
        retrieve.load_policy(ROOT / "deploy/01-config/evidence.example.toml")


class BoundedReaderTests(unittest.TestCase):
    def test_the_process_ends_on_every_path_and_the_next_reading_gets_a_new_one(self):
        with retrieve.BoundedReader() as reader:
            self.assertEqual(reader.run(10, "<b>four</b>"), "four")
            first = reader.process
            self.assertEqual(reader.run(10, "three"), "three")
            self.assertIs(reader.process, first)
            with self.assertRaisesRegex(retrieve.ReadingEnded, "took too long to read"):
                reader.run(0.001, "<br>" * 40000)
            self.assertEqual(first.returncode, -signal.SIGALRM)
            reader.run(10, "")
            crashed = reader.process
            crashed.kill()
            crashed.wait()
            with self.assertRaisesRegex(retrieve.ReadingEnded, "could not be read"):
                reader.run(10, "unread")
            self.assertEqual(crashed.returncode, -signal.SIGKILL)
            self.assertEqual(reader.run(10, "<b>four</b>"), "four")
            last = reader.process
        self.assertIsNotNone(last.returncode)

    def test_a_reader_that_cannot_start_is_no_fault_of_the_page(self):
        with mock.patch.object(retrieve.sys, "executable", shutil.which("true")), retrieve.BoundedReader() as reader:
            with self.assertRaisesRegex(OSError, "did not start"):
                reader.run(10, "")


class ArticleTests(unittest.TestCase):
    def test_a_nested_page_gives_each_block_once(self):
        nested = b"<blockquote><p>outer</p><ul><li>inner</li></ul></blockquote><p>next</p>"
        text, error = retrieve.read_article(download.Download(nested + b"<div><p>x</p>\n" * 1000))
        self.assertIsNone(error)
        self.assertEqual(text, "outer inner\nnext" + "\nx" * 1000)

    def test_an_article_that_is_itself_a_text_block_is_read(self):
        first, second = "The first synthetic paragraph. " * 10, "The second synthetic paragraph. " * 10
        cells = f"<tr><td><p>{first}</p><p>{second}</p></td></tr>"
        paragraphs = f'<p class="post-content">{first}</p><p class="post-content">{second}</p>'
        for body, separator in (
            (f'<p>Menu</p><table class="post-content">{cells}</table>', " "),
            (f'<p>Menu</p><blockquote class="story-body"><p>{first}</p>{second}</blockquote>', " "),
            (paragraphs, "\n"),
            (f'<p>Menu</p><main>{paragraphs}</main>', "\n"),
        ):
            with self.subTest(body[:40]):
                text = first.strip() + separator + second.strip()
                self.assertEqual(retrieve.read_article(download.Download(body.encode())), (text, None))

    def test_a_page_nested_too_deeply_is_refused_in_time(self):
        for content_type in ("", "text/html; charset=no-such-set"):
            with self.subTest(content_type):
                response = download.Download(b"<div><p>x</p>\n" * 40_000, content_type=content_type)
                started = time.monotonic()
                self.assertEqual(retrieve.read_article(response), (None, "the page has too many open tags"))
                self.assertLess(time.monotonic() - started, 5)  # Reading it to the end took 20 seconds.

    def test_a_long_flat_page_is_read_in_time(self):
        response = download.Download(b"<p>x</p><script></script>" * 40_000)
        started = time.monotonic()
        self.assertEqual(retrieve.read_article(response), ("\n".join("x" * 40_000), None))
        self.assertLess(time.monotonic() - started, 8)  # Removing the scripts one by one took 17 seconds.

    def test_page_furniture_is_left_out(self):
        text = "The synthetic council met. " * 10
        form = "<form><article><p>Subscribe</p></article><p>Send</p></form>"
        body = f"{form}<main><nav><ul><li>Menu</li></ul></nav><p>{text}<script>x</script><style>y</style></p>{form}</main>"
        self.assertEqual(retrieve.read_article(download.Download(body.encode())), (text.strip(), None))

    def test_punycode_is_not_used_as_a_character_set(self):
        text = "The synthetic council met. " * 10
        for name in ("punycode", "Puny-Code", "-punycode-"):
            for content_type, meta in ((f"text/html; charset={name}", ""), ("text/html", f'<meta charset="{name}">')):
                with self.subTest(content_type, meta=meta):
                    body = f"{meta}<p>{text}</p>-" + "a" * 800_000
                    response = download.Download(body.encode(), content_type=content_type)
                    started = time.monotonic()
                    self.assertEqual(retrieve.read_article(response), (text.strip(), None))
                    self.assertLess(time.monotonic() - started, 8)  # Decoding took 20 seconds.

    def test_the_declared_character_set_is_used(self):
        russian, quoted = "Синтетический совет собрался. " * 10, "The council\u2019s \u201cplan\u201d is ready. " * 10
        japanese, old_meta = "架空の議会が集まりました。" * 20, b'<meta charset="iso-8859-1">'
        for content_type, encoding, start, text in (
            ("text/html; charset=windows-1251", "windows-1251", b"", russian),
            ("text/html; charset=cp-1251", "windows-1251", old_meta, russian),
            ("text/html; charset=x-sjis", "shift-jis", old_meta, japanese),
            ('text/html; Charset="UTF-8"', "utf-8", old_meta, russian),
            ("text/html; charset=ISO-8859-1", "windows-1252", b"", quoted),
            ("text/html; charset=latin1", "windows-1252", b"", quoted),
            ("text/html", "windows-1252", old_meta, quoted),
            ("text/html", "windows-1252", b'<meta charset="Latin-1">', quoted),
            ("text/html; charset=utf-8", "windows-1252", old_meta, quoted),
            ("text/html; charset=windows-1251", "utf-8", b"\xef\xbb\xbf", russian),
            ("text/html; charset=no-such-set", "utf-8", b"", russian),
            ("text/html; charset=\0\xe9", "utf-8", b"", russian),
            ("text/html; charset=", "utf-8", b"", russian),
        ):
            with self.subTest(content_type, start=start):
                body = start + f"<main><p>{text}</p></main>".encode(encoding)
                response = download.Download(body, content_type=content_type)
                self.assertEqual(retrieve.read_article(response), (text.strip(), None))


    def test_a_few_invalid_bytes_do_not_change_the_character_set(self):
        text = "The council\u2019s plan is ready. " + "It costs nothing at all. " * 10
        utf8, meta = "text/html; charset=utf-8", b'<meta charset="utf-8">'
        for content_type, start in (
            (utf8, b""),
            ("text/html", meta),
            ("text/html", b"\xef\xbb\xbf"),
            (utf8, b'<meta charset="iso-8859-1">'),
        ):
            with self.subTest(content_type, start=start):
                body = start + b'<meta name="description" content="caf\xc3">' + f"<p>{text}</p>".encode()
                response = download.Download(body, content_type=content_type)
                self.assertEqual(retrieve.read_article(response), (text.strip(), None))
        in_article = download.Download(f"<p>{text}".encode() + b"caf\xc3</p>", content_type=utf8)
        self.assertEqual(retrieve.read_article(in_article), (text + "caf\u00c3", None))

    def test_a_repeated_cut_description_does_not_change_the_character_set(self):
        text = "The council\u2019s plan is ready. " + "It costs nothing at all. " * 10
        for cut in (b"caf\xc3", b"plan\xe2\x80", b"plan \xf0\x9f\x98"):
            with self.subTest(cut):
                metas = b"".join(b'<meta name="%s" content="%s">' % (name, cut) for name in (b"a", b"b", b"c"))
                body = metas + f"<main><p>{text}</p></main><footer>\u00a9 The council</footer>".encode()
                response = download.Download(body, content_type="text/html; charset=utf-8")
                self.assertEqual(retrieve.read_article(response), (text.strip(), None))

    def test_windows_1252_text_in_a_utf_8_page_is_read(self):
        menu = "<nav>\u00c9conomie, Sant\u00e9, Caf\u00e9, Mus\u00e9e, Th\u00e9\u00e2tre</nav>".encode()
        for repeats in (1, 10):  # Fewer invalid bytes than valid letters, and more.
            text = "The council\u2019s \u201cplan\u201d is ready. " * repeats + "It costs nothing at all. " * 10
            with self.subTest(repeats):
                body = menu + f"<main><p>{text}</p></main>".encode("windows-1252")
                response = download.Download(body, content_type="text/html; charset=utf-8")
                self.assertEqual(retrieve.read_article(response), (text.strip(), None))

    def test_an_invalid_byte_without_a_meaning_is_replaced(self):
        text = "The council\u2019s plan is ready. " + "It costs nothing at all. " * 10
        for byte in (b"\x81", b"\x8d", b"\x8f", b"\x90", b"\x9d"):
            with self.subTest(byte):
                body = f"<p>{text}".encode() + byte + b"</p>"
                response = download.Download(body, content_type="text/html; charset=utf-8")
                self.assertEqual(retrieve.read_article(response), (text + "\ufffd", None))

    def test_a_page_that_is_wrongly_declared_as_utf_8_is_still_read(self):
        # The last two characters of the quoted text are valid UTF-8 by chance.
        quoted = "The council\u2019s \u201cplan\u201d is ready. " * 10 + "\xc9\xbb"
        russian = "Синтетический совет собрался. " * 10
        for text, encoding in ((quoted, "windows-1252"), (russian, "windows-1251")):
            for content_type, meta in (("text/html; charset=utf-8", ""), ("text/html", '<meta charset="utf-8">')):
                with self.subTest(encoding, meta=meta):
                    body = f"{meta}<p>{text}</p>".encode(encoding)
                    response = download.Download(body, content_type=content_type)
                    self.assertEqual(retrieve.read_article(response), (text.strip(), None))

    def test_a_few_letters_in_another_character_set_are_not_taken_for_utf_8(self):
        # In each, some of the bytes are valid UTF-8 by chance.
        for words, encoding in (
            ("\u201eSpa\u00df\u201c", "windows-1252"),
            ("A IRM\u00c3\u201d de S\u00e3o Jos\u00e9", "windows-1252"),
            ("\u00abГруппа \u00abВ\u00bb", "windows-1251"),
            ("Вінниця", "windows-1251"),
            ("місці", "koi8-u"),
            ("Λύκειο \u00abΒ\u00bb", "windows-1253"),
            ("短い記事と値", "euc_jp"),
            ("ﾂｰﾙとﾃｽﾄ", "shift_jis"),
            ("中国的道路", "gb18030"),
            ("5천 명이 모였다", "cp949"),
            ("臺北的道路", "big5"),
            ("รายงาน", "cp874"),
        ):
            with self.subTest(words, encoding=encoding):
                body = f"<p>{words}</p>".encode(encoding)
                response = download.Download(body, content_type="text/html; charset=utf-8")
                with self.assertRaises(UnicodeDecodeError):
                    body.decode()
                self.assertEqual(retrieve._mended_utf8(response), body)


class DownloadBoundTests(unittest.TestCase):
    def serve(self, *pieces, pause_seconds=0, length=1000, encoding="identity", framing=None):
        """One real HTTP answer, sent piece by piece."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def answer():
            connection, _ = listener.accept()
            with connection, contextlib.suppress(OSError):
                connection.recv(65536)
                headers = f"{framing or f'Content-Length: {length}'}\r\nContent-Encoding: {encoding}"
                connection.sendall(f"HTTP/1.1 200 OK\r\n{headers}\r\n\r\n".encode())
                for piece in pieces:
                    connection.sendall(piece)
                    time.sleep(pause_seconds)

        threading.Thread(target=answer, daemon=True).start()
        return f"http://127.0.0.1:{listener.getsockname()[1]}/"

    def test_a_trickle_ends_at_the_deadline(self):
        # The gzip header announces a file name, so nothing is decoded until the name ends.
        for encoding, start in (("identity", b"x"), ("gzip", b"\x1f\x8b\x08\x08" + bytes(6))):
            with self.subTest(encoding):
                url = self.serve(start, *[b"x"] * 100, pause_seconds=0.05, encoding=encoding)
                started = time.monotonic()
                response = download.request_once(url, {}, started + 0.3)
                self.assertEqual(response.error, "response too slow")
                self.assertLess(time.monotonic() - started, 2)

    def test_a_trickle_around_the_body_ends_at_the_deadline(self):
        chunked = "Transfer-Encoding: chunked"
        for name, framing, start in (
            ("chunk size", chunked, b"1;"),
            ("trailers", chunked, b"1\r\nx\r\n0\r\nTrailer: "),
            ("no end", "Connection: close", b"x"),
        ):
            with self.subTest(name):
                # The last one sends nothing more, so its half body would look complete after the cut.
                more = [] if name == "no end" else [b"x"] * 100
                url = self.serve(start, *more, b"", pause_seconds=0.05 if more else 3, framing=framing)
                started = time.monotonic()
                response = download.request_once(url, {}, started + 0.3)
                self.assertEqual((response.error, response.temporary), ("response too slow", False))
                self.assertLess(time.monotonic() - started, 2)

    def test_a_compressed_body_is_decoded_within_the_size_limit(self):
        text = b"synthetic " * 20000
        for encoding, body in (("gzip", gzip.compress(text)), ("deflate", zlib.compress(text))):
            with self.subTest(encoding):
                url = self.serve(body, length=len(body), encoding=encoding)
                self.assertEqual(download.request_once(url, {}, time.monotonic() + 10).body, text)
                url = self.serve(body, length=len(body), encoding=encoding)
                with mock.patch.object(download, "MAX_DOWNLOAD_BYTES", len(text) - 1):
                    large = download.request_once(url, {}, time.monotonic() + 10)
                self.assertEqual(large.error, "response too large")

    def test_a_small_compressed_body_does_not_fill_the_memory(self):
        body = gzip.compress(bytes(50_000_000))
        url = self.serve(body, length=len(body), encoding="gzip")
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with mock.patch.object(download, "MAX_DOWNLOAD_BYTES", 1_000_000):
            large = download.request_once(url, {}, time.monotonic() + 10)
        self.assertEqual(large.error, "response too large")
        self.assertLess(tracemalloc.get_traced_memory()[1], 10_000_000)

    def test_a_body_that_is_too_large_or_cut_short_is_not_kept(self):
        with mock.patch.object(download, "MAX_DOWNLOAD_BYTES", 500):
            large = download.request_once(self.serve(b"x" * 1000), {}, time.monotonic() + 10)
        self.assertEqual((large.error, large.temporary), ("response too large", False))
        cut_short = download.request_once(self.serve(b"x" * 400), {}, time.monotonic() + 10)
        self.assertEqual((cut_short.error, cut_short.temporary), ("ProtocolError", True))
