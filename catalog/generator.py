"""Generate a stable frontend catalog from local directories or R2 objects."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

import boto3

LOG = logging.getLogger("rapid.catalog")


def _url(base: str, key: str) -> str:
    return f"{base.rstrip('/')}/{quote(key, safe='/')}"


def _result_filename(metadata: dict[str, Any], scene_id: str, available: set[str]) -> str:
    configured = metadata.get("result_filename")
    candidates = [str(configured)] if configured else [f"{scene_id}_result.tif", "Morph_final.tif"]
    filename = next((name for name in candidates if name in available), candidates[0])
    if filename not in {f"{scene_id}_results.zip", f"{scene_id}_result.tif", "Morph_final.tif"}:
        raise ValueError(f"Scene {scene_id} has an invalid result_filename")
    return filename


def _record(metadata: dict[str, Any], scene_id: str, result_filename: str, urls: dict[str, str], size: int) -> dict[str, Any]:
    required = ("satellite", "acquisition_time", "processed_time", "location", "bbox", "center")
    missing = [key for key in required if key not in metadata]
    if missing:
        raise ValueError(f"Scene {scene_id} metadata missing: {', '.join(missing)}")
    if not scene_id or scene_id in {".", ".."} or "/" in scene_id or "\\" in scene_id:
        raise ValueError(f"Scene {scene_id!r} has an unsafe scene_id")
    return {
        "scene_id": scene_id,
        "satellite": metadata["satellite"],
        "acquisition_time": metadata["acquisition_time"],
        "processed_time": metadata["processed_time"],
        "location": metadata["location"],
        "bbox": metadata["bbox"],
        "center": metadata["center"],
        "result_filename": result_filename,
        "result_url": urls[result_filename],
        "metadata_url": urls["metadata.json"],
        "file_size_mb": round(size / (1024 * 1024), 3),
    }


def scan_local(root: Path, public_base_url: str, prefix: str = "scenes") -> Iterable[dict[str, Any]]:
    for metadata_path in sorted(root.rglob("metadata.json")):
        scene = metadata_path.parent
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        scene_id = str(metadata.get("scene_id") or scene.name)
        available = {path.name for path in scene.iterdir() if path.is_file()}
        result_filename = _result_filename(metadata, scene_id, available)
        acquisition = datetime.fromisoformat(str(metadata["acquisition_time"]).replace("Z", "+00:00"))
        key_root = f"{prefix.strip('/')}/{acquisition:%Y%m}/{scene_id}"
        names = (result_filename, "metadata.json")
        missing = [name for name in names if not (scene / name).is_file()]
        if missing:
            raise ValueError(f"Scene {scene_id} missing files: {', '.join(missing)}")
        urls = {name: _url(public_base_url, f"{key_root}/{name}") for name in names}
        yield _record(metadata, scene_id, result_filename, urls, (scene / result_filename).stat().st_size)


def scan_r2(client: Any, bucket: str, public_base_url: str, prefix: str = "scenes") -> Iterable[dict[str, Any]]:
    paginator = client.get_paginator("list_objects_v2")
    objects: dict[str, dict[str, Any]] = {}
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix.strip("/") + "/"):
        for item in page.get("Contents", []):
            objects[item["Key"]] = item
    for key in sorted(k for k in objects if k.endswith("/metadata.json")):
        root = key.rsplit("/", 1)[0]
        metadata = json.loads(client.get_object(Bucket=bucket, Key=key)["Body"].read())
        scene_id = str(metadata.get("scene_id") or root.rsplit("/", 1)[-1])
        available = {object_key.rsplit("/", 1)[-1] for object_key in objects if object_key.startswith(root + "/")}
        result_filename = _result_filename(metadata, scene_id, available)
        names = (result_filename, "metadata.json")
        missing = [name for name in names if f"{root}/{name}" not in objects]
        if missing:
            raise ValueError(f"Scene {scene_id} missing R2 objects: {', '.join(missing)}")
        urls = {name: _url(public_base_url, f"{root}/{name}") for name in names}
        yield _record(metadata, scene_id, result_filename, urls, objects[f"{root}/{result_filename}"]["Size"])


def generate_catalog(records: Iterable[dict[str, Any]], output: Path) -> dict[str, Any]:
    scenes = sorted(records, key=lambda x: (x["acquisition_time"], x["scene_id"]), reverse=True)
    ids = [scene["scene_id"] for scene in scenes]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate scene_id values are not allowed")
    catalog = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "scene_count": len(scenes),
        "scenes": scenes,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    LOG.info("Wrote %d scenes to %s", len(scenes), output)
    return catalog


def upload_catalog(client: Any, bucket: str, catalog_path: Path, key: str = "catalog.json") -> str:
    """Upload a generated catalog and verify its byte size and SHA-256 metadata."""
    if not catalog_path.is_file():
        raise ValueError(f"Catalog does not exist: {catalog_path}")
    key = key.strip("/")
    if not key or key.endswith("/") or ".." in key.split("/"):
        raise ValueError("catalog key must identify a safe object path")
    body = catalog_path.read_bytes()
    checksum = hashlib.sha256(body).hexdigest()
    LOG.info("UPLOAD %s -> s3://%s/%s", catalog_path, bucket, key)
    client.put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType="application/json; charset=utf-8",
        CacheControl="no-cache, max-age=0",
        Metadata={"sha256": checksum},
    )
    head = client.head_object(Bucket=bucket, Key=key)
    if head.get("ContentLength") != len(body) or head.get("Metadata", {}).get("sha256") != checksum:
        raise RuntimeError(f"Verification failed for s3://{bucket}/{key}")
    LOG.info("VERIFIED s3://%s/%s (%d bytes)", bucket, key, len(body))
    return key


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate RAPID catalog.json")
    parser.add_argument("--source", choices=("local", "r2"), required=True)
    parser.add_argument("--root", type=Path, help="local scenes root")
    parser.add_argument("--output", type=Path, default=Path("catalog.json"))
    parser.add_argument("--public-base-url", default=os.getenv("R2_PUBLIC_BASE_URL"))
    parser.add_argument("--prefix", default=os.getenv("R2_PREFIX", "scenes"))
    parser.add_argument("--upload-r2", action="store_true", help="upload and verify the generated catalog in R2")
    parser.add_argument("--catalog-key", default=os.getenv("R2_CATALOG_KEY", "catalog.json"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not args.public_base_url:
        parser.error("--public-base-url or R2_PUBLIC_BASE_URL is required")
    client = None
    bucket = os.getenv("R2_BUCKET")
    endpoint = os.getenv("R2_ENDPOINT_URL")
    if args.source == "local":
        if not args.root:
            parser.error("--root is required for local source")
        records = scan_local(args.root, args.public_base_url, args.prefix)
    else:
        if not bucket or not endpoint:
            parser.error("R2_BUCKET and R2_ENDPOINT_URL are required for R2 source")
        client = boto3.client("s3", endpoint_url=endpoint, region_name=os.getenv("AWS_DEFAULT_REGION", "auto"))
        records = scan_r2(client, bucket, args.public_base_url, args.prefix)
    generate_catalog(records, args.output)
    if args.upload_r2:
        if not bucket or not endpoint:
            parser.error("R2_BUCKET and R2_ENDPOINT_URL are required with --upload-r2")
        client = client or boto3.client("s3", endpoint_url=endpoint, region_name=os.getenv("AWS_DEFAULT_REGION", "auto"))
        key = upload_catalog(client, bucket, args.output, args.catalog_key)
        print(_url(args.public_base_url, key))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
