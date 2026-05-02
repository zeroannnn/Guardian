from __future__ import annotations

import re
import uuid
import logging
import aioboto3
from fastapi import UploadFile
from app.config import get_settings
from pathlib import Path


settings = get_settings()
logger = logging.getLogger("guardianrack.notifications.storage")


class StorageBackend:
    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        raise NotImplementedError
    def get_public_url(self, path: str) -> str:
        raise NotImplementedError



class LocalStorage(StorageBackend):
    def __init__(self) -> None:
        self.base_dir = get_settings().upload_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)



class S3Storage(StorageBackend):
    def __init__(self) -> None:
        self.bucket = os.getenv("AWS_S3_BUCKET", "your-bucket-name")
        self.region = settings.aws_region
        self.bucket = settings.s3_bucket_name
        self.session = aioboto3.Session()

    async def save_upload(self, file: UploadFile, prefix: str) -> str:
        safe_prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", prefix).strip("_") or "upload"
        suffix = Path(file.filename or "").suffix.lower() or ".jpg"
        s3_path = f"{safe_prefix}/{uuid.uuid4().hex}{suffix}"
        
        async with self.session.client("s3", region_name=self.region) as s3:
            content = await file.read()
            await s3.put_object(
                Bucket=self.bucket,
                Key=s3_path,
                Body=content,
                ContentType=file.content_type or "image/jpeg"
            )
        
        logger.info(f"檔案已上傳至 S3: {s3_path}")
        return self.get_public_url(s3_path)

    def get_public_url(self, path: str) -> str:     
        if settings.cloudfront_domain:
            return f"https://{settings.cloudfront_domain}/{path}"       #CloudFront url
        return f"https://{self.bucket}.s3.{self.region}.amazonaws.com/{path}"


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



def get_storage_backend() -> StorageBackend:
    if settings.use_aws:
        logger.info("檢測到 USE_AWS=True，啟用 S3 儲存後端")
        return S3Storage()
    logger.info("使用本地儲存後端")
    return LocalStorage()

storage = get_storage_backend()

# TODO: Replace LocalStorage with S3Storage in AWS deployments.
# S3Storage should keep this same save_upload/get_public_url contract and return
# CloudFront or pre-signed public URLs depending on the final access policy.

