from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import boto3
from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.scene_pipeline import process_scene_frame


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic"}


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _parse_camera_zone(prefix: str, key: str) -> tuple[str, str | None]:
    normalized_prefix = prefix.strip("/")
    relative = key
    if normalized_prefix and key.startswith(normalized_prefix + "/"):
        relative = key[len(normalized_prefix) + 1 :]

    parts = [part for part in relative.split("/") if part]
    if not parts:
        return "default_camera", None

    camera_id = parts[0]
    zone = parts[1] if len(parts) >= 3 else None
    return camera_id, zone


def _is_supported_image(key: str) -> bool:
    return Path(key).suffix.lower() in IMAGE_SUFFIXES


def _s3_uri(bucket: str, key: str) -> str:
    return f"s3://{bucket}/{key}"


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

    client = boto3.client("s3")
    suffix = Path(key).suffix.lower() or ".jpg"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        client.download_file(bucket, key, str(tmp_path))
        result = process_scene_frame(
            db,
            camera_id=camera_id,
            image_path=str(tmp_path),
            image_url=s3_uri,
            zone=zone,
            timestamp=_utc(last_modified),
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
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def process_new_s3_frames(db: Session, *, bucket: str | None = None, prefix: str | None = None, max_keys: int = 100) -> dict[str, Any]:
    settings = get_settings()
    bucket_name = bucket or settings.scene_frame_bucket
    if not bucket_name:
        raise ValueError("SCENE_FRAME_BUCKET is required")

    prefix_value = (prefix or settings.scene_frame_prefix).strip("/")
    client = boto3.client("s3")
    paginator = client.get_paginator("list_objects_v2")

    processed: list[dict[str, Any]] = []
    skipped = 0
    seen = 0

    for page in paginator.paginate(Bucket=bucket_name, Prefix=f"{prefix_value}/" if prefix_value else "", PaginationConfig={"PageSize": max_keys}):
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
