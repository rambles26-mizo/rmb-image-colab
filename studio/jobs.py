"""คิวงานของ Image Studio: Generate, Precise Edit, A/B Batch และ Edit chain (แก้ทีละข้อ)

- งานหนึ่ง (job) มีหลาย variant: A/B Batch = prompt เดียว seed ต่างกัน, Edit chain = หลายคำสั่งต่อกัน
- ทุก variant ส่ง prompt เดียวกันทุกอย่างยกเว้น seed ComfyUI จึงใช้ผลของ Text Encoder / Magic Prompt
  ที่แคชไว้ ไม่โหลด Qwen3-VL กลับเข้า VRAM ทุกภาพ (Magic Prompt ใช้ magic_seed แยกจาก seed ภาพ)
- ทุกภาพบันทึกลง Drive ทันทีพร้อมไฟล์ .json ข้างกัน (prompt, caption, seed, refs, snapback) ให้ปุ่ม Reuse ดึงกลับ
- ✨ Upscale Image (mode "upscale"): ไฟล์ใน outputs/ → 4x-UltraSharp จากโฟลเดอร์โมเดลกลางที่ใช้ร่วมกับ Video Studio
  ล้าง VRAM ก่อนรันเมื่อ Ideogram ยังค้างอยู่ และส่งเข้า RMB Video ต่อได้ทันที (then_send)
- ทุกงานมี progress.stage (prep → magic → load → render → save) + pct + log ของงานเอง ให้แถบ Step Line / Live Log
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import shutil
import time
import uuid

import bridge
import notify
import workflow_builder as wb
from registry import label, upscalers

MAX_JOBS = 200
JOB_LOG_MAX = 300
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")

# ขั้นตอนของแถบ Step Line: ชนิดโหนด ComfyUI → ขั้น (โหนดที่ไม่อยู่ในตาราง = คงขั้นเดิม)
STAGE_OF_CLASS = {
    "UNETLoader": "load", "CLIPLoader": "load", "VAELoader": "load", "LoraLoader": "load",
    "UpscaleModelLoader": "load", "CheckpointLoaderSimple": "load",
    "Ideogram46MagicPrompt": "magic", "CLIPTextEncode": "prep", "LoadImage": "prep", "ResizeImageMaskNode": "prep",
    "SamplerCustomAdvanced": "render", "ImageUpscaleWithModel": "render", "KSampler": "render",
    "VAEDecode": "save", "Ideogram46Snapback": "save", "ImageScaleBy": "save", "SaveImage": "save",
}
STAGES = ("prep", "magic", "load", "render", "save")
STAGE_RANK = {"prep": 0, "magic": 1, "load": 1, "render": 2, "save": 3}
STAGE_TH = {"prep": "เตรียมข้อมูล", "magic": "Magic Prompt (Qwen3-VL)", "load": "โหลดโมเดล", "render": "กำลังเรนเดอร์",
            "save": "บันทึกภาพ"}
# ช่วงเปอร์เซ็นต์ของแต่ละขั้นภายในหนึ่งภาพ (render เติมตาม step จริง)
STAGE_PCT = {"prep": (0, 5), "magic": (5, 20), "load": (20, 30), "render": (30, 92), "save": (92, 99)}
OOM_HINT = ("VRAM เต็ม: Studio สั่งล้าง VRAM (/free) ให้แล้ว ลองลดขนาด (MP), ลดจำนวนภาพอ้างอิง, "
            "ปิด Magic Prompt หรือใส่ --reserve-vram 1 ในขั้นที่ 5")


def is_oom(text: str) -> bool:
    t = (text or "").lower()
    return "out of memory" in t or "outofmemory" in t or "cuda error: out" in t or "allocation on device" in t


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
                    j.setdefault("log", [])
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
        return self._enqueue(jid, req, variants, f"queued {jid}: {req['mode']} ×{len(variants)} seed {req['seed']}")

    def _enqueue(self, jid: str, req: dict, variants: list, note: str) -> dict:
        job = {"id": jid, "status": "queued", "request": req, "variants": variants, "mode": req["mode"],
               "created_at": time.time(), "started_at": None, "finished_at": None, "error": None, "log": [],
               "progress": self._fresh_progress(0, req.get("steps") or 0)}
        self.jobs[jid] = job
        self.order.append(jid)
        if len(self.order) > MAX_JOBS:
            old = self.order.pop(0)
            self.jobs.pop(old, None)
        self.queue.put_nowait(jid)
        self.jlog(job, "⏳ เข้าคิว · " + note.split(": ", 1)[-1])
        self.ctx.log_studio(note)
        return self.public(jid)

    # ------------------------------------------------------------ ✨ Upscale Image
    def create_upscale(self, body: dict) -> dict:
        ctx = self.ctx
        reg = ctx.registry()
        ups = upscalers(reg)
        key = body.get("upscaler") or next(iter(ups), None)
        if key not in ups:
            raise ValueError(f"ไม่มีอัพสเกลเลอร์ '{key}' ใน registry")
        u = ups[key]
        factors = [int(f) for f in u.get("factors") or [2]]
        want = clamp(body.get("factor", u.get("default_factor", factors[0])), 1, 8, int(factors[0]))
        if want not in factors:
            raise ValueError(f"factor ต้องเป็น {factors}")
        files = [str(f) for f in (body.get("files") or []) if f]
        if not files:
            raise ValueError("ยังไม่ได้เลือกภาพที่จะอัพสเกล")
        max_mp = float(u.get("max_out_mp", 36))
        variants = []
        for i, rel in enumerate(files[:12]):
            src = ctx.output_path(rel)
            if not src or not os.path.isfile(src) or not rel.lower().endswith(IMAGE_EXT):
                raise ValueError(f"ไม่พบภาพ {rel} ใน outputs/")
            size = ctx.image_size(rel) or [0, 0]
            factor, note = want, None
            while factor > min(factors) and size[0] * size[1] * factor * factor / 1048576 > max_mp:
                factor = max(f for f in factors if f < factor)
                note = f"ลดเป็น ×{factor} (ผลลัพธ์ ×{want} เกิน {max_mp:g} MP)"
            if size[0] * size[1] * factor * factor / 1048576 > max_mp:
                raise ValueError(f"{rel}: ภาพใหญ่เกินไปสำหรับการอัพสเกล (ผลลัพธ์เกิน {max_mp:g} MP)")
            meta = ctx.read_meta(rel)
            variants.append({"i": i, "source_file": rel, "factor": factor, "note": note, "src_size": size,
                             "prompt": meta.get("prompt") or "", "seed": meta.get("seed"),
                             "status": "queued", "file": None, "caption": None, "error": None, "render_s": None,
                             "size": None})
        ts = body.get("then_send")
        then_send = None
        if isinstance(ts, dict) or ts is True:
            ts = ts if isinstance(ts, dict) else {}
            then_send = {"tag": bridge.clean_tag(ts.get("tag")) or None,
                         "fit": ts.get("fit") if ts.get("fit") in bridge.VIDEO_SIZES else None}
        req = {"preset": f"upscale:{key}", "mode": "upscale", "upscaler": key, "factor": want, "files": files,
               "prompt": variants[0]["prompt"], "label": label(u.get("label"), "en"), "then_send": then_send,
               "steps": 0, "seed": variants[0]["seed"]}
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        return self._enqueue(jid, req, variants, f"queued {jid}: upscale ×{want} {len(variants)} ภาพ · {key}")

    # ------------------------------------------------------------ job log + progress
    def jlog(self, job: dict, text: str, level: str = "info") -> None:
        log = job.setdefault("log", [])
        log.append(time.strftime("%H:%M:%S ") + text)
        if len(log) > JOB_LOG_MAX:
            del log[: len(log) - JOB_LOG_MAX]

    @staticmethod
    def _fresh_progress(i: int, steps: int) -> dict:
        return {"variant": i, "step": 0, "steps": steps, "node": None, "stage": "prep", "pct": 0.0,
                "stages": {"prep": "active"}, "variant_started": time.time()}

    def _stage(self, job: dict, stage: str, node: str | None = None) -> None:
        pr = job["progress"]
        st = pr.setdefault("stages", {})
        if STAGE_RANK.get(stage, 0) < STAGE_RANK.get(pr.get("stage") or "prep", 0):
            return            # ไม่ถอยขั้น (เช่น encode prompt หลังโหลดโมเดลแล้ว ยังถือว่าอยู่ขั้นเดิม)
        if pr.get("stage") != stage:
            for k, v in st.items():
                if v == "active":
                    st[k] = "done"
            st[stage] = "active"
            pr["stage"] = stage
            n = len(job["variants"])
            prefix = f"v{pr['variant'] + 1}/{n} · " if n > 1 else ""
            self.jlog(job, f"▶ {prefix}{STAGE_TH.get(stage, stage)}" + (f" ({node})" if node else ""))
        self._pct(job)

    def _pct(self, job: dict) -> None:
        pr = job["progress"]
        lo, hi = STAGE_PCT.get(pr.get("stage") or "prep", (0, 5))
        inner = lo
        if pr.get("stage") == "render" and pr.get("steps"):
            inner = lo + (hi - lo) * min(1.0, pr["step"] / pr["steps"])
        n = max(1, len(job["variants"]))
        pct = round((pr["variant"] + inner / 100) / n * 100, 1)
        pr["pct"] = max(pr.get("pct") or 0, pct)

    def _on_event(self, job: dict):
        def cb(ev):
            pr = job["progress"]
            if ev.get("type") == "progress":
                pr.update(step=ev["value"], steps=ev["max"])
                if pr.get("stage") != "render":
                    self._stage(job, "render", pr.get("node"))
                else:
                    self._pct(job)
            elif ev.get("type") == "node":
                pr["node"] = ev.get("title")
                stage = STAGE_OF_CLASS.get(ev.get("class") or "")
                if stage:
                    self._stage(job, stage, ev.get("title"))
        return cb

    def _variant_done(self, job: dict) -> None:
        st = job["progress"].setdefault("stages", {})
        for k in STAGES:
            if st.get(k) == "active":
                st[k] = "done"
            elif k not in st and not (k == "magic" and not job["request"].get("magic")):
                st[k] = "cached"     # ComfyUI ข้ามโหนดที่แคชไว้ (เช่นโมเดลโหลดค้างอยู่แล้ว)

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
                if job["mode"] == "upscale":
                    await self._run_upscale(job)
                else:
                    await self._run(job)
            except Cancelled:
                job["status"] = "cancelled"
                self.jlog(job, "■ ยกเลิกแล้ว")
            except Exception as e:  # noqa: BLE001
                msg = str(e)[:1500]
                if is_oom(msg):
                    freed = await self.ctx.comfy.free()
                    job["oom"] = True
                    msg = f"{OOM_HINT}\n\n{msg}" if freed else msg
                    self.ctx.log_studio("🧹 VRAM เต็ม → สั่ง /free อัตโนมัติ" if freed else "VRAM เต็ม (สั่ง /free ไม่สำเร็จ)")
                job["status"], job["error"] = "error", msg
                self.jlog(job, f"❌ {str(e)[:300]}", "error")
                self.ctx.log_studio(f"error {jid}: {e}")
                notify.send("error", "RMB Image Studio: งานล้มเหลว", str(e)[:300])
            finally:
                job["finished_at"] = time.time()
                self.current = None
                self._cancel.discard(jid)
                self.ctx.stats.record(job)
                self._save_history()
            await self._after_job(job)

    async def _after_job(self, job: dict):
        """ตั้งค่า "ล้าง VRAM หลังงานเสร็จ": คืน VRAM เมื่อคิวว่าง (ไม่ล้างระหว่าง batch จะได้ไม่ต้องโหลดโมเดลใหม่ทุกภาพ)"""
        try:
            if job["status"] == "done" and self.queue.empty() and (self.ctx.settings.get("auto_free") or False):
                if await self.ctx.comfy.free():
                    self.jlog(job, "🧹 ล้าง VRAM หลังงานเสร็จ (ตั้งค่า)")
                    self.ctx.log_studio("🧹 auto free VRAM หลังงานเสร็จ")
        except Exception:  # noqa: BLE001
            pass

    async def _run(self, job: dict):
        ctx, req = self.ctx, job["request"]
        p = ctx.preset(req["preset"])
        files = ctx.registry()["files"]
        wf_t = ctx.workflow(p["workflow"])
        job.update(status="running", started_at=time.time())
        self.jlog(job, f"▶ เริ่ม {req['label']} · {len(job['variants'])} ภาพ · {req['steps']} steps"
                       + (" · Magic Prompt" if req.get("magic") and not req.get("caption") else "")
                       + (" · caption ที่แก้เอง" if req.get("caption") else ""))
        source = req.get("source")
        day = time.strftime("%Y-%m-%d")
        for v in job["variants"]:
            if job["id"] in self._cancel:
                raise Cancelled()
            v["status"] = "running"
            pct = job["progress"].get("pct", 0)
            job["progress"] = self._fresh_progress(v["i"], req["steps"])
            job["progress"]["pct"] = pct
            self._stage(job, "prep")
            vreq = dict(req, prompt=v["prompt"], seed=v["seed"],
                        prefix=f"{day}/{req['mode']}_{job['id']}_v{v['i'] + 1}")
            if req["mode"] == "edit":
                vreq["source"] = source
            if req.get("chain"):
                vreq["caption"] = None
            prompt = wb.build(wf_t, p, files, vreq)
            t0 = time.time()
            pid = await ctx.comfy.submit(prompt)
            v["prompt_id"] = pid
            try:
                outputs = await ctx.comfy.wait(pid, self._on_event(job))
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
            self._variant_done(job)
            self.jlog(job, f"💾 บันทึก outputs/{rel} · {v['render_s']} s")
            if req.get("chain"):
                # ผลของข้อนี้เป็น image 1 ของข้อถัดไป
                source = await asyncio.to_thread(ctx.output_to_input, rel, "chain")
        job["status"] = "done"
        job["progress"]["pct"] = 100.0
        ctx.last_family = p.get("family")
        n = sum(1 for v in job["variants"] if v["status"] == "done")
        self.jlog(job, f"✅ เสร็จ {n} ภาพ · {round(time.time() - job['started_at'])} s")
        notify.send("done", "RMB Image Studio: เสร็จแล้ว", f"{n} ภาพ · {req['label']}")

    async def _run_upscale(self, job: dict):
        ctx, req = self.ctx, job["request"]
        reg = ctx.registry()
        u = upscalers(reg).get(req["upscaler"])
        if not u:
            raise RuntimeError(f"ไม่มีอัพสเกลเลอร์ {req['upscaler']} ใน registry")
        st = (ctx.models().get("upscalers") or {}).get(req["upscaler"]) or {}
        if st.get("missing"):
            raise RuntimeError(f"ยังไม่มีไฟล์โมเดล {', '.join(st['missing'])} ในโฟลเดอร์กลาง "
                               "(MyDrive/ComfyUI/models/upscale_models หรือ RMB_Video_Source/models/upscale_models) "
                               "รันขั้นที่ 3 ของ Notebook แล้วติ๊ก upscale_ultrasharp")
        wf_t = ctx.workflow(u["workflow"])
        job.update(status="running", started_at=time.time())
        self._stage(job, "prep")
        # ล้าง VRAM ก่อน ถ้า Ideogram / Qwen3-VL ยังค้าง (L4 24 GB: กันอัพสเกลชนโมเดลหลัก)
        used = float((ctx.monitor.gpu or {}).get("vram_used_gb") or 0)
        if u.get("free_before", True) and (used >= float(u.get("free_before_gb", 4)) or ctx.last_family == "ideogram46"):
            if await ctx.comfy.free():
                self.jlog(job, f"🧹 ล้าง VRAM ก่อนอัพสเกล (ใช้อยู่ {used:.1f} GB)")
                ctx.log_studio(f"🧹 free VRAM ก่อนอัพสเกล ({used:.1f} GB)")
                ctx.last_family = None
                await asyncio.sleep(1)
        day = time.strftime("%Y-%m-%d")
        tag = u.get("tag") or req["upscaler"]
        for v in job["variants"]:
            if job["id"] in self._cancel:
                raise Cancelled()
            v["status"] = "running"
            pct = job["progress"].get("pct", 0)
            job["progress"] = self._fresh_progress(v["i"], 0)
            job["progress"]["pct"] = pct
            self._stage(job, "prep")
            if v.get("note"):
                self.jlog(job, "⚠️ " + v["note"])
            tmp_in = await asyncio.to_thread(ctx.output_copy_to_input, v["source_file"], "upscale_src")
            stem = os.path.splitext(os.path.basename(v["source_file"]))[0]
            stem = re.sub(r"_\d{5}_?$", "", stem)          # ตัดเลขลำดับของ SaveImage (ComfyUI เติมให้ใหม่)
            prompt = wb.build_upscale(wf_t, u, reg["files"], {"source": tmp_in, "factor": v["factor"],
                                                              "prefix": f"{day}/{stem}_UP-x{v['factor']}_{tag}"})
            t0 = time.time()
            pid = await ctx.comfy.submit(prompt)
            v["prompt_id"] = pid
            try:
                outputs = await ctx.comfy.wait(pid, self._on_event(job))
            except Exception as e:
                v.update(status="error", error=str(e)[:800])
                if job["id"] in self._cancel:
                    raise Cancelled() from None
                raise
            finally:
                await asyncio.to_thread(ctx.remove_input, tmp_in)
            img, _ = _pick_outputs(prompt, outputs)
            if not img:
                v.update(status="error", error="ComfyUI ไม่คืนไฟล์ภาพ")
                raise RuntimeError("ComfyUI ไม่คืนไฟล์ภาพ")
            rel = "/".join(x for x in (img.get("subfolder"), img.get("filename")) if x)
            v.update(status="done", file=rel, render_s=round(time.time() - t0, 1), size=ctx.image_size(rel))
            src_meta = ctx.read_meta(v["source_file"])
            ctx.write_meta(rel, {**{k: src_meta.get(k) for k in ("prompt", "caption", "seed", "preset", "aspect")},
                                 "mode": "upscale", "job": job["id"], "variant": v["i"] + 1,
                                 "upscaled_from": v["source_file"], "upscaler": req["upscaler"], "factor": v["factor"],
                                 "src_size": v["src_size"], "size": v["size"], "render_s": v["render_s"],
                                 "created": time.strftime("%Y-%m-%d %H:%M:%S")})
            self._variant_done(job)
            self.jlog(job, f"💾 {v['src_size'][0]}×{v['src_size'][1]} → {v['size'][0] if v['size'] else '?'}×"
                           f"{v['size'][1] if v['size'] else '?'} · outputs/{rel} · {v['render_s']} s")
            ts = req.get("then_send")
            if ts is not None:
                t = ts.get("tag")
                if t and v["i"] > 0:
                    t = f"{t}_{v['i'] + 1}"
                try:
                    res = await asyncio.to_thread(ctx.handoff, rel, tag=t, fit=ts.get("fit"), on_exists="stamp")
                    v["sent"] = res
                    self.jlog(job, f"📤 ส่งเข้า RMB Video → refmods/{res['refmods_name']} ({res['mention']})")
                except Exception as e:  # noqa: BLE001
                    self.jlog(job, f"⚠️ ส่งเข้า RMB Video ไม่สำเร็จ: {e}", "warn")
        job["status"] = "done"
        job["progress"]["pct"] = 100.0
        n = sum(1 for v in job["variants"] if v["status"] == "done")
        self.jlog(job, f"✅ อัพสเกลเสร็จ {n} ภาพ · {round(time.time() - job['started_at'])} s")
        notify.send("done", "RMB Image Studio: อัพสเกลเสร็จ", f"{n} ภาพ · {req['label']}")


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
