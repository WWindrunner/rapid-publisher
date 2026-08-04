#!/usr/bin/env bash
set -euo pipefail

# Override these in the scheduler environment when paths differ.
RAPID_PROJECT_DIR="${RAPID_PROJECT_DIR:-$HOME/rapid-publisher}"
RAPID_RESULTS_DIR="${RAPID_RESULTS_DIR:-/scratch/$USER/rapid-results}"
RAPID_ENV_FILE="${RAPID_ENV_FILE:-$HOME/.rapid-r2.env}"
RAPID_VENV_DIR="${RAPID_VENV_DIR:-$HOME/.venvs/rapid-publisher}"
RAPID_RETENTION_DAYS="${RAPID_RETENTION_DAYS:-60}"

if [[ ! -f "$RAPID_ENV_FILE" ]]; then
  echo "Missing environment file: $RAPID_ENV_FILE" >&2
  exit 1
fi
if [[ ! -d "$RAPID_RESULTS_DIR" ]]; then
  echo "Missing results directory: $RAPID_RESULTS_DIR" >&2
  exit 1
fi

source "$RAPID_VENV_DIR/bin/activate"
source "$RAPID_ENV_FILE"
cd "$RAPID_PROJECT_DIR"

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
