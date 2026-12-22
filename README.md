# Mail Skills — 多邮箱本地归档、网页浏览与 Agent Skill

零外部依赖（纯 Python 3.11+ 标准库）的多邮箱管理工具。支持通过 IMAP 统一同步 **QQ 邮箱、多个 Gmail 以及其他支持 IMAP 的邮箱**到本地 SQLite + FTS5 归档库，配套**零构建本地网页端**和 **全局 Agent Skill**（供 Gemini / Cursor / Claude Code 等直接对话调用，无需额外配置外部 LLM API）。

## 核心特性

- **纯 IMAP 统一接入**：支持同时配置 QQ 邮箱、多个 Gmail 以及任意标准 IMAP 邮箱（163 / iCloud / Fastmail 等）；同步与阅读默认严格只读（`readonly=True` + `BODY.PEEK[]`），不破坏原邮箱已读/未读状态。
- **本地统一归档（仓库外存储）**：默认归档到 `~/.local/share/mail-skills/archive/mail.db`（SQLite + FTS5 全文检索），与代码仓库完全隔离；支持按批（25 封/批）高速拉取与 `--since YYYY-MM-DD` 断点续传。
- **零构建本地网页管理端（`serve`）**：
  - 仅监听 `127.0.0.1`，左侧按各邮箱地址直接切换，另有 **关注** 与 **简报** 视图，极简只读阅读体验。
  - **沙盒 `<iframe>` 原样 HTML 渲染**：自动清洗危险脚本与事件属性、内嵌小体积 `cid:` 图片，支持「HTML / 文本」切换及「图片: 开 / 关」隐私开关。
  - **稳定 URL 路由**：支持 `/accounts/<account>/uid/<uid>`、`/views/high`、`/views/notes` 与 `?days=...&q=...`，刷新或前进/后退直接保留当前视图与邮件。
  - **后台每小时自动同步 + 企业微信推送**：支持 `--auto-window --notify`，上次失败或休眠后自动拉长回溯窗口补抓，仅在有新邮件时推送带本地直达链接的企微通知。
  - **简报笔记视图**：按邮箱分别保存和查看 Agent 整理的周期邮件报告。
- **全局 Agent Skill**：自带 [SKILL.md](SKILL.md)，软链接到全局技能目录后，可在任意项目中用自然语言查邮件、搜发件人、整理重要邮件报告。

## 快速开始

### 1. 初始化本地配置

```bash
PYTHONPATH=src python3 -m mail_digest init
```

这会从模板生成本地 `config.toml` 和 `.env`（两者均已加入 `.gitignore`，不会提交到 Git）。

### 2. 配置邮箱凭据（`.env` 与 `config.toml`）

- **QQ 邮箱**：登录网页版 [QQ 邮箱](https://mail.qq.com/) ->「设置 -> 账户 -> 开启 IMAP/SMTP 服务」获取 **16 位授权码**，填入 `.env` 的 `QQ_MAIL_USER` 与 `QQ_MAIL_AUTH_CODE`。
- **多个 Gmail**：Google 账号开启两步验证后，访问 `https://myaccount.google.com/apppasswords` 生成 **16 位应用专用密码**，在 `config.toml` 中配置多个 `[[accounts]]`（保证 `name` 不重复，如 `gmail_1`、`gmail_2`），并在 `.env` 中填入对应凭据。
- **其他标准 IMAP 邮箱**：按同样格式在 `config.toml` 中新增一个 `[[accounts]]` 块，填好 `host` / `port` / `username` / `password` 即可。

### 3. 测试连接与同步到本地归档

```bash
# 测试所有已启用邮箱的 IMAP 连接
PYTHONPATH=src python3 -m mail_digest test-conn

# 同步最近 72 小时邮件到本地归档
PYTHONPATH=src python3 -m mail_digest sync --hours 72

# 同步今年（或指定日期起）全部邮件（支持断点续传，自动跳过已入档 UID）
PYTHONPATH=src python3 -m mail_digest sync --since 2026-01-01 --limit 0
```

### 4. 启动本地网页管理端

```bash
PYTHONPATH=src python3 -m mail_digest serve --port 8766
```

启动后在浏览器打开 `http://127.0.0.1:8766`：
- 账户直达：`http://127.0.0.1:8766/accounts/qq`、`http://127.0.0.1:8766/accounts/gmail_1`
- 仅看未读：`http://127.0.0.1:8766/views/unread`
- Agent 简报笔记：`http://127.0.0.1:8766/views/notes`

## 挂载为全局 Agent Skill

将本仓库软链接到全局技能目录（以 macOS 为例）：

```bash
ln -sfn "$(pwd)" ~/.agents/skills/mail-skills
ln -sfn "$(pwd)" ~/.cursor/skills/mail-skills
```

之后在任意项目的 Gemini / Cursor 对话中，即可直接说：
- 「帮我看看今天所有邮箱有没有需要关注的邮件」
- 「帮我找最近 30 天某人发给我的邮件」
- 「帮我整理最近 30 天重要邮件报告并保存到笔记」

## 常用 CLI 命令一览

```bash
# 查看已配置账号及本地归档统计
PYTHONPATH=src python3 -m mail_digest accounts --json

# 查看最近邮件（默认秒读本地归档，加 --fresh 先回源同步）
PYTHONPATH=src python3 -m mail_digest list --hours 24 --fresh --json

# 跨邮箱全文搜索本地归档（SQLite FTS5 + 中文子串检索）
PYTHONPATH=src python3 -m mail_digest search --query "关键词" --days 30 --json
PYTHONPATH=src python3 -m mail_digest search --sender "关键词" --days 30 --json

# 按 UID 只读查看单封邮件完整正文并缓存入档
PYTHONPATH=src python3 -m mail_digest read --account qq --uid 12345 --json

# 保存 / 查看 Agent 分析笔记（网页端 /views/notes 同步可见）
PYTHONPATH=src python3 -m mail_digest note add --title "每日简报" --content "..."
PYTHONPATH=src python3 -m mail_digest note list --json
```

## macOS 后台定时同步与网页常驻自启（`launchd`）

```bash
# 安装每小时自动同步 + 企业微信新邮件通知（失败/休眠自动拉长回溯窗口）
./scripts/install_launchd.sh --interval 3600

# 安装本地网页端开机自启常驻（http://127.0.0.1:8766）
./scripts/install_web_launchd.sh --port 8766

# 卸载对应任务
./scripts/install_launchd.sh uninstall
./scripts/install_web_launchd.sh uninstall
```

## 开发与测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
