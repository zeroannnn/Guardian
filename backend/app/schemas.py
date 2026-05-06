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
