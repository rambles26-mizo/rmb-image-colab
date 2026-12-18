"""ชื่อ input ของโหนดที่ workflow ใช้ ตาม ComfyUI v0.48.0 (comfy_extras/nodes_ideogram4.py, nodes_edit_model.py,
nodes_resolution.py, nodes_post_processing.py, nodes_logic.py, nodes_upscale_model.py ฯลฯ)

ใช้ตรวจ workflow แบบ static เพราะเครื่องทดสอบไม่มี GPU / torch ถ้าอัปเกรด ComfyUI แล้วชื่อ input เปลี่ยน ให้แก้ที่นี่
คีย์ที่ลงท้าย ".*" = prefix ของ input แบบ dynamic (Autogrow / DynamicCombo) ซึ่ง API format เขียนเป็น "images.image1"
"""
SCHEMAS = {
    "BasicGuider": {"required": {"model", "conditioning"}},
    "CLIPLoader": {"required": {"clip_name", "type"}, "optional": {"device"}},
    "CLIPTextEncode": {"required": {"text", "clip"}},
    "ComfySwitchNode": {"required": {"switch", "on_false", "on_true"}},
    "EmptyFlux2LatentImage": {"required": {"width", "height", "batch_size"}},
    "GetImageSize": {"required": {"image"}},
    "Ideogram46MagicPrompt": {"required": {"clip", "prompt", "seed", "max_length", "temperature", "top_k", "top_p"},
                              "optional": {"width", "height", "images.image*"}},
    "Ideogram46Snapback": {"required": {"image", "reference", "change_threshold", "blur", "feather", "shade_match"},
                           "optional": {"mask"}},
    "Ideogram4Scheduler": {"required": {"steps", "width", "height", "mu", "std"}, "optional": {"alpha"}},
    "KSamplerSelect": {"required": {"sampler_name"}},
    "LoadImage": {"required": {"image"}},
    "LoraLoader": {"required": {"model", "clip", "lora_name", "strength_model", "strength_clip"}},
    "PreviewAny": {"required": {"source"}},
    "PrimitiveBoolean": {"required": {"value"}},
    "PrimitiveStringMultiline": {"required": {"value"}},
    "RandomNoise": {"required": {"noise_seed"}},
    "ReferenceMultiLatent": {"required": {"positive", "resolution"},
                             "optional": {"negative", "vae", "resolution.megapixels", "images.image*"}},
    "ResizeImageMaskNode": {"required": {"input", "resize_type", "scale_method"}, "optional": {"resize_type.*"}},
    "ResolutionSelector": {"required": {"aspect_ratio", "megapixels", "multiple"}},
    "SamplerCustomAdvanced": {"required": {"noise", "guider", "sampler", "sigmas", "latent_image"}},
    "SaveImage": {"required": {"images", "filename_prefix"}},
    "UNETLoader": {"required": {"unet_name", "weight_dtype"}},
    "UpscaleModelLoader": {"required": {"model_name"}},
    "ImageUpscaleWithModel": {"required": {"upscale_model", "image"}},
    "ImageScaleBy": {"required": {"image", "upscale_method", "scale_by"}},
    "VAEDecode": {"required": {"samples", "vae"}},
    "VAELoader": {"required": {"vae_name"}},
}

# ค่าที่ combo รับได้ (เฉพาะที่ workflow ตั้งเป็นค่าคงที่)
COMBOS = {
    ("CLIPLoader", "type"): {"ideogram4"},
    ("ImageScaleBy", "upscale_method"): {"nearest-exact", "bilinear", "area", "bicubic", "lanczos"},
    ("ReferenceMultiLatent", "resolution"): {"keep resolution", "resize"},
    ("ResolutionSelector", "aspect_ratio"): {"1:1 (Square)", "2:3 (Portrait Photo)", "3:2 (Photo)",
                                             "3:4 (Portrait Standard)", "4:3 (Standard)",
                                             "9:16 (Portrait Widescreen)", "16:9 (Widescreen)", "21:9 (Ultrawide)"},
}

# output ที่แต่ละโหนดมี (index สูงสุด) ใช้ตรวจว่า link ไม่ชี้ slot ที่ไม่มี
OUTPUTS = {
    "UNETLoader": 1, "CLIPLoader": 1, "VAELoader": 1, "LoraLoader": 2, "PrimitiveStringMultiline": 1,
    "PrimitiveBoolean": 1, "Ideogram46MagicPrompt": 1, "ComfySwitchNode": 1, "PreviewAny": 1, "CLIPTextEncode": 1,
    "KSamplerSelect": 1, "RandomNoise": 1, "BasicGuider": 1, "Ideogram4Scheduler": 1, "SamplerCustomAdvanced": 2,
    "VAEDecode": 1, "SaveImage": 0, "ResolutionSelector": 2, "EmptyFlux2LatentImage": 1, "LoadImage": 2,
    "ResizeImageMaskNode": 1, "GetImageSize": 3, "ReferenceMultiLatent": 3, "Ideogram46Snapback": 1,
    "UpscaleModelLoader": 1, "ImageUpscaleWithModel": 1, "ImageScaleBy": 1,
}


def check_node(nid: str, node: dict) -> list[str]:
    ct = node["class_type"]
    sc = SCHEMAS.get(ct)
    if sc is None:
        return [f"{nid}: ไม่รู้จัก class_type {ct} (เพิ่มใน tests/schemas.py)"]
    allowed = sc["required"] | sc.get("optional", set())
    errs = []
    for k in node["inputs"]:
        ok = k in allowed or any(a.endswith("*") and k.startswith(a[:-1]) for a in allowed)
        if not ok:
            errs.append(f"{nid} {ct}: ไม่มี input '{k}'")
    for k in sc["required"]:
        if k not in node["inputs"]:
            errs.append(f"{nid} {ct}: ขาด input '{k}'")
    for (cls, key), vals in COMBOS.items():
        v = node["inputs"].get(key)
        if ct == cls and isinstance(v, str) and v not in vals:
            errs.append(f"{nid} {ct}.{key} = '{v}' ไม่อยู่ในตัวเลือก")
    return errs


def check_prompt(prompt: dict) -> list[str]:
    errs = []
    for nid, node in prompt.items():
        errs += check_node(nid, node)
        for k, v in node["inputs"].items():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                src = prompt.get(v[0])
                if src is None:
                    errs.append(f"{nid}.{k} ชี้โหนด {v[0]} ที่ไม่มี")
                elif v[1] >= OUTPUTS.get(src["class_type"], 99):
                    errs.append(f"{nid}.{k} ชี้ output {v[1]} ของ {src['class_type']} ที่ไม่มี")
    return errs
