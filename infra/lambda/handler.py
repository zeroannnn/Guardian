"""GuardianRack event forwarder + presigned-URL minter Lambda.

Deployed to AWS Lambda (Python 3.12). Invoked by AWS IoT Rules:

  * Topic ``guardianrack/pi/+/events`` -> forward Pi events to backend HTTP.
  * Topic ``guardianrack/control/+/upload-request`` -> mint a presigned S3 PUT
    URL and publish back to ``guardianrack/control/{node_id}/upload-url``.

The IoT Rule SQL projects ``topic(3)`` as ``node_id`` so we know which Pi sent
the message. The Lambda branches on payload shape:

  * ``request_id`` + ``content_type`` present -> upload-request flow
  * ``event_type`` present -> Pi event forward flow
  * otherwise -> log and drop

Idempotency: backend's ``POST /api/pi/events`` accepts an ``event_id`` form
field with a unique constraint. Lambda only forwards once and lets backend
absorb retries.

Environment variables (set on the Lambda function):

  * ``BACKEND_URL`` -- e.g. ``https://<tunnel>.trycloudflare.com``
  * ``BACKEND_API_KEY`` -- optional shared secret, sent as ``X-API-Key`` header
  * ``S3_BUCKET`` -- where presigned URLs PUT to
  * ``IOT_TOPIC_PREFIX`` -- defaults to ``guardianrack``
  * ``LOG_LEVEL`` -- defaults to ``INFO``
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

import boto3


_LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
logging.basicConfig(level=_LOG_LEVEL)
logger = logging.getLogger("guardianrack.forwarder")
logger.setLevel(_LOG_LEVEL)

BACKEND_URL = os.environ.get("BACKEND_URL", "").rstrip("/")
BACKEND_API_KEY = os.environ.get("BACKEND_API_KEY", "").strip()
S3_BUCKET = os.environ.get("S3_BUCKET", "guardianrack-event-images")
IOT_TOPIC_PREFIX = os.environ.get("IOT_TOPIC_PREFIX", "guardianrack").rstrip("/")
PRESIGN_PUT_EXPIRY = int(os.environ.get("PRESIGN_PUT_EXPIRY", "300"))  # 5 min
PRESIGN_GET_EXPIRY = int(os.environ.get("PRESIGN_GET_EXPIRY", "900"))  # 15 min

_s3 = boto3.client("s3")
_iot_data = boto3.client("iot-data")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def lambda_handler(event: dict, context) -> dict:
    """IoT Rule passes the MQTT payload as the Lambda event.

    With SQL ``SELECT *, topic(3) as node_id FROM '...'`` we get the original
    payload merged with a synthetic ``node_id`` field.
    """
    logger.info("incoming event keys=%s", sorted(event.keys()))
    try:
        if "request_id" in event and "content_type" in event:
            return _handle_upload_request(event)
        if "event_type" in event:
            return _handle_pi_event(event)
        logger.warning("unknown payload shape; drop. keys=%s", sorted(event.keys()))
        return {"status": "ignored", "reason": "unknown payload shape"}
    except Exception as exc:
        # Re-raise to let IoT Rule retry / errorAction kick in.
        logger.exception("handler crashed: %s", exc)
        raise


# ---------------------------------------------------------------------------
# Pi event forward
# ---------------------------------------------------------------------------


def _handle_pi_event(event: dict) -> dict:
    """Forward a Pi event to ``${BACKEND_URL}/api/pi/events`` as multipart."""
    if not BACKEND_URL:
        raise RuntimeError("BACKEND_URL not configured")

    event_id = event.get("event_id") or str(uuid.uuid4())
    node_id = event.get("node_id") or "ground_guardian"
    event_type = event["event_type"]

    fields: list[tuple[str, str]] = [
        ("event_id", event_id),
        ("node_id", node_id),
        ("event_type", event_type),
    ]
    for k in ("umbrella_id", "session_id", "zone", "timestamp"):
        if event.get(k):
            fields.append((k, str(event[k])))
    if event.get("metadata"):
        fields.append(("metadata", json.dumps(event["metadata"])))

    image_bytes: bytes | None = None
    image_filename = "event.jpg"
    image_content_type = "image/jpeg"
    image = event.get("image") or {}
    transfer_mode = image.get("transfer_mode") or "metadata_only"
    if transfer_mode == "inline_base64" and image.get("base64"):
        try:
            image_bytes = base64.b64decode(image["base64"])
        except Exception as exc:
            logger.warning("inline_base64 decode failed: %s", exc)
    elif transfer_mode == "s3_reference" and image.get("s3_key"):
        image_bytes = _s3_download(image["s3_key"])
    if image:
        image_filename = image.get("filename") or image_filename
        image_content_type = image.get("content_type") or image_content_type

    body, content_type = _build_multipart(fields, image_bytes, image_filename, image_content_type)
    url = f"{BACKEND_URL}/api/pi/events"

    t0 = time.time()
    status, resp_body = _http_post(url, body, content_type)
    elapsed_ms = int((time.time() - t0) * 1000)
    logger.info(
        "forward event_id=%s node=%s type=%s status=%s elapsed_ms=%s",
        event_id, node_id, event_type, status, elapsed_ms,
    )

    if 200 <= status < 300:
        return {"status": "ok", "http_status": status, "elapsed_ms": elapsed_ms}
    if status == 429 or status >= 500:
        raise RuntimeError(f"backend transient error {status}: {resp_body[:200]}")
    # 4xx other than 429 — don't retry, log and drop.
    logger.error("backend client error %s: %s", status, resp_body[:500])
    return {"status": "drop", "http_status": status, "body": resp_body[:500]}


# ---------------------------------------------------------------------------
# Upload-URL flow
# ---------------------------------------------------------------------------


def _handle_upload_request(event: dict) -> dict:
    """Mint a presigned PUT URL and publish back to the Pi's upload-url topic."""
    request_id = event["request_id"]
    node_id = event.get("node_id") or "ground_guardian"
    content_type = event.get("content_type", "image/jpeg")
    suffix = ".jpg" if "jpeg" in content_type else ""
    s3_key = f"events/{node_id}/{datetime.now(timezone.utc).strftime('%Y%m%d')}/{request_id}{suffix}"

    url = _s3.generate_presigned_url(
        "put_object",
        Params={"Bucket": S3_BUCKET, "Key": s3_key, "ContentType": content_type},
        ExpiresIn=PRESIGN_PUT_EXPIRY,
        HttpMethod="PUT",
    )
    expires_at = int(time.time()) + PRESIGN_PUT_EXPIRY

    payload = {
        "request_id": request_id,
        "url": url,
        "s3_key": s3_key,
        "content_type": content_type,
        "expires_at": expires_at,
    }
    response_topic = f"{IOT_TOPIC_PREFIX}/control/{node_id}/upload-url"
    _iot_data.publish(topic=response_topic, qos=1, payload=json.dumps(payload).encode("utf-8"))
    logger.info("upload-url issued node=%s request_id=%s s3_key=%s", node_id, request_id, s3_key)
    return {"status": "ok", "s3_key": s3_key, "topic": response_topic}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _s3_download(key: str) -> bytes | None:
    try:
        resp = _s3.get_object(Bucket=S3_BUCKET, Key=key)
        return resp["Body"].read()
    except Exception as exc:
        logger.warning("s3 download failed for %s/%s: %s", S3_BUCKET, key, exc)
        return None


def _build_multipart(
    fields: list[tuple[str, str]],
    file_bytes: bytes | None,
    file_name: str,
    file_content_type: str,
) -> tuple[bytes, str]:
    """Build a multipart/form-data body without external deps."""
    boundary = f"----GuardianRack{uuid.uuid4().hex}"
    buf = io.BytesIO()
    for name, value in fields:
        buf.write(f"--{boundary}\r\n".encode())
        buf.write(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        buf.write(value.encode("utf-8"))
        buf.write(b"\r\n")
    if file_bytes:
        buf.write(f"--{boundary}\r\n".encode())
        buf.write(
            f'Content-Disposition: form-data; name="image"; filename="{file_name}"\r\n'.encode()
        )
        buf.write(f"Content-Type: {file_content_type}\r\n\r\n".encode())
        buf.write(file_bytes)
        buf.write(b"\r\n")
    buf.write(f"--{boundary}--\r\n".encode())
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


def _http_post(url: str, body: bytes, content_type: str) -> tuple[int, str]:
    headers = {"Content-Type": content_type}
    if BACKEND_API_KEY:
        headers["X-API-Key"] = BACKEND_API_KEY
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"backend unreachable: {exc.reason}") from exc
