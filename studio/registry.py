"""โหลดและตรวจ config/models_registry.yaml (+ models_registry.local.yaml บน Drive)

ใช้ทั้งใน Notebook (ขั้นที่ 2–4) และใน Studio server ไฟล์นี้ใช้แค่ pyyaml กับไลบรารีมาตรฐาน

    from registry import load_registry, preset, find_file
    reg = load_registry(repo_dir, work_dir)
    p = preset(reg, "ideogram46_edit", gpu="L4")     # inherits + hardware รวมให้แล้ว
"""
from __future__ import annotations

import copy
import os

import yaml

REGISTRY_REL = os.path.join("config", "models_registry.yaml")
LOCAL_NAME = "models_registry.local.yaml"
MODES = ("generate", "edit")


class RegistryError(ValueError):
    pass


def merge(a: dict, b: dict) -> dict:
    """รวม dict แบบ deep: ค่าใน b ทับ a, dict ซ้อนกันรวมทีละชั้น, list ทับทั้งก้อน"""
    out = dict(a)
    for k, v in (b or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def load_registry(repo_dir: str, work_dir: str | None = None) -> dict:
    with open(os.path.join(repo_dir, REGISTRY_REL), encoding="utf-8") as fh:
        reg = yaml.safe_load(fh) or {}
    if work_dir:
        local = os.path.join(work_dir, LOCAL_NAME)
        if os.path.exists(local):
            with open(local, encoding="utf-8") as fh:
                reg = merge(reg, yaml.safe_load(fh) or {})
            reg["_local_merged"] = True
    return reg


def validate(reg: dict, workflows_dir: str | None = None) -> list[str]:
    """คืนรายการปัญหา (ว่าง = ผ่าน) ใช้ใน tests และแสดงเตือนใน Notebook"""
    errs = []
    if reg.get("version") != 2:
        errs.append("version ต้องเป็น 2")
    files, bundles, sources = reg.get("files") or {}, reg.get("bundles") or {}, reg.get("sources") or {}
    for k, f in files.items():
        for need in ("folder", "file"):
            if not f.get(need):
                errs.append(f"files.{k} ไม่มี {need}")
        if f.get("source") and f["source"] not in sources:
            errs.append(f"files.{k}.source '{f['source']}' ไม่มีใน sources")
        if not f.get("source") and not f.get("url"):
            errs.append(f"files.{k} ต้องมี source+path หรือ url")
        if f.get("source") and not f.get("path"):
            errs.append(f"files.{k} มี source แต่ไม่มี path")
    for k, b in bundles.items():
        for fk in b.get("files", []):
            if fk not in files:
                errs.append(f"bundles.{k} อ้าง file '{fk}' ที่ไม่มี")
    for k in (reg.get("presets") or {}):
        try:
            p = preset(reg, k)
        except RegistryError as e:
            errs.append(str(e))
            continue
        if p.get("mode") not in MODES:
            errs.append(f"presets.{k}.mode ต้องเป็น {MODES}")
        for b in p.get("bundles", []):
            if b not in bundles:
                errs.append(f"presets.{k} อ้าง bundle '{b}' ที่ไม่มี")
        for tag, fk in (p.get("models") or {}).items():
            if fk not in files:
                errs.append(f"presets.{k}.models.{tag} อ้าง file '{fk}' ที่ไม่มี")
        if workflows_dir:
            for wkey in ("workflow", "magic_workflow"):
                if p.get(wkey) and not os.path.exists(os.path.join(workflows_dir, p[wkey])):
                    errs.append(f"presets.{k}.{wkey} ไม่พบไฟล์ {p[wkey]}")
    for k, u in (reg.get("upscalers") or {}).items():
        if not u.get("workflow"):
            continue                      # "off"
        for tag, fk in (u.get("models") or {}).items():
            if fk not in files:
                errs.append(f"upscalers.{k}.models.{tag} อ้าง file '{fk}' ที่ไม่มี")
        for b in u.get("bundles", []):
            if b not in bundles:
                errs.append(f"upscalers.{k} อ้าง bundle '{b}' ที่ไม่มี")
        if not u.get("scale") or not u.get("factors"):
            errs.append(f"upscalers.{k} ต้องมี scale และ factors")
        if workflows_dir and not os.path.exists(os.path.join(workflows_dir, u["workflow"])):
            errs.append(f"upscalers.{k}.workflow ไม่พบไฟล์ {u['workflow']}")
    return errs


def upscalers(reg: dict) -> dict:
    """อัพสเกลเลอร์ที่ใช้งานได้ (มี workflow) {key: config}"""
    return {k: dict(u, key=k) for k, u in (reg.get("upscalers") or {}).items() if u.get("workflow")}


def preset(reg: dict, key: str, gpu: str | None = None) -> dict:
    """preset ที่รวม inherits และค่าเฉพาะ GPU แล้ว (คืนสำเนา แก้ได้ไม่กระทบ registry)"""
    presets = reg.get("presets") or {}
    if key not in presets:
        raise RegistryError(f"ไม่มี preset '{key}'")
    chain, cur = [], key
    while cur:
        if cur in chain:
            raise RegistryError(f"presets.{key}: inherits วนกลับ ({' → '.join(chain + [cur])})")
        if cur not in presets:
            raise RegistryError(f"presets.{chain[-1]}.inherits ชี้ไป '{cur}' ที่ไม่มี")
        chain.append(cur)
        cur = presets[cur].get("inherits")
    out: dict = {}
    for k in reversed(chain):
        out = merge(out, {kk: vv for kk, vv in presets[k].items() if kk != "inherits"})
    out["key"] = key
    hw = (out.get("hardware") or {}).get(gpu or "")
    out["gpu"] = gpu
    out["hw"] = hw or {}
    return out


def label(value, lang: str = "th") -> str:
    if isinstance(value, dict):
        return value.get(lang) or value.get("en") or value.get("th") or ""
    return str(value or "")


def search_paths(reg: dict) -> list[dict]:
    return list((reg.get("storage") or {}).get("search_paths") or [])


def download_root(reg: dict) -> str:
    st = reg.get("storage") or {}
    want = st.get("download_to")
    for sp in search_paths(reg):
        if sp.get("key") == want and sp.get("writable"):
            return sp["path"]
    raise RegistryError("storage.download_to ต้องชี้ search_paths ที่ writable: true")


def find_file(reg: dict, file_key: str, extra_roots: list[str] | None = None) -> str | None:
    """path จริงของไฟล์ (ไฟล์แรกที่เจอและขนาด > 0 ตามลำดับ extra_roots แล้ว search_paths)"""
    f = (reg.get("files") or {})[file_key]
    roots = list(extra_roots or []) + [sp["path"] for sp in search_paths(reg)]
    for root in roots:
        p = os.path.join(root, f["folder"], f["file"])
        try:
            if os.path.getsize(p) > 0:
                return p
        except OSError:
            continue
    return None


def file_url(reg: dict, file_key: str) -> str:
    f = reg["files"][file_key]
    if f.get("url"):
        return f["url"]
    src = reg["sources"][f["source"]]
    return f"https://huggingface.co/{src['repo']}/resolve/{src.get('revision', 'main')}/{f['path']}"


def bundle_files(reg: dict, bundle_keys: list[str]) -> list[str]:
    out = []
    for b in bundle_keys:
        for fk in reg["bundles"][b]["files"]:
            if fk not in out:
                out.append(fk)
    return out


def extra_model_paths_yaml(reg: dict, subdirs: list[str] | None = None) -> str:
    """เนื้อหา extra_model_paths.yaml ให้ ComfyUI เห็นทุก search_path (text_encoders ใช้เป็น clip ด้วย)"""
    subdirs = subdirs or ["diffusion_models", "text_encoders", "loras", "vae", "upscale_models", "checkpoints",
                          "clip_vision", "model_patches", "latent_upscale_models"]
    out = []
    for sp in search_paths(reg):
        out.append(f"{sp['key']}:\n    base_path: {sp['path']}\n")
        out.extend(f"    {d}: {d}\n" for d in subdirs)
        out.append("    clip: text_encoders\n")
    return "".join(out)
