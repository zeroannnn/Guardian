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
    out = {
        "DATABASE_URL": env.get("DATABASE_URL", ""),
        "USE_AWS": "true",
        "AWS_S3_BUCKET": env.get("S3_BUCKET", ""),
        "CLOUDFRONT_DOMAIN": env.get("CLOUDFRONT_DOMAIN", ""),
        "VISION_SERVICE_URL": env.get("VISION_TUNNEL_HOSTNAME", ""),
        "CORS_ORIGINS": env.get("CORS_ORIGINS", ""),
        "SNS_ALERT_TOPIC_ARN": env.get("SNS_ALERT_TOPIC_ARN", ""),
        "IOT_TOPIC_PREFIX": env.get("IOT_TOPIC_PREFIX", "guardianrack"),
        "UPLOAD_DIR": "/tmp/uploads",
        "LOG_LEVEL": env.get("LOG_LEVEL", "INFO"),
    }
    if env.get("VISION_MATCH_THRESHOLD"):
        out["VISION_MATCH_THRESHOLD"] = env["VISION_MATCH_THRESHOLD"]
    if env.get("BACKEND_API_KEY"):
        out["BACKEND_API_KEY"] = env["BACKEND_API_KEY"]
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

    # New AWS deployment stack (RDS, backend Lambda, SPA, CloudFront, prewarm).
    if env.get("RDS_MASTER_PASSWORD"):
        ensure_rds(env)
    else:
        log.info("RDS_MASTER_PASSWORD not set; skipping RDS provisioning")
    ensure_web_bucket(env)
    ensure_cloudfront(env)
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
            "all",
        ],
        default="all",
    )
    parser.add_argument("--update-backend-url", help="Update Pi forwarder Lambda BACKEND_URL env var only (e.g. fresh cloudflared tunnel)")
    parser.add_argument("--rebuild-backend-image", action="store_true", help="Force rebuild + push of the backend Lambda image, then update the Lambda")
    parser.add_argument("--frontend-sync", action="store_true", help="npm run build the SPA + sync to S3 + CloudFront invalidate")
    parser.add_argument("--stop-rds", action="store_true", help="Stop the RDS instance to save lab credit between hack sessions")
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
    print_summary(env)
    return 0


if __name__ == "__main__":
    sys.exit(main())
