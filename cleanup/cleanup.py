"""Delete verified local scenes while always protecting archive directories."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from catalog.incremental import update_catalog

LOG = logging.getLogger("rapid.cleanup")
RECEIPT = ".rapid-upload.json"


def _is_archive(path: Path, root: Path) -> bool:
    return any(part.lower() == "archive" for part in path.relative_to(root).parts)


def _verified(scene: Path) -> bool:
    try:
        data = json.loads((scene / RECEIPT).read_text(encoding="utf-8"))
        return data.get("verified") is True and bool(data.get("files"))
    except (OSError, json.JSONDecodeError):
        return False


def _scene_time(scene: Path) -> datetime:
    """Use acquisition time for retention, falling back to directory mtime."""
    try:
        metadata = json.loads((scene / "metadata.json").read_text(encoding="utf-8"))
        value = str(metadata["acquisition_time"]).replace("Z", "+00:00")
        acquired = datetime.fromisoformat(value)
        return acquired.replace(tzinfo=timezone.utc) if acquired.tzinfo is None else acquired.astimezone(timezone.utc)
    except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError):
        return datetime.fromtimestamp(scene.stat().st_mtime, timezone.utc)


def find_candidates(root: Path, older_than_days: int | None = None) -> list[Path]:
    root = root.resolve()
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days) if older_than_days is not None else None
    candidates: list[Path] = []
    for receipt in root.rglob(RECEIPT):
        scene = receipt.parent
        if _is_archive(scene, root) or not _verified(scene):
            continue
        if cutoff is not None:
            if _scene_time(scene) >= cutoff:
                continue
        candidates.append(scene)
    return sorted(candidates)


def cleanup(root: Path, *, older_than_days: int | None = None, dry_run: bool = True) -> list[Path]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"Cleanup root does not exist: {root}")
    candidates = find_candidates(root, older_than_days)
    for scene in candidates:
        LOG.info("%s %s", "WOULD DELETE" if dry_run else "DELETE", scene)
    if dry_run:
        return candidates
    for scene in candidates:
        resolved = scene.resolve()
        if root not in resolved.parents or _is_archive(resolved, root):
            raise RuntimeError(f"Refusing unsafe deletion: {resolved}")
        shutil.rmtree(resolved)
    return candidates


def _r2_scene_time(client: Any, bucket: str, item: dict[str, Any]) -> datetime:
    try:
        body = client.get_object(Bucket=bucket, Key=item["Key"])["Body"].read()
        metadata = json.loads(body)
        acquired = datetime.fromisoformat(str(metadata["acquisition_time"]).replace("Z", "+00:00"))
        return acquired.replace(tzinfo=timezone.utc) if acquired.tzinfo is None else acquired.astimezone(timezone.utc)
    except (KeyError, ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
        modified = item.get("LastModified")
        if not isinstance(modified, datetime):
            raise ValueError(f"R2 object has neither a valid acquisition time nor LastModified: {item.get('Key')}")
        return modified.replace(tzinfo=timezone.utc) if modified.tzinfo is None else modified.astimezone(timezone.utc)


def find_r2_candidates(
    client: Any,
    bucket: str,
    prefix: str = "scenes",
    older_than_days: int | None = None,
) -> list[str]:
    """Return complete R2 scene prefixes eligible for expiration."""
    prefix = prefix.strip("/")
    if not prefix:
        raise ValueError("R2 cleanup prefix must not be empty")
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days) if older_than_days is not None else None
    candidates: list[str] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/"):
        for item in page.get("Contents", []):
            key = str(item["Key"])
            if not key.endswith("/metadata.json"):
                continue
            scene_prefix = key.rsplit("/", 1)[0]
            if "archive" in (part.lower() for part in PurePosixPath(scene_prefix).parts):
                continue
            if cutoff is not None and _r2_scene_time(client, bucket, item) >= cutoff:
                continue
            candidates.append(scene_prefix)
    return sorted(set(candidates))


def cleanup_r2(
    client: Any,
    bucket: str,
    *,
    prefix: str = "scenes",
    older_than_days: int | None = None,
    dry_run: bool = True,
    catalog_key: str = "catalog.json",
) -> list[str]:
    """Delete every object under expired R2 scene prefixes; dry-run by default."""
    candidates = find_r2_candidates(client, bucket, prefix, older_than_days)
    for scene_prefix in candidates:
        LOG.info("%s s3://%s/%s/", "WOULD DELETE" if dry_run else "DELETE", bucket, scene_prefix)
    if dry_run:
        return candidates
    paginator = client.get_paginator("list_objects_v2")
    for scene_prefix in candidates:
        keys: list[dict[str, str]] = []
        for page in paginator.paginate(Bucket=bucket, Prefix=f"{scene_prefix}/"):
            keys.extend({"Key": str(item["Key"])} for item in page.get("Contents", []))
        for start in range(0, len(keys), 1000):
            response = client.delete_objects(Bucket=bucket, Delete={"Objects": keys[start:start + 1000], "Quiet": True})
            if response.get("Errors"):
                raise RuntimeError(f"R2 deletion failed for {scene_prefix}: {response['Errors']}")
        try:
            update_catalog(client, bucket, remove_ids=[scene_prefix.rsplit("/", 1)[-1]], key=catalog_key)
        except Exception as exc:
            raise RuntimeError(f"Deleted {scene_prefix}, but catalog update failed; run catalog.generator --source r2 --upload-r2 to repair: {exc}") from exc
    return candidates


def main() -> int:
    parser = argparse.ArgumentParser(description="Safely clean local or R2 RAPID scenes")
    parser.add_argument("root", type=Path, nargs="?", help="local prepared-results root (omit with --r2)")
    parser.add_argument("--r2", action="store_true", help="clean expired scenes from Cloudflare R2")
    parser.add_argument("--bucket", default=os.getenv("R2_BUCKET"), help="R2 bucket (default: R2_BUCKET)")
    parser.add_argument("--endpoint-url", default=os.getenv("R2_ENDPOINT_URL"), help="R2 endpoint (default: R2_ENDPOINT_URL)")
    parser.add_argument("--prefix", default=os.getenv("R2_PREFIX", "scenes"), help="R2 scene prefix")
    parser.add_argument("--older-than-days", type=int, help="only remove scenes older than N days")
    parser.add_argument("--execute", action="store_true", help="perform deletion (default is dry-run)")
    args = parser.parse_args()
    if args.older_than_days is not None and args.older_than_days < 0:
        parser.error("--older-than-days must be non-negative")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.r2:
        if args.root is not None:
            parser.error("root cannot be used with --r2")
        if not args.bucket or not args.endpoint_url:
            parser.error("--bucket/R2_BUCKET and --endpoint-url/R2_ENDPOINT_URL are required with --r2")
        import boto3

        client = boto3.client("s3", endpoint_url=args.endpoint_url, region_name=os.getenv("AWS_DEFAULT_REGION", "auto"))
        deleted = cleanup_r2(
            client,
            args.bucket,
            prefix=args.prefix,
            older_than_days=args.older_than_days,
            dry_run=not args.execute,
            catalog_key=os.getenv("R2_CATALOG_KEY", "catalog.json"),
        )
    else:
        if args.root is None:
            parser.error("root is required unless --r2 is used")
        deleted = cleanup(args.root, older_than_days=args.older_than_days, dry_run=not args.execute)
    LOG.info("%s %d scene(s)", "Matched" if not args.execute else "Deleted", len(deleted))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
