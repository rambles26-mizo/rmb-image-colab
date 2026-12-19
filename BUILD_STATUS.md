# BUILD_STATUS

**สถานะ: 🟢 MERGED (`main`) · v1.1.1 + Notebook Live Stage Telemetry 1→7 (`RMB_WEBHOOK_URL` ใน `rmb_image_studio.ipynb` · ข้ามเงียบ ๆ เมื่อไม่ตั้ง Secret · ยังไม่ได้ทดสอบบน GPU / Colab จริง)**

## v1.1.1 + Hub Telemetry & Remote Disconnect · รายงานสถานะ 1→7 + สั่งปิดเครื่องจากหน้าเว็บ
- เพิ่มฟังก์ชันไม่บล็อก `_rmb_hub_ping` ในขั้นที่ 0, 1, 2, 4, 5 และ 7 ของ `rmb_image_studio.ipynb` ส่งสถานะ `gpu → drive → code → comfy → studio → tunnel → ready → idle` พร้อมลิงก์ Studio ไปยัง `RMB_WEBHOOK_URL` อัตโนมัติ (PR #5)
- เพิ่ม `_rmb_start_cmd_poller` ในขั้นที่ 5 รับคำสั่ง **ปิดเครื่อง** จาก Control Hub → ซิงก์ Drive (`flush_and_unmount`) + `google.colab.runtime.unassign()` (เทียบเท่า Disconnect and delete runtime) และรองรับ **รีลิงก์** (`restart_tunnel`) (compile ผ่านทุกเซลล์)

## v1.1.1 · แก้ขั้นที่ 2 และลิงก์ Colab (merged PR #4)

| # | ส่วน | ไฟล์หลัก | สถานะ |
|---|---|---|---|
| 1 | สาเหตุขั้นที่ 2 ล้ม: `main` ยังเป็น Initial commit (มีแค่ README) โค้ดทั้งหมดอยู่ใน PR #1 / #3 ที่ยังไม่ merge → PR นี้รวมทุกอย่างเข้า `main` | ทั้ง repo | ✅ |
| 2 | ขั้นที่ 2 ตรวจไฟล์ที่ต้องใช้ 9 รายการหลัง pull ถ้า branch ไม่มีไฟล์ จะหา branch ล่าสุดที่มีไฟล์ครบให้เองพร้อมคำเตือน, กันไม่มี `workflows/`, `requirements.txt`, import `registry` ไม่ได้ ด้วยข้อความบอกวิธีแก้ | notebook ขั้นที่ 2 | ✅ |
| 3 | Server ฟัง `0.0.0.0`, `/healthz`, `/api/live` (polling สำรอง WebSocket), รับ path ที่มี prefix / `//`, API ส่ง `Cache-Control: no-store` | `studio/server.py` | ✅ |
| 4 | หน้าเว็บใช้ URL แบบ relative ทั้งหมด, WebSocket ไม่มาเกิน 4 วิ → ดึง `api/live` ทุก 1.5 วิ ไฟสถานะไม่ค้าง `–` | `studio/static/*` | ✅ |
| 5 | ขั้นที่ 5: รอ `/healthz` ของ Studio, cloudflared รอ DNS + `/healthz` ผ่านลิงก์ก่อนแสดง, watchdog เช็กลิงก์ทุก 15 วิ, fallback Colab proxy พร้อมปุ่ม `serve_kernel_port_as_window` | notebook ขั้นที่ 5 | ✅ |
| 6 | Tests: reverse proxy (healthz, api/live, prefix, //, ws ใต้ prefix) + Playwright ปิด WebSocket แล้วไฟสถานะยังติด | `tests/test_server.py` | ✅ 21 passed |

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

- **2026-12-19 (Hub HW Telemetry):** Added lightweight 18-second live CPU/GPU/VRAM/RAM/Disk telemetry reporting (`event=telemetry` in `rmb_image_studio.ipynb`) for RMB Studio Control Hub active hardware monitors (zero extra threads, no change to Classic/Manual behavior).
