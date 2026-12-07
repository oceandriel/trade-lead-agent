# Trade Lead Agent — 轻量化外贸获客与邮件跟进系统

基于 **Python 标准库 + SQLite** 的轻量级个人外贸 B2B 获客工作台，零第三方框架依赖，支持：

1. **Google Maps 客户发现**：通过 Serper.dev Maps API 按关键词与国家/城市批量搜索潜在 B2B 客户并去重入库。
2. **官网抓取与邮箱挖掘**：自动抓取客户官网及 `/contact`、`/about` 等页面，提取并按可信度排序商务邮箱。
3. **AI 智能研判与个性化开发信**：同时支持 **OpenAI 兼容接口（DeepSeek / OpenAI / 中转等）** 与 **Gemini REST API**，结合你的产品与目标客户画像（ICP）识别企业类型、评估 0-100 匹配度并生成个性化开发信草稿。
4. **Gmail 无缝集成（IMAP + SMTP，应用专用密码）**：
   - 支持将草稿同步写入 Gmail 草稿箱（`[Gmail]/Drafts`）
   - 严格 **人工确认后发送**（Web 审核台或 CLI 预览修改后点确认才发信）
   - 自动通过 IMAP 追踪客户回复（匹配 `In-Reply-To` / `References` 与发件人），客户回复后自动停止后续跟进
   - 到期自动生成带同一邮件线索（Thread）的跟进草稿，待人工确认发送
5. **双交互界面**：支持 CLI 命令行 + 基于标准库 `http.server` 的本地 Web 审核台。

---

## 快速开始

### 1. 环境要求
- Python 3.10+（推荐 3.11+，纯标准库实现，**无需 `pip install` 任何第三方包**）

### 2. 初始化配置
```bash
python main.py init
```
该命令会在当前目录生成 `.env`（如不存在）和 `profile.json`（如不存在），并初始化本地数据库 `data/leads.db`。

### 3. 填写配置文件

#### 编辑 `.env`
- `SERPER_API_KEY`：你的 [Serper.dev](https://serper.dev/) API Key
- `LLM_PROVIDER`：`openai`（适用于 DeepSeek / OpenAI / 兼容接口）或 `gemini`
- `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`
- `GMAIL_ADDRESS`：你的 Gmail 邮箱
- `GMAIL_APP_PASSWORD`：Google 账号开启两步验证后生成的 16 位**应用专用密码（App Password）**
- `SENDER_NAME` / `SENDER_COMPANY`：发件人署名

#### 编辑 `profile.json`
填写你的公司介绍、主营产品、核心优势、理想客户画像（ICP）和邮件语言/语气偏好。

---

## 常用工作流

### 方式一：本地 Web 审核台（推荐日常使用）
```bash
python main.py web --port 8765
```
打开浏览器访问 `http://127.0.0.1:8765`，即可：
- 发起 Google Maps 搜索任务
- 一键触发官网抓取、邮箱提取、AI 评分与草稿生成
- 查看客户匹配度评分、官网摘要、企业类型
- 在线修改收件人、主题与正文，选择 **「同步到 Gmail 草稿箱」** 或 **「确认发送」**
- 点击 **「同步客户回复」** 和 **「生成到期跟进」**

### 方式二：CLI 命令行
```bash
# 1. 搜索潜在客户
python main.py discover "LED lighting distributor" --location "Germany" --gl de --pages 2

# 2. 自动抓取官网、找邮箱、AI 评估打分、生成开发信草稿
python main.py enrich --limit 20

# 3. 查看高分客户列表
python main.py list --min-score 60

# 4. 交互式逐封审核并确认发送（或同步至 Gmail 草稿箱）
python main.py review

# 5. 追踪客户回复（通过 Gmail IMAP 检查收件箱）
python main.py sync-replies --days 14

# 6. 为到期未回复客户生成跟进邮件草稿
python main.py followups
```

---

## 运行测试
```bash
python -m unittest discover -s tests -v
```

---

## 安全与发信建议
- **人工把关**：所有邮件默认仅生成草稿，必须由你确认后才会发出。
- **控制发信频率**：建议使用新邮箱或主力工作邮箱循序渐进发信（初期每天 10-30 封），避免触发 Gmail 反垃圾限制。
- **保护密钥**：`.env` 包含 API Key 与应用专用密码，请勿提交到公开仓库。
