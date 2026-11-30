"""Project setup, atlas and neighborhood preview, and texture templates."""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QRectF, QSize, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from .canvas import checker, copy_image_to_clipboard, qimage
from .exporter import validate_identifiers
from .project import APPLICATION_MODES, FACES, Project, SIZES, atomic_write
from .rules import CREATE_GRID_SIZE, CREATE_SLOTS, ConnectionRules, MODE_NAMES, OFFSETS, describe_mask, texture_name
from .templates import TemplateLibrary, TextureTemplate


def label(text: str, name: str = "") -> QLabel:
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    return widget


def button(text: str, callback=None, primary: bool = False) -> QPushButton:
    widget = QPushButton(text)
    if callback:
        widget.clicked.connect(callback)
    if primary:
        widget.setObjectName("Primary")
    return widget


def diagram_pixmap(mask: int, kind: str, extreme: bool, size: int = 54) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(QColor("#19232b"))
    painter = QPainter(pixmap)
    cell = size / 3
    painter.fillRect(QRectF(cell + 1, cell + 1, cell - 2, cell - 2), QColor("#e9c359"))
    for i, (dx, dy) in enumerate(OFFSETS):
        color = "#e4e7e5"
        if i >= 4 and kind == "four":
            color = "#080c10"
        elif mask & (1 << i):
            color = "#df7870" if i < 4 else "#71c695"
            if extreme and i >= 4:
                a, b = (i - 4), (i - 3) % 4
                if not (mask & (1 << a) and mask & (1 << b)):
                    color = "#6aade3"
        painter.fillRect(QRectF((dx + 1) * cell + 1, (dy + 1) * cell + 1, cell - 2, cell - 2), QColor(color))
    painter.end()
    return pixmap


class ProjectDialog(QDialog):
    def __init__(self, previous: Project | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("新建连接纹理")
        self.setMinimumWidth(450)
        previous = previous or Project()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 24, 26, 24)
        layout.setSpacing(16)
        layout.addWidget(label("新建连接纹理", "Title"))
        form = QFormLayout()
        form.setVerticalSpacing(14)
        self.kind = QComboBox()
        self.kind.addItem("四象连接 · 上下左右", "four")
        self.kind.addItem("八象连接 · 上下左右与四角", "eight")
        self.kind.setCurrentIndex(self.kind.findData(previous.kind))
        self.size = QComboBox()
        for size in SIZES:
            self.size.addItem(f"{size} × {size} px", size)
        self.size.setCurrentIndex(self.size.findData(previous.size))
        self.mode = QComboBox()
        self.mode.addItem("详情 · 每种连接独立绘制", "detail")
        self.mode.addItem("精简 · 旋转连接层", "simple")
        self.mode.addItem("机械动力 CTM · 8×8 排版", "create")
        self.mode.setCurrentIndex(self.mode.findData(previous.mode))
        self.shared_base = QCheckBox("使用共享底层，先绘制底层再绘制各张纹理")
        self.shared_base.setChecked(previous.detail_base)
        self.extreme = QCheckBox("采用极简规则，忽略蓝色角位")
        self.extreme.setChecked(previous.extreme)
        self.application = QComboBox()
        for value, name in APPLICATION_MODES.items():
            self.application.addItem(name, value)
        self.application.setCurrentIndex(self.application.findData(previous.application_mode))
        self.namespace = QLineEdit(previous.namespace)
        self.block_id = QLineEdit(previous.block_id)
        form.addRow("连接类型", self.kind)
        form.addRow("纹理大小", self.size)
        form.addRow("绘制模式", self.mode)
        form.addRow("方块应用模式", self.application)
        form.addRow("", self.shared_base)
        form.addRow("", self.extreme)
        form.addRow("模组 ID", self.namespace)
        form.addRow("方块 ID", self.block_id)
        layout.addLayout(form)
        self.summary = label("", "Accent")
        layout.addWidget(self.summary)
        notice = label("详情与机械动力 CTM 模式可分层绘制每张纹理。精简模式使用固定底层与可旋转连接层。开始绘制后锁定模式。", "Muted")
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("创建画布")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("Primary")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.extreme.toggled.connect(self.refresh)
        self.shared_base.toggled.connect(self.refresh)
        self.application.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        mode = self.mode.currentData()
        create = mode == "create"
        self.kind.setEnabled(not create)
        if create:
            with QSignalBlocker(self.kind):
                self.kind.setCurrentIndex(self.kind.findData("eight"))
        allowed = mode == "simple" and self.kind.currentData() == "eight"
        self.extreme.setEnabled(allowed)
        if not allowed:
            with QSignalBlocker(self.extreme):
                self.extreme.setChecked(False)
        rules = ConnectionRules(self.kind.currentData(), mode, self.extreme.isChecked())
        self.shared_base.setVisible(mode != "simple")
        prefix = "1 张共享底层 + " if mode == "simple" or self.shared_base.isChecked() else ""
        groups = {"uniform": 1, "top_sides": 2, "individual": 6}[self.application.currentData()]
        layout = "，按 8×8 格排列" if create else ""
        self.summary.setText(f"{groups} 个纹理组，每组 {prefix}{len(rules.patterns)} 张来源纹理{layout}")

    def accept(self):
        try:
            validate_identifiers(self.namespace.text().strip(), self.block_id.text().strip())
        except ValueError as error:
            QMessageBox.warning(self, "请检查 ID", str(error))
            return
        super().accept()

    def create_project(self) -> Project:
        return Project.create(self.size.currentData(), self.kind.currentData(), self.mode.currentData(),
                              self.extreme.isChecked(), self.namespace.text().strip(), self.block_id.text().strip(),
                              detail_base=self.shared_base.isChecked(),
                              application_mode=self.application.currentData())


class AtlasWidget(QWidget):
    chosen = Signal(int)

    def __init__(self, project: Project, parent=None, group_id: str | None = None, compact: bool = False):
        super().__init__(parent)
        self.compact = compact
        self.columns = CREATE_GRID_SIZE
        self.load(project, group_id)
        self.setMouseTracking(True)

    def load(self, project: Project, group_id: str | None = None):
        self.project = project
        self.group_id = group_id or project.active_group
        create = project.mode == "create"
        if self.compact:
            self.tile = 22
        elif create:
            self.tile = 44
        else:
            self.tile = max(40, min(80, project.size * 4))
        self.cell_width = self.tile + (4 if self.compact else 24)
        self.cell_height = self.tile + (4 if self.compact else (23 if create else 49))
        self.rows = CREATE_GRID_SIZE if create or self.compact else math.ceil(len(project.rules.outputs) / self.columns)
        patterns = () if self.compact and not create else project.rules.outputs
        self.slots = {CREATE_SLOTS[p.mask] if create else i: p for i, p in enumerate(patterns)}
        self.images = {}
        self.diagrams = {}
        for pattern in self.slots.values():
            image = project.render(pattern.mask, self.group_id)
            if self.compact and not image.getbbox():
                self.diagrams[pattern.mask] = diagram_pixmap(pattern.mask, project.kind, False, self.tile)
            else:
                self.images[pattern.mask] = qimage(image)
        self.setMinimumSize(self.columns * self.cell_width, self.rows * self.cell_height)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#1b252d"))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        create = self.project.mode == "create"
        margin_x, margin_y = (2, 2) if self.compact else (12, 3 if create else 10)
        for i in range(self.rows * self.columns):
            pattern = self.slots.get(i)
            if pattern is None and not create:
                continue
            column, row = i % self.columns, i // self.columns
            rect = QRectF(column * self.cell_width + margin_x, row * self.cell_height + margin_y,
                          self.tile, self.tile)
            if not event.rect().intersects(rect.toRect().adjusted(-2, -2, 2, 2 if self.compact else 40)):
                continue
            if pattern is None:
                painter.fillRect(rect, QColor("#111a21"))
                continue
            if pattern.mask in self.diagrams:
                painter.drawPixmap(rect.topLeft(), self.diagrams[pattern.mask])
            else:
                checker(painter, rect, 8)
                painter.drawImage(rect, self.images[pattern.mask])
            master, turns = self.project.rules.mapping[pattern.mask]
            group = self.project.groups[self.group_id]
            done = master in group.completed
            if self.compact:
                if str(master) == group.active:
                    painter.setPen(QPen(QColor("#e9c359"), 2))
                    painter.drawRect(rect)
                elif done:
                    painter.setPen(QColor("#8bd4aa"))
                    painter.drawRect(rect)
                continue
            painter.setPen(QColor("#8bd4aa" if done else "#a3b2bf"))
            caption = f"{row + 1} 行 {column + 1} 列" if create else f"{pattern.mask:03d}"
            painter.drawText(QRectF(rect.left() - 5, rect.bottom() + 3, self.cell_width - 12, 18),
                             Qt.AlignmentFlag.AlignHCenter, caption)
            if not create:
                painter.setPen(QColor("#899fac"))
                painter.drawText(QRectF(rect.left() - 5, rect.bottom() + 20, self.cell_width - 12, 18),
                                 Qt.AlignmentFlag.AlignHCenter, f"来源 {master} · {turns * 90}°")

    def index_at(self, position) -> int:
        column = int(position.x() // self.cell_width)
        row = int(position.y() // self.cell_height)
        if not (0 <= column < self.columns and 0 <= row < self.rows):
            return -1
        return row * self.columns + column

    def mouseMoveEvent(self, event):
        index = self.index_at(event.position())
        pattern = self.slots.get(index)
        if pattern is None:
            self.setToolTip("")
            return
        title = texture_name(self.project.texture_prefix(self.group_id), pattern.mask)
        if self.project.mode == "create":
            title = f"第 {index // self.columns + 1} 行，第 {index % self.columns + 1} 列"
        self.setToolTip(title + "\n" + describe_mask(pattern.mask))

    def mouseDoubleClickEvent(self, event):
        if not self.compact:
            self.choose_at(event)

    def mousePressEvent(self, event):
        if self.compact:
            self.choose_at(event)

    def choose_at(self, event):
        pattern = self.slots.get(self.index_at(event.position()))
        if pattern is not None and event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(self.project.rules.mapping[pattern.mask][0])


class TilePreview(QWidget):
    def __init__(self, project: Project, parent=None, group_id: str | None = None):
        super().__init__(parent)
        self.project = project
        self.group_id = group_id or project.active_group
        self.dimension = 9
        self.cells = {(x, y) for y in range(2, 7) for x in range(2, 7)} - {(4, 4), (2, 2)}
        self.images = {p.mask: qimage(project.render(p.mask, self.group_id)) for p in project.rules.outputs}
        self.setMinimumSize(480, 480)
        self._last = None
        self._draw_value = True

    @property
    def tile_size(self):
        return min(self.width(), self.height()) / self.dimension

    def mask(self, x, y):
        return sum(1 << i for i, (dx, dy) in enumerate(OFFSETS) if (x + dx, y + dy) in self.cells)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#172129"))
        tile = self.tile_size
        for y in range(self.dimension):
            for x in range(self.dimension):
                rect = QRectF(x * tile, y * tile, tile, tile)
                if (x, y) in self.cells:
                    checker(painter, rect, 8)
                    painter.drawImage(rect, self.images[self.project.rules.output_mask(self.mask(x, y))])
                else:
                    painter.setPen(QPen(QColor("#2c3d48"), 1))
                    painter.drawRect(rect)

    def mousePressEvent(self, event):
        cell = (int(event.position().x() // self.tile_size), int(event.position().y() // self.tile_size))
        self._draw_value = cell not in self.cells and event.button() != Qt.MouseButton.RightButton
        self._last = None
        self.update_cell(cell)

    def mouseMoveEvent(self, event):
        if event.buttons():
            self.update_cell((int(event.position().x() // self.tile_size), int(event.position().y() // self.tile_size)))

    def update_cell(self, cell):
        if cell == self._last or not (0 <= cell[0] < self.dimension and 0 <= cell[1] < self.dimension):
            return
        self._last = cell
        if self._draw_value:
            self.cells.add(cell)
        else:
            self.cells.discard(cell)
        self.update()


class PreviewDialog(QDialog):
    select_pattern = Signal(int)
    select_group = Signal(str)
    open_3d = Signal()

    def __init__(self, project: Project, parent=None):
        super().__init__(parent)
        self.setWindowTitle("预览导出效果")
        self.resize(1000, 780)
        self.project = project
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        title = MODE_NAMES[project.mode] + (" · 8×8 排版" if project.mode == "create" else "模式")
        layout.addWidget(label(title, "Title"))
        layout.addWidget(label(f"当前组绘制 {len(project.layers)} 张纹理，输出 {len(project.rules.outputs)} 张合成纹理。三维预览应用全部面的纹理组分配。", "Muted"))
        self.group_combo = QComboBox()
        for group in project.groups.values():
            self.group_combo.addItem(group.name, group.uid)
        self.group_combo.setCurrentIndex(self.group_combo.findData(project.active_group))
        layout.addWidget(self.group_combo)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.group_combo.currentIndexChanged.connect(self.reload_group)
        self.reload_group()
        bottom = QHBoxLayout()
        jump_hint = "双击连接格可跳转到对应画布" if project.mode == "create" else "双击导出纹理可跳转到对应纹理组的绘制来源"
        bottom.addWidget(label(jump_hint, "Muted"))
        bottom.addStretch()
        bottom.addWidget(button("打开三维预览", self.open_3d.emit))
        bottom.addWidget(button("关闭", self.accept))
        layout.addLayout(bottom)

    def reload_group(self, *args):
        while self.tabs.count():
            page = self.tabs.widget(0)
            self.tabs.removeTab(0)
            page.deleteLater()
        group_id = self.group_combo.currentData()
        atlas_scroll = QScrollArea()
        atlas = AtlasWidget(self.project, group_id=group_id)
        atlas.chosen.connect(self.choose)
        if self.project.mode == "create":
            atlas_scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        atlas_scroll.setWidget(atlas)
        self.tabs.addTab(atlas_scroll, "机械动力 8×8 图集" if self.project.mode == "create" else "全部导出纹理")
        tiled = QWidget()
        tiled_layout = QVBoxLayout(tiled)
        tiled_layout.addWidget(label("点击放置或移除，拖动可连续修改。右键拖动移除。", "Muted"))
        tiled_layout.addWidget(TilePreview(self.project, group_id=group_id), alignment=Qt.AlignmentFlag.AlignHCenter)
        self.tabs.addTab(tiled, "二维铺设")

    def choose(self, mask: int):
        self.select_group.emit(self.group_combo.currentData())
        self.select_pattern.emit(mask)
        self.accept()


class TemplateDialog(QDialog):
    apply_template = Signal(object, bool)

    def __init__(self, project: Project, library: TemplateLibrary, parent=None):
        super().__init__(parent)
        self.project = project
        self.library = library
        self.setWindowTitle("纹理模板")
        self.resize(750, 560)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(label("纹理模板", "Title"))
        layout.addWidget(label("复制到剪贴板可保留原尺寸。直接应用时按当前纹理尺寸进行最近邻缩放。", "Muted"))
        self.list = QListWidget()
        self.list.setIconSize(QSize(48, 48))
        self.list.currentRowChanged.connect(self.refresh_selection)
        layout.addWidget(self.list, 1)
        save_row = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("模板名称")
        self.source = QComboBox()
        self.source.addItem("保存当前层", "layer")
        self.source.addItem("保存合并效果", "merged")
        save_row.addWidget(self.name, 1)
        save_row.addWidget(self.source)
        save_row.addWidget(button("存为模板", self.save_current))
        layout.addLayout(save_row)
        files = QHBoxLayout()
        files.addWidget(button("导入模板 / PNG", self.import_template))
        self.export_button = button("导出所选模板", self.export_template)
        self.delete_button = button("删除所选模板", self.delete_template)
        files.addWidget(self.export_button)
        files.addWidget(self.delete_button)
        files.addStretch()
        layout.addLayout(files)
        bottom = QHBoxLayout()
        self.overlay = QCheckBox("叠加到当前层")
        bottom.addWidget(self.overlay)
        bottom.addStretch()
        self.clipboard_button = button("复制到剪贴板", self.copy_to_clipboard)
        bottom.addWidget(self.clipboard_button)
        self.apply_button = button("应用模板", self.apply, True)
        bottom.addWidget(self.apply_button)
        bottom.addWidget(button("关闭", self.accept))
        layout.addLayout(bottom)
        self.reload()

    def reload(self):
        self.list.clear()
        self.items = self.library.items()
        for template in self.items:
            preview = QPixmap.fromImage(qimage(template.image)).scaled(48, 48, Qt.AspectRatioMode.KeepAspectRatio,
                                                                      Qt.TransformationMode.FastTransformation)
            item = QListWidgetItem(QIcon(preview), f"{template.name}\n{template.image.width} × {template.image.height} px")
            self.list.addItem(item)
        if self.items:
            self.list.setCurrentRow(0)
        self.refresh_selection()

    def refresh_selection(self, *args):
        enabled = self.list.currentRow() >= 0
        for widget in (self.export_button, self.delete_button, self.apply_button, self.clipboard_button):
            widget.setEnabled(enabled)

    def current(self) -> TextureTemplate | None:
        index = self.list.currentRow()
        return self.items[index] if 0 <= index < len(self.items) else None

    def save_current(self):
        name = self.name.text().strip()
        if not name:
            QMessageBox.information(self, "模板名称", "请输入模板名称。")
            return
        image = self.project.active_image.copy()
        if self.source.currentData() == "merged":
            image = self.project.canvas_image()
        self.library.save(TextureTemplate(name, image, source=self.source.currentData()))
        self.name.clear()
        self.reload()

    def import_template(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入纹理模板", "", "纹理模板 (*.ctmtmpl *.png)")
        if not path:
            return
        try:
            self.library.save(TextureTemplate.load(Path(path)))
            self.reload()
        except Exception as error:
            QMessageBox.warning(self, "模板导入失败", str(error))

    def export_template(self):
        template = self.current()
        if template is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出模板", "texture.ctmtmpl", "纹理模板 (*.ctmtmpl)")
        if path:
            atomic_write(Path(path), template.to_bytes())

    def delete_template(self):
        template = self.current()
        if template is None:
            return
        choice = QMessageBox.question(self, "删除模板", f"删除模板“{template.name}”？")
        if choice == QMessageBox.StandardButton.Yes:
            self.library.remove(template)
            self.reload()

    def apply(self):
        template = self.current()
        if template is None:
            return
        image = template.image.resize((self.project.size, self.project.size), Image.Resampling.NEAREST)
        self.apply_template.emit(image, self.overlay.isChecked())
        self.accept()

    def copy_to_clipboard(self):
        template = self.current()
        if template is not None:
            copy_image_to_clipboard(template.image)
            self.accept()
