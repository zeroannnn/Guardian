from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageChops
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "vision/configs.yaml"

_clip_encoder: Any | None = None


def _load_rgb(image_path: str) -> Image.Image:
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Image not found: {image_path}")
    return Image.open(path).convert("RGB")


def extract_feature(image_path: str) -> list[float]:
    """Return a small color histogram feature vector for MVP matching."""
    image = _load_rgb(image_path).resize((128, 128))
    array = np.asarray(image)
    features: list[float] = []
    for channel in range(3):
        hist, _ = np.histogram(array[:, :, channel], bins=8, range=(0, 256), density=True)
        features.extend(hist.astype(float).tolist())
    return [round(float(value), 6) for value in features]


def compare_images(image_path_a: str, image_path_b: str) -> float:
    """Compare two images with cosine similarity over simple histogram features."""
    feature_a = np.array(extract_feature(image_path_a), dtype=float)
    feature_b = np.array(extract_feature(image_path_b), dtype=float)
    denominator = float(np.linalg.norm(feature_a) * np.linalg.norm(feature_b))
    if denominator == 0:
        return 0.0
    return round(float(np.dot(feature_a, feature_b) / denominator), 4)


def detect_frame_difference(before_path: str, after_path: str) -> dict[str, Any]:
    """Basic frame difference signal for Pi teammate experiments."""
    before = _load_rgb(before_path).resize((320, 240))
    after = _load_rgb(after_path).resize((320, 240))
    diff = ImageChops.difference(before, after)
    diff_array = np.asarray(diff)
    mean_diff = float(diff_array.mean())
    changed_pixels = int((diff_array.mean(axis=2) > 30).sum())
    total_pixels = diff_array.shape[0] * diff_array.shape[1]
    return {
        "mean_difference": round(mean_diff, 4),
        "changed_pixel_ratio": round(changed_pixels / total_pixels, 4),
        "object_changed": mean_diff > 8.0,
    }


def _get_clip_encoder():
    global _clip_encoder
    if _clip_encoder is None:
        from vision.clip.encoder import ClipEncoder

        config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["clip"]["inference"]
        weights = config.get("weights")
        weights_path = str(ROOT / weights) if weights else None
        _clip_encoder = ClipEncoder(
            model_name=config["model"],
            pretrained=config.get("pretrained", "openai"),
            weights_path=weights_path,
            device=config.get("device", "cpu"),
        )
    return _clip_encoder


def clip_encode(image_path: str) -> list[float]:
    """Encode an image using CLIP ViT-B/32 and return a 512-dimensional embedding."""
    return _get_clip_encoder().encode(image_path)


def clip_encode_pil(image: Image.Image) -> list[float]:
    """Encode a PIL Image using CLIP ViT-B/32 and return a 512-dimensional embedding."""
    return _get_clip_encoder().encode(image)


def clip_similarity(image_path_a: str, image_path_b: str) -> float:
    """Compare two images with CLIP cosine similarity for Enhanced Mode matching."""
    return _get_clip_encoder().similarity(image_path_a, image_path_b)


if __name__ == "__main__":
    print("GuardianRack vision placeholders. Import extract_feature, compare_images, or detect_frame_difference.")
