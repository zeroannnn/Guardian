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
        # New keys for the AWS deployment plan (RDS / backend Lambda / SPA / CloudFront).
        "RDS_INSTANCE_ID", "RDS_DB_NAME", "RDS_MASTER_USER", "RDS_MASTER_PASSWORD",
        "RDS_SG_NAME",
        "ECR_REPO_NAME",
        "BACKEND_LAMBDA_NAME", "BACKEND_LAMBDA_MEMORY_MB", "BACKEND_LAMBDA_TIMEOUT_SECONDS",
        "VISION_TUNNEL_HOSTNAME", "VISION_MATCH_THRESHOLD",
        "WEB_BUCKET", "CLOUDFRONT_COMMENT",
        "PREWARM_RULE_NAME", "PREWARM_SCHEDULE",
        # Vision EC2 (AWS-only redesign 2026-05-07)
        "VISION_INSTANCE_ID", "VISION_INSTANCE_NAME", "VISION_INSTANCE_TYPE",
        "VISION_SG_NAME", "VISION_KEY_PAIR_NAME",
        "VISION_REPO_REF", "VISION_REPO_URL", "VISION_API_KEY",
        "VISION_IDLE_STOP_RULE_NAME", "VISION_IDLE_CPU_PCT", "VISION_IDLE_MINUTES",
        # Single-VM demo (the simplest path: nginx + uvicorn + uvicorn + sqlite on one EC2)
        "SINGLE_VM_INSTANCE_ID", "SINGLE_VM_INSTANCE_NAME", "SINGLE_VM_INSTANCE_TYPE",
        "SINGLE_VM_SG_NAME", "SINGLE_VM_PUBLIC_IP",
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
    # CORS so the SPA can PUT phone photos directly to the presigned URL.
    # Browsers preflight cross-origin PUT and S3 needs CORSRules to pass it.
    # Curl/python don't preflight, so the bug is invisible until you load the
    # frontend in a real browser.
    s3.put_bucket_cors(
        Bucket=bucket,
        CORSConfiguration={
            "CORSRules": [{
                "ID": "guardianrack-presigned-put",
                "AllowedOrigins": ["*"],
                "AllowedMethods": ["PUT", "GET", "HEAD"],
                "AllowedHeaders": ["*"],
                "ExposeHeaders": ["ETag"],
                "MaxAgeSeconds": 3000,
            }]
        },
    )
    log.info("S3 bucket %s configured (block-public-access, SSE-S3, 7d lifecycle, CORS)", bucket)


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


# ---------------------------------------------------------------------------
# RDS Postgres (db.t4g.micro Single-AZ, publicly accessible)
# ---------------------------------------------------------------------------
#
# Hackathon-only network model: RDS gets a public endpoint with a custom SG
# allowing 0.0.0.0/0:5432, master password rotated per-deploy, TLS forced via
# `sslmode=require` on the client side. Eliminates the $32/mo NAT Gateway that
# would otherwise be needed for Lambda-in-VPC -> RDS-in-VPC. Production rewrite
# would put RDS in a private subnet + Lambda in same VPC + interface endpoints.


def _ensure_rds_security_group(env: dict[str, str]) -> str:
    """Find or create the RDS security group in the default VPC."""
    region = env["AWS_REGION"]
    sg_name = env.get("RDS_SG_NAME", "guardianrack-rds-sg")
    ec2 = boto3.client("ec2", region_name=region)
    # Default VPC
    vpcs = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])["Vpcs"]
    if not vpcs:
        raise SystemExit("voclabs default VPC not found; cannot place RDS")
    vpc_id = vpcs[0]["VpcId"]

    existing = ec2.describe_security_groups(
        Filters=[
            {"Name": "vpc-id", "Values": [vpc_id]},
            {"Name": "group-name", "Values": [sg_name]},
        ]
    )["SecurityGroups"]
    if existing:
        sg_id = existing[0]["GroupId"]
        log.info("RDS SG %s already exists: %s", sg_name, sg_id)
    else:
        log.info("creating RDS SG %s in vpc %s", sg_name, vpc_id)
        sg_id = ec2.create_security_group(
            GroupName=sg_name,
            Description="GuardianRack RDS Postgres ingress (5432 from anywhere, hackathon)",
            VpcId=vpc_id,
        )["GroupId"]

    # Idempotent ingress: try authorize, ignore InvalidPermission.Duplicate
    try:
        ec2.authorize_security_group_ingress(
            GroupId=sg_id,
            IpPermissions=[
                {
                    "IpProtocol": "tcp",
                    "FromPort": 5432,
                    "ToPort": 5432,
                    "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": "GuardianRack hackathon RDS public ingress"}],
                }
            ],
        )
        log.info("authorized 0.0.0.0/0:5432 ingress on %s", sg_name)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "InvalidPermission.Duplicate":
            raise
    return sg_id


def _ensure_default_db_subnet_group(env: dict[str, str]) -> str:
    """voclabs default VPC sometimes lacks `default` DB subnet group; auto-create."""
    region = env["AWS_REGION"]
    rds = boto3.client("rds", region_name=region)
    try:
        rds.describe_db_subnet_groups(DBSubnetGroupName="default")
        log.info("RDS default DB subnet group exists")
        return "default"
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") not in {"DBSubnetGroupNotFoundFault"}:
            raise
    log.info("RDS default DB subnet group missing; creating guardianrack-rds-subnets")
    ec2 = boto3.client("ec2", region_name=region)
    subnets = ec2.describe_subnets(
        Filters=[{"Name": "default-for-az", "Values": ["true"]}]
    )["Subnets"]
    if len(subnets) < 2:
        raise SystemExit("voclabs default VPC has <2 default subnets; cannot create RDS subnet group")
    subnet_ids = [s["SubnetId"] for s in subnets]
    rds.create_db_subnet_group(
        DBSubnetGroupName="guardianrack-rds-subnets",
        DBSubnetGroupDescription="GuardianRack RDS subnets (auto, default-for-az)",
        SubnetIds=subnet_ids,
    )
    return "guardianrack-rds-subnets"


def ensure_rds(env: dict[str, str]) -> str:
    """Create or reuse the RDS Postgres instance, return the connection endpoint."""
    region = env["AWS_REGION"]
    instance_id = env.get("RDS_INSTANCE_ID", "guardianrack-postgres")
    db_name = env.get("RDS_DB_NAME", "guardianrack")
    master_user = env.get("RDS_MASTER_USER", "guardianrack")
    master_password = required(env, "RDS_MASTER_PASSWORD")
    rds = boto3.client("rds", region_name=region)

    sg_id = _ensure_rds_security_group(env)
    subnet_group = _ensure_default_db_subnet_group(env)

    try:
        existing = rds.describe_db_instances(DBInstanceIdentifier=instance_id)["DBInstances"][0]
        status = existing.get("DBInstanceStatus")
        log.info("RDS %s already exists (status=%s)", instance_id, status)
        if status in {"stopped", "stopping"}:
            log.info("RDS instance is stopped; starting it")
            rds.start_db_instance(DBInstanceIdentifier=instance_id)
            rds.get_waiter("db_instance_available").wait(DBInstanceIdentifier=instance_id)
            existing = rds.describe_db_instances(DBInstanceIdentifier=instance_id)["DBInstances"][0]
        endpoint = existing["Endpoint"]["Address"]
        port = existing["Endpoint"]["Port"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "DBInstanceNotFound":
            raise
        log.info("creating RDS %s (db.t4g.micro Single-AZ, publicly accessible)", instance_id)
        rds.create_db_instance(
            DBInstanceIdentifier=instance_id,
            DBInstanceClass="db.t4g.micro",
            Engine="postgres",
            EngineVersion="16.4",
            AllocatedStorage=20,
            StorageType="gp3",
            StorageEncrypted=True,
            MasterUsername=master_user,
            MasterUserPassword=master_password,
            DBName=db_name,
            VpcSecurityGroupIds=[sg_id],
            DBSubnetGroupName=subnet_group,
            PubliclyAccessible=True,
            BackupRetentionPeriod=0,
            DeletionProtection=False,
            MultiAZ=False,
            EnablePerformanceInsights=False,
            CopyTagsToSnapshot=False,
            Tags=[{"Key": "Project", "Value": "GuardianRack"}],
        )
        log.info("waiting for RDS to become available (~5-10 min on first creation)")
        rds.get_waiter("db_instance_available").wait(DBInstanceIdentifier=instance_id)
        existing = rds.describe_db_instances(DBInstanceIdentifier=instance_id)["DBInstances"][0]
        endpoint = existing["Endpoint"]["Address"]
        port = existing["Endpoint"]["Port"]

    db_url = (
        f"postgresql+psycopg://{master_user}:{master_password}"
        f"@{endpoint}:{port}/{db_name}?sslmode=require"
    )
    env["RDS_ENDPOINT"] = endpoint
    env["RDS_PORT"] = str(port)
    env["DATABASE_URL"] = db_url
    log.info("RDS endpoint: %s:%s db=%s user=%s", endpoint, port, db_name, master_user)
    log.warning(
        "DATABASE_URL written into env (in-memory). Run `python -m backend.scripts.reset_db` "
        "from your laptop with this URL to bootstrap tables."
    )
    return db_url


def stop_rds(env: dict[str, str]) -> None:
    """Stop the RDS instance to save lab credit between hack sessions."""
    region = env["AWS_REGION"]
    instance_id = env.get("RDS_INSTANCE_ID", "guardianrack-postgres")
    rds = boto3.client("rds", region_name=region)
    try:
        rds.stop_db_instance(DBInstanceIdentifier=instance_id)
        log.info("RDS %s stop requested. Will auto-restart after 7 days.", instance_id)
    except ClientError as exc:
        log.warning("stop_db_instance failed: %s", exc)


# ---------------------------------------------------------------------------
# ECR repo + container build/push
# ---------------------------------------------------------------------------


def ensure_ecr(env: dict[str, str]) -> str:
    """Return the ECR repository URI for the backend image, creating if needed."""
    region = env["AWS_REGION"]
    name = env.get("ECR_REPO_NAME", "guardianrack-backend")
    ecr = boto3.client("ecr", region_name=region)
    try:
        repo = ecr.describe_repositories(repositoryNames=[name])["repositories"][0]
        log.info("ECR repo %s already exists", name)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "RepositoryNotFoundException":
            raise
        log.info("creating ECR repo %s", name)
        repo = ecr.create_repository(
            repositoryName=name,
            imageScanningConfiguration={"scanOnPush": False},
            imageTagMutability="MUTABLE",
        )["repository"]
    uri = repo["repositoryUri"]
    env["ECR_REPO_URI"] = uri
    return uri


def build_and_push_backend_image(env: dict[str, str]) -> str:
    """Build backend Lambda container image, push to ECR, return the image URI."""
    import subprocess

    repo_uri = ensure_ecr(env)
    region = env["AWS_REGION"]
    project_root = HERE.parent
    backend_dir = project_root / "backend"
    if not (backend_dir / "Dockerfile.lambda").exists():
        raise SystemExit("backend/Dockerfile.lambda not found")

    # Tag with short git SHA when available, else `manual`.
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(project_root), "rev-parse", "--short", "HEAD"],
            text=True,
        ).strip()
    except Exception:
        sha = "manual"
    tag = f"{repo_uri}:{sha}"

    log.info("docker login -> ECR %s", repo_uri.split("/")[0])
    pwd = subprocess.check_output(
        ["aws", "ecr", "get-login-password", "--region", region], text=True
    ).strip()
    subprocess.run(
        ["docker", "login", "--username", "AWS", "--password-stdin", repo_uri.split("/")[0]],
        input=pwd, text=True, check=True,
    )

    log.info("docker build -> %s", tag)
    subprocess.run(
        ["docker", "build", "-f", "Dockerfile.lambda", "-t", tag, "."],
        cwd=str(backend_dir), check=True,
    )
    subprocess.run(["docker", "push", tag], check=True)
    log.info("pushed %s", tag)
    env["BACKEND_IMAGE_URI"] = tag
    return tag


# ---------------------------------------------------------------------------
# Backend Lambda + Function URL
# ---------------------------------------------------------------------------


def _backend_lambda_env(env: dict[str, str]) -> dict[str, str]:
    """Env vars for the FastAPI backend Lambda."""
    # Prefer the freshly-allocated vision EC2 EIP, then any tunnel hostname
    # left over from the legacy hybrid plan. Empty when neither is set yet.
    vision_url = ""
    if env.get("VISION_PUBLIC_IP"):
        vision_url = f"http://{env['VISION_PUBLIC_IP']}:8001"
    elif env.get("VISION_TUNNEL_HOSTNAME"):
        vision_url = env["VISION_TUNNEL_HOSTNAME"]

    cf_domain = env.get("CLOUDFRONT_DOMAIN", "")
    cors_origins = env.get("CORS_ORIGINS", "") or (f"https://{cf_domain}" if cf_domain else "")

    out = {
        "DATABASE_URL": env.get("DATABASE_URL", ""),
        "USE_AWS": "true",
        "AWS_S3_BUCKET": env.get("S3_BUCKET", ""),
        "CLOUDFRONT_DOMAIN": cf_domain,
        "VISION_SERVICE_URL": vision_url,
        "CORS_ORIGINS": cors_origins,
        "SNS_ALERT_TOPIC_ARN": env.get("SNS_ALERT_TOPIC_ARN", ""),
        "IOT_TOPIC_PREFIX": env.get("IOT_TOPIC_PREFIX", "guardianrack"),
        "UPLOAD_DIR": "/tmp/uploads",
        "LOG_LEVEL": env.get("LOG_LEVEL", "INFO"),
    }
    if env.get("VISION_MATCH_THRESHOLD"):
        out["VISION_MATCH_THRESHOLD"] = env["VISION_MATCH_THRESHOLD"]
    if env.get("BACKEND_API_KEY"):
        out["BACKEND_API_KEY"] = env["BACKEND_API_KEY"]
    if env.get("VISION_API_KEY"):
        out["VISION_API_KEY"] = env["VISION_API_KEY"]
    # Strip empty values: Lambda rejects empty strings on some keys.
    return {k: v for k, v in out.items() if v}


def ensure_backend_lambda(env: dict[str, str]) -> str:
    """Create or update the FastAPI backend Lambda from the ECR image."""
    region = env["AWS_REGION"]
    name = env.get("BACKEND_LAMBDA_NAME", "guardianrack-backend")
    role_arn = required(env, "LAB_ROLE_ARN")
    image_uri = env.get("BACKEND_IMAGE_URI") or build_and_push_backend_image(env)
    timeout = int(env.get("BACKEND_LAMBDA_TIMEOUT_SECONDS", "30"))
    # 1769 MiB = full vCPU; cuts cold-start ~3-5s -> ~1.5s.
    memory = int(env.get("BACKEND_LAMBDA_MEMORY_MB", "1769"))
    env_vars = _backend_lambda_env(env)

    lam = boto3.client("lambda", region_name=region)
    try:
        meta = lam.get_function(FunctionName=name)
        log.info("backend lambda %s exists; updating image + config", name)
        lam.update_function_code(FunctionName=name, ImageUri=image_uri, Publish=False)
        _wait_lambda_idle(lam, name)
        lam.update_function_configuration(
            FunctionName=name,
            Role=role_arn,
            Timeout=timeout,
            MemorySize=memory,
            Environment={"Variables": env_vars},
        )
        _wait_lambda_idle(lam, name)
        arn = meta["Configuration"]["FunctionArn"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
            raise
        log.info("creating backend lambda %s (image=%s)", name, image_uri)
        meta = lam.create_function(
            FunctionName=name,
            PackageType="Image",
            Code={"ImageUri": image_uri},
            Role=role_arn,
            Timeout=timeout,
            MemorySize=memory,
            Publish=True,
            Environment={"Variables": env_vars},
            Architectures=["x86_64"],
        )
        _wait_lambda_idle(lam, name)
        arn = meta["FunctionArn"]
    env["BACKEND_LAMBDA_ARN"] = arn

    # Function URL (public, no auth — backed by the X-API-Key header check).
    cors_cfg = {
        "AllowOrigins": ["*"],
        "AllowMethods": ["*"],
        "AllowHeaders": ["*"],
        "AllowCredentials": False,
        "MaxAge": 86400,
    }
    cf_origin = env.get("CLOUDFRONT_DOMAIN")
    if cf_origin:
        cors_cfg["AllowOrigins"] = [f"https://{cf_origin}"]
        cors_cfg["AllowCredentials"] = True
    try:
        url_cfg = lam.get_function_url_config(FunctionName=name)
        log.info("function url already configured: %s", url_cfg["FunctionUrl"])
        lam.update_function_url_config(
            FunctionName=name,
            AuthType="NONE",
            Cors=cors_cfg,
            InvokeMode="BUFFERED",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
            raise
        log.info("creating function URL")
        url_cfg = lam.create_function_url_config(
            FunctionName=name,
            AuthType="NONE",
            Cors=cors_cfg,
            InvokeMode="BUFFERED",
        )
    # Permission so anyone can invoke via the Function URL.
    try:
        lam.add_permission(
            FunctionName=name,
            StatementId="FunctionURLAllowPublicAccess",
            Action="lambda:InvokeFunctionUrl",
            Principal="*",
            FunctionUrlAuthType="NONE",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceConflictException":
            raise
    env["BACKEND_FUNCTION_URL"] = url_cfg["FunctionUrl"].rstrip("/")
    log.info("backend Function URL: %s", env["BACKEND_FUNCTION_URL"])
    return env["BACKEND_FUNCTION_URL"]


# ---------------------------------------------------------------------------
# S3 web bucket + CloudFront
# ---------------------------------------------------------------------------


def ensure_web_bucket(env: dict[str, str]) -> str:
    """Public-read S3 bucket configured as static website (separate from event-images bucket)."""
    region = env["AWS_REGION"]
    bucket = env.get("WEB_BUCKET") or f"guardianrack-web-{env['AWS_ACCOUNT_ID']}"
    env["WEB_BUCKET"] = bucket
    s3 = boto3.client("s3", region_name=region)
    try:
        s3.head_bucket(Bucket=bucket)
        log.info("web bucket %s already exists", bucket)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"404", "NoSuchBucket", "NotFound"}:
            kwargs: dict = {"Bucket": bucket}
            if region != "us-east-1":
                kwargs["CreateBucketConfiguration"] = {"LocationConstraint": region}
            s3.create_bucket(**kwargs)
            log.info("created web bucket %s", bucket)
        else:
            raise
    s3.put_public_access_block(
        Bucket=bucket,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": False, "IgnorePublicAcls": False,
            "BlockPublicPolicy": False, "RestrictPublicBuckets": False,
        },
    )
    s3.put_bucket_website(
        Bucket=bucket,
        WebsiteConfiguration={
            "IndexDocument": {"Suffix": "index.html"},
            "ErrorDocument": {"Key": "index.html"},
        },
    )
    s3.put_bucket_policy(
        Bucket=bucket,
        Policy=json.dumps({
            "Version": "2012-10-17",
            "Statement": [{
                "Sid": "PublicReadGetObject",
                "Effect": "Allow",
                "Principal": "*",
                "Action": "s3:GetObject",
                "Resource": f"arn:aws:s3:::{bucket}/*",
            }],
        }),
    )
    env["WEB_BUCKET_WEBSITE_ENDPOINT"] = f"{bucket}.s3-website-{region}.amazonaws.com"
    log.info("web bucket configured (public-read static-site, fallback to /index.html)")
    return bucket


def ensure_cloudfront(env: dict[str, str]) -> str:
    """Create or reuse a CloudFront distribution in front of the SPA bucket."""
    region = env["AWS_REGION"]
    comment = env.get("CLOUDFRONT_COMMENT", "guardianrack-spa")
    cf = boto3.client("cloudfront", region_name="us-east-1")  # cf is global
    bucket = env.get("WEB_BUCKET") or f"guardianrack-web-{env['AWS_ACCOUNT_ID']}"
    origin_domain = f"{bucket}.s3-website-{region}.amazonaws.com"

    found = None
    paginator = cf.get_paginator("list_distributions")
    for page in paginator.paginate():
        for item in (page.get("DistributionList", {}).get("Items") or []):
            if item.get("Comment") == comment:
                found = item
                break
        if found:
            break

    cache_behavior = {
        "TargetOriginId": "s3-spa-origin",
        "ViewerProtocolPolicy": "redirect-to-https",
        "AllowedMethods": {
            "Quantity": 3,
            "Items": ["GET", "HEAD", "OPTIONS"],
            "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]},
        },
        "Compress": True,
        # Managed-CachingOptimized + Managed-CORS-S3Origin
        "CachePolicyId": "658327ea-f89d-4fab-a63d-7e88639e58f6",
        "OriginRequestPolicyId": "88a5eaf4-2fd4-4709-b370-b4c650ea3fcf",
    }
    origin_config = {
        "Id": "s3-spa-origin",
        "DomainName": origin_domain,
        "CustomOriginConfig": {
            "HTTPPort": 80,
            "HTTPSPort": 443,
            "OriginProtocolPolicy": "http-only",
            "OriginSslProtocols": {"Quantity": 1, "Items": ["TLSv1.2"]},
            "OriginReadTimeout": 30,
            "OriginKeepaliveTimeout": 5,
        },
    }
    error_responses = {
        "Quantity": 2,
        "Items": [
            {"ErrorCode": 403, "ResponsePagePath": "/index.html", "ResponseCode": "200", "ErrorCachingMinTTL": 0},
            {"ErrorCode": 404, "ResponsePagePath": "/index.html", "ResponseCode": "200", "ErrorCachingMinTTL": 0},
        ],
    }
    if found:
        dist_id = found["Id"]
        log.info("cloudfront distribution exists: %s", dist_id)
    else:
        log.info("creating cloudfront distribution (origin=%s, comment=%s)", origin_domain, comment)
        resp = cf.create_distribution(
            DistributionConfig={
                "CallerReference": f"guardianrack-{int(time.time())}",
                "Comment": comment,
                "Enabled": True,
                "Origins": {"Quantity": 1, "Items": [origin_config]},
                "DefaultCacheBehavior": cache_behavior,
                "DefaultRootObject": "index.html",
                "CustomErrorResponses": error_responses,
                "PriceClass": "PriceClass_100",
                "ViewerCertificate": {"CloudFrontDefaultCertificate": True},
                "HttpVersion": "http2",
                "IsIPV6Enabled": True,
            }
        )
        found = resp["Distribution"]
        dist_id = found["Id"]
    env["CLOUDFRONT_DISTRIBUTION_ID"] = dist_id
    env["CLOUDFRONT_DOMAIN"] = found["DomainName"]
    log.info("cloudfront ready: %s -> %s", dist_id, env["CLOUDFRONT_DOMAIN"])
    return env["CLOUDFRONT_DOMAIN"]


# ---------------------------------------------------------------------------
# EventBridge prewarm rule (rate(4 minutes) -> backend Lambda /health)
# ---------------------------------------------------------------------------


def ensure_prewarm_rule(env: dict[str, str]) -> None:
    """Hit the backend Lambda every 4 min so cold starts don't spike during demo."""
    region = env["AWS_REGION"]
    rule_name = env.get("PREWARM_RULE_NAME", "guardianrack-backend-prewarm")
    schedule = env.get("PREWARM_SCHEDULE", "rate(4 minutes)")
    backend_arn = env.get("BACKEND_LAMBDA_ARN")
    if not backend_arn:
        log.warning("BACKEND_LAMBDA_ARN missing; skipping prewarm rule")
        return

    events = boto3.client("events", region_name=region)
    log.info("ensuring EventBridge rule %s (%s)", rule_name, schedule)
    events.put_rule(Name=rule_name, ScheduleExpression=schedule, State="ENABLED")
    # Mangum-friendly Function URL synthetic event with /health path.
    target_input = json.dumps({
        "version": "2.0",
        "rawPath": "/health",
        "requestContext": {
            "http": {"method": "GET", "path": "/health", "protocol": "HTTP/1.1"},
        },
        "headers": {"host": "prewarm.local"},
    })
    events.put_targets(
        Rule=rule_name,
        Targets=[{"Id": "backend", "Arn": backend_arn, "Input": target_input}],
    )
    lam = boto3.client("lambda", region_name=region)
    try:
        lam.add_permission(
            FunctionName=env.get("BACKEND_LAMBDA_NAME", "guardianrack-backend"),
            StatementId="EventBridgePrewarmInvoke",
            Action="lambda:InvokeFunction",
            Principal="events.amazonaws.com",
            SourceArn=f"arn:aws:events:{region}:{env['AWS_ACCOUNT_ID']}:rule/{rule_name}",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ResourceConflictException":
            raise


# ---------------------------------------------------------------------------
# Frontend build + sync to S3 + CloudFront invalidation
# ---------------------------------------------------------------------------


def frontend_sync(env: dict[str, str]) -> None:
    """Run npm run build with VITE_API_BASE, sync dist/ to S3, invalidate CloudFront."""
    import subprocess

    project_root = HERE.parent
    frontend_dir = project_root / "frontend"
    if not (frontend_dir / "package.json").exists():
        raise SystemExit("frontend/package.json not found")

    backend_url = env.get("BACKEND_FUNCTION_URL")
    if not backend_url:
        raise SystemExit("BACKEND_FUNCTION_URL not set; deploy the backend Lambda first")
    bucket = env.get("WEB_BUCKET") or f"guardianrack-web-{env['AWS_ACCOUNT_ID']}"
    dist_id = env.get("CLOUDFRONT_DISTRIBUTION_ID")

    log.info("building frontend with VITE_API_BASE=%s", backend_url)
    build_env = os.environ.copy()
    build_env["VITE_API_BASE"] = backend_url
    subprocess.run(["npm", "run", "build"], cwd=str(frontend_dir), env=build_env, check=True, shell=os.name == "nt")

    log.info("aws s3 sync dist/ -> s3://%s/", bucket)
    subprocess.run(
        ["aws", "s3", "sync", "dist/", f"s3://{bucket}/", "--delete", "--region", env["AWS_REGION"]],
        cwd=str(frontend_dir), check=True,
    )
    if dist_id:
        log.info("creating cloudfront invalidation /*")
        subprocess.run(
            ["aws", "cloudfront", "create-invalidation", "--distribution-id", dist_id, "--paths", "/*"],
            check=True,
        )


# ---------------------------------------------------------------------------
# Vision EC2 (AWS-only redesign — replaces the Cloudflare Tunnel + Mac mini path)
# ---------------------------------------------------------------------------
#
# t3.xlarge in default VPC, public Elastic IP, security group allows :8001
# from anywhere with X-API-Key auth on the vision service. EventBridge alarm
# stops the instance when CPUUtilization < threshold for N minutes (saves
# lab credit between demos). YOLO weights uploaded to S3 once via
# `--upload-vision-weights`; user-data downloads them on first boot.


VISION_WEIGHTS_S3_PREFIX = "vision-weights"
VISION_LOCAL_WEIGHTS = (
    "vision/artifacts/yolo11s-kaggle-latest/best.pt"
)
REPO_TARBALL_S3_PREFIX = "repo"
REPO_TARBALL_LATEST_KEY = f"{REPO_TARBALL_S3_PREFIX}/latest.tar.gz"


def upload_repo_tarball(env: dict[str, str]) -> str:
    """Pack HEAD into a tarball, upload to S3 for EC2 user-data to fetch.

    Avoids needing GitHub credentials on the EC2 (the gttthuang/Guardian-Rack
    repo is private). Re-runnable: every push of code changes followed by
    `--push-code` re-uploads `latest.tar.gz` so a `git pull`-equivalent on the
    EC2 is just `aws s3 cp s3://.../latest.tar.gz - | tar xzf -`.

    Strategy: `git archive HEAD` if working tree is clean; otherwise tar the
    working tree directly so uncommitted edits land on the EC2 too.
    """
    import subprocess

    project_root = HERE.parent
    bucket = env["S3_BUCKET"]
    sha = "manual"
    try:
        sha = subprocess.check_output(
            ["git", "-C", str(project_root), "rev-parse", "--short", "HEAD"],
            text=True,
        ).strip()
    except Exception:
        log.warning("could not resolve git sha; using 'manual' tag")

    sha_key = f"{REPO_TARBALL_S3_PREFIX}/guardian-rack-{sha}.tar.gz"
    tmp = project_root / ".repo-bundle.tar.gz"
    try:
        try:
            dirty = bool(subprocess.check_output(
                ["git", "-C", str(project_root), "status", "--porcelain"],
                text=True,
            ).strip())
        except Exception:
            dirty = True

        if dirty:
            log.info("packing working tree (dirty) -> %s", tmp.name)
            # Use git ls-files + tar to respect .gitignore, then add untracked-but-needed files.
            # Simpler: tar the whole tree but exclude heavy/junk dirs.
            subprocess.run(
                [
                    "tar", "-czf", str(tmp),
                    "--exclude=.git", "--exclude=.venv", "--exclude=node_modules",
                    "--exclude=__pycache__", "--exclude=.pytest_cache",
                    "--exclude=frontend/dist", "--exclude=guardian_dev.db",
                    "--exclude=vision/runs", "--exclude=vision/datasets",
                    "--exclude=backend/app/static_uploads",
                    "--exclude=.repo-bundle.tar.gz",
                    "-C", str(project_root), ".",
                ],
                check=True,
            )
        else:
            log.info("packing git HEAD %s -> %s", sha, tmp.name)
            subprocess.run(
                [
                    "git", "-C", str(project_root),
                    "archive", "--format=tar.gz", "-o", str(tmp), "HEAD",
                ],
                check=True,
            )
        s3 = boto3.client("s3", region_name=env["AWS_REGION"])
        log.info("uploading -> s3://%s/%s", bucket, REPO_TARBALL_LATEST_KEY)
        s3.upload_file(str(tmp), bucket, REPO_TARBALL_LATEST_KEY)
        log.info("uploading -> s3://%s/%s (immutable copy)", bucket, sha_key)
        s3.upload_file(str(tmp), bucket, sha_key)
    finally:
        if tmp.exists():
            tmp.unlink()
    return f"s3://{bucket}/{REPO_TARBALL_LATEST_KEY}"


def _latest_al2023_ami(region: str) -> str:
    """Resolve the most recent x86_64 Amazon Linux 2023 AMI via SSM public parameters."""
    ssm = boto3.client("ssm", region_name=region)
    param = ssm.get_parameter(Name="/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64")
    return param["Parameter"]["Value"]


def _ensure_vision_security_group(env: dict[str, str]) -> str:
    region = env["AWS_REGION"]
    sg_name = env.get("VISION_SG_NAME", "guardianrack-vision-sg")
    ec2 = boto3.client("ec2", region_name=region)
    vpcs = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])["Vpcs"]
    if not vpcs:
        raise SystemExit("voclabs default VPC not found; cannot place vision EC2")
    vpc_id = vpcs[0]["VpcId"]

    existing = ec2.describe_security_groups(
        Filters=[
            {"Name": "vpc-id", "Values": [vpc_id]},
            {"Name": "group-name", "Values": [sg_name]},
        ]
    )["SecurityGroups"]
    if existing:
        sg_id = existing[0]["GroupId"]
        log.info("vision SG %s already exists: %s", sg_name, sg_id)
    else:
        log.info("creating vision SG %s in vpc %s", sg_name, vpc_id)
        sg_id = ec2.create_security_group(
            GroupName=sg_name,
            Description="GuardianRack vision EC2 :8001 ingress (X-API-Key gated) + SSH",
            VpcId=vpc_id,
        )["GroupId"]

    for rule in (
        {"FromPort": 8001, "ToPort": 8001, "Description": "vision FastAPI :8001"},
        {"FromPort": 22, "ToPort": 22, "Description": "ssh for debug"},
    ):
        try:
            ec2.authorize_security_group_ingress(
                GroupId=sg_id,
                IpPermissions=[{
                    "IpProtocol": "tcp",
                    "FromPort": rule["FromPort"],
                    "ToPort": rule["ToPort"],
                    "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": rule["Description"]}],
                }],
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "InvalidPermission.Duplicate":
                raise
    return sg_id


def upload_vision_weights(env: dict[str, str]) -> str:
    """Upload local YOLO best.pt to s3://<event-bucket>/vision-weights/best.pt for EC2 to fetch."""
    project_root = HERE.parent
    weights_path = project_root / VISION_LOCAL_WEIGHTS
    if not weights_path.exists():
        raise SystemExit(
            f"YOLO weights not found at {weights_path}. "
            "Train them or download from Kaggle artifact first."
        )
    bucket = env["S3_BUCKET"]
    key = f"{VISION_WEIGHTS_S3_PREFIX}/best.pt"
    s3 = boto3.client("s3", region_name=env["AWS_REGION"])
    log.info("uploading %s -> s3://%s/%s", weights_path.name, bucket, key)
    s3.upload_file(str(weights_path), bucket, key)
    return f"s3://{bucket}/{key}"


def _vision_user_data(env: dict[str, str]) -> str:
    """Cloud-init / shell script that runs once on first instance boot.

    Sets up Python 3.12, clones the repo, installs vision/requirements.txt,
    downloads YOLO weights from S3, registers a systemd unit that auto-starts
    the vision uvicorn on boot. Subsequent stop/start cycles skip all of this
    because the systemd unit is already enabled.
    """
    api_key = env.get("VISION_API_KEY", "").strip()
    bucket = env["S3_BUCKET"]
    repo_url = env.get("VISION_REPO_URL", "https://github.com/gttthuang/Guardian-Rack.git")
    repo_ref = env.get("VISION_REPO_REF", "dev/aws-deploy")
    weights_key = f"{VISION_WEIGHTS_S3_PREFIX}/best.pt"
    weights_dest = "/opt/Guardian-Rack/vision/artifacts/yolo11s-kaggle-latest/best.pt"
    return f"""#!/bin/bash
set -euxo pipefail

# Run as root via cloud-init.
exec > /var/log/guardianrack-bootstrap.log 2>&1

dnf update -y
dnf install -y git python3.12 python3.12-pip awscli tar gzip

# Repo
cd /opt
if [ ! -d Guardian-Rack ]; then
  git clone --depth 1 --branch {repo_ref} {repo_url} Guardian-Rack
fi
cd Guardian-Rack

# venv + deps
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r vision/requirements.txt

# YOLO weights (private S3, fetched via instance role)
mkdir -p vision/artifacts/yolo11s-kaggle-latest
aws s3 cp s3://{bucket}/{weights_key} {weights_dest}

# Pre-warm DINOv2 + CLIP weights into the HF/torch cache so first request is fast.
PYTHONPATH=. .venv/bin/python - <<'PYEOF'
from vision.pipeline import UmbrellaPipeline
pipe = UmbrellaPipeline()
print("pipeline loaded:", pipe.model_version)
PYEOF

# systemd unit for vision/service.py
cat > /etc/systemd/system/guardianrack-vision.service <<'UNIT'
[Unit]
Description=GuardianRack Vision Service
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/Guardian-Rack
Environment=PYTHONPATH=/opt/Guardian-Rack
Environment=VISION_API_KEY={api_key}
ExecStart=/opt/Guardian-Rack/.venv/bin/uvicorn vision.service:app --host 0.0.0.0 --port 8001
Restart=on-failure
RestartSec=10
User=root

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now guardianrack-vision

echo "guardianrack-vision bootstrap complete at $(date -Iseconds)"
"""


def _find_lab_instance_profile(env: dict[str, str]) -> str:
    """voclabs ships a `LabInstanceProfile` that wraps LabRole — use it for the EC2 instance role."""
    region = env["AWS_REGION"]
    iam = boto3.client("iam", region_name=region)
    name = env.get("VISION_INSTANCE_PROFILE", "LabInstanceProfile")
    try:
        iam.get_instance_profile(InstanceProfileName=name)
        log.info("found instance profile: %s", name)
        return name
    except ClientError as exc:
        log.warning(
            "instance profile %s not found (%s). Falling back to launching without one — "
            "S3 weights download will fail; either create the profile manually or re-run "
            "after voclabs restores the default profile.",
            name, exc.response.get("Error", {}).get("Code"),
        )
        return ""


def ensure_vision_ec2(env: dict[str, str]) -> str:
    """Create or reuse the vision EC2 instance, return its public IP (Elastic IP if allocated)."""
    region = env["AWS_REGION"]
    name_tag = env.get("VISION_INSTANCE_NAME", "guardianrack-vision")
    # See note in ensure_single_vm_ec2: voclabs Pvoclabs2 caps at *.large.
    instance_type = env.get("VISION_INSTANCE_TYPE", "t3.large")
    ec2 = boto3.client("ec2", region_name=region)

    # If we already have an instance with this name tag (running OR stopped), reuse it.
    existing = ec2.describe_instances(
        Filters=[
            {"Name": "tag:Name", "Values": [name_tag]},
            {"Name": "instance-state-name", "Values": ["pending", "running", "stopped", "stopping"]},
        ]
    )
    instance_id = None
    for res in existing["Reservations"]:
        for inst in res["Instances"]:
            instance_id = inst["InstanceId"]
            log.info("vision EC2 %s already exists: %s (state=%s)", name_tag, instance_id, inst["State"]["Name"])
            break
        if instance_id:
            break

    sg_id = _ensure_vision_security_group(env)
    profile_name = _find_lab_instance_profile(env)

    if not instance_id:
        ami = _latest_al2023_ami(region)
        log.info("launching vision EC2 (type=%s, AMI=%s)", instance_type, ami)
        run_args: dict = {
            "ImageId": ami,
            "InstanceType": instance_type,
            "MinCount": 1, "MaxCount": 1,
            "SecurityGroupIds": [sg_id],
            "UserData": _vision_user_data(env),
            "BlockDeviceMappings": [{
                "DeviceName": "/dev/xvda",
                "Ebs": {
                    "VolumeSize": 30,
                    "VolumeType": "gp3",
                    "DeleteOnTermination": True,
                    "Encrypted": True,
                },
            }],
            "TagSpecifications": [
                {"ResourceType": "instance", "Tags": [
                    {"Key": "Name", "Value": name_tag},
                    {"Key": "Project", "Value": "GuardianRack"},
                ]},
                {"ResourceType": "volume", "Tags": [
                    {"Key": "Name", "Value": f"{name_tag}-root"},
                    {"Key": "Project", "Value": "GuardianRack"},
                ]},
            ],
            "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled"},
            "CreditSpecification": {"CpuCredits": "unlimited"},
        }
        if env.get("VISION_KEY_PAIR_NAME"):
            run_args["KeyName"] = env["VISION_KEY_PAIR_NAME"]
        if profile_name:
            run_args["IamInstanceProfile"] = {"Name": profile_name}
        instance_id = ec2.run_instances(**run_args)["Instances"][0]["InstanceId"]
        log.info("waiting for instance %s to become running", instance_id)
        ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])

    env["VISION_INSTANCE_ID"] = instance_id
    public_ip = _ensure_vision_eip(env, instance_id)
    log.warning(
        "vision EC2 first-boot user-data is now running asynchronously — model + dependency "
        "install takes 5-10 min on first launch. Tail /var/log/guardianrack-bootstrap.log via "
        "Session Manager. Subsequent stop/start cycles are ~30s with the same EBS volume.",
    )
    return public_ip


def _ensure_vision_eip(env: dict[str, str], instance_id: str) -> str:
    """Allocate (or reuse) an Elastic IP and associate with the instance for stable DNS-free addressing."""
    region = env["AWS_REGION"]
    ec2 = boto3.client("ec2", region_name=region)
    name_tag = env.get("VISION_INSTANCE_NAME", "guardianrack-vision")

    addrs = ec2.describe_addresses(Filters=[{"Name": "tag:Name", "Values": [name_tag]}])["Addresses"]
    if addrs:
        addr = addrs[0]
        log.info("reusing Elastic IP %s (alloc=%s)", addr["PublicIp"], addr["AllocationId"])
        if addr.get("InstanceId") != instance_id:
            ec2.associate_address(AllocationId=addr["AllocationId"], InstanceId=instance_id)
            log.info("associated EIP with %s", instance_id)
        env["VISION_PUBLIC_IP"] = addr["PublicIp"]
        env["VISION_EIP_ALLOC"] = addr["AllocationId"]
        return addr["PublicIp"]

    log.info("allocating Elastic IP")
    alloc = ec2.allocate_address(
        Domain="vpc",
        TagSpecifications=[{"ResourceType": "elastic-ip", "Tags": [
            {"Key": "Name", "Value": name_tag},
            {"Key": "Project", "Value": "GuardianRack"},
        ]}],
    )
    ec2.associate_address(AllocationId=alloc["AllocationId"], InstanceId=instance_id)
    env["VISION_PUBLIC_IP"] = alloc["PublicIp"]
    env["VISION_EIP_ALLOC"] = alloc["AllocationId"]
    log.info("EIP %s associated with %s", alloc["PublicIp"], instance_id)
    return alloc["PublicIp"]


def ensure_vision_idle_stop_alarm(env: dict[str, str]) -> None:
    """CloudWatch alarm: stop the vision EC2 when CPU < threshold for N minutes."""
    region = env["AWS_REGION"]
    instance_id = env.get("VISION_INSTANCE_ID")
    if not instance_id:
        log.warning("VISION_INSTANCE_ID missing; skipping idle-stop alarm")
        return
    name = env.get("VISION_IDLE_STOP_RULE_NAME", f"guardianrack-vision-idle-stop-{instance_id}")
    threshold = float(env.get("VISION_IDLE_CPU_PCT", "5"))
    minutes = int(env.get("VISION_IDLE_MINUTES", "60"))
    cw = boto3.client("cloudwatch", region_name=region)
    log.info(
        "ensuring CloudWatch alarm: stop instance %s when CPU < %s%% for %s min",
        instance_id, threshold, minutes,
    )
    cw.put_metric_alarm(
        AlarmName=name,
        AlarmDescription="Auto-stop GuardianRack vision EC2 when CPU is idle (saves lab credit).",
        ActionsEnabled=True,
        MetricName="CPUUtilization",
        Namespace="AWS/EC2",
        Statistic="Average",
        Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
        Period=300,
        EvaluationPeriods=max(1, minutes // 5),
        Threshold=threshold,
        ComparisonOperator="LessThanThreshold",
        TreatMissingData="notBreaching",
        AlarmActions=[f"arn:aws:automate:{region}:ec2:stop"],
    )


def start_vision(env: dict[str, str]) -> str:
    """Start the vision EC2 instance and wait until it's reachable on :8001."""
    region = env["AWS_REGION"]
    name_tag = env.get("VISION_INSTANCE_NAME", "guardianrack-vision")
    ec2 = boto3.client("ec2", region_name=region)
    instances = ec2.describe_instances(
        Filters=[{"Name": "tag:Name", "Values": [name_tag]}],
    )
    instance_id = None
    for res in instances["Reservations"]:
        for inst in res["Instances"]:
            instance_id = inst["InstanceId"]
            break
        if instance_id:
            break
    if not instance_id:
        raise SystemExit(f"no instance with tag Name={name_tag} found; run --step vision-ec2 first")

    log.info("starting %s", instance_id)
    ec2.start_instances(InstanceIds=[instance_id])
    ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
    public_ip = _ensure_vision_eip(env, instance_id)
    log.info("vision EC2 running at %s. Service may take ~30-60s for systemd unit + uvicorn to be ready.", public_ip)
    return public_ip


def stop_vision(env: dict[str, str]) -> None:
    """Stop the vision EC2 instance (Elastic IP stays allocated, EBS preserved)."""
    region = env["AWS_REGION"]
    name_tag = env.get("VISION_INSTANCE_NAME", "guardianrack-vision")
    ec2 = boto3.client("ec2", region_name=region)
    instances = ec2.describe_instances(
        Filters=[{"Name": "tag:Name", "Values": [name_tag]}],
    )
    instance_ids = [
        inst["InstanceId"]
        for res in instances["Reservations"]
        for inst in res["Instances"]
        if inst["State"]["Name"] in {"pending", "running"}
    ]
    if not instance_ids:
        log.info("no running vision EC2 instance with tag %s; nothing to stop", name_tag)
        return
    log.info("stopping %s", instance_ids)
    ec2.stop_instances(InstanceIds=instance_ids)


# ---------------------------------------------------------------------------
# Single-VM "everything on one EC2" demo path
# ---------------------------------------------------------------------------
#
# This is the simplest possible deploy: clone the repo onto a t3.xlarge,
# run vision + backend uvicorn as systemd units on localhost ports, build
# the SPA to dist/, serve everything through nginx :80. Mirrors what
# `docs/manual-test-guide.md` describes for laptop dev. Drops every Lambda /
# RDS / CloudFront / ECR moving part because demo doesn't need them.
#
# Run with: `python infra/deploy.py --step single-vm`
# Result:   `http://<ELASTIC_IP>/checkin` works on phones over LTE.


def _ensure_single_vm_security_group(env: dict[str, str]) -> str:
    """Open :80 + :22 from anywhere on the default VPC."""
    region = env["AWS_REGION"]
    sg_name = env.get("SINGLE_VM_SG_NAME", "guardianrack-demo-sg")
    ec2 = boto3.client("ec2", region_name=region)
    vpcs = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])["Vpcs"]
    if not vpcs:
        raise SystemExit("voclabs default VPC not found; cannot place single-VM EC2")
    vpc_id = vpcs[0]["VpcId"]

    existing = ec2.describe_security_groups(
        Filters=[
            {"Name": "vpc-id", "Values": [vpc_id]},
            {"Name": "group-name", "Values": [sg_name]},
        ]
    )["SecurityGroups"]
    if existing:
        sg_id = existing[0]["GroupId"]
        log.info("single-VM SG %s already exists: %s", sg_name, sg_id)
    else:
        log.info("creating single-VM SG %s in vpc %s", sg_name, vpc_id)
        sg_id = ec2.create_security_group(
            GroupName=sg_name,
            Description="GuardianRack single-VM demo: nginx :80 + ssh",
            VpcId=vpc_id,
        )["GroupId"]

    for rule in (
        {"FromPort": 80, "ToPort": 80, "Description": "nginx http"},
        {"FromPort": 22, "ToPort": 22, "Description": "ssh for debug"},
    ):
        try:
            ec2.authorize_security_group_ingress(
                GroupId=sg_id,
                IpPermissions=[{
                    "IpProtocol": "tcp",
                    "FromPort": rule["FromPort"],
                    "ToPort": rule["ToPort"],
                    "IpRanges": [{"CidrIp": "0.0.0.0/0", "Description": rule["Description"]}],
                }],
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "InvalidPermission.Duplicate":
                raise
    return sg_id


def _single_vm_user_data(env: dict[str, str]) -> str:
    """Cloud-init that does the manual-test-guide.md flow unattended.

    Phases:
      1. system packages (Python 3.12, Node 20, git, nginx)
      2. clone GuardianRack repo
      3. Python venv + backend + vision deps + YOLO weights from S3
      4. pre-warm DINOv2/CLIP via pipeline import
      5. npm install + npm run build with VITE_API_BASE='' (same-origin)
      6. reset SQLite DB
      7. systemd units for vision (:8001 localhost) + backend (:8000 localhost)
      8. nginx config: / -> dist/, /api/* + /uploads/* -> :8000

    All paths under /opt/Guardian-Rack. Logs to /var/log/guardianrack-bootstrap.log.
    """
    bucket = env["S3_BUCKET"]
    weights_key = f"{VISION_WEIGHTS_S3_PREFIX}/best.pt"
    weights_dest = "/opt/Guardian-Rack/vision/artifacts/yolo11s-kaggle-latest/best.pt"
    repo_key = REPO_TARBALL_LATEST_KEY
    sns_topic_arn = env.get("SNS_ALERT_TOPIC_ARN", "")
    aws_region = env["AWS_REGION"]
    iot_topic_prefix = env.get("IOT_TOPIC_PREFIX", "guardianrack")
    return f"""#!/bin/bash
set -euxo pipefail

exec > /var/log/guardianrack-bootstrap.log 2>&1
echo "guardianrack single-vm bootstrap starting at $(date -Iseconds)"

# --- 1. system packages -----------------------------------------------------
dnf update -y
# Core: python3.12 + nginx + tar.
# OpenCV runtime: opencv-python (transitive via ultralytics) needs mesa-libGL
# + libxcb at *load time* even on a headless box — without them every import
# of cv2 / ultralytics raises "libxcb.so.1: cannot open shared object file".
# The alternative would be opencv-python-headless in vision/requirements.txt
# but ultralytics already pulled in the GUI build.
dnf install -y python3.12 python3.12-pip awscli tar gzip nginx \
               mesa-libGL libxcb libglvnd-glx libgomp

# Node.js 20 from NodeSource
curl -fsSL https://rpm.nodesource.com/setup_20.x | bash -
dnf install -y nodejs

# --- 2. download repo tarball from S3 (private repo workaround) -------------
# Backend Lambda forwarder + this EC2 share the same LabInstanceProfile, so
# `aws s3 cp` on a private bucket prefix is the simplest way to ship the code.
mkdir -p /opt/Guardian-Rack
cd /opt/Guardian-Rack
aws s3 cp s3://{bucket}/{repo_key} /tmp/guardian-rack.tar.gz
tar xzf /tmp/guardian-rack.tar.gz -C /opt/Guardian-Rack
chown -R root:root /opt/Guardian-Rack

# --- 3. python venv + deps + YOLO weights -----------------------------------
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r vision/requirements.txt
.venv/bin/pip install -r backend/requirements.txt

mkdir -p vision/artifacts/yolo11s-kaggle-latest
aws s3 cp s3://{bucket}/{weights_key} {weights_dest}

# --- 4. pre-warm DINOv2 + CLIP cache so first request is fast ---------------
PYTHONPATH=. .venv/bin/python - <<'PYEOF'
from vision.pipeline import UmbrellaPipeline
pipe = UmbrellaPipeline()
print("pipeline loaded:", pipe.model_version)
PYEOF

# --- 5. frontend build (same-origin so nginx can route /api/*) --------------
cd frontend
VITE_API_BASE="" npm install
VITE_API_BASE="" npm run build
cd ..

# --- 6. SQLite db bootstrap -------------------------------------------------
PYTHONPATH=backend DATABASE_URL="sqlite:////opt/Guardian-Rack/guardian_dev.db" \
  .venv/bin/python -m scripts.reset_db

# --- 7. systemd units -------------------------------------------------------
cat > /etc/systemd/system/guardianrack-vision.service <<'UNIT'
[Unit]
Description=GuardianRack Vision Service (DINOv2 + YOLO)
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/Guardian-Rack
Environment=PYTHONPATH=/opt/Guardian-Rack
ExecStart=/opt/Guardian-Rack/.venv/bin/uvicorn vision.service:app --host 127.0.0.1 --port 8001
Restart=on-failure
RestartSec=10
User=root

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/guardianrack-backend.service <<UNIT
[Unit]
Description=GuardianRack Backend (FastAPI)
After=network-online.target guardianrack-vision.service

[Service]
Type=simple
WorkingDirectory=/opt/Guardian-Rack
Environment=PYTHONPATH=/opt/Guardian-Rack/backend
Environment=DATABASE_URL=sqlite:////opt/Guardian-Rack/guardian_dev.db
Environment=USE_AWS={"true" if sns_topic_arn else "false"}
Environment=AWS_REGION={aws_region}
Environment=AWS_S3_BUCKET={bucket}
Environment=VISION_SERVICE_URL=http://127.0.0.1:8001
Environment=SNS_ALERT_TOPIC_ARN={sns_topic_arn}
Environment=IOT_TOPIC_PREFIX={iot_topic_prefix}
Environment=UPLOAD_DIR=/opt/Guardian-Rack/backend/app/static_uploads
Environment=CORS_ORIGINS=
ExecStart=/opt/Guardian-Rack/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=on-failure
RestartSec=10
User=root

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now guardianrack-vision
systemctl enable --now guardianrack-backend

# --- 8. nginx config --------------------------------------------------------
cat > /etc/nginx/conf.d/guardianrack.conf <<'NGINX'
server {{
  listen 80 default_server;
  server_name _;
  root /opt/Guardian-Rack/frontend/dist;

  # Phone photos can be 1-5MB; default 1m is too small.
  client_max_body_size 20m;

  # SPA fallback: any unknown path serves index.html so React Router works.
  location / {{
    try_files $uri $uri/ /index.html;
  }}

  # Backend FastAPI on 127.0.0.1:8000
  location /api/ {{
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 60s;
  }}

  # Backend serves /uploads/* via FastAPI StaticFiles mount.
  location /uploads/ {{
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
  }}

  # FastAPI auto-docs (handy for debugging).
  location /docs {{
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
  }}
  location /openapi.json {{
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
  }}
  location /health {{
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
  }}
}}
NGINX

# AL2023 ships an inline server block on :80 inside the http section. Two
# default_server directives = duplicate-listen emerg, nginx refuses to start.
# Replace the whole nginx.conf with a clean version that only includes
# conf.d/ — our guardianrack.conf carries the real server block. Tried
# sed-out approach first, but over-matches and eats the http closing brace.
cat > /etc/nginx/nginx.conf <<'NGINXMAIN'
user nginx;
worker_processes auto;
error_log /var/log/nginx/error.log notice;
pid /run/nginx.pid;

include /usr/share/nginx/modules/*.conf;

events {{
    worker_connections 1024;
}}

http {{
    log_format  main  '$remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent "$http_referer" "$http_user_agent"';
    access_log  /var/log/nginx/access.log  main;

    sendfile            on;
    tcp_nopush          on;
    keepalive_timeout   65;
    types_hash_max_size 4096;

    include             /etc/nginx/mime.types;
    default_type        application/octet-stream;

    include /etc/nginx/conf.d/*.conf;
}}
NGINXMAIN

systemctl enable --now nginx
nginx -t && systemctl reload nginx

echo "guardianrack single-vm bootstrap complete at $(date -Iseconds)"
"""


def ensure_single_vm_ec2(env: dict[str, str]) -> str:
    """Provision the single demo EC2: t3.xlarge + EIP + nginx :80."""
    region = env["AWS_REGION"]
    name_tag = env.get("SINGLE_VM_INSTANCE_NAME", "guardianrack-demo")
    # voclabs Pvoclabs2 explicitly denies t3.xlarge despite the Foundation Services
    # Guide listing it. Confirmed via dry-run on 2026-05-08 — only sizes through
    # `*.large` are allowed. t3.large = 2 vCPU / 8 GB RAM is enough for our vision
    # pipeline (~2.5 GB after model load) but inference is ~4-5 s instead of ~3 s.
    instance_type = env.get("SINGLE_VM_INSTANCE_TYPE", "t3.large")
    ec2 = boto3.client("ec2", region_name=region)

    # Reuse if already exists by tag.
    existing = ec2.describe_instances(
        Filters=[
            {"Name": "tag:Name", "Values": [name_tag]},
            {"Name": "instance-state-name", "Values": ["pending", "running", "stopped", "stopping"]},
        ]
    )
    instance_id = None
    for res in existing["Reservations"]:
        for inst in res["Instances"]:
            instance_id = inst["InstanceId"]
            log.info("single-VM EC2 %s already exists: %s (state=%s)", name_tag, instance_id, inst["State"]["Name"])
            break
        if instance_id:
            break

    sg_id = _ensure_single_vm_security_group(env)
    profile_name = _find_lab_instance_profile(env)

    if not instance_id:
        ami = _latest_al2023_ami(region)
        log.info("launching single-VM EC2 (type=%s, AMI=%s)", instance_type, ami)
        run_args: dict = {
            "ImageId": ami,
            "InstanceType": instance_type,
            "MinCount": 1, "MaxCount": 1,
            "SecurityGroupIds": [sg_id],
            "UserData": _single_vm_user_data(env),
            "BlockDeviceMappings": [{
                "DeviceName": "/dev/xvda",
                "Ebs": {
                    "VolumeSize": 30,
                    "VolumeType": "gp3",
                    "DeleteOnTermination": True,
                    "Encrypted": True,
                },
            }],
            "TagSpecifications": [
                {"ResourceType": "instance", "Tags": [
                    {"Key": "Name", "Value": name_tag},
                    {"Key": "Project", "Value": "GuardianRack"},
                    {"Key": "Role", "Value": "single-vm-demo"},
                ]},
                {"ResourceType": "volume", "Tags": [
                    {"Key": "Name", "Value": f"{name_tag}-root"},
                    {"Key": "Project", "Value": "GuardianRack"},
                ]},
            ],
            "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled"},
            "CreditSpecification": {"CpuCredits": "unlimited"},
        }
        if env.get("VISION_KEY_PAIR_NAME"):
            run_args["KeyName"] = env["VISION_KEY_PAIR_NAME"]
        if profile_name:
            run_args["IamInstanceProfile"] = {"Name": profile_name}
        instance_id = ec2.run_instances(**run_args)["Instances"][0]["InstanceId"]
        log.info("waiting for instance %s to become running", instance_id)
        ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])

    env["SINGLE_VM_INSTANCE_ID"] = instance_id

    # Allocate / reuse Elastic IP keyed by the same Name tag (separate from vision EIP).
    addrs = ec2.describe_addresses(Filters=[{"Name": "tag:Name", "Values": [name_tag]}])["Addresses"]
    if addrs:
        addr = addrs[0]
        log.info("reusing Elastic IP %s for single-VM", addr["PublicIp"])
        if addr.get("InstanceId") != instance_id:
            ec2.associate_address(AllocationId=addr["AllocationId"], InstanceId=instance_id)
        public_ip = addr["PublicIp"]
    else:
        log.info("allocating Elastic IP for single-VM")
        alloc = ec2.allocate_address(
            Domain="vpc",
            TagSpecifications=[{"ResourceType": "elastic-ip", "Tags": [
                {"Key": "Name", "Value": name_tag},
                {"Key": "Project", "Value": "GuardianRack"},
            ]}],
        )
        ec2.associate_address(AllocationId=alloc["AllocationId"], InstanceId=instance_id)
        public_ip = alloc["PublicIp"]

    env["SINGLE_VM_PUBLIC_IP"] = public_ip
    log.warning(
        "single-VM EC2 user-data is now running asynchronously. "
        "First boot takes ~8-12 min (apt + npm install + DINO pre-warm). "
        "Tail /var/log/guardianrack-bootstrap.log via Session Manager (`aws ssm start-session --target %s`). "
        "Demo URL when ready: http://%s/checkin",
        instance_id, public_ip,
    )
    return public_ip


def start_single_vm(env: dict[str, str]) -> str:
    """Start (or wake) the single-VM EC2; return its EIP."""
    region = env["AWS_REGION"]
    name_tag = env.get("SINGLE_VM_INSTANCE_NAME", "guardianrack-demo")
    ec2 = boto3.client("ec2", region_name=region)
    instances = ec2.describe_instances(
        Filters=[{"Name": "tag:Name", "Values": [name_tag]}],
    )
    instance_id = None
    for res in instances["Reservations"]:
        for inst in res["Instances"]:
            instance_id = inst["InstanceId"]
            break
        if instance_id:
            break
    if not instance_id:
        raise SystemExit(f"no single-VM instance with tag Name={name_tag}; run --step single-vm first")
    ec2.start_instances(InstanceIds=[instance_id])
    ec2.get_waiter("instance_running").wait(InstanceIds=[instance_id])
    addrs = ec2.describe_addresses(Filters=[{"Name": "tag:Name", "Values": [name_tag]}])["Addresses"]
    if addrs and addrs[0].get("InstanceId") != instance_id:
        ec2.associate_address(AllocationId=addrs[0]["AllocationId"], InstanceId=instance_id)
    public_ip = addrs[0]["PublicIp"] if addrs else ""
    env["SINGLE_VM_PUBLIC_IP"] = public_ip
    log.info("single-VM running at http://%s/ (allow ~30-60s for systemd units to settle)", public_ip)
    return public_ip


def push_code_to_running_vm(env: dict[str, str]) -> None:
    """SSM the running single-VM to re-download the latest tarball + restart services."""
    region = env["AWS_REGION"]
    name_tag = env.get("SINGLE_VM_INSTANCE_NAME", "guardianrack-demo")
    bucket = env["S3_BUCKET"]
    ec2 = boto3.client("ec2", region_name=region)
    instances = ec2.describe_instances(
        Filters=[
            {"Name": "tag:Name", "Values": [name_tag]},
            {"Name": "instance-state-name", "Values": ["running"]},
        ]
    )
    instance_id = None
    for res in instances["Reservations"]:
        for inst in res["Instances"]:
            instance_id = inst["InstanceId"]
            break
        if instance_id:
            break
    if not instance_id:
        log.info("no running single-VM; tarball uploaded but no live instance to refresh")
        return

    ssm = boto3.client("ssm", region_name=region)
    cmds = [
        "set -euxo pipefail",
        "cd /opt/Guardian-Rack",
        f"aws s3 cp s3://{bucket}/{REPO_TARBALL_LATEST_KEY} /tmp/guardian-rack.tar.gz",
        "tar xzf /tmp/guardian-rack.tar.gz -C /opt/Guardian-Rack",
        "chown -R root:root /opt/Guardian-Rack",
        # If frontend changed, rebuild it
        "( cd frontend && VITE_API_BASE='' npm install --silent && VITE_API_BASE='' npm run build )",
        "systemctl restart guardianrack-vision guardianrack-backend",
        "nginx -t && systemctl reload nginx",
        "echo 'push-code complete'",
    ]
    log.info("SSM-pushing tarball + restarting services on %s", instance_id)
    resp = ssm.send_command(
        InstanceIds=[instance_id],
        DocumentName="AWS-RunShellScript",
        Parameters={"commands": cmds, "executionTimeout": ["600"]},
    )
    log.info("SSM command id: %s (poll status with `aws ssm get-command-invocation`)", resp["Command"]["CommandId"])


def stop_single_vm(env: dict[str, str]) -> None:
    """Stop the single-VM EC2 (preserves EBS + EIP)."""
    region = env["AWS_REGION"]
    name_tag = env.get("SINGLE_VM_INSTANCE_NAME", "guardianrack-demo")
    ec2 = boto3.client("ec2", region_name=region)
    instances = ec2.describe_instances(
        Filters=[{"Name": "tag:Name", "Values": [name_tag]}],
    )
    instance_ids = [
        inst["InstanceId"]
        for res in instances["Reservations"]
        for inst in res["Instances"]
        if inst["State"]["Name"] in {"pending", "running"}
    ]
    if not instance_ids:
        log.info("no running single-VM with tag %s; nothing to stop", name_tag)
        return
    log.info("stopping %s", instance_ids)
    ec2.stop_instances(InstanceIds=instance_ids)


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
    """Full deploy: existing event-ingestion stack + new backend / SPA / RDS pieces."""
    assert_voclabs(env)
    # Existing event-ingestion stack
    ensure_bucket(env)
    ensure_dlq(env)
    ensure_lambda(env)
    ensure_lambda_iot_permission(env, env["IOT_RULE_PI_EVENTS"], "iot-invoke-pi-events")
    ensure_lambda_iot_permission(env, env["IOT_RULE_UPLOAD_REQUEST"], "iot-invoke-upload-request")
    ensure_iot_rule(env, env["IOT_RULE_PI_EVENTS"], IOT_DIR / "rule_pi_events.json")
    ensure_iot_rule(env, env["IOT_RULE_UPLOAD_REQUEST"], IOT_DIR / "rule_upload_request.json")
    ensure_sns_alert_topic(env)
    verify_ses(env)  # best-effort; voclabs blocks SES but kept for non-lab accounts

    # New AWS deployment stack (RDS, vision EC2, backend Lambda, SPA, CloudFront, prewarm).
    if env.get("RDS_MASTER_PASSWORD"):
        ensure_rds(env)
    else:
        log.info("RDS_MASTER_PASSWORD not set; skipping RDS provisioning")
    ensure_web_bucket(env)
    ensure_cloudfront(env)

    # Vision tier (AWS-only redesign): EC2 t3.xlarge + EIP + idle-stop alarm.
    # Requires VISION_API_KEY and pre-uploaded YOLO weights in S3 (run
    # `--upload-vision-weights` once before the first deploy).
    if env.get("VISION_API_KEY"):
        try:
            ensure_vision_ec2(env)
            ensure_vision_idle_stop_alarm(env)
        except Exception as exc:
            log.warning("vision EC2 provisioning failed (continuing): %s", exc)
    else:
        log.info("VISION_API_KEY not set; skipping vision EC2 provisioning")

    if not env.get("BACKEND_IMAGE_URI") and (HERE.parent / "backend" / "Dockerfile.lambda").exists():
        build_and_push_backend_image(env)
    if env.get("DATABASE_URL") and env.get("BACKEND_IMAGE_URI"):
        ensure_backend_lambda(env)
        # Point Pi forwarder Lambda at the new backend Function URL.
        env["BACKEND_URL"] = env["BACKEND_FUNCTION_URL"]
        lam = boto3.client("lambda", region_name=env["AWS_REGION"])
        log.info("repointing Pi forwarder %s BACKEND_URL=%s", env["LAMBDA_FUNCTION_NAME"], env["BACKEND_URL"])
        lam.update_function_configuration(
            FunctionName=env["LAMBDA_FUNCTION_NAME"],
            Environment={"Variables": lambda_env(env)},
        )
        _wait_lambda_idle(lam, env["LAMBDA_FUNCTION_NAME"])
        ensure_prewarm_rule(env)
    else:
        log.info(
            "skipping backend Lambda provisioning (DATABASE_URL=%s, BACKEND_IMAGE_URI=%s)",
            bool(env.get("DATABASE_URL")), bool(env.get("BACKEND_IMAGE_URI")),
        )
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
        "RDS_ENDPOINT", "RDS_PORT",
        "ECR_REPO_URI", "BACKEND_IMAGE_URI",
        "BACKEND_LAMBDA_ARN", "BACKEND_FUNCTION_URL",
        "WEB_BUCKET", "CLOUDFRONT_DISTRIBUTION_ID", "CLOUDFRONT_DOMAIN",
        "VISION_INSTANCE_ID", "VISION_PUBLIC_IP",
        "SINGLE_VM_INSTANCE_ID", "SINGLE_VM_PUBLIC_IP",
    ):
        v = env.get(k, "(unset)")
        # Hide DATABASE_URL master password
        if k == "DATABASE_URL" and v != "(unset)":
            v = "(set; sslmode=require)"
        print(f"  {k:25s} = {v}")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy GuardianRack AWS stack (voclabs friendly).")
    parser.add_argument(
        "--step",
        choices=[
            "bucket", "dlq", "lambda", "rules", "sns", "ses",
            "rds", "ecr", "build-backend", "backend-lambda",
            "web-bucket", "cloudfront", "prewarm",
            "vision-ec2", "vision-idle-alarm",
            "single-vm",
            "all",
        ],
        default="all",
    )
    parser.add_argument("--update-backend-url", help="Update Pi forwarder Lambda BACKEND_URL env var only (e.g. fresh cloudflared tunnel)")
    parser.add_argument("--rebuild-backend-image", action="store_true", help="Force rebuild + push of the backend Lambda image, then update the Lambda")
    parser.add_argument("--frontend-sync", action="store_true", help="npm run build the SPA + sync to S3 + CloudFront invalidate")
    parser.add_argument("--stop-rds", action="store_true", help="Stop the RDS instance to save lab credit between hack sessions")
    parser.add_argument("--start-vision", action="store_true", help="Start the vision EC2 instance (call before demos to pre-warm)")
    parser.add_argument("--stop-vision", action="store_true", help="Stop the vision EC2 instance (EBS preserved, EIP retained)")
    parser.add_argument("--upload-vision-weights", action="store_true", help="Upload local YOLO best.pt to S3 for the EC2 user-data to fetch")
    parser.add_argument("--start-single-vm", action="store_true", help="Start (or wake) the single-VM demo EC2 instance")
    parser.add_argument("--stop-single-vm", action="store_true", help="Stop the single-VM demo EC2 (EBS + EIP retained)")
    parser.add_argument("--push-code", action="store_true", help="Tar HEAD (or working tree) + upload to S3, then SSM-restart systemd units on the single-VM if it's running")
    args = parser.parse_args()
    env = load_env()
    env.setdefault("AWS_REGION", "us-east-1")

    if args.update_backend_url:
        update_backend_url(env, args.update_backend_url)
        return 0

    if args.stop_rds:
        assert_voclabs(env)
        stop_rds(env)
        return 0

    if args.upload_vision_weights:
        assert_voclabs(env)
        upload_vision_weights(env)
        return 0

    if args.start_vision:
        assert_voclabs(env)
        ip = start_vision(env)
        print(f"\nvision EC2 running at http://{ip}:8001\n")
        return 0

    if args.stop_vision:
        assert_voclabs(env)
        stop_vision(env)
        return 0

    if args.start_single_vm:
        assert_voclabs(env)
        ip = start_single_vm(env)
        print(f"\nsingle-VM running at http://{ip}/\n")
        return 0

    if args.stop_single_vm:
        assert_voclabs(env)
        stop_single_vm(env)
        return 0

    if args.push_code:
        assert_voclabs(env)
        upload_repo_tarball(env)
        # Best-effort: SSM the running single-VM to refetch + restart systemd.
        try:
            push_code_to_running_vm(env)
        except Exception as exc:
            log.warning("could not push to running EC2: %s (tarball still on S3 for next launch)", exc)
        return 0

    if args.rebuild_backend_image:
        assert_voclabs(env)
        # Repopulate context required to update the Lambda config
        if env.get("RDS_MASTER_PASSWORD"):
            ensure_rds(env)
        ensure_web_bucket(env)
        ensure_cloudfront(env)
        build_and_push_backend_image(env)
        ensure_backend_lambda(env)
        print_summary(env)
        return 0

    if args.frontend_sync:
        assert_voclabs(env)
        ensure_web_bucket(env)
        ensure_cloudfront(env)
        # We need BACKEND_FUNCTION_URL — fetch from the existing Lambda config.
        lam = boto3.client("lambda", region_name=env["AWS_REGION"])
        try:
            cfg = lam.get_function_url_config(
                FunctionName=env.get("BACKEND_LAMBDA_NAME", "guardianrack-backend")
            )
            env["BACKEND_FUNCTION_URL"] = cfg["FunctionUrl"].rstrip("/")
        except ClientError as exc:
            raise SystemExit(f"backend Lambda Function URL not found: {exc}")
        frontend_sync(env)
        print_summary(env)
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
    elif args.step == "rds":
        ensure_rds(env)
    elif args.step == "ecr":
        ensure_ecr(env)
    elif args.step == "build-backend":
        build_and_push_backend_image(env)
    elif args.step == "backend-lambda":
        ensure_web_bucket(env)
        ensure_cloudfront(env)
        if not env.get("BACKEND_IMAGE_URI"):
            build_and_push_backend_image(env)
        if env.get("RDS_MASTER_PASSWORD") and not env.get("DATABASE_URL"):
            ensure_rds(env)
        ensure_backend_lambda(env)
    elif args.step == "web-bucket":
        ensure_web_bucket(env)
    elif args.step == "cloudfront":
        ensure_web_bucket(env)
        ensure_cloudfront(env)
    elif args.step == "prewarm":
        # Need the backend Lambda ARN — look it up.
        lam = boto3.client("lambda", region_name=env["AWS_REGION"])
        cfg = lam.get_function(
            FunctionName=env.get("BACKEND_LAMBDA_NAME", "guardianrack-backend")
        )["Configuration"]
        env["BACKEND_LAMBDA_ARN"] = cfg["FunctionArn"]
        ensure_prewarm_rule(env)
    elif args.step == "vision-ec2":
        ensure_vision_ec2(env)
        ensure_vision_idle_stop_alarm(env)
    elif args.step == "single-vm":
        # Existing IoT/SNS infra still wanted (Pi events). Bucket + SNS topic only.
        ensure_bucket(env)
        ensure_sns_alert_topic(env)
        # Upload YOLO weights if local file present + not yet in S3.
        weights_path = HERE.parent / VISION_LOCAL_WEIGHTS
        if weights_path.exists():
            upload_vision_weights(env)
        else:
            log.warning(
                "%s missing locally; user-data will fail to download YOLO weights. "
                "Either commit best.pt or run --upload-vision-weights first.",
                VISION_LOCAL_WEIGHTS,
            )
        # Pack repo tarball + upload (private-repo workaround so EC2 doesn't need GitHub creds).
        upload_repo_tarball(env)
        ip = ensure_single_vm_ec2(env)
        # Repoint Pi forwarder Lambda at the new single-VM backend.
        try:
            update_backend_url(env, f"http://{ip}")
        except ClientError as exc:
            log.warning("could not auto-update Pi forwarder BACKEND_URL: %s", exc)
        log.info("single-VM provisioning kicked off; demo URL: http://%s/checkin", ip)
    elif args.step == "vision-idle-alarm":
        # Look up instance ID by tag if not in env
        if not env.get("VISION_INSTANCE_ID"):
            ec2 = boto3.client("ec2", region_name=env["AWS_REGION"])
            instances = ec2.describe_instances(
                Filters=[{"Name": "tag:Name", "Values": [env.get("VISION_INSTANCE_NAME", "guardianrack-vision")]}],
            )
            for res in instances["Reservations"]:
                for inst in res["Instances"]:
                    if inst["State"]["Name"] not in {"terminated", "shutting-down"}:
                        env["VISION_INSTANCE_ID"] = inst["InstanceId"]
                        break
        ensure_vision_idle_stop_alarm(env)
    print_summary(env)
    return 0


if __name__ == "__main__":
    sys.exit(main())
