"""คิวงานของ Image Studio: Generate, Precise Edit, A/B Batch และ Edit chain (แก้ทีละข้อ)

- งานหนึ่ง (job) มีหลาย variant: A/B Batch = prompt เดียว seed ต่างกัน, Edit chain = หลายคำสั่งต่อกัน
- ทุก variant ส่ง prompt เดียวกันทุกอย่างยกเว้น seed ComfyUI จึงใช้ผลของ Text Encoder / Magic Prompt
  ที่แคชไว้ ไม่โหลด Qwen3-VL กลับเข้า VRAM ทุกภาพ (Magic Prompt ใช้ magic_seed แยกจาก seed ภาพ)
- ทุกภาพบันทึกลง Drive ทันทีพร้อมไฟล์ .json ข้างกัน (prompt, caption, seed, refs, snapback) ให้ปุ่ม Reuse ดึงกลับ
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import shutil
import time
import uuid

import notify
import workflow_builder as wb
from registry import label

MAX_JOBS = 200


class Cancelled(Exception):
    pass


def clamp(v, lo, hi, default):
    try:
        v = type(default)(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


class JobManager:
    def __init__(self, ctx):
        self.ctx = ctx
        self.jobs: dict[str, dict] = {}
        self.order: list[str] = []
        self.queue: asyncio.Queue = asyncio.Queue()
        self.current: str | None = None
        self._cancel: set[str] = set()
        self.history_path = os.path.join(ctx.work_dir, "history.json")
        self._load_history()

    # ------------------------------------------------------------ history (Drive)
    def _load_history(self):
        try:
            with open(self.history_path, encoding="utf-8") as fh:
                for j in json.load(fh).get("jobs", [])[-MAX_JOBS:]:
                    if j.get("status") in ("queued", "running"):
                        j["status"], j["error"] = "error", "Studio รีสตาร์ทระหว่างทำงาน"
                    self.jobs[j["id"]] = j
                    self.order.append(j["id"])
        except (OSError, ValueError):
            pass

    def _save_history(self):
        try:
            keep = [self.public(j) for j in self.order[-MAX_JOBS:]]
            tmp = self.history_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "jobs": keep}, fh, ensure_ascii=False)
            os.replace(tmp, self.history_path)
        except OSError:
            pass

    # ------------------------------------------------------------ request → job
    def normalize(self, body: dict) -> dict:
        ctx = self.ctx
        reg = ctx.registry()
        key = body.get("preset") or ("ideogram46_edit" if body.get("mode") == "edit" else "ideogram46_t2i")
        p = ctx.preset(key)
        caps = p.get("capabilities") or {}
        hw = p.get("hw") or {}
        res = p.get("resolution") or {}
        mp_choices = [float(x) for x in res.get("megapixels", [1, 2, 4])]
        max_mp = float(hw.get("max_mp") or max(mp_choices))
        req = {
            "preset": key,
            "mode": p["mode"],
            "prompt": str(body.get("prompt") or "").strip(),
            "caption": (str(body.get("caption")).strip() or None) if body.get("caption") else None,
            "magic": bool(body.get("magic", (p.get("magic_prompt") or {}).get("default", False))),
            "magic_seed": clamp(body.get("magic_seed", 42), 0, 2**32 - 1, 42),
            "steps": clamp(body.get("steps", (p.get("sampling") or {}).get("steps", 12)), 1, 60, 12),
            "batch": clamp(body.get("batch", 1), 1, int(caps.get("batch_max", 4)), 1),
            "seed": body.get("seed"),
            "seed_mode": body.get("seed_mode") if body.get("seed_mode") in ("fixed", "increment", "random") else "increment",
        }
        if req["seed"] in (None, "", -1, "-1"):
            req["seed"] = random.randint(0, 2**31 - 1)
        req["seed"] = clamp(req["seed"], 0, 2**53, 0)
        if p["mode"] == "generate":
            aspects = res.get("aspects") or []
            req["aspect"] = body.get("aspect") if body.get("aspect") in aspects else res.get("default_aspect")
            req["megapixels"] = min(max_mp, clamp(body.get("megapixels", hw.get("default_mp", res.get("default_mp", 2))),
                                                  0.25, 4.0, 2.0))
            req["chain"] = []
        else:
            refs_cap = caps.get("refs") or {}
            max_refs = int(hw.get("max_refs") or refs_cap.get("max", 5))
            src = body.get("source")
            if not src or not ctx.input_exists(src):
                raise ValueError("ยังไม่ได้เลือกภาพต้นฉบับ (image 1)")
            refs = [r for r in (body.get("refs") or []) if r and ctx.input_exists(r)]
            req["source"] = src
            req["refs"] = refs[: max(0, max_refs - 1)]
            sb = body.get("snapback") or {}
            dflt = caps.get("snapback") or {}
            req["snapback"] = {
                "enabled": bool(sb.get("enabled", dflt.get("default", True))),
                "change_threshold": clamp(sb.get("change_threshold", dflt.get("change_threshold", 15)), 0.0, 255.0, 15.0),
                "blur": clamp(sb.get("blur", dflt.get("blur", 8)), 0.0, 64.0, 8.0),
                "feather": clamp(sb.get("feather", dflt.get("feather", 60)), 0.0, 512.0, 60.0),
                "shade_match": bool(sb.get("shade_match", dflt.get("shade_match", True))),
            }
            chain = [str(s).strip() for s in (body.get("chain") or []) if str(s).strip()]
            req["chain"] = chain[:12]
            if req["chain"]:
                req["batch"] = 1
        if not req["prompt"] and not req["caption"] and not req.get("chain"):
            raise ValueError("ยังไม่ได้พิมพ์ prompt")
        req["label"] = label(p.get("label"), "en")
        _ = reg
        return req

    def create(self, body: dict) -> dict:
        req = self.normalize(body)
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        if req.get("chain"):
            variants = [{"i": i, "prompt": text, "seed": req["seed"]} for i, text in enumerate(req["chain"])]
        else:
            variants = []
            for i in range(req["batch"]):
                seed = req["seed"] if req["seed_mode"] == "fixed" else (
                    req["seed"] + i if req["seed_mode"] == "increment" else random.randint(0, 2**31 - 1))
                variants.append({"i": i, "prompt": req["prompt"], "seed": seed})
        for v in variants:
            v.update(status="queued", file=None, caption=None, error=None, render_s=None, size=None)
        job = {"id": jid, "status": "queued", "request": req, "variants": variants, "mode": req["mode"],
               "created_at": time.time(), "started_at": None, "finished_at": None, "error": None,
               "progress": {"variant": 0, "step": 0, "steps": 0, "node": None}}
        self.jobs[jid] = job
        self.order.append(jid)
        if len(self.order) > MAX_JOBS:
            old = self.order.pop(0)
            self.jobs.pop(old, None)
        self.queue.put_nowait(jid)
        self.ctx.log_studio(f"queued {jid}: {req['mode']} ×{len(variants)} seed {req['seed']}")
        return self.public(jid)

    def public(self, jid) -> dict:
        j = self.jobs[jid] if isinstance(jid, str) else jid
        return {k: v for k, v in j.items() if not k.startswith("_")}

    def list(self, limit: int = 40) -> list[dict]:
        return [self.public(j) for j in reversed(self.order[-limit:])]

    def cancel(self, jid: str) -> bool:
        j = self.jobs.get(jid)
        if not j or j["status"] not in ("queued", "running"):
            return False
        self._cancel.add(jid)
        if j["status"] == "queued":
            j["status"] = "cancelled"
        return True

    # ------------------------------------------------------------ worker
    async def worker(self):
        while True:
            jid = await self.queue.get()
            job = self.jobs.get(jid)
            if not job or job["status"] == "cancelled":
                continue
            self.current = jid
            try:
                await self._run(job)
            except Cancelled:
                job["status"] = "cancelled"
            except Exception as e:  # noqa: BLE001
                job["status"], job["error"] = "error", str(e)[:1500]
                self.ctx.log_studio(f"error {jid}: {e}")
                notify.send("error", "RMB Image Studio: งานล้มเหลว", str(e)[:300])
            finally:
                job["finished_at"] = time.time()
                self.current = None
                self._cancel.discard(jid)
                self.ctx.stats.record(job)
                self._save_history()

    async def _run(self, job: dict):
        ctx, req = self.ctx, job["request"]
        p = ctx.preset(req["preset"])
        files = ctx.registry()["files"]
        wf_t = ctx.workflow(p["workflow"])
        job.update(status="running", started_at=time.time())
        source = req.get("source")
        day = time.strftime("%Y-%m-%d")
        for v in job["variants"]:
            if job["id"] in self._cancel:
                raise Cancelled()
            v["status"] = "running"
            job["progress"] = {"variant": v["i"], "step": 0, "steps": req["steps"], "node": None}
            vreq = dict(req, prompt=v["prompt"], seed=v["seed"],
                        prefix=f"{day}/{req['mode']}_{job['id']}_v{v['i'] + 1}")
            if req["mode"] == "edit":
                vreq["source"] = source
            if req.get("chain"):
                vreq["caption"] = None
            prompt = wb.build(wf_t, p, files, vreq)
            t0 = time.time()

            def on_event(ev, job=job):
                if ev.get("type") == "progress":
                    job["progress"].update(step=ev["value"], steps=ev["max"])
                elif ev.get("type") == "node":
                    job["progress"]["node"] = ev.get("title")

            pid = await ctx.comfy.submit(prompt)
            v["prompt_id"] = pid
            try:
                outputs = await ctx.comfy.wait(pid, on_event)
            except Exception as e:
                v.update(status="error", error=str(e)[:800])
                if job["id"] in self._cancel:
                    raise Cancelled() from None
                raise
            img, caption = _pick_outputs(prompt, outputs)
            if not img:
                v.update(status="error", error="ComfyUI ไม่คืนไฟล์ภาพ")
                raise RuntimeError("ComfyUI ไม่คืนไฟล์ภาพ")
            rel = "/".join(x for x in (img.get("subfolder"), img.get("filename")) if x)
            v.update(status="done", file=rel, caption=caption, render_s=round(time.time() - t0, 1),
                     size=ctx.image_size(rel))
            ctx.write_sidecar(rel, job, v)
            if req.get("chain"):
                # ผลของข้อนี้เป็น image 1 ของข้อถัดไป
                source = await asyncio.to_thread(ctx.output_to_input, rel, "chain")
        job["status"] = "done"
        n = sum(1 for v in job["variants"] if v["status"] == "done")
        notify.send("done", "RMB Image Studio: เสร็จแล้ว", f"{n} ภาพ · {req['label']}")


def _pick_outputs(prompt: dict, outputs: dict) -> tuple[dict | None, str | None]:
    img, caption = None, None
    for nid, out in (outputs or {}).items():
        t = wb.title(prompt.get(nid, {}))
        if out.get("images") and (t == "RMB:save" or img is None):
            cand = [i for i in out["images"] if i.get("type", "output") == "output"]
            if cand:
                img = cand[0]
        if t == "RMB:caption" and out.get("text"):
            caption = out["text"][0] if isinstance(out["text"], list) else str(out["text"])
    return img, caption


def copy_atomic(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part"
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
