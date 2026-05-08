from __future__ import annotations

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageEnhance

from vision.config import get_config

HSV_BINS = (16, 16, 4)


def encode_with_tta(embedder, crop: Image.Image) -> list[float]:
    w, h = crop.size
    variants = [
        crop,
        crop.transpose(Image.FLIP_LEFT_RIGHT),
        crop.crop((int(w * 0.05), int(h * 0.05), int(w * 0.95), int(h * 0.95))),
        crop.crop((int(w * 0.10), int(h * 0.10), int(w * 0.90), int(h * 0.90))),
    ]
    embeddings = embedder.encode_batch(variants)
    avg = np.asarray(embeddings, dtype=np.float32).mean(axis=0)
    norm = float(np.linalg.norm(avg))
    if norm > 0:
        avg = avg / norm
    return avg.astype(np.float32).tolist()


def _normalize_embedding(embedding: list[float] | np.ndarray) -> np.ndarray:
    vector = np.asarray(embedding, dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    if norm > 0:
        vector = vector / norm
    return vector


def _clamp_ratio(value: float) -> float:
    return max(-0.45, min(0.45, float(value)))


def _translate_variant(image: Image.Image, x_ratio: float = 0.0, y_ratio: float = 0.0) -> Image.Image:
    width, height = image.size
    x_shift = int(round(width * _clamp_ratio(x_ratio)))
    y_shift = int(round(height * _clamp_ratio(y_ratio)))
    if x_shift == 0 and y_shift == 0:
        return image.copy()
    return image.transform(
        image.size,
        Image.AFFINE,
        (1, 0, -x_shift, 0, 1, -y_shift),
        resample=Image.BICUBIC,
        fillcolor="white",
    )


def _unique_variants(variants: list[tuple[str, Image.Image]]) -> list[tuple[str, Image.Image]]:
    seen: set[str] = set()
    unique: list[tuple[str, Image.Image]] = []
    for label, image in variants:
        if label in seen:
            continue
        seen.add(label)
        unique.append((label, image))
    return unique


def similarity_variants(image: Image.Image) -> list[tuple[str, Image.Image]]:
    config = get_config("matching", "variant_search", default={}) or {}
    if not bool(config.get("enabled", False)):
        return [("identity", image.copy())]

    variants: list[tuple[str, Image.Image]] = [("identity", image.copy())]

    for value in config.get("rotation_degrees", []):
        angle = float(value)
        variants.append((f"rot_{angle:+.0f}", image.rotate(angle, resample=Image.BICUBIC, expand=False, fillcolor="white")))

    for value in config.get("saturation_delta", []):
        delta = float(value)
        factor = max(0.0, 1.0 + delta)
        variants.append((f"sat_{delta:+.2f}", ImageEnhance.Color(image).enhance(factor)))

    for value in config.get("brightness_delta", []):
        delta = float(value)
        factor = max(0.0, 1.0 + delta)
        variants.append((f"bri_{delta:+.2f}", ImageEnhance.Brightness(image).enhance(factor)))

    for value in config.get("contrast_delta", []):
        delta = float(value)
        factor = max(0.0, 1.0 + delta)
        variants.append((f"con_{delta:+.2f}", ImageEnhance.Contrast(image).enhance(factor)))

    for value in config.get("translate_x_ratio", []):
        ratio = float(value)
        variants.append((f"tx_{ratio:+.2f}", _translate_variant(image, x_ratio=ratio)))

    for value in config.get("translate_y_ratio", []):
        ratio = float(value)
        variants.append((f"ty_{ratio:+.2f}", _translate_variant(image, y_ratio=ratio)))

    return _unique_variants(variants)


def variant_embeddings(embedder, crop: Image.Image) -> list[tuple[str, list[float], list[float]]]:
    variants = similarity_variants(crop)
    images = [variant for _, variant in variants]
    encoded = embedder.encode_batch(images)
    records: list[tuple[str, list[float], list[float]]] = []
    for (label, variant), embedding in zip(variants, encoded, strict=False):
        normalized = _normalize_embedding(embedding).astype(np.float32).tolist()
        records.append((label, normalized, hsv_histogram(variant)))
    return records


def hsv_histogram(image: Image.Image) -> list[float]:
    hsv = np.asarray(image.convert("HSV"), dtype=np.uint8)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    hb, sb, vb = HSV_BINS
    h_idx = np.minimum((h.astype(np.int32) * hb) // 256, hb - 1)
    s_idx = np.minimum((s.astype(np.int32) * sb) // 256, sb - 1)
    v_idx = np.minimum((v.astype(np.int32) * vb) // 256, vb - 1)
    flat = (h_idx * sb * vb) + (s_idx * vb) + v_idx
    hist = np.bincount(flat.ravel(), minlength=hb * sb * vb).astype(np.float32)
    total = hist.sum()
    if total > 0:
        hist /= total
    return hist.tolist()


def cosine_sim(emb_a: list[float], emb_b: list[float]) -> float:
    a = torch.tensor(emb_a)
    b = torch.tensor(emb_b)
    return round(float(F.cosine_similarity(a, b, dim=0)), 4)


def hist_cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b:
        return 0.0
    av = np.asarray(a, dtype=np.float32)
    bv = np.asarray(b, dtype=np.float32)
    na = float(np.linalg.norm(av))
    nb = float(np.linalg.norm(bv))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return round(float(np.dot(av, bv) / (na * nb)), 4)


def matching_config(backend: str) -> dict:
    return get_config("matching", backend, default={}) or {}


def matching_threshold(backend: str, override: float | None = None) -> float:
    if override is not None:
        return float(override)
    return float(matching_config(backend).get("threshold", 0.55))


def fused_match(
    backend: str,
    embedding_score: float,
    hist_score: float,
    threshold: float | None = None,
) -> tuple[float, bool, float]:
    config = matching_config(backend)
    actual_threshold = matching_threshold(backend, threshold)
    ambiguity_lo = float(config.get("ambiguity_lo", 0.45))
    ambiguity_hi = float(config.get("ambiguity_hi", 0.70))
    weight_embedding = float(config.get("fuse_weight_embedding", 0.7))
    weight_hist = float(config.get("fuse_weight_hist", 0.3))

    if embedding_score < ambiguity_lo:
        return embedding_score, False, actual_threshold
    if embedding_score >= ambiguity_hi:
        return embedding_score, embedding_score >= actual_threshold, actual_threshold
    fused = round(weight_embedding * embedding_score + weight_hist * hist_score, 4)
    return fused, fused >= actual_threshold, actual_threshold
