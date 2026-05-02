from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path


class Settings:
    app_name: str = "GuardianRack"
    database_url: str
    upload_dir: Path
    cors_origins: list[str]

    use_aws: bool 
    aws_region: str
    ses_sender_email: str
    s3_bucket_name: str  
    cloudfront_domain: str | None  

    def __init__(self) -> None:
        app_dir = Path(__file__).resolve().parent
        self.database_url = os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://guardianrack:guardianrack@localhost:5432/guardianrack",
        )
        self.upload_dir = Path(os.getenv("UPLOAD_DIR", app_dir / "static_uploads"))
        origins = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
        self.cors_origins = [origin.strip() for origin in origins.split(",") if origin.strip()]

        self.use_aws = os.getenv("USE_AWS", "false").lower() == "true"
        self.aws_region = os.getenv("AWS_REGION", "us-east-1")
        self.ses_sender_email = os.getenv("SES_SENDER_EMAIL", "your-verified-email@example.com")
        self.s3_bucket_name = os.getenv("AWS_S3_BUCKET", "guardianrack-storage")
        self.cloudfront_domain = os.getenv("CLOUDFRONT_DOMAIN")


@lru_cache
def get_settings() -> Settings:
    return Settings()
