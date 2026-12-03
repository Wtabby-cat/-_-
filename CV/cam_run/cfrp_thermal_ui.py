# -*- coding: utf-8 -*-
"""CFRP 感应加热测温界面（静态原型）。"""

import math
import sys

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import (
    QColor, QFont, QFontDatabase, QImage, QLinearGradient,
    QPainter, QPainterPath, QPen, QPolygonF,
)
from PyQt5.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMainWindow, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)


# 名称、显示颜色、示例曲线的终点温度
METRICS = (
    ("平均温度", "#067f7a", 86.4),
    ("最高温度", "#d75129", 94.2),
    ("最低温度", "#3169c4", 78.6),
)

# 示意热像和温标使用同一套颜色
PALETTE = (
    (20, "#100c32"), (30, "#33216e"), (43, "#68148a"),
    (56, "#a32c75"), (68, "#df443f"), (81, "#f87522"),
    (95, "#ffc748"), (106, "#ffe57e"), (120, "#fffae3"),
)

DEMO_SECONDS = 120


def label(text, role=""):
    widget = QLabel(text)
    widget.setObjectName(role)
    return widget


def make_panel(name):
    frame = QFrame()
    frame.setObjectName(name)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(12)
    return frame, layout


def preview_button(text, role):
    button = QPushButton(text)
    button.setObjectName(role)
    button.setEnabled(False)
    button.setToolTip("静态界面预览")
    return button


def demo_frame(width=512, height=320):
    """生成一张内置示意热像，程序运行时无需外部图片。"""
    palette = []
    for (low, first), (high, last) in zip(PALETTE, PALETTE[1:]):
        a = QColor(first).getRgb()[:3]
        b = QColor(last).getRgb()[:3]
        for step in range(high - low):
            t = step / (high - low)
            rgb = bytes(round(x + (y - x) * t) for x, y in zip(a, b))
            palette.append(rgb)
    palette.append(bytes(QColor(PALETTE[-1][1]).getRgb()[:3]))

    pixels = bytearray()
    for row in range(height):
        y = (row + 0.5) / height
        for col in range(width):
            x = (col + 0.5) / width
            slope = 0.035 * (x - 0.5)
            dy = (y - 0.58 + slope) / 0.156

            if -1 <= dy <= 1 and 0.05 < x < 0.95:
                # 管件表面及中部受热带
                radial = math.sqrt(1.0 - dy * dy)
                axial = math.exp(-((x - 0.5) / 0.36) ** 4)
                weave = math.sin(176*x + 96*y) * math.cos(168*x - 92*y)
                temp = 33 + axial * (44 + 16 * radial) + 2.4 * weave
            elif (0.028 < x < 0.09 or 0.91 < x < 0.971) and 0.36 < y < 0.83:
                # 两端夹具
                temp = 32 + 5 * math.cos(70*x) + 3 * math.sin(15*y)
            else:
                temp = 22 + 3.5 * y + 1.6 * math.cos(8*x - 2*y)
                if 0.80 < y < 0.84 and 0.02 < x < 0.98:
                    temp += 4

            index = max(0, min(100, round(temp) - 20))
            pixels.extend(palette[index])

    image = QImage(bytes(pixels), width, height, width * 3, QImage.Format_RGB888)
    return image.copy()


class ThermalView(QWidget):
    """左侧热像显示区。后续接相机时可在这里更新 self.frame。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.frame = demo_frame()
        self.setMinimumSize(280, 180)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)

        bounds = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(bounds, 7, 7)
        painter.setClipPath(clip)
        painter.fillRect(bounds, QColor("#110e2c"))

        # 右边预留温标位置，热像始终等比例缩放。
        space = bounds.adjusted(0, 0, -60, 0)
        scale = min(
            space.width() / self.frame.width(),
            space.height() / self.frame.height(),
        )
        w = self.frame.width() * scale
        h = self.frame.height() * scale
        image_rect = QRectF(
            space.center().x() - w / 2, space.center().y() - h / 2, w, h
        )
        painter.drawImage(image_rect, self.frame)

        def pos(x, y):
            return QPointF(image_rect.left() + x*w, image_rect.top() + y*h)

        # 测温区域轮廓的位置随热像一起缩放。
        cyan = QColor("#53f0db")
        painter.setPen(QPen(cyan, 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF([
            pos(.24, .462), pos(.76, .444),
            pos(.76, .706), pos(.24, .724),
        ]))

        anchor = pos(.24, .462)
        tag = QRectF(anchor.x(), anchor.y() - 26, 72, 21)
        painter.fillRect(tag, cyan)
        painter.setPen(QColor("#122d3c"))
        painter.drawText(tag, Qt.AlignCenter, "测温区域")

        # 右侧温标
        bar = QRectF(space.right() + 9, 30, 9, max(40, self.height() - 60))
        gradient = QLinearGradient(bar.bottomLeft(), bar.topLeft())
        for temp, color in PALETTE:
            gradient.setColorAt((temp - 20) / 100, QColor(color))
        painter.fillRect(bar, gradient)

        painter.setPen(QColor("#eff3fc"))
        align = Qt.AlignLeft | Qt.AlignVCenter
        painter.drawText(QRectF(bar.left(), 5, 49, 20), align, "°C")
        for temp in (120, 70, 20):
            y = bar.bottom() - (temp - 20) / 100 * bar.height()
            painter.drawText(QRectF(bar.right() + 5, y - 10, 34, 20), align, str(temp))


class TemperatureChart(QWidget):
    """右侧曲线区。每个采样点为（时间、平均温度、最高温度、最低温度）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(290, 152)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.samples = []

        for sec in range(DEMO_SECONDS + 1):
            fraction = (1 - math.exp(-sec / 42)) / (1 - math.exp(-DEMO_SECONDS / 42))
            readings = [24 + (end - 24) * fraction for _, _, end in METRICS]
            self.samples.append((sec, *readings))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        plot = QRectF(38, 32, self.width() - 58, self.height() - 84)

        def x_pos(sec):
            return plot.left() + sec / DEMO_SECONDS * plot.width()

        def y_pos(temp):
            return plot.bottom() - (temp - 20) / 80 * plot.height()

        p.setPen(QColor("#526277"))
        p.drawText(
            QRectF(0, 0, 95, 22), Qt.AlignLeft | Qt.AlignVCenter, "温度 / °C"
        )

        for temp in range(20, 101, 20):
            y = y_pos(temp)
            p.setPen(QPen(QColor("#dce3ea"), 1))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(QColor("#4d5a6a"))
            p.drawText(
                QRectF(0, y - 10, 30, 20),
                Qt.AlignRight | Qt.AlignVCenter, str(temp),
            )

        p.setPen(QPen(QColor("#8593a3"), 1))
        p.drawLine(plot.topLeft(), plot.bottomLeft())
        p.drawLine(plot.bottomLeft(), plot.bottomRight())

        for sec in (0, 30, 60, 90, 120):
            x = x_pos(sec)
            p.drawLine(QPointF(x, plot.bottom()), QPointF(x, plot.bottom() + 4))
            p.drawText(
                QRectF(x - 18, plot.bottom() + 6, 36, 20),
                Qt.AlignCenter, str(sec),
            )

        p.setPen(QColor("#526277"))
        p.drawText(
            QRectF(plot.left(), self.height() - 22, plot.width(), 22),
            Qt.AlignCenter, "时间 / s",
        )

        for col, (_, color, _) in enumerate(METRICS, start=1):
            points = QPolygonF([
                QPointF(x_pos(row[0]), y_pos(row[col])) for row in self.samples
            ])
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(color), 2.4))
            p.drawPolyline(points)
            p.setBrush(QColor(color))
            p.drawEllipse(points.last(), 3.1, 3.1)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CFRP 感应加热测温系统")
        self.setMinimumSize(860, 530)
        self.resize(1220, 700)

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        page = QVBoxLayout(root)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)

        # 标题栏
        header = QFrame()
        header.setObjectName("header")
        head = QHBoxLayout(header)
        head.setContentsMargins(22, 12, 22, 12)
        head.addWidget(label("CFRP 感应加热测温系统", "title"))
        head.addStretch()
        head.addWidget(label("界面预览", "preview"))
        page.addWidget(header)

        # 设备状态栏
        status = QFrame()
        status.setObjectName("status")
        strip = QHBoxLayout(status)
        strip.setContentsMargins(22, 9, 22, 9)
        strip.setSpacing(14)
        strip.addWidget(label("FOTRIC 628C", "device"))
        strip.addWidget(label("●  未连接", "muted"))
        strip.addStretch()
        strip.addWidget(label("示例时长", "muted"))
        strip.addWidget(label("00:02:00", "clock"))
        page.addWidget(status)

        content = QGridLayout()
        content.setContentsMargins(14, 14, 14, 14)
        content.setSpacing(12)
        page.addLayout(content, 1)
        content.setColumnStretch(0, 1)
        content.setColumnStretch(1, 1)
        content.setRowStretch(0, 1)

        # 左侧热像面板
        thermal, left = make_panel("panel")
        thermal_head = QHBoxLayout()
        thermal_head.addWidget(label("实时红外热像", "heading"))
        thermal_head.addStretch()
        self.roi_button = preview_button("选择测温区域", "outline")
        thermal_head.addWidget(self.roi_button)
        left.addLayout(thermal_head)

        self.thermal_view = ThermalView()
        left.addWidget(self.thermal_view, 1)
        left.addWidget(label("青色轮廓内为管件有效测温区域", "muted"))
        content.addWidget(thermal, 0, 0)

        # 右侧读数和曲线
        chart_panel, right = make_panel("panel")
        right.addWidget(label("区域温度曲线", "heading"))
        cards = QHBoxLayout()
        cards.setSpacing(10)
        self.value_labels = []

        for name, color, value in METRICS:
            card, body = make_panel("metric")
            body.setContentsMargins(10, 6, 10, 7)
            body.setSpacing(1)
            body.addWidget(label(name, "muted"))
            reading = label(f"{value:.1f} °C")
            reading.setStyleSheet(f"font-size: 22px; font-weight: 600; color: {color};")
            body.addWidget(reading)
            self.value_labels.append(reading)
            cards.addWidget(card, 1)

        right.addLayout(cards)
        self.chart = TemperatureChart()
        right.addWidget(self.chart, 1)
        content.addWidget(chart_panel, 0, 1)

        # 底部单次加热记录栏
        record, bottom = make_panel("panel")
        bottom.addWidget(label("本次加热记录", "heading"))
        entry = QHBoxLayout()
        entry.setSpacing(10)
        entry.addWidget(label("记录文件", "muted"))

        self.file_label = label("CFRP_20261203_090000.txt", "filename")
        entry.addWidget(self.file_label)
        entry.addStretch()

        self.start_button = preview_button("开始记录", "outline")
        self.finish_button = preview_button("结束并保存", "primary")
        entry.addWidget(self.start_button)
        entry.addWidget(self.finish_button)
        bottom.addLayout(entry)
        bottom.addWidget(label("每次加热单独保存为 TXT", "muted"))
        content.addWidget(record, 1, 0, 1, 2)


STYLE = """
QWidget { color: #1b2b41; }
QWidget#root { background: #f1f4f8; }
QFrame#header { background: #152a4b; }
QLabel#title { color: white; font-size: 23px; font-weight: bold; }
QLabel#preview { color: #d5e3f2; font-size: 13px; }
QFrame#status { background: #ffffff; border-bottom: 1px solid #d7dfe8; }
QLabel#device, QLabel#clock { font-size: 16px; font-weight: 600; }
QFrame#panel { background: #ffffff; border: 1px solid #d5dee8; border-radius: 9px; }
QFrame#metric { background: #f4f7fa; border-radius: 5px; }
QLabel#heading { color: #192b44; font-size: 19px; font-weight: bold; }
QLabel#muted { color: #586c7e; font-size: 13px; }
QLabel#filename {
    background: #f4f7fa; color: #32465a; padding: 6px 10px;
    border-radius: 4px; font-family: Consolas, monospace;
}
QPushButton { min-height: 30px; padding: 0 13px; border-radius: 5px; font-size: 13px; }
QPushButton#outline:disabled {
    background: #f7fafb; color: #517074; border: 1px solid #b3c5c8;
}
QPushButton#primary:disabled {
    background: #457b7c; color: white; border: 1px solid #457b7c;
}
"""


def main():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication(sys.argv)

    installed = set(QFontDatabase().families())
    for family in ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC"):
        if family in installed:
            app.setFont(QFont(family, 10))
            break

    app.setStyleSheet(STYLE)
    window = MainWindow()
    area = app.primaryScreen().availableGeometry()
    window.resize(
        min(1220, int(area.width() * 0.94)),
        min(700, int(area.height() * 0.90)),
    )
    window.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())