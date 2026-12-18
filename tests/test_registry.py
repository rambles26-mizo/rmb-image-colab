"""models_registry.yaml: โครงสร้างถูก, preset resolve ได้, tag ที่ preset อ้างมีใน workflow

    python -m pytest tests/test_registry.py   (หรือ python tests/test_registry.py)
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "studio"))
import registry as regmod  # noqa: E402
import workflow_builder as wb  # noqa: E402

REG = regmod.load_registry(ROOT)
WF_DIR = os.path.join(ROOT, "workflows")
HF_FILES = {  # รายชื่อไฟล์ใน ideogram-ai/Ideogram-4.6-dev-Comfy (ตรวจ 2026-12-14)
    "diffusion_models/ideogram_4.6_int8_convrot.safetensors",
    "diffusion_models/ideogram_4.6_bf16.safetensors",
    "text_encoders/qwen3vl_8b_int8_convrot.safetensors",
    "text_encoders/qwen3vl_8b_bf16.safetensors",
    "loras/qwen3vl_8b_ideogram_4.6_magic_prompt_lora_bf16.safetensors",
    "vae/flux2-vae.safetensors",
}


def test_validate_clean():
    assert regmod.validate(REG, WF_DIR) == []


def test_files_match_hf_repo():
    for fk, f in REG["files"].items():
        if f["source"] != "ideogram_comfy":
            continue
        assert f["path"] in HF_FILES, f"{fk}: {f['path']} ไม่มีใน repo"
        assert f["path"].split("/")[0] == f["folder"], fk
        assert f["path"].endswith(f["file"]), fk


def test_presets_resolve_and_tags_exist():
    for key in REG["presets"]:
        for gpu in (None, "L4", "T4", "A100"):
            p = regmod.preset(REG, key, gpu)
            assert p["mode"] in ("generate", "edit")
            wf = wb.load_workflow(os.path.join(WF_DIR, p["workflow"]))
            have = wb.tags(wf)
            for tag in p["models"]:
                assert tag in have, f"{key}: workflow {p['workflow']} ไม่มี RMB:{tag}"
            for t in ("prompt", "noise", "scheduler", "save"):
                assert t in have, f"{key}: ไม่มี RMB:{t}"
            assert p["sampling"]["steps"] == 12


def test_license_notice():
    lic = "model_licenses/LICENSE-IDEOGRAM-4-6-NON-COMMERCIAL"
    assert REG["sources"]["ideogram_comfy"]["license_url"].endswith(lic)
    for key in REG["presets"]:
        p = regmod.preset(REG, key)
        assert p["license_url"].endswith(lic) and "US$1M" in p["license_note"]["en"]


def test_edit_inherits_and_t4_limits():
    e = regmod.preset(REG, "ideogram46_edit", "T4")
    assert e["models"] == regmod.preset(REG, "ideogram46_t2i")["models"]
    assert e["hw"]["max_refs"] == 2
    assert e["hw"]["magic_prompt"] is False
    assert regmod.preset(REG, "ideogram46_edit", "L4")["capabilities"]["refs"]["max"] == 5


def test_download_root_and_search_paths():
    assert regmod.download_root(REG) == "/content/drive/MyDrive/ComfyUI/models"
    keys = [sp["key"] for sp in regmod.search_paths(REG)]
    assert keys == ["rmb_shared", "rmb_video"]
    assert [sp["writable"] for sp in regmod.search_paths(REG)] == [True, False]
    y = regmod.extra_model_paths_yaml(REG)
    assert "rmb_shared:" in y and "rmb_video:" in y and "clip: text_encoders" in y


def test_find_file_prefers_first_path_and_skips_empty():
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, "a"), os.path.join(d, "b")
        reg = regmod.merge(REG, {"storage": {"search_paths": [
            {"key": "a", "path": a, "writable": True}, {"key": "b", "path": b, "writable": False}]}})
        f = reg["files"]["flux2_vae"]
        os.makedirs(os.path.join(a, f["folder"]))
        os.makedirs(os.path.join(b, f["folder"]))
        open(os.path.join(a, f["folder"], f["file"]), "w").close()          # ขนาด 0 = ไม่นับ
        with open(os.path.join(b, f["folder"], f["file"]), "w") as fh:
            fh.write("x")
        assert regmod.find_file(reg, "flux2_vae") == os.path.join(b, f["folder"], f["file"])
        assert regmod.find_file(reg, "ideo46_dit_int8") is None


def test_local_yaml_merges():
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, regmod.LOCAL_NAME), "w") as fh:
            fh.write("bridge: {video_dest: /tmp/x}\npresets: {ideogram46_t2i: {sampling: {steps: 16}}}\n")
        reg = regmod.load_registry(ROOT, d)
        assert reg["bridge"]["video_dest"] == "/tmp/x"
        assert reg["presets"]["ideogram46_t2i"]["sampling"]["steps"] == 16
        assert reg["presets"]["ideogram46_t2i"]["sampling"]["mu"] == 1.25


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_upscaler_shared_with_video_studio():
    ups = regmod.upscalers(REG)
    assert "ultrasharp" in ups and "off" not in ups
    u = ups["ultrasharp"]
    f = REG["files"][u["models"]["upscale_model"]]
    # ชื่อไฟล์/โฟลเดอร์ต้องตรงกับ rmb-video-colab เพื่อใช้ไฟล์เดียวกันบน Drive ไม่โหลดซ้ำ
    assert (f["folder"], f["file"]) == ("upscale_models", "4x-UltraSharp.safetensors")
    roots = [sp["path"] for sp in regmod.search_paths(REG)]
    assert "/content/drive/MyDrive/ComfyUI/models" in roots
    assert "/content/drive/MyDrive/ComfyUI/RMB_Video_Source/models" in roots
    assert u["scale"] == 4 and set(u["factors"]) == {2, 4} and u["free_before"] is True
    wf = wb.load_workflow(os.path.join(WF_DIR, u["workflow"]))
    assert {"source", "upscale_model", "upscale", "scale", "save"} <= wb.tags(wf)


def test_upscaler_found_in_video_folder(tmp_path):
    video = tmp_path / "RMB_Video_Source" / "models"
    (video / "upscale_models").mkdir(parents=True)
    (video / "upscale_models" / "4x-UltraSharp.safetensors").write_bytes(b"x")
    reg = regmod.merge(REG, {"storage": {"search_paths": [
        {"key": "rmb_shared", "path": str(tmp_path / "models"), "writable": True},
        {"key": "rmb_video", "path": str(video), "writable": False}]}})
    assert regmod.find_file(reg, "ultrasharp_4x") == str(video / "upscale_models" / "4x-UltraSharp.safetensors")
    import models as model_status
    st = model_status.status(reg)
    assert st["upscalers"]["ultrasharp"]["ready"]
