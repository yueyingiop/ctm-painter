"""Deferred image imports awaiting an explicit purpose."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QListWidgetItem, QMenu, QToolButton, QVBoxLayout, QWidget

from .canvas import qimage
from .dialogs import button, label
from .project import PendingImage


class PendingPanel(QWidget):
    use_requested = Signal(str, str)
    import_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        header = QHBoxLayout()
        header.addWidget(label("拖入图片后，在此选择用途。", "Muted"), 1)
        self.asset_menu = QToolButton()
        self.asset_menu.setText("存为…")
        self.asset_menu.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.asset_menu)
        menu.addAction("纹理模板…", lambda: self.use("template"))
        menu.addAction("提取颜色并创建色卡…", lambda: self.use("palette"))
        self.asset_menu.setMenu(menu)
        header.addWidget(self.asset_menu)
        header.addWidget(button("添加图片", self.import_requested.emit))
        layout.addLayout(header)
        self.list = QListWidget()
        self.list.setIconSize(QSize(44, 44))
        self.list.currentRowChanged.connect(self.refresh_actions)
        layout.addWidget(self.list, 1)
        self.actions = [self.asset_menu]
        row = QHBoxLayout()
        for text, role in (("作为图层", "layer"), ("作为底层", "base"), ("作为参考图", "reference"), ("移除", "remove")):
            action = button(text, lambda checked=False, r=role: self.use(r))
            row.addWidget(action)
            self.actions.append(action)
        layout.addLayout(row)

    def refresh(self, images: list[PendingImage], selected: str | None = None):
        current = self.list.currentItem()
        if selected is None and current:
            selected = current.data(Qt.ItemDataRole.UserRole)
        self.list.blockSignals(True)
        self.list.clear()
        for image in images:
            pixmap = QPixmap.fromImage(qimage(image.image)).scaled(44, 44, Qt.AspectRatioMode.KeepAspectRatio,
                                                                 Qt.TransformationMode.SmoothTransformation)
            item = QListWidgetItem(QIcon(pixmap), f"{image.name}  ·  {image.image.width} × {image.image.height} px")
            item.setData(Qt.ItemDataRole.UserRole, image.uid)
            self.list.addItem(item)
            if image.uid == selected:
                self.list.setCurrentItem(item)
        if self.list.currentRow() < 0 and images:
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        self.refresh_actions()

    def refresh_actions(self, *args):
        for action in self.actions:
            action.setEnabled(self.list.currentItem() is not None)

    def use(self, role: str):
        item = self.list.currentItem()
        if item:
            self.use_requested.emit(item.data(Qt.ItemDataRole.UserRole), role)
