from __future__ import annotations

from datetime import datetime, time, timezone
import json
import logging

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import Session

#AWS SES
import boto3
from botocore.exceptions import ClientError

from app import models
from app import schemas
from app.vision_service import notify_pi_to_start_scan
from app.config import get_settings
from app.database import Base, engine, get_db
from app.storage import storage
from app.vision_adapter import build_features


settings = get_settings()
app = FastAPI(title=settings.app_name, version="0.1.0")


logging.basicConfig(
    level=logging.INFO, 
    format="%(asctime)s - [%(name)s] - %(levelname)s - %(message)s"
)
root_logger = logging.getLogger("guardianrack")
root_logger.setLevel(logging.INFO)

logger = logging.getLogger("guardianrack.notifications.main")


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

settings.upload_dir.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=settings.upload_dir), name="uploads")


@app.on_event("startup")
def on_startup() -> None:
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Small helpers. Keeping them in main.py makes the MVP easier to follow.
# ---------------------------------------------------------------------------


def get_session_or_404(db: Session, session_id: str) -> models.SessionModel:
    session = db.get(models.SessionModel, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


def get_umbrella_or_404(db: Session, umbrella_id: str) -> models.Umbrella:
    umbrella = db.get(models.Umbrella, umbrella_id)
    if not umbrella:
        raise HTTPException(status_code=404, detail="Umbrella not found")
    return umbrella


def parse_timestamp(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid timestamp") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_metadata(value: str | None) -> dict | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="metadata must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="metadata must be a JSON object")
    return parsed


def event_to_dict(event: models.PiEvent) -> dict:
    return {
        "id": event.id,
        "node_id": event.node_id,
        "event_type": event.event_type,
        "umbrella_id": event.umbrella_id,
        "session_id": event.session_id,
        "zone": event.zone,
        "timestamp": event.timestamp,
        "image_url": event.image_url,
        "metadata": event.metadata_json,
    }


def umbrella_to_dict(umbrella: models.Umbrella, recent_events: list[models.PiEvent] | None = None) -> dict:
    return {
        "id": umbrella.id,
        "session_id": umbrella.session_id,
        "status": umbrella.status,
        "protection_mode": umbrella.protection_mode,
        "evidence_sources": umbrella.evidence_sources or [],
        "zone": umbrella.zone,
        "owner_photo_url": umbrella.owner_photo_url,
        "scene_crop_url": umbrella.scene_crop_url,
        "checkin_time": umbrella.checkin_time,
        "removed_time": umbrella.removed_time,
        "last_seen_time": umbrella.last_seen_time,
        "features": umbrella.features,
        "metadata": umbrella.metadata_json,
        "recent_events": [event_to_dict(event) for event in recent_events or []],
    }


def report_to_dict(report: models.MissingReport) -> dict:
    return {
        "id": report.id,
        "umbrella_id": report.umbrella_id,
        "session_id": report.session_id,
        "created_at": report.created_at,
        "note": report.note,
        "status": report.status,
    }


def find_event_umbrella(db: Session, umbrella_id: str | None, session_id: str | None) -> models.Umbrella | None:
    if umbrella_id:
        return get_umbrella_or_404(db, umbrella_id)
    if session_id:
        session = get_session_or_404(db, session_id)
        if session.linked_umbrella_id:
            return db.get(models.Umbrella, session.linked_umbrella_id)
    
    return None


def sync_pi_evidence(umbrella: models.Umbrella, scene_crop_url: str | None, zone: str | None, timestamp: datetime) -> None:
    if scene_crop_url:
        umbrella.scene_crop_url = scene_crop_url
    if zone:
        umbrella.zone = zone
    umbrella.status = "visible"
    umbrella.last_seen_time = timestamp
    umbrella.protection_mode = "enhanced" if umbrella.owner_photo_url else "basic"
    umbrella.evidence_sources = ["phone_photo", "pi_camera"] if umbrella.owner_photo_url else ["pi_camera"]
    umbrella.features = build_features(umbrella.owner_photo_url, umbrella.scene_crop_url)

    if umbrella.features and "phone_pi_similarity" in umbrella.features:
        umbrella.features["phone_pi_similarity"]   
        metadata = dict(umbrella.metadata_json or {}) 
        metadata["similarity"] = umbrella.features["phone_pi_similarity"]
        umbrella.metadata_json = metadata



def notify_umbrella_removed(db: Session, umbrella_id: str) -> None:
    session = db.query(models.SessionModel).filter(
        models.SessionModel.linked_umbrella_id == umbrella_id,
        models.SessionModel.status == "umbrella_registered"
    ).order_by(models.SessionModel.created_at.desc()).first()

    if not session or not session.email:
        logger.warning(f"No user email found for umbrella {umbrella_id}, skipping notification.")
        return

    subject = "【Umbrella System】Your Umbrella has been Picked Up"
    body = (
        f"Hello {session.user_name},\n\n"
        f"Your umbrella (ID: {umbrella_id}) was recently removed from the rack. "
        "If this was you, no further action is needed.\n\n"
        "If you did NOT perform this action, please report it as missing immediately through the app."
    )

    if settings.use_aws:
        send_email_via_ses(session.email, subject, body)
    else:
        logger.info(f"[Mock Email] To: {session.email} | Subject: {subject}")



def send_email_via_ses(recipient: str, subject: str, body_text: str):   #Notice: Sandbox limit
    client = boto3.client('ses', region_name=settings.AWS_REGION)

    try:
        response = client.send_email(
            Destination={'ToAddresses': [recipient]},
            Message={
                'Body': {
                    'Text': {'Charset': "UTF-8", 'Data': body_text},
                },
                'Subject': {'Charset': "UTF-8", 'Data': subject},
            },
            Source=settings.SES_SENDER_EMAIL, 
        )
    except ClientError as e:
        logger.error(f"AWS SES Error: {e.response['Error']['Message']}")
    else:
        logger.info(f"Email sent! Message ID: {response['MessageId']}")


def count(db: Session, stmt) -> int:
    return int(db.scalar(stmt) or 0)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


@app.post("/api/sessions")
def create_session(data: schemas.SessionCreate, db: Session = Depends(get_db)) -> dict:
    session = models.SessionModel(
        user_name=data.user_name,
        email=data.email,
        status="created")
    
    db.add(session)
    db.commit()
    db.refresh(session)

    return {
        "id": session.id,
        "user_name": session.user_name,
        "email": session.email,
        "created_at": session.created_at,
        "expires_at": session.expires_at,
        "status": session.status,
        "phone_photo_url": session.phone_photo_url,
        "linked_umbrella_id": session.linked_umbrella_id,
        "checkin_url": "/checkin",
        "status_url": None,
        "linked_umbrella": None,
    }


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str, db: Session = Depends(get_db)) -> dict:
    session = get_session_or_404(db, session_id)
    umbrella = db.get(models.Umbrella, session.linked_umbrella_id) if session.linked_umbrella_id else None

    return {
        "id": session.id,
        "created_at": session.created_at,
        "expires_at": session.expires_at,
        "status": session.status,
        "phone_photo_url": session.phone_photo_url,
        "linked_umbrella_id": session.linked_umbrella_id,
        "checkin_url": "/checkin",
        "status_url": f"/umbrella/{umbrella.id}" if umbrella else None,
        "linked_umbrella": umbrella_to_dict(umbrella) if umbrella else None,
    }


@app.post("/api/sessions/{session_id}/photo")
async def upload_session_photo(
    session_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict:
    session = get_session_or_404(db, session_id)
    session.phone_photo_url = await storage.save_upload(file, "phone_photos")
    session.status = "photo_uploaded"
    db.commit()
    db.refresh(session)

    return {
        "session_id": session.id,
        "phone_photo_url": session.phone_photo_url,
        "status": session.status,
    }


@app.post("/api/sessions/{session_id}/register")
def register_umbrella(session_id: str, db: Session = Depends(get_db)) -> dict:
    session = get_session_or_404(db, session_id)

    if session.linked_umbrella_id:
        umbrella = get_umbrella_or_404(db, session.linked_umbrella_id)
    else:
        has_phone_photo = bool(session.phone_photo_url)
        umbrella = models.Umbrella(
            session_id=session.id,
            status="registered",
            protection_mode="enhanced" if has_phone_photo else "basic",
            evidence_sources=["phone_photo"] if has_phone_photo else [],
            owner_photo_url=session.phone_photo_url,
        )
        db.add(umbrella)
        db.flush()
        session.status = "waiting_for_pi_detection"
        session.linked_umbrella_id = umbrella.id
        db.commit()
        db.refresh(umbrella)

        
        notify_pi_to_scan_success = notify_pi_to_start_scan(None, session.id)
        if not notify_pi_to_scan_success:
            logger.error(f"Failed to notify Pi for session {session_id}")
            raise HTTPException(status_code=503, detail="Communication with Pi failed")
        

    return {
        "umbrella_id": umbrella.id,
        "protection_mode": umbrella.protection_mode,
        "message": "Now place your umbrella in the monitored area.",
    }


# ---------------------------------------------------------------------------
# Umbrellas
# ---------------------------------------------------------------------------


@app.get("/api/umbrellas/{umbrella_id}")
def get_umbrella(umbrella_id: str, db: Session = Depends(get_db)) -> dict:
    umbrella = get_umbrella_or_404(db, umbrella_id)
    events = db.scalars(
        select(models.PiEvent)
        .where(models.PiEvent.umbrella_id == umbrella_id)
        .order_by(models.PiEvent.timestamp.desc())
        .limit(10)
    ).all()
    return umbrella_to_dict(umbrella, list(events))


@app.post("/api/umbrellas/{umbrella_id}/report-missing")
async def report_missing(umbrella_id: str, db: Session = Depends(get_db)) -> dict:
    umbrella = get_umbrella_or_404(db, umbrella_id)
    umbrella.status = "reported_missing"
    report = models.MissingReport(
        umbrella_id=umbrella.id,
        session_id=umbrella.session_id,
        note="Reported from owner status page",
        status="open",
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return report_to_dict(report)


@app.post("/api/umbrellas/{umbrella_id}/close")
def close_umbrella(umbrella_id: str, db: Session = Depends(get_db)) -> dict:
    umbrella = get_umbrella_or_404(db, umbrella_id)
    umbrella.status = "closed"
    session = db.get(models.SessionModel, umbrella.session_id)
    if session:
        session.status = "closed"
    db.commit()
    db.refresh(umbrella)
    return umbrella_to_dict(umbrella)


# ---------------------------------------------------------------------------
# Pi events
# ---------------------------------------------------------------------------


@app.post("/api/pi/events")
async def post_pi_event(
    node_id: str = Form(...),
    event_type: str = Form(...),
    umbrella_id: str | None = Form(None),
    session_id: str | None = Form(None),
    zone: str | None = Form(None),
    timestamp: str | None = Form(None),
    metadata: str | None = Form(None),
    image: UploadFile | None = File(None),
    db: Session = Depends(get_db),
) -> dict:
    event_timestamp = parse_timestamp(timestamp)
    event_metadata = parse_metadata(metadata)
    image_url = await storage.save_upload(image, "pi_events") if image else None
    umbrella = find_event_umbrella(db, umbrella_id, session_id)

    event = models.PiEvent(
        node_id=node_id,
        event_type=event_type,
        umbrella_id=umbrella.id if umbrella else umbrella_id,
        session_id=session_id or (umbrella.session_id if umbrella else None),
        zone=zone,
        timestamp=event_timestamp,
        image_url=image_url,
        metadata_json=event_metadata,
    )
    db.add(event)

    message = "Event saved."
    if event_type == "object_added":
        if umbrella and image_url:
            sync_pi_evidence(umbrella, image_url, zone, event_timestamp)
            session = db.get(models.SessionModel, umbrella.session_id)
            if session:
                if umbrella.owner_photo_url: #Enhanced
                    similarity = umbrella.features["phone_pi_similarity"]
                    if similarity >= 0.5:
                        session.status = "umbrella_registered"
                        message = f"AI verification success (Enhanced mode, Similarity: {similarity:.2f})."
                    else:
                        event.umbrella_id = None
                        umbrella = None 
                        message = "AI verification failed. Similarity too low. Please re-position your umbrella."
                else: #Basic
                    session.status = "umbrella_registered"
                    message = "Registered successfully (Basic mode, no photo comparison)."
        elif umbrella:  #有umbrella 但pi沒有回傳照片
            message = f"Pi did not return a photo. umbrella_id {umbrella.id}"
            event.umbrella_id = None
            umbrella = None
        else:
            message = "Passive object_added event saved."
    elif event_type == "object_removed":
        if umbrella:
            umbrella.status = "removed"
            umbrella.removed_time = event_timestamp
            umbrella.last_seen_time = event_timestamp
            notify_umbrella_removed(db, umbrella.id)
            message = "Umbrella marked removed."
        else:
            message = "Unclaimed pickup event saved."
    elif event_type == "umbrella_exit":
        message = "Exit evidence event saved."
    elif event_type == "heartbeat":
        message = f"Heartbeat received from {node_id}."
    else:
        raise HTTPException(status_code=400, detail="Unsupported event_type")

    db.commit()
    db.refresh(event)
    if umbrella:
        db.refresh(umbrella)

    return {
        "event_id": event.id,
        "affected_umbrella": umbrella_to_dict(umbrella) if umbrella else None,
        "message": message,
    }


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@app.get("/api/dashboard/summary")
def dashboard_summary(db: Session = Depends(get_db)) -> dict:
    today_start = datetime.combine(datetime.now(timezone.utc).date(), time.min, tzinfo=timezone.utc)
    return {
        "total_umbrellas": count(db, select(func.count(models.Umbrella.id))),
        "protected_umbrellas": count(
            db,
            select(func.count(models.Umbrella.id)).where(models.Umbrella.status.in_(["registered", "visible", "removed"])),
        ),
        "visible_umbrellas": count(db, select(func.count(models.Umbrella.id)).where(models.Umbrella.status == "visible")),
        "removed_umbrellas": count(db, select(func.count(models.Umbrella.id)).where(models.Umbrella.status == "removed")),
        "missing_reports": count(db, select(func.count(models.MissingReport.id)).where(models.MissingReport.status == "open")),
        "pi_events_today": count(db, select(func.count(models.PiEvent.id)).where(models.PiEvent.timestamp >= today_start)),
        "basic_mode_count": count(db, select(func.count(models.Umbrella.id)).where(models.Umbrella.protection_mode == "basic")),
        "enhanced_mode_count": count(db, select(func.count(models.Umbrella.id)).where(models.Umbrella.protection_mode == "enhanced")),
    }


@app.get("/api/dashboard/events")
def dashboard_events(limit: int = 30, db: Session = Depends(get_db)) -> list[dict]:
    events = db.scalars(select(models.PiEvent).order_by(models.PiEvent.timestamp.desc()).limit(limit)).all()
    return [event_to_dict(event) for event in events]


@app.get("/api/dashboard/umbrellas")
def dashboard_umbrellas(limit: int = 30, db: Session = Depends(get_db)) -> list[dict]:
    umbrellas = db.scalars(select(models.Umbrella).order_by(models.Umbrella.checkin_time.desc()).limit(limit)).all()
    return [umbrella_to_dict(umbrella) for umbrella in umbrellas]

