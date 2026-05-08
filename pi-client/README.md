# Pi Client 說明

這個資料夾目前提供 GuardianRack 的 Pi client v1：它可以作為本機 debug client，也可以作為直接連到 AWS IoT Core 的 Pi-side MQTT client。

目前重點是把 topic、payload、憑證、control topic、真圖 publish 與 `stay-connected` 下行通路打通。持續主動偵測雨傘事件仍是後續擴充方向，不是這個 v1 文件要宣稱已完成的能力。

## MQTT 版是什麼

MQTT 是一種輕量級的訊息傳遞協定，適合裝置端、感測器、edge device 這類連線不穩定或頻寬有限的場景。

在這個專案裡，`simulate_event.py` 會把事件發到 AWS IoT Core 的 MQTT topic，而不是像以前那樣直接打 HTTP API。

### 這樣做的好處

- 裝置端比較適合長連線與低頻寬傳輸
- 可以用 QoS 控制送達可靠性
- AWS IoT Core 可以搭配 X.509 憑證與 mTLS，比單純 API key 更適合 Pi 裝置
- 之後如果要接 Rules Engine、Lambda、DynamoDB、S3，會比較自然

### 這個版本的限制

- 預設 `image_mode=auto`：小圖片會 inline 成 base64，大圖片會自動降成 metadata-only，避免 MQTT payload 直接失敗。production 應用 `image_mode=s3_presigned`，所有大小都走 S3 presigned PUT。
- 目前還沒有完整的本地 offline queue，主要依賴 MQTT QoS 與 broker reconnect

## 這份程式在做什麼

- 模擬或承載 Ground Guardian / Exit Guardian Pi node 的 MQTT client 行為。
- 可以手動送出 `object_added`、`object_removed`、`umbrella_exit`、`heartbeat`。
- 可作為 command-triggered flow 的 Pi 端執行 client，而不是宣稱已具備持續主動偵測能力。
- 可選擇帶圖片；小圖會 inline 成 base64，大圖則可改成或自動降成 metadata-only。
- 連線成功後會先訂閱 `ack` 與 `control` topics，包含 `config`、`capture`、`restart`，並印出收到的訊息。
- 收到 `config` 時會更新本地 in-memory 設定並印出最新狀態。
- 收到 `restart` 時會執行安全的模擬重啟流程，方便測試裝置控制面。
- 可用 `--stay-connected` 在 publish 後維持連線，方便驗證 `ack / control` 訊息。
- 印出送出的 topic 與 JSON payload，方便 demo 和 debug。

## 怎麼跑

### 1. 先準備 Python 環境

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r pi-client/requirements.txt -r vision/requirements.txt
cd pi-client
```

### 2. 本機測試：用 Mosquitto 當 broker

如果你還沒有 AWS IoT Core，可以先用本機 MQTT broker 測試流程。

```bash
# macOS
brew install mosquitto

# 啟動 broker
mosquitto -p 1883
```

然後執行：

```bash
python simulate_event.py \
  --broker localhost \
  --port 1883 \
  --node ground_guardian \
  --event heartbeat \
  --stay-connected
```

### 3. AWS IoT Core 測試

如果你要測 AWS IoT Core，請先準備：

- AWS IoT endpoint
- device certificate (`--cert`)
- device private key (`--key`)
- CA root certificate (`--ca`)

範例：

```bash
python simulate_event.py \
  --broker xxxxxxxx-ats.iot.ap-northeast-1.amazonaws.com \
  --port 8883 \
  --client-id ground_guardian \
  --cert /path/to/device.cert.pem \
  --key /path/to/device.private.key \
  --ca /path/to/AmazonRootCA1.pem \
  --node ground_guardian \
  --event object_added \
  --umbrella-id <umbrella_id> \
  --zone B \
  --image sample_images/umbrella_black.jpg
```

送 heartbeat：

```bash
python simulate_event.py \
  --broker localhost \
  --port 1883 \
  --node ground_guardian \
  --event heartbeat
```

送 object added：

```bash
python simulate_event.py \
  --broker localhost \
  --port 1883 \
  --node ground_guardian \
  --event object_added \
  --umbrella-id <umbrella_id> \
  --zone B \
  --image sample_images/umbrella_black.jpg
```

送 object removed：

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

送 exit evidence：

```bash
python simulate_event.py \
  --broker localhost \
  --port 1883 \
  --node exit_guardian \
  --event umbrella_exit \
  --umbrella-id <umbrella_id> \
  --image sample_images/exit.jpg
```

### 4. 參數快速說明

- `--broker`：MQTT broker 位址；AWS IoT Core 時填 endpoint
- `--port`：MQTT port；本機 broker 常用 `1883`，AWS IoT Core 用 `8883`
- `--client-id`：MQTT client id；建議與 Thing name 一致
- `--cert` / `--key` / `--ca`：AWS IoT Core 需要的憑證
- `--topic-prefix`：預設 `guardianrack/pi`
- `--qos`：建議事件用 `1`
- `--metadata`：JSON object 字串，例如 `'{"confidence": 0.91}'`
- `--config`：本地 Pi 設定檔路徑，JSON 格式
- `--image-mode`：`auto`、`base64`、`metadata-only`、`s3_presigned`；預設 `auto`。`s3_presigned` 走完整的 S3 presigned PUT URL flow，正式 production 推薦（見下方 "S3 presigned image upload"）。
- `--heartbeat-interval`：裝置設定中的 heartbeat interval 秒數
- `--stay-connected`：publish 完仍保持 MQTT 連線，直到你按 `Ctrl+C`

目前會自動訂閱：

- `guardianrack/pi/{node_id}/ack`
- `guardianrack/control/{node_id}/config`
- `guardianrack/control/{node_id}/capture`
- `guardianrack/control/{node_id}/restart`
- `guardianrack/control/{node_id}/upload-url`（接 Lambda 回傳的 presigned PUT URL）

## S3 presigned image upload (`--image-mode s3_presigned`)

正式 demo / production 用。MQTT 訊息上限 128 KB，所以 inline base64 只適合 < 64 KB 縮圖；真 Pi camera JPG 動輒 200KB+，要走 S3。

Flow（與 `infra/lambda/handler.py` 對接）：

```
Pi  -- MQTT publish upload-request ------>  AWS IoT Core
                                                    │ IoT Rule
                                                    ↓
                                          Lambda guardianrack-event-forwarder
                                          mints presigned PUT (5 min)
                                                    │
Pi  <-- MQTT receive on upload-url --------- IoT Core
                                                    
Pi  -- HTTPS PUT raw bytes ------------>  S3 bucket guardianrack-event-images-...

Pi  -- MQTT publish object_added event ------>  IoT Core (event 帶 image.s3_key, transfer_mode=s3_reference)
                                                    │ IoT Rule
                                                    ↓
                                          Lambda forwards multipart to backend
                                          (downloads bytes from S3 first)
```

範例 publish：

```bash
python simulate_event.py \
  --config pi-client/config.aws.json \
  --event object_added \
  --umbrella-id <umbrella_id> \
  --image sample_images/capture_xxx.jpg \
  --image-mode s3_presigned
```

實作細節：

- 用 `threading.Event` keyed on `request_id` 等 upload-url 回來，timeout 10 秒
- HTTPS PUT 用 stdlib `urllib.request`（無第三方 dep），timeout 30 秒
- `--image-mode auto` / `base64` / `metadata-only` 路徑**完全不變**，這是 additive 功能

## v2 auto-capture（收到 backend MQTT capture 自動拍照 + S3 上傳 + publish）

v1 行為：Pi 在 `--stay-connected` 模式下收到 `guardianrack/control/<node>/capture`
之後只 print log，要 operator 手動跑 `simulate_event.py --event object_added`。

v2 行為：在 config 裡設 `auto_capture_command` 或 `auto_capture_image`，Pi 收到
capture command 就會自動完成整套：跑 camera 指令拍照 → 走 s3_presigned 上傳 →
publish 帶 `s3_reference` 的 `object_added` 事件回去。

### Config 範例

**真 Pi（外接相機）：**

```json
{
  "auto_capture_command": "rpicam-still -o /tmp/guardianrack_capture.jpg --timeout 500 --width 1280 --height 720 --nopreview",
  "auto_capture_output": "/tmp/guardianrack_capture.jpg",
  "auto_capture_image_mode": "s3_presigned",
  "auto_capture_timeout_s": 15
}
```

**Hackathon dev（沒接相機，用固定樣本圖）：**

```json
{
  "auto_capture_image": "sample_images/folded_umbrella.jpg",
  "auto_capture_image_mode": "s3_presigned"
}
```

只要兩個都不設，行為退回 v1（只 log，不拍照），純 additive。

### Demo flow

```
1. bread phone /checkin -> upload photo -> Register
   ↓ backend mqtt_publisher.publish_capture
2. AWS IoT Core -> guardianrack/control/ground_guardian/capture
   ↓ Pi (running with --stay-connected) receives
3. handle_capture_message -> spawn worker thread
   ↓
4. _resolve_capture_image:
     - run auto_capture_command (real Pi: rpicam-still),
       OR read auto_capture_image (hackathon)
   ↓
5. request_s3_presigned_upload:
     - Pi publish upload-request
     - Lambda mints presigned PUT URL via upload-url topic
     - Pi HTTPS PUT bytes to S3
   ↓
6. Pi publish object_added with image.s3_key + transfer_mode=s3_reference
   ↓
7. Lambda forwarder downloads from S3, POSTs multipart to backend
   ↓
8. backend vision/identify (YOLO + DINO) -> status=protected
   ↓
9. /umbrella/<id> dashboard refresh shows verified ✓
```

### 跑法

```bash
python simulate_event.py --config config.aws.json --event heartbeat --stay-connected
# Pi 連上後會閒置等待 capture command
# bread 在 phone 上 /checkin → backend mqtt publish → Pi 自動拍照 + publish
# 看 stdout 應該印：
#   Received capture command: {...}
#   auto-capture: source=..., image_mode=s3_presigned
#   REQUEST upload-url request_id=...
#   PUT s3://...
#   auto-capture: published object_added for umbrella ... (s3_key=...)
```

### 為什麼用 worker thread

`request_s3_presigned_upload` block 在 `threading.Event.wait()` 等 `upload-url`
回來。但那個回應就是 paho 的 on_message callback——如果在 callback thread 裡
等自己，會 deadlock。worker thread 讓 callback 繼續處理 inbound message。

### 為什麼 MQTT 不能直接傳大圖

AWS IoT Core 單一 MQTT message limit 是 128 KB。Pi camera 1280×720 JPG 動輒
200-500 KB，超過直接 disconnect。`auto_capture_image_mode=s3_presigned` 走 S3
是 production 該用的路徑，沒有大小限制。Inline base64 只是 < 64 KB 縮圖才合用。

## 本地設定檔

如果你不想每次都手打一長串 CLI 參數，可以建立本地設定檔，再用 `--config` 載入。

範例檔案：

- `pi-client/config.example.json`: 通用模板
- `pi-client/config.local.example.json`: 本機 Mosquitto 測試用
- `pi-client/config.aws.example.json`: AWS IoT Core 測試用

通用模板內容：

```json
{
  "node_id": "ground_guardian",
  "zone": "B",
  "broker": "your-broker-host",
  "port": 8883,
  "client_id": "ground_guardian",
  "keepalive": 60,
  "default_qos": 1,
  "heartbeat_interval": 60,
  "image_mode": "auto",
  "topic_prefix": "guardianrack/pi",
  "cert_path": "/absolute/path/to/device.pem.crt",
  "key_path": "/absolute/path/to/private.pem.key",
  "ca_path": "/absolute/path/to/AmazonRootCA1.pem"
}
```

使用方式：

```bash
python simulate_event.py \
  --config pi-client/config.example.json \
  --event heartbeat \
  --stay-connected
```

規則是：

- 先讀 `--config` 的 JSON 內容當作預設值
- CLI 參數會覆蓋 config 內的同名欄位
- `--event` 仍然必填，因為它代表這次要送出的事件種類

## 真 Camera 拍照與同步

如果你已經有 Raspberry Pi Camera Module V2，而且 Pi 到本機的 SSH key 已經設定好，可以用 `capture_and_sync.sh` 自動完成：

1. 在 Pi 上拍一張 JPEG
2. 透過 `rsync` over SSH 傳回你的本機
3. 存到 repo 的 `pi-client/sample_images/`


不要把某個人的 `MAC_USER`、`MAC_HOST`、`MAC_DIR` 寫死在腳本裡。現在的做法是：

- 腳本本身只放通用邏輯
- 每個人自己在 Pi 上準備一份 `capture_and_sync.env`
- 組員只要改自己的 SSH 目標資訊，就能重用同一支腳本

範例設定檔：`pi-client/capture_and_sync.example.env`

建議流程：

1. 先在本機 repo 維護這兩個檔案：
   - `pi-client/capture_and_sync.sh`
   - `pi-client/capture_and_sync.example.env`
2. 再把它們傳到 Raspberry Pi，因為真正執行拍照與同步的是 Pi 端腳本。

例如從本機傳到 Pi：

```bash
scp pi-client/capture_and_sync.sh pi@<pi-ip>:/home/pi/pi-client/
scp pi-client/capture_and_sync.example.env pi@<pi-ip>:/home/pi/pi-client/
```

如果你的 Pi 帳號不是 `pi`，就改成自己的 Pi 使用者名稱。

```bash
cp pi-client/capture_and_sync.example.env pi-client/capture_and_sync.env
```

然後在 Pi 上填自己的值：

```bash
SYNC_TARGET_USER=your-local-username
SYNC_TARGET_HOST=your-local-ip-or-ssh-alias
SYNC_TARGET_DIR=/absolute/path/to/Guardian-Rack/pi-client/sample_images
```

如果需要指定 SSH key，也可以再補：

```bash
SYNC_SSH_KEY=/home/guardian/.ssh/id_ed25519
```

### 在 Pi 上怎麼跑

如果 `capture_and_sync.env` 已經準備好，最簡單就是：

```bash
cd pi-client
chmod +x capture_and_sync.sh
./capture_and_sync.sh
```

也可以臨時用參數覆蓋：

```bash
./capture_and_sync.sh \
  --target-user alice \
  --target-host 192.168.1.50 \
  --target-dir /Users/alice/Guardian-Rack/pi-client/sample_images
```

### 這支腳本做了什麼

- 用 `rpicam-still` 拍一張 JPG
- 預設存到 Pi 的 `/home/guardian/captures`
- 用 `rsync` 傳回本機 `sample_images/`
- 自動用時間戳命名，例如 `capture_20260501_084016.jpg`

### 本機拿到圖之後怎麼測

拿到同步回來的圖片後，就可以直接拿來餵 simulator：

```bash
python simulate_event.py \
  --config pi-client/config.local.example.json \
  --event object_added \
  --umbrella-id <umbrella_id> \
  --zone B \
  --image sample_images/capture_20260501_084016.jpg
```

如果這張真圖太大，不適合 inline base64，可以明確指定：

```bash
python simulate_event.py \
  --config pi-client/config.local.example.json \
  --event object_added \
  --umbrella-id <umbrella_id> \
  --zone B \
  --image sample_images/capture_20260501_084016.jpg \
  --image-mode metadata-only
```

這樣你就能把「真 Pi 拍到的圖」接回現在的 MQTT event flow，而不需要立刻把 camera capture 邏輯直接塞進 `simulate_event.py`。

### 目前已驗證成功的真圖流程

目前已經用 Raspberry Pi Camera Module V2 實測成功：

1. Pi 端用 `capture_and_sync.sh` 拍一張真實 JPEG
2. 透過 SSH / `rsync` 把圖片同步回本機 `pi-client/sample_images/`
3. 用 `simulate_event.py` 讀取這張真圖並發送 `object_added` 事件
4. 當圖片超過 64 KB 時，`image_mode=auto` 會自動改成 `transfer_mode=metadata_only`
5. AWS IoT Core MQTT test client 可以成功收到這筆 event payload

## AWS IoT Core 驗證流程

以下是目前已驗證成功的最小 AWS 實測流程：

1. 在 `us-east-1` 建立 IoT Thing，例如 `ground_guardian`
2. 自動產生 certificate，下載：
   - device certificate
   - private key
   - Amazon Root CA 1
3. 建立並附加 IoT policy 到該 certificate
4. 取得 `iot:Data-ATS` endpoint，例如：

```text
a3asqwmqy83qy6-ats.iot.us-east-1.amazonaws.com
```

5. 用 `--stay-connected` 啟動 Pi client：

```bash
python simulate_event.py \
  --broker a3asqwmqy83qy6-ats.iot.us-east-1.amazonaws.com \
  --port 8883 \
  --client-id ground_guardian \
  --cert /absolute/path/to/device.pem.crt \
  --key /absolute/path/to/private.pem.key \
  --ca /absolute/path/to/AmazonRootCA1.pem \
  --node ground_guardian \
  --event heartbeat \
  --stay-connected
```

6. 在 AWS IoT Core MQTT test client 發送下行訊息驗證 Pi 是否收到：

`ack`

Topic:

```text
guardianrack/pi/ground_guardian/ack
```

Payload:

```json
{"event_id":"test-1","status":"accepted","message":"ok"}
```

`config`

Topic:

```text
guardianrack/control/ground_guardian/config
```

Payload:

```json
{"heartbeat_interval":60,"zone":"B"}
```

`restart`

Topic:

```text
guardianrack/control/ground_guardian/restart
```

Payload:

```json
{"force":true}
```

如果以上三種訊息都能在 `simulate_event.py` terminal 看到 `RECEIVE ...` 與 JSON payload，代表：

- AWS IoT Core mTLS 連線成功
- Pi event publish 成功
- AWS -> Pi 下行 `ack / control` 路徑成功

目前的下行行為是：

- `ack`：印出雲端處理結果
- `config`：更新本地 in-memory 設定並印出最新 config
- `capture`：第一版先驗證 command payload，並印出 capture / publish 意圖，不直接執行腳本
- `restart`：執行模擬重啟流程並保留 MQTT 連線，方便測試

## 目前 v1 workflow

目前文件採用的 v1 流程是 command-triggered flow：

```text
Frontend
  -> Backend
  -> AWS IoT Core control topic
  -> Pi client（以 --stay-connected 持續在線並訂閱 control topics）
  -> Pi 執行拍照 / publish
  -> AWS IoT Core event topic
  -> Backend consumer / Lambda
  -> Frontend 透過 backend API 讀結果
```

這代表：

- `guardianrack/control/{node_id}/capture` 是 backend -> Pi 的控制面。
- `guardianrack/pi/{node_id}/events` 是 Pi -> backend 的事件回報面。
- `--stay-connected` 的角色是讓 Pi client 在 publish 後持續在線，以便接收 `config`、`capture`、`restart` 等下行命令。

另外，Pi 端目前已驗證可直接走：

```text
Pi -> AWS IoT Core
```

也就是不必先把圖片傳回 Mac 再送 MQTT。repo 的 `capture_and_sync.sh` 保留作為開發、收圖、人工檢查與 dataset collection 用的輔助流程。

## 重要檔案

- `simulate_event.py`: Pi event simulator。
- `config.example.json`: Pi 本地設定檔通用模板。
- `config.local.example.json`: 本機 Mosquitto 測試設定範例。
- `config.aws.example.json`: AWS IoT Core 設定範例。
- `requirements.txt`: 目前包含 `paho-mqtt`。
- `sample_images/README.md`: 說明 demo image 應該放哪裡。
- `capture_and_sync.sh`: 在 Pi 上拍照並同步回本機。
- `capture_and_sync.example.env`: 給組員複製後填自己的同步設定。

## Pi 同學要做什麼

- 先用 `simulate_event.py` 熟悉 MQTT topic 與 payload 格式。
- 之後把 image path 換成 Pi camera capture 出來的圖片，或改成上傳到 S3 後只送圖片 URL。
- Ground Guardian node 主要送 `object_added` 和 `object_removed`。
- Exit Guardian node 主要送 `umbrella_exit`。
- 如果有實作偵測邏輯，可以把 confidence、color、type 放進 `--metadata`。
- 和 ML/Vision 同學合作，決定 frame difference / detection 要跑在 Pi 還是離線分析。
- 和 Backend / Cloud 同學確認 Pi node authentication、X.509 憑證與 IoT policy。

## Backend / Frontend 同學怎麼測試

### Backend 同學

Backend 的測試重點不是去「呼叫 MQTT」，而是確認 **AWS IoT Core 收到事件後，後端是否有正確處理**。

建議測試方式：

1. 啟動 backend 或 Lambda consumer
2. 用 `simulate_event.py` 發一筆 MQTT 事件
3. 確認以下結果：
   - AWS IoT Rules Engine 有沒有成功觸發
   - Lambda / consumer 有沒有收到 payload
   - DynamoDB / PostgreSQL 有沒有正確寫入
   - S3 圖片有沒有上傳成功
   - CloudWatch log 有沒有出現成功或失敗資訊

如果 backend 同學要單獨測邏輯，可以先做一個 **MQTT subscriber mock**，直接訂閱 `guardianrack/pi/+/events`，拿到 payload 後跑既有商業邏輯。

### Frontend 同學

Frontend 不需要直接碰 MQTT。Frontend 的測試方式通常是：

1. 先用 `simulate_event.py` 發事件
2. 確認 backend 的資料庫已更新
3. 前端透過原本的 API 讀取狀態，例如：
   - session / umbrella 狀態頁
   - dashboard summary
   - event timeline

如果前端要看即時更新，可以測：

- 頁面輪詢 backend API
- SSE / WebSocket（如果之後有做）

### 團隊最實際的測試流程

```text
simulate_event.py 發 MQTT 事件
  ↓
AWS IoT Core 接收
  ↓
Rules Engine 轉送 Lambda / consumer
  ↓
資料寫入 DB / S3 / CloudWatch
  ↓
Frontend 從 backend API 讀狀態
```

這樣 backend、frontend、Pi 三邊就可以分工測，不用每個人都直接碰 MQTT 協定細節。

## 從目前 codebase 到完整成果的 Pi / AIoT loading

- Camera capture: 接真 Raspberry Pi camera，穩定存圖或取 frame。
- Edge event detection: 從目前的 command-triggered / 手動 event publish，演進成自動判斷 object added / removed。
- Node reliability: heartbeat、retry、網路中斷處理、錯誤紀錄。
- Field calibration: camera angle、lighting、雨天環境、傘堆遮擋。
- Backend integration: 穩定發布 MQTT events，讓 AWS IoT Rules Engine 轉送到 Lambda 或其他後端服務。
- Deployment: 開機自動啟動、node id 設定、現場維護流程。

## 不要破壞的地方

- MQTT payload 建議保留：
  `event_id`、`node_id`、`event_type`、`umbrella_id`、`session_id`、`zone`、`timestamp`、`metadata`、`image`。
- `event_type` 目前只支援：
  `object_added`、`object_removed`、`umbrella_exit`、`heartbeat`。
- `metadata` 要是 JSON object 字串，例如 `'{"confidence": 0.91}'`。
- `image` 目前支援 `transfer_mode=inline_base64` 與 `transfer_mode=metadata_only`；正式環境建議改成 S3 URL。

## 已知限制

- `simulate_event.py` 仍然是 simulator；真 camera capture 目前透過 `capture_and_sync.sh` 先獨立完成。
- 不會自動辨識 umbrella id。
- 還沒有完整的 offline queue；目前先依賴 MQTT QoS 與 broker reconnect。
- 不再直接 HTTP POST；現在改成 MQTT publish。

## 常用指令

```bash
python simulate_event.py --help
python simulate_event.py --broker localhost --port 1883 --node ground_guardian --event heartbeat
# 測試連線是否成功
python simulate_event.py --config config.aws.json --event heartbeat --stay-connected
```
