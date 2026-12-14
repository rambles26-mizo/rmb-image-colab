"""เก็บสถานะเครื่องแบบเบา ๆ ในเธรดพื้นหลัง: endpoint แค่อ่านค่าที่แคชไว้ จึงไม่หน่วงการเรนเดอร์

- GPU: NVML (nvidia-ml-py) ทุก 1 วินาที เก็บย้อนหลัง 60 จุด (ถ้าไม่มี NVML ใช้ nvidia-smi ทุก 2 วินาที)
- RAM / ดิสก์ Colab: psutil ทุก 2 วินาที
- Google Drive: พื้นที่ว่าง (statvfs) ทุก 60 วินาที, heartbeat เขียนไฟล์เล็ก ๆ ทุก 30 วินาที,
  ขนาดโฟลเดอร์ outputs/ inputs/ ทุก 5 นาที (ขนาดโมเดลดูที่ models.py) (เดินไฟล์บน Drive ช้า จึงทำนาน ๆ ครั้ง)
"""
from __future__ import annotations

import collections
import os
import shutil
import subprocess
import threading
import time

try:
    import psutil
except Exception:  # pragma: no cover
    psutil = None
try:
    import pynvml
except Exception:  # pragma: no cover
    pynvml = None


def _dir_size(path: str) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


class Monitor:
    def __init__(self, work_dir: str, local_disk: str = "/content"):
        self.work_dir = work_dir
        self.local_disk = local_disk if os.path.isdir(local_disk) else "/"
        self.gpu = {"available": False, "name": None, "vram_used_gb": 0, "vram_total_gb": 0, "load": 0, "temp_c": None}
        self.gpu_history = collections.deque(maxlen=60)   # (t, load%, vram%)
        self.system = {"cpu_percent": 0, "ram_percent": 0, "ram_used_gb": 0, "ram_total_gb": 0,
                       "disk_percent": 0, "disk_free_gb": 0, "disk_total_gb": 0}
        self.ram_history = collections.deque(maxlen=60)
        # อัตรารับ-ส่งข้อมูลรวม (ดิสก์ + เครือข่าย ซึ่งรวมการอ่าน/เขียน Google Drive ผ่าน FUSE) ไบต์/วินาที
        self.io = {"read_bps": 0.0, "write_bps": 0.0, "net_rx_bps": 0.0, "net_tx_bps": 0.0, "at": None}
        self.drive = {"mounted": False, "ok": False, "latency_ms": None, "free_gb": None, "total_gb": None,
                      "models_gb": None, "outputs_gb": None, "folders": [], "sizes_at": None, "checked_at": None}
        self._nvml = None
        self._lock = threading.Lock()
        self._size_request = threading.Event()

    def start(self):
        for target in (self._gpu_loop, self._sys_loop, self._drive_loop, self._size_loop, self._io_loop):
            threading.Thread(target=target, daemon=True).start()
        self._size_request.set()

    def refresh_sizes(self):
        self._size_request.set()

    # ------------------------------------------------------------ GPU
    def _gpu_loop(self):
        handle = None
        if pynvml is not None:
            try:
                pynvml.nvmlInit()
                handle = pynvml.nvmlDeviceGetHandleByIndex(0)
                name = pynvml.nvmlDeviceGetName(handle)
                self.gpu["name"] = name.decode() if isinstance(name, bytes) else name
                self.gpu["available"] = True
            except Exception:
                handle = None
        while True:
            try:
                if handle is not None:
                    mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
                    util = pynvml.nvmlDeviceGetUtilizationRates(handle)
                    temp = pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU)
                    self._set_gpu(mem.used / 1024**3, mem.total / 1024**3, util.gpu, temp)
                    time.sleep(1)
                    continue
                out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
                                      "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5)
                if out.returncode == 0 and out.stdout.strip():
                    name, used, total, load, temp = [x.strip() for x in out.stdout.splitlines()[0].split(",")]
                    self.gpu.update(available=True, name=name)
                    self._set_gpu(float(used) / 1024, float(total) / 1024, float(load), float(temp))
                else:
                    self.gpu["available"] = False
            except Exception:
                self.gpu["available"] = False
            time.sleep(2)

    def _set_gpu(self, used, total, load, temp):
        self.gpu.update(vram_used_gb=round(used, 2), vram_total_gb=round(total, 2), load=round(load), temp_c=temp)
        self.gpu_history.append((round(time.time()), round(load), round(100 * used / total) if total else 0))

    # ------------------------------------------------------------ RAM / disk
    def _sys_loop(self):
        while True:
            try:
                if psutil:
                    vm = psutil.virtual_memory()
                    self.system["cpu_percent"] = round(psutil.cpu_percent(interval=None), 1)
                    self.system.update(ram_percent=vm.percent, ram_used_gb=round((vm.total - vm.available) / 1024**3, 1),
                                       ram_total_gb=round(vm.total / 1024**3, 1))
                    self.ram_history.append((round(time.time()), round(vm.percent)))
                du = shutil.disk_usage(self.local_disk)
                self.system.update(disk_percent=round(100 * du.used / du.total, 1), disk_free_gb=round(du.free / 1024**3, 1),
                                   disk_total_gb=round(du.total / 1024**3, 1))
            except Exception:
                pass
            time.sleep(2)

    # ------------------------------------------------------------ I/O throughput
    def _io_loop(self):
        if not psutil:
            return
        prev = None
        while True:
            try:
                d, n, t = psutil.disk_io_counters(), psutil.net_io_counters(), time.time()
                if prev:
                    pd, pn, pt = prev
                    dt = max(1e-3, t - pt)
                    self.io.update(read_bps=max(0.0, (d.read_bytes - pd.read_bytes) / dt) if d and pd else 0.0,
                                   write_bps=max(0.0, (d.write_bytes - pd.write_bytes) / dt) if d and pd else 0.0,
                                   net_rx_bps=max(0.0, (n.bytes_recv - pn.bytes_recv) / dt),
                                   net_tx_bps=max(0.0, (n.bytes_sent - pn.bytes_sent) / dt), at=round(t, 2))
                prev = (d, n, t)
            except Exception:
                pass
            time.sleep(1)

    # ------------------------------------------------------------ Google Drive
    def _drive_loop(self):
        last_space = 0
        while True:
            d = self.drive
            d["mounted"] = os.path.isdir(self.work_dir)
            if d["mounted"]:
                t0 = time.time()
                try:
                    p = os.path.join(self.work_dir, ".rmb_heartbeat")
                    with open(p, "w") as fh:
                        fh.write(str(t0))
                    os.remove(p)
                    d.update(ok=True, latency_ms=round((time.time() - t0) * 1000))
                except OSError:
                    d.update(ok=False, latency_ms=None)
                if time.time() - last_space > 60:
                    try:
                        st = os.statvfs(self.work_dir)
                        d.update(free_gb=round(st.f_bavail * st.f_frsize / 1024**3, 1),
                                 total_gb=round(st.f_blocks * st.f_frsize / 1024**3, 1))
                    except OSError:
                        pass
                    last_space = time.time()
            else:
                d.update(ok=False)
            d["checked_at"] = round(time.time())
            time.sleep(30)

    def _size_loop(self):
        while True:
            self._size_request.wait(timeout=300)
            self._size_request.clear()
            if os.path.isdir(self.work_dir):
                gb = lambda *p: _dir_size(os.path.join(self.work_dir, *p)) / 1024**3  # noqa: E731
                outputs, inputs = gb("outputs"), gb("inputs")
                folders = [{"key": "outputs", "gb": round(outputs, 2)}, {"key": "inputs", "gb": round(inputs, 2)}]
                self.drive.update(outputs_gb=round(outputs, 2), folders=folders, sizes_at=round(time.time()))

    # ------------------------------------------------------------ snapshot
    def snapshot(self) -> dict:
        try:
            with open("/proc/uptime") as fh:
                uptime = float(fh.read().split()[0])
        except OSError:
            uptime = None
        return {"gpu": dict(self.gpu), "gpu_history": list(self.gpu_history), "system": dict(self.system),
                "ram_history": list(self.ram_history), "drive": dict(self.drive), "uptime_s": uptime,
                "io": {k: (round(v) if isinstance(v, float) and k != "at" else v) for k, v in self.io.items()}}
