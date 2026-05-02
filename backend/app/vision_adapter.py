from __future__ import annotations

from hashlib import sha256


def _mock_feature(seed: str) -> list[float]:
    digest = sha256(seed.encode("utf-8")).digest()
    return [round(byte / 255, 4) for byte in digest[:8]]


def build_features(owner_photo_url: str | None, scene_crop_url: str | None) -> dict:
    features: dict = {}
    if owner_photo_url:
        features["phone_feature"] = _mock_feature(owner_photo_url)
    if scene_crop_url:
        features["pi_feature"] = _mock_feature(scene_crop_url)
    if owner_photo_url and scene_crop_url:
        phone = features["phone_feature"]
        pi = features["pi_feature"]
        distance = sum(abs(a - b) for a, b in zip(phone, pi)) / len(phone)
        features["phone_pi_similarity"] = round(max(0.0, 1.0 - distance), 4)
    return features
