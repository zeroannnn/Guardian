from __future__ import annotations

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image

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
