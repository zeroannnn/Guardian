"""File upload storage abstraction.

Contract preserved across backends:
    async save_upload(file, prefix) -> public_url
    get_public_url(path) -> str
    get_local_path(public_url) -> Path | None    # for vision/service.py local reads

Choose backend via ``USE_AWS=true``. CloudFront URL prefix optional via
``CLOUDFRONT_DOMAIN``. S3 puts objects with SSE-S3 default.
"""
from __future__ import annotations

import logging
from pathlib import Path
import re
import uuid

from fastapi import UploadFile

from app.config import get_settings


logger = logging.getLogger("guardianrack.storage")
settings = get_settings()


def _safe_prefix(prefix: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", prefix).strip("_") or "upload"


def _filename(file: UploadFile) -> str:
    suffix = Path(file.filename or "").suffix.lower() or ".jpg"
    return f"{uuid.uuid4().hex}{suffix}"


class StorageBackend:
    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        raise NotImplementedError

    def get_public_url(self, path: str) -> str:
        raise NotImplementedError

    def get_local_path(self, public_url: str) -> Path | None:
        """Translate a public URL back to a local path readable by vision/service.

        Returns None when the storage backend doesn't expose local files
        (e.g. S3 — caller should download the object instead).
        """
        return None


class LocalStorage(StorageBackend):
    def __init__(self) -> None:
        self.base_dir = settings.upload_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        prefix = _safe_prefix(prefix)
        filename = _filename(file)
        target_dir = self.base_dir / prefix
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / filename
        target.write_bytes(await file.read())
        return self.get_public_url(f"{prefix}/{filename}")

    def get_public_url(self, path: str) -> str:
        return f"/uploads/{path.lstrip('/')}"

    def get_local_path(self, public_url: str) -> Path | None:
        if not public_url.startswith("/uploads/"):
            return None
        rel = public_url[len("/uploads/"):]
        return self.base_dir / rel


class S3Storage(StorageBackend):
    """Upload to S3, return CloudFront URL when configured else virtual-hosted S3 URL."""

    def __init__(self) -> None:
        # Imported lazily so local dev doesn't need aioboto3 installed.
        import aioboto3

        self.bucket = settings.s3_bucket_name
        self.region = settings.aws_region
        self.session = aioboto3.Session()

    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        prefix = _safe_prefix(prefix)
        key = f"{prefix}/{_filename(file)}"
        body = await file.read()
        async with self.session.client("s3", region_name=self.region) as s3:
            await s3.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                ContentType=file.content_type or "image/jpeg",
            )
        logger.info("S3 upload complete: s3://%s/%s", self.bucket, key)
        return self.get_public_url(key)

    def get_public_url(self, path: str) -> str:
        if settings.cloudfront_domain:
            return f"https://{settings.cloudfront_domain}/{path.lstrip('/')}"
        return f"https://{self.bucket}.s3.{self.region}.amazonaws.com/{path.lstrip('/')}"

    def get_local_path(self, public_url: str) -> Path | None:
        # S3 objects aren't local — caller downloads bytes via vision_adapter.
        return None


def _build_storage() -> StorageBackend:
    if settings.use_aws:
        logger.info("storage: using S3Storage (USE_AWS=true)")
        return S3Storage()
    logger.info("storage: using LocalStorage")
    return LocalStorage()


storage = _build_storage()
