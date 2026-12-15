"""AutoFlow · ไคลเอนต์ State Broker (Google Apps Script) และการเขียนไฟล์ลง Drive แบบปลอดภัย

- ทุกคำขอเป็น HTTPS POST ไป Web App ของ Broker (ตอบ 302 → GET echo; urllib ตามให้อัตโนมัติ)
- ลงชื่อ BROKER_SECRET: sig = hex(HMAC-SHA256(secret, ts + "." + action + "." + key)) (Broker v1.2)
- คำขอที่เปลี่ยนข้อมูลส่ง idempotency key เสมอ ส่งซ้ำด้วย key เดิม = ได้ผลเดิม ไม่ทำซ้ำ
- Broker ล่ม: คำขอที่เปลี่ยนข้อมูลถูกเขียนเป็นไฟล์เหตุการณ์ชื่อไม่ซ้ำใน /RMB_AutoFlow/_System/events/ ให้ n8n นำเข้าทีหลัง
- ไฟล์สื่อเขียนเป็น .part ก่อนแล้วจึงเปลี่ยนชื่อ (Drive for desktop / drive.mount ไม่เห็นไฟล์ครึ่ง ๆ)

ไม่มี dependency นอก standard library (ใช้ได้ทั้งใน Colab และชุดทดสอบ)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{7,127}$")
RETRY_CODES = {"BUSY", "INTERNAL"}


class BrokerError(Exception):
    def __init__(self, code: str, message: str, data: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.data = code, message, data or {}


def ikey(*parts) -> str:
    """idempotency key ที่ถูกกติกา Broker (8–128 ตัว A-Z a-z 0-9 : . _ -) ยาวเกินจะย่อด้วย sha1"""
    k = ":".join(re.sub(r"[^A-Za-z0-9._-]+", "_", str(p)) for p in parts if p not in (None, ""))
    if not KEY_RE.match(k):
        k = ("k" + k)[:96] if len(k) < 8 else k
    if len(k) > 128 or not KEY_RE.match(k):
        k = k[:80].strip(":") + ":" + hashlib.sha1(k.encode()).hexdigest()[:16]
        k = re.sub(r"^[^A-Za-z0-9]+", "", k)
    return k


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def write_atomic(dst: str, data: bytes) -> str:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    part = dst + ".part"
    with open(part, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(part, dst)
    return dst


def copy_atomic(src: str, dst: str) -> str:
    """คัดลอกไฟล์ใหญ่ลง Drive: เขียน .part ก่อนแล้วเปลี่ยนชื่อ (ไม่ทิ้งไฟล์ครึ่ง ๆ ถ้าล้มกลางทาง)"""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    part = dst + ".part"
    try:
        with open(src, "rb") as fi, open(part, "wb") as fo:
            shutil.copyfileobj(fi, fo, 8 * 1024 * 1024)
            fo.flush()
            os.fsync(fo.fileno())
        os.replace(part, dst)
    finally:
        if os.path.exists(part):
            os.remove(part)
    return dst


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


class BrokerClient:
    MUTATING = {"transition", "patch", "job_done", "heartbeat", "register_worker", "unregister_worker"}
    OUTBOX = {"transition", "patch", "job_done"}      # ไม่เขียน heartbeat/ลงทะเบียน ลง outbox (หมดความหมายเมื่อช้า)

    def __init__(self, url: str, token: str, *, secret: str = "", actor: str = "colab_video",
                 events_dir: str | None = None, retries: int = 4, timeout: float = 60, backoff: float = 1.5):
        self.url, self.token, self.secret, self.actor = url, token, secret or "", actor
        self.events_dir = events_dir
        self.retries, self.timeout, self.backoff = retries, timeout, backoff
        self.calls = 0
        self.outbox_count = 0

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.token)

    def _body(self, action: str, args: dict, key: str | None) -> bytes:
        body = {"token": self.token, "action": action, "args": args or {}, "key": key}
        if self.secret:
            ts = int(time.time())
            body["ts"] = ts
            body["sig"] = hmac.new(self.secret.encode(), f"{ts}.{action}.{key or ''}".encode(), hashlib.sha256).hexdigest()
        return json.dumps(body, ensure_ascii=False).encode("utf-8")

    def call(self, action: str, args: dict | None = None, key: str | None = None) -> dict:
        if not self.enabled:
            raise BrokerError("CONFIG", "ยังไม่ได้ตั้ง RMB_BROKER_URL / RMB_BROKER_TOKEN")
        if action in self.MUTATING and action not in ("heartbeat",) and not key:
            key = ikey(self.actor, action, uuid.uuid4().hex)
        last: BrokerError | None = None
        for attempt in range(self.retries):
            self.calls += 1
            try:
                req = urllib.request.Request(self.url, data=self._body(action, args or {}, key), method="POST",
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    out = json.loads(r.read().decode("utf-8"))
                if out.get("ok"):
                    return out
                code = out.get("code") or "BROKER"
                if code not in RETRY_CODES:
                    raise BrokerError(code, out.get("error") or "Broker ปฏิเสธคำขอ", out.get("data"))
                last = BrokerError(code, out.get("error") or code)
            except BrokerError:
                raise
            except (urllib.error.URLError, OSError, ValueError) as e:
                last = BrokerError("NETWORK", f"เรียก Broker ไม่ได้: {e}")
            if attempt < self.retries - 1:
                time.sleep(self.backoff * (2 ** attempt))
        raise last  # type: ignore[misc]

    def call_or_event(self, action: str, args: dict, key: str) -> dict:
        """คำขอที่เปลี่ยนข้อมูล: Broker ล่ม (เครือข่าย/BUSY) → เขียนไฟล์เหตุการณ์ใน _System/events/ แล้วทำงานต่อ"""
        try:
            return self.call(action, args, key)
        except BrokerError as e:
            if e.code not in ("NETWORK", "BUSY", "INTERNAL") or action not in self.OUTBOX or not self.events_dir:
                raise
            path = self.write_event(action, args, key)
            return {"ok": True, "outbox": path, "data": None}

    def write_event(self, action: str, args: dict, key: str) -> str:
        """ชื่อไม่ซ้ำ: เวลา UTC (ไมโครวินาที) + actor + key + สุ่ม 8 ตัว (Broker นำเข้าตามลำดับชื่อไฟล์)"""
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", key)[:60]
        name = f"{ts}_{self.actor}_{slug}_{uuid.uuid4().hex[:8]}.json"
        data = json.dumps({"actor": self.actor, "action": action, "key": key, "args": args}, ensure_ascii=False, indent=1)
        self.outbox_count += 1
        return write_atomic(os.path.join(self.events_dir, name), data.encode("utf-8"))
