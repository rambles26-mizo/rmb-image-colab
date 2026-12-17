"""เชื่อม Gemini API (ไม่บังคับ) ช่วยงานข้อความ เพื่อไม่ต้องใช้ VRAM บน Colab

คีย์มาจาก environment variable GEMINI_API_KEY ซึ่ง Notebook อ่านจาก Colab Secrets แล้วส่งให้ตอนเปิด Studio
ไม่มีคีย์ = ปุ่ม AI เป็นสีเทา ส่วนอื่นทำงานปกติ (ปุ่มแปลไทยใช้ Google Translate ธรรมดาแทน)
ใช้ได้ทั้งบน T4: แทน Magic Prompt (Qwen3-VL) ที่ช้ามากบน T4
"""
from __future__ import annotations

import os
import re
import time

DEFAULT_MODEL = "gemini-3.8-flash"
_SECRET = re.compile(r"(api[_-]?key|token|secret|password)\s*[=:]\s*\S+", re.I)
_URL_TOKEN = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@")
_HF = re.compile(r"hf_[A-Za-z0-9]{8,}")


class GeminiUnavailable(RuntimeError):
    pass


class Gemini:
    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}
        self.model = os.environ.get("RMB_GEMINI_MODEL") or cfg.get("model") or DEFAULT_MODEL
        self.diagnose_lines = int(cfg.get("diagnose_lines", 50))
        self._client = None
        self._health = None

    @property
    def enabled(self) -> bool:
        return bool(os.environ.get("GEMINI_API_KEY", "").strip())

    def status(self) -> dict:
        return {"enabled": self.enabled, "model": self.model}

    def health(self, max_age: float = 600) -> dict:
        if not self.enabled:
            return {"state": "off", "text": "ไม่มี GEMINI_API_KEY"}
        if self._health and time.time() - self._health[0] < max_age:
            return self._health[1]
        try:
            self._c().models.get(model=self.model)
            res = {"state": "ok", "text": f"พร้อม · {self.model}"}
        except Exception as e:  # noqa: BLE001
            res = {"state": "bad", "text": f"{type(e).__name__}: {str(e)[:120]}"}
        self._health = (time.time(), res)
        return res

    def _c(self):
        if not self.enabled:
            raise GeminiUnavailable("ยังไม่ได้ตั้ง GEMINI_API_KEY ใน Colab Secrets")
        if self._client is None:
            from google import genai
            self._client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip())
        return self._client

    def _generate(self, contents, *, temperature=0.6) -> str:
        from google.genai import types
        cfg = types.GenerateContentConfig(temperature=temperature)
        try:
            resp = self._c().models.generate_content(model=self.model, contents=contents, config=cfg)
        except Exception as e:  # noqa: BLE001
            self.record(e)
            raise
        self.record(None)
        return (resp.text or "").strip()

    def record(self, err: Exception | None) -> dict:
        """ไฟ Gemini ตามผลการเรียกจริงครั้งล่าสุด: ok = เขียว, warn = ส้ม (โควตา/เครือข่ายชั่วคราว), bad = แดง (คีย์/สิทธิ์/รุ่นผิด)"""
        if err is None:
            res = {"state": "ok", "text": f"เรียกสำเร็จ · {self.model}", "via": "call"}
        else:
            msg = f"{type(err).__name__}: {str(err)[:160]}"
            transient = re.search(r"\b(429|500|502|503|504)\b|quota|exhaust|timeout|timed out|unavailable|connection",
                                  msg, re.I)
            res = {"state": "warn" if transient else "bad", "text": msg, "via": "call"}
        self._health = (time.time(), res)
        return res

    def enhance(self, text: str, *, style: str, mode: str) -> str:
        """แปล/เรียบเรียงคำสั่งภาษาไทยเป็น prompt ภาษาอังกฤษตามสไตล์ของ preset"""
        instr = (
            "You write prompts for the Ideogram 4.6 image model.\n"
            f"Target guidance: {style}\nMode: {mode} ({'edit an existing picture' if mode == 'edit' else 'new picture'}).\n"
            "Rewrite the user's text (often Thai) as a production-ready English prompt that follows the guidance. "
            "Text that must be rendered inside the picture stays in its original language inside double quotes. "
            "Keep references such as 'image 2' exactly. Return only the prompt, no explanation.\n\n"
            f"User text:\n{text}")
        return self._generate(instr)

    @staticmethod
    def scrub(lines: list[str]) -> list[str]:
        out = []
        for ln in lines:
            ln = _URL_TOKEN.sub(r"\1***@", ln)
            ln = _SECRET.sub(r"\1=***", ln)
            ln = _HF.sub("hf_***", ln)
            ln = re.sub(r"/content/drive/MyDrive/[^\s'\"]*", "<drive>/…", ln)
            out.append(ln)
        return out

    def diagnose(self, lines: list[str], context: str = "") -> str:
        lines = self.scrub(lines[-self.diagnose_lines:])
        instr = (
            "You help a Thai user running ComfyUI (Ideogram 4.6 INT8, Qwen3-VL-8B text encoder) on Google Colab "
            "(GPU L4 24GB, High-RAM) through a custom web UI. Read the log and answer in Thai, short and practical:\n"
            "สาเหตุ: (1-2 ประโยค)\nวิธีแก้: (สูงสุด 4 ข้อ เช่น ลด MP, ลดจำนวนภาพอ้างอิง, ปิด Magic Prompt, "
            "--reserve-vram 1, โหลดไฟล์ที่ขาดในขั้นที่ 3, อัปเดต ComfyUI ≥ 0.48.0 ในขั้นที่ 2)\n"
            "If the log shows no error, say so.\n"
            f"Context: {context}\n\nLOG:\n" + "\n".join(lines))
        return self._generate(instr, temperature=0.2)
