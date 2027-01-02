"""The release of an edition, its readback from Pages and its email, with a fake site and a fake sender."""

import os
import smtplib
from unittest import mock

from daily_news import publish, write
from tests.curation import test_records
from tests.publishing_fixture import APP_PASSWORD, OWNER, SETTINGS, FakeGmail, deploy, release_files
from tests.curation.test_events import GroupingCase
from tests.collection.test_retrieval import SITE
from tests.curation.test_stories import WritingModel, first_words

setUpModule, tearDownModule = test_records.setUpModule, test_records.tearDownModule


class PublishTests(GroupingCase):
    model_class = WritingModel

    def setUp(self):
        super().setUp()
        self.gmail = FakeGmail()
        for patch in (self.gmail.patch(), mock.patch.dict(os.environ, SETTINGS)):
            patch.start()
            self.addCleanup(patch.stop)
        analysis_id = self.analyse(self.collect_reports(("Vote", "The council of Mockhaven approved its budget.")))
        self.grouping_id = self.run_grouping(analysis_id)["grouping_id"]

    def write_edition(self):
        return self.command(write, "run", self.grouping_id)["writing_id"]

    def export(self, edition_id):
        self.command(publish, "export", edition_id)
        return release_files(self, edition_id)

    def publish_edition(self):
        edition_id = self.write_edition()
        deploy(self, self.export(edition_id))
        self.command(publish, "verify", edition_id)
        return edition_id

    def outcomes(self, edition_id):
        status = self.command(publish, "show", edition_id)
        self.assertEqual(status["edition_id"], edition_id)
        return [attempt["outcome"] for attempt in status["email_attempts"]]

    def test_the_previous_edition_stays_public_and_email_waits_until_pages_serves_the_new_one(self):
        previous = self.publish_edition()
        served = release_files(self, previous)
        edition_id = self.write_edition()
        files = self.export(edition_id)
        self.assertIn(f"archive/{previous}.html", files)
        self.assertIn(f'href="archive/{previous}.html"', files["index.html"])

        page = f"archive/{edition_id}.html"
        faults = {
            "not deployed": {"release.json": (200, served["release.json"].encode(), {}), page: (404, b"", {})},
            "an old manifest": {"release.json": (200, served["release.json"].encode(), {})},
            "an old front page": {"index.html": (200, served["index.html"].encode(), {})},
            "a changed page": {page: (200, files[page].encode() + b" ", {})},
            "a page that redirects": {page: (302, b"", {"Location": f"{SITE}/index.html"})},
            "a server that stays down": {"index.html": (503, b"", {})},
        }
        for name, answers in faults.items():
            with self.subTest(name):
                deploy(self, files)
                self.model.answers.update({f"{SITE}/{path}": [answer] for path, answer in answers.items()})
                self.command(publish, "verify", edition_id, exit_code=2)
                self.assertIn("Pages d", self.errors.getvalue())
                status = self.command(publish, "show", edition_id)
                self.assertEqual((status["public_edition_id"], status["verified_at"]), (previous, None))
                self.command(publish, "send", edition_id, exit_code=2)
                self.assertIn("The email waits", self.errors.getvalue())
                self.assertEqual(self.gmail.tried, [])

        # A failure that passes needs no second command.
        deploy(self, files)
        self.model.answers[f"{SITE}/index.html"].insert(0, (503, b"", {}))
        status = self.command(publish, "verify", edition_id)
        self.assertEqual((status["public_edition_id"], status["public_url"]), (edition_id, f"{SITE}/"))
        self.command(publish, "send", edition_id)
        self.assertEqual(len(self.gmail.taken), 1)

    def test_a_release_that_would_drop_a_published_edition_is_not_verified(self):
        early = self.write_edition()
        files = self.export(early)
        published = self.publish_edition()
        deploy(self, files)
        self.command(publish, "verify", early, exit_code=2)
        self.assertIn("export it again", self.errors.getvalue())
        self.assertEqual(self.command(publish, "show", early)["public_edition_id"], published)

    def test_a_verified_edition_is_not_reported_as_verified_at_another_address(self):
        edition_id = self.publish_edition()
        verified = self.command(publish, "show", edition_id)
        with mock.patch.dict(os.environ, {"NEWS_PUBLIC_URL": "https://other.example/news"}):
            self.command(publish, "verify", edition_id, exit_code=2)
        self.assertIn(f"verified at {SITE}/", self.errors.getvalue())
        self.assertEqual(self.command(publish, "verify", edition_id), verified)

    def test_a_private_address_or_an_empty_edition_is_not_exported(self):
        cases = {
            "private address": ("See http://192.168.1.20/feed.", "a private address"),
            "no story": (None, "without stories"),
        }
        for name, (text, problem) in cases.items():
            with self.subTest(name):

                def write_one(question, prompt):
                    if text is None:
                        return {"inadequate": "There is no lead."}
                    answer = first_words(question)
                    answer["sections"]["lead"]["text"] = text
                    return answer

                self.model.write = write_one
                edition_id = self.write_edition()
                self.command(publish, "export", edition_id, exit_code=2)
                self.assertIn(problem, self.errors.getvalue())
                self.assertEqual(release_files(self, edition_id), {})

    def test_an_accepted_email_is_sent_once_and_seen_in_the_inbox_separately(self):
        # The provider has the message even when the connection then fails.
        self.gmail.failures = {"quit": TimeoutError()}
        edition_id = self.publish_edition()
        self.command(publish, "received", edition_id, exit_code=2)
        for _ in range(2):
            (attempt,) = self.command(publish, "send", edition_id)["email_attempts"]
            self.assertEqual((attempt["outcome"], attempt["inbox_verified_at"]), ("accepted", None))
        (message,) = self.gmail.tried
        self.assertEqual((message["From"], message["To"], message["Message-ID"]), (OWNER, OWNER, attempt["message_id"]))
        (attempt,) = self.command(publish, "received", edition_id)["email_attempts"]
        self.assertIsNotNone(attempt["inbox_verified_at"])

        # Another edition has a delivery of its own.
        other = self.publish_edition()
        self.assertEqual(self.outcomes(other), [])
        self.command(publish, "send", other)
        self.assertEqual((self.outcomes(edition_id), self.outcomes(other)), (["accepted"], ["accepted"]))
        self.assertNotEqual(*(message["Message-ID"] for message in self.gmail.tried))

    def test_a_rejected_email_is_sent_again_as_the_same_message(self):
        edition_id = self.publish_edition()
        failures = [
            {"login": smtplib.SMTPAuthenticationError(535, OWNER.encode())},
            {"login": UnicodeEncodeError("ascii", "\u00a0", 0, 1, "ordinal not in range(128)")},
            {"send": smtplib.SMTPRecipientsRefused({OWNER: (550, b"no")})},
            {"send": smtplib.SMTPDataError(552, b"no")},
        ]
        for self.gmail.failures in failures:
            self.command(publish, "send", edition_id, exit_code=2)
            self.assertIn("is rejected", self.errors.getvalue())
            self.assertNotIn(OWNER, self.errors.getvalue())
        self.gmail.failures = {}
        self.command(publish, "send", edition_id)
        self.assertEqual(self.outcomes(edition_id), ["rejected"] * 4 + ["accepted"])
        self.assertEqual(len({message["Message-ID"] for message in self.gmail.tried}), 1)

    def test_an_uncertain_email_waits_until_it_is_reconciled(self):
        failures = {"no answer": TimeoutError(), "cut off": smtplib.SMTPServerDisconnected(), "killed": SystemExit()}
        for name, failure in failures.items():
            for found, sent_after in {"accepted": 0, "rejected": 1}.items():
                with self.subTest(name, found=found):
                    edition_id = self.publish_edition()
                    self.gmail.failures = {"send": failure}
                    if name == "killed":
                        with self.assertRaises(SystemExit):
                            self.command(publish, "send", edition_id)
                    else:
                        self.command(publish, "send", edition_id, exit_code=2)
                    self.gmail.failures, tried = {}, len(self.gmail.tried)
                    self.command(publish, "send", edition_id, exit_code=2)
                    self.assertIn(self.gmail.tried[-1]["Message-ID"], self.errors.getvalue())
                    self.assertEqual(self.outcomes(edition_id), ["uncertain"])
                    self.command(publish, "received", edition_id, exit_code=2)
                    self.assertEqual(len(self.gmail.tried), tried)

                    self.command(publish, "reconcile", edition_id, found)
                    self.command(publish, "reconcile", edition_id, found, exit_code=2)
                    self.command(publish, "send", edition_id)
                    self.assertEqual(len(self.gmail.tried), tried + sent_after)
                    self.assertEqual(self.outcomes(edition_id), [found] + ["accepted"] * sent_after)

    def test_public_files_and_output_never_name_the_recipient(self):
        edition_id = self.publish_edition()
        self.gmail.failures = {"send": smtplib.SMTPRecipientsRefused({OWNER: (550, b"no")})}
        self.command(publish, "send", edition_id, exit_code=2)
        seen = [self.errors.getvalue()]
        self.gmail.failures = {}
        for command in ("send", "received", "show"):
            seen += [str(self.command(publish, command, edition_id)), self.errors.getvalue()]
        # The next release, with the page of the edition that was sent, is as clean.
        seen += [*release_files(self, edition_id).values(), *self.export(self.write_edition()).values()]
        for text in seen:
            for private in (OWNER, "private.example", APP_PASSWORD, "Message-ID"):
                self.assertNotIn(private, text)
