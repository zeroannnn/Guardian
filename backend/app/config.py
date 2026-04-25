from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path


class Settings:
    app_name: str = "GuardianRack"
    database_url: str
    upload_dir: Path
    cors_origins: list[str]

    def __init__(self) -> None:
        app_dir = Path(__file__).resolve().parent
        self.database_url = os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://guardianrack:guardianrack@localhost:5432/guardianrack",
        )
        self.upload_dir = Path(os.getenv("UPLOAD_DIR", app_dir / "static_uploads"))
        origins = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
        self.cors_origins = [origin.strip() for origin in origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
