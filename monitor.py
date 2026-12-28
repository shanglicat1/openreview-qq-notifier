#!/usr/bin/env python3
"""
OpenReview -> QQ Mail 24/7 Cloud Notifier

双重监控机制（完全绕过学校邮箱）：
1. OpenReview 站内信 (/messages) 监控（如账号权限允许）
2. 自动发现你的所有 OpenReview 投稿论文 + 手动指定的关注论文，
   直接监控每篇论文下的新增审稿意见、官方评论、Rebuttal、Meta-Review 和 Decision。

运行方式：
  python monitor.py              # 正常监控并发送新消息通知
  python monitor.py --dry-run    # 试运行，仅打印抓取结果，不发邮件不改 state.json
  python monitor.py --test-email # 发送一封测试邮件，验证 QQ 邮箱 SMTP 配置
"""

from __future__ import annotations

import argparse
import html
import json
import os
import smtplib
import sys
import time
from datetime import datetime, timedelta, timezone
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

import openreview
from dotenv import load_dotenv

STATE_FILE = Path(__file__).resolve().parent / "state.json"
TOKEN_FILE = Path(__file__).resolve().parent / ".token"
API2_BASEURL = "https://api2.openreview.net"
MAX_STORED_IDS = 5000


def unwrap_value(field: Any) -> Any:
    """兼容 OpenReview API v2 的 {'value': ...} 与 v1 的直接值格式。"""
    if isinstance(field, dict) and "value" in field:
        return field["value"]
    return field


def format_timestamp(ms: int | None) -> str:
    """将毫秒时间戳转为北京时间字符串。"""
    if not ms:
        return "未知时间"
    try:
        dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        dt_bj = dt.astimezone(timezone(timedelta(hours=8)))
        return dt_bj.strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
    except Exception:
        return str(ms)


def truncate_text(text: str, max_len: int = 1200) -> str:
    text = (text or "").strip()
    if len(text) <= max_len:
        return text
    return text[:max_len] + "\n...（内容较长，请点击上方链接查看全文）"


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {
            "initialized": False,
            "seen_message_ids": [],
            "seen_note_ids": [],
            "last_run_utc": None,
        }
    with STATE_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("initialized", False)
    data.setdefault("seen_message_ids", [])
    data.setdefault("seen_note_ids", [])
    return data


def save_state(state: dict[str, Any]) -> None:
    state["seen_message_ids"] = state["seen_message_ids"][-MAX_STORED_IDS:]
    state["seen_note_ids"] = state["seen_note_ids"][-MAX_STORED_IDS:]
    state["last_run_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with STATE_FILE.open("w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.write("\n")


def send_qq_email(
    qq_email: str,
    qq_auth_code: str,
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
) -> None:
    """通过 QQ 邮箱 SSL SMTP (465) 发送邮件。"""
    msg = MIMEMultipart("alternative")
    msg["From"] = f"OpenReview Notifier <{qq_email}>"
    msg["To"] = to_email
    msg["Subject"] = Header(subject, "utf-8")

    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP_SSL("smtp.qq.com", 465, timeout=30) as server:
        server.login(qq_email, qq_auth_code)
        server.sendmail(qq_email, [to_email], msg.as_string())


def extract_note_type(note: Any) -> str:
    """从 invitation 名称推断通知类型（审稿意见、评论、Decision、Rebuttal 等）。"""
    invitations = getattr(note, "invitations", None) or []
    inv_str = " ".join(invitations) if isinstance(invitations, list) else str(invitations)
    if not inv_str:
        inv_str = getattr(note, "invitation", "") or ""

    lower = inv_str.lower()
    if "decision" in lower:
        return "Decision（录用决定）"
    if "meta_review" in lower or "metareview" in lower:
        return "Meta-Review（领域主席总结）"
    if "official_review" in lower or "/review" in lower:
        return "Official Review（审稿意见）"
    if "rebuttal" in lower:
        return "Rebuttal（作者回复/讨论）"
    if "official_comment" in lower:
        return "Official Comment（官方评论）"
    if "comment" in lower:
        return "Comment（评论）"
    if "withdrawal" in lower or "desk_reject" in lower:
        return "Status Change（状态变更）"
    if invitations:
        return invitations[-1].split("/-/")[-1]
    return "Paper Update（论文动态）"


def extract_note_summary(note: Any) -> str:
    """从 Note 的 content 中提取最关键的文本字段。"""
    content = getattr(note, "content", None) or {}
    priority_keys = [
        "decision",
        "rating",
        "soundness",
        "presentation",
        "contribution",
        "confidence",
        "title",
        "summary",
        "comment",
        "metareview",
        "review",
        "rebuttal",
        "strengths",
        "weaknesses",
        "questions",
    ]
    parts: list[str] = []
    used_keys: set[str] = set()

    for key in priority_keys:
        if key in content:
            val = unwrap_value(content[key])
            if val is not None and str(val).strip():
                parts.append(f"[{key}] {val}")
                used_keys.add(key)

    if not parts:
        for key, raw_val in content.items():
            if key in used_keys or key in {"authors", "authorids", "pdf", "bibtex", "_bibtex"}:
                continue
            val = unwrap_value(raw_val)
            if isinstance(val, (str, int, float)) and str(val).strip():
                parts.append(f"[{key}] {val}")

    return truncate_text("\n".join(parts) if parts else "（无正文内容，请点击链接查看详情）")


def fetch_inbox_messages(
    client: openreview.api.OpenReviewClient,
    profile_id: str,
    emails: list[str],
) -> list[dict[str, Any]]:
    """
    尝试拉取 OpenReview 站内信 (/messages)。
    注意：部分普通账号调用 get_messages 可能会返回 403，此时优雅跳过，不中断论文监控。
    """
    recipients = [r for r in [profile_id, *emails] if r]
    dedup: dict[str, dict[str, Any]] = {}

    for recipient in recipients:
        try:
            msgs = client.get_messages(to=recipient, limit=50)
        except Exception as exc:
            err_text = str(exc)
            if "403" in err_text or "Forbidden" in err_text or "permission" in err_text.lower():
                print(f"[INFO] 站内信接口 (/messages) 对当前账号无权限，将依靠论文动态监控：{err_text[:120]}")
                return []
            print(f"[WARN] 拉取站内信失败 (to={recipient}): {exc}")
            continue

        for m in msgs or []:
            if isinstance(m, dict):
                mid = str(m.get("id") or f"{m.get('cdate')}_{m.get('subject')}")
                subject = m.get("subject", "（无主题）")
                text = m.get("text", "")
                cdate = m.get("cdate")
                sender = m.get("from", "OpenReview")
            else:
                mid = str(getattr(m, "id", None) or f"{getattr(m, 'cdate', '')}_{getattr(m, 'subject', '')}")
                subject = getattr(m, "subject", "（无主题）")
                text = getattr(m, "text", "")
                cdate = getattr(m, "cdate", None)
                sender = getattr(m, "from_", "OpenReview")

            dedup[mid] = {
                "kind": "message",
                "id": mid,
                "title": f"站内信：{subject}",
                "subtitle": f"发件人：{sender} | 时间：{format_timestamp(cdate)}",
                "body": truncate_text(text),
                "url": "https://openreview.net/messages",
                "cdate": cdate or 0,
            }

    return sorted(dedup.values(), key=lambda x: x["cdate"])


def discover_tracked_forums(
    client: openreview.api.OpenReviewClient,
    profile_id: str,
    manual_forums: list[str],
    active_days: int,
) -> dict[str, str]:
    """
    自动发现当前账号作为作者的近期论文 + 合并手动指定的 WATCH_FORUMS。
    返回 {forum_id: paper_title}。
    """
    forums: dict[str, str] = {}
    cutoff_ms = int((time.time() - active_days * 86400) * 1000)

    try:
        my_papers = client.get_all_notes(content={"authorids": profile_id})
        for paper in my_papers:
            fid = getattr(paper, "forum", None) or getattr(paper, "id", None)
            if not fid:
                continue
            # 仅自动跟踪 active_days 天内有创建或修改的论文，避免历史老论文浪费配额
            latest_ts = max(
                getattr(paper, "mdate", 0) or 0,
                getattr(paper, "tmdate", 0) or 0,
                getattr(paper, "cdate", 0) or 0,
                getattr(paper, "tcdate", 0) or 0,
            )
            if active_days > 0 and latest_ts and latest_ts < cutoff_ms:
                continue
            title = unwrap_value((getattr(paper, "content", None) or {}).get("title")) or f"Paper {fid}"
            forums[fid] = str(title)
    except Exception as exc:
        print(f"[WARN] 自动发现投稿论文失败：{exc}")

    # 合并手动配置的 WATCH_FORUMS（不受 active_days 限制）
    for fid in manual_forums:
        fid = fid.strip()
        if not fid or fid in forums:
            continue
        try:
            root_note = client.get_note(fid)
            title = unwrap_value((getattr(root_note, "content", None) or {}).get("title")) or f"Paper {fid}"
            forums[fid] = str(title)
        except Exception as exc:
            print(f"[WARN] 获取手动关注论文 {fid} 标题失败：{exc}")
            forums[fid] = f"Paper {fid}"

    return forums


def fetch_forum_notes(
    client: openreview.api.OpenReviewClient,
    forums: dict[str, str],
) -> list[dict[str, Any]]:
    """拉取所有关注论文下的全部非根 Note（审稿、评论、Rebuttal、Meta-Review、Decision 等）。"""
    items: list[dict[str, Any]] = []

    for fid, paper_title in forums.items():
        try:
            notes = client.get_all_notes(forum=fid)
        except Exception as exc:
            print(f"[WARN] 拉取论文 {fid} ({paper_title}) 动态失败：{exc}")
            continue

        for note in notes:
            nid = getattr(note, "id", None)
            if not nid or nid == fid:
                # 跳过论文本身的根节点
                continue
            note_type = extract_note_type(note)
            signatures = getattr(note, "signatures", None) or []
            sig_str = ", ".join(signatures) if isinstance(signatures, list) else str(signatures)
            cdate = getattr(note, "cdate", None) or getattr(note, "tcdate", None) or 0

            items.append(
                {
                    "kind": "note",
                    "id": str(nid),
                    "forum": fid,
                    "title": f"[{note_type}] {paper_title}",
                    "subtitle": f"发布者：{sig_str or '匿名'} | 时间：{format_timestamp(cdate)}",
                    "body": extract_note_summary(note),
                    "url": f"https://openreview.net/forum?id={fid}&noteId={nid}",
                    "cdate": cdate,
                }
            )

    return sorted(items, key=lambda x: x["cdate"])


def build_email_content(
    items: list[dict[str, Any]],
    header_title: str,
    header_note: str = "",
) -> tuple[str, str]:
    """生成 HTML 和纯文本两份邮件正文。"""
    html_cards: list[str] = []
    text_blocks: list[str] = [header_title]
    if header_note:
        text_blocks.append(header_note)
    text_blocks.append("=" * 50)

    for idx, item in enumerate(items, start=1):
        title = item["title"]
        subtitle = item["subtitle"]
        body = item["body"]
        url = item["url"]

        html_cards.append(
            f"""
            <div style="border:1px solid #e2e8f0;border-radius:8px;padding:14px 16px;margin-bottom:14px;background:#ffffff;">
              <div style="font-size:15px;font-weight:bold;color:#1a202c;margin-bottom:6px;">
                {idx}. {html.escape(title)}
              </div>
              <div style="font-size:12px;color:#718096;margin-bottom:10px;">
                {html.escape(subtitle)}
              </div>
              <pre style="white-space:pre-wrap;word-wrap:break-word;font-family:inherit;font-size:13px;line-height:1.6;color:#2d3748;background:#f7fafc;padding:10px 12px;border-radius:6px;margin:0 0 10px 0;">{html.escape(body)}</pre>
              <div>
                <a href="{html.escape(url)}" style="display:inline-block;padding:6px 12px;background:#2563eb;color:#ffffff;text-decoration:none;border-radius:5px;font-size:13px;">
                  打开 OpenReview 查看原文 →
                </a>
              </div>
            </div>
            """
        )

        text_blocks.append(
            f"{idx}. {title}\n{subtitle}\n链接：{url}\n\n{body}\n" + "-" * 40
        )

    note_html = (
        f'<p style="font-size:13px;color:#4a5568;margin:6px 0 16px 0;">{html.escape(header_note)}</p>'
        if header_note
        else ""
    )

    html_body = f"""
    <html>
      <body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;background:#f1f5f9;padding:18px;margin:0;">
        <div style="max-width:720px;margin:0 auto;">
          <h2 style="color:#0f172a;font-size:18px;margin:0 0 8px 0;">{html.escape(header_title)}</h2>
          {note_html}
          {"".join(html_cards)}
          <div style="font-size:12px;color:#94a3b8;text-align:center;margin-top:18px;">
            由 OpenReview QQ Notifier 自动推送 · 避免错过审稿与 Rebuttal
          </div>
        </div>
      </body>
    </html>
    """
    return html_body, "\n".join(text_blocks)


def require_env(name: str) -> str:
    val = (os.getenv(name) or "").strip()
    if not val:
        print(f"[ERROR] 缺少必填环境变量：{name}", file=sys.stderr)
        sys.exit(1)
    return val


def resolve_profile(client: openreview.api.OpenReviewClient, username: str, known_profile_id: str | None = None) -> Any:
    """安全获取当前登录用户的 Profile（避免使用已废弃的 ?email= 查询）。"""
    prof = getattr(client, "profile", None)
    if isinstance(prof, dict):
        pid = prof.get("id")
        if pid:
            return client.get_profile(pid)
    elif prof and getattr(prof, "id", None):
        return prof

    if known_profile_id:
        return client.get_profile(known_profile_id)

    if username.startswith("~"):
        return client.get_profile(username)

    profiles = client.search_profiles(confirmedEmails=[username])
    if profiles:
        return profiles[0]

    raise RuntimeError(f"无法获取当前账号的 OpenReview Profile (username={username})")


def get_openreview_client(username: str, password: str) -> tuple[openreview.api.OpenReviewClient, Any]:
    """优先复用本地缓存的 Bearer Token，避免每次轮询都触发 OpenReview 登录提醒邮件。"""
    if TOKEN_FILE.exists():
        raw = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if raw:
            cached_token = raw
            cached_pid: str | None = None
            if raw.startswith("{"):
                try:
                    token_data = json.loads(raw)
                    cached_token = str(token_data.get("token") or "")
                    cached_pid = token_data.get("profile_id")
                except Exception:
                    pass
            if cached_token:
                try:
                    client = openreview.api.OpenReviewClient(
                        baseurl=API2_BASEURL,
                        token=cached_token,
                    )
                    profile = resolve_profile(client, username, cached_pid)
                    print("[INFO] 已复用本地缓存 Token 登录 OpenReview。")
                    return client, profile
                except Exception as exc:
                    print(f"[INFO] 缓存 Token 已失效，将重新登录：{str(exc)[:100]}")

    print("[INFO] 正在使用账号密码登录 OpenReview API v2...")
    client = openreview.api.OpenReviewClient(
        baseurl=API2_BASEURL,
        username=username,
        password=password,
    )
    profile = resolve_profile(client, username)
    if getattr(client, "token", None):
        TOKEN_FILE.write_text(
            json.dumps({"token": client.token, "profile_id": profile.id}, ensure_ascii=False),
            encoding="utf-8",
        )
        try:
            os.chmod(TOKEN_FILE, 0o600)
        except OSError:
            pass
    return client, profile


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description="OpenReview -> QQ Mail Notifier")
    parser.add_argument("--dry-run", action="store_true", help="试运行，不发邮件不修改 state.json")
    parser.add_argument("--test-email", action="store_true", help="发送一封测试邮件验证 QQ 邮箱 SMTP 配置")
    args = parser.parse_args()

    qq_email = require_env("QQ_EMAIL")
    qq_auth_code = require_env("QQ_AUTH_CODE")
    to_email = (os.getenv("TO_EMAIL") or qq_email).strip()

    if args.test_email:
        now_str = format_timestamp(int(time.time() * 1000))
        html_body, text_body = build_email_content(
            items=[
                {
                    "title": "QQ 邮箱推送通道测试成功",
                    "subtitle": f"测试时间：{now_str}",
                    "body": "如果你收到了这封邮件，说明你的 QQ 邮箱 SMTP 授权码与 GitHub Actions 发信配置完全正常！",
                    "url": "https://openreview.net/",
                }
            ],
            header_title="OpenReview 通知测试邮件",
        )
        send_qq_email(
            qq_email=qq_email,
            qq_auth_code=qq_auth_code,
            to_email=to_email,
            subject="[OpenReview] 测试邮件：QQ 邮箱通知配置成功",
            html_body=html_body,
            text_body=text_body,
        )
        print(f"[OK] 测试邮件已发送至 {to_email}")
        return

    or_username = require_env("OPENREVIEW_USERNAME")
    or_password = require_env("OPENREVIEW_PASSWORD")
    watch_papers = (os.getenv("WATCH_PAPERS") or "false").strip().lower() in {"1", "true", "yes"}
    manual_forums = [x.strip() for x in (os.getenv("WATCH_FORUMS") or "").split(",") if x.strip()]
    active_days = int(os.getenv("ACTIVE_DAYS") or "365")

    client, profile = get_openreview_client(or_username, or_password)
    profile_id = profile.id
    emails = list((getattr(profile, "content", None) or {}).get("emails") or [])
    if or_username not in emails and "@" in or_username:
        emails.append(or_username)
    print(f"[INFO] 登录成功！Profile ID: {profile_id}，关联邮箱数: {len(emails)}")

    # 1. 拉取站内信（如无权限则优雅跳过）
    messages = fetch_inbox_messages(client, profile_id, emails)
    print(f"[INFO] 抓取到站内信 {len(messages)} 条")

    # 2. 可选：监控论文动态（默认关闭，仅在 WATCH_PAPERS=true 时开启）
    forums: dict[str, str] = {}
    notes: list[dict[str, Any]] = []
    if watch_papers:
        forums = discover_tracked_forums(client, profile_id, manual_forums, active_days)
        print(f"[INFO] 正在监控 {len(forums)} 篇论文：")
        for fid, title in forums.items():
            print(f"       - {fid}: {title}")

        notes = fetch_forum_notes(client, forums)
        print(f"[INFO] 抓取到论文动态 {len(notes)} 条")
    else:
        print("[INFO] 已关闭论文动态监控（WATCH_PAPERS=false），仅监控 OpenReview 站内邮件。")

    state = load_state()
    seen_msg_ids = set(state["seen_message_ids"])
    seen_note_ids = set(state["seen_note_ids"])

    # 首次运行：记录所有历史消息为已读，不刷屏，仅发 1 封初始化确认邮件
    if not state["initialized"]:
        print("[INFO] 检测到首次运行，正在初始化历史状态（不会对历史消息刷屏）...")
        all_items = sorted([*messages, *notes], key=lambda x: x["cdate"])
        preview_items = all_items[-3:] if all_items else []

        paper_list_text = "\n".join(f"- {title} ({fid})" for fid, title in forums.items()) or "（暂未发现近期投稿，如需手动添加请配置 WATCH_FORUMS）"
        init_item = {
            "title": f"监控已启动：Profile {profile_id}",
            "subtitle": f"当前监控论文数：{len(forums)} | 已归档历史站内信：{len(messages)} 条 | 已归档历史论文动态：{len(notes)} 条",
            "body": f"正在监控的论文列表：\n{paper_list_text}\n\n后续只要有新站内信、审稿意见、Rebuttal 回复或 Decision，都会第一时间推送到你的 QQ 邮箱。",
            "url": "https://openreview.net/",
        }

        if args.dry_run:
            print("[DRY-RUN] 首次运行试跑完成，未发邮件、未写入 state.json。")
            return

        html_body, text_body = build_email_content(
            items=[init_item, *preview_items],
            header_title="OpenReview 24小时监控已启动",
            header_note="以下包含当前监控范围及最近最多 3 条历史动态预览，后续仅推送新增内容：",
        )
        send_qq_email(
            qq_email=qq_email,
            qq_auth_code=qq_auth_code,
            to_email=to_email,
            subject=f"[OpenReview] 监控已启动（正在监控 {len(forums)} 篇论文）",
            html_body=html_body,
            text_body=text_body,
        )

        state["initialized"] = True
        state["seen_message_ids"] = [m["id"] for m in messages]
        state["seen_note_ids"] = [n["id"] for n in notes]
        save_state(state)
        print(f"[OK] 初始化完成，确认邮件已发送至 {to_email}")
        return

    # 非首次运行：筛选新增条目
    new_messages = [m for m in messages if m["id"] not in seen_msg_ids]
    new_notes = [n for n in notes if n["id"] not in seen_note_ids]
    new_items = sorted([*new_messages, *new_notes], key=lambda x: x["cdate"])

    if not new_items:
        print("[INFO] 本次检查无新消息。")
        return

    print(f"[INFO] 发现 {len(new_items)} 条新通知（站内信 {len(new_messages)} 条，论文动态 {len(new_notes)} 条）！")
    for item in new_items:
        print(f"       * {item['title']} -> {item['url']}")

    if args.dry_run:
        print("[DRY-RUN] 试运行模式，不发送邮件，不更新 state.json。")
        return

    subject = (
        f"[OpenReview] {new_items[0]['title']}"
        if len(new_items) == 1
        else f"[OpenReview] 收到 {len(new_items)} 条新动态：{new_items[-1]['title']}"
    )
    html_body, text_body = build_email_content(
        items=new_items,
        header_title=f"OpenReview 新通知（共 {len(new_items)} 条）",
        header_note="检测到 OpenReview 有新动态，请及时处理（如 Rebuttal / 回复审稿人）：",
    )

    # 先确保邮件发送成功，再更新已读状态，防止丢通知
    send_qq_email(
        qq_email=qq_email,
        qq_auth_code=qq_auth_code,
        to_email=to_email,
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )
    print(f"[OK] 已将 {len(new_items)} 条新通知发送至 {to_email}")

    state["seen_message_ids"].extend(m["id"] for m in new_messages)
    state["seen_note_ids"].extend(n["id"] for n in new_notes)
    save_state(state)
    print("[OK] state.json 已更新。")


if __name__ == "__main__":
    main()
