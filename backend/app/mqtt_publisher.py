"""Publish backend-originated control commands to AWS IoT Core MQTT topics.

The Pi client subscribes to topics under ``guardianrack/control/{node_id}/...``
(see ``pi-client/simulate_event.py:build_topics``). Backend uses this module to
trigger Pi-side actions like ``capture`` after umbrella registration.

Local development: when ``USE_AWS`` is false, calls are logged and short-circuit.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from typing import Any

from app.config import get_settings


logger = logging.getLogger("guardianrack.mqtt_publisher")
settings = get_settings()


def _control_topic(node_id: str, action: str) -> str:
    return f"{settings.iot_topic_prefix}/control/{node_id}/{action}"


def publish_capture(node_id: str | None, *, session_id: str, umbrella_id: str) -> bool:
    """Tell a Pi node to capture a frame and publish an ``object_added`` event.

    Returns True on successful publish (or successful mock log in dev).
    """
    if not node_id:
        # v1: backend has no per-session node assignment yet; broadcast.
        node_id = "ground_guardian"

    topic = _control_topic(node_id, "capture")
    payload: dict[str, Any] = {
        "action": "capture",
        "event_type": "object_added",
        "session_id": session_id,
        "umbrella_id": umbrella_id,
        "issued_at": datetime.now(timezone.utc).isoformat(),
    }

    if not settings.use_aws:
        logger.info("[MockMQTT] publish %s -> %s", topic, payload)
        return True

    try:
        import boto3

        client = boto3.client("iot-data", region_name=settings.aws_region)
        client.publish(topic=topic, qos=1, payload=json.dumps(payload).encode("utf-8"))
        logger.info("Published capture command to %s for umbrella %s", topic, umbrella_id)
        return True
    except Exception as exc:
        logger.exception("Failed to publish capture command to %s: %s", topic, exc)
        return False
