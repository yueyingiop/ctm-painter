from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from ctm_painter.animation import Sprite, texture_sprite
from ctm_painter.exporter import create_sprite, export_bundle, write_sprite
from ctm_painter.palettes import dominant_colors
from ctm_painter.project import PaintLayer, Project
from ctm_painter.rules import CREATE_SLOTS, texture_name


def layer(color, ticks=None) -> PaintLayer:
    return PaintLayer(str(color), Image.new("RGBA", (4, 4), color), animated=ticks is not None, ticks=ticks or 1)


class AnimationTests(unittest.TestCase):
    def test_layers_survive_save_and_export_canonical_minecraft_frames(self):
        project = Project(4, "four", "detail")
        static = layer("white")
        first, second = layer("red", 3), layer("blue", 7)
        hidden = layer("yellow", 100)
        hidden.visible = False
        top = layer((0, 0, 0, 0))
        top.image.putpixel((1, 1), (0, 255, 0, 255))
        project.stacks["0"] = [static, first, hidden, second, top]
        project.selected_layers["0"] = second.uid
        self.assertEqual(project.canvas_image().getpixel((0, 0)), (0, 0, 255, 255))
        self.assertEqual(project.render(0).getpixel((0, 0)), (255, 0, 0, 255))
        variant_path = f"assets/examplemod/textures/block/{project.block_id}/" + texture_name(project.block_id, 0) + ".png"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "animated.ctmp"
            archive_path = path.with_suffix(".zip")
            project.save(path)
            self.assertEqual(project.metadata()["version"], 4)
            restored = Project.load(path)
            self.assertEqual([(item.animated, item.ticks) for item in restored.stacks["0"]],
                             [(False, 1), (True, 3), (True, 100), (True, 7), (False, 1)])
            export_bundle(restored, archive_path)
            with zipfile.ZipFile(archive_path) as archive:
                actual = Image.open(io.BytesIO(archive.read(variant_path)))
                self.assertEqual(actual.size, (4, 8))
                self.assertEqual(actual.getpixel((0, 0)), (255, 0, 0, 255))
                self.assertEqual(actual.getpixel((0, 4)), (0, 0, 255, 255))
                self.assertEqual(actual.getpixel((1, 1)), (0, 255, 0, 255))
                self.assertEqual(actual.getpixel((1, 5)), (0, 255, 0, 255))
                self.assertEqual(json.loads(archive.read(variant_path + ".mcmeta")), {
                    "animation": {"width": 4, "height": 4, "frames": [{"index": 0, "time": 3},
                                                                     {"index": 1, "time": 7}]}})
                self.assertEqual(len([name for name in archive.namelist() if name.endswith(".mcmeta")]), 2)
            export_bundle(restored, archive_path, animate=False)
            with zipfile.ZipFile(archive_path) as archive:
                self.assertNotIn(variant_path + ".mcmeta", archive.namelist())
                self.assertEqual(Image.open(io.BytesIO(archive.read(variant_path))).size, (4, 4))

    def test_independent_periods_and_rotation(self):
        project = Project(4, "four", "simple")
        base0, base1 = layer("magenta", 1), layer("lime", 1)
        project.stacks["base"] = [base0, base1]
        project.selected_layers["base"] = base0.uid
        output_mask = 4  # The south-facing tile is rotated clockwise from the east-facing source.
        mask, turns = project.rules.resolve(output_mask)
        self.assertGreater(turns, 0)
        first, second = layer((0, 0, 0, 0), 2), layer((0, 0, 0, 0), 1)
        first.image.putpixel((0, 0), (255, 0, 0, 255))
        second.image.putpixel((0, 0), (0, 0, 255, 255))
        project.stacks[str(mask)] = [first, second]
        project.selected_layers[str(mask)] = first.uid
        sprite = texture_sprite(project, output_mask, project.active_group)
        self.assertEqual(sprite.timeline, [(0, 1), (1, 1), (2, 1), (1, 1), (0, 1), (3, 1)])
        self.assertEqual(sprite.frames[0].getpixel((3, 0)), (255, 0, 0, 255))
        self.assertEqual(sprite.frames[0].getpixel((0, 0)), (255, 0, 255, 255))
        self.assertEqual(sprite.frames[3].getpixel((3, 0)), (0, 0, 255, 255))
        self.assertEqual(sprite.frames[3].getpixel((0, 0)), (0, 255, 0, 255))

    def test_create_exports_each_frame_with_the_entire_fixed_atlas(self):
        project = Project(4, "eight", "create", namespace="create", block_id="andesite_casing")
        project.stacks["0"] = [layer("red", 2), layer("blue", 4)]
        project.stacks["137"] = [layer("lime", 3), layer("yellow", 3)]
        for key in ("0", "137"):
            project.selected_layers[key] = project.stacks[key][0].uid
        sprite = create_sprite(project, project.active_group)
        self.assertEqual(sprite.timeline, [(0, 2), (1, 1), (2, 3)])
        self.assertEqual(sprite.strip().size, (32, 96))
        x, y = CREATE_SLOTS[137] % 8 * 4, CREATE_SLOTS[137] // 8 * 4
        self.assertEqual(sprite.frames[2].getpixel((x, y)), (255, 255, 0, 255))
        self.assertEqual(sprite.frames[2].getpixel((16, 0)), (0, 0, 0, 0))
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "create.zip"
            export_bundle(project, output)
            with zipfile.ZipFile(output) as archive:
                name = "assets/create/textures/block/andesite_casing/andesite_casing_connected.png"
                self.assertEqual(json.loads(archive.read(name + ".mcmeta")), sprite.mcmeta())
                self.assertEqual(Image.open(io.BytesIO(archive.read(name))).size, (32, 96))
                base = name.replace("_connected.png", ".png")
                self.assertIn(base + ".mcmeta", archive.namelist())

    def test_direct_export_replaces_animation_settings_and_rolls_back_failed_sidecar(self):
        with tempfile.TemporaryDirectory() as directory:
            png = Path(directory) / "texture.png"
            meta = png.with_suffix(".png.mcmeta")
            meta.write_text('{"texture":{"blur":false}}', encoding="utf-8")
            write_sprite(png, Sprite([layer("red").image, layer("blue").image], [(0, 3), (1, 5)]))
            previous = png.read_bytes()
            original = json.loads(meta.read_bytes())
            self.assertIn("animation", original)
            from ctm_painter.project import atomic_write

            def fail_metadata(path, data):
                if path == meta:
                    raise OSError("simulated failed write")
                atomic_write(path, data)

            with patch("ctm_painter.exporter.atomic_write", side_effect=fail_metadata):
                with self.assertRaises(OSError):
                    write_sprite(png, Sprite([layer("lime").image], [(0, 9)]))
            self.assertEqual(png.read_bytes(), previous)
            self.assertEqual(json.loads(meta.read_bytes()), original)
            write_sprite(png, Sprite([layer("red").image]))
            self.assertEqual(json.loads(meta.read_bytes()), {"texture": {"blur": False}})

    def test_color_extraction_limits_and_ignores_transparent_rgb(self):
        image = Image.new("RGBA", (9, 1), (0, 128, 0, 0))
        for x in (0, 1):
            image.putpixel((x, 0), (140, 10, 10, 255))
        image.putpixel((2, 0), (0, 255, 0, 128))
        self.assertEqual(dominant_colors(image, 4), ["#8C0A0A", "#00FF00"])
        spectrum = Image.new("RGBA", (256, 1))
        spectrum.putdata([(i, i, i, 255) for i in range(256)])
        self.assertEqual(len(dominant_colors(spectrum, 4)), 4)
        self.assertEqual(len(dominant_colors(spectrum, 256)), 256)
