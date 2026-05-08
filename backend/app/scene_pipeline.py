"""Multi-frame scene tracking + auto-claim for fixed-camera S3 frame ingest.

Each input is a single still frame (Pi camera or fixed IP camera) that the
client has already PUT to S3. We call vision/service /vision/identify, run
IoU-based association against the previous frame's tracks, and emit
``object_added`` / ``object_removed`` events into the existing PiEvent table.

Why not call /api/pi/events directly? That endpoint is for the
command-triggered single-shot Pi flow with multipart uploads. Scene-frame
ingest is for *continuous* frames where Pi (or a separate camera) PUTs
straight to S3, and only the backend decides which umbrella the detection
belongs to. Both paths coexist and write into the same PiEvent table.

Tracker:
  - per-camera state is persisted in scene_states.state_json
  - tracks are matched across frames by IoU >= settings.scene_iou_threshold
  - a track must miss settings.scene_grace_frames consecutive frames before
    it counts as ``object_removed`` (avoids one-frame YOLO dropouts)
  - new tracks emit ``object_added``; once attached to an umbrella, the
    track inherits the umbrella_id on subsequent frames

Auto-claim (basic candidate):
  - when exactly one detection in the frame is unmatched against the gallery
    AND exactly one registered umbrella is waiting (status=registered, no
    scene_crop_url yet), we link them. This is the "user just finished
    register and Pi captured the rack" path. Avoids needing the user to
    point at the umbrella manually.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.notifications import notify_umbrella_removed
from app.vision_adapter import VisionServiceError, identify_pi_scene


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iou(box_a: list[float], box_b: list[float]) -> float:
    x1 = max(box_a[0], box_b[0])
    y1 = max(box_a[1], box_b[1])
    x2 = min(box_a[2], box_b[2])
    y2 = min(box_a[3], box_b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    area_a = max(0.0, box_a[2] - box_a[0]) * max(0.0, box_a[3] - box_a[1])
    area_b = max(0.0, box_b[2] - box_b[0]) * max(0.0, box_b[3] - box_b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _build_gallery(
    db: Session,
) -> tuple[dict[str, list[float]], dict[str, dict[str, list[float]]]]:
    """Build the gallery from registered umbrellas' phone-photo embeddings.

    Returns ``(gallery, gallery_features)``:
      - ``gallery``: id -> CLIP embedding (always populated for any umbrella
        that has ``phone_embedding``).
      - ``gallery_features``: id -> {embedding, hsv_histogram}, populated
        only for umbrellas that *also* have a phone_hsv_histogram. Vision
        service uses this to apply the Plan A HSV secondary cue inside the
        CLIP ambiguity band.
    """
    gallery: dict[str, list[float]] = {}
    gallery_features: dict[str, dict[str, list[float]]] = {}
    umbrellas = db.scalars(
        select(models.Umbrella).where(
            models.Umbrella.status.in_(["registered", "visible", "protected"])
        )
    ).all()
    for umbrella in umbrellas:
        features = umbrella.features or {}
        embedding = features.get("phone_embedding")
        if not embedding:
            continue
        emb = [float(v) for v in embedding]
        gallery[umbrella.id] = emb
        hsv = features.get("phone_hsv_histogram")
        if hsv:
            gallery_features[umbrella.id] = {
                "embedding": emb,
                "hsv_histogram": [float(v) for v in hsv],
            }
    return gallery, gallery_features


def _find_basic_claim_candidate(db: Session) -> models.Umbrella | None:
    """Return the unique waiting-for-Pi umbrella, or None if 0 or >1."""
    candidates = db.scalars(
        select(models.Umbrella)
        .where(models.Umbrella.status == "registered")
        .where(models.Umbrella.scene_crop_url.is_(None))
        .order_by(models.Umbrella.checkin_time.desc())
    ).all()
    return candidates[0] if len(candidates) == 1 else None


def _load_scene_state(db: Session, camera_id: str, zone: str | None) -> models.SceneState:
    state = db.get(models.SceneState, camera_id)
    if state:
        if zone and not state.zone:
            state.zone = zone
        return state

    state = models.SceneState(
        camera_id=camera_id, zone=zone, state_json={"frame_number": 0, "tracks": []}
    )
    db.add(state)
    db.flush()
    return state


def _scene_event_id(s3_uri: str | None, camera_id: str, frame_number: int, track_id: int, event_type: str) -> str:
    """Deterministic event_id so re-processing the same frame doesn't dupe.

    PiEvent.event_id is unique. We construct it from (frame source, track,
    event_type). Re-delivery from S3 / Lambda lands on the same row.
    """
    source = s3_uri or f"frame:{camera_id}:{frame_number}"
    return f"scene::{source}#{event_type}:{track_id}"


def _record_event(
    db: Session,
    *,
    s3_uri: str | None,
    camera_id: str,
    zone: str | None,
    event_type: str,
    timestamp: datetime,
    image_url: str | None,
    frame_number: int,
    track: dict[str, Any],
) -> bool:
    """Insert a PiEvent for this track. Returns True if newly inserted, False
    if the deterministic event_id already exists (re-processed frame).
    """
    event_id = _scene_event_id(s3_uri, camera_id, frame_number, int(track["track_id"]), event_type)
    # Idempotency: skip if this exact (frame, track, type) was already
    # recorded. Keeps re-processing safe even before SceneFrameIngest catches it.
    existing = db.scalar(select(models.PiEvent).where(models.PiEvent.event_id == event_id))
    if existing:
        return False

    db.add(
        models.PiEvent(
            event_id=event_id,
            node_id=camera_id,
            event_type=event_type,
            umbrella_id=track.get("matched_umbrella_id"),
            session_id=track.get("session_id"),
            zone=zone,
            timestamp=timestamp,
            image_url=image_url,
            metadata_json={
                "source": "scene_pipeline",
                "track_id": track["track_id"],
                "bbox": track["bbox"],
                "match_score": track.get("matched_score"),
                "secondary_score": track.get("secondary_score"),
                "frame_number": frame_number,
            },
        )
    )
    return True


def _update_visible_umbrella(
    db: Session,
    umbrella_id: str | None,
    zone: str | None,
    image_url: str | None,
    timestamp: datetime,
    track: dict[str, Any],
) -> None:
    """Mirror /api/pi/events object_added side-effects for matched tracks.

    v1.5 invariants: protection_mode is always 'enhanced'; evidence_sources
    grows monotonically to ['phone_photo', 'pi_camera'] once Pi sees the
    umbrella. Status -> 'visible' (the verified 'protected' status is
    reserved for the explicit identify_pi_scene call in /api/pi/events).
    """
    if not umbrella_id:
        return

    umbrella = db.get(models.Umbrella, umbrella_id)
    if not umbrella:
        return

    umbrella.status = "visible"
    umbrella.zone = zone or umbrella.zone
    umbrella.last_seen_time = timestamp
    if image_url:
        umbrella.scene_crop_url = image_url
    umbrella.protection_mode = "enhanced"
    sources = list(umbrella.evidence_sources or [])
    if "phone_photo" not in sources and umbrella.owner_photo_url:
        sources.append("phone_photo")
    if "pi_camera" not in sources:
        sources.append("pi_camera")
    umbrella.evidence_sources = sources

    metadata = dict(umbrella.metadata_json or {})
    metadata["last_track_id"] = track["track_id"]
    metadata["last_bbox"] = track["bbox"]
    metadata["last_scene_match_score"] = track.get("matched_score")
    umbrella.metadata_json = metadata

    session = db.get(models.SessionModel, umbrella.session_id)
    if session and session.status in {"created", "photo_uploaded", "waiting_for_pi_detection"}:
        session.status = "umbrella_registered"


def _update_removed_umbrella(db: Session, umbrella_id: str | None, timestamp: datetime) -> None:
    if not umbrella_id:
        return
    umbrella = db.get(models.Umbrella, umbrella_id)
    if not umbrella:
        return
    umbrella.status = "removed"
    umbrella.removed_time = timestamp
    umbrella.last_seen_time = timestamp


def _attach_basic_candidate(
    db: Session,
    added_tracks: list[dict[str, Any]],
) -> None:
    """If exactly one new unmatched track and one waiting umbrella, link them."""
    unmatched = [track for track in added_tracks if not track.get("matched_umbrella_id")]
    if len(unmatched) != 1:
        return

    candidate = _find_basic_claim_candidate(db)
    if not candidate:
        return

    unmatched[0]["matched_umbrella_id"] = candidate.id
    unmatched[0]["matched_score"] = 1.0
    unmatched[0]["session_id"] = candidate.session_id
    unmatched[0]["claimed_from_pending"] = True


def process_scene_frame(
    db: Session,
    *,
    camera_id: str,
    image_url: str,
    zone: str | None = None,
    timestamp: datetime | None = None,
    s3_uri: str | None = None,
) -> dict[str, Any]:
    """Process a single scene frame.

    ``image_url`` must be something vision_adapter._resolve_image_path can
    turn into a local file: a backend ``/uploads/...`` URL, an S3
    virtual-hosted URL pointing at our bucket (downloaded to /tmp), or a
    bare absolute path (when backend + vision share a filesystem).
    """
    settings = get_settings()
    frame_time = timestamp or _utc_now()
    threshold = settings.vision_match_threshold
    gallery, gallery_features = _build_gallery(db)

    try:
        identify = identify_pi_scene(
            image_url,
            gallery,
            threshold=threshold,
            gallery_features=gallery_features or None,
        )
    except VisionServiceError as exc:
        raise RuntimeError(f"vision/identify failed: {exc}") from exc

    raw = identify.get("raw") or {}
    matches = identify.get("matches") or []

    scene_state = _load_scene_state(db, camera_id, zone)
    prev_state = scene_state.state_json or {}
    prev_tracks = list(prev_state.get("tracks", []))
    frame_number = int(prev_state.get("frame_number", 0)) + 1

    current_tracks: list[dict[str, Any]] = []
    for index, match in enumerate(matches, start=1):
        bbox = match.get("bbox") or [0.0, 0.0, 0.0, 0.0]
        embedding = match.get("embedding") or []
        current_tracks.append(
            {
                "track_id": None,
                "bbox": [float(v) for v in bbox],
                "embedding": [float(v) for v in embedding],
                "matched_umbrella_id": match.get("best_match_id") if match.get("is_match") else None,
                "matched_score": float(match.get("best_match_score") or 0.0),
                "secondary_score": float(match.get("secondary_score") or 0.0),
                "best_variant_label": match.get("best_variant_label"),
                "session_id": None,
                "frames_seen": 1,
                "missing_count": 0,
                "crop_index": match.get("crop_index"),
                "confidence": float(match.get("detection_confidence") or 0.0),
                "sort_key": (float(match.get("detection_confidence") or 0.0), -index),
            }
        )

    pairs: list[tuple[float, int, int]] = []
    for prev_index, prev in enumerate(prev_tracks):
        for curr_index, curr in enumerate(current_tracks):
            iou = _iou(prev["bbox"], curr["bbox"])
            if iou >= settings.scene_iou_threshold:
                pairs.append((iou, prev_index, curr_index))
    pairs.sort(key=lambda item: item[0], reverse=True)

    matched_prev: set[int] = set()
    matched_curr: set[int] = set()
    next_tracks: list[dict[str, Any]] = []
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []

    next_track_id = max([0, *[int(track.get("track_id", 0) or 0) for track in prev_tracks]]) + 1

    for _, prev_index, curr_index in pairs:
        if prev_index in matched_prev or curr_index in matched_curr:
            continue
        matched_prev.add(prev_index)
        matched_curr.add(curr_index)

        prev = prev_tracks[prev_index]
        curr = current_tracks[curr_index]
        curr["track_id"] = prev["track_id"]
        curr["frames_seen"] = int(prev.get("frames_seen", 0)) + 1
        curr["matched_umbrella_id"] = curr["matched_umbrella_id"] or prev.get("matched_umbrella_id")
        curr["matched_score"] = max(
            float(curr.get("matched_score", 0.0)), float(prev.get("matched_score", 0.0))
        )
        curr["session_id"] = prev.get("session_id")
        next_tracks.append(curr)

    for curr_index, curr in enumerate(current_tracks):
        if curr_index in matched_curr:
            continue
        curr["track_id"] = next_track_id
        next_track_id += 1
        added.append(curr)
        next_tracks.append(curr)

    _attach_basic_candidate(db, added)

    for prev_index, prev in enumerate(prev_tracks):
        if prev_index in matched_prev:
            continue
        miss_count = int(prev.get("missing_count", 0)) + 1
        if miss_count >= settings.scene_grace_frames:
            removed.append(prev)
            continue
        prev["missing_count"] = miss_count
        next_tracks.append(prev)

    for track in added:
        if track.get("matched_umbrella_id"):
            umbrella = db.get(models.Umbrella, track["matched_umbrella_id"])
            track["session_id"] = umbrella.session_id if umbrella else None
        _record_event(
            db,
            s3_uri=s3_uri,
            camera_id=camera_id,
            zone=zone,
            event_type="object_added",
            timestamp=frame_time,
            image_url=image_url,
            frame_number=frame_number,
            track=track,
        )
        _update_visible_umbrella(
            db, track.get("matched_umbrella_id"), zone, image_url, frame_time, track
        )

    # Owners to notify after a successful commit. We only fire SNS for events
    # that were actually inserted (deterministic event_id de-dupes re-deliveries),
    # and only when the disappearing track had been matched to a registered
    # umbrella — otherwise we'd have nobody to alert.
    notify_after_commit: list[str] = []

    for track in removed:
        umbrella = (
            db.get(models.Umbrella, track["matched_umbrella_id"])
            if track.get("matched_umbrella_id")
            else None
        )
        track["session_id"] = umbrella.session_id if umbrella else None
        inserted = _record_event(
            db,
            s3_uri=s3_uri,
            camera_id=camera_id,
            zone=zone,
            event_type="object_removed",
            timestamp=frame_time,
            image_url=image_url,
            frame_number=frame_number,
            track=track,
        )
        _update_removed_umbrella(db, track.get("matched_umbrella_id"), frame_time)
        if inserted and track.get("matched_umbrella_id"):
            notify_after_commit.append(track["matched_umbrella_id"])

    # Refresh last-seen on persisted tracks (matched but not removed).
    for track in next_tracks:
        if track.get("matched_umbrella_id") and track not in removed:
            _update_visible_umbrella(
                db, track.get("matched_umbrella_id"), zone, image_url, frame_time, track
            )

    for track in next_tracks:
        track.pop("sort_key", None)

    scene_state.zone = zone or scene_state.zone
    scene_state.updated_at = frame_time
    scene_state.last_image_url = image_url
    scene_state.state_json = {
        "frame_number": frame_number,
        "tracks": next_tracks,
        "model_version": raw.get("model_version"),
    }

    try:
        db.commit()
    except IntegrityError:
        # Concurrent re-delivery of the same frame may race on PiEvent.event_id.
        # The deterministic event_id makes the re-insert collide; treat as no-op.
        db.rollback()
        notify_after_commit = []  # Don't alert on a transaction that didn't land.

    # Fire SNS *after* a clean commit, never before. Pulls fresh umbrella
    # state so the alert reflects removed_time / last_seen_time we just set.
    for umbrella_id in notify_after_commit:
        umbrella = db.get(models.Umbrella, umbrella_id)
        if umbrella:
            notify_umbrella_removed(db, umbrella)

    active_visible = [track for track in next_tracks if int(track.get("missing_count", 0)) == 0]
    return {
        "camera_id": camera_id,
        "zone": zone,
        "frame_number": frame_number,
        "model_version": raw.get("model_version"),
        "threshold": identify.get("threshold", threshold),
        "num_detected": identify.get("num_detected", 0),
        "added": added,
        "removed": removed,
        "persisted": [track for track in active_visible if track not in added],
        "active_track_count": len(active_visible),
        "latency_ms": raw.get("latency_ms"),
    }


def reset_scene_state(db: Session, camera_id: str) -> dict[str, Any]:
    state = db.get(models.SceneState, camera_id)
    if state:
        state.state_json = {"frame_number": 0, "tracks": []}
        state.last_image_url = None
        state.updated_at = _utc_now()
        db.commit()
    return {"camera_id": camera_id, "reset": True}
