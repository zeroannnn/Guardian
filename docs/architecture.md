# 系統架構

這份文件說明 GuardianRack 的整體資料流和各 team 的責任邊界。

## 一句話版本

GuardianRack 讓使用者用手機建立雨傘保護 session，Raspberry Pi camera node 回報雨傘放置和移除事件，backend 儲存 session、umbrella、image evidence、event，frontend 顯示使用者狀態和 dashboard。

## 架構圖

```text
使用者手機
  /checkin
  optional phone photo
        |
        v
Frontend React/Vite
        |
        v
Backend FastAPI  --------------------> PostgreSQL
        |                                  |
        |                                  +-- sessions
        |                                  +-- umbrellas
        |                                  +-- pi_events
        |                                  +-- missing_reports
        |
        +-- LocalStorage /uploads
        |
        +-- vision_adapter mock features
        ^
        |
Lambda / MQTT consumer
        ^
        |
AWS IoT Core
        ^
        |
Pi client / Raspberry Pi camera node
  object_added
  object_removed
  umbrella_exit
  heartbeat
```

## Protection modes

Basic Protection Mode:

- 使用者建立 session。
- 使用者不提供手機照片。
- 使用者註冊雨傘。
- Pi camera 回報 `object_added`。
- Backend 以 Pi evidence 建立保護資料。
- `evidence_sources = ["pi_camera"]`。

Enhanced Protection Mode:

- 使用者建立 session。
- 使用者上傳手機近照。
- 使用者註冊雨傘。
- Pi camera 回報 `object_added`。
- Backend 融合 phone photo + Pi scene crop。
- `evidence_sources = ["phone_photo", "pi_camera"]`。

## 各模組責任

Backend / Cloud:

- API contract。
- Database models。
- Session / umbrella / event state transitions。
- Image storage abstraction。
- Notification mock。
- 最終成果還需要 RDS、S3、secrets、deployment、migration、logging。

Frontend:

- 使用者 check-in flow。
- 雨傘狀態頁。
- Dashboard demo view。
- 呼叫 backend API。
- 最終成果還需要更完整的手機 UX、dashboard storytelling、錯誤狀態。

Pi client:

- 目前模擬 Raspberry Pi camera node。
- 最終成果應演進成 real Pi node reference client。
- 發布 MQTT payload 到 AWS IoT Core。
- 上傳 event image 和 metadata，正式環境優先用 S3 URL 或 pre-signed upload。
- 處理 camera capture、edge event detection、heartbeat、retry。

Vision:

- 影像 feature extraction。
- 圖片相似度。
- frame difference。
- 後續可替換成更完整的 CV/ML pipeline。
- 最終成果需要模型選型、資料收集、標註、評估，並和 Pi / backend 對接。

Integration / Docs:

- 維護 API contract。
- 維護 demo flow。
- 管理 sample data / sample images。
- 確認各模組改動後文件同步。

## Ownership Table

| Area | Primary owner | Must coordinate with |
| --- | --- | --- |
| API contract | Backend / Cloud | Frontend, Pi, Integration |
| Owner check-in UI | Frontend | Backend |
| Dashboard storytelling | Frontend | Backend, Integration |
| Pi event upload | Pi / AIoT | Backend |
| Camera capture / edge trigger | Pi / AIoT | ML/Vision |
| Feature extraction / matching | ML/Vision | Pi / AIoT, Backend |
| Multi-modal verification | ML/Vision | Backend, Frontend |
| AWS deployment | Backend / Cloud | Integration |
| Demo script | Integration / Docs | All teams |

## 重要設計決策

- 手機照片是 optional，不是必填。
- Backend 不直接依賴 heavy ML package。
- 圖片 storage 透過 abstraction，local dev 用 filesystem，AWS 可換 S3。
- Database local 用 PostgreSQL，AWS 可換 RDS。
- Pi event 的主要整合介面是 AWS IoT Core MQTT。
- Web app 仍透過 HTTP API 與 backend 溝通。
- MQTT 訊息應經由 IoT rule、Lambda 或 consumer 寫入資料庫與儲存層。

## MVP 限制

- 沒有真實 umbrella detector。
- 沒有 authentication。
- 沒有真正 push notification。
- 沒有正式 migration。
- 沒有 production-grade image storage。
