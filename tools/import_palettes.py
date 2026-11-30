"""Extract built-in color cards from the user's workbook."""
from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path

import openpyxl


def extract(path: Path) -> dict:
    workbook = openpyxl.load_workbook(path)
    groups = {}
    for sheet in workbook:
        theme = None
        for row in sheet.iter_rows(min_row=3):
            if row[0].value:
                theme = str(row[0].value).strip()
            if not theme or len(row) < 3 or not row[1].value:
                continue
            colors = []
            for cell in row[2:18]:
                value = str(cell.value or "").strip()
                if value and not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                    raise ValueError(f"{sheet.title}!{cell.coordinate} 颜色无效")
                if value:
                    colors.append(value.upper())
            if not colors:
                continue
            cards = groups.setdefault(theme, [])
            cards.append({"id": uuid.uuid5(uuid.NAMESPACE_URL, f"ctm-palette/{theme}/{row[1].value}").hex,
                          "name": str(row[1].value), "colors": colors,
                          "source": f"{sheet.title}!{row[1].coordinate}"})
    return {"version": 1, "source": path.name,
            "groups": [{"id": uuid.uuid5(uuid.NAMESPACE_URL, "ctm-palette-group/" + name).hex,
                        "name": name, "cards": cards} for name, cards in groups.items()]}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    root = Path(__file__).resolve().parent.parent
    source = root / "配色卡.xlsx"
    if not source.exists():
        source = root.parent / source.name
    data = extract(source)
    (root / "ctm_painter/data/palettes.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print([(group["name"], len(group["cards"])) for group in data["groups"]])
