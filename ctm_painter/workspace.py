"""Collapsible tools, docking targets and persistent workspace preferences."""
from __future__ import annotations

import json
import logging

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QMenu, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from .project import atomic_write

AREA_NAMES = {"left": "左侧选项区", "right": "右侧连接图区", "bottom": "下方待办区"}


class SectionTitle(QLabel):
    dragged = Signal(QPoint)
    dropped = Signal(QPoint)
    cancelled = Signal()
    double_clicked = Signal()

    def __init__(self, title: str):
        super().__init__(title)
        self.setObjectName("Section")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("拖动标题可停靠到其他工作区，拖到画布或窗口外可浮动。双击可折叠。")
        self._press = None
        self._dragging = False
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            self._press = event.globalPosition().toPoint()
            self._dragging = False
            self.grabMouse()
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            dragged = self._dragging
            self._press = None
            self._dragging = False
            if QWidget.mouseGrabber() is self:
                self.releaseMouse()
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if dragged:
                self.dropped.emit(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event):
        if self._press is None:
            return
        point = event.globalPosition().toPoint()
        if self._dragging or (point - self._press).manhattanLength() >= QApplication.startDragDistance():
            self._dragging = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.dragged.emit(point)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.cancel_drag()
            self.double_clicked.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._dragging:
            self.cancel_drag()
        else:
            super().keyPressEvent(event)

    def cancel_drag(self):
        was_dragging = self._dragging
        self._press = None
        self._dragging = False
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if was_dragging:
            self.cancelled.emit()


class WorkspaceSection(QFrame):
    changed = Signal()
    move_requested = Signal(str, str)

    def __init__(self, key: str, title: str):
        super().__init__()
        self.key, self.title = key, title
        self.setObjectName("WorkspaceSection")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        header = QHBoxLayout()
        header.setSpacing(4)
        self.toggle = QToolButton()
        self.toggle.setObjectName("SectionToggle")
        self.toggle.setAccessibleName(f"折叠或展开{title}")
        self.toggle.setToolTip("折叠或展开")
        self.toggle.clicked.connect(self.toggle_content)
        header.addWidget(self.toggle)
        self.caption = SectionTitle(title)
        self.caption.double_clicked.connect(self.toggle_content)
        header.addWidget(self.caption, 1)
        self.location = QToolButton()
        self.location.setObjectName("SectionLocation")
        self.location.setText("...")
        self.location.setAccessibleName(f"移动{title}功能区")
        self.location.setToolTip("移动功能区")
        self.location.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.location)
        for area, name in AREA_NAMES.items():
            menu.addAction(name, lambda checked=False, target=area: self.move_requested.emit(self.key, target))
        menu.addSeparator()
        menu.addAction("浮动窗口", lambda: self.move_requested.emit(self.key, "floating"))
        self.location.setMenu(menu)
        header.addWidget(self.location)
        layout.addLayout(header)
        self.body = QWidget()
        self.content = QVBoxLayout(self.body)
        self.content.setContentsMargins(0, 0, 0, 6)
        self.content.setSpacing(8)
        layout.addWidget(self.body)
        self.set_collapsed(False)

    @property
    def collapsed(self):
        return self.body.isHidden()

    def toggle_content(self):
        self.set_collapsed(not self.collapsed)
        self.changed.emit()

    def set_collapsed(self, collapsed: bool):
        self.body.setVisible(not collapsed)
        self.toggle.setArrowType(Qt.ArrowType.RightArrow if collapsed else Qt.ArrowType.DownArrow)


class DockScroll(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sections = QWidget()
        self.sections.setObjectName("DockSections")
        self.layout_items = QVBoxLayout(self.sections)
        self.layout_items.setContentsMargins(10, 5, 10, 4)
        self.layout_items.setSpacing(3)
        self.layout_items.addStretch()
        self.setWidget(self.sections)

    def insert_section(self, section, position: QPoint | None):
        index = self.layout_items.count() - 1
        if position is not None:
            y = self.sections.mapFromGlobal(position).y()
            for i in range(index):
                if y < self.layout_items.itemAt(i).widget().geometry().center().y():
                    index = i
                    break
        self.layout_items.insertWidget(index, section)


class FloatingSection(QDialog):
    returned = Signal(str)

    def __init__(self, section: WorkspaceSection, parent):
        super().__init__(parent, Qt.WindowType.Tool)
        self.setWindowTitle(section.title)
        self.setModal(False)
        self.resize(285, min(500, max(100, section.sizeHint().height() + 18)))
        self.key = section.key
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        scroll = DockScroll()
        scroll.insert_section(section, None)
        layout.addWidget(scroll)

    def reject(self):
        self.returned.emit(self.key)

    def closeEvent(self, event):
        event.ignore()
        self.reject()


class Workspace:
    def __init__(self, window, path):
        self.window = window
        self.path = path
        self.sections = {}
        self.areas = {}
        self.locations = {}
        self.previous = {}
        self.floating = {}
        self.shown = dict.fromkeys(AREA_NAMES, True)
        self.sizes = {}
        self.drag_hint = QLabel("", window)
        self.drag_hint.setObjectName("WorkspaceDragHint")
        self.drag_hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.drag_hint.hide()
        self.restoring = False
        self.save_timer = QTimer(window)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(350)
        self.save_timer.timeout.connect(self.save)

    def add_section(self, key: str, title: str) -> WorkspaceSection:
        section = WorkspaceSection(key, title)
        section.caption.dragged.connect(self.show_drag_target)
        section.caption.dropped.connect(lambda point: self.drop(key, point))
        section.caption.cancelled.connect(self.drag_hint.hide)
        section.changed.connect(self.schedule_save)
        section.move_requested.connect(self.move)
        self.sections[key] = section
        return section

    def drag_target(self, point: QPoint):
        window = self.window
        targets = {"left": window.left_scroll, "right": window.right_workspace, "bottom": window.bottom_workspace}
        for area, widget in targets.items():
            if widget.isVisible() and widget.rect().contains(widget.mapFromGlobal(point)):
                return area
        if window.canvas.rect().contains(window.canvas.mapFromGlobal(point)) or not window.frameGeometry().contains(point):
            return "floating"
        return None

    def show_drag_target(self, point: QPoint):
        target = self.drag_target(point)
        self.drag_hint.setVisible(target is not None)
        if target is None:
            return
        self.drag_hint.setText(AREA_NAMES.get(target, "浮动窗口"))
        self.drag_hint.adjustSize()
        at = self.window.mapFromGlobal(point) + QPoint(15, 12)
        at.setX(max(0, min(at.x(), self.window.width() - self.drag_hint.width())))
        at.setY(max(0, min(at.y(), self.window.height() - self.drag_hint.height())))
        self.drag_hint.move(at)
        self.drag_hint.raise_()

    def drop(self, key: str, point: QPoint):
        self.drag_hint.hide()
        area = self.drag_target(point)
        if area:
            self.move(key, area, point)

    def move(self, key: str, area: str, position: QPoint | None = None):
        if key not in self.sections or area not in (*self.areas, "floating"):
            return
        self.window.canvas.finish_stroke()
        section = self.sections[key]
        current = self.locations.get(key, "left")
        if current == "floating":
            window = self.floating.pop(key)
            section.setParent(None)
            window.hide()
            window.deleteLater()
        else:
            self.areas[current].layout_items.removeWidget(section)
            self.previous[key] = current
        self.locations[key] = area
        if area == "floating":
            dialog = FloatingSection(section, self.window)
            dialog.returned.connect(lambda name: self.move(name, self.previous.get(name, "left")))
            if position is not None:
                screen = QApplication.screenAt(position) or self.window.screen()
                available = screen.availableGeometry()
                x = max(available.left(), min(position.x(), available.right() - dialog.width()))
                y = max(available.top(), min(position.y(), available.bottom() - dialog.height()))
                dialog.move(x, y)
            self.floating[key] = dialog
            dialog.show()
        else:
            self.areas[area].insert_section(section, position)
            if not self.restoring:
                self.shown[area] = True
        section.show()
        if not self.restoring:
            self.window.refresh_workspace()
            self.schedule_save()

    def schedule_save(self, *args):
        if not self.restoring:
            self.save_timer.start()

    def remember_sizes(self, *args):
        for key, splitter in self.window.workspace_splitters.items():
            sizes = splitter.sizes()
            if all(sizes):
                self.sizes[key] = sizes
        self.schedule_save()

    def save(self):
        if self.restoring:
            return
        window = self.window
        state = {
            "shown": self.shown,
            "grid": window.grid_check.isChecked(),
            "base_preview": window.show_base_check.isChecked(),
            "new_frame": window.layer_panel.new_frame.isChecked(),
            "splitters": self.sizes | {key: splitter.sizes() for key, splitter in window.workspace_splitters.items()
                                      if all(splitter.sizes())},
            "sections": {key: {"area": self.locations[key], "collapsed": section.collapsed,
                               "previous": self.previous.get(key, "left")}
                         for key, section in self.sections.items()},
        }
        for area, scroll in self.areas.items():
            state.setdefault("order", {})[area] = [scroll.layout_items.itemAt(i).widget().key
                                                  for i in range(scroll.layout_items.count() - 1)]
        for key, dialog in self.floating.items():
            state["sections"][key]["position"] = [dialog.x(), dialog.y()]
        try:
            atomic_write(self.path, json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8"))
        except OSError:
            logging.exception("Workspace could not be saved")

    def restore(self, defaults: bool = False):
        state = {}
        if not defaults and self.path.exists():
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(state, dict):
                    state = {}
            except (OSError, ValueError):
                logging.exception("Workspace could not be loaded")
        self.restoring = True
        try:
            shown = state.get("shown")
            shown = shown if isinstance(shown, dict) else {}
            self.shown = {area: bool(shown.get(area, True)) for area in AREA_NAMES}
            window = self.window
            known = state.get("sections")
            known = known if isinstance(known, dict) else {}
            arranged = state.get("order")
            arranged = arranged if isinstance(arranged, dict) else {}
            order = [key for values in arranged.values() if isinstance(values, list)
                     for key in values if isinstance(key, str) and key in self.sections]
            for key in dict.fromkeys([*order, *self.sections]):
                if key not in self.sections:
                    continue
                data = known.get(key)
                data = data if isinstance(data, dict) else {}
                area = data.get("area")
                self.move(key, area if isinstance(area, str) and area in (*self.areas, "floating") else "left")
                self.sections[key].set_collapsed(bool(data.get("collapsed", False)))
                previous = data.get("previous", "left")
                self.previous[key] = previous if isinstance(previous, str) and previous in AREA_NAMES else "left"
                position = data.get("position")
                if key in self.floating and isinstance(position, list) and len(position) == 2 and all(
                        type(value) is int and -100_000 < value < 100_000 for value in position):
                    point = QPoint(*position)
                    if any(screen.availableGeometry().contains(point) for screen in QApplication.screens()):
                        self.floating[key].move(point)
            window.grid_check.setChecked(bool(state.get("grid", True)))
            window.show_base_check.setChecked(bool(state.get("base_preview", True)))
            window.layer_panel.new_frame.setChecked(bool(state.get("new_frame", False)))
            window.refresh_workspace()
            sizes = state.get("splitters")
            self.sizes = {key: value for key, value in sizes.items() if key in window.workspace_splitters
                          and isinstance(value, list) and len(value) == window.workspace_splitters[key].count()
                          and all(type(item) is int and 0 < item < 100_000 for item in value)} if isinstance(sizes, dict) else {}
            window.restore_workspace_sizes(self.sizes)
        finally:
            self.restoring = False
        if defaults:
            self.schedule_save()
