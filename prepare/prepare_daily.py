"""Prepare selected files from daily RAPID results for R2 publication."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable
from xml.sax.saxutils import escape

import fiona
import rasterio
from rasterio.warp import transform_bounds
from shapely.geometry import box, shape

LOG = logging.getLogger("rapid.prepare")
DATE_RE = re.compile(r"^20\d{2}-[01]\d-[0-3]\d$")
SCENE_RE = re.compile(r"^(S1[A-Z])_.*?_(20\d{6}T\d{6})_(20\d{6}T\d{6})_")
NISAR_RE = re.compile(r"^NISAR_.*?_(20\d{6}T\d{6})_(20\d{6}T\d{6})_")
RS2_RE = re.compile(r"^RS2_.*?_(20\d{6})_(\d{6})_")
RESULT_SOURCE = Path("Morph") / "Morph_final.tif"
MASK_SUFFIXES = ("ice", "cloud", "LIA", "desert")
REQUIRED_SOURCES = {
    "quicklook.png": Path("quicklook.png"),
    "quicklook_map.png": Path("quicklook_map.png"),
}
README_TEXT = """RAPID Result Package

Result classes (*_result.tif):
  0 = Non-water
  1 = Permanent water
  2 = Positive occurrence
  3 = High confidence
  4 = Moderate confidence
  5 = Low confidence

Optional exclusion masks (*_exclusion_masks.tif):
  One uint8 band per available mask, ordered ice, cloud, LIA, desert.
  Missing masks are omitted; see metadata.json exclusion_masks.bands for band IDs.
  Band descriptions contain the mask names. Compression is lossless LZW.
  ice: 1 indicates ice or snow.
  cloud: 1 indicates cloud-covered areas.
  LIA: 1 indicates high local-incidence-angle or terrain-shadow areas.
  desert: 1 indicates desert areas.

For all masks, 0 indicates that the condition is not present and 255 is NoData.
"""
# RAPID 2 (run_scenes.sh / run_coherence.sh) layout: <scene>/result/<scene>_result.tif and
# _quicklook.png (real-time), later <scene>_coh_result.tif and _coh_quicklook.png (coherence).
RAPID2_RESULT_DIR = Path("result")
RAPID2_PRODUCT = "RAPID 2"
# (value, label, explanation or "", RGBA). Labels and colours match RAPID's Quick_look.py.
RAPID2_CLASSES = (
    (0, "Not water", "", (255, 255, 255, 0)),
    (1, "Permanent water", "", (0, 51, 230, 255)),
    (2, "Flood: positive occurrence", "", (173, 217, 255, 255)),
    (3, "Flood: high confidence", "", (133, 92, 219, 255)),
    (4, "Flood: moderate confidence", "", (242, 242, 179, 255)),
    (5, "Flood: low confidence", "", (237, 71, 31, 255)),
    (100, "Snow or ice", "Sentinel-2 saw snow 1-5 days before the SAR image", (0, 230, 255, 255)),
    (106, "Likely snow", "snow possible; Sentinel-2 saw snow 6-15 days before", (0, 230, 255, 255)),
    (116, "Possible snow", "snow possible; Sentinel-2 saw no snow, but only 6-15 days before", (0, 230, 255, 255)),
    (200, "Undetermined (desert)", "possible flood in a desert area, not confirmed", (204, 140, 38, 255)),
    (250, "Cloud", "water that could not be checked for snow because Sentinel-2 was cloudy", (153, 153, 153, 255)),
    (255, "No data", "", (0, 0, 0, 0)),
)
RAPID2_STAGE_TEXT = {
    ("realtime", "pending"): (
        "Real-time result. Class 200 areas are still being checked; this file will be "
        "replaced by the final result."
    ),
    ("coherence", "applied"): "Final result. Desert areas were checked with radar coherence.",
    ("coherence", "not_needed"): "Final result. No desert areas needed checking.",
    ("coherence", "unavailable"): "Final result. Desert areas could not be checked, so class 200 remains.",
    ("realtime", "skipped"): "Final result. The desert check was skipped for this scene, so class 200 remains.",
}
# Written by the daily job when it skips the coherence step (e.g. too few HyP3 credits).
RAPID2_COHERENCE_SKIPPED = Path("coherence") / "SKIPPED"
COUNTRY_BOUNDARIES_URL = "https://naciscdn.org/naturalearth/10m/cultural/ne_10m_admin_0_countries.zip"
COUNTRY_BOUNDARIES_FILENAME = "ne_10m_admin_0_countries.zip"
US_STATE_BOUNDARIES_URL = "https://www2.census.gov/geo/tiger/GENZ2025/shp/cb_2025_us_state_500k.zip"
US_STATE_BOUNDARIES_FILENAME = "cb_2025_us_state_500k.zip"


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


def _write_result_archive(
    destination: Path,
    source_result: Path,
    result_filename: str,
    metadata_path: Path,
    masks: dict[str, Path],
    overwrite: bool,
) -> str:
    temporary = destination.with_name(f".{destination.name}.tmp-{os.getpid()}")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.write(source_result, result_filename)
            archive.write(metadata_path, "metadata.json")
            readme_info = zipfile.ZipInfo("README.txt", date_time=(1980, 1, 1, 0, 0, 0))
            readme_info.compress_type = zipfile.ZIP_STORED
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            band_legend = "\nIncluded exclusion mask bands:\n" + "".join(
                f"  Band {band['band']}: {band['name']}\n"
                for band in metadata.get("exclusion_masks", {}).get("bands", [])
            ) if masks else "\nNo exclusion masks are available for this scene.\n"
            archive.writestr(readme_info, README_TEXT + band_legend)
            if masks:
                with tempfile.TemporaryDirectory(prefix="masks-", dir=destination.parent) as tmp:
                    merged = Path(tmp) / "masks.tif"
                    _merge_masks(merged, source_result, masks)
                    info = zipfile.ZipInfo(metadata["exclusion_masks"]["filename"], date_time=(1980, 1, 1, 0, 0, 0))
                    with merged.open("rb") as source, archive.open(info, "w", force_zip64=True) as target:
                        shutil.copyfileobj(source, target, length=1024 * 1024)
        if not overwrite and _same_file(temporary, destination):
            LOG.info("SKIP unchanged %s", destination)
            return "skipped"
        os.replace(temporary, destination)
        LOG.info("WRITE %s", destination)
        return "written"
    finally:
        temporary.unlink(missing_ok=True)


def _merge_masks(destination: Path, source_result: Path, masks: dict[str, Path]) -> None:
    """Merge aligned binary masks without loading entire scenes into memory."""
    try:
        with rasterio.open(source_result) as reference:
            profile = dict(driver="GTiff", width=reference.width, height=reference.height,
                           crs=reference.crs, transform=reference.transform, count=len(masks),
                           dtype="uint8", nodata=255, compress="LZW", tiled=True,
                           blockxsize=256, blockysize=256, interleave="band", BIGTIFF="IF_SAFER")
            with rasterio.open(destination, "w", **profile) as output:
                for band, (name, path) in enumerate(masks.items(), start=1):
                    with rasterio.open(path) as source:
                        if (source.count != 1 or source.crs != reference.crs
                                or source.transform != reference.transform
                                or source.width != reference.width or source.height != reference.height):
                            raise PrepareError(f"Mask must be single-band and aligned with the result: {path}")
                        output.set_band_description(band, Path(name).stem.rsplit("_", 1)[-1])
                        for _, window in output.block_windows(band):
                            data = source.read(1, window=window, masked=True)
                            valid = data.compressed()
                            if not ((valid == 0) | (valid == 1) | (valid == 255)).all():
                                raise PrepareError(f"Mask contains values other than 0, 1, or 255: {path}")
                            output.write(data.astype("uint8").filled(255), band, window=window)
    except PrepareError:
        raise
    except Exception as exc:
        raise PrepareError(f"Cannot merge exclusion masks: {exc}") from exc


def _scene_details(scene_id: str) -> tuple[str, datetime]:
    match = SCENE_RE.match(scene_id)
    if match:
        satellite, acquisition = f"Sentinel-1{match.group(1)[-1]}", match.group(2)
    elif match := NISAR_RE.match(scene_id):
        satellite, acquisition = "NISAR", match.group(1)
    elif match := RS2_RE.match(scene_id):
        satellite, acquisition = "RADARSAT-2", f"{match.group(1)}T{match.group(2)}"
    else:
        raise PrepareError(f"Unsupported SAR scene name: {scene_id}")
    try:
        acquired = datetime.strptime(acquisition, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise PrepareError(f"Invalid acquisition time in scene name: {scene_id}") from exc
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


def _default_boundaries_path() -> Path:
    cache_root = Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache_root / "rapid-publisher" / "natural-earth" / COUNTRY_BOUNDARIES_FILENAME


def _default_us_state_boundaries_path() -> Path:
    cache_root = Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache_root / "rapid-publisher" / "census" / US_STATE_BOUNDARIES_FILENAME


def _download_vector_archive(destination: Path, url: str, required_stem: str) -> None:
    """Download a vector archive once, validate it, and atomically cache it."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with urllib.request.urlopen(url, timeout=60) as response, tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp", delete=False
        ) as stream:
            shutil.copyfileobj(response, stream)
            temporary = Path(stream.name)
        if not zipfile.is_zipfile(temporary):
            raise PrepareError(f"Downloaded boundaries are not a valid ZIP archive: {url}")
        with zipfile.ZipFile(temporary) as archive:
            names = set(archive.namelist())
            required = {f"{required_stem}.shp", f"{required_stem}.dbf", f"{required_stem}.shx"}
            if not required.issubset(names):
                raise PrepareError(f"Downloaded boundaries are incomplete: {url}")
        os.replace(temporary, destination)
        temporary = None
        LOG.info("CACHED boundaries at %s", destination)
    except PrepareError:
        raise
    except (OSError, urllib.error.URLError, zipfile.BadZipFile) as exc:
        raise PrepareError(f"Cannot download boundaries from {url}: {exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@lru_cache(maxsize=4)
def _country_records(boundaries_path: str) -> tuple[tuple[str, str, Any], ...]:
    path = Path(boundaries_path)
    if not path.is_file():
        _download_vector_archive(path, COUNTRY_BOUNDARIES_URL, "ne_10m_admin_0_countries")
    source = f"zip://{path}" if path.suffix.lower() == ".zip" else str(path)
    try:
        with fiona.open(source) as countries:
            return tuple(
                (
                    str(feature["properties"].get("ADMIN") or feature["properties"].get("NAME") or "Location unavailable"),
                    str(feature["properties"].get("ADM0_A3") or ""),
                    shape(feature["geometry"]),
                )
                for feature in countries
                if feature.get("geometry")
            )
    except Exception as exc:
        raise PrepareError(f"Cannot read country boundaries from {path}: {exc}") from exc


@lru_cache(maxsize=4)
def _us_state_records(boundaries_path: str) -> tuple[tuple[str, str, Any], ...]:
    path = Path(boundaries_path)
    if not path.is_file():
        _download_vector_archive(path, US_STATE_BOUNDARIES_URL, "cb_2025_us_state_500k")
    source = f"zip://{path}" if path.suffix.lower() == ".zip" else str(path)
    try:
        with fiona.open(source) as states:
            return tuple(
                (
                    str(feature["properties"].get("NAME") or "State unavailable"),
                    str(feature["properties"].get("STUSPS") or ""),
                    shape(feature["geometry"]),
                )
                for feature in states
                if feature.get("geometry")
            )
    except Exception as exc:
        raise PrepareError(f"Cannot read US state boundaries from {path}: {exc}") from exc


def _largest_overlap(bbox: list[float], records: Iterable[tuple[str, str, Any]]) -> tuple[str, str] | None:
    footprint = box(*bbox)
    largest: tuple[float, str, str] | None = None
    for name, code, geometry in records:
        if not geometry.intersects(footprint):
            continue
        area = geometry.intersection(footprint).area
        if area > 0 and (largest is None or area > largest[0]):
            largest = (area, name, code)
    return (largest[1], largest[2]) if largest else None


def _resolve_location(
    bbox: list[float],
    location: str | None,
    boundaries_path: Path,
    us_state_boundaries: Path,
) -> tuple[str, list[str], list[str], str, str | None, str | None]:
    if location:
        return location, [], [], "manual", None, None
    country = _largest_overlap(bbox, _country_records(str(boundaries_path.resolve())))
    if country is None:
        return "Offshore", [], [], "natural-earth-10m", None, None
    country_name, country_code = country
    codes = [country_code] if country_code and country_code != "-99" else []
    state_name = state_code = None
    if country_code == "USA" or country_name == "United States of America":
        state = _largest_overlap(bbox, _us_state_records(str(us_state_boundaries.resolve())))
        if state:
            state_name, state_code = state
    label = f"{state_name}, {country_name}" if state_name else country_name
    return label, [country_name], codes, "natural-earth-10m+census-2025" if state_name else "natural-earth-10m", state_name, state_code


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


def _coherence_pixel_count(source_scene: Path) -> int | None:
    """Desert flood pixel count that run_coherence.sh logged, or None when unknown."""
    log = source_scene / "logs" / "coherence.log"
    if not log.is_file():
        return None
    counts = re.findall(r"desert flood pixels: (\d+)", log.read_text(encoding="utf-8", errors="replace"))
    return int(counts[-1]) if counts else None


def _rapid2_sources(source_scene: Path, scene_id: str) -> tuple[Path, Path, str, str]:
    """Pick the newest RAPID 2 result: coherence result when present, else the real-time one."""
    result_dir = source_scene / RAPID2_RESULT_DIR
    coh_result = result_dir / f"{scene_id}_coh_result.tif"
    if coh_result.is_file():
        quicklook = result_dir / f"{scene_id}_coh_quicklook.png"
        if not quicklook.is_file():
            raise PrepareError(f"Scene {scene_id} is missing: {RAPID2_RESULT_DIR / quicklook.name}")
        if (source_scene / "coherence" / f"{scene_id}_coh.tif").is_file():
            status = "applied"
        elif _coherence_pixel_count(source_scene) == 0:
            status = "not_needed"
        else:
            status = "unavailable"
        return coh_result, quicklook, "coherence", status
    result = result_dir / f"{scene_id}_result.tif"
    quicklook = result_dir / f"{scene_id}_quicklook.png"
    missing = [str(RAPID2_RESULT_DIR / path.name) for path in (result, quicklook) if not path.is_file()]
    if missing:
        raise PrepareError(f"Scene {scene_id} is missing: {', '.join(missing)}")
    status = "skipped" if (source_scene / RAPID2_COHERENCE_SKIPPED).is_file() else "pending"
    return result, quicklook, "realtime", status


def _rapid2_readme(metadata: dict[str, Any]) -> str:
    scene_id = metadata["scene_id"]
    legend = "\n".join(
        f"- {value}: {label}" + (f" - {explanation}" if explanation else "")
        for value, label, explanation, _ in RAPID2_CLASSES
    )
    stage = RAPID2_STAGE_TEXT[(metadata["result_stage"], metadata["coherence_status"])]
    return f"""# RAPID flood map

Values in {scene_id}_result.tif:

{legend}

Classes 2-5 are flood. Class 200 is a possible flood in a desert area that could not be
confirmed, because dry sand can look like water in radar images.

{stage}

Scene: {scene_id}
Acquired (UTC): {metadata["acquisition_time"]}
Location: {metadata["location"]}

Files:
- {scene_id}_result.tif: the flood map (GeoTIFF, WGS84).
- {scene_id}_result.tif.aux.xml: class names for ArcGIS and QGIS; keep it next to the .tif.
- {scene_id}_quicklook.png: preview of the radar image and the flood map.
- metadata.json: scene details.
"""


def _rapid2_aux_xml() -> str:
    """GDAL PAM sidecar with a thematic raster attribute table (read by ArcGIS Pro and QGIS)."""
    fields = (("Value", 0, 5), ("Class_name", 2, 2), ("Red", 0, 6), ("Green", 0, 7), ("Blue", 0, 8))
    lines = ['<PAMDataset>', '  <PAMRasterBand band="1">', '    <Description>RAPID flood class</Description>',
             '    <GDALRasterAttributeTable tableType="thematic">']
    for index, (name, field_type, usage) in enumerate(fields):
        lines.append(f'      <FieldDefn index="{index}"><Name>{name}</Name><Type>{field_type}</Type>'
                     f'<Usage>{usage}</Usage></FieldDefn>')
    for index, (value, label, _, (red, green, blue, _)) in enumerate(RAPID2_CLASSES):
        lines.append(f'      <Row index="{index}"><F>{value}</F><F>{escape(label)}</F>'
                     f'<F>{red}</F><F>{green}</F><F>{blue}</F></Row>')
    lines += ['    </GDALRasterAttributeTable>', '  </PAMRasterBand>', '</PAMDataset>', '']
    return "\n".join(lines)


def _styled_result(source: Path, destination: Path) -> None:
    """Copy the result and embed the class colour table and class names (values unchanged)."""
    shutil.copyfile(source, destination)
    try:
        with rasterio.open(destination, "r+") as dataset:
            if dataset.count != 1 or dataset.dtypes[0] != "uint8":
                raise PrepareError(f"RAPID 2 result must be single-band uint8: {source}")
            colormap = {value: (0, 0, 0, 0) for value in range(256)}
            colormap.update({value: rgba for value, _, _, rgba in RAPID2_CLASSES})
            dataset.write_colormap(1, colormap)
            dataset.set_band_description(1, "RAPID flood class")
            dataset.update_tags(1, **{f"CLASS_{value}": label for value, label, _, _ in RAPID2_CLASSES})
    except PrepareError:
        raise
    except Exception as exc:
        raise PrepareError(f"Cannot add the colour table to {source}: {exc}") from exc


def _zip_time(path: Path) -> tuple[int, int, int, int, int, int]:
    """Entry time from the source file, so unchanged sources give byte-identical ZIPs."""
    stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    return (max(stamp.year, 1980), stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second)


def _write_rapid2_archive(
    destination: Path,
    result: Path,
    result_name: str,
    entries: dict[str, Path],
    readme: str,
    overwrite: bool,
) -> str:
    temporary = destination.with_name(f".{destination.name}.tmp-{os.getpid()}")
    try:
        with tempfile.TemporaryDirectory(prefix="styled-", dir=destination.parent) as tmp:
            styled = Path(tmp) / result_name
            _styled_result(result, styled)
            members: list[tuple[str, bytes, tuple[int, int, int, int, int, int]]] = [
                (result_name, styled.read_bytes(), _zip_time(result)),
                (f"{result_name}.aux.xml", _rapid2_aux_xml().encode("utf-8"), (1980, 1, 1, 0, 0, 0)),
            ]
        # Generated files (metadata.json) get a fixed time, so a new preparation folder with
        # unchanged content still produces a byte-identical ZIP and nothing is re-uploaded.
        members += [(name, path.read_bytes(), (1980, 1, 1, 0, 0, 0) if name == "metadata.json" else _zip_time(path))
                    for name, path in entries.items()]
        members.append(("README.md", readme.encode("utf-8"), (1980, 1, 1, 0, 0, 0)))
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, data, date_time in members:
                info = zipfile.ZipInfo(name, date_time=date_time)
                info.compress_type = zipfile.ZIP_STORED
                info.external_attr = 0o644 << 16
                archive.writestr(info, data)
        if not overwrite and _same_file(temporary, destination):
            LOG.info("SKIP unchanged %s", destination)
            return "skipped"
        os.replace(temporary, destination)
        LOG.info("WRITE %s", destination)
        return "written"
    finally:
        temporary.unlink(missing_ok=True)


def _prepare_rapid2_scene(
    source_scene: Path,
    output_date_dir: Path,
    *,
    location: str | None,
    country_boundaries: Path | None,
    us_state_boundaries: Path | None,
    overwrite: bool,
) -> dict[str, Any]:
    scene_id = source_scene.name
    satellite, acquired = _scene_details(scene_id)
    result, quicklook, stage, coherence_status = _rapid2_sources(source_scene, scene_id)
    bbox, center = _spatial_metadata(result)
    location_label, countries, country_codes, location_source, state, state_code = _resolve_location(
        bbox,
        location,
        country_boundaries or _default_boundaries_path(),
        us_state_boundaries or _default_us_state_boundaries_path(),
    )
    destination = output_date_dir.resolve() / scene_id
    destination.mkdir(parents=True, exist_ok=True)
    result_tif_filename = f"{scene_id}_result.tif"
    quicklook_filename = f"{scene_id}_quicklook.png"
    result_filename = f"{scene_id}_results.zip"
    processed = datetime.fromtimestamp(max(result.stat().st_mtime, quicklook.stat().st_mtime), timezone.utc)
    metadata = {
        "scene_id": scene_id,
        "result_filename": result_filename,
        "satellite": satellite,
        "acquisition_time": acquired.isoformat().replace("+00:00", "Z"),
        "processed_time": processed.isoformat().replace("+00:00", "Z"),
        "location": location_label,
        "countries": countries,
        "country_codes": country_codes,
        "location_source": location_source,
        "state": state,
        "state_code": state_code,
        "bbox": bbox,
        "center": center,
        "product": RAPID2_PRODUCT,
        "result_stage": stage,
        "coherence_status": coherence_status,
        "files": {"result": result_tif_filename, "attribute_table": f"{result_tif_filename}.aux.xml",
                  "quicklook": quicklook_filename, "readme": "README.md"},
    }
    actions = {quicklook_filename: _copy_atomic(quicklook, destination / quicklook_filename, overwrite)}
    actions["metadata.json"] = _write_metadata(destination / "metadata.json", metadata)
    actions[result_filename] = _write_rapid2_archive(
        destination / result_filename,
        result,
        result_tif_filename,
        {quicklook_filename: quicklook, "metadata.json": destination / "metadata.json"},
        _rapid2_readme(metadata),
        overwrite,
    )
    LOG.info("PREPARED %s (%s, coherence %s)", destination, stage, coherence_status)
    return {"scene_id": scene_id, "source": str(source_scene), "destination": str(destination),
            "result_stage": stage, "coherence_status": coherence_status, "actions": actions}


def prepare_scene(
    source_scene: Path,
    output_date_dir: Path,
    *,
    location: str | None = None,
    country_boundaries: Path | None = None,
    us_state_boundaries: Path | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Prepare one downloadable result archive and its catalog metadata."""
    source_scene = source_scene.resolve()
    scene_id = source_scene.name
    if (source_scene / RAPID2_RESULT_DIR).is_dir():
        return _prepare_rapid2_scene(
            source_scene,
            output_date_dir,
            location=location,
            country_boundaries=country_boundaries,
            us_state_boundaries=us_state_boundaries,
            overwrite=overwrite,
        )
    satellite, acquired = _scene_details(scene_id)
    masks = {f"{scene_id}_{suffix}.tif": Path("masks") / f"{scene_id}_{suffix}.tif" for suffix in MASK_SUFFIXES}
    masks = {name: relative for name, relative in masks.items() if (source_scene / relative).is_file()}
    required_sources = (RESULT_SOURCE, *REQUIRED_SOURCES.values())
    missing = [str(relative) for relative in required_sources if not (source_scene / relative).is_file()]
    if missing:
        raise PrepareError(f"Scene {scene_id} is missing: {', '.join(missing)}")
    bbox, center = _spatial_metadata(source_scene / RESULT_SOURCE)
    location_label, countries, country_codes, location_source, state, state_code = _resolve_location(
        bbox,
        location,
        country_boundaries or _default_boundaries_path(),
        us_state_boundaries or _default_us_state_boundaries_path(),
    )

    destination = output_date_dir.resolve() / scene_id
    destination.mkdir(parents=True, exist_ok=True)
    result_tif_filename = f"{scene_id}_result.tif"
    result_filename = f"{scene_id}_results.zip"
    actions = {
        name: _copy_atomic(source_scene / relative, destination / name, overwrite)
        for name, relative in REQUIRED_SOURCES.items()
    }
    source_files = [source_scene / relative for relative in (*required_sources, *masks.values())]
    processed = datetime.fromtimestamp(max(path.stat().st_mtime for path in source_files), timezone.utc)
    metadata = {
        "scene_id": scene_id,
        "result_filename": result_filename,
        "satellite": satellite,
        "acquisition_time": acquired.isoformat().replace("+00:00", "Z"),
        "processed_time": processed.isoformat().replace("+00:00", "Z"),
        "location": location_label,
        "countries": countries,
        "country_codes": country_codes,
        "location_source": location_source,
        "state": state,
        "state_code": state_code,
        "bbox": bbox,
        "center": center,
    }
    if masks:
        metadata["exclusion_masks"] = {
            "filename": f"{scene_id}_exclusion_masks.tif",
            "bands": [{"band": band, "name": Path(name).stem.rsplit("_", 1)[-1]}
                      for band, name in enumerate(masks, start=1)],
            "nodata": 255,
        }
    actions["metadata.json"] = _write_metadata(destination / "metadata.json", metadata)
    actions[result_filename] = _write_result_archive(
        destination / result_filename,
        source_scene / RESULT_SOURCE,
        result_tif_filename,
        destination / "metadata.json",
        {name: source_scene / relative for name, relative in masks.items()},
        overwrite,
    )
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
    location: str | None = None,
    country_boundaries: Path | None = None,
    us_state_boundaries: Path | None = None,
    overwrite: bool = False,
) -> list[dict[str, Any]]:
    """Prepare S1, NISAR, and RS2 scenes for selected dates (all dates by default)."""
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
        scenes = sorted(path for path in date_dir.iterdir() if path.is_dir() and path.name.startswith(("S1", "NISAR_", "RS2_")))
        LOG.info("DATE %s: %d scene(s)", date_dir.name, len(scenes))
        for scene in scenes:
            try:
                results.append(prepare_scene(
                    scene,
                    destination_date,
                    location=location,
                    country_boundaries=country_boundaries,
                    us_state_boundaries=us_state_boundaries,
                    overwrite=overwrite,
                ))
            except PrepareError as exc:
                LOG.error("SKIP scene %s: %s", scene.name, exc)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Normalize daily RAPID results for publication")
    parser.add_argument("source_root", type=Path, help="daily_results directory containing YYYY-MM-DD folders")
    parser.add_argument("output_root", type=Path, help="daily_results_upload destination")
    parser.add_argument("--date", action="append", dest="dates", help="prepare one YYYY-MM-DD date; repeat as needed")
    parser.add_argument("--newer-than-days", type=int, help="when scanning all dates, ignore folders older than N days")
    parser.add_argument("--location", default=os.getenv("RAPID_LOCATION"), help="manually override automatic country detection")
    parser.add_argument(
        "--country-boundaries",
        type=Path,
        default=Path(os.environ["RAPID_COUNTRY_BOUNDARIES"]) if os.getenv("RAPID_COUNTRY_BOUNDARIES") else None,
        help="Natural Earth country ZIP/vector file (downloaded to the user cache when omitted)",
    )
    parser.add_argument(
        "--us-state-boundaries",
        type=Path,
        default=Path(os.environ["RAPID_US_STATE_BOUNDARIES"]) if os.getenv("RAPID_US_STATE_BOUNDARIES") else None,
        help="US Census state ZIP/vector file (downloaded to the user cache when needed)",
    )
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
            country_boundaries=args.country_boundaries,
            us_state_boundaries=args.us_state_boundaries,
            overwrite=args.overwrite,
        )
    except PrepareError as exc:
        LOG.error("Preparation failed: %s", exc)
        return 1
    LOG.info("Prepared %d scene(s)", len(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
