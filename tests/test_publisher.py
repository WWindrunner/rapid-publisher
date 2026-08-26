import json
import tempfile
import unittest
from pathlib import Path

from botocore.exceptions import ClientError
from publisher.publisher import PublishConfig, PublishError, publish_scene


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.upload_count = 0

    def head_object(self, Bucket, Key):
        try:
            item = self.objects[(Bucket, Key)]
        except KeyError:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": len(item["body"]), "Metadata": item["metadata"]}

    def upload_file(self, path, bucket, key, ExtraArgs):
        self.upload_count += 1
        self.objects[(bucket, key)] = {"body": Path(path).read_bytes(), "metadata": ExtraArgs["Metadata"]}


class PublisherTests(unittest.TestCase):
    def _make_scene(self, root):
        scene = root / "scene-one"
        scene.mkdir()
        metadata = {"scene_id": "scene-one", "acquisition_time": "2026-08-04T12:00:00Z"}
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
            config = PublishConfig("bucket", "https://api.example", "https://public.example")
            first = publish_scene(scene, config, client=client)
            self.assertTrue(first["verified"])
            self.assertEqual(client.upload_count, 2)
            self.assertEqual(
                {key.rsplit("/", 1)[-1] for _, key in client.objects},
                {f"{scene.name}_results.zip", "metadata.json"},
            )
            second = publish_scene(scene, config, client=client)
            self.assertEqual(client.upload_count, 2)
            self.assertTrue(all(item["action"] == "skipped" for item in second["files"]))
            self.assertTrue((scene / ".rapid-upload.json").is_file())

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
            (scene / "metadata.json").write_text(json.dumps({"scene_id": "legacy"}), encoding="utf-8")
            (scene / "Morph_final.tif").write_bytes(b"legacy")
            receipt = publish_scene(scene, PublishConfig("b", "e", "p"), client=FakeS3())
            self.assertEqual({item["path"] for item in receipt["files"]}, {"Morph_final.tif", "metadata.json"})


if __name__ == "__main__":
    unittest.main()
