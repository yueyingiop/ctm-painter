"""Per-layer controls and reversible edits to selected layers."""
from __future__ import annotations

import uuid

from PIL import Image
from PySide6.QtCore import QItemSelectionModel, QSize, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QGridLayout, QHBoxLayout, QInputDialog,
    QListWidget, QListWidgetItem, QSizePolicy, QSpinBox, QStyleOptionViewItem, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from .canvas import qimage
from .dialogs import button, label
from .project import MAX_FRAME_TICKS, PaintLayer, Project, StackState

LAYER_ID = Qt.ItemDataRole.UserRole


class LayerListDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.text = ""
        option.features &= ~QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator


class LayerRow(QWidget):
    edited = Signal(str, str, object)

    def __init__(self, layer: PaintLayer):
        super().__init__()
        self.uid = layer.uid
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 6)
        layout.setSpacing(4)
        header = QHBoxLayout()
        header.setSpacing(5)
        self.visible_check = QCheckBox()
        self.visible_check.setToolTip("显示此图层")
        self.visible_check.toggled.connect(lambda value: self.edited.emit(self.uid, "visible", value))
        header.addWidget(self.visible_check)
        self.thumbnail = label("")
        self.thumbnail.setFixedSize(25, 25)
        self.thumbnail.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        header.addWidget(self.thumbnail)
        self.name = label("")
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        header.addWidget(self.name, 1)
        self.animated = QCheckBox("动态纹理")
        self.animated.toggled.connect(lambda value: self.edited.emit(self.uid, "animated", value))
        header.addWidget(self.animated)
        layout.addLayout(header)
        fields = QGridLayout()
        fields.setSpacing(4)
        self.opacity = self.spin(fields, 0, "不透明度", 0, 100, " %", "opacity")
        self.ticks = self.spin(fields, 1, "帧时长", 1, MAX_FRAME_TICKS, " tick", "ticks")
        self.ticks.setToolTip("此帧的游戏 tick 数。20 tick 约等于 1 秒。")
        self.frame_order = self.spin(fields, 2, "帧序列", 0, MAX_FRAME_TICKS, "", "frame_order")
        self.frame_order.setSpecialValueText("自动")
        self.order_caption = fields.itemAtPosition(0, 2).widget()
        self.frame_order.setToolTip("按序列号从小到大播放。自动按图层自下而上编号，数字相同也按此顺序。")
        layout.addLayout(fields)
        self.refresh(layer, False, False)

    def spin(self, layout, column, title, minimum, maximum, suffix, attribute):
        caption = label(title, "Muted")
        caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(caption, 0, column)
        spin = QSpinBox()
        spin.setAccessibleName(title)
        spin.setRange(minimum, maximum)
        spin.setSuffix(suffix)
        spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        spin.editingFinished.connect(lambda: self.edited.emit(self.uid, attribute, spin.value()))
        layout.addWidget(spin, 1, column)
        return spin

    def refresh(self, layer: PaintLayer, current: bool, selected: bool, sequence: int | None = None):
        self.name.setText(layer.name)
        self.setToolTip(layer.name)
        self.name.setStyleSheet("font-weight: 600;" if current else "")
        icon = QPixmap.fromImage(qimage(layer.image)).scaled(24, 24, Qt.AspectRatioMode.KeepAspectRatio,
                                                            Qt.TransformationMode.FastTransformation)
        self.thumbnail.setPixmap(icon)
        for control, value in ((self.visible_check, layer.visible), (self.animated, layer.animated)):
            with QSignalBlocker(control):
                control.setChecked(value)
        for control, value in ((self.opacity, layer.opacity), (self.ticks, layer.ticks),
                               (self.frame_order, layer.frame_order)):
            with QSignalBlocker(control):
                control.setValue(value)
        self.ticks.setEnabled(layer.animated or selected)
        self.frame_order.setEnabled(layer.animated or selected)
        self.order_caption.setText(f"帧序列 #{sequence}" if sequence is not None else "帧序列")


class LayerPanel(QWidget):
    about_to_edit = Signal()
    changed = Signal(str, object)
    selection_changed = Signal()

    def __init__(self, project: Project, parent=None):
        super().__init__(parent)
        self.project = project
        self._refreshing = False
        self._context = None
        self.rows: dict[str, LayerRow] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        self.selection_hint = label("", "Muted")
        self.selection_hint.setWordWrap(True)
        layout.addWidget(self.selection_hint)
        self.list = QListWidget()
        self.list.setItemDelegate(LayerListDelegate(self.list))
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self.select)
        self.list.itemSelectionChanged.connect(self.update_selection)
        self.list.itemChanged.connect(self.item_changed)
        self.list.itemDoubleClicked.connect(self.rename)
        layout.addWidget(self.list, 1)
        self.new_frame = QCheckBox("新建图层默认为帧")
        layout.addWidget(self.new_frame)
        actions = QHBoxLayout()
        actions.addWidget(button("新建", self.add))
        actions.addWidget(button("复制", self.duplicate))
        self.delete_button = button("删除", self.delete)
        actions.addWidget(self.delete_button)
        layout.addLayout(actions)
        order = QHBoxLayout()
        self.up = button("上移", lambda: self.move(1))
        self.down = button("下移", lambda: self.move(-1))
        order.addWidget(self.up)
        order.addWidget(self.down)
        layout.addLayout(order)
        self.refresh()

    def refresh(self):
        if self._refreshing:
            return
        self._refreshing = True
        try:
            context = (self.project, self.project.active_group, self.project.active)
            stack = self.project.stacks[self.project.active]
            ordered = [layer.uid for layer in reversed(stack)]
            active = self.project.active_layer.uid
            rebuild = context != self._context or ordered != list(self.rows)
            current = self.list.currentItem()
            old_active = current.data(LAYER_ID) if current else None
            selected = self.selected_ids() if context == self._context and active == old_active else {active}
            if rebuild:
                self._context = context
                self.list.clear()
                self.rows.clear()
                for layer in reversed(stack):
                    row = LayerRow(layer)
                    row.edited.connect(self.edit_property)
                    item = QListWidgetItem(layer.name)
                    item.setData(LAYER_ID, layer.uid)
                    item.setCheckState(Qt.CheckState.Checked if layer.visible else Qt.CheckState.Unchecked)
                    item.setSizeHint(QSize(1, row.sizeHint().height()))
                    self.list.addItem(item)
                    self.list.setItemWidget(item, row)
                    self.rows[layer.uid] = row
            sequence = {layer.uid: i for i, layer in enumerate(self.project.frame_layers(self.project.active), 1)}
            for i, layer in enumerate(reversed(stack)):
                item = self.list.item(i)
                item.setText(layer.name)
                item.setCheckState(Qt.CheckState.Checked if layer.visible else Qt.CheckState.Unchecked)
                if (rebuild or active != old_active) and layer.uid == active:
                    self.list.setCurrentItem(item, QItemSelectionModel.SelectionFlag.NoUpdate)
                    self.list.scrollToItem(item)
                if rebuild or active != old_active:
                    item.setSelected(layer.uid in selected)
                self.rows[layer.uid].refresh(layer, layer.uid == active, layer.uid in selected and len(selected) > 1,
                                             sequence.get(layer.uid))
            index = stack.index(self.project.active_layer)
            self.up.setEnabled(index < len(stack) - 1)
            self.down.setEnabled(index > 0)
            self.delete_button.setEnabled(len(stack) > 1)
        finally:
            self._refreshing = False
        self.update_selection()

    def selected_ids(self) -> set[str]:
        return {item.data(LAYER_ID) for item in self.list.selectedItems()}

    def update_selection(self):
        if self._refreshing:
            return
        selected = self.selected_ids()
        count = len(selected)
        self.selection_hint.setText(f"已选 {count} 层 · 修改属性会同时应用" if count > 1
                                    else "Ctrl、Shift 或拖过图层名称可多选")
        for layer in self.project.stacks[self.project.active]:
            row = self.rows[layer.uid]
            enabled = layer.animated or (count > 1 and layer.uid in selected)
            row.ticks.setEnabled(enabled)
            row.frame_order.setEnabled(enabled)

    def select(self, current, previous):
        if self._refreshing or current is None:
            return
        uid = current.data(LAYER_ID)
        if uid == self.project.active_layer.uid:
            return
        self.about_to_edit.emit()
        self.project.selected_layers[self.project.active] = uid
        self.project.revision += 1
        self.selection_changed.emit()

    def finish(self, key: str, before: StackState):
        if key != "base":
            self.project.completed.discard(int(key))
        self.changed.emit(key, before)

    def add(self, image: Image.Image | None = None, name: str | None = None):
        self.about_to_edit.emit()
        key = self.project.active
        before = StackState.capture(self.project, key)
        stack = self.project.stacks[key]
        name = name or f"图层 {len(stack) + 1}"
        layer = PaintLayer(name, image.copy()) if isinstance(image, Image.Image) else self.project.blank_layer(name)
        layer.animated = self.new_frame.isChecked()
        index = stack.index(self.project.active_layer)
        stack.insert(index + 1, layer)
        self.project.selected_layers[key] = layer.uid
        self.finish(key, before)

    def duplicate(self):
        self.about_to_edit.emit()
        layer = self.project.active_layer
        copy = layer.copy()
        copy.uid = uuid.uuid4().hex
        copy.name += " 副本"
        key = self.project.active
        before = StackState.capture(self.project, key)
        stack = self.project.stacks[key]
        stack.insert(stack.index(layer) + 1, copy)
        self.project.selected_layers[key] = copy.uid
        self.finish(key, before)

    def delete(self):
        self.about_to_edit.emit()
        key = self.project.active
        stack = self.project.stacks[key]
        if len(stack) <= 1:
            return
        before = StackState.capture(self.project, key)
        index = stack.index(self.project.active_layer)
        stack.pop(index)
        self.project.selected_layers[key] = stack[max(0, index - 1)].uid
        self.finish(key, before)

    def move(self, delta: int):
        self.about_to_edit.emit()
        key = self.project.active
        stack = self.project.stacks[key]
        index = stack.index(self.project.active_layer)
        target = index + delta
        if not 0 <= target < len(stack):
            return
        before = StackState.capture(self.project, key)
        stack[index], stack[target] = stack[target], stack[index]
        self.finish(key, before)

    def rename(self, item: QListWidgetItem):
        name, accepted = QInputDialog.getText(self, "重命名图层", "图层名称", text=item.text())
        if accepted and name.strip():
            item.setText(name.strip())

    def item_changed(self, item: QListWidgetItem):
        if self._refreshing:
            return
        uid = item.data(LAYER_ID)
        layer = self.project.find_layer(f"{self.project.active}/{uid}")[1]
        if item.text().strip() != layer.name:
            self.edit_property(uid, "name", item.text().strip() or layer.name)
        else:
            self.edit_property(uid, "visible", item.checkState() == Qt.CheckState.Checked)

    def edit_property(self, uid: str, attribute: str, value):
        if self._refreshing or uid not in self.rows:
            return
        key = self.project.active
        selected = self.selected_ids()
        targets = selected if uid in selected and attribute != "name" else {uid}
        edits = [layer for layer in self.project.stacks[key]
                 if layer.uid in targets and getattr(layer, attribute) != value]
        if not edits:
            return
        self.about_to_edit.emit()
        before = StackState.capture(self.project, key)
        for layer in edits:
            setattr(layer, attribute, value)
        self.finish(key, before)
