"""Multi-channel notification senders: WeCom Webhook, Personal WeChat (PushPlus / ServerChan), SMTP Email, optional Telegram."""

from __future__ import annotations

import json
import os
import re
import smtplib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

from .formatter import (
    build_subject,
    build_wechat_morning_subject,
    render_html,
    render_markdown,
    render_wechat_morning_text,
)
from .models import BJT, BriefingReport


@dataclass
class NotifyResult:
    channel: str
    enabled: bool
    ok: bool
    detail: str


def split_text_by_utf8_bytes(text: str, max_bytes: int = 3800) -> list[str]:
    """Split text cleanly along line boundaries so every chunk stays within UTF-8 byte limits."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return [text]

    chunks: list[str] = []
    current_lines: list[str] = []
    current_bytes = 0

    for line in text.splitlines():
        line_with_nl = line + "\n"
        line_bytes = len(line_with_nl.encode("utf-8"))

        if line_bytes > max_bytes:
            # Hard-truncate an unusually long single line safely by characters
            if current_lines:
                chunks.append("\n".join(current_lines).strip())
                current_lines = []
                current_bytes = 0
            truncated = ""
            for ch in line:
                if len((truncated + ch + "...").encode("utf-8")) > max_bytes:
                    break
                truncated += ch
            chunks.append(truncated + "...")
            continue

        if current_bytes + line_bytes > max_bytes and current_lines:
            chunks.append("\n".join(current_lines).strip())
            current_lines = [line]
            current_bytes = line_bytes
        else:
            current_lines.append(line)
            current_bytes += line_bytes

    if current_lines:
        chunks.append("\n".join(current_lines).strip())

    if len(chunks) > 1:
        total = len(chunks)
        chunks = [f"[{idx}/{total}]\n{chunk}" for idx, chunk in enumerate(chunks, start=1)]
    return chunks


def _post_json(url: str, payload: dict, timeout: int = 20) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"raw": raw, "status": resp.status}


def send_wecom_webhook(report: BriefingReport) -> NotifyResult:
    """Push Markdown briefing to Enterprise WeChat group bot webhook (auto-splits at 4096B)."""
    webhook_url = os.environ.get("WECOM_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return NotifyResult("企业微信 Webhook", False, True, "未配置 WECOM_WEBHOOK_URL，已跳过")

    md = render_wechat_morning_text(report)
    chunks = split_text_by_utf8_bytes(md, max_bytes=3750)
    try:
        for chunk in chunks:
            res = _post_json(
                webhook_url,
                {"msgtype": "markdown", "markdown": {"content": chunk}},
            )
            if res.get("errcode", 0) != 0:
                return NotifyResult(
                    "企业微信 Webhook",
                    True,
                    False,
                    f"接口返回错误: errcode={res.get('errcode')} errmsg={res.get('errmsg')}",
                )
        return NotifyResult(
            "企业微信 Webhook", True, True, f"发送成功（共 {len(chunks)} 条分段）"
        )
    except Exception as exc:
        return NotifyResult("企业微信 Webhook", True, False, f"发送异常: {exc}")


def send_pushplus_wechat(report: BriefingReport) -> NotifyResult:
    """Push HTML briefing directly into Personal WeChat via PushPlus official channel."""
    token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    if not token:
        return NotifyResult("个人微信 (PushPlus)", False, True, "未配置 PUSHPLUS_TOKEN，已跳过")

    payload = {
        "token": token,
        "title": build_subject(report),
        "content": render_html(report),
        "template": "html",
    }
    topic = os.environ.get("PUSHPLUS_TOPIC", "").strip()
    if topic:
        payload["topic"] = topic

    try:
        res = _post_json("https://www.pushplus.plus/send", payload)
        if res.get("code") == 200:
            return NotifyResult("个人微信 (PushPlus)", True, True, "发送成功")
        return NotifyResult(
            "个人微信 (PushPlus)",
            True,
            False,
            f"接口返回错误: code={res.get('code')} msg={res.get('msg')}",
        )
    except Exception as exc:
        return NotifyResult("个人微信 (PushPlus)", True, False, f"发送异常: {exc}")


def send_serverchan_wechat(report: BriefingReport) -> NotifyResult:
    """Push Markdown briefing directly into Personal WeChat via ServerChan (Turbo or SC3)."""
    sendkey = os.environ.get("SERVERCHAN_SENDKEY", "").strip()
    if not sendkey:
        return NotifyResult("个人微信 (Server酱)", False, True, "未配置 SERVERCHAN_SENDKEY，已跳过")

    # Auto-detect ServerChan 3 (sctp{uid}t...) vs ServerChan Turbo (SCT...)
    sc3_match = re.match(r"^sctp(\d+)t", sendkey)
    if sc3_match:
        uid = sc3_match.group(1)
        url = f"https://{uid}.push.ft07.com/send/{sendkey}.send"
    else:
        url = f"https://sctapi.ftqq.com/{sendkey}.send"

    payload = {
        "title": build_wechat_morning_subject(report),
        "desp": render_wechat_morning_text(report),
    }
    try:
        res = _post_json(url, payload)
        if res.get("code") == 0:
            return NotifyResult("个人微信 (Server酱)", True, True, "发送成功")
        return NotifyResult(
            "个人微信 (Server酱)",
            True,
            False,
            f"接口返回错误: code={res.get('code')} message={res.get('message')}",
        )
    except Exception as exc:
        return NotifyResult("个人微信 (Server酱)", True, False, f"发送异常: {exc}")


def send_email_message(
    *,
    subject: str,
    plain_body: str,
    html_body: str | None = None,
    html_attachment: tuple[str, str] | None = None,
    sender_display_name: str = "光大资配石忆宁",
    plain_only: bool = False,
) -> NotifyResult:
    """Send plain-text email (optionally with an HTML file attachment) or multipart inline HTML email via SMTP."""
    host = os.environ.get("SMTP_HOST", "").strip()
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    recipients_raw = os.environ.get("EMAIL_TO", "").strip()

    if not (host and user and password and recipients_raw):
        return NotifyResult(
            "电子邮件 (SMTP)",
            False,
            True,
            "未完整配置 SMTP_HOST/SMTP_USER/SMTP_PASS/EMAIL_TO，已跳过",
        )

    port = int(os.environ.get("SMTP_PORT", "465").strip() or "465")
    sender = os.environ.get("EMAIL_FROM", "").strip() or user
    display_name = os.environ.get("EMAIL_SENDER_NAME", "").strip() or sender_display_name
    recipients = [addr.strip() for addr in recipients_raw.split(",") if addr.strip()]

    if html_attachment is not None:
        att_filename, att_html = html_attachment
        msg = MIMEMultipart("mixed")
        msg.attach(MIMEText(plain_body, "plain", "utf-8"))
        # Use application/octet-stream + RFC2047 encoded filename so webmail clients (126/iOS/Foxmail)
        # always keep the email body pure plain-text and show the HTML strictly as a downloadable/openable attachment
        att_part = MIMEApplication(att_html.encode("utf-8"), _subtype="octet-stream")
        encoded_fn = Header(att_filename, "utf-8").encode()
        att_part.add_header("Content-Disposition", "attachment", filename=encoded_fn)
        msg.attach(att_part)
    elif plain_only or not html_body:
        msg = MIMEText(plain_body, "plain", "utf-8")
    else:
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(plain_body, "plain", "utf-8"))
        msg.attach(MIMEText(html_body, "html", "utf-8"))

    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((str(Header(display_name, "utf-8")), sender))
    msg["To"] = ", ".join(recipients)

    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=25) as server:
                server.login(user, password)
                server.sendmail(sender, recipients, msg.as_string())
        else:
            with smtplib.SMTP(host, port, timeout=25) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(user, password)
                server.sendmail(sender, recipients, msg.as_string())
        if html_attachment is not None:
            mode_desc = f"纯文本正文+HTML附件，收件人 {len(recipients)} 位"
        elif plain_only or not html_body:
            mode_desc = f"纯文本，收件人 {len(recipients)} 位"
        else:
            mode_desc = f"收件人 {len(recipients)} 位"
        return NotifyResult(
            "电子邮件 (SMTP)",
            True,
            True,
            f"发送成功（{mode_desc}）",
        )
    except Exception as exc:
        return NotifyResult("电子邮件 (SMTP)", True, False, f"发送异常: {exc}")


def send_smtp_email(report: BriefingReport) -> NotifyResult:
    """Send fixed WeChat-ready plain-text body + detailed HTML attachment via SMTP."""
    yymmdd = report.generated_at.astimezone(BJT).strftime("%y%m%d")
    att_name = f"隔夜宏观与市场早报_{yymmdd}.html"
    return send_email_message(
        subject=build_wechat_morning_subject(report),
        plain_body=render_wechat_morning_text(report),
        html_body=None,
        html_attachment=(att_name, render_html(report)),
        sender_display_name="光大资配石忆宁",
        plain_only=True,
    )


def send_telegram_bot(report: BriefingReport) -> NotifyResult:
    """Optional Telegram Bot notification channel (inactive unless configured)."""
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not (bot_token and chat_id):
        return NotifyResult("Telegram Bot", False, True, "未配置 TELEGRAM_BOT_TOKEN/CHAT_ID，已跳过")

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    md = render_wechat_morning_text(report)
    chunks = split_text_by_utf8_bytes(md, max_bytes=3600)
    try:
        for chunk in chunks:
            res = _post_json(
                url,
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
            )
            if not res.get("ok"):
                return NotifyResult(
                    "Telegram Bot",
                    True,
                    False,
                    f"接口返回错误: {res.get('description')}",
                )
        return NotifyResult("Telegram Bot", True, True, f"发送成功（共 {len(chunks)} 条）")
    except Exception as exc:
        return NotifyResult("Telegram Bot", True, False, f"发送异常: {exc}")


def dispatch_all(report: BriefingReport) -> list[NotifyResult]:
    """Dispatch briefing to all configured notification channels."""
    return [
        send_wecom_webhook(report),
        send_pushplus_wechat(report),
        send_serverchan_wechat(report),
        send_smtp_email(report),
        send_telegram_bot(report),
    ]
