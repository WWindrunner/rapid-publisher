# HPC automation

`run_daily.sh` publishes every directory containing `metadata.json` (publisher checksum checks make reruns inexpensive), protects `archive`, regenerates and uploads `catalog.json`, then deletes verified local scenes older than the retention period. `set -e` ensures cleanup never runs after a failed publication or catalog upload.

Required setup:

```bash
chmod 700 hpc/run_daily.sh
chmod 600 "$HOME/.rapid-r2.env"
```

Optional overrides are `RAPID_PROJECT_DIR`, `RAPID_RESULTS_DIR`, `RAPID_ENV_FILE`, `RAPID_VENV_DIR`, and `RAPID_RETENTION_DAYS` (default `60`). Run it manually once before scheduling:

```bash
bash hpc/run_daily.sh
```

For cron, use an absolute project path:

```cron
17 2 * * * /bin/bash /home/USER/rapid-publisher/hpc/run_daily.sh >> /home/USER/rapid-logs/daily.log 2>&1
```

If the cluster requires Slurm, customize the included resource directives and submit `rapid-publish.sbatch`. Ask the HPC administrators whether recurring jobs must use cron, a site scheduler, or a self-resubmitting Slurm job.
