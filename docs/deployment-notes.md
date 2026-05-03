# Deployment Notes

這份文件記錄 GuardianRack 從 local MVP 移到 AWS 時需要注意的事情。這不是正式 production checklist，而是 hackathon 上雲方向。

## Local MVP 現況

- Backend: FastAPI container。
- Database: Docker Compose PostgreSQL。
- Image storage: local filesystem。
- Frontend: Vite dev server。
- Pi events: MQTT publish 到 AWS IoT Core。
- Notifications: backend log mock。

## AWS-friendly 對應

Backend:

- 可部署到 AWS App Runner、ECS Fargate、Elastic Beanstalk。
- Dockerfile 已可 build。
- `/health` 可作為 health check endpoint。

Database:

- Local PostgreSQL 可換成 Amazon RDS PostgreSQL。
- 使用 `DATABASE_URL` 環境變數連線。

Image storage:

- `LocalStorage` 應換成 `S3Storage`。
- 保留 `save_upload(file, prefix) -> public_url` contract。
- 可搭配 S3 public bucket、pre-signed URL，或 CloudFront。

Frontend:

- 可部署到 S3 + CloudFront 或 AWS Amplify。
- `VITE_API_BASE` 要設定成正式 backend URL。

Pi events:

- 目前以 AWS IoT Core MQTT 為主。
- 由 IoT rule 轉送 Lambda 或 backend consumer，再寫入資料庫與儲存層。

Notifications:

- 目前只 log。
- 後續可用 SNS、SES、LINE Bot、或校園通知系統。

## 上雲前最重要的修改

- 把 DB password 放到 AWS Secrets Manager 或平台環境變數。
- 把 `CORS_ORIGINS` 改成正式 frontend domain。
- 把 `LocalStorage` 換成 S3。
- 不要把 `.env` commit。
- 正式環境不要依賴 container local disk。
- 如果資料表會演進，加入 Alembic migration。

## 不建議直接 production 使用的地方

- 沒有 authentication。
- 沒有 rate limit。
- 沒有 request audit logging。
- 沒有正式 migration。
- 沒有 real notification。
- 沒有 robust CV model。

## 最小 hackathon 上雲路線

1. 建 RDS PostgreSQL。
2. 把 backend Docker image 部署到 App Runner 或 ECS。
3. 設定 backend env vars：

```text
DATABASE_URL
CORS_ORIGINS
UPLOAD_DIR
```

4. 前端部署到 Amplify 或 S3 + CloudFront。
5. 設定 `VITE_API_BASE`。
6. Pi client 設定正式 MQTT endpoint、憑證、topic 與 IoT policy。
