from __future__ import annotations

import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[3]
sys.path = [entry for entry in sys.path if entry not in {str(Path(__file__).resolve().parent), ""}]
sys.path.insert(0, str(ROOT))

from vision.config import get_config, require_path  # noqa: E402
from vision.pipeline import Detection, UmbrellaPipeline  # noqa: E402


def _draw_detections(image: Image.Image, detections: list[Detection], output: Path) -> None:
    annotated = image.copy().convert("RGB")
    draw = ImageDraw.Draw(annotated)
    for index, detection in enumerate(detections):
        x1, y1, x2, y2 = detection.bbox
        draw.rectangle((x1, y1, x2, y2), outline="red", width=4)
        draw.text((x1, max(0, y1 - 18)), f"#{index} conf={detection.confidence:.3f}", fill="red")
    annotated.save(output)


def _side_by_side(left: Image.Image, right: Image.Image) -> Image.Image:
    left = left.convert("RGB")
    right = right.convert("RGB")
    canvas = Image.new("RGB", (left.width + right.width, max(left.height, right.height)), "white")
    canvas.paste(left, (0, 0))
    canvas.paste(right, (left.width, 0))
    return canvas


def main() -> int:
    config = get_config("masking_debug", default={}) or {}
    image_path = require_path(config["image"])
    output_dir = require_path(config.get("output_dir", "vision/runs/masking_debug"))
    output_dir.mkdir(parents=True, exist_ok=True)

    pipe = UmbrellaPipeline(
        device=config.get("device", "cpu"),
        yolo_conf=config.get("yolo_conf"),
        yolo_imgsz=config.get("yolo_imgsz"),
        mask_backend=config.get("backend", "sam"),
    )
    image = pipe._load_image(str(image_path))

    if config.get("bbox"):
        detections = [Detection(tuple(float(value) for value in config["bbox"]), confidence=1.0, class_id=0)]
    else:
        detections = pipe._detect_all(image)
    detections = detections[: max(0, int(config.get("max_detections", 5)))]

    annotated_path = output_dir / f"annotated_{image_path.stem}.jpg"
    _draw_detections(image, detections, annotated_path)
    print(f"saved: {annotated_path}")

    for index, detection in enumerate(detections):
        raw_crop = pipe._crop_with_padding(image, detection.bbox)
        t0 = time.perf_counter()
        masked_crop = pipe._prepare_crop(image, detection.bbox)
        latency_ms = (time.perf_counter() - t0) * 1000

        raw_path = output_dir / f"raw_{index}_{image_path.stem}.jpg"
        masked_path = output_dir / f"masked_{pipe.mask_backend}_{index}_{image_path.stem}.jpg"
        compare_path = output_dir / f"compare_{pipe.mask_backend}_{index}_{image_path.stem}.jpg"
        raw_crop.save(raw_path)
        masked_crop.save(masked_path)
        _side_by_side(raw_crop, masked_crop).save(compare_path)
        print(f"#{index} latency={latency_ms:.1f}ms raw={raw_path.name} masked={masked_path.name}")

    if not detections:
        print("no detections")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
