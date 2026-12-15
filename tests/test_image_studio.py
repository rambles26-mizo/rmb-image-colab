"""Tests for RMB Image Studio (Manual Ideogram 4.6 page) and the AutoFlow reference worker.

    python tests/test_image_studio.py

A fake Ideogram API (aiohttp) checks the request shape; a fake State Broker (in memory) checks the references[] patches.
No network, no API key and no GPU needed.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import glob
import json
import os
import shutil
import socket
import sys
import tempfile

from aiohttp import ClientSession, FormData, web

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "rmb_image"))

import server  # noqa: E402
from autoflow_broker import BrokerError  # noqa: E402
from autoflow_worker import ImageWorker  # noqa: E402
from ideogram import Ideogram, build_ref_prompt, size_for  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
KEY = "ideo_test_key_0123456789"
N = 0


def ok(c, m):
    global N
    if not c:
        raise AssertionError(m)
    N += 1
    print("✓", m)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeIdeogram:
    def __init__(self):
        self.reqs: list[dict] = []
        self.fail_next = None
        self.fail_left = 1
        self.hits = 0
        self.base = ""

    def app(self):
        a = web.Application()
        a.router.add_post("/v2/image/generate/ideogram-4-6", self.gen)
        a.router.add_get("/img/{n}", lambda r: web.Response(body=PNG, content_type="image/png"))
        return a

    async def gen(self, r):
        if r.headers.get("Api-Key") != KEY:
            return web.json_response({"error": "bad key"}, status=401)
        self.hits += 1
        if self.fail_next:
            st = self.fail_next
            self.fail_left -= 1
            if self.fail_left <= 0:
                self.fail_next, self.fail_left = None, 1
            return web.json_response({"error": "boom"}, status=st)
        if r.content_type.startswith("multipart/"):
            body, images = {}, []
            async for part in await r.multipart():
                if part.name == "images":
                    images.append({"filename": part.filename, "bytes": len(await part.read(decode=False)),
                                   "type": part.headers.get("Content-Type")})
                else:
                    body[part.name] = await part.text()
            body["images"] = images
        else:
            body = await r.json()
        self.reqs.append(body)
        n = len(self.reqs)
        seed = int(body.get("seed") or 99)
        return web.json_response({"generation_kind": "sampling", "generation_id": f"g{n}", "seed": seed,
                                  "data": [{"url": f"{self.base}/img/{n}.png", "prompt": body["prompt"],
                                            "resolution": body.get("size"), "is_image_safe": True, "seed": seed}]})


class FakeBroker:
    enabled = True

    def __init__(self, m):
        self.m = m
        self.jobs = []
        self.calls = []
        self.conflict_once = False
        self.outbox_count = 0
        self.hb_reply = {}

    def call_or_event(self, a, x, k=None):
        return self.call(a, x, k)

    def call(self, a, x=None, k=None):
        x = copy.deepcopy(x or {})
        self.calls.append((a, x, k))
        if a == "claim":
            return {"ok": True, "data": {"job": self.jobs.pop(0) if self.jobs else None}}
        if a == "get_manifest":
            return {"ok": True, "data": copy.deepcopy(self.m)}
        if a == "patch":
            if self.conflict_once:
                self.conflict_once = False
                self.m["rev"] += 1
                raise BrokerError("CONFLICT", "rev moved")
            if x.get("expected_rev") != self.m["rev"]:
                raise BrokerError("CONFLICT", "rev")
            for op in x["ops"]:
                assert op["path"] == "references", "colab_image แก้ได้เฉพาะ references"
                self.m["references"] = op["value"]
            self.m["rev"] += 1
            return {"ok": True, "data": {"applied": 1}}
        if a == "heartbeat":
            return {"ok": True, "data": dict(self.hb_reply) if x.get("status") == "busy" else {}}
        return {"ok": True, "data": {}}

    def ref(self, rid):
        return next(r for r in self.m["references"] if r["ref_id"] == rid)

    def actions(self, a):
        return [c for c in self.calls if c[0] == a]


def project(drive):
    pid = "20261215_RainyBangkok"
    pdir = os.path.join(drive, "Projects", pid)
    os.makedirs(os.path.join(pdir, "02_Storyboard"), exist_ok=True)
    sb = {"rev": 2, "references": [
        {"ref_id": "char_mali", "box": "Character", "description_th": "มะลิ",
         "ideogram_prompt_en": "Character turnaround sheet of a Thai woman, yellow raincoat. Front view on a plain white background, even studio light."},
        {"ref_id": "obj_umbrella", "box": "Object", "ideogram_prompt_en": "A red umbrella, open."},
        {"ref_id": "loc_soi", "box": "Location", "ideogram_prompt_en": "A narrow Bangkok soi at night in the rain, neon signs."}]}
    json.dump(sb, open(os.path.join(pdir, "02_Storyboard", "storyboard.json"), "w"))
    refs = [{"ref_id": r["ref_id"], "box": r["box"], "tag": {"Character": "<Picture 1>", "Object": "<Picture 2>", "Location": "<Picture 3>"}[r["box"]],
             "path": None, "source": "ideogram_4.6", "status": "queued", "attempts": 0, "ideogram": None,
             "updated_at": "2026-12-15T10:00:00+07:00"} for r in sb["references"]]
    m = {"project_id": pid, "rev": 10, "settings": {"aspect": "9:16"}, "references": refs}
    return pid, pdir, m


def job(jid, pid, ids, **p):
    return {"job_id": jid, "kind": "gen_references", "project_id": pid, "targets": {"shot_ids": [], "ref_ids": ids},
            "params": {"aspect": "9:16", "new_seed": False, **p}}


def test_prompts():
    print("— prompt rules")
    p = build_ref_prompt("Character", "Character turnaround sheet of a Thai woman on a plain white background, even studio light")
    ok("gray" in p and "white background" not in p and "full-body" in p and "close-up" in p,
       "Character Sheet: พื้นเทาเรียบ ตัวเต็ม + หน้าใกล้ (ตัด white background ของบทเดิม)")
    ok(size_for("Location", "16:9") == "1536x864" and size_for("Location", "9:16") == "864x1536",
       "Location ใช้สัดส่วนของโปรเจกต์ 16:9 / 9:16 (ขนาดหาร 32 ลงตัว)")
    ok(all(int(v) % 32 == 0 for s in ("1536x864", "864x1536", "1024x1024") for v in s.split("x")), "ทุกขนาดหาร 32 ลงตัว")


async def test_all(tmp):
    fi = FakeIdeogram()
    irun = web.AppRunner(fi.app())
    await irun.setup()
    iport = free_port()
    await web.TCPSite(irun, "127.0.0.1", iport).start()
    fi.base = f"http://127.0.0.1:{iport}"
    drive = os.path.join(tmp, "RMB_AutoFlow")
    pid, pdir, m = project(drive)
    fb = FakeBroker(m)
    ide = Ideogram(KEY, base=fi.base, retry_delay=0)

    async def fast(s):
        await asyncio.sleep(min(s, 0.02))
    w = ImageWorker(broker=fb, ideogram=ide, root=drive, sleep=fast,
                    env={"RMB_AUTOFLOW_WORKER_ID": "colab-image-test", "RMB_AUTOFLOW_HEARTBEAT_S": "0.02"})
    out = os.path.join(tmp, "outputs")
    ctx = server.Ctx(out, ideogram=ide, worker=w)
    sport = free_port()
    srun = web.AppRunner(server.make_app(ctx))
    await srun.setup()
    await web.TCPSite(srun, "127.0.0.1", sport).start()
    base = f"http://127.0.0.1:{sport}"
    try:
        async with ClientSession() as s:
            print("— Manual")
            async with s.get(f"{base}/") as r:
                ok(r.status == 200 and "RMB Image Studio" in await r.text(), "หน้าเว็บ Manual เปิดได้")
            async with s.get(f"{base}/api/state") as r:
                st = await r.json()
            ok(st["ideogram"] is True and st["autoflow"]["enabled"] is False, "AutoFlow ปิดเป็นค่าเริ่มต้น")
            async with s.post(f"{base}/api/generate", json={"prompt": "A Thai woman, yellow raincoat", "box": "Character"}) as r:
                g = await r.json()
            req = fi.reqs[-1]
            ok(r.status == 200 and req["magic_prompt"] == "off" and req["size"] == "1536x864" and "gray" in req["prompt"],
               "Manual Character Sheet: Magic Prompt off + พื้นเทา + 1536x864")
            ok(os.path.exists(os.path.join(out, g["name"])) and not glob.glob(os.path.join(out, "*.part")),
               "บันทึกภาพลง outputs (.part → เปลี่ยนชื่อ) พร้อมไฟล์ .json")
            async with s.post(f"{base}/api/generate", json={"prompt": "a cat", "box": "Free", "aspect": "9:16", "seed": 5}) as r:
                await r.json()
            ok(fi.reqs[-1]["prompt"] == "a cat" and fi.reqs[-1]["size"] == "864x1536" and fi.reqs[-1]["seed"] == 5,
               "Manual อิสระ: ส่ง prompt ตามที่พิมพ์ + สัดส่วน + seed")
            fd = FormData()
            fd.add_field("prompt", "change the raincoat to green")
            fd.add_field("box", "Character")
            fd.add_field("source", g["name"])
            async with s.post(f"{base}/api/edit", data=fd) as r:
                e = await r.json()
            req = fi.reqs[-1]
            ok(r.status == 200 and req["images"] and req["images"][0]["type"] == "image/png" and req["size"] == "source"
               and req["magic_prompt"] == "off" and "Keep the same person" in req["prompt"],
               "Manual Edit: ส่งภาพเดิมแบบ multipart (images) + size source + คงหน้า/ชุดเดิม")
            async with s.get(f"{base}/api/outputs") as r:
                ok(len((await r.json())["files"]) == 3, "รายการผลลัพธ์")
            async with s.get(f"{base}/outputs/{e['name']}") as r:
                ok(r.status == 200 and await r.read() == PNG, "เปิดไฟล์ผลลัพธ์ได้")
            async with s.get(f"{base}/outputs/..%2Fsecret.png") as r:
                ok(r.status == 404, "กัน path traversal")
            fi.fail_next = 402
            async with s.post(f"{base}/api/generate", json={"prompt": "x", "box": "Object"}) as r:
                ok(r.status == 402 and (await r.json())["code"] == "QUOTA", "Ideogram เครดิตหมด → แจ้ง QUOTA")
            nokey = server.Ctx(os.path.join(tmp, "o2"), ideogram=Ideogram("", base=fi.base),
                               worker=ImageWorker(broker=fb, ideogram=Ideogram(""), root=drive, env={}))
            nrun = web.AppRunner(server.make_app(nokey))
            await nrun.setup()
            nport = free_port()
            await web.TCPSite(nrun, "127.0.0.1", nport).start()
            async with s.post(f"http://127.0.0.1:{nport}/api/generate", json={"prompt": "x", "box": "Object"}) as r:
                ok(r.status == 503, "ไม่มี IDEOGRAM_API_KEY → 503 พร้อมคำแนะนำ")
            async with s.post(f"http://127.0.0.1:{nport}/api/autoflow", json={"enabled": True}) as r:
                ok(r.status == 400, "เปิด AutoFlow ไม่ได้ถ้ายังไม่ตั้ง Secrets")
            await nrun.cleanup()

            print("— AutoFlow")
            w.enabled = True
            n0 = len(fi.reqs)
            fb.jobs.append(job("J1", pid, ["char_mali", "obj_umbrella", "loc_soi"]))
            res = await w.tick()
            reqs = fi.reqs[n0:]
            ok(res == "job" and len(reqs) == 3, "claim gen_references แล้วเจนครบ 3 ภาพ")
            c, o, l = fb.ref("char_mali"), fb.ref("obj_umbrella"), fb.ref("loc_soi")
            ok(all(x["status"] == "ready" and x["source"] == "ideogram_4.6" and x["attempts"] == 1 for x in (c, o, l)),
               "references → ready (source ideogram_4.6, attempts)")
            ok(c["path"] == "03_References/Character/char_mali.png" and o["path"] == "03_References/Object/obj_umbrella.png"
               and l["path"] == "03_References/Location/loc_soi.png"
               and all(os.path.exists(os.path.join(pdir, x["path"])) for x in (c, o, l)),
               "ภาพลง 03_References/Character|Object|Location/")
            ok(not glob.glob(os.path.join(drive, "**", "*.part"), recursive=True), "ไม่มี .part ค้างบน Drive")
            ok(reqs[0]["magic_prompt"] == "off" and "gray" in reqs[0]["prompt"] and "white background" not in reqs[0]["prompt"]
               and reqs[0]["size"] == "1536x864", "AutoFlow Character: Magic Prompt off, พื้นเทา, ตัวเต็ม + หน้าใกล้")
            ok(reqs[2]["size"] == "864x1536" and "no people" in reqs[2]["prompt"], "AutoFlow Location: 9:16 ตามโปรเจกต์")
            ok(c["ideogram"]["job_id"] == "J1" and c["ideogram"]["finished_at"] and isinstance(c["ideogram"]["seed"], int)
               and c["tag"] == "<Picture 1>", "บันทึก ideogram {prompt_en, seed, job_id, finished_at}")
            gens = [cl for cl in fb.actions("patch") if any(r_["status"] == "generating" for r_ in cl[1]["ops"][0]["value"])]
            ok(gens and all(cl[2] and cl[1]["expected_rev"] for cl in fb.actions("patch")),
               "patch ผ่าน Broker พร้อม idempotency key + expected_rev (ตั้ง generating ก่อนเจน)")
            jd = fb.actions("job_done")[-1][1]
            ok(jd["result"]["done_ref_ids"] == ["char_mali", "obj_umbrella", "loc_soi"] and "error" not in jd,
               "job_done รายงาน done_ref_ids")

            # regen with text → edit from the approved image
            fb.ref("char_mali").update(status="missing", ideogram=dict(c["ideogram"], prompt_en="make the raincoat green"))
            fb.conflict_once = True
            n0 = len(fi.reqs)
            fb.jobs.append(job("J2", pid, ["char_mali"], new_seed=True))
            await w.tick()
            req = fi.reqs[n0]
            c = fb.ref("char_mali")
            ok(req["images"] and req["images"][0]["filename"] == "char_mali.png" and req["size"] == "source"
               and "make the raincoat green" in req["prompt"] and c["status"] == "ready" and c["attempts"] == 2,
               "regen พร้อมข้อความ → Edit จากภาพที่อนุมัติแล้ว (ส่งภาพเดิมเข้า Ideogram 4.6)")
            ok(w.stats["refs_edited"] == 1, "rev ชน (CONFLICT) → อ่าน manifest ใหม่แล้ว patch ซ้ำได้")
            hist = os.path.join(drive, "Projects", pid, "03_References", "Character", "_history", "char_mali_v1.png")
            ok(os.path.exists(hist) and open(hist, "rb").read() == PNG,
               "เจนใหม่ไม่ทับภาพเดิมทิ้ง: เก็บรุ่นก่อนไว้ที่ 03_References/Character/_history/char_mali_v1.png")

            # Ideogram 429 / 5xx ชั่วคราว → ลองใหม่อัตโนมัติ (AUTH / QUOTA ไม่ลองซ้ำ)
            fb.ref("loc_soi").update(status="queued")
            fi.fail_next, fi.fail_left = 429, 1
            h0 = fi.hits
            fb.jobs.append(job("J2b", pid, ["loc_soi"]))
            await w.tick()
            ok(fb.ref("loc_soi")["status"] == "ready" and fi.hits - h0 == 2,
               "Ideogram 429 (rate limit) ชั่วคราว → รอแล้วลองใหม่สำเร็จ ไม่ทำให้งานล้ม")

            # failure → missing + job error
            fb.ref("obj_umbrella").update(status="queued")
            fi.fail_next, fi.fail_left = 500, 3
            fb.jobs.append(job("J3", pid, ["obj_umbrella"]))
            await w.tick()
            o = fb.ref("obj_umbrella")
            jd = fb.actions("job_done")[-1][1]
            ok(o["status"] == "missing" and o["attempts"] == 2 and jd["error"]["code"] == "API_ERROR",
               "Ideogram ล้ม 3 รอบติด (5xx) → คืน missing (attempts +1) และ job_done แจ้ง error (ไม่ค้างที่ generating)")

            # manual busy → no claim
            ctx.busy = 1
            nc = len(fb.actions("claim"))
            ok(await w.tick() == "manual" and len(fb.actions("claim")) == nc, "หน้า Manual กำลังเจน → AutoFlow ไม่ claim งาน")
            ctx.busy = 0

            # broker down → events
            from autoflow_broker import BrokerClient
            ev = os.path.join(drive, "_System", "events")
            dead = BrokerClient(f"http://127.0.0.1:{free_port()}/x", "T", secret="s", events_dir=ev, retries=1, actor="colab_image")
            r = dead.call_or_event("patch", {"project_id": pid, "ops": []}, "J9:loc:ready:1")
            ev_files = os.listdir(ev)
            ok(r["outbox"] and len(ev_files) == 1 and json.load(open(r["outbox"]))["actor"] == "colab_image",
               "Broker ล่ม → ไฟล์เหตุการณ์ใน _System/events/ (actor colab_image)")
    finally:
        await w.stop()
        await srun.cleanup()
        await irun.cleanup()


async def main():
    tmp = tempfile.mkdtemp(prefix="rmb_img_")
    try:
        test_prompts()
        await test_all(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"ALL OK ({N} checks)")


if __name__ == "__main__":
    asyncio.run(main())
