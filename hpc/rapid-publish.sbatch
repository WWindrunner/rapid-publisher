#!/usr/bin/env bash
#SBATCH --job-name=rapid-publish
#SBATCH --time=00:30:00
#SBATCH --mem=2G
#SBATCH --output=rapid-publish-%j.log

set -euo pipefail
bash "${RAPID_PROJECT_DIR:-$HOME/rapid-publisher}/hpc/run_daily.sh"
