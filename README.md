# Family FD Tracker (家庭定期存款管理工具)

自用家庭定期存款（Fixed Deposit）到期追踪、OCR 识别录入、Telegram Bot 交互管理与 Streamlit 可视化看板系统，底层使用 AWS DynamoDB 持久化存储。

---

## 系统架构

系统采用 Docker Compose 拆分为 5 个独立服务，运行在同一内部网络 `secure_net` 中（全部使用 `TZ=Asia/Kuala_Lumpur`）：

| 服务 | 容器名 | 说明 | 对外端口 |
| :--- | :--- | :--- | :--- |
| `dashboard` | `fd_dashboard` | Streamlit Web 看板（仅内网暴露 8501，不允许绕过反代） | 无（仅 Caddy 反代） |
| `bot` | `fd_bot` | Telegram Bot（fail-closed 鉴权、OCR 预览确认、NL 修改确认、一键续存、`/health`） | 无（出站轮询） |
| `scheduler` | `fd_scheduler` | 每日 09:00 (KL) 检查到期存单、发送分档提醒与过期提醒、写入 DynamoDB 心跳 | 无（出站通知） |
| `caddy` | `caddy_proxy` | HTTPS 自动签发证书 + HTTP Basic Auth 鉴权 + 反向代理到 `dashboard:8501` | `80`, `443` |
| `cloudflared` | `secure_tunnel` | Cloudflare Tunnel 零信任通道（通过 `.env` 的 `CF_TOKEN` 启动） | 无（出站隧道） |

`dashboard`、`bot`、`scheduler` 共用同一镜像 `familyfdtracker:latest`，各自配置 `restart: unless-stopped` 与独立的 `healthcheck`。

---

## 环境变量说明

参考 [.env.example](.env.example) 在项目根目录创建 `.env`（**切勿提交 `.env` 或任何 `*.pem` 文件**）：

| 变量名 | 必填 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `TZ` | 否 | `Asia/Kuala_Lumpur` | 容器及提醒计算时区 |
| `AWS_REGION` | 否 | `ap-southeast-1` | DynamoDB 所在 AWS Region |
| `DYNAMODB_TABLE` | 否 | `FamilyFixedDeposits` | DynamoDB 表名 |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | 视环境 | - | 本地运行需填；EC2 挂载 IAM Role 时可省略 |
| `BOT_TOKEN` | 是 | - | Telegram Bot Token |
| `ALLOWED_USER_IDS` | 推荐 | - | 允许操作 Bot 的 Telegram User ID（逗号分隔）。**若 `ALLOWED_USER_IDS` 与 `CHAT_ID` 均为空，Bot 将以 fail-closed 模式拒绝全部请求** |
| `CHAT_ID` | 是 | - | Scheduler 发送到期提醒的目标 Chat ID；同时作为旧版 Bot 鉴权兼容回退 |
| `GEMINI_API_KEY` | 是 | - | Google Gemini API Key（用于 OCR 识别和自然语言解析） |
| `CF_TOKEN` | 是 | - | Cloudflare Tunnel Token（供 `cloudflared` / `secure_tunnel` 使用） |
| `DOMAIN_NAME` | 是 | - | Caddy 监听域名（例如 `fd-tracker.smartinfralog.com`） |
| `AUTH_USER` | 是 | `admin` | Caddy Basic Auth 登录用户名 |
| `AUTH_HASH` | 是 | - | Caddy bcrypt 密码哈希（可用 `docker run --rm caddy:alpine caddy hash-password --plaintext "密码"` 生成） |

---

## 本地运行与测试

### 1. 运行单元测试（全部 Mock，不调用真实 AWS / Telegram / Gemini）

```bash
python3 -m unittest discover -s tests -v
```

### 2. 本地启动服务

```bash
cp .env.example .env
# 填写 .env 必要变量后：
docker compose up -d --build
```

### 3. 手动触发提醒检查（Dry-Run）

仅评估当前所有 `ACTIVE` 存单的提醒档位并打印日志，不发送 Telegram 消息、不修改数据库：

```bash
docker compose exec scheduler python main.py --dry-run
```

---

## 生产部署步骤（EC2）

```bash
ssh ec2-fd
cd /home/ec2-user/FamilyFdTracker

# 1. 部署前备份关键配置（仅留在服务器，不提交）
TS=$(date +%Y%m%d-%H%M%S)
cp -p docker-compose.yml "docker-compose.yml.bak.$TS"
cp -p .env ".env.bak.$TS"

# 2. 拉取最新代码并构建重启
git pull origin main
docker compose up -d --build

# 3. 检查 5 个服务运行状态与健康检查
docker compose ps
```

---

## 数据备份与容灾（DynamoDB PITR）

所有存单与调度器心跳均持久化在 DynamoDB 表 `FamilyFixedDeposits` 中，服务器本地无业务数据库文件。建议为表开启 **Point-in-Time Recovery (PITR)**，支持任意秒级恢复过去 35 天内的数据：

```bash
# 开启 PITR
aws dynamodb update-continuous-backups \
  --region ap-southeast-1 \
  --table-name FamilyFixedDeposits \
  --point-in-time-recovery-specification PointInTimeRecoveryEnabled=true

# 验证 PITR 状态
aws dynamodb describe-continuous-backups \
  --region ap-southeast-1 \
  --table-name FamilyFixedDeposits
```

也可随时按需创建完整快照：

```bash
aws dynamodb create-backup \
  --region ap-southeast-1 \
  --table-name FamilyFixedDeposits \
  --backup-name "fd-manual-$(date +%Y%m%d)"
```

---

## 旧数据兼容说明

本次升级不修改 DynamoDB 表结构（主键仍为 `deposit_id` + `status`，GSI 仍为 `MaturityDateIndex`），不执行任何删表或破坏性迁移：

- 旧记录中缺失的新增可选字段在读取与展示层自动补齐默认值：
  - `owner` → `"未指定"`
  - `currency` → `"MYR"`（全站与 Bot 金额统一显示 `RM`）
  - `maturity_instruction` → `"未定"`
  - `notes` → `""`
  - `notified_stages` → `[]`
  - `placement_date` / `tenure_months` / `renewed_from_id` / `snoozed_until` / `last_overdue_notified_at` → 均可为空
- 状态变更（归档 / 续存）使用 DynamoDB `TransactWriteItems` 原子事务完成，避免中途异常导致记录丢失。
- Scheduler 心跳记录存放在同一表中 `deposit_id="__SYSTEM_HEARTBEAT__"`、`status="SYSTEM"`，不会被 `status="ACTIVE"` 的扫描或索引查询误读。
