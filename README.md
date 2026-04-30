# GuardianRack

GuardianRack 是一個 AIoT 校園財物安全 hackathon MVP。場景是大學圖書館入口的雨傘放置區：下雨天學生常把傘放在門口，容易被誤拿、交換或遺失，而且通常沒有任何 ownership trace。

GuardianRack 的目標是用低摩擦方式幫雨傘加上一層「可追蹤的保護」：

- 使用者掃 QR code。
- 點「Protect my umbrella」。
- 可選擇上傳手機近照，或直接跳過。
- 把雨傘放進 Pi camera 監控區。
- Raspberry Pi camera node 回報雨傘放入 / 移除事件。
- Backend 儲存 session、umbrella record、image evidence、Pi event。
- 如果雨傘被拿起，使用者狀態頁會顯示提醒，並可回報遺失。

這份 repo 的重點不是做完整 production system，而是提供一個可以跑、可以 demo、各組同學可以平行開發的 MVP skeleton。

## 現在能做什麼

- 建立使用者 check-in session。
- 支援 Basic Protection：不拍手機照片，只用 Pi camera evidence。
- 支援 Enhanced Protection 的資料流：手機照片 + Pi scene crop 的 multi-modal evidence 結構。
- 接收 Pi event：`object_added`、`object_removed`、`umbrella_exit`、`heartbeat`。
- 顯示使用者雨傘狀態頁。
- 顯示 dashboard summary、recent umbrellas、event timeline。
- 用 Docker Compose 啟動 backend + PostgreSQL。
- 用 Python script 模擬 Raspberry Pi camera node。

## 目前還不是什麼

- 還沒有訓練好的 ML model。
- 還沒有選定正式模型。
- Enhanced multi-modal verification 目前是 placeholder / mock feature。
- 還沒有 robust umbrella detection。
- 還沒有 authentication。
- 還沒有真正 push notification。
- 還沒有 production-grade migration / storage / deployment。

## 專案架構

```text
Phone browser
  /checkin
  optional phone photo
        |
        v
React + Vite frontend  --->  FastAPI backend  --->  PostgreSQL
                                 |
                                 +-- LocalStorage /uploads
                                 |
                                 +-- vision_adapter mock features
                                 ^
                                 |
                    Lambda / MQTT consumer
                                 ^
                                 |
                        AWS IoT Core MQTT broker
                                 ^
                                 |
Raspberry Pi simulator ----------+
  object_added / object_removed / umbrella_exit / heartbeat
```

更多架構細節看 [docs/architecture.md](docs/architecture.md)。

## Protection Modes

Basic Protection Mode:

- 使用者掃 QR code。
- 點「Protect my umbrella」。
- 跳過手機照片。
- Pi camera 偵測雨傘放入。
- Backend 使用 Pi camera evidence 建立保護紀錄。
- `evidence_sources = ["pi_camera"]`。

Enhanced Protection Mode:

- 使用者掃 QR code。
- 可選擇上傳手機近照。
- Pi camera 偵測雨傘放入。
- Backend 儲存 phone photo + Pi scene crop + zone + timestamp。
- `evidence_sources = ["phone_photo", "pi_camera"]`。
- 目前 multi-modal matching 是 placeholder，未來可由 ML/Vision 同學接上正式 feature / similarity。

## 快速啟動

啟動 backend + PostgreSQL：

```bash
cd guardianrack
docker compose up --build
```

Backend：

```text
http://localhost:8000
```

API docs：

```text
http://localhost:8000/docs
```

啟動 frontend：

```bash
cd guardianrack/frontend
npm install
npm run dev
```

Frontend：

```text
http://localhost:5173/checkin
http://localhost:5173/dashboard
```

## Python 環境

專案統一使用 repo root 的 `.venv`，不要在 `backend/`、`pi-client/`、`vision/` 各自建立不同 venv。

```bash
cd guardianrack
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r pi-client/requirements.txt -r vision/requirements.txt
```

這個 `.venv` 可同時給 backend local run、Pi simulator、vision placeholder 使用。

## Demo Flow

完整 demo 腳本請看 [docs/demo-flow.md](docs/demo-flow.md)。

最短流程：

1. `docker compose up --build`
2. `cd frontend && npm install && npm run dev`
3. 打開 `/checkin`
4. 點「Protect my umbrella」
5. 可選擇上傳手機照片
6. 點「Register umbrella」
7. 複製 `umbrella_id`
8. 用 `pi-client` 送 `object_added`
9. 打開 `/dashboard` 看雨傘變成 visible
10. 用 `pi-client` 送 `object_removed`
11. 打開 `/umbrella/{id}` 點「This wasn't me」
12. 回 dashboard 看 missing report count

## 文件導覽

給整體設計：

- [docs/architecture.md](docs/architecture.md): 系統架構、資料流、模組責任。
- [docs/api-contract.md](docs/api-contract.md): backend / frontend / pi-client 共用 API contract。
- [docs/demo-flow.md](docs/demo-flow.md): 現場 demo 腳本。
- [docs/deployment-notes.md](docs/deployment-notes.md): AWS 上雲方向與限制。

給各組同學：

- [backend/README.md](backend/README.md): 後端怎麼跑、重要檔案、API 責任、不能破壞的 contract。
- [frontend/README.md](frontend/README.md): 前端頁面、API dependency、UI 待辦。
- [pi-client/README.md](pi-client/README.md): Pi event simulator、CLI 用法、Pi teammate 後續工作。
- [vision/README.md](vision/README.md): ML/Vision placeholder、目前模型狀態、multi-modal 後續接法。

## Repository Layout

```text
guardianrack/
  backend/       FastAPI backend、PostgreSQL models、storage abstraction
  frontend/      React + Vite + TypeScript demo UI
  pi-client/     Raspberry Pi event simulator
  vision/        ML/Vision placeholder functions
  docs/          跨 team 文件
```

## Team Division

Backend / Cloud:

- FastAPI API contract。
- SQLAlchemy models。
- Session / umbrella / Pi event state transitions。
- RDS / S3 / secrets / deployment / migration / logging。
- 把目前 `LocalStorage` 換成正式 `S3Storage`。

Frontend:

- `/checkin`
- `/umbrella/:id`
- `/dashboard`
- Demo-friendly UI 和 API client。
- 讓 Basic vs Enhanced protection 的差異一眼看懂。
- 負責使用者流程、管理者 dashboard、demo storytelling。

Pi / Ground Guardian:

- 偵測 umbrella placement / removal。
- 發布 MQTT event 到 AWS IoT Core。
- 上傳 scene crop 或 event image。
- 把目前 simulator 演進成 real Pi node client。
- 處理 camera capture、網路不穩、edge-side event trigger。

Pi / Exit Guardian:

- 捕捉 exit evidence。
- 發布 `umbrella_exit` MQTT event。
- 和 Ground Guardian 共用穩定的 Pi client pattern。

ML/Vision:

- 改善 `vision/vision.py` 的 feature extraction、image similarity、frame difference。
- 未來和 `backend/app/vision_adapter.py` 對接。
- 目前還沒有正式模型或訓練流程。
- 和 Pi / AIoT 同學協作，決定哪些 vision logic 跑在 Pi edge side，哪些結果送回 backend。

Integration / Docs:

- 維護 [docs/api-contract.md](docs/api-contract.md) 和 [docs/demo-flow.md](docs/demo-flow.md)。
- 確保 API、frontend、Pi client、vision 文件同步。
- 負責 final demo script、sample data、場域測試紀錄。

## 從目前 codebase 到最終完成的工作量

目前 repo 只是可跑的 MVP skeleton。若要做到較完整、可在校園場域長時間使用的版本，剩餘 loading 大約是：

- ML/Vision: 30%。模型選型、資料收集與標註、umbrella detection、image matching、multi-modal verification、實測評估。
- Pi / AIoT: 25%。真 camera capture、edge-side event detection、設備部署、網路不穩處理、現場 lighting / angle 調校。
- Backend / Cloud: 20%。AWS deployment、RDS、S3Storage、auth、notification、migration、logging、正式環境設定。
- Integration / Field Testing: 15%。端到端測試、demo script、sample data、真實場域測試、false positive / false negative 調整。
- Frontend: 10%。使用者流程 polish、dashboard 可視化、錯誤狀態、手機端體驗、管理者操作細節。

也就是說，後續最大的不確定性不在現在的 API skeleton，而是在 ML/Vision 和 Pi/AIoT 的真實場域可靠度。

## 常用指令

Backend + DB：

```bash
docker compose up --build
docker compose down
docker compose down -v
```

Frontend：

```bash
cd frontend
npm install
npm run dev
npm run build
```

Pi heartbeat：

```bash
cd pi-client
python simulate_event.py --node ground_guardian --event heartbeat
```

Backend health check：

```bash
curl -sS http://localhost:8000/health
```

## AWS Deployment Direction

這份 repo 可以作為上雲起點，但不是 production-ready。

建議方向：

- Backend: AWS App Runner、ECS Fargate 或 Elastic Beanstalk。
- Database: Amazon RDS PostgreSQL。
- Image storage: 把 `LocalStorage` 換成 S3。
- Frontend: S3 + CloudFront 或 AWS Amplify。
- Pi events: 使用 AWS IoT Core MQTT，經由 IoT rule / Lambda 或 consumer 寫入資料庫與儲存層。
- Notifications: 目前只 log，未來可接 SNS、SES、LINE Bot。

細節看 [docs/deployment-notes.md](docs/deployment-notes.md)。
