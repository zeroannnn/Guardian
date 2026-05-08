"""S3 -> scene_pipeline glue.

Two callable shapes:
  - ``process_s3_object(db, bucket, key, ...)``: handle one S3 object. Used
    by the push path: S3 ObjectCreated -> EventBridge / SNS -> Lambda ->
    POST /api/scene/process-s3.
  - ``process_new_s3_frames(db, ...)``: list-and-drain a prefix. Used by the
    poller (``scripts/poll_s3_scene_frames.py``) and the on-demand
    /api/scene/poll-s3 endpoint.

Idempotency lives in the SceneFrameIngest table keyed by ``s3://bucket/key``.
A row marked ``processed`` short-circuits subsequent calls. ``failed`` rows
can be retried by deleting them or flipping status.

We do not download to /tmp here. The vision_adapter's ``_resolve_image_path``
already caches downloads under ``/tmp/guardianrack-vision/``, so all the
caller needs is a public URL. We construct it from (bucket, key) using
``storage.get_public_url`` for our own bucket, otherwise via the standard
virtual-hosted S3 URL form.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any

import boto3
from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.scene_pipeline import process_scene_frame
from app.storage import storage


logger = logging.getLogger("guardianrack.s3_scene_ingest")

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic"}


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _is_supported_image(key: str) -> bool:
    return Path(key).suffix.lower() in IMAGE_SUFFIXES


def _s3_uri(bucket: str, key: str) -> str:
    return f"s3://{bucket}/{key}"


def _parse_camera_zone(prefix: str, key: str) -> tuple[str, str | None]:
    """Pull camera_id + optional zone out of the S3 key path.

    Layout we expect (Pi PUTs to S3):
        {prefix}/{camera_id}/{filename}                    -> (camera_id, None)
        {prefix}/{camera_id}/{zone}/{filename}             -> (camera_id, zone)
        {prefix}/{camera_id}/{zone}/{...}/{filename}       -> (camera_id, zone)
    """
    normalized_prefix = prefix.strip("/")
    relative = key
    if normalized_prefix and key.startswith(normalized_prefix + "/"):
        relative = key[len(normalized_prefix) + 1 :]

    parts = [part for part in relative.split("/") if part]
    if not parts:
        return "default_camera", None

    camera_id = parts[0]
    # parts: [camera_id, ..., filename]. Zone is present iff there's a
    # directory between camera_id and the file.
    zone = parts[1] if len(parts) >= 3 else None
    return camera_id, zone


def _public_url_for(bucket: str, key: str) -> str:
    """Build the URL we hand to vision_adapter for download/cache.

    For our own bucket we go through ``storage.get_public_url`` so the
    CloudFront prefix (when configured) is honoured. For external buckets
    we fall back to the virtual-hosted S3 URL — vision_adapter's
    _resolve_image_path will then return it as-is (vision will likely 404
    unless that bucket is public, which is the caller's problem).
    """
    settings = get_settings()
    if bucket == "local":
        return key
    if bucket == settings.s3_bucket_name:
        return storage.get_public_url(key)
    return f"https://{bucket}.s3.{settings.aws_region}.amazonaws.com/{key.lstrip('/')}"


def process_s3_object(
    db: Session,
    *,
    bucket: str,
    key: str,
    last_modified: datetime | None = None,
    etag: str | None = None,
    camera_id: str | None = None,
    zone: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    s3_uri = _s3_uri(bucket, key)
    existing = db.get(models.SceneFrameIngest, s3_uri)
    if existing and existing.status == "processed":
        return {"s3_uri": s3_uri, "status": "skipped", "reason": "already_processed"}

    resolved_camera_id, resolved_zone = _parse_camera_zone(settings.scene_frame_prefix, key)
    camera_id = camera_id or resolved_camera_id
    zone = zone or resolved_zone

    image_url = _public_url_for(bucket, key)

    try:
        result = process_scene_frame(
            db,
            camera_id=camera_id,
            image_url=image_url,
            zone=zone,
            timestamp=_utc(last_modified),
            s3_uri=s3_uri,
        )

        record = existing or models.SceneFrameIngest(s3_uri=s3_uri, camera_id=camera_id)
        record.camera_id = camera_id
        record.zone = zone
        record.last_modified = _utc(last_modified)
        record.etag = etag
        record.status = "processed"
        record.error_message = None
        record.result_json = result
        record.processed_at = datetime.now(timezone.utc)
        db.merge(record)
        db.commit()
        return {"s3_uri": s3_uri, "status": "processed", "result": result}
    except Exception as exc:
        # Roll back any partial scene_pipeline writes from this object so the
        # ingest record commits cleanly on its own transaction.
        db.rollback()
        logger.exception("scene ingest failed for %s: %s", s3_uri, exc)
        record = existing or models.SceneFrameIngest(s3_uri=s3_uri, camera_id=camera_id)
        record.camera_id = camera_id
        record.zone = zone
        record.last_modified = _utc(last_modified)
        record.etag = etag
        record.status = "failed"
        record.error_message = str(exc)
        record.result_json = None
        record.processed_at = datetime.now(timezone.utc)
        db.merge(record)
        db.commit()
        raise


def process_new_s3_frames(
    db: Session,
    *,
    bucket: str | None = None,
    prefix: str | None = None,
    max_keys: int = 100,
) -> dict[str, Any]:
    settings = get_settings()
    bucket_name = bucket or settings.scene_frame_bucket
    if not bucket_name:
        raise ValueError("SCENE_FRAME_BUCKET (or scene_frame_bucket arg) is required")

    prefix_value = (prefix or settings.scene_frame_prefix).strip("/")
    client = boto3.client("s3", region_name=settings.aws_region)
    paginator = client.get_paginator("list_objects_v2")

    processed: list[dict[str, Any]] = []
    skipped = 0
    seen = 0

    list_prefix = f"{prefix_value}/" if prefix_value else ""
    pages = paginator.paginate(
        Bucket=bucket_name,
        Prefix=list_prefix,
        PaginationConfig={"PageSize": max_keys},
    )

    for page in pages:
        for obj in sorted(page.get("Contents", []), key=lambda item: item["LastModified"]):
            seen += 1
            key = obj["Key"]
            if not _is_supported_image(key):
                skipped += 1
                continue

            s3_uri = _s3_uri(bucket_name, key)
            existing = db.get(models.SceneFrameIngest, s3_uri)
            if existing and existing.status == "processed":
                skipped += 1
                continue

            processed.append(
                process_s3_object(
                    db,
                    bucket=bucket_name,
                    key=key,
                    last_modified=_utc(obj.get("LastModified")),
                    etag=str(obj.get("ETag", "")).strip('"') or None,
                )
            )

    return {
        "bucket": bucket_name,
        "prefix": prefix_value,
        "seen": seen,
        "processed_count": sum(1 for item in processed if item["status"] == "processed"),
        "skipped_count": skipped,
        "items": processed,
    }
