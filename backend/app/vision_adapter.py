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


class VisionNoDetection(VisionServiceError):
    """Raised when the vision service reports no umbrella detected (422).

    This is a user-fixable condition — the photo lacks a detectable umbrella —
    and the backend should surface it as 400 to the frontend with the original
    detail message so the user can retake the photo.
    """


def resolve_image_path(public_url: str) -> str:
    """Translate a backend public URL into a local filesystem path readable by vision/service.

    Vision service's ``image_path`` is a filesystem path. Three cases:

    1. LocalStorage public URLs (``/uploads/...``) → map to the absolute path
       under ``settings.upload_dir``. No download needed.
    2. S3/CloudFront URLs we control → download via boto3 to ``/tmp`` and
       return the /tmp path. Single-VM deploy: backend + vision share /tmp.
       Multi-tier deploy: this still works because backend Lambda has /tmp
       (512 MB) and the vision EC2 reads via the same backend mediation.
    3. Unrecognised URLs → return as-is (legacy behaviour, vision will 404
       which surfaces a clear error).
    """
    import os
    from urllib.parse import urlparse

    local = storage.get_local_path(public_url)
    if local is not None:
        return str(local)

    parsed = urlparse(public_url)
    bucket = settings.s3_bucket_name
    cloudfront_domain = settings.cloudfront_domain or ""
    is_our_s3 = (
        f"{bucket}.s3" in (parsed.netloc or "")
        or (cloudfront_domain and parsed.netloc == cloudfront_domain)
    )
    if is_our_s3 and parsed.path:
        key = parsed.path.lstrip("/")
        suffix = os.path.splitext(key)[1] or ".jpg"
        cache_dir = "/tmp/guardianrack-vision"
        os.makedirs(cache_dir, exist_ok=True)
        # Use the S3 key as the cache filename so repeat fetches are free.
        local_path = os.path.join(cache_dir, key.replace("/", "_"))
        if not os.path.exists(local_path) or os.path.getsize(local_path) == 0:
            try:
                import boto3

                s3 = boto3.client("s3", region_name=settings.aws_region)
                s3.download_file(bucket, key, local_path)
                logger.info("downloaded s3://%s/%s -> %s (%d bytes)", bucket, key, local_path, os.path.getsize(local_path))
            except Exception as exc:
                logger.exception("failed to download s3://%s/%s: %s", bucket, key, exc)
                # fall through to original URL; vision will return a clear 404
                return public_url
        return local_path
    return public_url


def _vision_detail(resp: httpx.Response) -> str:
    """Best-effort extraction of FastAPI's `detail` string for error reporting."""
    try:
        body = resp.json()
        if isinstance(body, dict) and isinstance(body.get("detail"), str):
            return body["detail"]
    except ValueError:
        pass
    return resp.text or f"HTTP {resp.status_code}"


def _auth_headers() -> dict[str, str]:
    """X-API-Key header sent to the AWS-hosted vision service when configured.

    Local dev: leave VISION_API_KEY unset — the vision service skips the check.
    Cloud (EC2): both backend Lambda env and EC2 systemd unit set the same value.
    """
    import os

    api_key = os.environ.get("VISION_API_KEY", "").strip()
    if not api_key:
        return {}
    return {"X-API-Key": api_key}


def register_phone_photo(owner_photo_url: str) -> dict[str, Any]:
    """POST /vision/register. Returns the body verbatim plus convenience fields.

    Response shape (see vision/api_models.py:RegisterResponse):
        {success, embedding, hsv_histogram, detection, used_fallback,
         latency_ms, model_version}

    Raises ``VisionNoDetection`` on 422 (user retakes photo);
    ``VisionServiceError`` on any other failure (service unreachable etc.).
    """
    image_path = resolve_image_path(owner_photo_url)
    try:
        resp = httpx.post(
            f"{settings.vision_service_url}/vision/register",
            json={"image_path": image_path},
            headers=_auth_headers(),
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        logger.exception("vision/register transport error for %s: %s", owner_photo_url, exc)
        raise VisionServiceError(f"vision/register failed: {exc}") from exc

    if resp.status_code == 422:
        detail = _vision_detail(resp)
        logger.info("vision/register no-detection for %s: %s", owner_photo_url, detail)
        raise VisionNoDetection(detail)
    if resp.status_code >= 400:
        detail = _vision_detail(resp)
        logger.exception("vision/register HTTP %s for %s: %s", resp.status_code, owner_photo_url, detail)
        raise VisionServiceError(f"vision/register failed (HTTP {resp.status_code}): {detail}")

    body = resp.json()
    if not body.get("success"):
        raise VisionServiceError(f"vision/register returned success=false: {body}")
    return body


def identify_pi_scene(
    scene_crop_url: str,
    gallery: dict[str, list[float]],
    threshold: float | None = None,
    gallery_features: dict[str, dict[str, list[float]]] | None = None,
) -> dict[str, Any]:
    """POST /vision/identify. Returns the *top* match summary plus full payload.

    Plan A item 3: when ``gallery_features`` is provided (mapping id → richer
    {embedding, hsv_histogram} dict), the vision service applies the HSV
    secondary cue in the CLIP ambiguity band.

    Returned dict here:
        {is_match, best_match_score, best_match_id, secondary_score,
         num_detected, matches, raw}
    """
    image_path = resolve_image_path(scene_crop_url)
    payload: dict[str, Any] = {
        "image_path": image_path,
        "gallery": gallery,
    }
    actual_threshold = threshold if threshold is not None else settings.vision_match_threshold
    if actual_threshold is not None:
        payload["threshold"] = actual_threshold
    if gallery_features:
        payload["gallery_features"] = gallery_features
    try:
        resp = httpx.post(
            f"{settings.vision_service_url}/vision/identify",
            json=payload,
            headers=_auth_headers(),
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
            "secondary_score": 0.0,
            "num_detected": body.get("num_detected", 0),
            "threshold": body.get("threshold"),
            "matches": [],
            "raw": body,
        }

    top = max(matches, key=lambda m: m.get("best_match_score", 0.0))
    raw_top_score = 0.0
    all_matches = top.get("all_matches") or []
    if all_matches:
        raw_top_score = max(float(match.get("score", 0.0)) for match in all_matches)
    return {
        "is_match": bool(top.get("is_match", False)),
        "best_match_score": raw_top_score,
        "best_match_id": top.get("best_match_id"),
        "secondary_score": float(top.get("secondary_score", 0.0)),
        "best_variant_label": top.get("best_variant_label"),
        "num_detected": body.get("num_detected", 0),
        "threshold": body.get("threshold"),
        "matches": matches,
        "raw": body,
    }
