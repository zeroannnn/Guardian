from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path


class Settings:
    app_name: str = "GuardianRack"
    database_url: str
    upload_dir: Path
    cors_origins: list[str]
    vision_service_url: str
    vision_match_threshold: float | None
    scene_iou_threshold: float
    scene_grace_frames: int
    scene_frame_bucket: str | None
    scene_frame_prefix: str

    def __init__(self) -> None:
        app_dir = Path(__file__).resolve().parent
        self.database_url = os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://guardianrack:guardianrack@localhost:5432/guardianrack",
        )
        self.upload_dir = Path(os.getenv("UPLOAD_DIR", app_dir / "static_uploads"))
        origins = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
        self.cors_origins = [origin.strip() for origin in origins.split(",") if origin.strip()]
        self.vision_service_url = os.getenv("VISION_SERVICE_URL", "http://127.0.0.1:8001").rstrip("/")
        threshold = os.getenv("VISION_MATCH_THRESHOLD", "").strip()
        self.vision_match_threshold = float(threshold) if threshold else None
        self.scene_iou_threshold = float(os.getenv("SCENE_IOU_THRESHOLD", "0.30"))
        self.scene_grace_frames = int(os.getenv("SCENE_GRACE_FRAMES", "2"))
        bucket = os.getenv("SCENE_FRAME_BUCKET", "").strip()
        self.scene_frame_bucket = bucket or None
        self.scene_frame_prefix = os.getenv("SCENE_FRAME_PREFIX", "scene_frames/").strip("/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
