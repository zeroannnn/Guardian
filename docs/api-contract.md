# API Contract

這份文件是 backend、frontend、Pi client 之間的共同約定。除非三邊都同步更新，否則不要改 endpoint path、response field、MQTT topic、payload field。

Integration / Docs owner 需要維護這份文件。只要 backend API、frontend API client、或 Pi event topic / payload 有改，這份文件也要同步更新。

Base URL for local development:

```text
http://localhost:8000
```

## Sessions

### POST `/api/sessions`

建立臨時 session。**自 v1.5 起 `user_name` + `email` 必填**（用於後續 SES 通知）。

Request body:

```json
{
  "user_name": "Bread",
  "email": "bread.takeabread@gmail.com"
}
```

Response example:

```json
{
  "id": "session-id",
  "created_at": "2026-04-25T11:31:12Z",
  "expires_at": null,
  "status": "created",
  "user_name": "Bread",
  "email": "bread.takeabread@gmail.com",
  "phone_photo_url": null,
  "linked_umbrella_id": null,
  "checkin_url": "/checkin",
  "status_url": null,
  "linked_umbrella": null
}
```

### GET `/api/sessions/{session_id}`

取得 session 和 linked umbrella。

### POST `/api/sessions/{session_id}/photo`

Multipart upload。

Form fields:

- `file`: image file

Response:

```json
{
  "session_id": "session-id",
  "phone_photo_url": "/uploads/phone_photos/file.jpg",
  "status": "photo_uploaded"
}
```

### POST `/api/sessions/{session_id}/register`

註冊雨傘。**v1.5 起需要先上傳手機照片**（沒上傳會回 400）。Backend 會：
1. 呼叫 `vision/service.py /vision/register` 取得 phone CLIP embedding + 1024-d HSV histogram
2. 存到 `umbrellas.features.{phone_embedding, phone_hsv_histogram, model_version, used_fallback}`
3. 透過 MQTT publish capture command 到 `guardianrack/control/{node_id}/capture` 觸發 Pi 拍照

兩種 400 的可能：

- `Phone photo required`：使用者沒先 POST `/photo`。
- `No umbrella detected in image. Try better lighting...`：vision service 在 strict mode 下回 422（YOLO 三段 escalation 全 miss），backend 翻譯成 400 並把 detail 原文帶回，前端可以提示 retake photo。

如果 vision service 不可用會回 503。

Response:

```json
{
  "umbrella_id": "umbrella-id",
  "protection_mode": "enhanced",
  "message": "Now place your umbrella in the monitored area."
}
```

## Umbrellas

### GET `/api/umbrellas/{umbrella_id}`

取得單一雨傘狀態。

Important response fields:

- `id`
- `session_id`
- `status`
- `protection_mode`
- `evidence_sources`
- `zone`
- `owner_photo_url`
- `scene_crop_url`
- `checkin_time`
- `removed_time`
- `last_seen_time`
- `features` — JSON object containing:
  - `phone_embedding` — 512-d CLIP ViT-B/32 vector (TTA-averaged over 4 variants)
  - `phone_hsv_histogram` — 1024-d L1-normalised HSV histogram (16×16×4 bins)
  - `model_version` — e.g. `"yolo11s+clip-vit-b32"`
  - `used_fallback` — `false` 在 strict 模式下；`true` 只可能在非 strict caller (e.g. `/vision/compare`)
- `metadata` — JSON object containing:
  - `similarity` — top match score (CLIP cosine outside [0.45, 0.70] band, fused 0.7×CLIP + 0.3×HSV inside)
  - `is_match` — `true` when `similarity >= VISION_MATCH_THRESHOLD`
  - `secondary_score` — Plan A: HSV histogram cosine of the top match (0.0 when gallery_features not provided)
  - `vision_num_detected` — how many umbrellas YOLO localised in the Pi scene
- `recent_events`

### POST `/api/umbrellas/{umbrella_id}/report-missing`

使用者表示「這不是我拿的」。**Owner-only**：必須帶 `X-Session-Id: <session_id>` header；header 不存在或對不上 `umbrella.session_id` 會回 403。

Frontend 從 `localStorage.getItem('grSession_<umbrella_id>')` 拿 session_id（在 `/checkin` register 完寫進去的）。

Response:

```json
{
  "id": "report-id",
  "umbrella_id": "umbrella-id",
  "session_id": "session-id",
  "created_at": "2026-04-25T11:35:00Z",
  "note": "Reported from owner status page",
  "status": "open"
}
```

### POST `/api/umbrellas/{umbrella_id}/close`

使用者確認拿回或結束保護。**Owner-only**：跟 `report-missing` 同樣要 `X-Session-Id` header；對不上 `umbrella.session_id` → 403。

## Pi Events

Pi node 的主要整合介面是 MQTT，不是直接呼叫 backend HTTP。

### Publish Topic

```text
guardianrack/pi/{node_id}/events
```

Examples:

- `guardianrack/pi/ground_guardian/events`
- `guardianrack/pi/exit_guardian/events`

### Payload fields

- `event_id`: required，UUID，用於 idempotency
- `node_id`: required，例如 `ground_guardian`、`exit_guardian`
- `event_type`: required
- `timestamp`: required，ISO timestamp
- `umbrella_id`: optional
- `session_id`: optional
- `zone`: optional，例如 `A`、`B`、`C`
- `metadata`: optional JSON object
- `image`: optional object；目前可用 `transfer_mode=inline_base64` 或 `transfer_mode=metadata_only`，正式環境建議改成 S3 URL 或 pre-signed upload flow

Supported `event_type`:

- `object_added`
- `object_removed`
- `umbrella_exit`
- `heartbeat`

Payload example:

```json
{
  "event_id": "event-id",
  "node_id": "ground_guardian",
  "event_type": "object_added",
  "timestamp": "2026-04-30T12:34:56Z",
  "umbrella_id": "umbrella-id",
  "session_id": "session-id",
  "zone": "B",
  "metadata": {
    "confidence": 0.91
  },
  "image": {
    "filename": "event.jpg",
    "content_type": "image/jpeg",
    "size_bytes": 65536,
    "transfer_mode": "inline_base64",
    "base64": "..."
  }
}
```

### 實測備註

- 小圖可使用 `transfer_mode=inline_base64`
- 真 camera 大圖在目前過渡版本中會使用 `transfer_mode=metadata_only`
- `metadata_only` 代表 event 只攜帶圖片描述資訊，不直接攜帶 binary 內容

### Control Topic Draft

Pi 端目前已實作並訂閱以下 control topics：

- `guardianrack/control/{node_id}/config`
- `guardianrack/control/{node_id}/capture`
- `guardianrack/control/{node_id}/restart`

`capture` topic 第一版 payload：

```json
{
  "event_type": "object_added",
  "umbrella_id": "umbrella-id",
  "session_id": "session-id",
  "zone": "B",
  "image_mode": "auto"
}
```

目前 Pi client 只會驗證並印出這筆 command，不直接執行 capture script。為了先讓 backend 與 Pi 對齊 control contract。

### v1 Workflow

目前 v1 採用 command-triggered 流程：

```text
Frontend -> Backend -> AWS IoT Core control topic -> Pi
Pi -> AWS IoT Core event topic -> Backend consumer -> Frontend
```

補充：

- `capture` / `config` / `restart` 屬於 backend -> Pi 的 control plane。
- `guardianrack/pi/{node_id}/events` 屬於 Pi -> backend 的 event/data plane。
- Pi 端需要以 `--stay-connected` 維持 MQTT 連線，才能持續接收 control topic。
- 目前完成的是 command-triggered capture / publish 與直接 `Pi -> AWS IoT Core` 通路。

### Consumer responsibility

- AWS IoT Core 透過 rule 將事件轉送到 Lambda（`guardianrack-event-forwarder`），Lambda 再 POST 到 backend `/api/pi/events`。
- Consumer 負責驗證 payload、處理圖片、更新 umbrella 狀態、寫入 `pi_events`。
- Frontend 只透過 backend HTTP API 讀資料，不直接碰 MQTT。

### Idempotency (v1.5)

- `event_id` 在 `POST /api/pi/events` form 是**必填**（之前 optional）。
- Backend 對 `pi_events.event_id` 加 unique constraint。重複 `event_id` 回 200 + `idempotent: true` flag，不重建 row。
- Lambda 失敗 retry 時走得通；同一個 `event_id` 不會產生重複 evidence。

### Deprecated topics

- `nodes/{node_id}/command`（Rose 早期 prototype 用過）**已棄用**。所有 backend → Pi 控制走 `guardianrack/control/{node_id}/{capture,config,restart,upload-url}`。

### Legacy compatibility

- `POST /api/pi/events` 仍是 Lambda 轉送的目標 endpoint；同時對 local development / mosquitto fallback 開放。

## Dashboard

### GET `/api/dashboard/summary`

Response fields:

- `total_umbrellas`
- `protected_umbrellas`
- `visible_umbrellas`
- `verified_umbrellas` （v1.5 新增：CLIP similarity 通過 threshold 的）
- `removed_umbrellas`
- `missing_reports`
- `pi_events_today`
- `enhanced_mode_count` (v1.5: Basic mode 已移除，這個欄位實質等同 `total_umbrellas`)

### GET `/api/dashboard/events`

Recent Pi events, newest first.

### GET `/api/dashboard/umbrellas`

Recent umbrellas, newest first.

## Owner Authorization

`POST /api/umbrellas/:id/close` 與 `/api/umbrellas/:id/report-missing` 是 **owner-only** 動作，必須帶 `X-Session-Id` header，值必須符合 `umbrella.session_id`。任何其他 endpoint（包含 GET）都是 public。

設計取捨：session_id 是 hackathon-grade bearer credential。Frontend `/checkin` register 完把 `session_id` 存到 `localStorage[grSession_<umbrella_id>]`，`/umbrella/:id` 讀出來、條件渲染 owner 動作 + 帶到 API header。

Backend 用 `assert_owner()` helper 集中檢查；frontend 用 visitor banner 提示沒有 owner credential 的訪客。

未來升級路徑（v2）：magic-link email + HMAC token 替換 session-as-bearer，達成 cross-device recovery + 抵禦 LAN sniffer。

## 不要破壞的 contract

- Frontend 依賴 `umbrella_id`、`protection_mode`、`status`、`evidence_sources`、圖片 URL 欄位。
- Pi client 依賴 MQTT topic 與 payload field 名稱（含 v1.5 加的 `upload-request` / `upload-url` 控制 topics 與 `transfer_mode=s3_reference`）。
- Dashboard 依賴 summary count 欄位名稱。
- `image_url`、`owner_photo_url`、`scene_crop_url` 可以是 relative URL，例如 `/uploads/...`，也可以是 absolute https://...（S3 / CloudFront）。
- `X-Session-Id` header 名稱不要改（frontend `localStorage` key + backend `assert_owner` 都吃這個）。
