"""Ask the configured OpenAI-compatible model for one JSON object, and keep a private record of every attempt.

The caller owns its prompt and its validation. `complete_json` only tries transport problems again. `ask` also asks once
more when an answer cannot be used.
"""

import json
import os
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable

import psycopg

from daily_news.storage.batches import DEFAULT_SCHEMA, connect, create_tables
from daily_news.collection.download import MAX_ATTEMPTS, Download, request_once
from daily_news.curation.shared import milliseconds_since, sha256, storable

CONNECT_TIMEOUT_SECONDS = 5
DEFAULT_TIMEOUT_SECONDS = 300
# One call can keep its turn for 16 minutes: three attempts of 300 seconds and two waits of 30.
DEFAULT_QUEUE_TIMEOUT_SECONDS = 1200
MAX_OUTPUT_TOKENS = 6000
# How often `ask` asks for an answer that can be used.
MAX_TRIES = 2
UNUSABLE_ANSWERS = ("truncated", "invalid_json", "not_an_object", "failed_validation")
# How `download` names the ways a request can run out of time.
TIMEOUT_ERRORS = ("ConnectTimeout", "ReadTimeout", "ReadTimeoutError", "response too slow")


class ModelError(RuntimeError):
    """No usable answer. `detail` is private. docs/model.md lists each `outcome`.

    It is the last attempt's, or `queue_timeout` when the call never got its turn.
    """

    def __init__(self, task: str, outcome: str, detail: str | None):
        super().__init__(f"The model gave no usable answer for {task}: {outcome}")
        self.outcome, self.detail = outcome, detail


def request_settings() -> dict:
    """What every request holds besides its messages. Answers can differ when this does."""
    model, reasoning_effort = os.environ.get("NEWS_LLM_MODEL"), os.environ.get("NEWS_LLM_REASONING_EFFORT")
    if not os.environ.get("NEWS_LLM_BASE_URL") or not model:
        raise ValueError("Set NEWS_LLM_BASE_URL and NEWS_LLM_MODEL in an ignored environment file")
    return {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "max_tokens": MAX_OUTPUT_TOKENS,
        # Servers that know no reasoning effort switch reasoning off through the chat template.
        **(
            {"reasoning_effort": reasoning_effort}
            if reasoning_effort
            else {"chat_template_kwargs": {"enable_thinking": False}}
        ),
    }


def prompt_version(prompt: str) -> str:
    return sha256(prompt)[:12]


def ask(
    dsn: str,
    task: str,
    prompt: str,
    request: dict,
    validate: Callable[[dict], object],
    *,
    run_id: str,
    item_id: str,
    schema: str = DEFAULT_SCHEMA,
) -> dict:
    """The model's answer, ready to be stored. One that cannot be used is asked for once more, with what was wrong."""
    for attempt in range(1, MAX_TRIES + 1):
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
        ]
        try:
            answer = complete_json(
                dsn, task, messages, lambda answer: validate(storable(answer)),
                run_id=run_id, item_id=item_id, prompt_version=prompt_version(prompt), schema=schema,
            )
            return storable(answer)
        except ModelError as error:
            if error.outcome not in UNUSABLE_ANSWERS or attempt == MAX_TRIES:
                raise
            request = {**request, "problem": f"Your previous answer: {error.outcome}. {error.detail or ''}"}


def complete_json(
    dsn: str,
    task: str,
    messages: list[dict],
    validate: Callable[[dict], object],
    *,
    run_id: str,
    item_id: str,
    prompt_version: str,
    schema: str = DEFAULT_SCHEMA,
) -> dict:
    """The model's JSON object, once `validate` accepts it. `validate` refuses one with a ValueError."""
    settings = request_settings()
    base_url = os.environ["NEWS_LLM_BASE_URL"]
    timeout_seconds = float(os.environ.get("NEWS_LLM_TIMEOUT_SECONDS") or DEFAULT_TIMEOUT_SECONDS)
    queue_seconds = float(os.environ.get("NEWS_LLM_QUEUE_TIMEOUT_SECONDS") or DEFAULT_QUEUE_TIMEOUT_SECONDS)
    api_key = os.environ.get("NEWS_LLM_API_KEY")
    call_id = uuid.uuid4()
    with connect(dsn, schema) as connection:
        create_tables(connection, schema, "model_attempts")
        create_tables(connection, schema, "model_queue")
        connection.execute(
            "INSERT INTO model_queue (call_id, task, run_id, item_id) VALUES (%s, %s, %s, %s)",
            (call_id, task, run_id, item_id),
        )
        started = time.monotonic()
        outcome = "acquired" if _take_turn(connection, queue_seconds) else "queue_timeout"
        connection.execute(
            "UPDATE model_queue SET outcome = %s, waited_ms = %s WHERE call_id = %s",
            (outcome, milliseconds_since(started), call_id),
        )
        if outcome == "queue_timeout":
            raise ModelError(task, outcome, None)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            connection.execute(
                "INSERT INTO model_attempts (call_id, attempt, task, run_id, item_id, prompt_version, model)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (call_id, attempt, task, run_id, item_id, prompt_version, settings["model"]),
            )
            started = time.monotonic()
            response = request_once(
                base_url.rstrip("/") + "/chat/completions",
                {"Authorization": f"Bearer {api_key}"} if api_key else {},
                started + timeout_seconds,
                payload={**settings, "messages": messages},
                timeout_seconds=(CONNECT_TIMEOUT_SECONDS, timeout_seconds),
            )
            elapsed_ms = milliseconds_since(started)
            answer, seen = _read_answer(response, validate)
            retry = None
            if response.temporary or seen["outcome"] == "timeout":
                retry = "scheduled" if attempt < MAX_ATTEMPTS else "exhausted"
            connection.execute(
                "UPDATE model_attempts SET outcome = %(outcome)s, detail = %(detail)s, retry = %(retry)s,"
                " elapsed_ms = %(elapsed_ms)s, finish_reason = %(finish_reason)s, prompt_tokens = %(prompt_tokens)s,"
                " completion_tokens = %(completion_tokens)s WHERE call_id = %(call_id)s AND attempt = %(attempt)s",
                {**storable(seen), "retry": retry, "elapsed_ms": elapsed_ms, "call_id": call_id, "attempt": attempt},
            )
            if seen["outcome"] == "ok":
                return answer
            if retry != "scheduled":
                raise ModelError(task, seen["outcome"], seen["detail"])
            time.sleep(response.wait_seconds(attempt))


def _take_turn(connection: psycopg.Connection, queue_seconds: float) -> bool:
    """One call at a time in the whole database, its waits included. The lock ends with the connection."""
    try:
        # The time limit ends with the transaction, and the lock does not. PostgreSQL reads 0 as no limit.
        with connection.transaction():
            limit_ms = max(1, round(queue_seconds * 1000))
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (str(limit_ms),))
            connection.execute("SELECT pg_advisory_lock(hashtextextended('model call', 0))")
    except psycopg.errors.LockNotAvailable:
        return False
    return True


def _read_answer(response: Download, validate: Callable[[dict], object]) -> tuple[object, dict]:
    """What the model answered, and what the record keeps about it."""
    seen = dict.fromkeys(("outcome", "detail", "finish_reason", "prompt_tokens", "completion_tokens"))
    if response.error:
        outcome = "timeout" if response.error in TIMEOUT_ERRORS else "transport"
        return None, {**seen, "outcome": outcome, "detail": response.error}
    try:
        completion = json.loads(response.body)
        choice, usage = completion["choices"][0], completion.get("usage") or {}
        content, seen["finish_reason"] = choice["message"]["content"], choice["finish_reason"]
        seen["prompt_tokens"], seen["completion_tokens"] = usage.get("prompt_tokens"), usage.get("completion_tokens")
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return None, {**seen, "outcome": "transport", "detail": "the response is not a chat completion"}
    if seen["finish_reason"] != "stop":
        return None, {**seen, "outcome": "truncated"}
    try:
        answer = json.loads(content)
    except (ValueError, TypeError, RecursionError):  # A model can also give no text at all, or endless brackets.
        return None, {**seen, "outcome": "invalid_json"}
    if not isinstance(answer, dict):
        return None, {**seen, "outcome": "not_an_object"}
    try:
        validate(answer)
    except ValueError as error:
        return None, {**seen, "outcome": "failed_validation", "detail": str(error)}
    except RecursionError:
        return None, {**seen, "outcome": "failed_validation", "detail": "the object is nested too deeply"}
    return answer, {**seen, "outcome": "ok"}


def call_totals(connection: psycopg.Connection, run_id: str, tasks: Iterable[str]) -> dict:
    """What a run's private report says about its waits for a turn and its requests."""
    calls = connection.execute(
        "SELECT task, coalesce(outcome, 'interrupted') AS outcome, waited_ms FROM model_queue WHERE run_id = %s",
        (run_id,),
    ).fetchall()
    attempts = connection.execute(
        "SELECT task, coalesce(outcome, 'interrupted') AS outcome, elapsed_ms FROM model_attempts WHERE run_id = %s",
        (run_id,),
    ).fetchall()
    return {
        "queue": {
            "outcomes": Counter(call["outcome"] for call in calls),
            "waited_ms": sum(call["waited_ms"] or 0 for call in calls),
        },
        "model": {
            task: {
                "calls": sum(call["task"] == task for call in calls),
                "attempts": Counter(attempt["outcome"] for attempt in attempts if attempt["task"] == task),
                "elapsed_ms": sum(attempt["elapsed_ms"] or 0 for attempt in attempts if attempt["task"] == task),
            }
            for task in tasks
        },
    }
