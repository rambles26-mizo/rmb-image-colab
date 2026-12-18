"""สถิติงานสะสมข้ามเซสชัน: WORK_DIR/studio_stats.json (เก็บล่าสุด 2,000 ภาพ)

ใช้ประเมินเวลาก่อนกด GENERATE (วินาทีต่อ MP ต่อภาพ ค่ามัธยฐาน 20 ภาพล่าสุดของแต่ละ preset)
และกราฟบน Dashboard
"""
from __future__ import annotations

import json
import os
import threading
import time

MAX_RECORDS = 2000


class Stats:
    def __init__(self, work_dir: str):
        self.path = os.path.join(work_dir, "studio_stats.json")
        self._lock = threading.Lock()
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.records: list[dict] = json.load(fh).get("images", [])[-MAX_RECORDS:]
        except (OSError, ValueError):
            self.records = []

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "images": self.records}, fh, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def record(self, job: dict) -> None:
        req = job.get("request", {})
        new = []
        for v in job.get("variants", []):
            if v.get("status") not in ("done", "error"):
                continue
            size = v.get("size") or [0, 0]
            new.append({"job": job["id"], "i": v["i"], "preset": req.get("preset"), "mode": req.get("mode"),
                        "status": v["status"], "render_s": v.get("render_s"), "mp": round(size[0] * size[1] / 1048576, 3),
                        "refs": 1 + len(req.get("refs") or []) if req.get("mode") == "edit" else 0,
                        "magic": bool(req.get("magic")), "file": v.get("file"), "at": round(time.time())})
        if not new:
            return
        with self._lock:
            self.records = (self.records + new)[-MAX_RECORDS:]
            self._save()

    def timing(self) -> dict[str, dict]:
        acc: dict[str, list[float]] = {}
        for r in self.records:
            if r["status"] == "done" and r.get("mp") and r.get("render_s"):
                acc.setdefault(r["preset"], []).append(r["render_s"] / r["mp"])
        out = {}
        for k, v in acc.items():
            v = sorted(v[-20:])
            out[k] = {"n": len(v), "s_per_mp": round(v[len(v) // 2], 2)}
        return out

    def summary(self) -> dict:
        done = [r for r in self.records if r["status"] == "done"]
        by_mode: dict[str, dict] = {}
        for r in done:
            m = by_mode.setdefault(r["mode"] or "?", {"mode": r["mode"], "images": 0, "render_s": 0.0})
            m["images"] += 1
            m["render_s"] += r.get("render_s") or 0
        for m in by_mode.values():
            m["avg_s"] = round(m["render_s"] / m["images"], 1) if m["images"] else 0
            m["render_s"] = round(m["render_s"], 1)
        return {"images": len(done), "errors": len(self.records) - len(done), "by_mode": list(by_mode.values()),
                "since": self.records[0]["at"] if self.records else None}

    def by_file(self) -> dict[str, dict]:
        return {r["file"]: r for r in self.records if r.get("file")}
