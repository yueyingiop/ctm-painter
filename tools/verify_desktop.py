"""Render and inspect representative desktop windows at supported sizes."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ctm_painter.app import MainWindow, configure_application
from ctm_painter.dialogs import PreviewDialog, ProjectDialog, TemplateDialog
from ctm_painter.palette_dialog import PaletteDialog, PaletteEditor
from ctm_painter.project import PendingImage, Project
from ctm_painter.templates import TextureTemplate
from PIL import Image, ImageDraw

output = root / "验证"
output.mkdir(exist_ok=True)
app = QApplication([])
configure_application(app)
with tempfile.TemporaryDirectory(prefix="ctm-ui-") as directory:
    window = MainWindow(Path(directory))
    window.install_project(Project.load(output / "演示项目.ctmp"))
    window.resize(1480, 960)
    window.show()
    QTest.qWait(100)
    window.grab().save(str(output / "桌面绘制验证.png"))
    window.resize(1040, 680)
    QTest.qWait(80)
    window.grab().save(str(output / "最小窗口验证.png"))
    preview = PreviewDialog(window.project, window)
    preview.show()
    QTest.qWait(80)
    preview.grab().save(str(output / "图集预览验证.png"))
    preview.close()
    setup = ProjectDialog(window.project, window)
    setup.show()
    QTest.qWait(50)
    setup.grab().save(str(output / "新建项目验证.png"))
    setup.close()
    window.library.save(TextureTemplate("苔石底层", window.project.base.copy()))
    templates = TemplateDialog(window.project, window.library, window)
    templates.show()
    QTest.qWait(50)
    templates.grab().save(str(output / "模板验证.png"))
    templates.close()
    palettes = PaletteDialog(window.palette_library, window.project.colors, window)
    palettes.show()
    QTest.qWait(50)
    palettes.grab().save(str(output / "分组色卡验证.png"))
    palettes.close()
    editor = PaletteEditor(window.palette_library.groups(), window.palette_group.currentData(),
                           card=window.selected_card(), parent=window)
    editor.show()
    QTest.qWait(50)
    editor.grab().save(str(output / "色卡编辑验证.png"))
    editor.close()
    base = window.project.composite("base")
    window.install_project(Project(16, "eight", "detail"))
    window.apply_template(base, False)
    decoration = Image.new("RGBA", (16, 16))
    ImageDraw.Draw(decoration).rectangle((1, 1, 14, 14), outline="#85a971", width=2)
    window.layer_panel.add(decoration, "连接边缘")
    window.project.pending = [PendingImage("苔石参考.png", base.copy()), PendingImage("边缘.png", decoration)]
    window.refresh_pending()
    window.texture_tabs.setCurrentIndex(1)
    window.left_scroll.ensureWidgetVisible(window.palette_card)
    window.resize(1480, 960)
    QTest.qWait(80)
    window.grab().save(str(output / "独立图层与拖入待办验证.png"))
    window.resize(1040, 680)
    QTest.qWait(80)
    window.grab().save(str(output / "新增功能最小窗口验证.png"))
    print("Enhancement minimum-window size", window.width(), window.height())
    setup = ProjectDialog(Project(16, "four", "detail"), window)
    setup.application.setCurrentIndex(setup.application.findData("individual"))
    setup.show()
    QTest.qWait(50)
    setup.grab().save(str(output / "新建纹理组项目验证.png"))
    project = setup.create_project()
    setup.close()
    window.install_project(project)
    for index, group in enumerate(project.groups.values()):
        group.stacks["0"][0].image = Image.new("RGBA", (16, 16), ["#ad6f43", "#587e51", "#e6c76d", "#608fb5", "#c47885", "#8c79b3"][index])
    window.refresh_icons()
    window.left_scroll.ensureWidgetVisible(window.group_panel)
    window.texture_tabs.setCurrentIndex(0)
    window.resize(1480, 960)
    QTest.qWait(80)
    window.grab().save(str(output / "六面独立纹理组验证.png"))
    window.resize(1040, 680)
    QTest.qWait(80)
    window.grab().save(str(output / "纹理组最小窗口验证.png"))
    window.project.saved_revision = window.project.revision
    window.close()
print("Desktop windows rendered")
