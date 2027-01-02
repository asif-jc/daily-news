"""Export an approved edition for the web, check that Pages serves exactly that, and then email it to the owner.

Usage: news-publish export EDITION_ID | news-publish verify EDITION_ID | news-publish send EDITION_ID
| news-publish resume EDITION_ID | news-publish reconcile EDITION_ID accepted|rejected
| news-publish received EDITION_ID | news-publish show EDITION_ID
"""

import argparse
import hashlib
import json
import os
import time
import uuid
from email.message import EmailMessage
from email.utils import localtime
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg.types.json import Jsonb

from daily_news.legacy.automation import save_attempt
from daily_news.legacy.publication import PRIVATE_TEXT, verify_release_directory

from daily_news.storage import batches
from daily_news.delivery.pages import deploy_release
from daily_news.collection.download import MAX_ATTEMPTS, MAX_DOWNLOAD_SECONDS, request_once
from daily_news.delivery.render import edition_date, edition_path, render_html, render_text
from daily_news.delivery.sender import send_message
from daily_news.curation.shared import milliseconds_since, run_command
from daily_news.storage.stories import public_snapshot, read_edition

MANIFEST = "release.json"
RELEASE_FOLDER = Path(".local/releases")


# ========================================================================
# THE WEB
# ========================================================================


def get_release(connection: psycopg.Connection, edition_id: str) -> dict:
    release = connection.execute("SELECT * FROM releases WHERE edition_id = %s", (edition_id,)).fetchone()
    if not release:
        raise ValueError("Export this edition first")
    return release


def published_editions(connection: psycopg.Connection) -> list[str]:
    """The editions that Pages was seen to serve. The first is the recorded public state."""
    rows = connection.execute("SELECT edition_id FROM releases WHERE verified_at IS NOT NULL ORDER BY verified_at DESC")
    return [str(row["edition_id"]) for row in rows]


def export(connection: psycopg.Connection, edition_id: str) -> None:
    """Write the site with this edition as its front page, and keep the page of every published one."""
    published = published_editions(connection)
    if edition_id in published:
        raise ValueError("This edition is already published")
    editions = [read_edition(connection, name) for name in [edition_id, *published]]
    snapshot, *earlier = map(public_snapshot, editions)
    if not snapshot["stories"]:
        raise ValueError("An edition without stories is not published")
    pages = {
        "index.html": render_html(snapshot, "", earlier),
        **{edition_path(edition): render_html(edition, "../") for edition in [snapshot, *earlier]},
    }
    if any(PRIVATE_TEXT.search(page) for page in pages.values()):
        raise ValueError("A page holds a private address or path")
    manifest = {
        "schema_version": 1,
        "edition_id": edition_id,
        "cutoff_at": batches.read_batch(connection, editions[0]["batch_id"])["window"]["end"],
        "generated_at": snapshot["generated_at"],
        "stories": len(snapshot["stories"]),
        "files": {path: hashlib.sha256(page.encode()).hexdigest() for path, page in pages.items()},
    }
    files = {**pages, MANIFEST: json.dumps(manifest, indent=2) + "\n"}
    for path, text in files.items():
        target = RELEASE_FOLDER / edition_id / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode())
    digests = {path: hashlib.sha256(text.encode()).hexdigest() for path, text in files.items()}
    connection.execute(
        "INSERT INTO releases (edition_id, files) VALUES (%s, %s)"
        " ON CONFLICT (edition_id) DO UPDATE SET files = excluded.files",
        (edition_id, Jsonb(digests)),
    )


def deployment_record(edition_id: str) -> Path:
    return RELEASE_FOLDER.parent / "deployments" / f"{edition_id}.json"


def deploy(connection: psycopg.Connection, edition_id: str, refresh: bool = False) -> None:
    """Push the tracked reader export, then record what Pages must serve."""
    checkout = os.environ.get("NEWS_PUBLISH_CHECKOUT")
    if os.environ.get("NEWS_DEPLOY_PAGES") != "1" or not checkout:
        raise ValueError("Enable Pages deployment and provide a trusted publisher checkout")
    release = get_release(connection, edition_id)
    if release["verified_at"]:
        return
    source = RELEASE_FOLDER / edition_id
    candidate = verify_release_directory(source)
    edition = read_edition(connection, edition_id)
    cutoff = batches.read_batch(connection, edition["batch_id"])["window"]["end"]
    if candidate.get("cutoff_at") != cutoff or candidate["generated_at"] != edition["committed_at"]:
        raise ValueError("The export timestamps do not match the retained edition")
    if any(release["files"].get(path) != digest for path, digest in candidate["files"].items()):
        raise ValueError("The export files do not match the retained edition")

    record = deployment_record(edition_id)
    options = {"refresh": True} if refresh else {}
    commit, files = deploy_release(Path(checkout), source, edition_id, record.parent / edition_id, **options)
    save_attempt(record, {"commit": commit, "edition_id": edition_id, "cutoff_at": cutoff})
    connection.execute("UPDATE releases SET files = %s WHERE edition_id = %s", (Jsonb(files), edition_id))


def verify(connection: psycopg.Connection, edition_id: str) -> None:
    """Record the edition as public once Pages serves every file of its release, byte for byte."""
    release = get_release(connection, edition_id)
    public_url = os.environ.get("NEWS_PUBLIC_URL", "").rstrip("/") + "/"
    address = urlsplit(public_url)
    if address.scheme != "https" or not address.hostname or address.username or address.query or address.fragment:
        raise ValueError("Set NEWS_PUBLIC_URL to the https address of the Pages site")
    if release["verified_at"]:
        if release["public_url"] != public_url:
            raise ValueError(f"This edition was verified at {release['public_url']}, not at NEWS_PUBLIC_URL")
        return
    if any(f"archive/{published}.html" not in release["files"] for published in published_editions(connection)):
        raise ValueError("Another edition was published after this export, so export it again")
    for path, digest in release["files"].items():
        if hashlib.sha256(read_back(public_url, path)).hexdigest() != digest:
            raise ValueError(f"Pages does not serve the {path} of this release. Verify again once it is deployed")
    connection.execute(
        "UPDATE releases SET public_url = %s, verified_at = now() WHERE edition_id = %s", (public_url, edition_id)
    )


def read_back(public_url: str, path: str) -> bytes:
    for attempt in range(1, MAX_ATTEMPTS + 1):
        deadline = time.monotonic() + MAX_DOWNLOAD_SECONDS
        response = request_once(public_url + path, {"Cache-Control": "no-cache"}, deadline)
        if not response.temporary or attempt == MAX_ATTEMPTS:
            break
        time.sleep(response.wait_seconds(attempt))
    if response.error or response.redirect_url:
        raise ValueError(f"Pages did not serve {path}: {response.error or 'it redirects'}")
    return response.body


# ========================================================================
# THE EMAIL
# ========================================================================


def owner_settings() -> tuple[str, str]:
    address, app_password = os.environ.get("NEWS_EMAIL_ADDRESS"), os.environ.get("NEWS_EMAIL_APP_PASSWORD")
    if not address or not app_password:
        raise ValueError("Set NEWS_EMAIL_ADDRESS and NEWS_EMAIL_APP_PASSWORD in an ignored environment file")
    return address.lower(), app_password


def last_attempt(connection: psycopg.Connection, edition_id: str, recipient: str) -> dict | None:
    """The latest attempt to send this edition to this recipient. An interrupted one is uncertain."""
    return connection.execute(
        "SELECT attempt_id, delivery_id, message_id, coalesce(outcome, 'uncertain') AS outcome"
        " FROM delivery_attempts JOIN deliveries USING (delivery_id) WHERE edition_id = %s AND recipient = %s"
        " ORDER BY attempt_id DESC LIMIT 1",
        (edition_id, recipient),
    ).fetchone()


def send(connection: psycopg.Connection, edition_id: str) -> None:
    """Send the edition to the owner, unless the provider already accepted it or may have."""
    release = get_release(connection, edition_id)
    if not release["verified_at"]:
        raise ValueError("The email waits until Pages is verified to serve this edition")
    address, app_password = owner_settings()
    last = last_attempt(connection, edition_id, address)
    if last and last["outcome"] == "accepted":
        return
    if last and last["outcome"] == "uncertain":
        raise ValueError(f"The email may have been sent. Look for {last['message_id']} in Sent mail and reconcile it")
    delivery_id = uuid.uuid4()
    connection.execute(
        "INSERT INTO deliveries (delivery_id, edition_id, recipient, message_id) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (edition_id, recipient) DO NOTHING",
        (delivery_id, edition_id, address, f"<{delivery_id}@{urlsplit(release['public_url']).hostname}>"),
    )
    delivery = connection.execute(
        "SELECT * FROM deliveries WHERE edition_id = %s AND recipient = %s", (edition_id, address)
    ).fetchone()
    snapshot = public_snapshot(read_edition(connection, edition_id))
    message = EmailMessage()
    message["From"] = message["To"] = address
    message["Subject"] = f"Daily News, {edition_date(snapshot)}"
    message["Date"] = localtime()
    message["Message-ID"] = delivery["message_id"]
    message.set_content(render_text(snapshot, release["public_url"]))
    message.add_alternative(render_html(snapshot, release["public_url"], email=True), subtype="html")

    attempt_id = connection.execute(
        "INSERT INTO delivery_attempts (delivery_id) VALUES (%s) RETURNING attempt_id", (delivery["delivery_id"],)
    ).fetchone()["attempt_id"]
    started = time.monotonic()
    outcome, detail = send_message(message, address, app_password)
    connection.execute(
        "UPDATE delivery_attempts SET outcome = %s, detail = %s, elapsed_ms = %s WHERE attempt_id = %s",
        (outcome, detail, milliseconds_since(started), attempt_id),
    )
    if outcome != "accepted":
        raise ValueError(f"The provider's answer to the email is {outcome}: {detail}")


def resume(connection: psycopg.Connection, edition_id: str) -> None:
    """Do what is still missing after an interruption: the record that Pages serves the release, and then the email."""
    verify(connection, edition_id)
    send(connection, edition_id)


def reconcile(connection: psycopg.Connection, edition_id: str, outcome: str) -> None:
    """Settle an uncertain attempt with what a person found in Sent mail."""
    last = last_attempt(connection, edition_id, owner_settings()[0])
    if not last or last["outcome"] != "uncertain":
        raise ValueError("The last attempt to send this edition is not uncertain")
    connection.execute(
        "UPDATE delivery_attempts SET outcome = %s, reconciled_at = now() WHERE attempt_id = %s",
        (outcome, last["attempt_id"]),
    )


def confirm_received(connection: psycopg.Connection, edition_id: str) -> None:
    """Record that a person saw the email in the inbox."""
    last = last_attempt(connection, edition_id, owner_settings()[0])
    if not last or last["outcome"] != "accepted":
        raise ValueError("The provider has not accepted an email of this edition")
    connection.execute(
        "UPDATE deliveries SET inbox_verified_at = coalesce(inbox_verified_at, now()) WHERE delivery_id = %s",
        (last["delivery_id"],),
    )


# ========================================================================
# PRIMARY EXECUTION
# ========================================================================


def read_status(connection: psycopg.Connection, edition_id: str) -> dict:
    """Where the edition is on its way to the reader, without who receives it."""
    release = get_release(connection, edition_id)
    attempts = connection.execute(
        "SELECT message_id, started_at, coalesce(outcome, 'uncertain') AS outcome, detail, elapsed_ms, reconciled_at,"
        " inbox_verified_at FROM delivery_attempts JOIN deliveries USING (delivery_id) WHERE edition_id = %s"
        " ORDER BY attempt_id",
        (edition_id,),
    ).fetchall()
    record = deployment_record(edition_id)
    return {
        "edition_id": edition_id,
        **({"deployment": json.loads(record.read_text())} if record.is_file() else {}),
        "public_edition_id": next(iter(published_editions(connection)), None),
        "release": str(RELEASE_FOLDER / edition_id),
        "public_url": release["public_url"],
        "verified_at": release["verified_at"] and batches.utc(release["verified_at"]),
        "email_attempts": [
            {name: batches.utc(value) if name.endswith("_at") and value else value for name, value in row.items()}
            for row in attempts
        ],
    }


COMMANDS = {
    "export": (export, "write the web release of an approved edition to a private folder"),
    "deploy": (deploy, "push the reviewed release to the configured Pages publisher"),
    "verify": (verify, "check that Pages serves exactly this release, and record it as public"),
    "send": (send, "email a verified edition to the owner"),
    "resume": (resume, "finish an interrupted publication: verify, and then send unless it may have been sent"),
    "reconcile": (reconcile, "settle an uncertain email after looking for it in Sent mail"),
    "received": (confirm_received, "record that the email was seen in the inbox"),
    "show": (get_release, "only print the status, as every command does"),
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Publish an approved edition on the web and email it to the owner.")
    parser.add_argument("--env-file", default=".env", help="ignored file that sets the database, Pages and the email")
    parser.add_argument("--schema", default=batches.DEFAULT_SCHEMA, help="collector, or a test_ schema")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (_, description) in COMMANDS.items():
        command = commands.add_parser(name, help=description)
        command.add_argument("edition_id", type=lambda value: str(uuid.UUID(value)), help="the writing ID")
        if name == "deploy":
            command.add_argument("--refresh", action="store_true", help="replace this morning with a later edition")
        if name == "reconcile":
            command.add_argument("outcome", choices=("accepted", "rejected"), help="rejected when it was not sent")
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)

    def work(dsn: str) -> int:
        details = [arguments.outcome] if arguments.command == "reconcile" else []
        if arguments.command == "deploy":
            details = [arguments.refresh]
        with batches.connect(dsn, arguments.schema) as connection:
            batches.create_tables(connection, arguments.schema, "releases")
            batches.lock_run(connection, arguments.edition_id)
            COMMANDS[arguments.command][0](connection, arguments.edition_id, *details)
            print(json.dumps(read_status(connection, arguments.edition_id), indent=2))
        return 0

    return run_command("Publishing", arguments.env_file, work)


if __name__ == "__main__":
    raise SystemExit(main())
