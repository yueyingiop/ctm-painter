"""Check the actual packaged executable, image tools and bundled resources."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from PIL import Image

root = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")
package = root / "发布" / "连接纹理绘制器-Windows-x64.zip"
project = root / "验证" / "演示项目.ctmp"
native = "--native" in sys.argv
with tempfile.TemporaryDirectory(prefix="ctm portable 中文 ") as directory:
    temporary = Path(directory)
    with zipfile.ZipFile(package) as archive:
        assert archive.testzip() is None
        assert not any(Path(name).name == "待确认事项.md" for name in archive.namelist())
        assert archive.read("连接纹理绘制器/README.md") == (root / "README.md").read_bytes()
        archive.extractall(temporary)
    distribution = root / "发布" / "连接纹理绘制器"
    assert not any(distribution.rglob("待确认事项.md"))
    assert (distribution / "README.md").read_bytes() == (root / "README.md").read_bytes()
    application = temporary / "连接纹理绘制器"
    executable = application / "连接纹理绘制器.exe"
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    environment["PATH"] = str(Path(environment.get("WINDIR", "C:/Windows")) / "System32")
    environment["QT_QPA_PLATFORM"] = "windows" if native else "offscreen"
    startup = None
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
    started = time.monotonic()
    process = subprocess.run([str(executable), str(project), "--smoke-test"], cwd=temporary,
                             env=environment, timeout=30, capture_output=True,
                             startupinfo=startup,
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    duration = time.monotonic() - started
    assert process.returncode == 0, (process.returncode, process.stderr)
    screenshot = temporary / "界面验证.png"
    export = temporary / "导出验证.zip"
    assert screenshot.exists() and export.exists(), "Executable did not complete UI and export checks"
    dimensions = Image.open(screenshot).size
    assert dimensions[0] >= 1040 and dimensions[1] >= 680, dimensions
    with zipfile.ZipFile(export) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read("manifest.json"))
        assert len(manifest["textures"]) == 165
        assert manifest["block_id"] == "verdant_stone"
        html = archive.read("preview.html").decode("utf-8")
        assert "data:image/png;base64," in html
        assert "/*__PREVIEW_APP__*/" not in html
        assert "requestRender" in html
        adapters = [name for name in archive.namelist() if name.endswith("/ConnectedTextureModels.java")]
        assert len(adapters) == 1
        assert "__JAVA_PACKAGE__" not in archive.read(adapters[0]).decode("utf-8")
    features = json.loads((temporary / "功能验证.json").read_text(encoding="utf-8"))
    assert features["version"] == "1.8.0"
    assert features["builtin_groups"] == 2 and features["builtin_cards"] == 22
    assert all(features[key] for key in ("multilayer_roundtrip", "pending_roundtrip", "independent_detail", "texture_groups_roundtrip", "face_assignments_verified"))
    with zipfile.ZipFile(temporary / "纹理组导出验证.zip") as archive:
        grouped = json.loads(archive.read("manifest.json"))
        assert len(grouped["groups"]) == 2 and len(grouped["textures"]) == 32
        assert grouped["application_mode"] == "top_sides"
        settings = {key: group["spatial_blocking"] for key, group in grouped["groups"].items()}
        assert sorted(settings.values()) == [False, True]
        grouped_model = json.loads(archive.read("assets/examplemod/models/block/connected_block/connected_block.json"))
        assert grouped_model["spatial_blocking"] == settings
    assert features["create_ctm_export"]
    assert features["spatial_blocking"]
    with zipfile.ZipFile(temporary / "机械动力CTM导出验证.zip") as archive:
        create_manifest = json.loads(archive.read("manifest.json"))
        assert create_manifest["mode"] == "create" and len(create_manifest["textures"]) == 47
        connected = "assets/create/textures/block/andesite_casing/andesite_casing_connected.png"
        original = "assets/create/textures/block/andesite_casing/andesite_casing.png"
        with Image.open(io.BytesIO(archive.read(connected))) as atlas, Image.open(io.BytesIO(archive.read(original))) as base:
            assert atlas.size == (128, 128)
            assert atlas.crop((0, 0, 16, 16)).tobytes() == base.tobytes()
            assert atlas.getpixel((64, 0)) == (0, 0, 0, 0)
            assert atlas.getpixel((64, 16)) == (0, 0, 255, 255)
    assert features["animation_export"]
    assert features["workspace_restore"] and features["layer_frame_sequence"]
    assert features["project_home"] and features["multi_project_export"]
    with zipfile.ZipFile(temporary / "多项目导出验证.zip") as archive:
        assert archive.testzip() is None
        for block_id in ("a_block", "b_block"):
            assert f"assets/examplemod/models/block/{block_id}/{block_id}.json" in archive.namelist()
        assert sum(name.endswith("/ConnectedTextureModels.java") for name in archive.namelist()) == 1
    with zipfile.ZipFile(temporary / "动态纹理导出验证.zip") as archive:
        name = "assets/create/textures/block/andesite_casing/andesite_casing_connected.png"
        metadata = json.loads(archive.read(name + ".mcmeta"))["animation"]
        assert metadata == {"width": 128, "height": 128, "frames": [{"index": 0, "time": 3}, {"index": 1, "time": 7}]}
        with Image.open(io.BytesIO(archive.read(name))) as atlas:
            assert atlas.size == (128, 256)
            assert atlas.getpixel((64, 16)) == (0, 0, 255, 255)
            assert atlas.getpixel((64, 144)) == (121, 188, 148, 255)
    for relative in ("preview.html", "preview.js", "data/connections.json", "data/palettes.json", "forge/ConnectedTextureModels.java.template"):
        source = (root / "ctm_painter" / relative).read_bytes()
        packaged = (application / "_internal" / "ctm_painter" / relative).read_bytes()
        assert hashlib.sha256(source).digest() == hashlib.sha256(packaged).digest(), relative
    for name in ("THREE-LICENSE.txt", "LGPL-3.0-only.txt", "GPL-3.0-only.txt", "Python-LICENSE.txt", "Pillow-LICENSE.txt"):
        assert (application / "licenses" / name).exists(), name
    screenshot_name = "Windows原生界面验证.png" if native else "便携版独立运行验证.png"
    shutil.copy2(screenshot, root / "验证" / screenshot_name)
    feature_screenshot = "Windows原生新增功能验证.png" if native else "便携版新增功能验证.png"
    shutil.copy2(temporary / "新增功能界面验证.png", root / "验证" / feature_screenshot)
    create_screenshot = "Windows原生机械动力CTM验证.png" if native else "便携版机械动力CTM验证.png"
    shutil.copy2(temporary / "机械动力CTM界面验证.png", root / "验证" / create_screenshot)
    animation_screenshot = "Windows原生动态纹理验证.png" if native else "便携版动态纹理验证.png"
    shutil.copy2(temporary / "动态纹理界面验证.png", root / "验证" / animation_screenshot)
    workspace_screenshot = "Windows原生工作区验证.png" if native else "便携版工作区验证.png"
    shutil.copy2(temporary / "工作区界面验证.png", root / "验证" / workspace_screenshot)
    home_screenshot = "Windows原生主页验证.png" if native else "便携版主页验证.png"
    shutil.copy2(temporary / "主页界面验证.png", root / "验证" / home_screenshot)
    shutil.copy2(export, root / "验证" / "便携版导出验证.zip")
    report = {"status": "PASS", "qt_platform": environment["QT_QPA_PLATFORM"],
              "screenshot_size": dimensions, "startup_and_export_seconds": round(duration, 2),
              "python_removed_from_path": True, "chinese_and_spaced_install_path": True,
              "packaged_texture_count": 165, "bundled_sources_match": True,
              "features": features,
              "licenses_present": True, "executable_sha256": hashlib.sha256(executable.read_bytes()).hexdigest()}
    report["user_readme_matches"] = True
    report["internal_notes_excluded"] = True
    report_name = "native-runtime-report.json" if native else "portable-report.json"
    (root / "验证" / report_name).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
