"""Window layout and plot for the CFRP thermal monitor."""

from collections import deque
import math
import os
from pathlib import Path

from PyQt5 import QtCore as C, QtGui as G, QtWidgets as W

SERIES = (("设定温度", "#1760ad"), ("区域平均", "#007b70"),
          ("区域最高", "#ac481c"), ("区域最低", "#7548a1"))
MAX_TRACE_GAP = 3.0


def setup_app(app):
    families = set(G.QFontDatabase().families())
    if "Microsoft YaHei UI" not in families and os.name == "nt":
        font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"
        if font.is_file():
            G.QFontDatabase.addApplicationFont(str(font))
            families = set(G.QFontDatabase().families())
    for name in ("Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC"):
        if name in families:
            font = G.QFont(name)
            font.setPixelSize(14)
            app.setFont(font)
            break
    app.setStyleSheet(STYLE)


def label(text, name=""):
    item = W.QLabel(text)
    item.setObjectName(name)
    return item


class ImageView(W.QLabel):
    region_chosen = C.pyqtSignal(tuple)

    def __init__(self):
        super().__init__("等待红外热像")
        self.setObjectName("thermalView")
        self.setMinimumSize(270, 220)
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Expanding)
        self.setAlignment(C.Qt.AlignCenter)
        self.original = None
        self.region = None
        self.selecting = False
        self.anchor = self.corner = None

    def clear_frame(self):
        self.original = None
        self.region = None
        self.select_region(False)
        self.setText("等待红外热像")

    def set_frame(self, rgb):
        h, w = rgb.shape[:2]
        image = G.QImage(rgb.data, w, h, rgb.strides[0], G.QImage.Format_RGB888).copy()
        self.original = G.QPixmap.fromImage(image)
        self.refresh()

    def refresh(self):
        if self.original is not None:
            scale = self.devicePixelRatioF()
            bounds = self.contentsRect().size()
            pixels = C.QSize(int(bounds.width() * scale), int(bounds.height() * scale))
            fitted = self.original.scaled(pixels, C.Qt.KeepAspectRatio, C.Qt.SmoothTransformation)
            fitted.setDevicePixelRatio(scale)
            self.setPixmap(fitted)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh()

    def frame_rect(self):
        pixmap = self.pixmap()
        if pixmap is None or pixmap.isNull():
            return C.QRect()
        size = pixmap.size() / pixmap.devicePixelRatioF()
        return W.QStyle.alignedRect(self.layoutDirection(), self.alignment(), size, self.contentsRect())

    def set_region(self, region):
        if region != self.region:
            self.region = region
            self.update()

    def select_region(self, enabled):
        self.selecting = enabled
        self.anchor = self.corner = None
        self.setCursor(C.Qt.CrossCursor if enabled else C.Qt.ArrowCursor)
        self.update()

    def image_point(self, point):
        rect = self.frame_rect()
        x = round((point.x()-rect.x()) * self.original.width()/rect.width())
        y = round((point.y()-rect.y()) * self.original.height()/rect.height())
        return max(0, min(x, self.original.width())), max(0, min(y, self.original.height()))

    def draft_region(self):
        if self.anchor is None or self.corner is None:
            return None
        x, y = self.anchor
        right, bottom = self.corner
        return min(x, right), min(y, bottom), abs(right-x), abs(bottom-y)

    def mousePressEvent(self, event):
        if self.selecting and event.button() == C.Qt.LeftButton and self.frame_rect().contains(event.pos()):
            self.anchor = self.corner = self.image_point(event.pos())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.anchor is not None:
            self.corner = self.image_point(event.pos())
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == C.Qt.LeftButton and self.anchor is not None:
            self.corner = self.image_point(event.pos())
            region = self.draft_region()
            self.anchor = self.corner = None
            if region[2] > 0 and region[3] > 0:
                self.select_region(False)
                self.region_chosen.emit(region)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        draft = self.draft_region()
        region = draft if draft is not None else self.region
        rect = self.frame_rect()
        if region is None or rect.isEmpty():
            return
        x, y, width, height = region
        sx, sy = rect.width()/self.original.width(), rect.height()/self.original.height()
        box = C.QRectF(rect.x()+x*sx, rect.y()+y*sy, width*sx, height*sy)
        painter = G.QPainter(self)
        painter.setClipRect(rect)
        painter.setPen(G.QPen(G.QColor("#17222b"), 4))
        painter.drawRect(box)
        painter.setPen(G.QPen(G.QColor("#ffe278" if draft is not None else "#63ff8e"), 2))
        painter.drawRect(box)


class TemperatureChart(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(385, 255)
        self.stages = ()
        self.points = deque(maxlen=54000)
        self.running = False

    def reset_run(self):
        self.points.clear()
        self.update()

    def append(self, elapsed, stats, target=None):
        self.points.append((elapsed, stats, target))
        self.update()

    def paintEvent(self, event):
        painter = G.QPainter(self)
        painter.setRenderHint(G.QPainter.Antialiasing)
        font = painter.font()
        font.setPixelSize(13)
        painter.setFont(font)
        plot = C.QRectF(50, 30, self.width() - 76, self.height() - 76)
        steps_end = sum(s for _, s in self.stages)
        elapsed = self.points[-1][0] if self.points else 0
        # Preview the full plan before a run; expand with actual elapsed time
        # so the early live trace is readable even for multi-hour plans.
        span = (max(60, math.ceil((elapsed + 10)/30)*30) if self.points or self.running
                else max(60, steps_end))
        temperatures = [float(t) for t, _ in self.stages]
        actual_targets = []
        for seconds, stats, target in self.points:
            if stats is not None:
                temperatures.append(stats[1])
            if target is not None:
                actual_targets.append((seconds, target))
                temperatures.append(target)
        upper = max(20, 10*math.ceil((max(temperatures, default=80)+5)/10))

        def coords(seconds, degrees):
            return C.QPointF(plot.left() + seconds * plot.width()/span,
                             plot.bottom() - degrees*plot.height()/upper)

        painter.setPen(G.QColor("#485a6c"))
        painter.drawText(6, 15, "温度 / °C")
        for index in range(6):
            temperature = upper*index/5
            y = coords(0, temperature).y()
            painter.setPen(G.QPen(G.QColor("#e1e9ef")))
            painter.drawLine(C.QPointF(plot.left(), y), C.QPointF(plot.right(), y))
            painter.setPen(G.QColor("#526577"))
            painter.drawText(C.QRectF(0, y-9, 41, 18), C.Qt.AlignRight | C.Qt.AlignVCenter, f"{temperature:g}")
            seconds = span*index/5
            x = coords(seconds, 0).x()
            painter.drawText(C.QRectF(x-22, plot.bottom()+6, 44, 18), C.Qt.AlignCenter, f"{seconds:.0f}")
        painter.setPen(G.QColor("#8294a3"))
        painter.drawLine(plot.topLeft(), plot.bottomLeft())
        painter.drawLine(plot.bottomLeft(), plot.bottomRight())
        painter.drawText(C.QRectF(plot.left(), plot.bottom()+22, plot.width(), 18), C.Qt.AlignCenter, "时间 / s")
        painter.save()
        painter.setClipRect(plot)
        painter.setPen(G.QPen(G.QColor(SERIES[0][1]), 2, C.Qt.DashLine))
        if actual_targets:
            previous = actual_targets[0][1]
            target = G.QPainterPath(coords(0, previous))
            for seconds, temperature in actual_targets:
                if temperature != previous:
                    target.lineTo(coords(seconds, previous))
                    target.lineTo(coords(seconds, temperature))
                    previous = temperature
            target.lineTo(coords(actual_targets[-1][0], previous))
            painter.drawPath(target)
        elif self.stages:
            target = G.QPainterPath(coords(0, self.stages[0][0]))
            start = 0
            for temperature, seconds in self.stages:
                target.lineTo(coords(start, temperature))
                start += seconds
                target.lineTo(coords(start, temperature))
                if start >= span:
                    break
            if start < span:
                target.lineTo(coords(span, self.stages[-1][0]))
            painter.drawPath(target)
        for i, (_, color) in enumerate(SERIES[1:]):
            path = G.QPainterPath()
            previous = None
            last = None
            for sec, stats, _ in self.points:
                if stats is None:
                    continue
                last = coords(sec, stats[i])
                if previous is None or sec-previous > MAX_TRACE_GAP:
                    path.moveTo(last)
                else:
                    path.lineTo(last)
                previous = sec
            painter.setPen(G.QPen(G.QColor(color), 1.7))
            painter.setBrush(C.Qt.NoBrush)
            painter.drawPath(path)
            if last is not None:
                painter.setBrush(G.QColor(color))
                painter.drawEllipse(last, 2.4, 2.4)
        painter.restore()


def panel():
    widget = W.QFrame()
    widget.setObjectName("panel")
    layout = W.QVBoxLayout(widget)
    layout.setContentsMargins(16, 13, 16, 13)
    layout.setSpacing(10)
    return widget, layout


STYLE = """
QWidget { color:#152c39; font-size:14px; }
QWidget#root { background:#edf3f5; }
QFrame#header { background:#123440; }
QLabel#title { color:white; font-size:22px; font-weight:700; }
QLabel#headerInfo { color:#c3e5e2; font-size:14px; }
QFrame#panel { background:white; border:1px solid #d8e4e8; border-radius:8px; }
QLabel#heading { font-size:17px; font-weight:700; }
QLabel#muted { color:#526577; }
QLabel#thermalView { background:#142631; color:#d3e1e5; border-radius:5px; }
QPushButton, QComboBox { background:#fff; border:1px solid #b7cbd3; border-radius:4px;
                        padding:6px 10px; min-height:19px; }
QPushButton:hover { background:#e7f3f1; border-color:#589a91; }
QPushButton#primary { color:white; background:#006c60; border-color:#006c60; }
QPushButton:disabled { color:#8a9a9f; background:#f2f6f7; border-color:#dfe8eb; }
QFrame#reading { background:#f1f6f7; border-radius:4px; }
"""

if __name__ == "__main__":
    from run_fotric import main
    raise SystemExit(main())
