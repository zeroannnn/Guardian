# Backend 說明

這個資料夾是 GuardianRack 的 FastAPI 後端。它負責管理使用者 session、雨傘資料、Raspberry Pi 事件、缺失通報、圖片上傳位置，以及 dashboard API。

## 這份程式在做什麼

- 建立臨時使用者 session。
- 接收手機端可選的雨傘近照。
- 建立 Basic / Enhanced protection 的 umbrella record。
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
- `app/config.py`: 從環境變數讀取 `DATABASE_URL`、`UPLOAD_DIR`、`CORS_ORIGINS`。
- `app/storage.py`: 圖片上傳 storage abstraction，目前是 `LocalStorage`，之後可換 S3。
- `app/vision_adapter.py`: 後端和 vision service 的 HTTP 接線層。
- `app/scene_pipeline.py`: scene frame tracking、added/removed 判斷、DB 狀態更新。
- `app/static_uploads/`: local dev 圖片上傳資料夾。實際圖片會被 `.gitignore` 忽略。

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
- `Umbrella.features` 目前會存 registration embedding 與相關 metadata；欄位命名要和 vision service 回傳對齊。

## 已知限制

- 目前沒有 authentication。
- 目前沒有真正的 push notification，只會 log 訊息。
- 目前沒有 robust umbrella detection。
- 目前 auto-create tables 只適合 MVP，不適合正式 migration。
- LocalStorage 不適合正式上雲，container 重啟可能遺失檔案。

## 常用指令

```bash
docker compose up --build
docker compose down
docker compose down -v
curl -sS http://localhost:8000/health
```
