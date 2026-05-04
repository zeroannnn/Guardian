# 系統架構

GuardianRack v1.5 的整體資料流、狀態機、模組責任。

## 一句話版本

GuardianRack 不防止偷竊；它**保留 forensic evidence**（手機照片 + Pi 場景 crop + CLIP 相似度）並**第一時間通知 owner**（AWS SNS email），讓 owner 自己決定回報遺失還是已拿回。

## 架構圖

```text
┌─ Phone (owner) ─────────────┐    ┌─ Laptop (operator) ────┐
│  /checkin                   │    │  /dashboard            │
│  /umbrella/:id              │    │   summary cards        │
│  + localStorage credential  │    │   recent umbrellas     │
└──────┬──────────────────────┘    │   event timeline       │
       │                            └────────┬───────────────┘
       │ HTTPS (HTTP local dev)              │
       ↓                                     ↓
   ┌── React + Vite frontend (VITE_API_BASE) ───┐
   │   X-Session-Id header on owner-only ops    │
   ↓                                             │
┌─ FastAPI backend (port 8000) ────────────────────┐
│  ├── SQLite (dev) / RDS Postgres (prod)          │
│  ├── LocalStorage (dev) / S3Storage (USE_AWS=true)│
│  ├── vision_adapter ──── httpx ──→ vision service │
│  ├── mqtt_publisher ──── boto3 ──→ AWS IoT control│
│  ├── notifications  ──── boto3 ──→ AWS SNS publish│
│  └── /api/pi/events (HTTP entry from Lambda)     │
└────────────┬────────────────────────────────────┬┘
             │                                    │
             │ POST multipart                     │ SNS email
             │ from Lambda forwarder              ↓
             │                              [owner inbox]
   ┌─────────┴──────────────────────────────┐
   │ AWS IoT Core (us-east-1)               │
   │  ├── topic guardianrack/pi/+/events    │
   │  │     ↓ IoT Rule                      │
   │  │     → Lambda guardianrack-event-    │
   │  │       forwarder                     │
   │  │       (multipart POST → backend)    │
   │  │       errorAction → SQS DLQ         │
   │  ├── topic guardianrack/control/+/     │
   │  │   upload-request → Lambda mints     │
   │  │   presigned PUT URL → upload-url    │
   │  └── topic guardianrack/control/{node} │
   │      /capture (backend → Pi)           │
   │  ✓ S3 bucket guardianrack-event-images │
   │  ✓ SNS topic guardianrack-umbrella-    │
   │    alerts (email subscribers)          │
   └────────────────────────────────────────┘
                          ↑
                          │ MQTT mTLS
                          │
                ┌─────────┴────────────┐
                │  Pi camera node      │
                │  (real Pi or         │
                │   simulator script)  │
                │  publishes events    │
                │  + handles capture   │
                │  + S3 presigned PUT  │
                └──────────────────────┘
```

## 狀態機（umbrella.status）

```text
                    register + photo
                    + vision/register
   [no umbrella] ────────────────────→  registered
                                            │
                              Pi object_added
                              + CLIP similarity ≥ threshold
                                            ↓
                                       protected ──┐
                                            │      │
                          (re-detected, sim│      │
                           below threshold)│      │
                                            ↓      │
                                       unverified  │
                                            │      │
                                Pi object_removed  │
                                            ↓ ←────┘
                                         removed
                                            │
                                            │ ──── SNS email to owner
                                            │
                            ┌───────────────┴────────────────┐
                            │ owner: "This wasn't me"        │
                            │   (X-Session-Id required)      │
                            │            ↓                   │
                            │      reported_missing          │
                            │      + MissingReport row       │
                            │                                │
                            │ owner: "Close / I got it back" │
                            │   (X-Session-Id required)      │
                            │            ↓                   │
                            │          closed                │
                            └────────────────────────────────┘
```

`closed` 跟 `reported_missing` 互斥；都是 owner-driven 終端狀態。`removed` 是 system 自動進入的中間狀態（傘已不見、等 owner 反應）。

## 資料表 (PostgreSQL / SQLite via SQLAlchemy)

```text
sessions ── 1:1 ── umbrellas ── 1:N ── pi_events
                       │
                       └─ 1:N ── missing_reports
```

| Table | 主要欄位 |
|---|---|
| `sessions` | id, user_name, email, status, phone_photo_url, linked_umbrella_id |
| `umbrellas` | id, session_id, status, protection_mode (= "enhanced"), evidence_sources, zone, owner_photo_url, scene_crop_url, features (`phone_embedding` 512-d + `phone_hsv_histogram` 1024-d + `model_version` + `used_fallback`), metadata (`similarity`, `is_match`, `secondary_score`, `vision_num_detected`) |
| `pi_events` | id, **event_id (UNIQUE)**, node_id, event_type, umbrella_id, session_id, zone, timestamp, image_url |
| `missing_reports` | id, umbrella_id, session_id, status, note |

`pi_events.event_id` 是 Pi-side UUID，用 unique constraint 做 idempotency —  Lambda retry / 重複 publish 不會生重複 row。

## 模組責任

### Backend / Cloud
- API contract（`docs/api-contract.md`）
- Session / umbrella / event 狀態轉換
- Owner authorization (`X-Session-Id`)
- vision/service.py HTTP 接線（`vision_adapter.py`）
- AWS IoT Core publish 控制 Pi（`mqtt_publisher.py`）
- AWS SNS email alert（`notifications.py`）
- LocalStorage / S3Storage abstraction

### Frontend
- `/checkin`：name + email + photo + register flow
- `/umbrella/:id`：owner 看狀態；localStorage credential 控制 close / report 按鈕
- `/dashboard`：operator overview，無 owner-only 動作

### Pi client (az 的 framework)
- 訂閱 `guardianrack/control/{node_id}/{capture,config,restart,upload-url}`
- 收到 capture 命令後拍照（rpicam-still 或 simulator）
- publish 事件到 `guardianrack/pi/{node_id}/events`
- Image transfer 三種模式：
  - `inline_base64`（< 64 KB）
  - `metadata_only`（無圖）
  - `s3_presigned`（先 publish upload-request 拿 PUT URL，HTTPS PUT，event 帶 `s3_key`）

### Vision (GTcoding)
- FastAPI service on port 8001
- YOLO11s detection (3-stage escalation: imgsz=640 → 1280+augment → half-conf+1280+augment) + CLIP ViT-B/32 encoder (4-variant TTA averaging) + 1024-d HSV histogram secondary cue
- Endpoints: `/vision/{register,scan,identify,compare}`
- `/vision/register` returns 422 + "No umbrella detected..." when YOLO misses all three stages; backend 翻成 400 让用户重拍
- `/vision/identify` 接受 optional `gallery_features` 帶 HSV histogram → CLIP cosine 落在 [0.45, 0.70] ambiguity band 时触发 fused score `0.7×CLIP + 0.3×HSV`
- Contract 定在 `vision/api_models.py`，**backend 不直接 import torch / ultralytics**
- Plan A constants + ambiguity band rationale 详见 [`docs/research-umbrella-cv-best-practices.md`](research-umbrella-cv-best-practices.md)

### Infra (bread, infra/)
- `deploy.py` idempotent deploy（S3 + SQS DLQ + Lambda + IoT Rules + SNS topic + email subs）
- `teardown.py` 對應清掉
- voclabs constraints 處理（用 LabRole、SES → SNS pivot、區域限 us-east-1）

## Ownership Table

| Area | Primary owner | Coordinates with |
|---|---|---|
| API contract | Backend (bread) | Frontend, Pi, Vision |
| Owner check-in UI | Frontend | Backend |
| Dashboard storytelling | Frontend | Backend, Integration |
| Pi event upload | Pi (az) | Backend |
| Camera capture / control commands | Pi (az) | Backend |
| Vision pipeline | ML/Vision (GTcoding) | Backend |
| AWS deployment (cloud-side) | Backend (bread) | All |
| Owner auth model | Backend (bread) | Frontend |
| Demo storytelling / video | Integration (bread) | All |

## 重要設計決策

- **Drop Basic mode** —  v1.5 起 phone photo 必填。`evidence_sources=["pi_camera"]` 沒 ReID 意義，halve test matrix。
- **Backend 不直接 import heavy ML** —  全走 `vision/service.py` HTTP，backend 啟動 < 1 秒。
- **Idempotency 在 Postgres 層** —  `pi_events.event_id` UNIQUE constraint，足夠 demo scale，不引入 DynamoDB Powertools。
- **Image transfer：preferred = S3 presigned PUT** —  inline_base64 留 < 64 KB 的 fallback；metadata_only 給 link-only 場景。MQTT 訊息上限 128 KB 不切 chunk。
- **Owner credential = session_id-as-bearer**（傳在 `X-Session-Id` header）—  hackathon-grade auth，足夠 demo；production 應升級到 magic-link email + HMAC token。
- **SES 換成 SNS** —  voclabs 完全擋 SES；demo 用 single shared SNS topic 帶 email subscribers。
- **AWS IoT Rule → Lambda → backend HTTP** —  Lambda 同步 invoke，retry 內建在 handler；errorAction → SQS DLQ。

## MVP 限制（已知 + 故意）

- 沒有 fine-tuned ReID；pretrained CLIP + Plan A (TTA + HSV ambiguity-band fusion + detection escalation) 已是 v1.5 上限，fine-tune 仍是 v2 工作。詳見 [`docs/research-umbrella-cv-best-practices.md`](research-umbrella-cv-best-practices.md)。
- 沒有 magic-link recovery（清 localStorage / 換裝置 = 失去 owner 身份）
- 沒有 HTTPS（HTTP-only，session_id 在 LAN 可被嗅探）
- 沒有 rate limit / abuse prevention
- 沒有 Alembic migration（用 `scripts/reset_db.py` 一鍵重建）
- backend / vision / frontend 還沒上 AWS（video demo 不需要）

詳細的 ML domain gap、Pi inference benchmarks、Sharing E Umbrella 教訓，見 `~/.claude/projects/d--Coding-Guardian-Rack/memory/` 各份 reference 檔。
