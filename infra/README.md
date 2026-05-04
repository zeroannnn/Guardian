# GuardianRack AWS Infra

Idempotent deploy/teardown for the AWS layer:
S3 (event images) + SQS DLQ + Lambda forwarder + 2 IoT Rules + SES verification.

Designed for **AWS Academy Learner Lab (voclabs)**. Re-runnable after every
fresh lab session.

## Layout

```
infra/
  .env.example              # copy to .env, fill in
  deploy.py                 # idempotent deploy (creates or updates)
  teardown.py               # opposite
  lambda/
    handler.py              # the Lambda function (forwarder + presigned URL minter)
    requirements.txt        # empty for now (boto3 + stdlib only)
  iot/
    rule_pi_events.json     # IoT Rule template: forward Pi events
    rule_upload_request.json# IoT Rule template: presigned URL minter
  iam/
    (placeholders; voclabs uses pre-existing LabRole, no IAM creation needed)
```

## Prerequisites

1. AWS CLI configured (`aws sts get-caller-identity` returns voclabs ARN).
2. Python 3.12+ with `boto3` (already in repo `.venv` after backend reqs install).
3. Edit `infra/.env` (copy from `.env.example`):
   - `AWS_ACCOUNT_ID` — your voclabs account (auto-detected if blank, but set explicitly).
   - `LAB_ROLE_ARN` — `arn:aws:iam::<account>:role/LabRole` (pre-exists in voclabs).
   - `BACKEND_URL` — Lambda → backend POST target. For dev use cloudflared
     tunnel URL; for demo use deployed URL.
   - `SES_SENDER_EMAIL` / `SES_RECIPIENT_TEST` — must be verifiable inboxes
     (sandbox by default).

## Deploy

```powershell
# from repo root
.\.venv\Scripts\python.exe infra\deploy.py
```

What it does (idempotent — re-running is safe):
1. Confirms voclabs caller + region matches `.env`.
2. Creates/updates **S3 bucket** (`block public access`, SSE-S3, 7-day lifecycle on `events/`).
3. Creates/updates **SQS DLQ** (14-day retention).
4. Builds + uploads **Lambda** (`guardianrack-event-forwarder`) attached to
   `LabRole`. Updates code + env vars on every run.
5. Adds Lambda permission so `iot.amazonaws.com` can invoke it.
6. Creates/replaces two **IoT Rules**:
   - `guardianrack_pi_events` — `SELECT *, topic(3) as node_id FROM 'guardianrack/pi/+/events'`
   - `guardianrack_upload_request` — `SELECT *, topic(3) as node_id FROM 'guardianrack/control/+/upload-request'`
7. Calls SES `create_email_identity` for sender + recipient (sandbox-safe).
   First time: AWS sends confirmation email to each. **Click the link** before
   `notify_umbrella_removed` will deliver real email.

Re-running after a fresh lab session: just `python deploy.py`. Resources
persist across sessions; only credentials are short-lived.

## Update only the cloudflared tunnel URL

When `cloudflared tunnel --url http://localhost:8000` rotates the public
hostname, point Lambda at the new one without redeploying:

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --update-backend-url https://abc-def.trycloudflare.com
```

## Single-step re-runs

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --step lambda   # rebuild + push lambda code
.\.venv\Scripts\python.exe infra\deploy.py --step rules    # replace IoT rules
.\.venv\Scripts\python.exe infra\deploy.py --step ses      # re-trigger SES verification
```

## Teardown

```powershell
.\.venv\Scripts\python.exe infra\teardown.py
```

Asks for `yes` confirmation. Use `--yes` to skip, `--keep-bucket` to retain S3 contents.

SES identities are *not* deleted (re-verification is annoying).

## End-to-end smoke test

After deploy succeeds and SES is verified:

```powershell
# 1. Publish a heartbeat to the topic the IoT Rule listens on
aws iot-data publish `
  --topic 'guardianrack/pi/ground_guardian/events' `
  --cli-binary-format raw-in-base64-out `
  --payload '{"event_id":"smoke-1","node_id":"ground_guardian","event_type":"heartbeat","timestamp":"2026-05-04T12:00:00Z"}'

# 2. Tail Lambda logs
aws logs tail /aws/lambda/guardianrack-event-forwarder --since 2m

# 3. Confirm backend got the POST (assuming cloudflared tunnel is up)
curl http://localhost:8000/api/dashboard/events
```

If Lambda forwards but backend returns 404 (BACKEND_URL not set), update via
`--update-backend-url` then publish again.

## Voclabs constraints baked in

- Uses pre-existing `LabRole` ARN; never calls `iam:CreateRole`,
  `iam:CreatePolicy`, `iam:AttachRolePolicy` (all denied in voclabs).
- Region defaults to `us-east-1`. (Voclabs typically allows us-east-1 +
  us-west-2; us-east-1 is the safer default.)
- SES presumed to be in sandbox — `create_email_identity` triggers
  confirmation emails. Production access requires AWS support ticket and is
  out of scope for the hackathon.
- Lambda zip stays small (no third-party deps). Stays well under the 50 MB
  direct-upload limit.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `AccessDenied` on `iam:PassRole` | LabRole not passable to Lambda for this account | Contact instructor; or run `aws iam get-role --role-name LabRole` first to confirm visibility |
| Lambda creates but IoT Rule fails to invoke | Missing `lambda:add-permission` for `iot.amazonaws.com` | Re-run `deploy.py --step rules` |
| `403 SignatureDoesNotMatch` on S3 PUT | Pi clock drift | Sync NTP on Pi |
| SES `MessageRejected: Email address is not verified` | Sandbox + recipient not verified | Re-run `deploy.py --step ses`, click email link |
| Resources from previous lab session linger | Lab credit limit ~$100 | Run `teardown.py` between sessions to keep cost low |
