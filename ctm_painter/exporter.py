"""Reproducible texture, Forge JSON and offline HTML export."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from PIL import Image

from .animation import Sprite, compose_sprite, texture_sprite
from .project import APPLICATION_MODES, FACES, Project, atomic_write, png_bytes, png_data_url
from .rules import CREATE_GRID_SIZE, CREATE_SLOTS, DIRECTIONS, texture_name

ASSET_ROOT = Path(__file__).parent
RENDER_TYPES = {"cutout": "镂空 · cutout", "translucent": "半透明 · translucent", "solid": "不透明 · solid"}


@dataclass(frozen=True)
class ExportBlock:
    project: Project
    render_type: str = "cutout"
    animate: bool = True
    create_override: bool = False


def forge_package_name(namespace: str) -> str:
    readable = re.sub(r"[^a-z0-9_]", "_", namespace)
    suffix = hashlib.sha256(namespace.encode("utf-8")).hexdigest()[:8]
    return f"ctmpainter.generated.mod_{readable}_{suffix}"


def validate_identifiers(namespace: str, block_id: str) -> None:
    if not re.fullmatch(r"[a-z0-9_][a-z0-9_.-]*", namespace):
        raise ValueError("模组 ID 仅支持小写字母、数字、下划线、点和短横线")
    if not re.fullmatch(r"[a-z0-9_][a-z0-9_.-]*", block_id):
        raise ValueError("方块 ID 仅支持小写字母、数字、下划线、点和短横线")


def build_manifest(project: Project, materials: str = "", *, create_override: bool = False) -> dict:
    records = []
    groups = {}
    create = project.mode == "create"
    for group_id, group in project.groups.items():
        prefix = project.texture_prefix(group_id)
        directory = materials + ("textures/" if len(project.groups) == 1 else f"textures/groups/{group.export_id}/")
        stacks = {}
        for key, layers in group.stacks.items():
            name = "base" if key == "base" else texture_name(prefix, int(key))
            stacks[key] = [layer.metadata() | {"file": f"{directory}stacks/{name}/{i + 1}_{layer.uid}.png"}
                           for i, layer in enumerate(layers)]
        groups[group_id] = {"name": group.name, "export_id": group.export_id, "prefix": prefix,
                            "directory": directory, "base_done": group.base_done,
                            "uses_base": project.group_uses_base(group_id), "detail_base": group.detail_base,
                            "spatial_blocking": group.spatial_blocking,
                            "stacks": stacks}
        if create:
            resource = f"assets/{project.namespace}/textures/block/"
            resource += prefix if create_override else f"{project.block_id}/{prefix}"
            groups[group_id].update(connected_file=resource + "_connected.png", original_file=resource + ".png")
        for pattern in project.rules.outputs:
            master, turns = project.rules.mapping[pattern.mask]
            records.append({"index": len(records), "group_id": group_id, "mask": pattern.mask,
                            "name": texture_name(prefix, pattern.mask),
                            "primary": [DIRECTIONS[b] for b in range(4) if pattern.mask & (1 << b)],
                            "secondary": [DIRECTIONS[b] for b in range(4, 8) if pattern.mask & (1 << b)],
                            "source_mask": master, "rotation_clockwise": turns * 90,
                            "source_cell": project.rules.by_mask[master].source_cell,
                            "completed": master in group.completed,
                            "file": f"assets/{project.namespace}/textures/block/{project.block_id}/{texture_name(prefix, pattern.mask)}.png"})
            if create:
                records[-1].update(atlas_slot=CREATE_SLOTS[pattern.mask],
                                   file=f"{directory}final/{records[-1]['name']}.png")
    columns = CREATE_GRID_SIZE if create else math.ceil(math.sqrt(len(records)))
    rows = CREATE_GRID_SIZE if create else math.ceil(len(records) / columns)
    order = "create-omnidirectional" if create else "row-major"
    return {"format": "ctm-painter-export", "version": 4, "minecraft": "1.20.1",
            "namespace": project.namespace, "block_id": project.block_id,
            "kind": project.kind, "mode": project.mode, "extreme": project.extreme,
            "size": project.size, "directions": list(DIRECTIONS),
            "atlas": {"columns": columns, "rows": rows, "tile_size": project.size, "order": order},
            "base_done": project.base_done,
            "uses_base": project.uses_base, "detail_base": project.detail_base,
            "stacks": groups[project.active_group]["stacks"], "layer_order": "bottom-to-top",
            "groups": groups, "application_mode": project.application_mode,
            "face_groups": project.face_groups.copy(),
            "lookup": [project.rules.output_mask(m) for m in range(256)],
            "textures": records}


def image_for_record(project: Project, record: dict, images: dict | None) -> Image.Image:
    if images is None:
        return project.render(record["mask"], record["group_id"])
    key = (record["group_id"], record["mask"])
    return images[key] if key in images else images[record["mask"]]


def build_atlas(project: Project, images: dict | None = None, *, group_id: str | None = None) -> Image.Image:
    if project.mode == "create":
        group_id = group_id or project.active_group
        atlas = Image.new("RGBA", (CREATE_GRID_SIZE * project.size,) * 2)
        for mask, slot in CREATE_SLOTS.items():
            image = image_for_record(project, {"group_id": group_id, "mask": mask}, images)
            atlas.paste(image, ((slot % CREATE_GRID_SIZE) * project.size,
                                (slot // CREATE_GRID_SIZE) * project.size))
        return atlas
    manifest = build_manifest(project)
    columns = manifest["atlas"]["columns"]
    rows = manifest["atlas"]["rows"]
    atlas = Image.new("RGBA", (columns * project.size, rows * project.size))
    for i, record in enumerate(manifest["textures"]):
        image = image_for_record(project, record, images)
        atlas.paste(image, ((i % columns) * project.size, (i // columns) * project.size))
    return atlas


def create_sprite(project: Project, group_id: str) -> Sprite:
    masks = list(CREATE_SLOTS)
    base_layers = project.frame_layers("base", group_id) if project.group_uses_base(group_id) else []
    layers = [base_layers] + [project.frame_layers(str(mask), group_id) for mask in masks]
    tracks = [[(i, layer.ticks) for i, layer in enumerate(stack)] for stack in layers]
    side = CREATE_GRID_SIZE * project.size
    tiles: dict[tuple[int, int, int], Image.Image] = {}

    def render(indices: tuple[int, ...]) -> Image.Image:
        images = {}
        for mask, frame in zip(masks, indices[1:]):
            key = (mask, indices[0], frame)
            if key not in tiles:
                tiles[key] = project.render(mask, group_id, base_frame=indices[0], texture_frame=frame)
            images[group_id, mask] = tiles[key]
        return build_atlas(project, images, group_id=group_id)

    return compose_sprite((side, side), tracks, render)


def sprite_preview(sprite: Sprite) -> dict:
    return {"frames": [png_data_url(frame) for frame in sprite.frames[1:]], "timeline": sprite.timeline}


def write_sprite(path: Path, sprite: Sprite):
    sidecar = path.with_name(path.name + ".mcmeta")
    metadata = json.loads(sidecar.read_text(encoding="utf-8-sig")) if sidecar.exists() else {}
    if not isinstance(metadata, dict):
        raise ValueError("现有的 .mcmeta 格式无效")
    animation = sprite.mcmeta()
    update_sidecar = bool(animation) or "animation" in metadata
    metadata.pop("animation", None)
    metadata.update(animation)
    previous = path.read_bytes() if update_sidecar and path.exists() else None
    atomic_write(path, png_bytes(sprite.strip()))
    if not update_sidecar:
        return
    try:
        if metadata:
            atomic_write(sidecar, json.dumps(metadata, indent=2).encode("utf-8"))
        else:
            sidecar.unlink(missing_ok=True)
    except Exception:
        if previous is not None:
            atomic_write(path, previous)
        else:
            path.unlink(missing_ok=True)
        raise


def preview_block(project: Project, images: dict | None = None,
                  render_type: str = "cutout", animations: dict | None = None, *,
                  animate: bool = True) -> dict:
    manifest = build_manifest(project)
    if animations is None and images is None:
        images, animations = {}, {}
        for record in manifest["textures"]:
            group_id, mask = record["group_id"], record["mask"]
            if animate:
                sprite = texture_sprite(project, mask, group_id)
                images[group_id, mask] = sprite.first
                if len(sprite.frames) > 1:
                    animations[f"{group_id}:{mask}"] = sprite_preview(sprite)
            else:
                images[group_id, mask] = project.render(mask, group_id)
    return {"id": project.namespace + ":" + project.block_id,
               "name": project.path.stem if project.path else project.block_id,
               "lookup": manifest["lookup"],
               "textures": {record["group_id"] + ":" + str(record["mask"]): png_data_url(image_for_record(project, record, images))
                            for record in manifest["textures"]},
               "faceGroups": project.face_groups,
               "applicationMode": APPLICATION_MODES[project.application_mode],
               "groups": {key: group.name for key, group in project.groups.items()},
               "spatialBlocking": {key: group.spatial_blocking for key, group in project.groups.items()},
               "kind": project.kind, "mode": project.mode, "extreme": project.extreme,
               "animations": animations or {},
               "renderType": render_type}


def render_preview(payload: dict) -> str:
    template = (ASSET_ROOT / "preview.html").read_text(encoding="utf-8")
    library = (ASSET_ROOT / "vendor" / "three.min.js").read_text(encoding="utf-8")
    application = (ASSET_ROOT / "preview.js").read_text(encoding="utf-8")
    payload_json = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    return re.sub(r"/\*__(THREE_LIBRARY|PROJECT_DATA|PREVIEW_APP)__\*/",
                  lambda match: {"THREE_LIBRARY": library, "PROJECT_DATA": payload_json,
                                 "PREVIEW_APP": application}[match[1]], template)


def preview_html(project: Project, images: dict | None = None,
                 render_type: str = "cutout", animations: dict | None = None) -> str:
    return render_preview(preview_block(project, images, render_type, animations))


def combined_preview_html(projects: Sequence[Project]) -> str:
    if not projects:
        raise ValueError("请选择至少一个项目")
    blocks = [preview_block(project) for project in projects]
    return render_preview(blocks[0] if len(blocks) == 1 else {"id": "多项目预览", "blocks": blocks})


def export_bundle(project: Project, path: Path, render_type: str = "cutout",
                  progress: Callable[[int, str], None] | None = None, *, animate: bool = True,
                  create_override: bool = False) -> dict:
    return export_projects([ExportBlock(project, render_type, animate, create_override)], path, progress)


def validate_export_blocks(blocks: Sequence[ExportBlock]):
    if not blocks:
        raise ValueError("请选择至少一个项目")
    identities = set()
    for block in blocks:
        project = block.project
        validate_identifiers(project.namespace, project.block_id)
        identity = project.namespace + ":" + project.block_id
        if identity in identities:
            raise ValueError(f"方块 ID 重复：{identity}。请为每个项目设置不同的模组 ID 或方块 ID。")
        identities.add(identity)
        if block.render_type not in RENDER_TYPES:
            raise ValueError("渲染类型无效")
        if block.create_override and (project.mode != "create" or len(project.groups) != 1):
            raise ValueError("原版贴图路径适用于单纹理组的机械动力项目")


def export_projects(blocks: Sequence[ExportBlock], path: Path,
                    progress: Callable[[int, str], None] | None = None) -> dict:
    validate_export_blocks(blocks)
    notify = progress or (lambda value, message: None)
    multiple = len(blocks) > 1
    manifests, previews, entries = [], [], []
    namespaces = set()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write to a disk-backed archive so a collection does not hold all ZIP bytes in memory.
    with tempfile.TemporaryDirectory(prefix=".ctm-export-", dir=path.parent) as directory:
        output = Path(directory) / "export.zip"
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for index, block in enumerate(blocks):
                project = block.project
                folder = f"projects/{project.namespace}/{project.block_id}/" if multiple else ""
                identity = project.namespace + ":" + project.block_id

                def notify_block(value, message):
                    notify(round(90 * (index + value / 100) / len(blocks)), f"{identity} · {message}")

                manifest, preview = write_block(archive, block, folder, notify_block)
                manifests.append(manifest)
                previews.append(preview)
                entries.append({"id": identity, "manifest": folder + "manifest.json"})
                if project.mode != "create":
                    namespaces.add(project.namespace)
            for namespace in sorted(namespaces):
                write_forge_adapter(archive, namespace)
            if namespaces:
                archive.writestr("forge-integration/README.md", (ASSET_ROOT / "forge" / "README.md").read_bytes())
            description = "连接纹理项目合集" if multiple else blocks[0].project.block_id + " connected textures"
            write_json(archive, "pack.mcmeta", {"pack": {"pack_format": 15, "description": description}})
            if multiple:
                write_json(archive, "manifest.json", {"format": "ctm-painter-collection", "version": 1, "blocks": entries})
                projects = "\n".join(f"- `{entry['id']}` 的原始图层和说明在 `{entry['manifest'].removesuffix('manifest.json')}`。" for entry in entries)
                archive.writestr("导出说明.md", "# 多项目导出\n\n各方块的游戏资源统一放在 assets。打开 preview.html 可在同一场景中摆放多个方块。\n\n" + projects +
                                 ("\n\nForge 模型的接入方法见 forge-integration/README.md。\n" if namespaces else "\n"))
            notify(94, "生成离线 three.js 预览")
            payload = {"id": "多项目预览", "blocks": previews} if multiple else previews[0]
            archive.writestr("preview.html", render_preview(payload))
            archive.writestr("licenses/THREE-LICENSE.txt", (ASSET_ROOT / "vendor" / "THREE-LICENSE.txt").read_bytes())
        os.replace(output, path)
    notify(100, "导出完成")
    return {"blocks": manifests, "textures": [texture for manifest in manifests for texture in manifest["textures"]]} if multiple else manifests[0]


def write_json(archive: zipfile.ZipFile, name: str, content: dict):
    archive.writestr(name, json.dumps(content, ensure_ascii=False, indent=2))


def write_forge_adapter(archive: zipfile.ZipFile, namespace: str):
    java = (ASSET_ROOT / "forge" / "ConnectedTextureModels.java.template").read_text(encoding="utf-8")
    package = forge_package_name(namespace)
    java_path = package.replace(".", "/")
    archive.writestr(f"forge-integration/src/main/java/{java_path}/ConnectedTextureModels.java",
                     java.replace("__MOD_ID__", namespace).replace("__JAVA_PACKAGE__", package))


def write_block(archive: zipfile.ZipFile, block: ExportBlock, folder: str, notify) -> tuple[dict, dict]:
    project, render_type, animate = block.project, block.render_type, block.animate
    manifest = build_manifest(project, folder, create_override=block.create_override)
    manifest.update(render_type=render_type, animation_export=animate, create_override=block.create_override)
    root = f"assets/{project.namespace}"
    model_dir = f"{root}/models/block/{project.block_id}"
    model_id = f"{project.namespace}:block/{project.block_id}/"
    create = project.mode == "create"
    images, animations = {}, {}

    def write_resource(name: str, sprite: Sprite):
        archive.writestr(name, png_bytes(sprite.strip()))
        metadata = sprite.mcmeta()
        if metadata:
            write_json(archive, name + ".mcmeta", metadata)

    for i, record in enumerate(manifest["textures"]):
        group_id, mask = record["group_id"], record["mask"]
        sprite = texture_sprite(project, mask, group_id) if animate else Sprite([project.render(mask, group_id)])
        images[group_id, mask] = sprite.first
        if len(sprite.frames) > 1:
            animations[f"{group_id}:{mask}"] = sprite_preview(sprite)
        write_resource(record["file"], sprite)
        if not create:
            write_json(archive, f"{model_dir}/{record['name']}.json",
                       {"parent": "minecraft:block/cube_all", "render_type": f"minecraft:{render_type}",
                        "textures": {"all": model_id + record["name"]}})
        notify(round((i + 1) / len(manifest["textures"]) * 65), "生成纹理" if create else "生成纹理和模型")
    if not create:
        archive.writestr(folder + "textures/atlas.png", png_bytes(build_atlas(project, images)))
    for group_id, data in manifest["groups"].items():
        group = project.groups[group_id]
        directory = data["directory"]
        if create:
            sheet = create_sprite(project, group_id) if animate else Sprite([build_atlas(project, images, group_id=group_id)])
            original = texture_sprite(project, 0, group_id) if animate else Sprite([images[group_id, 0]])
            write_resource(data["connected_file"], sheet)
            write_resource(data["original_file"], original)
        archive.writestr(directory + "base.png", png_bytes(project.composite("base", group_id=group_id)))
        for pattern in project.rules.patterns:
            image = project.composite(str(pattern.mask), group_id=group_id)
            name = texture_name(data["prefix"], pattern.mask)
            archive.writestr(f"{directory}layers/{name}.png", png_bytes(image))
        for key, records in data["stacks"].items():
            for layer, record in zip(group.stacks[key], records):
                archive.writestr(record["file"], png_bytes(layer.image))
    if not create:
        variant_groups = {group_id: {} for group_id in project.groups}
        for record in manifest["textures"]:
            variant_groups[record["group_id"]][str(record["mask"])] = model_id + record["name"]
        variants = variant_groups[next(iter(project.groups))]
        face_textures = {face: model_id + texture_name(project.texture_prefix(group_id), 0)
                         for face, group_id in project.face_groups.items()}
        face_textures["particle"] = face_textures["north"]
        fallback = model_id + project.block_id + "_fallback"
        write_json(archive, f"{model_dir}/{project.block_id}_fallback.json",
                   {"parent": "minecraft:block/cube", "render_type": f"minecraft:{render_type}", "textures": face_textures})
        write_json(archive, f"{model_dir}/{project.block_id}.json",
                   {"loader": f"{project.namespace}:connected", "render_type": f"minecraft:{render_type}",
                    "fallback": fallback, "variants": variants, "lookup": manifest["lookup"],
                    "groups": variant_groups, "face_groups": project.face_groups,
                    "spatial_blocking": {key: group.spatial_blocking for key, group in project.groups.items()},
                    "textures": {"particle": face_textures["particle"]}})
        write_json(archive, f"{root}/blockstates/{project.block_id}.json",
                   {"variants": {"": {"model": model_id + project.block_id}}})
        write_json(archive, f"{root}/models/item/{project.block_id}.json", {"parent": fallback})
    write_json(archive, folder + "manifest.json", manifest)
    readme = create_export_readme(project, manifest) if create else export_readme(project, manifest)
    archive.writestr(folder + "导出说明.md", readme)
    return manifest, preview_block(project, images, render_type, animations)


def create_export_readme(project: Project, manifest: dict) -> str:
    files = "\n".join(f"- “{group['name']}”使用 `{group['connected_file']}` 与 `{group['original_file']}`。"
                      for group in manifest["groups"].values())
    return f"""# {project.namespace} 的 {project.block_id} 机械动力 CTM 纹理

每组图集采用机械动力（Create）的全向连接（OMNIDIRECTIONAL）排版。每格为 {project.size} × {project.size} 像素，
整张图为 {8 * project.size} × {8 * project.size} 像素，包含 47 个连接格与 17 个透明空位。
配套基础贴图取自图集左上角的无连接纹理。

{files}

默认在方块 ID 子目录中放置贴图。替换现有机械动力方块时，可选择「使用原版机械动力贴图路径」导出，
让两张 PNG 的资源路径与该方块已注册的贴图一致。
例如，安山岩机壳对应 `assets/create/textures/block/andesite_casing.png` 和
`assets/create/textures/block/andesite_casing_connected.png`。
单组并且路径匹配时，可在 Minecraft 1.20.1 中将此 ZIP 放进 `resourcepacks` 并启用。
自定义方块或使用多个纹理组时，请在目标模组中用全向连接类型注册对应贴图，并在方块模型中绑定相应的面。
六面分配保存在 `manifest.json` 中，并用于 `preview.html` 的离线预览。

`textures/` 下包含单张合成纹理和原始图层。`manifest.json` 的 `atlas_slot` 从 0 开始，
按 8 列从左到右、从上到下编号，包含透明空位的位置。
动画贴图附带同名 `.png.mcmeta`。使用时请将两份文件放在同一资源目录。

各组的 `spatial_blocking` 保存三维连接阻挡开关，离线预览按此设置检查邻块对应面的遮挡。
游戏端由目标方块注册的机械动力 CT 行为选择图集格位。给自定义方块接入时，
请在该行为中应用各组的阻挡配置。替换现有方块贴图时使用其已注册的连接行为。
"""


def export_readme(project: Project, manifest: dict) -> str:
    count = len(manifest["textures"])
    missing = sum(len(project.rules.patterns) - len(group.completed) for group in project.groups.values())
    assignments = "\n".join(f"- {name}使用“{project.groups[project.face_groups[face]].name}”。" for face, name in FACES.items())
    directories = "\n".join(f"- “{group['name']}”的底层、合并来源与原始图层位于 {group['directory']}。" for group in manifest["groups"].values())
    return f"""# {project.namespace} 的 {project.block_id} 连接纹理

单张纹理尺寸为 {project.size} × {project.size}，共导出 {count} 张纹理。
绘制方式为 {'详情' if project.mode == 'detail' else '精简'}，极简规则{'启用' if project.extreme else '关闭'}。
方块应用模式为 {APPLICATION_MODES[project.application_mode]}，包含 {len(project.groups)} 个纹理组。
各组连接图有 {missing} 张尚未标记完成。

## 六个面的纹理组

{assignments}

## 文件使用

- assets 目录可复制到 Forge 1.20.1 模组的 src/main/resources 下。
- 当前方块的 textures/atlas.png 按照其 manifest.json 的 textures 顺序，从左到右、从上到下排列。
- 各组目录下的 base.png 保存共享底层的合并效果，layers 保存各来源纹理的可见图层合并效果，stacks 保存每个原始图层。
- manifest.json 的 groups 保存各组共享底层设置与图层名称、显隐、不透明度及文件路径，顺序由下到上。
- assets 中的 textures/block/{project.block_id}/ 保存最终 PNG，models/block/{project.block_id}/ 保存对应模型。
- preview.html 内嵌 three.js 和全部 PNG，可直接离线打开并手动放置方块。
- 动画纹理附带同名 .png.mcmeta，需和 PNG 一起使用。textures/atlas.png 显示各张纹理的首帧。
- manifest.json 记录原始连接、绘制来源、顺时针旋转角度、图集坐标规则和 256 种邻域的查找表。

{directories}

## Forge 动态连接

主方块模型使用 {project.namespace}\u003aconnected 加载器。把 forge-integration 中的 Java 文件加入模组，
操作方法见其 README.md。它按每个方块面的局部方向分别选择纹理，并使用同种方块作为连接条件。
JSON 与模型加载器共同提供游戏内的动态连接。模组需要正常注册方块与物品。
接入源码按模组 ID 生成独立 Java 包名，多个模组可各自使用自己的加载器。
单张模型均继承 minecraft\u003ablock/cube_all，可独立引用。
主模型按每个面的分组分别选择连接纹理，物品模型使用六个面的无连接纹理组成的静态模型。
主模型的 spatial_blocking 按组记录三维连接阻挡。启用时，加载器排除对应面被同种方块盖住的邻块，
一级邻块被盖住时也中断相邻角位。接入时同步更新包内的 ConnectedTextureModels.java。

## 方向与命名

N、E、S、W 对应纹理图中的上、右、下、左。NE、SE、SW、NW 对应四个角。
命名采用 {{id}}_1{{一级方向}}_2{{二级方向}}，多个方向由下划线连接，无连接写 none。
存在多个纹理组时，id 后加入组的稳定编号，例如 {{id}}_group_2_1S_W_2SW.png。
二级字段依据连接图中的邻居位置命名。启用极简规则时，忽略角位仍保留在导出名称中，方便映射。
精简模式保持共享底层方向，并旋转合并后的连接图层。

## 表格规则

八象详情工作表读取到 165 张图。白色表示无连接，四象图中的黑色角位参与图示，四象计算忽略角位。
未直接列出的物理邻域按随包查找表映射。两条相邻一级连接仅在四个角都存在时保留远端角位。
"""
