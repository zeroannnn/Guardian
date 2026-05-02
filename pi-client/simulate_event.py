from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import requests


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Simulate GuardianRack Raspberry Pi camera events.")
    parser.add_argument("--backend", default="http://localhost:8000", help="Backend base URL")
    parser.add_argument("--node", required=True, help="Node id, e.g. ground_guardian or exit_guardian")
    parser.add_argument(
        "--event",
        required=True,
        choices=["object_added", "object_removed", "umbrella_exit", "heartbeat"],
        help="Pi event type",
    )
    parser.add_argument("--umbrella-id", help="Known umbrella id")
    parser.add_argument("--session-id", help="Known session id")
    parser.add_argument("--zone", help="Zone label, e.g. A, B, C")
    parser.add_argument("--timestamp", help="ISO timestamp. Defaults to backend receive time.")
    parser.add_argument("--metadata", help="JSON object string with extra event metadata")
    parser.add_argument("--image", help="Path to image file to upload")
    return parser.parse_args()


def build_form(args: argparse.Namespace) -> dict[str, str]:
    form = {
        "node_id": args.node,
        "event_type": args.event,
    }
    optional = {
        "umbrella_id": args.umbrella_id,
        "session_id": args.session_id,
        "zone": args.zone,
        "timestamp": args.timestamp,
        "metadata": args.metadata,
    }
    for key, value in optional.items():
        if value:
            form[key] = value
    if args.metadata:
        try:
            parsed: Any = json.loads(args.metadata)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"--metadata must be valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise SystemExit("--metadata must be a JSON object")
    return form


def main() -> None:
    args = parse_args()
    url = f"{args.backend.rstrip('/')}/api/pi/events"
    form = build_form(args)
    files = None
    file_handle = None

    try:
        if args.image:
            image_path = Path(args.image)
            if not image_path.exists():
                raise SystemExit(f"Image not found: {image_path}")
            file_handle = image_path.open("rb")
            files = {"image": (image_path.name, file_handle)}

        response = requests.post(url, data=form, files=files, timeout=20)
        print(f"POST {url}")
        print(f"HTTP {response.status_code}")
        try:
            print(json.dumps(response.json(), indent=2))
        except ValueError:
            print(response.text)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise SystemExit(f"Request failed: {exc}") from exc
    finally:
        if file_handle:
            file_handle.close()


if __name__ == "__main__":
    main()
