# Daily result preparation

The command scans `S1*`, `NISAR_*`, and `RS2_*` scene directories under `daily_results/YYYY-MM-DD/` and creates the minimal publishing structure under the matching date in `daily_results_upload`. Original results are never changed.

For each scene it copies only:

```text
quicklook.png                    -> quicklook.png
quicklook_map.png                -> quicklook_map.png
Morph/Morph_final.tif            -> <SAR scene ID>_results.zip/<SAR scene ID>_result.tif
masks/<SAR scene ID>_*.tif       -> <SAR scene ID>_results.zip/<SAR scene ID>_exclusion_masks.tif
generated metadata.json          -> <SAR scene ID>_results.zip/metadata.json
generic result legend            -> <SAR scene ID>_results.zip/README.txt
```

## RAPID 2 scenes (`run_scenes.sh` / `run_coherence.sh` output)

A scene directory that contains `result/` is packaged in the RAPID 2 layout instead:

```text
result/<ID>_coh_result.tif  (or <ID>_result.tif)  -> <ID>_results.zip/<ID>_result.tif
result/<ID>_coh_quicklook.png (or <ID>_quicklook.png) -> <ID>_results.zip/<ID>_quicklook.png
                                                    -> <ID>_quicklook.png (local copy, not uploaded)
generated metadata.json                             -> <ID>_results.zip/metadata.json, metadata.json
generated per-scene README.md (class legend)        -> <ID>_results.zip/README.md
```

The coherence result is used when it exists, otherwise the real-time result. `metadata.json` adds
`product` (`RAPID 2`), `result_stage` (`realtime` or `coherence`) and `coherence_status`
(`pending`, `skipped` when the daily job leaves `coherence/SKIPPED` (too few HyP3
credits), `applied`, `not_needed` when `logs/coherence.log` reports 0 desert flood pixels, or
`unavailable` when coherence products could not be obtained). There are no exclusion masks: snow,
desert-undetermined and cloud information are classes of the result (100, 106, 116, 200, 250).
Publish the real-time package first and run preparation and publication again after
`run_coherence.sh`: the ZIP keeps its name and R2 key, so the catalog entry and download URL stay
the same and only the content is replaced. Objects are uploaded with `Cache-Control: no-cache` so
CDN copies revalidate after a replacement. Scenes without `result/` use the legacy layout below.

## Legacy layout

It derives the satellite and acquisition time automatically from the scene ID: Sentinel-1 and NISAR use the first `YYYYMMDDTHHMMSS` timestamp; RS2 (RADARSAT-2) uses `YYYYMMDD_HHMMSS`. It reads WGS84 bounds and center from the GeoTIFF, detects countries covered by the image, and writes `metadata.json`. The ZIP uses stored entries because the GeoTIFFs are already compact. Unchanged files are skipped by size and SHA-256.

The source masks (`ice`, `cloud`, `LIA`, `desert`) are optional and included only when present with the matching scene ID. Preparation merges them into one LZW-compressed uint8 GeoTIFF at the ZIP root, with one band per available mask in that order. There is no `masks/` directory in the ZIP. Band descriptions, `metadata.json` (`exclusion_masks.filename` and `exclusion_masks.bands`), and the packaged README identify each band. Values are 0 (absent), 1 (present), and 255 (NoData); source NoData pixels are normalized to 255. Missing mask types are omitted, not replaced with zero bands.

A missing or empty source `masks` directory produces a normal result ZIP without an exclusion-mask TIFF; the scene can still be uploaded. The final TIFF and both preview images remain required. Available masks must be single-band and match the result's CRS, transform, width, and height. Misaligned masks or unexpected valid pixel values fail preparation instead of being silently resampled or converted. The merge uses windowed reads and existing Rasterio, with no additional Python dependency. Both `prepare_one` and `prepare_daily` use this packaging logic.

Country detection intersects the image bounding box with the public-domain Natural Earth 1:10m Admin-0 polygons and selects the single country with the largest overlap. The first automatic run downloads the approximately 4.7 MiB archive from `https://naciscdn.org/naturalearth/10m/cultural/ne_10m_admin_0_countries.zip` and caches it under `~/.cache/rapid-publisher/natural-earth/`; later runs are offline. To pre-download or centrally manage the file on HPC, set `RAPID_COUNTRY_BOUNDARIES` or pass `--country-boundaries PATH`. `--location` remains available as a manual override. Images with no country overlap are labeled `Offshore`.

When the selected country is the United States, the same largest-overlap rule adds one state name, for example `California, United States of America`. The official Census 2025 1:500,000 state archive is downloaded only when first needed and cached under `~/.cache/rapid-publisher/census/`. Set `RAPID_US_STATE_BOUNDARIES` or pass `--us-state-boundaries PATH` to use a pre-downloaded copy.

Prepare one date:

```bash
python -m prepare.prepare_daily \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results_upload \
  --date 2026-01-03 \
  --verbose
```

This command processes every `S1*`, `NISAR_*`, and `RS2_*` directory in the selected date. Repeat `--date` to select several dates, or omit it to scan all date folders. Use `--location "Mississippi Basin"` only when a manual label should replace automatic country detection.

For a single-scene test, pass the original scene directory and the upload-copy root. The acquisition date is derived from the scene ID and its dated output directory is created automatically:

```bash
python -m prepare.prepare_one \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results/2026-08-04/S1D_IW_GRDH_1SDV_20260804T104329_20260804T104354_003975_007374 \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results_upload \
  --verbose
```

Add `--publish` to prepare and immediately upload only that scene. R2 credentials must already be loaded from the environment:

```bash
python -m prepare.prepare_one SOURCE_SCENE OUTPUT_ROOT --publish --verbose
```

Successful publication also updates the existing remote catalog incrementally; no separate full catalog generation is needed. `prepare_daily` only prepares files; the HPC runner publishes them and updates the catalog through the same publisher.

For scheduled operation, scan only the retained window so deleted historical upload copies are not recreated:

```bash
python -m prepare.prepare_daily SOURCE_ROOT OUTPUT_ROOT --newer-than-days 60
```

An explicitly supplied `--date` takes precedence over the age filter. A missing required product or preview, unrecognized scene ID, unreadable TIFF, or missing CRS skips that scene before it is copied; remaining scenes continue. The single-scene command still exits unsuccessfully for these errors. Missing masks do not prevent preparation or publication.
