"""HTTP client for the vision/service.py FastAPI service.

Backend never imports torch/ultralytics. All ML work lives behind the vision
service contract defined in ``vision/api_models.py``. Two purpose-aligned
entry points:

- ``register_phone_photo(owner_photo_url)``: at session register-time, get
  the user's umbrella CLIP embedding for the gallery.
- ``identify_pi_scene(scene_url, gallery, threshold)``: at object_added Pi
  event-time, score Pi camera crops against the registered gallery.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings
from app.storage import storage


logger = logging.getLogger("guardianrack.vision_adapter")
settings = get_settings()


class VisionServiceError(RuntimeError):
    """Raised when the vision service returns a non-2xx or otherwise misbehaves."""


def _resolve_image_path(public_url: str) -> str:
    """Translate a backend public URL into something vision/service can read.

    Vision service's request schema (vision/api_models.py) uses ``image_path``
    which the service treats as a filesystem path. For LocalStorage uploads we
    map ``/uploads/<rel>`` back to the absolute path. For S3/CloudFront URLs we
    pass them through and let the vision service fetch (the service should
    grow that capability — for now S3 will fail loudly until Phase 4 adds the
    download step in the Lambda layer).
    """
    local = storage.get_local_path(public_url)
    if local is not None:
        return str(local)
    return public_url


def register_phone_photo(owner_photo_url: str) -> dict[str, Any]:
    """POST /vision/register. Returns the body verbatim plus convenience fields.

    Response shape (see vision/api_models.py:RegisterResponse):
        {success, embedding, detection, used_fallback, latency_ms, model_version}
    """
    image_path = _resolve_image_path(owner_photo_url)
    try:
        resp = httpx.post(
            f"{settings.vision_service_url}/vision/register",
            json={"image_path": image_path},
            timeout=30.0,
        )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.exception("vision/register failed for %s: %s", owner_photo_url, exc)
        raise VisionServiceError(f"vision/register failed: {exc}") from exc

    body = resp.json()
    if not body.get("success"):
        raise VisionServiceError(f"vision/register returned success=false: {body}")
    return body


def identify_pi_scene(
    scene_crop_url: str,
    gallery: dict[str, list[float]],
    threshold: float | None = None,
) -> dict[str, Any]:
    """POST /vision/identify. Returns the *top* match summary plus full payload.

    Response shape (see vision/api_models.py:IdentifyResponse):
        {success, num_detected, threshold, matches[], latency_ms, model_version}

    Returned dict here:
        {is_match, best_match_score, best_match_id, num_detected, matches, raw}
    """
    image_path = _resolve_image_path(scene_crop_url)
    payload = {
        "image_path": image_path,
        "gallery": gallery,
        "threshold": threshold if threshold is not None else settings.vision_match_threshold,
    }
    try:
        resp = httpx.post(
            f"{settings.vision_service_url}/vision/identify",
            json=payload,
            timeout=30.0,
        )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        logger.exception("vision/identify failed for %s: %s", scene_crop_url, exc)
        raise VisionServiceError(f"vision/identify failed: {exc}") from exc

    body = resp.json()
    matches = body.get("matches") or []
    if not matches:
        return {
            "is_match": False,
            "best_match_score": 0.0,
            "best_match_id": None,
            "num_detected": body.get("num_detected", 0),
            "matches": [],
            "raw": body,
        }

    top = max(matches, key=lambda m: m.get("best_match_score", 0.0))
    return {
        "is_match": bool(top.get("is_match", False)),
        "best_match_score": float(top.get("best_match_score", 0.0)),
        "best_match_id": top.get("best_match_id"),
        "num_detected": body.get("num_detected", 0),
        "matches": matches,
        "raw": body,
    }
