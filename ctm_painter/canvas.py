"""Pixel-perfect canvas with union-mask strokes and nondestructive previews."""
from __future__ import annotations

import math

from PIL import Image, ImageChops, ImageDraw
from PySide6.QtCore import QByteArray, QMimeData, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QApplication, QWidget

from .project import Project, decode_image, png_bytes


def qimage(image: Image.Image) -> QImage:
    rgba = image.convert("RGBA")
    return QImage(rgba.tobytes(), rgba.width, rgba.height, rgba.width * 4,
                  QImage.Format.Format_RGBA8888).copy()


def copy_image_to_clipboard(image: Image.Image):
    mime = QMimeData()
    mime.setImageData(qimage(image))
    mime.setData("image/png", QByteArray(png_bytes(image)))
    QApplication.clipboard().setMimeData(mime)


def clipboard_image() -> Image.Image | None:
    clipboard = QApplication.clipboard()
    mime = clipboard.mimeData()
    if mime and mime.hasFormat("image/png"):
        return decode_image(bytes(mime.data("image/png")))
    image = clipboard.image()
    if image.isNull():
        return None
    if image.width() * image.height() > 16_777_216:
        raise ValueError("剪贴板图片过大")
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    return Image.frombytes("RGBA", (rgba.width(), rgba.height()), bytes(rgba.constBits()),
                           "raw", "RGBA", rgba.bytesPerLine())


def checker(painter: QPainter, rect: QRectF, cell: float = 12):
    painter.fillRect(rect, QColor("#303940"))
    painter.save()
    painter.setClipRect(rect)
    visible = rect.intersected(QRectF(painter.viewport()))
    first_row = max(0, math.floor((visible.top() - rect.top()) / cell))
    first_column = max(0, math.floor((visible.left() - rect.left()) / cell))
    last_row = math.ceil((visible.bottom() - rect.top()) / cell)
    last_column = math.ceil((visible.right() - rect.left()) / cell)
    for row in range(first_row, last_row):
        for column in range(first_column, last_column):
            if (row + column) % 2 == 0:
                painter.fillRect(QRectF(rect.x() + column * cell, rect.y() + row * cell, cell, cell),
                                 QColor("#3a454d"))
    painter.restore()


def composite_stroke(before: Image.Image, mask: Image.Image, color: str,
                     opacity: int, erase: bool = False) -> Image.Image:
    """Apply opacity once per covered pixel, including intersecting stroke segments."""
    alpha = mask.point([round(value * opacity / 100) for value in range(256)])
    if erase:
        result = before.copy()
        result.putalpha(ImageChops.multiply(before.getchannel("A"), ImageChops.invert(alpha)))
        return result
    overlay = Image.new("RGBA", before.size, color)
    overlay.putalpha(alpha)
    return Image.alpha_composite(before, overlay)


def line_points(start: tuple[int, int], end: tuple[int, int]):
    """Integer Bresenham interpolation keeps fast strokes continuous."""
    x, y = start
    target_x, target_y = end
    dx = abs(target_x - x)
    dy = -abs(target_y - y)
    sx = 1 if x < target_x else -1
    sy = 1 if y < target_y else -1
    error = dx + dy
    while True:
        yield x, y
        if (x, y) == end:
            break
        twice = 2 * error
        if twice >= dy:
            error += dy
            x += sx
        if twice <= dx:
            error += dx
            y += sy


class PixelCanvas(QWidget):
    edited = Signal(str, object, object)
    color_picked = Signal(str)
    position_changed = Signal(str)
    zoom_changed = Signal(int)

    def __init__(self, project: Project, parent=None):
        super().__init__(parent)
        self.project = project
        self.color = "#83CBA2"
        self.opacity = 100
        self.brush_size = 1
        self.tool = "brush"
        self.show_grid = True
        self.show_base = True
        self.reference_mode = "side"
        self.reference_opacity = 30
        self.scale = 24.0
        self.auto_fit = True
        self.pan = QPointF()
        self.hover_pixel: tuple[int, int] | None = None
        self._selection: tuple[int, int, int, int] | None = None
        self._selection_key: tuple[str, str] | None = None
        self._selection_start: tuple[int, int] | None = None
        self._before: Image.Image | None = None
        self._working: Image.Image | None = None
        self._mask: Image.Image | None = None
        self._last: tuple[int, int] | None = None
        self._stroke_key = "base"
        self._panning = False
        self._space = False
        self._last_mouse = QPointF()
        self._cache_key = None
        self._cache_image = QImage()
        self.setMinimumSize(320, 320)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

    @property
    def bounds(self) -> QRectF:
        side = self.project.size * self.scale
        return QRectF((self.width() - side) / 2 + self.pan.x(),
                      (self.height() - side) / 2 + self.pan.y(), side, side)

    def set_project(self, project: Project):
        self.cancel_stroke()
        self.project = project
        self.clear_selection()
        self.pan = QPointF()
        self.fit()
        self.invalidate()

    def invalidate(self):
        if self._selection_key != (self.project.active_group, self.project.edit_key):
            self._selection = self._selection_start = self._selection_key = None
        self._cache_key = None
        self.update()

    @property
    def selection(self) -> tuple[int, int, int, int] | None:
        if self._selection_key == (self.project.active_group, self.project.edit_key):
            return self._selection
        return None

    def clear_selection(self):
        self._selection = self._selection_start = self._selection_key = None
        self.update()

    def update_selection(self, point: tuple[int, int]):
        start_x, start_y = self._selection_start
        x, y = (max(0, min(self.project.size - 1, coordinate)) for coordinate in point)
        self._selection = (min(start_x, x), min(start_y, y), max(start_x, x) + 1, max(start_y, y) + 1)

    def fit(self):
        self.auto_fit = True
        self.pan = QPointF()
        self.scale = max(1, min(96, math.floor((min(self.width(), self.height()) - 64) / self.project.size)))
        self.zoom_changed.emit(round(self.scale * 100))
        self.update()

    def set_zoom(self, percentage: int):
        self.auto_fit = False
        self.scale = max(1, min(128, percentage / 100))
        self.zoom_changed.emit(round(self.scale * 100))
        self.update()

    def resizeEvent(self, event):
        if self.auto_fit:
            self.fit()
        super().resizeEvent(event)

    def image_at_cursor(self) -> Image.Image:
        return self.project.canvas_image(self._working, self.show_base)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#171d22"))
        rect = self.bounds
        checker(painter, rect, max(6, min(24, self.scale * 2)))
        cache_key = (self.project.revision, self.project.edit_key, self.show_base)
        if self._working is not None:
            image = qimage(self.image_at_cursor())
        else:
            if self._cache_key != cache_key:
                self._cache_image = qimage(self.image_at_cursor())
                self._cache_key = cache_key
            image = self._cache_image
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.drawImage(rect, image)
        if self.reference_mode == "overlay" and self.project.reference is not None:
            painter.setOpacity(self.reference_opacity / 100)
            painter.drawImage(rect, qimage(self.project.reference))
            painter.setOpacity(1)
        if self.show_grid and self.scale >= 7:
            painter.setPen(QPen(QColor(12, 19, 23, 100), 1))
            for pixel in range(1, self.project.size):
                x = rect.x() + pixel * self.scale
                y = rect.y() + pixel * self.scale
                painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        painter.setPen(QPen(QColor("#667e8b"), 1))
        painter.drawRect(rect)
        if self.selection:
            x0, y0, x1, y1 = self.selection
            box = QRectF(rect.x() + x0 * self.scale, rect.y() + y0 * self.scale,
                         (x1 - x0) * self.scale, (y1 - y0) * self.scale)
            painter.fillRect(box, QColor(116, 197, 159, 45))
            painter.setPen(QPen(QColor("#10181f"), 3))
            painter.drawRect(box)
            painter.setPen(QPen(QColor("#c4f3dc"), 1, Qt.PenStyle.DashLine))
            painter.drawRect(box)
        if self.hover_pixel is not None and self.tool in ("brush", "eraser") and not self._panning:
            x, y = self.hover_pixel
            half = self.brush_size // 2
            cursor = QRectF(rect.x() + (x - half) * self.scale, rect.y() + (y - half) * self.scale,
                            self.brush_size * self.scale, self.brush_size * self.scale)
            painter.save()
            painter.setClipRect(rect)
            painter.setPen(QPen(QColor("#10181f"), 3))
            painter.drawRect(cursor)
            painter.setPen(QPen(QColor("#e5f5f2"), 1))
            painter.drawRect(cursor)
            painter.restore()

    def pixel(self, position: QPointF) -> tuple[int, int]:
        rect = self.bounds
        return (math.floor((position.x() - rect.x()) / self.scale),
                math.floor((position.y() - rect.y()) / self.scale))

    def inside(self, pixel: tuple[int, int]) -> bool:
        return 0 <= pixel[0] < self.project.size and 0 <= pixel[1] < self.project.size

    def mousePressEvent(self, event: QMouseEvent):
        self.setFocus()
        if event.button() == Qt.MouseButton.MiddleButton or self._space:
            self._panning = True
            self._last_mouse = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        point = self.pixel(event.position())
        if not self.inside(point):
            if self.tool == "selection" and event.button() == Qt.MouseButton.LeftButton:
                self.clear_selection()
            return
        if event.button() == Qt.MouseButton.RightButton or self.tool == "picker" or event.modifiers() & Qt.KeyboardModifier.AltModifier:
            rgb = self.image_at_cursor().getpixel(point)
            self.color_picked.emit("#%02X%02X%02X" % rgb[:3])
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self.tool == "selection":
            self._selection_key = (self.project.active_group, self.project.edit_key)
            self._selection_start = point
            self.update_selection(point)
            self.update()
            return
        self._stroke_key = self.project.edit_key
        self._before = self.project.active_image.copy()
        self._mask = Image.new("L", self._before.size)
        self._last = point
        if self.tool == "fill":
            target = self._before.getpixel(point)
            # Flood-fill a separate marker image, preserving the original RGBA values.
            marker = self._before.copy()
            sentinel = tuple((channel + 127) % 256 for channel in target)
            ImageDraw.floodfill(marker, point, sentinel, thresh=0)
            original_pixels = self._before.load()
            marker_pixels = marker.load()
            mask_pixels = self._mask.load()
            for y in range(self.project.size):
                for x in range(self.project.size):
                    if marker_pixels[x, y] != original_pixels[x, y]:
                        mask_pixels[x, y] = 255
            self._working = composite_stroke(self._before, self._mask, self.color, self.opacity)
            self.finish_stroke()
        else:
            self.paint_segment(point)

    def paint_segment(self, point: tuple[int, int]):
        if self._before is None or self._mask is None:
            return
        drawing = ImageDraw.Draw(self._mask)
        half = self.brush_size // 2
        for x, y in line_points(self._last or point, point):
            drawing.rectangle((x - half, y - half, x - half + self.brush_size - 1,
                               y - half + self.brush_size - 1), fill=255)
        self._working = composite_stroke(self._before, self._mask, self.color, self.opacity, self.tool == "eraser")
        self._last = point
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent):
        point = self.pixel(event.position())
        self.hover_pixel = point if self.inside(point) else None
        self.position_changed.emit(f"X {point[0]}  Y {point[1]}" if self.inside(point) else "")
        if self._panning:
            self.auto_fit = False
            self.pan += event.position() - self._last_mouse
            self._last_mouse = event.position()
        elif self._before is not None:
            self.paint_segment(point)
        elif self._selection_start is not None:
            self.update_selection(point)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if self._panning:
            self._panning = False
            self.unsetCursor()
        elif event.button() == Qt.MouseButton.LeftButton:
            if self._selection_start is not None:
                self.update_selection(self.pixel(event.position()))
                self._selection_start = None
            self.finish_stroke()

    def finish_stroke(self):
        if self._before is not None and self._working is not None:
            key, before, after = self._stroke_key, self._before, self._working
            self.cancel_stroke()
            self.edited.emit(key, before.copy(), after.copy())
        self.cancel_stroke()

    def cancel_stroke(self):
        self._before = None
        self._working = None
        self._mask = None
        self._last = None
        self.invalidate()

    def leaveEvent(self, event):
        self.hover_pixel = None
        self.position_changed.emit("")
        self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event: QWheelEvent):
        old_scale = self.scale
        factor = 1.25 if event.angleDelta().y() > 0 else .8
        new_scale = max(1, min(128, self.scale * factor))
        center = QPointF(self.width() / 2, self.height() / 2)
        self.pan = event.position() - center - (event.position() - center - self.pan) * (new_scale / old_scale)
        self.scale = new_scale
        self.auto_fit = False
        self.zoom_changed.emit(round(self.scale * 100))
        self.update()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Space:
            self._space = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif event.key() == Qt.Key.Key_Escape:
            self.cancel_stroke()
            self.clear_selection()
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key.Key_Space:
            self._space = False
            if not self._panning:
                self.unsetCursor()
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self._space = False
        self._panning = False
        self._selection_start = None
        self.unsetCursor()
        self.finish_stroke()
        super().focusOutEvent(event)
