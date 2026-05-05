"""Visualize foreground masking for GuardianRack crops.

This script is for debugging SAM/GrabCut output, not for backend integration.
It runs YOLO on one image, saves the annotated scene, and saves each raw crop
next to the masked crop.

Examples:
    python vision/sam/inference.py --image vision/img_converted/IMG_7590.jpg --backend sam
    python vision/sam/inference.py --image vision/img_converted/IMG_7590.jpg --backend grabcut
    python vision/sam/inference.py --image scene.jpg --bbox 313 1051 2547 3006 --backend sam
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent

# Running `python vision/sam/inference.py` puts vision/sam on sys.path.
# Put the repository root first so `vision.pipeline` resolves as a package.
sys.path = [entry for entry in sys.path if entry not in {str(Path(__file__).resolve().parent), ""}]
sys.path.insert(0, str(REPO_ROOT))

from vision.pipeline import UmbrellaPipeline  # noqa: E402


def _resolve_path(path: str) -> str:
    resolved = Path(path)
    if not resolved.is_absolute():
        resolved = REPO_ROOT / resolved
    if not resolved.exists():
        raise FileNotFoundError(f"File not found: {path}")
    return str(resolved)


def _draw_detections(image: Image.Image, detections, output: Path) -> None:
    annotated = image.copy().convert("RGB")
    draw = ImageDraw.Draw(annotated)
    for idx, det in enumerate(detections):
        x1, y1, x2, y2 = det.bbox
        label = f"#{idx} conf={det.confidence:.3f}"
        draw.rectangle((x1, y1, x2, y2), outline="red", width=4)
        draw.text((x1, max(0, y1 - 18)), label, fill="red")
    annotated.save(output)


def _concat_side_by_side(left: Image.Image, right: Image.Image) -> Image.Image:
    left = left.convert("RGB")
    right = right.convert("RGB")
    height = max(left.height, right.height)
    width = left.width + right.width
    canvas = Image.new("RGB", (width, height), "white")
    canvas.paste(left, (0, 0))
    canvas.paste(right, (left.width, 0))
    return canvas


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Visualize SAM/GrabCut masked umbrella crops.")
    parser.add_argument("--image", required=True, help="Input image path.")
    parser.add_argument(
        "--backend",
        default="sam",
        choices=["sam", "grabcut", "none"],
        help="Masking backend to visualize.",
    )
    parser.add_argument(
        "--output-dir",
        default="vision/runs/sam_debug",
        help="Directory for annotated image and crop outputs.",
    )
    parser.add_argument(
        "--bbox",
        nargs=4,
        type=float,
        metavar=("X1", "Y1", "X2", "Y2"),
        help="Manual bbox override. If omitted, YOLO detections are used.",
    )
    parser.add_argument("--max-detections", type=int, default=5)
    parser.add_argument("--yolo-conf", type=float, default=None)
    parser.add_argument("--yolo-imgsz", type=int, default=None)
    parser.add_argument("--device", default="cpu")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    image_path = _resolve_path(args.image)
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = REPO_ROOT / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    pipe = UmbrellaPipeline(
        device=args.device,
        yolo_conf=args.yolo_conf,
        yolo_imgsz=args.yolo_imgsz,
        mask_backend=args.backend,
    )
    image = pipe._load_image(image_path)

    if args.bbox:
        from vision.pipeline import Detection

        detections = [Detection(tuple(args.bbox), confidence=1.0, class_id=0)]
    else:
        detections = pipe._detect_all(image)

    detections = detections[: max(0, args.max_detections)]
    print(f"image: {image_path}")
    print(f"backend: {args.backend}")
    print(f"yolo weights: {pipe.yolo_weights_path}")
    print(f"yolo conf: {pipe.yolo_conf}")
    print(f"yolo imgsz: {pipe.yolo_imgsz}")
    print(f"detections: {len(detections)}")

    annotated_path = output_dir / f"annotated_{Path(image_path).stem}.jpg"
    _draw_detections(image, detections, annotated_path)
    print(f"saved: {annotated_path}")

    for idx, det in enumerate(detections):
        print(
            f"#{idx}: conf={det.confidence:.3f} "
            f"bbox=[{det.bbox[0]:.0f},{det.bbox[1]:.0f},{det.bbox[2]:.0f},{det.bbox[3]:.0f}]"
        )
        raw_crop = pipe._crop_with_padding(image, det.bbox)
        t0 = time.perf_counter()
        masked_crop = pipe._prepare_crop(image, det.bbox)
        latency_ms = (time.perf_counter() - t0) * 1000

        raw_path = output_dir / f"crop_{idx}_{Path(image_path).stem}.jpg"
        masked_path = output_dir / f"masked_{args.backend}_{idx}_{Path(image_path).stem}.jpg"
        compare_path = output_dir / f"compare_{args.backend}_{idx}_{Path(image_path).stem}.jpg"
        raw_crop.save(raw_path)
        masked_crop.save(masked_path)
        _concat_side_by_side(raw_crop, masked_crop).save(compare_path)
        print(f"  mask latency: {latency_ms:.1f} ms")
        print(f"  raw:     {raw_path}")
        print(f"  masked:  {masked_path}")
        print(f"  compare: {compare_path}")

    if not detections:
        print("No detections. Use --bbox X1 Y1 X2 Y2 to manually inspect a region.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())