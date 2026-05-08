# Manual end-to-end test (no Pi hardware)

Walk through the v1.5 user flow from your laptop + phone, in 10 minutes.
Skips the AWS IoT -> Lambda hop and uses a Python helper to fake Pi events
straight into the backend.

```
[ phone browser ]              \
  /checkin -- name + email      \
  /umbrella/:id  watch status    \
                                  \--> [ vite dev :5173 ] -- VITE_API_BASE -->
[ laptop browser ]                /
  /dashboard                     /
  fake_pi_event.py terminal     /
                                                                              [ backend :8000 ]
                                                                                       |
                                                                                       v
                                                                                [ vision :8001 ]
                                                                                       |
                                                                                       v
                                                                                  SQLite (dev)
```

## 0. One-time setup

You only need this once per fresh clone.

```powershell
# repo root
py -3 -m venv .venv                            # if not already
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
.venv\Scripts\python.exe -m pip install -r vision\requirements.txt
cd frontend; npm install; cd ..
```

YOLO weights need to live at:

```
vision\artifacts\yolo11s-kaggle-latest\best.pt
```

## 1. Find your laptop's LAN IP (so phone can reach it)

```powershell
Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.InterfaceAlias -match 'Wi-?Fi|Ethernet' -and $_.IPAddress -notlike '169.*' } |
    Select-Object IPAddress, InterfaceAlias
```

Pick the one on the same Wi-Fi network as your phone. We'll call it `$LAN_IP`.

If Windows Defender Firewall blocks the new ports, allow them once:

```powershell
New-NetFirewallRule -DisplayName 'GuardianRack dev 8000' -Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow
New-NetFirewallRule -DisplayName 'GuardianRack dev 5173' -Direction Inbound -LocalPort 5173 -Protocol TCP -Action Allow
```

## 2. Start the three services (3 terminals)

### Terminal A — vision service (loads YOLO + CLIP, ~10 s)

```powershell
$env:PYTHONPATH = "."
.venv\Scripts\python.exe -m uvicorn vision.service:app --host 0.0.0.0 --port 8001
```

Wait until you see `Uvicorn running on http://0.0.0.0:8001`.

### Terminal B — backend (SQLite, LocalStorage, mock SNS)

First reset the DB:

```powershell
$env:PYTHONPATH = "backend"
$env:DATABASE_URL = "sqlite:///./guardian_dev.db"
.venv\Scripts\python.exe -m scripts.reset_db
```

Then run uvicorn with `--host 0.0.0.0` so the phone can reach it:

```powershell
$env:USE_AWS = "false"
$env:VISION_SERVICE_URL = "http://127.0.0.1:8001"
# Threshold defaults are now per-backend in vision/configs.yaml — DINO 0.60,
# CLIP 0.55. Backend's VISION_MATCH_THRESHOLD env is unset by default and the
# vision service picks the right one. Only set this env to force-override.
.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --log-level info
```

Sanity check from the phone browser:
`http://<LAN_IP>:8000/health` -> should show `{"status":"ok"}`.

### Terminal C — frontend (vite dev with LAN bind)

Frontend has to call the *LAN* backend URL, not localhost (because the phone
running the frontend isn't the laptop). Pass `VITE_API_BASE`:

```powershell
cd frontend
$env:VITE_API_BASE = "http://<LAN_IP>:8000"   # replace with your IP
npm run dev -- --host
```

Vite prints two URLs — copy the `Network:` one (your LAN URL).

## 3. Walk the user flow

### On phone (the umbrella owner)

Open `http://<LAN_IP>:5173/checkin` on your phone.

1. Type your name + email (any real email you can check).
2. Snap a close-up of any umbrella photo on your phone (or pick a file).
   The bigger and clearer the umbrella, the higher the similarity score.
3. Tap **Register umbrella**. Backend will:
   - call vision/service `/vision/register` -> get DINOv2 embedding (768-d)
     + 1024-d HSV histogram (CLIP 512-d available too via `embedding.backend=clip`
     in `vision/configs.yaml`)
   - publish a `capture` MQTT command (mock-logged in `USE_AWS=false`)
4. You get redirected to `/umbrella/:id`. Note the `umbrella_id`.

### On laptop (the operator + fake Pi)

Open `http://localhost:5173/dashboard` to watch counts update.

In a 4th terminal, simulate the Pi seeing your umbrella appear:

```powershell
.venv\Scripts\python.exe backend\scripts\fake_pi_event.py `
    --umbrella-id <paste id from phone> `
    --event object_added `
    --image vision\img_converted\openimages_22009267df1eef43.jpg
```

For best storytelling, **use a similar umbrella image to what you photographed**.
With the default DINOv2 backend (post-PR #5), same-instance pairs land
~0.78 cosine and different-instance pairs land ~0.00 — a 3.6× wider gap than
CLIP. Threshold default is `0.60` for DINO (set in `vision/configs.yaml`);
the ambiguity band `[0.45, 0.70]` triggers fused score `0.7×embedding + 0.3×HSV`
to break ties on close calls. To deliberately fail the match, send an unrelated
image (no umbrella) — three-stage YOLO escalation will still report
`vision_num_detected=0` and `similarity=0.0`. Full benchmark in
[docs/research-umbrella-cv-best-practices.md](research-umbrella-cv-best-practices.md).

The phone's `/umbrella/:id` page will refresh every 4 s — watch the badge
flip from "Enhanced" to "Verified by CLIP match", and the similarity score
appear.

### Trigger removal

```powershell
.venv\Scripts\python.exe backend\scripts\fake_pi_event.py `
    --umbrella-id <id> --event object_removed
```

Status flips to `removed`. The "This wasn't me" button appears on the
phone. Tap it -> a missing report opens.

In `USE_AWS=false` you'll see `[MockSNS] Subject: ...` in the backend log.
To exercise the real SNS path:

```powershell
$env:USE_AWS = "true"
$env:AWS_REGION = "us-east-1"
$env:SNS_ALERT_TOPIC_ARN = "arn:aws:sns:us-east-1:080937457892:guardianrack-umbrella-alerts"
# restart backend with these env vars set, then trigger object_removed again.
# you'll get the alert email in your inbox.
```

## Quick API probes (without the UI)

| What | Command |
|---|---|
| Dashboard summary | `curl http://<LAN_IP>:8000/api/dashboard/summary` |
| Recent events | `curl http://<LAN_IP>:8000/api/dashboard/events` |
| Single umbrella | `curl http://<LAN_IP>:8000/api/umbrellas/<id>` |
| Idempotency replay | `python backend\scripts\fake_pi_event.py --event-id <reuse> --umbrella-id <id> --event heartbeat` |

## Resetting between runs

```powershell
.venv\Scripts\python.exe -m scripts.reset_db    # from PYTHONPATH=backend
```

This wipes SQLite. LocalStorage uploads under `backend\app\static_uploads\`
also accumulate; they're gitignored, safe to delete manually.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Phone can't load `/checkin` | wrong LAN IP / firewall | re-run firewall rules; try `Test-NetConnection <LAN_IP> -Port 5173` from a second PC |
| Frontend loads but every API call fails | `VITE_API_BASE` not set, browser hits `localhost:8000` from phone | restart vite with the env var |
| Register returns 503 | vision service down or `VISION_SERVICE_URL` wrong | check Terminal A still running |
| Register returns 400 "Phone photo required" | photo upload didn't finish before tap | re-upload, then register |
| Register returns 400 "No umbrella detected in image" | YOLO 3-stage escalation (640 → 1280+aug → half-conf+1280+aug) all missed; folded-black/dim/cluttered scene | tap **Pick a different photo**; retake against plain wall + good light, umbrella filling more of the frame |
| Similarity always 0 / 1.0 only | sent the same image twice; OK for happy path | use a different image to see varied scores |
| Dashboard stale | polling is 4 s; refresh manually | not a bug |

## When you eventually have a real Pi

The fake helper above is identical in shape to what az's `pi-client/simulate_event.py`
publishes via MQTT. Once a real Pi is on, drop the helper and use the MQTT path:

```bash
python pi-client/simulate_event.py \
    --config pi-client/config.aws.json \
    --event object_added --umbrella-id <id> \
    --image sample_images/capture_xxxx.jpg \
    --image-mode s3_presigned
```
