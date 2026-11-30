"""Connection rules extracted from the user's colored workbook."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DIRECTIONS = ("N", "E", "S", "W", "NE", "SE", "SW", "NW")
OFFSETS = ((0, -1), (1, 0), (0, 1), (-1, 0), (1, -1), (1, 1), (-1, 1), (-1, -1))
CORNER_EDGES = ((0, 1), (1, 2), (2, 3), (3, 0))
GROUP_NAMES = ("无连接", "单连接", "双连接", "三连接", "全连接")
MODE_NAMES = {"detail": "详情", "simple": "精简", "create": "机械动力 CTM"}
CREATE_GRID_SIZE = 8
# 机械动力CTM.xlsx, Sheet1. Rows and columns match Create's OMNIDIRECTIONAL atlas.
CREATE_TILES = (
    (0,   1,   4,   5,   None, None, None, None),
    (8,   9,   12,  13,  137,  76,   None, None),
    (2,   3,   6,   7,   19,   38,   None, None),
    (10,  11,  14,  15,  31,   143,  159,  None),
    (77,  141, 205, 79,  95,   207,  223,  None),
    (39,  23,  55,  47,  63,   175,  191,  None),
    (139, 27,  155, 111, 127,  239,  255,  None),
    (78,  46,  110, None, None, None, None, None),
)
CREATE_SLOTS = {mask: row * CREATE_GRID_SIZE + column
                for row, tiles in enumerate(CREATE_TILES)
                for column, mask in enumerate(tiles) if mask is not None}


def rotate_mask(mask: int, turns: int = 1) -> int:
    """Rotate clockwise in the face-local N/E/S/W coordinate system."""
    turns %= 4
    return sum(1 << ((i + turns) % 4 + (4 if i >= 4 else 0))
               for i in range(8) if mask & (1 << i))


def extreme_mask(mask: int) -> int:
    """A corner matters when both its adjacent primary connections exist."""
    result = mask & 15
    for corner, (a, b) in enumerate(CORNER_EDGES):
        if mask & (1 << (corner + 4)) and mask & (1 << a) and mask & (1 << b):
            result |= 1 << (corner + 4)
    return result


def normalize_mask(mask: int, kind: str = "eight") -> int:
    """Map all physical neighborhoods to the exact 165 workbook diagrams.

    The workbook treats the remote corner of an adjacent two-edge diagram as
    irrelevant, except for its explicitly supplied all-four-corners diagram.
    """
    primary = mask & 15
    if kind == "four" or primary == 0:
        return primary
    if primary.bit_count() >= 3 or primary in (5, 10):
        return mask & 255
    if primary.bit_count() == 2 and mask & 240 == 240:
        return mask & 255
    result = primary
    for corner, (a, b) in enumerate(CORNER_EDGES):
        if primary & ((1 << a) | (1 << b)):
            result |= mask & (1 << (corner + 4))
    return result


def texture_name(block_id: str, mask: int) -> str:
    primary = "_".join(DIRECTIONS[i] for i in range(4) if mask & (1 << i)) or "none"
    secondary = "_".join(DIRECTIONS[i] for i in range(4, 8) if mask & (1 << i)) or "none"
    return f"{block_id}_1{primary}_2{secondary}"


def describe_mask(mask: int) -> str:
    primary = " ".join(DIRECTIONS[i] for i in range(4) if mask & (1 << i)) or "无"
    secondary = " ".join(DIRECTIONS[i] for i in range(4, 8) if mask & (1 << i)) or "无"
    return f"一级 {primary}    二级 {secondary}"


@lru_cache(maxsize=1)
def workbook_data() -> dict:
    path = Path(__file__).parent / "data" / "connections.json"
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Pattern:
    mask: int
    source_cell: str
    roles: dict[str, str]

    @property
    def group(self) -> int:
        return (self.mask & 15).bit_count()


class ConnectionRules:
    def __init__(self, kind: str = "eight", mode: str = "simple", extreme: bool = False):
        if kind not in ("four", "eight") or mode not in MODE_NAMES:
            raise ValueError("连接类型或绘制模式无效")
        if extreme and mode != "simple":
            raise ValueError("极简规则适用于精简绘制模式")
        self.kind = "eight" if mode == "create" else kind
        self.mode = mode
        self.extreme = extreme
        if mode == "create":
            self.patterns = []
            for mask, slot in CREATE_SLOTS.items():
                row, column = divmod(slot, CREATE_GRID_SIZE)
                source_cell = f"{chr(ord('B') + 4 * column)}{2 + 4 * row}"
                roles = {name: "primary" if i < 4 else "secondary"
                         for i, name in enumerate(DIRECTIONS) if mask & (1 << i)}
                self.patterns.append(Pattern(mask, source_cell, roles))
            self.outputs = self.patterns
            self.by_mask = {p.mask: p for p in self.patterns}
            self.mapping = {p.mask: (p.mask, 0) for p in self.patterns}
            return
        data = workbook_data()["sheets"]
        self.outputs = [Pattern(d["mask"], d["cell"], d["roles"])
                        for d in data["详情"] if d["type"] == kind]
        sheet = "极简" if extreme else ("详情" if mode == "detail" else "精简")
        self.patterns = []
        seen = set()
        for diagram in data[sheet]:
            if diagram["type"] != kind:
                continue
            mask = extreme_mask(diagram["mask"]) if extreme else diagram["mask"]
            canonical = min(rotate_mask(mask, turn) for turn in range(4)) if extreme else mask
            if canonical in seen:
                continue
            seen.add(canonical)
            roles = {name: role for name, role in diagram["roles"].items() if role != "ignored"}
            self.patterns.append(Pattern(mask, diagram["cell"], roles))
        self.by_mask = {p.mask: p for p in self.patterns}
        self.mapping = {}
        for output in self.outputs:
            target = extreme_mask(output.mask) if extreme else output.mask
            match = None
            for pattern in self.patterns:
                turns_to_try = range(1) if mode == "detail" else range(4)
                for turns in turns_to_try:
                    if rotate_mask(pattern.mask, turns) == target:
                        match = (pattern.mask, turns)
                        break
                if match is not None:
                    break
            if match is None:
                raise ValueError(f"连接图 {output.mask} 缺少绘制来源")
            self.mapping[output.mask] = match

    def output_mask(self, raw_mask: int) -> int:
        return extreme_mask(raw_mask) if self.mode == "create" else normalize_mask(raw_mask, self.kind)

    def resolve(self, raw_mask: int) -> tuple[int, int]:
        return self.mapping[self.output_mask(raw_mask)]
