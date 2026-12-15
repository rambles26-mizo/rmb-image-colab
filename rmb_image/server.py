"""RMB Image Studio: Manual Ideogram 4.6 page + AutoFlow reference-image worker switch.

    python rmb_image/server.py --port 7862 --out /content/drive/MyDrive/ComfyUI/RMB_Image_Source/outputs

Manual mode (always available, needs only IDEOGRAM_API_KEY):
    POST /api/generate  {prompt, box: Character|Object|Location|Free, aspect, magic_prompt, seed?, quality, raw?}
    POST /api/edit      multipart: prompt, box, magic_prompt?, seed?, and either image=<file> or source=<output name>
    GET  /api/outputs   newest first  ·  GET /outputs/<name>
AutoFlow (needs RMB_BROKER_* too):
    GET/POST /api/autoflow  {enabled}
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time

from aiohttp import web

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from autoflow_broker import write_atomic  # noqa: E402
from autoflow_worker import ImageWorker  # noqa: E402
from ideogram import Ideogram, IdeogramError, build_ref_prompt, edit_prompt, magic_for, size_for  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,160}\.(png|jpg|jpeg|webp)$")
BOXES = ("Character", "Object", "Location", "Free")
MAX_UPLOAD = 25 * 1024 * 1024


def slug(text: str, n: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", text or "").strip("_").lower()
    return (s[:n] or "image").strip("_")


class Ctx:
    def __init__(self, out_dir: str, ideogram: Ideogram | None = None, worker: ImageWorker | None = None):
        self.out_dir = out_dir
        os.makedirs(out_dir, exist_ok=True)
        self.ideogram = ideogram or Ideogram()
        self.busy = 0                                   # Manual requests in flight (AutoFlow waits for them)
        self.worker = worker or ImageWorker(ideogram=self.ideogram, busy=lambda: self.busy > 0)
        if worker is not None:
            worker._busy = lambda: self.busy > 0

    def save(self, data: bytes, ext: str, stem: str, meta: dict) -> str:
        name = f"{time.strftime('%Y%m%d-%H%M%S')}_{slug(stem)}{ext}"
        i = 2
        while os.path.exists(os.path.join(self.out_dir, name)):
            name = f"{time.strftime('%Y%m%d-%H%M%S')}_{slug(stem)}_{i}{ext}"
            i += 1
        write_atomic(os.path.join(self.out_dir, name), data)
        write_atomic(os.path.join(self.out_dir, os.path.splitext(name)[0] + ".json"),
                     json.dumps(meta, ensure_ascii=False, indent=1).encode())
        return name

    def outputs(self) -> list[dict]:
        rows = []
        for n in os.listdir(self.out_dir):
            if NAME_RE.match(n):
                p = os.path.join(self.out_dir, n)
                meta = {}
                try:
                    with open(os.path.splitext(p)[0] + ".json", encoding="utf-8") as fh:
                        meta = json.load(fh)
                except (OSError, ValueError):
                    pass
                rows.append({"name": n, "url": f"outputs/{n}", "mtime": os.path.getmtime(p), "meta": meta})
        return sorted(rows, key=lambda r: r["mtime"], reverse=True)


def J(data, status=200):
    return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False))


def err(e: Exception, status=400):
    code = getattr(e, "code", "ERROR")
    st = {"CONFIG": 503, "AUTH": 401, "QUOTA": 402, "RATE_LIMIT": 429, "UNSAFE": 422, "REJECTED": 422,
          "SERVER": 502, "TIMEOUT": 504, "NETWORK": 502}.get(code, status)
    return J({"error": str(getattr(e, "message", e)), "code": code}, st)


async def index(request):
    return web.FileResponse(os.path.join(HERE, "web", "index.html"))


async def state(request):
    ctx: Ctx = request.app["ctx"]
    return J({"ideogram": ctx.ideogram.enabled, "out_dir": ctx.out_dir, "autoflow": ctx.worker.status(),
              "boxes": list(BOXES)})


def _manual_prompt(box: str, prompt: str, raw: bool) -> str:
    return prompt if raw or box == "Free" else build_ref_prompt(box, prompt)


async def generate(request):
    ctx: Ctx = request.app["ctx"]
    try:
        b = await request.json()
    except ValueError:
        return J({"error": "body ไม่ใช่ JSON"}, 400)
    prompt = str(b.get("prompt") or "").strip()
    box = b.get("box") or "Free"
    if not prompt or box not in BOXES:
        return J({"error": "ต้องมี prompt และ box ต้องเป็น " + "/".join(BOXES)}, 400)
    aspect = b.get("aspect") if b.get("aspect") in ("16:9", "9:16", "1:1") else "16:9"
    size = {"16:9": "1536x864", "9:16": "864x1536", "1:1": "1024x1024"}[aspect] if box == "Free" else size_for(box, aspect)
    magic = b.get("magic_prompt") or magic_for(box if box != "Free" else "Location")
    full = _manual_prompt(box, prompt, bool(b.get("raw")))
    ctx.busy += 1
    try:
        out = await ctx.ideogram.generate(full, size=size, magic_prompt=magic, seed=b.get("seed"),
                                          quality=b.get("quality") or "high")
    except IdeogramError as e:
        return err(e)
    finally:
        ctx.busy -= 1
    meta = {"mode": "generate", "box": box, "prompt": prompt, "prompt_sent": full, "size": size, "magic_prompt": magic,
            "seed": out["seed"], "model": "ideogram_4.6", "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
    name = await asyncio.to_thread(ctx.save, out["bytes"], out["ext"], prompt, meta)
    return J({"name": name, "url": f"outputs/{name}", "meta": meta})


async def edit(request):
    ctx: Ctx = request.app["ctx"]
    fields, img, img_name = {}, None, "source.png"
    form = await request.post()                       # multipart (with a file) or urlencoded (source=<output name>)
    for k, v in form.items():
        if isinstance(v, web.FileField):
            if k == "image":
                img_name = v.filename or img_name
                img = v.file.read()
                if len(img) > MAX_UPLOAD:
                    return J({"error": "ภาพใหญ่เกิน 25MB"}, 400)
        else:
            fields[k] = str(v).strip()
    if not img and fields.get("source"):
        src = fields["source"]
        if not NAME_RE.match(src) or not os.path.exists(os.path.join(ctx.out_dir, src)):
            return J({"error": "ไม่พบภาพต้นทางใน outputs"}, 404)
        img_name = src
        with open(os.path.join(ctx.out_dir, src), "rb") as fh:
            img = fh.read()
    if not img or not fields.get("prompt"):
        return J({"error": "ต้องมีภาพต้นทาง (image หรือ source) และ prompt"}, 400)
    box = fields.get("box") or "Free"
    prompt = fields["prompt"] if box == "Free" else edit_prompt(fields["prompt"], box)
    magic = fields.get("magic_prompt") or "off"
    seed = int(fields["seed"]) if fields.get("seed", "").isdigit() else None
    ctx.busy += 1
    try:
        out = await ctx.ideogram.generate(prompt, size="source", magic_prompt=magic, seed=seed,
                                          images=[(img_name, img)])
    except IdeogramError as e:
        return err(e)
    finally:
        ctx.busy -= 1
    meta = {"mode": "edit", "box": box, "prompt": fields["prompt"], "prompt_sent": prompt, "source": img_name,
            "magic_prompt": magic, "seed": out["seed"], "model": "ideogram_4.6", "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
    name = await asyncio.to_thread(ctx.save, out["bytes"], out["ext"], "edit_" + fields["prompt"], meta)
    return J({"name": name, "url": f"outputs/{name}", "meta": meta})


async def outputs(request):
    return J({"files": await asyncio.to_thread(request.app["ctx"].outputs)})


async def output_file(request):
    ctx: Ctx = request.app["ctx"]
    n = request.match_info["name"]
    p = os.path.join(ctx.out_dir, n)
    if not NAME_RE.match(n) or not os.path.exists(p):
        raise web.HTTPNotFound()
    return web.FileResponse(p)


async def autoflow_get(request):
    return J(request.app["ctx"].worker.status())


async def autoflow_post(request):
    ctx: Ctx = request.app["ctx"]
    b = await request.json()
    w = ctx.worker
    if "enabled" in b:
        if b["enabled"]:
            if not w.broker.enabled or not w.ideogram.enabled:
                return J({"error": "ตั้ง RMB_BROKER_URL / RMB_BROKER_TOKEN / IDEOGRAM_API_KEY ใน Colab Secrets ก่อน",
                          **w.status()}, 400)
            w.start()
        else:
            await w.stop()
    return J(w.status())


def make_app(ctx: Ctx) -> web.Application:
    app = web.Application(client_max_size=MAX_UPLOAD + 1024 * 1024)
    app["ctx"] = ctx
    app.router.add_get("/", index)
    app.router.add_get("/api/state", state)
    app.router.add_post("/api/generate", generate)
    app.router.add_post("/api/edit", edit)
    app.router.add_get("/api/outputs", outputs)
    app.router.add_get("/outputs/{name}", output_file)
    app.router.add_get("/api/autoflow", autoflow_get)
    app.router.add_post("/api/autoflow", autoflow_post)

    async def on_startup(app):
        if ctx.worker.enabled:
            ctx.worker.start()

    async def on_cleanup(app):
        await ctx.worker.stop()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("RMB_IMAGE_PORT", "7862")))
    ap.add_argument("--out", default=os.environ.get("RMB_IMAGE_OUT", "/content/drive/MyDrive/ComfyUI/RMB_Image_Source/outputs"))
    a = ap.parse_args()
    web.run_app(make_app(Ctx(a.out)), host=a.host, port=a.port)


if __name__ == "__main__":
    main()
