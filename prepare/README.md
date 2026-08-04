# Daily result preparation

The command scans `daily_results/YYYY-MM-DD/S1*/` and creates the minimal publishing structure under the matching date in `daily_results_upload`. Original results are never changed.

For each scene it copies only:

```text
quicklook.png                    -> quicklook.png
quicklook_map.png                -> quicklook_map.png
Morph/Morph_final.tif            -> Morph_final.tif
```

It derives the satellite and acquisition time from the Sentinel-1 scene ID, reads WGS84 bounds and center from the GeoTIFF, and writes `metadata.json`. Unchanged copies are skipped by size and SHA-256.

Prepare one date:

```bash
python -m prepare.prepare_daily \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results_upload \
  --date 2026-01-03 \
  --location "Mississippi Basin" \
  --verbose
```

For scheduled operation, scan only the retained window so deleted historical upload copies are not recreated:

```bash
python -m prepare.prepare_daily SOURCE_ROOT OUTPUT_ROOT --newer-than-days 60
```

An explicitly supplied `--date` takes precedence over the age filter. A missing product, unrecognized scene ID, unreadable TIFF, or missing CRS fails the command before that scene is copied.
