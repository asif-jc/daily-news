"""Exercise automatic publication with real Git repositories and retained attempt state."""

import hashlib
import json
import subprocess
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from daily_news.freshness import latest
from daily_news.delivery.pages import deploy_release
from daily_news.legacy.publication import verify_release_directory
from daily_news.legacy.automation import prepare_checkout, publish_export, publication_age, publication_checkout, refresh


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


class AutomaticPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / 'remote.git'
        subprocess.run(['git', 'init', '--bare', '-q', str(self.remote)], check=True)
        self.repo = self.root / 'publisher'
        subprocess.run(['git', 'clone', '-q', str(self.remote), str(self.repo)], check=True)
        git(self.repo, 'checkout', '-b', 'main')
        self.env = patch.dict('os.environ', {
            'GIT_AUTHOR_NAME': 'News test', 'GIT_AUTHOR_EMAIL': 'test@example.com',
            'GIT_COMMITTER_NAME': 'News test', 'GIT_COMMITTER_EMAIL': 'test@example.com',
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        (self.repo / 'README.md').write_text('Code stays reviewed.\n')
        git(self.repo, 'add', 'README.md')
        git(self.repo, 'commit', '-qm', 'Initial code')
        git(self.repo, 'push', '-q', 'origin', 'HEAD:main')
        self.run = str(uuid.uuid4())
        self.state_path = self.root / 'attempt.json'
        self.state = {'run_id': self.run}

    def export(self, generated=None):
        site = self.repo / 'site'
        site.mkdir(exist_ok=True)
        (site / 'index.html').write_text('A verified edition.')
        (site / 'release.json').write_text(json.dumps({
            'run_id': self.run,
            'generated_at': (generated or datetime.now(timezone.utc)).isoformat(),
        }))
        return site

    def replacement_export(self, edition_id, cutoff):
        source = self.root / edition_id
        page = f"archive/{edition_id}.html"
        files = {"index.html": b"An approved replacement edition.", page: b"An archive edition."}
        for name, data in files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        manifest = {
            "schema_version": 1, "edition_id": edition_id, "cutoff_at": cutoff.isoformat(),
            "generated_at": datetime.now(timezone.utc).isoformat(), "stories": 1,
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        }
        (source / "release.json").write_text(json.dumps(manifest))
        return source

    def test_replacement_push_survives_a_concurrent_commit_and_is_idempotent(self):
        cutoff = latest(3, datetime.now(timezone.utc))
        site = self.repo / "site"
        paths = {"index.html": b"Old front page", f"archive/{self.run}.html": b"Old edition",
                 "assets/dunder_park.jpg": b"Retained linked asset"}
        for path, content in paths.items():
            output = site / path
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(content)
        legacy = {"schema_version": 1, "run_id": self.run, "stories": 1,
                  "generated_at": (cutoff - timedelta(hours=12)).isoformat(),
                  "files": {name: hashlib.sha256(data).hexdigest() for name, data in paths.items()}}
        (site / "release.json").write_text(json.dumps(legacy))
        git(self.repo, "add", "site")
        git(self.repo, "commit", "-qm", "Retain the legacy release")
        git(self.repo, "push", "-q", "origin", "main")

        edition = str(uuid.uuid4())
        source = self.replacement_export(edition, cutoff)
        validate = verify_release_directory(source)
        self.assertEqual(validate["edition_id"], edition)
        from daily_news.delivery import pages
        real_git = pages.git

        def concurrent_push(checkout, *args):
            if args[0] == "push":
                (self.repo / "README.md").write_text("A concurrent reviewed update.\n")
                git(self.repo, "add", "README.md")
                git(self.repo, "commit", "-qm", "Reviewed update")
                git(self.repo, "push", "-q", "origin", "main")
            return real_git(checkout, *args)

        with patch.object(pages, "scan_export"):
            with patch.object(pages, "git", side_effect=concurrent_push):
                with self.assertRaisesRegex(ValueError, "Retry the same edition"):
                    deploy_release(self.repo, source, edition, self.root / "scans")
            self.assertIn("concurrent reviewed", git(self.remote, "show", "main:README.md"))
            commit, hashes = deploy_release(self.repo, source, edition, self.root / "scans")
            self.assertEqual(deploy_release(self.repo, source, edition, self.root / "scans"), (commit, hashes))
            self.assertEqual(commit, git(self.remote, "rev-parse", "main"))
            self.assertIn(f"archive/{self.run}.html", hashes)
            self.assertIn("assets/dunder_park.jpg", hashes)
            self.assertEqual(git(self.remote, "show", "main:README.md"), "A concurrent reviewed update.")
            different = str(uuid.uuid4())
            with self.assertRaisesRegex(ValueError, "current or a newer"):
                deploy_release(self.repo, self.replacement_export(different, cutoff), different, self.root / "scans")

    def test_explicit_refresh_keeps_morning_archive_and_cannot_roll_back(self):
        now = datetime(2027, 1, 2, 1, tzinfo=timezone.utc)
        morning = latest(3, now)
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        with patch("daily_news.delivery.pages.datetime", wraps=datetime) as clock, patch("daily_news.delivery.pages.scan_export"):
            clock.now.return_value = now
            original = self.replacement_export(first, morning)
            update = self.replacement_export(second, now)
            for source in (original, update):
                path = source / "release.json"
                data = json.loads(path.read_text())
                path.write_text(json.dumps({**data, "generated_at": now.isoformat()}))
            with self.assertRaisesRegex(ValueError, "existing edition"):
                deploy_release(self.repo, update, second, self.root, refresh=True)
            deploy_release(self.repo, original, first, self.root)
            with self.assertRaisesRegex(ValueError, "current morning"):
                deploy_release(self.repo, update, second, self.root)
            commit, files = deploy_release(self.repo, update, second, self.root, refresh=True)
            self.assertIn(f"archive/{first}.html", files)
            self.assertTrue(json.loads(git(self.remote, "show", "main:site/release.json"))["manual_refresh"])
            self.assertEqual(deploy_release(self.repo, update, second, self.root, refresh=True), (commit, files))
            with self.assertRaisesRegex(ValueError, "current or a newer"):
                deploy_release(self.repo, original, first, self.root)

    def test_replacement_validator_refuses_changed_and_unlisted_files(self):
        edition = str(uuid.uuid4())
        source = self.replacement_export(edition, latest(3, datetime.now(timezone.utc)))
        (source / "private.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Unexpected files"):
            verify_release_directory(source)
        (source / "private.json").unlink()
        (source / "index.html").write_text("Changed.")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            verify_release_directory(source)

    def test_publish_is_site_only_and_retries_same_commit(self):
        self.export()
        with patch('daily_news.legacy.automation.verify_release_directory', side_effect=lambda path, *_: json.loads((path / 'release.json').read_text())), patch('daily_news.legacy.automation.scan_export'):
            sha = publish_export(self.repo, self.state_path, self.state)
            self.assertEqual(sha, git(self.remote, 'rev-parse', 'refs/heads/main'))
            self.assertEqual(set(git(self.repo, 'diff-tree', '--no-commit-id', '--name-only', '-r', sha).splitlines()), {'site/index.html', 'site/release.json'})
            self.assertEqual(publish_export(self.repo, self.state_path, self.state), sha)
        self.assertEqual(json.loads(self.state_path.read_text())['commit'], sha)

    def test_code_edits_block_publication(self):
        self.export()
        (self.repo / 'README.md').write_text('Unexpected code edit')
        before = git(self.remote, 'rev-parse', 'refs/heads/main')
        with patch('daily_news.legacy.automation.verify_release_directory', side_effect=lambda path, *_: json.loads((path / 'release.json').read_text())), patch('daily_news.legacy.automation.scan_export'):
            with self.assertRaises(ValueError):
                publish_export(self.repo, self.state_path, self.state)
        self.assertEqual(git(self.remote, 'rev-parse', 'refs/heads/main'), before)

    def test_failed_push_keeps_commit_for_retry_without_rebuilding(self):
        self.export()
        original = subprocess.run
        def fail_push(args, **kwargs):
            if 'push' in args:
                raise subprocess.CalledProcessError(1, args)
            return original(args, **kwargs)
        with patch('daily_news.legacy.automation.verify_release_directory', side_effect=lambda path, *_: json.loads((path / 'release.json').read_text())), patch('daily_news.legacy.automation.scan_export'):
            with patch('daily_news.legacy.automation.subprocess.run', side_effect=fail_push):
                with self.assertRaises(subprocess.CalledProcessError):
                    publish_export(self.repo, self.state_path, self.state)
            saved = json.loads(self.state_path.read_text())
            self.assertEqual(saved['commit'], git(self.repo, 'rev-parse', 'HEAD'))
            self.assertEqual(publish_export(self.repo, self.state_path, saved), saved['commit'])

    def test_unrelated_local_commit_cannot_be_pushed(self):
        (self.repo / 'README.md').write_text('Unreviewed code')
        git(self.repo, 'add', 'README.md')
        git(self.repo, 'commit', '-qm', 'Unreviewed')
        with self.assertRaises(ValueError):
            prepare_checkout(self.repo, {})

    def test_new_attempt_is_not_blocked_by_failed_previous_commit(self):
        first = publication_checkout(self.repo, str(uuid.uuid4()))
        (first / 'README.md').write_text('A pending commit')
        git(first, 'add', 'README.md')
        git(first, 'commit', '-qm', 'Pending publication')
        second = publication_checkout(self.repo, str(uuid.uuid4()))
        prepare_checkout(second, {})
        self.assertEqual(git(second, 'rev-parse', 'HEAD'), git(self.remote, 'rev-parse', 'main'))
        self.assertNotEqual(git(first, 'rev-parse', 'HEAD'), git(second, 'rev-parse', 'HEAD'))

    def test_reviewed_code_merge_during_generation_preserves_site_export(self):
        self.export()
        reviewer = self.root / 'reviewer'
        subprocess.run(['git', 'clone', '-q', '--branch', 'main', str(self.remote), str(reviewer)], check=True)
        (reviewer / 'README.md').write_text('Reviewed update')
        git(reviewer, 'add', 'README.md')
        git(reviewer, 'commit', '-qm', 'Reviewed code')
        git(reviewer, 'push', '-q', 'origin', 'main')
        prepare_checkout(self.repo, self.state)
        self.assertEqual((self.repo / 'README.md').read_text(), 'Reviewed update')
        self.assertEqual(json.loads((self.repo / 'site/release.json').read_text())['run_id'], self.run)

    def test_older_attempt_cannot_replace_newer_public_edition(self):
        self.export()
        git(self.repo, 'add', 'site/index.html', 'site/release.json')
        git(self.repo, 'commit', '-qm', 'Newer public edition')
        git(self.repo, 'push', '-q', 'origin', 'main')
        before = git(self.remote, 'rev-parse', 'refs/heads/main')
        self.export(datetime.now(timezone.utc) - timedelta(hours=1))
        with patch('daily_news.legacy.automation.verify_release_directory', side_effect=lambda path, *_: json.loads((path / 'release.json').read_text())), patch('daily_news.legacy.automation.scan_export'):
            with self.assertRaisesRegex(ValueError, 'newer public edition'):
                publish_export(self.repo, self.state_path, self.state)
        self.assertEqual(git(self.remote, 'rev-parse', 'refs/heads/main'), before)

    def test_accepted_push_with_lost_response_can_be_confirmed_on_retry(self):
        self.export()
        original = subprocess.run
        def lose_response(args, **kwargs):
            result = original(args, **kwargs)
            if 'push' in args:
                raise subprocess.CalledProcessError(1, args)
            return result
        with patch('daily_news.legacy.automation.verify_release_directory', side_effect=lambda path, *_: json.loads((path / 'release.json').read_text())), patch('daily_news.legacy.automation.scan_export'):
            with patch('daily_news.legacy.automation.subprocess.run', side_effect=lose_response):
                with self.assertRaises(subprocess.CalledProcessError):
                    publish_export(self.repo, self.state_path, self.state)
            state = json.loads(self.state_path.read_text())
            self.assertEqual(state['commit'], git(self.remote, 'rev-parse', 'refs/heads/main'))
            self.assertEqual(publish_export(self.repo, self.state_path, state), state['commit'])

    def test_future_or_stale_edition_fails_freshness(self):
        now = datetime.now(timezone.utc)
        for delta in (timedelta(hours=-17), timedelta(hours=1)):
            with self.assertRaises(ValueError):
                publication_age({'generated_at': (now + delta).isoformat()}, now=now)
        self.assertAlmostEqual(publication_age({'generated_at': (now - timedelta(hours=2)).isoformat()}, now=now), 2)

class RefreshRecoveryTests(unittest.TestCase):
    def setUp(self):
        import os
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.previous = Path.cwd()
        os.chdir(self.temp.name)
        self.addCleanup(os.chdir, self.previous)
        self.attempt = str(uuid.uuid4())
        self.run = str(uuid.uuid4())
        self.env = patch.dict(os.environ, {
            'NEWS_PUBLISH_CHECKOUT': str(Path('publisher').resolve()),
            'NEWS_PUBLIC_URL': 'https://example.github.io/news/',
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        from unittest.mock import MagicMock
        self.store = MagicMock()
        self.path = Path('.local/automation') / (self.attempt + '.json')

    def test_build_failure_retains_identity_and_next_attempt_resumes_it(self):
        def fail(*args, **kwargs):
            kwargs['on_run_created'](self.run)
            raise RuntimeError('Collection interrupted')
        with patch('daily_news.legacy.automation.publication_checkout', return_value=Path('publisher')), patch('daily_news.legacy.automation.prepare_checkout'), patch('daily_news.legacy.automation.run_workflow', side_effect=fail):
            with self.assertRaises(RuntimeError):
                refresh(self.attempt, store=self.store, model=object(), notify=lambda _: None)
        self.assertEqual(json.loads(self.path.read_text())['run_id'], self.run)
        with patch('daily_news.legacy.automation.publication_checkout', return_value=Path('publisher')), patch('daily_news.legacy.automation.prepare_checkout'), patch('daily_news.legacy.automation.run_workflow', return_value={'run_id': self.run}) as build, patch('daily_news.legacy.automation.export_publication'), patch('daily_news.legacy.automation.publish_export'), patch('daily_news.legacy.automation.confirm_publication', return_value={'files_verified': 4}):
            result = refresh(self.attempt, store=self.store, model=object(), notify=lambda _: None)
        self.assertEqual(build.call_args.kwargs['run_id'], self.run)
        self.assertEqual(result['confirmed']['files_verified'], 4)
        self.store.lock_run.assert_called_with('automatic-publication')

    def test_delivery_failure_retries_without_building_or_exporting_again(self):
        from daily_news.legacy.automation import save_attempt
        save_attempt(self.path, {'attempt_id': self.attempt, 'run_id': self.run, 'commit': 'a' * 40})
        with patch('daily_news.legacy.automation.publication_checkout', return_value=Path('publisher')), patch('daily_news.legacy.automation.prepare_checkout'), patch('daily_news.legacy.automation.run_workflow') as build, patch('daily_news.legacy.automation.export_publication') as export, patch('daily_news.legacy.automation.publish_export'), patch('daily_news.legacy.automation.confirm_publication', side_effect=ValueError('Not yet delivered')), patch.dict('os.environ', {'NEWS_DEPLOY_TIMEOUT_SECONDS':'0'}):
            with self.assertRaises(TimeoutError):
                refresh(self.attempt, store=self.store, model=object(), notify=lambda _: None)
        build.assert_not_called()
        export.assert_not_called()
        self.assertNotIn('confirmed', json.loads(self.path.read_text()))

    def test_competing_launch_does_no_work(self):
        self.store.lock_run.return_value.__enter__.side_effect = RuntimeError('Already running')
        with patch('daily_news.legacy.automation.publication_checkout', return_value=Path('publisher')), patch('daily_news.legacy.automation.prepare_checkout') as prepare:
            with self.assertRaises(RuntimeError):
                refresh(self.attempt, store=self.store, model=object(), notify=lambda _: None)
        prepare.assert_not_called()
        self.assertFalse(self.path.exists())
