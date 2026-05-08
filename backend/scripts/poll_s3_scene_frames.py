from __future__ import annotations

import json
import os
import time

from app.database import Base, SessionLocal, engine
from app.s3_scene_ingest import process_new_s3_frames


POLL_INTERVAL_SECONDS = int(os.getenv("SCENE_POLL_INTERVAL_SECONDS", "5"))
RUN_ONCE = os.getenv("SCENE_POLL_RUN_ONCE", "1").strip() not in {"0", "false", "False"}


def run_once() -> dict:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        return process_new_s3_frames(db)


def main() -> None:
    if RUN_ONCE:
        print(json.dumps(run_once(), ensure_ascii=False, indent=2, default=str))
        return

    while True:
        result = run_once()
        print(json.dumps(result, ensure_ascii=False, default=str))
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
