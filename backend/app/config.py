from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_optional_float(name: str) -> float | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    return float(value)


class Settings:
    app_name: str = "GuardianRack"
    database_url: str
    upload_dir: Path
    cors_origins: list[str]

    # Vision
    vision_service_url: str
    vision_match_threshold: float | None

    # AWS
    use_aws: bool
    aws_region: str
    s3_bucket_name: str
    cloudfront_domain: str | None
    ses_sender_email: str
    sns_alert_topic_arn: str
    iot_topic_prefix: str

    # Scene-frame pipeline (Pi PUTs frames to S3 -> backend ingests)
    scene_frame_bucket: str
    scene_frame_prefix: str
    scene_iou_threshold: float
    scene_grace_frames: int

    def __init__(self) -> None:
        app_dir = Path(__file__).resolve().parent
        self.database_url = os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://guardianrack:guardianrack@localhost:5432/guardianrack",
        )
        self.upload_dir = Path(os.getenv("UPLOAD_DIR", app_dir / "static_uploads"))
        origins = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
        self.cors_origins = [origin.strip() for origin in origins.split(",") if origin.strip()]

        self.vision_service_url = os.getenv("VISION_SERVICE_URL", "http://localhost:8001").rstrip("/")
        self.vision_match_threshold = _env_optional_float("VISION_MATCH_THRESHOLD")

        self.use_aws = _env_bool("USE_AWS", False)
        self.aws_region = os.getenv("AWS_REGION", "us-east-1")
        self.s3_bucket_name = os.getenv("AWS_S3_BUCKET", "guardianrack-event-images")
        self.cloudfront_domain = os.getenv("CLOUDFRONT_DOMAIN") or None
        self.ses_sender_email = os.getenv("SES_SENDER_EMAIL", "")
        self.sns_alert_topic_arn = os.getenv("SNS_ALERT_TOPIC_ARN", "")
        self.iot_topic_prefix = os.getenv("IOT_TOPIC_PREFIX", "guardianrack").rstrip("/")

        # Default scene-frame bucket to the same bucket we already use; Pi PUTs
        # under the scene_frame_prefix. Overridable via env when teams want a
        # dedicated bucket.
        self.scene_frame_bucket = os.getenv("SCENE_FRAME_BUCKET", "").strip() or self.s3_bucket_name
        self.scene_frame_prefix = os.getenv("SCENE_FRAME_PREFIX", "scene_frames").strip("/")
        self.scene_iou_threshold = float(os.getenv("SCENE_IOU_THRESHOLD", "0.30"))
        self.scene_grace_frames = int(os.getenv("SCENE_GRACE_FRAMES", "2"))


@lru_cache
def get_settings() -> Settings:
    return Settings()
