"""Send to Video Studio: คัดลอกภาพไปยัง RMB_Video_Source/refmods/from_image/

Video Studio ใช้ refmods/ เป็น input ของ ComfyUI และสแกนโฟลเดอร์ย่อยอยู่แล้ว ภาพจึงโผล่ในรายการ
ภาพอ้างอิงของ Ref2VA / FL2VA ทันทีโดยไม่ต้องแก้โค้ดฝั่งวิดีโอ
ไฟล์ .json ข้างภาพเก็บ prompt / seed / ที่มา ไว้ดูย้อนหลัง
"""
from __future__ import annotations

import json
import os
import re
import time

import imaging

VIDEO_SIZES = {"16:9": (1920, 1088), "9:16": (1088, 1920), "21:9": (2208, 960), "1:1": (1440, 1440)}


def safe_stem(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9ก-๙_-]+", "_", text or "").strip("_")
    return s[:40] or "image"


def send(src_path: str, dest_dir: str, *, meta: dict, fit: str | None = None) -> dict:
    video_root = os.path.dirname(os.path.dirname(dest_dir.rstrip("/")))
    if not os.path.isdir(video_root):
        raise FileNotFoundError(f"ไม่พบโฟลเดอร์ Video Studio: {video_root} (ยังไม่เคยรัน rmb-video-colab ขั้นที่ 1?)")
    os.makedirs(dest_dir, exist_ok=True)
    with open(src_path, "rb") as fh:
        data = fh.read()
    if fit in VIDEO_SIZES:
        data = imaging.resize_to(data, *VIDEO_SIZES[fit])
    stem = f"{safe_stem(meta.get('prompt', ''))}_{meta.get('seed', 'x')}"
    name = stem + (f"_{fit.replace(':', 'x')}" if fit in VIDEO_SIZES else "") + ".png"
    dest = os.path.join(dest_dir, name)
    n = 2
    while os.path.exists(dest):
        dest = os.path.join(dest_dir, f"{os.path.splitext(name)[0]}-{n}.png")
        n += 1
    tmp = dest + ".part"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, dest)
    with open(os.path.splitext(dest)[0] + ".json", "w", encoding="utf-8") as fh:
        json.dump(dict(meta, sent_at=time.strftime("%Y-%m-%d %H:%M:%S"), from_project="RMB Image Studio"),
                  fh, ensure_ascii=False, indent=1)
    rel = os.path.relpath(dest, os.path.dirname(dest_dir.rstrip("/")))
    return {"path": dest, "refmods_name": rel.replace(os.sep, "/")}
