from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from ctm_painter.exporter import ExportBlock, export_projects
from ctm_painter.project import Project


class CollectionTests(unittest.TestCase):
    def test_each_reference_targets_its_block_directory_and_models_share_loader(self):
        first = Project(4, "four", "detail", namespace="decor", block_id="a_block")
        second = Project(4, "eight", "create", namespace="create", block_id="andesite_casing")
        third = Project(8, "four", "simple", namespace="decor", block_id="b_block")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "collection.zip"
            manifest = export_projects([ExportBlock(first), ExportBlock(second, create_override=True), ExportBlock(third)], output)
            self.assertEqual(len(manifest["blocks"]), 3)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(len(archive.namelist()), len(set(archive.namelist())))
                self.assertEqual(sum(name.endswith("/ConnectedTextureModels.java") for name in archive.namelist()), 1)
                self.assertIn("assets/create/textures/block/andesite_casing_connected.png", archive.namelist())
                self.assertIn("preview.html", archive.namelist())
                index = json.loads(archive.read("manifest.json"))
                self.assertEqual([entry["id"] for entry in index["blocks"]], ["decor:a_block", "create:andesite_casing", "decor:b_block"])
                for project in (first, third):
                    block_id = project.block_id
                    root = "assets/decor"
                    directory = f"{root}/models/block/{block_id}/"
                    model = json.loads(archive.read(directory + f"{block_id}.json"))
                    state = json.loads(archive.read(f"{root}/blockstates/{block_id}.json"))
                    item = json.loads(archive.read(f"{root}/models/item/{block_id}.json"))
                    self.assertEqual(state["variants"][""]["model"], f"decor:block/{block_id}/{block_id}")
                    self.assertEqual(item["parent"], model["fallback"])
                    self.assertIn(directory + f"{block_id}_fallback.json", archive.namelist())
                    for location in model["variants"].values():
                        variant = json.loads(archive.read(f"{root}/models/{location.split(':', 1)[1]}.json"))
                        source = variant["textures"]["all"].split(":", 1)[1]
                        self.assertTrue(source.startswith(f"block/{block_id}/"))
                        self.assertIn(f"{root}/textures/{source}.png", archive.namelist())
                    project_manifest = f"projects/decor/{block_id}/manifest.json"
                    per_block = json.loads(archive.read(project_manifest))
                    self.assertIn(per_block["textures"][0]["file"], archive.namelist())
                    self.assertIn(f"projects/decor/{block_id}/textures/atlas.png", archive.namelist())

    def test_duplicate_game_identity_preserves_existing_zip(self):
        a = Project(4, "four", "detail")
        b = Project(4, "four", "detail")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "previous.zip"
            output.write_bytes(b"before")
            with self.assertRaisesRegex(ValueError, "examplemod:connected_block"):
                export_projects([ExportBlock(a), ExportBlock(b)], output)
            self.assertEqual(output.read_bytes(), b"before")
