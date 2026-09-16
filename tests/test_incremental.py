import json
import unittest
from botocore.exceptions import ClientError

from catalog.incremental import update_catalog
from test_publisher import FakeS3


def record(name, date="2026-07-01T00:00:00Z"):
    return {"scene_id": name, "acquisition_time": date, "result_url": f"https://example/{name}"}


class IncrementalTests(unittest.TestCase):
    def test_preserves_remote_only_scenes_replaces_and_removes(self):
        client = FakeS3()
        client.seed_catalog(scenes=[record("remote-only"), record("replace")])
        updated = record("replace", "2026-08-01T00:00:00Z")
        update_catalog(client, "bucket", records=[updated, record("new")])
        catalog = json.loads(client.objects[("bucket", "catalog.json")]["body"])
        self.assertEqual(catalog["scene_count"], 3)
        self.assertEqual(catalog["scenes"][0], updated)
        update_catalog(client, "bucket", remove_ids=["replace"])
        catalog = json.loads(client.objects[("bucket", "catalog.json")]["body"])
        self.assertEqual({r["scene_id"] for r in catalog["scenes"]}, {"remote-only", "new"})

    def test_concurrent_writer_is_preserved_on_retry(self):
        class ConflictingClient(FakeS3):
            conflict = True

            def put_object(self, **kwargs):
                if self.conflict:
                    self.conflict = False
                    self.seed_catalog(scenes=[record("concurrent")])
                return super().put_object(**kwargs)

        client = ConflictingClient()
        client.seed_catalog()
        update_catalog(client, "bucket", records=[record("ours")])
        catalog = json.loads(client.objects[("bucket", "catalog.json")]["body"])
        self.assertEqual({r["scene_id"] for r in catalog["scenes"]}, {"concurrent", "ours"})

    def test_missing_or_corrupt_catalog_is_not_overwritten(self):
        client = FakeS3()
        with self.assertRaisesRegex(RuntimeError, "missing"):
            update_catalog(client, "bucket", records=[record("ours")])
        client.objects[("bucket", "catalog.json")] = {"body": b"invalid", "metadata": {}}
        with self.assertRaises(ValueError):
            update_catalog(client, "bucket", records=[record("ours")])
        self.assertEqual(client.catalog_writes, 0)

    def test_conflicts_are_bounded_and_permissions_are_not_retried(self):
        class RejectingClient(FakeS3):
            attempts = 0
            code = "PreconditionFailed"

            def put_object(self, **kwargs):
                self.attempts += 1
                raise ClientError({"Error": {"Code": self.code}}, "PutObject")

        client = RejectingClient()
        client.seed_catalog()
        with self.assertRaisesRegex(RuntimeError, "repeatedly"):
            update_catalog(client, "bucket", records=[record("ours")])
        self.assertEqual(client.attempts, 5)
        client.code, client.attempts = "AccessDenied", 0
        with self.assertRaises(ClientError):
            update_catalog(client, "bucket", records=[record("ours")])
        self.assertEqual(client.attempts, 1)
