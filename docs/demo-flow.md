# Demo Flow

GuardianRack v1.5 demo 腳本。目標：12 分鐘內任何隊友照著跑一遍完整使用者流程，**不需要實體 Pi、不需要 AWS 認證已通過時也能 demo**。

不再分 Basic / Enhanced —  v1.5 一律 enhanced（phone photo 必填）。

## 事前準備

### 1. 三個服務跑著

```bash
# Terminal A: vision service
PYTHONPATH=. .venv/Scripts/python -m uvicorn vision.service:app --port 8001

# Terminal B: backend (SQLite + LocalStorage + mock SNS)
PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" .venv/Scripts/python -m scripts.reset_db
PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" USE_AWS=false \
    VISION_SERVICE_URL="http://127.0.0.1:8001" \
    .venv/Scripts/python -m uvicorn app.main:app --port 8000
# (VISION_MATCH_THRESHOLD defaults to 0.55 since Plan A; only override for tuning experiments)

# Terminal C: frontend
cd frontend && npm run dev
```

如果要展示 SNS email 真送，backend 那條改成：

```bash
PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" USE_AWS=true \
    AWS_REGION=us-east-1 \
    SNS_ALERT_TOPIC_ARN="arn:aws:sns:us-east-1:080937457892:guardianrack-umbrella-alerts" \
    VISION_SERVICE_URL="http://127.0.0.1:8001" \
    .venv/Scripts/python -m uvicorn app.main:app --port 8000
```

> 用 voclabs，session 過期就重啟 lab + 重跑 `infra/deploy.py`，AWS 端不用重新拉。

### 2. 樣本圖片

`vision/img_converted/openimages_*.jpg` 4 張（公開 Open Images 雨傘照片）。一張當 owner phone photo，一張當 Pi scene。

### 3. 兩個瀏覽器視窗

- 視窗 A —  user 視角：`http://localhost:5173/checkin`
- 視窗 B —  operator 視角：`http://localhost:5173/dashboard`

如果用手機 + 筆電同時 demo，請先讀 [manual-test-guide.md](manual-test-guide.md)（VITE_API_BASE 要指向 backend 的 LAN IP）。

## Demo 主路線

### Step 1: User check-in

視窗 A `/checkin`：

1. 輸入 `name = Bread`、`email = bread.takeabread@gmail.com`
2. 上傳手機近照 (`vision/img_converted/openimages_22009267df1eef43.jpg`)
3. 點 **Register umbrella**

預期：跳到 `/umbrella/<id>`，badge 顯示 **"Enhanced: phone + Pi multi-modal"**。複製 umbrella_id。

幕後（可在 demo 中念出來）：
- backend 呼叫 `vision/service.py /vision/register` → 拿到 CLIP 512-d embedding
- 存進 `umbrellas.features.phone_embedding`
- backend 透過 boto3 publish 到 `guardianrack/control/ground_guardian/capture`（mock 在 USE_AWS=false 時 log）
- frontend 把 `session_id` 存進 `localStorage` —  之後 owner-only 動作的 credential

### Step 2: Operator dashboard

切到視窗 B `/dashboard`：

預期：`Total umbrellas = 1`、`Enhanced sessions = 1`、`Events today = 0`。Recent umbrellas 列表多一筆。

### Step 3: 模擬 Pi 看到傘進入監控區

新 terminal：

```bash
.venv/Scripts/python backend/scripts/fake_pi_event.py \
    --umbrella-id <貼上剛剛複製的 id> --event object_added \
    --image vision/img_converted/openimages_22009267df1eef43.jpg
```

> **Note**：這裡用同一張圖示範「同樣的傘」，CLIP similarity 會回 1.0。換另一張就低（CLIP zero-shot 對 fungible items 區分能力是 ML team v2 的工作）。Plan A 之後 ambiguity band [0.45, 0.70] 內顯示的分數是 fused (`0.7×CLIP + 0.3×HSV`)，不是純 CLIP cosine；同圖比對仍 ≈ 1.0。

預期 4 秒內：
- 視窗 A `/umbrella/:id` badge 變 **"Verified by CLIP match"**
- 出現 `CLIP similarity: 1.000 (verified)` 那行
- Status 變成 `protected`
- 視窗 B dashboard `Verified (CLIP match) = 1`、`Events today = 1`

### Step 4: 模擬傘被拿走

```bash
.venv/Scripts/python backend/scripts/fake_pi_event.py \
    --umbrella-id <id> --event object_removed
```

預期：
- 視窗 A 紅色警告 panel **"Your umbrella appears to have been picked up..."** + **"This wasn't me"** 紅色按鈕
- Status = `removed`、removed_time 顯示時間
- 視窗 B `Events today = 2`

如果用 `USE_AWS=true` 跑 backend，**owner email 信箱應在 5 秒內收到 SNS alert**。Demo 影片可以拍到信箱跳通知。

### Step 5: Owner 反應

兩種選擇 demo：

**(a) "This wasn't me"** —  在視窗 A 點紅色按鈕：
- backend 驗 `X-Session-Id` header（從 localStorage 取）
- 建 MissingReport row，status = `reported_missing`
- 視窗 B `Reported missing = 1`

**(b) "Close / I got it back"** —  傘失而復得 / 自己拿走：
- 同樣驗 `X-Session-Id`
- status = `closed`、session.status = `closed`

### Step 6（加分）: Visitor 視角驗證 owner auth

開**無痕視窗** 打開同一個 `/umbrella/:id` URL：

預期：
- 看得到狀態、photo、CLIP similarity
- 但出現 **"You're viewing as a visitor..."** 提示
- **沒有** Close / This wasn't me 按鈕

證明 ownership 不只前端隱藏，backend 也擋（試 curl 直打 `/api/umbrellas/:id/close` 不帶 header → 403）。

## Heartbeat（可選，秀 IoT 連接性）

```bash
.venv/Scripts/python backend/scripts/fake_pi_event.py --event heartbeat
```

視窗 B event timeline 多一筆 heartbeat。

## AWS path（如果 demo 影片要展示 cloud）

切到真 AWS 路徑代表 backend 要從 AWS Lambda 收得到。需要：

1. backend 公網可達（cloudflared tunnel 或部到 EC2）
2. Lambda 的 `BACKEND_URL` 設為公網 URL：
   ```bash
   .venv/Scripts/python infra/deploy.py --update-backend-url https://abc.trycloudflare.com
   ```
3. 用 `aws iot-data publish` 模擬 Pi（不用 fake_pi_event）：
   ```bash
   aws iot-data publish --topic 'guardianrack/pi/ground_guardian/events' \
     --cli-binary-format raw-in-base64-out \
     --payload '{"event_id":"demo-1","node_id":"ground_guardian","event_type":"heartbeat","timestamp":"2026-05-04T12:00:00Z"}'
   ```
4. CloudWatch 看 Lambda log，dashboard 看事件落地

詳細：[infra/README.md](infra/README.md)。

## 常見問題

如果 frontend 沒資料：
- 確認 backend 在 `http://localhost:8000`（`/health` 應回 `{"status":"ok"}`）
- 確認 `VITE_API_BASE` 指向對的 backend URL

如果 register 回 503：
- vision service 沒啟動或 `VISION_SERVICE_URL` 設錯
- 看 backend log：應該會看到 `vision/register failed` 詳細錯誤

如果 register 回 400：
- "Phone photo required" —  漏掉 photo upload 了，重來
- "No umbrella detected in image. Try better lighting..." —  vision strict mode 三段 escalation 都沒抓到傘。前端會自動退回 photo step，按 **Pick a different photo** 重拍（plain wall + 充足光線、傘填滿畫面、open 比 folded 容易）

如果 fake_pi_event 回 200 但 dashboard 沒更新：
- 檢查傳的 `umbrella_id` 對不對（從 `/umbrella/:id` URL 複製）
- dashboard 是 4 秒 polling，等一下

如果 owner 按 Close / This wasn't me 變 403：
- localStorage 被清掉了，或是無痕視窗 / 別的 device
- 重新走 `/checkin` 拿新 session

如果 dashboard count 看起來怪：
- 重置 SQLite：`PYTHONPATH=backend DATABASE_URL="sqlite:///./guardian_dev.db" .venv/Scripts/python -m scripts.reset_db`

## Storytelling 要點（demo 影片配音 cue）

1. **問題**：Sharing E Umbrella 2017 中國 3 個月遺失 30 萬把傘，純 sharing 模型 + 沒 anchoring = 100% loss
2. **GuardianRack 的選擇**：不防偷竊，做 **forensic evidence + alert**
3. **Demo 1（happy path）**：Register → Pi 看到 → CLIP 確認 → 受保護
4. **Demo 2（被拿走）**：object_removed → SNS 即時通知 owner email + dashboard 紅燈 → owner 一鍵回報
5. **Demo 3（visitor blocking）**：陌生人開同一個 URL 看得到狀態但**動不了** —  ownership 是 session credential 控制
6. **Architecture beats**：AWS IoT Core + Lambda + S3 presigned + SNS + voclabs-friendly idempotent deploy
7. **Limitations honest**：CLIP 零樣本對相似傘區分弱，需 fine-tune（v2）；HTTPS、跨裝置 magic link 是 production 升級項
