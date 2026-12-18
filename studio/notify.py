"""แจ้งเตือนผ่าน Webhook (ไม่บังคับ) ตั้ง URL ใน Colab Secrets ชื่อ RMB_WEBHOOK_URL

รองรับ:
- Discord:   https://discord.com/api/webhooks/<id>/<token>
- ntfy.sh:   https://ntfy.sh/<ชื่อหัวข้อ>   (หรือเซิร์ฟเวอร์ ntfy ของคุณเอง ให้ขึ้นต้นด้วย ntfy+https://)
- Telegram:  https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<CHAT_ID>
- อื่น ๆ:     POST JSON {"event", "title", "text", ...}
"""
from __future__ import annotations

import json
import os
import threading
import urllib.parse
import urllib.request


def webhook_url() -> str:
    return os.environ.get("RMB_WEBHOOK_URL", "").strip()


def kind(url: str) -> str:
    if not url:
        return "off"
    host = urllib.parse.urlparse(url.removeprefix("ntfy+")).netloc
    if url.startswith("ntfy+") or host.endswith("ntfy.sh"):
        return "ntfy"
    if host.endswith(("discord.com", "discordapp.com")):
        return "discord"
    if host == "api.telegram.org":
        return "telegram"
    return "json"


def _send(url: str, event: str, title: str, text: str, extra: dict) -> None:
    k = kind(url)
    headers = {"User-Agent": "RMB-Video-Studio"}
    if k == "discord":
        body, headers["Content-Type"] = json.dumps({"content": f"**{title}**\n{text}"[:1900]}).encode(), "application/json"
    elif k == "ntfy":
        url = url.removeprefix("ntfy+")
        body = text.encode()
        headers["Title"] = title.encode("utf-8").decode("latin-1", "ignore") or "RMB Studio"
        headers["Tags"] = {"error": "warning", "job_done": "tada", "tunnel": "link"}.get(event, "movie_camera")
    elif k == "telegram":
        u = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        url = urllib.parse.urlunparse(u._replace(query=""))
        body = json.dumps({"chat_id": q.get("chat_id"), "text": f"{title}\n{text}"[:4000]}).encode()
        headers["Content-Type"] = "application/json"
    else:
        body = json.dumps({"event": event, "title": title, "text": text, **extra}, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers, method="POST"), timeout=15).read()


def send(event: str, title: str, text: str, **extra) -> bool:
    """ส่งแบบไม่บล็อก คืน False ถ้าไม่ได้ตั้ง URL"""
    url = webhook_url()
    if not url:
        return False

    def run():
        try:
            _send(url, event, title, text, extra)
        except Exception as e:  # แจ้งเตือนล้มเหลวต้องไม่ทำให้งานเรนเดอร์ล้ม
            print(f"[notify] ส่ง webhook ไม่สำเร็จ: {type(e).__name__}: {e}", flush=True)

    threading.Thread(target=run, daemon=True).start()
    return True
