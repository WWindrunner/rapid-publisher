# Catalog Generator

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
