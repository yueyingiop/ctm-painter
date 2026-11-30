"""Texture-group editing and six-face assignments."""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGridLayout,
    QInputDialog, QVBoxLayout, QWidget,
)

from .dialogs import button, label
from .project import APPLICATION_MODES, FACES, GroupState, Project


class GroupPanel(QWidget):
    about_to_edit = Signal()
    changed = Signal(object)
    selected = Signal(str)

    def __init__(self, project: Project, parent=None):
        super().__init__(parent)
        self.project = project
        self._refreshing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.groups = QComboBox()
        self.groups.currentIndexChanged.connect(self.select)
        layout.addWidget(self.groups)
        actions = QGridLayout()
        for i, (text, callback) in enumerate((("新建组", self.create), ("复制组", self.duplicate),
                                               ("重命名", self.rename), ("删除组", self.delete))):
            control = button(text, callback)
            actions.addWidget(control, i // 2, i % 2)
            if text == "删除组":
                self.delete_button = control
        layout.addLayout(actions)
        self.spatial_blocking = QCheckBox("三维连接阻挡（当前纹理组）")
        self.spatial_blocking.setToolTip(
            "连接检测会排除对应面被同种方块遮住的邻块。\n"
            "一级邻块的面被挡住时，与它相邻的二级角连接也会失效。\n"
            "沿当前面的朝外方向检查，适用于六个面、四象与八象连接。")
        self.spatial_blocking.toggled.connect(self.change_spatial_blocking)
        layout.addWidget(self.spatial_blocking)
        self.mode = QComboBox()
        for value, name in APPLICATION_MODES.items():
            self.mode.addItem(name, value)
        self.mode.currentIndexChanged.connect(self.change_mode)
        layout.addWidget(self.mode)
        form = QFormLayout()
        self.face_combos = {}
        self.face_labels = {}
        for face, name in FACES.items():
            caption = label(name)
            combo = QComboBox()
            combo.currentIndexChanged.connect(lambda index, f=face: self.assign(f))
            self.face_combos[face] = combo
            self.face_labels[face] = caption
            form.addRow(caption, combo)
        layout.addLayout(form)
        self.usage = label("", "Muted")
        self.usage.setWordWrap(True)
        layout.addWidget(self.usage)
        self.refresh()

    def refresh(self):
        self._refreshing = True
        self.groups.clear()
        for group in self.project.groups.values():
            self.groups.addItem(group.name, group.uid)
        self.groups.setCurrentIndex(self.groups.findData(self.project.active_group))
        self.spatial_blocking.setChecked(self.project.current_group.spatial_blocking)
        self.mode.setCurrentIndex(self.mode.findData(self.project.application_mode))
        visible = {"up"} if self.project.application_mode == "uniform" else set(FACES)
        if self.project.application_mode == "top_sides":
            visible = {"up", "north"}
        for face, combo in self.face_combos.items():
            combo.clear()
            for group in self.project.groups.values():
                combo.addItem(group.name, group.uid)
            combo.setCurrentIndex(combo.findData(self.project.face_groups[face]))
            combo.setVisible(face in visible)
            self.face_labels[face].setVisible(face in visible)
            self.face_labels[face].setText(FACES[face])
        if self.project.application_mode == "uniform":
            self.face_labels["up"].setText("全部面")
        elif self.project.application_mode == "top_sides":
            self.face_labels["up"].setText("顶底")
            self.face_labels["north"].setText("侧面")
        used = [name for face, name in FACES.items() if self.project.face_groups[face] == self.project.active_group]
        self.usage.setText("应用于 " + "、".join(used) if used else "当前组可通过面分配用于方块")
        self.delete_button.setEnabled(len(self.project.groups) > 1)
        self._refreshing = False

    def select(self, *args):
        if not self._refreshing and self.groups.currentData():
            self.selected.emit(self.groups.currentData())

    def begin(self):
        self.about_to_edit.emit()
        return GroupState.capture(self.project)

    def change_mode(self, *args):
        if self._refreshing:
            return
        mode = self.mode.currentData()
        before = self.begin()
        self.project.set_application_mode(mode)
        self.changed.emit(before)

    def change_spatial_blocking(self, enabled: bool):
        if self._refreshing or self.project.current_group.spatial_blocking == enabled:
            return
        before = self.begin()
        self.project.current_group.spatial_blocking = enabled
        self.changed.emit(before)

    def assign(self, face: str):
        if self._refreshing:
            return
        group_id = self.face_combos[face].currentData()
        if not group_id or self.project.face_groups[face] == group_id:
            return
        before = self.begin()
        self.project.assign_group(face, group_id)
        self.changed.emit(before)

    def create(self, copy: bool = False):
        default = self.project.current_group.name + " 副本" if copy else "新纹理组"
        name, accepted = QInputDialog.getText(self, "复制纹理组" if copy else "新建纹理组", "纹理组名称", text=default)
        if not accepted or not name.strip():
            return
        before = self.begin()
        source = self.project.active_group if copy else None
        self.project.active_group = self.project.add_group(name, source)
        self.changed.emit(before)

    def duplicate(self):
        self.create(True)

    def rename(self):
        name, accepted = QInputDialog.getText(self, "重命名纹理组", "纹理组名称", text=self.project.current_group.name)
        if accepted and name.strip() and name.strip() != self.project.current_group.name:
            before = self.begin()
            self.project.current_group.name = name.strip()
            self.changed.emit(before)

    def delete(self):
        if len(self.project.groups) <= 1:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("删除纹理组")
        layout = QVBoxLayout(dialog)
        message = label(f"删除“{self.project.current_group.name}”及其中的绘画内容。选择该组所应用面的替换纹理组。")
        message.setWordWrap(True)
        layout.addWidget(message)
        replacement = QComboBox()
        for group in self.project.groups.values():
            if group.uid != self.project.active_group:
                replacement.addItem(f"{group.name} ({group.export_id})", group.uid)
        layout.addWidget(replacement)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.button(QDialogButtonBox.StandardButton.Ok).setText("删除并替换")
        actions.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            before = self.begin()
            self.project.delete_group(self.project.active_group, replacement.currentData())
            self.changed.emit(before)
