"""Saved projects, recent files and single-block thumbnails on the home page."""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice, QPointF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QFrame, QHBoxLayout, QListView, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from .canvas import qimage
from .dialogs import button, label
from .project import Project, atomic_write

PATH = Qt.ItemDataRole.UserRole


def project_path(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def block_thumbnail(project: Project) -> QPixmap:
    pixmap = QPixmap(160, 128)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    faces = (
        ("south", (26, 39), (54, 28), (0, 52), "#36514b", 30),
        ("east", (80, 67), (54, -28), (0, 52), "#314340", 57),
        ("up", (80, 11), (54, 28), (-54, 28), "#4c675d", 0),
    )
    for face, (x, y), (ux, uy), (vx, vy), edge, shade in faces:
        rgba = project.render_face(face, 0)
        outline = QPolygonF([QPointF(x, y), QPointF(x + ux, y + uy),
                             QPointF(x + ux + vx, y + uy + vy), QPointF(x + vx, y + vy)])
        if rgba.getchannel("A").getbbox() is None:
            painter.setPen(QPen(QColor(edge), 1))
            painter.setBrush(QColor("#26353c"))
            painter.drawPolygon(outline)
            continue
        if shade:
            alpha = rgba.getchannel("A")
            shadow = Image.new("RGBA", rgba.size, (0, 0, 0))
            shadow.putalpha(shade)
            rgba = Image.alpha_composite(rgba, shadow)
            rgba.putalpha(alpha)
        image = qimage(rgba)
        painter.save()
        painter.setTransform(QTransform(ux / image.width(), uy / image.width(),
                                         vx / image.height(), vy / image.height(), x, y))
        painter.drawImage(0, 0, image)
        painter.restore()
    painter.end()
    return pixmap


class ProjectCatalog:
    def __init__(self, path: Path):
        self.path = path
        self.entries = {}
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(values, list):
                self.entries = {project_path(Path(entry["path"])): entry for entry in values if isinstance(entry, dict)
                                and isinstance(entry.get("path"), str)}
        except FileNotFoundError:
            pass
        except (ValueError, OSError):
            logging.exception("Could not load saved project list")

    def remember(self, project: Project, recent: bool = True):
        if project.path is None:
            return
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        block_thumbnail(project).save(buffer, "PNG")
        canonical = project_path(project.path)
        entry = self.entries.get(canonical, {})
        self.entries[canonical] = {
            "path": str(project.path.resolve()), "id": project.namespace + ":" + project.block_id,
            "thumbnail": base64.b64encode(bytes(buffer.data())).decode("ascii"),
            "recent": time.time() if recent else entry.get("recent", 0),
        }

    def touch(self, path: Path):
        entry = self.entries.get(project_path(path))
        if entry:
            entry["recent"] = time.time()

    def save(self):
        try:
            atomic_write(self.path, json.dumps(list(self.entries.values()), ensure_ascii=False).encode("utf-8"))
        except OSError:
            logging.exception("Could not save project list")


class HomePage(QWidget):
    create_requested = Signal()
    resume_requested = Signal()
    add_requested = Signal()
    open_requested = Signal(object)
    edit_requested = Signal(object)
    preview_requested = Signal(object)
    export_requested = Signal(object)

    def __init__(self, catalog: ProjectCatalog):
        super().__init__()
        self.catalog = catalog
        layout = QHBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 20)
        layout.setSpacing(18)
        sidebar = QFrame()
        sidebar.setObjectName("Panel")
        sidebar.setFixedWidth(250)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 16, 14, 14)
        side.setSpacing(10)
        side.addWidget(label("项目", "Title"))
        side.addWidget(button("创建新项目", self.create_requested.emit, True))
        side.addWidget(button("添加已有项目…", self.add_requested.emit))
        self.resume_button = button("继续编辑", self.resume_requested.emit)
        self.resume_button.hide()
        side.addWidget(self.resume_button)
        side.addWidget(label("最近编辑", "Section"))
        self.recent = QListWidget()
        self.recent.setObjectName("RecentProjects")
        self.recent.itemClicked.connect(lambda item: self.open_requested.emit(Path(item.data(PATH))))
        side.addWidget(self.recent, 1)
        layout.addWidget(sidebar)
        main = QVBoxLayout()
        header = QHBoxLayout()
        header.addWidget(label("已保存的项目", "Title"), 1)
        self.preview_button = button("合并预览 HTML…", lambda: self.preview_requested.emit(self.selected_paths()))
        self.edit_button = button("一起编辑", lambda: self.edit_requested.emit(self.selected_paths()))
        self.export_button = button("一起导出…", lambda: self.export_requested.emit(self.selected_paths()))
        for control in (self.preview_button, self.edit_button, self.export_button):
            header.addWidget(control)
        main.addLayout(header)
        self.selection = label("", "Muted")
        main.addWidget(self.selection)
        self.gallery = QListWidget()
        self.gallery.setObjectName("ProjectGallery")
        self.gallery.setViewMode(QListView.ViewMode.IconMode)
        self.gallery.setMovement(QListView.Movement.Static)
        self.gallery.setResizeMode(QListView.ResizeMode.Adjust)
        self.gallery.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        self.gallery.setIconSize(QSize(136, 109))
        self.gallery.setGridSize(QSize(204, 176))
        self.gallery.setWordWrap(True)
        self.gallery.setSpacing(7)
        self.gallery.itemDoubleClicked.connect(lambda item: self.open_requested.emit(Path(item.data(PATH))))
        self.gallery.itemSelectionChanged.connect(self.refresh_selection)
        main.addWidget(self.gallery, 1)
        layout.addLayout(main, 1)
        self.reload()

    def selected_paths(self) -> list[Path]:
        return [Path(item.data(PATH)) for item in sorted(self.gallery.selectedItems(), key=self.gallery.row)]

    def reload(self):
        chosen = {str(path) for path in self.selected_paths()}
        self.gallery.clear()
        self.recent.clear()
        entries = sorted(self.catalog.entries.values(), key=lambda entry: entry.get("recent", 0), reverse=True)
        for entry in entries:
            path = Path(entry["path"])
            if not path.is_file():
                continue
            pixmap = QPixmap()
            try:
                pixmap.loadFromData(base64.b64decode(entry.get("thumbnail", "")), "PNG")
            except (ValueError, TypeError):
                pass
            item = QListWidgetItem(QIcon(pixmap), f"{path.stem}\n{entry.get('id', '')}")
            item.setData(PATH, str(path))
            item.setToolTip(str(path))
            self.gallery.addItem(item)
            item.setSelected(str(path) in chosen)
            if entry.get("recent") and self.recent.count() < 12:
                recent = QListWidgetItem(path.stem)
                recent.setData(PATH, str(path))
                recent.setToolTip(str(path))
                self.recent.addItem(recent)
        self.refresh_selection()

    def refresh_selection(self):
        count = len(self.gallery.selectedItems())
        self.edit_button.setEnabled(count > 0)
        self.preview_button.setEnabled(count > 0)
        self.export_button.setEnabled(count > 0)
        if self.gallery.count() == 0:
            self.selection.setText("保存一个项目或添加已有的 .ctmp 文件后，即可在这里预览方块。")
        else:
            self.selection.setText(f"已选 {count} 个项目 · 单击勾选或取消，双击打开")
