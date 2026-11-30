"""Persistent theme folders and ordered color cards."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

from PIL import Image


MAX_EXTRACTED_COLORS = 256


def dominant_colors(image: Image.Image, count: int) -> list[str]:
    """Extract representative colors, ordered by their visible pixel coverage."""
    if not 4 <= count <= MAX_EXTRACTED_COLORS:
        raise ValueError("请提取 4 到 256 种颜色")
    rgba = image.convert("RGBA")
    bounds = rgba.getchannel("A").getbbox()
    if bounds is None:
        return []
    sample = rgba.crop(bounds)
    sample.thumbnail((288, 288), Image.Resampling.NEAREST)
    visible = [(r, g, b, a) for r, g, b, a in sample.getdata() if a]
    if not visible:
        pixel = next(pixel for pixel in rgba.getdata() if pixel[3])
        visible = [pixel]
    weights = Counter()
    for r, g, b, alpha in visible:
        weights[(r, g, b)] += alpha
    if len(weights) > count:
        source = Image.new("RGB", (len(visible), 1))
        source.putdata([(r, g, b) for r, g, b, _ in visible])
        quantized = source.quantize(count)
        palette = quantized.getpalette()
        frequencies = Counter()
        for index, pixel in zip(quantized.getdata(), visible):
            frequencies[index] += pixel[3]
        weights.clear()
        for index, weight in frequencies.items():
            weights[tuple(palette[index * 3:index * 3 + 3])] += weight
    return ["#%02X%02X%02X" % color for color, _ in weights.most_common(count)]


def validate_colors(colors: list[str]) -> list[str]:
    result = [value.strip().upper() for value in colors if value.strip()]
    if not result:
        raise ValueError("每张色卡至少需要一个颜色")
    if any(not re.fullmatch(r"#[0-9A-F]{6}", color) for color in result):
        raise ValueError("颜色应采用 #RRGGBB 格式")
    return result


class PaletteLibrary:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as database:
            database.execute("CREATE TABLE IF NOT EXISTS groups (id TEXT PRIMARY KEY, name TEXT NOT NULL)")
            database.execute("CREATE TABLE IF NOT EXISTS cards (id TEXT PRIMARY KEY, group_id TEXT NOT NULL "
                             "REFERENCES groups(id) ON DELETE CASCADE, name TEXT NOT NULL, colors TEXT NOT NULL)")
            database.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
            if database.execute("SELECT value FROM settings WHERE name='builtins-v1'").fetchone() is None:
                source = Path(__file__).parent / "data" / "palettes.json"
                for group in json.loads(source.read_text(encoding="utf-8"))["groups"]:
                    database.execute("INSERT OR IGNORE INTO groups VALUES (?, ?)", (group["id"], group["name"]))
                    for card in group["cards"]:
                        database.execute("INSERT OR IGNORE INTO cards VALUES (?, ?, ?, ?)",
                                         (card["id"], group["id"], card["name"], json.dumps(card["colors"])))
                database.execute("INSERT OR IGNORE INTO settings VALUES ('builtins-v1', 'installed')")

    @contextmanager
    def connection(self):
        database = sqlite3.connect(self.path, timeout=10)
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA foreign_keys=ON")
        try:
            with database:
                yield database
        finally:
            database.close()

    def groups(self) -> list[dict]:
        with self.connection() as database:
            return [dict(row) for row in database.execute("SELECT * FROM groups ORDER BY rowid")]

    def cards(self, group_id: str) -> list[dict]:
        with self.connection() as database:
            rows = database.execute("SELECT * FROM cards WHERE group_id=? ORDER BY rowid", (group_id,))
            return [dict(row) | {"colors": json.loads(row["colors"])} for row in rows]

    def save_group(self, name: str, group_id: str | None = None) -> str:
        name = name.strip()
        if not name:
            raise ValueError("请输入色卡组名称")
        group_id = group_id or uuid.uuid4().hex
        with self.connection() as database:
            database.execute("INSERT INTO groups VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET name=excluded.name",
                             (group_id, name))
        return group_id

    def delete_group(self, group_id: str):
        with self.connection() as database:
            database.execute("DELETE FROM groups WHERE id=?", (group_id,))

    def save_card(self, group_id: str, name: str, colors: list[str], card_id: str | None = None) -> str:
        name = name.strip()
        if not name:
            raise ValueError("请输入色卡名称")
        colors = validate_colors(colors)
        card_id = card_id or uuid.uuid4().hex
        with self.connection() as database:
            database.execute("INSERT INTO cards VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                             "group_id=excluded.group_id, name=excluded.name, colors=excluded.colors",
                             (card_id, group_id, name, json.dumps(colors)))
        return card_id

    def delete_card(self, card_id: str):
        with self.connection() as database:
            database.execute("DELETE FROM cards WHERE id=?", (card_id,))
