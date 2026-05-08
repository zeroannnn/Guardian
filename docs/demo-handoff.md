# GuardianRack — demo handoff (live AWS deploy 2026-05-08)

Everything is up on a single t3.large EC2 in `voclabs`. Single public IP, nginx
proxy, all systemd units running. Cost ≈ $5/wk while running, $2.40/mo when
stopped. Lab credit covers it for the entire hackathon.

---

## 1. Demo URLs (anyone with the link, including phones over LTE)

| | URL |
|---|---|
| Phone check-in | `http://35.169.253.36/checkin` |
| Operator dashboard | `http://35.169.253.36/dashboard` |
| Owner umbrella status | `http://35.169.253.36/umbrella/<id>` |
| Backend health | `http://35.169.253.36/health` → `{"status":"ok"}` |
| FastAPI auto-docs | `http://35.169.253.36/docs` |

DNS hostname (same target): `ec2-35-169-253-36.compute-1.amazonaws.com`.

HTTP only — no HTTPS for the hackathon. Phones won't complain (some browsers
show "Not secure" but file uploads still work; verified end-to-end).

---

## 2. EC2 access (for bread / DevOps)

| | |
|---|---|
| Region | `us-east-1` (us-east-1d) |
| Instance ID | `i-09820350591b50723` |
| Instance type | `t3.large` (2 vCPU / 8 GB RAM, ~$0.083/hr) |
| Elastic IP | `35.169.253.36` (sticky, survives stop/start) |
| Private IP | `172.31.21.79` |
| AMI | latest AL2023 x86_64 |
| Security group | `sg-001ceb63d647d8dfe` (`guardianrack-demo-sg`) — opens :80 + :22 to 0.0.0.0/0 |
| Instance profile | `LabInstanceProfile` (voclabs) |
| Key pair | none — use SSM Session Manager instead |
| Root volume | 30 GB encrypted gp3, persists through stop/start |

### Connect via SSM Session Manager (no SSH key needed)

```powershell
aws ssm start-session --target i-09820350591b50723
# Inside the session:
sudo bash
cd /opt/Guardian-Rack
journalctl -u guardianrack-backend -f       # tail backend logs
systemctl status guardianrack-vision        # vision service
tail -f /var/log/guardianrack-bootstrap.log # cloud-init bootstrap log
```

### Service layout on the box

```
/opt/Guardian-Rack/                      ← code (cloned from S3 tarball, not git)
  .venv/                                 ← python3.12 venv with deploy reqs
  vision/artifacts/yolo11s-kaggle-latest/best.pt  ← YOLO weights from S3
  guardian_dev.db                        ← SQLite (single source of truth)
  frontend/dist/                         ← static SPA built at boot

/etc/systemd/system/
  guardianrack-vision.service            ← uvicorn :8001 (DINOv2 + YOLO)
  guardianrack-backend.service           ← uvicorn :8000 (FastAPI)

/etc/nginx/conf.d/guardianrack.conf      ← :80 → /, /api/, /uploads/, /docs, /health
/etc/nginx/nginx.conf                    ← cleaned of AL2023's default server block
```

`vision` and `backend` only listen on `127.0.0.1` — nginx is the only thing on
the public network.

### Iterate after a code push (one command from your laptop)

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --push-code
# tars HEAD/working-tree → S3 → SSM-fetch on EC2 → npm rebuild → systemd restart
# Total round-trip: ~30s
```

Branch the code came from: `dev/aws-deploy`.

### Lifecycle commands (cost control)

```powershell
.\.venv\Scripts\python.exe infra\deploy.py --stop-single-vm    # save $$ between sessions ($2.40/mo idle)
.\.venv\Scripts\python.exe infra\deploy.py --start-single-vm   # ~30-60s wake
```

After voclabs session reset (every ~4 h): just rerun `aws sts get-caller-identity`
with new creds. EC2 + EIP + EBS persist; only the credentials in `~/.aws` are
short-lived. No re-deploy needed.

---

## 3. Pi client integration (for az)

The Pi publishes MQTT events to AWS IoT Core. An IoT Rule routes them to a
Lambda forwarder which POSTs to the backend. **No HTTP from the Pi, no direct
IP — everything goes through IoT Core**, which means the Pi works from any
network as long as it can reach AWS.

### What you (az) need

1. **AWS IoT endpoint:**
   ```
   a2v0g0m2wako1a-ats.iot.us-east-1.amazonaws.com
   ```
   Port `8883` (MQTT over TLS).

2. **Device certificate + private key + Amazon Root CA1.** Provisioned for the
   `ground_guardian` Thing already. **Files in this repo** (gitignored):
   ```
   infra/iot_pi/certs/device.pem.crt    ← public cert (1 KB)
   infra/iot_pi/certs/private.pem.key   ← private key — KEEP SECRET
   infra/iot_pi/certs/AmazonRootCA1.pem ← Amazon's root cert
   ```
   bread will send these to you out-of-band (Discord DM, NOT GitHub). Place
   them anywhere on the Pi and reference the absolute paths in your config.

3. **Pi-side config** (`pi-client/config.aws.json`):
   ```json
   {
     "node_id": "ground_guardian",
     "zone": "B",
     "broker": "a2v0g0m2wako1a-ats.iot.us-east-1.amazonaws.com",
     "port": 8883,
     "client_id": "ground_guardian",
     "keepalive": 60,
     "default_qos": 1,
     "heartbeat_interval": 60,
     "topic_prefix": "guardianrack/pi",
     "cert_path": "/path/to/device.pem.crt",
     "key_path": "/path/to/private.pem.key",
     "ca_path": "/path/to/AmazonRootCA1.pem",
     "image_mode": "auto"
   }
   ```

4. **Smoke test from the Pi:**
   ```bash
   pip install paho-mqtt
   python pi-client/simulate_event.py --config config.aws.json --event heartbeat
   # Should print "Connected to MQTT broker" + "Event published successfully"
   ```
   Then verify it reached the dashboard:
   ```bash
   curl http://35.169.253.36/api/dashboard/events | head
   # Should show your heartbeat near the top
   ```
   bread can confirm visually on `http://35.169.253.36/dashboard`.

### Topic schema (already enforced by the IoT policy attached to your cert)

| Direction | Topic | Purpose |
|---|---|---|
| Pi → Cloud | `guardianrack/pi/<node_id>/events` | object_added / object_removed / heartbeat / umbrella_exit |
| Pi → Cloud | `guardianrack/control/<node_id>/upload-request` | request a presigned PUT URL for a large image |
| Cloud → Pi | `guardianrack/control/<node_id>/upload-url` | (response to upload-request) |
| Cloud → Pi | `guardianrack/control/<node_id>/capture` | backend asks the Pi to take a fresh photo |
| Cloud → Pi | `guardianrack/control/<node_id>/config` | live config push |
| Cloud → Pi | `guardianrack/control/<node_id>/restart` | reboot signal |
| Pi ↔ Cloud | `guardianrack/pi/<node_id>/ack` | ack messages |

Substitute `<node_id>` = `ground_guardian` for the rack-side Pi. If you add a
second Pi (e.g. `exit_guardian`) we can mint another cert pinned to that name —
the policy is already wildcarded by node id.

### Image transfer modes

`image_mode` in the config determines how `simulate_event.py` ships event images:

- **`auto`** (default): inline base64 if <128 KB MQTT payload limit, else falls back to `metadata_only` so the publish doesn't fail. Easy demo path, lossy on big photos.
- **`s3_presigned`** (recommended for production): Pi requests a presigned PUT URL via `upload-request` topic, PUTs the image directly to S3, only sends the S3 key over MQTT. Handles arbitrarily large photos.
- **`metadata_only`**: no image, only metadata. Good for heartbeat / object_removed.

For the demo flow:
- `object_added` should send an image (auto / s3_presigned)
- `object_removed`, `umbrella_exit`, `heartbeat` don't need one

### v2 auto-capture (Pi reacts to backend MQTT capture command automatically)

When the phone hits `Register umbrella`, backend MQTT-publishes a `capture`
command to `guardianrack/control/<node_id>/capture`. With v2 config the Pi
auto-takes a photo, S3-uploads it, and publishes the resulting `object_added`
event back — no operator step.

Real Pi config (camera attached):

```json
{
  "auto_capture_command": "rpicam-still -o /tmp/guardianrack_capture.jpg --timeout 500 --width 1280 --height 720 --nopreview",
  "auto_capture_output": "/tmp/guardianrack_capture.jpg",
  "auto_capture_image_mode": "s3_presigned",
  "auto_capture_timeout_s": 15
}
```

Hackathon dev config (no camera, fixed sample image):

```json
{
  "auto_capture_image": "sample_images/folded_umbrella.jpg",
  "auto_capture_image_mode": "s3_presigned"
}
```

Run with `--stay-connected` so the client stays subscribed and ready to react:

```bash
python pi-client/simulate_event.py --config config.aws.json --event heartbeat --stay-connected
```

Leave both `auto_capture_command` and `auto_capture_image` blank to keep v1
"log only" behaviour — purely additive. Implementation note: the capture
flow runs on a worker thread so the paho on_message callback keeps pumping
inbound MQTT during the upload (otherwise the client deadlocks waiting on
its own `upload-url` response).

### What happens after publish

```
Pi MQTT publish
   ↓
AWS IoT Core (us-east-1, our endpoint)
   ↓ (IoT Rule "guardianrack_pi_events": SQL SELECT *, topic(3) as node_id FROM 'guardianrack/pi/+/events')
guardianrack-event-forwarder Lambda
   ↓ (HTTP POST multipart/form-data with optional image)
http://35.169.253.36/api/pi/events
   ↓
backend FastAPI on EC2 → vision service → SQLite → SNS alert (object_removed)
   ↓
operator dashboard at /dashboard refreshes (4 s polling)
```

If a publish fails (Lambda 5xx or backend down), IoT Rule's `errorAction` sends
the message to SQS DLQ `guardianrack-events-dlq` (14-day retention). bread can
inspect failures from the AWS console.

### Common gotchas

| Symptom | Cause | Fix |
|---|---|---|
| `MQTT disconnect: 7` immediately after publish | normal — the script disconnects on success unless `--stay-connected` | not a bug |
| `connect failed: 1` | wrong broker / port | confirm `a2v0g0m2wako1a-ats.iot.us-east-1.amazonaws.com:8883` |
| `connect failed: 5` | cert/policy not attached or wrong client_id | client_id must match the Thing name (`ground_guardian`) |
| Publish succeeds but event doesn't appear in dashboard | Lambda forwarder failing | bread can `aws logs tail /aws/lambda/guardianrack-event-forwarder --since 5m` |
| 413 on phone photo upload | photo > 20 MB | resize on phone client-side or use s3_presigned image_mode |

---

## 4. What's already deployed (state of the world)

| Service | Resource | Notes |
|---|---|---|
| EC2 | `i-09820350591b50723` (t3.large, EIP `35.169.253.36`) | nginx + backend + vision + SQLite |
| S3 | `guardianrack-event-images-080937457892` | event images (7-day lifecycle), phone photos, vision-weights/, repo/ |
| SQS DLQ | `guardianrack-events-dlq` | 14-day retention for failed Lambda invocations |
| Lambda | `guardianrack-event-forwarder` | IoT Rule → backend HTTP forwarder |
| IoT Rule | `guardianrack_pi_events` | `guardianrack/pi/+/events` → Lambda |
| IoT Rule | `guardianrack_upload_request` | `guardianrack/control/+/upload-request` → Lambda |
| IoT Thing | `ground_guardian` | first Pi node |
| IoT Cert | `71fc469e527621c2…` | attached to ground_guardian + guardianrack-pi-policy |
| IoT Policy | `guardianrack-pi-policy` | publish on guardianrack/pi/*/events + receive control |
| SNS | `guardianrack-umbrella-alerts` | email subscribers, fires on object_removed |

---

## 5. Useful commands cheat-sheet

```powershell
# Backend code change → push to live EC2
.\.venv\Scripts\python.exe infra\deploy.py --push-code

# Frontend-only change (still need --push-code, it rebuilds)
.\.venv\Scripts\python.exe infra\deploy.py --push-code

# Cloudflared tunnel URL changed (legacy hybrid path — not used in current deploy)
.\.venv\Scripts\python.exe infra\deploy.py --update-backend-url <url>

# Stop EC2 to save credit
.\.venv\Scripts\python.exe infra\deploy.py --stop-single-vm

# Wake EC2 before a demo
.\.venv\Scripts\python.exe infra\deploy.py --start-single-vm

# Mint a new Pi cert for a second node
aws iot create-thing --thing-name exit_guardian
aws iot create-keys-and-certificate --set-as-active --output json > new-cert.json
# attach guardianrack-pi-policy + the thing to the new cert ARN

# Tail Lambda forwarder logs
aws logs tail /aws/lambda/guardianrack-event-forwarder --since 5m --follow

# DLQ inspection
aws sqs receive-message --queue-url $(aws sqs get-queue-url --queue-name guardianrack-events-dlq --query QueueUrl --output text)

# SSM into the EC2
aws ssm start-session --target i-09820350591b50723

# Send a test event from the bundled cert (verify Pi pipeline)
.venv/Scripts/python pi-client/simulate_event.py --config infra/iot_pi/certs/config.aws.json --event heartbeat
```

---

## 6. After the hackathon

```powershell
# Wipe everything (saves voclabs $$ if you ever come back)
.\.venv\Scripts\python.exe infra\teardown.py --yes
# Plus manually:
aws ec2 terminate-instances --instance-ids i-09820350591b50723
aws ec2 release-address --allocation-id <eip-alloc-id>
aws iot delete-thing --thing-name ground_guardian
aws iot delete-policy --policy-name guardianrack-pi-policy
aws iot update-certificate --certificate-id <id> --new-status INACTIVE
aws iot delete-certificate --certificate-id <id>
```

Or just let voclabs auto-expire the lab — everything dies with the account.
