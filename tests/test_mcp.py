from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import unittest
import zipfile
from datetime import timedelta
from pathlib import Path

from PIL import Image

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.types import ImageContent
except ModuleNotFoundError as error:
    if error.name != "mcp":
        raise
    raise unittest.SkipTest('Install ".[mcp]" to run the stdio integration test.') from error


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_project_workflow_and_workspace_boundary(self):
        with tempfile.TemporaryDirectory(prefix="ctm-mcp-test-") as directory:
            root = Path(directory)
            workspace = root / "纹理 工作区"
            workspace.mkdir()
            Image.new("RGBA", (4, 4), "blue").save(workspace / "second.png")
            Image.new("RGBA", (8, 8), "red").save(workspace / "wrong.png")
            parameters = StdioServerParameters(
                command=sys.executable, cwd=workspace,
                args=["-m", "ctm_painter.mcp_server", "--workspace", str(workspace)],
            )
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=20)) as session:
                    await session.initialize()
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    self.assertEqual(set(tools), {
                        "list_connection_patterns", "list_projects", "inspect_project", "create_project",
                        "configure_texture_group", "import_texture_layers", "render_texture", "export_textures",
                    })
                    self.assertTrue(tools["render_texture"].annotations.readOnlyHint)
                    self.assertFalse(tools["create_project"].annotations.destructiveHint)

                    async def call(tool: str, **arguments):
                        result = await session.call_tool(tool, arguments)
                        self.assertFalse(result.isError, result.content)
                        return result.structuredContent

                    rules = await call("list_connection_patterns", kind="four", mode="detail")
                    self.assertEqual(rules["source_count"], 16)
                    resolved = await call("list_connection_patterns", kind="eight", mode="create", raw_mask=137)
                    self.assertEqual(resolved["output_mask"], 137)
                    original = await call("create_project", output_path="原始.ctmp", namespace="examplemod",
                                          block_id="glass", kind="four", mode="detail", size=4,
                                          application_mode="top_sides")
                    self.assertEqual(len(original["groups"]), 2)
                    protected = (workspace / "原始.ctmp").read_bytes()
                    configured = await call("configure_texture_group", project_path="原始.ctmp",
                                            output_path="顶面.ctmp", group="group_1", spatial_blocking=True)
                    self.assertTrue(configured["groups"][0]["spatial_blocking"])
                    self.assertFalse(configured["groups"][1]["spatial_blocking"])
                    grid = {"rows": ["AAAA", "A..A", "A..A", "AAAA"], "palette": {"A": "#88AAFFCC"}}
                    layers = [
                        {"texture": 0, "pixel_grid": grid, "animated": True, "ticks": 3, "frame_order": 1},
                        {"texture": 0, "image_path": "second.png", "animated": True, "ticks": 7, "frame_order": 2},
                    ]
                    painted = await call("import_texture_layers", project_path="顶面.ctmp", output_path="玻璃.ctmp",
                                         group="group_1", replace_stacks=True, layers=layers)
                    self.assertEqual(painted["groups"][0]["completed_masks"], [0])
                    inspected = await call("inspect_project", project_path="玻璃.ctmp", texture=0, group="group_1")
                    self.assertEqual([layer["ticks"] for layer in inspected["stack"]["layers"]], [3, 7])
                    picture = await session.call_tool("render_texture", {"project_path": "玻璃.ctmp", "raw_mask": 0, "face": "up"})
                    self.assertFalse(picture.isError, picture.content)
                    self.assertIsInstance(picture.content[0], ImageContent)
                    with Image.open(io.BytesIO(base64.b64decode(picture.content[0].data))) as image:
                        self.assertEqual(image.getpixel((0, 0)), (136, 170, 255, 204))
                        self.assertEqual(image.getpixel((1, 1)), (0, 0, 0, 0))
                    await call("create_project", output_path="create.ctmp", namespace="create", block_id="casing",
                               size=4, mode="create")
                    entries = [{"project_path": "玻璃.ctmp", "render_type": "translucent"},
                               {"project_path": "create.ctmp"}]
                    result = await call("export_textures", projects=entries, output_path="输出/资源.zip")
                    self.assertEqual(result["blocks"], ["examplemod:glass", "create:casing"])
                    with zipfile.ZipFile(workspace / "输出/资源.zip") as archive:
                        self.assertIsNone(archive.testzip())
                        self.assertIn("assets/create/textures/block/casing/casing_connected.png", archive.namelist())
                        model = json.loads(archive.read("assets/examplemod/models/block/glass/glass.json"))
                        self.assertTrue(model["spatial_blocking"][model["face_groups"]["up"]])
                        animated = [name for name in archive.namelist() if name.endswith(".png.mcmeta")]
                        self.assertEqual(len(animated), 1)
                        frames = json.loads(archive.read(animated[0]))["animation"]["frames"]
                        self.assertEqual(frames, [{"index": 0, "time": 3}, {"index": 1, "time": 7}])
                    await call("export_textures", projects=entries, output_path="输出/预览.html")
                    html = (workspace / "输出/预览.html").read_text(encoding="utf-8")
                    payload = json.loads(html.split("const PROJECT = ", 1)[1].split(";</script>", 1)[0])
                    self.assertEqual(len(payload["blocks"]), 2)
                    self.assertEqual(payload["blocks"][0]["renderType"], "translucent")
                    self.assertEqual(set((await call("list_projects"))["paths"]),
                                     {"create.ctmp", "原始.ctmp", "顶面.ctmp", "玻璃.ctmp"})

                    for tool, args in (
                        ("list_projects", {"directory": ".."}),
                        ("inspect_project", {"project_path": str(workspace / "原始.ctmp")}),
                        ("create_project", {"output_path": "../outside.ctmp", "namespace": "x", "block_id": "y"}),
                        ("create_project", {"output_path": "原始.ctmp", "namespace": "x", "block_id": "y"}),
                        ("import_texture_layers", {"project_path": "原始.ctmp", "output_path": "failed.ctmp",
                                                   "layers": [layers[0], {"texture": 0, "image_path": "wrong.png"}]}),
                    ):
                        with self.subTest(tool=tool, args=args):
                            self.assertTrue((await session.call_tool(tool, args)).isError)
                    self.assertFalse((workspace / "failed.ctmp").exists())
                    self.assertFalse((root / "outside.ctmp").exists())
                    self.assertEqual((workspace / "原始.ctmp").read_bytes(), protected)
