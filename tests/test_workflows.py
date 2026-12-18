"""สร้าง prompt จาก workflow ทุกกรณีแล้วตรวจชื่อ input / link ตาม schema ของ ComfyUI v0.48.0

    python -m pytest tests/test_workflows.py
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "studio"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import registry as regmod  # noqa: E402
import workflow_builder as wb  # noqa: E402
from schemas import check_prompt  # noqa: E402

REG = regmod.load_registry(ROOT)
FILES = REG["files"]
WF = {n: wb.load_workflow(os.path.join(ROOT, "workflows", n)) for n in os.listdir(os.path.join(ROOT, "workflows"))
      if n.endswith(".json")}


def by_class(prompt, ct):
    return [(k, v) for k, v in prompt.items() if v["class_type"] == ct]


def one(prompt, ct):
    found = by_class(prompt, ct)
    assert len(found) == 1, f"{ct}: {len(found)}"
    return found[0][1]


def text_value(pr, link):
    """ข้อความที่เข้า CLIPTextEncode (ผ่าน RMB:caption = PreviewAny ซึ่งส่ง STRING ต่อ)"""
    node = pr[link[0]]
    while node["class_type"] == "PreviewAny":
        node = pr[node["inputs"]["source"][0]]
    return node["class_type"], node["inputs"].get("value")


def build(key, **req):
    p = regmod.preset(REG, key, "L4")
    base = {"prompt": "a neon cat", "seed": 7, "magic": False, "magic_seed": 42, "steps": 12,
            "aspect": "16:9 (Widescreen)", "megapixels": 2, "prefix": "2026-12-14/test"}
    base.update(req)
    return wb.build(WF[p["workflow"]], p, FILES, base), p


def test_templates_are_valid_api_format():
    for name, wf in WF.items():
        assert check_prompt(wf) == [], name
        raw = json.load(open(os.path.join(ROOT, "workflows", name), encoding="utf-8"))
        assert all("class_type" in v for k, v in raw.items() if not k.startswith("_")), name


def test_t2i_magic_off():
    pr, _ = build("ideogram46_t2i")
    assert check_prompt(pr) == []
    assert not by_class(pr, "Ideogram46MagicPrompt") and not by_class(pr, "LoraLoader")
    assert not by_class(pr, "ComfySwitchNode")
    enc = one(pr, "CLIPTextEncode")["inputs"]
    assert text_value(pr, enc["text"]) == ("PrimitiveStringMultiline", "a neon cat")
    sch = one(pr, "Ideogram4Scheduler")["inputs"]
    assert (sch["steps"], sch["mu"], sch["std"], sch["alpha"]) == (12, 1.25, 2.25, 0.25)
    assert one(pr, "ResolutionSelector")["inputs"]["aspect_ratio"] == "16:9 (Widescreen)"
    assert one(pr, "ResolutionSelector")["inputs"]["megapixels"] == 2.0
    assert one(pr, "RandomNoise")["inputs"]["noise_seed"] == 7
    assert one(pr, "CLIPLoader")["inputs"] == {"clip_name": "qwen3vl_8b_int8_convrot.safetensors", "type": "ideogram4",
                                               **({"device": "default"} if "device" in one(pr, "CLIPLoader")["inputs"] else {})}
    assert one(pr, "UNETLoader")["inputs"]["unet_name"] == "ideogram_4.6_int8_convrot.safetensors"
    assert one(pr, "VAELoader")["inputs"]["vae_name"] == "flux2-vae.safetensors"
    assert one(pr, "SaveImage")["inputs"]["filename_prefix"] == "2026-12-14/test"
    # no CFG: BasicGuider, ไม่มี CFGGuider
    assert by_class(pr, "BasicGuider") and not by_class(pr, "CFGGuider")


def test_t2i_magic_on():
    pr, _ = build("ideogram46_t2i", magic=True, magic_seed=9)
    assert check_prompt(pr) == []
    mp = one(pr, "Ideogram46MagicPrompt")["inputs"]
    assert mp["seed"] == 9 and isinstance(mp["width"], list) and isinstance(mp["height"], list)
    lora = one(pr, "LoraLoader")["inputs"]
    assert lora["lora_name"] == "qwen3vl_8b_ideogram_4.6_magic_prompt_lora_bf16.safetensors"
    assert lora["strength_model"] == 0
    # Magic Prompt ใช้ clip ที่มี LoRA ส่วน CLIPTextEncode ใช้ clip ที่ไม่มี LoRA
    assert pr[mp["clip"][0]]["class_type"] == "LoraLoader"
    enc = one(pr, "CLIPTextEncode")["inputs"]
    assert pr[enc["clip"][0]]["class_type"] == "CLIPLoader"
    assert by_class(pr, "PreviewAny")
    assert text_value(pr, enc["text"])[0] == "ComfySwitchNode"


def test_caption_override_skips_magic():
    pr, _ = build("ideogram46_t2i", magic=True, caption='{"caption": "edited"}')
    assert not by_class(pr, "Ideogram46MagicPrompt")
    enc = one(pr, "CLIPTextEncode")["inputs"]
    assert text_value(pr, enc["text"]) == ("PrimitiveStringMultiline", '{"caption": "edited"}')


def test_edit_five_images():
    refs = ["r2.png", "r3.png", "r4.png", "r5.png"]
    pr, _ = build("ideogram46_edit", source="src.png", refs=refs, magic=True,
                  snapback={"enabled": True, "change_threshold": 20, "blur": 4, "feather": 30, "shade_match": False})
    assert check_prompt(pr) == []
    loads = {v["inputs"]["image"]: k for k, v in by_class(pr, "LoadImage")}
    assert set(loads) == {"src.png", *refs}
    mp = one(pr, "Ideogram46MagicPrompt")["inputs"]
    rml = one(pr, "ReferenceMultiLatent")["inputs"]
    assert rml["resolution"] == "keep resolution"
    # model card: Magic Prompt ใช้ clip + LoRA แต่ caption ต้อง encode ด้วย qwen3vl_8b ที่ไม่มี LoRA
    assert pr[mp["clip"][0]]["class_type"] == "LoraLoader"
    assert pr[one(pr, "CLIPTextEncode")["inputs"]["clip"][0]]["class_type"] == "CLIPLoader"
    assert sorted(k for k in mp if k.startswith("images.")) == [f"images.image{i}" for i in range(1, 6)]
    assert sorted(k for k in rml if k.startswith("images.")) == [f"images.image{i}" for i in range(0, 5)]

    def root_image(link):     # ตามสายกลับไปหา LoadImage
        nid = link[0]
        while pr[nid]["class_type"] != "LoadImage":
            nid = pr[nid]["inputs"]["input"][0] if "input" in pr[nid]["inputs"] else pr[nid]["inputs"]["image"][0]
        return pr[nid]["inputs"]["image"]
    order = ["src.png"] + refs
    for i in range(5):
        assert root_image(mp[f"images.image{i + 1}"]) == order[i]
        assert root_image(rml[f"images.image{i}"]) == order[i]
    # latent ของ sampler มาจาก ReferenceMultiLatent (slot 2) ไม่ใช่ EmptyLatent
    sca = one(pr, "SamplerCustomAdvanced")["inputs"]
    assert pr[sca["latent_image"][0]]["class_type"] == "ReferenceMultiLatent" and sca["latent_image"][1] == 2
    sb = one(pr, "Ideogram46Snapback")["inputs"]
    assert (sb["change_threshold"], sb["blur"], sb["feather"], sb["shade_match"]) == (20, 4, 30, False)
    assert root_image(sb["reference"]) == "src.png"
    save = one(pr, "SaveImage")["inputs"]
    assert pr[save["images"][0]]["class_type"] == "Ideogram46Snapback"


def test_edit_snapback_off_magic_off():
    pr, _ = build("ideogram46_edit", source="src.png", refs=[], magic=False, snapback={"enabled": False})
    assert check_prompt(pr) == []
    assert not by_class(pr, "Ideogram46Snapback") and not by_class(pr, "Ideogram46MagicPrompt")
    save = one(pr, "SaveImage")["inputs"]
    assert pr[save["images"][0]]["class_type"] == "VAEDecode"
    assert len(by_class(pr, "LoadImage")) == 1


def test_edit_requires_source():
    try:
        build("ideogram46_edit", refs=[])
    except wb.BuildError:
        return
    raise AssertionError("ควร error เมื่อไม่มีภาพต้นฉบับ")


def test_magic_preview_text_and_images():
    p = regmod.preset(REG, "ideogram46_t2i", "L4")
    t = WF[p["magic_workflow"]]
    pr = wb.build_magic_preview(t, p, FILES, {"prompt": "x", "magic_seed": 3, "aspect": "1:1 (Square)", "megapixels": 1})
    assert check_prompt(pr) == []
    # UNETLoader ยังอยู่เพราะ LoraLoader ต้องมี model (strength_model 0) และ ComfyUI cache ไว้ใช้ตอน Generate ต่อ
    assert not by_class(pr, "SaveImage") and not by_class(pr, "SamplerCustomAdvanced")
    assert by_class(pr, "PreviewAny") and one(pr, "Ideogram46MagicPrompt")["inputs"]["seed"] == 3
    pr = wb.build_magic_preview(t, p, FILES, {"prompt": "x", "source": "a.png", "refs": ["b.png"]})
    assert check_prompt(pr) == []
    mp = one(pr, "Ideogram46MagicPrompt")["inputs"]
    assert "width" not in mp and "images.image1" in mp and "images.image2" in mp
    assert not by_class(pr, "ResolutionSelector")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_upscale_x2_x4():
    u = regmod.upscalers(REG)["ultrasharp"]
    for factor, scale_by in ((2, 0.5), (4, 1.0)):
        pr = wb.build_upscale(WF[u["workflow"]], u, FILES, {"source": "upscale_src/a.png", "factor": factor,
                                                            "prefix": "2026-12-17/a_UP-x2_UltraSharp"})
        assert check_prompt(pr) == []
        assert one(pr, "ImageScaleBy")["inputs"]["scale_by"] == scale_by
        assert one(pr, "UpscaleModelLoader")["inputs"]["model_name"] == "4x-UltraSharp.safetensors"
        assert one(pr, "LoadImage")["inputs"]["image"] == "upscale_src/a.png"
        assert one(pr, "SaveImage")["inputs"]["filename_prefix"] == "2026-12-17/a_UP-x2_UltraSharp"
    try:
        wb.build_upscale(WF[u["workflow"]], u, FILES, {"factor": 2})
        raise AssertionError("ต้อง error เมื่อไม่มีภาพ")
    except wb.BuildError:
        pass
