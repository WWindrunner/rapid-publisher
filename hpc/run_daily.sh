#!/usr/bin/env bash
set -euo pipefail

# Override these in the scheduler environment when paths differ.
RAPID_PROJECT_DIR="${RAPID_PROJECT_DIR:-$HOME/rapid-publisher}"
RAPID_SOURCE_RESULTS_DIR="${RAPID_SOURCE_RESULTS_DIR:-/shared/stormcenter/Shen/retrieval/RAPID/daily_results}"
RAPID_RESULTS_DIR="${RAPID_RESULTS_DIR:-/shared/stormcenter/Shen/retrieval/RAPID/daily_results_upload}"
RAPID_ENV_FILE="${RAPID_ENV_FILE:-$HOME/.rapid-r2.env}"
RAPID_VENV_DIR="${RAPID_VENV_DIR:-$HOME/.venvs/rapid-publisher}"
RAPID_CONDA_ENV="${RAPID_CONDA_ENV:-rapid-publisher}"
RAPID_RETENTION_DAYS="${RAPID_RETENTION_DAYS:-60}"

if [[ ! -f "$RAPID_ENV_FILE" ]]; then
  echo "Missing environment file: $RAPID_ENV_FILE" >&2
  exit 1
fi
if [[ ! -d "$RAPID_SOURCE_RESULTS_DIR" ]]; then
  echo "Missing source results directory: $RAPID_SOURCE_RESULTS_DIR" >&2
  exit 1
fi

if [[ -n "$RAPID_CONDA_ENV" ]]; then
  if ! command -v conda >/dev/null 2>&1; then
    echo "Conda is unavailable; load the cluster Conda module before running this script" >&2
    exit 1
  fi
  conda_base="$(conda info --base)"
  source "$conda_base/etc/profile.d/conda.sh"
  conda activate "$RAPID_CONDA_ENV"
else
  source "$RAPID_VENV_DIR/bin/activate"
fi
source "$RAPID_ENV_FILE"
cd "$RAPID_PROJECT_DIR"

mkdir -p "$RAPID_RESULTS_DIR"
python -m prepare.prepare_daily \
  "$RAPID_SOURCE_RESULTS_DIR" \
  "$RAPID_RESULTS_DIR" \
  --newer-than-days "$RAPID_RETENTION_DAYS" \
  --verbose

while IFS= read -r -d '' metadata_path; do
  scene_dir="$(dirname "$metadata_path")"
  case "/$scene_dir/" in
    */archive/*) echo "PROTECTED $scene_dir"; continue ;;
  esac
  python -m publisher.publisher "$scene_dir" --verbose
done < <(find "$RAPID_RESULTS_DIR" -type f -name metadata.json -print0)

catalog_tmp="${TMPDIR:-/tmp}/rapid-catalog-${USER}.json"
python -m catalog.generator \
  --source r2 \
  --output "$catalog_tmp" \
  --upload-r2

python -m cleanup.cleanup \
  "$RAPID_RESULTS_DIR" \
  --older-than-days "$RAPID_RETENTION_DAYS" \
  --execute

echo "RAPID publication cycle completed successfully"
