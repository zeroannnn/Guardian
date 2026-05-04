# Pi Client 與 AWS IoT Core 整合

這份文件說明 GuardianRack 的 Pi client 如何與 AWS IoT Core 整合，並作為後續實作與部署的設計依據。

## 總覽

GuardianRack 的 Raspberry Pi 節點會送出影像與事件資料，例如雨傘放置、移除、離場與心跳訊號。這份文件重點說明：

- **MQTT topic** 的命名方式與訊息格式
- 使用 **X.509 憑證** 與 **mTLS** 的認證流程
- **離線緩衝** 與 **QoS** 的可靠性設計
- 本機開發方式與正式環境部署方式

---

## 系統架構

```text
Raspberry Pi 節點（edge）
    |
    | MQTT over TLS
    |（憑證式驗證）
    |
    v
AWS IoT Core
    |
    +--- IoT Rules Engine
    |    （訊息過濾與路由）
    |
    +--- Lambda Function
    |    （業務邏輯處理）
    |
    v
後端服務
    |
    +--- DynamoDB（事件與裝置狀態）
    +--- S3（圖片）
    +--- CloudWatch（log 與 metric）
```

### Meesage stream

#### 情境 1：v1 command-triggered capture / publish

```text
1. Frontend 建立任務，交由 backend 建立 umbrella / session 狀態
2. Backend 發布 control message 到：guardianrack/control/{node_id}/capture
3. Pi client 以 --stay-connected 維持 MQTT 連線並收到 capture command
4. Pi 執行拍照 / publish 流程，將事件發布到：guardianrack/pi/{node_id}/events
   payload 內含 event_type、umbrella_id、session_id、image 等欄位
5. AWS IoT Core 收到訊息，並透過 mTLS 驗證
6. IoT Rules Engine 觸發規則：
   SELECT * FROM 'guardianrack/pi/+/events'
7. 規則呼叫 Lambda，或轉送到 DynamoDB / SQS
8. Lambda / consumer 處理：
   - 驗證事件格式與 umbrella_id
   - 依 image.transfer_mode 決定圖片處理方式
   - 更新資料庫內的雨傘狀態
9. Frontend 再透過 backend API 讀取最新結果
```

#### 情境 2：網路中斷

```text
1. Pi 以 QoS 1 發布事件
2. 在收到 acknowledgement 前發生斷線
3. Pi 端先暫存訊息，等待重新連線
4. 透過指數退避重試送出
5. 網路恢復後，訊息送達 AWS IoT Core
6. Lambda 正常處理，避免事件遺失
```

---

## MQTT Topic 結構

### Topic 命名規則

```text
guardianrack/pi/{node_id}/events
guardianrack/control/{node_id}/{action}
guardianrack/pi/{node_id}/ack
```

### 使用中的 Topic

#### 裝置 → 雲端（Pi 發布）

| Topic | Payload | QoS | 頻率 |
|-------|---------|-----|------|
| `guardianrack/pi/{node_id}/events` | 事件 JSON，包含 `object_added`、`object_removed`、`umbrella_exit`、`heartbeat` | 依事件類型決定 | 事件發生時 |

備註：

- 目前 `simulate_event.py` 會把所有 `event_type` 都發布到 `guardianrack/pi/{node_id}/events`。
- `heartbeat` 建議使用 QoS 0；重要事件建議使用 QoS 1。
- `diagnostic` topic 可保留為未來擴充，不列為目前 contract。

#### 雲端 → 裝置（後端發布，Pi 訂閱）

| Topic | Payload | QoS | 用途 |
|-------|---------|-----|------|
| `guardianrack/control/{node_id}/config` | 設定 JSON | 1 | 遠端更新設定 |
| `guardianrack/control/{node_id}/capture` | `{ event_type, umbrella_id, session_id, zone, image_mode }` | 1 | 要求 Pi 執行 capture / publish 流程 |
| `guardianrack/control/{node_id}/restart` | `{ force: true }` | 1 | 重新啟動裝置 |
| `guardianrack/pi/{node_id}/ack` | `{ event_id, status, message }` | 1 | 回傳事件處理結果 |

目前 `simulate_event.py` 在成功連線後會自動訂閱以上四個 topic，並把收到的訊息印到 stdout，方便驗證裝置是否有成功接到雲端回覆或控制命令。`capture` topic 目前只會驗證 payload 並印出 capture 意圖。若要讓裝置持續接收這些命令，Pi client 需要以 `--stay-connected` 持續保持 MQTT 連線。
### 事件 payload 範例：object_added

```json
{
  "event_id": "uuid-string-for-idempotency",
  "node_id": "ground_guardian",
  "event_type": "object_added",
  "timestamp": "2026-04-30T12:34:56Z",
  "umbrella_id": "umbrella-123",
  "session_id": "session-456",
  "zone": "B",
  "image": {
    "filename": "event_2026-04-30_12-34-56.jpg",
    "content_type": "image/jpeg",
    "size_bytes": 65536,
    "transfer_mode": "inline_base64",
    "base64": "iVBORw0KGgoAAAANSUhEUgAAA..."
  },
  "metadata": {
    "confidence": 0.95,
    "object_color": "black",
    "detection_model": "yolo11s"
  }
}
```

#### 備註

- `event_id` 由 Pi 端產生 UUID，用來支援冪等處理
- 若圖片過大，`simulate_event.py` 在 `image_mode=auto` 時會自動改成 `transfer_mode=metadata_only`；正式環境再進一步改成 S3 pre-signed URL
- `metadata` 可放模型信心分數、顏色、偵測模型版本等擴充資訊

#### 已驗證結果

目前已實測成功以下情境：

- 使用 Raspberry Pi Camera Module V2 拍攝真實 JPEG
- 透過 `capture_and_sync.sh` 把圖片同步回本機 repo
- 用 `simulate_event.py` 把這張真圖直接發布到 AWS IoT Core，不需要先經過 Mac 中轉 MQTT
- 圖片大小大於 `65536 bytes` 時，payload 會自動改成 `transfer_mode=metadata_only`
- AWS IoT Core MQTT test client 可成功看到這筆 `guardianrack/pi/ground_guardian/events` 訊息

---

## 驗證與安全

### 1. 憑證式驗證（mTLS）

每台 Pi 會有以下憑證資料：

- **Device Certificate**：由 AWS CA 或企業 CA 簽發
- **Device Private Key**：只保留在裝置端，不能外傳
- **CA Root Certificate**：AWS IoT CA

### 佈署流程

```text
1. 裝置註冊（一次性）
   a. Pi 產生 CSR（Certificate Signing Request）
   b. 由後端或管理者提交到 AWS IoT Device Provisioning
   c. AWS IoT 發出 certificate 與 private key
   d. Pi 以加密方式儲存憑證

2. 連線流程（每次啟動）
   Pi 使用以下資訊連到 AWS IoT Core：
   - certificate
   - private key
   - CA root certificate
   - TLS handshake 進行雙向驗證
```

### 2. IoT Policy 最小權限

以下為 AWS IoT policy 的範例，原則是只允許裝置操作自己的 topic：

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "iot:Connect",
      "Resource": "arn:aws:iot:us-east-1:563812639768:client/${iot:Connection.Thing.ThingName}"
    },
    {
      "Effect": "Allow",
      "Action": "iot:Publish",
      "Resource": "arn:aws:iot:us-east-1:563812639768:topic/guardianrack/pi/${iot:Connection.Thing.ThingName}/events"
    },
    {
      "Effect": "Allow",
      "Action": "iot:Subscribe",
      "Resource": [
        "arn:aws:iot:us-east-1:563812639768:topicfilter/guardianrack/pi/${iot:Connection.Thing.ThingName}/ack",
        "arn:aws:iot:us-east-1:563812639768:topicfilter/guardianrack/control/${iot:Connection.Thing.ThingName}/config",
        "arn:aws:iot:us-east-1:563812639768:topicfilter/guardianrack/control/${iot:Connection.Thing.ThingName}/capture",
        "arn:aws:iot:us-east-1:563812639768:topicfilter/guardianrack/control/${iot:Connection.Thing.ThingName}/restart"
      ]
    },
    {
      "Effect": "Allow",
      "Action": "iot:Receive",
      "Resource": [
        "arn:aws:iot:us-east-1:563812639768:topic/guardianrack/pi/${iot:Connection.Thing.ThingName}/ack",
        "arn:aws:iot:us-east-1:563812639768:topic/guardianrack/control/${iot:Connection.Thing.ThingName}/config",
        "arn:aws:iot:us-east-1:563812639768:topic/guardianrack/control/${iot:Connection.Thing.ThingName}/capture",
        "arn:aws:iot:us-east-1:563812639768:topic/guardianrack/control/${iot:Connection.Thing.ThingName}/restart"
      ]
    }
  ]
}
```

### 3. 傳輸加密

- 使用 **TLS 1.2** 或 **TLS 1.3** (要求安全的 TLS client 模式，取決於 Python / OpenSSL 版本以及 AWS IoT Core 當下支援以及協商結果)
- 使用 **mutual authentication**
- 不允許 plaintext MQTT

### 4. Secrets 管理

開發環境先用環境變數：

```bash
export AWS_IOT_ENDPOINT="xxxxx.iot.us-east-1.amazonaws.com"
export AWS_IOT_CERT_PATH="/path/to/device.cert.pem"
export AWS_IOT_KEY_PATH="/path/to/device.key.pem"
export AWS_IOT_CA_PATH="/path/to/AmazonRootCA1.pem"
export AWS_IOT_THING_NAME="ground_guardian"
```

正式環境不要把裝置私鑰當成一般應用程式 secret 來管理。較合理的做法是把憑證與 private key 保存在 Pi 的受保護檔案系統，或使用 secure element / TPM；Secrets Manager 留給 server-side secret。

device private-key 不得提交到 Git 或透過受原始碼控制的設定檔共用。在 Raspberry Pi 上，憑證和私鑰應儲存在受保護的本機目錄中，例如：
`/home/guardian/pi-client/certs/`

確保只有運行 Pi 客戶端的用戶才能讀取私鑰：
```=bash
chmod 600 /home/guardian/pi-client/certs/private.pem.key
chmod 644 /home/guardian/pi-client/certs/device.pem.crt
chmod 644 /home/guardian/pi-client/certs/AmazonRootCA1.pem
```
---

## 可靠性與 QoS

### MQTT QoS 等級

| QoS | 保證 | 適用情境 | 成本 |
|-----|------|---------|------|
| 0 | 至多一次 | 心跳、非關鍵診斷資料 | 最低 |
| 1 | 至少一次 | 事件資料，可能重送 | 中等 |
| 2 | 恰好一次 | 極關鍵事件 | 最高 |

### GuardianRack 設定

- `object_added`、`object_removed`、`umbrella_exit`：使用 **QoS 1**
- `heartbeat`：建議使用 **QoS 0**
- 控制訊息與 ack：使用 **QoS 1**
- 目前沒有支援 **QoS 2**

### Pi 端離線緩衝

當連線中斷時，Pi 可透過 `paho-mqtt` 暫存待送訊息：

```python
client = mqtt.Client(...)

# 離線時先保留待送訊息
client.publish(topic, payload, qos=1)

# 連線恢復後，SDK 會協助重送
```

目前 `simulate_event.py` 預設仍是送出單筆事件後結束，方便 demo 與腳本化測試；若要驗證或實作 backend -> AWS IoT Core -> Pi 的 control flow，可加上 `--stay-connected`，讓 client 在 publish 後持續保持 MQTT 連線，直到使用者手動中斷。這個 stay-connected 狀態目前代表 Pi 是一個持續在線的 control/event client，並不等於已完成持續主動偵測。

### 重試策略

使用：

- 指數退避：1 秒、2 秒、4 秒、8 秒、16 秒、32 秒
- 每則訊息最多重試 60 秒
- keep-alive 設定為 60 秒

---

## 實作指引

### 1. 本機開發（不連 AWS）

如果還在本機開發，可以先用模擬 broker 測試流程：

**選項 A：直接連 AWS IoT Core 測試環境**

- 先建立一台測試用 Pi 或本機環境
- 適合驗證 topic、payload 與權限設定

**選項 B：使用 Mosquitto 作為本機 MQTT broker**

```bash
# macOS
brew install mosquitto

# 啟動 broker
mosquitto -p 1883
```

### 2. 正式環境部署

#### 前置條件

- AWS 帳號已啟用 IoT Core
- Raspberry Pi 可連上 AWS IoT endpoint
- 裝置已完成憑證配置

#### 部署步驟

**A. 建立 IoT Thing**

```bash
aws iot create-thing --thing-name ground_guardian
aws iot create-thing --thing-name exit_guardian
```

**B. 建立憑證**

```bash
aws iot create-keys-and-certificate \
  --set-as-active \
  --certificate-pem-outfile cert.pem \
  --private-key-outfile private.key \
  --public-key-outfile public.key

aws iot attach-thing-principal \
  --thing-name ground_guardian \
  --principal <certificate-arn>
```

**C. 套用 IoT Policy**

```bash
aws iot attach-principal-policy \
  --policy-name GuardianRackPiPolicy \
  --principal <certificate-arn>
```

**D. 部署到 Pi**

```bash
scp cert.pem root@pi:/etc/guardianrack/cert.pem
scp private.key root@pi:/etc/guardianrack/private.key
scp AmazonRootCA1.pem root@pi:/etc/guardianrack/ca.pem
```

**E. 執行 Pi client**

```bash
python simulate_event.py \
  --node ground_guardian \
  --event object_added \
  --umbrella-id umbrella-123 \
  --zone B
```

---

## AWS IoT Rules Engine 與後端整合

建立一條規則，將 MQTT 訊息轉送到 Lambda：

```text
SQL:
SELECT * FROM 'guardianrack/pi/+/events'

Action:
- 觸發 Lambda：ProcessPiEvent
```

---

## 監控與除錯

### CloudWatch Logs

啟用 AWS IoT logging：

```bash
aws iot set-v2-logging-options \
  --role-arn arn:aws:iam::ACCOUNT:role/service-role/AWS_IoT_Logging \
  --default-log-level INFO
```

### 監控指標

- `AWS/IoT.Connect.Success`：連線成功次數
- `AWS/IoT.Publish.Success`：發布成功次數
- `AWS/IoT.Subscribe.Success`：訂閱成功次數

---

## 已驗證流程

目前 GuardianRack 已完成以下 AWS IoT Core 真實驗證：

1. 以 X.509 certificate、private key、Amazon Root CA 1 連上 `iot:Data-ATS` endpoint
2. 從 Pi client publish `guardianrack/pi/<node_id>/events`
3. 從 AWS IoT Core MQTT test client 發送：
   - `guardianrack/pi/<node_id>/ack`
   - `guardianrack/control/<node_id>/config`
   - `guardianrack/control/<node_id>/capture`
   - `guardianrack/control/<node_id>/restart`
4. Pi client 可成功收到以上 control / ack 下行訊息

也就是能力包含：

- AWS IoT Core mTLS 連線
- Pi -> AWS event publish
- AWS -> Pi `ack / control` 下行路徑
- publish 後維持連線等待控制訊息
