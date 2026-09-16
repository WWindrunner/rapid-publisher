# RAPID Publisher

Independent Python and Linux HPC pipeline for publishing RAPID flood results to Cloudflare R2. This repository contains no website build and does not require Node.js.

## Components

- `publisher/`: uploads and verifies only a scene's primary result archive and metadata; unchanged objects are skipped by size and SHA-256. Prepared quicklooks remain local.
- `prepare/`: packages the final TIFF, available optional masks merged into one compressed multiband `<scene_id>_exclusion_masks.tif`, metadata, and a README from dated Sentinel-1, NISAR, or RADARSAT-2 processing outputs.
- `catalog/`: scans local scenes or R2, generates `catalog.json`, uploads it to R2, and verifies it.
- `cleanup/`: removes locally verified scenes or expired R2 scenes, supports dry-run and age limits, and always protects `archive/`.
- `hpc/`: fail-safe daily runner plus a Slurm template.
- `examples/`: metadata contract example.
- `tests/`: unit tests with a simulated S3 service.

## R2 object layout

```text
rapid-v2-results/
|-- catalog.json
`-- scenes/
    `-- 202608/
        `-- <scene_id>/
            |-- <SAR scene ID>_results.zip
            |-- quicklook.png
            |-- quicklook_map.png
            `-- metadata.json
```

## Installation

For Conda on the HPC, run from the repository root:

```bash
conda env create -f environment.yml
conda activate rapid-publisher
```

Alternatively, use Python 3.10 or newer with venv:

```bash
python3 -m venv "$HOME/.venvs/rapid-publisher"
source "$HOME/.venvs/rapid-publisher/bin/activate"
python -m pip install -r requirements.txt
```

Copy the variables in `publisher/.env.example` to a protected environment file. `R2_PUBLIC_BASE_URL` must be the public custom domain or R2 development URL, not the authenticated S3 endpoint. Never commit credentials.

## Manual workflow

```bash
source "$HOME/.venvs/rapid-publisher/bin/activate"
source "$HOME/.rapid-r2.env"

python -m prepare.prepare_daily \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results_upload \
  --date 2026-08-04 --verbose

python -m publisher.publisher \
  /shared/stormcenter/Shen/retrieval/RAPID/daily_results_upload/2026-08-04/SCENE_ID \
  --verbose
python -m cleanup.cleanup /scratch/$USER/rapid-results --older-than-days 60
python -m cleanup.cleanup /scratch/$USER/rapid-results --older-than-days 60 --execute
```

For a one-scene end-to-end test, use `python -m prepare.prepare_one SOURCE_SCENE OUTPUT_ROOT --publish --verbose`.

Publication now updates the remote catalog incrementally after scene files are verified. No separate catalog command is needed during normal publication. Initialize a missing catalog or repair it with `python -m catalog.generator --source r2 --output catalog.json --upload-r2`; pause publication and remote cleanup while running this full rebuild.

The first cleanup command is a dry-run. See `hpc/README.md` before scheduling `hpc/run_daily.sh`.

## Catalog contract

The public document contains `schema_version`, `generated_at`, `scene_count`, and a `scenes` array. Each scene has identifiers, timestamps, an automatically detected country location, `[west, south, east, north]` bounds, `[longitude, latitude]` center, public URLs, and download size in MiB. Results are sorted newest first. Catalog generation continues to recognize legacy `<SAR scene ID>_result.tif` and `Morph_final.tif` objects.

## Tests

```bash
PYTHONPATH=. python -m unittest discover -s tests -v
python -m py_compile publisher/publisher.py catalog/generator.py cleanup/cleanup.py
```
