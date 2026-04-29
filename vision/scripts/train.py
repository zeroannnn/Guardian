#!/usr/bin/env python3
"""Local YOLO training for GuardianRack."""

import os
import sys
from pathlib import Path
from ultralytics import YOLO
import yaml


ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "vision/configs.yaml"


def abs_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def model_path(value: str) -> str:
    path = Path(value)
    return str(abs_path(value)) if path.suffix == ".pt" and (path.is_absolute() or len(path.parts) > 1) else value


def load_profile(name: str) -> dict:
    yolo = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["yolo"]
    profile = yolo.get(name)
    if profile is None:
        choices = ", ".join(k for k in yolo if k != "default")
        raise ValueError(f"Unknown profile `{name}`. Available: {choices}")
    return dict(profile)


def write_manifest(dataset_root: Path, source: str, target: str) -> Path:
    output = abs_path(target)
    output.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for item in (dataset_root / source).read_text(encoding="utf-8").splitlines():
        path = Path(item.strip())
        if path:
            rows.append(str(path if path.is_absolute() else dataset_root / path))
    output.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return output


def prepare_dataset(config: dict) -> None:
    dataset_root = abs_path(config.pop("dataset_root"))
    train = write_manifest(dataset_root, config.pop("source_train"), config.pop("runtime_train"))
    val = write_manifest(dataset_root, config.pop("source_val"), config.pop("runtime_val"))

    data_yaml = abs_path(config["data"])
    data_yaml.parent.mkdir(parents=True, exist_ok=True)
    data_yaml.write_text(f"train: {train}\nval: {val}\nnames:\n  0: umbrella\n", encoding="utf-8")
    config["data"] = str(data_yaml)
    config["project"] = str(abs_path(config["project"]))
    print(f"Dataset root: {dataset_root}")
    print(f"Runtime data YAML: {data_yaml}")


def main() -> int:
    yolo = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["yolo"]
    profile_name = sys.argv[1] if len(sys.argv) > 1 else yolo["default"]
    config = load_profile(profile_name)
    print(f"Using YOLO profile: {profile_name}")

    prepare_dataset(config)
    os.environ.setdefault("MPLCONFIGDIR", str(abs_path("vision/runs/matplotlib")))

    model = YOLO(model_path(config.pop("model")))
    if isinstance(config.get("resume"), str):
        config["resume"] = str(abs_path(config["resume"]))
    val_config = config.pop("val", {})
    model.train(**config)
    model.val(data=config["data"], **val_config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
