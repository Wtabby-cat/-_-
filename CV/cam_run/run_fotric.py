"""CFRP thermal monitor. Run this file with Python 3.8+ on the PC."""

import argparse
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
from urllib.parse import urlsplit

import cv2
import numpy as np
from PyQt5 import QtCore as C, QtGui as G, QtWidgets as W
from PyQt5.QtSerialPort import QSerialPort, QSerialPortInfo

from camera_discovery import CameraDialog, CameraTask
import cfrp_thermal_ui as ui
import fotric_focus
from fotric_legend import read_legend
import thermal_data as thermal
from vision_link import Decoder, MASK32, Plan, Status, drive_message, frame, setpoint
from run_media import RunRecording, MODES

HERE = Path(__file__).resolve().parent
STALE_FRAME = 1.0
MEASUREMENT_HANDOFF = 0.25


class ScaleGuard:
    """Avoid treating a static white plateau as an absolute measurement."""

    def __init__(self):
        self.key = None
        self.start = None

    def check(self, sample, legend, captured_at):
        if legend is None or sample.stats is None:
            return sample
        key = sample.region, legend[-1]
        if not sample.at_scale_top:
            self.key = None
        elif key != self.key:
            self.key, self.start = key, captured_at
        elif captured_at - self.start >= 1.0:
            return replace(sample, stats=None, preview_stats=sample.stats,
                           source="选区持续贴近色标上限 · 仅预览，已暂停反馈")
        return sample


class VideoReader(threading.Thread):
    """Capture/decode in the background for the GUI's next refresh."""

    def __init__(self, *, url=None, folder=None):
        super().__init__(daemon=True)
        self.url, self.folder = url, folder
        self.stop = threading.Event()
        self.latest = None
        self.error = ""
        self.lock = threading.Lock()
        self.selection = None
        self.selection_revision = 0

    def set_selection(self, selection):
        with self.lock:
            self.selection = selection
            self.selection_revision += 1
            self.latest = None

    def selection_state(self):
        with self.lock:
            return self.selection, self.selection_revision

    def publish(self, sample, selection_revision, captured_at):
        rgb = np.ascontiguousarray(cv2.cvtColor(sample.image, cv2.COLOR_BGR2RGB))
        with self.lock:
            if selection_revision == self.selection_revision:
                if (sample.stats is None and sample.preview_stats is None and
                        self.latest is not None and self.latest[2].stats is not None and
                        sample.image.shape == self.latest[2].image.shape and
                        captured_at - self.latest[0] < MEASUREMENT_HANDOFF):
                    return
                self.latest = captured_at, rgb, sample

    def take(self):
        with self.lock:
            result, self.latest = self.latest, None
        return result

    def matrices(self):
        revision = None
        while not self.stop.is_set():
            try:
                candidates = [(item.stat().st_mtime_ns, item) for item in self.folder.iterdir()
                              if item.suffix.lower() in (".csv", ".npy") and item.is_file()]
                latest = max(candidates, default=None)
                selection, selection_revision = self.selection_state()
                if (latest is not None and (latest, selection_revision) != revision and
                        time.time_ns()-latest[0] < 2_000_000_000):
                    matrix = thermal.load_matrix(latest[1])
                    result = thermal.live_analysis(thermal.render(matrix), matrix, selection)
                    captured_at = time.monotonic() - max(0, time.time_ns()-latest[0])*1e-9
                    self.publish(result, selection_revision, captured_at)
                    revision = latest, selection_revision
                    self.error = ""
            except (OSError, ValueError, cv2.error, EOFError) as exc:
                self.error = f"等待下一帧温度矩阵 · {exc}"
            self.stop.wait(0.10)

    def run(self):
        if self.folder is not None:
            self.matrices()
            return
        while not self.stop.is_set():
            self.read_stream()
            if not self.stop.is_set():
                with self.lock:
                    self.latest = None
                self.stop.wait(1.0)

    def read_stream(self):
        capture = cv2.VideoCapture()
        try:
            # The 628C can take more than four seconds to send H.264 headers in-band.
            params = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 12000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 2500]
            if not capture.open(self.url, cv2.CAP_FFMPEG, params):
                self.error = "相机暂无视频，请确认网线和电源已接好"
                return
            next_estimate_at = 0.0
            guard = ScaleGuard()
            while not self.stop.is_set():
                valid, image = capture.read()
                if not valid or image is None:
                    self.error = "视频流已中断"
                    return
                captured_at = time.monotonic()
                if captured_at < next_estimate_at:
                    continue
                colorbar = read_legend(image)
                if colorbar is not None:
                    next_estimate_at = captured_at + 0.08
                selection, selection_revision = self.selection_state()
                sample = thermal.live_analysis(image, selection=selection, colorbar=colorbar)
                sample = guard.check(sample, colorbar, captured_at)
                self.publish(sample, selection_revision, captured_at)
                self.error = ""
        except cv2.error:
            self.error = "OpenCV 无法读取这一路热像"
        finally:
            capture.release()


class BoardLink(C.QObject):
    packet = C.pyqtSignal(list)
    lost = C.pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.serial = QSerialPort(self)
        self.serial.setReadBufferSize(4096)
        self.serial.readyRead.connect(self.read)
        self.serial.errorOccurred.connect(self.error)
        self.decoder = Decoder()

    def open(self, name):
        self.close()
        self.serial.setPortName(name)
        self.serial.setBaudRate(115200)
        self.serial.setDataBits(QSerialPort.Data8)
        self.serial.setParity(QSerialPort.NoParity)
        self.serial.setStopBits(QSerialPort.OneStop)
        self.serial.setFlowControl(QSerialPort.NoFlowControl)
        return self.serial.open(C.QIODevice.ReadWrite)

    def close(self):
        self.serial.close()
        self.decoder = Decoder()

    def read(self):
        for fields in self.decoder.feed(bytes(self.serial.readAll())):
            self.packet.emit(fields)

    def error(self, code):
        if self.serial.isOpen() and code in (QSerialPort.ResourceError, QSerialPort.DeviceNotFoundError,
                                             QSerialPort.ReadError, QSerialPort.WriteError):
            message = self.serial.errorString()
            self.close()
            self.lost.emit(message)

    def send_temperature(self, stats):
        if not self.serial.isOpen() or self.serial.bytesToWrite() != 0:
            return False
        mean, high, low = (round(t*100) for t in stats)
        payload = frame(f"T,{mean},{high},{low}")
        return self.serial.write(payload) == len(payload)


class JobSignals(C.QObject):
    done = C.pyqtSignal(object, object)
    failed = C.pyqtSignal(str)


class ImageJob(C.QRunnable):
    def __init__(self, path, directory):
        super().__init__()
        self.path, self.directory = path, directory
        self.signals = JobSignals()

    def run(self):
        try:
            self.signals.done.emit(*thermal.process_file(self.path, self.directory))
        except (ValueError, OSError, cv2.error, EOFError) as exc:
            self.signals.failed.emit(str(exc))


class FotricWindow(W.QMainWindow):
    def __init__(self, data_dir, auto_port=True):
        super().__init__()
        self.setWindowTitle("CFRP 感应加热测温")
        self.setMinimumSize(1000, 600)
        self.resize(1240, 720)
        self.data_dir = Path(data_dir)
        self.images_dir = self.data_dir / "images"
        self.captures_dir = self.data_dir / "captures"
        self.record = RunRecording(self.data_dir / "heating")
        self.plan = Plan()
        self.board_status = None
        self.drive_detail = ""
        self.plan_limits = None
        self.drive_at = 0.0
        self.status_at = self.last_log_at = self.last_send_at = self.last_log_frame = 0.0
        self.last_sent_frame = 0.0
        self.serial_online = False
        self.auto_port = auto_port
        self.reader = self.sample = self.image_job = None
        self.focus_cancel = None
        self.focus_until = 0.0
        self.recent_measurement = None
        self.region_selection = None
        self.image_path = None
        self.sample_at = 0.0
        self.offline = None
        self.link = BoardLink(self)
        self.link.packet.connect(self.on_packet)
        self.link.lost.connect(self.link_lost)
        self.build_ui()
        self.timer = C.QTimer(self, interval=66)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.port_timer = C.QTimer(self, interval=2000)
        self.port_timer.timeout.connect(self.scan_ports)
        self.port_timer.start()
        self.scan_ports()

    def build_ui(self):
        root = W.QWidget(objectName="root")
        self.setCentralWidget(root)
        layout = W.QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = W.QFrame(objectName="header")
        row = W.QHBoxLayout(header)
        row.setContentsMargins(22, 14, 22, 14)
        row.addWidget(ui.label("CFRP 感应加热测温", "title"))
        row.addStretch()
        row.addWidget(ui.label("FOTRIC 628C", "headerInfo"))
        layout.addWidget(header)

        main = W.QVBoxLayout()
        main.setContentsMargins(15, 13, 15, 13)
        main.setSpacing(12)
        layout.addLayout(main, 1)
        links, links_body = ui.panel()
        strip = W.QHBoxLayout()
        self.ports = W.QComboBox()
        self.ports.setMinimumWidth(130)
        self.serial_button = W.QPushButton("连接主控", clicked=self.toggle_serial)
        self.serial_state = ui.label("等待 CH340", "muted")
        self.camera_state = ui.label("未连接相机", "muted")
        self.camera_button = W.QPushButton("连接相机", clicked=self.connect_rtsp)
        self.camera_button.setToolTip("搜索局域网相机，也可手动输入 RTSP 地址")
        self.focus_button = W.QPushButton("自动对焦", clicked=self.start_focus)
        self.focus_button.setEnabled(False)
        self.focus_button.setToolTip("停机时对当前 FOTRIC 管件机位执行一次光学自动对焦")
        for widget in (self.ports, self.serial_button, self.serial_state):
            strip.addWidget(widget)
        strip.addStretch()
        for widget in (self.camera_state, self.focus_button, self.camera_button):
            strip.addWidget(widget)
        links_body.addLayout(strip)
        main.addWidget(links)

        content = W.QHBoxLayout()
        main.addLayout(content, 1)
        thermal_panel, left = ui.panel()
        self.image_heading = ui.label("实时红外热像", "heading")
        image_header = W.QHBoxLayout()
        image_header.addWidget(self.image_heading)
        image_header.addStretch()
        self.capture_button = W.QPushButton("保存截图", clicked=self.save_capture)
        self.capture_button.setShortcut(G.QKeySequence("F9"))
        self.capture_button.setToolTip("F9 保存当前热像和同一帧温度数据")
        self.capture_button.setEnabled(False)
        image_header.addWidget(self.capture_button)
        image_header.addWidget(W.QPushButton("打开截图目录", clicked=lambda: self.open_folder(self.captures_dir)))
        left.addLayout(image_header)
        self.image_stack = W.QStackedWidget()
        self.image_view = ui.ImageView()
        self.image_view.region_chosen.connect(self.apply_region)
        self.still_view = ui.ImageView()
        self.image_stack.addWidget(self.image_view)
        self.image_stack.addWidget(self.still_view)
        left.addWidget(self.image_stack, 1)
        regions = W.QHBoxLayout()
        self.region_button = W.QPushButton("手动框选加热区", clicked=self.toggle_region_selection)
        self.region_button.setEnabled(False)
        self.auto_region_button = W.QPushButton("恢复自动识别", clicked=self.clear_region)
        self.auto_region_button.setEnabled(False)
        self.region_state = ui.label("自动识别", "muted")
        regions.addWidget(self.region_button)
        regions.addWidget(self.auto_region_button)
        regions.addWidget(self.region_state, 1)
        left.addLayout(regions)
        content.addWidget(thermal_panel, 5)

        curve_panel, right = ui.panel()
        title = W.QHBoxLayout()
        title.addWidget(ui.label("区域温度曲线", "heading"))
        title.addStretch()
        self.clock = ui.label("等待 HMI 启动", "muted")
        title.addWidget(self.clock)
        right.addLayout(title)
        self.plan_label = ui.label("", "muted")
        self.plan_label.setWordWrap(True)
        right.addWidget(self.plan_label)
        self.drive_label = ui.label("", "muted")
        self.drive_label.setWordWrap(True)
        right.addWidget(self.drive_label)
        self.chart = ui.TemperatureChart()
        right.addWidget(self.chart, 1)
        cards = W.QHBoxLayout()
        self.value_labels = []
        for name, color in ui.SERIES:
            card = W.QFrame(objectName="reading")
            body = W.QVBoxLayout(card)
            body.setContentsMargins(8, 5, 8, 6)
            body.setSpacing(2)
            legend = ui.label(f"●  {name}")
            legend.setStyleSheet(f"color:{color};font-size:13px;font-weight:600")
            body.addWidget(legend)
            value = ui.label("—")
            value.setStyleSheet("font-size:20px;font-weight:600")
            body.addWidget(value)
            self.value_labels.append(value)
            cards.addWidget(card, 1)
        right.addLayout(cards)
        self.source_label = ui.label("等待温度数据", "muted")
        self.source_label.setWordWrap(True)
        right.addWidget(self.source_label)
        content.addWidget(curve_panel, 6)

        bottom, body = ui.panel()
        operations = W.QHBoxLayout()
        self.file_label = ui.label("尚未开始记录", "muted")
        self.file_label.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        self.file_label.setWordWrap(True)
        operations.addWidget(self.file_label, 1)
        operations.addWidget(W.QPushButton("打开加热记录", clicked=lambda: self.open_folder(self.record.folder)))
        self.import_button = W.QPushButton("导入单图", clicked=self.import_file)
        operations.addWidget(self.import_button)
        self.process_button = W.QPushButton("处理并保存", objectName="primary", clicked=self.process_selected)
        self.process_button.setEnabled(False)
        operations.addWidget(self.process_button)
        operations.addWidget(W.QPushButton("打开单图结果", clicked=lambda: self.open_folder(self.images_dir)))
        self.return_button = W.QPushButton("返回实时", clicked=self.return_live)
        self.return_button.hide()
        operations.addWidget(self.return_button)
        body.addLayout(operations)
        main.addWidget(bottom)

    def scan_ports(self):
        if self.link.serial.isOpen():
            return
        previous = self.ports.currentData()
        available = QSerialPortInfo.availablePorts()
        matches = [p.portName() for p in available if p.vendorIdentifier() == 0x1A86 or "CH340" in p.description().upper()]
        if not self.ports.view().isVisible():
            self.ports.clear()
            for item in available:
                self.ports.addItem(f"{item.portName()}  {item.description()}", item.portName())
            chosen = previous or (matches[0] if len(matches) == 1 else None)
            if chosen:
                self.ports.setCurrentIndex(self.ports.findData(chosen))
        if self.auto_port and len(matches) == 1:
            self.open_port(matches[0])

    def open_port(self, name):
        if name and self.link.open(name):
            self.serial_state.setText(f"{name} · 等待主控")
            self.serial_button.setText("断开主控")
        elif name:
            self.serial_state.setText(f"{name} 打开失败 · {self.link.serial.errorString()}")

    def toggle_serial(self):
        self.auto_port = False
        if self.link.serial.isOpen():
            self.link.close()
            self.link_lost("已断开")
        else:
            self.open_port(self.ports.currentData())

    def link_lost(self, reason):
        self.drive_detail = ""
        self.plan_limits = None
        self.drive_label.clear()
        self.serial_state.setToolTip("")
        self.serial_state.setText(reason)
        self.serial_button.setText("连接主控")
        if self.serial_online:
            try:
                self.record.note("主控串口断开，等候续接本次记录")
            except OSError as exc:
                self.statusBar().showMessage(str(exc))
        self.serial_online = False

    def show_drive(self):
        status = self.board_status
        warning = ""
        if self.plan_limits and status and not status.faults:
            configured, effective, trip = self.plan_limits
            if any(target >= trip for target, _ in self.plan.stages):
                warning = f"目标须低于 {trip} ℃"
            elif effective < configured:
                warning = f"设定上限 {configured} W · 温控上限 {effective} W"
        detail = self.drive_detail
        if not detail and status and status.faults & 4:
            detail = "搜频或锁相故障，逆变已停"
        self.drive_label.setText("  ".join(filter(None, (warning, detail))))
        self.drive_label.setStyleSheet("color:#dc7437" if warning or (status and status.faults)
                                       or "禁止启动" in detail else "")

    def on_packet(self, fields):
        now = time.monotonic()
        try:
            if fields[0] == "L" and len(fields) == 5 and self.serial_online:
                revision, configured, effective, trip = map(int, fields[1:])
                if (revision == self.plan.revision and 1 <= effective <= configured <= 300
                        and 1 <= trip <= 999):
                    self.plan_limits = configured, effective, trip
                    self.show_drive()
                return
            if fields[0] == "D" and self.serial_online:
                self.drive_detail = drive_message(fields, self.board_status)
                self.drive_at = now
                self.show_drive()
                return
            if fields[0] == "M" and len(fields) == 8:
                revision, mode, ceiling, requested, hold, feedback, tick = map(int, fields[1:])
                status = self.board_status
                if (status and revision == status.revision and 0 <= mode <= 2 and
                        1 <= ceiling <= 300 and 0 <= requested <= ceiling*100):
                    measured = "缺测" if feedback == -1 else f"{feedback/100:.1f} W"
                    self.serial_state.setToolTip(
                        f"{MODES[mode]} · 设定上限 {ceiling} W · 请求 {requested/100:.1f} W · "
                        f"反馈 {measured} · 温段计时 {hold/1000:.1f} s")
                    elapsed = ((tick-status.start_ms) & MASK32)/1000
                    if status.recording and elapsed <= status.elapsed + 1:
                        try:
                            self.record.details(elapsed, mode, ceiling, requested, hold, feedback)
                        except OSError as exc:
                            self.statusBar().showMessage(f"无法写入功率记录 {exc}")
                return
            if fields[0] == "P":
                if self.plan.consume(fields):
                    try:
                        self.update_plan()
                    except OSError as exc:
                        self.statusBar().showMessage(f"无法写入温度设定：{exc}")
                return
            status = Status.parse(fields)
        except (ValueError, IndexError):
            return
        try:
            if self.board_status and ((status.now_ms-self.board_status.now_ms) & MASK32) > 0x7FFFFFFF:
                self.record.finish("主控重启")
                self.plan = Plan()
            old = self.board_status
            if (not old or (old.run, old.recording, old.faults, old.revision) !=
                    (status.run, status.recording, status.faults, status.revision)
                    or now-self.drive_at > 1.5):
                self.drive_detail = ""
            self.board_status, self.status_at = status, now
            if status.recording and self.focus_cancel is not None:
                self.focus_cancel.set()
            self.serial_online = True
            self.serial_state.setText(f"{self.link.serial.portName()} · 主控在线")
            old_revision = self.plan.revision
            self.plan.expect(status.revision)
            if self.plan.revision != old_revision:
                self.plan_limits = None
                if self.record.file is None:
                    self.chart.reset_run()
                self.update_plan()
            if self.record.observe(status, self.plan.stages):
                self.chart.reset_run()
                self.return_live()
                self.last_log_at = 0.0
                self.last_log_frame = now-status.elapsed
            self.chart.running = status.recording
            self.show_drive()
            if status.faults:
                self.clock.setText(f"板端故障 0x{status.faults:X}")
            elif not status.recording:
                self.clock.setText("记录结束" if self.record.path else "等待 HMI 启动")
            if self.record.path:
                prefix = "记录中" if self.record.file else "已保存"
                self.file_label.setText(f"{prefix} · {self.record.path.name}")
        except OSError as exc:
            self.statusBar().showMessage(f"无法写入温度记录：{exc}")

    def update_plan(self):
        self.show_drive()
        stages = " → ".join(f"{t} ℃ × {s} s" for t, s in self.plan.stages)
        self.plan_label.setText(f"已应用温段　{stages}" if stages else "")
        self.chart.stages = self.plan.stages
        self.record.set_plan(self.plan.stages)
        self.chart.update()

    def connect_rtsp(self):
        if self.reader is not None and self.reader.url is not None:
            self.stop_camera()
            return
        dialog = CameraDialog(self)
        accepted = dialog.exec_() == W.QDialog.Accepted
        address, manual = dialog.url, dialog.manual
        dialog.deleteLater()
        if not accepted:
            return
        if manual:
            address, ok = W.QInputDialog.getText(self, "手动连接相机", "相机对应的完整 RTSP 地址",
                                                W.QLineEdit.PasswordEchoOnEdit)
            if not ok:
                return
        if address is not None:
            try:
                self.start_camera(url=address.strip())
            except ValueError as exc:
                self.statusBar().showMessage(str(exc))

    def start_camera(self, *, url=None, folder=None):
        if url is not None:
            address = urlsplit(url)
            if address.scheme.lower() != "rtsp" or not address.hostname:
                raise ValueError("请输入完整的 rtsp:// 地址")
        if folder is not None and not folder.is_dir():
            raise ValueError("实时温度矩阵文件夹不存在")
        self.stop_camera()
        self.return_live()
        self.reader = VideoReader(url=url, folder=folder)
        self.reader.start()
        self.camera_state.setText("等候首帧")
        self.camera_button.setText("断开相机" if url else "连接相机")

    def stop_camera(self):
        if self.focus_cancel is not None:
            self.focus_cancel.set()
        self.focus_button.setEnabled(False)
        if self.reader is not None:
            self.reader.stop.set()
            self.reader = None
        self.sample = None
        self.recent_measurement = None
        self.region_selection = None
        self.image_view.clear_frame()
        self.camera_state.setText("未连接相机")
        self.camera_state.setToolTip("")
        self.camera_button.setText("连接相机")

    def can_focus(self, now):
        if self.focus_cancel is not None or now < self.focus_until or self.record.file:
            return False
        if self.board_status and self.board_status.recording:
            return False
        if self.link.serial.isOpen() and (not self.serial_online or now - self.status_at > 1.5):
            return False
        return (self.reader is not None and fotric_focus.is_station(self.reader.url)
                and not self.reader.error and self.sample is not None and now - self.sample_at <= STALE_FRAME
                and self.image_stack.currentWidget() is self.image_view and not self.image_view.selecting)

    def start_focus(self):
        if not self.can_focus(time.monotonic()):
            return
        url, cancel = self.reader.url, threading.Event()
        self.focus_cancel = cancel
        self.recent_measurement = None
        self.focus_button.setEnabled(False)
        self.focus_button.setText("调焦中…")
        task = CameraTask(lambda: fotric_focus.autofocus(url, cancel))
        task.signals.done.connect(self.focus_finished)
        C.QThreadPool.globalInstance().start(task)

    @C.pyqtSlot(object, str)
    def focus_finished(self, status, error):
        cancelled = self.focus_cancel.is_set()
        self.focus_cancel = None
        self.focus_button.setText("自动对焦")
        # Never relay frames acquired during a lens move, including when a
        # request was sent but its acknowledgement was lost.
        self.focus_until = time.monotonic() + 3.0
        if not cancelled:
            self.statusBar().showMessage(error or f"相机已受理自动对焦（{status}），请观察管件边缘", 8000)

    def can_edit_region(self):
        status = self.board_status if self.serial_online else None
        return self.reader is not None and (status is None or not status.recording or status.waiting_for_region)

    def toggle_region_selection(self):
        self.image_view.select_region(not self.image_view.selecting)

    def apply_region(self, region):
        if not self.can_edit_region() or self.sample is None:
            return
        self.region_selection = self.sample.image.shape[:2], region
        self.reader.set_selection(self.region_selection)
        self.sample = None
        self.recent_measurement = None
        self.image_view.set_region(region)

    def clear_region(self):
        if not self.can_edit_region():
            return
        self.image_view.select_region(False)
        self.region_selection = None
        self.reader.set_selection(None)
        self.sample = None
        self.recent_measurement = None
        self.image_view.set_region(None)

    def refresh(self):
        now = time.monotonic()
        if self.reader is not None:
            packet = self.reader.take()
            if packet is not None:
                self.sample_at, rgb, self.sample = packet
                if self.record.file and self.serial_online and self.board_status.recording:
                    self.record.add_frame(self.elapsed(self.sample_at), self.sample)
                    if self.record.movie and self.record.movie.error:
                        self.statusBar().showMessage("录像失败 " + self.record.movie.error)
                if self.image_view.original is not None and self.image_view.original.size() != C.QSize(rgb.shape[1], rgb.shape[0]):
                    self.image_view.select_region(False)
                    self.recent_measurement = None
                self.image_view.set_frame(rgb)
                self.image_view.set_region(self.sample.region)
                height, width = rgb.shape[:2]
                self.camera_state.setText(f"热像在线 · {width}×{height}")
                self.camera_state.setToolTip(self.sample.source)
            elif not self.reader.is_alive():
                error = self.reader.error or "图像流已结束"
                self.stop_camera()
                self.statusBar().showMessage(error)
            elif self.reader.error:
                if self.reader.url:
                    self.sample = self.recent_measurement = None
                    self.camera_state.setText("正在重连相机")
                else:
                    self.camera_state.setText("等候新帧")
                self.camera_state.setToolTip(self.reader.error)
            elif self.sample is not None and now-self.sample_at > STALE_FRAME:
                self.camera_state.setText("等候新帧")
        if self.serial_online and now-self.status_at > 1.5:
            try:
                self.record.note("主控状态中断，暂停记录样本")
            except OSError as exc:
                self.statusBar().showMessage(str(exc))
            self.serial_online = False
            self.serial_state.setToolTip("")
            self.serial_state.setText("等候主控状态")
            self.drive_detail = ""
            self.plan_limits = None
            self.drive_label.clear()
        fresh = self.sample if self.sample and now-self.sample_at <= STALE_FRAME else None
        self.focus_button.setEnabled(self.can_focus(now))
        if self.focus_cancel is not None or self.sample_at < self.focus_until:
            self.recent_measurement = None
            if fresh is not None:
                fresh = replace(fresh, stats=None, preview_stats=None, source="调焦期间暂停测温反馈")
        stats = fresh.stats if fresh is not None else None
        preview = fresh.preview_stats if fresh is not None else None
        if stats is not None:
            self.recent_measurement = self.sample_at, fresh
        elif preview is not None:
            self.recent_measurement = None
        elif self.recent_measurement is not None and now-self.recent_measurement[0] > MEASUREMENT_HANDOFF:
            self.recent_measurement = None
        measurement = self.recent_measurement
        viewing_live = self.image_stack.currentWidget() is self.image_view
        self.capture_button.setEnabled(fresh is not None and viewing_live)
        can_edit = self.can_edit_region() and viewing_live
        if not can_edit and self.image_view.selecting:
            self.image_view.select_region(False)
        self.region_button.setEnabled(can_edit and fresh is not None)
        self.auto_region_button.setEnabled(can_edit and (self.region_selection is not None or self.image_view.selecting))
        if self.image_view.selecting:
            self.region_state.setText("在热像上拖动鼠标框住加热区")
        elif self.region_selection is not None:
            self.region_state.setText("手动区域")
        elif preview is not None:
            self.region_state.setText("未识别管件 · 全画面预览")
        elif fresh is not None and (fresh.calibrated or fresh.estimated) and stats is None:
            self.region_state.setText("自动识别 · 未找到有效区域")
        else:
            self.region_state.setText("自动识别")
        elapsed = self.elapsed(now)
        status = self.board_status if self.serial_online else None
        target = status.target_c if status else None
        waiting = status is not None and status.waiting_for_region
        if elapsed is not None and self.serial_online and self.record.file:
            self.clock.setText("等待有效加热区域" if waiting else f"记录中  {int(elapsed)//60:02d}:{int(elapsed)%60:02d}")
            if now-self.last_log_at >= 0.2:
                self.last_log_at = now
                try:
                    log_stats = None
                    source = fresh.source if fresh is not None and stats is None else "无新温度帧"
                    if measurement and measurement[0] > self.last_log_frame:
                        log_stats = measurement[1].stats
                        source = measurement[1].source
                    if self.record.append(elapsed, log_stats, source, target):
                        self.chart.append(elapsed, log_stats, target)
                        if log_stats is not None:
                            self.last_log_frame = measurement[0]
                except OSError as exc:
                    self.statusBar().showMessage(str(exc))
        if (measurement and status is not None and not self.image_view.selecting and
                measurement[0] > self.last_sent_frame and now-self.last_send_at >= 0.2):
            captured_at, observed = measurement
            captured_after_start = elapsed is not None and captured_at >= now - elapsed
            feedback = observed.calibrated or (
                observed.estimated and (captured_after_start or status.needs_temperature_to_reset)
            )
            if feedback and self.link.send_temperature(observed.stats):
                self.last_send_at, self.last_sent_frame = now, captured_at
        if not viewing_live:
            if self.offline is None:
                self.show_values(None, None, f"单图预览 · {self.image_path.name}")
            else:
                sample, directory = self.offline
                self.show_values(None, sample.stats, f"单图结果 · {sample.source} · {directory.name}")
        else:
            source = fresh.source if fresh else "等待有效温度帧"
            if waiting:
                if self.reader is None:
                    source = "相机未连接，请连接相机或接入测温数据源。"
                elif fresh is None:
                    source = "还未收到有效画面，请检查相机或测温数据源的连接。"
                elif fresh.estimated and stats is not None:
                    source = f"{fresh.source} · 等待主控继续启动"
                elif not fresh.calibrated:
                    source = f"{fresh.source} · 等待有效温度"
                elif stats is None:
                    source = "未识别有效加热区域，请手动框选。"
                else:
                    source = "已取得有效区域温度，等待主控继续启动。"
            self.show_values(target if target is not None else setpoint(self.plan.stages, elapsed or 0), stats or preview,
                             source)

    def elapsed(self, now):
        if self.board_status and self.board_status.recording:
            return self.board_status.elapsed + min(now-self.status_at, 1.5)
        return None

    def show_values(self, target, stats, source):
        for widget, value in zip(self.value_labels, (target, *(stats or (None, None, None)))):
            text = "—" if value is None else f"{value:.1f} °C"
            if widget.text() != text:
                widget.setText(text)
        if self.source_label.text() != source:
            self.source_label.setText(source)

    def import_file(self):
        file, _ = W.QFileDialog.getOpenFileName(self, "导入热像或温度矩阵", "",
            "热像数据 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.csv *.npy)")
        if file:
            self.preview_file(Path(file))

    def preview_file(self, path):
        try:
            image = thermal.read_preview(path)
            rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        except (ValueError, OSError, cv2.error, EOFError) as exc:
            W.QMessageBox.warning(self, "无法导入图像", str(exc))
            return
        self.image_path = path
        self.offline = None
        self.still_view.set_frame(rgb)
        self.show_still()
        self.process_button.setEnabled(True)
        self.process_button.setToolTip(self.image_path.name)
        self.statusBar().showMessage(f"已导入 {path.name}，点击处理并保存")

    def show_still(self):
        self.image_stack.setCurrentWidget(self.still_view)
        self.image_heading.setText("单图预览")
        self.return_button.show()
        self.refresh()

    def process_selected(self):
        if self.image_path:
            self.show_still()
            self.process_image(self.image_path)

    def process_image(self, path):
        if self.image_job is not None:
            return
        job = ImageJob(path, self.images_dir)
        job.signals.done.connect(self.image_done)
        job.signals.failed.connect(self.image_failed)
        self.image_job = job
        self.import_button.setEnabled(False)
        self.process_button.setEnabled(False)
        self.statusBar().showMessage(f"正在处理 {path.name}")
        C.QThreadPool.globalInstance().start(job)

    def image_done(self, result, directory):
        self.offline = result, directory
        self.image_job = None
        self.import_button.setEnabled(True)
        self.process_button.setEnabled(self.image_path is not None)
        self.statusBar().showMessage(f"处理图已保存到 {directory.name}")
        self.refresh()

    def image_failed(self, error):
        self.image_job = None
        self.import_button.setEnabled(True)
        self.process_button.setEnabled(self.image_path is not None)
        W.QMessageBox.warning(self, "处理失败", error)

    def return_live(self):
        self.image_stack.setCurrentWidget(self.image_view)
        self.image_heading.setText("实时红外热像")
        self.return_button.hide()

    def save_capture(self):
        now = time.monotonic()
        sample = self.sample
        if sample is None or now-self.sample_at > STALE_FRAME or self.image_stack.currentWidget() is not self.image_view:
            self.statusBar().showMessage("等待新鲜热像后再截图", 4000)
            return
        frame_time = datetime.now() - timedelta(seconds=max(0.0, now-self.sample_at))
        elapsed = self.elapsed(self.sample_at) if self.serial_online else None
        target = self.board_status.target_c if self.serial_online and self.board_status else None
        if target is None:
            target = setpoint(self.plan.stages, elapsed or 0)
        mean, high, low = sample.stats or (None, None, None)
        height, width = sample.image.shape[:2]
        fields = (
            ("取帧时间（电脑）", frame_time.isoformat(timespec="milliseconds")),
            ("图像来源", sample.source),
            ("分辨率", f"{width}×{height}"),
            ("加热时间_s", "" if elapsed is None else f"{max(0.0, elapsed):.3f}"),
            ("设定_℃", target), ("平均_℃", mean), ("最高_℃", high), ("最低_℃", low),
        )
        rows = [f"{key}\t{'' if value is None else value}" for key, value in fields]
        if sample.region is not None:
            rows.append("区域_x_y_宽_高\t" + "\t".join(str(value) for value in sample.region))
        if mean is None:
            rows.append("温度状态\t该帧无有效实测区域温度")
        try:
            success, png = cv2.imencode(".png", sample.image)
            if not success:
                raise OSError("热像编码失败")
            self.captures_dir.mkdir(parents=True, exist_ok=True)
            stem = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            with TemporaryDirectory(dir=self.captures_dir) as staging:
                pair = Path(staging) / stem
                pair.mkdir()
                (pair / "热像.png").write_bytes(png.tobytes())
                (pair / "温度数据.txt").write_text("\n".join(rows) + "\n", encoding="utf-8-sig")
                pair.rename(self.captures_dir / stem)
        except (OSError, cv2.error) as exc:
            self.statusBar().showMessage(f"截图保存失败：{exc}")
            return
        self.statusBar().showMessage(f"截图和数据已保存 · {stem}", 5000)

    def open_folder(self, folder):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if not G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(folder.resolve()))):
                self.statusBar().showMessage(f"无法打开目录：{folder.resolve()}")
        except OSError as exc:
            self.statusBar().showMessage(str(exc))

    def closeEvent(self, event):
        self.timer.stop()
        self.port_timer.stop()
        self.stop_camera()
        self.link.close()
        try:
            self.record.finish("电脑程序关闭")
        except OSError as exc:
            self.statusBar().showMessage(str(exc))
        finally:
            self.record.wait_for_exports()
            super().closeEvent(event)


def main():
    parser = argparse.ArgumentParser(description="CFRP 感应加热热像与温度记录")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--rtsp", help="打开指定的相机视频地址")
    source.add_argument("--radiometric-dir", type=Path, help="监看上游输出的摄氏温度矩阵目录")
    parser.add_argument("--pipe", action="store_true", help="连接当前 320×240 旋转管件机位")
    parser.add_argument("--data-dir", type=Path, default=HERE / "data")
    args = parser.parse_args()
    W.QApplication.setAttribute(C.Qt.AA_EnableHighDpiScaling)
    app = W.QApplication(sys.argv[:1])
    ui.setup_app(app)
    window = FotricWindow(args.data_dir)
    if args.pipe and not args.rtsp and not args.radiometric_dir:
        from camera_discovery import Camera, FOTRIC_SERVICE, stream_url
        args.rtsp = stream_url(Camera("628C", "192.168.1.100", FOTRIC_SERVICE))
    if args.rtsp or args.radiometric_dir:
        window.start_camera(url=args.rtsp, folder=args.radiometric_dir)
        if args.pipe and args.rtsp:
            window.region_selection = ((240, 320), (124, 65, 72, 92))
            window.reader.set_selection(window.region_selection)
    window.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
