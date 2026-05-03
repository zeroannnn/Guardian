# Demo Flow

這份文件是現場 demo 腳本。目標是讓任何隊友都能照著跑一遍 GuardianRack MVP。

Integration / Docs owner 需要維護這份文件。只要 UI flow、API contract、Pi client 指令、sample image 路徑有改，這份 demo flow 也要同步更新。

## 事前準備

啟動 backend：

```bash
cd guardianrack
docker compose up --build
```

啟動 frontend：

```bash
cd guardianrack/frontend
npm install
npm run dev
```

準備 Python dependency。專案統一使用 repo root 的 `.venv`：

```bash
cd guardianrack
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r pi-client/requirements.txt -r vision/requirements.txt
```

準備 sample images，放在：

```text
pi-client/sample_images/
```

## Basic Protection Demo

1. 打開 frontend：

```text
http://localhost:5173/checkin
```

2. 點「Protect my umbrella」。

3. 不上傳手機照片。

4. 點「Register umbrella」。

5. 複製畫面上的 `umbrella_id`。

6. 啟動本機 MQTT broker，或改用 AWS IoT Core 測試環境：

```bash
mosquitto -p 1883
```

7. 模擬 Ground Guardian 偵測到雨傘放入：

```bash
cd guardianrack/pi-client
python simulate_event.py \
  --broker localhost \
  --port 1883 \
  --node ground_guardian \
  --event object_added \
  --umbrella-id <umbrella_id> \
  --zone B \
  --image sample_images/umbrella_black.jpg
```

8. 確認 broker 或 AWS IoT Core 已收到事件。

9. 如果已經接好 IoT rule + Lambda / consumer，再打開 dashboard：

```text
http://localhost:5173/dashboard
```

10. 確認 visible count 增加，雨傘顯示 Basic mode。

11. 模擬雨傘被拿走：

```bash
python simulate_event.py \
  --broker localhost \
  --port 1883 \
  --node ground_guardian \
  --event object_removed \
  --umbrella-id <umbrella_id> \
  --zone B \
  --image sample_images/umbrella_removed.jpg
```

12. 如果 consumer 已完成狀態同步，打開：

```text
http://localhost:5173/umbrella/<umbrella_id>
```

13. 點「This wasn't me」。

14. 回 dashboard 確認 missing report count 增加。

## Enhanced Protection Demo

流程和 Basic 類似，但在 `/checkin` 上傳手機近照。

重點展示：

- badge 顯示 Enhanced protection。
- umbrella status 顯示 `phone_photo` 和 `pi_camera` evidence。
- dashboard 顯示 Enhanced mode count。

## Heartbeat Demo

```bash
cd guardianrack/pi-client
python simulate_event.py \
  --broker localhost \
  --port 1883 \
  --node ground_guardian \
  --event heartbeat
```

如果已接好 consumer，dashboard event timeline 會看到 heartbeat event。

## 常見問題

如果 frontend 沒資料：

- 確認 backend 是否在 `http://localhost:8000`。
- 確認 frontend `VITE_API_BASE` 是否正確。
- 確認 browser console 是否有 CORS error。

如果 MQTT publish 失敗：

- 確認 broker 或 AWS IoT Core endpoint 可連線。
- 確認 `--broker`、`--port`、憑證參數是否正確。
- 確認 `umbrella_id` 是 register 後得到的 id。
- 確認 image path 存在。

如果 MQTT publish 成功但 dashboard 沒更新：

- 確認 IoT rule 是否已建立。
- 確認 Lambda / consumer 是否正在處理 `guardianrack/pi/+/events`。
- 確認 consumer 是否有成功寫入 backend 使用的資料庫。

如果 dashboard count 看起來怪：

- 可以重置 Docker volume：

```bash
docker compose down -v
docker compose up --build
```
