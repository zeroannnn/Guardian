# API Contract

這份文件是 backend、frontend、Pi client 之間的共同約定。除非三邊都同步更新，否則不要改 endpoint path、request field、response field。

Integration / Docs owner 需要維護這份文件。只要 backend API、frontend API client、或 Pi event payload 有改，這份文件也要同步更新。

Base URL for local development:

```text
http://localhost:8000
```

## Sessions

### POST `/api/sessions`

建立臨時 session。

Response example:

```json
{
  "id": "session-id",
  "created_at": "2026-04-25T11:31:12Z",
  "expires_at": null,
  "status": "created",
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

註冊雨傘。手機照片有無都可以。

Response:

```json
{
  "umbrella_id": "umbrella-id",
  "protection_mode": "basic",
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
- `features`
- `metadata`
- `recent_events`

### POST `/api/umbrellas/{umbrella_id}/report-missing`

使用者表示「這不是我拿的」。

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

使用者確認拿回或結束保護。

## Pi Events

### POST `/api/pi/events`

Pi node 的主要整合 endpoint。

Content type:

```text
multipart/form-data
```

Form fields:

- `node_id`: required，例如 `ground_guardian`、`exit_guardian`
- `event_type`: required
- `umbrella_id`: optional
- `session_id`: optional
- `zone`: optional，例如 `A`、`B`、`C`
- `timestamp`: optional ISO timestamp
- `metadata`: optional JSON object string
- `image`: optional image file

Supported `event_type`:

- `object_added`
- `object_removed`
- `umbrella_exit`
- `heartbeat`

Response:

```json
{
  "event_id": "event-id",
  "affected_umbrella": null,
  "message": "Heartbeat received from ground_guardian."
}
```

## Dashboard

### GET `/api/dashboard/summary`

Response fields:

- `total_umbrellas`
- `protected_umbrellas`
- `visible_umbrellas`
- `removed_umbrellas`
- `missing_reports`
- `pi_events_today`
- `basic_mode_count`
- `enhanced_mode_count`

### GET `/api/dashboard/events`

Recent Pi events, newest first.

### GET `/api/dashboard/umbrellas`

Recent umbrellas, newest first.

## 不要破壞的 contract

- Frontend 依賴 `umbrella_id`、`protection_mode`、`status`、`evidence_sources`、圖片 URL 欄位。
- Pi client 依賴 `/api/pi/events` 的 form field 名稱。
- Dashboard 依賴 summary count 欄位名稱。
- `image_url`、`owner_photo_url`、`scene_crop_url` 可以是 relative URL，例如 `/uploads/...`。
