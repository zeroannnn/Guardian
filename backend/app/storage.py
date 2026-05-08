"""File upload storage abstraction.

Contract preserved across backends:
    async save_upload(file, prefix) -> public_url
    get_public_url(path) -> str
    get_local_path(public_url) -> Path | None    # for vision/service.py local reads
    presign_put(prefix, content_type) -> dict | None  # phone -> S3 direct PUT

Choose backend via ``USE_AWS=true``. CloudFront URL prefix optional via
``CLOUDFRONT_DOMAIN``. S3 puts objects with SSE-S3 default.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from io import BytesIO
import logging
from pathlib import Path
import re
import uuid

from fastapi import UploadFile
from PIL import Image, ImageOps

from app.config import get_settings


logger = logging.getLogger("guardianrack.storage")
settings = get_settings()


def _safe_prefix(prefix: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", prefix).strip("_") or "upload"


def _filename(file: UploadFile) -> str:
    suffix = Path(file.filename or "").suffix.lower() or ".jpg"
    return f"{uuid.uuid4().hex}{suffix}"


async def _read_normalized_upload(file: UploadFile) -> tuple[bytes, str]:
    body = await file.read()
    content_type = file.content_type or "application/octet-stream"

    if not content_type.startswith("image/"):
        return body, content_type

    try:
        with Image.open(BytesIO(body)) as image:
            normalized = ImageOps.exif_transpose(image).convert("RGB")
            output = BytesIO()
            normalized.save(output, format="JPEG", quality=92)
            return output.getvalue(), "image/jpeg"
    except Exception:
        logger.warning("image normalization skipped for %s", file.filename, exc_info=True)
        return body, content_type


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

    def presign_put(
        self,
        prefix: str,
        content_type: str,
        expires_in: int = 300,
    ) -> dict | None:
        """Mint a one-shot presigned URL for direct client-to-storage upload.

        Used to bypass the AWS Lambda Function URL 6 MiB request cap on phone
        photo uploads. Returns ``{put_url, object_key, public_url, expires_at}``
        or ``None`` when the backend doesn't support direct upload (LocalStorage
        — caller falls back to the multipart save_upload path).
        """
        return None

    def presign_get(self, public_url: str | None, expires_in: int = 900) -> str | None:
        """Convert a stored public URL into a browser-loadable URL.

        Default: passthrough (LocalStorage URLs are served by FastAPI's
        StaticFiles mount, no signing needed). S3Storage overrides this to
        mint a presigned GET URL since the bucket has BlockPublic* set.
        """
        return public_url


class LocalStorage(StorageBackend):
    def __init__(self) -> None:
        self.base_dir = settings.upload_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        prefix = _safe_prefix(prefix)
        body, content_type = await _read_normalized_upload(file)
        filename = f"{uuid.uuid4().hex}.jpg" if content_type == "image/jpeg" else _filename(file)
        target_dir = self.base_dir / prefix
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / filename
        target.write_bytes(body)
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
        import boto3 as sync_boto3  # presign is sync; aioboto3 has no presigner

        self.bucket = settings.s3_bucket_name
        self.region = settings.aws_region
        self.session = aioboto3.Session()
        self._sync_s3 = sync_boto3.client("s3", region_name=self.region)

    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        prefix = _safe_prefix(prefix)
        body, content_type = await _read_normalized_upload(file)
        suffix = ".jpg" if content_type == "image/jpeg" else (Path(file.filename or "").suffix.lower() or ".jpg")
        key = f"{prefix}/{uuid.uuid4().hex}{suffix}"
        async with self.session.client("s3", region_name=self.region) as s3:
            await s3.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=body,
                ContentType=content_type,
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

    def presign_get(self, public_url: str | None, expires_in: int = 900) -> str | None:
        """Mint a presigned GET URL so browsers can load private S3 objects.

        Bucket has BlockPublic* set so the unsigned virtual-hosted URL stored
        in the DB returns 403 to the browser. Each response from the backend
        rewrites image URLs into 15-min presigned GETs.
        """
        if not public_url:
            return public_url
        # Convert stored URL back to (bucket, key). Two formats land in the DB:
        #   1. https://<bucket>.s3.<region>.amazonaws.com/<key>
        #   2. https://<cloudfront-domain>/<key>
        from urllib.parse import urlparse

        parsed = urlparse(public_url)
        if not parsed.netloc:
            return public_url
        cf_domain = settings.cloudfront_domain or ""
        is_ours = (
            f"{self.bucket}.s3" in parsed.netloc
            or (cf_domain and parsed.netloc == cf_domain)
        )
        if not is_ours or not parsed.path:
            return public_url
        key = parsed.path.lstrip("/")
        try:
            return self._sync_s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=expires_in,
            )
        except Exception as exc:
            logger.warning("presign_get failed for %s: %s", public_url, exc)
            return public_url

    def presign_put(
        self,
        prefix: str,
        content_type: str,
        expires_in: int = 300,
    ) -> dict | None:
        prefix = _safe_prefix(prefix)
        suffix = ".jpg"
        if "/" in content_type:
            ext = content_type.split("/", 1)[1].lower()
            if ext in {"jpeg", "jpg"}:
                suffix = ".jpg"
            elif ext in {"png", "webp", "heic", "heif"}:
                suffix = f".{ext}"
        key = f"{prefix}/{uuid.uuid4().hex}{suffix}"
        url = self._sync_s3.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ContentType": content_type,
                "ServerSideEncryption": "AES256",
            },
            ExpiresIn=expires_in,
        )
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        logger.info("presigned PUT minted: s3://%s/%s (exp %ds)", self.bucket, key, expires_in)
        return {
            "put_url": url,
            "object_key": key,
            "public_url": self.get_public_url(key),
            "expires_at": expires_at.isoformat(),
            "content_type": content_type,
            "required_headers": {
                "Content-Type": content_type,
                "x-amz-server-side-encryption": "AES256",
            },
        }


def _build_storage() -> StorageBackend:
    if settings.use_aws:
        logger.info("storage: using S3Storage (USE_AWS=true)")
        return S3Storage()
    logger.info("storage: using LocalStorage")
    return LocalStorage()


storage = _build_storage()
