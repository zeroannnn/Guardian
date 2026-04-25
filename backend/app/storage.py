from __future__ import annotations

from pathlib import Path
import re
import uuid

from fastapi import UploadFile

from app.config import get_settings


class StorageBackend:
    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        raise NotImplementedError

    def get_public_url(self, path: str) -> str:
        raise NotImplementedError


class LocalStorage(StorageBackend):
    def __init__(self) -> None:
        self.base_dir = get_settings().upload_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        safe_prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", prefix).strip("_") or "upload"
        suffix = Path(file.filename or "").suffix.lower() or ".jpg"
        filename = f"{uuid.uuid4().hex}{suffix}"
        target_dir = self.base_dir / safe_prefix
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / filename
        target.write_bytes(await file.read())
        return self.get_public_url(f"{safe_prefix}/{filename}")

    def get_public_url(self, path: str) -> str:
        return f"/uploads/{path.lstrip('/')}"


# TODO: Replace LocalStorage with S3Storage in AWS deployments.
# S3Storage should keep this same save_upload/get_public_url contract and return
# CloudFront or pre-signed public URLs depending on the final access policy.
storage = LocalStorage()
