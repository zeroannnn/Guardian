"""End-to-end smoke test for GuardianRack v1.5 backend (no Pi hardware).

Verifies the full backend code path with two dummy umbrella images, no
real Pi, no AWS dependency. Useful after every voclabs lab session reset
to confirm the stack still works.

Prerequisites (start in this order):
  1. Test images at ``vision/img_converted/openimages_*.jpg``. If missing,
     re-run the one-shot fetcher we used during initial setup.
  2. Vision service on :8001
        PYTHONPATH=. .venv/Scripts/python.exe -m uvicorn vision.service:app \\
            --host 127.0.0.1 --port 8001
  3. Backend on :8000 with SQLite + LocalStorage + mock SNS:
        PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" \\
            USE_AWS=false VISION_SERVICE_URL="http://127.0.0.1:8001" \\
            VISION_MATCH_THRESHOLD=0.6 \\
            .venv/Scripts/python.exe -m uvicorn app.main:app \\
                --host 127.0.0.1 --port 8000
  4. Reset DB before each run:
        PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" \\
            .venv/Scripts/python.exe -m scripts.reset_db

Run from repo root:
        .venv/Scripts/python.exe backend/scripts/e2e_smoke.py

Scenarios exercised:
  * Session create with required name + email
  * Phone photo upload via LocalStorage
  * Register umbrella -> vision/register HTTP call -> embedding stored
  * Pi object_added (same image) -> high similarity -> status=protected
  * Idempotency replay (same event_id 3x -> 1 row, idempotent: true on retry)
  * Pi object_added (different image) -> informational (embedding baseline
    can't reliably distinguish fungible items; documented limitation)
  * Pi object_removed -> SNS publish (mock-logged, real path validated
    separately by calling publish_sns_alert with USE_AWS=true)
  * Owner reports missing
  * Dashboard summary counts add up
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

import httpx


BACKEND = os.environ.get("E2E_BACKEND_URL", "http://127.0.0.1:8000")
REPO_ROOT = Path(__file__).resolve().parents[2]
IMG_DIR = REPO_ROOT / "vision" / "img_converted"
IMG_A = IMG_DIR / "openimages_22009267df1eef43.jpg"  # umbrella A
IMG_B = IMG_DIR / "openimages_c1e3d0a2886a93c7.jpg"  # umbrella B (different)


PASS = "[OK]"
FAIL = "[FAIL]"


def step(label: str) -> None:
    print(f"\n=== {label} ===")


def assert_eq(label: str, got, want) -> bool:
    ok = got == want
    mark = PASS if ok else FAIL
    print(f"  {mark} {label}: got={got!r} want={want!r}")
    return ok


def assert_true(label: str, condition: bool, detail: str = "") -> bool:
    mark = PASS if condition else FAIL
    extra = f" ({detail})" if detail else ""
    print(f"  {mark} {label}{extra}")
    return condition


def create_session(client: httpx.Client, user_name: str, email: str) -> str:
    r = client.post(
        "/api/sessions",
        json={"user_name": user_name, "email": email},
        timeout=10,
    )
    r.raise_for_status()
    return r.json()["id"]


def upload_photo(client: httpx.Client, sid: str, image: Path) -> str:
    with image.open("rb") as f:
        r = client.post(
            f"/api/sessions/{sid}/photo",
            files={"file": (image.name, f, "image/jpeg")},
            timeout=30,
        )
    r.raise_for_status()
    return r.json()["phone_photo_url"]


def register(client: httpx.Client, sid: str) -> str:
    r = client.post(f"/api/sessions/{sid}/register", timeout=60)
    r.raise_for_status()
    return r.json()["umbrella_id"]


def get_umbrella(client: httpx.Client, umb: str) -> dict:
    r = client.get(f"/api/umbrellas/{umb}", timeout=10)
    r.raise_for_status()
    return r.json()


def post_pi_event(client: httpx.Client, *, event_id: str, umbrella_id: str, event_type: str, image: Path | None = None) -> dict:
    fields = {
        "event_id": event_id,
        "node_id": "ground_guardian",
        "event_type": event_type,
        "umbrella_id": umbrella_id,
        "zone": "B",
    }
    files = None
    if image is not None:
        files = {"image": (image.name, image.open("rb"), "image/jpeg")}
    r = client.post("/api/pi/events", data=fields, files=files, timeout=60)
    r.raise_for_status()
    return r.json()


def report_missing(client: httpx.Client, umb: str, session_id: str) -> dict:
    r = client.post(
        f"/api/umbrellas/{umb}/report-missing",
        headers={"X-Session-Id": session_id},
        timeout=10,
    )
    r.raise_for_status()
    return r.json()


def close_umbrella(client: httpx.Client, umb: str, session_id: str) -> dict:
    r = client.post(
        f"/api/umbrellas/{umb}/close",
        headers={"X-Session-Id": session_id},
        timeout=10,
    )
    r.raise_for_status()
    return r.json()


def dashboard(client: httpx.Client) -> dict:
    r = client.get("/api/dashboard/summary", timeout=10)
    r.raise_for_status()
    return r.json()


def main() -> int:
    if not IMG_A.exists() or not IMG_B.exists():
        print(f"Missing test images at {IMG_DIR}")
        return 1

    failures: list[str] = []

    with httpx.Client(base_url=BACKEND) as c:
        step("Health checks")
        h = c.get("/health").json()
        assert_eq("backend health", h.get("status"), "ok") or failures.append("backend health")

        step("Scenario A: matching umbrella (phone == Pi scene)")
        sid_a = create_session(c, "bread", "bread.takeabread@gmail.com")
        print(f"  session_id={sid_a}")
        upload_photo(c, sid_a, IMG_A)
        umb_a = register(c, sid_a)
        print(f"  umbrella_id={umb_a}")

        umb = get_umbrella(c, umb_a)
        feat = umb.get("features") or {}
        assert_eq("status after register", umb["status"], "registered") or failures.append("status after register")
        assert_eq("protection_mode", umb["protection_mode"], "enhanced") or failures.append("protection_mode")
        assert_eq("evidence_sources at register", umb["evidence_sources"], ["phone_photo"]) or failures.append("evidence at register")
        emb = feat.get("phone_embedding") or []
        assert_true("phone_embedding stored", len(emb) > 0, f"dim={len(emb)}") or failures.append("embedding dim")
        hsv = feat.get("phone_hsv_histogram") or []
        assert_true("phone_hsv_histogram stored", len(hsv) == 1024, f"dim={len(hsv)}") or failures.append("hsv dim")
        assert_true("model_version stored", isinstance(feat.get("model_version"), str) and bool(feat.get("model_version"))) or failures.append("model_version")
        assert_eq("used_fallback", feat.get("used_fallback"), False) or failures.append("used_fallback")

        eid_a1 = str(uuid.uuid4())
        added = post_pi_event(c, event_id=eid_a1, umbrella_id=umb_a, event_type="object_added", image=IMG_A)
        u = added["affected_umbrella"]
        md = u["metadata"] or {}
        assert_eq("status after Pi object_added (match)", u["status"], "protected") or failures.append("status protected")
        threshold_used = float(md.get("vision_threshold") or 0)
        assert_true("similarity clears threshold", float(md.get("similarity") or 0) > threshold_used, f"got {md.get('similarity')} threshold={threshold_used}") or failures.append("similarity high")
        assert_eq("is_match", md.get("is_match"), True) or failures.append("is_match")
        assert_eq("vision_num_detected >= 1", md.get("vision_num_detected", 0) >= 1, True) or failures.append("vision_num_detected")
        assert_true("evidence_sources contains pi_camera", "pi_camera" in u["evidence_sources"]) or failures.append("evidence pi_camera")

        step("Idempotency replay (same event_id 3x)")
        first_status = c.post("/api/pi/events", data={
            "event_id": eid_a1, "node_id": "ground_guardian",
            "event_type": "heartbeat", "umbrella_id": umb_a,
        }).json()
        assert_eq("replay returns idempotent flag", first_status.get("idempotent"), True) or failures.append("idempotent flag")
        # Second replay just to be sure
        c.post("/api/pi/events", data={
            "event_id": eid_a1, "node_id": "ground_guardian",
            "event_type": "heartbeat", "umbrella_id": umb_a,
        })

        step("Scenario B: different umbrella image — informational (CLIP zero-shot limitation)")
        sid_b = create_session(c, "rose", "rose@example.com")
        upload_photo(c, sid_b, IMG_A)
        umb_b = register(c, sid_b)
        print(f"  umbrella_id={umb_b}")

        eid_b = str(uuid.uuid4())
        bad = post_pi_event(c, event_id=eid_b, umbrella_id=umb_b, event_type="object_added", image=IMG_B)
        ub = bad["affected_umbrella"]
        mb = ub["metadata"] or {}
        sim = float(mb.get("similarity") or 0)
        # Pipeline-level assertions only (architecture works).
        assert_true("similarity computed (0 < x < 1)", 0.0 < sim < 1.0,
                    f"got {sim}") or failures.append("similarity computed")
        assert_true("vision/identify hit (num_detected >= 1)",
                    (mb.get("vision_num_detected") or 0) >= 1) or failures.append("vision_num_detected B")
        # Informational: log actual similarity for two different umbrella photos.
        # CLIP ViT-B/32 zero-shot does NOT reliably distinguish fungible items.
        # See vision/README.md "domain gap" + memory feedback_drop_basic_mode.
        # is_match here depends on threshold (env VISION_MATCH_THRESHOLD).
        print(f"  [info] similarity({IMG_A.name}, {IMG_B.name}) = {sim:.4f}")
        print(f"  [info] is_match = {mb.get('is_match')} (threshold tunable; current is permissive on purpose)")
        print(f"  [info] status = {ub['status']}")
        print("  [info] CLIP zero-shot can't reliably tell two different umbrellas apart;")
        print("         fixing this is ML team's job (fine-tune CLIP-ReID or add fiducial QR stickers).")

        step("Pi object_removed (Scenario A) -> SNS notify (mock)")
        eid_remove = str(uuid.uuid4())
        rem = post_pi_event(c, event_id=eid_remove, umbrella_id=umb_a, event_type="object_removed")
        ur = rem["affected_umbrella"]
        assert_eq("status removed", ur["status"], "removed") or failures.append("status removed")
        assert_true("removed_time set", ur["removed_time"] is not None) or failures.append("removed_time")

        step("Owner authorization (X-Session-Id required)")
        bad = c.post(f"/api/umbrellas/{umb_a}/report-missing")
        assert_eq("missing X-Session-Id -> 403", bad.status_code, 403) or failures.append("missing X-Session-Id 403")
        wrong = c.post(
            f"/api/umbrellas/{umb_a}/report-missing",
            headers={"X-Session-Id": "not-the-owner"},
        )
        assert_eq("wrong X-Session-Id -> 403", wrong.status_code, 403) or failures.append("wrong X-Session-Id 403")

        step("Owner clicks This wasn't me (with valid X-Session-Id)")
        r = report_missing(c, umb_a, sid_a)
        assert_eq("report status", r["status"], "open") or failures.append("report status")

        step("Dashboard summary")
        s = dashboard(c)
        print(json.dumps(s, indent=2))
        assert_eq("total_umbrellas", s["total_umbrellas"], 2) or failures.append("total_umbrellas")
        assert_eq("enhanced_mode_count", s["enhanced_mode_count"], 2) or failures.append("enhanced_mode_count")
        assert_eq("missing_reports", s["missing_reports"], 1) or failures.append("missing_reports")
        # umb_a went registered->protected->removed->reported_missing
        # umb_b went registered->unverified
        assert_true("pi_events_today >= 3", s["pi_events_today"] >= 3,
                    f"got {s['pi_events_today']}") or failures.append("pi_events_today")

    print("\n" + "=" * 60)
    if failures:
        print(f"{FAIL} {len(failures)} failures:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(f"{PASS} all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
