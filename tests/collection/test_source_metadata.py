"""Exercise source attribution settings and compatibility with earlier batches."""

import json
import tempfile
import unittest
from pathlib import Path

from daily_news.collection.config import DEFAULT_MEDIA, load_config, source_metadata
from daily_news.collection.routes import ROUTES


class SourceMetadataTests(unittest.TestCase):
    def registry(self, settings=""):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sources.toml"
            path.write_text('[[sources]]\nid="news"\nroute="rss"\nurl="https://example.org/feed"\n' + settings)
            return load_config(path)["sources"][0]

    def test_old_and_new_sources_share_defaults_without_rewriting_old_snapshots(self):
        legacy = {"id": "news", "route": "rss"}
        expected = {"publisher_family": "news", "medium": "feed", "beats": [], "cadence_hours": None}
        self.assertEqual(source_metadata(legacy), expected)
        self.assertEqual(legacy, {"id": "news", "route": "rss"})
        self.assertTrue(self.registry().items() >= expected.items())
        self.assertEqual(set(DEFAULT_MEDIA), set(ROUTES))

    def test_explicit_values_survive_snapshot_and_override_route_defaults(self):
        saved = self.registry('publisher_family="wire"\nmedium="news"\nbeats=["nz","world"]\ncadence_hours=8\nlimit=4')
        snapshot = json.loads(json.dumps(saved))
        metadata = source_metadata(snapshot)
        self.assertEqual(metadata, {
            "publisher_family": "wire", "medium": "news", "beats": ["nz", "world"], "cadence_hours": 8,
        })
        self.assertEqual(snapshot["limit"], 4)
        metadata["beats"].clear()
        self.assertEqual(snapshot, saved)

    def test_invalid_metadata_is_rejected(self):
        for value in ('publisher_family=""', 'medium=2', 'beats="nz"', 'beats=["a","a"]', 'beats=[" "]',
                      'beats=[1]', 'cadence_hours=true', 'cadence_hours=0', 'cadence_hours=1.5'):
            with self.subTest(value), self.assertRaisesRegex(ValueError, value.split("=")[0]):
                self.registry(value)
