"""บัญชี Compute Units (CU) กลางของ Google Colab บน Google Drive

ไฟล์เดียวใช้ร่วมกันหลายโปรเจกต์ (เช่น RMB Video Studio = "ComfyUI" และ Ace Music Flash = "Ace Music Flash")
ค่าเริ่มต้น: /content/drive/MyDrive/ComfyUI/colab_cu_ledger.json (เปลี่ยนได้ด้วย env RMB_CU_LEDGER)

โมดูลนี้ใช้แค่ไลบรารีมาตรฐานของ Python คัดลอกไปใช้ในโปรเจกต์อื่นได้ทั้งไฟล์:

    from cu_ledger import CULedger
    led = CULedger(project="Ace Music Flash")
    led.start()                      # หักยอดทุก 60 วินาทีในเธรดพื้นหลัง
    led.summary()                    # ยอดคงเหลือ, สถิติรายวัน, runway ฯลฯ

การหักยอด
- อิงเวลาเปิดเครื่องจริงของ VM (boot time) จึงนับเวลาตั้งแต่ Colab เปิด runtime แม้ Studio เพิ่งเริ่มทีหลัง
  และรีสตาร์ท Studio กี่ครั้งก็ไม่นับซ้ำ (ใช้ boot_id ของเครื่องเป็นรหัสเซสชัน)
- ถ้าสองโปรเจกต์รันบน VM เดียวกัน จะหักครั้งเดียว (ผูกกับ boot_id ไม่ใช่โปรเจกต์)
- เรต CU/ชม. ตามรุ่น GPU จาก nvidia-smi: T4 1.2, L4 1.8, A100 6.0 (แก้ได้ใน "rates" ของไฟล์บัญชี)
- เขียนไฟล์แบบ atomic (เขียนไฟล์ชั่วคราวแล้ว os.replace) และล็อกด้วยไฟล์ .lock กันสองโปรเจกต์เขียนชนกัน
- ยอดเป็นการประมาณ Colab ไม่มี API บอกยอดจริง ปรับให้ตรงกับหน้า Colab → Resources ได้ด้วย set_balance()
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None

DEFAULT_PATH = "/content/drive/MyDrive/ComfyUI/colab_cu_ledger.json"
DEFAULT_BALANCE = 387.08
DEFAULT_RATES = {"T4": 1.2, "L4": 1.8, "A100": 6.0, "CPU": 0.08, "default": 1.8}
TICK_S = 60
MAX_EVENTS = 300
MAX_SESSIONS = 60
KEEP_DAYS = 120
MAX_BACKFILL_S = 6 * 3600


def _boot() -> tuple[str, float]:
    """(boot_id, เวลาเปิดเครื่อง epoch) ของ VM นี้"""
    try:
        with open("/proc/sys/kernel/random/boot_id") as fh:
            bid = fh.read().strip()
    except OSError:
        bid = f"pid{os.getpid()}"
    try:
        with open("/proc/uptime") as fh:
            booted = time.time() - float(fh.read().split()[0])
    except OSError:
        booted = time.time()
    # กันกรณี /proc/uptime เป็นของเครื่องแม่ (นับย้อนหลังเกินจริง): ใช้เวลาที่ Colab สร้าง /content/sample_data
    # ถ้ามี และย้อนหลังไม่เกิน 6 ชม. ในการหักครั้งแรก
    try:
        booted = max(booted, os.stat("/content/sample_data").st_ctime)
    except OSError:
        pass
    return bid, max(booted, time.time() - MAX_BACKFILL_S)


def detect_gpu() -> str | None:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10)
        name = out.stdout.strip().splitlines()[0].strip() if out.returncode == 0 and out.stdout.strip() else None
        return name or None
    except Exception:
        return None


def gpu_key(name: str | None) -> str:
    n = (name or "").upper()
    if not n:
        return "CPU"
    for k in ("A100", "H100", "L4", "T4", "V100", "G4"):
        if k in n:
            return k
    return "default"


class CULedger:
    def __init__(self, project: str = "ComfyUI", path: str | None = None, tz: str | None = None,
                 gpu_name: str | None = None):
        self.project = project
        self.path = path or os.environ.get("RMB_CU_LEDGER") or DEFAULT_PATH
        self.tz = None
        if ZoneInfo:
            try:
                self.tz = ZoneInfo(tz or os.environ.get("RMB_TZ") or "Asia/Bangkok")
            except Exception:
                self.tz = None
        self.boot_id, self.booted_at = _boot()
        self._gpu_name = gpu_name
        self._gpu_checked = gpu_name is not None
        self._lock = threading.Lock()
        self._cache: dict | None = None
        self.last_error: str | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------ file I/O
    def _new(self) -> dict:
        now = time.time()
        return {"version": 1, "balance": DEFAULT_BALANCE, "updated_at": now, "rates": dict(DEFAULT_RATES),
                "projects": {}, "daily": {}, "sessions": {},
                "events": [{"t": now, "type": "init", "value": DEFAULT_BALANCE, "project": self.project}]}

    def _read(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict) or "balance" not in data:
                raise ValueError("bad ledger")
        except FileNotFoundError:
            data = self._new()
        except (OSError, ValueError):
            # ไฟล์เสีย: เก็บสำเนาไว้แล้วเริ่มใหม่ (ไม่ทับข้อมูลเดิมทิ้ง)
            try:
                os.replace(self.path, self.path + f".broken-{int(time.time())}")
            except OSError:
                pass
            data = self._new()
        for k, v in (("rates", dict(DEFAULT_RATES)), ("projects", {}), ("daily", {}), ("sessions", {}), ("events", [])):
            data.setdefault(k, v)
        for k, v in DEFAULT_RATES.items():
            data["rates"].setdefault(k, v)
        return data

    def _write(self, data: dict) -> None:
        tmp = f"{self.path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def _locked(self, fn):
        """อ่าน-แก้-เขียนภายใต้ไฟล์ล็อก (ข้ามโปรเซส/ข้ามโปรเจกต์) ล็อกค้างเกิน 20 วิถือว่าตาย"""
        lock = self.path + ".lock"
        if not os.path.isdir(os.path.dirname(self.path)):
            raise FileNotFoundError(f"ยังไม่พบโฟลเดอร์ {os.path.dirname(self.path)} (Google Drive ยังไม่ mount?)")
        with self._lock:
            t0 = time.time()
            fd = None
            while fd is None:
                try:
                    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.write(fd, f"{self.project} {os.getpid()}".encode())
                except FileExistsError:
                    try:
                        if time.time() - os.path.getmtime(lock) > 20:
                            os.remove(lock)
                            continue
                    except OSError:
                        continue
                    if time.time() - t0 > 15:
                        raise TimeoutError("ไฟล์บัญชี CU ถูกล็อกนานเกินไป")
                    time.sleep(0.2)
            try:
                data = self._read()
                result = fn(data)
                self._write(data)
                self._cache = data
                return result
            finally:
                os.close(fd)
                try:
                    os.remove(lock)
                except OSError:
                    pass

    # ------------------------------------------------------------ helpers
    def _today(self, t: float | None = None) -> str:
        dt = datetime.fromtimestamp(t or time.time(), self.tz) if self.tz else datetime.fromtimestamp(t or time.time())
        return dt.strftime("%Y-%m-%d")

    @property
    def gpu_name(self) -> str | None:
        if not self._gpu_checked:
            self._gpu_name = detect_gpu()
            self._gpu_checked = True
        return self._gpu_name

    def rate(self, data: dict | None = None) -> float:
        rates = (data or self._cache or {}).get("rates") or DEFAULT_RATES
        return float(rates.get(gpu_key(self.gpu_name), rates.get("default", 1.8)))

    def _event(self, data, kind, value, note=""):
        data["events"].append({"t": round(time.time(), 1), "type": kind, "value": round(value, 4),
                               "project": self.project, "note": note})
        data["events"] = data["events"][-MAX_EVENTS:]

    def _split_daily(self, data, start: float, end: float, cu: float):
        """แบ่งยอดที่หักลงรายวันตามเวลาจริง (กรณีช่วงเวลาข้ามเที่ยงคืน)"""
        if end <= start:
            return
        t = start
        while t < end:
            day = self._today(t)
            dt = datetime.fromtimestamp(t, self.tz) if self.tz else datetime.fromtimestamp(t)
            nxt = (dt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()
            seg_end = min(end, nxt)
            part = cu * (seg_end - t) / (end - start)
            d = data["daily"].setdefault(day, {})
            d[self.project] = round(d.get(self.project, 0) + part, 5)
            t = seg_end
        keep = sorted(data["daily"])[-KEEP_DAYS:]
        data["daily"] = {k: data["daily"][k] for k in keep}

    # ------------------------------------------------------------ public API
    def tick(self, now: float | None = None) -> float:
        """หักยอดตามเวลาที่ผ่านไปของ VM นี้ คืนค่า CU ที่หักในรอบนี้"""
        now = now or time.time()
        gpu = self.gpu_name

        def fn(data):
            rate = self.rate(data)
            s = data["sessions"].get(self.boot_id)
            if not s:
                s = data["sessions"][self.boot_id] = {"project": self.project, "gpu": gpu, "gpu_key": gpu_key(gpu),
                                                      "started_at": round(self.booted_at, 1),
                                                      "last_tick": round(self.booted_at, 1), "cu": 0.0}
            last = float(s.get("last_tick") or self.booted_at)
            elapsed = max(0.0, now - last)
            cu = rate * elapsed / 3600
            s.update(last_tick=round(now, 1), gpu=gpu, gpu_key=gpu_key(gpu), rate=rate,
                     cu=round(float(s.get("cu", 0)) + cu, 5))
            s.setdefault("projects", [])
            if self.project not in s["projects"]:
                s["projects"].append(self.project)
            data["balance"] = round(float(data["balance"]) - cu, 5)
            data["updated_at"] = round(now, 1)
            p = data["projects"].setdefault(self.project, {"total_cu": 0.0, "hours": 0.0})
            p.update(total_cu=round(p.get("total_cu", 0) + cu, 5), hours=round(p.get("hours", 0) + elapsed / 3600, 4),
                     last_seen=round(now, 1), gpu=gpu, rate=rate)
            self._split_daily(data, last, now, cu)
            if len(data["sessions"]) > MAX_SESSIONS:
                for k in sorted(data["sessions"], key=lambda k: data["sessions"][k].get("last_tick", 0))[:-MAX_SESSIONS]:
                    data["sessions"].pop(k, None)
            return cu
        try:
            res = self._locked(fn)
            self.last_error = None
            return res
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
            return 0.0

    def set_balance(self, value: float) -> dict:
        value = float(value)
        if not 0 <= value <= 100000:
            raise ValueError("ยอด CU ต้องอยู่ระหว่าง 0 ถึง 100000")

        def fn(data):
            self._event(data, "set", value, f"จาก {data['balance']:.2f}")
            data["balance"] = round(value, 5)
            data["updated_at"] = round(time.time(), 1)
        self._locked(fn)
        return self.summary()

    def add(self, amount: float) -> dict:
        amount = float(amount)
        if not -10000 <= amount <= 10000 or amount == 0:
            raise ValueError("จำนวน CU ไม่ถูกต้อง")

        def fn(data):
            self._event(data, "topup" if amount > 0 else "adjust", amount)
            data["balance"] = round(float(data["balance"]) + amount, 5)
            data["updated_at"] = round(time.time(), 1)
        self._locked(fn)
        return self.summary()

    def data(self) -> dict:
        if self._cache is None:
            try:
                self._cache = self._read()
            except Exception:
                self._cache = self._new()
        return self._cache

    def refresh(self) -> dict:
        try:
            self._cache = self._read()
        except Exception:
            pass
        return self.data()

    def summary(self, days: int = 7) -> dict:
        d = self.data()
        now = time.time()
        rates = d.get("rates", DEFAULT_RATES)
        bal = float(d.get("balance", 0))
        # ยอดสดระหว่างรอบหัก (ให้หน้าเว็บนับถอยหลังได้ลื่น)
        sess = d.get("sessions", {}).get(self.boot_id, {})
        rate = self.rate(d)
        pending = rate * max(0.0, now - float(sess.get("last_tick") or now)) / 3600 if sess else 0.0
        today = datetime.fromtimestamp(now, self.tz) if self.tz else datetime.fromtimestamp(now)
        day_keys = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days - 1, -1, -1)]
        projects = {}
        for name, p in d.get("projects", {}).items():
            projects[name] = {"total_cu": round(p.get("total_cu", 0), 3), "hours": round(p.get("hours", 0), 2),
                              "last_seen": p.get("last_seen"), "gpu": p.get("gpu"),
                              "active": bool(p.get("last_seen") and now - p["last_seen"] < 3 * TICK_S)}
        return {
            "path": self.path, "project": self.project, "balance": round(bal - pending, 4),
            "balance_saved": round(bal, 4), "updated_at": d.get("updated_at"), "rates": rates,
            "gpu": self.gpu_name, "gpu_key": gpu_key(self.gpu_name), "rate": rate,
            "session": {"id": self.boot_id[:8], "started_at": sess.get("started_at", self.booted_at),
                        "cu": round(float(sess.get("cu", 0)) + pending, 4),
                        "hours": round((now - float(sess.get("started_at", self.booted_at))) / 3600, 3)},
            "runway_h": {k: round(max(0.0, bal - pending) / float(rates[k]), 1) for k in ("L4", "T4", "A100") if rates.get(k)},
            "projects": projects,
            "daily": [{"date": k, **{p: round(v, 4) for p, v in d.get("daily", {}).get(k, {}).items()}} for k in day_keys],
            "events": d.get("events", [])[-10:], "error": self.last_error,
        }

    # ------------------------------------------------------------ background loop
    def start(self, interval: float = TICK_S):
        def loop():
            self.tick()
            while not self._stop.wait(interval):
                self.tick()
        threading.Thread(target=loop, daemon=True, name="cu-ledger").start()

    def stop(self):
        self._stop.set()
