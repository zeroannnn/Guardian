#!/usr/bin/env python3
"""Build a COCO 2017 umbrella detection dataset in YOLO format.

The script downloads only COCO annotations plus images that contain the
`umbrella` category. It does not download the full COCO image zips.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps


ANNOTATIONS_URL = "http://images.cocodataset.org/annotations/annotations_trainval2017.zip"
CLASS_NAME = "umbrella"


@dataclass(frozen=True)
class CocoImage:
    image_id: int
    split: str
    file_name: str
    width: int
    height: int
    coco_url: str
    flickr_url: str
    license_id: int


@dataclass(frozen=True)
class CocoBox:
    x: float
    y: float
    width: float
    height: float
    area: float
    iscrowd: int


def download_file(url: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "GuardianRack dataset builder"})
    with urllib.request.urlopen(request, timeout=120) as response:
        with dest.open("wb") as file:
            shutil.copyfileobj(response, file)


def ensure_annotations(cache_dir: Path) -> Path:
    zip_path = cache_dir / "annotations_trainval2017.zip"
    download_file(ANNOTATIONS_URL, zip_path)
    extract_dir = cache_dir / "annotations"
    if not (extract_dir / "instances_train2017.json").exists():
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(cache_dir)
    return extract_dir


def load_split(annotation_path: Path, split: str, include_crowd: bool) -> tuple[dict[int, CocoImage], dict[int, list[CocoBox]], dict[int, str]]:
    with annotation_path.open(encoding="utf-8") as file:
        payload = json.load(file)

    category_by_id = {category["id"]: category["name"] for category in payload["categories"]}
    umbrella_category_ids = {category_id for category_id, name in category_by_id.items() if name == CLASS_NAME}
    if not umbrella_category_ids:
        raise RuntimeError("Cannot find COCO umbrella category.")

    images_by_id = {
        image["id"]: CocoImage(
            image_id=image["id"],
            split=split,
            file_name=image["file_name"],
            width=image["width"],
            height=image["height"],
            coco_url=image.get("coco_url") or f"http://images.cocodataset.org/{split}2017/{image['file_name']}",
            flickr_url=image.get("flickr_url", ""),
            license_id=image.get("license", 0),
        )
        for image in payload["images"]
    }

    boxes_by_id: dict[int, list[CocoBox]] = {}
    for annotation in payload["annotations"]:
        if annotation["category_id"] not in umbrella_category_ids:
            continue
        if annotation.get("iscrowd", 0) and not include_crowd:
            continue
        x, y, width, height = annotation["bbox"]
        if width <= 1 or height <= 1:
            continue
        box = CocoBox(
            x=float(x),
            y=float(y),
            width=float(width),
            height=float(height),
            area=float(annotation.get("area", width * height)),
            iscrowd=int(annotation.get("iscrowd", 0)),
        )
        boxes_by_id.setdefault(annotation["image_id"], []).append(box)

    licenses = {license_["id"]: license_.get("url", "") for license_ in payload.get("licenses", [])}
    filtered_images = {image_id: images_by_id[image_id] for image_id in boxes_by_id if image_id in images_by_id}
    return filtered_images, boxes_by_id, licenses


def yolo_line(box: CocoBox, image: CocoImage) -> str:
    x_center = (box.x + box.width / 2) / image.width
    y_center = (box.y + box.height / 2) / image.height
    width = box.width / image.width
    height = box.height / image.height
    return f"0 {x_center:.6f} {y_center:.6f} {width:.6f} {height:.6f}"


def download_image(image: CocoImage, dest: Path, retries: int) -> bool:
    urls = [image.coco_url, f"http://images.cocodataset.org/{image.split}2017/{image.file_name}"]
    for url in urls:
        for attempt in range(retries):
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "GuardianRack dataset builder"})
                with urllib.request.urlopen(request, timeout=45) as response:
                    content_type = response.headers.get("content-type", "")
                    if "image" not in content_type:
                        break
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with dest.open("wb") as file:
                        shutil.copyfileobj(response, file)
                with Image.open(dest) as loaded:
                    ImageOps.exif_transpose(loaded).convert("RGB").save(dest, quality=92)
                return True
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt + 1 == retries:
                    break
                time.sleep(0.5 * (attempt + 1))
    return False


def prepare_one(
    image_id: int,
    target_split: str,
    image: CocoImage,
    boxes: list[CocoBox],
    output_dir: Path,
    retries: int,
) -> tuple[bool, int, Path | None, Path | None, int]:
    image_path = output_dir / "images" / target_split / image.file_name
    label_path = output_dir / "labels" / target_split / f"{Path(image.file_name).stem}.txt"
    if not image_path.exists() and not download_image(image, image_path, retries):
        return False, image_id, None, None, len(boxes)

    label_path.parent.mkdir(parents=True, exist_ok=True)
    label_text = "\n".join(yolo_line(box, image) for box in boxes)
    label_path.write_text(label_text + ("\n" if label_text else ""), encoding="utf-8")
    return True, image_id, image_path, label_path, len(boxes)


def write_data_yaml(output_dir: Path) -> None:
    (output_dir / "data.yaml").write_text(
        "\n".join(["path: .", "train: images/train", "val: images/val", "names:", f"  0: {CLASS_NAME}", ""]),
        encoding="utf-8",
    )


def write_manifest(output_dir: Path, rows: list[list[str]]) -> None:
    manifest = output_dir / "manifests" / "coco_umbrella.csv"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    header = "image_id,split,source_split,image_path,label_path,box_count,license_url,coco_url,flickr_url\n"
    manifest.write_text(header + "\n".join(",".join(escape_csv_cell(cell) for cell in row) for row in rows) + "\n", encoding="utf-8")


def escape_csv_cell(cell: str) -> str:
    if any(char in cell for char in [",", '"', "\n"]):
        return '"' + cell.replace('"', '""') + '"'
    return cell


def create_contact_sheet(image_paths: list[Path], out_path: Path, max_images: int) -> None:
    selected = image_paths[:max_images]
    if not selected:
        return
    thumb_w, thumb_h = 220, 160
    cols = 6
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


def draw_preview(image_path: Path, image: CocoImage, boxes: list[CocoBox], out_path: Path) -> None:
    with Image.open(image_path) as loaded:
        loaded = ImageOps.exif_transpose(loaded).convert("RGB")
        draw = ImageDraw.Draw(loaded)
        scale_x = loaded.width / image.width
        scale_y = loaded.height / image.height
        for box in boxes:
            xy = (
                box.x * scale_x,
                box.y * scale_y,
                (box.x + box.width) * scale_x,
                (box.y + box.height) * scale_y,
            )
            draw.rectangle(xy, outline=(255, 0, 0), width=4)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        loaded.save(out_path, quality=90)


def clean_outputs(output_dir: Path) -> None:
    for name in ["images", "labels", "manifests", "previews", "contact_sheet.jpg", "bbox_contact_sheet.jpg"]:
        path = output_dir / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


def build_dataset(args: argparse.Namespace) -> None:
    output_dir = Path(args.output)
    cache_dir = output_dir / "_cache"
    output_dir.mkdir(parents=True, exist_ok=True)
    if args.clean:
        clean_outputs(output_dir)

    annotation_dir = ensure_annotations(cache_dir)
    all_images: dict[int, CocoImage] = {}
    all_boxes: dict[int, list[CocoBox]] = {}
    all_split_images: dict[int, CocoImage] = {}
    all_licenses: dict[int, str] = {}
    for split in ["train", "val"]:
        images, boxes, licenses = load_split(annotation_dir / f"instances_{split}2017.json", split, args.include_crowd)
        all_images.update(images)
        all_boxes.update(boxes)
        all_licenses.update(licenses)
        with (annotation_dir / f"instances_{split}2017.json").open(encoding="utf-8") as file:
            payload = json.load(file)
        for image in payload["images"]:
            all_split_images[image["id"]] = CocoImage(
                image_id=image["id"],
                split=split,
                file_name=image["file_name"],
                width=image["width"],
                height=image["height"],
                coco_url=image.get("coco_url") or f"http://images.cocodataset.org/{split}2017/{image['file_name']}",
                flickr_url=image.get("flickr_url", ""),
                license_id=image.get("license", 0),
            )

    candidates = list(all_images)
    rng = random.Random(args.seed)
    rng.shuffle(candidates)
    if args.limit:
        candidates = candidates[: args.limit]

    if args.negative_limit:
        negative_candidates = [image_id for image_id in all_split_images if image_id not in all_boxes]
        rng.shuffle(negative_candidates)
        negative_candidates = negative_candidates[: args.negative_limit]
        for image_id in negative_candidates:
            all_images[image_id] = all_split_images[image_id]
            all_boxes[image_id] = []
        candidates.extend(negative_candidates)
        rng.shuffle(candidates)

    split_cutoff = int(len(candidates) * args.train_ratio)
    train_ids = set(candidates[:split_cutoff])
    jobs = [
        (image_id, "train" if image_id in train_ids else "val", all_images[image_id], all_boxes[image_id])
        for image_id in candidates
    ]

    downloaded: list[Path] = []
    manifest_rows: list[list[str]] = []
    failures = 0
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [
            executor.submit(prepare_one, image_id, target_split, image, boxes, output_dir, args.retries)
            for image_id, target_split, image, boxes in jobs
        ]
        for completed, future in enumerate(as_completed(futures), start=1):
            ok, image_id, image_path, label_path, box_count = future.result()
            if not ok or image_path is None or label_path is None:
                failures += 1
            else:
                image = all_images[image_id]
                downloaded.append(image_path)
                manifest_rows.append(
                    [
                        str(image_id),
                        image_path.parent.name,
                        image.split,
                        image_path.as_posix(),
                        label_path.as_posix(),
                        str(box_count),
                        all_licenses.get(image.license_id, ""),
                        image.coco_url,
                        image.flickr_url,
                    ]
                )
            if args.progress_every and completed % args.progress_every == 0:
                print(f"Prepared {completed}/{len(jobs)} candidates...")

    downloaded = sorted(downloaded)
    write_data_yaml(output_dir)
    write_manifest(output_dir, manifest_rows)
    create_contact_sheet(downloaded, output_dir / "contact_sheet.jpg", args.previews)

    for image_path in downloaded[: args.previews]:
        image_id = int(image_path.stem)
        image = all_images[image_id]
        draw_preview(image_path, image, all_boxes[image_id], output_dir / "previews" / image_path.parent.name / image_path.name)

    train_count = len(list((output_dir / "images" / "train").glob("*.jpg")))
    val_count = len(list((output_dir / "images" / "val").glob("*.jpg")))
    print(f"Dataset: {output_dir}")
    print(f"Downloaded images: {len(downloaded)}")
    print(f"Train images: {train_count}")
    print(f"Val images: {val_count}")
    print(f"Failed downloads: {failures}")
    print(f"YOLO config: {output_dir / 'data.yaml'}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="vision/datasets/coco_umbrella")
    parser.add_argument("--limit", type=int, default=0, help="0 means all matching COCO umbrella images.")
    parser.add_argument("--train-ratio", type=float, default=0.8)
    parser.add_argument("--seed", type=int, default=43)
    parser.add_argument("--workers", type=int, default=24)
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--previews", type=int, default=100)
    parser.add_argument("--progress-every", type=int, default=500)
    parser.add_argument("--include-crowd", action="store_true")
    parser.add_argument("--negative-limit", type=int, default=0, help="Add this many COCO images with no umbrella labels.")
    parser.add_argument("--clean", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    build_dataset(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
