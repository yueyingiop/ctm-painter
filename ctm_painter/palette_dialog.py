"""Theme-folder browsing and editing for reusable color cards."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout,
    QHBoxLayout, QInputDialog, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .dialogs import button, label
from .palettes import PaletteLibrary, validate_colors


def card_icon(colors: list[str]) -> QIcon:
    image = QPixmap(240, 28)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    for i, color in enumerate(colors):
        left = round(i * 240 / len(colors))
        right = round((i + 1) * 240 / len(colors))
        painter.fillRect(left, 0, right - left, 28, QColor(color))
    painter.end()
    return QIcon(image)


class PaletteEditor(QDialog):
    def __init__(self, groups: list[dict], group_id: str, card: dict | None = None,
                 colors: list[str] | None = None, parent=None, *, library: PaletteLibrary | None = None):
        super().__init__(parent)
        self.library = library
        self.setWindowTitle("编辑色卡" if card else "创建色卡")
        self.setMinimumWidth(590)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.setSpacing(14)
        form = QFormLayout()
        self.name = QLineEdit(card["name"] if card else "")
        self.group = QComboBox()
        for group in groups:
            self.group.addItem(group["name"], group["id"])
        self.group.setCurrentIndex(max(0, self.group.findData(group_id)))
        form.addRow("名称", self.name)
        group_row = QHBoxLayout()
        group_row.addWidget(self.group, 1)
        if library is not None:
            self.new_group_button = button("新建色卡组…", self.create_group)
            group_row.addWidget(self.new_group_button)
        form.addRow("色卡组", group_row)
        layout.addLayout(form)
        layout.addWidget(label("按格子顺序保存，留空的位置跳过。点击色块可以选色。", "Muted"))
        self.color_edits = []
        self.color_buttons = []
        initial = card["colors"] if card else (colors or [])
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(210)
        scroll.setMaximumHeight(340)
        colors_widget = QWidget()
        self.color_grid = QGridLayout(colors_widget)
        scroll.setWidget(colors_widget)
        layout.addWidget(scroll)
        self.add_slots(initial + [""] * max(0, 16 - len(initial)))
        layout.addWidget(button("增加 8 个颜色格", lambda: self.add_slots([""] * 8)))
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.button(QDialogButtonBox.StandardButton.Save).setText("保存色卡")
        actions.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        actions.accepted.connect(self.accept)
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)

    def create_group(self):
        name, accepted = QInputDialog.getText(self, "新建色卡组", "主题名称")
        if not accepted or not name.strip():
            return
        group = self.library.save_group(name)
        self.group.addItem(name.strip(), group)
        self.group.setCurrentIndex(self.group.findData(group))

    def add_slots(self, colors: list[str]):
        for value in colors:
            index = len(self.color_edits)
            row = QHBoxLayout()
            swatch = QPushButton()
            swatch.setFixedSize(28, 30)
            swatch.clicked.connect(lambda checked=False, i=index: self.pick(i))
            edit = QLineEdit(value)
            edit.setPlaceholderText("#RRGGBB")
            edit.setMaxLength(7)
            edit.textChanged.connect(lambda text, i=index: self.refresh_color(i))
            row.addWidget(swatch)
            row.addWidget(edit)
            self.color_grid.addLayout(row, index // 4, index % 4)
            self.color_edits.append(edit)
            self.color_buttons.append(swatch)
            self.refresh_color(index)

    def refresh_color(self, index: int):
        color = self.color_edits[index].text().strip()
        valid = QColor(color).isValid() and len(color) == 7 and color.startswith("#")
        self.color_buttons[index].setStyleSheet(f"background: {color if valid else '#26343d'}; padding: 0;")

    def pick(self, index: int):
        color = QColorDialog.getColor(QColor(self.color_edits[index].text()), self, "选择色卡颜色")
        if color.isValid():
            self.color_edits[index].setText(color.name().upper())

    def values(self) -> tuple[str, str, list[str]]:
        return self.group.currentData(), self.name.text().strip(), validate_colors([e.text() for e in self.color_edits])

    def accept(self):
        try:
            group, name, colors = self.values()
            if not name:
                raise ValueError("请输入色卡名称")
            if not group:
                raise ValueError("请选择色卡组")
        except ValueError as error:
            QMessageBox.warning(self, "检查色卡", str(error))
            return
        super().accept()


class PaletteDialog(QDialog):
    colors_applied = Signal(object)
    color_selected = Signal(str)

    def __init__(self, library: PaletteLibrary, history: list[str], parent=None):
        super().__init__(parent)
        self.library = library
        self.history = history.copy()
        self.setWindowTitle("色卡与主题组")
        self.resize(850, 590)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 22, 22, 22)
        layout.addWidget(label("色卡", "Title"))
        content = QHBoxLayout()
        groups_layout = QVBoxLayout()
        self.group_list = QListWidget()
        self.group_list.setMaximumWidth(220)
        self.group_list.currentRowChanged.connect(self.reload_cards)
        groups_layout.addWidget(self.group_list, 1)
        groups_layout.addWidget(button("创建色卡组", self.new_group))
        row = QHBoxLayout()
        row.addWidget(button("重命名组", self.rename_group))
        row.addWidget(button("删除组", self.delete_group))
        groups_layout.addLayout(row)
        content.addLayout(groups_layout, 1)
        cards_layout = QVBoxLayout()
        self.card_list = QListWidget()
        self.card_list.setIconSize(QSize(240, 28))
        self.card_list.currentRowChanged.connect(self.refresh_selection)
        self.card_list.itemDoubleClicked.connect(lambda item: self.apply_card())
        cards_layout.addWidget(self.card_list, 1)
        self.swatches = QGridLayout()
        swatches_widget = QWidget()
        swatches_widget.setLayout(self.swatches)
        swatches_scroll = QScrollArea()
        swatches_scroll.setWidgetResizable(True)
        swatches_scroll.setFixedHeight(88)
        swatches_scroll.setWidget(swatches_widget)
        self.buttons = []
        for i in range(16):
            swatch = QPushButton()
            swatch.setFixedHeight(27)
            swatch.clicked.connect(lambda checked=False, index=i: self.pick_swatch(index))
            self.swatches.addWidget(swatch, i // 8, i % 8)
            self.buttons.append(swatch)
        cards_layout.addWidget(swatches_scroll)
        actions = QHBoxLayout()
        actions.addWidget(button("创建色卡", self.new_card))
        actions.addWidget(button("编辑色卡", self.edit_card))
        actions.addWidget(button("删除色卡", self.delete_card))
        cards_layout.addLayout(actions)
        cards_layout.addWidget(button("将当前历史颜色存为色卡", lambda: self.new_card(self.history)))
        content.addLayout(cards_layout, 3)
        layout.addLayout(content, 1)
        footer = QHBoxLayout()
        footer.addWidget(label("点击色块用于画笔，双击色卡载入项目历史颜色。", "Muted"), 1)
        self.apply_button = button("载入历史颜色", self.apply_card, True)
        footer.addWidget(self.apply_button)
        footer.addWidget(button("关闭", self.accept))
        layout.addLayout(footer)
        self.reload_groups()

    def reload_groups(self, selected: str | None = None):
        selected = selected or self.current_group()
        self.group_list.blockSignals(True)
        self.group_list.clear()
        groups = self.library.groups()
        for group in groups:
            item = QListWidgetItem(group["name"])
            item.setData(Qt.ItemDataRole.UserRole, group["id"])
            self.group_list.addItem(item)
        index = next((i for i, group in enumerate(groups) if group["id"] == selected), 0)
        self.group_list.setCurrentRow(index)
        self.group_list.blockSignals(False)
        self.reload_cards()

    def current_group(self) -> str | None:
        item = self.group_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def reload_cards(self, *args):
        self.card_list.blockSignals(True)
        self.card_list.clear()
        self.cards = self.library.cards(self.current_group())
        for card in self.cards:
            item = QListWidgetItem(card_icon(card["colors"]), card["name"])
            item.setSizeHint(QSize(360, 46))
            self.card_list.addItem(item)
        self.card_list.setCurrentRow(0)
        self.card_list.blockSignals(False)
        self.refresh_selection()

    def current_card(self) -> dict | None:
        index = self.card_list.currentRow()
        return self.cards[index] if 0 <= index < len(self.cards) else None

    def refresh_selection(self, *args):
        card = self.current_card()
        colors = card["colors"] if card else []
        while len(self.buttons) < len(colors):
            index = len(self.buttons)
            swatch = QPushButton()
            swatch.setFixedHeight(27)
            swatch.clicked.connect(lambda checked=False, i=index: self.pick_swatch(i))
            self.swatches.addWidget(swatch, index // 8, index % 8)
            self.buttons.append(swatch)
        for i, swatch in enumerate(self.buttons):
            swatch.setVisible(i < len(colors))
            if i < len(colors):
                swatch.setStyleSheet(f"background: {colors[i]}; padding: 0;")
                swatch.setToolTip(colors[i])
        self.apply_button.setEnabled(card is not None)
        self.apply_button.setText("载入前 16 色" if len(colors) > 16 else "载入历史颜色")

    def pick_swatch(self, index: int):
        card = self.current_card()
        if card and index < len(card["colors"]):
            color = card["colors"][index]
            self.color_selected.emit(color)
            self.history = ([color] + [c for c in self.history if c != color])[:16]

    def apply_card(self):
        card = self.current_card()
        if card:
            self.colors_applied.emit(card["colors"].copy())
            self.history = card["colors"][:16]

    def new_group(self):
        name, accepted = QInputDialog.getText(self, "创建色卡组", "主题名称")
        if accepted and name.strip():
            self.reload_groups(self.library.save_group(name))

    def rename_group(self):
        group = self.current_group()
        if not group:
            return
        name, accepted = QInputDialog.getText(self, "重命名色卡组", "主题名称", text=self.group_list.currentItem().text())
        if accepted and name.strip():
            self.library.save_group(name, group)
            self.reload_groups(group)

    def delete_group(self):
        group = self.current_group()
        if group and QMessageBox.question(self, "删除色卡组", "删除此色卡组及其中的全部色卡？") == QMessageBox.StandardButton.Yes:
            self.library.delete_group(group)
            self.reload_groups()

    def new_card(self, colors=None):
        self.edit(None, colors if isinstance(colors, list) else None)

    def edit_card(self):
        card = self.current_card()
        if card:
            self.edit(card)

    def edit(self, card: dict | None, colors=None):
        dialog = PaletteEditor(self.library.groups(), self.current_group(), card, colors, self, library=self.library)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            group, name, values = dialog.values()
            card_id = self.library.save_card(group, name, values, card["id"] if card else None)
            self.reload_groups(group)
            self.card_list.setCurrentRow(next(i for i, item in enumerate(self.cards) if item["id"] == card_id))
        else:
            self.reload_groups(self.current_group())

    def delete_card(self):
        card = self.current_card()
        if card and QMessageBox.question(self, "删除色卡", f"删除色卡“{card['name']}”？") == QMessageBox.StandardButton.Yes:
            self.library.delete_card(card["id"])
            self.reload_cards()
