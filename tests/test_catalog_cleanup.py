import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from catalog.generator import generate_catalog, scan_local, upload_catalog
from cleanup.cleanup import cleanup, find_candidates


class CatalogTests(unittest.TestCase):
    def test_local_catalog_has_stable_urls_and_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scene = root / "example"
            scene.mkdir()
            metadata = {
                "scene_id": "scene a safe id",
                "satellite": "Sentinel-1A",
                "acquisition_time": "2026-08-04T12:00:00Z",
                "processed_time": "2026-08-04T13:00:00Z",
                "location": "Test",
                "bbox": [-1, -2, 3, 4],
                "center": [1, 1],
            }
            result_filename = f"{metadata['scene_id']}_result.tif"
            metadata["result_filename"] = result_filename
            (scene / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
            (scene / result_filename).write_bytes(b"x" * 1024)
            records = list(scan_local(root, "https://public.example"))
            output = root / "catalog.json"
            result = generate_catalog(records, output)
            self.assertEqual(result["scene_count"], 1)
            self.assertIn("scene%20a%20safe%20id", records[0]["result_url"])
            self.assertEqual(records[0]["file_size_mb"], 0.001)
            self.assertNotIn("quicklook_url", records[0])
            self.assertNotIn("quicklook_map_url", records[0])

    def test_catalog_upload_is_verified(self):
        class FakeClient:
            def put_object(inner, **kwargs):
                inner.item = kwargs

            def head_object(inner, **kwargs):
                return {
                    "ContentLength": len(inner.item["Body"]),
                    "Metadata": inner.item["Metadata"],
                }

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            path.write_text('{"scenes": []}\n', encoding="utf-8")
            client = FakeClient()
            self.assertEqual(upload_catalog(client, "bucket", path), "catalog.json")
            self.assertEqual(client.item["ContentType"], "application/json; charset=utf-8")
            self.assertEqual(client.item["CacheControl"], "no-cache, max-age=0")


class CleanupTests(unittest.TestCase):
    def _scene(self, root: Path, relative: str, verified=True, acquisition_time=None):
        scene = root / relative
        scene.mkdir(parents=True)
        (scene / "data.bin").write_bytes(b"data")
        (scene / ".rapid-upload.json").write_text(json.dumps({"verified": verified, "files": [{}]}), encoding="utf-8")
        if acquisition_time:
            (scene / "metadata.json").write_text(json.dumps({"acquisition_time": acquisition_time}), encoding="utf-8")
        return scene

    def test_dry_run_and_archive_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            removable = self._scene(root, "scenes/one")
            protected = self._scene(root, "archive/two")
            self.assertEqual(find_candidates(root), [removable])
            cleanup(root, dry_run=True)
            self.assertTrue(removable.exists())
            cleanup(root, dry_run=False)
            self.assertFalse(removable.exists())
            self.assertTrue(protected.exists())

    def test_age_filter_uses_acquisition_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = (datetime.now(timezone.utc) - timedelta(days=61)).isoformat()
            recent = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
            old_scene = self._scene(root, "old", acquisition_time=old)
            recent_scene = self._scene(root, "recent", acquisition_time=recent)
            self.assertEqual(find_candidates(root, older_than_days=60), [old_scene])
            self.assertTrue(recent_scene.exists())


if __name__ == "__main__":
    unittest.main()
