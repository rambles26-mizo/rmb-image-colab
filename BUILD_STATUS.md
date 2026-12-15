# BUILD_STATUS

**สถานะ: 🟢 IN_REVIEW (RMB AutoFlow เฟส 4 · PR จาก `feat/rmb-autoflow`)**

งาน: RMB Image Studio บน Colab: หน้า Manual Ideogram 4.6 + AutoFlow worker เจนภาพอ้างอิงที่ขาดใน `03_References/`

| # | ส่วน | ไฟล์หลัก | สถานะ |
|---|---|---|---|
| 1 | State Broker client (HTTPS + `BROKER_SECRET` HMAC + idempotency key, retry BUSY, Broker ล่ม → `_System/events/`, เขียนไฟล์ `.part` → rename) สำเนาเดียวกับ rmb-video-colab | `rmb_image/autoflow_broker.py` | ✅ เสร็จ |
| 2 | Ideogram 4.6 client (`POST /v2/image/generate/ideogram-4-6`, JSON / multipart `images` สำหรับ Edit, `magic_prompt`, `size`, `seed`) + กติกา prompt (Character Sheet พื้นเทา ตัวเต็ม + หน้าใกล้, Object, Location ตามสัดส่วน) | `rmb_image/ideogram.py` | ✅ เสร็จ |
| 3 | AutoFlow worker: claim `gen_references`, heartbeat 60 วิ, patch `references[]` (generating → ready/missing, tag, source `ideogram_4.6`, attempts, ideogram{prompt_en, seed, job_id, finished_at}), Edit จากภาพที่อนุมัติเมื่อ regen พร้อมข้อความ, rev ชนแล้วลองใหม่, หลีกให้งาน Manual | `rmb_image/autoflow_worker.py` | ✅ เสร็จ |
| 4 | หน้าเว็บ Manual (เจน / Edit / รายการผลลัพธ์) + สวิตช์ AutoFlow + `/api/autoflow` | `rmb_image/server.py`, `rmb_image/web/index.html` | ✅ เสร็จ |
| 5 | Notebook (Drive, ดึงโค้ด, เปิด Studio พร้อม Secrets, ปิด + flush Drive) | `rmb_image_studio.ipynb` | ✅ เสร็จ |
| 6 | ทดสอบ | `tests/test_image_studio.py` | ✅ ALL OK (31) |
| 7 | Stability (Architecture Audit): Ideogram 429 / 5xx / timeout / เน็ตหลุด → ลองใหม่ 2 ครั้ง (รอ 3, 6 วิ) และแปลงเป็นรหัส `RATE_LIMIT` / `SERVER` / `TIMEOUT` / `NETWORK` (เดิม timeout หลุดเป็น exception ทำให้ภาพค้างสถานะ `generating`), เก็บภาพอ้างอิงรุ่นก่อนไว้ใน `03_References/<Box>/_history/{ref_id}_v{N}` ก่อนเขียนทับ | `rmb_image/ideogram.py`, `rmb_image/autoflow_worker.py`, `rmb_image/server.py` | ✅ เสร็จ |

## หมายเหตุ
- repo นี้ว่างก่อนเฟส 4 (มีแค่ README) โหมด Manual จึงเป็นหน้าใหม่ทั้งหมด
- ชื่อพารามิเตอร์ของ Ideogram 4.6 อ้างอิงเอกสาร developer.ideogram.ai (ธ.ค. 2026) ยังไม่ได้ยิง API จริง (ไม่มีคีย์ในการทดสอบ)
- ฝั่ง Broker/n8n ที่รองรับงานนี้อยู่ใน rmb-video-colab PR เดียวกันชื่อ branch `feat/rmb-autoflow`
- ผลตรวจรอยต่อทั้งระบบอยู่ที่ `ARCHITECTURE_AUDIT.md` ใน rmb-video-colab (branch เดียวกัน)
- ยังไม่มี Auto-Unassign ใน repo นี้ (Runtime CPU กิน CU น้อย ปิดด้วยขั้น 4 ของ notebook)

## ผลทดสอบ
- `python tests/test_image_studio.py` ALL OK (31) (เพิ่ม: เก็บภาพรุ่นก่อนใน `_history/`, Ideogram 429 ลองใหม่สำเร็จ, 5xx ติดกัน 3 รอบ → missing ไม่ค้าง): Manual (Character/อิสระ/Edit/รายการ/กัน path traversal/QUOTA/ไม่มีคีย์), AutoFlow (3 ภาพลงถูกกล่อง, Magic Prompt off, พื้นเทา, 9:16, patch + idempotency + expected_rev, Edit จากภาพเดิม, rev ชน, Ideogram ล้ม → missing, Manual ก่อน, Broker ล่ม → events) · Python 3.13, aiohttp 3.x
- ref ที่ worker เขียนผ่าน `manifest.schema.json` ของ rmb-video-colab
