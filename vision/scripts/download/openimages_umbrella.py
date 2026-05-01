#!/usr/bin/env python3
"""Build a small Open Images umbrella detection dataset in YOLO format.

This script intentionally avoids Kaggle credentials and heavy dataset tooling.
It downloads public Open Images annotation CSVs, filters the Umbrella class, then
downloads image thumbnails and writes normalized YOLO labels.
"""

from __future__ import annotations

import argparse
import csv
import io
import random
import shutil
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps


UMBRELLA_LABEL = "/m/0hnnb"
CLASS_NAME = "umbrella"

URLS = {
    "class_descriptions": "https://storage.googleapis.com/openimages/v6/oidv6-class-descriptions.csv",
    "validation_annotations": "https://storage.googleapis.com/openimages/v5/validation-annotations-bbox.csv",
    "validation_images": "https://storage.googleapis.com/openimages/2018_04/validation/validation-images-with-rotation.csv",
    "test_annotations": "https://storage.googleapis.com/openimages/v5/test-annotations-bbox.csv",
    "test_images": "https://storage.googleapis.com/openimages/2018_04/test/test-images-with-rotation.csv",
    "train_annotations": "https://storage.googleapis.com/openimages/v6/oidv6-train-annotations-bbox.csv",
    "train_images": "https://storage.googleapis.com/openimages/2018_04/train/train-images-boxable-with-rotation.csv",
}


@dataclass(frozen=True)
class Box:
    xmin: float
    xmax: float
    ymin: float
    ymax: float
    is_group: bool


@dataclass(frozen=True)
class ImageRow:
    image_id: str
    source_split: str
    thumbnail_url: str
    original_url: str
    license_url: str
    author: str
    title: str
    rotation: str


def download_file(url: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as response:
        with dest.open("wb") as file:
            shutil.copyfileobj(response, file)


def read_boxes(annotation_csv: Path) -> dict[str, list[Box]]:
    boxes: dict[str, list[Box]] = {}
    with annotation_csv.open(newline="") as file:
        for row in csv.DictReader(file):
            if row["LabelName"] != UMBRELLA_LABEL:
                continue
            box = Box(
                xmin=float(row["XMin"]),
                xmax=float(row["XMax"]),
                ymin=float(row["YMin"]),
                ymax=float(row["YMax"]),
                is_group=row.get("IsGroupOf", "0") == "1",
            )
            boxes.setdefault(row["ImageID"], []).append(box)
    return boxes


def stream_train_boxes(cache_csv: Path, max_images: int) -> dict[str, list[Box]]:
    """Stream the huge train annotation CSV and cache only umbrella rows."""
    if cache_csv.exists() and cache_csv.stat().st_size > 0:
        cached_boxes = read_boxes(cache_csv)
        if len(cached_boxes) >= max_images:
            return cached_boxes

    cache_csv.parent.mkdir(parents=True, exist_ok=True)
    boxes: dict[str, list[Box]] = {}
    with urllib.request.urlopen(URLS["train_annotations"], timeout=120) as response:
        text_stream = io.TextIOWrapper(response, encoding="utf-8", newline="")
        reader = csv.DictReader(text_stream)
        with cache_csv.open("w", newline="") as out_file:
            writer = csv.DictWriter(out_file, fieldnames=reader.fieldnames)
            writer.writeheader()
            for row in reader:
                if row["LabelName"] != UMBRELLA_LABEL:
                    continue
                writer.writerow(row)
                box = Box(
                    xmin=float(row["XMin"]),
                    xmax=float(row["XMax"]),
                    ymin=float(row["YMin"]),
                    ymax=float(row["YMax"]),
                    is_group=row.get("IsGroupOf", "0") == "1",
                )
                boxes.setdefault(row["ImageID"], []).append(box)
                if len(boxes) >= max_images:
                    break
    return boxes


def read_image_rows(images_csv: Path, source_split: str) -> dict[str, ImageRow]:
    rows: dict[str, ImageRow] = {}
    with images_csv.open(newline="") as file:
        for row in csv.DictReader(file):
            rows[row["ImageID"]] = ImageRow(
                image_id=row["ImageID"],
                source_split=source_split,
                thumbnail_url=row["Thumbnail300KURL"],
                original_url=row["OriginalURL"],
                license_url=row["License"],
                author=row["Author"],
                title=row["Title"],
                rotation=row.get("Rotation", ""),
            )
    return rows


def stream_train_image_rows(cache_csv: Path, wanted_ids: set[str]) -> dict[str, ImageRow]:
    """Stream the huge train image metadata CSV and cache only wanted image rows."""
    if cache_csv.exists() and cache_csv.stat().st_size > 0:
        cached_rows = read_image_rows(cache_csv, "train")
        if wanted_ids.issubset(cached_rows):
            return cached_rows

    rows: dict[str, ImageRow] = {}
    cache_csv.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(URLS["train_images"], timeout=120) as response:
        text_stream = io.TextIOWrapper(response, encoding="utf-8", newline="")
        reader = csv.DictReader(text_stream)
        with cache_csv.open("w", newline="") as out_file:
            writer = csv.DictWriter(out_file, fieldnames=reader.fieldnames)
            writer.writeheader()
            for row in reader:
                image_id = row["ImageID"]
                if image_id not in wanted_ids:
                    continue
                writer.writerow(row)
                rows[image_id] = ImageRow(
                    image_id=image_id,
                    source_split="train",
                    thumbnail_url=row["Thumbnail300KURL"],
                    original_url=row["OriginalURL"],
                    license_url=row["License"],
                    author=row["Author"],
                    title=row["Title"],
                    rotation=row.get("Rotation", ""),
                )
                if len(rows) >= len(wanted_ids):
                    break
    return rows


def yolo_line(box: Box) -> str:
    x_center = (box.xmin + box.xmax) / 2
    y_center = (box.ymin + box.ymax) / 2
    width = box.xmax - box.xmin
    height = box.ymax - box.ymin
    return f"0 {x_center:.6f} {y_center:.6f} {width:.6f} {height:.6f}"


def download_image(row: ImageRow, dest: Path, retries: int = 3) -> bool:
    urls = [row.thumbnail_url, row.original_url]
    for url in [u for u in urls if u]:
        for attempt in range(retries):
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "GuardianRack dataset builder"})
                with urllib.request.urlopen(request, timeout=30) as response:
                    content_type = response.headers.get("content-type", "")
                    if "image" not in content_type:
                        break
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with dest.open("wb") as file:
                        shutil.copyfileobj(response, file)
                with Image.open(dest) as image:
                    ImageOps.exif_transpose(image).convert("RGB").save(dest, quality=92)
                return True
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt + 1 == retries:
                    break
                time.sleep(0.5 * (attempt + 1))
    return False


def prepare_one_image(
    image_id: str,
    split: str,
    row: ImageRow,
    boxes: list[Box],
    dataset_dir: Path,
) -> tuple[bool, str, Path | None, Path | None, int]:
    image_path = dataset_dir / "images" / split / f"{image_id}.jpg"
    label_path = dataset_dir / "labels" / split / f"{image_id}.txt"

    if not image_path.exists() and not download_image(row, image_path):
        return False, image_id, None, None, len(boxes)

    label_path.parent.mkdir(parents=True, exist_ok=True)
    label_path.write_text("\n".join(yolo_line(box) for box in boxes) + "\n", encoding="utf-8")
    return True, image_id, image_path, label_path, len(boxes)


def write_data_yaml(dataset_dir: Path) -> None:
    (dataset_dir / "data.yaml").write_text(
        "\n".join(
            [
                "path: .",
                "train: images/train",
                "val: images/val",
                "names:",
                f"  0: {CLASS_NAME}",
                "",
            ]
        ),
        encoding="utf-8",
    )


def write_manifest_header(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "image_id,split,source_split,image_path,label_path,box_count,license,author,title,source_url\n",
        encoding="utf-8",
    )


def append_manifest(path: Path, row: ImageRow, split: str, image_path: Path, label_path: Path, box_count: int) -> None:
    with path.open("a", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                row.image_id,
                split,
                row.source_split,
                image_path.as_posix(),
                label_path.as_posix(),
                box_count,
                row.license_url,
                row.author,
                row.title,
                row.original_url,
            ]
        )


def create_contact_sheet(image_paths: list[Path], out_path: Path, max_images: int = 24) -> None:
    selected = image_paths[:max_images]
    if not selected:
        return
    thumb_w, thumb_h = 220, 160
    cols = 4
    rows = (len(selected) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * thumb_w, rows * thumb_h), "white")
    for index, image_path in enumerate(selected):
        with Image.open(image_path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((thumb_w, thumb_h))
            x = (index % cols) * thumb_w + (thumb_w - image.width) // 2
            y = (index // cols) * thumb_h + (thumb_h - image.height) // 2
            sheet.paste(image, (x, y))
    sheet.save(out_path, quality=90)


def draw_preview(image_path: Path, boxes: list[Box], out_path: Path) -> None:
    with Image.open(image_path) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        draw = ImageDraw.Draw(image)
        width, height = image.size
        for box in boxes:
            xy = (box.xmin * width, box.ymin * height, box.xmax * width, box.ymax * height)
            draw.rectangle(xy, outline=(255, 0, 0), width=4)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(out_path, quality=90)


def clean_outputs(dataset_dir: Path) -> None:
    for name in ["images", "labels", "manifests", "previews", "contact_sheet.jpg", "bbox_contact_sheet.jpg"]:
        path = dataset_dir / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


def collect_existing_image_ids(dataset_dirs: list[str]) -> set[str]:
    image_ids: set[str] = set()
    for dataset_dir_text in dataset_dirs:
        dataset_dir = Path(dataset_dir_text)
        for split in ["train", "val"]:
            image_dir = dataset_dir / "images" / split
            if not image_dir.exists():
                continue
            image_ids.update(path.stem for path in image_dir.glob("*.jpg"))
    return image_ids


def build_dataset(args: argparse.Namespace) -> None:
    dataset_dir = Path(args.output)
    cache_dir = dataset_dir / "_cache"
    dataset_dir.mkdir(parents=True, exist_ok=True)

    if args.clean:
        clean_outputs(dataset_dir)

    for key, url in URLS.items():
        if key.startswith("train_"):
            continue
        download_file(url, cache_dir / f"{key}.csv")

    boxes_by_id: dict[str, list[Box]] = {}
    image_rows: dict[str, ImageRow] = {}
    for source_split in ["validation", "test"]:
        boxes_by_id.update(read_boxes(cache_dir / f"{source_split}_annotations.csv"))
        image_rows.update(read_image_rows(cache_dir / f"{source_split}_images.csv", source_split))

    if args.include_train:
        train_boxes = stream_train_boxes(cache_dir / "train_umbrella_annotations.csv", args.train_candidates)
        boxes_by_id.update(train_boxes)
        image_rows.update(stream_train_image_rows(cache_dir / "train_umbrella_images.csv", set(train_boxes)))

    excluded_ids = collect_existing_image_ids(args.exclude_existing_from)
    candidates = [
        image_id
        for image_id, boxes in boxes_by_id.items()
        if image_id in image_rows and (args.include_group_boxes or not all(box.is_group for box in boxes))
        if image_id not in excluded_ids
    ]
    rng = random.Random(args.seed)
    rng.shuffle(candidates)
    candidates = candidates[: args.limit]

    split_cutoff = int(len(candidates) * args.train_ratio)
    train_ids = set(candidates[:split_cutoff])
    manifest = dataset_dir / "manifests" / "openimages_umbrella.csv"
    write_manifest_header(manifest)

    downloaded: list[Path] = []
    failures = 0
    jobs = [
        (
            image_id,
            "train" if image_id in train_ids else "val",
            image_rows[image_id],
            boxes_by_id[image_id],
        )
        for image_id in candidates
    ]
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [
            executor.submit(prepare_one_image, image_id, split, row, boxes, dataset_dir)
            for image_id, split, row, boxes in jobs
        ]
        completed = 0
        for future in as_completed(futures):
            ok, image_id, image_path, label_path, box_count = future.result()
            completed += 1
            if not ok or image_path is None or label_path is None:
                failures += 1
            else:
                downloaded.append(image_path)
                append_manifest(
                    manifest,
                    image_rows[image_id],
                    image_path.parent.name,
                    image_path,
                    label_path,
                    box_count,
                )
            if args.progress_every and completed % args.progress_every == 0:
                print(f"Prepared {completed}/{len(jobs)} candidates...")

    write_data_yaml(dataset_dir)
    downloaded = sorted(downloaded)
    create_contact_sheet(downloaded, dataset_dir / "contact_sheet.jpg")

    preview_count = min(args.previews, len(downloaded))
    for image_path in downloaded[:preview_count]:
        split = image_path.parent.name
        image_id = image_path.stem
        draw_preview(image_path, boxes_by_id[image_id], dataset_dir / "previews" / split / image_path.name)

    train_count = len(list((dataset_dir / "images" / "train").glob("*.jpg")))
    val_count = len(list((dataset_dir / "images" / "val").glob("*.jpg")))
    print(f"Dataset: {dataset_dir}")
    print(f"Downloaded images: {len(downloaded)}")
    print(f"Train images: {train_count}")
    print(f"Val images: {val_count}")
    print(f"Failed downloads: {failures}")
    print(f"YOLO config: {dataset_dir / 'data.yaml'}")
    print(f"Manifest: {manifest}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="vision/datasets/openimages_umbrella")
    parser.add_argument("--limit", type=int, default=130)
    parser.add_argument("--train-ratio", type=float, default=0.8)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--previews", type=int, default=24)
    parser.add_argument("--include-train", action="store_true")
    parser.add_argument("--train-candidates", type=int, default=300)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--progress-every", type=int, default=100)
    parser.add_argument("--include-group-boxes", action="store_true")
    parser.add_argument(
        "--exclude-existing-from",
        nargs="*",
        default=[],
        help="Existing OpenImages-style dataset directories whose image ids should be skipped.",
    )
    parser.add_argument("--clean", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    build_dataset(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
