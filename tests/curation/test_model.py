"""The model client, from a caller's request to its private record, with a fake OpenAI-compatible transport."""

import json
import os
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import psycopg
import requests

from daily_news.storage import batches
from daily_news.curation import model
from tests.collector_fixture import disposable_database
from tests.collection.test_retrieval import FakeTransport

HOST = "model.example"
URL = f"https://{HOST}/v1/chat/completions"
MESSAGES = [{"role": "user", "content": "Synthetic input"}]


def setUpModule():
    global DATABASE, DSN
    DATABASE = disposable_database()
    DSN = DATABASE.__enter__()
    if DSN is None:
        raise unittest.SkipTest("Set NEWS_TEST_DATABASE_URL, or install PostgreSQL")


def tearDownModule():
    # pytest runs this, but no module cleanups.
    DATABASE.__exit__(None, None, None)


def completion(content, finish_reason="stop", **fields):
    choice = {"finish_reason": finish_reason, "message": {"role": "assistant", "content": content}}
    return 200, json.dumps({"choices": [choice], **fields}).encode(), {}


def needs_title(answer):
    if "title" not in answer:
        raise ValueError("there is no title")


class ModelClientTests(unittest.TestCase):
    def setUp(self):
        self.schema, self.run_id = "test_" + uuid.uuid4().hex[:12], str(uuid.uuid4())
        self.addCleanup(self.drop_schema)
        self.transport, self.sent = FakeTransport(), []
        self.waits = mock.Mock()

        def send(adapter, request, **options):
            self.sent.append(request)
            return self.transport.send(adapter, request, **options)

        settings = {"NEWS_LLM_BASE_URL": f"https://{HOST}/v1", "NEWS_LLM_MODEL": "synthetic", "NEWS_LLM_API_KEY": "none"}
        for patch in (
            mock.patch.object(requests.adapters.HTTPAdapter, "send", send),
            mock.patch.object(model, "time", mock.Mock(wraps=time, sleep=self.waits)),
            mock.patch.dict(os.environ, settings),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def drop_schema(self):
        with psycopg.connect(DSN, autocommit=True) as connection:
            connection.execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")

    def ask(self, item_id, *answers):
        if answers:
            self.transport.answers[URL] = list(answers)
        return model.complete_json(
            DSN, "headline", MESSAGES, needs_title,
            run_id=self.run_id, item_id=item_id, prompt_version="v1", schema=self.schema,
        )

    def refused(self, item_id, *answers):
        with self.assertRaises(model.ModelError) as stopped:
            self.ask(item_id, *answers)
        self.assertNotIn(HOST, str(stopped.exception))
        return stopped.exception.outcome

    def attempts(self, *columns):
        with batches.connect(DSN, self.schema) as connection:
            rows = connection.execute("SELECT * FROM model_attempts ORDER BY started_at, attempt").fetchall()
        return [tuple(row[column] for column in columns) for row in rows]

    def queue(self, *columns):
        with batches.connect(DSN, self.schema) as connection:
            rows = connection.execute("SELECT * FROM model_queue ORDER BY started_at").fetchall()
        return [tuple(row[column] for column in columns) for row in rows]

    def test_each_form_of_answer_gets_its_own_outcome(self):
        good = completion('{"title": "Synthetic"}', usage={"prompt_tokens": 12, "completion_tokens": 5})
        self.assertEqual(self.ask("good", good), {"title": "Synthetic"})
        request = json.loads(self.sent[0].body)
        self.assertEqual((self.sent[0].method, self.sent[0].url), ("POST", URL))
        self.assertEqual((request["model"], request["messages"]), ("synthetic", MESSAGES))

        answers = {
            "malformed": (completion('{"title": '), "invalid_json"),
            "no text": (completion(None), "invalid_json"),
            "list": (completion('["title"]'), "not_an_object"),
            "cut": (completion('{"title": "Synth', "length"), "truncated"),
            "cut but whole": (completion('{"title": "Synthetic"}', "length"), "truncated"),
            "untitled": (completion("{}"), "failed_validation"),
            "bottomless": (completion("[" * 200_000 + "]" * 200_000), "invalid_json"),
            "refused": ((401, b"", {}), "transport"),
            "moved": ((307, b"", {"Location": "https://elsewhere.example/"}), "transport"),
            "not a completion": ((200, b"<html>", {}), "transport"),
        }
        for item_id, (answer, outcome) in answers.items():
            with self.subTest(item_id):
                self.assertEqual(self.refused(item_id, answer), outcome)
        self.assertEqual(
            self.attempts("item_id", "attempt", "outcome", "retry"),
            [("good", 1, "ok", None), *((item_id, 1, outcome, None) for item_id, (_, outcome) in answers.items())],
        )
        self.assertEqual(
            self.attempts("finish_reason", "prompt_tokens", "completion_tokens", "detail")[:6],
            [
                ("stop", 12, 5, None),
                *[("stop", None, None, None)] * 3,
                *[("length", None, None, None)] * 2,
            ],
        )
        self.assertIn(("untitled", "there is no title"), self.attempts("item_id", "detail"))

    def test_two_callers_take_turns_while_one_is_retried(self):
        self.transport.pause_seconds = 0.2
        self.transport.answers[URL] = [requests.ReadTimeout(), completion('{"title": "Synthetic"}')]
        together = threading.Barrier(2)

        def call(item_id):
            together.wait()
            return self.ask(item_id)

        with ThreadPoolExecutor() as callers:
            self.assertEqual(list(callers.map(call, ["one", "two"])), [{"title": "Synthetic"}] * 2)
        self.assertEqual(self.transport.most_active[HOST], 1)
        self.waits.assert_called_once_with(1)

        rows = self.attempts("item_id", "attempt", "outcome", "retry")
        first, second = rows[0][0], rows[2][0]
        self.assertEqual({first, second}, {"one", "two"})
        self.assertEqual(
            rows, [(first, 1, "timeout", "scheduled"), (first, 2, "ok", None), (second, 1, "ok", None)]
        )
        calls = self.attempts("call_id")
        self.assertEqual((calls[0] == calls[1], calls[1] == calls[2]), (True, False))
        joined = self.attempts("task", "run_id", "prompt_version", "model")
        self.assertEqual(joined, [("headline", uuid.UUID(self.run_id), "v1", "synthetic")] * 3)
        # Without the time the second caller waited for its turn.
        for (elapsed_ms,) in self.attempts("elapsed_ms"):
            self.assertTrue(200 <= elapsed_ms < 600, elapsed_ms)
        # That wait has its own record.
        self.assertEqual(self.queue("outcome"), [("acquired",)] * 2)
        self.assertCountEqual(self.queue("call_id"), set(calls))
        (shorter,), (longer,) = sorted(self.queue("waited_ms"))
        self.assertTrue(shorter < 200 <= longer, (shorter, longer))

    def test_a_call_that_gets_no_turn_in_time_sends_nothing(self):
        good = completion('{"title": "Synthetic"}')
        with batches.connect(DSN, self.schema) as holder:
            # As in a database from before the queue had a record.
            batches.create_tables(holder, self.schema, "model_attempts")
            # Without a limit on the wait, this lets the test fail instead of hang.
            holder.execute("SET idle_session_timeout = '10s'")
            holder.execute("SELECT pg_advisory_lock(hashtextextended('model call', 0))")
            with mock.patch.dict(os.environ, {"NEWS_LLM_QUEUE_TIMEOUT_SECONDS": "0.2"}):
                self.assertEqual(self.refused("queued", good), "queue_timeout")
            self.assertEqual((self.sent, self.attempts("item_id")), ([], []))
            self.waits.assert_not_called()
            row = ("headline", uuid.UUID(self.run_id), "queued", "queue_timeout")
            self.assertEqual(self.queue("task", "run_id", "item_id", "outcome"), [row])
            ((waited_ms,),) = self.queue("waited_ms")
            self.assertTrue(200 <= waited_ms < 5000, waited_ms)

        self.assertEqual(self.ask("next", good), {"title": "Synthetic"})
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.attempts("item_id", "attempt", "outcome"), [("next", 1, "ok")])
        self.assertEqual(self.queue("item_id", "outcome"), [("queued", "queue_timeout"), ("next", "acquired")])

    def test_retries_end_and_the_next_caller_gets_its_turn(self):
        self.assertEqual(self.refused("slow", requests.ReadTimeout()), "timeout")
        self.assertEqual(self.waits.call_args_list, [mock.call(1), mock.call(2)])
        self.assertEqual(self.refused("busy", (503, b"", {"Retry-After": "7"})), "transport")
        self.assertEqual(self.waits.call_args_list[2:], [mock.call(7)] * 2)
        retries = ["scheduled", "scheduled", "exhausted"]
        self.assertEqual(
            self.attempts("item_id", "attempt", "outcome", "detail", "retry"),
            [
                *(("slow", number, "timeout", "ReadTimeout", retry) for number, retry in enumerate(retries, 1)),
                *(("busy", number, "transport", "HTTP 503", retry) for number, retry in enumerate(retries, 1)),
            ],
        )
        self.assertEqual(self.ask("next", completion('{"title": "Synthetic"}')), {"title": "Synthetic"})

    def test_an_answer_that_passes_the_time_limit_is_a_timeout(self):
        self.transport.pause_seconds = 0.05
        with mock.patch.dict(os.environ, {"NEWS_LLM_TIMEOUT_SECONDS": "0.01"}):
            self.assertEqual(self.refused("late", completion('{"title": "Synthetic"}')), "timeout")
        self.assertEqual(len(self.sent), 3)

    def test_an_interrupted_attempt_stays_in_the_record(self):
        with self.assertRaises(KeyboardInterrupt):
            self.ask("stopped", KeyboardInterrupt())
        self.assertEqual(self.attempts("item_id", "outcome"), [("stopped", None)])

    def test_a_missing_model_is_refused_before_any_request(self):
        with mock.patch.dict(os.environ, {"NEWS_LLM_MODEL": ""}), self.assertRaisesRegex(ValueError, "NEWS_LLM_MODEL"):
            self.ask("item")
        self.assertEqual(self.sent, [])
