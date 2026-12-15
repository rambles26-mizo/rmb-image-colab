"""AutoFlow worker of rmb-image-colab: generates the missing reference images of a project with Ideogram 4.6.

Loop (runs inside the Studio process, switched on/off from the web page):
    register_worker → claim gen_references → for each ref_id:
        patch references[] status generating → Ideogram 4.6 → write 03_References/<Box>/<ref_id>.png (.part → rename)
        → patch status ready (source ideogram_4.6, tag, attempts, ideogram {prompt_en, seed, job_id, finished_at})
    → job_done {done_ref_ids}. Heartbeat every 60 s keeps the job lease.

Character  : full body + close-up face on a plain gray background, even light, Magic Prompt off
Object     : one object on the same gray background
Location   : the project's aspect ratio (16:9 or 9:16), empty set
Edit       : a Character/Object that already has an image on Drive and gets a new prompt from Gate 2 "regen <text>"
             is edited from that image (Ideogram 4.6 with images=[approved image]) instead of being drawn from scratch.

All state goes through the State Broker over HTTPS (signed with RMB_BROKER_SECRET); when the Broker cannot be reached
patch/job_done are written as unique event files in /RMB_AutoFlow/_System/events/. drive.mount is used only for images.

Environment: RMB_BROKER_URL, RMB_BROKER_TOKEN (= TOKEN_COLAB_IMAGE), RMB_BROKER_SECRET, IDEOGRAM_API_KEY,
             RMB_AUTOFLOW_ROOT (default /content/drive/MyDrive/RMB_AutoFlow), RMB_AUTOFLOW=1 to start switched on.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import socket
import time
import uuid

from autoflow_broker import BrokerClient, BrokerError, ikey, now_iso, write_atomic
from ideogram import (MODEL_TAG, Ideogram, IdeogramError, build_ref_prompt, edit_prompt, magic_for, seed_for,
                      size_for)

VERSION = "1.0.0"
HEARTBEAT_S = 60
POLL_S = 20
TAGS = {"Character": "<Picture 1>", "Object": "<Picture 2>", "Location": "<Picture 3>"}
EXTS = (".png", ".jpg", ".jpeg", ".webp")


class RefError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ImageWorker:
    def __init__(self, *, broker: BrokerClient | None = None, ideogram: Ideogram | None = None, root: str | None = None,
                 env: dict | None = None, sleep=asyncio.sleep, busy=None):
        e = dict(os.environ) if env is None else env
        self.root = root or e.get("RMB_AUTOFLOW_ROOT") or "/content/drive/MyDrive/RMB_AutoFlow"
        self.broker = broker or BrokerClient(e.get("RMB_BROKER_URL", ""), e.get("RMB_BROKER_TOKEN", ""),
                                             secret=e.get("RMB_BROKER_SECRET", ""), actor="colab_image",
                                             events_dir=os.path.join(self.root, "_System", "events"))
        self.ideogram = ideogram or Ideogram(e.get("IDEOGRAM_API_KEY", ""))
        self.heartbeat_s = float(e.get("RMB_AUTOFLOW_HEARTBEAT_S", HEARTBEAT_S))
        self.poll_s = float(e.get("RMB_AUTOFLOW_POLL_S", POLL_S))
        self.worker_id = e.get("RMB_AUTOFLOW_WORKER_ID") or f"colab-image-{socket.gethostname()[:12]}-{uuid.uuid4().hex[:4]}"
        self.enabled = e.get("RMB_AUTOFLOW", "0") == "1"
        self._sleep = sleep
        self._busy = busy or (lambda: False)          # Manual page busy → status manual, no claim
        self.task: asyncio.Task | None = None
        self.hb_task: asyncio.Task | None = None
        self.state = "off"
        self.registered = False
        self.lease_lost = False
        self.current = {"job_id": None, "project_id": None, "ref_id": None}
        self.log: list[str] = []
        self.stats = {"refs_done": 0, "refs_failed": 0, "refs_edited": 0, "jobs": 0}

    # ------------------------------------------------------------------ control
    def status(self) -> dict:
        return {"version": VERSION, "enabled": self.enabled, "state": self.state, "worker_id": self.worker_id,
                "configured": self.broker.enabled, "ideogram": self.ideogram.enabled, "root": self.root,
                "root_exists": os.path.isdir(self.root), "current": dict(self.current), "stats": dict(self.stats),
                "outbox": self.broker.outbox_count, "log": self.log[-40:]}

    def start(self):
        if self.task and not self.task.done():
            return
        self.enabled = True
        self.task = asyncio.create_task(self.run())

    async def stop(self):
        self.enabled = False
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
        self.state = "off"

    def _log(self, msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self.log = (self.log + [line])[-300:]
        print(f"[autoflow] {msg}", flush=True)

    async def _b(self, action: str, args: dict, key: str | None = None, outbox: bool = False) -> dict:
        fn = self.broker.call_or_event if outbox else self.broker.call
        return await asyncio.to_thread(fn, action, args, key)

    # ------------------------------------------------------------------ loop
    async def run(self):
        if not self.broker.enabled:
            self.state = "not_configured"
            self._log("ยังไม่ได้ตั้ง RMB_BROKER_URL / RMB_BROKER_TOKEN ใน Colab Secrets")
            return
        if not self.ideogram.enabled:
            self.state = "not_configured"
            self._log("ยังไม่ได้ตั้ง IDEOGRAM_API_KEY ใน Colab Secrets")
            return
        self.state = "starting"
        try:
            while self.enabled:
                try:
                    if not self.registered:
                        await self._register()
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except BrokerError as e:
                    self._log(f"⚠️ Broker: {e}")
                    if e.code == "NOT_REGISTERED":
                        self.registered = False
                except Exception as e:  # noqa: BLE001 the worker must not die
                    self._log(f"⚠️ {type(e).__name__}: {e}")
                await self._sleep(self.poll_s)
        finally:
            if self.hb_task:
                self.hb_task.cancel()
            self.state = "off"

    async def _register(self):
        await self._b("register_worker", {"worker": {
            "worker_id": self.worker_id, "kind": "colab_image", "gpu": "none (Ideogram API)", "boot_id": uuid.uuid4().hex,
            "cu_rate_per_hr": 0, "accepts": ["gen_references"], "status": "manual" if self._busy() else "idle"}},
            ikey("reg", self.worker_id, uuid.uuid4().hex[:8]))
        self.registered = True
        self._log(f"ลงทะเบียน {self.worker_id} กับ Broker แล้ว")

    async def tick(self) -> str:
        if self._busy():
            self.state = "manual"
            await self._b("heartbeat", {"worker_id": self.worker_id, "status": "manual"})
            return "manual"
        r = await self._b("claim", {"worker_id": self.worker_id, "accepts": ["gen_references"]})
        job = (r.get("data") or {}).get("job")
        if not job:
            self.state = "idle"
            await self._b("heartbeat", {"worker_id": self.worker_id, "status": "idle"})
            return "idle"
        self.state = "busy"
        self.stats["jobs"] += 1
        self._log(f"รับงาน {job['job_id']} {job['project_id']} ภาพ {', '.join(job['targets']['ref_ids'])}")
        await self.process_job(job)
        return "job"

    async def _heartbeat_loop(self):
        while True:
            await self._sleep(self.heartbeat_s)
            c = self.current
            try:
                r = await self._b("heartbeat", {"worker_id": self.worker_id, "status": "busy", "job_id": c["job_id"],
                                                "project_id": None, "shot_id": None})
                if (r.get("data") or {}).get("lease_lost"):
                    self.lease_lost = True
                    self._log(f"⚠️ lease ของ {c['job_id']} หลุด จะหยุดหลังภาพนี้")
            except Exception as e:  # noqa: BLE001
                self._log(f"⚠️ heartbeat ไม่ผ่าน: {e}")

    # ------------------------------------------------------------------ job
    def pdir(self, pid: str) -> str:
        return os.path.join(self.root, "Projects", pid)

    def _storyboard_refs(self, pid: str) -> dict:
        try:
            with open(os.path.join(self.pdir(pid), "02_Storyboard", "storyboard.json"), encoding="utf-8") as fh:
                sb = json.load(fh)
        except (OSError, ValueError):
            return {}
        return {r["ref_id"]: r for r in sb.get("references") or [] if r.get("ref_id")}

    async def process_job(self, job: dict):
        pid = job["project_id"]
        self.current = {"job_id": job["job_id"], "project_id": pid, "ref_id": None}
        self.lease_lost = False
        self.hb_task = asyncio.create_task(self._heartbeat_loop())
        t0 = time.time()
        done, failed, err = [], [], None
        try:
            sb_refs = await asyncio.to_thread(self._storyboard_refs, pid)
            aspect = (job.get("params") or {}).get("aspect")
            new_seed = bool((job.get("params") or {}).get("new_seed"))
            for rid in job["targets"]["ref_ids"]:
                if self.lease_lost or not self.enabled:
                    break
                self.current["ref_id"] = rid
                ok = await self.gen_ref(job, pid, rid, sb_refs.get(rid) or {}, aspect, new_seed)
                if ok is None:
                    continue
                (done if ok else failed).append(rid)
        except BrokerError as e:
            err = {"code": "LEASE_LOST" if e.code == "LEASE_LOST" else "API_ERROR", "message": str(e)[:1000]}
        except Exception as e:  # noqa: BLE001
            err = {"code": "UNKNOWN", "message": f"{type(e).__name__}: {e}"[:1000]}
        finally:
            self.hb_task.cancel()
            self.hb_task = None
        if failed and not err:
            err = {"code": "API_ERROR", "message": f"เจนภาพไม่สำเร็จ: {', '.join(failed)}"}
        if self.lease_lost and not err:
            self._log(f"งาน {job['job_id']} ถูกคืนเข้าคิวแล้ว ไม่ส่ง job_done")
        else:
            result = {"finished_at": now_iso(), "done_shot_ids": [], "failed_shot_ids": [], "done_ref_ids": done,
                      "seconds": round(time.time() - t0, 1), "est_cu": 0}
            args = {"worker_id": self.worker_id, "job_id": job["job_id"], "result": result}
            if err:
                args["error"] = err
            try:
                await self._b("job_done", args, ikey(job["job_id"], "done"), outbox=True)
            except BrokerError as e:
                self._log(f"⚠️ job_done ไม่ผ่าน: {e}")
            self._log(f"จบงาน {job['job_id']}: สำเร็จ {len(done)} ล้ม {len(failed)}")
        self.current = {"job_id": None, "project_id": None, "ref_id": None}

    async def _patch_ref(self, pid: str, rid: str, change, key: str) -> dict:
        """Read-modify-write of references[] guarded by expected_rev (retry on CONFLICT)."""
        for i in range(5):
            m = (await self._b("get_manifest", {"project_id": pid}))["data"]
            refs = copy.deepcopy(m.get("references") or [])
            r = next((x for x in refs if x["ref_id"] == rid), None)
            if r is None:
                raise RefError("BAD_INPUT", f"manifest ไม่มีภาพอ้างอิง {rid}")
            change(r)
            r["updated_at"] = now_iso()
            try:
                await self._b("patch", {"project_id": pid, "ops": [{"path": "references", "value": refs}],
                                        "expected_rev": m["rev"]}, ikey(key, m["rev"]), outbox=True)
                return r
            except BrokerError as e:
                if e.code != "CONFLICT" or i == 4:
                    raise
                await self._sleep(0.5 * (i + 1))
        return {}

    def _keep_previous(self, pid: str, box: str, rid: str, prev_attempt: int) -> str | None:
        """ก่อนเขียนทับภาพอ้างอิงเดิม คัดลอกเก็บไว้ที่ 03_References/<Box>/_history/{rid}_v{N}{ext}
        (เจนใหม่แล้วไม่ชอบ ยังหยิบภาพเก่ากลับมาได้ ไม่หายเหมือนเดิม)"""
        for ext in EXTS:
            cur = os.path.join(self.pdir(pid), f"03_References/{box}/{rid}{ext}")
            if os.path.exists(cur):
                with open(cur, "rb") as fh:
                    data = fh.read()
                hist = os.path.join(self.pdir(pid), f"03_References/{box}/_history/{rid}_v{max(0, prev_attempt)}{ext}")
                if not os.path.exists(hist):
                    write_atomic(hist, data)
                return hist
        return None

    async def gen_ref(self, job, pid, rid, sbr: dict, aspect, new_seed) -> bool | None:
        m = (await self._b("get_manifest", {"project_id": pid}))["data"]
        r = next((x for x in m.get("references") or [] if x["ref_id"] == rid), None)
        if r is None:
            self._log(f"{rid}: ไม่มีใน manifest ข้าม")
            return None
        if r["status"] == "ready" and r.get("source") != "user" and (r.get("ideogram") or {}).get("job_id") == job["job_id"]:
            return True                                    # resumed after a restart: already done in this job
        box = r["box"]
        aspect = aspect or (m.get("settings") or {}).get("aspect") or "16:9"
        attempt = int(r.get("attempts") or 0) + 1
        ide = r.get("ideogram") or {}
        base = sbr.get("ideogram_prompt_en") or ""
        override = ide.get("prompt_en") if ide.get("prompt_en") and ide.get("prompt_en") != base else None
        old = os.path.join(self.pdir(pid), r["path"]) if r.get("path") else None
        edit = bool(override and old and os.path.exists(old) and box in ("Character", "Object"))
        seed = seed_for(rid, attempt if new_seed or attempt > 1 else 1, ide.get("seed"))
        await self._patch_ref(pid, rid, lambda x: x.update(status="generating"), f"{job['job_id']}:{rid}:gen:{attempt}")
        try:
            if edit:
                prompt = edit_prompt(override, box)
                with open(old, "rb") as fh:
                    src = fh.read()
                self._log(f"{rid}: แก้จากภาพเดิม ({r['path']}) ด้วย Ideogram 4.6 Edit")
                out = await self.ideogram.generate(prompt, size="source", magic_prompt="off", seed=seed,
                                                   images=[(os.path.basename(old), src)])
                self.stats["refs_edited"] += 1
            else:
                prompt = build_ref_prompt(box, override or base, sbr.get("description_th"))
                size = size_for(box, aspect)
                self._log(f"{rid}: เจน {box} {size} (Magic Prompt {magic_for(box)}) seed {seed}")
                out = await self.ideogram.generate(prompt, size=size, magic_prompt=magic_for(box), seed=seed)
            rel = f"03_References/{box}/{rid}{out['ext']}"
            dst = os.path.join(self.pdir(pid), rel)
            await asyncio.to_thread(self._keep_previous, pid, box, rid, attempt - 1)
            await asyncio.to_thread(write_atomic, dst, out["bytes"])
            for ext in EXTS:                               # one file per ref_id: drop an older copy with another extension
                other = os.path.join(self.pdir(pid), f"03_References/{box}/{rid}{ext}")
                if ext != out["ext"] and os.path.exists(other):
                    os.remove(other)
            fin = now_iso()
            used_seed = out.get("seed") or seed

            def ready(x):
                x.update(status="ready", path=rel, source=MODEL_TAG, tag=TAGS[box], attempts=min(10, attempt),
                         ideogram={"prompt_en": (override or base or prompt)[:2000], "seed": int(used_seed),
                                   "job_id": job["job_id"], "finished_at": fin})
            await self._patch_ref(pid, rid, ready, f"{job['job_id']}:{rid}:ready:{attempt}")
            self.stats["refs_done"] += 1
            self._log(f"{rid}: ✅ {rel}")
            return True
        except (IdeogramError, RefError, OSError) as e:
            code = getattr(e, "code", "IO")
            self.stats["refs_failed"] += 1
            self._log(f"{rid}: ❌ {code} {e}")

            def back(x):
                x.update(status="missing", attempts=min(10, attempt))
            try:
                await self._patch_ref(pid, rid, back, f"{job['job_id']}:{rid}:fail:{attempt}")
            except BrokerError as be:
                self._log(f"{rid}: ⚠️ แจ้งผลล้มไม่ผ่าน {be}")
            return False
