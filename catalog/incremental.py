"""Merge verified publication changes into the remote catalog without a scene scan."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Iterable

from botocore.exceptions import ClientError

LOG = logging.getLogger("rapid.catalog")


def update_catalog(client: Any, bucket: str, *, records: Iterable[dict[str, Any]] = (),
                   remove_ids: Iterable[str] = (), key: str = "catalog.json") -> str:
    """Conditionally merge changes; retry conflicts without losing other scene records."""
    key = key.strip("/")
    if not key or ".." in key.split("/"):
        raise ValueError("Invalid catalog key")
    additions = {record["scene_id"]: record for record in records}
    removals = set(remove_ids)
    for attempt in range(5):
        try:
            response = client.get_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                raise RuntimeError("Remote catalog is missing; run catalog.generator --source r2 --upload-r2 to initialize or repair it") from exc
            raise
        stream = response["Body"]
        try:
            catalog = json.loads(stream.read())
        finally:
            stream.close()
        if not isinstance(catalog, dict) or catalog.get("schema_version") != 1 or not isinstance(catalog.get("scenes"), list):
            raise ValueError("Invalid remote catalog; use the full catalog repair command")
        existing = catalog["scenes"]
        by_id = {record["scene_id"]: record for record in existing}
        if len(by_id) != len(existing):
            raise ValueError("Duplicate scene IDs in remote catalog; use full repair")
        for scene_id in removals:
            by_id.pop(scene_id, None)
        by_id.update(additions)
        scenes = sorted(by_id.values(), key=lambda x: (x["acquisition_time"], x["scene_id"]), reverse=True)
        if scenes == existing and catalog.get("scene_count") == len(scenes):
            LOG.info("Catalog unchanged: %d scenes", len(scenes))
            return "skipped"
        catalog.update(scenes=scenes, scene_count=len(scenes), generated_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        body = (json.dumps(catalog, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            client.put_object(Bucket=bucket, Key=key, Body=body, IfMatch=response["ETag"],
                              ContentType="application/json; charset=utf-8", CacheControl="no-cache, max-age=0",
                              Metadata={"sha256": hashlib.sha256(body).hexdigest()})
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"PreconditionFailed", "ConditionalRequestConflict", "412", "409"}:
                LOG.info("Catalog changed concurrently; retrying merge (%d/5)", attempt + 1)
                continue
            raise
        LOG.info("Updated catalog: %d scenes (%d upserts, %d removals)", len(scenes), len(additions), len(removals))
        return "updated"
    raise RuntimeError("Catalog changed repeatedly; rerun the operation to retry the incremental update")
