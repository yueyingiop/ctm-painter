from __future__ import annotations

import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from ctm_painter.app import MainWindow, configure_application
from ctm_painter.canvas import clipboard_image, composite_stroke
from ctm_painter.dialogs import PreviewDialog, ProjectDialog, TemplateDialog
from ctm_painter.palette_dialog import PaletteDialog, PaletteEditor
from ctm_painter.project import PendingImage, Project


class CanvasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        configure_application(cls.app)

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.window = MainWindow(Path(self.directory.name))
        self.window.show_editor()
        self.window.show()
        QTest.qWait(20)

    def tearDown(self):
        for document in self.window.documents:
            document.project.saved_revision = document.project.revision
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.directory.cleanup()

    def point(self, x, y):
        rect = self.window.canvas.bounds
        scale = self.window.canvas.scale
        return QPoint(round(rect.x() + (x + .5) * scale), round(rect.y() + (y + .5) * scale))

    def click(self, x, y):
        QTest.mouseClick(self.window.canvas, Qt.MouseButton.LeftButton, pos=self.point(x, y))

    def test_real_stroke_mode_lock_undo_and_redo(self):
        self.window.install_project(Project(size=4, kind="four", mode="simple"))
        self.click(0, 0)
        self.assertTrue(self.window.project.started)
        self.assertFalse(self.window.mode_combo.isEnabled())
        self.assertEqual(self.window.project.base.getpixel((0, 0)), (131, 203, 162, 255))
        self.window.undo()
        self.assertIsNone(self.window.project.base.getbbox())
        self.assertFalse(self.window.mode_combo.isEnabled())
        self.window.redo()
        self.assertIsNotNone(self.window.project.base.getbbox())

    def test_stroke_opacity_eraser_and_zero_opacity(self):
        image = Image.new("RGBA", (4, 4))
        mask = Image.new("L", (4, 4), 255)
        painted = composite_stroke(image, mask, "#ff0000", 50)
        self.assertEqual(painted.getpixel((1, 1)), (255, 0, 0, 128))
        self.assertEqual(composite_stroke(image, mask, "#ff0000", 0).tobytes(), image.tobytes())
        erased = composite_stroke(painted, mask, "#ff0000", 50, True)
        self.assertEqual(erased.getpixel((1, 1))[3], 63)
        self.assertEqual(composite_stroke(painted, mask, "#ff0000", 100, True).getpixel((1, 1))[3], 0)

    def test_square_brush_fill_and_history(self):
        self.window.install_project(Project(size=8, kind="four"))
        self.window.brush_spin.setValue(3)
        self.click(3, 3)
        self.assertEqual(sum(self.window.project.base.getchannel("A").histogram()[1:]), 9)
        self.window.select_tool("fill")
        self.window.choose_color("#112233")
        self.click(0, 0)
        self.assertEqual(self.window.project.base.getpixel((0, 0)), (17, 34, 51, 255))
        self.assertEqual(self.window.project.base.getpixel((3, 3)), (131, 203, 162, 255))
        self.assertEqual(len(self.window.history.undo_stack), 2)

    def test_layer_workflow_and_completion(self):
        self.window.install_project(Project(size=4, kind="four"))
        self.assertFalse(self.window.pattern_list.isEnabled())
        self.window.complete_stage()
        self.assertTrue(self.window.pattern_list.isEnabled())
        self.window.select_pattern(2)
        self.click(3, 0)
        self.assertIsNone(self.window.project.base.getbbox())
        self.assertIsNotNone(self.window.project.layers[2].getbbox())
        self.window.complete_stage()
        self.assertIn(2, self.window.project.completed)
        self.window.undo()
        self.assertNotIn(2, self.window.project.completed)
        self.assertEqual(self.window.project.active, "2")

    def test_color_history_persistence_and_limit(self):
        for i in range(20):
            self.window.choose_color(f"#{i:02x}1234")
        self.assertEqual(len(self.window.project.colors), 16)
        self.window.choose_color("#101234")
        self.assertEqual(len(set(self.window.project.colors)), 16)
        self.assertEqual(self.window.project.colors[0], "#101234")

    def test_reference_does_not_change_rendered_export(self):
        self.window.project.base = Image.new("RGBA", (16, 16), "red")
        before = self.window.project.render(2).tobytes()
        self.window.project.reference = Image.new("RGBA", (17, 23), "blue")
        self.window.reference_combo.setCurrentIndex(1)
        self.window.canvas.grab()
        self.assertEqual(self.window.project.render(2).tobytes(), before)

    def test_dialogs_construct_and_render(self):
        for dialog in (ProjectDialog(parent=self.window), PreviewDialog(self.window.project, self.window),
                       TemplateDialog(self.window.project, self.window.library, self.window)):
            dialog.show()
            self.app.processEvents()
            self.assertFalse(dialog.grab().isNull())
            dialog.close()

    def test_autosave_round_trip_and_clean_skip(self):
        self.window.autosave()
        self.assertFalse(self.window.recovery_path.exists())
        self.click(1, 1)
        self.window.autosave()
        self.assertTrue(self.window.recovery_path.exists())
        restored = Project.load(self.window.recovery_path)
        self.assertEqual(restored.base.tobytes(), self.window.project.base.tobytes())

    def test_import_base_skips_to_connection_and_template_overlay(self):
        image = Image.new("RGBA", (16, 16), "red")
        with patch.object(self.window, "read_import_image", return_value=image):
            self.window.import_base()
        self.assertTrue(self.window.project.base_done)
        self.assertTrue(self.window.project.started)
        self.assertNotEqual(self.window.project.active, "base")
        self.assertEqual(self.window.project.base.tobytes(), image.tobytes())
        overlay = Image.new("RGBA", (16, 16), (0, 0, 255, 128))
        self.window.apply_template(overlay, True)
        self.assertEqual(self.window.project.render(0).getpixel((0, 0)), (127, 0, 128, 255))

    def test_export_via_normal_window_entry(self):
        target = Path(self.directory.name) / "ui-export.zip"
        self.window.install_project(Project(size=4, kind="four"))
        with patch("ctm_painter.app.QDialog.exec", return_value=QDialog.DialogCode.Accepted), \
             patch("ctm_painter.app.QFileDialog.getSaveFileName", return_value=(str(target), "ZIP")), \
             patch("ctm_painter.app.QMessageBox.information", return_value=QMessageBox.StandardButton.Ok):
            self.window.export_project()
            deadline = time.monotonic() + 15
            while self.window.export_worker is not None and time.monotonic() < deadline:
                self.app.processEvents()
                QTest.qWait(10)
        self.assertIsNone(self.window.export_worker)
        self.assertTrue(self.window.centralWidget().isEnabled())
        with zipfile.ZipFile(target) as archive:
            self.assertIn("preview.html", archive.namelist())

    def test_detail_default_and_optional_shared_base(self):
        self.window.install_project(Project(4, "four", "detail"))
        self.assertTrue(self.window.pattern_list.isEnabled())
        self.assertFalse(self.window.shared_base_check.isChecked())
        self.assertFalse(self.window.base_button.isVisible())
        self.click(0, 0)
        self.assertIsNotNone(self.window.project.layers[0].getbbox())
        self.assertIsNone(self.window.project.base.getbbox())
        self.assertFalse(self.window.shared_base_check.isEnabled())
        self.window.install_project(Project(4, "four", "detail"))
        self.window.shared_base_check.setChecked(True)
        self.assertEqual(self.window.project.active, "base")
        self.assertFalse(self.window.pattern_list.isEnabled())
        self.window.complete_stage()
        self.assertTrue(self.window.pattern_list.isEnabled())
        dialog = ProjectDialog(Project(4, "four", "detail"), self.window)
        self.assertFalse(dialog.create_project().uses_base)
        dialog.shared_base.setChecked(True)
        self.assertTrue(dialog.create_project().uses_base)

    def test_independent_layer_selection_strokes_undo_redo_and_deletion(self):
        self.window.install_project(Project(4, "four", "detail"))
        bottom = self.window.project.active_layer.uid
        self.click(0, 0)
        self.window.add_texture_layer()
        top = self.window.project.active_layer.uid
        self.window.choose_color("#123456")
        self.click(1, 1)
        self.window.layer_panel.list.setCurrentRow(1)
        self.assertEqual(self.window.project.active_layer.uid, bottom)
        self.window.undo()
        self.assertEqual(self.window.project.active_layer.uid, top)
        self.assertIsNone(self.window.project.active_image.getbbox())
        self.window.redo()
        self.assertEqual(self.window.project.active_image.getpixel((1, 1)), (18, 52, 86, 255))
        self.window.select_pattern(1)
        self.assertEqual(len(self.window.project.stacks["1"]), 1)
        self.window.select_pattern(0)
        self.assertEqual(self.window.project.active_layer.uid, top)
        self.window.layer_panel.delete()
        self.assertEqual(len(self.window.project.stacks["0"]), 1)
        self.window.undo()
        self.assertEqual(len(self.window.project.stacks["0"]), 2)
        self.assertEqual(self.window.project.active_layer.uid, top)
        self.window.redo()
        self.assertEqual(self.window.project.active_layer.uid, bottom)

    def test_layer_visibility_opacity_name_order_and_duplicate_history(self):
        self.window.install_project(Project(4, "four", "detail"))
        self.window.select_tool("fill")
        self.window.choose_color("#FF0000")
        self.click(0, 0)
        self.window.add_texture_layer()
        self.window.choose_color("#0000FF")
        self.click(0, 0)
        panel = self.window.layer_panel
        row = panel.rows[self.window.project.active_layer.uid]
        row.opacity.setValue(50)
        row.opacity.editingFinished.emit()
        self.assertEqual(self.window.project.render(0).getpixel((0, 0)), (127, 0, 128, 255))
        panel.list.item(0).setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(self.window.project.render(0).getpixel((0, 0)), (255, 0, 0, 255))
        self.window.undo()
        self.assertTrue(self.window.project.active_layer.visible)
        panel.list.item(0).setText("蓝色细节")
        self.assertEqual(self.window.project.active_layer.name, "蓝色细节")
        self.window.undo()
        self.assertEqual(self.window.project.active_layer.name, "图层 2")
        panel.move(-1)
        self.assertEqual(self.window.project.render(0).getpixel((0, 0)), (255, 0, 0, 255))
        self.window.undo()
        self.assertEqual(self.window.project.render(0).getpixel((0, 0)), (127, 0, 128, 255))
        panel.duplicate()
        self.assertEqual(len(self.window.project.stacks["0"]), 3)
        self.assertNotEqual(self.window.project.stacks["0"][-1].uid, self.window.project.stacks["0"][-2].uid)
        self.window.undo()
        self.assertEqual(len(self.window.project.stacks["0"]), 2)

    def test_switch_layer_finishes_held_stroke_in_original_layer(self):
        self.window.install_project(Project(4, "four", "detail"))
        self.window.add_texture_layer()
        top = self.window.project.active_layer
        QTest.mousePress(self.window.canvas, Qt.MouseButton.LeftButton, pos=self.point(1, 1))
        self.window.layer_panel.list.setCurrentRow(1)
        QTest.mouseRelease(self.window.canvas, Qt.MouseButton.LeftButton, pos=self.point(1, 1))
        self.assertIsNotNone(top.image.getbbox())
        self.assertIsNone(self.window.project.active_image.getbbox())

    def test_palette_quick_load_project_history_and_dialog_crud(self):
        card = self.window.selected_card()
        self.window.apply_selected_card()
        self.assertEqual(self.window.project.colors, card["colors"])
        self.assertEqual(self.window.canvas.color, card["colors"][0])
        self.assertFalse(self.window.project.started)
        self.window.use_card_color(1)
        self.assertEqual(self.window.project.colors[0], card["colors"][1])
        dialog = PaletteDialog(self.window.palette_library, self.window.project.colors, self.window)
        dialog.colors_applied.connect(self.window.apply_palette)
        dialog.apply_card()
        self.assertEqual(self.window.project.colors, dialog.current_card()["colors"])
        with patch("ctm_painter.palette_dialog.QInputDialog.getText", return_value=("新主题", True)):
            dialog.new_group()
        group = dialog.current_group()
        with patch.object(PaletteEditor, "exec", return_value=QDialog.DialogCode.Accepted), \
             patch.object(PaletteEditor, "values", return_value=(group, "自建色卡", ["#112233", "#445566"])):
            dialog.new_card()
        self.assertEqual(dialog.current_card()["name"], "自建色卡")
        with patch.object(PaletteEditor, "exec", return_value=QDialog.DialogCode.Accepted), \
             patch.object(PaletteEditor, "values", return_value=(group, "改名色卡", ["#ABCDEF"])):
            dialog.edit_card()
        self.assertEqual(dialog.current_card()["colors"], ["#ABCDEF"])
        with patch("ctm_painter.palette_dialog.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            dialog.delete_card()
        self.assertIsNone(dialog.current_card())
        editor = PaletteEditor(self.window.palette_library.groups(), group, colors=["#112233"], parent=self.window)
        editor.name.setText("编辑器检查")
        self.assertEqual(editor.values(), (group, "编辑器检查", ["#112233"]))
        for widget in (dialog, editor):
            widget.show()
            self.app.processEvents()
            self.assertFalse(widget.grab().isNull())
            widget.close()

    def test_large_color_cards_expand_and_load_first_sixteen_history_colors(self):
        colors = [f"#{index:06X}" for index in range(20)]
        group = self.window.palette_library.save_group("扩展配色")
        editor = PaletteEditor(self.window.palette_library.groups(), group, colors=colors, parent=self.window)
        editor.name.setText("大色卡")
        editor.add_slots([""] * 8)
        editor.color_edits[-1].setText("#ABCDEF")
        colors.append("#ABCDEF")
        self.assertEqual(editor.values(), (group, "大色卡", colors))
        self.window.palette_library.save_card(group, "大色卡", colors)
        self.window.reload_palette_groups()
        self.window.palette_group.setCurrentIndex(self.window.palette_group.findData(group))
        self.assertEqual(len(self.window.card_color_buttons), 21)
        self.window.card_color_buttons[20].click()
        self.assertEqual(self.window.canvas.color, "#ABCDEF")
        self.window.apply_selected_card()
        self.assertEqual(self.window.project.colors, colors[:16])
        dialog = PaletteDialog(self.window.palette_library, self.window.project.colors, self.window)
        dialog.reload_groups(group)
        dialog.color_selected.connect(self.window.choose_color)
        dialog.colors_applied.connect(self.window.apply_palette)
        self.assertEqual(len(dialog.buttons), 21)
        dialog.apply_card()
        self.assertEqual(dialog.history, self.window.project.colors)
        dialog.pick_swatch(20)
        self.assertEqual(dialog.history, self.window.project.colors)
        self.assertEqual(self.window.project.colors[0], "#ABCDEF")
        dialog.close()
        editor.close()

    def test_drop_images_enters_pending_without_touching_canvas(self):
        self.window.install_project(Project(4, "four", "detail"))
        paths = [Path(self.directory.name) / name for name in ("红色.png", "参考.png")]
        for path in paths:
            Image.new("RGBA", (4, 4), "red").save(path)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        for target in (self.window.canvas, self.window.pattern_list.viewport(), self.window.pending_panel.list.viewport()):
            enter = QDragEnterEvent(QPoint(20, 20), Qt.DropAction.CopyAction, mime,
                                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(target, enter)
            self.assertTrue(enter.isAccepted())
            drop = QDropEvent(QPointF(20, 20), Qt.DropAction.CopyAction, mime,
                              Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            QApplication.sendEvent(target, drop)
            self.assertTrue(drop.isAccepted())
        self.assertEqual(len(self.window.project.pending), 6)
        self.assertFalse(self.window.project.started)
        self.assertIsNone(self.window.project.render(0).getbbox())
        pending = self.window.project.pending[0]
        self.window.use_pending(pending.uid, "layer")
        self.assertEqual(len(self.window.project.stacks["0"]), 2)
        self.assertEqual(self.window.project.render(0).getpixel((0, 0)), (255, 0, 0, 255))
        self.assertEqual(len(self.window.project.pending), 6)
        self.window.undo()
        self.assertIsNone(self.window.project.render(0).getbbox())
        self.window.use_pending(pending.uid, "reference")
        self.assertIsNotNone(self.window.project.reference)
        self.assertIsNone(self.window.project.render(0).getbbox())
        self.window.use_pending(pending.uid, "base")
        self.assertTrue(self.window.project.detail_base)
        self.assertTrue(self.window.project.base_done)
        self.assertEqual(self.window.project.render(1).getpixel((0, 0)), (255, 0, 0, 255))
        self.window.undo()
        self.assertFalse(self.window.project.detail_base)
        self.assertIsNone(self.window.project.render(1).getbbox())
        self.window.redo()
        self.assertTrue(self.window.project.detail_base)

    def test_pending_resize_cancel_partial_failure_and_recovery(self):
        path = Path(self.directory.name) / "大图.png"
        Image.new("RGBA", (32, 18), "blue").save(path)
        with patch("ctm_painter.app.QMessageBox.warning") as warning:
            self.window.add_pending_paths([path, path.with_name("不存在.png")])
        warning.assert_called_once()
        pending = self.window.project.pending[0]
        with patch("ctm_painter.app.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.window.use_pending(pending.uid, "layer")
        self.assertEqual(len(self.window.project.stacks["base"]), 1)
        self.assertFalse(self.window.project.started)
        with patch("ctm_painter.app.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.window.use_pending(pending.uid, "layer")
        self.assertEqual(self.window.project.active_image.size, (16, 16))
        self.assertEqual(pending.image.size, (32, 18))
        self.window.autosave()
        restored = Project.load(self.window.recovery_path)
        self.assertEqual(restored.pending[0].image.size, (32, 18))
        self.assertEqual(len(restored.stacks["base"]), 2)
        self.window.use_pending(pending.uid, "remove")
        self.assertFalse(self.window.project.pending)

    def test_pending_and_layer_panels_fit_minimum_window(self):
        path = Path(self.directory.name) / "测试图片.png"
        Image.new("RGBA", (16, 16), "red").save(path)
        self.window.install_project(Project(16, "four", "detail"))
        self.window.add_pending_paths([path])
        self.window.texture_tabs.setCurrentIndex(1)
        self.window.resize(1040, 680)
        QTest.qWait(30)
        self.assertEqual((self.window.width(), self.window.height()), (1040, 680))
        canvas_bottom = self.window.canvas.mapToGlobal(self.window.canvas.rect().bottomRight()).y()
        controls_top = self.window.connection_button.mapToGlobal(QPoint(0, 0)).y()
        self.assertLess(canvas_bottom, controls_top)
        self.assertGreaterEqual(self.window.pending_panel.list.viewport().height(), 44)

    def test_merged_templates_include_entire_stack(self):
        self.window.install_project(Project(4, "four", "detail"))
        self.window.apply_template(Image.new("RGBA", (4, 4), "red"), False)
        self.window.add_texture_layer()
        self.window.apply_template(Image.new("RGBA", (4, 4), (0, 0, 255, 128)), False)
        dialog = TemplateDialog(self.window.project, self.window.library, self.window)
        dialog.name.setText("完整纹理")
        dialog.source.setCurrentIndex(1)
        dialog.save_current()
        self.assertEqual(self.window.library.items()[0].image.getpixel((0, 0)), (127, 0, 128, 255))

    def test_new_project_creates_named_application_groups(self):
        dialog = ProjectDialog(Project(4, "four", "detail"), self.window)
        for mode, count in (("uniform", 1), ("top_sides", 2), ("individual", 6)):
            dialog.application.setCurrentIndex(dialog.application.findData(mode))
            project = dialog.create_project()
            self.assertEqual(project.application_mode, mode)
            self.assertEqual(len(project.groups), count)
            self.assertEqual(len(set(project.face_groups.values())), count)
            self.window.install_project(project)
            self.assertEqual(self.window.group_panel.mode.currentData(), mode)
            self.window.resize(1040, 680)
            self.app.processEvents()
            self.assertEqual((self.window.width(), self.window.height()), (1040, 680))
        dialog.close()

    def test_group_panel_create_assign_copy_rename_delete_and_undo(self):
        self.window.install_project(Project(4, "four", "detail"))
        panel = self.window.group_panel
        first = self.window.project.active_group
        self.click(0, 0)
        panel.mode.setCurrentIndex(panel.mode.findData("top_sides"))
        with patch("ctm_painter.group_panel.QInputDialog.getText", return_value=("侧面", True)):
            panel.create()
        second = self.window.project.active_group
        self.assertNotEqual(second, first)
        self.assertIsNone(self.window.project.render(0).getbbox())
        panel.face_combos["north"].setCurrentIndex(panel.face_combos["north"].findData(second))
        self.assertEqual(self.window.project.face_groups["east"], second)
        self.assertEqual(self.window.project.face_groups["up"], first)
        self.window.choose_color("#0000FF")
        self.click(1, 1)
        with patch("ctm_painter.group_panel.QInputDialog.getText", return_value=("侧面副本", True)):
            panel.duplicate()
        copy = self.window.project.active_group
        self.assertEqual(self.window.project.render(0).getpixel((1, 1)), (0, 0, 255, 255))
        with patch("ctm_painter.group_panel.QInputDialog.getText", return_value=("装饰", True)):
            panel.rename()
        self.assertEqual(self.window.project.current_group.name, "装饰")
        self.window.undo()
        self.assertEqual(self.window.project.current_group.name, "侧面副本")
        with patch("ctm_painter.group_panel.QDialog.exec", return_value=QDialog.DialogCode.Accepted):
            panel.delete()
        self.assertNotIn(copy, self.window.project.groups)
        self.window.undo()
        self.assertEqual(self.window.project.active_group, copy)
        self.assertEqual(self.window.project.render(0).getpixel((1, 1)), (0, 0, 255, 255))
        self.window.select_group(first)
        self.assertEqual(self.window.project.render(0).getpixel((0, 0)), (131, 203, 162, 255))
        self.window.select_group(second)
        self.assertEqual(self.window.project.render(0).getpixel((0, 0)), (0, 0, 0, 0))

    def test_cross_group_undo_and_held_stroke_use_correct_group(self):
        self.window.install_project(Project(4, "four", "detail"))
        first = self.window.project.active_group
        second = self.window.project.add_group("第二组")
        self.window.refresh()
        QTest.mousePress(self.window.canvas, Qt.MouseButton.LeftButton, pos=self.point(0, 0))
        self.window.group_panel.groups.setCurrentIndex(self.window.group_panel.groups.findData(second))
        QTest.mouseRelease(self.window.canvas, Qt.MouseButton.LeftButton, pos=self.point(0, 0))
        self.assertIsNotNone(self.window.project.render(0, first).getbbox())
        self.assertIsNone(self.window.project.render(0, second).getbbox())
        self.click(1, 1)
        self.window.select_group(first)
        self.window.undo()
        self.assertEqual(self.window.project.active_group, second)
        self.assertIsNone(self.window.project.render(0, second).getbbox())
        self.window.undo()
        self.assertEqual(self.window.project.active_group, first)
        self.assertIsNone(self.window.project.render(0, first).getbbox())
        self.window.redo()
        self.assertIsNotNone(self.window.project.render(0, first).getbbox())

    def test_group_spatial_blocking_toggle_switch_undo_and_copy(self):
        project = Project(4, "eight", "detail")
        first = project.active_group
        second = project.add_group("普通组")
        self.window.install_project(project)
        panel = self.window.group_panel
        self.click(0, 0)
        self.assertTrue(panel.spatial_blocking.isEnabled())
        panel.spatial_blocking.click()
        self.assertTrue(project.groups[first].spatial_blocking)
        self.assertTrue(project.dirty)
        self.window.select_group(second)
        self.assertFalse(panel.spatial_blocking.isChecked())
        self.window.undo()
        self.assertEqual(project.active_group, first)
        self.assertFalse(panel.spatial_blocking.isChecked())
        self.window.redo()
        self.assertTrue(panel.spatial_blocking.isChecked())
        with patch("ctm_painter.group_panel.QInputDialog.getText", return_value=("阻挡组副本", True)):
            panel.duplicate()
        self.assertTrue(project.current_group.spatial_blocking)
        self.assertTrue(panel.spatial_blocking.isChecked())
        self.window.select_group(second)
        self.assertFalse(panel.spatial_blocking.isChecked())

    def test_group_layout_survives_settings_change_and_clear(self):
        self.window.install_project(Project(4, "four", "detail"))
        panel = self.window.group_panel
        with patch("ctm_painter.group_panel.QInputDialog.getText", return_value=("侧面", True)):
            panel.create()
        second = self.window.project.active_group
        panel.mode.setCurrentIndex(panel.mode.findData("top_sides"))
        panel.face_combos["north"].setCurrentIndex(panel.face_combos["north"].findData(second))
        faces = self.window.project.face_groups.copy()
        self.window.size_combo.setCurrentIndex(self.window.size_combo.findData(8))
        self.assertEqual(self.window.project.face_groups, faces)
        self.assertEqual(self.window.project.size, 8)
        self.click(0, 0)
        with patch.object(self.window, "maybe_save", return_value=True):
            self.window.clear_canvas()
        self.assertEqual(self.window.project.face_groups, faces)
        self.assertEqual(len(self.window.project.groups), 2)
        self.assertIsNone(self.window.project.render(0, second).getbbox())
        self.assertFalse(self.window.project.started)

    def test_preview_can_switch_groups_and_jump_to_group_texture(self):
        self.window.install_project(Project(4, "four", "detail"))
        project = self.window.project
        first = project.active_group
        second = project.add_group("蓝色组")
        project.groups[second].stacks["0"][0].image = Image.new("RGBA", (4, 4), "blue")
        dialog = PreviewDialog(project, self.window)
        dialog.select_group.connect(self.window.select_group)
        dialog.select_pattern.connect(self.window.select_pattern)
        dialog.group_combo.setCurrentIndex(dialog.group_combo.findData(second))
        self.assertEqual(project.active_group, first)
        atlas = dialog.tabs.widget(0).widget()
        self.assertEqual(atlas.images[0].pixelColor(0, 0).name(), "#0000ff")
        dialog.choose(0)
        self.assertEqual(project.active_group, second)
        self.assertEqual(project.active, "0")

    def test_create_mode_draws_and_exports_from_fixed_grid(self):
        dialog = ProjectDialog(Project(16, "four", "detail"), self.window)
        dialog.mode.setCurrentIndex(dialog.mode.findData("create"))
        self.assertFalse(dialog.kind.isEnabled())
        self.assertIn("47", dialog.summary.text())
        self.window.install_project(dialog.create_project())
        self.window.resize(1040, 680)
        self.app.processEvents()
        self.assertEqual((self.window.width(), self.window.height()), (1040, 680))
        self.assertFalse(self.window.kind_combo.isEnabled())
        grid = self.window.create_grid
        self.assertEqual(self.window.texture_tabs.currentWidget(), self.window.create_scroll)
        self.assertEqual((grid.rows, grid.columns, len(grid.slots)), (8, 8, 47))
        self.assertGreaterEqual(self.window.create_scroll.viewport().height(), grid.minimumHeight())
        tabs = self.window.texture_tabs.tabBar()
        self.assertLess(tabs.tabRect(self.window.create_tab_index).right(), tabs.width())
        QTest.mouseClick(grid, Qt.MouseButton.LeftButton, pos=QPoint(grid.cell_width * 4 + 5, 5))
        self.assertEqual(self.window.project.active, "0")
        QTest.mouseClick(grid, Qt.MouseButton.LeftButton, pos=QPoint(grid.cell_width * 4 + 5, grid.cell_height + 5))
        self.assertEqual(self.window.project.active, "137")
        self.assertIn("第 2 行", self.window.pattern_title.text())
        self.click(0, 0)
        self.assertFalse(self.window.mode_combo.isEnabled())
        self.window.complete_stage()
        self.assertEqual(self.window.project.active, "76")
        output = Path(self.directory.name) / "ctm.png"
        with patch("ctm_painter.app.QFileDialog.getSaveFileName", return_value=(str(output), "PNG")):
            self.window.export_create_png()
        with Image.open(output) as sheet:
            self.assertEqual(sheet.size, (128, 128))
            self.assertEqual(sheet.getpixel((64, 16)), (131, 203, 162, 255))
            self.assertEqual(sheet.getpixel((64, 0)), (0, 0, 0, 0))
        preview = PreviewDialog(self.window.project, self.window)
        atlas = preview.tabs.widget(0).widget()
        self.assertEqual(atlas.slots[12].mask, 137)
        self.assertNotIn(4, atlas.slots)

    def test_selection_shortcuts_preserve_layer_pixels_and_reuse_pending_template(self):
        self.addCleanup(self.app.clipboard().clear)
        project = Project(8, "four", "detail")
        self.window.install_project(project)
        project.layers[0] = Image.new("RGBA", (8, 8), "blue")
        image = Image.new("RGBA", (8, 8))
        image.putpixel((2, 2), (175, 75, 50, 100))
        self.window.layer_panel.add(image, "装饰")
        canvas = self.window.canvas
        canvas.setFocus()
        QTest.keyClick(canvas, Qt.Key.Key_M)
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=self.point(3, 3))
        QTest.mouseMove(canvas, self.point(2, 2))
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=self.point(2, 2))
        self.assertEqual(canvas.selection, (2, 2, 4, 4))
        QTest.keyClick(canvas, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(project.pending), 1)
        selected = project.pending[0]
        self.assertEqual(selected.image.size, (2, 2))
        self.assertEqual(selected.image.getpixel((0, 0)), (175, 75, 50, 100))
        self.assertEqual(selected.image.getpixel((1, 1)), (0, 0, 0, 0))
        self.assertEqual(clipboard_image().tobytes(), selected.image.tobytes())
        QTest.keyClick(canvas, Qt.Key.Key_X, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(project.pending), 2)
        self.assertIsNone(project.active_image.getchannel("A").getbbox())
        self.assertEqual(project.layers[0].getpixel((2, 2)), (0, 0, 255, 255))
        self.window.undo()
        self.assertEqual(project.active_image.tobytes(), image.tobytes())
        self.window.redo()
        capture = project.pending[-1]
        with patch("ctm_painter.app.QInputDialog.getText", return_value=("选区模板", True)):
            self.window.pending_panel.asset_menu.menu().actions()[0].trigger()
        template = self.window.library.items()[0]
        self.assertEqual(template.name, "选区模板")
        self.assertEqual(template.image.tobytes(), capture.image.tobytes())
        dialog = TemplateDialog(project, self.window.library, self.window)
        dialog.clipboard_button.click()
        self.assertEqual(clipboard_image().tobytes(), capture.image.tobytes())
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=self.point(7, 0))
        QTest.keyClick(canvas, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(project.active_image.getpixel((7, 0)), (175, 75, 50, 100))
        self.assertEqual(project.active_image.getpixel((0, 0)), (0, 0, 0, 0))
        self.window.select_pattern(1)
        self.assertIsNone(canvas.selection)

    def test_pending_colors_are_saved_and_selected(self):
        image = Image.new("RGBA", (3, 1), (255, 0, 0, 255))
        image.putpixel((1, 0), (0, 0, 255, 230))
        image.putpixel((2, 0), (0, 255, 0, 0))
        pending = PendingImage("配色图.png", image)
        self.window.project.pending.append(pending)
        self.window.refresh_pending(pending.uid)
        with patch("ctm_painter.app.QInputDialog.getInt", return_value=(6, True)), \
             patch("ctm_painter.app.PaletteEditor.exec", return_value=QDialog.DialogCode.Accepted):
            self.window.pending_panel.asset_menu.menu().actions()[1].trigger()
        current = self.window.selected_card()
        self.assertEqual(current["name"], "配色图")
        self.assertEqual(current["colors"], ["#FF0000", "#0000FF"])
        self.assertIn(pending, self.window.project.pending)

    def test_animation_controls_update_the_active_layer_and_history(self):
        self.window.install_project(Project(4, "four", "detail"))
        self.window.add_texture_layer()
        panel = self.window.layer_panel
        row = panel.rows[self.window.project.active_layer.uid]
        self.assertFalse(row.ticks.isEnabled())
        row.animated.click()
        self.assertTrue(row.ticks.isEnabled())
        row.ticks.setValue(15)
        row.ticks.editingFinished.emit()
        self.assertEqual(self.window.project.active_layer.ticks, 15)
        self.window.undo()
        self.assertEqual(row.ticks.value(), 1)
        self.window.undo()
        self.assertFalse(row.animated.isChecked())
        self.window.redo()
        self.assertTrue(row.animated.isChecked())

    def test_extracted_palette_can_create_group_without_losing_colors(self):
        pending = PendingImage("色彩参考.png", Image.new("RGBA", (2, 2), "#AABBCC"))
        self.window.project.pending.append(pending)
        self.window.refresh_pending(pending.uid)

        def save_in_new_group(editor):
            editor.new_group_button.click()
            self.assertEqual(editor.name.text(), "色彩参考")
            self.assertEqual(editor.values()[2], ["#AABBCC"])
            return QDialog.DialogCode.Accepted

        with patch("ctm_painter.app.QInputDialog.getInt", return_value=(4, True)), \
             patch("ctm_painter.palette_dialog.QInputDialog.getText", return_value=("新主题", True)), \
             patch("ctm_painter.app.PaletteEditor.exec", new=save_in_new_group):
            self.window.pending_panel.asset_menu.menu().actions()[1].trigger()
        self.assertEqual(self.window.palette_group.currentText(), "新主题")
        self.assertEqual(self.window.selected_card()["colors"], ["#AABBCC"])

    def test_layer_batch_selection_and_explicit_frame_order(self):
        project = Project(4, "four", "detail")
        self.window.install_project(project)
        self.window.resize(1480, 1080)
        panel = self.window.layer_panel
        panel.new_frame.setChecked(True)
        for color in ("red", "green", "blue"):
            panel.add(Image.new("RGBA", (4, 4), color))
        self.window.texture_tabs.setCurrentIndex(1)
        QTest.qWait(40)
        view = panel.list
        viewport = view.viewport()

        def point(index):
            return view.visualItemRect(view.item(index)).topLeft() + QPoint(67, 16)

        QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=point(0))
        QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, pos=point(2))
        self.assertEqual(len(panel.selected_ids()), 3)
        row = panel.rows[project.active_layer.uid]
        row.opacity.setValue(70)
        row.opacity.editingFinished.emit()
        self.assertEqual([layer.opacity for layer in project.stacks["0"]], [100, 70, 70, 70])
        self.window.undo()
        self.assertEqual([layer.opacity for layer in project.stacks["0"]], [100, 100, 100, 100])
        QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier, pos=point(1))
        self.assertEqual(len(panel.selected_ids()), 2)
        QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=point(0))
        QTest.mouseMove(viewport, point(2))
        QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=point(2))
        self.assertEqual(len(panel.selected_ids()), 3)
        QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=point(0))
        stack = project.stacks["0"]
        for layer, order in zip(stack[1:], (2, 3, 1)):
            row = panel.rows[layer.uid]
            row.frame_order.setValue(order)
            row.frame_order.editingFinished.emit()
        self.assertEqual(project.frame_layers("0"), [stack[3], stack[1], stack[2]])
        self.assertEqual(project.render(0).getpixel((0, 0)), (0, 0, 255, 255))
        path = Path(self.directory.name) / "ordered.ctmp"
        project.save(path)
        restored = Project.load(path)
        self.assertEqual(restored.metadata()["version"], 5)
        self.assertEqual([layer.frame_order for layer in restored.frame_layers("0")], [1, 2, 3])

    def test_workspace_menu_docking_visibility_and_restore(self):
        window = self.window
        workspace = window.workspace
        tool = workspace.sections["brush"]
        tool.toggle.click()
        self.assertTrue(tool.collapsed)
        tool.location.menu().actions()[2].trigger()
        self.assertEqual(workspace.locations["brush"], "bottom")
        self.assertTrue(window.bottom_workspace.isVisible())
        tool.location.menu().actions()[-1].trigger()
        self.assertEqual(workspace.locations["brush"], "floating")
        self.assertTrue(workspace.floating["brush"].isVisible())
        workspace.floating["brush"].close()
        self.assertEqual(workspace.locations["brush"], "bottom")
        workspace.move("palette", "right")
        window.workspace_actions["right"].trigger()
        self.assertFalse(window.right_workspace.isVisible())
        self.assertFalse(window.palette_group.isVisible())
        window.workspace_options["grid"].trigger()
        self.assertFalse(window.canvas.show_grid)
        workspace.save()
        workspace.restore(defaults=True)
        self.assertTrue(window.right_workspace.isVisible())
        self.assertTrue(window.canvas.show_grid)
        self.assertEqual(set(workspace.locations.values()), {"left"})
        self.assertFalse(tool.collapsed)
        workspace.move("images", "floating")
        workspace.save()
        workspace.move("images", "left")
        workspace.restore()
        self.assertEqual(workspace.locations["images"], "floating")
        self.assertTrue(workspace.floating["images"].isVisible())
        workspace.restore(defaults=True)
        self.assertFalse(workspace.floating)

    def test_home_selection_opens_independent_projects_and_saves_both(self):
        folder = Path(self.directory.name)
        paths = [folder / f"方块{index}.ctmp" for index in range(2)]
        for index, path in enumerate(paths):
            project = Project(4, "four", "detail", block_id=f"block_{index}")
            project.save(path)
        window = self.window
        window.show_home()
        self.assertFalse(window.bundle_action.isEnabled())
        with patch("ctm_painter.app.QFileDialog.getOpenFileNames", return_value=([str(path) for path in paths], "")):
            window.home_page.add_requested.emit()
        gallery = window.home_page.gallery
        self.assertEqual(gallery.count(), 2)
        self.assertFalse(gallery.item(0).icon().isNull())
        for index in range(gallery.count()):
            QTest.mouseClick(gallery.viewport(), Qt.MouseButton.LeftButton,
                             pos=gallery.visualItemRect(gallery.item(index)).center())
        self.assertEqual(len(window.home_page.selected_paths()), 2)
        window.home_page.edit_button.click()
        self.assertIs(window.pages.currentWidget(), window.editor_page)
        self.assertEqual(window.document_tabs.count(), 2)
        window.choose_color("#FF0000")
        self.click(1, 1)
        window.document_tabs.setCurrentIndex(1)
        self.assertFalse(window.history.undo_stack)
        window.choose_color("#0000FF")
        self.click(1, 1)
        window.autosave()
        self.assertTrue(all(window.recovery_file(document).is_file() for document in window.documents))
        window.document_tabs.setCurrentIndex(0)
        window.undo()
        self.assertIsNone(window.project.render(0).getbbox())
        window.redo()
        self.assertTrue(window.save_all_projects())
        self.assertEqual(Project.load(paths[0]).render(0).getpixel((1, 1)), (255, 0, 0, 255))
        self.assertEqual(Project.load(paths[1]).render(0).getpixel((1, 1)), (0, 0, 255, 255))
        self.assertFalse(any(window.recovery_file(document).exists() for document in window.documents))
        window.show_home()
        self.assertEqual(window.home_page.recent.count(), 2)
        with patch.object(window, "export_many") as export:
            window.home_page.export_button.click()
            self.assertEqual(len(export.call_args.args[0]), 2)
        item = window.home_page.gallery.item(0)
        window.home_page.gallery.itemDoubleClicked.emit(item)
        self.assertIs(window.pages.currentWidget(), window.editor_page)
        self.assertEqual(len(window.documents), 2)

    def test_joint_export_dialog_builds_single_zip_using_temporary_ids(self):
        window = self.window
        from PySide6.QtWidgets import QDialogButtonBox, QLineEdit
        first = Project(4, "four", "detail")
        second = Project(4, "four", "detail")
        output = Path(self.directory.name) / "joint.zip"

        def accept(dialog):
            fields = dialog.findChildren(QLineEdit)
            fields[1].setText("a_block")
            fields[3].setText("b_block")
            controls = dialog.findChild(QDialogButtonBox)
            controls.button(QDialogButtonBox.StandardButton.Ok).click()
            return dialog.result()

        with patch("ctm_painter.app.QDialog.exec", new=accept), \
             patch("ctm_painter.app.QFileDialog.getSaveFileName", return_value=(str(output), "")), \
             patch("ctm_painter.app.QMessageBox.information"):
            window.export_many([first, second])
            deadline = time.monotonic() + 10
            while window.export_worker is not None and time.monotonic() < deadline:
                QTest.qWait(10)
        self.assertIsNone(window.export_worker)
        self.assertEqual(first.block_id, "connected_block")
        self.assertEqual(second.block_id, "connected_block")
        with zipfile.ZipFile(output) as archive:
            self.assertIn("assets/examplemod/models/block/a_block/a_block.json", archive.namelist())
            self.assertIn("assets/examplemod/models/block/b_block/b_block.json", archive.namelist())

if __name__ == "__main__":
    unittest.main()
