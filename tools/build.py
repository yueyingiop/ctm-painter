"""Build a portable Windows folder and distribution ZIP with PyInstaller."""
from __future__ import annotations

import shutil
import subprocess
import sys
import importlib.metadata
from pathlib import Path

from PIL import Image, ImageDraw

root = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8")
assets = root / "ctm_painter" / "data"
assets.mkdir(exist_ok=True)
icon = Image.new("RGBA", (128, 128), (24, 34, 42, 255))
drawing = ImageDraw.Draw(icon)
drawing.rounded_rectangle((12, 12, 116, 116), radius=20, fill="#2d5446")
for left, top, right, bottom in ((14, 51, 114, 77), (51, 14, 77, 114)):
    drawing.rectangle((left, top, right, bottom), fill="#88cba5")
drawing.rectangle((39, 39, 89, 89), fill="#dfbb59")
drawing.rectangle((48, 48, 80, 80), fill="#f4da8b")
icon.save(assets / "app.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128)])
for name, points in (("arrow-down", [(1, 2), (9, 2), (5, 7)]),
                      ("arrow-up", [(1, 7), (9, 7), (5, 2)])):
    arrow = Image.new("RGBA", (11, 10))
    ImageDraw.Draw(arrow).polygon(points, fill="#c6d6dc")
    arrow.save(assets / f"{name}.png")

if "--assets-only" in sys.argv:
    raise SystemExit(0)

arguments = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir",
             "--name", "连接纹理绘制器", "--distpath", str(root / "发布"),
             "--workpath", str(root / ".build"), "--specpath", str(root / ".build"),
             "--icon", str(assets / "app.ico")]
for relative in ("data", "vendor", "forge"):
    arguments.extend(["--add-data", f"{root / 'ctm_painter' / relative};ctm_painter/{relative}"])
for relative in ("preview.html", "preview.js"):
    arguments.extend(["--add-data", f"{root / 'ctm_painter' / relative};ctm_painter"])
for module in ("tkinter", "matplotlib", "pandas", "numpy", "scipy", "pytest"):
    arguments.extend(["--exclude-module", module])
arguments.append(str(root / "main.py"))
subprocess.run(arguments, cwd=root, check=True)
output = root / "发布" / "连接纹理绘制器"
shutil.copy2(root / "README.md", output / "README.md")
(output / "待确认事项.md").unlink(missing_ok=True)
license_directory = output / "licenses"
license_directory.mkdir(exist_ok=True)
shutil.copy2(root / "ctm_painter" / "vendor" / "THREE-LICENSE.txt", license_directory)
shutil.copytree(root / "ctm_painter" / "vendor" / "licenses", license_directory, dirs_exist_ok=True)
pillow = importlib.metadata.distribution("Pillow")
for file in pillow.files or []:
    if str(file).endswith(".dist-info/LICENSE"):
        shutil.copy2(pillow.locate_file(file), license_directory / "Pillow-LICENSE.txt")
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.exists():
    shutil.copy2(python_license, license_directory / "Python-LICENSE.txt")
zip_path = shutil.make_archive(str(root / "发布" / "连接纹理绘制器-Windows-x64"), "zip",
                             root_dir=root / "发布", base_dir="连接纹理绘制器")
print("Built", zip_path)
