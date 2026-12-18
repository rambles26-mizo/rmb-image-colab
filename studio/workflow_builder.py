"""สร้าง ComfyUI API prompt จากไฟล์ใน workflows/ + ค่าที่ผู้ใช้ตั้งในหน้า Studio

workflow เป็น ComfyUI "API format" ที่แปลงมาจาก workflow ทางการ (image_ideogram_4_6_aio.json)
โหนดที่ Studio แก้ค่าได้มี _meta.title ขึ้นต้นด้วย "RMB:" เช่น RMB:prompt, RMB:noise, RMB:snapback

ภาพอ้างอิงเพิ่ม (image 2–5 ของ Precise Edit) ไม่ได้อยู่ในไฟล์ workflow: ฟังก์ชัน add_refs เพิ่มโหนด
LoadImage + Resize ให้ แล้วต่อเข้า Magic Prompt (images.image2…) และ Set Reference Multi Latent (images.image1…)
ตามลำดับเดียวกัน ตามที่ ComfyUI แนะนำ
"""
from __future__ import annotations

import copy
import json

LOADER_INPUT = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name",
                "LoraLoader": "lora_name", "CheckpointLoaderSimple": "ckpt_name", "UpscaleModelLoader": "model_name"}


class BuildError(ValueError):
    pass


# ---------------------------------------------------------------- helpers
def load_workflow(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        wf = json.load(fh)
    return {k: v for k, v in wf.items() if isinstance(v, dict) and "class_type" in v}


def title(node: dict) -> str:
    return node.get("_meta", {}).get("title", "")


def find(wf: dict, tag: str, required: bool = True) -> str | None:
    want = tag if tag.startswith("RMB:") else "RMB:" + tag
    for nid, node in wf.items():
        if title(node) == want:
            return nid
    if required:
        raise BuildError(f"workflow ไม่มีโหนด {want}")
    return None


def tags(wf: dict) -> set[str]:
    return {title(n)[4:] for n in wf.values() if title(n).startswith("RMB:")}


def _next_id(wf: dict) -> str:
    return str(max([int(k) for k in wf if k.isdigit()] + [0]) + 1)


def _add(wf: dict, class_type: str, inputs: dict, ttl: str) -> str:
    nid = _next_id(wf)
    wf[nid] = {"class_type": class_type, "inputs": inputs, "_meta": {"title": ttl}}
    return nid


def _consumers(wf: dict, nid: str) -> list[tuple[str, str]]:
    return [(cid, k) for cid, n in wf.items() for k, v in n["inputs"].items()
            if isinstance(v, list) and len(v) == 2 and v[0] == nid]


def prune_unused(wf: dict) -> dict:
    """ลบโหนดที่ไม่ได้ต่อไปยังโหนด output (Save*/Preview*) ออก"""
    keep = set()
    stack = [n for n, v in wf.items() if v["class_type"].startswith(("Save", "Preview"))]
    while stack:
        n = stack.pop()
        if n in keep or n not in wf:
            continue
        keep.add(n)
        for v in wf[n]["inputs"].values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                stack.append(v[0])
    return {k: v for k, v in wf.items() if k in keep}


def check_links(wf: dict) -> None:
    for nid, n in wf.items():
        for k, v in n["inputs"].items():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and v[0] not in wf:
                raise BuildError(f"โหนด {nid}.{k} ต่อไปยังโหนด {v[0]} ที่ไม่มี")


# ---------------------------------------------------------------- pieces
def set_models(wf: dict, models: dict, files: dict) -> None:
    """models = {tag: file key} → ใส่ชื่อไฟล์ในโหนด RMB:<tag>"""
    for tag, fk in models.items():
        nid = find(wf, tag, required=False)
        if nid is None:
            continue
        node = wf[nid]
        key = LOADER_INPUT.get(node["class_type"])
        if key is None:
            raise BuildError(f"RMB:{tag} ไม่ใช่โหนดโหลดโมเดล ({node['class_type']})")
        node["inputs"][key] = files[fk]["file"]


def set_magic(wf: dict, enabled: bool, magic: dict, seed: int) -> None:
    sw = find(wf, "magic_switch")
    mp = find(wf, "magic_prompt")
    if enabled:
        wf[sw]["inputs"]["value"] = True
        ins = wf[mp]["inputs"]
        ins["seed"] = int(seed)
        for k in ("max_length", "temperature", "top_k", "top_p"):
            if k in magic:
                ins[k] = magic[k]
        lora = find(wf, "magic_lora", required=False)
        if lora and "lora_strength" in magic:
            wf[lora]["inputs"]["strength_clip"] = float(magic["lora_strength"])
        return
    # ปิด: ให้ RMB:caption อ่าน prompt ตรง ๆ แล้วตัดโหนด Magic Prompt / LoRA / switch ทิ้ง (ไม่โหลด LoRA เลย)
    wf[sw]["inputs"]["value"] = False
    cap = find(wf, "caption")
    wf[cap]["inputs"]["source"] = [find(wf, "prompt"), 0]


def add_refs(wf: dict, refs: list[str], multiple: int = 32) -> None:
    """refs = ชื่อไฟล์ใน input dir ของ ComfyUI สำหรับ image 2, 3, ... (image 1 คือ RMB:source)"""
    mp = find(wf, "magic_prompt", required=False)
    rml = find(wf, "refs")
    for i, name in enumerate(refs, start=2):
        load = _add(wf, "LoadImage", {"image": name}, f"RMB:ref{i}")
        rez = _add(wf, "ResizeImageMaskNode", {"input": [load, 0], "resize_type": "stretch to multiple",
                                               "resize_type.multiple": multiple, "scale_method": "lanczos"},
                   f"RMB:ref{i}_resize")
        if mp:
            wf[mp]["inputs"][f"images.image{i}"] = [load, 0]
        wf[rml]["inputs"][f"images.image{i - 1}"] = [rez, 0]


def set_snapback(wf: dict, snap: dict | None) -> None:
    nid = find(wf, "snapback", required=False)
    if nid is None:
        return
    if not snap or not snap.get("enabled", True):
        src = wf[nid]["inputs"]["image"]
        for cid, k in _consumers(wf, nid):
            wf[cid]["inputs"][k] = list(src)
        del wf[nid]
        return
    ins = wf[nid]["inputs"]
    for k, cast in (("change_threshold", float), ("blur", float), ("feather", float), ("shade_match", bool)):
        if k in snap and snap[k] is not None:
            ins[k] = cast(snap[k])


# ---------------------------------------------------------------- main entry
def build(wf_template: dict, preset: dict, files: dict, req: dict) -> dict:
    """req (ค่าที่ผ่าน clamp แล้วจาก jobs.py):
        prompt, seed, magic (bool), magic_seed, caption (str|None: ใช้ caption ที่แก้เองแทน Magic Prompt),
        steps, aspect, megapixels, prefix,
        edit: source, refs [..], snapback {...}
    """
    wf = copy.deepcopy(wf_template)
    set_models(wf, preset.get("models") or {}, files)
    text = req.get("caption") or req.get("prompt") or ""
    wf[find(wf, "prompt")]["inputs"]["value"] = text
    magic_on = bool(req.get("magic")) and not req.get("caption")
    set_magic(wf, magic_on, preset.get("magic_prompt") or {}, int(req.get("magic_seed", 42)))

    smp = preset.get("sampling") or {}
    sch = wf[find(wf, "scheduler")]["inputs"]
    sch["steps"] = int(req.get("steps") or smp.get("steps", 12))
    for k in ("mu", "std", "alpha"):
        if k in smp:
            sch[k] = float(smp[k])
    s = find(wf, "sampler", required=False)
    if s and smp.get("sampler"):
        wf[s]["inputs"]["sampler_name"] = smp["sampler"]
    wf[find(wf, "noise")]["inputs"]["noise_seed"] = int(req.get("seed", 0))

    if preset.get("mode") == "generate":
        r = wf[find(wf, "resolution")]["inputs"]
        r["aspect_ratio"] = req.get("aspect") or r["aspect_ratio"]
        r["megapixels"] = float(req.get("megapixels") or r["megapixels"])
        r["multiple"] = int((preset.get("resolution") or {}).get("multiple", 32))
    else:
        if not req.get("source"):
            raise BuildError("Precise Edit ต้องมีภาพต้นฉบับ (image 1)")
        wf[find(wf, "source")]["inputs"]["image"] = req["source"]
        add_refs(wf, list(req.get("refs") or []))
        set_snapback(wf, req.get("snapback"))

    save = find(wf, "save")
    if req.get("prefix"):
        wf[save]["inputs"]["filename_prefix"] = req["prefix"]
    wf = prune_unused(wf)
    check_links(wf)
    return wf


def build_magic_preview(wf_template: dict, preset: dict, files: dict, req: dict) -> dict:
    """prompt สำหรับปุ่ม Preview Magic Prompt: รันเฉพาะ Qwen3-VL + LoRA แล้วอ่าน caption จาก RMB:caption"""
    wf = copy.deepcopy(wf_template)
    set_models(wf, preset.get("models") or {}, files)
    wf[find(wf, "prompt")]["inputs"]["value"] = req.get("prompt") or ""
    magic = preset.get("magic_prompt") or {}
    mp = wf[find(wf, "magic_prompt")]["inputs"]
    mp["seed"] = int(req.get("magic_seed", 42))
    for k in ("max_length", "temperature", "top_k", "top_p"):
        if k in magic:
            mp[k] = magic[k]
    r = find(wf, "resolution", required=False)
    if r:
        wf[r]["inputs"]["aspect_ratio"] = req.get("aspect") or wf[r]["inputs"]["aspect_ratio"]
        wf[r]["inputs"]["megapixels"] = float(req.get("megapixels") or wf[r]["inputs"]["megapixels"])
    images = ([req["source"]] if req.get("source") else []) + list(req.get("refs") or [])
    if images:
        # โหมดแก้ภาพ: Magic Prompt ดูภาพแทนสัดส่วน (width/height ไม่ถูกใช้)
        for k in ("width", "height"):
            mp.pop(k, None)
        for i, name in enumerate(images, start=1):
            load = _add(wf, "LoadImage", {"image": name}, f"RMB:image{i}")
            wf[find(wf, "magic_prompt")]["inputs"][f"images.image{i}"] = [load, 0]
    wf = prune_unused(wf)
    check_links(wf)
    return wf


def build_upscale(wf_template: dict, upscaler: dict, files: dict, req: dict) -> dict:
    """✨ Upscale Image: req = {source (ชื่อไฟล์ใน input dir), factor (2|4), prefix}
    โมเดลขยาย ×scale เสมอ แล้ว RMB:scale ย่อกลับให้ได้ factor ที่เลือก (×2 จาก 4x = 0.5)"""
    if not req.get("source"):
        raise BuildError("Upscale ต้องมีภาพต้นฉบับ")
    wf = copy.deepcopy(wf_template)
    set_models(wf, upscaler.get("models") or {}, files)
    wf[find(wf, "source")]["inputs"]["image"] = req["source"]
    scale = float(upscaler.get("scale", 4))
    factor = float(req.get("factor") or upscaler.get("default_factor", 2))
    wf[find(wf, "scale")]["inputs"]["scale_by"] = round(factor / scale, 4)
    if req.get("prefix"):
        wf[find(wf, "save")]["inputs"]["filename_prefix"] = req["prefix"]
    wf = prune_unused(wf)
    check_links(wf)
    return wf
