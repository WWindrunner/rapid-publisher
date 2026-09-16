"""Exercise manual and daily Python entry points against simulated R2."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import test_prepare
from test_publisher import FakeS3
from prepare import prepare_daily, prepare_one
from publisher import publisher


class PublicationWorkflowTests(unittest.TestCase):
    def test_manual_and_daily_entry_points_preserve_remote_catalog(self):
        client = FakeS3()
        remote = {"scene_id": "remote-only", "acquisition_time": "2025-01-01T00:00:00Z"}
        client.seed_catalog(scenes=[remote])
        env = {"R2_BUCKET": "bucket", "R2_ENDPOINT_URL": "https://api.example",
               "R2_PUBLIC_BASE_URL": "https://public.example", "R2_CATALOG_KEY": "catalog.json",
               "R2_PREFIX": "scenes", "RAPID_LOCATION": "Test Basin"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env), \
                patch("publisher.publisher.boto3.client", return_value=client), redirect_stdout(io.StringIO()):
            root = Path(tmp)
            fixture = test_prepare.PrepareTests()
            manual = fixture._source_scene(root / "manual")
            output = root / "output"
            with patch("sys.argv", ["prepare_one", str(manual), str(output), "--publish"]):
                self.assertEqual(prepare_one.main(), 0)
            daily = fixture._source_scene(root / "daily", manual.name.replace("5B79", "5B80"))
            with patch("sys.argv", ["prepare_daily", str(root / "daily"), str(output)]):
                self.assertEqual(prepare_daily.main(), 0)
            # The HPC script invokes this publisher entry point for each prepared scene.
            for metadata in sorted(output.rglob("metadata.json")):
                with patch("sys.argv", ["publisher", str(metadata.parent)]):
                    self.assertEqual(publisher.main(), 0)
            catalog = json.loads(client.objects[("bucket", "catalog.json")]["body"])
            self.assertEqual({r["scene_id"] for r in catalog["scenes"]}, {manual.name, daily.name, "remote-only"})
            self.assertEqual(client.upload_count, 4)
            self.assertEqual(client.catalog_writes, 2)
            for metadata in output.rglob("metadata.json"):
                self.assertTrue(json.loads((metadata.parent / ".rapid-upload.json").read_text())["verified"])

    def test_manual_entry_point_returns_failure_when_catalog_is_missing(self):
        client = FakeS3()
        config = publisher.PublishConfig("bucket", "https://api.example", "https://public.example")
        with tempfile.TemporaryDirectory() as tmp, \
                patch("prepare.prepare_one.PublishConfig.from_env", return_value=config), \
                patch("publisher.publisher.boto3.client", return_value=client), redirect_stdout(io.StringIO()):
            root = Path(tmp)
            scene = test_prepare.PrepareTests()._source_scene(root / "source")
            with patch("sys.argv", ["prepare_one", str(scene), str(root / "output"), "--publish", "--location", "Test"]):
                self.assertEqual(prepare_one.main(), 1)
            self.assertFalse(list((root / "output").rglob(".rapid-upload.json")))
