"""Run the collector as an operator would, against synthetic responses and a disposable database.

After an intended change to the batch, record it again with: python -m tests.collector_fixture
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg

from tests.database import database_url

FIXTURES = Path(__file__).parent / "fixtures/collector"
RECORDED_BATCH = FIXTURES / "batch.json"
COMMAND = Path(sys.executable).with_name("news-collect")
WINDOW_END = "2026-03-09T18:00:00+00:00"
# These differ in every run.
VARYING = ("run_id", "batch_id", "committed_at", "started_at", "finished_at", "network_ms", "parse_ms")


@contextmanager
def disposable_database():
    """The loopback database CI provides, or a throwaway server where PostgreSQL is installed, or None."""
    if os.getenv("NEWS_TEST_DATABASE_URL"):
        yield database_url()
        return
    if not shutil.which("initdb"):
        yield None
        return
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    quiet = {"check": True, "stdout": subprocess.DEVNULL, "env": {**os.environ, "LC_ALL": "C"}}
    with tempfile.TemporaryDirectory() as folder:
        control = ["pg_ctl", "-D", folder + "/data", "-w"]
        subprocess.run(["initdb", "-D", folder + "/data", "-A", "trust", "-U", "news", "-E", "UTF8"], **quiet)
        options = f"-c listen_addresses=127.0.0.1 -c port={port} -c unix_socket_directories=''"
        subprocess.run([*control, "-o", options, "-l", folder + "/log", "start"], **quiet)
        try:
            server = f"postgresql://news@127.0.0.1:{port}/"
            with psycopg.connect(server + "postgres", autocommit=True) as connection:
                connection.execute("CREATE DATABASE news")
            yield server + "news"
        finally:
            subprocess.run([*control, "-m", "immediate", "stop"], **quiet)


class SyntheticSite:
    """Answers with the fixture files. `answers` replaces one: {path: (status, body, headers)}."""

    def __init__(self):
        self.answers, self.requests, self.held, self.waiting = {}, [], None, threading.Event()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append((self.path, dict(self.headers)))
                if self.path == site.held:
                    site.waiting.set()
                    self.rfile.read()  # Until the collector is gone.
                    return
                status, body, headers = site.answers.get(self.path) or (200, site.file(self.path), {})
                self.send_response(status)
                for name, value in {"Content-Length": str(len(body)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def file(self, path):
        return (FIXTURES / path.lstrip("/")).read_bytes()

    def fetches(self, path):
        return [requested for requested, _ in self.requests].count(path)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Operator:
    """One private working folder, one test schema and one synthetic site."""

    def __init__(self, dsn):
        self.dsn, self.schema = dsn, "test_" + uuid.uuid4().hex[:12]
        self.site = SyntheticSite()
        self.scratch = tempfile.TemporaryDirectory()
        self.folder = Path(self.scratch.name)
        self.write_registry((FIXTURES / "registry.toml").read_text())

    def write_registry(self, text):
        (self.folder / "registry.toml").write_text(text.replace("SITE", self.site.url))

    def start(self, *arguments):
        environment = {
            **os.environ,
            "NEWS_DATABASE_URL": self.dsn,
            "NEWS_LLM_BASE_URL": "http://127.0.0.1:1",  # The model is offline.
        }
        return subprocess.Popen(
            [COMMAND, "--schema", self.schema, *arguments],
            cwd=self.folder, env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

    def command(self, *arguments, exit_code=0):
        process = self.start(*arguments)
        output, errors = process.communicate(timeout=60)
        if process.returncode != exit_code:
            raise AssertionError(f"ended with code {process.returncode}: {errors}")
        return json.loads(output) if output else errors

    def run(self, window_end=WINDOW_END, exit_code=0):
        return self.command("run", "--config", "registry.toml", "--window-end", window_end, exit_code=exit_code)

    def show(self, summary):
        return self.command("show", summary["batch_id"])

    def report(self, summary):
        return json.loads((self.folder / summary["report"]).read_text())

    def close(self):
        self.site.close()
        self.scratch.cleanup()
        with psycopg.connect(self.dsn, autocommit=True) as connection:
            connection.execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")

    def comparable(self, batch):
        """The batch without what differs in every run, as it is recorded for the next component."""

        def without_varying(value):
            if isinstance(value, dict):
                return {name: without_varying(item) for name, item in value.items() if name not in VARYING}
            return [without_varying(item) for item in value] if isinstance(value, list) else value

        return json.loads(json.dumps(without_varying(batch)).replace(self.site.url, "https://fixture.example"))


def record_batch():
    with disposable_database() as dsn:
        operator = Operator(dsn)
        try:
            batch = operator.comparable(operator.show(operator.run()))
        finally:
            operator.close()
    RECORDED_BATCH.write_text(json.dumps(batch, indent=1) + "\n")


if __name__ == "__main__":
    record_batch()
