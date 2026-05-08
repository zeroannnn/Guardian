#!/usr/bin/env python3
"""Run GuardianRack YOLO inference on converted local test images."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from ultralytics import YOLO

from vision.config import get_config, require_path


def main() -> int:
    config = get_config("yolo", "inference", default={}) or {}
    conf = float(config["conf"])
    weights = require_path(config["model"])
    input_dir = require_path(config["input"])
    output_dir = require_path(config["output"])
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
