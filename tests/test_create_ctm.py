from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from ctm_painter.exporter import build_atlas, export_bundle
from ctm_painter.project import Project
from ctm_painter.rules import CREATE_SLOTS


def create_texture_index(mask: int) -> int:
    """Compute Create's 1.20.1 OMNIDIRECTIONAL index independently of the workbook."""
    n, e, s, w, ne, se, sw, nw = (bool(mask & (1 << bit)) for bit in range(8))
    ne, se, sw, nw = ne and n and e, se and s and e, sw and s and w, nw and n and w
    x, y = n + 2 * s, w + 2 * e
    edges = sum((n, e, s, w))
    if edges == 4:
        return x + ne + 2 * nw + 8 * (y + sw + 2 * se)
    if edges == 3 and (ne or se or sw or nw):
        if not e:
            return 31 + sw + 2 * nw
        if not w:
            return 39 + se + 2 * ne
        if not s:
            return 47 + nw + 2 * ne
        return 55 + sw + 2 * se
    return x + 8 * y + (3 if edges == 2 and (ne or se or sw or nw) else 0)


class CreateCTMTests(unittest.TestCase):
    def test_all_neighborhoods_match_create(self):
        project = Project(4, "four", "create")
        self.assertEqual(project.kind, "eight")
        self.assertEqual(len(project.rules.patterns), 47)
        self.assertEqual(len(set(CREATE_SLOTS.values())), 47)
        for raw_mask in range(256):
            with self.subTest(raw_mask=raw_mask):
                source, turns = project.rules.resolve(raw_mask)
                self.assertEqual(turns, 0)
                self.assertEqual(CREATE_SLOTS[source], create_texture_index(raw_mask))
        self.assertEqual(project.rules.by_mask[0].source_cell, "B2")
        self.assertEqual(project.rules.by_mask[255].source_cell, "Z26")

    def test_saved_project_exports_each_group_at_native_coordinates(self):
        project = Project(16, "eight", "create", namespace="create", block_id="andesite_casing")
        project.set_application_mode("top_sides")
        side = project.add_group("侧面", detail_base=True)
        project.assign_group("north", side)
        project.groups[side].stacks["base"][0].image = Image.new("RGBA", (16, 16), (0, 0, 0, 255))
        project.groups[side].base_done = True
        for group_number, group in enumerate(project.groups.values()):
            for mask in CREATE_SLOTS:
                group.stacks[str(mask)][0].image = Image.new("RGBA", (16, 16), (mask, group_number * 34, 10, 128))
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "mechanical.ctmp"
            output = Path(directory) / "mechanical.zip"
            project.save(source)
            restored = Project.load(source)
            self.assertEqual(restored.mode, "create")
            self.assertEqual(restored.face_groups, project.face_groups)
            self.assertTrue(restored.group_uses_base(side))
            manifest = export_bundle(restored, output)
            self.assertEqual(manifest["atlas"], {"columns": 8, "rows": 8, "tile_size": 16, "order": "create-omnidirectional"})
            self.assertEqual(len(manifest["textures"]), 94)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(json.loads(archive.read("pack.mcmeta"))["pack"]["pack_format"], 15)
                self.assertFalse(any("/models/" in name or "/blockstates/" in name for name in archive.namelist()))
                self.assertIn("preview.html", archive.namelist())
                for group_id, group in manifest["groups"].items():
                    sheet = Image.open(io.BytesIO(archive.read(group["connected_file"]))).convert("RGBA")
                    base = Image.open(io.BytesIO(archive.read(group["original_file"]))).convert("RGBA")
                    self.assertEqual(sheet.size, (128, 128))
                    self.assertEqual(sheet.tobytes(), build_atlas(restored, group_id=group_id).tobytes())
                    self.assertEqual(base.tobytes(), sheet.crop((0, 0, 16, 16)).tobytes())
                    expected_slots = {create_texture_index(mask): mask for mask in CREATE_SLOTS}
                    for index in range(64):
                        x, y = (index % 8) * 16, (index // 8) * 16
                        tile = sheet.crop((x, y, x + 16, y + 16))
                        if index in expected_slots:
                            self.assertEqual(tile.tobytes(), restored.render(expected_slots[index], group_id).tobytes())
                        else:
                            self.assertIsNone(tile.getbbox())
                for record in manifest["textures"]:
                    self.assertEqual(record["atlas_slot"], create_texture_index(record["mask"]))
                    self.assertIn(record["file"], archive.namelist())


if __name__ == "__main__":
    unittest.main()
