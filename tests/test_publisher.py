import json
import io
import hashlib
import tempfile
import unittest
from pathlib import Path

from botocore.exceptions import ClientError
from publisher.publisher import PublishConfig, PublishError, publish_scene


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.upload_count = 0
        self.catalog_writes = 0

    def seed_catalog(self, bucket="bucket", scenes=None):
        body = json.dumps({"schema_version": 1, "scene_count": len(scenes or []), "scenes": scenes or []}).encode()
        self.objects[(bucket, "catalog.json")] = {"body": body, "metadata": {}}

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        body = self.objects[(Bucket, Key)]["body"]
        return {"Body": io.BytesIO(body), "ETag": hashlib.md5(body).hexdigest()}

    def put_object(self, Bucket, Key, Body, IfMatch, **kwargs):
        current = self.objects[(Bucket, Key)]["body"]
        if hashlib.md5(current).hexdigest() != IfMatch:
            raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
        self.catalog_writes += 1
        self.objects[(Bucket, Key)] = {"body": Body, "metadata": kwargs["Metadata"]}

    def head_object(self, Bucket, Key):
        try:
            item = self.objects[(Bucket, Key)]
        except KeyError:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": len(item["body"]), "Metadata": item["metadata"]}

    def upload_file(self, path, bucket, key, ExtraArgs):
        self.upload_count += 1
        self.objects[(bucket, key)] = {"body": Path(path).read_bytes(), "metadata": ExtraArgs["Metadata"],
                                       "cache_control": ExtraArgs.get("CacheControl")}


class PublisherTests(unittest.TestCase):
    def _make_scene(self, root):
        scene = root / "scene-one"
        scene.mkdir()
        metadata = {"scene_id": "scene-one", "acquisition_time": "2026-08-04T12:00:00Z",
                    "satellite": "NISAR", "processed_time": "2026-08-05T00:00:00Z",
                    "location": "Test", "bbox": [0, 0, 1, 1], "center": [0.5, 0.5]}
        result_filename = f"{scene.name}_results.zip"
        metadata["result_filename"] = result_filename
        (scene / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
        for name in (result_filename, "quicklook.png", "quicklook_map.png"):
            (scene / name).write_bytes(name.encode())
        return scene

    def test_upload_verify_and_skip_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = self._make_scene(Path(tmp))
            client = FakeS3()
            client.seed_catalog()
            config = PublishConfig("bucket", "https://api.example", "https://public.example")
            first = publish_scene(scene, config, client=client)
            self.assertTrue(first["verified"])
            self.assertEqual(client.upload_count, 2)
            self.assertEqual(
                {key.rsplit("/", 1)[-1] for _, key in client.objects},
                {f"{scene.name}_results.zip", "metadata.json", "catalog.json"},
            )
            for name in (f"{scene.name}_results.zip", "metadata.json"):
                self.assertEqual(client.objects[("bucket", f"scenes/202608/{scene.name}/{name}")]["cache_control"], "no-cache")
            second = publish_scene(scene, config, client=client)
            self.assertEqual(client.upload_count, 2)
            self.assertTrue(all(item["action"] == "skipped" for item in second["files"]))
            self.assertTrue((scene / ".rapid-upload.json").is_file())
            self.assertEqual(client.catalog_writes, 1)
            catalog = json.loads(client.objects[("bucket", "catalog.json")]["body"])
            self.assertEqual(catalog["scenes"][0]["scene_id"], scene.name)

    def test_rejects_path_like_scene_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = self._make_scene(Path(tmp))
            metadata = json.loads((scene / "metadata.json").read_text())
            metadata["scene_id"] = "../escape"
            (scene / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
            with self.assertRaises(PublishError):
                publish_scene(scene, PublishConfig("b", "e", "p"), client=FakeS3())

    def test_supports_legacy_morph_final_without_result_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = Path(tmp) / "legacy"
            scene.mkdir()
            metadata = {"scene_id": "legacy", "satellite": "S1", "acquisition_time": "2026-01-01T00:00:00Z",
                        "processed_time": "2026-01-01T00:00:00Z", "location": "Test", "bbox": [0, 0, 1, 1], "center": [0.5, 0.5]}
            (scene / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
            (scene / "Morph_final.tif").write_bytes(b"legacy")
            client = FakeS3()
            client.seed_catalog("b")
            receipt = publish_scene(scene, PublishConfig("b", "e", "p"), client=client)
            self.assertEqual({item["path"] for item in receipt["files"]}, {"Morph_final.tif", "metadata.json"})

    def test_failed_catalog_update_can_be_retried_without_reupload(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = self._make_scene(Path(tmp))
            client = FakeS3()
            config = PublishConfig("bucket", "e", "p")
            with self.assertRaisesRegex(PublishError, "catalog update failed"):
                publish_scene(scene, config, client=client)
            self.assertFalse((scene / ".rapid-upload.json").exists())
            client.seed_catalog()
            publish_scene(scene, config, client=client)
            self.assertEqual(client.upload_count, 2)


if __name__ == "__main__":
    unittest.main()
