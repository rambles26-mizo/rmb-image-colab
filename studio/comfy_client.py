"""ตัวเชื่อม ComfyUI API แบบ async: ส่ง prompt, ฟัง WebSocket /ws เส้นเดียว, คำนวณ s/it + ETA"""
from __future__ import annotations

import asyncio
import json
import struct
import time
import uuid

import aiohttp


class ComfyError(RuntimeError):
    pass


class ComfyClient:
    def __init__(self, base_url: str):
        self.base = base_url.rstrip("/")
        self.client_id = "rmb-image-" + uuid.uuid4().hex[:8]
        self.session: aiohttp.ClientSession | None = None
        self.online = False
        self.ws_connected = False
        self.queue = {"running": 0, "pending": 0, "checked_at": 0}
        self.waiters: dict[str, asyncio.Future] = {}
        self.titles: dict[str, dict] = {}          # prompt_id -> {node_id: title}
        self.classes: dict[str, dict] = {}         # prompt_id -> {node_id: class_type} (บอกขั้นตอนในแถบ Progress)
        self.listeners: dict[str, object] = {}     # prompt_id -> callback(event)
        self.render = self._empty_render()
        self._step_times: list[float] = []
        self._tasks: list[asyncio.Task] = []
        self.preview = {"seq": 0, "data": None, "mime": "image/jpeg", "at": 0.0, "prompt_id": None}

    @staticmethod
    def _empty_render():
        return {"prompt_id": None, "node": None, "node_title": None, "step": 0, "steps": 0,
                "s_per_it": None, "eta_s": None, "started_at": None}

    # ------------------------------------------------------------ lifecycle
    async def start(self):
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
        self._tasks = [asyncio.create_task(self._ws_loop()), asyncio.create_task(self._queue_loop())]

    async def close(self):
        for t in self._tasks:
            t.cancel()
        if self.session:
            await self.session.close()

    # ------------------------------------------------------------ HTTP
    async def get(self, path: str, timeout: float = 15):
        async with self.session.get(self.base + path, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            if r.status >= 400:
                raise ComfyError(f"{path}: HTTP {r.status} {(await r.text())[:500]}")
            return await r.json(content_type=None)

    async def post(self, path: str, data: dict, timeout: float = 30):
        async with self.session.post(self.base + path, json=data, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            text = await r.text()
            if r.status >= 400:
                raise ComfyError(f"ComfyUI ตอบ {r.status}: {text[:2000]}")
            return json.loads(text) if text else None

    async def models(self, folder: str) -> list[str]:
        try:
            return await self.get(f"/models/{folder}", timeout=5) or []
        except Exception:
            return []

    async def has_node(self, class_type: str) -> bool | None:
        """True/False = ComfyUI มี/ไม่มีโหนดนี้, None = ถามไม่ได้ (ComfyUI ไม่ตอบ)"""
        try:
            info = await self.get(f"/object_info/{class_type}", timeout=10)
        except Exception:
            return None
        return bool(info) and class_type in info

    async def interrupt(self):
        await self.post("/interrupt", {})

    # ------------------------------------------------------------ run a prompt
    async def submit(self, prompt: dict) -> str:
        res = await self.post("/prompt", {"prompt": prompt, "client_id": self.client_id})
        pid = res["prompt_id"]
        self.titles[pid] = {k: v.get("_meta", {}).get("title") or v["class_type"] for k, v in prompt.items()}
        self.classes[pid] = {k: v["class_type"] for k, v in prompt.items()}
        self.waiters[pid] = asyncio.get_running_loop().create_future()
        return pid

    async def wait(self, pid: str, on_event=None) -> dict:
        """รอจนเสร็จ คืน outputs ของ history (ใช้ WebSocket เป็นหลัก และเช็ก /history สำรองทุก 5 วินาที)"""
        fut = self.waiters[pid]
        if on_event:
            self.listeners[pid] = on_event
        missing, offline_since = 0, None
        try:
            while not fut.done():
                try:
                    await asyncio.wait_for(asyncio.shield(fut), timeout=5)
                except asyncio.TimeoutError:
                    hist = await self._history(pid)
                    if hist is not None and not fut.done():
                        fut.set_result(hist)
                        break
                    # กู้คืนเมื่อ WebSocket หลุด: เช็กว่างานยังอยู่ในคิว ComfyUI ไหม (ถ้า ComfyUI รีสตาร์ท/ตายเพราะ RAM เต็ม งานจะหายไป)
                    state = await self._queue_state(pid)
                    if state is None:
                        offline_since = offline_since or time.time()
                        if time.time() - offline_since > 180:
                            raise ComfyError("ComfyUI ไม่ตอบเกิน 3 นาที (อาจหยุดทำงานเพราะ RAM/VRAM เต็ม) รันขั้นที่ 5 ใหม่")
                        continue
                    offline_since = None
                    missing = 0 if state else missing + 1
                    if missing >= 3:
                        raise ComfyError("งานหายจากคิวของ ComfyUI (ComfyUI อาจรีสตาร์ทหรือหน่วยความจำเต็ม) ลองเรนเดอร์ใหม่")
            result = fut.result()
            if isinstance(result, Exception):
                raise result
            if result is True or not isinstance(result, dict):
                for _ in range(20):
                    hist = await self._history(pid)
                    if hist is not None:
                        return hist
                    await asyncio.sleep(0.5)
                raise ComfyError("ไม่พบผลลัพธ์ใน history ของ ComfyUI")
            return result
        finally:
            self.waiters.pop(pid, None)
            self.titles.pop(pid, None)
            self.classes.pop(pid, None)
            self.listeners.pop(pid, None)

    async def _queue_state(self, pid: str):
        """True = ยังอยู่ในคิว/กำลังทำ, False = ไม่อยู่, None = ComfyUI ไม่ตอบ"""
        try:
            q = await self.get("/queue", timeout=5)
        except Exception:
            return None
        items = (q.get("queue_running") or []) + (q.get("queue_pending") or [])
        return any(len(it) > 1 and it[1] == pid for it in items)

    async def free(self) -> bool:
        """ล้างโมเดลออกจาก VRAM/RAM (เรียกระหว่างเปลี่ยนจากโมเดลหลักไปอัพสเกล) คืน True ถ้า ComfyUI รับคำสั่ง"""
        try:
            await self.post("/free", {"unload_models": True, "free_memory": True}, timeout=30)
            return True
        except Exception:
            return False

    async def _history(self, pid: str):
        try:
            h = await self.get(f"/history/{pid}", timeout=10)
        except Exception:
            return None
        if not h or pid not in h:
            return None
        st = h[pid].get("status", {})
        if st.get("status_str") == "error":
            err = next((m[1] for m in st.get("messages", []) if m[0] == "execution_error"), {})
            return ComfyError(f"{err.get('node_type')}: {str(err.get('exception_message', ''))[:1000]}")
        if st.get("completed") or h[pid].get("outputs"):
            return h[pid].get("outputs", {})
        return None

    # ------------------------------------------------------------ background loops
    async def _queue_loop(self):
        while True:
            try:
                q = await self.get("/queue", timeout=5)
                self.queue = {"running": len(q.get("queue_running", [])), "pending": len(q.get("queue_pending", [])),
                              "checked_at": time.time()}
                self.online = True
            except Exception:
                self.online = False
            await asyncio.sleep(2)

    async def _ws_loop(self):
        url = self.base.replace("http", "ws", 1) + f"/ws?clientId={self.client_id}"
        while True:
            try:
                async with self.session.ws_connect(url, heartbeat=20, timeout=aiohttp.ClientWSTimeout(ws_close=10)) as ws:
                    self.ws_connected = True
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            self._on_message(json.loads(msg.data))
                        elif msg.type == aiohttp.WSMsgType.BINARY:
                            self._on_binary(msg.data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            self.ws_connected = False
            await asyncio.sleep(3)

    def _on_binary(self, data: bytes):
        """ภาพพรีวิวระหว่างเรนเดอร์ (ComfyUI --preview-method auto)
        event 1: [type 4 ไบต์][ภาพ]  ·  event 4: [ความยาว metadata 4 ไบต์][metadata JSON][ภาพ]"""
        if len(data) < 8:
            return
        event = struct.unpack(">I", data[:4])[0]
        if event == 1:
            kind = struct.unpack(">I", data[4:8])[0]
            img, mime, pid = data[8:], "image/png" if kind == 2 else "image/jpeg", self.render.get("prompt_id")
        elif event == 4:
            n = struct.unpack(">I", data[4:8])[0]
            try:
                meta = json.loads(data[8:8 + n])
            except Exception:
                meta = {}
            img, mime, pid = data[8 + n:], meta.get("image_type", "image/jpeg"), meta.get("prompt_id")
        else:
            return
        if img:
            self.preview = {"seq": self.preview["seq"] + 1, "data": bytes(img), "mime": mime, "at": time.time(),
                            "prompt_id": pid}

    def _notify(self, pid, event):
        cb = self.listeners.get(pid)
        if cb:
            try:
                cb(event)
            except Exception:
                pass

    def _on_message(self, msg: dict):
        t, d = msg.get("type"), msg.get("data") or {}
        pid = d.get("prompt_id")
        r = self.render
        if t == "execution_start":
            self.render = self._empty_render() | {"prompt_id": pid, "started_at": time.time()}
            self._step_times = []
        elif t == "executing":
            node = d.get("node")
            if node is None:
                if pid in self.waiters and not self.waiters[pid].done():
                    self.waiters[pid].set_result(True)
                self.render = self._empty_render()
            else:
                r.update(prompt_id=pid or r["prompt_id"], node=node, step=0, steps=0,
                         node_title=self.titles.get(pid or r["prompt_id"], {}).get(str(node), str(node)))
                self._step_times = []
                self._notify(pid or r["prompt_id"], {"type": "node", "title": r["node_title"],
                                                     "class": self.classes.get(pid or r["prompt_id"], {}).get(str(node))})
        elif t == "progress":
            now = time.time()
            self._step_times.append(now)
            self._step_times = self._step_times[-12:]
            spi = None
            if len(self._step_times) >= 2:
                spi = (self._step_times[-1] - self._step_times[0]) / (len(self._step_times) - 1)
            value, mx = int(d.get("value", 0)), int(d.get("max", 0))
            r.update(step=value, steps=mx, s_per_it=round(spi, 2) if spi else None,
                     eta_s=round(spi * (mx - value)) if spi and mx else None)
            self._notify(pid or r["prompt_id"], {"type": "progress", "value": value, "max": mx})
        elif t == "execution_success":
            if pid in self.waiters and not self.waiters[pid].done():
                self.waiters[pid].set_result(True)
        elif t == "execution_error":
            if pid in self.waiters and not self.waiters[pid].done():
                self.waiters[pid].set_result(ComfyError(
                    f"{d.get('node_type')}: {str(d.get('exception_message', ''))[:1000]}"))
        elif t == "execution_interrupted":
            if pid in self.waiters and not self.waiters[pid].done():
                self.waiters[pid].set_result(ComfyError("ComfyUI ถูกหยุด (Interrupt)"))
            self.render = self._empty_render()
