"""ดาวน์โหลดโมเดลจาก Hugging Face ลง Google Drive อย่างปลอดภัย (ใช้ในขั้นที่ 3 ของ Notebook)

- HF_TOKEN อ่านจาก Colab Secrets เท่านั้น ไม่มีช่องกรอกในเซลล์ (กัน token ติดไปกับไฟล์ .ipynb)
- ตรวจสิทธิ์ก่อนโหลด: แยก "ไม่มี token" / "token ผิด" / "ยังไม่กด Agree ในหน้า repo" พร้อมลิงก์
- โหลดลงดิสก์ Colab ก่อน แล้วคัดลอกขึ้น Drive เป็น <ชื่อ>.part-<boot_id> แล้วค่อย rename
  (สองเครื่องโหลดไฟล์เดียวกันพร้อมกันจะไม่เขียนทับกัน)
- ไฟล์ <ชื่อ>.downloading บน Drive บอกเครื่องอื่นว่ากำลังโหลดอยู่ (หมดอายุเอง 45 นาที)
- token ไม่ถูกพิมพ์ลง log และไม่ถูกส่งต่อให้ ComfyUI หรือ Studio
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import time

LOCK_TTL_S = 45 * 60
TOKEN_RE = re.compile(r"hf_[A-Za-z0-9]{8,}")


def secret(name: str) -> str:
    try:
        from google.colab import userdata  # type: ignore
        return (userdata.get(name) or "").strip()
    except Exception:
        return (os.environ.get(name) or "").strip()


def redact(text: str) -> str:
    return TOKEN_RE.sub("hf_***", str(text))


def boot_id() -> str:
    try:
        with open("/proc/sys/kernel/random/boot_id") as fh:
            return fh.read().strip()[:8]
    except OSError:
        return f"{socket.gethostname()}-{os.getpid()}"


def check_access(repo_id: str, token: str | None) -> tuple[str, str]:
    """('ok' | 'no_token' | 'bad_token' | 'not_accepted' | 'offline', ข้อความภาษาไทย)"""
    try:
        from huggingface_hub import HfApi
        from huggingface_hub.utils import GatedRepoError, HfHubHTTPError, RepositoryNotFoundError
    except Exception as e:  # pragma: no cover
        return "offline", f"ไม่มี huggingface_hub: {e}"
    url = f"https://huggingface.co/{repo_id}"
    try:
        HfApi().auth_check(repo_id, token=token or None)
        return "ok", f"เข้าถึง {repo_id} ได้"
    except GatedRepoError:
        if not token:
            return "no_token", (f"{repo_id} เป็น gated repo ต้องมี HF_TOKEN ใน Colab Secrets "
                                f"(ไอคอนกุญแจด้านซ้าย → Add new secret → ชื่อ HF_TOKEN → เปิด Notebook access)")
        return "not_accepted", f"token ใช้ได้ แต่บัญชีนี้ยังไม่ได้กด Agree เงื่อนไขของโมเดล: เปิด {url} แล้วกดยอมรับ"
    except RepositoryNotFoundError:
        if token:
            return "bad_token", "HF_TOKEN ไม่ถูกต้องหรือหมดอายุ สร้างใหม่ที่ https://huggingface.co/settings/tokens"
        return "no_token", f"ไม่พบ {repo_id} หรือ repo ต้องล็อกอิน ใส่ HF_TOKEN ใน Colab Secrets"
    except HfHubHTTPError as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        if code == 401:
            return ("bad_token" if token else "no_token"), "Hugging Face ตอบ 401: ตรวจ HF_TOKEN ใน Colab Secrets"
        return "offline", redact(f"Hugging Face ตอบ {code}: {e}")[:300]
    except Exception as e:
        return "offline", redact(f"{type(e).__name__}: {e}")[:300]


def _lock_path(dest: str) -> str:
    return dest + ".downloading"


def lock_owner(dest: str) -> dict | None:
    """ข้อมูลเครื่องที่กำลังโหลดไฟล์นี้ (None = ไม่มี หรือหมดอายุแล้ว)"""
    p = _lock_path(dest)
    try:
        with open(p, encoding="utf-8") as fh:
            info = json.load(fh)
    except (OSError, ValueError):
        return None
    if time.time() - float(info.get("at", 0)) > LOCK_TTL_S:
        return None
    return info


def take_lock(dest: str) -> bool:
    owner = lock_owner(dest)
    me = boot_id()
    if owner and owner.get("boot_id") != me:
        return False
    with open(_lock_path(dest), "w", encoding="utf-8") as fh:
        json.dump({"boot_id": me, "at": time.time()}, fh)
    return True


def release_lock(dest: str) -> None:
    try:
        os.remove(_lock_path(dest))
    except OSError:
        pass


def copy_to_drive(local: str, dest: str, chunk: int = 64 * 1024**2, progress=None) -> None:
    """คัดลอกเป็น .part-<boot_id> ก่อน ขนาดต้องตรงจึง rename (กันไฟล์ครึ่ง ๆ ค้างบน Drive)"""
    part = f"{dest}.part-{boot_id()}"
    total, done = os.path.getsize(local), 0
    with open(local, "rb") as fi, open(part, "wb") as fo:
        while True:
            b = fi.read(chunk)
            if not b:
                break
            fo.write(b)
            done += len(b)
            if progress:
                progress(done, total)
        fo.flush()
        os.fsync(fo.fileno())
    if os.path.getsize(part) != total:
        os.remove(part)
        raise OSError(f"ขนาดไฟล์บน Drive ไม่ตรง ({part})")
    os.replace(part, dest)


def download(repo_id: str, path_in_repo: str, dest: str, *, token: str | None, revision: str = "main",
             tmp_dir: str = "/content/_hf_tmp", log=print) -> str:
    """โหลดไฟล์เดียวลง dest (บน Drive) คืน 'done' | 'exists' | 'busy'"""
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return "exists"
    if not take_lock(dest):
        return "busy"
    try:
        from huggingface_hub import hf_hub_download
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        os.makedirs(tmp_dir, exist_ok=True)
        free = shutil.disk_usage(tmp_dir).free
        local = hf_hub_download(repo_id=repo_id, filename=path_in_repo, revision=revision,
                                local_dir=tmp_dir, token=token or None)
        log(f"   ↳ ดาวน์โหลดเสร็จ {os.path.getsize(local) / 1024**3:.2f} GB (ดิสก์ว่างก่อนโหลด {free / 1024**3:.0f} GB) "
            "กำลังคัดลอกขึ้น Drive ...")
        last = [0.0]

        def prog(done, total):
            if time.time() - last[0] > 15:
                last[0] = time.time()
                log(f"     {done / total * 100:5.1f}%  {done / 1024**3:.1f}/{total / 1024**3:.1f} GB")

        copy_to_drive(local, dest, progress=prog)
        try:
            os.remove(local)
        except OSError:
            pass
        return "done"
    except Exception as e:
        raise RuntimeError(redact(f"{type(e).__name__}: {e}")) from None
    finally:
        release_lock(dest)
