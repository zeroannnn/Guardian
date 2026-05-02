from __future__ import annotations

from datetime import datetime, timezone
import uuid

from sqlalchemy import DateTime, ForeignKey, String, Text, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship, DeclarativeBase

from app.database import Base


# 處理空字串
@event.listens_for(Base, "attribute_instrument", propagate=True)
def configure_listener(class_, key, inst):
    @event.listens_for(inst, "set", retval=True)
    def set_listener(target, value, oldvalue, initiator):
        if isinstance(value, str) and not value.strip():
            return None
        return value


def new_id() -> str:
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


JsonType = JSON().with_variant(JSONB, "postgresql")


class SessionModel(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)

    user_name: Mapped[str | None] = mapped_column(String, nullable=True) 
    email: Mapped[str | None] = mapped_column(String, index=True, nullable=True) 

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    status: Mapped[str] = mapped_column(String, default="created", index=True)
    phone_photo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    linked_umbrella_id: Mapped[str | None] = mapped_column(String, nullable=True)

    umbrellas: Mapped[list["Umbrella"]] = relationship(back_populates="session")
    missing_reports: Mapped[list["MissingReport"]] = relationship(back_populates="session")


class Umbrella(Base):
    __tablename__ = "umbrellas"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=new_id)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    status: Mapped[str] = mapped_column(String, default="registered", index=True)
    protection_mode: Mapped[str] = mapped_column(String, default="basic", index=True)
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
    node_id: Mapped[str] = mapped_column(String, index=True)
    event_type: Mapped[str] = mapped_column(String, index=True)
    umbrella_id: Mapped[str | None] = mapped_column(ForeignKey("umbrellas.id"), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("sessions.id"), nullable=True, index=True)
    zone: Mapped[str | None] = mapped_column(String, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column("metadata", JsonType, nullable=True)

    umbrella: Mapped[Umbrella | None] = relationship(back_populates="events")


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
