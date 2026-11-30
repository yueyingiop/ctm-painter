"""Windows desktop entry points and editor workflow."""
from __future__ import annotations

import logging
import json
import os
import sys
import tempfile
import time
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from PIL import Image
from PySide6.QtCore import QEvent, QRectF, QSize, QSignalBlocker, QStandardPaths, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QFontDatabase, QIcon, QKeySequence, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog,
    QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QProgressBar, QProgressDialog, QPushButton, QScrollArea, QSlider, QSpinBox,
    QSplitter, QStackedWidget, QTabBar, QTabWidget, QVBoxLayout, QWidget,
)

from . import __version__
from .animation import base_sprite, texture_sprite
from .canvas import PixelCanvas, checker, clipboard_image, copy_image_to_clipboard, qimage
from .dialogs import AtlasWidget, PreviewDialog, ProjectDialog, TemplateDialog, button, diagram_pixmap, label
from .exporter import (RENDER_TYPES, ExportBlock, combined_preview_html, create_sprite, export_bundle, export_projects,
                       preview_html, validate_export_blocks, validate_identifiers, write_sprite)
from .home import HomePage, ProjectCatalog, project_path
from .project import APPLICATION_MODES, GroupEdit, GroupState, History, ImageEdit, PaintLayer, PendingImage, Project, SIZES, StackEdit, StackState, atomic_write, decode_image
from .group_panel import GroupPanel
from .layer_panel import LayerPanel
from .palette_dialog import PaletteDialog, PaletteEditor, card_icon
from .palettes import MAX_EXTRACTED_COLORS, PaletteLibrary, dominant_colors, validate_colors
from .pending_panel import PendingPanel
from .rules import CREATE_GRID_SIZE, CREATE_SLOTS, GROUP_NAMES, describe_mask, texture_name
from .templates import TemplateLibrary, TextureTemplate
from .theme import STYLESHEET
from .workspace import AREA_NAMES, DockScroll, Workspace


class ExportWorker(QThread):
    progress = Signal(int, str)
    succeeded = Signal(object, str)
    failed = Signal(str)

    def __init__(self, blocks: list[ExportBlock], path: Path, parent=None):
        super().__init__(parent)
        self.blocks = blocks
        self.path = path

    def run(self):
        try:
            result = export_projects(self.blocks, self.path, self.progress.emit)
            self.succeeded.emit(result, str(self.path))
        except Exception as error:
            logging.exception("Export failed")
            self.failed.emit(str(error))


@dataclass
class Document:
    project: Project
    history: History = field(default_factory=History)
    recovery_id: str = field(default_factory=lambda: uuid4().hex)
    autosaved_revision: int = -1
    placeholder: bool = False


class MainWindow(QMainWindow):
    def __init__(self, data_directory: Path, initial: Path | None = None):
        super().__init__()
        self.data_directory = data_directory
        self.library = TemplateLibrary(data_directory / "templates")
        self.palette_library = PaletteLibrary(data_directory / "palettes.sqlite3")
        self.legacy_recovery = data_directory / "recovery.ctmp"
        self.documents: list[Document] = []
        self.active_document = -1
        self.catalog = ProjectCatalog(data_directory / "projects.json")
        self.project = Project()
        self.history = History()
        self.export_worker: ExportWorker | None = None
        self._building = True
        self._last_pattern = self.project.rules.patterns[0].mask
        self._reference_name = "参考图"
        self.workspace = Workspace(self, data_directory / "workspace.json")
        self.setWindowTitle("连接纹理绘制器")
        self.setMinimumSize(1040, 680)
        screen = QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else None
        width = min(1480, max(1040, available.width() - 40)) if available else 1480
        height = min(960, max(680, available.height() - 80)) if available else 960
        self.resize(width, height)
        self.build_menus()
        self.build_ui()
        self.setAcceptDrops(True)
        for target in (self.canvas, self.pending_panel.list.viewport(), self.pattern_list.viewport(), self.layer_panel.list.viewport()):
            target.setAcceptDrops(True)
            target.installEventFilter(self)
        self._building = False
        self.install_project(self.project, show_editor=False)
        self.documents[0].placeholder = True
        self.workspace.restore()
        self.show_home()
        self.autosave_timer = QTimer(self)
        self.autosave_timer.setInterval(45_000)
        self.autosave_timer.timeout.connect(self.autosave)
        self.autosave_timer.start()
        self.thumbnails_timer = QTimer(self)
        self.thumbnails_timer.setSingleShot(True)
        self.thumbnails_timer.setInterval(140)
        self.thumbnails_timer.timeout.connect(self.refresh_icons)
        if initial is not None:
            QTimer.singleShot(0, lambda: self.open_path(initial))
        if "--smoke-test" not in sys.argv and (self.legacy_recovery.exists() or any((data_directory / "recovery").glob("*.ctmp"))):
            QTimer.singleShot(150, self.offer_recovery)

    def action(self, menu, text, callback, shortcut=None) -> QAction:
        action = QAction(text, self)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(callback)
        menu.addAction(action)
        return action

    def build_menus(self):
        self.editor_actions = []
        file_menu = self.menuBar().addMenu("文件")
        self.action(file_menu, "返回主页", self.show_home)
        self.action(file_menu, "新建项目", self.new_project, "Ctrl+N")
        self.action(file_menu, "打开项目…", self.open_project, "Ctrl+O")
        self.action(file_menu, "切换到编辑器", self.show_editor)
        editor_start = len(file_menu.actions())
        self.action(file_menu, "保存项目", self.save_project, "Ctrl+S")
        self.action(file_menu, "保存全部项目", self.save_all_projects)
        self.action(file_menu, "项目另存为…", lambda: self.save_project(True), "Ctrl+Shift+S")
        self.action(file_menu, "关闭当前项目", lambda: self.close_document(self.active_document))
        file_menu.addSeparator()
        self.action(file_menu, "导入底层纹理…", self.import_base)
        self.action(file_menu, "导入参考图…", self.import_reference)
        self.action(file_menu, "导入当前层 PNG…", self.import_layer)
        self.action(file_menu, "添加图片到待办…", self.import_pending)
        self.action(file_menu, "导出当前效果 PNG…", self.export_current)
        self.create_png_action = self.action(file_menu, "导出当前组机械动力 CTM PNG…", self.export_create_png)
        file_menu.addSeparator()
        self.bundle_action = self.action(file_menu, "导出纹理、模型与三维预览…", self.export_project, "Ctrl+E")
        self.editor_actions.extend(file_menu.actions()[editor_start:])
        self.action(file_menu, "退出", self.close, "Alt+F4")
        edit_menu = self.menuBar().addMenu("编辑")
        self.undo_action = self.action(edit_menu, "撤回", self.undo, "Ctrl+Z")
        self.redo_action = self.action(edit_menu, "重做", self.redo, "Ctrl+Shift+Z")
        self.action(edit_menu, "重做", self.redo, "Ctrl+Y")
        edit_menu.addSeparator()
        self.action(edit_menu, "复制选区到待办与剪贴板", self.copy_selection, "Ctrl+C")
        self.action(edit_menu, "剪切选区到待办与剪贴板", lambda: self.copy_selection(cut=True), "Ctrl+X")
        self.action(edit_menu, "粘贴图片到当前图层", self.paste_selection, "Ctrl+V")
        edit_menu.addSeparator()
        self.action(edit_menu, "清空当前层", self.clear_layer, "Delete")
        self.action(edit_menu, "清空全部画布并解锁模式…", self.clear_canvas)
        view_menu = self.menuBar().addMenu("预览")
        self.action(view_menu, "预览导出效果", self.show_preview, "Ctrl+P")
        self.action(view_menu, "离线三维预览", self.show_3d)
        self.action(view_menu, "画布适应窗口", lambda: self.canvas.fit(), "Ctrl+0")
        workspace_menu = self.menuBar().addMenu("工作区")
        self.workspace_actions = {}
        for area, name in AREA_NAMES.items():
            action = self.action(workspace_menu, f"显示{name}", lambda checked, key=area: self.toggle_workspace(key, checked))
            action.setCheckable(True)
            action.setChecked(True)
            self.workspace_actions[area] = action
        workspace_menu.addSeparator()
        self.workspace_options = {}
        for key, title in (("grid", "显示像素网格"), ("base", "显示底层预览"), ("frame", "新建图层默认为帧")):
            action = self.action(workspace_menu, title, lambda checked, name=key: self.workspace_controls[name].setChecked(checked))
            action.setCheckable(True)
            self.workspace_options[key] = action
        workspace_menu.addSeparator()
        self.action(workspace_menu, "恢复默认工作区", lambda: self.workspace.restore(defaults=True))
        template_menu = self.menuBar().addMenu("模板")
        self.action(template_menu, "管理纹理模板…", self.show_templates, "Ctrl+T")
        self.action(template_menu, "色卡与主题组…", self.show_palettes)
        tools_menu = self.menuBar().addMenu("画笔")
        for title, tool, key in (("画笔", "brush", "B"), ("橡皮", "eraser", "E"),
                                 ("填充", "fill", "G"), ("取色", "picker", "I"), ("矩形选区", "selection", "M")):
            self.action(tools_menu, title, lambda checked=False, t=tool: self.select_tool(t), key)
        self.action(tools_menu, "前一连接图", lambda: self.navigate(-1), "[")
        self.action(tools_menu, "后一连接图", lambda: self.navigate(1), "]")
        self.editor_actions.extend(action for menu in (edit_menu, view_menu, workspace_menu, template_menu, tools_menu)
                                   for action in menu.actions() if not action.isSeparator())
        help_menu = self.menuBar().addMenu("帮助")
        self.action(help_menu, "使用说明", self.show_help, "F1")
        self.action(help_menu, "打开自动保存与模板目录", self.open_data_directory)
        self.action(help_menu, "关于", self.show_about)

    def build_ui(self):
        root = QWidget()
        self.editor_page = root
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(14)
        header = QHBoxLayout()
        title_column = QVBoxLayout()
        title_column.setSpacing(3)
        title_column.addWidget(label("连接纹理绘制器", "Title"))
        self.project_label = label("未命名项目", "Muted")
        title_column.addWidget(self.project_label)
        header.addLayout(title_column, 1)
        header.addWidget(button("主页", self.show_home))
        header.addWidget(button("打开", self.open_project))
        header.addWidget(button("保存项目", self.save_project))
        header.addWidget(button("预览效果", self.show_preview))
        header.addWidget(button("导出…", self.export_project, True))
        layout.addLayout(header)
        self.document_bar = QWidget()
        document_row = QHBoxLayout(self.document_bar)
        document_row.setContentsMargins(0, 0, 0, 0)
        self.document_tabs = QTabBar()
        self.document_tabs.setObjectName("DocumentTabs")
        self.document_tabs.setExpanding(False)
        self.document_tabs.setElideMode(Qt.TextElideMode.ElideMiddle)
        self.document_tabs.setTabsClosable(True)
        self.document_tabs.currentChanged.connect(self.switch_document)
        self.document_tabs.tabCloseRequested.connect(self.close_document)
        document_row.addWidget(self.document_tabs, 1)
        self.batch_controls = QWidget()
        batch_layout = QHBoxLayout(self.batch_controls)
        batch_layout.setContentsMargins(0, 0, 0, 0)
        batch_layout.addWidget(button("保存全部", self.save_all_projects))
        batch_layout.addWidget(button("联合预览…", lambda: self.preview_projects(self.open_projects())))
        batch_layout.addWidget(button("联合导出…", lambda: self.export_many(self.open_projects())))
        document_row.addWidget(self.batch_controls)
        layout.addWidget(self.document_bar)
        splitter = self.make_workspace_splitter(Qt.Orientation.Horizontal)
        self.left_scroll = self.make_dock_area("left")
        self.left_scroll.setMinimumWidth(228)
        self.build_left_panel()
        splitter.addWidget(self.left_scroll)
        splitter.addWidget(self.build_center())
        patterns = self.build_patterns()
        self.right_workspace = self.make_workspace_splitter(Qt.Orientation.Vertical)
        self.right_workspace.addWidget(patterns)
        self.right_workspace.addWidget(self.make_dock_area("right"))
        self.right_workspace.setStretchFactor(0, 1)
        self.right_workspace.setMinimumWidth(270)
        splitter.addWidget(self.right_workspace)
        splitter.setSizes([250, 860, 310])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        self.workspace_splitters = {"main": splitter, "canvas": self.canvas_splitter,
                                    "right": self.right_workspace, "bottom": self.bottom_workspace}
        self.workspace_controls = {"grid": self.grid_check, "base": self.show_base_check, "frame": self.layer_panel.new_frame}
        for key, control in self.workspace_controls.items():
            action = self.workspace_options[key]
            action.setChecked(control.isChecked())
            control.toggled.connect(action.setChecked)
            control.toggled.connect(self.workspace.schedule_save)
        layout.addWidget(splitter, 1)
        self.home_page = HomePage(self.catalog)
        self.home_page.create_requested.connect(self.new_project)
        self.home_page.resume_requested.connect(self.show_editor)
        self.home_page.add_requested.connect(self.add_to_catalog)
        self.home_page.open_requested.connect(self.open_path)
        self.home_page.edit_requested.connect(self.edit_projects)
        self.home_page.preview_requested.connect(self.preview_saved_projects)
        self.home_page.export_requested.connect(self.export_saved_projects)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.home_page)
        self.pages.addWidget(root)
        self.setCentralWidget(self.pages)
        self.statusBar().showMessage("先绘制底层，或导入底层 PNG")
        self.coordinate_label = label("", "Muted")
        self.statusBar().addPermanentWidget(self.coordinate_label)
        self.save_status = label("", "Muted")
        self.statusBar().addPermanentWidget(self.save_status)

    def make_workspace_splitter(self, orientation):
        splitter = QSplitter(orientation)
        splitter.setObjectName("WorkspaceDivider")
        splitter.setHandleWidth(7)
        splitter.setChildrenCollapsible(False)
        splitter.splitterMoved.connect(self.workspace.remember_sizes)
        return splitter

    def make_dock_area(self, area: str):
        scroll = DockScroll()
        self.workspace.areas[area] = scroll
        return scroll

    def toggle_workspace(self, area: str, checked: bool):
        self.workspace.remember_sizes()
        self.workspace.shown[area] = checked
        self.refresh_workspace()
        if checked:
            splitter = self.workspace_splitters["canvas" if area == "bottom" else "main"]
            saved = self.workspace.sizes.get("canvas" if area == "bottom" else "main")
            if saved:
                splitter.setSizes(saved)

    def refresh_workspace(self):
        shown = self.workspace.shown
        self.left_scroll.setVisible(shown["left"])
        self.right_workspace.setVisible(shown["right"])
        for area, action in self.workspace_actions.items():
            action.setChecked(shown[area])
        self.workspace.areas["right"].setVisible("right" in self.workspace.locations.values())
        self.refresh_reference()

    def restore_workspace_sizes(self, saved: dict):
        defaults = {"main": [250, 860, 310], "canvas": [640, 200], "right": [600, 230], "bottom": [510, 270]}
        for name, splitter in self.workspace_splitters.items():
            sizes = saved.get(name, defaults[name])
            splitter.setSizes(sizes)

    def panel(self):
        frame = QFrame()
        frame.setObjectName("Panel")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 12, 14, 14)
        layout.setSpacing(10)
        return frame, layout

    def build_left_panel(self):
        layout = self.workspace.add_section("project", "项目设置").content
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("四象连接", "four")
        self.kind_combo.addItem("八象连接", "eight")
        self.size_combo = QComboBox()
        for size in SIZES:
            self.size_combo.addItem(f"{size} × {size} px", size)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("详情 · 独立绘制", "detail")
        self.mode_combo.addItem("精简 · 旋转连接层", "simple")
        self.mode_combo.addItem("机械动力 CTM · 8×8 排版", "create")
        self.extreme_check = QCheckBox("采用极简规则")
        self.shared_base_check = QCheckBox("使用共享底层")
        for widget in (self.kind_combo, self.size_combo, self.mode_combo, self.shared_base_check, self.extreme_check):
            layout.addWidget(widget)
        self.lock_label = label("", "Muted")
        self.lock_label.setWordWrap(True)
        layout.addWidget(self.lock_label)
        layout.addWidget(button("清空画布 / 解锁", self.clear_canvas))
        self.kind_combo.currentIndexChanged.connect(self.settings_changed)
        self.size_combo.currentIndexChanged.connect(self.settings_changed)
        self.mode_combo.currentIndexChanged.connect(self.settings_changed)
        self.extreme_check.toggled.connect(self.settings_changed)
        self.shared_base_check.toggled.connect(self.settings_changed)
        layout = self.workspace.add_section("groups", "纹理组与方块应用").content
        self.group_panel = GroupPanel(self.project)
        self.group_panel.about_to_edit.connect(lambda: self.canvas.finish_stroke())
        self.group_panel.selected.connect(self.select_group)
        self.group_panel.changed.connect(self.commit_group_edit)
        layout.addWidget(self.group_panel)
        layout = self.workspace.add_section("brush", "画笔").content
        brush_layout = layout
        self.tool_buttons = {}
        self.tools_group = QButtonGroup(self)
        self.tools_group.setExclusive(True)
        tools = QGridLayout()
        for i, (text, tool) in enumerate((("画笔  B", "brush"), ("橡皮  E", "eraser"),
                                          ("填充  G", "fill"), ("取色  I", "picker"), ("矩形选区  M", "selection"))):
            widget = button(text, lambda checked=False, t=tool: self.select_tool(t))
            widget.setCheckable(True)
            self.tools_group.addButton(widget)
            self.tool_buttons[tool] = widget
            tools.addWidget(widget, i // 2, i % 2, 1, 2 if tool == "selection" else 1)
        self.tool_buttons["brush"].setChecked(True)
        layout.addLayout(tools)
        color_row = QHBoxLayout()
        self.color_button = button("", self.pick_color)
        self.color_button.setFixedSize(40, 34)
        self.color_edit = QLineEdit("#83CBA2")
        self.color_edit.setMaxLength(7)
        self.color_edit.editingFinished.connect(self.enter_color)
        color_row.addWidget(self.color_button)
        color_row.addWidget(self.color_edit)
        layout.addLayout(color_row)
        layout.addWidget(label("最近使用 · 最多 16 色", "Muted"))
        palette = QGridLayout()
        palette.setSpacing(5)
        self.color_buttons = []
        for i in range(16):
            widget = QPushButton()
            widget.setFixedSize(20, 20)
            widget.clicked.connect(lambda checked=False, index=i: self.use_history_color(index))
            palette.addWidget(widget, i // 8, i % 8)
            self.color_buttons.append(widget)
        layout.addLayout(palette)
        layout = self.workspace.add_section("palette", "色卡").content
        self.palette_group = QComboBox()
        self.palette_group.currentIndexChanged.connect(self.reload_palette_cards)
        layout.addWidget(self.palette_group)
        self.palette_card = QComboBox()
        self.palette_card.setIconSize(QSize(100, 16))
        self.palette_card.currentIndexChanged.connect(self.refresh_card_colors)
        layout.addWidget(self.palette_card)
        self.cards_grid = QGridLayout()
        self.cards_grid.setSpacing(5)
        self.card_color_buttons = []
        for i in range(16):
            widget = QPushButton()
            widget.setFixedSize(20, 20)
            widget.clicked.connect(lambda checked=False, index=i: self.use_card_color(index))
            self.cards_grid.addWidget(widget, i // 8, i % 8)
            self.card_color_buttons.append(widget)
        layout.addLayout(self.cards_grid)
        card_actions = QHBoxLayout()
        self.apply_card_button = button("载入历史", self.apply_selected_card)
        card_actions.addWidget(self.apply_card_button)
        card_actions.addWidget(button("管理色卡", self.show_palettes))
        layout.addLayout(card_actions)
        layout = brush_layout
        brush_row = QHBoxLayout()
        brush_row.addWidget(label("大小"))
        self.brush_spin = QSpinBox()
        self.brush_spin.setRange(1, 255)
        self.brush_spin.setSuffix(" px")
        brush_row.addWidget(self.brush_spin, 1)
        layout.addLayout(brush_row)
        self.brush_slider = QSlider(Qt.Orientation.Horizontal)
        self.brush_slider.setRange(1, 255)
        self.brush_slider.valueChanged.connect(self.brush_spin.setValue)
        self.brush_spin.valueChanged.connect(self.brush_slider.setValue)
        self.brush_spin.valueChanged.connect(self.brush_changed)
        layout.addWidget(self.brush_slider)
        opacity_row = QHBoxLayout()
        opacity_row.addWidget(label("透明度"))
        self.opacity_spin = QSpinBox()
        self.opacity_spin.setRange(0, 100)
        self.opacity_spin.setValue(100)
        self.opacity_spin.setSuffix(" %")
        opacity_row.addWidget(self.opacity_spin, 1)
        layout.addLayout(opacity_row)
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(0, 100)
        self.opacity_slider.setValue(100)
        self.opacity_slider.valueChanged.connect(self.opacity_spin.setValue)
        self.opacity_spin.valueChanged.connect(self.opacity_slider.setValue)
        self.opacity_spin.valueChanged.connect(self.opacity_changed)
        layout.addWidget(self.opacity_slider)
        undo_row = QHBoxLayout()
        self.undo_button = button("撤回", self.undo)
        self.redo_button = button("重做", self.redo)
        undo_row.addWidget(self.undo_button)
        undo_row.addWidget(self.redo_button)
        layout.addLayout(undo_row)
        layout = self.workspace.add_section("images", "图像与模板").content
        layout.addWidget(button("导入底层 PNG", self.import_base))
        layout.addWidget(button("导入参考图", self.import_reference))
        layout.addWidget(button("添加图片到待办", self.import_pending))
        layout.addWidget(button("纹理模板…", self.show_templates))
        self.reference_combo = QComboBox()
        self.reference_combo.addItem("参考图 · 旁侧显示", "side")
        self.reference_combo.addItem("参考图 · 叠加显示", "overlay")
        self.reference_combo.addItem("参考图 · 隐藏", "hidden")
        self.reference_combo.currentIndexChanged.connect(self.reference_mode_changed)
        layout.addWidget(self.reference_combo)
        self.reference_opacity = QSlider(Qt.Orientation.Horizontal)
        self.reference_opacity.setRange(0, 100)
        self.reference_opacity.setValue(30)
        self.reference_opacity.setToolTip("叠加参考图的显示透明度")
        self.reference_opacity.valueChanged.connect(self.reference_alpha_changed)
        layout.addWidget(self.reference_opacity)
        for key, section in self.workspace.sections.items():
            self.left_scroll.insert_section(section, None)
            self.workspace.locations[key] = "left"

    def build_center(self):
        center = self.make_workspace_splitter(Qt.Orientation.Vertical)
        center.setMinimumWidth(400)
        panel, canvas_layout = self.panel()
        top = QHBoxLayout()
        self.canvas_title = label("底层", "Accent")
        top.addWidget(self.canvas_title, 1)
        self.grid_check = QCheckBox("像素网格")
        self.grid_check.setChecked(True)
        self.grid_check.toggled.connect(lambda value: self.update_canvas_option("show_grid", value))
        top.addWidget(self.grid_check)
        self.zoom_label = label("", "Muted")
        top.addWidget(self.zoom_label)
        top.addWidget(button("适应", lambda: self.canvas.fit()))
        canvas_layout.addLayout(top)
        self.canvas = PixelCanvas(self.project)
        self.canvas.edited.connect(self.commit_edit)
        self.canvas.color_picked.connect(self.choose_color)
        self.canvas.position_changed.connect(lambda text: self.coordinate_label.setText(text))
        self.canvas.zoom_changed.connect(lambda percent: self.zoom_label.setText(f"{percent}%"))
        canvas_layout.addWidget(self.canvas, 1)
        layers = QHBoxLayout()
        self.base_button = button("底层", self.select_base)
        self.base_button.setCheckable(True)
        self.connection_button = button("连接层", self.select_connection)
        self.connection_button.setCheckable(True)
        self.show_base_check = QCheckBox("显示底层预览")
        self.show_base_check.setChecked(True)
        self.show_base_check.toggled.connect(lambda value: self.update_canvas_option("show_base", value))
        layers.addWidget(self.base_button)
        layers.addWidget(self.connection_button)
        layers.addWidget(self.show_base_check)
        layers.addStretch()
        layers.addWidget(button("清空当前层", self.clear_layer))
        canvas_layout.addLayout(layers)
        self.stage_button = button("完成底层，开始绘制连接层", self.complete_stage, True)
        canvas_layout.addWidget(self.stage_button)
        center.addWidget(panel)
        self.reference_panel, reference_layout = self.panel()
        reference_row = QHBoxLayout()
        self.reference_image = QLabel()
        self.reference_image.setFixedSize(130, 124)
        self.reference_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        reference_row.addWidget(self.reference_image)
        info = QVBoxLayout()
        self.reference_title = label("参考图", "Accent")
        self.reference_details = label("", "Muted")
        self.reference_details.setWordWrap(True)
        info.addWidget(self.reference_title)
        info.addWidget(self.reference_details)
        info.addStretch()
        remove = button("移除参考图", self.remove_reference)
        info.addWidget(remove, alignment=Qt.AlignmentFlag.AlignLeft)
        reference_row.addLayout(info, 1)
        reference_layout.addLayout(reference_row)
        self.image_tabs = QTabWidget()
        self.image_tabs.setMinimumHeight(178)
        self.pending_panel = PendingPanel()
        self.pending_panel.import_requested.connect(self.import_pending)
        self.pending_panel.use_requested.connect(self.use_pending)
        self.image_tabs.addTab(self.pending_panel, "待办图片")
        self.image_tabs.addTab(self.reference_panel, "参考图")
        self.bottom_workspace = self.make_workspace_splitter(Qt.Orientation.Horizontal)
        self.bottom_workspace.addWidget(self.image_tabs)
        bottom_tools = self.make_dock_area("bottom")
        bottom_tools.setMinimumWidth(220)
        self.bottom_workspace.addWidget(bottom_tools)
        self.bottom_workspace.setStretchFactor(0, 1)
        center.addWidget(self.bottom_workspace)
        center.setStretchFactor(0, 1)
        self.canvas_splitter = center
        return center

    def build_patterns(self):
        panel, layout = self.panel()
        layout.addWidget(label("连接图", "Section"))
        current = QHBoxLayout()
        self.diagram = QLabel()
        self.diagram.setFixedSize(66, 66)
        current.addWidget(self.diagram)
        current_info = QVBoxLayout()
        self.pattern_title = label("", "Accent")
        self.pattern_detail = label("", "Muted")
        self.pattern_detail.setWordWrap(True)
        current_info.addWidget(self.pattern_title)
        current_info.addWidget(self.pattern_detail)
        current.addLayout(current_info, 1)
        layout.addLayout(current)
        self.diagram_legend = label("", "Muted")
        self.diagram_legend.setWordWrap(True)
        layout.addWidget(self.diagram_legend)
        self.progress_label = label("", "Muted")
        layout.addWidget(self.progress_label)
        self.progress_bar = QProgressBar()
        layout.addWidget(self.progress_bar)
        self.texture_tabs = QTabWidget()
        self.texture_tabs.setObjectName("TextureTabs")
        textures = QWidget()
        textures_layout = QVBoxLayout(textures)
        textures_layout.setContentsMargins(0, 4, 0, 0)
        filter_row = QHBoxLayout()
        self.group_combo = QComboBox()
        self.group_combo.addItem("全部连接", -1)
        for i, name in enumerate(GROUP_NAMES):
            self.group_combo.addItem(name, i)
        self.group_combo.currentIndexChanged.connect(self.filter_patterns)
        filter_row.addWidget(self.group_combo)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("方向 / 编号")
        self.search_edit.textChanged.connect(self.filter_patterns)
        filter_row.addWidget(self.search_edit, 1)
        textures_layout.addLayout(filter_row)
        self.pattern_list = QListWidget()
        self.pattern_list.setIconSize(QSize(100, 44))
        self.pattern_list.setUniformItemSizes(True)
        self.pattern_list.currentItemChanged.connect(self.pattern_selected)
        textures_layout.addWidget(self.pattern_list, 1)
        navigation = QHBoxLayout()
        navigation.addWidget(button("← 上一张", lambda: self.navigate(-1)))
        navigation.addWidget(button("下一张 →", lambda: self.navigate(1)))
        textures_layout.addLayout(navigation)
        textures_layout.addWidget(button("为当前纹理添加图层", self.add_texture_layer))
        self.texture_tabs.addTab(textures, "纹理列表")
        self.layer_panel = LayerPanel(self.project)
        self.layer_panel.about_to_edit.connect(self.canvas.finish_stroke)
        self.layer_panel.changed.connect(self.commit_stack_edit)
        self.layer_panel.selection_changed.connect(self.refresh)
        self.texture_tabs.addTab(self.layer_panel, "当前图层")
        self.create_grid = AtlasWidget(self.project, compact=True)
        self.create_grid.chosen.connect(self.select_pattern)
        self.create_scroll = QScrollArea()
        self.create_scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.create_scroll.setWidget(self.create_grid)
        self.create_tab_index = self.texture_tabs.addTab(self.create_scroll, "CTM 排版")
        layout.addWidget(self.texture_tabs, 1)
        self.export_summary = label("", "Muted")
        self.export_summary.setWordWrap(True)
        layout.addWidget(self.export_summary)
        return panel

    def install_project(self, project: Project, *, show_editor: bool = True):
        if self.active_document == -1:
            self.documents.append(Document(project))
            self.active_document = len(self.documents) - 1
        else:
            document = self.documents[self.active_document]
            document.project = project
            document.history = History()
            document.autosaved_revision = -1
            document.placeholder = False
        self.bind_document()
        if show_editor:
            self.show_editor()

    def bind_document(self):
        self._building = True
        document = self.documents[self.active_document]
        project = document.project
        self.project = project
        self._reference_name = "项目参考图"
        self.history = document.history
        self._last_pattern = int(project.active) if project.active != "base" else project.rules.patterns[0].mask
        self.kind_combo.setCurrentIndex(self.kind_combo.findData(project.kind))
        self.size_combo.setCurrentIndex(self.size_combo.findData(project.size))
        self.mode_combo.setCurrentIndex(self.mode_combo.findData(project.mode))
        create = project.mode == "create"
        self.texture_tabs.setTabVisible(self.create_tab_index, create)
        if create:
            self.texture_tabs.setCurrentIndex(self.create_tab_index)
        self.create_png_action.setVisible(create)
        self.bundle_action.setText("导出机械动力 CTM 资源包…" if create else "导出纹理、模型与三维预览…")
        legend = ("<span style='color:#e9c359'>■</span> 中心  "
                  "<span style='color:#df7870'>■</span> 一级  "
                  "<span style='color:#71c695'>■</span> 二级")
        no_connection = "<span style='color:#e4e7e5'>■</span> 无连接"
        if create:
            legend += "  " + no_connection
        else:
            legend += ("<br><span style='color:#6aade3'>■</span> 忽略角位  " + no_connection +
                       "  <span style='color:#080c10'>■</span> 四象角位")
        self.diagram_legend.setText(legend)
        self.extreme_check.setChecked(project.extreme)
        self.shared_base_check.setChecked(project.detail_base)
        self.layer_panel.project = project
        self.group_panel.project = project
        self.pattern_list.clear()
        for i, pattern in enumerate(project.rules.patterns):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, pattern.mask)
            item.setSizeHint(QSize(210, 60))
            self.pattern_list.addItem(item)
        self.canvas.set_project(project)
        self._building = False
        self.refresh_icons()
        self.refresh()
        self.filter_patterns()
        if self.pattern_list.currentItem():
            self.pattern_list.scrollToItem(self.pattern_list.currentItem())
        self.refresh_reference()
        default_color = project.colors[0] if project.colors else "#83CBA2"
        self.canvas.color = default_color if QColor(default_color).isValid() else "#83CBA2"
        self.refresh_palette()
        self.reload_palette_groups()
        self.refresh_pending()
        self.sync_document_tabs()
        self.statusBar().showMessage("先绘制或导入共享底层" if not project.textures_available else "选择连接图绘制纹理，可拖入图片后选择用途")

    def settings_changed(self, *args):
        if self._building or self.project.started:
            return
        self.canvas.finish_stroke()
        kind = self.kind_combo.currentData()
        mode = self.mode_combo.currentData()
        extreme = self.extreme_check.isChecked() and kind == "eight" and mode == "simple"
        old = self.project
        project = old.blank_copy(self.size_combo.currentData(), kind, mode, extreme, self.shared_base_check.isChecked())
        project.path, project.uid = old.path, old.uid
        project.saved_revision = old.saved_revision
        project.revision = old.revision + 1
        self.install_project(project)

    def refresh(self):
        project = self.project
        if project.active != "base":
            self._last_pattern = int(project.active)
        self.group_panel.refresh()
        locked = project.started
        for widget in (self.kind_combo, self.size_combo, self.mode_combo):
            widget.setEnabled(not locked)
        create = project.mode == "create"
        self.kind_combo.setEnabled(not locked and not create)
        self.extreme_check.setEnabled(not locked and project.mode == "simple" and project.kind == "eight")
        self.extreme_check.setVisible(not create)
        self.shared_base_check.setVisible(project.mode != "simple")
        self.shared_base_check.setEnabled(not locked)
        self.shared_base_check.blockSignals(True)
        self.shared_base_check.setChecked(project.detail_base)
        self.shared_base_check.blockSignals(False)
        self.lock_label.setText("绘制模式已锁定，清空画布后可修改" if locked else "开始绘制后锁定绘制模式")
        name = project.path.name if project.path else "未命名项目"
        kind_label = "机械动力 CTM" if create else ("八象" if project.kind == "eight" else "四象")
        self.project_label.setText(f"{name}  ·  {project.size} × {project.size} px  ·  {kind_label}")
        self.setWindowTitle(f"{'* ' if project.dirty else ''}{name} — 连接纹理绘制器")
        is_base = project.active == "base"
        self.base_button.setVisible(project.uses_base)
        self.base_button.setChecked(is_base)
        self.connection_button.setText("连接层" if project.mode == "simple" else "纹理")
        self.connection_button.setChecked(not is_base)
        self.connection_button.setEnabled(project.textures_available)
        self.show_base_check.setVisible(project.uses_base)
        self.show_base_check.setEnabled(not is_base)
        self.stage_button.setText("完成底层，开始绘制纹理" if is_base else "完成当前纹理，前往下一张")
        self.pattern_list.setEnabled(project.textures_available)
        self.create_grid.setEnabled(project.textures_available)
        if create:
            self.create_grid.update()
        title = "共享底层" if is_base else f"纹理 {project.active}"
        selected = project.active_layer
        suffix = " · 已隐藏" if not selected.visible else ""
        self.canvas_title.setText(f"{project.current_group.name} · {title} · {selected.name}{suffix}")
        mask = self._last_pattern
        self.diagram.setPixmap(diagram_pixmap(mask, project.kind, project.extreme, 66))
        pattern_title = f"连接码 {mask}"
        if create:
            row, column = divmod(CREATE_SLOTS[mask], CREATE_GRID_SIZE)
            pattern_title = f"第 {row + 1} 行，第 {column + 1} 列"
        self.pattern_title.setText("底层绘制" if is_base else pattern_title)
        self.pattern_detail.setText("先完成底层，然后选择连接图" if is_base else describe_mask(mask))
        count = len(project.completed)
        total = len(project.layers)
        base_count = int(project.uses_base and project.base_done)
        stages = total + int(project.uses_base)
        self.progress_bar.setRange(0, stages)
        self.progress_bar.setValue(count + base_count)
        self.progress_bar.setFormat(f"{count + base_count} / {stages}")
        prefix = f"底层{'已完成' if project.base_done else '待完成'} · " if project.uses_base else ""
        self.progress_label.setText(f"当前组 · {prefix}纹理 {count}/{total}")
        self.export_summary.setText(f"{APPLICATION_MODES[project.application_mode]} · {len(project.groups)} 个纹理组\n导出 {len(project.groups) * len(project.rules.outputs)} 张纹理")
        if create:
            self.export_summary.setText(f"每组一张 {project.size * CREATE_GRID_SIZE} × {project.size * CREATE_GRID_SIZE} CTM PNG")
        for index in range(self.pattern_list.count()):
            item = self.pattern_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == mask and self.pattern_list.currentItem() != item:
                self.pattern_list.blockSignals(True)
                self.pattern_list.setCurrentItem(item)
                self.pattern_list.blockSignals(False)
                break
        can_undo = bool(self.history.undo_stack)
        can_redo = bool(self.history.redo_stack)
        self.undo_action.setEnabled(can_undo)
        self.redo_action.setEnabled(can_redo)
        self.undo_button.setEnabled(can_undo)
        self.redo_button.setEnabled(can_redo)
        self.layer_panel.refresh()
        self.canvas.invalidate()
        if self.active_document >= 0 and self.document_tabs.count() == len(self.documents):
            self.document_tabs.setTabText(self.active_document, self.document_title(project))

    def refresh_icons(self):
        if self.project.mode == "create":
            self.create_grid.load(self.project)
        for i in range(self.pattern_list.count()):
            item = self.pattern_list.item(i)
            mask = item.data(Qt.ItemDataRole.UserRole)
            pixmap = QPixmap(100, 44)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.drawPixmap(0, 0, diagram_pixmap(mask, self.project.kind, self.project.extreme, 42))
            rect = QRectF(54, 1, 42, 42)
            checker(painter, rect, 7)
            image = self.project.render(mask)
            painter.drawImage(rect, qimage(image))
            painter.end()
            item.setIcon(QIcon(pixmap))
            status = "已完成" if mask in self.project.completed else "待绘制"
            item.setText(f"{GROUP_NAMES[(mask & 15).bit_count()]}  ·  {mask}\n{status}")
            item.setToolTip(describe_mask(mask) + f"\n工作表中心 {self.project.rules.by_mask[mask].source_cell}")

    def filter_patterns(self, *args):
        group = self.group_combo.currentData()
        query = self.search_edit.text().strip().upper()
        for i in range(self.pattern_list.count()):
            item = self.pattern_list.item(i)
            mask = item.data(Qt.ItemDataRole.UserRole)
            text = f"{mask} {describe_mask(mask)} {GROUP_NAMES[(mask & 15).bit_count()]}".upper()
            item.setHidden((group != -1 and (mask & 15).bit_count() != group) or bool(query and query not in text))

    def pattern_selected(self, current, previous):
        if self._building or current is None or not self.project.textures_available:
            return
        self.canvas.finish_stroke()
        self._last_pattern = current.data(Qt.ItemDataRole.UserRole)
        self.project.active = str(self._last_pattern)
        self.refresh()

    def select_base(self):
        if not self.project.uses_base:
            return
        self.canvas.finish_stroke()
        self.project.active = "base"
        self.refresh()

    def select_connection(self):
        if not self.project.textures_available:
            return
        self.canvas.finish_stroke()
        self.project.active = str(self._last_pattern)
        self.refresh()

    def select_pattern(self, mask: int):
        if not self.project.textures_available:
            return
        self.canvas.finish_stroke()
        self._last_pattern = mask
        self.project.active = str(mask)
        self.search_edit.clear()
        self.group_combo.setCurrentIndex(0)
        self.refresh()
        if self.pattern_list.currentItem():
            self.pattern_list.scrollToItem(self.pattern_list.currentItem())

    def navigate(self, delta: int):
        if not self.project.textures_available:
            return
        visible = [self.pattern_list.item(i).data(Qt.ItemDataRole.UserRole)
                   for i in range(self.pattern_list.count()) if not self.pattern_list.item(i).isHidden()]
        if not visible:
            return
        index = visible.index(self._last_pattern) if self._last_pattern in visible else 0
        target = visible[(index + delta) % len(visible)]
        self.canvas.finish_stroke()
        self._last_pattern = target
        self.project.active = str(target)
        self.refresh()
        self.pattern_list.scrollToItem(self.pattern_list.currentItem())

    def complete_stage(self):
        self.canvas.finish_stroke()
        if self.project.active == "base":
            before = StackState.capture(self.project, "base")
            self.project.base_done = True
            self.commit_stack_edit("base", before)
            self.project.active = str(self._last_pattern)
            self.statusBar().showMessage("底层已完成。选择连接图继续绘制。", 6000)
        else:
            mask = int(self.project.active)
            before_done = mask in self.project.completed
            image = self.project.active_image.copy()
            self.history.push(ImageEdit(self.project.edit_key, image, image.copy(), before_done, True, self.project.active_group))
            self.project.completed.add(mask)
            self.project.started = True
            self.project.revision += 1
            masks = [p.mask for p in self.project.rules.patterns]
            index = masks.index(mask)
            upcoming = masks[index + 1:] + masks[:index]
            target = next((m for m in upcoming if m not in self.project.completed), mask)
            self._last_pattern = target
            self.project.active = str(target)
            if len(self.project.completed) == len(masks):
                self.statusBar().showMessage("全部连接图已标记完成，可以预览或导出。", 8000)
        self.refresh_icons()
        self.refresh()

    def commit_edit(self, key: str, before: Image.Image, after: Image.Image, *, remember_color: bool = True):
        texture = key.partition("/")[0]
        done = texture != "base" and int(texture) in self.project.completed
        if self.history.push(ImageEdit(key, before.copy(), after.copy(), done, False, self.project.active_group)):
            self.project.set_image(key, after)
            if texture != "base":
                self.project.completed.discard(int(texture))
            if remember_color:
                self.project.remember_color(self.canvas.color)
                self.refresh_palette()
            self.refresh()
            self.thumbnails_timer.start()

    def commit_stack_edit(self, key: str, before: StackState):
        self.history.push(StackEdit(key, before, StackState.capture(self.project, key), self.project.active_group))
        self.project.started = True
        self.project.revision += 1
        self.refresh_icons()
        self.refresh()

    def select_group(self, group_id: str):
        self.canvas.finish_stroke()
        if group_id == self.project.active_group:
            return
        self.project.active_group = group_id
        self.project.revision += 1
        self._last_pattern = int(self.project.active) if self.project.active != "base" else self.project.rules.patterns[0].mask
        self.refresh_icons()
        self.refresh()

    def commit_group_edit(self, before: GroupState):
        self.history.push(GroupEdit(before, GroupState.capture(self.project)))
        self.project.revision += 1
        self._last_pattern = int(self.project.active) if self.project.active != "base" else self.project.rules.patterns[0].mask
        self.refresh_icons()
        self.refresh()

    def add_texture_layer(self):
        self.layer_panel.add()
        self.texture_tabs.setCurrentIndex(1)

    def undo(self):
        self.canvas.finish_stroke()
        key = self.history.apply(self.project)
        if key is not None:
            if key != "base":
                self._last_pattern = int(key)
            self.refresh_icons()
            self.refresh()

    def redo(self):
        self.canvas.finish_stroke()
        key = self.history.apply(self.project, redo=True)
        if key is not None:
            if key != "base":
                self._last_pattern = int(key)
            self.refresh_icons()
            self.refresh()

    def clear_layer(self):
        self.canvas.finish_stroke()
        self.commit_edit(self.project.edit_key, self.project.active_image.copy(),
                         Image.new("RGBA", (self.project.size, self.project.size)))

    def clear_canvas(self):
        if not self.maybe_save():
            return
        old = self.project
        project = old.blank_copy(old.size, old.kind, old.mode, old.extreme, old.detail_base)
        project.path, project.uid = old.path, old.uid
        project.saved_revision, project.revision = old.saved_revision, old.revision + 1
        self.install_project(project)
        self.discard_recovery()
        self.statusBar().showMessage("画布已清空，绘制模式已解锁。", 5000)

    def select_tool(self, tool: str):
        if not hasattr(self, "canvas"):
            return
        self.canvas.finish_stroke()
        self.canvas.tool = tool
        self.tool_buttons[tool].setChecked(True)
        self.canvas.update()

    def copy_selection(self, *, cut: bool = False):
        self.canvas.finish_stroke()
        bounds = self.canvas.selection
        if bounds is None:
            self.statusBar().showMessage("用矩形选区框出当前图层要复制的区域。", 5000)
            return
        before = self.project.active_image
        image = before.crop(bounds)
        copy_image_to_clipboard(image)
        item = PendingImage(f"选区 · {self.project.active_layer.name}", image)
        self.project.pending.append(item)
        self.project.revision += 1
        if cut:
            after = before.copy()
            after.paste((0, 0, 0, 0), bounds)
            self.commit_edit(self.project.edit_key, before, after, remember_color=False)
        self.refresh_pending(item.uid)
        self.image_tabs.setCurrentIndex(0)
        self.refresh()
        self.statusBar().showMessage(f"已{'剪切' if cut else '复制'} {image.width} × {image.height} 像素到待办和剪贴板。", 5000)

    def paste_selection(self):
        self.canvas.finish_stroke()
        try:
            image = clipboard_image()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "无法读取剪贴板图片", str(error))
            return
        if image is None:
            self.statusBar().showMessage("剪贴板中没有图片。", 5000)
            return
        size = self.project.size
        bounds = self.canvas.selection
        x, y = bounds[:2] if bounds else (max(0, (size - image.width) // 2), max(0, (size - image.height) // 2))
        width, height = min(image.width, size - x), min(image.height, size - y)
        before = self.project.active_image
        after = before.copy()
        after.alpha_composite(image, (x, y), (0, 0, width, height))
        self.commit_edit(self.project.edit_key, before, after, remember_color=False)
        self.statusBar().showMessage(f"已在当前图层的 X {x}、Y {y} 叠加 {width} × {height} 像素。", 5000)

    def pick_color(self):
        color = QColorDialog.getColor(QColor(self.canvas.color), self, "选择画笔颜色")
        if color.isValid():
            self.choose_color(color.name().upper())

    def choose_color(self, value: str):
        self.canvas.finish_stroke()
        color = QColor(value)
        if not color.isValid():
            return
        self.canvas.color = color.name().upper()
        previous = self.project.colors.copy()
        self.project.remember_color(self.canvas.color)
        if previous != self.project.colors:
            self.project.revision += 1
        self.refresh_palette()
        self.refresh()

    def enter_color(self):
        value = self.color_edit.text().strip()
        if len(value.lstrip("#")) == 6 and QColor(value if value.startswith("#") else "#" + value).isValid():
            self.choose_color(value if value.startswith("#") else "#" + value)
        else:
            self.color_edit.setText(self.canvas.color)

    def refresh_palette(self):
        self.color_edit.setText(self.canvas.color)
        self.color_button.setStyleSheet(f"background: {self.canvas.color}; border: 2px solid #b8d0dc;")
        for index, widget in enumerate(self.color_buttons):
            color = self.project.colors[index] if index < len(self.project.colors) else None
            widget.setEnabled(color is not None and QColor(color).isValid())
            widget.setToolTip(color or "尚未使用")
            background = color if color and QColor(color).isValid() else "#26343d"
            widget.setStyleSheet(f"background: {background}; border: 1px solid #586d78; border-radius: 3px; padding: 0;")

    def use_history_color(self, index: int):
        if index < len(self.project.colors):
            self.choose_color(self.project.colors[index])

    def reload_palette_groups(self):
        selected = self.palette_group.currentData()
        self.palette_group.blockSignals(True)
        self.palette_group.clear()
        for group in self.palette_library.groups():
            self.palette_group.addItem(group["name"], group["id"])
        index = self.palette_group.findData(selected)
        self.palette_group.setCurrentIndex(max(0, index))
        self.palette_group.blockSignals(False)
        self.reload_palette_cards()

    def reload_palette_cards(self, *args):
        selected = self.palette_card.currentData()
        self.palette_card.blockSignals(True)
        self.palette_card.clear()
        self.quick_cards = self.palette_library.cards(self.palette_group.currentData())
        for card in self.quick_cards:
            self.palette_card.addItem(card_icon(card["colors"]), card["name"], card["id"])
        self.palette_card.setCurrentIndex(max(0, self.palette_card.findData(selected)))
        self.palette_card.blockSignals(False)
        self.refresh_card_colors()

    def selected_card(self):
        index = self.palette_card.currentIndex()
        return self.quick_cards[index] if 0 <= index < len(self.quick_cards) else None

    def refresh_card_colors(self, *args):
        card = self.selected_card()
        colors = card["colors"] if card else []
        while len(self.card_color_buttons) < len(colors):
            index = len(self.card_color_buttons)
            widget = QPushButton()
            widget.setFixedSize(20, 20)
            widget.clicked.connect(lambda checked=False, i=index: self.use_card_color(i))
            self.cards_grid.addWidget(widget, index // 8, index % 8)
            self.card_color_buttons.append(widget)
        for i, widget in enumerate(self.card_color_buttons):
            widget.setVisible(i < len(colors))
            if i < len(colors):
                widget.setStyleSheet(f"background: {colors[i]}; border: 1px solid #586d78; border-radius: 3px; padding: 0;")
                widget.setToolTip(colors[i])
        self.apply_card_button.setEnabled(card is not None)
        self.apply_card_button.setText("载入前 16 色" if len(colors) > 16 else "载入历史")

    def use_card_color(self, index: int):
        card = self.selected_card()
        if card and index < len(card["colors"]):
            self.choose_color(card["colors"][index])

    def apply_selected_card(self):
        card = self.selected_card()
        if card:
            self.apply_palette(card["colors"])

    def apply_palette(self, colors: list[str]):
        self.canvas.finish_stroke()
        self.project.colors = validate_colors(colors)[:16]
        self.canvas.color = self.project.colors[0]
        self.project.revision += 1
        self.refresh_palette()
        self.refresh()
        self.statusBar().showMessage(f"已按原顺序将 {len(self.project.colors)} 个颜色载入项目历史。", 5000)

    def show_palettes(self):
        self.canvas.finish_stroke()
        dialog = PaletteDialog(self.palette_library, self.project.colors, self)
        dialog.color_selected.connect(self.choose_color)
        dialog.colors_applied.connect(self.apply_palette)
        dialog.exec()
        self.reload_palette_groups()

    def brush_changed(self, size):
        if hasattr(self, "canvas"):
            self.canvas.finish_stroke()
            self.canvas.brush_size = size
            self.canvas.update()

    def opacity_changed(self, value):
        if hasattr(self, "canvas"):
            self.canvas.finish_stroke()
            self.canvas.opacity = value

    def update_canvas_option(self, key, value):
        if hasattr(self, "canvas"):
            setattr(self.canvas, key, value)
            self.canvas.invalidate()

    def read_import_image(self, title: str) -> Image.Image | None:
        path, _ = QFileDialog.getOpenFileName(self, title, "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*)")
        if not path:
            return None
        try:
            return self.fit_import_image(decode_image(Path(path).read_bytes()))
        except Exception as error:
            QMessageBox.warning(self, "图片读取失败", str(error))
            return None

    def import_base(self):
        self.canvas.finish_stroke()
        image = self.read_import_image("导入底层纹理")
        if image is None:
            return
        self.use_base_image(image)

    def use_base_image(self, image: Image.Image):
        self.canvas.finish_stroke()
        before = StackState.capture(self.project, "base")
        layer = PaintLayer("导入底层", image.copy())
        self.project.stacks["base"] = [layer]
        self.project.selected_layers["base"] = layer.uid
        self.project.detail_base = self.project.mode != "simple" or self.project.detail_base
        self.project.base_done = True
        self.project.active = str(self._last_pattern)
        self.commit_stack_edit("base", before)
        self.statusBar().showMessage("已导入当前组共享底层并应用到本组全部纹理，可继续绘制。", 6000)

    def import_layer(self):
        self.canvas.finish_stroke()
        image = self.read_import_image("导入当前层 PNG")
        if image is not None:
            self.commit_edit(self.project.edit_key, self.project.active_image.copy(), image)

    def import_reference(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入参考图", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*)")
        if not path:
            return
        try:
            image = decode_image(Path(path).read_bytes())
            self.use_reference_image(image, Path(path).name)
        except Exception as error:
            QMessageBox.warning(self, "参考图读取失败", str(error))

    def remove_reference(self):
        self.project.reference = None
        self.project.revision += 1
        self.refresh_reference()
        self.refresh()

    def use_reference_image(self, image: Image.Image, name: str):
        image = image.copy()
        image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
        self.project.reference = image
        self.project.revision += 1
        self._reference_name = name
        self.refresh_reference()
        self.image_tabs.setCurrentIndex(1)
        self.refresh()

    def fit_import_image(self, image: Image.Image) -> Image.Image | None:
        if image.size == (self.project.size, self.project.size):
            return image.copy()
        choice = QMessageBox.question(self, "调整纹理大小",
            f"图片尺寸为 {image.width} × {image.height}，按最近邻缩放为 {self.project.size} × {self.project.size}？")
        if choice != QMessageBox.StandardButton.Yes:
            return None
        return image.resize((self.project.size, self.project.size), Image.Resampling.NEAREST)

    def import_pending(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "添加图片到待办", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp);;所有文件 (*)")
        self.add_pending_paths([Path(path) for path in paths])

    def add_pending_paths(self, paths: list[Path]):
        self.canvas.finish_stroke()
        errors = []
        added = 0
        for path in paths:
            try:
                self.project.pending.append(PendingImage(path.name, decode_image(path.read_bytes())))
                added += 1
            except Exception as error:
                errors.append(f"{path.name} · {error}")
        if added:
            self.project.revision += 1
            self.refresh_pending()
            self.image_tabs.setCurrentIndex(0)
            self.refresh()
            self.statusBar().showMessage(f"已添加 {added} 张待办图片，请选择用途。", 6000)
        if errors:
            QMessageBox.warning(self, "部分图片读取失败", "\n".join(errors))

    def refresh_pending(self, selected: str | None = None):
        self.pending_panel.refresh(self.project.pending, selected)
        self.image_tabs.setTabText(0, f"待办图片 ({len(self.project.pending)})")
        self.refresh_reference()

    def use_pending(self, uid: str, role: str):
        self.canvas.finish_stroke()
        item = next((item for item in self.project.pending if item.uid == uid), None)
        if item is None:
            return
        if role == "remove":
            self.project.pending.remove(item)
            self.project.revision += 1
            self.refresh_pending()
            self.refresh()
            return
        if role == "reference":
            self.use_reference_image(item.image, item.name)
            return
        if role == "template":
            self.save_pending_template(item)
            return
        if role == "palette":
            self.save_pending_palette(item)
            return
        image = self.fit_import_image(item.image)
        if image is None:
            return
        if role == "base":
            self.use_base_image(image)
        elif role == "layer":
            self.layer_panel.add(image, item.name)
            self.texture_tabs.setCurrentIndex(1)
            self.statusBar().showMessage("图片已加入当前纹理的图层，待办原图可继续复用。", 5000)

    def save_pending_template(self, item: PendingImage):
        name, accepted = QInputDialog.getText(self, "保存纹理模板", "模板名称", text=Path(item.name).stem)
        if accepted and name.strip():
            try:
                self.library.save(TextureTemplate(name.strip(), item.image, source="pending"))
                self.statusBar().showMessage("已按原尺寸保存到纹理模板。", 5000)
            except OSError as error:
                QMessageBox.warning(self, "模板保存失败", str(error))

    def save_pending_palette(self, item: PendingImage):
        count, accepted = QInputDialog.getInt(self, "提取主要颜色", "最多提取几种颜色", 8, 4, MAX_EXTRACTED_COLORS)
        if not accepted:
            return
        colors = dominant_colors(item.image, count)
        if not colors:
            QMessageBox.information(self, "提取主要颜色", "这张图片完全透明，没有可提取的颜色。")
            return
        dialog = PaletteEditor(self.palette_library.groups(), self.palette_group.currentData(),
                               colors=colors, parent=self, library=self.palette_library)
        dialog.name.setText(Path(item.name).stem)
        dialog.setWindowTitle(f"从图片创建色卡 · 提取到 {len(colors)} 色")
        if dialog.exec() == QDialog.DialogCode.Accepted:
            target, name, colors = dialog.values()
            card_id = self.palette_library.save_card(target, name, colors)
            self.reload_palette_groups()
            self.palette_group.setCurrentIndex(self.palette_group.findData(target))
            self.palette_card.setCurrentIndex(self.palette_card.findData(card_id))
            self.statusBar().showMessage(f"已保存 {len(colors)} 色到色卡。", 5000)
        else:
            self.reload_palette_groups()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.add_pending_paths(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            self.dragEnterEvent(event)
            return True
        if event.type() == QEvent.Type.Drop:
            self.dropEvent(event)
            return True
        return super().eventFilter(watched, event)

    def reference_mode_changed(self):
        if hasattr(self, "canvas"):
            self.canvas.reference_mode = self.reference_combo.currentData()
            self.refresh_reference()

    def reference_alpha_changed(self, value):
        if hasattr(self, "canvas"):
            self.canvas.reference_opacity = value
            self.canvas.update()

    def refresh_reference(self):
        image = self.project.reference
        visible = image is not None and self.reference_combo.currentData() == "side"
        self.image_tabs.setTabVisible(1, visible)
        docked = "bottom" in self.workspace.locations.values()
        images_visible = bool(self.project.pending) or visible
        self.image_tabs.setVisible(images_visible)
        self.workspace.areas["bottom"].setVisible(docked)
        self.bottom_workspace.setVisible(self.workspace.shown["bottom"] and (images_visible or docked))
        self.canvas.setMinimumHeight(128 if self.workspace.shown["bottom"] and (images_visible or docked) else 320)
        self.reference_opacity.setVisible(self.reference_combo.currentData() == "overlay")
        if image is not None:
            self.reference_title.setText(self._reference_name)
            self.reference_details.setText(f"{image.width} × {image.height} px\n可切换旁侧或叠加显示")
            self.reference_image.setPixmap(QPixmap.fromImage(qimage(image)).scaled(130, 124, Qt.AspectRatioMode.KeepAspectRatio,
                                                                                 Qt.TransformationMode.SmoothTransformation))
        self.canvas.invalidate()

    def show_templates(self):
        self.canvas.finish_stroke()
        dialog = TemplateDialog(self.project, self.library, self)
        dialog.apply_template.connect(self.apply_template)
        dialog.exec()

    def apply_template(self, image, overlay: bool):
        before = self.project.active_image.copy()
        after = Image.alpha_composite(before, image) if overlay else image
        self.commit_edit(self.project.edit_key, before, after)

    def show_home(self):
        self.canvas.finish_stroke()
        for floating in self.workspace.floating.values():
            floating.hide()
        self.home_page.reload()
        self.home_page.resume_button.setVisible(any(not document.placeholder or document.project.dirty
                                                   for document in self.documents))
        self.pages.setCurrentWidget(self.home_page)
        for action in self.editor_actions:
            action.setEnabled(False)
        self.setWindowTitle("主页 — 连接纹理绘制器")
        self.coordinate_label.clear()
        self.save_status.clear()
        self.statusBar().clearMessage()

    def show_editor(self):
        if self.active_document < 0:
            return
        self.pages.setCurrentWidget(self.editor_page)
        for action in self.editor_actions:
            action.setEnabled(True)
        for floating in self.workspace.floating.values():
            floating.show()
        self.refresh()
        self.refresh_reference()

    def document_title(self, project: Project):
        name = project.path.stem if project.path else "未命名项目"
        return ("* " if project.dirty else "") + name

    def sync_document_tabs(self):
        with QSignalBlocker(self.document_tabs):
            while self.document_tabs.count():
                self.document_tabs.removeTab(0)
            for document in self.documents:
                project = document.project
                index = self.document_tabs.addTab(self.document_title(project))
                if project.path:
                    self.document_tabs.setTabToolTip(index, str(project.path))
            self.document_tabs.setCurrentIndex(self.active_document)
        self.document_bar.setVisible(len(self.documents) > 1)

    def switch_document(self, index: int):
        if 0 <= index < len(self.documents) and index != self.active_document:
            self.canvas.finish_stroke()
            self.active_document = index
            self.bind_document()
            if self.project.path:
                self.catalog.touch(self.project.path)
                self.catalog.save()

    def close_document(self, index: int):
        if not 0 <= index < len(self.documents):
            return
        document = self.documents[index]
        if not self.maybe_save(document):
            return
        self.discard_recovery(document)
        self.documents.pop(index)
        if index == self.active_document:
            self.active_document = min(index, len(self.documents) - 1)
            if self.active_document >= 0:
                self.bind_document()
            else:
                self.sync_document_tabs()
                self.show_home()
        else:
            self.active_document -= int(index < self.active_document)
            self.sync_document_tabs()

    def open_projects(self):
        self.canvas.finish_stroke()
        return [document.project for document in self.documents]

    def load_saved(self, paths: list[Path], *, prefer_open: bool) -> list[Project]:
        opened = {project_path(document.project.path): document.project for document in self.documents
                  if document.project.path} if prefer_open else {}
        projects, errors = [], []
        for path in paths:
            try:
                key = project_path(path)
                projects.append(opened[key] if key in opened else Project.load(path))
            except Exception as error:
                errors.append(f"{path.name} · {error}")
        if errors:
            QMessageBox.warning(self, "部分项目读取失败", "\n".join(errors))
        return projects

    def add_to_catalog(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "添加已有项目", "", "连接纹理项目 (*.ctmp)")
        added = self.load_saved([Path(path) for path in paths], prefer_open=False)
        for project in added:
            self.catalog.remember(project, recent=False)
        if added:
            self.catalog.save()
            self.home_page.reload()

    def edit_projects(self, paths: list[Path]):
        self.canvas.finish_stroke()
        projects = self.load_saved(paths, prefer_open=True)
        if not projects or len(projects) != len(paths):
            return
        if self.has_empty_placeholder():
            self.documents.clear()
        for project in projects:
            if not any(document.project is project for document in self.documents):
                self.documents.append(Document(project))
            # Render the saved copy's thumbnail when the document has not been edited.
            if not project.dirty:
                self.catalog.remember(project)
            elif project.path:
                self.catalog.touch(project.path)
        self.catalog.save()
        self.active_document = next(i for i, document in enumerate(self.documents) if document.project is projects[0])
        self.bind_document()
        self.show_editor()

    def maybe_save(self, document: Document | None = None) -> bool:
        self.canvas.finish_stroke()
        if not self.documents:
            return True
        document = document or self.documents[self.active_document]
        if not document.project.dirty:
            return True
        dialog = QMessageBox(self)
        dialog.setWindowTitle("保存项目")
        dialog.setText(f"是否保存「{self.document_title(document.project).removeprefix('* ')}」的修改？")
        save = dialog.addButton("保存", QMessageBox.ButtonRole.AcceptRole)
        discard = dialog.addButton("放弃修改", QMessageBox.ButtonRole.DestructiveRole)
        dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(save)
        dialog.exec()
        if dialog.clickedButton() == save:
            return self.save_project(document=document)
        return dialog.clickedButton() == discard

    def has_empty_placeholder(self) -> bool:
        return len(self.documents) == 1 and self.documents[0].placeholder and not self.documents[0].project.dirty

    def new_project(self):
        dialog = ProjectDialog(self.project, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.canvas.finish_stroke()
        project = dialog.create_project()
        if self.has_empty_placeholder():
            self.install_project(project)
        else:
            self.documents.append(Document(project))
            self.active_document = len(self.documents) - 1
            self.bind_document()
            self.show_editor()

    def open_project(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "打开连接纹理项目", "", "连接纹理项目 (*.ctmp)")
        self.edit_projects([Path(path) for path in paths])

    def open_path(self, path: Path):
        self.edit_projects([path])

    def save_project(self, save_as: bool = False, *, document: Document | None = None) -> bool:
        self.canvas.finish_stroke()
        if not self.documents:
            return False
        document = document or self.documents[self.active_document]
        project = document.project
        path = project.path
        if save_as or path is None:
            filename, _ = QFileDialog.getSaveFileName(self, "保存连接纹理项目",
                                                     str(path) if path else project.block_id + ".ctmp",
                                                     "连接纹理项目 (*.ctmp)")
            if not filename:
                return False
            path = Path(filename)
            if path.suffix.lower() != ".ctmp":
                path = path.with_suffix(".ctmp")
        try:
            key = project_path(path)
            if any(other is not document and other.project.path and project_path(other.project.path) == key
                   for other in self.documents):
                raise ValueError("这个文件已在另一个标签页中打开，请另选名称。")
            project.save(path)
            document.placeholder = False
            self.discard_recovery(document)
            self.catalog.remember(project)
            self.catalog.save()
            self.save_status.setText("项目已保存")
            self.sync_document_tabs()
            self.refresh()
            return True
        except Exception as error:
            logging.exception("Project save failed")
            QMessageBox.warning(self, "项目保存失败", str(error))
            return False

    def save_all_projects(self):
        self.canvas.finish_stroke()
        for document in self.documents:
            if (document.project.dirty or document.project.path is None) and not self.save_project(document=document):
                return False
        return True

    def recovery_file(self, document: Document) -> Path:
        return self.data_directory / "recovery" / (document.recovery_id + ".ctmp")

    @property
    def recovery_path(self) -> Path:
        return self.recovery_file(self.documents[self.active_document]) if self.documents else self.legacy_recovery

    def autosave(self):
        if self.export_worker is not None:
            return
        changed = failed = False
        for document in self.documents:
            project = document.project
            if not project.dirty or project.revision == document.autosaved_revision:
                continue
            try:
                project.save(self.recovery_file(document), autosave=True)
                document.autosaved_revision = project.revision
                changed = True
            except Exception:
                logging.exception("Autosave failed")
                failed = True
        if failed:
            self.save_status.setText("部分项目自动保存失败，请手动保存")
        elif changed:
            self.save_status.setText("自动保存 " + time.strftime("%H:%M"))

    def offer_recovery(self):
        paths = sorted((self.data_directory / "recovery").glob("*.ctmp"))
        if self.legacy_recovery.exists():
            paths.append(self.legacy_recovery)
        if not paths:
            return
        result = QMessageBox.question(self, "恢复上次绘制", f"找到 {len(paths)} 份自动保存，是否打开为恢复副本？")
        if result != QMessageBox.StandardButton.Yes:
            for path in paths:
                self.remove_recovery_file(path)
            return
        if self.has_empty_placeholder():
            self.documents.clear()
        recovered_any = False
        for path in paths:
            try:
                project = Project.load(path)
                project.path = None
                project.revision = 1
                document = Document(project)
                project.save(self.recovery_file(document), autosave=True)
                self.remove_recovery_file(path)
                document.autosaved_revision = project.revision
                self.documents.append(document)
                recovered_any = True
            except Exception:
                logging.exception("Recovery read failed")
        if recovered_any:
            self.active_document = len(self.documents) - 1
            self.bind_document()
            self.show_editor()
        else:
            if not self.documents:
                self.active_document = -1
                self.sync_document_tabs()
            QMessageBox.warning(self, "恢复失败", "自动保存文件读取失败。")

    def discard_recovery(self, document: Document | None = None):
        path = self.recovery_file(document) if document else self.recovery_path
        self.remove_recovery_file(path)

    def remove_recovery_file(self, path: Path):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logging.exception("Could not remove old recovery")

    def export_current(self):
        self.canvas.finish_stroke()
        group_id = self.project.active_group
        prefix = self.project.texture_prefix(group_id)
        name = prefix + "_base" if self.project.active == "base" else texture_name(prefix, int(self.project.active))
        path, _ = QFileDialog.getSaveFileName(self, "导出当前合并效果", name + ".png", "PNG 图片 (*.png)")
        if path:
            try:
                sprite = (base_sprite(self.project, group_id) if self.project.active == "base"
                          else texture_sprite(self.project, int(self.project.active), group_id))
                write_sprite(Path(path), sprite)
                self.statusBar().showMessage("已导出当前纹理和 .mcmeta。" if sprite.timeline else "当前纹理已导出。", 5000)
            except Exception as error:
                QMessageBox.warning(self, "导出失败", str(error))

    def export_create_png(self):
        self.canvas.finish_stroke()
        if self.project.mode != "create":
            return
        group_id = self.project.active_group
        name = self.project.texture_prefix(group_id) + "_connected.png"
        path, _ = QFileDialog.getSaveFileName(self, "导出当前组机械动力 CTM PNG", name, "PNG 图片 (*.png)")
        if path:
            try:
                sprite = create_sprite(self.project, group_id)
                write_sprite(Path(path), sprite)
                self.statusBar().showMessage("已导出机械动力 CTM 图集和动画设置。" if sprite.timeline
                                             else "当前组的机械动力 CTM 图集已导出。", 5000)
            except Exception as error:
                QMessageBox.warning(self, "导出失败", str(error))

    def show_preview(self):
        self.canvas.finish_stroke()
        dialog = PreviewDialog(self.project, self)
        dialog.select_group.connect(self.select_group)
        dialog.select_pattern.connect(self.select_pattern)
        dialog.open_3d.connect(self.show_3d)
        dialog.exec()

    def show_3d(self):
        self.canvas.finish_stroke()
        try:
            preview_directory = self.data_directory / "previews"
            preview_directory.mkdir(exist_ok=True)
            path = preview_directory / f"preview-{self.documents[self.active_document].recovery_id}.html"
            atomic_write(path, preview_html(self.project).encode("utf-8"))
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                QMessageBox.information(self, "三维预览文件", f"请使用浏览器打开\n{path}")
        except Exception as error:
            logging.exception("3D preview failed")
            QMessageBox.warning(self, "三维预览生成失败", str(error))

    def preview_saved_projects(self, paths: list[Path]):
        projects = self.load_saved(paths, prefer_open=True)
        if len(projects) == len(paths):
            self.preview_projects(projects)

    def preview_projects(self, projects: list[Project]):
        self.canvas.finish_stroke()
        if not projects:
            return
        filename, _ = QFileDialog.getSaveFileName(self, "保存联合预览", "方块联合预览.html", "HTML 文件 (*.html)")
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() != ".html":
            path = path.with_suffix(".html")
        try:
            atomic_write(path, combined_preview_html(projects).encode("utf-8"))
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))):
                QMessageBox.information(self, "已保存预览", str(path))
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "预览生成失败", str(error))

    def export_saved_projects(self, paths: list[Path]):
        projects = self.load_saved(paths, prefer_open=True)
        if len(projects) == len(paths):
            self.export_many(projects)

    def export_many(self, projects: list[Project]):
        self.canvas.finish_stroke()
        if not projects or self.export_worker is not None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("联合导出")
        dialog.resize(780, 510)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.addWidget(label("联合导出", "Title"))
        hint = label("每个方块使用自己的模组 ID、方块 ID 与渲染类型。资源和预览会写入同一个 ZIP。", "Muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        list_widget = QWidget()
        entries = QVBoxLayout(list_widget)
        rows = []
        for project in projects:
            panel, panel_layout = self.panel()
            title = label(project.path.name if project.path else project.block_id, "Accent")
            panel_layout.addWidget(title)
            form = QGridLayout()
            namespace, block_id = QLineEdit(project.namespace), QLineEdit(project.block_id)
            render = QComboBox()
            for key, name in RENDER_TYPES.items():
                render.addItem(name, key)
            for column, (name, control) in enumerate((("模组 ID", namespace), ("方块 ID", block_id), ("渲染类型", render))):
                form.addWidget(label(name, "Muted"), 0, column)
                form.addWidget(control, 1, column)
            panel_layout.addLayout(form)
            override = QCheckBox("使用原版机械动力贴图路径")
            if project.mode == "create" and len(project.groups) == 1:
                panel_layout.addWidget(override)
            else:
                override.hide()
            rows.append((project, namespace, block_id, render, override))
            entries.addWidget(panel)
        entries.addStretch()
        scroll.setWidget(list_widget)
        layout.addWidget(scroll, 1)
        animate = QCheckBox("导出动态纹理与 .mcmeta")
        animate.setChecked(True)
        layout.addWidget(animate)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("导出 ZIP")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        blocks = []

        def accept():
            blocks.clear()
            for project, namespace, block_id, render, override in rows:
                snapshot = copy(project)
                snapshot.namespace, snapshot.block_id = namespace.text().strip(), block_id.text().strip()
                blocks.append(ExportBlock(snapshot, render.currentData(), animate.isChecked(), override.isChecked()))
            try:
                validate_export_blocks(blocks)
            except ValueError as error:
                QMessageBox.warning(dialog, "请检查导出设置", str(error))
                return
            dialog.accept()

        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted or not blocks:
            return
        filename, _ = QFileDialog.getSaveFileName(self, "保存联合导出包", "连接纹理合集.zip", "ZIP 文件 (*.zip)")
        if filename:
            self.start_export(blocks, Path(filename))

    def export_project(self):
        self.canvas.finish_stroke()
        if self.export_worker is not None:
            return
        create = self.project.mode == "create"
        dialog = QDialog(self)
        dialog.setWindowTitle("导出机械动力 CTM 资源包" if create else "导出 Forge 1.20.1 纹理包")
        dialog.setMinimumWidth(500)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)
        layout.addWidget(label("导出机械动力 CTM" if create else "导出纹理与模型", "Title"))
        form = QFormLayout()
        namespace = QLineEdit(self.project.namespace)
        block_id = QLineEdit(self.project.block_id)
        render_type = QComboBox()
        for key, name in RENDER_TYPES.items():
            render_type.addItem(name, key)
        form.addRow("模组 ID", namespace)
        form.addRow("方块 ID", block_id)
        form.addRow("三维预览渲染类型" if create else "游戏渲染类型", render_type)
        animate = QCheckBox("导出动态纹理与 .mcmeta")
        animate.setChecked(True)
        animate.setToolTip("关闭后，每张纹理只导出动画首帧。")
        form.addRow("", animate)
        override = QCheckBox("使用原版机械动力贴图路径")
        if create and len(self.project.groups) == 1:
            form.addRow("", override)
        layout.addLayout(form)
        unfinished = sum(len(self.project.layers) - len(group.completed) for group in self.project.groups.values())
        text = f"{APPLICATION_MODES[self.project.application_mode]} · {len(self.project.groups)} 个纹理组，共 {len(self.project.groups) * len(self.project.rules.outputs)} 张单独纹理。"
        if create:
            text += "\n每组导出一张 8×8 CTM 图集和一张无连接基础贴图，另附分层 PNG 和离线三维预览。"
        else:
            text += "\n包含合并图集、分层 PNG、方块状态与模型 JSON、Forge 加载器源码、离线 three.js 预览。"
        if unfinished or any(self.project.group_uses_base(g.uid) and not g.base_done for g in self.project.groups.values()):
            text += f"\n各组还有 {unfinished} 张纹理待确认完成，导出会使用当前画布内容。"
        message = label(text, "Muted")
        message.setWordWrap(True)
        layout.addWidget(message)
        integration = label("替换安山岩机壳时，模组 ID 填 create，方块 ID 填 andesite_casing，使用一个纹理组并勾选原版贴图路径。"
                            if create else "游戏内动态连接需要将随包 Forge 加载器源码加入模组。", "Accent")
        integration.setWordWrap(True)
        layout.addWidget(integration)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("导出 ZIP")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        def accept():
            try:
                validate_identifiers(namespace.text().strip(), block_id.text().strip())
                dialog.accept()
            except ValueError as error:
                QMessageBox.warning(dialog, "请检查 ID", str(error))
        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        suffix = "_create_ctm.zip" if create else "_textures.zip"
        filename, _ = QFileDialog.getSaveFileName(self, "导出纹理包", block_id.text().strip() + suffix, "ZIP 文件 (*.zip)")
        if not filename:
            return
        new_ids = (namespace.text().strip(), block_id.text().strip())
        if new_ids != (self.project.namespace, self.project.block_id):
            self.project.namespace, self.project.block_id = new_ids
            self.project.revision += 1
        self.start_export([ExportBlock(self.project, render_type.currentData(), animate.isChecked(), override.isChecked())],
                          Path(filename))

    def start_export(self, blocks: list[ExportBlock], path: Path):
        self.export_progress = QProgressDialog("准备导出", "", 0, 100, self)
        self.export_progress.setWindowTitle("正在导出")
        self.export_progress.setCancelButton(None)
        self.export_progress.setWindowModality(Qt.WindowModality.WindowModal)
        self.export_progress.setMinimumDuration(0)
        self.export_progress.setAutoClose(False)
        self.export_progress.show()
        self.centralWidget().setEnabled(False)
        self.menuBar().setEnabled(False)
        for floating in self.workspace.floating.values():
            floating.setEnabled(False)
        self.export_worker = ExportWorker(blocks, path, self)
        self.export_worker.progress.connect(self.export_progress_changed)
        self.export_worker.succeeded.connect(self.export_succeeded)
        self.export_worker.failed.connect(self.export_failed)
        self.export_worker.finished.connect(self.export_finished)
        self.export_worker.start()

    def export_progress_changed(self, value, text):
        self.export_progress.setValue(value)
        self.export_progress.setLabelText(text)

    def export_succeeded(self, manifest, filename):
        self.export_progress.close()
        self.statusBar().showMessage(f"已导出 {len(manifest['textures'])} 张纹理", 10_000)
        instructions = "游戏资源与接入步骤见包内导出说明.md。"
        QMessageBox.information(self, "导出完成", f"已保存到\n{filename}\n\n解压后可直接打开 preview.html 查看三维效果。\n{instructions}")

    def export_failed(self, message):
        self.export_progress.close()
        QMessageBox.warning(self, "导出失败", message)

    def export_finished(self):
        worker = self.export_worker
        self.export_worker = None
        if worker:
            worker.deleteLater()
        self.centralWidget().setEnabled(True)
        self.menuBar().setEnabled(True)
        for floating in self.workspace.floating.values():
            floating.setEnabled(True)
        if self.pages.currentWidget() is self.editor_page:
            self.refresh()

    def show_help(self):
        QMessageBox.information(self, "使用说明",
            "1. 选择连接类型、纹理大小和绘制模式。\n"
            "在“纹理组与方块应用”中选择六面统一、顶底与侧面或六面独立，分配各面使用的纹理组。\n"
            "2. 详情模式直接绘制各张纹理，也可选择共享底层。精简模式先绘制底层。机械动力 CTM 模式可在右侧“CTM 排版”点选格位。\n"
            "3. 右侧选择纹理，在“当前图层”中添加、排序、隐藏图层并调整不透明度。\n"
            "4. 预览全部合成结果，然后导出 ZIP。\n\n"
            "左侧色卡可按主题选择配色，整张载入历史颜色，也可创建自己的色卡。\n"
            "拖入图片后，在下方待办中选择作为图层、共享底层或参考图。\n\n"
            "B 画笔，E 橡皮，G 填充，I 取色，M 矩形选区。Ctrl+C / X 将选区存到待办与剪贴板，Ctrl+V 粘贴图片。\n"
            "在“当前图层”勾选动态纹理并填写帧时长，可导出动画 PNG 与 .mcmeta。\n"
            "滚轮缩放，中键或空格拖动平移，Ctrl+0 适应窗口。\n"
            "Ctrl+Z 撤回，Ctrl+Shift+Z 重做，[ 和 ] 切换连接图。\n"
            "参考图可旁侧或叠加显示。项目每 45 秒自动保存。\n\n"
            "完整功能与操作步骤请阅读应用目录中的 README.md。")

    def open_data_directory(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.data_directory)))

    def show_about(self):
        QMessageBox.information(self, "关于", f"连接纹理绘制器 {__version__}\nPython + PySide6 + Pillow\n适配 Minecraft 1.20.1 Forge JSON 与机械动力全向 CTM\n三维预览使用 three.js（MIT）")

    def closeEvent(self, event):
        if self.export_worker is not None:
            self.statusBar().showMessage("正在导出，请等待写入完成。", 5000)
            event.ignore()
            return
        if all(self.maybe_save(document) for document in self.documents):
            self.workspace.save_timer.stop()
            self.workspace.save()
            for document in self.documents:
                self.discard_recovery(document)
            event.accept()
        else:
            event.ignore()


def configure_application(app: QApplication):
    app.setApplicationName("ConnectedTexturePainter")
    app.setOrganizationName("PixelSkyTools")
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    # Qt's offscreen platform on Windows starts with an empty font database.
    if not QFontDatabase.families():
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for name in ("segoeui.ttf", "msyh.ttc", "msyhbd.ttc"):
            if (fonts / name).is_file():
                QFontDatabase.addApplicationFont(str(fonts / name))
    app.setFont(QFont("Microsoft YaHei UI", 9))
    palette = QPalette()
    for role, value in ((QPalette.ColorRole.Window, "#1b2229"), (QPalette.ColorRole.Base, "#18212a"),
                        (QPalette.ColorRole.AlternateBase, "#263540"), (QPalette.ColorRole.Text, "#dce5e9"),
                        (QPalette.ColorRole.WindowText, "#dce5e9"), (QPalette.ColorRole.Button, "#303e49"),
                        (QPalette.ColorRole.ButtonText, "#dce5e9"), (QPalette.ColorRole.Highlight, "#437a5d"),
                        (QPalette.ColorRole.HighlightedText, "#effaf3"), (QPalette.ColorRole.ToolTipBase, "#364752"),
                        (QPalette.ColorRole.ToolTipText, "#edf5f7"), (QPalette.ColorRole.PlaceholderText, "#879da9")):
        palette.setColor(role, QColor(value))
    app.setPalette(palette)
    app.setStyleSheet(STYLESHEET)
    assets = Path(__file__).parent / "data"
    if (assets / "app.ico").exists():
        app.setWindowIcon(QIcon(str(assets / "app.ico")))
    down_arrow = (assets / "arrow-down.png").as_posix()
    up_arrow = (assets / "arrow-up.png").as_posix()
    if (assets / "arrow-down.png").exists():
        app.setStyleSheet(app.styleSheet() + f"""
            QComboBox::down-arrow {{ image: url("{down_arrow}"); width: 11px; height: 10px; }}
            QSpinBox::up-button {{ width: 18px; border: none; background: #30424d; }}
            QSpinBox::down-button {{ width: 18px; border: none; background: #30424d; }}
            QSpinBox::up-arrow {{ image: url("{up_arrow}"); width: 11px; height: 10px; }}
            QSpinBox::down-arrow {{ image: url("{down_arrow}"); width: 11px; height: 10px; }}
        """)


def run() -> int:
    app = QApplication(sys.argv)
    configure_application(app)
    smoke = "--smoke-test" in sys.argv
    smoke_data = tempfile.TemporaryDirectory(prefix="ctm-smoke-") if smoke else None
    data_directory = (Path(smoke_data.name) if smoke_data else
                      Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)))
    data_directory.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=data_directory / "application.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    def exception_hook(error_type, error, tb):
        logging.error("Unhandled exception", exc_info=(error_type, error, tb))
        QMessageBox.critical(None, "操作失败", f"{error}\n\n详细记录已写入\n{data_directory / 'application.log'}")
    sys.excepthook = exception_hook
    initial = Path(sys.argv[1]) if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else None
    window = MainWindow(data_directory, initial)
    window.show()
    if smoke:
        window.resize(1480, 960)
        def smoke_test():
            try:
                window.grab().save(str(Path.cwd() / "界面验证.png"))
                export_bundle(window.project, Path.cwd() / "导出验证.zip")
                with tempfile.TemporaryDirectory(prefix="ctm-features-") as directory:
                    temporary = Path(directory)
                    library = PaletteLibrary(temporary / "palettes.sqlite3")
                    groups = library.groups()
                    cards = sum(len(library.cards(group["id"])) for group in groups)
                    assert len(groups) == 2 and cards == 22
                    probe = Project(16, "four", "detail")
                    window.install_project(probe)
                    window.layer_panel.add(Image.new("RGBA", (16, 16), "red"), "导入图层")
                    probe.pending.append(PendingImage("待办.png", Image.new("RGBA", (24, 12), "blue")))
                    other = probe.add_group("侧面纹理")
                    probe.groups[other].stacks["0"][0].image = Image.new("RGBA", (16, 16), "blue")
                    probe.set_application_mode("top_sides")
                    probe.assign_group("north", other)
                    window.group_panel.spatial_blocking.click()
                    assert probe.current_group.spatial_blocking
                    window.refresh_pending()
                    probe.save(temporary / "多层项目.ctmp")
                    restored = Project.load(temporary / "多层项目.ctmp")
                    assert restored.render(0).getpixel((0, 0)) == (255, 0, 0, 255)
                    assert len(restored.stacks["0"]) == 2 and restored.pending[0].image.size == (24, 12)
                    assert restored.render_face("north", 0).getpixel((0, 0)) == (0, 0, 255, 255)
                    assert restored.render_face("up", 0).getpixel((0, 0)) == (255, 0, 0, 255)
                    assert restored.current_group.spatial_blocking
                    assert not restored.groups[other].spatial_blocking
                    export_bundle(restored, Path.cwd() / "纹理组导出验证.zip")
                    window.texture_tabs.setCurrentIndex(1)
                    window.left_scroll.ensureWidgetVisible(window.group_panel)
                    app.processEvents()
                    window.grab().save(str(Path.cwd() / "新增功能界面验证.png"))
                    create = Project(16, mode="create", namespace="create", block_id="andesite_casing")
                    create.set_image("0", probe.render(0))
                    create.set_image("137", probe.render_face("north", 0))
                    window.install_project(create)
                    window.select_pattern(137)
                    app.processEvents()
                    window.grab().save(str(Path.cwd() / "机械动力CTM界面验证.png"))
                    export_bundle(create, Path.cwd() / "机械动力CTM导出验证.zip")
                    create.active_layer.animated = True
                    create.active_layer.ticks = 3
                    frame = PaintLayer("下一帧", Image.new("RGBA", (16, 16), "#79BC94"), animated=True, ticks=7)
                    create.stacks[create.active].append(frame)
                    create.selected_layers[create.active] = frame.uid
                    create.pending.append(PendingImage("选区 · 图层", frame.image.crop((0, 0, 6, 8))))
                    window.refresh_pending()
                    window.texture_tabs.setCurrentIndex(1)
                    window.refresh_icons()
                    window.refresh()
                    app.processEvents()
                    window.grab().save(str(Path.cwd() / "动态纹理界面验证.png"))
                    export_bundle(create, Path.cwd() / "动态纹理导出验证.zip")
                    window.layer_panel.new_frame.setChecked(True)
                    window.layer_panel.add(name="新建的帧")
                    assert create.active_layer.animated
                    frame_row = window.layer_panel.rows[frame.uid]
                    frame_row.frame_order.setValue(1)
                    frame_row.frame_order.editingFinished.emit()
                    original = create.stacks[create.active][0]
                    original_row = window.layer_panel.rows[original.uid]
                    original_row.frame_order.setValue(2)
                    original_row.frame_order.editingFinished.emit()
                    assert create.frame_layers(create.active)[0].uid == frame.uid
                    window.workspace.move("palette", "right")
                    window.workspace.move("images", "bottom")
                    window.workspace.sections["groups"].toggle.click()
                    app.processEvents()
                    window.grab().save(str(Path.cwd() / "工作区界面验证.png"))
                    window.workspace.restore(defaults=True)
                    assert set(window.workspace.locations.values()) == {"left"}
                    first = Project(16, "four", "detail", namespace="examplemod", block_id="a_block")
                    second = Project(16, "four", "detail", namespace="examplemod", block_id="b_block")
                    first.set_image("0", probe.render(0))
                    second.set_image("0", probe.render_face("north", 0))
                    first.save(temporary / "方块 A.ctmp")
                    second.save(temporary / "方块 B.ctmp")
                    window.catalog.remember(first)
                    window.catalog.remember(second)
                    window.show_home()
                    assert window.home_page.gallery.count() >= 2
                    assert not window.home_page.gallery.item(0).icon().isNull()
                    app.processEvents()
                    window.grab().save(str(Path.cwd() / "主页界面验证.png"))
                    window.edit_projects([first.path, second.path])
                    assert window.document_tabs.count() >= 2
                    export_projects([ExportBlock(first), ExportBlock(second)], Path.cwd() / "多项目导出验证.zip")
                    report = {"version": __version__, "builtin_groups": len(groups), "builtin_cards": cards,
                              "multilayer_roundtrip": True, "pending_roundtrip": True, "independent_detail": not restored.uses_base,
                              "texture_groups_roundtrip": True, "face_assignments_verified": True,
                              "create_ctm_export": True, "animation_export": True,
                              "workspace_restore": True, "layer_frame_sequence": True, "project_home": True,
                              "multi_project_export": True, "spatial_blocking": True}
                    atomic_write(Path.cwd() / "功能验证.json", json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"))
                app.exit(0)
            except Exception:
                logging.exception("Packaged smoke test failed")
                app.exit(1)
        QTimer.singleShot(1000, smoke_test)
    exit_code = app.exec()
    if smoke_data:
        logging.shutdown()
        smoke_data.cleanup()
    return exit_code
