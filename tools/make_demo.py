"""Create a small reproducible project for end-to-end verification."""
from __future__ import annotations

import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
from ctm_painter.exporter import export_bundle
from ctm_painter.project import Project, atomic_write


def make_project() -> Project:
    project = Project(size=16, namespace="pixelsky", block_id="verdant_stone")
    rng = random.Random(42)
    for y in range(16):
        for x in range(16):
            noise = rng.randint(-12, 12)
            project.base.putpixel((x, y), (51 + noise, 85 + noise, 76 + noise, 255))
    base_draw = ImageDraw.Draw(project.base)
    base_draw.rectangle((3, 4, 5, 5), fill=(74, 114, 96, 255))
    base_draw.rectangle((11, 9, 12, 12), fill=(35, 67, 61, 255))
    for pattern in project.rules.patterns:
        drawing = ImageDraw.Draw(project.layers[pattern.mask])
        dark = (20, 42, 37, 255)
        light = (133, 169, 113, 255)
        if not pattern.mask & 1:
            drawing.rectangle((0, 0, 15, 1), fill=dark)
            drawing.line((1, 2, 14, 2), fill=light)
        if not pattern.mask & 2:
            drawing.rectangle((14, 0, 15, 15), fill=dark)
            drawing.line((13, 2, 13, 13), fill=light)
        if not pattern.mask & 4:
            drawing.rectangle((0, 14, 15, 15), fill=dark)
            drawing.line((1, 13, 14, 13), fill=light)
        if not pattern.mask & 8:
            drawing.rectangle((0, 0, 1, 15), fill=dark)
            drawing.line((2, 2, 2, 13), fill=light)
        for corner, (a, b, x, y) in enumerate(((0, 1, 14, 0), (1, 2, 14, 14),
                                                (2, 3, 0, 14), (3, 0, 0, 0))):
            if pattern.mask & (1 << a) and pattern.mask & (1 << b) and not pattern.mask & (1 << (corner + 4)):
                drawing.rectangle((x, y, x + 1, y + 1), fill=light)
    project.base_done = project.started = True
    project.completed = set(project.layers)
    project.colors = ["#85A971", "#142A25", "#33554C"]
    project.active = "2"
    return project


if __name__ == "__main__":
    output = root / "验证"
    output.mkdir(exist_ok=True)
    project = make_project()
    project.save(output / "演示项目.ctmp")
    export_bundle(project, output / "演示导出.zip")
    from ctm_painter.exporter import preview_html
    atomic_write(output / "preview.html", preview_html(project).encode("utf-8"))
    print("Demo project and export generated")
