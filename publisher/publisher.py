"""Cloudflare R2 scene publisher."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import mimetypes
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import boto3
from botocore.exceptions import ClientError

from catalog.generator import _record
from catalog.incremental import update_catalog

LOG = logging.getLogger("rapid.publisher")
RECEIPT_NAME = ".rapid-upload.json"


class PublishError(RuntimeError):
    """Raised when publishing or verification fails."""


@dataclass(frozen=True)
class PublishConfig:
    bucket: str
    endpoint_url: str
    public_base_url: str
    prefix: str = "scenes"
    region: str = "auto"
    catalog_key: str = "catalog.json"

    @classmethod
    def from_env(cls) -> "PublishConfig":
        env_names = {
            "bucket": "R2_BUCKET",
            "endpoint_url": "R2_ENDPOINT_URL",
            "public_base_url": "R2_PUBLIC_BASE_URL",
        }
        required = {name: os.getenv(env) for name, env in env_names.items()}
        missing = [env_names[name] for name, value in required.items() if not value]
        if missing:
            raise PublishError("Missing environment variables: " + ", ".join(missing))
        return cls(
            bucket=required["bucket"] or "",
            endpoint_url=required["endpoint_url"] or "",
            public_base_url=required["public_base_url"] or "",
            prefix=os.getenv("R2_PREFIX", "scenes").strip("/"),
            region=os.getenv("AWS_DEFAULT_REGION", "auto"),
            catalog_key=os.getenv("R2_CATALOG_KEY", "catalog.json"),
        )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _metadata(scene_dir: Path) -> dict[str, Any]:
    path = scene_dir / "metadata.json"
    if not path.is_file():
        raise PublishError(f"Required file is missing: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PublishError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PublishError("metadata.json must contain a JSON object")
    return data


def _scene_month(scene_id: str, metadata: dict[str, Any]) -> str:
    value = metadata.get("acquisition_time")
    if value:
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime("%Y%m")
        except ValueError:
            raise PublishError("metadata acquisition_time must be an ISO-8601 timestamp")
    match = re.search(r"(20\d{2})[-_]?([01]\d)", scene_id)
    return "".join(match.groups()) if match else datetime.now(timezone.utc).strftime("%Y%m")


def _validate_scene_id(scene_id: str) -> None:
    if not scene_id or scene_id in {".", ".."} or "/" in scene_id or "\\" in scene_id:
        raise PublishError("scene_id must be a non-empty single path component")


def _url(base: str, key: str) -> str:
    return f"{base.rstrip('/')}/{quote(key, safe='/')}"


def _unchanged(client: Any, bucket: str, key: str, size: int, checksum: str) -> bool:
    try:
        head = client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            return False
        raise
    return head.get("ContentLength") == size and head.get("Metadata", {}).get("sha256") == checksum


def publish_scene(
    scene_dir: Path | str,
    config: PublishConfig,
    *,
    overwrite: bool = False,
    client: Any | None = None,
) -> dict[str, Any]:
    """Upload a scene directory and return a successful-upload receipt."""
    scene_dir = Path(scene_dir).resolve()
    if not scene_dir.is_dir():
        raise PublishError(f"Scene directory does not exist: {scene_dir}")
    metadata = _metadata(scene_dir)
    scene_id = str(metadata.get("scene_id") or scene_dir.name)
    _validate_scene_id(scene_id)
    configured_result = metadata.get("result_filename")
    if configured_result:
        result_filename = str(configured_result)
    elif (scene_dir / f"{scene_id}_result.tif").is_file():
        result_filename = f"{scene_id}_result.tif"
    else:
        result_filename = "Morph_final.tif"
    if result_filename not in {f"{scene_id}_result.tif", f"{scene_id}_results.zip", "Morph_final.tif"}:
        raise PublishError("metadata result_filename is not a supported scene result name")
    publish_files = (result_filename, "metadata.json")
    missing_files = [name for name in publish_files if not (scene_dir / name).is_file()]
    if missing_files:
        raise PublishError("Required scene files are missing: " + ", ".join(missing_files))
    month = _scene_month(scene_id, metadata)
    root_key = "/".join(part for part in (config.prefix.strip("/"), month, scene_id) if part)
    client = client or boto3.client("s3", endpoint_url=config.endpoint_url, region_name=config.region)
    # The preparation directory intentionally retains quicklooks for inspection,
    # but the website only needs metadata and the primary downloadable result in R2.
    files = [scene_dir / name for name in publish_files]
    try:
        record = _record(metadata, scene_id, result_filename,
                         {name: _url(config.public_base_url, f"{root_key}/{name}") for name in publish_files},
                         (scene_dir / result_filename).stat().st_size)
    except ValueError as exc:
        raise PublishError(str(exc)) from exc

    uploaded: list[dict[str, Any]] = []
    for path in files:
        relative = path.relative_to(scene_dir).as_posix()
        key = f"{root_key}/{relative}"
        size, checksum = path.stat().st_size, _sha256(path)
        if not overwrite and _unchanged(client, config.bucket, key, size, checksum):
            LOG.info("SKIP unchanged %s", key)
            action = "skipped"
        else:
            # Keys stay stable when a scene is republished (e.g. real-time result replaced by
            # the coherence result), so CDN copies must revalidate instead of going stale.
            args: dict[str, Any] = {"Metadata": {"sha256": checksum}, "CacheControl": "no-cache"}
            content_type, _ = mimetypes.guess_type(path.name)
            if content_type:
                args["ContentType"] = content_type
            LOG.info("UPLOAD %s -> s3://%s/%s", path, config.bucket, key)
            client.upload_file(str(path), config.bucket, key, ExtraArgs=args)
            action = "uploaded"
        head = client.head_object(Bucket=config.bucket, Key=key)
        if head.get("ContentLength") != size or head.get("Metadata", {}).get("sha256") != checksum:
            raise PublishError(f"Verification failed for s3://{config.bucket}/{key}")
        LOG.info("VERIFIED %s (%d bytes)", key, size)
        uploaded.append({"path": relative, "key": key, "url": _url(config.public_base_url, key), "size": size, "sha256": checksum, "action": action})

    try:
        catalog_action = update_catalog(client, config.bucket, records=[record], key=config.catalog_key)
    except Exception as exc:
        raise PublishError(f"Scene files are verified, but catalog update failed; rerun publication to retry: {exc}") from exc
    receipt = {
        "scene_id": scene_id,
        "bucket": config.bucket,
        "prefix": root_key,
        "uploaded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "verified": True,
        "catalog_action": catalog_action,
        "files": uploaded,
    }
    (scene_dir / RECEIPT_NAME).write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    LOG.info("PUBLISHED %s: %d uploaded, %d unchanged", scene_id, sum(x["action"] == "uploaded" for x in uploaded), sum(x["action"] == "skipped" for x in uploaded))
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish one RAPID scene to Cloudflare R2")
    parser.add_argument("scene_dir", type=Path)
    parser.add_argument("--overwrite", action="store_true", help="upload every file even when unchanged")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        receipt = publish_scene(args.scene_dir, PublishConfig.from_env(), overwrite=args.overwrite)
    except (PublishError, ClientError) as exc:
        LOG.error("Publish failed: %s", exc)
        return 1
    print(json.dumps(receipt, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
