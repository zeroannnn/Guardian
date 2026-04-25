# Pi Client 說明

這個資料夾目前是 Raspberry Pi camera node 的模擬器。它用 Python script 送 multipart/form-data 到 backend，讓團隊可以在沒有真 Pi camera 的情況下測試 event flow。

完整成果中，這裡應該演進成 Pi node reference client：真實 camera capture、edge-side event detection、image upload、node heartbeat 都可以從這份 script 擴充。

## 這份程式在做什麼

- 模擬 Ground Guardian Pi node。
- 模擬 Exit Guardian Pi node。
- 送出 `object_added`、`object_removed`、`umbrella_exit`、`heartbeat`。
- 可選擇上傳圖片檔案。
- 印出 backend response，方便 demo 和 debug。

## 怎麼跑

先啟動 backend：

```bash
cd guardianrack
docker compose up --build
```

安裝 Python dependency。專案統一使用 repo root 的 `.venv`，不要在各子資料夾建立多個 venv：

```bash
cd guardianrack
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r pi-client/requirements.txt -r vision/requirements.txt
cd pi-client
```

送 heartbeat：

```bash
python simulate_event.py \
  --node ground_guardian \
  --event heartbeat
```

送 object added：

```bash
python simulate_event.py \
  --node ground_guardian \
  --event object_added \
  --umbrella-id <umbrella_id> \
  --zone B \
  --image sample_images/umbrella_black.jpg
```

送 object removed：

```bash
python simulate_event.py \
  --node ground_guardian \
  --event object_removed \
  --umbrella-id <umbrella_id> \
  --zone B \
  --image sample_images/umbrella_removed.jpg
```

送 exit evidence：

```bash
python simulate_event.py \
  --node exit_guardian \
  --event umbrella_exit \
  --umbrella-id <umbrella_id> \
  --image sample_images/exit.jpg
```

如果 backend 不在 localhost：

```bash
python simulate_event.py \
  --backend https://your-backend-url \
  --node ground_guardian \
  --event heartbeat
```

## 重要檔案

- `simulate_event.py`: Pi event simulator。
- `requirements.txt`: 目前只有 `requests`。
- `sample_images/README.md`: 說明 demo image 應該放哪裡。

## Pi 同學要做什麼

- 先用 `simulate_event.py` 熟悉 backend API contract。
- 之後把 image path 換成 Pi camera capture 出來的圖片。
- Ground Guardian node 主要送 `object_added` 和 `object_removed`。
- Exit Guardian node 主要送 `umbrella_exit`。
- 如果有實作偵測邏輯，可以把 confidence、color、type 放進 `--metadata`。
- 和 ML/Vision 同學合作，決定 frame difference / detection 要跑在 Pi 還是離線分析。
- 和 Backend / Cloud 同學確認 Pi node authentication 或 token 方式。

## 從目前 codebase 到完整成果的 Pi / AIoT loading

- Camera capture: 接真 Raspberry Pi camera，穩定存圖或取 frame。
- Edge event detection: 從手動 simulator 變成自動判斷 object added / removed。
- Node reliability: heartbeat、retry、網路中斷處理、錯誤紀錄。
- Field calibration: camera angle、lighting、雨天環境、傘堆遮擋。
- Backend integration: 穩定呼叫 `POST /api/pi/events`，上傳 metadata 和 image。
- Deployment: 開機自動啟動、node id 設定、現場維護流程。

## 不要破壞的地方

- `POST /api/pi/events` 的 form field 名稱要保持：
  `node_id`、`event_type`、`umbrella_id`、`session_id`、`zone`、`timestamp`、`metadata`、`image`。
- `event_type` 目前只支援：
  `object_added`、`object_removed`、`umbrella_exit`、`heartbeat`。
- `metadata` 要是 JSON object 字串，例如 `'{"confidence": 0.91}'`。
- 上傳圖片欄位名稱要叫 `image`。

## 已知限制

- 這只是 simulator，還沒有接真 camera。
- 不會自動辨識 umbrella id。
- 沒有 retry queue 或 offline buffering。
- 沒有 MQTT，目前是直接 HTTP POST。

## 常用指令

```bash
python simulate_event.py --help
python simulate_event.py --node ground_guardian --event heartbeat
```
