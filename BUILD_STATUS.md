# BUILD_STATUS

**สถานะ: 🟡 พร้อมรีวิว v1.1.0 (ยังไม่ได้ทดสอบบน GPU จริง)**

## v1.1.0 · UI/UX ให้ตรงกับ rmb-video-colab v2.9 (branch `claude/project-thread-r597ig` ต่อจาก PR #1)

| # | ส่วน | ไฟล์หลัก | สถานะ |
|---|---|---|---|
| 1 | ไฟ Drive / ComfyUI / L4 / Gemini ตามผลจริง, RAM/VRAM + 🧹 เคลียร์ VRAM, 📜 Live Log (ComfyUI / Server / งานนี้, ตามล่าสุด, ล้างจอ, จุดแดง), Step Line + % + เวลา | `server.py`, `jobs.py`, `comfy_client.py`, `gemini.py`, `static/*` | ✅ |
| 2 | 🗑 ลบ 2 ขั้นตอน (ซ่อน / ลบถาวรเฉพาะใต้ outputs/) ทั้งภาพและการ์ดประวัติ | `server.py` `/api/delete` `/api/unhide`, `static/app.js` | ✅ |
| 3 | จุดสีหัวการ์ด + ปุ่ม 🎬 RMB Video (URL ใน ⚙) | `static/*`, `/api/settings` | ✅ |
| 4 | 📤 ส่งเข้า RMB Video + @tag + ถามแทนที่/เติม timestamp + ป้าย "ส่งเข้า Video แล้ว" | `bridge.py`, `server.py` | ✅ |
| 5 | ✨ Upscale Image (4x-UltraSharp ร่วมกับ Video Studio, /free ก่อนรัน, ×2/×4, อัพสเกลแล้วส่งต่อ) | `config/models_registry.yaml`, `workflows/upscale_image.json`, `jobs.py`, notebook ขั้นที่ 3 | ✅ |
| 6 | ปรับเพิ่ม: มือถือ, VRAM เต็มแล้ว /free อัตโนมัติ, auto free หลังงาน, Gemini ล่มแล้วแปลสำรอง, ตัวแก้ caption JSON | หลายไฟล์ | ✅ |
| 7 | Tests | `tests/*` | ✅ 21 passed |

งาน: สร้าง RMB Image Studio v1.0.0 (Ideogram 4.6 dev INT8 บน ComfyUI v0.48.0+)

| # | ส่วน | ไฟล์หลัก | สถานะ |
|---|---|---|---|
| 1 | แปลง workflow ทางการเป็น API format (T2I, Edit, Magic Prompt) | `workflows/*.json` | ✅ |
| 2 | Registry v2 (storage ร่วม, gated source, bundles, presets, hardware L4/T4/A100) | `config/models_registry.yaml`, `studio/registry.py` | ✅ |
| 3 | ตัวโหลด HF แบบ gated + lock กันโหลดซ้ำข้าม session | `studio/hf.py` | ✅ |
| 4 | Server, คิวงาน, chain, bridge ไป Video Studio, CU ledger ร่วม | `studio/*.py` | ✅ |
| 5 | Web UI Dark Neon Punk TH/EN | `studio/static/*` | ✅ |
| 6 | Notebook ขั้นที่ 0–7 | `rmb_image_studio.ipynb` | ✅ |
| 7 | Tests | `tests/*` | ✅ 18 passed |
| 8 | ตรวจเทียบ model card ของ HF (โฟลเดอร์, Magic Prompt, bf16, สัญญาอนุญาต) | `README.md`, registry, notebook, UI | ✅ |

## ผลทดสอบ (CPU, ComfyUI จำลอง)
- `python -m pytest tests` → 21 passed (v1.1.0: ลบ 2 แบบ + กัน path นอก outputs/, @tag ชื่อซ้ำ 409 → แทนที่/timestamp, Upscale จากโฟลเดอร์ Video + /free ก่อนรัน + ส่งต่อ, /free 409 ระหว่างเรนเดอร์, auto free, settings, step line / job log)
- Playwright v1.1.0: เดสก์ท็อป 1440/1280/1100 และ iPhone 13 ไม่มี JS error ไม่มี scroll แนวนอน ทดสอบ Generate → Step Line, ส่งเข้า Video + ชื่อซ้ำ, Upscale แล้วส่งต่อ, ลบ 2 ขั้นตอน, Live Log, ตั้งค่า, caption JSON ผิด → จุดส้ม
- Playwright: หน้า Studio / Dashboard / Monitor บนเดสก์ท็อปและมือถือ ไม่มี JS error, ทดสอบ Generate, อัปโหลด, Precise Edit, Before/After, Diff, ส่งเข้า Video Studio
- ยังไม่ได้ทดสอบ: GPU L4 จริง, การโหลดจาก Hugging Face จริง, ComfyUI จริง (เครื่องทดสอบติดตั้ง torch ไม่ได้ จึงตรวจชื่อ input ของโหนดแบบ static จาก source ของ ComfyUI)
