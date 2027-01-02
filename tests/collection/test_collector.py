"""The collector, from its command to the batch a later process reads."""

import hashlib
import json
import subprocess
import sys
import unittest
from collections import Counter
from pathlib import Path

import psycopg

from daily_news.collection.config import load_config
from daily_news.collection.download import _may_follow, download
from daily_news.collection.routes import ROUTES
from tests.collector_fixture import RECORDED_BATCH, WINDOW_END, Operator, SyntheticSite, disposable_database

ROOT = Path(__file__).parents[2]
NEXT_DAY = "2026-03-10T18:00:00+00:00"


def setUpModule():
    global DSN
    database = disposable_database()
    DSN = database.__enter__()
    unittest.addModuleCleanup(database.__exit__, None, None, None)
    if DSN is None:
        raise unittest.SkipTest("Set NEWS_TEST_DATABASE_URL, or install PostgreSQL")


def by_source(rows):
    return {row["source_id"]: row for row in rows}


def feed(*items):
    entries = "".join(
        f"<item><guid>{key}</guid><title>{key}</title><link>https://publisher.example/{key}</link>"
        f"<pubDate>{date}</pubDate></item>"
        for key, date in items
    )
    return f'<rss version="2.0"><channel><title>Synthetic</title>{entries}</channel></rss>'.encode()


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.operator = Operator(DSN)
        self.addCleanup(self.operator.close)
        self.site = self.operator.site

    def rows(self, batch, source_id):
        return [row for row in batch["observations"] if row["source_id"] == source_id]

    def answer(self, path, body, status=200, **headers):
        self.site.answers[path] = (status, body if isinstance(body, bytes) else json.dumps(body).encode(), headers)

    def test_every_route_is_saved_in_one_frozen_batch(self):
        summary = self.operator.run()
        batch = self.operator.show(summary)
        self.assertEqual(batch["schema_version"], 1)
        self.assertEqual(batch["batch_id"], summary["batch_id"])
        self.assertEqual(batch["window"], {"start": "2026-03-08T18:00:00+00:00", "end": WINDOW_END})
        self.assertEqual(batch["config"], load_config(self.operator.folder / "registry.toml"))
        enabled = {source["id"] for source in batch["config"]["sources"] if source["enabled"]}
        self.assertEqual({source["source_id"]: source["status"] for source in batch["sources"]}, dict.fromkeys(enabled, "ok"))
        self.assertEqual({row["source_id"] for row in batch["observations"]}, enabled)
        self.assertEqual(self.operator.comparable(batch), json.loads(RECORDED_BATCH.read_text()))

    def test_another_feed_needs_only_configuration(self):
        registry = (self.operator.folder / "registry.toml").read_text()
        self.operator.write_registry(registry + '\n[[sources]]\nid = "added"\nroute = "rss"\nurl = "SITE/added.xml"\n')
        self.answer("/added.xml", feed(("added-1", "Mon, 09 Mar 2026 10:00:00 GMT")))
        batch = self.operator.show(self.operator.run())
        self.assertEqual([row["title"] for row in self.rows(batch, "added")], ["added-1"])

    def test_shared_urls_periods_revisions_and_invalid_rows_stay_apart(self):
        batch = self.operator.show(self.operator.run())
        shared = [row for row in batch["observations"] if row["url"] == "https://publisher.example/shared"]
        self.assertEqual({row["source_id"] for row in shared}, {"world", "markets"})
        self.assertEqual(len({row["observation_id"] for row in shared}), 2)

        february, january, january_revised, december = figures = self.rows(batch, "cpi")
        self.assertEqual(len({row["url"] for row in figures}), 1)
        self.assertNotEqual(february["observation_id"], january["observation_id"])
        self.assertEqual(january_revised["observation_id"], january["observation_id"])
        self.assertEqual((january["change"], january_revised["change"]), ("new", "revised"))
        self.assertEqual(january_revised["previous_sha256"], january["content_sha256"])
        self.assertEqual([row["eligibility"] for row in figures], ["undated", "undated", "undated", "invalid"])
        self.assertEqual(december["invalid_reason"], "the value is not a number")
        self.assertEqual([row["eligibility"] for row in self.rows(batch, "world")], ["eligible", "invalid", "outside_window"])

        revised = json.loads(self.site.file("/bls_cpi.json"))
        revised["Results"]["series"][0]["data"][0]["value"] = "101.600"
        self.answer("/bls_cpi.json", revised)
        later = self.rows(self.operator.show(self.operator.run(NEXT_DAY)), "cpi")
        self.assertEqual(later[0]["observation_id"], february["observation_id"])
        self.assertEqual((later[0]["change"], later[0]["previous_sha256"]), ("revised", february["content_sha256"]))
        self.assertEqual([row["change"] for row in later[1:]], ["unchanged"] * 3)
        self.assertEqual([row["previous_sha256"] for row in later], [february["content_sha256"], *(row["content_sha256"] for row in later[1:])])

        revised["Results"]["series"][0]["data"][2]["value"] = "101.100"
        self.answer("/bls_cpi.json", revised)
        last = self.rows(self.operator.show(self.operator.run("2026-03-11T18:00:00+00:00")), "cpi")
        self.assertEqual([row["change"] for row in last], ["unchanged", "unchanged", "revised", "unchanged"])
        self.assertEqual(last[2]["previous_sha256"], january_revised["content_sha256"])

    def test_an_interrupted_run_resumes_and_later_runs_leave_it_alone(self):
        self.operator.run("2026-03-08T18:00:00+00:00")
        stories = json.loads(self.site.file("/hacker_news.json"))["hits"]
        churned = [{**story, "objectID": story["objectID"] + "9"} for story in stories[:2]] + stories[2:]
        self.answer("/hacker_news.json", {"hits": churned})
        self.site.requests.clear()

        self.site.held = "/markets.xml"
        process = self.operator.start("run", "--config", "registry.toml", "--window-end", WINDOW_END)
        self.assertTrue(self.site.waiting.wait(30))
        process.kill()
        run_id = process.communicate()[1].split()[1]
        self.site.held = None

        summary = self.operator.command("resume", run_id)
        self.assertEqual(self.site.fetches("/world.xml"), 1)
        self.assertEqual(self.site.fetches("/markets.xml"), 2)
        sources = by_source(self.operator.report(summary)["sources"])
        self.assertTrue(sources["world"]["reused"])
        self.assertEqual((sources["markets"]["status"], sources["markets"]["resumed"]), ("ok", True))
        self.assertEqual([attempt["outcome"] for attempt in sources["markets"]["attempts"]], ["interrupted", "ok"])

        batch = self.operator.show(summary)
        listing = by_source(batch["sources"])["hacker-news"]
        self.assertEqual((listing["listed"], listing["saved"], listing["coverage"]), (4, 3, "gap"))
        self.assertEqual(listing["coverage_reason"], "1 of 3 rows were also in the last batch")

        self.answer("/world.xml", feed(("other", "Tue, 10 Mar 2026 10:00:00 GMT")))
        self.assertNotEqual(self.operator.run(NEXT_DAY)["batch_id"], summary["batch_id"])
        self.assertEqual(self.operator.show(summary), batch)
        self.site.requests.clear()
        self.assertEqual(self.operator.command("resume", run_id), summary)
        self.assertEqual(self.site.requests, [])

    def test_a_committed_batch_refuses_changes(self):
        batch_id = self.operator.run()["batch_id"]
        with psycopg.connect(DSN, autocommit=True, options=f"-c search_path={self.operator.schema}") as connection:
            for statement in (
                "UPDATE observations SET change = 'new' WHERE batch_id = %s",
                "DELETE FROM batches WHERE batch_id = %s",
                "UPDATE runs SET config = '{}' WHERE batch_id = %s",
                "INSERT INTO source_results SELECT batch_id, 'late', 1, 'ok', NULL, 0, 'gap', '', 0"
                " FROM batches WHERE batch_id = %s",
                "UPDATE attempts SET outcome = 'late' WHERE run_id = (SELECT run_id FROM runs WHERE batch_id = %s)",
                "DELETE FROM attempts WHERE run_id = (SELECT run_id FROM runs WHERE batch_id = %s)",
                "INSERT INTO attempts (run_id, invocation, source_id) SELECT run_id, 1, 'late' FROM runs WHERE batch_id = %s",
                "TRUNCATE observations",
                "TRUNCATE batches",
                "TRUNCATE attempts",
                "TRUNCATE source_results CASCADE",
                "TRUNCATE runs CASCADE",
            ):
                with self.subTest(statement), self.assertRaisesRegex(psycopg.errors.RaiseException, "cannot change"):
                    connection.execute(statement, (batch_id,) * statement.count("%s"))

    def test_the_report_accounts_for_empty_partial_and_failed_sources(self):
        self.answer("/world.xml", feed())
        self.answer("/markets.xml", self.site.file("/markets.xml")[:-60])
        self.answer("/hacker_news.json", b"", 503, **{"Retry-After": "0"})
        self.answer("/github_releases.json", b"", 403)
        self.answer("/github_trending.html", b"<html>A different page</html>")
        summary = self.operator.run()
        report, batch = self.operator.report(summary), self.operator.show(summary)
        sources = by_source(report["sources"])
        self.assertEqual(
            {name: source["status"] for name, source in sources.items()},
            {
                "world": "empty", "markets": "partial", "hacker-news": "failed", "releases": "failed",
                "trending": "failed", "cpi": "ok", "papers": "ok", "snowflake": "ok",
            },
        )
        outcomes = {name: [attempt["outcome"] for attempt in source["attempts"]] for name, source in sources.items()}
        self.assertEqual(outcomes["hacker-news"], ["HTTP 503"] * 3)
        self.assertEqual(outcomes["releases"], ["HTTP 403"])
        self.assertEqual(sum(map(len, outcomes.values())), len(self.site.requests))
        self.assertEqual({sources[name]["coverage"] for name in ("markets", "hacker-news", "trending")}, {"gap"})

        totals = report["totals"]
        self.assertEqual(report["status"], "partial")
        self.assertEqual(totals["sources"], {"empty": 1, "failed": 3, "ok": 3, "partial": 1})
        self.assertEqual(totals["retries"], 2)
        self.assertEqual(totals["observations"], len(batch["observations"]))
        self.assertEqual(totals["eligibility"], Counter(row["eligibility"] for row in batch["observations"]))
        for source in report["sources"]:
            self.assertEqual(source["saved"], len(self.rows(batch, source["source_id"])))
        self.assertGreaterEqual(report["invocations"][0]["elapsed_seconds"] * 1000, totals["network_ms"])

    def test_a_failed_batch_differs_from_an_empty_one(self):
        self.operator.write_registry('[[sources]]\nid = "only"\nroute = "rss"\nurl = "SITE/only.xml"\n')
        self.answer("/only.xml", feed())
        empty = self.operator.run()
        self.answer("/only.xml", b"", 404)
        failed = self.operator.run(NEXT_DAY, exit_code=1)
        for summary, status in ((empty, "empty"), (failed, "failed")):
            batch = self.operator.show(summary)
            self.assertEqual((batch["status"], batch["sources"][0]["status"]), (status, status))
            self.assertEqual(batch["observations"], [])

    def test_only_a_feed_sorted_by_date_reaches_back_to_the_start_of_the_window(self):
        self.operator.write_registry('[[sources]]\nid = "only"\nroute = "rss"\nurl = "SITE/only.xml"\n')
        early, late, old = (
            ("early", "Mon, 09 Mar 2026 10:00:00 GMT"),
            ("late", "Mon, 09 Mar 2026 11:00:00 GMT"),
            ("old", "Mon, 02 Mar 2026 10:00:00 GMT"),
        )
        for items, coverage in (((early, late, old), "unknown"), ((late, early, old), "complete")):
            with self.subTest(coverage=coverage):
                self.answer("/only.xml", feed(*items))
                batch = self.operator.show(self.operator.run())
                self.assertEqual(batch["sources"][0]["coverage"], coverage)

    def test_one_unusable_row_or_source_does_not_stop_the_others(self):
        odd = {"objectID": "1", "title": "Odd \0 \ud800 text", "points": float("inf"), "num_comments": float("nan")}
        nested = {"objectID": "3", "title": "Nested", "story_text": ["\0", {"\0key": "\0"}]}
        self.answer("/hacker_news.json", {"hits": [odd, nested, {"objectID": "2", "title": 3}]})
        self.answer("/hugging_face_papers.json", {"unexpected": "shape"})
        batch = self.operator.show(self.operator.run())
        sources = by_source(batch["sources"])
        self.assertEqual((sources["hacker-news"]["status"], sources["papers"]["status"]), ("partial", "failed"))
        cleaned_odd, cleaned_nested = self.rows(batch, "hacker-news")
        self.assertEqual(cleaned_odd["title"], "Odd  ? text")
        self.assertEqual(cleaned_odd["metrics"], {"points": None, "comments": None})
        self.assertEqual(cleaned_nested["text"], ["", {"key": ""}])
        self.assertEqual(sources["snowflake"]["status"], "ok")

    def test_a_malformed_redirect_or_header_fails_only_its_own_source(self):
        registry = (self.operator.folder / "registry.toml").read_text()
        self.operator.write_registry(registry.replace("synthetic-reader", "\\u2603"))
        self.answer("/world.xml", b"", 302, Location="http://[bad")
        self.answer("/hugging_face_papers.json", b"", 302, Location="http://a..b/")
        self.answer("/github_releases.json", b"", 403, **{"Retry-After": "9" * 5000})
        batch = self.operator.show(self.operator.run())
        sources = by_source(batch["sources"])
        failed = {name for name, source in sources.items() if source["status"] == "failed"}
        self.assertEqual(failed, {"world", "markets", "papers", "releases"})
        self.assertEqual({source["status"] for name, source in sources.items() if name not in failed}, {"ok"})
        self.assertEqual({len(sources[name]["attempts"]) for name in failed}, {1})
        self.assertEqual((sources["world"]["error"], sources["releases"]["error"]), ("ValueError", "HTTP 403"))

    def test_the_fixture_leaves_the_current_publisher_alone(self):
        def public_files():
            folders = ("site", "deploy", ".github", "src/daily_news/legacy")
            return {
                str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                for folder in folders
                for path in (ROOT / folder).rglob("*")
                if path.is_file() and "__pycache__" not in path.parts
            }

        before = public_files()
        self.assertIn(str(ROOT / "site/release.json"), before)
        self.assertIn(str(ROOT / "src/daily_news/legacy/dagster_defs.py"), before)
        batch = self.operator.show(self.operator.run())
        self.assertEqual(batch["status"], "complete")
        self.assertEqual(public_files(), before)
        with psycopg.connect(DSN) as connection:
            tables = connection.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (self.operator.schema,)
            ).fetchall()
        self.assertNotIn(("editions",), tables)

    def test_another_process_reads_the_batch_without_the_sources(self):
        batch_id = self.operator.run()["batch_id"]
        self.site.server.shutdown()
        self.site.requests.clear()
        reader = (
            "import json, sys; from daily_news.storage.batches import open_batch;"
            "batch = open_batch(sys.argv[1], sys.argv[2], sys.argv[3]);"
            "assert not {'requests', 'news'} & set(sys.modules);"
            "print(json.dumps(batch))"
        )
        output = subprocess.run(
            [sys.executable, "-c", reader, DSN, batch_id, self.operator.schema],
            cwd=self.operator.folder, check=True, capture_output=True, text=True,
        ).stdout
        batch = json.loads(output)
        self.assertEqual((batch["schema_version"], batch["batch_id"]), (1, batch_id))
        self.assertEqual(self.operator.comparable(batch), json.loads(RECORDED_BATCH.read_text()))
        self.assertEqual(self.site.requests, [])


class SourceHeaderTests(unittest.TestCase):
    def setUp(self):
        self.site, self.elsewhere = SyntheticSite(), SyntheticSite()
        self.addCleanup(self.site.close)
        self.addCleanup(self.elsewhere.close)

    def test_a_source_header_goes_to_its_own_host_only(self):
        self.site.answers["/moved"] = (302, b"", {"Location": self.elsewhere.url + "/world.xml"})
        self.assertIsNone(download(self.site.url + "/moved", {"X-Feed-Client": "synthetic-reader"}).error)
        self.assertEqual(self.site.requests[0][1]["X-Feed-Client"], "synthetic-reader")
        self.assertNotIn("X-Feed-Client", self.elsewhere.requests[0][1])

    def test_a_redirect_may_hold_letters_that_are_not_ascii(self):
        self.site.answers["/caf%C3%A9.xml"] = (200, b"found", {})
        # The server writes its headers as latin-1, so this sends the bytes of UTF-8.
        location = "/café.xml".encode().decode("latin-1")
        self.site.answers["/moved"] = (302, b"", {"Location": location})
        self.assertEqual(download(self.site.url + "/moved", {}).body, b"found")

    def test_a_redirect_leads_only_to_a_public_https_address(self):
        # Written like this, loopback is not a configured local source, so it stands for a remote one.
        remote = self.site.url.replace("127.0.0.1", "127.1")
        port = self.elsewhere.server.server_port
        cases = [
            (remote, self.elsewhere.url + "/world.xml"),
            (remote, f"https://localhost:{port}/world.xml"),
            (remote, f"https://[::ffff:127.0.0.1]:{port}/world.xml"),
            (remote, f"https://127.0.0.1:{port}\\@1.1.1.1/world.xml"),
            (remote, "http://1.1.1.1/feed.xml"),
            (remote, "https://169.254.169.254/feed.xml"),
            (self.site.url, "https://10.0.0.1/feed.xml"),
            (self.site.url, "http://1.1.1.1/feed.xml"),
        ]
        for source, target in cases:
            with self.subTest(source=source, target=target):
                self.site.answers["/moved"] = (302, b"", {"Location": target})
                response = download(source + "/moved", {})
                self.assertEqual(response.error, "redirect to an address that is not allowed")
                self.assertFalse(response.temporary)
        self.assertEqual(self.elsewhere.requests, [])
        self.assertTrue(_may_follow("https://1.1.1.1/feed.xml", source_is_local=False))


class RouteTests(unittest.TestCase):
    def test_links_on_the_page_become_full_addresses(self):
        page = b'<article><a href="/release-notes/2026/9_10">9.10</a></article>'
        rows = list(ROUTES["snowflake_releases"](page, "https://docs.example/en/release-notes/new-features"))
        self.assertEqual([row["url"] for row in rows], ["https://docs.example/release-notes/2026/9_10"])

    def test_a_feed_row_keeps_its_own_identity_and_a_bad_link_costs_only_its_row(self):
        body = (
            b"<rss version='2.0'><channel><item><guid>7</guid><title>A</title><link>/a</link></item>"
            b"<item><guid>8</guid><title>B</title><link>http://[bad</link></item></channel></rss>"
        )
        rows = list(ROUTES["rss"](body, "https://publisher.example/feed.xml"))
        self.assertEqual([row["key"] for row in rows], ["7", "8"])
        self.assertEqual(rows[0]["url"], "https://publisher.example/a")

    def test_a_feed_that_names_a_local_file_does_not_open_it(self):
        path = ROOT / "tests/fixtures/collector/world.xml"
        self.assertTrue(path.is_file())
        with self.assertRaisesRegex(ValueError, "not an RSS or Atom feed"):
            list(ROUTES["rss"](str(path).encode(), "https://publisher.example/feed.xml"))


class ConfigTests(unittest.TestCase):
    def test_the_template_covers_every_route(self):
        config = load_config(ROOT / "deploy/01-config/collector.example.toml")
        self.assertEqual({source["route"] for source in config["sources"]}, set(ROUTES))
