#!/usr/bin/env python3
"""Create YOLO train/val file lists for multiple umbrella datasets."""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}


def collect_images(dataset_dir: Path, split: str) -> list[Path]:
    image_dir = dataset_dir / "images" / split
    if not image_dir.exists():
        return []
    return sorted(path for path in image_dir.rglob("*") if path.suffix.lower() in IMAGE_SUFFIXES)


def label_for_image(image_path: Path) -> Path:
    parts = list(image_path.parts)
    try:
        images_index = parts.index("images")
    except ValueError as exc:
        raise ValueError(f"Image path does not contain an images directory: {image_path}") from exc
    parts[images_index] = "labels"
    return Path(*parts).with_suffix(".txt")


def write_list(path: Path, images: list[Path], root: Path) -> None:
    lines = []
    for image_path in images:
        label_path = label_for_image(image_path)
        if not label_path.exists():
            raise FileNotFoundError(f"Missing label for {image_path}: {label_path}")
        lines.append(image_path.resolve().relative_to(root.resolve()).as_posix())
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="vision/datasets")
    parser.add_argument("--output", default="vision/datasets/mixed_umbrella")
    parser.add_argument("--datasets", nargs="+", default=["openimages_umbrella", "coco_umbrella"])
    parser.add_argument("--seed", type=int, default=44)
    args = parser.parse_args(argv)

    root = Path(args.root)
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)

    train_images: list[Path] = []
    val_images: list[Path] = []
    for name in args.datasets:
        dataset_dir = root / name
        train_images.extend(collect_images(dataset_dir, "train"))
        val_images.extend(collect_images(dataset_dir, "val"))

    rng = random.Random(args.seed)
    rng.shuffle(train_images)
    rng.shuffle(val_images)

    write_list(output / "train.txt", train_images, root)
    write_list(output / "val.txt", val_images, root)
    (output / "data.yaml").write_text(
        "\n".join(
            [
                "path: ..",
                f"train: {output.resolve().relative_to(root.resolve()).as_posix()}/train.txt",
                f"val: {output.resolve().relative_to(root.resolve()).as_posix()}/val.txt",
                "names:",
                "  0: umbrella",
                "",
            ]
        ),
        encoding="utf-8",
    )

    print(f"Mixed dataset: {output}")
    print(f"Train images: {len(train_images)}")
    print(f"Val images: {len(val_images)}")
    print(f"YOLO config: {output / 'data.yaml'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
