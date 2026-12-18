"""RMB Image Studio — เว็บเซิร์ฟเวอร์ (aiohttp) ที่คุม ComfyUI ผ่าน API 127.0.0.1:8188

    python studio/server.py --work-dir /content/drive/MyDrive/ComfyUI/RMB_Image_Source --port 7870

- หน้าเว็บ Studio + Dashboard ที่ /
- ComfyUI เต็มรูปแบบผ่าน proxy ที่ /comfy/ (ใช้ tunnel แค่เส้นเดียว)
- สถานะสดผ่าน WebSocket /ws/live (ทุก 1 วินาที) และสำรองแบบ HTTP polling ที่ /api/live
  สำหรับ reverse proxy ที่ส่ง WebSocket ไม่ผ่าน (Colab proxy *.prod.r.colab.dev, trycloudflare บางช่วง)
- /healthz ให้ notebook ตรวจว่า Studio และลิงก์ tunnel ตอบจริงก่อนแสดงลิงก์
- ทุก URL ในหน้าเว็บเป็นแบบ relative และ server รับ path ที่มี prefix หรือ // ซ้ำได้ จึงใช้หลัง proxy ใดก็ได้
- ไม่รับและไม่เก็บ HF_TOKEN: การดาวน์โหลดโมเดลทำในขั้นที่ 3 ของ Notebook เท่านั้น
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import re
import shutil
import sys
import threading
import time

from aiohttp import ClientConnectorError, ClientSession, ClientTimeout, WSMsgType, web

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "shared"))
import bridge  # noqa: E402
import imaging  # noqa: E402
import models as model_status  # noqa: E402
import notify  # noqa: E402
import registry as regmod  # noqa: E402
import workflow_builder as wb  # noqa: E402
from comfy_client import ComfyClient  # noqa: E402
from cu_ledger import CULedger, detect_gpu, gpu_key  # noqa: E402
from gemini import Gemini, GeminiUnavailable  # noqa: E402
from jobs import JobManager  # noqa: E402
from monitor import Monitor  # noqa: E402
from stats import Stats  # noqa: E402

STATIC = os.path.join(HERE, "static")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
UI_VERSION = "1.1.1"
DEFAULT_WORK_DIR = "/content/drive/MyDrive/ComfyUI/RMB_Image_Source"
HF_STATUS_FILE = os.environ.get("RMB_HF_STATUS", "/content/rmb_image_hf_status.json")
UPLOAD_SUB = "uploads"
TRASH = ".trash"
SETTINGS_DEFAULT = {"video_url": "", "auto_free": False, "handoff_fit": "", "upscale_factor": 2}
URL_RE = re.compile(r"^https?://[^\s<>\"']{3,500}$")


# ======================================================================= logs
class LogTail:
    """อ่านเฉพาะส่วนที่เพิ่มของไฟล์ log ComfyUI เก็บ 3000 บรรทัด + log ของ Studio เอง"""

    def __init__(self, path: str | None):
        self.path = path
        self.lines = collections.deque(maxlen=3000)   # (seq, level, source, text)
        self.seq = 0
        self._lock = threading.Lock()
        if path:
            threading.Thread(target=self._loop, daemon=True).start()

    @staticmethod
    def level(text: str) -> str:
        t = text.lower()
        if any(k in t for k in ("error", "traceback", "exception", "!!! ", "out of memory", "failed")):
            return "error"
        return "warn" if "warn" in t else "info"

    def add(self, text: str, source: str = "studio"):
        with self._lock:
            self.seq += 1
            self.lines.append((self.seq, self.level(text), source, time.strftime("%H:%M:%S ") + text))

    def _loop(self):
        pos, buf = 0, ""
        while True:
            try:
                size = os.path.getsize(self.path)
                if size < pos:
                    pos = 0
                if size > pos:
                    with open(self.path, encoding="utf-8", errors="replace") as fh:
                        fh.seek(pos)
                        buf += fh.read(1_000_000)
                        pos = fh.tell()
                    *done, buf = buf.split("\n")
                    for ln in done:
                        ln = re.sub(r"\x1b\[[0-9;]*m", "", ln.rstrip("\r"))
                        if ln.strip():
                            with self._lock:
                                self.seq += 1
                                self.lines.append((self.seq, self.level(ln), "comfy", ln))
            except OSError:
                pass
            time.sleep(1)

    def since(self, seq: int, level: str = "all", limit: int = 400) -> list:
        with self._lock:
            out = [l for l in self.lines if l[0] > seq and (level == "all" or l[1] == level or
                                                             (level == "warn" and l[1] == "error"))]
        return out[-limit:]


# ======================================================================= context
class Ctx:
    def __init__(self, args):
        self.args = args
        self.work_dir = args.work_dir
        self.repo_dir = args.repo_dir
        self.input_dir = args.input_dir
        self.output_dir = args.output_dir
        self.local_models_dir = args.local_models_dir
        self.comfy = ComfyClient(args.comfy_url)
        self.monitor = Monitor(self.work_dir)
        self.stats = Stats(self.work_dir)
        reg = self.registry(force=True)
        self.cu = CULedger((reg.get("quota") or {}).get("project", "Image Studio"),
                           path=os.environ.get("RMB_CU_LEDGER") or
                           os.path.join(os.path.dirname(os.path.abspath(self.work_dir)), "colab_cu_ledger.json"))
        self.log = LogTail(args.comfy_log)
        self.gemini = Gemini(reg.get("gemini"))
        self.gpu = os.environ.get("RMB_GPU") or gpu_key(detect_gpu())
        self.started_at = time.time()
        self.jobs: JobManager | None = None
        self._models_cache = (0.0, None)
        self._wf_cache: dict[str, tuple[float, dict]] = {}
        self.git = self._git()
        self.last_family: str | None = None       # family ของงานล่าสุด (ใช้ตัดสินใจล้าง VRAM ก่อนอัพสเกล)
        self.settings_path = os.path.join(self.work_dir, "studio_settings.json")
        self.settings = {**SETTINGS_DEFAULT, **_load_json(self.settings_path, {})}
        self.hidden_path = os.path.join(self.work_dir, "hidden_history.json")
        h = _load_json(self.hidden_path, {})
        self.hidden = {"files": set(h.get("files") or []), "jobs": set(h.get("jobs") or [])}
        self._file_lock = threading.Lock()

    # ------------------------------------------------------------ settings / hidden (Drive)
    def save_settings(self, patch: dict) -> dict:
        s = dict(self.settings)
        if "video_url" in patch:
            url = str(patch.get("video_url") or "").strip()
            if url and not URL_RE.match(url):
                raise ValueError("URL ของ RMB Video ต้องขึ้นต้นด้วย http:// หรือ https://")
            s["video_url"] = url
        if "auto_free" in patch:
            s["auto_free"] = bool(patch["auto_free"])
        if "handoff_fit" in patch:
            s["handoff_fit"] = patch["handoff_fit"] if patch["handoff_fit"] in bridge.VIDEO_SIZES else ""
        if "upscale_factor" in patch:
            s["upscale_factor"] = 4 if str(patch["upscale_factor"]) == "4" else 2
        _write_json(self.settings_path, s)
        self.settings = s
        return s

    def save_hidden(self):
        _write_json(self.hidden_path, {"files": sorted(self.hidden["files"]), "jobs": sorted(self.hidden["jobs"])})

    # ------------------------------------------------------------ output files (จำกัดใต้ outputs/ เท่านั้น)
    def output_path(self, rel: str) -> str | None:
        p = safe_join(self.output_dir, rel)
        if not p or os.path.realpath(p) == os.path.realpath(self.output_dir):
            return None
        parts = os.path.relpath(p, self.output_dir).split(os.sep)
        if any(x.startswith(".") for x in parts):          # ไม่แตะ .trash/ หรือไฟล์ซ่อน
            return None
        return p

    def read_meta(self, rel: str) -> dict:
        p = self.output_path(rel)
        return _load_json(os.path.splitext(p)[0] + ".json", {}) if p else {}

    def write_meta(self, rel: str, meta: dict) -> None:
        p = self.output_path(rel)
        if p:
            try:
                _write_json(os.path.splitext(p)[0] + ".json", meta, indent=1)
            except OSError:
                pass

    def output_copy_to_input(self, rel: str, sub: str) -> str:
        """คัดลอกไฟล์ใน outputs/ ไป input ของ ComfyUI แบบไม่ย่อ (ใช้กับ Upscale) คืนชื่อสำหรับ LoadImage"""
        src = self.output_path(rel)
        if not src or not os.path.isfile(src):
            raise FileNotFoundError(rel)
        import hashlib
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", os.path.splitext(os.path.basename(rel))[0])[:48] or "image"
        name = f"{sub}/{stem}_{hashlib.sha1(rel.encode()).hexdigest()[:6]}{os.path.splitext(rel)[1].lower()}"
        dst = os.path.join(self.input_dir, name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst + ".part")
        os.replace(dst + ".part", dst)
        return name

    def remove_input(self, name: str) -> None:
        p = safe_join(self.input_dir, name)
        if p and os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass

    def handoff(self, rel: str, *, tag: str | None = None, fit: str | None = None, on_exists: str = "ask") -> dict:
        """📤 ส่งเข้า RMB Video: คัดลอกไป RMB_Video_Source/refmods/from_image/ แล้วจำไว้ใน .json ข้างภาพ (ป้าย "ส่งเข้า Video แล้ว")"""
        p = self.output_path(rel)
        if not p or not os.path.isfile(p):
            raise FileNotFoundError("ไม่พบไฟล์")
        dest = (self.registry().get("bridge") or {}).get("video_dest")
        if not dest:
            raise ValueError("ไม่ได้ตั้ง bridge.video_dest ใน registry")
        meta = dict(self.read_meta(rel))
        meta.pop("sent_to_video", None)
        meta["file"] = rel
        res = bridge.send(p, dest, meta=meta, fit=fit, tag=tag, on_exists=on_exists)
        with self._file_lock:
            m = self.read_meta(rel)
            sent = [x for x in (m.get("sent_to_video") or []) if x.get("name") != res["name"]]
            sent.append({"name": res["name"], "refmods": res["refmods_name"], "mention": res["mention"],
                         "fit": res["fit"], "at": time.strftime("%Y-%m-%d %H:%M:%S")})
            m["sent_to_video"] = sent[-10:]
            self.write_meta(rel, m)
        self.log_studio(f"📤 ส่งเข้า RMB Video {rel} → refmods/{res['refmods_name']} ({res['mention']})")
        return res

    def log_studio(self, text: str):
        self.log.add(text, "studio")

    def _git(self) -> dict:
        import subprocess
        try:
            out = subprocess.run(["git", "-C", self.repo_dir, "log", "-1", "--format=%h|%s|%cd", "--date=short"],
                                 capture_output=True, text=True, timeout=5).stdout.strip()
            h, s, d = (out.split("|") + [None, None, None])[:3]
            return {"commit": h or None, "subject": s, "date": d}
        except Exception:  # noqa: BLE001
            return {"commit": None, "subject": None, "date": None}

    # ------------------------------------------------------------ registry + workflows
    def registry(self, force=False) -> dict:
        now = time.time()
        if force or not hasattr(self, "_reg") or now - self._reg_at > 30:
            self._reg = regmod.load_registry(self.repo_dir, self.work_dir)
            self._reg_at = now
        return self._reg

    def preset(self, key: str) -> dict:
        return regmod.preset(self.registry(), key, self.gpu)

    def workflow(self, name: str) -> dict:
        """ไฟล์ใน WORK_DIR/workflows/ (ที่ผู้ใช้แก้เอง) มาก่อน ไม่มีจึงใช้ของ repo"""
        for d in (os.path.join(self.work_dir, "workflows"), os.path.join(self.repo_dir, "workflows")):
            p = os.path.join(d, name)
            if os.path.exists(p):
                mt = os.path.getmtime(p)
                hit = self._wf_cache.get(p)
                if not hit or hit[0] != mt:
                    self._wf_cache[p] = (mt, wb.load_workflow(p))
                return self._wf_cache[p][1]
        raise FileNotFoundError(f"ไม่พบ workflow {name}")

    def models(self, force=False) -> dict:
        at, data = self._models_cache
        if force or data is None or time.time() - at > 20:
            data = model_status.status(self.registry(), self.local_models_dir)
            self._models_cache = (time.time(), data)
        return data

    # ------------------------------------------------------------ files
    def input_exists(self, rel: str) -> bool:
        p = safe_join(self.input_dir, rel)
        return bool(p and os.path.isfile(p))

    def image_size(self, rel: str) -> list[int] | None:
        p = safe_join(self.output_dir, rel)
        try:
            from PIL import Image
            with Image.open(p) as im:
                return [im.width, im.height]
        except Exception:  # noqa: BLE001
            return None

    def output_to_input(self, rel: str, sub: str = "from_output") -> str:
        src = safe_join(self.output_dir, rel)
        if not src or not os.path.isfile(src):
            raise FileNotFoundError(rel)
        with open(src, "rb") as fh:
            data = fh.read()
        p = self.preset("ideogram46_edit")
        max_mp = float((p.get("hw") or {}).get("source_max_mp") or (p.get("capabilities") or {}).get("source_max_mp", 2.0))
        png, _, _ = imaging.prepare(data, max_mp)
        name = f"{sub}/{os.path.splitext(os.path.basename(rel))[0]}.png"
        dst = os.path.join(self.input_dir, name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst + ".part", "wb") as fh:
            fh.write(png)
        os.replace(dst + ".part", dst)
        return name

    def write_sidecar(self, rel: str, job: dict, v: dict) -> None:
        p = safe_join(self.output_dir, rel)
        if not p:
            return
        req = job["request"]
        meta = {"job": job["id"], "variant": v["i"] + 1, "preset": req["preset"], "mode": req["mode"],
                "prompt": v["prompt"], "caption": v.get("caption"), "magic": req.get("magic"),
                "magic_seed": req.get("magic_seed"), "seed": v["seed"], "steps": req["steps"],
                "aspect": req.get("aspect"), "megapixels": req.get("megapixels"), "size": v.get("size"),
                "source": req.get("source"), "refs": req.get("refs"), "snapback": req.get("snapback"),
                "chain": req.get("chain") or None, "render_s": v.get("render_s"),
                "created": time.strftime("%Y-%m-%d %H:%M:%S")}
        try:
            with open(os.path.splitext(p)[0] + ".json", "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False, indent=1)
        except OSError:
            pass


def safe_join(base: str, rel: str) -> str | None:
    if not rel or "\x00" in rel:
        return None
    p = os.path.realpath(os.path.join(base, rel))
    b = os.path.realpath(base)
    return p if p == b or p.startswith(b + os.sep) else None


def _write_json(path: str, data, indent=None) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)


def J(data, status=200):
    return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False))


def hf_status() -> dict:
    try:
        with open(HF_STATUS_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"state": "unknown", "text": "ยังไม่ได้ตรวจ (รันขั้นที่ 3 ของ Notebook)"}


routes = web.RouteTableDef()


# ======================================================================= state
def ui_state(ctx: Ctx) -> dict:
    reg = ctx.registry()
    presets = {}
    for k in (reg.get("presets") or {}):
        p = ctx.preset(k)
        presets[k] = {kk: p.get(kk) for kk in ("label", "mode", "capabilities", "resolution", "sampling", "magic_prompt",
                                               "license_note", "license_url", "prompt_style", "hw", "family")}
    return {"version": UI_VERSION, "git": ctx.git, "gpu": ctx.gpu, "presets": presets,
            "chips": reg.get("prompt_chips") or [], "edit_chips": reg.get("edit_chips") or [],
            "guard": reg.get("guard") or {}, "timing": ctx.stats.timing(), "models": ctx.models(),
            "gemini": ctx.gemini.status(), "hf": hf_status(), "bridge": bool((reg.get("bridge") or {}).get("video_dest")),
            "video_dest": (reg.get("bridge") or {}).get("video_dest"),
            "video_root_ok": os.path.isdir(bridge.video_root((reg.get("bridge") or {}).get("video_dest") or "/x/y/z")),
            "video_fits": list(bridge.VIDEO_SIZES), "local_merged": bool(reg.get("_local_merged")),
            "upscalers": upscaler_state(ctx), "settings": ctx.settings,
            "drive_min_gb": (reg.get("guard") or {}).get("drive_min_gb", 3)}


def upscaler_state(ctx: Ctx) -> list[dict]:
    st = ctx.models().get("upscalers") or {}
    out = []
    for k, u in regmod.upscalers(ctx.registry()).items():
        s = st.get(k) or {}
        path = s.get("path") or ""
        out.append({"key": k, "label": u.get("label"), "factors": u.get("factors"), "default_factor": u.get("default_factor"),
                    "scale": u.get("scale"), "max_out_mp": u.get("max_out_mp", 36), "ready": bool(s.get("ready")),
                    "missing": s.get("missing") or [], "free_before_gb": u.get("free_before_gb", 4),
                    "shared": "RMB_Video_Source" in path, "where": path.split("/MyDrive/")[-1] if path else None})
    return out


def system_status(ctx: Ctx) -> dict:
    snap = ctx.monitor.snapshot()
    j = ctx.jobs
    cur = j.public(j.current) if j and j.current else None
    return {"comfy": {"online": ctx.comfy.online, "ws": ctx.comfy.ws_connected, "queue": ctx.comfy.queue,
                      "render": ctx.comfy.render},
            "gpu": snap["gpu"], "system": snap["system"], "drive": snap["drive"], "io": snap["io"],
            "uptime_s": snap["uptime_s"], "gpu_history": snap["gpu_history"][-30:],
            "job": cur, "queued": sum(1 for x in (j.jobs.values() if j else []) if x["status"] == "queued"),
            "cu": cu_brief(ctx), "hf": hf_status(), "gemini": gemini_brief(ctx), "preview_seq": ctx.comfy.preview["seq"],
            "busy": bool(j and j.current), "log_seq": ctx.log.seq}


def gemini_brief(ctx: Ctx) -> dict:
    if not ctx.gemini.enabled:
        return {"state": "off"}
    h = ctx.gemini._health
    return dict(h[1], at=round(h[0])) if h else {"state": "checking"}


def cu_brief(ctx: Ctx) -> dict:
    try:
        s = ctx.cu.summary()
        return {"balance": s.get("balance"), "rate": s.get("rate"), "gpu": s.get("gpu")}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:200]}


@routes.get("/")
@routes.get("/index.html")
async def index(request):
    return web.FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


@routes.get("/healthz")
async def healthz(request):
    ctx = request.app["ctx"]
    return J({"ok": True, "app": "rmb-image-studio", "version": UI_VERSION, "comfy": ctx.comfy.online})


@routes.get("/api/live")
async def api_live(request):
    """ข้อมูลชุดเดียวกับ /ws/live แบบ HTTP: หน้าเว็บใช้แทนเมื่อ WebSocket ผ่าน proxy ไม่ได้"""
    ctx = request.app["ctx"]
    try:
        since = int(request.query.get("since", -1) or -1)
    except ValueError:
        since = -1
    if since < 0:
        since = max(0, ctx.log.seq - 300)
    payload = {"type": "tick", "status": system_status(ctx), "seq": ctx.log.seq}
    new = ctx.log.since(since, limit=300)
    if new:
        payload["log"] = new
        payload["seq"] = new[-1][0]
    jid = request.query.get("job")
    if jid and ctx.jobs and jid in ctx.jobs.jobs:
        payload["watch"] = ctx.jobs.public(jid)
    return J(payload)


@routes.get("/api/state")
async def api_state(request):
    return J(await asyncio.to_thread(ui_state, request.app["ctx"]))


@routes.get("/api/system-status")
async def api_system_status(request):
    return J(system_status(request.app["ctx"]))


@routes.get("/api/models")
async def api_models(request):
    ctx = request.app["ctx"]
    return J(await asyncio.to_thread(ctx.models, True))


@routes.get("/api/logs")
async def api_logs(request):
    ctx = request.app["ctx"]
    try:
        seq = int(request.query.get("since", 0) or 0)
        limit = max(1, min(3000, int(request.query.get("limit", 400) or 400)))
    except ValueError:
        return J({"error": "since/limit ต้องเป็นตัวเลข"}, 400)
    return J({"lines": ctx.log.since(seq, request.query.get("level", "all"), limit), "seq": ctx.log.seq})


# ======================================================================= inputs (image 1–5)
def _list_images(base: str, limit: int = 300) -> list[dict]:
    out = []
    if not os.path.isdir(base):
        return out
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if not d.startswith((".", "_"))]
        for f in files:
            if f.lower().endswith(IMAGE_EXT) and not f.startswith("."):
                p = os.path.join(root, f)
                try:
                    mt = os.path.getmtime(p)
                except OSError:
                    continue
                out.append({"name": os.path.relpath(p, base).replace(os.sep, "/"), "mtime": mt})
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out[:limit]


@routes.get("/api/inputs")
async def api_inputs(request):
    return J({"files": await asyncio.to_thread(_list_images, request.app["ctx"].input_dir)})


@routes.get("/api/inputs/{path:.+}")
async def api_input_file(request):
    ctx = request.app["ctx"]
    p = safe_join(ctx.input_dir, request.match_info["path"])
    if not p or not os.path.isfile(p):
        raise web.HTTPNotFound()
    return await _image_response(request, p)


@routes.post("/api/upload")
async def api_upload(request):
    """multipart: file + role (source | ref) → ย่อให้พอดีงบ แล้วเก็บใน inputs/uploads/"""
    ctx = request.app["ctx"]
    reader = await request.multipart()
    role, data, fname = "ref", None, "image.png"
    async for part in reader:
        if part.name == "role":
            role = (await part.text()).strip()
        elif part.name == "file":
            fname = part.filename or fname
            data = await part.read(decode=False)
    if not data:
        return J({"error": "ไม่มีไฟล์"}, 400)
    p = ctx.preset("ideogram46_edit")
    caps, hw = p.get("capabilities") or {}, p.get("hw") or {}
    max_mp = float(hw.get("source_max_mp") or caps.get("source_max_mp", 2.0)) if role == "source" else \
        float((caps.get("refs") or {}).get("ref_max_mp", 1.0))
    try:
        png, w, h = await asyncio.to_thread(imaging.prepare, data, max_mp)
    except Exception as e:  # noqa: BLE001
        return J({"error": f"อ่านภาพไม่ได้: {e}"}, 400)
    import hashlib
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", os.path.splitext(os.path.basename(fname))[0])[:32] or "image"
    name = f"{UPLOAD_SUB}/{stem}_{hashlib.sha1(png).hexdigest()[:8]}.png"
    dst = os.path.join(ctx.input_dir, name)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if not os.path.exists(dst):
        with open(dst + ".part", "wb") as fh:
            fh.write(png)
        os.replace(dst + ".part", dst)
    ctx.log_studio(f"upload {name} {w}×{h} ({role})")
    return J({"name": name, "width": w, "height": h, "tokens": imaging.tokens(w, h)})


@routes.post("/api/inputs/from-output")
async def api_from_output(request):
    """ปุ่ม Edit this: คัดลอกผลงานไปเป็นภาพต้นฉบับของ Precise Edit"""
    ctx = request.app["ctx"]
    body = await request.json()
    try:
        name = await asyncio.to_thread(ctx.output_to_input, body.get("file", ""), "from_output")
    except FileNotFoundError:
        return J({"error": "ไม่พบไฟล์"}, 404)
    w, h = await asyncio.to_thread(_size_of, os.path.join(ctx.input_dir, name))
    return J({"name": name, "width": w, "height": h, "tokens": imaging.tokens(w, h)})


def _size_of(path: str) -> tuple[int, int]:
    from PIL import Image
    with Image.open(path) as im:
        return im.width, im.height


@routes.post("/api/token-budget")
async def api_budget(request):
    ctx = request.app["ctx"]
    body = await request.json()
    sizes = []
    for name in [body.get("source")] + list(body.get("refs") or []):
        p = safe_join(ctx.input_dir, name) if name else None
        if p and os.path.isfile(p):
            sizes.append(await asyncio.to_thread(_size_of, p))
    limit = int(((ctx.preset("ideogram46_edit").get("capabilities") or {}).get("refs") or {}).get("token_budget", 20480))
    return J(imaging.budget(sizes, limit))


# ======================================================================= outputs
def _list_outputs(ctx: Ctx, limit: int) -> list[dict]:
    items = [it for it in _list_images(ctx.output_dir, limit + len(ctx.hidden["files"]))
             if it["name"] not in ctx.hidden["files"]][:limit]
    favs = set(_load_json(os.path.join(ctx.work_dir, "favorites.json"), []))
    out = []
    for it in items:
        p = os.path.join(ctx.output_dir, it["name"])
        meta = _load_json(os.path.splitext(p)[0] + ".json", {})
        try:
            size_mb = round(os.path.getsize(p) / 1048576, 2)
        except OSError:
            size_mb = None
        out.append({"file": it["name"], "mtime": it["mtime"], "fav": it["name"] in favs, "size_mb": size_mb,
                    "sent": (meta.get("sent_to_video") or [])[-1:] or None,
                    **{k: meta.get(k) for k in ("prompt", "caption", "seed", "mode", "size", "job", "variant",
                                                "render_s", "preset", "source", "refs", "magic", "aspect",
                                                "megapixels", "snapback", "magic_seed", "steps", "upscaled_from",
                                                "upscaler", "factor")}})
    return out


def _load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


@routes.get("/api/outputs")
async def api_outputs(request):
    ctx = request.app["ctx"]
    limit = min(500, int(request.query.get("limit", 120) or 120))
    return J({"files": await asyncio.to_thread(_list_outputs, ctx, limit)})


@routes.get("/api/outputs/{path:.+}")
async def api_output_file(request):
    ctx = request.app["ctx"]
    p = safe_join(ctx.output_dir, request.match_info["path"])
    if not p or not os.path.isfile(p):
        raise web.HTTPNotFound()
    return await _image_response(request, p)


async def _image_response(request, p: str):
    if request.query.get("thumb"):
        try:
            data = await asyncio.to_thread(imaging.thumbnail, p, int(request.query.get("thumb") or 512))
            return web.Response(body=data, content_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})
        except Exception:  # noqa: BLE001
            pass
    headers = {"Cache-Control": "max-age=60"}
    if request.query.get("download"):
        headers["Content-Disposition"] = f'attachment; filename="{os.path.basename(p)}"'
    return web.FileResponse(p, headers=headers)


@routes.delete("/api/outputs/{path:.+}")
async def api_output_delete(request):
    """ย้ายไป outputs/.trash/ (ไม่ลบถาวร)"""
    ctx = request.app["ctx"]
    rel = request.match_info["path"]
    p = safe_join(ctx.output_dir, rel)
    if not p or not os.path.isfile(p):
        raise web.HTTPNotFound()
    dst = os.path.join(ctx.output_dir, TRASH, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(p, dst)
    side = os.path.splitext(p)[0] + ".json"
    if os.path.exists(side):
        shutil.move(side, os.path.splitext(dst)[0] + ".json")
    return J({"ok": True})


@routes.get("/api/favorites")
async def api_favorites(request):
    ctx = request.app["ctx"]
    return J({"files": _load_json(os.path.join(ctx.work_dir, "favorites.json"), [])})


@routes.post("/api/favorites")
async def api_favorites_toggle(request):
    ctx = request.app["ctx"]
    body = await request.json()
    path = os.path.join(ctx.work_dir, "favorites.json")
    favs = _load_json(path, [])
    f = body.get("file")
    if f in favs:
        favs.remove(f)
    elif f:
        favs.append(f)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(favs, fh, ensure_ascii=False)
    os.replace(path + ".tmp", path)
    return J({"files": favs})


@routes.get("/api/preview")
async def api_preview(request):
    pv = request.app["ctx"].comfy.preview
    if not pv["data"]:
        raise web.HTTPNoContent()
    return web.Response(body=pv["data"], content_type=pv["mime"], headers={"Cache-Control": "no-store"})


# ======================================================================= jobs
@routes.get("/api/jobs")
async def api_jobs(request):
    ctx = request.app["ctx"]
    return J({"jobs": [j for j in ctx.jobs.list(60) if j["id"] not in ctx.hidden["jobs"]][:40]})


@routes.post("/api/jobs")
async def api_jobs_create(request):
    ctx = request.app["ctx"]
    try:
        body = await request.json()
        job = ctx.jobs.create(body)
    except (ValueError, KeyError) as e:
        return J({"error": str(e)}, 400)
    except Exception as e:  # noqa: BLE001
        return J({"error": f"{type(e).__name__}: {e}"}, 500)
    return J(job)


@routes.get("/api/jobs/{jid}")
async def api_job(request):
    ctx = request.app["ctx"]
    jid = request.match_info["jid"]
    if jid not in ctx.jobs.jobs:
        raise web.HTTPNotFound()
    return J(ctx.jobs.public(jid))


@routes.post("/api/jobs/{jid}/cancel")
async def api_job_cancel(request):
    ctx = request.app["ctx"]
    jid = request.match_info["jid"]
    ok = ctx.jobs.cancel(jid)
    if ok and ctx.jobs.current == jid:
        try:
            await ctx.comfy.interrupt()
        except Exception:  # noqa: BLE001
            pass
    return J({"ok": ok})


@routes.post("/api/magic-preview")
async def api_magic_preview(request):
    """รันเฉพาะ Magic Prompt (Qwen3-VL + LoRA) แล้วคืน caption ให้ผู้ใช้แก้ก่อนเรนเดอร์จริง"""
    ctx = request.app["ctx"]
    body = await request.json()
    key = body.get("preset") or "ideogram46_t2i"
    try:
        p = ctx.preset(key)
        wf = ctx.workflow(p.get("magic_workflow") or "ideogram46_magic_prompt.json")
        req = {"prompt": str(body.get("prompt") or "").strip(), "magic_seed": int(body.get("magic_seed", 42)),
               "aspect": body.get("aspect"), "megapixels": body.get("megapixels")}
        if p["mode"] == "edit":
            req["source"] = body.get("source") if body.get("source") and ctx.input_exists(body["source"]) else None
            if not req["source"]:
                return J({"error": "เลือกภาพต้นฉบับก่อน"}, 400)
            req["refs"] = [r for r in body.get("refs") or [] if ctx.input_exists(r)]
        if not req["prompt"]:
            return J({"error": "ยังไม่ได้พิมพ์ prompt"}, 400)
        prompt = wb.build_magic_preview(wf, p, ctx.registry()["files"], req)
        pid = await ctx.comfy.submit(prompt)
        outputs = await ctx.comfy.wait(pid)
    except Exception as e:  # noqa: BLE001
        return J({"error": str(e)[:1000]}, 500)
    caption = None
    for nid, out in (outputs or {}).items():
        if wb.title(prompt.get(nid, {})) == "RMB:caption" and out.get("text"):
            caption = out["text"][0] if isinstance(out["text"], list) else out["text"]
    if caption is None:
        return J({"error": "Magic Prompt ไม่คืนข้อความ"}, 500)
    return J({"caption": caption})


@routes.post("/api/interrupt")
async def api_interrupt(request):
    ctx = request.app["ctx"]
    if ctx.jobs.current:
        ctx.jobs.cancel(ctx.jobs.current)
    try:
        await ctx.comfy.interrupt()
    except Exception as e:  # noqa: BLE001
        return J({"error": str(e)}, 502)
    return J({"ok": True})


@routes.post("/api/free")
async def api_free(request):
    """🧹 เคลียร์ VRAM: เอาโมเดลออกจากหน่วยความจำ ComfyUI (/free) ไม่ให้กดระหว่างเรนเดอร์"""
    ctx = request.app["ctx"]
    if ctx.jobs.current:
        return J({"error": "มีงานกำลังเรนเดอร์อยู่ รอให้เสร็จหรือกดยกเลิกก่อน"}, 409)
    before = (ctx.monitor.gpu or {}).get("vram_used_gb")
    if not await ctx.comfy.free():
        return J({"error": "ComfyUI ไม่ตอบคำสั่ง /free"}, 502)
    ctx.last_family = None
    ctx.log_studio(f"🧹 เคลียร์ VRAM (/free) · ก่อนหน้าใช้ {before if before is not None else '?'} GB")
    return J({"ok": True, "vram_before": before})


# ======================================================================= 🗑 ลบ 2 ขั้นตอน
@routes.post("/api/delete")
async def api_delete(request):
    """{"file": "2026-12-17/x.png"} หรือ {"job_id": "..."} + {"mode": "hide" | "drive"}
    hide  = ซ่อนจากหน้าเว็บ (จำใน WORK_DIR/hidden_history.json ไฟล์บน Drive ยังอยู่)
    drive = ลบไฟล์ภาพ + .json ข้างภาพออกจาก Drive ถาวร (เฉพาะภาพใต้ WORK_DIR/outputs/ ของโปรเจกต์นี้เท่านั้น)"""
    ctx = request.app["ctx"]
    try:
        b = await request.json()
    except ValueError:
        return J({"error": "ข้อมูลไม่ถูกต้อง"}, 400)
    mode, jid, file = b.get("mode"), str(b.get("job_id") or ""), str(b.get("file") or "")
    if mode not in ("hide", "drive"):
        return J({"error": "mode ต้องเป็น hide หรือ drive"}, 400)
    job = ctx.jobs.jobs.get(jid) if jid else None
    if jid and not job:
        return J({"error": "ไม่พบงานนี้"}, 404)
    if not job and not file:
        return J({"error": "ระบุ file หรือ job_id"}, 400)
    if job and job["status"] in ("queued", "running"):
        return J({"error": "งานนี้ยังทำงานอยู่ หยุดงานก่อนแล้วค่อยลบ"}, 409)
    files = [v["file"] for v in job["variants"] if v.get("file")] if job else [file]
    paths = []
    for rel in files:
        p = ctx.output_path(rel)
        if not p or not rel.lower().endswith(IMAGE_EXT):
            ctx.log_studio(f"warn 🗑 ปฏิเสธการลบนอก outputs/: {rel}")
            return J({"error": "อนุญาตเฉพาะไฟล์ภาพในโฟลเดอร์ outputs/ ของโปรเจกต์นี้"}, 400)
        paths.append((rel, p))
    if file and not job and not os.path.isfile(paths[0][1]):
        return J({"error": "ไม่พบไฟล์"}, 404)
    cur = ctx.jobs.jobs.get(ctx.jobs.current) if ctx.jobs.current else None
    busy = {v.get("source_file") for v in (cur or {}).get("variants", [])}
    if busy & set(files):
        return J({"error": "ไฟล์นี้กำลังถูกอัพสเกลอยู่"}, 409)
    deleted = []
    if mode == "drive":
        def rm():
            for rel, p in paths:
                for q in (p, os.path.splitext(p)[0] + ".json"):
                    if os.path.isfile(q):
                        os.remove(q)
                deleted.append(rel)
            favp = os.path.join(ctx.work_dir, "favorites.json")
            favs = _load_json(favp, [])
            if any(r in favs for r in deleted):
                _write_json(favp, [f for f in favs if f not in deleted])
        try:
            await asyncio.to_thread(rm)
        except OSError as e:
            return J({"error": f"ลบไฟล์ไม่ได้: {e}", "deleted": deleted}, 500)
        ctx.monitor.refresh_sizes()
        ctx.log_studio(f"🗑 ลบถาวรจาก Drive {len(deleted)} ไฟล์: {', '.join(deleted)[:300]}")
    if job:
        ctx.hidden["jobs"].add(job["id"])
    if mode == "hide":
        ctx.hidden["files"].update(files)
        ctx.log_studio(f"🙈 ซ่อนจากหน้าเว็บ {len(files)} ไฟล์ (ไฟล์บน Drive ยังอยู่)")
    else:
        ctx.hidden["files"].difference_update(deleted)
    await asyncio.to_thread(ctx.save_hidden)
    return J({"ok": True, "mode": mode, "deleted": deleted, "hidden": files if mode == "hide" else []})


@routes.post("/api/unhide")
async def api_unhide(request):
    """คืนรายการที่ซ่อนไว้ทั้งหมดกลับมาแสดง (ไฟล์ที่ลบถาวรแล้วกู้ไม่ได้)"""
    ctx = request.app["ctx"]
    n = len(ctx.hidden["files"]) + len(ctx.hidden["jobs"])
    ctx.hidden = {"files": set(), "jobs": set()}
    await asyncio.to_thread(ctx.save_hidden)
    return J({"ok": True, "restored": n})


# ======================================================================= ✨ Upscale Image
@routes.post("/api/upscale")
async def api_upscale(request):
    """{"files": ["2026-12-17/x.png"], "upscaler": "ultrasharp", "factor": 2, "then_send": {"tag": "alice", "fit": null}}"""
    ctx = request.app["ctx"]
    try:
        job = ctx.jobs.create_upscale(await request.json())
    except (ValueError, KeyError) as e:
        return J({"error": str(e)}, 400)
    return J(job)


# ======================================================================= settings
@routes.get("/api/settings")
async def api_settings(request):
    return J(request.app["ctx"].settings)


@routes.post("/api/settings")
async def api_settings_save(request):
    ctx = request.app["ctx"]
    try:
        s = await asyncio.to_thread(ctx.save_settings, await request.json())
    except ValueError as e:
        return J({"error": str(e)}, 400)
    except OSError as e:
        return J({"error": f"บันทึกไม่ได้: {e}"}, 500)
    return J(s)


# ======================================================================= bridge / CU / AI
@routes.post("/api/send-to-video")
async def api_send_to_video(request):
    """📤 {"file", "fit"?, "tag"? (@ชื่อสั้น), "on_exists": "ask" | "replace" | "stamp"}
    ชื่อซ้ำ + on_exists=ask → 409 {"exists": true} ให้หน้าเว็บถามว่าจะแทนที่หรือเติม timestamp"""
    ctx = request.app["ctx"]
    body = await request.json()
    on_exists = body.get("on_exists") if body.get("on_exists") in ("ask", "replace", "stamp") else "ask"
    try:
        res = await asyncio.to_thread(ctx.handoff, str(body.get("file") or ""), tag=body.get("tag"),
                                      fit=body.get("fit") or None, on_exists=on_exists)
    except bridge.NameExists as e:
        return J({"error": f"มีไฟล์ชื่อ {e.name} ใน from_image/ แล้ว", "exists": True, "name": e.name}, 409)
    except FileNotFoundError as e:
        return J({"error": str(e)}, 404)
    except ValueError as e:
        return J({"error": str(e)}, 400)
    return J(res)


@routes.get("/api/cu")
async def api_cu(request):
    ctx = request.app["ctx"]
    return J(await asyncio.to_thread(ctx.cu.summary))


@routes.post("/api/cu")
async def api_cu_update(request):
    ctx = request.app["ctx"]
    body = await request.json()
    try:
        if body.get("action") == "set":
            await asyncio.to_thread(ctx.cu.set_balance, float(body["balance"]))
        elif body.get("action") == "add":
            await asyncio.to_thread(ctx.cu.add, float(body["amount"]))
        else:
            return J({"error": "action ต้องเป็น set หรือ add"}, 400)
    except (KeyError, ValueError) as e:
        return J({"error": str(e)}, 400)
    return J(await asyncio.to_thread(ctx.cu.summary))


async def _plain_translate(text: str) -> str:
    def run():
        from deep_translator import GoogleTranslator
        return GoogleTranslator(source="auto", target="en").translate(text)
    return await asyncio.to_thread(run)


@routes.post("/api/ai/enhance")
async def api_ai_enhance(request):
    ctx = request.app["ctx"]
    body = await request.json()
    text = str(body.get("text") or "").strip()
    if not text:
        return J({"error": "ไม่มีข้อความ"}, 400)
    p = ctx.preset(body.get("preset") or "ideogram46_t2i")
    warn = None
    if ctx.gemini.enabled:
        try:
            out = await asyncio.to_thread(ctx.gemini.enhance, text, style=p.get("prompt_style", ""), mode=p["mode"])
            return J({"text": out, "engine": "gemini"})
        except Exception as e:  # noqa: BLE001  Gemini ล่ม/โควตาหมด → แปลสำรองด้วย Google Translate
            warn = f"Gemini ใช้ไม่ได้ ({type(e).__name__}) ใช้ Google Translate แทน"
            ctx.log_studio(f"warn {warn}: {str(e)[:200]}")
    try:
        return J({"text": await _plain_translate(text), "engine": "translate", "warn": warn})
    except Exception as e:  # noqa: BLE001
        return J({"error": f"{type(e).__name__}: {str(e)[:300]}"}, 502)


@routes.post("/api/ai/diagnose")
async def api_ai_diagnose(request):
    ctx = request.app["ctx"]
    lines = [l[3] for l in ctx.log.since(0, "all", 200)]
    try:
        out = await asyncio.to_thread(ctx.gemini.diagnose, lines, f"GPU {ctx.gpu}")
    except GeminiUnavailable as e:
        return J({"error": str(e)}, 400)
    except Exception as e:  # noqa: BLE001
        return J({"error": f"{type(e).__name__}: {str(e)[:300]}"}, 502)
    return J({"text": out})


# ======================================================================= live
@routes.get("/ws/live")
async def ws_live(request):
    ctx = request.app["ctx"]
    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)
    seq = max(0, ctx.log.seq - 300)
    watch = {"job": None}

    async def reader():
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    watch["job"] = json.loads(msg.data).get("job")
                except Exception:  # noqa: BLE001
                    pass

    rt = asyncio.create_task(reader())
    try:
        while not ws.closed:
            payload = {"type": "tick", "status": system_status(ctx)}
            new = ctx.log.since(seq, limit=300)
            if new:
                seq = new[-1][0]
                payload["log"] = new
            jid = watch["job"]
            if jid and jid in ctx.jobs.jobs:
                payload["watch"] = ctx.jobs.public(jid)
            await ws.send_str(json.dumps(payload, ensure_ascii=False))
            await asyncio.sleep(1)
    except (ConnectionResetError, RuntimeError):
        pass
    finally:
        rt.cancel()
    return ws


# ------------------------------------------------------------ ComfyUI proxy (/comfy/...)
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length"}


@routes.route("*", "/comfy")
async def comfy_root(request):
    raise web.HTTPFound("/comfy/")


@routes.route("*", "/comfy/{tail:.*}")
async def comfy_proxy(request):
    ctx = request.app["ctx"]
    tail = request.match_info["tail"]
    target = ctx.args.comfy_url.rstrip("/") + "/" + tail + (("?" + request.query_string) if request.query_string else "")
    session: ClientSession = request.app["proxy_session"]
    if request.headers.get("Upgrade", "").lower() == "websocket":
        ws_client = web.WebSocketResponse(heartbeat=25)
        await ws_client.prepare(request)
        async with session.ws_connect(target.replace("http", "ws", 1), heartbeat=25,
                                      origin=ctx.args.comfy_url.rstrip("/")) as ws_up:
            async def up():
                async for m in ws_client:
                    if m.type == WSMsgType.TEXT:
                        await ws_up.send_str(m.data)
                    elif m.type == WSMsgType.BINARY:
                        await ws_up.send_bytes(m.data)

            async def down():
                async for m in ws_up:
                    if m.type == WSMsgType.TEXT:
                        await ws_client.send_str(m.data)
                    elif m.type == WSMsgType.BINARY:
                        await ws_client.send_bytes(m.data)

            done, pending = await asyncio.wait([asyncio.create_task(up()), asyncio.create_task(down())],
                                               return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
        return ws_client
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
    if "Origin" in headers:
        headers["Origin"] = ctx.args.comfy_url.rstrip("/")
    headers.pop("Referer", None)
    data = await request.read() if request.can_read_body else None
    try:
        upstream = await session.request(request.method, target, headers=headers, data=data, allow_redirects=False)
    except (ClientConnectorError, asyncio.TimeoutError):
        return J({"error": "ComfyUI ยังไม่พร้อม (กำลังเปิด หรือหยุดทำงาน)"}, 502)
    async with upstream as r:
        resp = web.StreamResponse(status=r.status, headers={k: v for k, v in r.headers.items() if k.lower() not in HOP})
        if "Location" in resp.headers and resp.headers["Location"].startswith("/"):
            resp.headers["Location"] = "/comfy" + resp.headers["Location"]
        await resp.prepare(request)
        async for chunk in r.content.iter_chunked(64 * 1024):
            await resp.write(chunk)
        await resp.write_eof()
        return resp


# ======================================================================= proxy-safe routing
ROUTE_ROOTS = ("/api/", "/static/", "/ws/", "/comfy/", "/comfy", "/healthz", "/index.html")


def proxy_path(path: str) -> str | None:
    """path ที่ reverse proxy ส่งมาแบบมี prefix (เช่น /proxy/7870/api/state) หรือมี // ซ้ำ → path ของ Studio

    คืน None ถ้าไม่ต้องแก้ ใช้เฉพาะเมื่อ router หา route ไม่เจอ จึงไม่กระทบ path ปกติ
    """
    clean = re.sub(r"/{2,}", "/", path or "/")
    best = None
    for root in ROUTE_ROOTS:
        i = clean.find(root, 1)
        if i > 0 and (root.endswith("/") or clean[i + len(root):] in ("", "/")) and (best is None or i < best):
            best = i
    if best is not None:
        clean = clean[best:]
    elif clean.endswith("/") and not clean.startswith(ROUTE_ROOTS):
        clean = "/"           # หน้าแรกใต้ prefix ใด ๆ (/proxy/7870/)
    return clean if clean != path else None


@web.middleware
async def proxy_safe(request, handler):
    try:
        resp = await handler(request)
    except web.HTTPNotFound:
        new = proxy_path(request.path)
        if not new:
            raise
        fixed = request.clone(rel_url=request.rel_url.with_path(new))
        match = await request.app.router.resolve(fixed)
        if match.http_exception is not None:
            raise
        match.add_app(request.app)
        match.freeze()
        fixed._match_info = match
        resp = await match.handler(fixed)
    if request.path.startswith("/api/") or "/api/" in request.path:
        try:
            resp.headers.setdefault("Cache-Control", "no-store")
        except (AttributeError, RuntimeError):
            pass
    return resp


# ======================================================================= app
async def on_startup(app):
    ctx: Ctx = app["ctx"]
    ctx.monitor.start()
    ctx.cu.start()
    await ctx.comfy.start()
    ctx.jobs = JobManager(ctx)
    app["worker"] = asyncio.create_task(ctx.jobs.worker())
    if ctx.gemini.enabled:
        app["gemini_health"] = asyncio.create_task(asyncio.to_thread(ctx.gemini.health, 0))
    app["proxy_session"] = ClientSession(timeout=ClientTimeout(total=None, sock_connect=10), auto_decompress=False)
    ctx.log_studio(f"RMB Image Studio {UI_VERSION} · GPU {ctx.gpu} · WORK_DIR {ctx.work_dir}")
    errs = regmod.validate(ctx.registry(), os.path.join(ctx.repo_dir, "workflows"))
    for e in errs:
        ctx.log_studio(f"warn registry: {e}")


async def on_cleanup(app):
    app["ctx"].cu.stop()
    app["worker"].cancel()
    await app["proxy_session"].close()
    await app["ctx"].comfy.close()


def make_app(args) -> web.Application:
    app = web.Application(client_max_size=64 * 1024**2, middlewares=[proxy_safe])
    app["ctx"] = Ctx(args)
    app.add_routes(routes)
    app.router.add_static("/static/", STATIC)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def parse_args(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", default=os.environ.get("RMB_WORK_DIR", DEFAULT_WORK_DIR))
    ap.add_argument("--repo-dir", default=REPO)
    ap.add_argument("--comfy-url", default="http://127.0.0.1:8188")
    ap.add_argument("--input-dir", default=None, help="input ของ ComfyUI (ค่าเริ่มต้น WORK_DIR/inputs)")
    ap.add_argument("--output-dir", default=None, help="output ของ ComfyUI (ค่าเริ่มต้น WORK_DIR/outputs)")
    ap.add_argument("--local-models-dir", default="/content/ComfyUI/models")
    ap.add_argument("--comfy-log", default="/content/comfyui.log")
    ap.add_argument("--host", default=os.environ.get("RMB_HOST", "0.0.0.0"),
                    help="0.0.0.0 ให้ทั้ง cloudflared และ Colab proxy เข้าถึงได้")
    ap.add_argument("--port", type=int, default=7870)
    args = ap.parse_args(argv)
    args.input_dir = args.input_dir or os.path.join(args.work_dir, "inputs")
    args.output_dir = args.output_dir or os.path.join(args.work_dir, "outputs")
    for d in (args.work_dir, args.input_dir, args.output_dir, os.path.join(args.work_dir, "workflows")):
        os.makedirs(d, exist_ok=True)
    return args


def main(argv=None):
    args = parse_args(argv)
    notify.send("start", "RMB Image Studio", "เปิดแล้ว")
    print(f"RMB Image Studio: http://{args.host}:{args.port}  (ComfyUI {args.comfy_url}, WORK_DIR {args.work_dir})",
          flush=True)
    web.run_app(make_app(args), host=args.host, port=args.port, print=None, access_log=None)


if __name__ == "__main__":
    main()
