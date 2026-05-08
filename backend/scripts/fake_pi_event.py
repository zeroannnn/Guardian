"""Send a fake Pi event to backend without a real Pi or AWS IoT.

Skips the AWS IoT Core -> Lambda hop entirely; POSTs straight to
``/api/pi/events`` (which is the Lambda's target endpoint anyway). Useful for
manual hands-on testing of the frontend + backend without provisioning
hardware or tunnels.

Examples (run from repo root):

    # object_added with a reference image and known umbrella_id
    .venv/Scripts/python.exe backend/scripts/fake_pi_event.py \\
        --umbrella-id <id> --event object_added \\
        --image vision/img_converted/openimages_22009267df1eef43.jpg

    # object_removed (no image needed)
    .venv/Scripts/python.exe backend/scripts/fake_pi_event.py \\
        --umbrella-id <id> --event object_removed

    # heartbeat to a different backend (e.g. cloudflared tunnel URL)
    .venv/Scripts/python.exe backend/scripts/fake_pi_event.py \\
        --event heartbeat --backend https://abc.trycloudflare.com
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate a Pi event by POST to backend.")
    parser.add_argument("--backend", default=os.environ.get("BACKEND_URL", "http://127.0.0.1:8000"),
                        help="Backend base URL")
    parser.add_argument("--event", required=True,
                        choices=["object_added", "object_removed", "umbrella_exit", "heartbeat"])
    parser.add_argument("--umbrella-id", help="Required for object_added/removed/exit; not for heartbeat")
    parser.add_argument("--node", default="ground_guardian")
    parser.add_argument("--zone", default="B")
    parser.add_argument("--session-id", help="Optional, falls back to umbrella's linked session")
    parser.add_argument("--image", help="Path to JPEG to attach (object_added typically)")
    parser.add_argument("--event-id", default=str(uuid.uuid4()),
                        help="Idempotency key. Default: random uuid4")
    args = parser.parse_args()

    if args.event in {"object_added", "object_removed", "umbrella_exit"} and not args.umbrella_id:
        parser.error(f"--umbrella-id required for {args.event}")

    fields: dict[str, str] = {
        "event_id": args.event_id,
        "node_id": args.node,
        "event_type": args.event,
        "zone": args.zone,
    }
    if args.umbrella_id:
        fields["umbrella_id"] = args.umbrella_id
    if args.session_id:
        fields["session_id"] = args.session_id

    files = None
    if args.image:
        path = Path(args.image)
        if not path.exists():
            print(f"Image not found: {path}", file=sys.stderr)
            return 1
        files = {"image": (path.name, path.open("rb"), "image/jpeg")}

    url = f"{args.backend.rstrip('/')}/api/pi/events"
    print(f"POST {url}  event_id={args.event_id} type={args.event} umbrella={args.umbrella_id}")
    try:
        resp = httpx.post(url, data=fields, files=files, timeout=60)
    except httpx.HTTPError as exc:
        print(f"request failed: {exc}", file=sys.stderr)
        return 2
    finally:
        if files:
            files["image"][1].close()

    if resp.status_code >= 400:
        print(f"-> {resp.status_code} {resp.text[:500]}", file=sys.stderr)
        return 3

    body = resp.json()
    print(f"-> {resp.status_code}")
    print(json.dumps(body, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
