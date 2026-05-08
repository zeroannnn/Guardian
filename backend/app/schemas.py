from __future__ import annotations

from pydantic import BaseModel, EmailStr, Field


class SessionCreate(BaseModel):
    user_name: str = Field(min_length=1, max_length=120)
    email: EmailStr


class PresignRequest(BaseModel):
    """POST /api/sessions/{id}/photo/presign body."""

    content_type: str = Field(
        default="image/jpeg",
        description="MIME type the phone will PUT. Mirrored back into the presigned URL.",
        max_length=80,
    )


class PhotoCommit(BaseModel):
    """PATCH /api/sessions/{id}/photo body."""

    object_key: str = Field(
        min_length=1,
        max_length=512,
        description="S3 object key returned from /photo/presign.",
    )


class SceneS3ProcessRequest(BaseModel):
    """POST /api/scene/process-s3 body. Used by the Lambda push path."""

    bucket: str = Field(min_length=1, max_length=255)
    key: str = Field(min_length=1, max_length=1024)
    camera_id: str | None = Field(default=None, max_length=128)
    zone: str | None = Field(default=None, max_length=128)
    timestamp: str | None = Field(
        default=None,
        description="ISO-8601 timestamp from the S3 event; falls back to S3 LastModified or now.",
    )


class SceneS3PollRequest(BaseModel):
    """POST /api/scene/poll-s3 body. Used by the on-demand drain path."""

    bucket: str | None = Field(default=None, max_length=255)
    prefix: str | None = Field(default=None, max_length=1024)
    max_keys: int = Field(default=100, ge=1, le=1000)


class SceneLocalProcessRequest(BaseModel):
    """POST /api/scene/process-local body. Local dev / demo only."""

    camera_id: str = Field(min_length=1, max_length=128)
    image_path: str = Field(min_length=1, max_length=2048)
    zone: str | None = Field(default=None, max_length=128)
    timestamp: str | None = Field(default=None)
