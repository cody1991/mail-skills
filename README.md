# Mail Digest / Mail Skills — 多邮箱只读查询与关注度分拣

零外部依赖（纯 Python 3.11+ 标准库）的多邮箱只读工具与 Agent Skill。支持统一读取 **QQ 邮箱、多个 Gmail、公司 Microsoft 365 / Exchange（通过 macOS Mail.app）、企业微信邮箱**等，严格不修改原始已读/未读状态。

既可以作为 **全局 Agent Skill**（已软链接到 `~/.agents/skills/mail-skills` 和 `~/.cursor/skills/mail-skills`）直接由 Gemini / Cursor 等对话调用（无需额外配置 LLM API），也可以搭配 `launchd` 作为每日定时扫描脚本。

## Agent / 命令行常用指令

```bash
# 查看已配置的邮箱账号及本地归档统计
PYTHONPATH=src python3 -m mail_digest accounts --json

# 从所有已启用邮箱只读同步最新 72 小时邮件到本地 SQLite 归档（~/.local/share/mail-skills/archive/mail.db）
PYTHONPATH=src python3 -m mail_digest sync --hours 72

# 查看所有邮箱最近 24 小时邮件（默认秒查本地归档，加 --fresh 先同步）
PYTHONPATH=src python3 -m mail_digest list --hours 24 --fresh --json

# 跨邮箱全文搜索本地归档（SQLite FTS5）
PYTHONPATH=src python3 -m mail_digest search --query "关键词" --days 30 --json

# 读取单封邮件完整正文并缓存到本地归档
PYTHONPATH=src python3 -m mail_digest read --account qq --uid 12345 --json

# 启动本地多邮箱归档浏览网页（http://127.0.0.1:8766）
PYTHONPATH=src python3 -m mail_digest serve --port 8766
```

## 快速开始（先跑通 QQ 邮箱）

### 1. 初始化配置文件

```bash
PYTHONPATH=src python3 -m mail_digest init
```

这会生成本地的 `config.toml` 和 `.env`（两者均已加入 `.gitignore`，不会提交到 Git）。

### 2. 获取 QQ 邮箱 IMAP 授权码

1. 登录网页版 [QQ 邮箱](https://mail.qq.com/)。
2. 进入 **设置 -> 账户 -> POP3/IMAP/SMTP/Exchange/CardDAV/CalDAV 服务**。
3. 开启 **IMAP/SMTP 服务**，按提示短信验证后获取 **16 位授权码**。
4. 编辑 `.env`，填入：

```env
QQ_MAIL_USER=你的QQ号@qq.com
QQ_MAIL_AUTH_CODE=你的16位授权码
```

### 3. 测试连接与试跑

```bash
# 测试 IMAP 连接
PYTHONPATH=src python3 -m mail_digest test-conn

# 演练模式：回溯最近 48 小时邮件，只打印不写状态/不发通知
PYTHONPATH=src python3 -m mail_digest scan --lookback-hours 48 --dry-run

# 正式扫描一次（会写入 data/state.json 和 reports/YYYY-MM-DD.md）
PYTHONPATH=src python3 -m mail_digest scan
```

### 4. 配置大模型智能判断（可选）

未配置大模型时，工具会自动使用本地规则 + 未读状态兜底。  
在 `.env` 中填入任意兼容 OpenAI 协议的模型接口即可开启 AI 分拣（支持 DeepSeek、OpenAI、Gemini OpenAI 兼容端点、本地 Ollama 等）：

```env
LLM_API_BASE=https://api.deepseek.com/v1
LLM_API_KEY=sk-xxxx
LLM_MODEL=deepseek-chat
```

### 5. 安装 macOS 每日定时任务（launchd）

```bash
# 默认每天 09:00 自动执行
./scripts/install_launchd.sh

# 自定义时间，例如每天 08:30
./scripts/install_launchd.sh --hour 8 --minute 30

# 卸载定时任务
./scripts/install_launchd.sh uninstall
```

## 后续扩展 Gmail / 企业微信邮箱

直接在 `config.toml` 中取消对应 `[[accounts]]` 注释、设为 `enabled = true`，并在 `.env` 中填入对应凭据即可：

- **Gmail**：`imap.gmail.com:993` + Google 两步验证生成的 16 位 App Password。
- **企业微信邮箱**：`imap.exmail.qq.com:993` + 客户端专用密码。
