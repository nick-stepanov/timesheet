"""Отправка писем и одноразовые ссылки для входа."""
from __future__ import annotations

import hashlib
import html as html_lib
import os
import secrets
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from urllib.parse import urlparse

from .db import get_settings


def own_mailbox(settings: dict) -> bool:
    """Задан ли свой почтовый ящик. Если нет — письма уходят с самого сервера."""
    return bool(settings["smtp_host"] and settings["smtp_user"] and settings["smtp_password"])


def configured(settings: dict) -> bool:
    # без своего ящика пишем через почтовую программу сервера (exim на 127.0.0.1:25)
    return own_mailbox(settings) or os.environ.get("TABEL_LOCAL_MAIL") == "1"


def default_sender(settings: dict) -> str:
    host = urlparse(settings.get("site_url") or "").hostname or "localhost"
    return f"noreply@{host}"


def send(settings: dict, to: str, subject: str, text: str, html: str | None = None) -> None:
    msg = EmailMessage()
    sender = settings["smtp_from"] or settings["smtp_user"] or default_sender(settings)
    msg["From"] = formataddr(("Табель", sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    if not own_mailbox(settings):
        with smtplib.SMTP("127.0.0.1", 25, timeout=20) as s:
            s.send_message(msg)
        return
    port = int(settings["smtp_port"] or 465)
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(settings["smtp_host"], port, context=ctx, timeout=20) as s:
            s.login(settings["smtp_user"], settings["smtp_password"])
            s.send_message(msg)
    else:
        with smtplib.SMTP(settings["smtp_host"], port, timeout=20) as s:
            s.starttls(context=ctx)
            s.login(settings["smtp_user"], settings["smtp_password"])
            s.send_message(msg)


def email_html(title: str, paragraphs: list[str], button: str | None = None, link: str | None = None,
               note: str = "", footer: str = "") -> str:
    """Письмо в спокойном стиле: заголовок, пара абзацев, одна кнопка. Вёрстка таблицами — для всех почтовых программ."""
    esc = lambda t: html_lib.escape(t)
    font = "-apple-system,BlinkMacSystemFont,'SF Pro Text','Helvetica Neue',Helvetica,Arial,sans-serif"
    paras = "".join(
        f'<p style="margin:0 0 16px;font-size:17px;line-height:1.5;color:#1d1d1f;">{esc(p)}</p>' for p in paragraphs)
    btn = ""
    if button and link:
        btn = (f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:28px 0 8px;"><tr>'
               f'<td style="border-radius:980px;background:#0071e3;">'
               f'<a href="{esc(link)}" style="display:inline-block;padding:13px 28px;font-family:{font};font-size:17px;'
               f'font-weight:500;color:#ffffff;text-decoration:none;border-radius:980px;">{esc(button)}</a>'
               f'</td></tr></table>'
               f'<p style="margin:16px 0 0;font-size:13px;line-height:1.5;color:#86868b;">Если кнопка не открывается, '
               f'скопируйте ссылку в браузер:<br><a href="{esc(link)}" style="color:#0071e3;word-break:break-all;">{esc(link)}</a></p>')
    note_html = f'<p style="margin:24px 0 0;font-size:14px;line-height:1.5;color:#6e6e73;">{esc(note)}</p>' if note else ""
    footer_html = esc(footer) if footer else "Табель учёта рабочего времени"
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>{esc(title)}</title></head>
<body style="margin:0;padding:0;background:#f5f5f7;font-family:{font};-webkit-font-smoothing:antialiased;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f5f5f7;">
<tr><td align="center" style="padding:40px 16px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;">
    <tr><td style="padding:0 8px 20px;">
      <table role="presentation" cellpadding="0" cellspacing="0"><tr>
        <td style="width:26px;height:26px;border-radius:7px;background:#0a84ff;background-image:linear-gradient(135deg,#0a84ff,#5e5ce6);"></td>
        <td style="padding-left:10px;font-size:17px;font-weight:600;color:#1d1d1f;">Табель</td>
      </tr></table>
    </td></tr>
    <tr><td style="background:#ffffff;border-radius:18px;padding:40px 40px 36px;">
      <h1 style="margin:0 0 20px;font-size:28px;line-height:1.15;font-weight:700;letter-spacing:-0.02em;color:#1d1d1f;">{esc(title)}</h1>
      {paras}{btn}{note_html}
    </td></tr>
    <tr><td style="padding:20px 8px 0;font-size:12px;line-height:1.5;color:#86868b;">{footer_html}</td></tr>
  </table>
</td></tr></table>
</body></html>"""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(conn, user_id: int, hours: int) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute("UPDATE password_tokens SET used = 1 WHERE user_id = ? AND used = 0", (user_id,))
    conn.execute("INSERT INTO password_tokens(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                 (_hash(token), user_id, (datetime.now() + timedelta(hours=hours)).isoformat()))
    return token


def check_token(conn, token: str):
    row = conn.execute("SELECT * FROM password_tokens WHERE token_hash = ?", (_hash(token),)).fetchone()
    if not row or row["used"] or row["expires_at"] < datetime.now().isoformat():
        return None
    return row


def use_token(conn, token: str) -> None:
    conn.execute("UPDATE password_tokens SET used = 1 WHERE token_hash = ?", (_hash(token),))


def password_link(conn, request, user: dict, invite: bool) -> tuple[str, bool, str]:
    """Создаёт ссылку и отправляет письмо. Возвращает (ссылка, отправлено, ошибка)."""
    settings = get_settings(conn)
    token = new_token(conn, user["id"], hours=24 * 7 if invite else 2)
    base = (settings["site_url"] or str(request.base_url)).rstrip("/")
    link = f"{base}/password/{token}"
    org = settings.get("org_name") or ""
    first = user["name"].split()[0] if user["name"].split() else user["name"]
    if invite:
        subject = "Вас пригласили в Табель"
        title = "Добро пожаловать в Табель"
        paras = [f"{first}, здравствуйте.",
                 "Вам открыт доступ к табелю учёта рабочего времени. Осталось задать пароль — и можно начинать.",
                 f"Входите с этой почтой: {user['login']}"]
        button, note = "Задать пароль", "Ссылка действует 7 дней и срабатывает один раз."
    else:
        subject = "Смена пароля в Табеле"
        title = "Новый пароль"
        paras = [f"{first}, здравствуйте.",
                 "Мы получили запрос на смену пароля. Нажмите кнопку ниже, чтобы задать новый."]
        button = "Задать новый пароль"
        note = "Ссылка действует 2 часа. Если вы не запрашивали смену пароля, просто ничего не делайте — пароль останется прежним."
    text = "\n\n".join([title, *paras, f"{button}: {link}", note]) + "\n"
    html = email_html(title, paras, button, link, note, footer=org)
    if not configured(settings):
        return link, False, "почта для писем не настроена"
    try:
        send(settings, user["login"], subject, text, html)
        return link, True, ""
    except Exception as e:   # письмо не ушло — покажем ссылку руководителю
        return link, False, str(e)
