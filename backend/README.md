# Backend 說明

這個資料夾是 GuardianRack 的 FastAPI 後端。它負責管理使用者 session、雨傘資料、Raspberry Pi 事件、缺失通報、圖片上傳位置，以及 dashboard API。

## 這份程式在做什麼

- 建立臨時使用者 session。
- 接收手機端可選的雨傘近照。
- 建立 Enhanced protection 的 umbrella record（v1.5 起一律 enhanced，phone photo 必填）。
- 提供 Pi event consumer 要寫入的資料模型與狀態轉換邏輯。
- 根據 `object_added` / `object_removed` 更新雨傘狀態。
- 提供 dashboard summary、recent events、recent umbrellas。
- 使用 PostgreSQL 儲存資料。
- 使用 local filesystem 儲存開發用上傳圖片。

## 怎麼跑

建議用 repo root 的 Docker Compose：

```bash
cd guardianrack
docker compose up --build
```

後端網址：

```text
http://localhost:8000
```

API docs：

```text
http://localhost:8000/docs
```

如果只想在本機跑 FastAPI，需要先有 PostgreSQL，並設定 `DATABASE_URL`：

```bash
cd guardianrack
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
PYTHONPATH=backend uvicorn app.main:app --reload
```

## 重要檔案

- `app/main.py`: 所有 API routes 和 MVP business logic 都在這裡，方便新手直接追流程。
- `app/models.py`: SQLAlchemy database tables，包含 Session、Umbrella、PiEvent、MissingReport。
- `app/database.py`: 建立 SQLAlchemy engine 和 DB session。
- `app/schemas.py`: Pydantic request models (`SessionCreate`)。
- `app/config.py`: 從環境變數讀取 DB / upload / CORS / vision service / AWS 設定。
- `app/storage.py`: 圖片上傳 abstraction：`LocalStorage`（dev）+ `S3Storage`（USE_AWS=true）。
- `app/vision_adapter.py`: HTTP client to `vision/service.py:8001`，提供 `register_phone_photo` + `identify_pi_scene`。也 export `VisionNoDetection`（vision 422 → backend 400 retake-photo），`identify_pi_scene` 接 `gallery_features` 帶 HSV histogram 觸發 Plan A fused match。
- `app/mqtt_publisher.py`: 發 MQTT capture command 到 AWS IoT Core 控制 Pi。
- `app/notifications.py`: SNS publish；雨傘被拿走時通知 owner（voclabs 擋 SES，走 SNS topic + email subscribers）。
- `app/static_uploads/`: local dev 圖片上傳資料夾。實際圖片會被 `.gitignore` 忽略。
- `scripts/reset_db.py`: 一鍵 `drop_all + create_all`。Demo 前用（hackathon 不導 Alembic）。

## 環境變數

| Var | Default | 說明 |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://guardianrack:guardianrack@localhost:5432/guardianrack` | Postgres 連線字串 |
| `UPLOAD_DIR` | `app/static_uploads` | LocalStorage 上傳資料夾 |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | 逗號分隔 |
| `VISION_SERVICE_URL` | `http://localhost:8001` | vision/service.py 位置 |
| `VISION_MATCH_THRESHOLD` | `0.55` | CLIP cosine threshold；Plan A 從 0.75 降到 0.55 因為 HSV histogram 補了 ambiguity band [0.45, 0.70]。詳見 `docs/research-umbrella-cv-best-practices.md` 與 `vision/scripts/clip/calibrate_threshold.py` |
| `USE_AWS` | `false` | `true` 時啟用 S3Storage、IoT publish。SNS publish 獨立 gate 在 `SNS_ALERT_TOPIC_ARN` |
| `AWS_REGION` | `us-east-1` | |
| `AWS_S3_BUCKET` | `guardianrack-event-images` | S3 bucket name |
| `CLOUDFRONT_DOMAIN` | (unset) | 設了的話 S3 URL 走 CloudFront |
| `SES_SENDER_EMAIL` | (unset) | 非 voclabs 環境用；voclabs 擋 SES |
| `SNS_ALERT_TOPIC_ARN` | (unset) | voclabs 通知主路徑：alert 走這個 topic 給 confirmed email subscribers |
| `IOT_TOPIC_PREFIX` | `guardianrack` | 控制/事件 topic 共同前綴 |

## API 介面

Sessions:

- `POST /api/sessions`
- `GET /api/sessions/{session_id}`
- `POST /api/sessions/{session_id}/photo`
- `POST /api/sessions/{session_id}/register`

Umbrellas:

- `GET /api/umbrellas/{umbrella_id}`
- `POST /api/umbrellas/{umbrella_id}/report-missing`
- `POST /api/umbrellas/{umbrella_id}/close`

Pi event ingestion:

- AWS IoT Core rule -> Lambda / consumer -> backend data store
- `POST /api/pi/events` 目前保留給 local development / compatibility，不是正式 Pi 整合主路徑

Dashboard:

- `GET /api/dashboard/summary`
- `GET /api/dashboard/events`
- `GET /api/dashboard/umbrellas`

## Backend / Cloud 同學要做什麼

目前 codebase 只是可跑的 backend skeleton。要做到完整成果，後端同學的責任不只是 API，也包含 cloud readiness。

- 確認 API response fields 與 MQTT consumer 寫入資料格式是否符合 frontend、pi-client、vision adapter 需求。
- 補更完整的 error handling 和 validation。
- 規劃 session 過期和 timeout 行為。
- 把 `LocalStorage` 換成 `S3Storage`，如果要上 AWS。
- 把 `Base.metadata.create_all()` 換成 Alembic migration，如果要長期維護。
- 加上 authentication 或 demo token，如果之後需要限制 dashboard 存取。
- 規劃 RDS PostgreSQL 連線、secrets、正式環境變數。
- 加上 request logging、MQTT event audit trail、基本 observability。
- 和 Integration owner 一起維護 `docs/api-contract.md`，API 改動要同步文件。

## 從目前 codebase 到完整成果的後端 loading

- API / state machine: session、umbrella、Pi event、missing report 的狀態轉換要更嚴謹。
- Cloud storage: 把 local upload 換成 S3，處理 public URL 或 signed URL。
- Database: RDS、migration、index、資料清理策略。
- Security: dashboard 存取控制、Pi node token、基本 abuse prevention。
- Notification: 從 log mock 換成 SNS、LINE Bot、email 或其他通知方式。
- Reliability: health check、structured logs、error traces、部署設定。

## 不要破壞的地方

- 不要隨便改 API path，frontend 會依賴。
- 不要隨便改 response field 名稱，例如 `umbrella_id`、`protection_mode`、`evidence_sources`、`image_url`。
- MQTT event payload 欄位名稱要保持穩定：
  `event_id`、`node_id`、`event_type`、`umbrella_id`、`session_id`、`zone`、`timestamp`、`metadata`、`image`。
- `storage.save_upload(file, prefix) -> public_url` 這個介面要保留，之後換 S3 才不會影響其他程式。
- `register_phone_photo(...)` 回傳的 `embedding` + `hsv_histogram` + `model_version` + `used_fallback` 要能存進 `Umbrella.features` JSON 欄位（key: `phone_embedding`, `phone_hsv_histogram`, `model_version`, `used_fallback`）。

## 已知限制

- 目前沒有 authentication。
- 目前沒有真正的 push notification，只會 log 訊息。
- Detection 已加 3-stage escalation（default → imgsz=1280+TTA → half-conf+1280+TTA），但仍是 pretrained YOLO，沒有 fine-tuned ReID。
- 目前 auto-create tables 只適合 MVP，不適合正式 migration。
- LocalStorage 不適合正式上雲，container 重啟可能遺失檔案。

## 常用指令

```bash
docker compose up --build
docker compose down
docker compose down -v
curl -sS http://localhost:8000/health
```
