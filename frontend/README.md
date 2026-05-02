# Frontend 說明

這個資料夾是 GuardianRack 的 React + Vite + TypeScript 前端。它負責 demo UI，讓使用者可以 check in 雨傘、查看雨傘狀態，以及讓工作人員看 dashboard。

## 這份程式在做什麼

- `/checkin`: 使用者建立 session、可選擇上傳手機近照、註冊雨傘。
- `/umbrella/:id`: 使用者查看雨傘狀態、圖片證據、通報遺失或關閉 session。
- `/dashboard`: 顯示 summary cards、recent umbrellas、Pi event timeline。
- 自動呼叫 backend API。
- dashboard 和 umbrella status 會定期 refresh。

## 怎麼跑

先啟動 backend：

```bash
cd guardianrack
docker compose up --build
```

再啟動 frontend：

```bash
cd guardianrack/frontend
npm install
npm run dev
```

打開：

```text
http://localhost:5173/checkin
http://localhost:5173/dashboard
```

如果 backend URL 不是預設值，可以設定：

```bash
VITE_API_BASE=http://localhost:8000 npm run dev
```

## 重要檔案

- `src/api.ts`: 所有 backend API 呼叫集中在這裡。
- `src/App.tsx`: 前端 routes。
- `src/pages/CheckInPage.tsx`: 使用者 check-in flow。
- `src/pages/UmbrellaStatusPage.tsx`: 單一雨傘狀態頁。
- `src/pages/DashboardPage.tsx`: dashboard 頁面。
- `src/components/`: 共用 UI component，例如 status badge、image preview、event timeline。
- `src/styles.css`: demo UI 樣式。

## Frontend 同學要做什麼

- 讓 demo flow 更順，減少現場操作成本。
- 讓 Basic Protection 和 Enhanced Protection 的差異一眼看懂。
- 強化 demo storytelling：評審要能快速理解「手機照片 optional」和「Pi evidence」的價值。
- 強化 loading、error、empty state。
- 改善手機版 `/checkin` 操作體驗。
- 讓 dashboard 更容易展示 Basic / Enhanced 模式差異。
- 如果時間夠，可以加簡單 QR code landing 說明頁。

## 從目前 codebase 到完整成果的前端 loading

- Owner flow: 手機 check-in、上傳照片、註冊、查看狀態、通報遺失要更順。
- Dashboard: 要能清楚呈現場域狀態、Pi nodes、事件時間線、missing reports。
- Storytelling: demo 時要凸顯 Basic vs Enhanced、Ground Guardian vs Exit Guardian。
- UX resilience: API 失敗、圖片缺失、Pi event 尚未到達時，要有清楚提示。
- Mobile polish: `/checkin` 是手機入口，手機體驗比 desktop 更重要。

## 不要破壞的地方

- `/checkin`、`/umbrella/:id`、`/dashboard` 這三個 route 先不要改。
- `src/api.ts` 裡的 response type 要和 backend API contract 對齊。
- 圖片 URL 要透過 `assetUrl(...)` 轉成 backend public URL。
- 不要在 frontend 寫死某個 demo umbrella id。
- 不要把 secret 或正式 API key 放進 frontend。

## 已知限制

- 沒有 authentication。
- 沒有真的 browser push notification。
- UI 是 hackathon demo polish，不是完整產品設計系統。
- Dashboard refresh 是 polling，不是 websocket。

## 常用指令

```bash
npm install
npm run dev
npm run build
```
