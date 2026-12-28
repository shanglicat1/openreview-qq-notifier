# OpenReview -> QQ 邮箱 24 小时自动通知

绕过高校邮箱延迟、拒收或静默拦截的问题，直接通过 **OpenReview API v2** 定时拉取你的 **OpenReview 站内邮件**（也支持可选开启论文审稿/评论/Rebuttal/Decision 监控），一旦有新消息立即通过 **QQ 邮箱 SMTP** 推送到你的 QQ 邮箱（配合微信「QQ 邮箱提醒」实现手机秒收）。

## 核心特性
- **直连 OpenReview 站内信**：默认只监控 OpenReview 站内邮件（`/messages`），不依赖学校邮箱转发；也支持通过 `WATCH_PAPERS=true` 可选开启论文动态监控。
- **Token 本地缓存，不反复发登录提醒**：首次登录后将 Bearer Token 缓存在 `.token`（`chmod 600`），后续轮询直接复用，仅在 Token 过期时自动续登。
- **防刷屏 + 防丢信**：
  - 首次运行会自动归档历史消息，只发 **1 封初始化确认邮件**，不会把旧消息刷屏。
  - 仅在 QQ 邮箱确认发送成功后才更新 `state.json`，避免网络波动导致漏通知。
- **两种 24 小时部署方式**：支持 **Linux / 实验室服务器（`crontab` 重启自动恢复）** 与 **GitHub Actions 免费云端部署**。

---

## 准备工作：获取 QQ 邮箱 16 位授权码
1. 登录电脑端 [QQ 邮箱网页版](https://mail.qq.com/)。
2. 点击顶部 **设置 → 账号**，找到 **POP3/IMAP/SMTP/Exchange/CardDAV/CalDAV 服务**。
3. 开启 **POP3/SMTP 服务**，按提示完成短信验证，记下生成的 **16 位授权码**（注意：**不是** QQ 密码）。
4. 建议在手机微信里开启「**QQ 邮箱提醒**」，收到邮件时微信会即时弹窗。

---

## 部署方式一：Linux / 实验室服务器（推荐，重启后自动恢复）

使用 Linux 系统自带的 `crontab` 定时运行（默认每 10 分钟一次）：**无需 root 权限、不占内存/显存、服务器维护重启后自动恢复运行**。

1. 将本项目上传到能访问公网的服务器节点（例如 `~/openreview-qq-notifier`）。
2. 初始化虚拟环境并生成 `.env`：
   ```bash
   cd ~/openreview-qq-notifier
   sed -i 's/\r$//' deploy_linux.sh
   bash deploy_linux.sh
   ```
3. 编辑 `.env`（已自动设置 `chmod 600`，仅本人可读）：
   ```bash
   nano .env
   ```
   填写以下 4 个必填项：
   ```env
   OPENREVIEW_USERNAME=你的OpenReview登录邮箱
   OPENREVIEW_PASSWORD=你的OpenReview登录密码
   QQ_EMAIL=你的QQ号@qq.com
   QQ_AUTH_CODE=16位QQ邮箱SMTP授权码
   ```
4. 写入定时任务并测试：
   ```bash
   bash deploy_linux.sh
   .venv/bin/python monitor.py --test-email   # 验证 QQ 邮箱发信
   .venv/bin/python monitor.py                # 首次运行并初始化
   ```
5. 日常查看与管理：
   ```bash
   crontab -l                      # 确认定时任务已生效
   tail -n 30 monitor.log          # 查看运行日志
   crontab -e                      # 修改频率或删除任务
   ```

---

## 部署方式二：GitHub Actions 免费云端 24 小时运行（无需服务器）

> **重要**：请务必使用 **Private（私有仓库）**，避免在日志或状态文件中暴露你的账号与消息记录。

1. 将本仓库设为 **Private**（或 Fork/推送到你自己的私有仓库）。
2. 打开仓库 **Settings → Secrets and variables → Actions → New repository secret**，添加以下 **4 个必填 Secret**：

   | Secret 名称 | 填写内容 |
   | :--- | :--- |
   | `OPENREVIEW_USERNAME` | OpenReview 登录邮箱 |
   | `OPENREVIEW_PASSWORD` | OpenReview 登录密码 |
   | `QQ_EMAIL` | 你的 QQ 邮箱（如 `123456789@qq.com`） |
   | `QQ_AUTH_CODE` | 16 位 QQ 邮箱 SMTP 授权码 |

3. 打开仓库 **Actions → OpenReview QQ Notifier → Run workflow**，手动运行一次，确认 QQ 邮箱收到启动确认邮件即可。
4. **免费额度说明**：GitHub 免费账号私有仓库每月共享 **2,000 分钟** Actions 额度（学生认证 GitHub Pro 为 3,000 分钟）。本仓库默认每 30 分钟检查一次（约 1,440 分钟/月），可长期免费运行；如需更省额度可在 `.github/workflows/notify.yml` 中改为每小时一次（`0 * * * *`）。

---

## 可选环境变量说明

| 变量名 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `TO_EMAIL` | 同 `QQ_EMAIL` | 指定另一个收件邮箱 |
| `WATCH_PAPERS` | `false` | 设为 `true` 可同时监控你名下近期投稿的审稿/评论/Rebuttal/Decision 动态 |
| `WATCH_FORUMS` | 空 | 仅 `WATCH_PAPERS=true` 时生效，额外监控的论文 Forum ID（英文逗号分隔） |
| `ACTIVE_DAYS` | `365` | 仅 `WATCH_PAPERS=true` 时生效，自动监控最近多少天内活跃的投稿 |

## 项目结构
- `monitor.py`：核心监控与 QQ 邮箱 SSL SMTP 发信脚本
- `deploy_linux.sh`：Linux / 实验室服务器一键部署脚本（自动配置 `.venv`、`chmod 600 .env` 与 `crontab`）
- `.github/workflows/notify.yml`：GitHub Actions 云端定时工作流
- `.env.example`：环境变量配置模板
- `state.json`：已读消息 ID 去重状态文件
