from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.config import get_settings
from app.vision_adapter import identify_scene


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


def _build_gallery(db: Session) -> dict[str, list[float]]:
    gallery: dict[str, list[float]] = {}
    umbrellas = db.scalars(
        select(models.Umbrella).where(models.Umbrella.status.in_(["registered", "visible"]))
    ).all()
    for umbrella in umbrellas:
        features = umbrella.features or {}
        embedding = features.get("registration_embedding")
        if embedding:
            gallery[umbrella.id] = [float(value) for value in embedding]
    return gallery


def _find_basic_claim_candidate(db: Session) -> models.Umbrella | None:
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

    state = models.SceneState(camera_id=camera_id, zone=zone, state_json={"frame_number": 0, "tracks": []})
    db.add(state)
    db.flush()
    return state


def _record_event(
    db: Session,
    camera_id: str,
    zone: str | None,
    event_type: str,
    timestamp: datetime,
    image_url: str | None,
    track: dict[str, Any],
) -> None:
    db.add(
        models.PiEvent(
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
            },
        )
    )


def _update_visible_umbrella(
    db: Session,
    umbrella_id: str | None,
    zone: str | None,
    image_url: str | None,
    timestamp: datetime,
    track: dict[str, Any],
) -> None:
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
    umbrella.protection_mode = "enhanced" if umbrella.owner_photo_url else "basic"
    umbrella.evidence_sources = ["phone_photo", "pi_camera"] if umbrella.owner_photo_url else ["pi_camera"]

    metadata = dict(umbrella.metadata_json or {})
    metadata["last_track_id"] = track["track_id"]
    metadata["last_bbox"] = track["bbox"]
    metadata["last_scene_match_score"] = track.get("matched_score")
    umbrella.metadata_json = metadata

    session = db.get(models.SessionModel, umbrella.session_id)
    if session:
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
    image_path: str,
    image_url: str | None = None,
    zone: str | None = None,
    timestamp: datetime | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    frame_time = timestamp or _utc_now()
    threshold = settings.vision_match_threshold
    gallery = _build_gallery(db)
    identify = identify_scene(image_path, gallery, threshold=threshold)

    scene_state = _load_scene_state(db, camera_id, zone)
    prev_state = scene_state.state_json or {}
    prev_tracks = list(prev_state.get("tracks", []))
    frame_number = int(prev_state.get("frame_number", 0)) + 1

    current_tracks: list[dict[str, Any]] = []
    for index, match in enumerate(identify.get("matches", []), start=1):
        current_tracks.append(
            {
                "track_id": None,
                "bbox": [float(v) for v in match["bbox"]],
                "embedding": [float(v) for v in match["embedding"]],
                "matched_umbrella_id": match["best_match_id"] if match.get("is_match") else None,
                "matched_score": float(match.get("best_match_score") or 0.0),
                "session_id": None,
                "frames_seen": 1,
                "missing_count": 0,
                "crop_index": match["crop_index"],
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

    next_track_id = max([0, *[int(track.get("track_id", 0)) for track in prev_tracks]]) + 1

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
        curr["matched_score"] = max(float(curr.get("matched_score", 0.0)), float(prev.get("matched_score", 0.0)))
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
        _record_event(db, camera_id, zone, "object_added", frame_time, image_url, track)
        _update_visible_umbrella(db, track.get("matched_umbrella_id"), zone, image_url, frame_time, track)

    for track in removed:
        umbrella = db.get(models.Umbrella, track["matched_umbrella_id"]) if track.get("matched_umbrella_id") else None
        track["session_id"] = umbrella.session_id if umbrella else None
        _record_event(db, camera_id, zone, "object_removed", frame_time, image_url, track)
        _update_removed_umbrella(db, track.get("matched_umbrella_id"), frame_time)

    for track in next_tracks:
        if track.get("matched_umbrella_id") and track not in removed:
            _update_visible_umbrella(db, track.get("matched_umbrella_id"), zone, image_url, frame_time, track)

    for track in next_tracks:
        track.pop("sort_key", None)

    scene_state.zone = zone or scene_state.zone
    scene_state.updated_at = frame_time
    scene_state.last_image_url = image_url
    scene_state.state_json = {
        "frame_number": frame_number,
        "tracks": next_tracks,
        "model_version": identify.get("model_version"),
    }

    db.commit()

    active_visible = [track for track in next_tracks if int(track.get("missing_count", 0)) == 0]
    return {
        "camera_id": camera_id,
        "zone": zone,
        "frame_number": frame_number,
        "model_version": identify.get("model_version"),
        "threshold": identify.get("threshold", threshold),
        "num_detected": identify.get("num_detected", 0),
        "added": added,
        "removed": removed,
        "persisted": [
            track for track in active_visible if track not in added
        ],
        "active_track_count": len(active_visible),
        "latency_ms": identify.get("latency_ms"),
    }


def reset_scene_state(db: Session, camera_id: str) -> dict[str, Any]:
    state = db.get(models.SceneState, camera_id)
    if state:
        state.state_json = {"frame_number": 0, "tracks": []}
        state.last_image_url = None
        state.updated_at = _utc_now()
        db.commit()
    return {"camera_id": camera_id, "reset": True}
