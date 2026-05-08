from __future__ import annotations

from datetime import datetime, timezone
import uuid

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def new_id() -> str:
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


JsonType = JSON().with_variant(JSONB, "postgresql")


class SessionModel(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String, default="created", index=True)
    user_name: Mapped[str | None] = mapped_column(String, nullable=True)
    email: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    phone_photo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    linked_umbrella_id: Mapped[str | None] = mapped_column(String, nullable=True)

    umbrellas: Mapped[list["Umbrella"]] = relationship(back_populates="session")
    missing_reports: Mapped[list["MissingReport"]] = relationship(back_populates="session")


class Umbrella(Base):
    __tablename__ = "umbrellas"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    status: Mapped[str] = mapped_column(String, default="registered", index=True)
    protection_mode: Mapped[str] = mapped_column(String, default="enhanced", index=True)
    evidence_sources: Mapped[list[str]] = mapped_column(JsonType, default=list)
    zone: Mapped[str | None] = mapped_column(String, nullable=True)
    owner_photo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    scene_crop_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    checkin_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    removed_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    features: Mapped[dict | None] = mapped_column(JsonType, nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column("metadata", JsonType, nullable=True)

    session: Mapped[SessionModel] = relationship(back_populates="umbrellas")
    events: Mapped[list["PiEvent"]] = relationship(back_populates="umbrella")
    missing_reports: Mapped[list["MissingReport"]] = relationship(back_populates="umbrella")


class PiEvent(Base):
    __tablename__ = "pi_events"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    event_id: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    node_id: Mapped[str] = mapped_column(String, index=True)
    event_type: Mapped[str] = mapped_column(String, index=True)
    umbrella_id: Mapped[str | None] = mapped_column(ForeignKey("umbrellas.id"), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id"), nullable=True, index=True)
    zone: Mapped[str | None] = mapped_column(String, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column("metadata", JsonType, nullable=True)

    umbrella: Mapped[Umbrella | None] = relationship(back_populates="events")


class SceneState(Base):
    """Per-camera tracking state, persisted across frames.

    The scene pipeline runs IoU-based association between successive frames
    and survives backend restarts via this row. ``state_json`` holds
    ``{"frame_number": int, "tracks": [...]}`` where each track has
    ``track_id, bbox, embedding, matched_umbrella_id, missing_count, ...``.
    """

    __tablename__ = "scene_states"

    camera_id: Mapped[str] = mapped_column(String, primary_key=True)
    zone: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, index=True)
    last_image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    state_json: Mapped[dict] = mapped_column("state", JsonType, default=dict)


class SceneFrameIngest(Base):
    """Idempotency record for a single S3 scene-frame object.

    Keyed by the full ``s3://bucket/key`` URI so re-deliveries from S3
    EventBridge / SQS / Lambda retries are no-ops. Status is one of
    ``processed`` or ``failed``; failed rows can be retried by deleting
    the row or flipping status.
    """

    __tablename__ = "scene_frame_ingests"

    s3_uri: Mapped[str] = mapped_column(Text, primary_key=True)
    camera_id: Mapped[str] = mapped_column(String, index=True)
    zone: Mapped[str | None] = mapped_column(String, nullable=True)
    last_modified: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    etag: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, default="processed", index=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[dict | None] = mapped_column("result", JsonType, nullable=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)


class MissingReport(Base):
    __tablename__ = "missing_reports"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    umbrella_id: Mapped[str] = mapped_column(ForeignKey("umbrellas.id"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String, default="open", index=True)

    umbrella: Mapped[Umbrella] = relationship(back_populates="missing_reports")
    session: Mapped[SessionModel] = relationship(back_populates="missing_reports")
