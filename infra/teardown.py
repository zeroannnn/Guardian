"""Tear down GuardianRack AWS resources. Mirror image of deploy.py.

Safe to run repeatedly. Useful between AWS Academy lab sessions if you want a
clean slate, or before the lab credit is exhausted.

Order matters (reverse of deploy):
  1. iot rules (depends on lambda existing)
  2. lambda function (and its iot invoke permissions auto-removed with function)
  3. SQS DLQ
  4. S3 bucket: empty + delete
  5. SES identities are intentionally left alone (verification carries cost
     of sending another confirmation email if you re-create them).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

# Allow running from repo root (`python infra/teardown.py`) or from infra/.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from deploy import load_env  # noqa: E402


logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(levelname)s %(message)s")
log = logging.getLogger("teardown")


def delete_iot_rule(env: dict[str, str], rule_name: str) -> None:
    iot = boto3.client("iot", region_name=env["AWS_REGION"])
    try:
        iot.delete_topic_rule(ruleName=rule_name)
        log.info("deleted iot rule %s", rule_name)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"ResourceNotFoundException", "UnauthorizedException"}:
            log.info("iot rule %s not found; skip", rule_name)
        else:
            raise


def delete_lambda(env: dict[str, str]) -> None:
    lam = boto3.client("lambda", region_name=env["AWS_REGION"])
    name = env["LAMBDA_FUNCTION_NAME"]
    try:
        lam.delete_function(FunctionName=name)
        log.info("deleted lambda %s", name)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            log.info("lambda %s not found; skip", name)
        else:
            raise


def delete_dlq(env: dict[str, str]) -> None:
    sqs = boto3.client("sqs", region_name=env["AWS_REGION"])
    try:
        url = sqs.get_queue_url(QueueName=env["DLQ_NAME"])["QueueUrl"]
        sqs.delete_queue(QueueUrl=url)
        log.info("deleted SQS DLQ %s", env["DLQ_NAME"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "AWS.SimpleQueueService.NonExistentQueue":
            log.info("SQS DLQ %s not found; skip", env["DLQ_NAME"])
        else:
            raise


def empty_and_delete_bucket(env: dict[str, str]) -> None:
    s3 = boto3.resource("s3", region_name=env["AWS_REGION"])
    name = env["S3_BUCKET"]
    bucket = s3.Bucket(name)
    try:
        bucket.objects.all().delete()
        try:
            bucket.object_versions.all().delete()
        except Exception:
            pass
        bucket.delete()
        log.info("deleted S3 bucket %s", name)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"NoSuchBucket", "404"}:
            log.info("S3 bucket %s not found; skip", name)
        else:
            raise


def main() -> int:
    parser = argparse.ArgumentParser(description="Tear down GuardianRack AWS stack.")
    parser.add_argument("--keep-bucket", action="store_true", help="Skip S3 deletion (keep evidence)")
    parser.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    args = parser.parse_args()

    env = load_env()
    env.setdefault("AWS_REGION", "us-east-1")

    sts = boto3.client("sts", region_name=env["AWS_REGION"])
    ident = sts.get_caller_identity()
    print(f"About to tear down GuardianRack stack in account {ident['Account']} ({env['AWS_REGION']}).")
    if not args.yes:
        ans = input("Type 'yes' to confirm: ")
        if ans.strip().lower() != "yes":
            print("aborted.")
            return 1

    delete_iot_rule(env, env.get("IOT_RULE_PI_EVENTS", "guardianrack_pi_events"))
    delete_iot_rule(env, env.get("IOT_RULE_UPLOAD_REQUEST", "guardianrack_upload_request"))
    delete_lambda(env)
    delete_dlq(env)
    if not args.keep_bucket:
        empty_and_delete_bucket(env)
    log.info("teardown complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
