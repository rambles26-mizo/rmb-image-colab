"""ทดสอบ Studio server แบบครบวงจรกับ ComfyUI จำลอง (ไม่ต้องมี GPU หรือโมเดล)

    python tests/test_server.py      (ต้องมี aiohttp, pyyaml, pillow, psutil)

ComfyUI จำลองรับ /prompt, ส่ง event ทาง /ws แบบเดียวกับของจริง เขียน PNG จริงลง output
และคืน text ของ PreviewAny จึงทดสอบได้ทั้ง upload, T2I batch, Precise Edit + refs, Magic Prompt preview,
chain, favorites, send-to-video, /ws/live, /comfy proxy และกรณีไม่มี GEMINI_API_KEY
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import uuid

import pytest

pytest.importorskip("aiohttp")
from aiohttp import ClientSession, FormData, WSMsgType, web  # noqa: E402
from PIL import Image  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "studio"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.pop("GEMINI_API_KEY", None)
os.environ.pop("RMB_WEBHOOK_URL", None)
os.environ["RMB_GPU"] = "L4"
import server  # noqa: E402
from schemas import check_prompt  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def png_bytes(w, h, color=(255, 42, 133)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


class FakeComfy:
    def __init__(self, out_dir: str, in_dir: str):
        self.out, self.inp = out_dir, in_dir
        self.prompts: dict[str, dict] = {}
        self.history: dict[str, dict] = {}
        self.sockets: list[web.WebSocketResponse] = []
        self.errors: list[str] = []
        self.counter = 0
        self.frees = 0

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/prompt", self.prompt)
        app.router.add_get("/history/{pid}", lambda r: web.json_response(
            {r.match_info["pid"]: self.history[r.match_info["pid"]]} if r.match_info["pid"] in self.history else {}))
        app.router.add_get("/queue", lambda r: web.json_response({"queue_running": [], "queue_pending": []}))
        app.router.add_post("/interrupt", lambda r: web.json_response({}))
        app.router.add_post("/free", self.free)
        app.router.add_get("/ws", self.ws)
        app.router.add_get("/system_stats", lambda r: web.json_response({"system": {"comfyui_version": "0.48.0"}}))
        app.router.add_get("/models/{folder}", lambda r: web.json_response([]))
        return app

    async def free(self, request):
        self.frees += 1
        return web.json_response({})

    async def ws(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        async for _ in ws:
            pass
        return ws

    async def emit(self, t, data):
        for ws in list(self.sockets):
            if not ws.closed:
                await ws.send_str(json.dumps({"type": t, "data": data}))

    async def prompt(self, request):
        body = await request.json()
        pr = body["prompt"]
        errs = check_prompt(pr)
        for nid, n in pr.items():
            if n["class_type"] == "LoadImage" and not os.path.isfile(os.path.join(self.inp, n["inputs"]["image"])):
                errs.append(f"LoadImage {n['inputs']['image']} ไม่มีใน input dir")
        if errs:
            self.errors += errs
            return web.json_response({"error": {"message": "; ".join(errs)}, "node_errors": {}}, status=400)
        pid = str(uuid.uuid4())
        self.prompts[pid] = pr
        asyncio.get_running_loop().create_task(self.run(pid, pr))
        return web.json_response({"prompt_id": pid, "number": len(self.prompts)})

    async def run(self, pid, pr):
        await asyncio.sleep(0.05)
        await self.emit("execution_start", {"prompt_id": pid})
        outputs = {}
        size = (1024, 1024)
        for nid, n in pr.items():
            if n["class_type"] == "ResolutionSelector":
                size = (1344, 768) if n["inputs"]["aspect_ratio"].startswith("16:9") else (1024, 1024)
            if n["class_type"] == "LoadImage" and n["_meta"]["title"] == "RMB:source":
                with Image.open(os.path.join(self.inp, n["inputs"]["image"])) as im:
                    size = im.size
        for nid, n in pr.items():
            if n["class_type"] == "ImageScaleBy":        # Upscale: โมเดล 4x แล้วย่อด้วย scale_by
                k = 4 * n["inputs"]["scale_by"]
                size = (round(size[0] * k), round(size[1] * k))
        for nid, n in pr.items():
            await self.emit("executing", {"node": nid, "prompt_id": pid})
            if n["class_type"] in ("SamplerCustomAdvanced", "ImageUpscaleWithModel"):
                for s in range(1, 4):
                    await self.emit("progress", {"value": s, "max": 3, "prompt_id": pid, "node": nid})
                    await asyncio.sleep(0.01)
            if n["class_type"] == "PreviewAny":
                outputs[nid] = {"text": [json.dumps({"caption": "MAGIC " + str(pid[:4])})]}
            if n["class_type"] == "SaveImage":
                self.counter += 1
                prefix = n["inputs"]["filename_prefix"]
                sub, base = os.path.split(prefix)
                fname = f"{base}_{self.counter:05d}_.png"
                os.makedirs(os.path.join(self.out, sub), exist_ok=True)
                with open(os.path.join(self.out, sub, fname), "wb") as fh:
                    fh.write(png_bytes(*size, color=(0, 240, 255)))
                outputs[nid] = {"images": [{"filename": fname, "subfolder": sub, "type": "output"}]}
        self.history[pid] = {"outputs": outputs, "status": {"status_str": "success", "completed": True, "messages": []}}
        await self.emit("executing", {"node": None, "prompt_id": pid})
        await self.emit("execution_success", {"prompt_id": pid})


async def wait_job(s: ClientSession, base: str, jid: str, secs=20) -> dict:
    for _ in range(secs * 10):
        async with s.get(f"{base}/api/jobs/{jid}") as r:
            j = await r.json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        await asyncio.sleep(0.1)
    raise AssertionError(f"job {jid} ค้าง: {j}")


async def main():
    tmp = tempfile.mkdtemp(prefix="rmbi-")
    try:
        work = os.path.join(tmp, "ComfyUI", "RMB_Image_Source")
        inp, out = os.path.join(work, "inputs"), os.path.join(work, "outputs")
        video_refmods = os.path.join(tmp, "ComfyUI", "RMB_Video_Source", "refmods")
        shared = os.path.join(tmp, "ComfyUI", "models")
        for d in (inp, out, video_refmods):
            os.makedirs(d)
        # local.yaml ชี้ path ไป tmp และมีไฟล์โมเดลปลอมครบ
        import registry as regmod
        reg = regmod.load_registry(ROOT)
        for fk in reg["bundles"]["ideogram46_int8"]["files"]:
            f = reg["files"][fk]
            os.makedirs(os.path.join(shared, f["folder"]), exist_ok=True)
            with open(os.path.join(shared, f["folder"], f["file"]), "w") as fh:
                fh.write("x")
        # 4x-UltraSharp อยู่ในโฟลเดอร์โมเดลของ Video Studio (ใช้ร่วม ไม่โหลดซ้ำ)
        video_models = os.path.join(tmp, "ComfyUI", "RMB_Video_Source", "models")
        os.makedirs(os.path.join(video_models, "upscale_models"))
        with open(os.path.join(video_models, "upscale_models", "4x-UltraSharp.safetensors"), "w") as fh:
            fh.write("x")
        with open(os.path.join(work, "models_registry.local.yaml"), "w") as fh:
            json.dump({"storage": {"search_paths": [{"key": "rmb_shared", "path": shared, "writable": True},
                                                    {"key": "rmb_video", "path": video_models, "writable": False}],
                                   "download_to": "rmb_shared"},
                       "bridge": {"video_dest": os.path.join(video_refmods, "from_image")}}, fh)
        os.environ["RMB_CU_LEDGER"] = os.path.join(tmp, "ledger.json")
        os.environ["RMB_HF_STATUS"] = os.path.join(tmp, "hf.json")

        fake = FakeComfy(out, inp)
        cport, sport = free_port(), free_port()
        crun = web.AppRunner(fake.app())
        await crun.setup()
        await web.TCPSite(crun, "127.0.0.1", cport).start()
        args = server.parse_args(["--work-dir", work, "--repo-dir", ROOT, "--comfy-url", f"http://127.0.0.1:{cport}",
                                  "--input-dir", inp, "--output-dir", out, "--local-models-dir", os.path.join(tmp, "local"),
                                  "--comfy-log", os.path.join(tmp, "comfy.log"), "--port", str(sport)])
        app = server.make_app(args)
        srun = web.AppRunner(app)
        await srun.setup()
        await web.TCPSite(srun, "127.0.0.1", sport).start()
        base = f"http://127.0.0.1:{sport}"
        await asyncio.sleep(0.5)

        async with ClientSession() as s:
            # ---- state
            async with s.get(f"{base}/api/state") as r:
                st = await r.json()
            assert st["gpu"] == "L4", st["gpu"]
            assert set(st["presets"]) == {"ideogram46_t2i", "ideogram46_edit"}
            assert st["models"]["presets"]["ideogram46_t2i"]["ready"], st["models"]
            async with s.get(f"{base}/") as r:
                assert r.status == 200 and "RMB" in await r.text()
            for f in ("app.js", "i18n.js", "style.css"):
                async with s.get(f"{base}/static/{f}") as r:
                    assert r.status == 200, f
            print("ok state")

            # ---- T2I batch 2
            async with s.post(f"{base}/api/jobs", json={"preset": "ideogram46_t2i", "prompt": "neon cat", "batch": 2,
                                                        "seed": 100, "seed_mode": "increment", "aspect": "16:9 (Widescreen)",
                                                        "megapixels": 2}) as r:
                job = await r.json()
                assert r.status == 200, job
            j = await wait_job(s, base, job["id"])
            assert j["status"] == "done", j
            assert [v["seed"] for v in j["variants"]] == [100, 101]
            assert all(v["file"] and v["size"] == [1344, 768] for v in j["variants"]), j["variants"]
            side = json.load(open(os.path.join(out, os.path.splitext(j["variants"][0]["file"])[0] + ".json")))
            assert side["prompt"] == "neon cat" and side["seed"] == 100 and side["mode"] == "generate"
            print("ok t2i")

            # ---- upload source + 2 refs (แหล่งภาพใหญ่ถูกย่อให้ <= 2 MP, ref <= 1 MP)
            names = []
            for i, (w, h, role) in enumerate([(3000, 2000, "source"), (2048, 2048, "ref"), (800, 600, "ref")]):
                fd = FormData()
                fd.add_field("role", role)
                fd.add_field("file", png_bytes(w, h), filename=f"img{i}.png", content_type="image/png")
                async with s.post(f"{base}/api/upload", data=fd) as r:
                    up = await r.json()
                    assert r.status == 200, up
                limit = 2.0 if role == "source" else 1.0
                assert up["width"] * up["height"] <= limit * 1024 * 1024 * 1.01, up
                assert up["width"] % 32 == 0 and up["height"] % 32 == 0, up
                names.append(up["name"])
            async with s.post(f"{base}/api/token-budget", json={"source": names[0], "refs": names[1:]}) as r:
                b = await r.json()
            assert b["used"] <= b["limit"] and b["limit"] == 20480, b
            async with s.get(f"{base}/api/inputs") as r:
                assert len((await r.json())["files"]) == 3
            print("ok upload")

            # ---- magic preview (edit with images)
            async with s.post(f"{base}/api/magic-preview", json={"preset": "ideogram46_edit", "prompt": "make it night",
                                                                 "source": names[0], "refs": names[1:]}) as r:
                mp = await r.json()
                assert r.status == 200, mp
            assert "MAGIC" in mp["caption"]
            last = list(fake.prompts.values())[-1]
            assert sum(1 for n in last.values() if n["class_type"] == "LoadImage") == 3
            print("ok magic preview")

            # ---- edit with refs + caption override + snapback
            async with s.post(f"{base}/api/jobs", json={"preset": "ideogram46_edit", "prompt": "make it night", "magic": True,
                                                        "caption": mp["caption"], "source": names[0], "refs": names[1:],
                                                        "seed": 5, "snapback": {"enabled": True, "change_threshold": 12,
                                                                                "blur": 6, "feather": 40, "shade_match": True}}) as r:
                job = await r.json()
                assert r.status == 200, job
            j = await wait_job(s, base, job["id"])
            assert j["status"] == "done", j
            pr = list(fake.prompts.values())[-1]
            cls = [n["class_type"] for n in pr.values()]
            assert "Ideogram46MagicPrompt" not in cls          # caption ที่แก้แล้วใช้แทน Magic Prompt
            assert "Ideogram46Snapback" in cls and cls.count("LoadImage") == 3
            v = j["variants"][0]
            with Image.open(os.path.join(inp, names[0])) as im:
                assert v["size"] == list(im.size)
            print("ok edit")

            # ---- chain 2 steps (ผลข้อแรกกลายเป็น source ของข้อสอง)
            async with s.post(f"{base}/api/jobs", json={"preset": "ideogram46_edit", "prompt": "a", "source": names[0],
                                                        "chain": ["add hat", "make it red"], "seed": 1}) as r:
                job = await r.json()
            j = await wait_job(s, base, job["id"])
            assert j["status"] == "done" and len(j["variants"]) == 2, j
            prs = list(fake.prompts.values())[-2:]
            src = [next(n["inputs"]["image"] for n in p.values() if n["_meta"].get("title") == "RMB:source") for p in prs]
            assert src[0] == names[0] and src[1].startswith("chain/"), src
            print("ok chain")

            # ---- outputs / thumb / favorites / from-output / send-to-video / delete
            async with s.get(f"{base}/api/outputs") as r:
                files = (await r.json())["files"]
            assert len(files) == 5, files
            f0 = files[0]["file"]
            async with s.get(f"{base}/api/outputs/{f0}?thumb=256") as r:
                assert r.status == 200 and r.headers["Content-Type"].startswith("image/")
            async with s.get(f"{base}/api/outputs/../../etc/passwd") as r:
                assert r.status in (400, 403, 404)
            async with s.post(f"{base}/api/favorites", json={"file": f0}) as r:
                assert f0 in (await r.json())["files"]
            async with s.post(f"{base}/api/inputs/from-output", json={"file": f0}) as r:
                fo = await r.json()
                assert fo["name"].startswith("from_output/"), fo
            async with s.post(f"{base}/api/send-to-video", json={"file": f0, "fit": "16:9"}) as r:
                sv = await r.json()
                assert r.status == 200, sv
            assert sv["refmods_name"].startswith("from_image/") and sv["refmods_name"].endswith("_16x9.png")
            with Image.open(sv["path"]) as im:
                assert im.size == (1920, 1088)
            assert os.path.exists(os.path.splitext(sv["path"])[0] + ".json")
            async with s.delete(f"{base}/api/outputs/{files[-1]['file']}") as r:
                assert r.status == 200
            async with s.get(f"{base}/api/outputs") as r:
                assert len((await r.json())["files"]) == 4
            print("ok outputs / video bridge")

            # ---- job log + step line (prep → magic → load → render → save)
            async with s.get(f"{base}/api/jobs") as r:
                jobs = (await r.json())["jobs"]
            t2i = next(x for x in jobs if x["mode"] == "generate")
            assert t2i["progress"]["pct"] == 100.0, t2i["progress"]
            st = t2i["progress"]["stages"]
            assert st.get("render") == "done" and st.get("save") == "done" and st.get("load") in ("done", "cached"), st
            assert any("เริ่ม" in l for l in t2i["log"]) and any("✅" in l for l in t2i["log"]), t2i["log"]
            assert any("💾" in l for l in t2i["log"])
            print("ok step line / job log")

            # ---- 📤 ส่งเข้า RMB Video ด้วย @tag: ชื่อซ้ำ → 409 → แทนที่ / เติม timestamp + ป้าย "ส่งเข้า Video แล้ว"
            async with s.post(f"{base}/api/send-to-video", json={"file": f0, "tag": "@Alice Red!"}) as r:
                tv = await r.json()
                assert r.status == 200, tv
            assert tv["name"] == "Alice_Red.png" and tv["mention"] == "@Alice_Red", tv
            assert tv["refmods_name"] == "from_image/Alice_Red.png"
            async with s.post(f"{base}/api/send-to-video", json={"file": files[1]["file"], "tag": "alice_red"}) as r:
                ex = await r.json()
                assert r.status == 409 and ex["exists"], ex
            async with s.post(f"{base}/api/send-to-video", json={"file": files[1]["file"], "tag": "Alice_Red",
                                                                 "on_exists": "stamp"}) as r:
                st2 = await r.json()
            assert st2["name"].startswith("Alice_Red_") and st2["name"] != "Alice_Red.png", st2
            async with s.post(f"{base}/api/send-to-video", json={"file": files[1]["file"], "tag": "Alice_Red",
                                                                 "on_exists": "replace"}) as r:
                rp = await r.json()
            assert rp["name"] == "Alice_Red.png"
            fi = os.path.join(video_refmods, "from_image")
            assert sorted(x for x in os.listdir(fi) if x.lower().startswith("alice_red.")) == ["Alice_Red.json", "Alice_Red.png"]
            async with s.get(f"{base}/api/outputs") as r:
                lst = {x["file"]: x for x in (await r.json())["files"]}
            assert lst[f0]["sent"] and lst[f0]["sent"][0]["mention"] == "@Alice_Red", lst[f0]
            async with s.post(f"{base}/api/send-to-video", json={"file": "../../x.png"}) as r:
                assert r.status == 404
            print("ok send @tag")

            # ---- ✨ Upscale (โมเดลจากโฟลเดอร์ของ Video Studio) → ล้าง VRAM ก่อน → ส่งเข้า Video ต่อทันที
            async with s.get(f"{base}/api/state") as r:
                st = await r.json()
            up = {u["key"]: u for u in st["upscalers"]}["ultrasharp"]
            assert up["ready"] and up["shared"], up
            frees = fake.frees
            src_up = files[1]["file"]
            async with s.post(f"{base}/api/upscale", json={"files": [src_up], "upscaler": "ultrasharp", "factor": 2,
                                                           "then_send": {"tag": "hero"}}) as r:
                uj = await r.json()
                assert r.status == 200, uj
            j = await wait_job(s, base, uj["id"])
            assert j["status"] == "done", j
            assert fake.frees == frees + 1, "ต้องเรียก /free ก่อนอัพสเกลเพราะงาน Ideogram เพิ่งเสร็จ"
            pr = list(fake.prompts.values())[-1]
            cls = sorted(n["class_type"] for n in pr.values())
            assert cls == ["ImageScaleBy", "ImageUpscaleWithModel", "LoadImage", "SaveImage", "UpscaleModelLoader"], cls
            assert next(n for n in pr.values() if n["class_type"] == "ImageScaleBy")["inputs"]["scale_by"] == 0.5
            assert next(n for n in pr.values() if n["class_type"] == "UpscaleModelLoader")["inputs"]["model_name"] == \
                "4x-UltraSharp.safetensors"
            v = j["variants"][0]
            assert v["size"] == [lst[src_up]["size"][0] * 2, lst[src_up]["size"][1] * 2], (v, lst[src_up])
            assert "_UP-x2_UltraSharp" in v["file"], v["file"]
            assert v["sent"]["name"] == "hero.png", v.get("sent")
            assert os.path.isfile(os.path.join(fi, "hero.png"))
            assert not os.listdir(os.path.join(inp, "upscale_src")), "ไฟล์ชั่วคราวใน inputs ต้องถูกลบ"
            meta = json.load(open(os.path.join(out, os.path.splitext(v["file"])[0] + ".json")))
            assert meta["mode"] == "upscale" and meta["upscaled_from"] == src_up and meta["sent_to_video"], meta
            assert any("🧹" in l for l in j["log"]) and any("📤" in l for l in j["log"]), j["log"]
            async with s.post(f"{base}/api/upscale", json={"files": ["nope.png"]}) as r:
                assert r.status == 400
            async with s.post(f"{base}/api/upscale", json={"files": [src_up], "factor": 3}) as r:
                assert r.status == 400
            print("ok upscale + handoff")

            # ---- 🧹 /free: ห้ามระหว่างเรนเดอร์
            app["ctx"].jobs.current = "busy"
            async with s.post(f"{base}/api/free") as r:
                assert r.status == 409
            app["ctx"].jobs.current = None
            async with s.post(f"{base}/api/free") as r:
                assert r.status == 200 and (await r.json())["ok"]
            print("ok free vram")

            # ---- 🗑 ลบ 2 แบบ: hide (ไฟล์ยังอยู่) / drive (ลบถาวร เฉพาะใต้ outputs/)
            async with s.get(f"{base}/api/outputs") as r:
                lst = (await r.json())["files"]
            hide_f, del_f = lst[0]["file"], lst[1]["file"]
            async with s.post(f"{base}/api/delete", json={"file": hide_f, "mode": "hide"}) as r:
                assert r.status == 200, await r.text()
            assert os.path.isfile(os.path.join(out, hide_f))
            async with s.post(f"{base}/api/delete", json={"file": del_f, "mode": "drive"}) as r:
                d = await r.json()
                assert r.status == 200 and d["deleted"] == [del_f], d
            assert not os.path.exists(os.path.join(out, del_f))
            assert not os.path.exists(os.path.join(out, os.path.splitext(del_f)[0] + ".json"))
            async with s.get(f"{base}/api/outputs") as r:
                names = [x["file"] for x in (await r.json())["files"]]
            assert hide_f not in names and del_f not in names and len(names) == len(lst) - 2
            outside = os.path.join(work, "favorites.json")
            for bad in ("../favorites.json", "../../RMB_Video_Source/refmods/from_image/hero.png", ".trash/x.png",
                        "/etc/passwd", ""):
                async with s.post(f"{base}/api/delete", json={"file": bad, "mode": "drive"}) as r:
                    assert r.status in (400, 404), (bad, r.status)
            assert os.path.isfile(outside) and os.path.isfile(os.path.join(fi, "hero.png"))
            async with s.post(f"{base}/api/delete", json={"file": hide_f, "mode": "nuke"}) as r:
                assert r.status == 400
            # การ์ดประวัติ: งานที่ยังทำอยู่ลบไม่ได้ · hide ซ่อนการ์ด · drive ลบทุกภาพของงาน
            chain_job = next(x for x in jobs if (x["request"].get("chain") or []))
            app["ctx"].jobs.jobs[chain_job["id"]]["status"] = "running"
            async with s.post(f"{base}/api/delete", json={"job_id": chain_job["id"], "mode": "hide"}) as r:
                assert r.status == 409
            app["ctx"].jobs.jobs[chain_job["id"]]["status"] = "done"
            async with s.post(f"{base}/api/delete", json={"job_id": chain_job["id"], "mode": "drive"}) as r:
                d = await r.json()
                assert r.status == 200, d
            for v in chain_job["variants"]:
                if v["file"] != del_f:
                    assert v["file"] in d["deleted"] and not os.path.exists(os.path.join(out, v["file"]))
            async with s.get(f"{base}/api/jobs") as r:
                assert chain_job["id"] not in [x["id"] for x in (await r.json())["jobs"]]
            hidden = json.load(open(os.path.join(work, "hidden_history.json")))
            assert hide_f in hidden["files"] and chain_job["id"] in hidden["jobs"]
            async with s.post(f"{base}/api/unhide") as r:
                assert (await r.json())["restored"] >= 2
            async with s.get(f"{base}/api/outputs") as r:
                assert hide_f in [x["file"] for x in (await r.json())["files"]]
            print("ok 2-step delete")

            # ---- settings (RMB Video URL)
            async with s.post(f"{base}/api/settings", json={"video_url": "javascript:alert(1)"}) as r:
                assert r.status == 400
            async with s.post(f"{base}/api/settings", json={"video_url": "https://abc.trycloudflare.com", "auto_free": True,
                                                            "handoff_fit": "16:9"}) as r:
                cfg = await r.json()
            assert cfg["video_url"] == "https://abc.trycloudflare.com" and cfg["auto_free"] and cfg["handoff_fit"] == "16:9"
            async with s.get(f"{base}/api/state") as r:
                assert (await r.json())["settings"]["video_url"] == "https://abc.trycloudflare.com"
            frees = fake.frees
            async with s.post(f"{base}/api/jobs", json={"preset": "ideogram46_t2i", "prompt": "auto free"}) as r:
                jf = await r.json()
            await wait_job(s, base, jf["id"])
            await asyncio.sleep(0.3)
            assert fake.frees == frees + 1, "ตั้ง auto_free แล้วต้องล้าง VRAM หลังงานเสร็จ"
            print("ok settings")

            # ---- สถานะจริง: Gemini ปิด (ไม่มีคีย์) = off, ComfyUI online, log ของ Studio มี 🧹 / 📤
            async with s.get(f"{base}/api/system-status") as r:
                ss = await r.json()
            assert ss["gemini"]["state"] == "off" and ss["comfy"]["online"] and ss["busy"] is False
            async with s.get(f"{base}/api/logs?src=studio&since=0&limit=2000") as r:
                lg = (await r.json())["lines"]
            assert any("🧹" in l[3] for l in lg) and any("📤" in l[3] for l in lg)
            async with s.get(f"{base}/api/logs?since=x") as r:
                assert r.status == 400
            print("ok status")

            # ---- validation errors
            async with s.post(f"{base}/api/jobs", json={"preset": "ideogram46_edit", "prompt": "x"}) as r:
                assert r.status == 400
            async with s.post(f"{base}/api/jobs", json={"preset": "nope", "prompt": "x"}) as r:
                assert r.status == 400
            async with s.post(f"{base}/api/ai/enhance", json={"text": ""}) as r:
                assert r.status == 400
            print("ok validation")

            # ---- /ws/live
            async with s.ws_connect(f"{base}/ws/live") as ws:
                await ws.send_str(json.dumps({"job": job["id"]}))
                got_watch = False
                for _ in range(5):
                    m = await ws.receive(timeout=5)
                    assert m.type == WSMsgType.TEXT
                    d = json.loads(m.data)
                    assert d["status"]["comfy"]["online"] is True, d["status"]["comfy"]
                    got_watch = got_watch or (d.get("watch") or {}).get("id") == job["id"]
                    if got_watch:
                        break
                assert got_watch
            print("ok ws")

            # ---- /comfy proxy
            async with s.get(f"{base}/comfy/system_stats") as r:
                assert (await r.json())["system"]["comfyui_version"] == "0.48.0"
            print("ok proxy")

            # ---- reverse proxy (trycloudflare / Colab *.colab.dev): health, polling fallback, prefix, //
            async with s.get(f"{base}/healthz") as r:
                h = await r.json()
                assert r.status == 200 and h["ok"] and h["app"] == "rmb-image-studio"
            async with s.head(f"{base}/") as r:
                assert r.status == 200
            async with s.get(f"{base}/api/live?since=-1&job={job['id']}") as r:
                d = await r.json()
                assert r.headers.get("Cache-Control") == "no-store"
                assert d["status"]["comfy"]["online"] is True and "drive" in d["status"] and "gpu" in d["status"]
                assert d["log"] and d["seq"] >= d["log"][-1][0]
                assert d["watch"]["id"] == job["id"]
            async with s.get(f"{base}/api/live?since={d['seq']}") as r:
                assert r.status == 200 and (await r.json())["seq"] >= d["seq"]
            for path in ("/proxy/7870/", "/proxy/7870/index.html", "//", "/x/y/"):
                async with s.get(base + path) as r:
                    assert r.status == 200 and "RMB" in await r.text(), path
            for path in ("/proxy/7870/api/system-status", "//api/system-status", "/proxy/7870/healthz"):
                async with s.get(base + path) as r:
                    assert r.status == 200, path
            async with s.get(f"{base}/proxy/7870/static/app.js") as r:
                assert r.status == 200 and "api/live" in await r.text()
            for path in ("/api/nope", "/api/nope/", "/static/nope.js"):
                async with s.get(base + path) as r:
                    assert r.status == 404, path
            async with s.ws_connect(f"{base}/proxy/7870/ws/live") as ws:
                m = await ws.receive(timeout=5)
                assert m.type == WSMsgType.TEXT
            print("ok reverse proxy")

        assert not fake.errors, fake.errors
        await srun.cleanup()
        await crun.cleanup()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_server_end_to_end():
    asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
    print("ALL OK")
