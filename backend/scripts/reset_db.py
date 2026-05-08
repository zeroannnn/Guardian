"""Drop and recreate all tables.

Usage (from repo root, with backend deps installed):

    PYTHONPATH=backend python -m scripts.reset_db

This is intentionally destructive. The MVP DB will be wiped before judging,
so we don't ship Alembic for the hackathon. Production should switch to
Alembic migrations before any real data lives in the DB.
"""
from __future__ import annotations

import sys

from app import models  # noqa: F401  -- ensure all models registered with Base
from app.database import Base, engine


def main() -> int:
    print(f"Resetting schema on {engine.url}")
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    print("Done. Tables recreated empty.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
