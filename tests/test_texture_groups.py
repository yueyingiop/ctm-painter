from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from ctm_painter.exporter import build_atlas, build_manifest, export_bundle, preview_html
from ctm_painter.project import FACES, GroupEdit, GroupState, History, ImageEdit, PaintLayer, Project, png_bytes


class TextureGroupTests(unittest.TestCase):
    def setUp(self):
        self.project = Project(4, "four", "detail")
        self.first = self.project.active_group
        self.second = self.project.add_group("侧面纹理")

    def test_modes_keep_assignments_consistent_and_allow_reuse(self):
        project = self.project
        project.assign_group("north", self.second)
        self.assertEqual(set(project.face_groups.values()), {self.second})
        project.set_application_mode("top_sides")
        project.assign_group("up", self.first)
        self.assertEqual([project.face_groups[face] for face in ("up", "down")], [self.first] * 2)
        self.assertEqual([project.face_groups[face] for face in ("north", "south", "east", "west")], [self.second] * 4)
        project.set_application_mode("individual")
        project.assign_group("west", self.first)
        self.assertEqual(project.face_groups["east"], self.second)
        project.set_application_mode("top_sides")
        self.assertEqual(project.face_groups["west"], self.second)
        project.set_application_mode("uniform")
        self.assertEqual(set(project.face_groups.values()), {self.first})

    def test_copied_group_is_independent_and_remembers_layers_and_progress(self):
        project = self.project
        project.active_layer.image = Image.new("RGBA", (4, 4), "red")
        project.completed = {0, 1}
        project.active = "1"
        copy = project.add_group("复制组", self.first)
        self.assertEqual(project.groups[copy].completed, {0, 1})
        self.assertEqual(project.groups[copy].active, "1")
        project.groups[copy].stacks["0"][0].image.putpixel((0, 0), (0, 255, 0, 255))
        self.assertEqual(project.render(0, self.first).getpixel((0, 0)), (255, 0, 0, 255))
        self.assertEqual(project.render(0, copy).getpixel((0, 0)), (0, 255, 0, 255))

    def test_group_delete_reassignment_and_history_restores_pixels(self):
        project = self.project
        project.groups[self.second].stacks["0"][0].image = Image.new("RGBA", (4, 4), "blue")
        project.set_application_mode("individual")
        project.assign_group("south", self.second)
        history = History()
        before = GroupState.capture(project)
        project.delete_group(self.second, self.first)
        history.push(GroupEdit(before, GroupState.capture(project)))
        self.assertEqual(set(project.face_groups.values()), {self.first})
        history.apply(project)
        self.assertEqual(project.face_groups["south"], self.second)
        self.assertEqual(project.render_face("south", 0).getpixel((0, 0)), (0, 0, 255, 255))
        history.apply(project, redo=True)
        self.assertNotIn(self.second, project.groups)
        with self.assertRaises(ValueError):
            project.delete_group(self.first, self.first)

    def test_history_targets_original_group_after_switch(self):
        project = self.project
        history = History()
        before = project.active_image.copy()
        after = Image.new("RGBA", (4, 4), "red")
        history.push(ImageEdit(project.edit_key, before, after, group_id=self.first))
        project.set_image(project.edit_key, after)
        project.active_group = self.second
        history.apply(project)
        self.assertEqual(project.active_group, self.first)
        self.assertIsNone(project.render(0, self.first).getbbox())
        self.assertIsNone(project.render(0, self.second).getbbox())
        history.apply(project, redo=True)
        self.assertEqual(project.render(0, self.first).getpixel((0, 0)), (255, 0, 0, 255))

    def test_group_specific_base_and_rotation(self):
        project = Project(4, "four", "simple")
        first = project.active_group
        second = project.add_group("侧面")
        project.base.putpixel((0, 0), (255, 0, 0, 255))
        project.active_group = second
        project.base.putpixel((0, 0), (0, 0, 255, 255))
        project.layers[2].putpixel((3, 0), (0, 255, 0, 255))
        project.set_application_mode("top_sides")
        project.assign_group("north", second)
        self.assertEqual(project.render_face("up", 4).getpixel((0, 0)), (255, 0, 0, 255))
        self.assertEqual(project.render_face("north", 4).getpixel((0, 0)), (0, 0, 255, 255))
        self.assertEqual(project.render_face("north", 4).getpixel((3, 3)), (0, 255, 0, 255))
        self.assertIsNone(project.render(4, first).getchannel("G").getbbox())

    def test_version_three_roundtrip_and_blank_copy_keep_layout(self):
        project = self.project
        project.set_application_mode("top_sides")
        project.assign_group("north", self.second)
        project.groups[self.second].stacks["0"].append(PaintLayer("细节", Image.new("RGBA", (4, 4), "blue"), False, 50))
        project.active_group = self.second
        project.completed.add(1)
        project.active = "1"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "纹理组.ctmp"
            project.save(path)
            restored = Project.load(path)
        self.assertEqual(restored.metadata(), project.metadata())
        self.assertEqual(restored.active_group, self.second)
        for group in project.groups:
            self.assertEqual(restored.render(0, group).tobytes(), project.render(0, group).tobytes())
        blank = project.blank_copy(8, "eight", "simple", True, False)
        self.assertEqual(blank.face_groups, project.face_groups)
        self.assertEqual(blank.application_mode, "top_sides")
        self.assertEqual(blank.active_group, self.second)
        self.assertEqual(len(blank.stacks), 16)
        self.assertFalse(blank.completed)
        self.assertIsNone(blank.base.getbbox())
        self.assertEqual(blank.base.size, (8, 8))

    def test_version_two_migrates_to_single_uniform_group(self):
        project = Project(4, "four", "detail", detail_base=True)
        project.base = Image.new("RGBA", (4, 4), "red")
        project.base_done = True
        project.active = "1"
        project.completed.add(1)
        metadata = project.metadata()
        metadata["version"] = 2
        for key in ("groups", "active_group", "application_mode", "face_groups"):
            metadata.pop(key)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v2.ctmp"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("project.json", json.dumps(metadata))
                for key, stack in project.stacks.items():
                    for layer in stack:
                        archive.writestr(f"stacks/{key}/{layer.uid}.png", png_bytes(layer.image))
            restored = Project.load(path)
        self.assertEqual(len(restored.groups), 1)
        self.assertEqual(restored.application_mode, "uniform")
        self.assertEqual(len(set(restored.face_groups.values())), 1)
        self.assertEqual(restored.active, "1")
        self.assertEqual(restored.completed, {1})
        self.assertEqual(restored.render(1).tobytes(), project.render(1).tobytes())

    def test_spatial_blocking_roundtrip_copy_reset_and_history_are_per_group(self):
        project = self.project
        self.assertFalse(project.current_group.spatial_blocking)
        before = GroupState.capture(project)
        project.current_group.spatial_blocking = True
        history = History()
        history.push(GroupEdit(before, GroupState.capture(project)))
        self.assertFalse(project.groups[self.second].spatial_blocking)
        history.apply(project)
        self.assertFalse(project.current_group.spatial_blocking)
        history.apply(project, redo=True)
        self.assertTrue(project.current_group.spatial_blocking)
        copy = project.add_group("阻挡组副本", self.first)
        self.assertTrue(project.groups[copy].spatial_blocking)
        project.groups[copy].spatial_blocking = False
        self.assertTrue(project.groups[self.first].spatial_blocking)
        # Frame-order metadata must never lower the spatial-blocking format version.
        project.groups[self.second].stacks["0"][0].frame_order = 1
        self.assertEqual(project.metadata()["version"], 6)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "三维阻挡.ctmp"
            project.save(path)
            restored = Project.load(path)
        self.assertEqual(restored.metadata(), project.metadata())
        blank = restored.blank_copy(8, "eight", "simple", False, False)
        self.assertTrue(blank.groups[self.first].spatial_blocking)
        self.assertFalse(blank.groups[self.second].spatial_blocking)

    def test_older_group_metadata_defaults_spatial_blocking_off(self):
        project = self.project
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "旧版.ctmp"
            metadata = project.metadata()
            for group in metadata["groups"]:
                group.pop("spatial_blocking")
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("project.json", json.dumps(metadata))
                for group_id, group in project.groups.items():
                    for key, stack in group.stacks.items():
                        for layer in stack:
                            archive.writestr(f"groups/{group_id}/stacks/{key}/{layer.uid}.png", png_bytes(layer.image))
            restored = Project.load(path)
        self.assertTrue(all(not group.spatial_blocking for group in restored.groups.values()))

    def test_spatial_blocking_settings_reach_preview_manifest_and_forge_model(self):
        project = self.project
        project.current_group.spatial_blocking = True
        settings = {self.first: True, self.second: False}
        for mode in ("detail", "create"):
            candidate = project if mode == "detail" else project.blank_copy(4, "eight", mode, False, False)
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / "阻挡.zip"
                export_bundle(candidate, target)
                with zipfile.ZipFile(target) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                    self.assertEqual({uid: group["spatial_blocking"] for uid, group in manifest["groups"].items()}, settings)
                    html = archive.read("preview.html").decode("utf-8")
                    payload = json.loads(html.split("const PROJECT = ", 1)[1].split(";</script>", 1)[0])
                    self.assertEqual(payload["spatialBlocking"], settings)
                    if mode == "detail":
                        model = json.loads(archive.read("assets/examplemod/models/block/connected_block/connected_block.json"))
                        self.assertEqual(model["spatial_blocking"], settings)

    def test_all_six_face_exports_fallback_and_preview_match_groups(self):
        project = self.project
        project.groups.pop(self.second)
        project.set_application_mode("individual")
        colors = ["red", "blue", "lime", "yellow", "magenta", "cyan"]
        for index, face in enumerate(FACES):
            group = self.first if index == 0 else project.add_group(face)
            project.assign_group(face, group)
            for stack in project.groups[group].stacks.values():
                stack[0].image = Image.new("RGBA", (4, 4), colors[index])
        manifest = build_manifest(project)
        self.assertEqual(len(manifest["textures"]), 96)
        self.assertEqual(len({r["name"] for r in manifest["textures"]}), 96)
        atlas = build_atlas(project)
        for record in manifest["textures"]:
            index = record["index"]
            x, y = index % manifest["atlas"]["columns"], index // manifest["atlas"]["columns"]
            self.assertEqual(atlas.getpixel((x * 4, y * 4)), project.render(record["mask"], record["group_id"]).getpixel((0, 0)))
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "six.zip"
            export_bundle(project, target)
            with zipfile.ZipFile(target) as archive:
                self.assertIsNone(archive.testzip())
                names = archive.namelist()
                self.assertEqual(len(names), len(set(names)))
                model = json.loads(archive.read("assets/examplemod/models/block/connected_block/connected_block.json"))
                fallback = json.loads(archive.read("assets/examplemod/models/block/connected_block/connected_block_fallback.json"))
                item = json.loads(archive.read("assets/examplemod/models/item/connected_block.json"))
                self.assertEqual(item["parent"], model["fallback"])
                for face in FACES:
                    group = project.face_groups[face]
                    model_path = model["groups"][group]["0"].split(":")[1]
                    single = json.loads(archive.read(f"assets/examplemod/models/{model_path}.json"))
                    self.assertEqual(single["textures"]["all"], fallback["textures"][face])
                    texture_path = fallback["textures"][face].split(":")[1]
                    image = Image.open(io.BytesIO(archive.read(f"assets/examplemod/textures/{texture_path}.png")))
                    self.assertEqual(image.tobytes(), project.render_face(face, 0).tobytes())
                for group in manifest["groups"].values():
                    self.assertIn(group["directory"] + "base.png", names)
        html = preview_html(project)
        payload = html.split("const PROJECT = ", 1)[1].split(";</script>", 1)[0]
        data = json.loads(payload)
        self.assertEqual(data["faceGroups"], project.face_groups)
        self.assertEqual(len(data["textures"]), 96)


if __name__ == "__main__":
    unittest.main()
