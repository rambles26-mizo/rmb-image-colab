"""Ideogram 4.6 API client (generate + edit) and the reference-image prompt rules of RMB AutoFlow.

Endpoint (Ideogram API, checked 2026-12):
    POST https://api.ideogram.ai/v2/image/generate/ideogram-4-6      header  Api-Key: <IDEOGRAM_API_KEY>
    JSON for text-only; multipart/form-data with `images` to edit (the first image is edited, the rest are references)
    body: prompt, magic_prompt (auto|on|off), size (auto|auto_2k|source|WxH, multiples of 32), quality, seed, num_images
    response: {"seed": .., "data": [{"url": .., "is_image_safe": .., "seed": .., "resolution": ..}]}
The image URL is short-lived, so the bytes are downloaded right away.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re

import aiohttp

API_BASE = os.environ.get("RMB_IDEOGRAM_BASE", "https://api.ideogram.ai").rstrip("/")
GENERATE_PATH = "/v2/image/generate/ideogram-4-6"
MODEL_TAG = "ideogram_4.6"
SEED_MAX = 2147483647

# Sizes (multiples of 32). Character sheets are wide so the full body and the close-up face fit side by side.
SIZES = {
    "Character": "1536x864",
    "Object": "1024x1024",
    "Location": {"16:9": "1536x864", "9:16": "864x1536"},
}
GRAY_BG = "plain flat neutral mid-gray studio background (#808080), seamless, no gradient"
LIGHT = "even soft studio lighting from the front, no harsh shadows"
NO_TEXT = "no text, no letters, no logos, no watermark"


class IdeogramError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.status = code, message, status


def size_for(box: str, aspect: str | None) -> str:
    s = SIZES.get(box, "1024x1024")
    if isinstance(s, dict):
        return s.get(aspect or "16:9", s["16:9"])
    return s


def magic_for(box: str) -> str:
    """Magic Prompt rewrites the wording: always off for Character sheets so the look stays exactly as written."""
    return "off" if box == "Character" else "auto"


def _strip_bg(text: str) -> str:
    # The storyboard prompt may ask for a white background; the sheet rule (gray) wins.
    text = re.sub(r"\bon an? (plain |pure |clean )?white (studio )?background\b", "", text, flags=re.I)
    text = re.sub(r"\b(plain |pure |clean )?white (studio )?background\b,?", "", text, flags=re.I)
    return re.sub(r"\s{2,}", " ", text).strip(" ,.")


def build_ref_prompt(box: str, base: str, description: str | None = None) -> str:
    """Prompt sent to Ideogram for one 03_References/ box (base = storyboard ideogram_prompt_en)."""
    base = _strip_bg((base or description or "").strip())
    if box == "Character":
        return (f"{base}. Character reference sheet of one single person on one image: a full-body standing view "
                f"(front and three-quarter) and a close-up head-and-shoulders portrait of the same face, same outfit, "
                f"{GRAY_BG}, {LIGHT}, realistic photographic style, sharp focus, {NO_TEXT}.")
    if box == "Object":
        return (f"{base}. Single object centered and fully visible, product reference photo, {GRAY_BG}, {LIGHT}, "
                f"sharp focus, {NO_TEXT}.")
    return (f"{base}. Empty location establishing shot, no people, cinematic natural light, wide angle, "
            f"realistic photographic style, {NO_TEXT}.")


def edit_prompt(instruction: str, box: str) -> str:
    keep = ("Keep the same person, face, outfit and layout (full body plus close-up) on the plain gray background."
            if box == "Character" else "Keep everything else unchanged.")
    return f"{instruction.strip().rstrip('.')}. {keep}"


def seed_for(ref_id: str, attempt: int, base_seed: int | None = None) -> int:
    if base_seed is not None and attempt <= 1:
        return int(base_seed) % SEED_MAX
    h = hashlib.sha256(f"{ref_id}:{attempt}:{base_seed}".encode()).hexdigest()
    return int(h[:8], 16) % SEED_MAX


def image_ext(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise IdeogramError("BAD_IMAGE", "Ideogram ส่งไฟล์ที่ไม่ใช่ภาพ PNG/JPEG/WEBP")


class Ideogram:
    TRANSIENT = ("RATE_LIMIT", "TIMEOUT", "NETWORK", "SERVER")

    def __init__(self, api_key: str | None = None, base: str | None = None, timeout: float = 300,
                 retries: int = 2, retry_delay: float = 3.0):
        self.api_key = api_key if api_key is not None else os.environ.get("IDEOGRAM_API_KEY", "")
        self.base = (base or API_BASE).rstrip("/")
        self.timeout = timeout
        self.retries = retries            # ลองใหม่เฉพาะปัญหาชั่วคราว (429 / 5xx / timeout / เน็ตหลุด)
        self.retry_delay = retry_delay    # รอ 3, 6 วินาที (คูณตามรอบ)
        self.calls = 0

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def generate(self, prompt: str, *, size: str = "auto", magic_prompt: str = "auto", seed: int | None = None,
                       quality: str = "high", images: list[tuple[str, bytes]] | None = None) -> dict:
        """Returns {"bytes", "ext", "seed", "url", "resolution"}. images = [(filename, bytes), ...] switches to edit.
        ปัญหาชั่วคราว (RATE_LIMIT / SERVER / TIMEOUT / NETWORK) ลองใหม่ได้ self.retries ครั้ง ส่วน AUTH / QUOTA / REJECTED ไม่ลองซ้ำ"""
        for i in range(self.retries + 1):
            try:
                return await self._generate_once(prompt, size=size, magic_prompt=magic_prompt, seed=seed,
                                                 quality=quality, images=images)
            except IdeogramError as e:
                if e.code not in self.TRANSIENT or i == self.retries:
                    raise
                await asyncio.sleep(self.retry_delay * (i + 1))
        raise IdeogramError("API_ERROR", "unreachable")  # pragma: no cover

    async def _generate_once(self, prompt: str, *, size: str, magic_prompt: str, seed: int | None,
                             quality: str, images: list[tuple[str, bytes]] | None) -> dict:
        try:
            return await self._request(prompt, size=size, magic_prompt=magic_prompt, seed=seed, quality=quality, images=images)
        except asyncio.TimeoutError:
            raise IdeogramError("TIMEOUT", f"Ideogram ไม่ตอบภายใน {self.timeout:.0f} วินาที") from None
        except aiohttp.ClientError as e:
            raise IdeogramError("NETWORK", f"เชื่อมต่อ Ideogram ไม่ได้: {type(e).__name__}: {e}"[:300]) from None

    async def _request(self, prompt: str, *, size: str, magic_prompt: str, seed: int | None,
                       quality: str, images: list[tuple[str, bytes]] | None) -> dict:
        if not self.enabled:
            raise IdeogramError("CONFIG", "ยังไม่ได้ตั้ง IDEOGRAM_API_KEY ใน Colab Secrets")
        if magic_prompt not in ("auto", "on", "off"):
            raise IdeogramError("BAD_INPUT", f"magic_prompt ต้องเป็น auto/on/off ไม่ใช่ {magic_prompt}")
        fields = {"prompt": prompt[:10000], "magic_prompt": magic_prompt, "size": size, "quality": quality, "num_images": 1}
        if seed is not None:
            fields["seed"] = int(seed) % SEED_MAX
        url = self.base + GENERATE_PATH
        headers = {"Api-Key": self.api_key}
        tmo = aiohttp.ClientTimeout(total=self.timeout)
        self.calls += 1
        async with aiohttp.ClientSession(timeout=tmo) as s:
            if images:
                form = aiohttp.FormData()
                for k, v in fields.items():
                    form.add_field(k, str(v))
                for name, data in images:
                    mime = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}[image_ext(data)]
                    form.add_field("images", data, filename=name, content_type=mime)
                req = s.post(url, data=form, headers=headers)
            else:
                req = s.post(url, json=fields, headers=headers)
            async with req as r:
                text = await r.text()
                if r.status >= 400:
                    code = {401: "AUTH", 402: "QUOTA", 422: "REJECTED", 429: "RATE_LIMIT"}.get(
                        r.status, "SERVER" if r.status >= 500 else "API_ERROR")
                    raise IdeogramError(code, f"Ideogram HTTP {r.status}: {text[:300]}", r.status)
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    raise IdeogramError("API_ERROR", f"Ideogram ตอบไม่ใช่ JSON: {text[:200]}") from None
            items = body.get("data") or []
            if not items:
                raise IdeogramError("API_ERROR", "Ideogram ไม่ได้ส่งภาพกลับมา")
            it = items[0]
            if it.get("is_image_safe") is False:
                raise IdeogramError("UNSAFE", "Ideogram ปัดภาพนี้ว่าไม่ปลอดภัย ลองแก้คำบรรยาย")
            async with s.get(it["url"]) as r:
                if r.status >= 400:
                    raise IdeogramError("API_ERROR", f"ดาวน์โหลดภาพจาก Ideogram ไม่ได้ (HTTP {r.status})")
                data = await r.read()
        return {"bytes": data, "ext": image_ext(data), "seed": int(it.get("seed", body.get("seed", seed or 0)) or 0),
                "url": it["url"], "resolution": it.get("resolution")}
