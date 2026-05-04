# GuardianRack

GuardianRack 是一個 AIoT 校園財物安全 hackathon MVP。場景是大學圖書館入口的雨傘放置區：下雨天學生常把傘放在門口，容易被誤拿、交換或遺失，而且通常沒有任何 ownership trace。

GuardianRack **不防止偷竊**（沒有實體鎖、沒有 GPS）。它做兩件事：
1. **留下 forensic evidence**：手機照片 + Pi camera scene crop + CLIP 相似度分數，所有事件 timestamp。
2. **第一時間通知 owner**：傘被拿走時，AWS SNS email 立刻送進信箱，狀態頁同步紅燈。

這個 design choice 是 2017 年中國 Sharing E Umbrella（300 K 把傘 3 個月遺失）案例反推 —  純 detection 沒有 anchoring + accountability 註定失敗，evidence + alert 才是 v1.5 真正的 value prop。

## 現在能做什麼

- 使用者掃 QR、填 name + email、上傳手機近照、註冊雨傘 (`/checkin`)
- Backend 呼叫 vision service `/vision/register` 取 CLIP embedding 存進 DB
- Backend 透過 AWS IoT Core publish capture command 觸發 Pi 拍照
- Pi 把 `object_added/object_removed/umbrella_exit/heartbeat` 事件 publish 到 IoT Core；大圖片走 S3 presigned PUT URL
- AWS IoT Rule → Lambda forwarder → backend HTTP（含 idempotency dedupe）
- Backend 對 Pi scene crop 跑 vision/identify、CLIP cosine similarity → 通過 threshold 變 `protected`，否則 `unverified`
- Pi 偵測 removed 事件 → backend SNS publish → owner email 收到 alert
- Owner 在 `/umbrella/:id` 看狀態；`Close` 與 `This wasn't me` 兩個 owner-only 動作受 `X-Session-Id` 保護
- Operator dashboard `/dashboard` 顯示 summary cards、recent umbrellas、event timeline

## 目前還不是什麼

- 還沒有 fine-tuned umbrella ReID（pretrained CLIP zero-shot 對 fungible items 區分能力有限）— v1.5 已加 Plan A：CLIP TTA averaging + 1024-d HSV histogram fusion 在 ambiguity band [0.45, 0.70] 做 tie-break、YOLO 偵測 3-stage escalation (640 → 1280+aug → half-conf+1280+aug)、threshold 從 0.75 降到 0.55；fine-tune 仍是 v2 工作。詳見 [docs/research-umbrella-cv-best-practices.md](docs/research-umbrella-cv-best-practices.md)。
- Backend / vision service / frontend 還沒上 AWS（用 video demo 取代 live demo）
- Owner credential 是 session_id-as-bearer，沒有 magic-link cross-device recovery
- 沒做 rate limit / formal audit logging / Alembic migration / HTTPS

## 專案架構（v1.5）

```text
┌─ Phone (owner) ─────────────┐    ┌─ Laptop (operator) ────┐
│ /checkin /umbrella/:id      │    │ /dashboard             │
│ + localStorage credential   │    └────────┬───────────────┘
└──────┬──────────────────────┘             │
       │ HTTPS                              │
       ↓                                    ↓
   ┌── React + Vite frontend (VITE_API_BASE) ──┐
   │   X-Session-Id header on owner ops        │
   ↓                                            │
┌─ FastAPI backend ──────────────────────────────┐
│  ├── PostgreSQL / SQLite (dev)                 │
│  ├── LocalStorage / S3Storage (USE_AWS=true)   │
│  ├── vision_adapter ──httpx──→ vision service  │
│  ├── mqtt_publisher ──boto3──→ AWS IoT control │
│  └── notifications  ──boto3──→ AWS SNS publish │
└─────────────────────────────────────────────────┘
                       ↑                  ↓
                       │ POST multipart   │ SNS email
                       │                  ↓
                ┌──────┴───────┐    [owner inbox]
                │ AWS IoT Core │
                │ ├ Rule → Lambda forwarder
                │ │   errorAction → SQS DLQ
                │ ├ S3 presigned PUT URLs
                │ └ control topics ──┐
                └────────────────────┤
                                     ↓
                          [Pi client / simulator]
```

更多架構細節：[docs/architecture.md](docs/architecture.md)。

## 快速啟動

最簡單的本機 dev（SQLite + LocalStorage + mock SNS、無 Docker、無 AWS）：

```bash
# repo root
python -m venv .venv
.venv/Scripts/pip install -r backend/requirements.txt -r vision/requirements.txt
cd frontend && npm install && cd ..

# Terminal A: vision service
PYTHONPATH=. .venv/Scripts/python -m uvicorn vision.service:app --port 8001

# Terminal B: backend (SQLite)
PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" \
    USE_AWS=false VISION_SERVICE_URL="http://127.0.0.1:8001" \
    .venv/Scripts/python -m scripts.reset_db
PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" \
    USE_AWS=false VISION_SERVICE_URL="http://127.0.0.1:8001" \
    .venv/Scripts/python -m uvicorn app.main:app --port 8000
# VISION_MATCH_THRESHOLD defaults to 0.55 since Plan A; only override for tuning

# Terminal C: frontend
cd frontend && npm run dev
```

打開：

- `http://localhost:5173/checkin`
- `http://localhost:5173/dashboard`

模擬 Pi 事件（不用真 Pi、不用 AWS）：

```bash
.venv/Scripts/python backend/scripts/fake_pi_event.py \
    --umbrella-id <id> --event object_added \
    --image vision/img_converted/openimages_22009267df1eef43.jpg
```

整套 e2e smoke test：

```bash
.venv/Scripts/python backend/scripts/e2e_smoke.py
```

> 想直接從手機測（同 Wi-Fi 或行動數據 + 公網 IP）：見 [docs/manual-test-guide.md](docs/manual-test-guide.md)。

## AWS 部署（已部署的 cloud 元件）

`infra/deploy.py` 是 idempotent deploy script，已部署到 hackathon AWS Academy voclabs account：

- S3 bucket `guardianrack-event-images-<account>`（block-public-access、SSE-S3、7-day lifecycle）
- SQS DLQ
- Lambda `guardianrack-event-forwarder`（用預建的 `LabRole`）
- IoT Rules `guardianrack_pi_events` + `guardianrack_upload_request`
- SNS topic `guardianrack-umbrella-alerts`

backend / vision / frontend 還沒上雲，video demo 不需要。詳細：[infra/README.md](infra/README.md)、[docs/deployment-notes.md](docs/deployment-notes.md)。

## Demo Flow

完整：[docs/demo-flow.md](docs/demo-flow.md)。最短版：

1. `/checkin` → 填 name + email + 拍照 → Register
2. 跑 `fake_pi_event.py --event object_added --umbrella-id <id> --image <jpg>`
3. `/umbrella/:id` 看到 status = `protected`、CLIP similarity 分數
4. 跑 `fake_pi_event.py --event object_removed --umbrella-id <id>`
5. owner email 收到 SNS alert（USE_AWS=true）；`/umbrella/:id` 變紅
6. owner 按 "This wasn't me" → `reported_missing`，dashboard 對應 count + 1

## 文件導覽

跨團隊：

- [docs/architecture.md](docs/architecture.md) —  系統架構、資料流、狀態機、模組責任
- [docs/api-contract.md](docs/api-contract.md) —  backend / frontend / pi-client 共用 contract（含 owner auth header）
- [docs/demo-flow.md](docs/demo-flow.md) —  現場 / 影片 demo 腳本
- [docs/deployment-notes.md](docs/deployment-notes.md) —  AWS 上雲方向 + voclabs 限制
- [docs/manual-test-guide.md](docs/manual-test-guide.md) —  沒 Pi 也能 hands-on 測 frontend + backend
- [docs/research-umbrella-cv-best-practices.md](docs/research-umbrella-cv-best-practices.md) —  Plan A 背景：CLIP TTA + HSV fusion + detection escalation 的論證、benchmarks 與閾值來源

各組同學：

- [backend/README.md](backend/README.md) —  後端跑法、env vars、API 責任、不能破壞的 contract
- [frontend/README.md](frontend/README.md) —  前端頁面、API dependency、UI 待辦
- [pi-client/README.md](pi-client/README.md) —  Pi event simulator、CLI、`--image-mode s3_presigned` 流程
- [vision/README.md](vision/README.md) —  YOLO11s + CLIP，contract 定在 `vision/api_models.py`
- [infra/README.md](infra/README.md) —  AWS deploy / teardown、voclabs constraint

## Repository Layout

```text
guardianrack/
  backend/       FastAPI backend + Postgres/SQLite models + storage + vision_adapter
  frontend/     React + Vite + TypeScript demo UI
  pi-client/    Pi MQTT client (simulator + real Pi capable)
  vision/       YOLO11s + CLIP service (FastAPI on :8001)
  infra/        idempotent AWS deploy (Lambda + IoT + S3 + SNS + DLQ)
  docs/         cross-team documentation
```

## Team Division

| Area | Owner |
|---|---|
| Backend + integration + AWS | bread |
| ML / Vision pipeline | GTcoding |
| Pi A (ground_guardian, real hardware) | az |
| Frontend | (open / sharon TBC) |

## v1.5 完成度

| Layer | 狀態 |
|---|---|
| Backend code (drop Basic, vision wiring, idempotency, owner auth, SNS) | ✅ |
| AWS infra (S3 / SQS / Lambda / IoT Rules / SNS) | ✅ deployed to voclabs |
| Pi client (s3_presigned image_mode) | ✅ az's framework + bread additions |
| Frontend UI (drop Basic, name+email, owner auth, CLIP score display) | ✅ |
| Vision service (YOLO11s + CLIP ViT-B/32) | ✅ pretrained + Plan A (TTA, HSV fusion, detect-escalation) |
| Vision fine-tune (CLIP-ReID for fungible items) | ⏳ ML team v2 |
| Backend on AWS (App Runner / EC2) | ⏳ video demo 不需要 |
| Frontend on AWS (S3 + CloudFront) | ⏳ 同上 |

## 常用指令

```bash
# 後端 + DB（SQLite dev）
PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" .venv/Scripts/python -m scripts.reset_db
PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" USE_AWS=false \
    VISION_SERVICE_URL="http://127.0.0.1:8001" .venv/Scripts/python -m uvicorn app.main:app --reload

# 前端
cd frontend && npm run dev

# Vision
PYTHONPATH=. .venv/Scripts/python -m uvicorn vision.service:app --port 8001

# Fake Pi
.venv/Scripts/python backend/scripts/fake_pi_event.py --umbrella-id <id> --event heartbeat

# E2E smoke
.venv/Scripts/python backend/scripts/e2e_smoke.py

# AWS deploy / re-deploy after voclabs session reset
.venv/Scripts/python infra/deploy.py
```

## AWS Deployment Direction

完整 cloud 路線見 [docs/deployment-notes.md](docs/deployment-notes.md)。重點：

- **已自動化** (infra/deploy.py)：S3、SQS DLQ、Lambda、IoT Rules、SNS topic + email subscriptions
- **voclabs 限制**：不能 create IAM role（用 `LabRole`）；SES 完全擋（pivot 到 SNS）；session 過期重跑 deploy.py 即可
- **未上雲**：backend / vision / frontend；可選 EC2 + nginx 或 App Runner / Amplify
