"""เตรียมภาพก่อนส่งเข้า ComfyUI (Pillow) และคำนวณงบ reference tokens ของ Ideogram 4.6

- ทุกด้านต้องหาร 32 ลงตัว (ComfyUI ปัดลงในโหนด Resize อยู่แล้ว แต่ย่อที่นี่ก่อนจะได้ไม่ส่งภาพ 24 MP ขึ้น GPU)
- ภาพต้นฉบับ (SOURCE) ย่อไม่เกิน source_max_mp ภาพอ้างอิงอื่นไม่เกิน ref_max_mp
- 1 token ≈ 32×32 พิกเซล (Flux2 VAE ย่อ 16 เท่า + patch 2×2) งบรวมต่อรอบ 20,480 tokens
"""
from __future__ import annotations

import io
import math

from PIL import Image, ImageOps

PATCH = 32


def snap(v: float, multiple: int = PATCH) -> int:
    return max(multiple, int(v) // multiple * multiple)


def fit_size(w: int, h: int, max_mp: float, multiple: int = PATCH) -> tuple[int, int]:
    """ขนาดใหม่ที่ไม่เกิน max_mp ล้านพิกเซล (1 MP = 1024×1024) คงสัดส่วน และหาร multiple ลงตัว"""
    limit = max_mp * 1024 * 1024
    scale = min(1.0, math.sqrt(limit / float(w * h))) if w * h > 0 else 1.0
    return snap(w * scale, multiple), snap(h * scale, multiple)


def tokens(w: int, h: int, patch: int = PATCH) -> int:
    return (w // patch) * (h // patch)


def budget(sizes: list[tuple[int, int]], limit: int = 20480) -> dict:
    used = sum(tokens(w, h) for w, h in sizes)
    return {"used": used, "limit": limit, "ratio": round(used / limit, 3) if limit else 0, "ok": used <= limit}


def prepare(data: bytes, max_mp: float, multiple: int = PATCH) -> tuple[bytes, int, int]:
    """อ่านภาพ (หมุนตาม EXIF, ตัด alpha เป็นพื้นขาว) ย่อให้พอดีงบ แล้วคืน PNG + ขนาดใหม่"""
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    elif im.mode != "RGB":
        im = im.convert("RGB")
    w, h = fit_size(im.width, im.height, max_mp, multiple)
    if (w, h) != im.size:
        im = im.resize((w, h), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue(), w, h


def resize_to(data: bytes, w: int, h: int) -> bytes:
    """ย่อ/ขยายเป็นขนาดที่กำหนด (ใช้ตอนส่งภาพไป Video Studio ให้ตรงสัดส่วนวิดีโอ: ครอปกลางแล้วย่อ)"""
    im = Image.open(io.BytesIO(data)).convert("RGB")
    im = ImageOps.fit(im, (w, h), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def thumbnail(path: str, max_px: int = 512) -> bytes:
    im = Image.open(path)
    im.thumbnail((max_px, max_px))
    out = io.BytesIO()
    im.convert("RGB").save(out, format="JPEG", quality=82)
    return out.getvalue()


def to_png(data: bytes) -> bytes:
    im = Image.open(io.BytesIO(data))
    im = ImageOps.exif_transpose(im)
    out = io.BytesIO()
    im.convert("RGB").save(out, format="PNG")
    return out.getvalue()
