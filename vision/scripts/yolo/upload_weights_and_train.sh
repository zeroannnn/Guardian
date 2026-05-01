#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$ROOT"

KAGGLE_BIN="${KAGGLE_BIN:-.venv/bin/kaggle}"
KAGGLE_CONFIG_DIR="${KAGGLE_CONFIG_DIR:-.kaggle_runtime}"
WEIGHTS_DATASET="${WEIGHTS_DATASET:-gtcoding/guardianrack-yolo-weights}"
WEIGHTS_DIR="vision/kaggle_upload/guardianrack-yolo-weights"
SOURCE_DIR="${SOURCE_DIR:-vision/artifacts/yolo11s-kaggle-latest}"
LAST_PT="${LAST_PT:-$SOURCE_DIR/last.pt}"

cleanup() {
  rm -rf "$WEIGHTS_DIR"
}

if [[ ! -f "$LAST_PT" ]]; then
  echo "Missing last.pt: $LAST_PT" >&2
  echo "Download Kaggle output first, or set LAST_PT=/path/to/last.pt" >&2
  exit 2
fi

cleanup
trap cleanup EXIT

mkdir -p "$WEIGHTS_DIR"
cp "$LAST_PT" "$WEIGHTS_DIR/last.pt"

[[ -f "$SOURCE_DIR/best.pt" ]] && cp "$SOURCE_DIR/best.pt" "$WEIGHTS_DIR/best.pt"
[[ -f "$SOURCE_DIR/results.csv" ]] && cp "$SOURCE_DIR/results.csv" "$WEIGHTS_DIR/results.csv"
[[ -f "$SOURCE_DIR/results.png" ]] && cp "$SOURCE_DIR/results.png" "$WEIGHTS_DIR/results.png"

cat > "$WEIGHTS_DIR/dataset-metadata.json" <<JSON
{
  "title": "GuardianRack YOLO Weights",
  "id": "$WEIGHTS_DATASET",
  "licenses": [{"name": "CC0-1.0"}]
}
JSON

export KAGGLE_CONFIG_DIR

if "$KAGGLE_BIN" datasets files "$WEIGHTS_DATASET" >/dev/null 2>&1; then
  "$KAGGLE_BIN" datasets version -p "$WEIGHTS_DIR" -m "Update GuardianRack YOLO weights" --dir-mode zip
else
  "$KAGGLE_BIN" datasets create -p "$WEIGHTS_DIR" --dir-mode zip
fi

"$KAGGLE_BIN" kernels push -p vision/kaggle --accelerator NvidiaTeslaT4

echo "Uploaded weights dataset: $WEIGHTS_DATASET"
echo "Started Kaggle training kernel. Check status with:"
echo "KAGGLE_CONFIG_DIR=$KAGGLE_CONFIG_DIR $KAGGLE_BIN kernels status gtcoding/guardianrack-yolo-umbrella-baseline"
