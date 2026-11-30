from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from ctm_painter.exporter import build_atlas, build_manifest, export_bundle, validate_identifiers
from ctm_painter.project import History, ImageEdit, Project
from ctm_painter.rules import ConnectionRules, extreme_mask, normalize_mask, rotate_mask, texture_name
from ctm_painter.templates import TemplateLibrary, TextureTemplate


class RuleTests(unittest.TestCase):
    def test_workbook_counts_and_every_neighborhood(self):
        for kind, count, simplified, extreme in (("four", 16, 6, 6), ("eight", 165, 46, 15)):
            for mode, compact, masters in (("detail", False, count), ("simple", False, simplified),
                                           ("simple", True, extreme)):
                rules = ConnectionRules(kind, mode, compact)
                self.assertEqual(len(rules.patterns), masters)
                self.assertEqual(len(rules.outputs), count)
                self.assertEqual({normalize_mask(m, kind) for m in range(256)}, set(rules.mapping))
                for raw in range(256):
                    source, turns = rules.resolve(raw)
                    wanted = normalize_mask(raw, kind)
                    if compact:
                        wanted = extreme_mask(wanted)
                    self.assertEqual(rotate_mask(source, turns), wanted)
                    if mode == "detail":
                        self.assertEqual(turns, 0)

    def test_clockwise_directions_and_periodicity(self):
        self.assertEqual(rotate_mask(1), 2)
        self.assertEqual(rotate_mask(16), 32)
        self.assertEqual(rotate_mask(128), 16)
        for mask in range(256):
            self.assertEqual(rotate_mask(mask, 4), mask)
            self.assertEqual(normalize_mask(rotate_mask(mask)), rotate_mask(normalize_mask(mask)))

    def test_blue_corners_and_remote_corner_exception(self):
        self.assertEqual(extreme_mask(18), 2)
        self.assertEqual(extreme_mask(38), 38)
        self.assertEqual(normalize_mask(134), 6)
        self.assertEqual(normalize_mask(246), 246)
        self.assertEqual(normalize_mask(255, "four"), 15)

    def test_names_and_ids(self):
        self.assertEqual(texture_name("xxx_block", 76), "xxx_block_1S_W_2SW")
        self.assertEqual(texture_name("a", 0), "a_1none_2none")
        for invalid in ("../bad", "Bad", "a/b", "x\n", ""):
            with self.assertRaises(ValueError):
                validate_identifiers(invalid, "block")


class ImageProjectTests(unittest.TestCase):
    def test_rotation_keeps_asymmetric_base_fixed(self):
        project = Project(size=4, kind="four", mode="simple")
        project.base.putpixel((0, 0), (255, 0, 0, 255))
        project.layers[2].putpixel((3, 0), (0, 255, 0, 255))
        south = project.render(4)
        self.assertEqual(south.getpixel((0, 0)), (255, 0, 0, 255))
        self.assertEqual(south.getpixel((3, 3)), (0, 255, 0, 255))
        self.assertEqual(south.getpixel((0, 3)), (0, 0, 0, 0))

    def test_detail_has_independent_layers(self):
        project = Project(size=4, kind="four", mode="detail")
        project.layers[2].putpixel((3, 0), (0, 255, 0, 255))
        self.assertIsNone(project.render(4).getbbox())
        self.assertIsNotNone(project.render(2).getbbox())

    def test_save_load_round_trip_and_autosave(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Project(size=8, extreme=True)
            project.base.putpixel((1, 2), (20, 30, 40, 128))
            project.layers[2].putpixel((5, 6), (70, 80, 90, 90))
            project.reference = Image.new("RGBA", (37, 15), "blue")
            project.started = project.base_done = True
            project.completed.add(2)
            project.colors = ["#112233", "#ABCDEF"]
            project.active = "2"
            project.revision += 1
            path = Path(directory) / "中文项目.ctmp"
            project.save(path, autosave=True)
            self.assertTrue(project.dirty)
            self.assertIsNone(project.path)
            project.save(path)
            self.assertFalse(project.dirty)
            restored = Project.load(path)
            self.assertEqual(restored.metadata(), project.metadata())
            self.assertEqual(restored.base.tobytes(), project.base.tobytes())
            self.assertEqual(restored.layers[2].tobytes(), project.layers[2].tobytes())
            self.assertEqual(restored.reference.tobytes(), project.reference.tobytes())

    def test_history_keeps_mode_locked_and_restores_completion(self):
        project = Project(size=4)
        history = History(limit=2)
        before = project.base.copy()
        after = Image.new("RGBA", (4, 4), "red")
        history.push(ImageEdit("base", before, after))
        project.set_image("base", after)
        history.apply(project)
        self.assertEqual(project.base.tobytes(), before.tobytes())
        self.assertTrue(project.started)
        history.apply(project, redo=True)
        self.assertEqual(project.base.tobytes(), after.tobytes())
        image = project.layers[2]
        history.push(ImageEdit("2", image.copy(), image.copy(), False, True))
        project.completed.add(2)
        history.apply(project)
        self.assertNotIn(2, project.completed)
        history.apply(project, redo=True)
        self.assertIn(2, project.completed)

    def test_template_portability_and_alpha(self):
        with tempfile.TemporaryDirectory() as directory:
            library = TemplateLibrary(Path(directory))
            image = Image.new("RGBA", (4, 4), (10, 30, 100, 127))
            template = TextureTemplate("透明模板", image)
            library.save(template)
            restored = library.items()[0]
            self.assertEqual(restored.name, template.name)
            self.assertEqual(restored.image.tobytes(), image.tobytes())
            library.remove(restored)
            self.assertEqual(library.items(), [])


class ExportTests(unittest.TestCase):
    def test_all_sizes_and_export_modes(self):
        for size in (4, 8, 16, 32, 64, 128):
            for mode in ("detail", "simple"):
                project = Project(size=size, kind="four", mode=mode)
                atlas = build_atlas(project)
                self.assertEqual(atlas.size, (size * 4, size * 4))
                self.assertEqual(len(build_manifest(project)["textures"]), 16)

    def test_bundle_assets_lookup_names_and_offline_html(self):
        with tempfile.TemporaryDirectory() as directory:
            for kind, mode, extreme in (("four", "detail", False), ("eight", "simple", False),
                                        ("eight", "simple", True)):
                project = Project(size=4, kind=kind, mode=mode, extreme=extreme)
                project.base = Image.new("RGBA", (4, 4), "blue")
                path = Path(directory) / "export.zip"
                manifest = export_bundle(project, path)
                with zipfile.ZipFile(path) as archive:
                    self.assertIsNone(archive.testzip())
                    for name in archive.namelist():
                        if name.endswith(".json"):
                            json.loads(archive.read(name))
                    for record in manifest["textures"]:
                        texture = f"assets/examplemod/textures/block/connected_block/{record['name']}.png"
                        actual = Image.open(io.BytesIO(archive.read(texture))).convert("RGBA")
                        self.assertEqual(actual.tobytes(), project.render(record["mask"]).tobytes())
                    html = archive.read("preview.html").decode("utf-8")
                    self.assertIn("THREE", html)
                    self.assertIn("data:image/png;base64,", html)
                    self.assertNotIn("/*__PROJECT_DATA__*/", html)
                    self.assertNotIn('<script src="http', html)
                    self.assertEqual(len(manifest["lookup"]), 256)
                    model = json.loads(archive.read("assets/examplemod/models/block/connected_block/connected_block.json"))
                    self.assertTrue(all(str(mask) in model["variants"] for mask in model["lookup"]))


if __name__ == "__main__":
    unittest.main()
