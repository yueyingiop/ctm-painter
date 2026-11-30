"""Layered texture state, atomic project persistence, and reversible edits."""
from __future__ import annotations

import base64
import io
import json
import os
import re
import tempfile
import uuid
import zipfile
from collections.abc import MutableMapping
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from .rules import ConnectionRules

SIZES = (4, 8, 16, 32, 64, 128)
MAX_PROJECT_BYTES = 256 * 1024 * 1024
MAX_FRAME_TICKS = 2_147_483_647
FACES = {"up": "上面", "down": "下面", "north": "北面", "south": "南面", "east": "东面", "west": "西面"}
APPLICATION_MODES = {"uniform": "六面统一", "top_sides": "顶底与侧面", "individual": "六面独立"}


@dataclass
class TextureGroup:
    name: str
    export_id: str
    stacks: dict[str, list["PaintLayer"]]
    selected_layers: dict[str, str]
    active: str
    detail_base: bool = False
    base_done: bool = False
    completed: set[int] = field(default_factory=set)
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    spatial_blocking: bool = False

    def copy(self, name: str, export_id: str) -> "TextureGroup":
        return TextureGroup(name, export_id,
                            {key: [layer.copy() for layer in stack] for key, stack in self.stacks.items()},
                            self.selected_layers.copy(), self.active, self.detail_base, self.base_done,
                            self.completed.copy(), spatial_blocking=self.spatial_blocking)


def png_bytes(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def png_data_url(image: Image.Image) -> str:
    return "data:image/png;base64," + base64.b64encode(png_bytes(image)).decode("ascii")


def decode_image(data: bytes, size: int | None = None) -> Image.Image:
    with Image.open(io.BytesIO(data)) as image:
        if size is not None and image.size != (size, size):
            raise ValueError(f"图像尺寸应为 {size} × {size}")
        if image.width * image.height > 16_777_216:
            raise ValueError("图像过大，请使用不超过 4096 × 4096 的图片")
        return image.convert("RGBA")


def atomic_write(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".ctm-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@dataclass
class PaintLayer:
    name: str
    image: Image.Image
    visible: bool = True
    opacity: int = 100
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    animated: bool = False
    ticks: int = 1
    frame_order: int = 0

    def copy(self) -> "PaintLayer":
        return PaintLayer(self.name, self.image.copy(), self.visible, self.opacity, self.uid,
                          self.animated, self.ticks, self.frame_order)

    def metadata(self) -> dict:
        return {"id": self.uid, "name": self.name, "visible": self.visible, "opacity": self.opacity,
                "animated": self.animated, "ticks": self.ticks, "frame_order": self.frame_order}


@dataclass
class PendingImage:
    name: str
    image: Image.Image
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)


class FirstLayerImages(MutableMapping):
    """Preserve the version-one image API used by existing project builders."""
    def __init__(self, project: "Project"):
        self.project = project

    def __getitem__(self, mask: int) -> Image.Image:
        return self.project.stacks[str(mask)][0].image

    def __setitem__(self, mask: int, image: Image.Image):
        self.project.stacks[str(mask)][0].image = image.convert("RGBA").copy()

    def __delitem__(self, mask: int):
        raise ValueError("连接纹理由连接规则确定")

    def __iter__(self):
        return iter(pattern.mask for pattern in self.project.rules.patterns)

    def __len__(self):
        return len(self.project.rules.patterns)


class Project:
    def __init__(self, size: int = 16, kind: str = "eight", mode: str = "simple", extreme: bool = False,
                 namespace: str = "examplemod", block_id: str = "connected_block", started: bool = False,
                 base_done: bool = False, completed: set[int] | None = None, colors: list[str] | None = None,
                 active: str = "base", uid: str | None = None, detail_base: bool = False):
        self.size, self.mode, self.extreme = size, mode, extreme
        self.namespace, self.block_id = namespace, block_id
        self.started = started
        self.colors = list(colors or [])
        self.uid = uid or uuid.uuid4().hex
        if self.size not in SIZES:
            raise ValueError("纹理尺寸必须是 4、8、16、32、64 或 128")
        self.rules = ConnectionRules(kind, self.mode, self.extreme)
        self.kind = self.rules.kind
        self.groups: dict[str, TextureGroup] = {}
        self.active_group = self.add_group("默认纹理组", detail_base=detail_base)
        self.base_done = base_done
        self.completed = set(completed or [])
        self.active = active
        if not self.uses_base and self.active == "base":
            self.active = str(self.rules.patterns[0].mask)
        self.application_mode = "uniform"
        self.face_groups = {face: self.active_group for face in FACES}
        self.layers = FirstLayerImages(self)
        self.reference: Image.Image | None = None
        self.pending: list[PendingImage] = []
        self.revision = 0
        self.saved_revision = 0
        self.path: Path | None = None

    @classmethod
    def create(cls, size: int = 16, kind: str = "eight", mode: str = "simple", extreme: bool = False,
               namespace: str = "examplemod", block_id: str = "connected_block", *,
               detail_base: bool = False, application_mode: str = "uniform") -> "Project":
        project = cls(size, kind, mode, extreme, namespace, block_id, detail_base=detail_base)
        project.set_application_mode(application_mode)
        if application_mode == "top_sides":
            project.current_group.name = "顶底纹理"
            project.assign_group("north", project.add_group("侧面纹理"))
        elif application_mode == "individual":
            project.current_group.name = "上面纹理"
            for face, name in list(FACES.items())[1:]:
                project.assign_group(face, project.add_group(name + "纹理"))
        return project

    def add_group(self, name: str, source: str | None = None, detail_base: bool | None = None) -> str:
        name = name.strip()
        if not name:
            raise ValueError("请输入纹理组名称")
        used = {group.export_id for group in self.groups.values()}
        index = 1
        while f"group_{index}" in used:
            index += 1
        export_id = f"group_{index}"
        if source is not None:
            group = self.groups[source].copy(name, export_id)
        else:
            stacks = self.new_stacks()
            shared = bool(detail_base) if detail_base is not None else self.detail_base
            active = "base" if self.mode == "simple" or shared else str(self.rules.patterns[0].mask)
            group = TextureGroup(name, export_id, stacks, {key: stack[0].uid for key, stack in stacks.items()}, active, shared)
        self.groups[group.uid] = group
        return group.uid

    def new_stacks(self) -> dict[str, list[PaintLayer]]:
        stacks = {"base": [self.blank_layer("底层图层 1")]}
        for pattern in self.rules.patterns:
            stacks[str(pattern.mask)] = [self.blank_layer("图层 1")]
        return stacks

    @property
    def current_group(self) -> TextureGroup:
        return self.groups[self.active_group]

    @property
    def stacks(self):
        return self.current_group.stacks

    @property
    def selected_layers(self):
        return self.current_group.selected_layers

    @property
    def active(self):
        return self.current_group.active

    @active.setter
    def active(self, value):
        self.current_group.active = value

    @property
    def detail_base(self):
        return self.current_group.detail_base

    @detail_base.setter
    def detail_base(self, value):
        self.current_group.detail_base = value

    @property
    def base_done(self):
        return self.current_group.base_done

    @base_done.setter
    def base_done(self, value):
        self.current_group.base_done = value

    @property
    def completed(self):
        return self.current_group.completed

    @completed.setter
    def completed(self, value):
        self.current_group.completed = value

    def set_application_mode(self, mode: str):
        if mode not in APPLICATION_MODES:
            raise ValueError("未知方块应用模式")
        self.application_mode = mode
        if mode == "uniform":
            self.face_groups = dict.fromkeys(FACES, self.face_groups["up"])
        elif mode == "top_sides":
            top, side = self.face_groups["up"], self.face_groups["north"]
            self.face_groups = {face: top if face in ("up", "down") else side for face in FACES}

    def assign_group(self, face: str, group_id: str):
        if face not in FACES or group_id not in self.groups:
            raise ValueError("无效的面或纹理组")
        targets = [face]
        if self.application_mode == "uniform":
            targets = list(FACES)
        elif self.application_mode == "top_sides":
            targets = ["up", "down"] if face in ("up", "down") else ["north", "south", "east", "west"]
        for target in targets:
            self.face_groups[target] = group_id

    def delete_group(self, group_id: str, replacement: str):
        if group_id == replacement or replacement not in self.groups or len(self.groups) <= 1:
            raise ValueError("至少保留一个纹理组，并指定有效的替换组")
        del self.groups[group_id]
        self.face_groups = {face: replacement if group == group_id else group for face, group in self.face_groups.items()}
        if self.active_group == group_id:
            self.active_group = replacement

    def group_uses_base(self, group_id: str) -> bool:
        return self.mode == "simple" or self.groups[group_id].detail_base

    def texture_prefix(self, group_id: str) -> str:
        return self.block_id if len(self.groups) == 1 else self.block_id + "_" + self.groups[group_id].export_id

    def blank_copy(self, size: int, kind: str, mode: str, extreme: bool, detail_base: bool) -> "Project":
        project = Project(size, kind, mode, extreme, self.namespace, self.block_id, detail_base=detail_base)
        project.groups.clear()
        for old in self.groups.values():
            stacks = project.new_stacks()
            shared = detail_base if old.uid == self.active_group else old.detail_base
            active = "base" if mode == "simple" or shared else str(project.rules.patterns[0].mask)
            project.groups[old.uid] = TextureGroup(old.name, old.export_id, stacks,
                {key: stack[0].uid for key, stack in stacks.items()}, active, shared, uid=old.uid,
                spatial_blocking=old.spatial_blocking)
        project.active_group = self.active_group
        project.application_mode = self.application_mode
        project.face_groups = self.face_groups.copy()
        project.colors = self.colors.copy()
        project.reference = self.reference
        project.pending = self.pending.copy()
        return project

    def blank_layer(self, name: str) -> PaintLayer:
        return PaintLayer(name, Image.new("RGBA", (self.size, self.size)))

    @property
    def uses_base(self) -> bool:
        return self.mode == "simple" or self.detail_base

    @property
    def textures_available(self) -> bool:
        return not self.uses_base or self.base_done

    @property
    def base(self) -> Image.Image:
        return self.stacks["base"][0].image

    @base.setter
    def base(self, image: Image.Image):
        self.stacks["base"][0].image = image.convert("RGBA").copy()

    @property
    def dirty(self) -> bool:
        return self.revision != self.saved_revision

    @property
    def active_layer(self) -> PaintLayer:
        return self.find_layer(self.edit_key)[1]

    @property
    def active_image(self) -> Image.Image:
        return self.active_layer.image

    @property
    def edit_key(self) -> str:
        return self.active + "/" + self.selected_layers[self.active]

    def find_layer(self, key: str) -> tuple[str, PaintLayer]:
        texture, _, layer_id = key.partition("/")
        layer_id = layer_id or self.selected_layers[texture]
        layer = next((layer for layer in self.stacks[texture] if layer.uid == layer_id), None)
        if layer is None:
            raise ValueError("找不到所选图层")
        return texture, layer

    def set_image(self, key: str, image: Image.Image) -> None:
        if image.size != (self.size, self.size):
            raise ValueError("纹理尺寸与项目不一致")
        _, layer = self.find_layer(key)
        layer.image = image.convert("RGBA").copy()
        self.started = True
        self.revision += 1

    def frame_layers(self, key: str, group_id: str | None = None) -> list[PaintLayer]:
        group = self.groups[group_id or self.active_group]
        frames = [layer for layer in group.stacks[key] if layer.animated and layer.visible]
        ordered = sorted(enumerate(frames, 1), key=lambda item: item[1].frame_order or item[0])
        return [layer for _, layer in ordered]

    def composite(self, key: str, replacement: Image.Image | None = None, group_id: str | None = None, *,
                  frame: int = 0, show_selected_frame: bool = False) -> Image.Image:
        group = self.groups[group_id or self.active_group]
        result = Image.new("RGBA", (self.size, self.size))
        selected = group.selected_layers[key]
        frames = self.frame_layers(key, group.uid)
        active_frame = frames[frame].uid if frames else None
        if show_selected_frame and any(layer.uid == selected for layer in frames):
            active_frame = selected
        for layer in group.stacks[key]:
            if not layer.visible or layer.opacity == 0 or (layer.animated and layer.uid != active_frame):
                continue
            image = replacement if replacement is not None and layer.uid == selected else layer.image
            if layer.opacity != 100:
                image = image.copy()
                image.putalpha(image.getchannel("A").point([round(i * layer.opacity / 100) for i in range(256)]))
            result = Image.alpha_composite(result, image)
        return result

    def canvas_image(self, replacement: Image.Image | None = None, show_base: bool = True) -> Image.Image:
        image = self.composite(self.active, replacement, show_selected_frame=True)
        if self.active != "base" and self.uses_base and show_base:
            image = Image.alpha_composite(self.composite("base"), image)
        return image

    def render(self, mask: int, group_id: str | None = None, *,
               base_frame: int = 0, texture_frame: int = 0) -> Image.Image:
        group_id = group_id or self.active_group
        source, turns = self.rules.resolve(mask)
        image = self.composite(str(source), group_id=group_id, frame=texture_frame)
        if turns:
            image = image.rotate(-90 * turns, resample=Image.Resampling.NEAREST)
        if self.group_uses_base(group_id):
            base = self.composite("base", group_id=group_id, frame=base_frame)
            image = Image.alpha_composite(base, image)
        return image

    def render_face(self, face: str, mask: int) -> Image.Image:
        return self.render(mask, self.face_groups[face])

    def remember_color(self, color: str) -> None:
        color = color.upper()
        self.colors = [color] + [c for c in self.colors if c != color]
        del self.colors[16:]

    def metadata(self) -> dict:
        version = 3
        groups = []
        for group in self.groups.values():
            if group.spatial_blocking:
                version = 6
            for stack in group.stacks.values():
                for layer in stack:
                    if layer.frame_order:
                        version = max(version, 5)
                    elif layer.animated or layer.ticks != 1:
                        version = max(version, 4)
            groups.append({"id": group.uid, "name": group.name, "export_id": group.export_id,
                           "detail_base": group.detail_base, "base_done": group.base_done,
                           "spatial_blocking": group.spatial_blocking,
                           "completed": sorted(group.completed), "active": group.active,
                           "stacks": {key: [layer.metadata() for layer in stack] for key, stack in group.stacks.items()},
                           "selected_layers": group.selected_layers.copy()})
        return {"format": "ctm-painter", "version": version, "uid": self.uid,
                "size": self.size, "kind": self.kind, "mode": self.mode,
                "extreme": self.extreme, "namespace": self.namespace, "block_id": self.block_id,
                "detail_base": self.detail_base, "started": self.started, "base_done": self.base_done,
                "completed": sorted(self.completed), "colors": self.colors, "active": self.active,
                "stacks": {key: [layer.metadata() for layer in stack] for key, stack in self.stacks.items()},
                "selected_layers": self.selected_layers.copy(),
                "groups": groups, "active_group": self.active_group,
                "application_mode": self.application_mode, "face_groups": self.face_groups.copy(),
                "pending": [{"id": item.uid, "name": item.name} for item in self.pending]}

    def save(self, path: Path, autosave: bool = False) -> None:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            metadata = self.metadata()
            metadata["original_path"] = str(self.path) if self.path else None
            archive.writestr("project.json", json.dumps(metadata, ensure_ascii=False, indent=2))
            for group in self.groups.values():
                for key, stack in group.stacks.items():
                    for layer in stack:
                        archive.writestr(f"groups/{group.uid}/stacks/{key}/{layer.uid}.png", png_bytes(layer.image))
            for item in self.pending:
                archive.writestr(f"pending/{item.uid}.png", png_bytes(item.image))
            if self.reference is not None:
                archive.writestr("reference.png", png_bytes(self.reference))
            if sum(entry.file_size for entry in archive.infolist()) > MAX_PROJECT_BYTES:
                raise ValueError("项目图片总量超过 256 MB，请移除部分待办图片后保存")
        atomic_write(Path(path), output.getvalue())
        if not autosave:
            self.path = Path(path)
            self.saved_revision = self.revision

    @classmethod
    def load(cls, path: Path) -> "Project":
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if sum(e.file_size for e in entries) > MAX_PROJECT_BYTES:
                raise ValueError("项目文件超出安全读取大小")
            if len({e.filename for e in entries}) != len(entries):
                raise ValueError("项目含重复文件")
            metadata = json.loads(archive.read("project.json"))
            version = metadata.get("version")
            if metadata.get("format") != "ctm-painter" or version not in (1, 2, 3, 4, 5, 6):
                raise ValueError("不支持的项目格式或版本")
            project = cls(size=metadata["size"], kind=metadata["kind"], mode=metadata["mode"],
                          extreme=metadata.get("extreme", False), namespace=metadata["namespace"],
                          block_id=metadata["block_id"], detail_base=metadata.get("detail_base", version == 1))
            project.uid = metadata.get("uid", project.uid)
            if version == 1:
                project.base = decode_image(archive.read("base.png"), project.size)
                for mask in project.layers:
                    project.layers[mask] = decode_image(archive.read(f"layers/{mask}.png"), project.size)
            else:
                if version >= 3:
                    records = metadata["groups"]
                    if not records:
                        raise ValueError("项目至少需要一个纹理组")
                    project.groups.clear()
                    export_ids = set()
                    for record in records:
                        group_id = str(record["id"])
                        export_id = str(record["export_id"])
                        if not re.fullmatch(r"[0-9a-f]{32}", group_id) or group_id in project.groups:
                            raise ValueError("纹理组编号无效或重复")
                        if not re.fullmatch(r"group_[1-9][0-9]*", export_id) or export_id in export_ids:
                            raise ValueError("纹理组导出编号无效或重复")
                        export_ids.add(export_id)
                        group = TextureGroup(str(record["name"]), export_id, project.new_stacks(), {}, "base", uid=group_id)
                        project.groups[group_id] = group
                        project.read_group(archive, group, record, f"groups/{group_id}/")
                    project.active_group = metadata["active_group"]
                    if project.active_group not in project.groups:
                        raise ValueError("当前纹理组无效")
                    faces = metadata["face_groups"]
                    if set(faces) != set(FACES) or any(value not in project.groups for value in faces.values()):
                        raise ValueError("方块面分配无效")
                    project.face_groups = faces.copy()
                    project.set_application_mode(metadata["application_mode"])
                    if project.face_groups != faces:
                        raise ValueError("方块面分配与应用模式不一致")
                else:
                    project.read_group(archive, project.current_group, metadata)
                for data in metadata.get("pending", []):
                    pending_id = str(data["id"])
                    if len(pending_id) != 32 or any(c not in "0123456789abcdef" for c in pending_id):
                        raise ValueError("待办图片编号无效")
                    image = decode_image(archive.read(f"pending/{pending_id}.png"))
                    project.pending.append(PendingImage(str(data["name"]), image, pending_id))
                if len({item.uid for item in project.pending}) != len(project.pending):
                    raise ValueError("待办图片有重复编号")
            if "reference.png" in archive.namelist():
                project.reference = decode_image(archive.read("reference.png"))
            project.started = bool(metadata.get("started", True))
            if version == 1:
                project.base_done = bool(metadata.get("base_done", False))
                project.completed = set(metadata.get("completed", [])) & set(project.layers)
            project.colors = [str(c) for c in metadata.get("colors", [])][:16]
            active = str(metadata.get("active", project.active)) if version == 1 else project.active
            project.active = active if active in project.stacks else project.active
            if not project.textures_available:
                project.active = "base"
            elif not project.uses_base and project.active == "base":
                project.active = str(project.rules.patterns[0].mask)
            project.path = Path(path)
            return project

    def read_group(self, archive: zipfile.ZipFile, group: TextureGroup, metadata: dict, prefix: str = ""):
        for key in group.stacks:
            stack = []
            for data in metadata["stacks"][key]:
                layer_id = str(data["id"])
                if not re.fullmatch(r"[0-9a-f]{32}", layer_id):
                    raise ValueError("图层编号无效")
                opacity = data.get("opacity", 100)
                if type(opacity) is not int or not 0 <= opacity <= 100:
                    raise ValueError("图层不透明度无效")
                ticks = data.get("ticks", 1)
                if type(ticks) is not int or not 1 <= ticks <= MAX_FRAME_TICKS:
                    raise ValueError("动画帧时长无效")
                frame_order = data.get("frame_order", 0)
                if type(frame_order) is not int or not 0 <= frame_order <= MAX_FRAME_TICKS:
                    raise ValueError("动画帧序列无效")
                image = decode_image(archive.read(f"{prefix}stacks/{key}/{layer_id}.png"), self.size)
                stack.append(PaintLayer(str(data["name"]), image, bool(data.get("visible", True)), opacity, layer_id,
                                        bool(data.get("animated", False)), ticks, frame_order))
            if not stack or len({layer.uid for layer in stack}) != len(stack):
                raise ValueError("图层列表为空或有重复编号")
            group.stacks[key] = stack
            selected = metadata.get("selected_layers", {}).get(key)
            group.selected_layers[key] = selected if selected in {layer.uid for layer in stack} else stack[-1].uid
        group.detail_base = bool(metadata.get("detail_base", False))
        group.spatial_blocking = bool(metadata.get("spatial_blocking", False))
        group.base_done = bool(metadata.get("base_done", False))
        group.completed = set(metadata.get("completed", [])) & {p.mask for p in self.rules.patterns}
        group.active = str(metadata.get("active", "base"))
        if group.active not in group.stacks or (self.group_uses_base(group.uid) and not group.base_done):
            group.active = "base"
        if not self.group_uses_base(group.uid) and group.active == "base":
            group.active = str(self.rules.patterns[0].mask)


@dataclass
class ImageEdit:
    key: str
    before: Image.Image
    after: Image.Image
    completed_before: bool = False
    completed_after: bool = False
    group_id: str | None = None


@dataclass
class StackState:
    layers: list[PaintLayer]
    selected: str
    completed: bool
    detail_base: bool
    base_done: bool

    @classmethod
    def capture(cls, project: Project, key: str) -> "StackState":
        return cls([layer.copy() for layer in project.stacks[key]], project.selected_layers[key],
                   key != "base" and int(key) in project.completed, project.detail_base, project.base_done)


@dataclass
class StackEdit:
    key: str
    before: StackState
    after: StackState
    group_id: str | None = None


@dataclass
class GroupState:
    groups: dict[str, TextureGroup]
    names: dict[str, str]
    active_group: str
    application_mode: str
    face_groups: dict[str, str]
    spatial_blocking: dict[str, bool]

    @classmethod
    def capture(cls, project: Project) -> "GroupState":
        # Pixel and layer edits have their own history entries. Keep group objects
        # here so removing and restoring a group preserves those entry targets.
        return cls(project.groups.copy(), {key: group.name for key, group in project.groups.items()},
                   project.active_group, project.application_mode, project.face_groups.copy(),
                   {key: group.spatial_blocking for key, group in project.groups.items()})


@dataclass
class GroupEdit:
    before: GroupState
    after: GroupState


class History:
    def __init__(self, limit: int = 100):
        self.limit = limit
        self.undo_stack: list[ImageEdit | StackEdit | GroupEdit] = []
        self.redo_stack: list[ImageEdit | StackEdit | GroupEdit] = []

    def push(self, edit: ImageEdit | StackEdit | GroupEdit) -> bool:
        if isinstance(edit, ImageEdit) and edit.before.tobytes() == edit.after.tobytes() and edit.completed_before == edit.completed_after:
            return False
        self.undo_stack.append(edit)
        del self.undo_stack[:-self.limit]
        self.redo_stack.clear()
        return True

    def apply(self, project: Project, redo: bool = False) -> str | None:
        source = self.redo_stack if redo else self.undo_stack
        destination = self.undo_stack if redo else self.redo_stack
        if not source:
            return None
        edit = source.pop()
        if isinstance(edit, GroupEdit):
            state = edit.after if redo else edit.before
            project.groups = state.groups.copy()
            for group_id, name in state.names.items():
                project.groups[group_id].name = name
                project.groups[group_id].spatial_blocking = state.spatial_blocking[group_id]
            project.active_group = state.active_group
            project.application_mode = state.application_mode
            project.face_groups = state.face_groups.copy()
            project.revision += 1
            destination.append(edit)
            return project.active
        if edit.group_id is not None:
            project.active_group = edit.group_id
        key = edit.key.partition("/")[0]
        if isinstance(edit, StackEdit):
            state = edit.after if redo else edit.before
            project.stacks[key] = [layer.copy() for layer in state.layers]
            project.selected_layers[key] = state.selected
            project.detail_base = state.detail_base
            project.base_done = state.base_done
            done = state.completed
            project.started = True
            project.revision += 1
        else:
            project.set_image(edit.key, edit.after if redo else edit.before)
            _, layer = project.find_layer(edit.key)
            project.selected_layers[key] = layer.uid
            done = edit.completed_after if redo else edit.completed_before
        if key != "base":
            if done:
                project.completed.add(int(key))
            else:
                project.completed.discard(int(key))
        project.active = key
        if key == "base" and not project.uses_base:
            project.active = str(project.rules.patterns[0].mask)
        destination.append(edit)
        return project.active
