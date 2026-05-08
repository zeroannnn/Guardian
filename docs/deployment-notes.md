# Deployment Notes

GuardianRack 從 local dev 到 AWS 的對應路徑。**hackathon AWS Academy voclabs 的限制章節在最後，動手前必讀**。

## 目前部署狀態（v1.5, 2026-05-04）

✅ **已自動化部署到 AWS（voclabs account `080937457892`, us-east-1）：**

| Resource | Name | 由誰管理 |
|---|---|---|
| S3 bucket | `guardianrack-event-images-080937457892` | `infra/deploy.py` |
| SQS DLQ | `guardianrack-events-dlq` | `infra/deploy.py` |
| Lambda forwarder | `guardianrack-event-forwarder` | `infra/deploy.py` (用 LabRole) |
| IoT Rule (events) | `guardianrack_pi_events` | `infra/deploy.py` |
| IoT Rule (upload) | `guardianrack_upload_request` | `infra/deploy.py` |
| SNS topic | `guardianrack-umbrella-alerts` | `infra/deploy.py` |
| SNS email subs | from `SNS_ALERT_RECIPIENTS` env | `infra/deploy.py` |

⏳ **還在筆電：** backend FastAPI、vision service、frontend、Postgres / SQLite。video demo 不需要這幾條上雲。

## Local dev → AWS 對應

| Component | Local | AWS-friendly |
|---|---|---|
| Backend | uvicorn :8000 + SQLite | App Runner / ECS Fargate / Elastic Beanstalk + RDS Postgres |
| DB | SQLite via `DATABASE_URL=sqlite:///...` | Amazon RDS PostgreSQL via `DATABASE_URL=postgresql+psycopg://...` |
| Image storage | LocalStorage 寫到 `static_uploads/` | S3Storage（已寫好）+ `USE_AWS=true` + `AWS_S3_BUCKET` env |
| Frontend | vite dev server | S3 + CloudFront 或 AWS Amplify |
| Vision service | uvicorn :8001 | EC2 / ECS（單一 Mac mini m4 也是合理選擇） |
| Pi events ingestion | fake_pi_event.py 直 POST | AWS IoT Core MQTT → IoT Rule → Lambda → backend（已部署） |
| Owner alerts | mock log | AWS SNS publish + email subscriptions（已部署） |
| MQTT control plane | mock log | AWS IoT Core publish（boto3，已寫進 `mqtt_publisher.py`） |

## 上雲前必改的環境變數

```bash
DATABASE_URL=postgresql+psycopg://...        # RDS endpoint
USE_AWS=true
AWS_REGION=us-east-1
AWS_S3_BUCKET=guardianrack-event-images-...
SNS_ALERT_TOPIC_ARN=arn:aws:sns:...
VISION_SERVICE_URL=http://<vision-host>:8001
CORS_ORIGINS=https://<frontend-domain>       # 不要 *
VISION_MATCH_THRESHOLD=0.55                  # default since Plan A; demo 場域可調
IOT_TOPIC_PREFIX=guardianrack
```

frontend：

```bash
VITE_API_BASE=https://<backend-public-domain>
```

## 最小 hackathon 上雲路線

不必做（video demo 已涵蓋），但寫下來給日後 reference：

1. **backend** —  EC2 t3.small + nginx 反向代理 + systemd + uvicorn workers，最簡單
2. **DB** —  RDS PostgreSQL t3.micro
3. **vision service** —  跟 backend 同 EC2（共用 .venv）或 Mac mini 24x7
4. **frontend** —  `npm run build` 出 static → S3 + CloudFront
5. **Lambda BACKEND_URL** 改指向 backend EC2 公網 URL：
   ```bash
   .venv/Scripts/python infra/deploy.py --update-backend-url https://api.yourdomain.com
   ```
6. **HTTPS** —  Let's Encrypt（certbot on EC2）或 ACM + ALB

## Idempotent re-deploy

voclabs lab session 有時限（< 4 小時）。Session expire 後 STS credentials 失效，但 AWS resources 仍存在。重啟 lab 後直接：

```bash
.venv/Scripts/python infra/deploy.py
```

`deploy.py` 會 detect existing resources、update code/config、不會重建。

## 不建議直接 production 使用的地方

- 沒有 authentication（owner credential 是 session_id-as-bearer，URL/header 可被攔截，需 HTTPS）
- 沒有 magic-link recovery
- 沒有 rate limit / WAF
- 沒有 request audit log
- 沒有 Alembic migration（用 `scripts/reset_db.py` 一鍵重建是 demo-only）
- vision service 沒做 model registry / version pin（用 best.pt 直接放在 path 上）
- CLIP zero-shot 對 fungible items 區分弱；Plan A (TTA + HSV ambiguity-band fusion + detection escalation) 是 v1.5 mitigations，仍非 fine-tune（ML 限制，不是部署問題）。詳見 [`docs/research-umbrella-cv-best-practices.md`](research-umbrella-cv-best-practices.md)。

## AWS Academy voclabs 限制（重要）

infra/deploy.py 已避開，但你動手前要知道：

### 完全擋（會炸 `AccessDeniedException`）

- `iam:CreateRole`、`iam:CreatePolicy`、`iam:AttachRolePolicy` 等所有 IAM mutation
- 整個 SES (`ses:*`)，`get_account` / `get_email_identity` / `create_email_identity` / `send_email` 全部
- 預期但未測：`iam:DeleteRole`、`iam:UpdateAssumeRolePolicy`

### 正常運作

- S3 bucket lifecycle / 加密 / Put / Get
- SQS create / delete / send / receive
- Lambda `create-function` / `update-function-code` / `add-permission` / **PassRole 給 LabRole**
- IoT Core `create-topic-rule` / `delete-topic-rule` / `replace-topic-rule` / `publish`
- SNS `create-topic` / `subscribe` / `publish`
- STS `get-caller-identity`

### 唯一可用 IAM role

```
arn:aws:iam::<account_id>:role/LabRole
```

voclabs 預建。Trust policy 包含 `lambda.amazonaws.com`、`iot.amazonaws.com`、`ec2`、`s3` 等，足夠 Lambda 跟 IoT Rule 共用。

### Region

預設 `us-east-1`。某些 lab 也允許 `us-west-2`。其他 region 都會擋。

### Notification 走 SNS 不走 SES

SES 完全擋 → `infra/deploy.py` 自動 fallback 到 single shared SNS topic + email subscribers。每個 email 第一次都要點 AWS confirmation 才能收信。SNS 比 SES 醜（沒 HTML format、有 unsubscribe footer），production 換 SES sandbox-out 或外部 transactional email service（Resend / Postmark）。

## Teardown / 換 lab 之間

```bash
.venv/Scripts/python infra/teardown.py            # 清光 stack
.venv/Scripts/python infra/teardown.py --keep-bucket   # 保留 S3 證據
```

跨 lab session 之間 resources 會持續耗 lab credit（$100 上限）；長時間不 demo 時跑 teardown.py 比較安全。
