"""Idempotent AWS deploy script for GuardianRack hackathon stack.

Designed for AWS Academy Learner Lab (voclabs):
  * Uses the pre-existing LabRole — does NOT call iam:CreateRole.
  * Default region us-east-1.
  * Re-runnable: detects existing resources and updates rather than failing.
  * Single concern per function so individual steps can be re-run.

Run order (handled automatically when you call deploy.py with no args):
  1. sanity-check caller (must be voclabs assumed-role) and region
  2. ensure S3 bucket
  3. ensure SQS DLQ
  4. ensure Lambda function (build zip + create-or-update)
  5. attach permissions for IoT to invoke Lambda
  6. ensure IoT Rules (replace if exist)
  7. verify SES sender + recipient identities

Usage::

    cd infra
    cp .env.example .env   # then edit
    python deploy.py             # run the full deploy
    python deploy.py --step lambda    # re-deploy just one step
    python deploy.py --update-backend-url https://abc.trycloudflare.com
        # update Lambda env var when cloudflared tunnel URL changes

Lab-session expiry behaviour: just re-run deploy.py after starting a fresh
lab session. Resources persist across sessions; only credentials need refresh.
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import os
import sys
import time
import zipfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError


HERE = Path(__file__).resolve().parent
LAMBDA_DIR = HERE / "lambda"
IOT_DIR = HERE / "iot"

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(levelname)s %(message)s")
log = logging.getLogger("deploy")


# ---------------------------------------------------------------------------
# .env loader (no external deps)
# ---------------------------------------------------------------------------


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    env_file = HERE / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip().strip('"').strip("'")
    # OS env always wins
    for k in (
        "AWS_REGION", "AWS_ACCOUNT_ID", "LAB_ROLE_ARN",
        "S3_BUCKET", "DLQ_NAME", "LAMBDA_FUNCTION_NAME", "LAMBDA_RUNTIME",
        "LAMBDA_TIMEOUT_SECONDS", "LAMBDA_MEMORY_MB",
        "IOT_RULE_PI_EVENTS", "IOT_RULE_UPLOAD_REQUEST", "IOT_TOPIC_PREFIX",
        "BACKEND_URL", "BACKEND_API_KEY",
        "SES_SENDER_EMAIL", "SES_RECIPIENT_TEST",
        "SNS_ALERT_TOPIC_NAME", "SNS_ALERT_RECIPIENTS",
    ):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def required(env: dict[str, str], key: str) -> str:
    if not env.get(key):
        raise SystemExit(f"missing required config: {key}. set in infra/.env or shell env.")
    return env[key]


# ---------------------------------------------------------------------------
# Caller / region sanity
# ---------------------------------------------------------------------------


def assert_voclabs(env: dict[str, str]) -> None:
    sts = boto3.client("sts", region_name=env.get("AWS_REGION", "us-east-1"))
    ident = sts.get_caller_identity()
    arn = ident["Arn"]
    account = ident["Account"]
    log.info("caller account=%s arn=%s", account, arn)
    if "voclabs" not in arn:
        log.warning("caller ARN does not look like voclabs Learner Lab. Continuing anyway.")
    if env.get("AWS_ACCOUNT_ID") and env["AWS_ACCOUNT_ID"] != account:
        raise SystemExit(
            f"AWS_ACCOUNT_ID in .env ({env['AWS_ACCOUNT_ID']}) does not match caller ({account})."
        )
    env["AWS_ACCOUNT_ID"] = account


# ---------------------------------------------------------------------------
# S3
# ---------------------------------------------------------------------------


def ensure_bucket(env: dict[str, str]) -> None:
    region = env["AWS_REGION"]
    bucket = env["S3_BUCKET"]
    s3 = boto3.client("s3", region_name=region)

    try:
        s3.head_bucket(Bucket=bucket)
        log.info("S3 bucket %s already exists", bucket)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"404", "NoSuchBucket", "NotFound"}:
            log.info("creating S3 bucket %s in %s", bucket, region)
            kwargs: dict = {"Bucket": bucket}
            # us-east-1 must NOT include LocationConstraint
            if region != "us-east-1":
                kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
            s3.create_bucket(**kwargs)
        else:
            raise

    # Block all public access (idempotent).
    s3.put_public_access_block(
        Bucket=bucket,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True, "IgnorePublicAcls": True,
            "BlockPublicPolicy": True, "RestrictPublicBuckets": True,
        },
    )
    # SSE-S3 default encryption.
    s3.put_bucket_encryption(
        Bucket=bucket,
        ServerSideEncryptionConfiguration={
            "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
        },
    )
    # 7-day lifecycle so we don't accumulate junk.
    s3.put_bucket_lifecycle_configuration(
        Bucket=bucket,
        LifecycleConfiguration={
            "Rules": [{
                "ID": "expire-event-images-7d",
                "Status": "Enabled",
                "Filter": {"Prefix": "events/"},
                "Expiration": {"Days": 7},
            }]
        },
    )
    log.info("S3 bucket %s configured (block-public-access, SSE-S3, 7d lifecycle)", bucket)


# ---------------------------------------------------------------------------
# SQS DLQ
# ---------------------------------------------------------------------------


def ensure_dlq(env: dict[str, str]) -> str:
    sqs = boto3.client("sqs", region_name=env["AWS_REGION"])
    name = env["DLQ_NAME"]
    try:
        url = sqs.get_queue_url(QueueName=name)["QueueUrl"]
        log.info("SQS DLQ exists: %s", url)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "AWS.SimpleQueueService.NonExistentQueue":
            log.info("creating SQS DLQ %s", name)
            url = sqs.create_queue(
                QueueName=name,
                Attributes={"MessageRetentionPeriod": "1209600"},  # 14 days
            )["QueueUrl"]
        else:
            raise
    arn = sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    env["DLQ_URL"] = url
    env["DLQ_ARN"] = arn
    return arn


# ---------------------------------------------------------------------------
# Lambda zip + create-or-update
# ---------------------------------------------------------------------------


def build_lambda_zip() -> bytes:
    log.info("building lambda zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for src in LAMBDA_DIR.rglob("*.py"):
            arcname = src.relative_to(LAMBDA_DIR).as_posix()
            zf.write(src, arcname=arcname)
    return buf.getvalue()


def lambda_env(env: dict[str, str]) -> dict[str, str]:
    return {
        "BACKEND_URL": env.get("BACKEND_URL", ""),
        "BACKEND_API_KEY": env.get("BACKEND_API_KEY", ""),
        "S3_BUCKET": env["S3_BUCKET"],
        "IOT_TOPIC_PREFIX": env.get("IOT_TOPIC_PREFIX", "guardianrack"),
        "LOG_LEVEL": env.get("LOG_LEVEL", "INFO"),
    }


def ensure_lambda(env: dict[str, str]) -> str:
    region = env["AWS_REGION"]
    name = env["LAMBDA_FUNCTION_NAME"]
    role_arn = required(env, "LAB_ROLE_ARN")
    runtime = env.get("LAMBDA_RUNTIME", "python3.12")
    timeout = int(env.get("LAMBDA_TIMEOUT_SECONDS", "10"))
    memory = int(env.get("LAMBDA_MEMORY_MB", "256"))

    lam = boto3.client("lambda", region_name=region)
    zip_bytes = build_lambda_zip()
    env_vars = lambda_env(env)

    try:
        meta = lam.get_function(FunctionName=name)
        log.info("lambda %s exists; updating code + config", name)
        lam.update_function_code(FunctionName=name, ZipFile=zip_bytes, Publish=False)
        # Wait for code update to settle before config update.
        _wait_lambda_idle(lam, name)
        lam.update_function_configuration(
            FunctionName=name,
            Role=role_arn,
            Runtime=runtime,
            Handler="handler.lambda_handler",
            Timeout=timeout,
            MemorySize=memory,
            Environment={"Variables": env_vars},
        )
        _wait_lambda_idle(lam, name)
        arn = meta["Configuration"]["FunctionArn"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
            raise
        log.info("creating lambda %s", name)
        meta = lam.create_function(
            FunctionName=name,
            Runtime=runtime,
            Role=role_arn,
            Handler="handler.lambda_handler",
            Code={"ZipFile": zip_bytes},
            Timeout=timeout,
            MemorySize=memory,
            Publish=True,
            Environment={"Variables": env_vars},
        )
        arn = meta["FunctionArn"]
        _wait_lambda_idle(lam, name)
    env["LAMBDA_ARN"] = arn
    log.info("lambda ready: %s", arn)
    return arn


def _wait_lambda_idle(lam, name: str, max_wait: int = 60) -> None:
    deadline = time.time() + max_wait
    while time.time() < deadline:
        meta = lam.get_function_configuration(FunctionName=name)
        last_status = meta.get("LastUpdateStatus")
        state = meta.get("State")
        if state == "Active" and last_status in {"Successful", None}:
            return
        if last_status == "Failed":
            raise RuntimeError(f"lambda update failed: {meta.get('LastUpdateStatusReason')}")
        time.sleep(2)
    raise RuntimeError(f"lambda {name} did not become idle within {max_wait}s")


# ---------------------------------------------------------------------------
# Allow IoT to invoke Lambda
# ---------------------------------------------------------------------------


def ensure_lambda_iot_permission(env: dict[str, str], rule_name: str, statement_id: str) -> None:
    lam = boto3.client("lambda", region_name=env["AWS_REGION"])
    region = env["AWS_REGION"]
    account = env["AWS_ACCOUNT_ID"]
    source_arn = f"arn:aws:iot:{region}:{account}:rule/{rule_name}"
    try:
        lam.add_permission(
            FunctionName=env["LAMBDA_FUNCTION_NAME"],
            StatementId=statement_id,
            Action="lambda:InvokeFunction",
            Principal="iot.amazonaws.com",
            SourceArn=source_arn,
        )
        log.info("granted iot.amazonaws.com invoke on %s for rule %s", env["LAMBDA_FUNCTION_NAME"], rule_name)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ResourceConflictException":
            log.info("invoke permission %s already exists", statement_id)
            return
        raise


# ---------------------------------------------------------------------------
# IoT Rules
# ---------------------------------------------------------------------------


def ensure_iot_rule(env: dict[str, str], rule_name: str, template_path: Path) -> None:
    iot = boto3.client("iot", region_name=env["AWS_REGION"])
    payload = json.loads(template_path.read_text(encoding="utf-8"))
    payload["actions"][0]["lambda"]["functionArn"] = env["LAMBDA_ARN"]
    if "errorAction" in payload and "sqs" in payload["errorAction"]:
        payload["errorAction"]["sqs"]["queueUrl"] = env["DLQ_URL"]
        payload["errorAction"]["sqs"]["roleArn"] = env["LAB_ROLE_ARN"]

    try:
        iot.get_topic_rule(ruleName=rule_name)
        log.info("iot rule %s exists; replacing", rule_name)
        iot.replace_topic_rule(ruleName=rule_name, topicRulePayload=payload)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"ResourceNotFoundException", "UnauthorizedException"}:
            log.info("creating iot rule %s", rule_name)
            iot.create_topic_rule(ruleName=rule_name, topicRulePayload=payload)
        else:
            raise


# ---------------------------------------------------------------------------
# SES verify identities
# ---------------------------------------------------------------------------


def verify_ses(env: dict[str, str]) -> None:
    region = env["AWS_REGION"]
    sender = env.get("SES_SENDER_EMAIL", "").strip()
    recipient = env.get("SES_RECIPIENT_TEST", "").strip()
    if not sender:
        log.warning("SES_SENDER_EMAIL not set; skipping SES verification")
        return
    ses = boto3.client("sesv2", region_name=region)
    # voclabs blocks ses:GetAccount; that's fine, treat as sandbox.
    try:
        acct = ses.get_account()
        log.info(
            "SES SendingEnabled=%s ProductionAccessEnabled=%s",
            acct.get("SendingEnabled"),
            acct.get("ProductionAccessEnabled"),
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "AccessDeniedException":
            log.info("SES get_account denied (typical in voclabs); assume sandbox.")
        else:
            log.warning("SES get_account failed: %s", exc)
    for ident in {sender, recipient} - {""}:
        try:
            info = ses.get_email_identity(EmailIdentity=ident)
            verified = info.get("VerifiedForSendingStatus")
            log.info("SES identity %s verified=%s", ident, verified)
            if not verified:
                log.warning("SES identity %s pending. Check inbox for verification email.", ident)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in {"NotFoundException", "ResourceNotFoundException"}:
                try:
                    ses.create_email_identity(EmailIdentity=ident)
                    log.warning("verification email sent to %s. confirm before sending.", ident)
                except ClientError as inner:
                    log.warning("SES create_email_identity failed for %s: %s", ident, inner)
            elif code == "AccessDeniedException":
                log.warning("SES access denied for %s (voclabs limitation). Skipping.", ident)
            else:
                log.warning("SES get_email_identity failed for %s: %s", ident, exc)


# ---------------------------------------------------------------------------
# Top-level orchestration
# ---------------------------------------------------------------------------


def ensure_sns_alert_topic(env: dict[str, str]) -> str | None:
    """Create the alert topic + subscribe configured emails. voclabs allows SNS."""
    name = env.get("SNS_ALERT_TOPIC_NAME", "").strip()
    if not name:
        log.info("SNS_ALERT_TOPIC_NAME not set; skipping SNS alert topic")
        return None
    sns = boto3.client("sns", region_name=env["AWS_REGION"])
    try:
        topic_arn = sns.create_topic(Name=name)["TopicArn"]  # idempotent: returns existing arn
        log.info("SNS topic ready: %s", topic_arn)
    except ClientError as exc:
        log.warning("SNS create_topic failed: %s", exc)
        return None
    env["SNS_ALERT_TOPIC_ARN"] = topic_arn

    recipients = [e.strip() for e in env.get("SNS_ALERT_RECIPIENTS", "").split(",") if e.strip()]
    if not recipients:
        log.info("SNS_ALERT_RECIPIENTS empty; topic created but no subscribers")
        return topic_arn

    try:
        existing = {
            sub["Endpoint"]
            for sub in sns.list_subscriptions_by_topic(TopicArn=topic_arn).get("Subscriptions", [])
            if sub.get("Protocol") == "email"
        }
    except ClientError as exc:
        log.warning("list_subscriptions_by_topic failed: %s", exc)
        existing = set()

    for email in recipients:
        if email in existing:
            log.info("SNS already subscribed: %s", email)
            continue
        try:
            sns.subscribe(TopicArn=topic_arn, Protocol="email", Endpoint=email)
            log.warning(
                "SNS subscription requested for %s. Click the AWS confirmation "
                "email link before alerts will deliver.", email,
            )
        except ClientError as exc:
            log.warning("SNS subscribe failed for %s: %s", email, exc)
    return topic_arn


def deploy_all(env: dict[str, str]) -> None:
    assert_voclabs(env)
    ensure_bucket(env)
    ensure_dlq(env)
    ensure_lambda(env)
    ensure_lambda_iot_permission(env, env["IOT_RULE_PI_EVENTS"], "iot-invoke-pi-events")
    ensure_lambda_iot_permission(env, env["IOT_RULE_UPLOAD_REQUEST"], "iot-invoke-upload-request")
    ensure_iot_rule(env, env["IOT_RULE_PI_EVENTS"], IOT_DIR / "rule_pi_events.json")
    ensure_iot_rule(env, env["IOT_RULE_UPLOAD_REQUEST"], IOT_DIR / "rule_upload_request.json")
    ensure_sns_alert_topic(env)
    verify_ses(env)  # best-effort; voclabs blocks SES but kept for non-lab accounts
    print_summary(env)


def update_backend_url(env: dict[str, str], new_url: str) -> None:
    """Convenience: bump only the BACKEND_URL Lambda env var (cloudflared tunnel rotation)."""
    assert_voclabs(env)
    env["BACKEND_URL"] = new_url
    lam = boto3.client("lambda", region_name=env["AWS_REGION"])
    log.info("updating lambda BACKEND_URL=%s", new_url)
    lam.update_function_configuration(
        FunctionName=env["LAMBDA_FUNCTION_NAME"],
        Environment={"Variables": lambda_env(env)},
    )
    _wait_lambda_idle(lam, env["LAMBDA_FUNCTION_NAME"])
    log.info("done")


def print_summary(env: dict[str, str]) -> None:
    print("\n=== GuardianRack deploy summary ===")
    for k in (
        "AWS_ACCOUNT_ID", "AWS_REGION",
        "S3_BUCKET", "DLQ_URL", "LAMBDA_ARN",
        "IOT_RULE_PI_EVENTS", "IOT_RULE_UPLOAD_REQUEST",
        "SNS_ALERT_TOPIC_ARN",
        "BACKEND_URL",
    ):
        v = env.get(k, "(unset)")
        print(f"  {k:25s} = {v}")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy GuardianRack AWS stack (voclabs friendly).")
    parser.add_argument("--step", choices=["bucket", "dlq", "lambda", "rules", "sns", "ses", "all"], default="all")
    parser.add_argument("--update-backend-url", help="Update Lambda BACKEND_URL env var only (e.g. fresh cloudflared tunnel)")
    args = parser.parse_args()
    env = load_env()
    env.setdefault("AWS_REGION", "us-east-1")

    if args.update_backend_url:
        update_backend_url(env, args.update_backend_url)
        return 0

    if args.step == "all":
        deploy_all(env)
        return 0

    assert_voclabs(env)
    if args.step == "bucket":
        ensure_bucket(env)
    elif args.step == "dlq":
        ensure_dlq(env)
    elif args.step == "lambda":
        ensure_dlq(env)  # need DLQ_URL/ARN for completeness even if rules skipped
        ensure_lambda(env)
    elif args.step == "rules":
        ensure_dlq(env)
        ensure_lambda(env)
        ensure_lambda_iot_permission(env, env["IOT_RULE_PI_EVENTS"], "iot-invoke-pi-events")
        ensure_lambda_iot_permission(env, env["IOT_RULE_UPLOAD_REQUEST"], "iot-invoke-upload-request")
        ensure_iot_rule(env, env["IOT_RULE_PI_EVENTS"], IOT_DIR / "rule_pi_events.json")
        ensure_iot_rule(env, env["IOT_RULE_UPLOAD_REQUEST"], IOT_DIR / "rule_upload_request.json")
    elif args.step == "sns":
        ensure_sns_alert_topic(env)
    elif args.step == "ses":
        verify_ses(env)
    print_summary(env)
    return 0


if __name__ == "__main__":
    sys.exit(main())
