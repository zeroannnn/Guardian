# GuardianRack AWS Infra

Idempotent deploy/teardown for the full AWS layer:

**Event ingestion (already shipped):**
S3 (event images) + SQS DLQ + Lambda forwarder + 2 IoT Rules + SNS alert topic.

**Hackathon deployment (added 2026-05-07 per `~/.claude/plans/memory-pi-parallel-spark.md`):**
RDS Postgres `db.t4g.micro` + ECR + backend FastAPI Lambda (Mangum) + S3 SPA bucket +
CloudFront + EventBridge prewarm.

**Vision tier (AWS-only redesign 2026-05-07):**
EC2 `t3.xlarge` with Elastic IP + manual `--start-vision` / EventBridge auto-stop on
CPU idle. `X-API-Key` header auth between the backend Lambda and the EC2 :8001 endpoint.
Replaces the earlier Mac mini + Cloudflare Tunnel path that was ruled out when AWS-only
became a hard constraint. Why EC2 stop/start beats Lambda containers / SageMaker
Serverless / Fargate scale-to-zero: every "elegant" path has 20–45 s first-request
cold-start that breaks live-demo UX, while t3.xlarge stop/start hits ~30 s once warmed
and ~$5/wk during a demo week. See plan + research doc.

**Single-VM demo path (added 2026-05-07):**
For "just demo it on one box" we have a third path that drops Lambda / RDS /
CloudFront / ECR entirely and runs nginx + backend uvicorn + vision uvicorn +
SQLite all on the same `t3.xlarge` (mirrors `docs/manual-test-guide.md`):

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --step single-vm
# Wait ~8-12 min for first-boot user-data (apt + npm install + DINO pre-warm)
# Demo URL: http://<SINGLE_VM_PUBLIC_IP>/checkin
```

Use this when you want fastest time-to-demo and don't need horizontal scale.
Pi events still flow through IoT Rules → forwarder Lambda → backend, just with
`BACKEND_URL=http://<SINGLE_VM_PUBLIC_IP>` (auto-set by `--step single-vm`).

SES verification runs best-effort and is silently skipped in voclabs since `ses:*` is
fully blocked there — alerts go through SNS instead.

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
   - `SNS_ALERT_TOPIC_NAME` — name of the alert topic (e.g.
     `guardianrack-umbrella-alerts`). Created idempotently by `deploy.py`.
   - `SNS_ALERT_RECIPIENTS` — comma-separated emails subscribed to the alert
     topic. Each subscriber gets an AWS confirmation email; they MUST click
     the link before alerts will deliver.
   - `SES_SENDER_EMAIL` / `SES_RECIPIENT_TEST` — only relevant outside
     voclabs (where SES works). voclabs deploys silently skip these.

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
7. Creates **SNS topic** `SNS_ALERT_TOPIC_NAME` (idempotent) and subscribes
   each `SNS_ALERT_RECIPIENTS` email by `Protocol="email"`. First time: AWS
   sends an SNS confirmation email to each address — **click the link** or
   `notify_umbrella_removed` will silently drop alerts to that subscriber.
8. Best-effort `SES create_email_identity` for sender + recipient — silently
   skipped on voclabs where `ses:*` is denied; only useful outside the lab.

Re-running after a fresh lab session: just `python deploy.py`. Resources
persist across sessions; only credentials are short-lived.

## Update only the cloudflared tunnel URL

When `cloudflared tunnel --url http://localhost:8000` rotates the public
hostname, point Lambda at the new one without redeploying:

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --update-backend-url https://abc-def.trycloudflare.com
```

## Single-step re-runs

Existing event-ingestion stack:

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --step lambda   # rebuild + push Pi-event Lambda code
.\.venv\Scripts\python.exe infra\deploy.py --step rules    # replace IoT rules
.\.venv\Scripts\python.exe infra\deploy.py --step sns      # re-create topic + re-subscribe emails
.\.venv\Scripts\python.exe infra\deploy.py --step ses      # best-effort SES (skipped in voclabs)
```

AWS deployment plan steps:

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --step rds              # provision Postgres db.t4g.micro
.\.venv\Scripts\python.exe infra\deploy.py --step ecr              # create ECR repo for backend image
.\.venv\Scripts\python.exe infra\deploy.py --step build-backend    # docker build + push backend Lambda image
.\.venv\Scripts\python.exe infra\deploy.py --step web-bucket       # SPA bucket (public-read static-site)
.\.venv\Scripts\python.exe infra\deploy.py --step cloudfront       # CloudFront distribution in front of SPA
.\.venv\Scripts\python.exe infra\deploy.py --step backend-lambda   # backend Lambda + Function URL (uses CF domain)
.\.venv\Scripts\python.exe infra\deploy.py --step prewarm          # EventBridge rule rate(4 min) -> /health
.\.venv\Scripts\python.exe infra\deploy.py --upload-vision-weights # one-shot YOLO best.pt -> S3
.\.venv\Scripts\python.exe infra\deploy.py --step vision-ec2       # EC2 t3.xlarge + Elastic IP + idle-stop alarm
.\.venv\Scripts\python.exe infra\deploy.py --step single-vm        # all-in-one demo box (nginx + backend + vision + sqlite)
```

Common operations:

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --rebuild-backend-image  # after backend code change: build + push + lambda-update
.\.venv\Scripts\python.exe infra\deploy.py --frontend-sync          # after FE change: build + s3 sync + cf invalidate
.\.venv\Scripts\python.exe infra\deploy.py --start-vision           # wake vision EC2 ~5 min before a demo
.\.venv\Scripts\python.exe infra\deploy.py --stop-vision            # stop vision EC2 (auto-stop alarm also fires after idle)
.\.venv\Scripts\python.exe infra\deploy.py --start-single-vm        # wake single-VM demo box
.\.venv\Scripts\python.exe infra\deploy.py --stop-single-vm         # stop single-VM demo box (EBS + EIP retained)
.\.venv\Scripts\python.exe infra\deploy.py --stop-rds               # save lab credit between sessions (auto-restart in 7 days)
```

## Single-VM walkthrough (the simplest demo)

```powershell
# 0. confirm voclabs session
aws sts get-caller-identity

# 1. one-shot YOLO weights upload (only needed first time / after retraining)
.\.venv\Scripts\python.exe infra\deploy.py --upload-vision-weights

# 2. provision the single-VM EC2
.\.venv\Scripts\python.exe infra\deploy.py --step single-vm

# Output prints "Demo URL: http://<EIP>/checkin" — the user-data is now
# running asynchronously. Tail the bootstrap log:
aws ssm start-session --target <instance-id>
# inside: tail -f /var/log/guardianrack-bootstrap.log

# 3. ~8-12 min later, the demo is live:
#    http://<EIP>/checkin   — phone checkin
#    http://<EIP>/dashboard — operator dashboard
#    http://<EIP>/health    — backend health
#    http://<EIP>/docs      — FastAPI auto-docs
```

Iteration after a code push:

```powershell
# SSH or Session Manager into the box, then:
cd /opt/Guardian-Rack
git pull
sudo systemctl restart guardianrack-backend guardianrack-vision
# If frontend changed, rebuild + nginx reload:
cd frontend && npm run build && sudo nginx -s reload
```

## First-time AWS deployment (full plan)

Order matters because each step's outputs feed the next.

```powershell
# 0. pre-flight
aws sts get-caller-identity                  # confirm voclabs session active
# generate strong RDS password and put in infra/.env :
python -c "import secrets,string; print(''.join(secrets.choice(string.ascii_letters+string.digits) for _ in range(32)))"

# 1. existing stack (idempotent, runs first to create event-images bucket etc.)
.\.venv\Scripts\python.exe infra\deploy.py --step lambda
.\.venv\Scripts\python.exe infra\deploy.py --step sns

# 2. RDS Postgres (~5-10 min wait on first creation)
.\.venv\Scripts\python.exe infra\deploy.py --step rds

# 3. one-shot DB schema bootstrap from your laptop
$env:DATABASE_URL = "postgresql+psycopg://guardianrack:<RDS_MASTER_PASSWORD>@<endpoint>:5432/guardianrack?sslmode=require"
$env:PYTHONPATH = "backend"
.\.venv\Scripts\python.exe -m scripts.reset_db

# 4. Vision tier on EC2 (AWS-only mode)
#    a. Generate VISION_API_KEY in infra/.env (same recipe as RDS_MASTER_PASSWORD)
#    b. Upload YOLO best.pt to S3 once (script reads vision/artifacts/yolo11s-kaggle-latest/best.pt)
.\.venv\Scripts\python.exe infra\deploy.py --upload-vision-weights
#    c. Provision the EC2 instance (t3.xlarge, Elastic IP, user-data installs deps + systemd unit).
#       First boot takes 5-10 min as it pip-installs torch/transformers/ultralytics + downloads DINOv2/CLIP.
.\.venv\Scripts\python.exe infra\deploy.py --step vision-ec2
#    d. (Optional, recommended) bake an AMI after first successful boot so future stop/start cycles skip the install.
#       AWS console -> EC2 -> Instances -> guardianrack-vision -> Actions -> Image and templates -> Create image.
#    e. Test:
#       curl http://<VISION_PUBLIC_IP>:8001/health    # public, no auth needed
#       curl -X POST -H "X-API-Key: <VISION_API_KEY>" http://<VISION_PUBLIC_IP>:8001/vision/...

# 5. SPA bucket + CloudFront (CF takes ~15 min to fully propagate, but the domain is known immediately)
.\.venv\Scripts\python.exe infra\deploy.py --step web-bucket
.\.venv\Scripts\python.exe infra\deploy.py --step cloudfront

# 6. backend container image -> ECR -> Lambda + Function URL
.\.venv\Scripts\python.exe infra\deploy.py --step build-backend
.\.venv\Scripts\python.exe infra\deploy.py --step backend-lambda

# 7. wire Pi forwarder Lambda at the new backend
.\.venv\Scripts\python.exe infra\deploy.py --update-backend-url <BACKEND_FUNCTION_URL>

# 8. frontend build + sync to SPA bucket
.\.venv\Scripts\python.exe infra\deploy.py --frontend-sync

# 9. prewarm rule
.\.venv\Scripts\python.exe infra\deploy.py --step prewarm

# 10. smoke test
curl https://<BACKEND_FUNCTION_URL>/health
curl -I https://<CLOUDFRONT_DOMAIN>/
```

Or do it all at once with `--step all` (default), which runs the orchestration above
in dependency order. Bring up `cloudflared` on the Mac mini before running the full
flow so the backend Lambda's `VISION_SERVICE_URL` resolves on the very first
invocation.

## Teardown

```powershell
.\.venv\Scripts\python.exe infra\teardown.py
```

Asks for `yes` confirmation. Use `--yes` to skip, `--keep-bucket` to retain S3 contents.

SNS topic + subscriptions are *not* deleted (re-confirming each subscriber is
annoying). SES identities likewise.

## End-to-end smoke test

After deploy succeeds and SNS subscriptions are confirmed:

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
- voclabs blocks `ses:*` entirely; alerts go through an SNS topic with
  email subscribers. Each subscriber clicks an AWS confirmation email before
  the first alert lands. SES code paths in `deploy.py` survive for non-voclabs
  deployments but no-op silently inside the lab.
- Lambda zip stays small (no third-party deps). Stays well under the 50 MB
  direct-upload limit.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `AccessDenied` on `iam:PassRole` | LabRole not passable to Lambda for this account | Contact instructor; or run `aws iam get-role --role-name LabRole` first to confirm visibility |
| Lambda creates but IoT Rule fails to invoke | Missing `lambda:add-permission` for `iot.amazonaws.com` | Re-run `deploy.py --step rules` |
| `403 SignatureDoesNotMatch` on S3 PUT | Pi clock drift | Sync NTP on Pi |
| SNS subscriber not getting alerts | Subscription still in `PendingConfirmation` | Subscriber must click the AWS confirmation email; re-run `deploy.py --step sns` to re-issue if the subscription was removed |
| Resources from previous lab session linger | Lab credit limit ~$100 | Run `teardown.py` between sessions to keep cost low |
| `DBSubnetGroupNotFoundFault` on `--step rds` | voclabs default VPC sometimes lacks the auto-default DB subnet group | `deploy.py` auto-creates `guardianrack-rds-subnets` if missing — re-run |
| `psycopg[binary]` wheel mismatch in Lambda image | base image is AL2023, needs `manylinux_2_28_x86_64` | already pinned in `backend/requirements.txt`; rebuild image |
| Lambda cold-start exceeds 5s | first invocation after deploy / long idle | check the EventBridge prewarm rule (`--step prewarm`) is enabled |
| CloudFront returns stale SPA after `--frontend-sync` | edge cache TTL not yet expired | `aws cloudfront create-invalidation --distribution-id ... --paths '/*'` is already done by `--frontend-sync`; allow ~30s for invalidation to propagate |
| `RDS_MASTER_PASSWORD missing` on `--step rds` | env not set | edit `infra/.env`; re-run |
| Backend Lambda returns 500 on first call after lab session | RDS public endpoint changed IP, or SG was reset | re-run `--step rds` (idempotent) and `--rebuild-backend-image` |
| Vision EC2 first request takes 60+ s | post-boot model load + bootstrap script | normal on first boot; bake an AMI after first success so future stop/start is ~30 s |
| Vision EC2 :8001 unreachable | systemd unit not yet up, or SG missing rule | wait 30-60 s after `--start-vision`; check `aws ec2 describe-security-groups --group-names guardianrack-vision-sg` for 0.0.0.0/0:8001 |
| Vision returns 401 Unauthorized | `VISION_API_KEY` mismatch between Lambda env and EC2 systemd unit | re-run `--rebuild-backend-image` (rebuilds Lambda env) and SSM-shell into EC2 to confirm `cat /etc/systemd/system/guardianrack-vision.service` matches |
| Lab session expired, EIP detached | voclabs reset cycles can drop EIP associations | re-run `--start-vision` (re-associates EIP idempotently) |
| YOLO weights download fails on EC2 user-data | LabInstanceProfile missing or S3 perms blocked | run `--upload-vision-weights` from your laptop (writes via your voclabs creds), then re-launch EC2 |
| Single-VM `:80` returns 502 | systemd unit not yet up; user-data still installing | tail `/var/log/guardianrack-bootstrap.log` via SSM; first boot is ~8-12 min |
| Single-VM `npm run build` fails | Node not installed yet (race) or memory pressure | re-run `sudo bash /var/log/guardianrack-bootstrap.log` is wrong — instead `git pull && cd frontend && npm install && npm run build && sudo nginx -s reload` |
| Single-VM nginx returns blank page | dist/ not built or default server block still wins | verify `/opt/Guardian-Rack/frontend/dist/index.html` exists; check `nginx -T` shows the guardianrack server block |
| Phone photo upload returns 413 | nginx `client_max_body_size` too small | already set to 20m in our config; if exceeded, resize on phone client-side |
