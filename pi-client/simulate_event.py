from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt


MAX_IMAGE_BYTES = 64 * 1024
S3_PRESIGN_TIMEOUT_S = 10
S3_PUT_TIMEOUT_S = 30


def load_config_file(config_path: str | None) -> dict[str, Any]:
    if not config_path:
        return {}

    path = Path(config_path).expanduser()
    if not path.exists():
        raise SystemExit(f"Config file not found: {path}")

    try:
        parsed: Any = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Config file must be valid JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise SystemExit("Config file must contain a JSON object")

    return parsed


def config_value(config: dict[str, Any], key: str, fallback: Any = None) -> Any:
    value = config.get(key, fallback)
    return fallback if value is None else value


def parse_args() -> argparse.Namespace:
    bootstrap = argparse.ArgumentParser(add_help=False)
    bootstrap.add_argument("--config", help="Path to a local Pi config JSON file")
    bootstrap_args, _ = bootstrap.parse_known_args()
    config = load_config_file(bootstrap_args.config)

    parser = argparse.ArgumentParser(description="Simulate GuardianRack Raspberry Pi camera events over MQTT.")
    parser.add_argument("--config", default=bootstrap_args.config, help="Path to a local Pi config JSON file")
    parser.add_argument(
        "--broker",
        default=config_value(config, "broker", os.getenv("AWS_IOT_ENDPOINT", "localhost")),
        help="MQTT broker host, for example xxxxxxxx-ats.iot.ap-northeast-1.amazonaws.com",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(config_value(config, "port", os.getenv("MQTT_PORT", "8883"))),
        help="MQTT broker port. Use 8883 for TLS and 1883 for local dev broker.",
    )
    parser.add_argument(
        "--client-id",
        default=config_value(config, "client_id", os.getenv("AWS_IOT_THING_NAME", "guardianrack-simulator")),
        help="MQTT client id. Should match the device identity in AWS IoT Core.",
    )
    parser.add_argument(
        "--topic-prefix",
        default=config_value(config, "topic_prefix", "guardianrack/pi"),
        help="MQTT topic prefix. Default: guardianrack/pi",
    )
    parser.add_argument(
        "--node",
        default=config.get("node_id"),
        required="node_id" not in config,
        help="Node id, e.g. ground_guardian or exit_guardian",
    )
    parser.add_argument(
        "--event",
        required=True,
        choices=["object_added", "object_removed", "umbrella_exit", "heartbeat"],
        help="Pi event type",
    )
    parser.add_argument("--umbrella-id", help="Known umbrella id")
    parser.add_argument("--session-id", help="Known session id")
    parser.add_argument("--zone", default=config.get("zone"), help="Zone label, e.g. A, B, C")
    parser.add_argument("--timestamp", help="ISO timestamp. Defaults to backend receive time.")
    parser.add_argument("--metadata", help="JSON object string with extra event metadata")
    parser.add_argument("--image", help="Path to image file to upload")
    parser.add_argument(
        "--image-mode",
        choices=["auto", "base64", "metadata-only", "s3_presigned"],
        default=config_value(config, "image_mode", "auto"),
        help=(
            "How to include image data. auto inlines small images as base64 and falls back to "
            "metadata-only for large files. s3_presigned requests a presigned PUT URL via MQTT, "
            "uploads the bytes to S3, and references the s3_key in the event payload — required "
            "for production-sized images."
        ),
    )
    parser.add_argument(
        "--cert",
        default=config_value(config, "cert_path", os.getenv("AWS_IOT_CERT_PATH")),
        help="Device certificate PEM path",
    )
    parser.add_argument(
        "--key",
        default=config_value(config, "key_path", os.getenv("AWS_IOT_KEY_PATH")),
        help="Device private key PEM path",
    )
    parser.add_argument(
        "--ca",
        default=config_value(config, "ca_path", os.getenv("AWS_IOT_CA_PATH")),
        help="CA root certificate PEM path",
    )
    parser.add_argument(
        "--qos",
        type=int,
        choices=[0, 1],
        default=int(config_value(config, "default_qos", 1)),
        help="MQTT QoS level. Events should usually use QoS 1.",
    )
    parser.add_argument(
        "--keepalive",
        type=int,
        default=int(config_value(config, "keepalive", 60)),
        help="MQTT keepalive interval in seconds.",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=int,
        default=int(config_value(config, "heartbeat_interval", 60)),
        help="Heartbeat interval in seconds for device config tracking.",
    )
    parser.add_argument(
        "--stay-connected",
        action="store_true",
        help="Keep the MQTT session open after publishing so the client can receive ack/control messages.",
    )
    args = parser.parse_args()
    # Stash raw config dict on args so v2 auto-capture handler can read keys
    # that don't have a corresponding CLI flag (auto_capture_command, etc.).
    args._raw_config = config
    return args


def validate_connection_args(args: argparse.Namespace) -> None:
    broker = args.broker.strip().lower()
    is_local_dev = broker in {"localhost", "127.0.0.1", "::1"}
    is_aws_iot_core = ".iot." in broker or "-ats.iot." in broker

    if is_local_dev or not is_aws_iot_core:
        return

    missing = [name for name in ("cert", "key", "ca") if not getattr(args, name)]
    if missing:
        missing_flags = ", ".join(f"--{name}" for name in missing)
        raise SystemExit(
            "AWS IoT Core connections require mTLS credentials. "
            f"Missing required arguments: {missing_flags}"
        )


def build_topics(args: argparse.Namespace) -> dict[str, str]:
    pi_prefix = args.topic_prefix.rstrip("/")
    control_prefix = f"{pi_prefix[:-3]}/control" if pi_prefix.endswith("/pi") else "guardianrack/control"
    node_id = args.node
    return {
        "event": f"{pi_prefix}/{node_id}/events",
        "ack": f"{pi_prefix}/{node_id}/ack",
        "config": f"{control_prefix}/{node_id}/config",
        "capture": f"{control_prefix}/{node_id}/capture",
        "restart": f"{control_prefix}/{node_id}/restart",
        "upload_request": f"{control_prefix}/{node_id}/upload-request",
        "upload_url": f"{control_prefix}/{node_id}/upload-url",
    }


def parse_metadata(args: argparse.Namespace) -> dict[str, Any] | None:
    if not args.metadata:
        return None
    try:
        parsed: Any = json.loads(args.metadata)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"--metadata must be valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SystemExit("--metadata must be a JSON object")
    return parsed


def detect_content_type(image_path: Path) -> str:
    guessed, _ = mimetypes.guess_type(image_path.name)
    return guessed or "application/octet-stream"


def build_image_metadata(image_path: Path, image_bytes: bytes) -> dict[str, Any]:
    return {
        "filename": image_path.name,
        "content_type": detect_content_type(image_path),
        "size_bytes": len(image_bytes),
    }


def encode_image_inline(image_path: Path, image_mode: str) -> dict[str, Any]:
    """Encode small images inline (base64) or as metadata-only.

    For image_mode=s3_presigned use ``request_s3_presigned_upload`` instead;
    that path requires a connected MQTT client to fetch the presigned URL.
    """
    image_bytes = image_path.read_bytes()
    image = build_image_metadata(image_path, image_bytes)

    if image_mode == "metadata-only":
        image["transfer_mode"] = "metadata_only"
        return image

    if len(image_bytes) > MAX_IMAGE_BYTES:
        if image_mode == "base64":
            raise SystemExit(
                f"Image is too large for inline base64 MQTT payload ({len(image_bytes)} bytes > {MAX_IMAGE_BYTES} bytes). "
                "Use --image-mode metadata-only, lower the capture resolution, or switch to --image-mode s3_presigned."
            )

        print(
            f"Image is too large for inline base64 MQTT payload ({len(image_bytes)} bytes > {MAX_IMAGE_BYTES} bytes). "
            "Falling back to metadata-only because --image-mode=auto. Consider --image-mode s3_presigned for production."
        )
        image["transfer_mode"] = "metadata_only"
        return image

    image["transfer_mode"] = "inline_base64"
    image["base64"] = base64.b64encode(image_bytes).decode("ascii")
    return image


def request_s3_presigned_upload(
    client: mqtt.Client,
    topics: dict[str, str],
    state: dict[str, Any],
    image_path: Path,
    qos: int,
) -> dict[str, Any]:
    """Round-trip MQTT request/response to mint a presigned PUT URL, then HTTPS PUT.

    Flow (matching the Lambda forwarder in infra/lambda/handler.py):
      1. Pi -> ``upload_request`` topic with {request_id, content_type, size_bytes}
      2. Lambda mints presigned PUT URL, publishes to ``upload_url`` topic
      3. Pi receives URL via ``on_message`` -> ``handle_upload_url_message``
      4. Pi PUTs raw bytes to S3
      5. Pi returns image metadata referencing the s3_key

    The MQTT client must already be connected and subscribed (handled in
    ``on_connect``). Synchronisation uses ``threading.Event`` keyed on
    ``request_id`` so multiple in-flight requests stay isolated.
    """
    image_bytes = image_path.read_bytes()
    image = build_image_metadata(image_path, image_bytes)
    request_id = str(uuid.uuid4())

    pending = state.setdefault("pending_uploads", {})
    event = threading.Event()
    pending[request_id] = {"event": event, "response": None}

    request_payload = {
        "request_id": request_id,
        "content_type": image["content_type"],
        "size_bytes": image["size_bytes"],
        "filename": image["filename"],
    }
    info = client.publish(
        topics["upload_request"], json.dumps(request_payload), qos=qos,
    )
    if info.rc != mqtt.MQTT_ERR_SUCCESS:
        pending.pop(request_id, None)
        raise SystemExit(f"Failed to publish upload-request: rc={info.rc}")
    info.wait_for_publish()

    print(f"REQUEST upload-url request_id={request_id} size={image['size_bytes']}B")

    if not event.wait(timeout=S3_PRESIGN_TIMEOUT_S):
        pending.pop(request_id, None)
        raise SystemExit(
            f"Timed out after {S3_PRESIGN_TIMEOUT_S}s waiting for upload-url. "
            "Check Lambda CloudWatch logs and that IoT Rule guardianrack_upload_request is enabled."
        )
    response = pending.pop(request_id)["response"] or {}
    url = response.get("url")
    s3_key = response.get("s3_key")
    if not url or not s3_key:
        raise SystemExit(f"Malformed upload-url response: {response}")

    s3_put(url, image_bytes, image["content_type"])
    print(f"PUT s3://{s3_key} ({image['size_bytes']}B)")

    image["transfer_mode"] = "s3_reference"
    image["s3_key"] = s3_key
    return image


def s3_put(url: str, body: bytes, content_type: str) -> None:
    """HTTPS PUT raw bytes to a presigned URL. Uses stdlib only."""
    request = urllib.request.Request(
        url, data=body, method="PUT", headers={"Content-Type": content_type},
    )
    try:
        with urllib.request.urlopen(request, timeout=S3_PUT_TIMEOUT_S) as resp:
            if resp.status not in (200, 204):
                raise SystemExit(f"S3 PUT failed with status {resp.status}: {resp.read()[:200]!r}")
    except urllib.error.HTTPError as exc:
        body_preview = exc.read()[:300] if exc.fp else b""
        raise SystemExit(f"S3 PUT failed with HTTP {exc.code}: {body_preview!r}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"S3 PUT network error: {exc.reason}") from exc


def build_payload(
    args: argparse.Namespace,
    image_path: Path | None,
    *,
    client: mqtt.Client | None = None,
    topics: dict[str, str] | None = None,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event_id": str(uuid.uuid4()),
        "node_id": args.node,
        "event_type": args.event,
        "timestamp": args.timestamp or datetime.now(timezone.utc).isoformat(),
    }

    optional_fields = {
        "umbrella_id": args.umbrella_id,
        "session_id": args.session_id,
        "zone": args.zone,
    }
    for key, value in optional_fields.items():
        if value:
            payload[key] = value

    metadata = parse_metadata(args)
    if metadata is not None:
        payload["metadata"] = metadata

    if image_path:
        if args.image_mode == "s3_presigned":
            if not (client and topics and state):
                raise SystemExit("--image-mode s3_presigned requires a connected MQTT client (internal error).")
            payload["image"] = request_s3_presigned_upload(client, topics, state, image_path, args.qos)
        else:
            payload["image"] = encode_image_inline(image_path, args.image_mode)

    return payload


def handle_config_message(state: dict[str, Any], payload: dict[str, Any]) -> None:
    state["config"].update(payload)
    print("Applied config update:")
    print(json.dumps(state["config"], indent=2, ensure_ascii=False))


def handle_restart_message(state: dict[str, Any], payload: dict[str, Any]) -> None:
    state["restart_count"] += 1
    print(
        "Received restart command. "
        f"Simulating device restart #{state['restart_count']} (force={payload.get('force', False)})"
    )
    print("Restart simulation complete. MQTT client remains connected for testing.")


def handle_capture_message(
    state: dict[str, Any],
    payload: dict[str, Any],
    *,
    client: mqtt.Client,
    topics: dict[str, str],
) -> None:
    """Handle a backend-sourced ``capture`` command.

    v1 just logged the message and waited for an operator to invoke
    `simulate_event.py --event object_added`. v2 (this implementation)
    acts on the command: produces an image either by running a configured
    camera command (real Pi: `rpicam-still`) or by reading a pre-canned
    sample file (hackathon dev), uploads it to S3 via the existing
    presigned-PUT round-trip, then publishes the resulting event back
    through the same MQTT pipeline. Backend's `vision/identify` then
    verifies the Pi's photo against the registered phone embedding.

    Why a worker thread: ``request_s3_presigned_upload`` blocks on
    ``threading.Event.wait()`` until the matching ``upload-url`` topic
    response arrives — but that response would arrive on this same paho
    on_message callback thread that's currently executing this function.
    Spawning a daemon thread keeps the main MQTT callback pumping while
    the upload completes; otherwise we deadlock on ourselves.
    """
    event_type = payload.get("event_type")
    if event_type not in {"object_added", "object_removed", "umbrella_exit", "heartbeat"}:
        print(
            "Invalid capture command payload. "
            "Expected event_type to be one of object_added, object_removed, umbrella_exit, heartbeat."
        )
        return

    state["last_capture_command"] = payload
    print("Received capture command:")
    print(json.dumps(payload, indent=2, ensure_ascii=False))

    config = state["config"]
    has_command = bool((config.get("auto_capture_command") or "").strip())
    has_fixed = bool((config.get("auto_capture_image") or "").strip())
    if not has_command and not has_fixed:
        print(
            "auto_capture_command + auto_capture_image both unset; v1 fall-through. "
            "Set one in your config to enable v2 auto-capture (see pi-client/README.md)."
        )
        return

    threading.Thread(
        target=_run_auto_capture,
        args=(state, payload, client, topics),
        daemon=True,
        name=f"auto-capture-{payload.get('umbrella_id') or 'unknown'}",
    ).start()


def _resolve_capture_image(config: dict[str, Any]) -> Path | None:
    """Produce a JPEG file path for auto-capture.

    Tries the configured shell command first (intended for ``rpicam-still``
    on real Pi hardware), falls back to a fixed file path (for hackathon
    dev with no camera attached).
    """
    cmd = (config.get("auto_capture_command") or "").strip()
    fixed_path = (config.get("auto_capture_image") or "").strip()
    output_path = Path(
        (config.get("auto_capture_output") or "").strip()
        or "/tmp/guardianrack_capture.jpg"
    )
    timeout_s = int(config.get("auto_capture_timeout_s") or 15)

    if cmd:
        print(f"auto-capture: running `{cmd}` (timeout {timeout_s}s)")
        try:
            subprocess.run(cmd, shell=True, check=True, timeout=timeout_s)
        except subprocess.CalledProcessError as exc:
            print(f"auto-capture: command failed rc={exc.returncode}")
            return None
        except subprocess.TimeoutExpired:
            print(f"auto-capture: command timed out after {timeout_s}s")
            return None
        if not output_path.exists():
            print(
                f"auto-capture: command finished but did not produce {output_path}. "
                "Set auto_capture_output in config to match the command's -o path."
            )
            return None
        return output_path

    if fixed_path:
        p = Path(fixed_path)
        if not p.exists():
            print(f"auto-capture: auto_capture_image={p} not found")
            return None
        return p

    return None


def _run_auto_capture(
    state: dict[str, Any],
    payload: dict[str, Any],
    client: mqtt.Client,
    topics: dict[str, str],
) -> None:
    """Worker thread body: capture image -> upload to S3 -> publish event."""
    config = state["config"]
    event_type = payload.get("event_type") or "object_added"
    image_mode = (config.get("auto_capture_image_mode") or "s3_presigned").strip()
    qos = int(config.get("default_qos", 1))

    image_path = _resolve_capture_image(config)
    if image_path is None:
        print("auto-capture: no image resolved; skipping publish")
        return

    print(f"auto-capture: source={image_path}, image_mode={image_mode}")

    try:
        if image_mode == "s3_presigned":
            image = request_s3_presigned_upload(client, topics, state, image_path, qos)
        else:
            image = encode_image_inline(image_path, image_mode)
    except SystemExit as exc:
        # request_s3_presigned_upload raises SystemExit on transport failures;
        # don't tear down the whole client just because one capture failed.
        print(f"auto-capture: upload failed: {exc}")
        return
    except Exception as exc:
        print(f"auto-capture: unexpected error during upload: {exc}")
        return

    event_payload: dict[str, Any] = {
        "event_id": str(uuid.uuid4()),
        "node_id": config.get("node_id", "ground_guardian"),
        "event_type": event_type,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "image": image,
    }
    for k in ("umbrella_id", "session_id"):
        if payload.get(k):
            event_payload[k] = payload[k]
    if config.get("zone"):
        event_payload.setdefault("zone", config["zone"])

    info = client.publish(topics["event"], json.dumps(event_payload), qos=qos)
    info.wait_for_publish()
    if info.is_published():
        s3_key = image.get("s3_key") if isinstance(image, dict) else None
        print(
            f"auto-capture: published {event_type} for umbrella "
            f"{payload.get('umbrella_id') or '?'} "
            f"(s3_key={s3_key or '-'})"
        )
    else:
        print(f"auto-capture: publish failed (rc={info.rc})")


def handle_upload_url_message(state: dict[str, Any], payload: dict[str, Any]) -> None:
    """Wake up the request_s3_presigned_upload caller waiting on this request_id."""
    request_id = payload.get("request_id")
    if not request_id:
        print("Received upload-url without request_id; ignoring.")
        return
    pending = state.setdefault("pending_uploads", {})
    entry = pending.get(request_id)
    if not entry:
        print(f"Received upload-url for unknown request_id={request_id}; ignoring.")
        return
    entry["response"] = payload
    entry["event"].set()


def create_client(args: argparse.Namespace) -> tuple[mqtt.Client, dict[str, Any]]:
    client = mqtt.Client(client_id=args.client_id, protocol=mqtt.MQTTv311)
    client.reconnect_delay_set(min_delay=1, max_delay=32)
    topics = build_topics(args)
    raw_config = getattr(args, "_raw_config", {}) or {}
    state: dict[str, Any] = {
        "config": {
            "node_id": args.node,
            "zone": args.zone,
            "broker": args.broker,
            "port": args.port,
            "client_id": args.client_id,
            "keepalive": args.keepalive,
            "default_qos": args.qos,
            "heartbeat_interval": args.heartbeat_interval,
            "image_mode": args.image_mode,
            "topic_prefix": args.topic_prefix,
            "cert_path": args.cert,
            "key_path": args.key,
            "ca_path": args.ca,
            # v2 auto-capture (config-file only, no CLI flag)
            "auto_capture_command": raw_config.get("auto_capture_command") or "",
            "auto_capture_image": raw_config.get("auto_capture_image") or "",
            "auto_capture_image_mode": raw_config.get("auto_capture_image_mode") or "s3_presigned",
            "auto_capture_output": raw_config.get("auto_capture_output") or "",
            "auto_capture_timeout_s": raw_config.get("auto_capture_timeout_s") or 15,
        },
        "last_capture_command": None,
        "restart_count": 0,
        "pending_uploads": {},
        "subscribed": threading.Event(),
    }

    subscribe_topics = (
        topics["ack"], topics["config"], topics["capture"],
        topics["restart"], topics["upload_url"],
    )

    def on_connect(client: mqtt.Client, userdata: object, flags: dict[str, Any], rc: int) -> None:
        if rc == 0:
            print(f"Connected to MQTT broker: {args.broker}:{args.port}")
            for topic in subscribe_topics:
                client.subscribe(topic, qos=1)
        else:
            raise SystemExit(f"MQTT connection failed with code {rc}")

    def on_disconnect(client: mqtt.Client, userdata: object, rc: int) -> None:
        if rc != 0:
            print(f"Unexpected MQTT disconnect: {rc}")

    def on_subscribe(
        client: mqtt.Client,
        userdata: object,
        mid: int,
        granted_qos: tuple[int, ...],
        properties: object | None = None,
    ) -> None:
        print(f"Subscribed successfully: mid={mid}, granted_qos={list(granted_qos)}")
        # mark ready after first SUBACK (good enough — broker confirms session is live)
        state["subscribed"].set()

    def on_message(client: mqtt.Client, userdata: object, message: mqtt.MQTTMessage) -> None:
        payload_text = message.payload.decode("utf-8", errors="replace")
        print(f"RECEIVE {message.topic}")
        try:
            parsed = json.loads(payload_text)
        except json.JSONDecodeError:
            print(payload_text)
        else:
            print(json.dumps(parsed, indent=2, ensure_ascii=False))
            if not isinstance(parsed, dict):
                return
            if message.topic == topics["config"]:
                handle_config_message(state, parsed)
            elif message.topic == topics["capture"]:
                handle_capture_message(state, parsed, client=client, topics=topics)
            elif message.topic == topics["restart"]:
                handle_restart_message(state, parsed)
            elif message.topic == topics["upload_url"]:
                handle_upload_url_message(state, parsed)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_subscribe = on_subscribe
    client.on_message = on_message

    if args.cert and args.key and args.ca:
        client.tls_set(
            ca_certs=args.ca,
            certfile=args.cert,
            keyfile=args.key,
            cert_reqs=ssl.CERT_REQUIRED,
            tls_version=ssl.PROTOCOL_TLS_CLIENT,
        )
        client.tls_insecure_set(False)

    return client, state


def main() -> None:
    args = parse_args()
    validate_connection_args(args)
    topics = build_topics(args)
    image_path = None
    if args.image:
        image_path = Path(args.image)
        if not image_path.exists():
            raise SystemExit(f"Image not found: {image_path}")

    client, state = create_client(args)

    try:
        client.connect(args.broker, args.port, keepalive=args.keepalive)
        client.loop_start()

        # s3_presigned needs SUBACK on upload-url before publishing the request.
        if image_path and args.image_mode == "s3_presigned":
            if not state["subscribed"].wait(timeout=10):
                raise SystemExit("Timed out waiting for MQTT subscriptions to settle.")

        payload = build_payload(args, image_path, client=client, topics=topics, state=state)

        info = client.publish(topics["event"], json.dumps(payload), qos=args.qos)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise SystemExit(f"MQTT publish failed with code {info.rc}")

        print(f"PUBLISH {topics['event']}")
        print(f"MQTT qos={args.qos}")
        print(json.dumps(payload, indent=2, ensure_ascii=False))

        info.wait_for_publish()
        if not info.is_published():
            raise SystemExit("MQTT publish did not complete")

        print("Event published successfully")
        if args.stay_connected:
            print("Staying connected. Press Ctrl+C to exit.")
            while True:
                time.sleep(1)
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"MQTT request failed: {exc}") from exc
    except KeyboardInterrupt:
        print("Disconnecting from MQTT broker")
    finally:
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
