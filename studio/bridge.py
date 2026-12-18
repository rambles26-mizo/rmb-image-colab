"""📤 ส่งเข้า RMB Video (Google Drive Handoff): คัดลอกภาพไปยัง RMB_Video_Source/refmods/from_image/

Video Studio ใช้ refmods/ เป็น input ของ ComfyUI และสแกนโฟลเดอร์ย่อยอยู่แล้ว ภาพจึงโผล่ในรายการ
ภาพอ้างอิงของ Ref2VA / FL2VA ทันทีโดยไม่ต้องแก้โค้ดฝั่งวิดีโอ และเรียกใน Prompt ได้ด้วย @ชื่อไฟล์
(Video Studio จับคู่ @ชื่อ กับชื่อไฟล์ใน refmods/ ไม่สนนามสกุล ตัวพิมพ์เล็ก/ใหญ่)

การตั้งชื่อ
- ใส่ @tag สั้น ๆ → from_image/<tag>.png (ถ้าชื่อซ้ำ: ถามก่อน แล้วเลือก "แทนที่" หรือ "เติม timestamp")
- ไม่ใส่ tag → <prompt สั้น>_<seed>_<YYYYmmdd-HHMMSS>.png (ไม่ซ้ำแน่นอน)
ไฟล์ .json ข้างภาพเก็บ prompt / seed / ที่มา ไว้ดูย้อนหลัง
"""
from __future__ import annotations

import json
import os
import re
import time

import imaging

VIDEO_SIZES = {"16:9": (1920, 1088), "9:16": (1088, 1920), "21:9": (2208, 960), "1:1": (1440, 1440)}
TAG_RE = re.compile(r"[^A-Za-z0-9ก-๙_-]+")      # ตรงกับ @mention ของ Video Studio: @([\w\-ก-๙]+)


class NameExists(FileExistsError):
    def __init__(self, name: str):
        super().__init__(name)
        self.name = name


def safe_stem(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9ก-๙_-]+", "_", text or "").strip("_")
    return s[:40] or "image"


def clean_tag(tag: str | None) -> str:
    """'@Alice Red!' → 'Alice_Red' (ว่าง = ไม่ใช้ tag)"""
    s = TAG_RE.sub("_", (tag or "").strip().lstrip("@")).strip("_-")
    return s[:32]


def video_root(dest_dir: str) -> str:
    return os.path.dirname(os.path.dirname(dest_dir.rstrip("/")))


def send(src_path: str, dest_dir: str, *, meta: dict, fit: str | None = None, tag: str | None = None,
         on_exists: str = "ask") -> dict:
    """on_exists (ใช้เมื่อมี tag และชื่อซ้ำ): ask = ยก NameExists, replace = เขียนทับ, stamp = เติม timestamp"""
    root = video_root(dest_dir)
    if not os.path.isdir(root):
        raise FileNotFoundError(f"ไม่พบโฟลเดอร์ Video Studio: {root} (ยังไม่เคยรัน rmb-video-colab ขั้นที่ 1?)")
    os.makedirs(dest_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    tag = clean_tag(tag)
    fit = fit if fit in VIDEO_SIZES else None
    if tag:
        name = f"{tag}.png"
        if _exists(dest_dir, tag):
            if on_exists == "replace":
                _remove_same_stem(dest_dir, tag)
            elif on_exists == "stamp":
                name = f"{tag}_{stamp}.png"
            else:
                raise NameExists(name)
    else:
        name = f"{safe_stem(meta.get('prompt', ''))}_{meta.get('seed', 'x')}_{stamp}" + \
               (f"_{fit.replace(':', 'x')}" if fit else "") + ".png"
    dest = os.path.join(dest_dir, name)
    n = 2
    while os.path.exists(dest) and not (tag and on_exists == "replace"):
        dest = os.path.join(dest_dir, f"{os.path.splitext(name)[0]}-{n}.png")
        n += 1
    with open(src_path, "rb") as fh:
        data = fh.read()
    if fit:
        data = imaging.resize_to(data, *VIDEO_SIZES[fit])
    elif not src_path.lower().endswith(".png"):
        data = imaging.to_png(data)
    tmp = dest + ".part"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, dest)
    stem = os.path.splitext(os.path.basename(dest))[0]
    with open(os.path.splitext(dest)[0] + ".json", "w", encoding="utf-8") as fh:
        json.dump(dict(meta, sent_at=time.strftime("%Y-%m-%d %H:%M:%S"), from_project="RMB Image Studio",
                       tag=tag or None, fit=fit), fh, ensure_ascii=False, indent=1)
    rel = os.path.relpath(dest, os.path.dirname(dest_dir.rstrip("/")))
    return {"path": dest, "refmods_name": rel.replace(os.sep, "/"), "name": os.path.basename(dest),
            "mention": "@" + stem, "tag": tag or None, "fit": fit}


def _exists(dest_dir: str, stem: str) -> bool:
    low = stem.lower()
    try:
        return any(os.path.splitext(f)[0].lower() == low and f.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
                   for f in os.listdir(dest_dir))
    except OSError:
        return False


def _remove_same_stem(dest_dir: str, stem: str) -> None:
    """แทนที่: ลบภาพชื่อเดียวกัน (ทุกนามสกุลภาพ) ใน from_image/ เท่านั้น ให้ @tag ชี้ภาพใหม่ภาพเดียว"""
    low = stem.lower()
    for f in os.listdir(dest_dir):
        base, ext = os.path.splitext(f)
        if base.lower() == low and ext.lower() in (".png", ".jpg", ".jpeg", ".webp", ".json"):
            try:
                os.remove(os.path.join(dest_dir, f))
            except OSError:
                pass
