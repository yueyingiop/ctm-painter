"""Read connection diagrams from the supplied workbook without changing it."""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

import openpyxl

DIRECTIONS = [("N", 0, -1), ("E", 1, 0), ("S", 0, 1), ("W", -1, 0),
              ("NE", 1, -1), ("SE", 1, 1), ("SW", -1, 1), ("NW", -1, -1)]
COLORS = {"FFFF0000": "primary", "FF00B050": "secondary", "FF00B0F0": "ignored"}


def extract(path: Path) -> dict:
    workbook = openpyxl.load_workbook(path)
    sheets = {}
    for sheet in workbook:
        category = "four"
        diagrams = []
        for row in sheet:
            for cell in row:
                if cell.value == "八象连接":
                    category = "eight"
                if cell.fill.fgColor.type != "rgb" or cell.fill.fgColor.rgb != "FFFFFF00":
                    continue
                roles = {}
                for name, dx, dy in DIRECTIONS:
                    neighbor = sheet.cell(cell.row + dy, cell.column + dx)
                    color = neighbor.fill.fgColor
                    if color.type == "rgb" and color.rgb in COLORS:
                        roles[name] = COLORS[color.rgb]
                mask = sum(1 << i for i, (name, _, _) in enumerate(DIRECTIONS) if name in roles)
                diagrams.append({"type": category, "cell": cell.coordinate,
                                 "mask": mask, "roles": roles})
        sheets[sheet.title] = diagrams
    return {"source": path.name, "directions": [d[0] for d in DIRECTIONS], "sheets": sheets}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    source = root / "连接纹理.xlsx"
    if not source.exists():
        source = root.parent / source.name
    result = extract(source)
    target = root / "ctm_painter" / "data" / "connections.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, diagrams in result["sheets"].items():
        for category in ("four", "eight"):
            selected = [d for d in diagrams if d["type"] == category]
            masks = [d["mask"] for d in selected]
            print(name, category, len(masks), "unique", len(set(masks)))
            print("primary groups", dict(sorted(collections.Counter(m & 15 for m in masks).items())))
            if name != "详情" and category == "eight":
                for d in selected:
                    print(d["cell"], d["mask"], d["roles"])
