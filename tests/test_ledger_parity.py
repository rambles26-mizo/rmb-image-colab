"""shared/cu_ledger.py ต้องเหมือนของ rmb-video-colab ทุกไบต์ (ทั้งสองโปรเจกต์เขียน colab_cu_ledger.json ไฟล์เดียวกัน)

ถ้าแก้ ledger ให้แก้ทั้งสอง repo พร้อมกันแล้วอัปเดต EXPECTED
"""
import hashlib
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED = "e48fc328"


def test_ledger_matches_video_repo():
    with open(os.path.join(ROOT, "shared", "cu_ledger.py"), "rb") as fh:
        h = hashlib.sha256(fh.read()).hexdigest()
    assert h.startswith(EXPECTED), h
    sibling = os.path.join(os.path.dirname(ROOT), "rmb-video-colab", "shared", "cu_ledger.py")
    if os.path.exists(sibling):
        with open(sibling, "rb") as fh:
            assert hashlib.sha256(fh.read()).hexdigest() == h


if __name__ == "__main__":
    test_ledger_matches_video_repo()
    print("ok")
