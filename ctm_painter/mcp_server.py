"""Local MCP tools for the desktop project's file format and exporters."""
from __future__ import annotations

import argparse
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations
from PIL import Image as PILImage
from pydantic import BaseModel, ConfigDict, Field

from .exporter import ExportBlock, export_projects, preview_block, render_preview, validate_export_blocks, validate_identifiers
from .project import MAX_FRAME_TICKS, PaintLayer, Project, png_bytes
from .rules import CREATE_GRID_SIZE, CREATE_SLOTS, DIRECTIONS, ConnectionRules

Kind = Literal["four", "eight"]
Mode = Literal["detail", "simple", "create"]
Application = Literal["uniform", "top_sides", "individual"]
Face = Literal["up", "down", "north", "south", "east", "west"]
RenderType = Literal["solid", "cutout", "translucent"]
Mask = Annotated[int, Field(ge=0, le=255)]
Texture = Mask | Literal["base"]


class PixelGrid(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[str] = Field(min_length=1, max_length=128, description="One symbol per pixel; '.' is transparent.")
    palette: dict[str, str] = Field(max_length=256, description="Single-character keys with #RRGGBB or #RRGGBBAA values.")

    def to_image(self, size: int) -> PILImage.Image:
        if len(self.rows) != size or any(len(row) != size for row in self.rows):
            raise ValueError(f"Pixel grid must be {size} × {size}.")
        colors = {".": (0, 0, 0, 0)}
        for symbol, color in self.palette.items():
            if len(symbol) != 1 or symbol == "." or not color.startswith("#") or len(color) not in (7, 9):
                raise ValueError("Use single-character palette keys except '.' and #RRGGBB or #RRGGBBAA colors.")
            try:
                components = bytes.fromhex(color[1:])
            except ValueError as error:
                raise ValueError(f"Invalid hex color for {symbol!r}.") from error
            if len(components) not in (3, 4) or any(character.isspace() for character in color):
                raise ValueError(f"Invalid hex color for {symbol!r}.")
            colors[symbol] = tuple(components) if len(components) == 4 else (*components, 255)
        try:
            pixels = [colors[symbol] for row in self.rows for symbol in row]
        except KeyError as error:
            raise ValueError(f"Missing palette entry for {error.args[0]!r}.") from error
        image = PILImage.new("RGBA", (size, size))
        image.putdata(pixels)
        return image


class LayerImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    texture: Texture = Field(description="A drawable source mask from list_connection_patterns, or 'base'.")
    image_path: str | None = Field(default=None, description="Workspace-relative path to a square PNG at the project's exact size.")
    pixel_grid: PixelGrid | None = Field(default=None, description="Draw pixels directly as an alternative to image_path.")
    name: str | None = None
    visible: bool = True
    opacity: int = Field(default=100, ge=0, le=100)
    animated: bool = False
    ticks: int = Field(default=1, ge=1, le=MAX_FRAME_TICKS)
    frame_order: int = Field(default=0, ge=0, le=MAX_FRAME_TICKS)


class ExportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_path: str
    render_type: RenderType = "cutout"
    animate: bool = True
    create_override: bool = Field(default=False, description="Use an existing Create block's original PNG paths in ZIP exports.")


def connection_rules(kind: Kind, mode: Mode, extreme: bool) -> ConnectionRules:
    if extreme and (kind, mode) != ("eight", "simple"):
        raise ValueError("Extreme rules require eight-direction simple mode.")
    return ConnectionRules(kind, mode, extreme)


def select_group(project: Project, selector: str | None) -> str:
    if selector is None:
        return project.active_group
    for group in project.groups.values():
        if selector in (group.uid, group.export_id):
            return group.uid
    raise ValueError("Unknown texture group. Use an ID or export_id from inspect_project.")


def project_summary(project: Project, path: str) -> dict:
    return {
        "path": path, "namespace": project.namespace, "block_id": project.block_id,
        "size": project.size, "kind": project.kind, "mode": project.mode, "extreme": project.extreme,
        "started": project.started, "application_mode": project.application_mode,
        "active_group": project.active_group, "face_groups": project.face_groups,
        "source_count_per_group": len(project.rules.patterns),
        "export_count_per_group": len(project.rules.outputs),
        "groups": [
            {"id": uid, "export_id": group.export_id, "name": group.name,
             "active_texture": group.active, "spatial_blocking": group.spatial_blocking,
             "shared_base": project.group_uses_base(uid), "base_done": group.base_done,
             "completed_masks": sorted(group.completed)}
            for uid, group in project.groups.items()
        ],
    }


def create_server(workspace: Path) -> FastMCP:
    root = workspace.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("The MCP workspace must be an existing directory.")
    server = FastMCP(
        "ctm-painter",
        instructions=(
            "Minecraft connected texture tools. Use paths relative to the configured workspace. "
            "Use list_connection_patterns for source masks and inspect_project for group IDs. "
            "Create, edit, and export to new paths, then open any .ctmp in the desktop editor."
        ),
    )
    read_only = ToolAnnotations(readOnlyHint=True)
    writes_new_file = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

    def resolve_path(path: str, suffix: str | tuple[str, ...] = "", *, existing: bool = True) -> Path:
        relative = Path(path)
        if relative.anchor or ":" in path or not path.strip():
            raise ValueError("Use a relative workspace path.")
        result = (root / relative).resolve()
        if not result.is_relative_to(root):
            raise ValueError("Path must stay within the configured workspace.")
        extensions = (suffix,) if isinstance(suffix, str) else suffix
        if suffix and (relative.suffix.lower() not in extensions or result.suffix.lower() not in extensions):
            raise ValueError(f"Expected a file with one of these extensions: {', '.join(extensions)}.")
        if suffix and existing and not result.is_file():
            raise ValueError("The requested file does not exist.")
        return result

    @contextmanager
    def new_file(path: Path) -> Iterator[Path]:
        if path.exists():
            raise ValueError("Output already exists. Select a new output path.")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".ctm-mcp-", dir=path.parent) as directory:
            staged = Path(directory) / path.name
            yield staged
            try:
                if os.name == "nt":
                    os.rename(staged, path)
                else:
                    os.link(staged, path)
            except FileExistsError as error:
                raise ValueError("Output already exists. Select a new output path.") from error

    def relative_name(path: Path) -> str:
        return path.relative_to(root).as_posix()

    def save_project(project: Project, path: Path) -> dict:
        with new_file(path) as staged:
            project.save(staged)
        return project_summary(project, relative_name(path))

    @server.tool(annotations=read_only, structured_output=True)
    def list_connection_patterns(kind: Kind = "eight", mode: Mode = "simple", extreme: bool = False,
                                 raw_mask: Mask | None = None) -> dict[str, Any]:
        """List drawable masks and directions. Pass raw_mask to resolve one neighborhood to its output and source masks."""
        rules = connection_rules(kind, mode, extreme)
        result = {"kind": rules.kind, "mode": mode, "extreme": extreme,
                  "direction_bits": {direction: 1 << i for i, direction in enumerate(DIRECTIONS)}}
        if raw_mask is not None:
            source, turns = rules.resolve(raw_mask)
            return result | {"raw_mask": raw_mask, "output_mask": rules.output_mask(raw_mask),
                             "source_mask": source, "rotation_clockwise": turns * 90}
        patterns = []
        for pattern in rules.patterns:
            item = {"mask": pattern.mask, "roles": pattern.roles, "source_cell": pattern.source_cell}
            if mode == "create":
                row, column = divmod(CREATE_SLOTS[pattern.mask], CREATE_GRID_SIZE)
                item["atlas_row"], item["atlas_column"] = row + 1, column + 1
            patterns.append(item)
        return result | {"patterns": patterns, "source_count": len(patterns), "export_count": len(rules.outputs)}

    @server.tool(annotations=read_only, structured_output=True)
    def list_projects(directory: str = ".") -> dict[str, list[str]]:
        """List .ctmp projects directly in a workspace-relative directory."""
        folder = resolve_path(directory)
        if not folder.is_dir():
            raise ValueError("The requested directory does not exist.")
        names = []
        for path in folder.iterdir():
            if path.suffix.lower() == ".ctmp" and path.is_file() and path.resolve().is_relative_to(root):
                names.append(relative_name(path))
        return {"paths": sorted(names)}

    @server.tool(annotations=read_only, structured_output=True)
    def inspect_project(project_path: str, texture: Texture | None = None, group: str | None = None) -> dict[str, Any]:
        """Read project settings, face assignments, and group IDs. Pass a source mask or 'base' to inspect one layer stack."""
        path = resolve_path(project_path, ".ctmp")
        project = Project.load(path)
        result = project_summary(project, relative_name(path))
        if texture is not None:
            uid = select_group(project, group)
            key = str(texture)
            if key not in project.groups[uid].stacks:
                raise ValueError("Unknown drawable mask. Check list_connection_patterns.")
            result["stack"] = {"group_id": uid, "texture": texture,
                               "layers": [layer.metadata() for layer in project.groups[uid].stacks[key]]}
        return result

    @server.tool(annotations=writes_new_file, structured_output=True)
    def create_project(output_path: str, namespace: str, block_id: str,
                       size: Literal[4, 8, 16, 32, 64, 128] = 16, kind: Kind = "eight",
                       mode: Mode = "simple", extreme: bool = False,
                       application_mode: Application = "uniform", shared_base: bool = False) -> dict[str, Any]:
        """Create a desktop-compatible .ctmp project. Output must be a new workspace-relative path."""
        path = resolve_path(output_path, ".ctmp", existing=False)
        validate_identifiers(namespace, block_id)
        connection_rules(kind, mode, extreme)
        project = Project.create(size, kind, mode, extreme, namespace, block_id,
                                 detail_base=shared_base, application_mode=application_mode)
        return save_project(project, path)

    @server.tool(annotations=writes_new_file, structured_output=True)
    def configure_texture_group(project_path: str, output_path: str, group: str | None = None,
                                name: str | None = None, create: bool = False, spatial_blocking: bool | None = None,
                                shared_base: bool | None = None, application_mode: Application | None = None,
                                faces: list[Face] | None = None) -> dict[str, Any]:
        """Configure a texture group and save a new .ctmp. When creating, provide a name. Otherwise use a group ID or export_id."""
        project = Project.load(resolve_path(project_path, ".ctmp"))
        path = resolve_path(output_path, ".ctmp", existing=False)
        if name is not None and not name.strip():
            raise ValueError("Texture group name cannot be blank.")
        if create:
            if group is not None or name is None:
                raise ValueError("Provide a name and omit group to create a new texture group.")
            uid = project.add_group(name)
        else:
            uid = select_group(project, group)
            if name is not None:
                project.groups[uid].name = name.strip()
        target = project.groups[uid]
        if spatial_blocking is not None:
            target.spatial_blocking = spatial_blocking
        if shared_base is not None and project.mode != "simple":
            target.detail_base = shared_base
            if not shared_base and target.active == "base":
                target.active = str(project.rules.patterns[0].mask)
        elif shared_base is False:
            raise ValueError("Simple mode always uses a shared base.")
        if application_mode is not None:
            project.set_application_mode(application_mode)
        for face in faces or []:
            project.assign_group(face, uid)
        project.active_group = uid
        return save_project(project, path)

    @server.tool(annotations=writes_new_file, structured_output=True)
    def import_texture_layers(project_path: str, output_path: str,
                              layers: Annotated[list[LayerImport], Field(min_length=1, max_length=512)],
                              group: str | None = None, replace_stacks: bool = False,
                              mark_complete: bool = True) -> dict[str, Any]:
        """Draw pixel grids or import PNGs in bottom-to-top order. Use exactly one of image_path or pixel_grid per layer. Save a new .ctmp."""
        project = Project.load(resolve_path(project_path, ".ctmp"))
        path = resolve_path(output_path, ".ctmp", existing=False)
        project.active_group = select_group(project, group)
        target = project.current_group
        touched = set()
        for item in layers:
            key = str(item.texture)
            if key not in target.stacks:
                raise ValueError(f"{key} is not a drawable source mask for this project.")
            if (item.image_path is None) == (item.pixel_grid is None):
                raise ValueError("Select exactly one of image_path or pixel_grid.")
            if item.image_path is not None:
                source = resolve_path(item.image_path, ".png")
                with PILImage.open(source) as opened:
                    if opened.format != "PNG" or opened.size != (project.size, project.size):
                        raise ValueError(f"{relative_name(source)} must be a {project.size} × {project.size} PNG.")
                    image = opened.convert("RGBA")
                default_name = source.stem
            else:
                image = item.pixel_grid.to_image(project.size)
                default_name = "像素图层"
            layer = PaintLayer(item.name or default_name, image, item.visible, item.opacity,
                               animated=item.animated, ticks=item.ticks, frame_order=item.frame_order)
            if replace_stacks and key not in touched:
                target.stacks[key].clear()
            target.stacks[key].append(layer)
            target.selected_layers[key] = layer.uid
            touched.add(key)
            if key == "base":
                if project.mode != "simple":
                    target.detail_base = True
                target.base_done = True
            elif mark_complete:
                target.completed.add(int(key))
        project.started = True
        if project.uses_base and not project.base_done:
            target.active = "base"
        else:
            target.active = str(layers[-1].texture)
        return save_project(project, path)

    @server.tool(annotations=read_only, structured_output=False)
    def render_texture(project_path: str, raw_mask: Mask, group: str | None = None,
                       face: Face | None = None) -> Image:
        """Return the PNG for a neighborhood mask as MCP image content. Choose a texture group or a face; default to the active group."""
        if group is not None and face is not None:
            raise ValueError("Choose either a texture group or a face.")
        project = Project.load(resolve_path(project_path, ".ctmp"))
        uid = project.face_groups[face] if face is not None else select_group(project, group)
        return Image(data=png_bytes(project.render(raw_mask, uid)), format="png")

    @server.tool(annotations=writes_new_file, structured_output=True)
    def export_textures(projects: Annotated[list[ExportInput], Field(min_length=1, max_length=32)],
                        output_path: str) -> dict[str, Any]:
        """Export one or more projects to a new ZIP with textures and game assets, or a standalone offline .html preview."""
        path = resolve_path(output_path, (".zip", ".html"), existing=False)
        blocks = [ExportBlock(Project.load(resolve_path(item.project_path, ".ctmp")),
                              item.render_type, item.animate, item.create_override) for item in projects]
        validate_export_blocks(blocks)
        with new_file(path) as staged:
            if path.suffix.lower() == ".zip":
                export_projects(blocks, staged)
            else:
                previews = []
                for block in blocks:
                    previews.append(preview_block(block.project, render_type=block.render_type, animate=block.animate))
                payload = previews[0] if len(previews) == 1 else {"id": "多项目预览", "blocks": previews}
                staged.write_text(render_preview(payload), encoding="utf-8")
        return {"path": relative_name(path), "bytes": path.stat().st_size,
                "blocks": [f"{block.project.namespace}:{block.project.block_id}" for block in blocks]}

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="Existing directory containing projects and PNGs.")
    args = parser.parse_args()
    try:
        server = create_server(args.workspace)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
