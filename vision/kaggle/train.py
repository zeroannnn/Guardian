#!/usr/bin/env python3
"""Kaggle YOLO smoke training for GuardianRack."""

import subprocess
import sys
from pathlib import Path

DATASET_ROOT = Path("/kaggle/input/datasets/gtcoding/guardianrack-vision-datasets")
WEIGHT_PATH = Path("/kaggle/input/guardianrack-yolo-weights/last.pt")
TRAIN_TXT = Path("/kaggle/working/guardianrack_train.txt")
VAL_TXT = Path("/kaggle/working/guardianrack_val.txt")
DATA_YAML = Path("/kaggle/working/guardianrack_data.yaml")

TRAIN = {
    "model": "yolo11s.pt",
    "data": str(DATA_YAML),
    "epochs": 90,
    "imgsz": 640,
    "batch": 8,
    "device": [0, 1],
    "project": "/kaggle/working/runs",
    "name": "guardianrack_umbrella_mixed",
}
VAL = {"imgsz": 640, "device": 0}


def write_manifest(source: str, target: Path) -> None:
    rows = []
    for item in (DATASET_ROOT / source).read_text(encoding="utf-8").splitlines():
        path = Path(item.strip())
        if path:
            rows.append(str(path if path.is_absolute() else DATASET_ROOT / path))
    target.write_text("\n".join(rows) + "\n", encoding="utf-8")


def prepare_dataset() -> None:
    write_manifest("mixed_umbrella/train.txt", TRAIN_TXT)
    write_manifest("mixed_umbrella/val.txt", VAL_TXT)
    DATA_YAML.write_text(f"train: {TRAIN_TXT}\nval: {VAL_TXT}\nnames:\n  0: umbrella\n", encoding="utf-8")
    print(f"Dataset root: {DATASET_ROOT}")
    print(f"Runtime data YAML: {DATA_YAML}")


def main() -> None:
    prepare_dataset()
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "ultralytics", "pi-heif"])

    from ultralytics import YOLO

    train_config = dict(TRAIN)
    base_model = train_config.pop("model")
    has_checkpoint = WEIGHT_PATH.exists()
    model_name = str(WEIGHT_PATH) if has_checkpoint else base_model
    print(f"Starting from model: {model_name}")
    model = YOLO(model_name)
    if has_checkpoint:
        train_config["resume"] = True
    model.train(**train_config)
    model.val(data=str(DATA_YAML), **VAL)


if __name__ == "__main__":
    main()
