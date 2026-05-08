from __future__ import annotations

from datetime import datetime, time, timezone
import json
import logging

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models, schemas
from app.config import get_settings
from app.database import Base, engine, get_db
from app.mqtt_publisher import publish_capture
from app.notifications import notify_umbrella_removed
from app.preview_images import save_annotated_preview
from app.s3_scene_ingest import process_new_s3_frames, process_s3_object
from app.scene_pipeline import reset_scene_state
from app.storage import storage
from app.vision_adapter import (
    VisionNoDetection,
    VisionServiceError,
    identify_pi_scene,
    register_phone_photo,
    resolve_image_path,
)


settings = get_settings()
app = FastAPI(title=settings.app_name, version="0.2.0")
logger = logging.getLogger("guardianrack.main")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

settings.upload_dir.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=settings.upload_dir), name="uploads")


# DDL is idempotent (CREATE TABLE IF NOT EXISTS) and runs once at module import.
# We do NOT use @app.on_event("startup") because:
#   1. it's deprecated in FastAPI 0.110+
#   2. on AWS Lambda + Mangum(lifespan="off") it never fires
#   3. parallel cold-starts would race on first deploy; Postgres serializes via
#      implicit DDL locks so the race is harmless but logs `relation already
#      exists` warnings — module-import scope side-steps that.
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
        "event_id": event.event_id,
        "node_id": event.node_id,
        "event_type": event.event_type,
        "umbrella_id": event.umbrella_id,
        "session_id": event.session_id,
        "zone": event.zone,
        "timestamp": event.timestamp,
        # Browser needs a presigned GET URL for S3 since the bucket is
        # BlockPublic*. presign_get is a passthrough for LocalStorage.
        "image_url": storage.presign_get(event.image_url),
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
        "owner_photo_url": storage.presign_get(umbrella.owner_photo_url),
        "scene_crop_url": storage.presign_get(umbrella.scene_crop_url),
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


def session_to_dict(session: models.SessionModel, umbrella: models.Umbrella | None = None) -> dict:
    return {
        "id": session.id,
        "created_at": session.created_at,
        "expires_at": session.expires_at,
        "status": session.status,
        "user_name": session.user_name,
        "email": session.email,
        "phone_photo_url": storage.presign_get(session.phone_photo_url),
        "linked_umbrella_id": session.linked_umbrella_id,
        "checkin_url": "/checkin",
        "status_url": f"/umbrella/{umbrella.id}" if umbrella else None,
        "linked_umbrella": umbrella_to_dict(umbrella) if umbrella else None,
    }


def assert_owner(umbrella: models.Umbrella, claimed_session_id: str | None) -> None:
    """Reject the request if the caller doesn't own this umbrella.

    Hackathon-grade access control: the session_id returned by /api/sessions
    is the bearer credential, sent back as the ``X-Session-Id`` header on
    owner-only actions. Anyone with the umbrella_id alone (random visitor,
    /dashboard operator) gets 403.
    """
    if not claimed_session_id:
        raise HTTPException(
            status_code=403,
            detail="Owner action: include X-Session-Id header from your /checkin session.",
        )
    if claimed_session_id != umbrella.session_id:
        raise HTTPException(status_code=403, detail="Session does not own this umbrella.")


def find_event_umbrella(db: Session, umbrella_id: str | None, session_id: str | None) -> models.Umbrella | None:
    if umbrella_id:
        return get_umbrella_or_404(db, umbrella_id)
    if session_id:
        session = get_session_or_404(db, session_id)
        if session.linked_umbrella_id:
            return db.get(models.Umbrella, session.linked_umbrella_id)
    return None


def sync_pi_evidence(umbrella: models.Umbrella, scene_crop_url: str | None, zone: str | None, timestamp: datetime) -> None:
    """Update umbrella row with the latest Pi camera evidence.

    No vision inference here — that's done explicitly in the object_added
    branch. v1.5: protection_mode is always 'enhanced'; evidence_sources
    grows from ['phone_photo'] to ['phone_photo','pi_camera'] when Pi sees it.
    """
    if scene_crop_url:
        umbrella.scene_crop_url = scene_crop_url
    if zone:
        umbrella.zone = zone
    umbrella.status = "visible"
    umbrella.last_seen_time = timestamp
    umbrella.protection_mode = "enhanced"
    sources = list(umbrella.evidence_sources or [])
    if "phone_photo" not in sources and umbrella.owner_photo_url:
        sources.append("phone_photo")
    if "pi_camera" not in sources:
        sources.append("pi_camera")
    umbrella.evidence_sources = sources


def _save_owner_detection_preview(owner_photo_url: str, detection: dict | None) -> str | None:
    if not detection or not detection.get("found") or not detection.get("bbox"):
        return None
    image_path = resolve_image_path(owner_photo_url)
    return save_annotated_preview(
        image_path,
        [list(detection["bbox"])],
        prefix="owner_box",
        labels=["owner umbrella"],
    )


def _save_scene_detection_preview(scene_url: str, matches: list[dict]) -> str | None:
    if not matches:
        return None
    image_path = resolve_image_path(scene_url)
    boxes: list[list[float]] = []
    labels: list[str] = []
    for index, match in enumerate(matches):
        bbox = match.get("bbox")
        if not bbox:
            continue
        boxes.append([float(v) for v in bbox])
        best_id = match.get("best_match_id")
        score = float(match.get("best_match_score") or 0.0)
        labels.append(f"{index + 1}: {score:.2f}" if best_id else f"{index + 1}: scene")
    return save_annotated_preview(
        image_path,
        boxes,
        prefix="scene_box",
        labels=labels,
    )


def count(db: Session, stmt) -> int:
    return int(db.scalar(stmt) or 0)


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


@app.post("/api/sessions")
def create_session(payload: schemas.SessionCreate, db: Session = Depends(get_db)) -> dict:
    session = models.SessionModel(
        status="created",
        user_name=payload.user_name.strip(),
        email=payload.email,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session_to_dict(session)


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str, db: Session = Depends(get_db)) -> dict:
    session = get_session_or_404(db, session_id)
    umbrella = db.get(models.Umbrella, session.linked_umbrella_id) if session.linked_umbrella_id else None
    return session_to_dict(session, umbrella)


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
        "phone_photo_url": storage.presign_get(session.phone_photo_url),
        "status": session.status,
    }


@app.post("/api/sessions/{session_id}/photo/presign")
def presign_session_photo(
    session_id: str,
    body: schemas.PresignRequest,
    db: Session = Depends(get_db),
) -> dict:
    """Mint a presigned PUT URL so the phone can upload the photo directly to S3.

    Bypasses the AWS Lambda Function URL 6 MiB request body cap. Used in the
    cloud deployment path where the backend runs on Lambda. Frontend posts the
    photo to ``put_url`` then calls PATCH /photo with ``object_key`` to record
    it on the session.

    Returns 501 when the storage backend is local (LocalStorage doesn't
    support presign — frontend should fall back to the multipart endpoint).
    """
    session = get_session_or_404(db, session_id)
    presigned = storage.presign_put(
        prefix="phone_photos",
        content_type=body.content_type,
        expires_in=300,
    )
    if presigned is None:
        raise HTTPException(
            status_code=501,
            detail=(
                "Direct upload not supported by current storage backend. "
                "Use POST /api/sessions/{id}/photo with multipart instead."
            ),
        )
    return {"session_id": session.id, **presigned}


@app.patch("/api/sessions/{session_id}/photo")
def patch_session_photo(
    session_id: str,
    body: schemas.PhotoCommit,
    db: Session = Depends(get_db),
) -> dict:
    """Record a previously presigned-uploaded photo against the session.

    Companion to POST /photo/presign — the phone PUT the bytes directly to
    S3, now we link the resulting object key into the session row.
    """
    session = get_session_or_404(db, session_id)
    if not body.object_key.startswith("phone_photos/"):
        raise HTTPException(
            status_code=400,
            detail="object_key must be inside the phone_photos/ prefix.",
        )
    session.phone_photo_url = storage.get_public_url(body.object_key)
    session.status = "photo_uploaded"
    db.commit()
    db.refresh(session)
    return {
        "session_id": session.id,
        "phone_photo_url": storage.presign_get(session.phone_photo_url),
        "status": session.status,
    }


@app.post("/api/sessions/{session_id}/register")
def register_umbrella(session_id: str, db: Session = Depends(get_db)) -> dict:
    """Register an umbrella for a session (always Enhanced).

    Requires a phone photo on the session — Basic mode is gone in v1.5.
    Steps:
      1. validate phone photo present (400 if not)
      2. idempotent: return existing if already linked
      3. create umbrella row, link to session
      4. call vision/service register to get phone CLIP embedding
      5. store embedding on umbrella.features
      6. publish capture command to Pi via MQTT
    """
    session = get_session_or_404(db, session_id)

    if session.linked_umbrella_id:
        umbrella = get_umbrella_or_404(db, session.linked_umbrella_id)
        return {
            "umbrella_id": umbrella.id,
            "protection_mode": umbrella.protection_mode,
            "message": "Already registered. Now place your umbrella in the monitored area.",
        }

    if not session.phone_photo_url:
        raise HTTPException(
            status_code=400,
            detail="Phone photo required. Upload via POST /api/sessions/{id}/photo first.",
        )

    umbrella = models.Umbrella(
        session_id=session.id,
        status="registered",
        protection_mode="enhanced",
        evidence_sources=["phone_photo"],
        owner_photo_url=session.phone_photo_url,
    )
    db.add(umbrella)
    db.flush()  # populate umbrella.id before vision call

    try:
        register_result = register_phone_photo(session.phone_photo_url)
    except VisionNoDetection as exc:
        # User-fixable: photo lacks a detectable umbrella. Surface vision's
        # detail message verbatim so the frontend can show a clear retake hint.
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except VisionServiceError as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail=f"Vision register failed: {exc}") from exc

    umbrella.features = {
        "phone_embedding": register_result.get("embedding"),
        "phone_hsv_histogram": register_result.get("hsv_histogram"),
        "model_version": register_result.get("model_version"),
        "used_fallback": register_result.get("used_fallback", False),
    }
    owner_annotated_url = _save_owner_detection_preview(
        session.phone_photo_url,
        register_result.get("detection"),
    )
    if owner_annotated_url:
        umbrella.metadata_json = {
            "owner_annotated_url": owner_annotated_url,
            "registration_latency_ms": register_result.get("latency_ms"),
        }
    else:
        umbrella.metadata_json = {
            "registration_latency_ms": register_result.get("latency_ms"),
        }

    session.status = "waiting_for_pi_detection"
    session.linked_umbrella_id = umbrella.id
    db.commit()
    db.refresh(umbrella)

    # Fire-and-forget capture command. Failure here doesn't fail the request.
    publish_capture(node_id=None, session_id=session.id, umbrella_id=umbrella.id)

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
async def report_missing(
    umbrella_id: str,
    x_session_id: str | None = Header(default=None, alias="X-Session-Id"),
    db: Session = Depends(get_db),
) -> dict:
    umbrella = get_umbrella_or_404(db, umbrella_id)
    assert_owner(umbrella, x_session_id)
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
def close_umbrella(
    umbrella_id: str,
    x_session_id: str | None = Header(default=None, alias="X-Session-Id"),
    db: Session = Depends(get_db),
) -> dict:
    umbrella = get_umbrella_or_404(db, umbrella_id)
    assert_owner(umbrella, x_session_id)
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
    event_id: str = Form(...),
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
    """Pi event consumer (HTTP fallback; Lambda forwarder also lands here).

    Idempotency: ``event_id`` (UUID generated by Pi) is unique. If the same
    event_id arrives twice (Lambda retry, network blip), we no-op-return the
    original.
    """
    # Idempotency check up front — cheaper than catching IntegrityError later.
    existing = db.scalar(select(models.PiEvent).where(models.PiEvent.event_id == event_id))
    if existing:
        affected = db.get(models.Umbrella, existing.umbrella_id) if existing.umbrella_id else None
        return {
            "event_id": existing.id,
            "affected_umbrella": umbrella_to_dict(affected) if affected else None,
            "message": "Duplicate event_id — already processed.",
            "idempotent": True,
        }

    event_timestamp = parse_timestamp(timestamp)
    event_metadata = parse_metadata(metadata)
    image_url = await storage.save_upload(image, "pi_events") if image else None
    umbrella = find_event_umbrella(db, umbrella_id, session_id)

    event = models.PiEvent(
        event_id=event_id,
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
        if umbrella:
            sync_pi_evidence(umbrella, image_url, zone, event_timestamp)
            session = db.get(models.SessionModel, umbrella.session_id)
            if session:
                session.status = "umbrella_registered"
            # Vision identify gates the protection state.
            if image_url and umbrella.features and umbrella.features.get("phone_embedding"):
                gallery = {umbrella.id: umbrella.features["phone_embedding"]}
                # Plan A: when an HSV histogram was captured at register time,
                # ship it to the vision service so the secondary cue can break
                # ties in the CLIP ambiguity band. Old umbrellas registered
                # before Plan A simply won't have a histogram and degrade to
                # plain CLIP cosine — back-compat is automatic.
                gallery_features: dict[str, dict[str, list[float]]] | None = None
                phone_hsv = umbrella.features.get("phone_hsv_histogram")
                if phone_hsv:
                    gallery_features = {
                        umbrella.id: {
                            "embedding": umbrella.features["phone_embedding"],
                            "hsv_histogram": phone_hsv,
                        }
                    }
                try:
                    ident = identify_pi_scene(
                        image_url, gallery, gallery_features=gallery_features,
                    )
                    md = dict(umbrella.metadata_json or {})
                    scene_annotated_url = _save_scene_detection_preview(
                        image_url,
                        ident.get("matches") or [],
                    )
                    if scene_annotated_url:
                        md["scene_annotated_url"] = scene_annotated_url
                        event.metadata_json = dict(event.metadata_json or {})
                        event.metadata_json["annotated_image_url"] = scene_annotated_url
                    md["similarity"] = ident["best_match_score"]
                    md["is_match"] = ident["is_match"]
                    md["secondary_score"] = ident.get("secondary_score", 0.0)
                    md["best_variant_label"] = ident.get("best_variant_label")
                    md["vision_num_detected"] = ident["num_detected"]
                    md["vision_threshold"] = ident.get("threshold")
                    umbrella.metadata_json = md
                    if ident["is_match"]:
                        umbrella.status = "protected"
                        message = (
                            f"Umbrella verified (similarity {ident['best_match_score']:.2f})."
                        )
                    else:
                        threshold_used = ident.get("threshold")
                        threshold_display = float(threshold_used) if threshold_used is not None else 0.0
                        umbrella.status = "unverified"
                        message = (
                            f"Pi saw an umbrella but similarity {ident['best_match_score']:.2f} "
                            f"is below threshold {threshold_display:.2f}. "
                            "Re-position and try again."
                        )
                except VisionServiceError as exc:
                    logger.warning("vision/identify failed for umbrella %s: %s", umbrella.id, exc)
                    message = "Umbrella visible. Vision verification deferred (service unavailable)."
            else:
                message = "Umbrella is now visible. Awaiting vision verification."
        else:
            message = "Passive object_added event saved."
    elif event_type == "object_removed":
        if umbrella:
            umbrella.status = "removed"
            umbrella.removed_time = event_timestamp
            umbrella.last_seen_time = event_timestamp
            notify_umbrella_removed(db, umbrella)
            message = "Umbrella marked removed; owner notified."
        else:
            message = "Unclaimed pickup event saved."
    elif event_type == "umbrella_exit":
        message = "Exit evidence event saved."
    elif event_type == "heartbeat":
        message = f"Heartbeat received from {node_id}."
    else:
        raise HTTPException(status_code=400, detail="Unsupported event_type")

    try:
        db.commit()
    except IntegrityError as exc:
        # Defense in depth: if a parallel Lambda retry hits the unique constraint
        # at commit time, treat as idempotent success.
        db.rollback()
        existing = db.scalar(select(models.PiEvent).where(models.PiEvent.event_id == event_id))
        if not existing:
            raise HTTPException(status_code=500, detail=f"DB integrity error: {exc}") from exc
        affected = db.get(models.Umbrella, existing.umbrella_id) if existing.umbrella_id else None
        return {
            "event_id": existing.id,
            "affected_umbrella": umbrella_to_dict(affected) if affected else None,
            "message": "Duplicate event_id (race) — already processed.",
            "idempotent": True,
        }

    db.refresh(event)
    if umbrella:
        db.refresh(umbrella)

    return {
        "event_id": event.id,
        "affected_umbrella": umbrella_to_dict(umbrella) if umbrella else None,
        "message": message,
    }


# ---------------------------------------------------------------------------
# Scene-frame ingest (Pi PUTs frame to S3 -> backend runs vision + tracking)
# ---------------------------------------------------------------------------


@app.post("/api/scene/process-s3")
def process_scene_s3(request: schemas.SceneS3ProcessRequest, db: Session = Depends(get_db)) -> dict:
    """Push path: Lambda forwards an S3 ObjectCreated event here.

    Idempotent — duplicate (bucket, key) deliveries are short-circuited
    by the SceneFrameIngest table.
    """
    timestamp = parse_timestamp(request.timestamp) if request.timestamp else None
    return process_s3_object(
        db,
        bucket=request.bucket,
        key=request.key,
        camera_id=request.camera_id,
        zone=request.zone,
        last_modified=timestamp,
    )


@app.post("/api/scene/process-local")
def process_scene_local(request: schemas.SceneLocalProcessRequest, db: Session = Depends(get_db)) -> dict:
    """Local dev path: process a frame already visible on the backend filesystem."""
    timestamp = parse_timestamp(request.timestamp) if request.timestamp else None
    return process_s3_object(
        db,
        bucket="local",
        key=request.image_path,
        camera_id=request.camera_id,
        zone=request.zone,
        last_modified=timestamp,
    )


@app.post("/api/scene/poll-s3")
def poll_scene_s3(request: schemas.SceneS3PollRequest, db: Session = Depends(get_db)) -> dict:
    """Pull path: drain a prefix on demand. Used by the poller script and by
    the dashboard for manual demo triggers.
    """
    return process_new_s3_frames(
        db,
        bucket=request.bucket,
        prefix=request.prefix,
        max_keys=request.max_keys,
    )


@app.post("/api/scene/{camera_id}/reset")
def reset_scene(camera_id: str, db: Session = Depends(get_db)) -> dict:
    """Wipe per-camera tracker state. Useful between demo runs."""
    return reset_scene_state(db, camera_id)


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
            select(func.count(models.Umbrella.id)).where(
                models.Umbrella.status.in_(["registered", "visible", "protected", "removed"])
            ),
        ),
        "visible_umbrellas": count(
            db, select(func.count(models.Umbrella.id)).where(models.Umbrella.status == "visible")
        ),
        "verified_umbrellas": count(
            db, select(func.count(models.Umbrella.id)).where(models.Umbrella.status == "protected")
        ),
        "removed_umbrellas": count(
            db, select(func.count(models.Umbrella.id)).where(models.Umbrella.status == "removed")
        ),
        "missing_reports": count(
            db, select(func.count(models.MissingReport.id)).where(models.MissingReport.status == "open")
        ),
        "pi_events_today": count(
            db, select(func.count(models.PiEvent.id)).where(models.PiEvent.timestamp >= today_start)
        ),
        "enhanced_mode_count": count(
            db, select(func.count(models.Umbrella.id)).where(models.Umbrella.protection_mode == "enhanced")
        ),
    }


@app.get("/api/dashboard/events")
def dashboard_events(limit: int = 30, db: Session = Depends(get_db)) -> list[dict]:
    events = db.scalars(select(models.PiEvent).order_by(models.PiEvent.timestamp.desc()).limit(limit)).all()
    return [event_to_dict(event) for event in events]


@app.get("/api/dashboard/umbrellas")
def dashboard_umbrellas(limit: int = 30, db: Session = Depends(get_db)) -> list[dict]:
    umbrellas = db.scalars(select(models.Umbrella).order_by(models.Umbrella.checkin_time.desc()).limit(limit)).all()
    return [umbrella_to_dict(umbrella) for umbrella in umbrellas]
