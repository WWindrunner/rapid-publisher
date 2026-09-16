# Cleanup Manager

Local cleanup only considers directories containing a valid, verified `.rapid-upload.json` publisher receipt. R2 cleanup discovers complete scene prefixes from `metadata.json`. Retention uses acquisition time and falls back to modification time. Any path containing an `archive` component is always protected. Dry-run is the default.

```powershell
python -m cleanup.cleanup C:\results --older-than-days 30
python -m cleanup.cleanup C:\results --older-than-days 30 --execute
```

Preview and then delete expired scenes from Cloudflare R2 using the existing `R2_BUCKET`, `R2_ENDPOINT_URL`, and optional `R2_PREFIX` environment variables:

```powershell
python -m cleanup.cleanup --r2 --older-than-days 60
python -m cleanup.cleanup --r2 --older-than-days 60 --execute
```

Executed R2 cleanup incrementally removes each deleted scene from the remote catalog. Dry-run and local cleanup do not change the catalog. If files were deleted but catalog updating failed, pause publication and run `python -m catalog.generator --source r2 --output catalog.json --upload-r2` to repair it.
