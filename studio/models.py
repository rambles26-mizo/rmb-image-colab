"""สถานะไฟล์โมเดลของแต่ละ preset (Ready / Missing) ข้าม search_paths บน Drive และดิสก์ Colab"""
from __future__ import annotations

import os

from registry import bundle_files, find_file, label


def status(reg: dict, local_models_dir: str | None = None, lang: str = "th") -> dict:
    files = reg.get("files") or {}
    out_files = {}
    for fk, f in files.items():
        local = os.path.join(local_models_dir, f["folder"], f["file"]) if local_models_dir else None
        on_local = bool(local and os.path.exists(local) and os.path.getsize(local) > 0)
        found = find_file(reg, fk)
        out_files[fk] = {"file": f["file"], "folder": f["folder"], "size_gb": f.get("size_gb"),
                         "drive": found, "local": on_local, "ready": bool(found or on_local)}
    bundles = {}
    for bk, b in (reg.get("bundles") or {}).items():
        fs = bundle_files(reg, [bk])
        have = [fk for fk in fs if out_files[fk]["ready"]]
        bundles[bk] = {"label": label(b.get("label"), lang), "files": fs, "have": len(have), "total": len(fs),
                       "ready": len(have) == len(fs),
                       "missing_gb": round(sum(files[fk].get("size_gb", 0) for fk in fs if fk not in have), 2)}
    presets = {}
    for pk, p in (reg.get("presets") or {}).items():
        need = list((p.get("models") or {}).values())
        parent = p.get("inherits")
        if not need and parent:
            need = list(((reg["presets"].get(parent) or {}).get("models") or {}).values())
        missing = [files[fk]["file"] for fk in need if fk in out_files and not out_files[fk]["ready"]]
        presets[pk] = {"ready": not missing, "missing": missing}
    ups = {}
    for uk, u in (reg.get("upscalers") or {}).items():
        if not u.get("workflow"):
            continue
        need = list((u.get("models") or {}).values())
        missing = [files[fk]["file"] for fk in need if fk in out_files and not out_files[fk]["ready"]]
        where = [out_files[fk]["drive"] for fk in need if fk in out_files and out_files[fk]["drive"]]
        ups[uk] = {"ready": not missing, "missing": missing, "path": where[0] if where else None}
    return {"files": out_files, "bundles": bundles, "presets": presets, "upscalers": ups}
