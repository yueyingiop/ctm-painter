from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from ctm_painter.exporter import export_bundle
from ctm_painter.palettes import PaletteLibrary, validate_colors
from ctm_painter.project import PaintLayer, PendingImage, Project, decode_image, png_bytes


class PaletteTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "色卡.sqlite3"
        self.library = PaletteLibrary(self.path)

    def tearDown(self):
        self.directory.cleanup()

    def test_builtins_match_workbook_and_keep_color_order(self):
        root = Path(__file__).resolve().parent.parent
        actual = json.loads((root / "ctm_painter/data/palettes.json").read_text(encoding="utf-8"))
        self.assertEqual(len(self.library.groups()), 2)
        cards = [card for group in self.library.groups() for card in self.library.cards(group["id"])]
        self.assertEqual(len(cards), 22)
        self.assertEqual(sum(len(card["colors"]) for card in cards), 98)
        for group in actual["groups"]:
            self.assertEqual([card["colors"] for card in group["cards"]],
                             [card["colors"] for card in self.library.cards(group["id"])])

    def test_workbook_source_colors_match_bundled_data(self):
        if importlib.util.find_spec("openpyxl") is None:
            self.skipTest("工作簿核对需要 openpyxl")
        from tools.import_palettes import extract
        root = Path(__file__).resolve().parent.parent
        source = root / "配色卡.xlsx"
        if not source.exists():
            source = root.parent / source.name
        if not source.exists():
            self.skipTest("原始配色卡工作簿未提供")
        actual = json.loads((root / "ctm_painter/data/palettes.json").read_text(encoding="utf-8"))
        self.assertEqual(actual, extract(source))

    def test_create_edit_move_delete_and_persistence(self):
        first = self.library.save_group(" 自建主题 ")
        second = self.library.save_group("第二主题")
        card = self.library.save_card(first, "我的色卡", ["#aabbcc", "#112233"])
        self.library.save_group("重命名主题", first)
        self.library.save_card(second, "修改色卡", ["#445566"], card)
        loaded = PaletteLibrary(self.path)
        self.assertEqual(loaded.cards(first), [])
        self.assertEqual(loaded.cards(second)[0]["colors"], ["#445566"])
        self.assertEqual(loaded.cards(second)[0]["name"], "修改色卡")
        loaded.delete_card(card)
        self.assertEqual(loaded.cards(second), [])
        loaded.save_card(second, "级联删除", ["#000000"])
        loaded.delete_group(second)
        self.assertEqual(loaded.cards(second), [])

    def test_deleted_builtin_cards_and_groups_stay_deleted(self):
        groups = self.library.groups()
        self.library.delete_card(self.library.cards(groups[0]["id"])[0]["id"])
        self.library.delete_group(groups[1]["id"])
        reopened = PaletteLibrary(self.path)
        self.assertEqual(len(reopened.groups()), 1)
        self.assertEqual(len(reopened.cards(groups[0]["id"])), 11)

    def test_color_validation(self):
        self.assertEqual(validate_colors([" ", " #aabbcc ", "#123456"]), ["#AABBCC", "#123456"])
        self.assertEqual(len(validate_colors(["#112233"] * 24)), 24)
        for colors in ([], ["red"], ["#123"], ["#GG0011"]):
            with self.assertRaises(ValueError):
                validate_colors(colors)


class LayerProjectTests(unittest.TestCase):
    def test_detail_starts_without_shared_base_and_never_rotates(self):
        project = Project(4, "four", "detail")
        self.assertFalse(project.uses_base)
        self.assertTrue(project.textures_available)
        self.assertEqual(project.active, "0")
        project.base = Image.new("RGBA", (4, 4), "red")
        project.layers[2].putpixel((3, 0), (0, 255, 0, 255))
        self.assertEqual(project.render(2).getpixel((0, 0)), (0, 0, 0, 0))
        self.assertIsNone(project.render(4).getbbox())

    def test_shared_detail_uses_composited_base_layers(self):
        project = Project(4, "four", "detail", detail_base=True)
        self.assertEqual(project.active, "base")
        self.assertFalse(project.textures_available)
        project.stacks["base"].append(PaintLayer("第二底层", Image.new("RGBA", (4, 4), "blue")))
        self.assertEqual(project.render(2).getpixel((0, 0)), (0, 0, 255, 255))

    def test_visibility_opacity_order_and_temporary_stroke_composition(self):
        project = Project(4, "four", "detail")
        bottom = project.active_layer
        bottom.image = Image.new("RGBA", (4, 4), "red")
        top = PaintLayer("蓝层", Image.new("RGBA", (4, 4), "blue"), opacity=50)
        project.stacks["0"].append(top)
        project.selected_layers["0"] = top.uid
        self.assertEqual(project.render(0).getpixel((0, 0)), (127, 0, 128, 255))
        top.visible = False
        self.assertEqual(project.render(0).getpixel((0, 0)), (255, 0, 0, 255))
        top.visible = True
        top.opacity = 0
        self.assertEqual(project.render(0).getpixel((0, 0)), (255, 0, 0, 255))
        top.opacity = 100
        green = Image.new("RGBA", (4, 4), "lime")
        self.assertEqual(project.canvas_image(green).getpixel((0, 0)), (0, 255, 0, 255))
        self.assertEqual(project.render(0).getpixel((0, 0)), (0, 0, 255, 255))
        project.stacks["0"].reverse()
        self.assertEqual(project.render(0).getpixel((0, 0)), (255, 0, 0, 255))

    def test_simplified_rotation_applies_all_connection_layers(self):
        project = Project(4, "four", "simple")
        project.base.putpixel((0, 0), (255, 0, 0, 255))
        overlay = Image.new("RGBA", (4, 4))
        overlay.putpixel((3, 0), (0, 255, 0, 255))
        project.stacks["2"].append(PaintLayer("新连接层", overlay))
        image = project.render(4)
        self.assertEqual(image.getpixel((0, 0)), (255, 0, 0, 255))
        self.assertEqual(image.getpixel((3, 3)), (0, 255, 0, 255))

    def test_version_two_round_trip_preserves_every_layer_and_pending_original(self):
        project = Project(4, "four", "detail")
        top = PaintLayer("中文图层", Image.new("RGBA", (4, 4), (20, 40, 60, 90)), False, 33)
        project.stacks["0"].append(top)
        project.selected_layers["0"] = top.uid
        project.pending.append(PendingImage("待办原图.png", Image.new("RGBA", (87, 34), "red")))
        project.reference = Image.new("RGBA", (13, 12), "blue")
        project.colors = ["#112233", "#AABBCC"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "多层.ctmp"
            project.save(path)
            restored = Project.load(path)
        self.assertEqual(restored.metadata(), project.metadata())
        self.assertEqual(restored.pending[0].image.tobytes(), project.pending[0].image.tobytes())
        self.assertEqual(restored.active_image.tobytes(), top.image.tobytes())
        self.assertEqual(restored.render(0).tobytes(), project.render(0).tobytes())

    def test_version_one_detail_keeps_shared_base_and_rendered_pixels(self):
        old = Project(4, "four", "detail", detail_base=True)
        old.base = Image.new("RGBA", (4, 4), "red")
        old.layers[2] = Image.new("RGBA", (4, 4), (0, 0, 255, 128))
        metadata = old.metadata()
        metadata["version"] = 1
        for key in ("stacks", "selected_layers", "pending", "detail_base"):
            metadata.pop(key)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "旧项目.ctmp"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("project.json", json.dumps(metadata))
                archive.writestr("base.png", png_bytes(old.base))
                for mask, image in old.layers.items():
                    archive.writestr(f"layers/{mask}.png", png_bytes(image))
            restored = Project.load(path)
        self.assertTrue(restored.detail_base)
        for pattern in old.rules.outputs:
            self.assertEqual(restored.render(pattern.mask).tobytes(), old.render(pattern.mask).tobytes())

    def test_export_retains_raw_layers_and_uses_final_composites(self):
        project = Project(4, "four", "detail")
        project.active_layer.image = Image.new("RGBA", (4, 4), "red")
        top = PaintLayer("半透明蓝", Image.new("RGBA", (4, 4), "blue"), opacity=50)
        hidden = PaintLayer("隐藏绿", Image.new("RGBA", (4, 4), "lime"), False)
        project.stacks["0"].extend([top, hidden])
        project.pending.append(PendingImage("待办.png", Image.new("RGBA", (4, 4), "black")))
        project.reference = Image.new("RGBA", (4, 4), "yellow")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "export.zip"
            manifest = export_bundle(project, target)
            with zipfile.ZipFile(target) as archive:
                self.assertFalse(manifest["uses_base"])
                records = manifest["stacks"]["0"]
                self.assertEqual([r["name"] for r in records], ["图层 1", "半透明蓝", "隐藏绿"])
                self.assertEqual(decode_image(archive.read(records[1]["file"])).tobytes(), top.image.tobytes())
                merged = "assets/examplemod/textures/block/connected_block/connected_block_1none_2none.png"
                actual = decode_image(archive.read(merged))
                self.assertEqual(actual.getpixel((0, 0)), (127, 0, 128, 255))
                self.assertFalse(any("pending/" in name or "reference.png" in name for name in archive.namelist()))


if __name__ == "__main__":
    unittest.main()
