"""Prepare selected files from daily RAPID results for R2 publication."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import rasterio
from rasterio.warp import transform_bounds

LOG = logging.getLogger("rapid.prepare")
DATE_RE = re.compile(r"^20\d{2}-[01]\d-[0-3]\d$")
SCENE_RE = re.compile(r"^(S1[A-Z])_.*?_(20\d{6}T\d{6})_(20\d{6}T\d{6})_")
REQUIRED_SOURCES = {
    "Morph_final.tif": Path("Morph") / "Morph_final.tif",
    "quicklook.png": Path("quicklook.png"),
    "quicklook_map.png": Path("quicklook_map.png"),
}


class PrepareError(RuntimeError):
    """Raised when a processing result cannot be normalized safely."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _same_file(source: Path, destination: Path) -> bool:
    return destination.is_file() and source.stat().st_size == destination.stat().st_size and _sha256(source) == _sha256(destination)


def _copy_atomic(source: Path, destination: Path, overwrite: bool) -> str:
    if not overwrite and _same_file(source, destination):
        LOG.info("SKIP unchanged %s", destination)
        return "skipped"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp-{os.getpid()}")
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    LOG.info("COPY %s -> %s", source, destination)
    return "copied"


def _scene_details(scene_id: str) -> tuple[str, datetime]:
    match = SCENE_RE.match(scene_id)
    if not match:
        raise PrepareError(f"Unsupported Sentinel-1 scene name: {scene_id}")
    platform, acquisition = match.group(1), match.group(2)
    acquired = datetime.strptime(acquisition, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    satellite = f"Sentinel-1{platform[-1]}"
    return satellite, acquired


def _spatial_metadata(tif_path: Path) -> tuple[list[float], list[float]]:
    try:
        with rasterio.open(tif_path) as dataset:
            if dataset.crs is None:
                raise PrepareError(f"GeoTIFF has no CRS: {tif_path}")
            west, south, east, north = transform_bounds(dataset.crs, "EPSG:4326", *dataset.bounds, densify_pts=21)
    except PrepareError:
        raise
    except Exception as exc:
        raise PrepareError(f"Cannot read GeoTIFF bounds from {tif_path}: {exc}") from exc
    bbox = [round(value, 7) for value in (west, south, east, north)]
    center = [round((west + east) / 2, 7), round((south + north) / 2, 7)]
    return bbox, center


def _write_metadata(path: Path, metadata: dict[str, Any]) -> str:
    content = json.dumps(metadata, indent=2, ensure_ascii=False) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        LOG.info("SKIP unchanged %s", path)
        return "skipped"
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    LOG.info("WRITE %s", path)
    return "written"


def prepare_scene(source_scene: Path, output_date_dir: Path, *, location: str = "Unknown", overwrite: bool = False) -> dict[str, Any]:
    """Copy the three publishable products and generate metadata for one scene."""
    source_scene = source_scene.resolve()
    scene_id = source_scene.name
    satellite, acquired = _scene_details(scene_id)
    missing = [str(relative) for relative in REQUIRED_SOURCES.values() if not (source_scene / relative).is_file()]
    if missing:
        raise PrepareError(f"Scene {scene_id} is missing: {', '.join(missing)}")
    bbox, center = _spatial_metadata(source_scene / REQUIRED_SOURCES["Morph_final.tif"])

    destination = output_date_dir.resolve() / scene_id
    destination.mkdir(parents=True, exist_ok=True)
    actions = {
        name: _copy_atomic(source_scene / relative, destination / name, overwrite)
        for name, relative in REQUIRED_SOURCES.items()
    }
    source_files = [source_scene / relative for relative in REQUIRED_SOURCES.values()]
    processed = datetime.fromtimestamp(max(path.stat().st_mtime for path in source_files), timezone.utc)
    metadata = {
        "scene_id": scene_id,
        "satellite": satellite,
        "acquisition_time": acquired.isoformat().replace("+00:00", "Z"),
        "processed_time": processed.isoformat().replace("+00:00", "Z"),
        "location": location,
        "bbox": bbox,
        "center": center,
    }
    actions["metadata.json"] = _write_metadata(destination / "metadata.json", metadata)
    LOG.info("PREPARED %s", destination)
    return {"scene_id": scene_id, "source": str(source_scene), "destination": str(destination), "actions": actions}


def _date_directories(source_root: Path, dates: list[str] | None, newer_than_days: int | None) -> Iterable[Path]:
    if dates:
        for date in dates:
            if not DATE_RE.fullmatch(date):
                raise PrepareError(f"Invalid date {date!r}; expected YYYY-MM-DD")
            path = source_root / date
            if not path.is_dir():
                raise PrepareError(f"Source date directory does not exist: {path}")
            yield path
        return
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=newer_than_days) if newer_than_days is not None else None
    for path in sorted(source_root.iterdir()):
        if not path.is_dir() or not DATE_RE.fullmatch(path.name):
            continue
        folder_date = datetime.strptime(path.name, "%Y-%m-%d").date()
        if cutoff is not None and folder_date < cutoff:
            LOG.info("SKIP expired source date %s", path.name)
            continue
        yield path


def prepare_daily_results(
    source_root: Path,
    output_root: Path,
    *,
    dates: list[str] | None = None,
    newer_than_days: int | None = None,
    location: str = "Unknown",
    overwrite: bool = False,
) -> list[dict[str, Any]]:
    """Prepare all S1 scene directories for selected dates (all dates by default)."""
    source_root, output_root = source_root.resolve(), output_root.resolve()
    if not source_root.is_dir():
        raise PrepareError(f"Source root does not exist: {source_root}")
    if source_root == output_root or source_root in output_root.parents:
        raise PrepareError("Output root must not be inside the source root")
    results: list[dict[str, Any]] = []
    if newer_than_days is not None and newer_than_days < 0:
        raise PrepareError("newer_than_days must be non-negative")
    for date_dir in _date_directories(source_root, dates, newer_than_days):
        destination_date = output_root / date_dir.name
        scenes = sorted(path for path in date_dir.iterdir() if path.is_dir() and path.name.startswith("S1"))
        LOG.info("DATE %s: %d scene(s)", date_dir.name, len(scenes))
        for scene in scenes:
            results.append(prepare_scene(scene, destination_date, location=location, overwrite=overwrite))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Normalize daily RAPID results for publication")
    parser.add_argument("source_root", type=Path, help="daily_results directory containing YYYY-MM-DD folders")
    parser.add_argument("output_root", type=Path, help="daily_results_upload destination")
    parser.add_argument("--date", action="append", dest="dates", help="prepare one YYYY-MM-DD date; repeat as needed")
    parser.add_argument("--newer-than-days", type=int, help="when scanning all dates, ignore folders older than N days")
    parser.add_argument("--location", default=os.getenv("RAPID_LOCATION", "Unknown"))
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        results = prepare_daily_results(
            args.source_root,
            args.output_root,
            dates=args.dates,
            newer_than_days=args.newer_than_days,
            location=args.location,
            overwrite=args.overwrite,
        )
    except PrepareError as exc:
        LOG.error("Preparation failed: %s", exc)
        return 1
    LOG.info("Prepared %d scene(s)", len(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
