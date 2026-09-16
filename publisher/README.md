# Data Publisher

Uploads only `<SAR scene ID>_results.zip` and `metadata.json` from a newly prepared scene to Cloudflare R2, skips objects whose size and SHA-256 match, verifies every object, and writes `.rapid-upload.json` only after the full upload succeeds. Locally prepared quicklooks remain available for inspection but are not uploaded. Legacy TIFF result names remain accepted for previously prepared scenes.

```powershell
python -m pip install -r publisher/requirements.txt
$env:R2_BUCKET = "rapid-v2-results"
$env:R2_ENDPOINT_URL = "https://e5cb316a3b7f10c8647cadb147b73dee.r2.cloudflarestorage.com"
$env:R2_PUBLIC_BASE_URL = "https://results.example.com"
$env:AWS_ACCESS_KEY_ID = "..."
$env:AWS_SECRET_ACCESS_KEY = "..."
python -m publisher.publisher C:\results\scene-id --verbose
```

Add `--overwrite` to upload all files. The public base URL must be a custom domain or an R2 public-development URL; the S3 endpoint itself is not public.

After verifying both files, publication incrementally updates the existing R2 catalog and then writes the receipt. All catalog metadata fields are required, including for legacy TIFF scenes. A failed catalog update fails the command; rerun it to retry, reusing verified unchanged objects. `R2_CATALOG_KEY` selects the catalog object. Initialize a missing catalog using `python -m catalog.generator --source r2 --upload-r2` before publication. Conditional catalog writes require boto3 >= 1.36; update the existing environment if needed.
