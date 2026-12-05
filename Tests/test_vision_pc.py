"""Exercise the PC recording/plot pipeline without a camera or heated board."""

import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "CV" / "cam_run"))

import numpy as np
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QPushButton

from camera_discovery import Camera, CameraDialog
from cfrp_thermal_ui import setup_app
from run_fotric import FotricWindow
from thermal_data import Analysis, analysis, live_analysis, process_file, render
from vision_link import Decoder, Status, frame, setpoint


def feed(window, text):
    decoder = Decoder()
    wire = frame(text)
    assert not list(decoder.feed(b"junk" + wire[:7]))
    parts = list(decoder.feed(wire[7:]))
    assert len(parts) == 1
    window.on_packet(parts[0])


def matrix_sample():
    y, x = np.mgrid[:288, :384]
    values = 24 + 0.003*y + 0.001*x
    tube = (y >= 98) & (y < 191)
    values += tube * (12 + 47*np.exp(-((x-185)/85)**4))
    return values.astype(np.float32)


def check_manual_region(window, path, app):
    folder = path / "live"
    folder.mkdir()
    matrix = np.full((240, 320), 25.0, dtype=np.float32)
    matrix[90:145, 150:205] = 44
    matrix[105:116, 165:175] = 65
    matrix[120:124, 180:185] = np.nan
    tube = matrix_sample()
    assert live_analysis(render(tube), tube).region is not None
    assert live_analysis(render(matrix), matrix).stats is None
    assert live_analysis(render(matrix), selection=(matrix.shape, (160, 100, 40, 40))).stats is None

    def publish_matrix():
        temporary = folder / "next.npy"
        np.save(temporary, matrix)
        temporary.replace(folder / "latest.npy")

    def wait_for(predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            app.processEvents()
            window.refresh()
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError(window.source_label.text())

    window.stop_camera()
    feed(window, "S,2,1,15000,15050,0,2,60,4")
    window.refresh()
    assert "相机未连接" in window.source_label.text()
    record = window.record.path
    assert record is not None and window.record.file
    window.start_camera(folder=folder)
    reader = window.reader
    try:
        window.refresh()
        assert "还未收到有效画面" in window.source_label.text()
        publish_matrix()
        wait_for(lambda: window.sample is not None)
        window.refresh()
        assert "未识别有效加热区域，请手动框选" in window.source_label.text()
        assert window.record.path == record and window.region_button.isEnabled()

        with patch.object(window.link, "send_temperature") as send:
            window.refresh()
            assert not send.called
            window.region_button.click()
            rect = window.image_view.frame_rect()
            # Map the desired positions through the letterboxed preview.
            first = QPoint(rect.x()+rect.width()//2, rect.y()+rect.height()*5//12)
            last = QPoint(rect.x()+rect.width()*5//8, rect.y()+rect.height()*7//12)
            QTest.mousePress(window.image_view, Qt.LeftButton, pos=first)
            QTest.mouseRelease(window.image_view, Qt.LeftButton, pos=last)
            assert window.region_selection is not None
            x, y, width, height = window.region_selection[1]
            assert abs(x-160)<=1 and abs(y-100)<=1 and abs(width-40)<=2 and abs(height-40)<=2
            publish_matrix()
            wait_for(lambda: send.called)
            values = matrix[y:y+height, x:x+width]
            assert send.call_args.args[0] == (float(np.nanmean(values)), 65.0, 44.0)
            assert window.image_view.region == (x, y, width, height)
            feed(window, "S,2,1,15000,15450,0,2,60,1")
            window.refresh()
            assert window.record.path == record and window.record.file
            assert window.image_view.region == (x, y, width, height)
            rect = window.image_view.frame_rect()
            displayed = window.image_view.grab()
            scale = displayed.devicePixelRatioF()
            edge_x = round((rect.x()+x*rect.width()/matrix.shape[1])*scale)
            edge_y = round((rect.y()+(y+height/2)*rect.height()/matrix.shape[0])*scale)
            rendered = displayed.toImage()
            assert any(rendered.pixelColor(edge_x+dx, edge_y).name() == "#63ff8e" for dx in range(-2, 3))
        feed(window, "S,2,0,15000,15500,0,2,0,0")
        window.refresh()
        window.auto_region_button.click()
        assert window.region_selection is None
    finally:
        window.stop_camera()
        reader.join(3)


def check_camera_selection(app, window):
    first = Camera("Fotric", "192.168.1.100", "http://192.168.1.100:12080/onvif/device_service")
    second = Camera("另一台热像仪", "192.168.1.101", "http://192.168.1.101/onvif/device_service")
    destination = "rtsp://192.168.1.101/video/pri"

    def await_result(predicate):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        raise AssertionError("相机选择界面未更新")

    with patch("camera_discovery.discover_cameras", side_effect=[[], [first, second]]), \
         patch("camera_discovery.stream_url", return_value=destination) as resolve:
        dialog = CameraDialog(window)
        dialog.show()
        await_result(dialog.search_button.isEnabled)
        assert dialog.cameras.count() == 0 and not dialog.connect_button.isEnabled()
        assert "未找到相机" in dialog.status.text()
        dialog.search_button.click()
        await_result(dialog.connect_button.isEnabled)
        assert dialog.cameras.count() == 2 and first.ip in dialog.cameras.itemText(0)
        dialog.cameras.setCurrentIndex(1)
        QTest.keyClick(dialog, Qt.Key_Return)
        await_result(lambda: dialog.result() == QDialog.Accepted)
        resolve.assert_called_once_with(second)
        assert dialog.url == destination and not dialog.manual
        dialog.deleteLater()


def main():
    assert not list(Decoder().feed(b"$S,1,1,100,200,0,1*0000\n"))
    assert math.isclose(Status.parse("S,1,1,4294967280,16,0,1".split(",")).elapsed, 0.032)
    app = QApplication([])
    setup_app(app)
    with TemporaryDirectory() as base:
        path = Path(base)
        window = FotricWindow(path, auto_port=False)
        window.show()
        window.timer.stop()
        app.processEvents()
        check_camera_selection(app, window)
        for width, height in ((1600, 400), (400, 1600)):
            window.image_view.set_frame(np.zeros((height, width, 3), dtype=np.uint8))
            bounds = window.image_view.contentsRect().size()
            scale = window.image_view.devicePixelRatioF()
            display = window.image_view.pixmap().size()
            max_width, max_height = int(bounds.width() * scale), int(bounds.height() * scale)
            assert display.width() <= max_width and display.height() <= max_height
            assert display.width() == max_width or display.height() == max_height
            assert abs(display.width() * height - display.height() * width) <= max(width, height)
        assert all(button.text() != "实时温度矩阵" for button in window.findChildren(QPushButton))
        assert all("热像连接后会在这里显示" not in label.text() for label in window.findChildren(QLabel))
        # Only a complete applied plan becomes the visible target trace.
        feed(window, "S,0,0,0,900,0,2")
        feed(window, "P,1,0,2,99,5")
        feed(window, "P,2,1,2,90,10")
        assert not window.plan.stages
        feed(window, "P,2,0,2,60,10")
        assert window.chart.stages == ((60, 10), (90, 10))
        assert setpoint(window.plan.stages, 0) == 60 and setpoint(window.plan.stages, 10) == 90
        assert not window.record.path

        for n in range(1, 4):
            result, directory = process_file(ROOT / "CV" / f"fotric_0{n}.png", path / "images")
            assert result.stats is not None and not result.calibrated
            assert len(list(directory.glob("*.png"))) == 9
            assert "样图色标估算" in (directory / "温度结果.txt").read_text(encoding="utf-8-sig")
        # Calibrated matrices are analyzed automatically and use the same frame
        # for display, masking and Celsius; no manually selected region is used.
        matrix = matrix_sample()
        image = render(matrix)
        sample, _ = analysis(image, matrix)
        assert sample.stats is not None and sample.calibrated
        assert 35 < sample.stats[2] <= sample.stats[0] <= sample.stats[1] < 90
        np.save(path / "continuous.npy", matrix)
        calibrated, directory = process_file(path / "continuous.npy", path / "images")
        assert calibrated.stats == sample.stats

        feed(window, "S,1,1,1000,1020,0,2")
        destination = window.record.path
        assert destination.is_file() and window.record.file
        window.sample = sample
        window.sample_at = time.monotonic()
        window.image_view.set_frame(image[:, :, ::-1].copy())
        window.refresh()
        assert window.chart.points[-1][1] == sample.stats
        assert [x.text() for x in window.value_labels][0] == "60.0 °C"
        assert window.value_labels[1].text() == f"{sample.stats[0]:.1f} °C"
        feed(window, "S,1,1,1000,1300,0,2,90,1")
        window.last_log_at = 0.0
        window.sample_at = time.monotonic()
        window.refresh()
        assert window.value_labels[0].text() == "90.0 °C"
        assert window.chart.points[-1][2] == 90
        assert window.capture_button.isEnabled()
        window.capture_button.click()
        captures = list(window.captures_dir.iterdir())
        assert len(captures) == 1
        assert (captures[0] / "热像.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
        assert "设定_℃\t90" in (captures[0] / "温度数据.txt").read_text(encoding="utf-8-sig")
        with patch.object(QDesktopServices, "openUrl", return_value=True) as open_url:
            button = next(b for b in window.findChildren(QPushButton) if b.text()=="打开截图目录")
            button.click()
            assert Path(open_url.call_args.args[0].toLocalFile()) == window.captures_dir.resolve()
        feed(window, "S,1,1,1000,11050,0,2")
        window.last_log_at = 0
        window.sample_at = time.monotonic()
        window.refresh()
        assert window.value_labels[0].text() == "90.0 °C"
        # Import previews the source immediately. Processing preserves that
        # preview and leaves live samples in the independent recording path.
        live_image = window.image_view.original.cacheKey()
        output_dirs = set(window.images_dir.iterdir())
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(ROOT / "CV" / "fotric_03.png"), "")):
            window.import_button.click()
        assert window.image_heading.text() == "单图预览"
        assert window.image_stack.currentWidget() is window.still_view
        assert set(window.images_dir.iterdir()) == output_dirs
        still_image = window.still_view.original.cacheKey()
        window.process_selected()
        deadline = time.monotonic()+5
        while window.image_job is not None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert window.image_job is None and window.offline is not None
        assert window.process_button.isEnabled()
        assert "单图结果" in window.source_label.text()
        assert window.still_view.original.cacheKey() == still_image
        assert all(stats is None or stats == sample.stats for _, stats, _ in window.chart.points)
        if len(sys.argv) > 1:
            app.processEvents()
            assert window.grab().save(sys.argv[1])
        window.return_button.click()
        assert window.image_heading.text() == "实时红外热像"
        assert window.image_stack.currentWidget() is window.image_view
        assert window.image_view.original.cacheKey() == live_image
        window.sample = Analysis(image, None, "RTSP 热像画面", False)
        window.sample_at = time.monotonic()
        window.save_capture()
        missing = next(p for p in window.captures_dir.iterdir() if p not in captures)
        assert "最高_℃\t\n" in (missing / "温度数据.txt").read_text(encoding="utf-8-sig")
        window.last_log_at = 0
        feed(window, "S,1,1,1000,11250,0,2")
        window.refresh()
        assert window.chart.points[-1][1] is None
        feed(window, "S,1,0,1000,11500,20,2")
        assert window.record.file is None and len(list((path / "heating").glob("*.txt"))) == 1
        feed(window, "S,1,0,1000,11600,20,2")
        saved = destination.read_text(encoding="utf-8-sig")
        assert "60.00" in saved and "90.00" in saved and "# 板端故障 0x20" in saved
        assert "RTSP" not in saved  # color video never becomes a temperature row
        check_manual_region(window, path, app)
        window.close()
    print("PASS: live ROI selection/mapping, wait/resume status, snapshots and existing image/recording flows")


if __name__ == "__main__":
    main()
