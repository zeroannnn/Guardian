from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import ssl
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt


MAX_IMAGE_BYTES = 64 * 1024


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
        choices=["auto", "base64", "metadata-only"],
        default=config_value(config, "image_mode", "auto"),
        help="How to include image data. auto inlines small images as base64 and falls back to metadata-only for large files.",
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
    return parser.parse_args()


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


def encode_image(image_path: Path, image_mode: str) -> dict[str, Any]:
    image_bytes = image_path.read_bytes()
    image = build_image_metadata(image_path, image_bytes)

    if image_mode == "metadata-only":
        image["transfer_mode"] = "metadata_only"
        return image

    if len(image_bytes) > MAX_IMAGE_BYTES:
        if image_mode == "base64":
            raise SystemExit(
                f"Image is too large for inline base64 MQTT payload ({len(image_bytes)} bytes > {MAX_IMAGE_BYTES} bytes). "
                "Use --image-mode metadata-only, lower the capture resolution, or switch to S3 pre-signed upload for production."
            )

        print(
            f"Image is too large for inline base64 MQTT payload ({len(image_bytes)} bytes > {MAX_IMAGE_BYTES} bytes). "
            "Falling back to metadata-only because --image-mode=auto."
        )
        image["transfer_mode"] = "metadata_only"
        return image

    image["transfer_mode"] = "inline_base64"
    image["base64"] = base64.b64encode(image_bytes).decode("ascii")
    return image


def build_payload(args: argparse.Namespace, image_path: Path | None) -> dict[str, Any]:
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
        payload["image"] = encode_image(image_path, args.image_mode)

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


def handle_capture_message(state: dict[str, Any], payload: dict[str, Any]) -> None:
    event_type = payload.get("event_type")
    if event_type not in {"object_added", "object_removed", "umbrella_exit", "heartbeat"}:
        print(
            "Invalid capture command payload. "
            "Expected event_type to be one of object_added, object_removed, umbrella_exit, heartbeat."
        )
        return

    state["last_capture_command"] = payload
    print("Received capture command.")
    print("First version only validates and records this command; it does not execute capture_and_publish.sh yet.")
    print("Capture intent summary:")
    print(
        json.dumps(
            {
                "event_type": event_type,
                "umbrella_id": payload.get("umbrella_id"),
                "session_id": payload.get("session_id"),
                "zone": payload.get("zone"),
                "image_mode": payload.get("image_mode", state["config"].get("image_mode")),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def create_client(args: argparse.Namespace) -> mqtt.Client:
    client = mqtt.Client(client_id=args.client_id, protocol=mqtt.MQTTv311)
    client.reconnect_delay_set(min_delay=1, max_delay=32)
    topics = build_topics(args)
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
        },
        "last_capture_command": None,
        "restart_count": 0,
    }

    def on_connect(client: mqtt.Client, userdata: object, flags: dict[str, Any], rc: int) -> None:
        if rc == 0:
            print(f"Connected to MQTT broker: {args.broker}:{args.port}")
            for topic in (topics["ack"], topics["config"], topics["capture"], topics["restart"]):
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

    def on_message(client: mqtt.Client, userdata: object, message: mqtt.MQTTMessage) -> None:
        payload_text = message.payload.decode("utf-8", errors="replace")
        print(f"RECEIVE {message.topic}")
        try:
            parsed = json.loads(payload_text)
        except json.JSONDecodeError:
            print(payload_text)
        else:
            print(json.dumps(parsed, indent=2, ensure_ascii=False))
            if message.topic == topics["config"] and isinstance(parsed, dict):
                handle_config_message(state, parsed)
            elif message.topic == topics["capture"] and isinstance(parsed, dict):
                handle_capture_message(state, parsed)
            elif message.topic == topics["restart"] and isinstance(parsed, dict):
                handle_restart_message(state, parsed)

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

    return client


def main() -> None:
    args = parse_args()
    validate_connection_args(args)
    topics = build_topics(args)
    image_path = None
    if args.image:
        image_path = Path(args.image)
        if not image_path.exists():
            raise SystemExit(f"Image not found: {image_path}")

    payload = build_payload(args, image_path)
    client = create_client(args)

    try:
        client.connect(args.broker, args.port, keepalive=args.keepalive)
        client.loop_start()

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
