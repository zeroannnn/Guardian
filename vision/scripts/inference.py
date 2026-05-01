#!/usr/bin/env python3
"""Run GuardianRack YOLO inference on converted local test images."""

import sys
from pathlib import Path

from ultralytics import YOLO
import yaml


ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "vision/configs.yaml"


def abs_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def main() -> int:
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["yolo"]["inference"]
    conf = float(sys.argv[1]) if len(sys.argv) > 1 else float(config["conf"])
    weights = abs_path(config["model"])
    input_dir = abs_path(config["input"])
    output_dir = abs_path(config["output"])
    if not weights.exists():
        raise FileNotFoundError(f"Missing weights: {weights}")

    model = YOLO(str(weights))
    results = model.predict(
        source=str(input_dir),
        imgsz=int(config["imgsz"]),
        conf=conf,
        save=True,
        project=str(output_dir.resolve()),
        name=f"img_test_conf_{str(conf).replace('.', '_')}",
        exist_ok=True,
    )

    for result in results:
        print(Path(result.path).name)
        if result.boxes is None or len(result.boxes) == 0:
            print("  no detections")
            continue

        for box in result.boxes:
            xyxy = [round(float(value), 1) for value in box.xyxy[0]]
            score = float(box.conf[0])
            cls = int(box.cls[0])
            print(f"  class={cls} conf={score:.3f} xyxy={xyxy}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
