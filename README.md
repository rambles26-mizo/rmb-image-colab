# rmb-image-colab · RMB Image Studio (Ideogram 4.6)

หน้าเว็บเจนภาพด้วย **Ideogram 4.6** บน Colab ใช้ได้ 2 แบบ

- **Manual**: พิมพ์คำบรรยาย เลือกชนิดภาพ (Character Sheet / Object / Location / อิสระ) หรือ **Edit** จากภาพที่มีอยู่ ผลเก็บที่ Drive `MyDrive/ComfyUI/RMB_Image_Source/outputs/`
- **AutoFlow**: ปุ่ม AutoFlow บนหัวหน้าเว็บ รับงาน `gen_references` จาก State Broker แล้วเจนภาพอ้างอิงที่ขาดใน `/RMB_AutoFlow/Projects/<project>/03_References/{Character,Object,Location}/` ให้โปรเจกต์ RMB AutoFlow

ไม่ต้องใช้ GPU (Ideogram เป็น API บนคลาวด์) เลือก Runtime แบบ **CPU** เพื่อประหยัด Compute Units

## เริ่มใช้งาน

1. ใส่ **Colab Secrets** (🔑 เปิด Notebook access)

   | Secret | ใช้ทำอะไร |
   |---|---|
   | `GITHUB_TOKEN` | ดึงโค้ด (repo private) |
   | `IDEOGRAM_API_KEY` | เรียก Ideogram 4.6 (จำเป็นทั้ง 2 โหมด) |
   | `RMB_BROKER_URL` | (AutoFlow) URL Web App ของ State Broker |
   | `RMB_BROKER_TOKEN` | (AutoFlow) `TOKEN_COLAB_IMAGE` |
   | `RMB_BROKER_SECRET` | (AutoFlow) `BROKER_SECRET` ค่าเดียวกับใน Apps Script |

2. เปิด `rmb_image_studio.ipynb` ใน Colab → รันขั้น 1 → 2 → 3 แล้วคลิกลิงก์ **เปิด RMB Image Studio** (ติ๊ก `AUTOFLOW` ในขั้น 3 ถ้าต้องการเปิด worker ทันที)
3. ก่อนปิด: ขั้น 4 (ปิด Studio + ซิงก์ Drive)

## กติกาภาพอ้างอิง (ทั้ง Manual และ AutoFlow)

| ชนิด | ขนาด | กติกา |
|---|---|---|
| Character | 1536×864 | Character Sheet ตัวเต็ม (หน้า + สามส่วนสี่) และหน้าใกล้ในภาพเดียว พื้นหลังเทาเรียบ แสงสม่ำเสมอ ไม่มีตัวอักษร **Magic Prompt ปิดเสมอ** |
| Object | 1024×1024 | วัตถุชิ้นเดียวกลางภาพ พื้นเทาเรียบ |
| Location | 16:9 = 1536×864 · 9:16 = 864×1536 | ตามสัดส่วนของโปรเจกต์ ฉากเปล่าไม่มีคน |
| Edit | ขนาดเดิม (`size: source`) | ส่งภาพเดิมเข้า Ideogram 4.6 แบบ multipart (`images`) พร้อมคำสั่งแก้ คงหน้า/ชุด/เลย์เอาต์เดิม |

AutoFlow ใช้ Edit อัตโนมัติเมื่อ Gate 2 สั่ง `regen <ข้อความ>` กับ Character/Object ที่มีภาพอยู่แล้ว (แก้จากภาพที่อนุมัติ ไม่วาดใหม่ทั้งภาพ)

## AutoFlow ทำงานอย่างไร

- คุยกับ State Broker ทาง HTTPS เท่านั้น ลงชื่อ `RMB_BROKER_SECRET` (HMAC) และส่ง idempotency key ทุกคำขอ: `register_worker` → `claim` (`gen_references`) → `patch references[]` (generating → ready / missing) → `job_done`
- heartbeat ทุก 60 วินาทีต่อ lease ของงาน, `patch` ใช้ `expected_rev` และอ่านใหม่เมื่อ rev ชน
- Broker ล่ม: `patch` / `job_done` ถูกเขียนเป็นไฟล์เหตุการณ์ชื่อไม่ซ้ำใน `/RMB_AutoFlow/_System/events/` ให้ Broker นำเข้าทีหลัง
- ไฟล์ภาพเขียนผ่าน `drive.mount` แบบ `.part` แล้วเปลี่ยนชื่อ
- หน้า Manual กำลังเจนอยู่ → worker แจ้ง Broker ว่า `manual` และไม่รับงานจนกว่าจะว่าง

## ทดสอบ

```bash
pip install -r requirements.txt
python tests/test_image_studio.py     # Ideogram + State Broker จำลอง ไม่ต้องมีคีย์/เน็ต
```

ดูรายละเอียดระบบทั้งหมดที่ `rmb-video-colab/docs/autoflow/`
