# -*- coding: utf-8 -*-
"""将已有 FOTRIC 识别代码接入已有 PyQt 窗口。"""

import sys
import threading
from pathlib import Path

import cv2
import numpy as np
from PyQt5 import QtCore, QtGui, QtWidgets as W

import cfrp_thermal_ui as ui
import fotric_recognition as ir


class VideoReader(threading.Thread):
    """后台读取视频，只保留最新帧，避免界面等待相机。"""

    def __init__(self, url):
        super().__init__(daemon=True)
        self.url = url
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.latest = None
        self.error = ""

    def run(self):
        capture = cv2.VideoCapture()
        try:
            params = [
                cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 4000,
                cv2.CAP_PROP_READ_TIMEOUT_MSEC, 2500,
            ]
            if not capture.open(self.url, cv2.CAP_FFMPEG, params):
                self.error = "无法打开视频流，请检查相机地址和网络连接。"
                return

            while not self.stop_event.is_set():
                ok, frame = capture.read()
                if not ok or frame is None:
                    self.error = "视频流已中断。"
                    return
                with self.lock:
                    self.latest = frame
        except cv2.error:
            self.error = "OpenCV 取流失败，请检查 RTSP 地址和 FFmpeg 支持。"
        finally:
            capture.release()

    def take_frame(self):
        with self.lock:
            frame = self.latest
            self.latest = None
        return frame


class ImageView(W.QLabel):
    """等比例显示识别结果，缩放窗口时保留图像比例。"""

    def __init__(self):
        super().__init__()
        self.original = None
        self.setAlignment(QtCore.Qt.AlignCenter)
        self.setMinimumSize(250, 160)
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Ignored)
        self.setStyleSheet("background:#151428; color:white; border-radius:6px;")
        self.clear_frame()

    def clear_frame(self):
        self.original = None
        self.setText("打开热像文件，或连接 FOTRIC 628C")

    def set_frame(self, bgr):
        rgb = np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        h, w = rgb.shape[:2]
        image = QtGui.QImage(
            rgb.data, w, h, rgb.strides[0], QtGui.QImage.Format_RGB888
        ).copy()
        self.original = QtGui.QPixmap.fromImage(image)
        self.refresh()

    def refresh(self):
        if self.original is not None:
            self.setPixmap(self.original.scaled(
                self.size(),
                QtCore.Qt.KeepAspectRatio,
                QtCore.Qt.SmoothTransformation,
            ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh()


class FotricWindow(ui.MainWindow):
    def __init__(self):
        super().__init__()
        self.reader = None
        self.frame = None
        self.gray = None
        self.temperatures = None
        self.roi = None
        self.sample_bar = None
        self.source_name = ""

        # 替换左侧示例热像。
        panel = self.thermal_view.parentWidget().layout()
        self.image_view = ImageView()
        panel.replaceWidget(self.thermal_view, self.image_view)
        self.thermal_view.hide()
        self.thermal_view.deleteLater()

        # 移除静态演示曲线，避免它被误认为本次实验数据。
        from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg
        from matplotlib.figure import Figure

        figure = Figure(figsize=(5, 3), tight_layout=True)
        self.canvas = FigureCanvasQTAgg(figure)
        self.axes = figure.add_subplot(111)
        chart_layout = self.chart.parentWidget().layout()
        chart_layout.replaceWidget(self.chart, self.canvas)
        self.chart.hide()
        self.chart.deleteLater()

        # 更新原界面中的状态标签。
        self.device_state = next(
            lab for lab in self.findChildren(W.QLabel)
            if "未连接" in lab.text()
        )
        self.findChild(W.QLabel, "preview").setText("红外图像识别")
        self.findChild(W.QLabel, "clock").setText("—")
        for lab in self.findChildren(W.QLabel):
            if lab.text() == "示例时长":
                lab.setText("记录时长")
            elif "青色轮廓" in lab.text():
                lab.setText("青色矩形为处理范围，绿色轮廓为识别出的加热区域")
        self.file_label.setText("尚未开始记录")

        toolbar = W.QToolBar("热像采集", self)
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        toolbar.addAction("打开热像 / CSV", self.open_file)
        self.csv_action = toolbar.addAction("配对温度 CSV", self.attach_csv)
        self.live_action = toolbar.addAction("连接相机", self.toggle_live)

        self.dark = W.QCheckBox("暗目标")
        self.straight = W.QCheckBox("近水平直管")
        for box in (self.dark, self.straight):
            toolbar.addWidget(box)
            box.toggled.connect(self.render_result)

        self.roi_button.setEnabled(True)
        self.roi_button.setToolTip("框住管件后按 Enter，按 Esc 取消")
        self.roi_button.clicked.connect(self.choose_roi)

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.update_video)

        self.reset_input()
        self.statusBar().showMessage("请打开热像图片、温度 CSV，或连接相机。")

    def reset_input(self):
        self.frame = self.gray = self.temperatures = None
        self.roi = self.sample_bar = None
        self.source_name = ""
        self.csv_action.setEnabled(False)
        self.roi_button.setEnabled(False)
        self.image_view.clear_frame()
        self.show_values(None)

    def show_values(self, values):
        values = np.asarray([] if values is None else values, dtype=float)
        values = values[np.isfinite(values)]
        stats = [values.mean(), values.max(), values.min()] if values.size else []

        self.axes.clear()
        self.axes.set_ylabel("T / °C")
        self.axes.set_xticks([0])
        self.axes.set_xticklabels(["t = 0 s"])
        self.axes.set_xlim(-1, 1)
        self.axes.grid(axis="y", alpha=0.25)

        for index, (name, color, _) in enumerate(ui.METRICS):
            if stats:
                value = stats[index]
                self.value_labels[index].setText(f"{value:.1f} °C")
                self.axes.plot(0, value, "o", color=color)
            else:
                self.value_labels[index].setText("—")
        self.canvas.draw_idle()

    def open_file(self):
        name, _ = W.QFileDialog.getOpenFileName(
            self, "打开热像或温度矩阵", "",
            "热像数据 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.csv)"
        )
        if not name:
            return

        path = Path(name)
        try:
            temperatures = None
            if path.suffix.lower() == ".csv":
                temperatures = ir.read_temperature(path)
                gray = temperatures
                frame = cv2.applyColorMap(ir.gray8(gray), cv2.COLORMAP_INFERNO)
            else:
                raw = ir.read_image(path)
                if raw.ndim == 2:
                    gray = raw
                    frame = cv2.cvtColor(ir.gray8(raw), cv2.COLOR_GRAY2BGR)
                else:
                    bgr = np.ascontiguousarray(raw[:, :, :3])
                    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                    frame = ir.gray8(bgr)
        except (OSError, ValueError, cv2.error) as exc:
            W.QMessageBox.warning(self, "读取失败", str(exc))
            return

        self.stop_video()
        self.reset_input()
        self.frame, self.gray = frame, gray
        self.temperatures = temperatures
        self.source_name = path.name
        self.device_state.setText("●  本地文件")
        self.csv_action.setEnabled(temperatures is None)
        self.roi_button.setEnabled(True)

        # 仅对原脚本目录中已知的三张样图使用原有标定。
        bar = ir.SAMPLE_COLORBARS.get(path.name)
        if bar and path.resolve().parent == ir.HERE:
            x, y, w, h = ir.SAMPLE_ROI
            col, top, bottom, _, _ = bar
            ih, iw = frame.shape[:2]
            if x+w <= iw and y+h <= ih and 2 <= col < iw-2 and 0 <= top < bottom < ih:
                self.roi = ir.SAMPLE_ROI
                self.sample_bar = bar
                self.straight.setChecked(True)

        self.render_result()

    def attach_csv(self):
        if self.frame is None or self.reader is not None:
            return
        name, _ = W.QFileDialog.getOpenFileName(
            self, "选择同一帧、逐像素对齐的温度矩阵", "", "CSV (*.csv)"
        )
        if not name:
            return
        try:
            temperatures = ir.read_temperature(Path(name))
            if temperatures.shape != self.frame.shape[:2]:
                raise ValueError("CSV 与当前图片尺寸不同，可直接打开 CSV 分析。")
        except (ValueError, OSError) as exc:
            W.QMessageBox.warning(self, "配对失败", str(exc))
            return

        self.temperatures = self.gray = temperatures
        self.render_result()

    def choose_roi(self):
        if self.frame is None:
            return
        # 框选期间固定当前帧，后台取流继续。
        live = self.reader is not None
        self.timer.stop()
        title = "Select tube ROI - ENTER to confirm, ESC to cancel"
        try:
            x, y, w, h = cv2.selectROI(
                title, self.frame.copy(), showCrosshair=False, fromCenter=False
            )
            if min(w, h) >= 3:
                self.roi = (int(x), int(y), int(w), int(h))
        except cv2.error as exc:
            W.QMessageBox.warning(self, "框选失败", str(exc))
        finally:
            cv2.destroyAllWindows()
            if live:
                self.timer.start()
        self.render_result()

    def render_result(self):
        if self.frame is None:
            return
        if self.roi is None:
            self.image_view.set_frame(self.frame)
            self.statusBar().showMessage(f"{self.source_name}　请点击“选择测温区域”。")
            return

        try:
            mask, figures = ir.process_roi(
                self.frame, self.gray, self.roi,
                self.dark.isChecked(), self.straight.isChecked()
            )
            x, y, w, h = self.roi
            crop = np.s_[y:y+h, x:x+w]
            overlay = figures[-1][1].copy()
            cv2.rectangle(overlay, (x, y), (x+w-1, y+h-1), (255, 220, 0), 1)
            self.image_view.set_frame(overlay)

            values = None
            if not mask.any():
                source = "未检出加热区域，可调整选框或切换暗目标"
            elif self.temperatures is not None:
                values = self.temperatures[crop][mask]
                source = "同帧 CSV 逐像素温度"
            elif self.sample_bar is not None:
                values = ir.colorbar_values(
                    self.frame, self.frame[crop][mask], self.sample_bar
                )
                source = "截图色标估算"
            else:
                source = "仅显示识别结果，尚无对应温度矩阵"

            if values is not None and not np.isfinite(values).any():
                source += "，掩膜内无有效温度"

            # 普通视频只有画面，温度图保持空白。
            if self.reader is None:
                self.show_values(values)
            self.statusBar().showMessage(
                f"{self.source_name}　|　{source}　|　掩膜像素 {int(mask.sum())}"
            )
        except (cv2.error, ValueError) as exc:
            self.image_view.set_frame(self.frame)
            self.show_values(None)
            self.statusBar().showMessage(f"本帧识别失败：{exc}")

    def toggle_live(self):
        if self.reader is not None:
            self.stop_video()
            self.reset_input()
            self.device_state.setText("●  未连接")
            self.statusBar().showMessage("已断开相机。")
            return

        url, ok = W.QInputDialog.getText(
            self, "连接 FOTRIC 628C", "输入设备实际使用的完整 RTSP 地址：",
            W.QLineEdit.PasswordEchoOnEdit
        )
        if not ok:
            return
        if not url.strip().lower().startswith("rtsp://"):
            W.QMessageBox.warning(self, "地址无效", "请输入完整的 rtsp:// 视频流地址。")
            return

        self.reset_input()
        self.source_name = "FOTRIC 628C 实时热像"
        self.reader = VideoReader(url.strip())
        self.reader.start()
        self.live_action.setText("断开相机")
        self.device_state.setText("●  连接中")
        self.statusBar().showMessage("正在等待相机首帧……")
        self.timer.start()

    def update_video(self):
        reader = self.reader
        if reader is None:
            return
        if reader.error or not reader.is_alive():
            message = reader.error or "取流已结束。"
            self.stop_video()
            self.reset_input()
            self.device_state.setText("●  未连接")
            self.statusBar().showMessage(message)
            return

        frame = reader.take_frame()
        if frame is None:
            return
        if self.frame is not None and self.frame.shape != frame.shape:
            self.roi = None
        self.frame = frame
        self.gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        self.device_state.setText("●  已连接")
        self.roi_button.setEnabled(True)
        self.render_result()

    def stop_video(self):
        self.timer.stop()
        if self.reader is not None:
            self.reader.stop_event.set()
            self.reader = None
        self.live_action.setText("连接相机")

    def closeEvent(self, event):
        self.stop_video()
        super().closeEvent(event)


if __name__ == "__main__":
    W.QApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling)
    app = W.QApplication(sys.argv)
    app.setStyleSheet(ui.STYLE)
    window = FotricWindow()
    window.show()
    sys.exit(app.exec_())