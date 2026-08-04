# Cleanup Manager

Only directories containing a valid, verified `.rapid-upload.json` publisher receipt are eligible. Retention uses `metadata.json` acquisition time, falling back to directory modification time only when metadata has no valid timestamp. Any directory below a path component named `archive` is always protected. Dry-run is the default.

```powershell
python -m cleanup.cleanup C:\results --older-than-days 30
python -m cleanup.cleanup C:\results --older-than-days 30 --execute
```
