"""Owner notifications — SNS-based for AWS Academy voclabs compatibility.

The Sharing E Umbrella lesson (3 months / 300K umbrellas lost) anchors the
project's value prop: we don't prevent theft, we provide forensic evidence
+ alert the owner. This module is the alert side.

Why SNS (not SES): voclabs blocks all ses:* actions. SNS allows email
subscriptions and works inside the lab account. In production we'd switch
back to SES per-user (see commented send_email_via_ses).

Local dev: when ``USE_AWS=false`` or no topic ARN configured, log mock instead.
"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app import models
from app.config import get_settings


logger = logging.getLogger("guardianrack.notifications")
settings = get_settings()


def publish_sns_alert(subject: str, body_text: str, attributes: dict[str, str] | None = None) -> str | None:
    """Publish to the configured SNS alert topic. Returns MessageId or None.

    All confirmed subscribers (typically owner emails) receive the message.
    For the hackathon demo a single shared topic is fine; production would
    use per-user SNS subscriptions or pivot to SES.
    """
    # SNS is gated on the topic ARN alone, NOT on USE_AWS. This lets you keep
    # storage on LocalStorage (USE_AWS=false) while still publishing real
    # alerts — useful when only part of the stack is wired to AWS yet.
    if not settings.sns_alert_topic_arn:
        logger.info("[MockSNS] Subject: %s\n%s", subject, body_text)
        return None

    try:
        import boto3

        client = boto3.client("sns", region_name=settings.aws_region)
        kwargs: dict = {
            "TopicArn": settings.sns_alert_topic_arn,
            "Subject": subject[:100],  # SNS subject limit 100 chars
            "Message": body_text,
        }
        if attributes:
            kwargs["MessageAttributes"] = {
                k: {"DataType": "String", "StringValue": str(v)} for k, v in attributes.items()
            }
        resp = client.publish(**kwargs)
        message_id = resp.get("MessageId")
        logger.info("SNS published: subject=%r message_id=%s", subject, message_id)
        return message_id
    except Exception as exc:
        logger.exception("SNS publish failed: %s", exc)
        return None


def send_email_via_ses(to: str, subject: str, body_text: str, body_html: str | None = None) -> str | None:
    """Stub kept for non-voclabs deployments; voclabs forces SNS path."""
    if not settings.use_aws or not settings.ses_sender_email:
        logger.info("[MockEmail SES] To: %s | Subject: %s\n%s", to, subject, body_text)
        return None

    try:
        import boto3

        client = boto3.client("ses", region_name=settings.aws_region)
        message = {"Subject": {"Data": subject, "Charset": "UTF-8"},
                   "Body": {"Text": {"Data": body_text, "Charset": "UTF-8"}}}
        if body_html:
            message["Body"]["Html"] = {"Data": body_html, "Charset": "UTF-8"}
        resp = client.send_email(
            Source=settings.ses_sender_email,
            Destination={"ToAddresses": [to]},
            Message=message,
        )
        message_id = resp.get("MessageId")
        logger.info("SES sent: to=%s message_id=%s", to, message_id)
        return message_id
    except Exception as exc:
        logger.exception("SES send_email failed for %s: %s", to, exc)
        return None


def notify_umbrella_removed(db: Session, umbrella: models.Umbrella) -> None:
    """Notify the umbrella's owner that it was just picked up.

    Always logs a trace line. Sends real alert via SNS when configured.
    Includes the user_name + email in the body so SNS subscribers (which
    may be a shared topic in voclabs) can see who the alert belongs to.
    """
    session = db.get(models.SessionModel, umbrella.session_id) if umbrella.session_id else None
    user_email = session.email if session else None
    user_name = session.user_name if session else None

    logger.info(
        "Notification: umbrella %s appears to have been picked up.", umbrella.id,
    )

    subject = f"[GuardianRack] Umbrella moved: {umbrella.id[:8]}"
    body_lines = [
        f"Hi {user_name or 'there'},",
        "",
        f"GuardianRack just detected that umbrella {umbrella.id} was removed "
        f"from zone {umbrella.zone or 'unknown'}.",
        "",
        f"Owner email on file: {user_email or '(none)'}",
        f"Removed at: {umbrella.removed_time}",
        f"Last seen: {umbrella.last_seen_time}",
        "",
        "If you took it: no action needed.",
        "If not: open the status page and tap \"This wasn't me\" to file a "
        "missing report.",
        "",
        f"Status page: /umbrella/{umbrella.id}",
        "",
        "— GuardianRack",
    ]
    publish_sns_alert(
        subject,
        "\n".join(body_lines),
        attributes={
            "umbrella_id": umbrella.id,
            "user_email": user_email or "",
            "zone": umbrella.zone or "",
        },
    )
