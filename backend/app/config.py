from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Settings:
    app_name: str = "GuardianRack"
    database_url: str
    upload_dir: Path
    cors_origins: list[str]

    # Vision
    vision_service_url: str
    vision_match_threshold: float

    # AWS
    use_aws: bool
    aws_region: str
    s3_bucket_name: str
    cloudfront_domain: str | None
    ses_sender_email: str
    sns_alert_topic_arn: str
    iot_topic_prefix: str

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
        # Plan A: 0.55 default reflects the operator-reported "same instance,
        # different crop/lighting" floor for CLIP ViT-B/32. The HSV histogram
        # secondary cue resolves false positives in the [0.45, 0.70] band, so
        # a lower base threshold trades raw FAR for higher recall on real
        # phone-vs-rack pairs. Tune via env once per-deployment data exists —
        # see vision/scripts/clip/calibrate_threshold.py.
        self.vision_match_threshold = float(os.getenv("VISION_MATCH_THRESHOLD", "0.55"))

        self.use_aws = _env_bool("USE_AWS", False)
        self.aws_region = os.getenv("AWS_REGION", "us-east-1")
        self.s3_bucket_name = os.getenv("AWS_S3_BUCKET", "guardianrack-event-images")
        self.cloudfront_domain = os.getenv("CLOUDFRONT_DOMAIN") or None
        self.ses_sender_email = os.getenv("SES_SENDER_EMAIL", "")
        self.sns_alert_topic_arn = os.getenv("SNS_ALERT_TOPIC_ARN", "")
        self.iot_topic_prefix = os.getenv("IOT_TOPIC_PREFIX", "guardianrack").rstrip("/")


@lru_cache
def get_settings() -> Settings:
    return Settings()
