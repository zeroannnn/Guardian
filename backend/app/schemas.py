from __future__ import annotations

from pydantic import BaseModel, EmailStr, Field


class SessionCreate(BaseModel):
    user_name: str = Field(min_length=1, max_length=120)
    email: EmailStr
