#!/usr/bin/env python3
"""Convert local HEIC test images to JPEG for YOLO inference."""

from pathlib import Path

import pi_heif
from PIL import Image


ROOT = Path(__file__).resolve().parents[3]
INPUT_DIR = ROOT / "vision/img"
OUTPUT_DIR = ROOT / "vision/img_converted"


def main() -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    heic_paths = sorted(INPUT_DIR.glob("*.HEIC")) + sorted(INPUT_DIR.glob("*.heic"))

    if not heic_paths:
        print(f"No HEIC images found under {INPUT_DIR.relative_to(ROOT)}")
        return 0

    # iPhone HEIC files can contain auxiliary/depth streams. pi-heif opens the
    # primary image, avoiding the wrong 512x512 stream that ffmpeg/sips may pick.
    pi_heif.register_heif_opener()
    for heic_path in heic_paths:
        jpg_path = OUTPUT_DIR / f"{heic_path.stem}.jpg"
        image = Image.open(heic_path)
        image.convert("RGB").save(jpg_path, quality=95)
        print(f"Converted: {heic_path.relative_to(ROOT)} -> {jpg_path.relative_to(ROOT)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
