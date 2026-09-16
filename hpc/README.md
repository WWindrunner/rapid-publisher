# HPC automation

`run_daily.sh` first normalizes retained S1, NISAR, and RS2 scene folders, then publishes every prepared scene with an incremental remote catalog update, and finally deletes verified upload copies older than the retention period. It does not rebuild the catalog by scanning R2. Dates outside the retention window are not recopied. Original processing results are never deleted. Publisher checksum checks make reruns inexpensive, `archive` is protected, and `set -e` ensures cleanup never runs after a failure. Initialize a missing catalog with the full repair command before the first run.

Create the recommended Conda environment and set up permissions:

```bash
conda env create -f environment.yml
chmod 700 hpc/run_daily.sh
chmod 600 "$HOME/.rapid-r2.env"
```

The defaults match `/shared/stormcenter/Shen/retrieval/RAPID/daily_results` and `daily_results_upload`. Optional overrides are `RAPID_PROJECT_DIR`, `RAPID_SOURCE_RESULTS_DIR`, `RAPID_RESULTS_DIR`, `RAPID_ENV_FILE`, `RAPID_CONDA_ENV`, and `RAPID_RETENTION_DAYS` (default `60`). Set `RAPID_CONDA_ENV` to an empty string to use `RAPID_VENV_DIR` instead. Load the cluster's Conda module before invoking the script, then run it manually once before scheduling:

```bash
bash hpc/run_daily.sh
```

Country names are detected automatically from a cached Natural Earth boundary archive, and US scenes also receive a state from a cached Census boundary archive. On an internet-enabled login node, allow the first preparation run to download them or pre-download them and set `RAPID_COUNTRY_BOUNDARIES` and `RAPID_US_STATE_BOUNDARIES` in `.rapid-r2.env`. `RAPID_LOCATION` is optional and, when set, overrides automatic detection for every scene.

Both stages are already batch operations: preparation scans every `S1*` scene in every selected date, and the publication loop uploads every prepared scene. R2 size and SHA-256 checks skip unchanged TIFF and metadata objects on subsequent cycles.

For cron, use an absolute project path:

```cron
17 2 * * * /bin/bash /home/USER/rapid-publisher/hpc/run_daily.sh >> /home/USER/rapid-logs/daily.log 2>&1
```

If the cluster requires Slurm, customize the included resource directives and submit `rapid-publish.sbatch`. Ask the HPC administrators whether recurring jobs must use cron, a site scheduler, or a self-resubmitting Slurm job.
