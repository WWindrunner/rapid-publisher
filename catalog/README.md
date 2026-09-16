# Catalog Generator

Normal publication (`publisher.publisher` or `prepare.prepare_one --publish`) reads the existing remote catalog and upserts only the verified scene. It does not list R2 scenes or read other scenes' metadata. Unchanged records skip the catalog write. R2 cleanup removes deleted records; local cleanup does not change the remote catalog.

Incremental writes use the catalog ETag with `IfMatch`, retrying concurrent catalog changes up to five times. This protects different scenes' updates; do not concurrently overwrite or delete the same scene. Both paths honor `R2_CATALOG_KEY`. An update failure fails publication; rerun the same publication command to retry without re-uploading unchanged scene files.

The full generator below remains an initialization/repair tool. A missing or malformed catalog is never silently replaced by a one-scene catalog. Stop publishers and remote cleanup during full repair, because full rebuild replaces the complete catalog. After a remote deletion succeeds but its catalog update fails, use full repair to remove stale entries.

Generate from local scenes:

```powershell
python -m catalog.generator --source local --root C:\results --public-base-url https://results.example.com --output catalog.json
```

Or scan R2, generate the catalog, then upload and verify it at the bucket root:

```powershell
python -m catalog.generator --source r2 --output catalog.json --upload-r2
```

`--catalog-key` changes the destination key (default: `catalog.json`). The uploaded object uses `application/json`, disables stale browser caching, carries a SHA-256 checksum, and is verified after upload. `R2_CATALOG_KEY` provides the same setting through the environment.

Input `metadata.json` must include `satellite`, `acquisition_time`, `processed_time`, `location`, `bbox`, and `center`. `bbox` is `[west, south, east, north]`; `center` is `[longitude, latitude]`.
