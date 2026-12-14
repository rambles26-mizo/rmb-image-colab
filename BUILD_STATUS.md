# BUILD_STATUS

**สถานะ: 🟡 พร้อมรีวิว (ยังไม่ได้ทดสอบบน GPU จริง)**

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
- `python -m pytest tests` → 18 passed
- Playwright: หน้า Studio / Dashboard / Monitor บนเดสก์ท็อปและมือถือ ไม่มี JS error, ทดสอบ Generate, อัปโหลด, Precise Edit, Before/After, Diff, ส่งเข้า Video Studio
- ยังไม่ได้ทดสอบ: GPU L4 จริง, การโหลดจาก Hugging Face จริง, ComfyUI จริง (เครื่องทดสอบติดตั้ง torch ไม่ได้ จึงตรวจชื่อ input ของโหนดแบบ static จาก source ของ ComfyUI)
