# 🖼️ RMB Image Studio (Google Colab)

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/rambles26-mizo/rmb-image-colab/blob/main/rmb_image_studio.ipynb)

สตูดิโอภาพนิ่งบน Google Colab ใช้ **Ideogram 4.6 dev (INT8)** ผ่าน **ComfyUI API (v0.48.0 ขึ้นไป)** หน้าเว็บธีม **Dark Neon Punk** ภาษาไทย/อังกฤษ โปรเจกต์พี่น้องของ [rmb-video-colab](https://github.com/rambles26-mizo/rmb-video-colab) ใช้โฟลเดอร์โมเดลและ Compute Units ledger ร่วมกัน

> แนะนำ **GPU L4 + High-RAM** (A100 ได้) T4 ใช้ได้แบบจำกัด (1 MP, ภาพรวม 2 ภาพ, Magic Prompt ปิดเป็นค่าเริ่มต้น)
> **สัญญาอนุญาต:** น้ำหนักโมเดลอยู่ภายใต้ [Ideogram 4.6 Non-Commercial](https://huggingface.co/ideogram-ai/Ideogram-4.6-dev-Comfy/blob/main/model_licenses/LICENSE-IDEOGRAM-4-6-NON-COMMERCIAL) ใช้ได้แบบไม่ใช่เชิงพาณิชย์ และใช้เชิงพาณิชย์ได้ถ้ารายได้รวมต่อปี (รวมบริษัทในเครือ) ต่ำกว่า US$1M การเปิดให้คนอื่นใช้โมเดลเป็น API หรือบริการโฮสต์ไม่ครอบคลุม (ต้องทำสัญญาแยกกับ Ideogram) สัญญายังกำหนดสิ่งที่ทำได้กับภาพที่สร้างด้วย อ่านก่อนนำไปใช้งาน
> ด้วยเหตุนี้ **อย่าแชร์ลิงก์ Studio ให้คนอื่นใช้** ลิงก์นี้มีไว้ใช้เองคนเดียว

## สองโหมด
| โหมด | ทำอะไร |
|---|---|
| **Generate (T2I)** | ข้อความเป็นภาพ 12 สเต็ป ไม่มี CFG (Ideogram 4 Scheduler mu 1.25 / std 2.25 / alpha 0.25) เลือกสัดส่วน 8 แบบ และ 1 / 2 / 4 MP, batch 1–4 (A/B) |
| **Precise Edit** | image 1 = ภาพที่จะแก้ + ภาพอ้างอิง image 2–5 (Set Reference Multi Latent, งบ 20,480 token) แล้ว **Snapback** คืนพิกเซลที่ไม่ได้แก้จากต้นฉบับ แก้ต่อทีละบรรทัดแบบ chain ได้ |

**Magic Prompt**: LoRA ต่อกับ text encoder `qwen3vl_8b` ผ่าน Load LoRA แล้วโหนด Ideogram 4.6 Magic Prompt ขยาย prompt สั้นเป็น JSON caption (โหมด Edit ส่งภาพอ้างอิงเข้าโหนดนี้ด้วย) caption ที่ได้ถูก encode ด้วย `qwen3vl_8b` **ตัวที่ไม่มี LoRA** ตามที่ model card กำหนด กด "ดู caption ก่อน" เพื่อแก้แล้วเรนเดอร์ด้วยข้อความนั้นตรง ๆ

## เริ่มใช้งาน
1. เปิด https://huggingface.co/ideogram-ai/Ideogram-4.6-dev-Comfy แล้วกด **Agree** (gated repo)
2. ใส่ Colab Secrets (ไอคอนกุญแจ 🔑 → เปิด Notebook access)

   | Secret | ใช้ทำอะไร |
   |---|---|
   | `HF_TOKEN` | **จำเป็น** โหลดโมเดล (token สิทธิ์ Read จาก https://huggingface.co/settings/tokens) |
   | `GITHUB_TOKEN` | ดึงโค้ดจาก repo นี้ (private) |
   | `GEMINI_API_KEY` | ไม่บังคับ: ✨ แปลไทยเป็น prompt และ AI Diagnose (ไม่มีจะใช้ Google Translate) |
   | `RMB_WEBHOOK_URL` | ไม่บังคับ: แจ้งเตือนงานเสร็จ / ลิงก์ใหม่ |

   ไม่มีช่องกรอก token ในเซลล์ ทุกคีย์อ่านจาก Secrets และไม่ถูกพิมพ์ลง log
3. **Open in Colab** → Runtime → L4 + High-RAM → รันตามลำดับ
   - ครั้งแรก: 0 → 1 → 2 → 3 (โหลดโมเดล ~20 GB)
   - ทุกครั้ง: 0 → 1 → 2 → 4 → 5 แล้วคลิกลิงก์ 🖼️ RMB Image Studio
   - ก่อนปิด: 7

## โฟลเดอร์บน Drive
```
MyDrive/ComfyUI/
├── models/                       ← โมเดลกลาง (โหลดใหม่ลงที่นี่)
│   ├── diffusion_models/ideogram_4.6_int8_convrot.safetensors      9.59 GB
│   ├── text_encoders/qwen3vl_8b_int8_convrot.safetensors           9.35 GB
│   ├── loras/qwen3vl_8b_ideogram_4.6_magic_prompt_lora_bf16.safetensors  0.84 GB
│   └── vae/flux2-vae.safetensors                                    0.34 GB
├── colab_cu_ledger.json          ← CU ledger เดียวกับ Video / Music
├── RMB_Video_Source/
│   ├── models/                   ← อ่านอย่างเดียว (มีไฟล์ชื่อเดียวกันแล้วจะไม่โหลดซ้ำ)
│   └── refmods/from_image/       ← ปุ่ม "ส่งเข้า Video Studio" วางภาพไว้ที่นี่
└── RMB_Image_Source/             ← WORK_DIR
    ├── inputs/    (uploads/, from_output/, chain/)
    ├── outputs/   (YYYY-MM-DD/*.png + .json ของแต่ละภาพ)
    ├── workflows/ (คัดลอกจาก repo ครั้งแรก แก้เองได้ Studio ใช้ไฟล์ที่นี่ก่อน)
    ├── comfy_user/
    └── models_registry.local.yaml (ไม่บังคับ: merge ทับ registry)
```

## โครงสร้าง repo
```
rmb_image_studio.ipynb        Notebook ขั้นที่ 0–7
config/models_registry.yaml   sources → files → bundles → presets (+ storage, guard, bridge, chips)
workflows/                    ComfyUI API format แปลงจาก image_ideogram_4_6_aio.json
  ideogram46_t2i.json           T2I + Magic Prompt (switch)
  ideogram46_edit.json          Precise Edit: source + Reference Multi Latent + Snapback
  ideogram46_magic_prompt.json  เฉพาะ Magic Prompt (ปุ่มดู caption ก่อน)
studio/
  server.py           aiohttp :7870 (API + /ws/live + /comfy proxy)
  workflow_builder.py แก้โหนด "RMB:<tag>", เพิ่ม image 2–5, ตัด Magic Prompt / Snapback ที่ปิด
  jobs.py             คิวงาน, batch A/B, chain, ไฟล์ .json ข้างภาพ
  registry.py hf.py imaging.py bridge.py models.py stats.py gemini.py monitor.py comfy_client.py notify.py
  static/             index.html, app.js, i18n.js (TH/EN), style.css (Punk / Light)
shared/cu_ledger.py   สำเนาตรงทุกไบต์จาก rmb-video-colab (tests ตรวจ sha256)
tests/                registry, workflows (ตรวจชื่อ input ตาม ComfyUI v0.48.0), ledger, server end-to-end
```

## หน้าเว็บ (v1.1.0 · โทนเดียวกับ rmb-video-colab v2.9)
- **แถบบน**: Studio / Dashboard, ป้ายสถานะงาน, 🎬 **RMB Video** (URL ตั้งใน ⚙), 📜 **Live Log** (จุดแดงเมื่อมี error ใหม่), ⚙ ตั้งค่า (TH/EN, Punk/Light, URL ของ RMB Video, ครอปเริ่มต้น, ล้าง VRAM หลังงาน) และเส้น progress บาง ๆ ใต้แถบระหว่างเรนเดอร์
- **แถบสถานะ (แถวที่ 2)**: ไฟ **Drive / ComfyUI / L4 / Gemini** (+HF) ตามผลจริง เขียว = ใช้ได้ (กะพริบ = กำลังทำงาน), ส้ม = มีปัญหา (Drive ช้า/ใกล้เต็ม, สาย WebSocket หลุด, VRAM > 92%, Gemini โควตา/เครือข่าย), แดง = ใช้ไม่ได้, เทา = ยังไม่ได้ตั้ง · **System RAM / GPU VRAM** สด + ปุ่ม **🧹 เคลียร์ VRAM** (`/free` ของ ComfyUI กดไม่ได้ระหว่างเรนเดอร์) · ยอด CU
- **จุดสีหน้าหัวการ์ด**: เขียวกะพริบ = กำลังทำงาน, ม่วง = พร้อมใช้, ส้ม = ไฟล์ไม่ครบ/ตั้งค่าขาด (โมเดลขาด, ยังไม่มี image 1, token เกินงบ, prompt ว่าง, caption JSON ผิด, LoRA ของ Magic Prompt ขาด, ไม่พบโมเดล Upscale)
- **Step Line**: `เตรียมข้อมูล / Magic Prompt → โหลดโมเดล → เรนเดอร์ (Step X/Y) → บันทึกภาพ` + % + เวลา + ETA, ขั้นที่ ComfyUI แคชไว้ขึ้น ✓ เส้นประ, พับ-กาง Live Log ของงานนั้นได้
- **แผงซ้าย**: Generate / Precise Edit (Alt+1 / Alt+2), preset + สถานะไฟล์, image 1–5, token, chips, TH→EN (Gemini ล่ม → Google Translate อัตโนมัติ), Magic Prompt + **ตัวแก้ caption JSON** (ตรวจ JSON สด บอกบรรทัดที่ผิด, จัดรูป/บรรทัดเดียว, ↺ คืนค่า, 🎲 seed ใหม่, แก้ทีละช่อง, ประวัติ 10 อันล่าสุด, เตือนเมื่อ prompt เปลี่ยนหลังได้ caption, Tab ย่อหน้าได้), สัดส่วน / MP, batch, seed, Snapback, ปุ่ม GENERATE ติดขอบล่างบนจอเล็ก
- **เวที**: ใช้ค่าเดิม, แก้ภาพนี้ (E), **✨ Upscale** (U), **📤 ส่งเข้า RMB Video** (V), ดาวน์โหลด, ★, **🗑 ลบ** (Delete) + ป้าย "ส่งเข้า Video แล้ว · @tag"
- **คลังภาพ**: ทั้งหมด / ★ / ✨ อัพสเกลแล้ว / 📤 ส่งแล้ว / inputs · ปุ่ม ✨ 📤 🗑 บนภาพย่อ (มือถือแสดงตลอด) · ไอคอน 🎬 = ส่งเข้า Video แล้ว
- **Dashboard**: GPU, RAM, Drive, CU, ไฟล์โมเดล, ประวัติงาน + 🗑 ลบการ์ด, "แสดงรายการที่ซ่อน"
- คีย์ลัด: Ctrl+Enter เรนเดอร์, Space ค้างดูภาพก่อนแก้, 1–4 เลือกภาพ, E แก้ต่อ, U อัพสเกล, V ส่งเข้า Video, Delete ลบ, L เปิด Live Log, Esc ปิด

### 🗑 ลบ 2 ขั้นตอน
ขั้นที่ 1 เลือกวิธี (เห็นภาพย่อ + ชื่อไฟล์) → ขั้นที่ 2 ยืนยัน
- **ซ่อนจากหน้าเว็บ**: จำใน `RMB_Image_Source/hidden_history.json` ไฟล์บน Drive ยังอยู่ เรียกคืนได้ที่ Dashboard
- **ลบถาวรจาก Drive**: ลบภาพ + `.json` ข้างภาพ เฉพาะไฟล์ภาพใต้ `RMB_Image_Source/outputs/` (server ปฏิเสธ path นอกโฟลเดอร์นี้, `.trash/`, ไฟล์ซ่อน และงานที่กำลังทำ)

### 📤 ส่งเข้า RMB Video (Google Drive handoff)
คัดลอกไป `MyDrive/ComfyUI/RMB_Video_Source/refmods/from_image/` ใส่ `@tag` ได้ (เช่น `alice` → `alice.png` แล้วพิมพ์ `@alice` ใน Video Studio) ถ้าชื่อซ้ำจะถามว่า **แทนที่** หรือ **เติม timestamp** ไม่ใส่ tag = ตั้งชื่อจาก prompt + seed + timestamp ไม่ซ้ำ ครอป 16:9 / 9:16 / 21:9 / 1:1 ได้ · ประวัติการส่งเก็บใน `.json` ข้างภาพ (ป้าย "ส่งเข้า Video แล้ว")

### ✨ Upscale Image (ใช้โมเดลร่วมกับ rmb-video-colab)
- 4x-UltraSharp ค้นตามลำดับ `MyDrive/ComfyUI/models/upscale_models/` → `RMB_Video_Source/models/upscale_models/` ถ้า Video Studio โหลดไว้แล้วใช้ไฟล์นั้นเลย (Notebook ขั้นที่ 3 ติ๊ก `upscale_ultrasharp` โหลดเฉพาะเมื่อไม่มีที่ไหนเลย)
- ×2 (ขยาย 4x แล้วย่อ lanczos) หรือ ×4 · ผลลัพธ์เกิน 36 MP ลด factor ให้เอง · บันทึกเป็น `<ชื่อเดิม>_UP-x2_UltraSharp_*.png` ใน `outputs/`
- VRAM บน L4: ถ้า Ideogram/Qwen3-VL ยังค้าง (VRAM ≥ 4 GB หรืองานก่อนหน้าเป็น Ideogram) เรียก `/free` ก่อนรัน ComfyUI อัพสเกลทีละ tile 512 px และลด tile เองเมื่อ VRAM ไม่พอ
- ติ๊ก "ส่งเข้า RMB Video ทันทีหลังอัพสเกล" (+@tag) เพื่อส่งภาพความละเอียดสูงไป `refmods/from_image/` ต่อทันที

## ทดสอบ
```
pip install -r requirements.txt pytest
python -m pytest tests
```
`test_server.py` ใช้ ComfyUI จำลอง (ไม่ต้องมี GPU) ที่ตรวจทุก prompt ตาม schema ของโหนดใน `tests/schemas.py`
