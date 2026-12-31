"""Exercise the PC recording/plot pipeline without a camera or heated board."""

import math
import os
from ipaddress import IPv4Interface
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import Mock, patch
import xml.etree.ElementTree as XML

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "CV" / "cam_run"))

import cv2
import numpy as np
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QColor, QDesktopServices
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QPushButton

from camera_discovery import Camera, CameraDialog, DEVICE, FOTRIC_SERVICE, discover_cameras
from cfrp_thermal_ui import SERIES, TemperatureChart, setup_app
from fotric_legend import CELSIUS, TEMPLATES, read_legend
from run_fotric import FotricWindow, VideoReader, ScaleGuard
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
            feed(window, "M,2,2,300,3480,0,3301,15460")
            assert window.windowTitle() == "CFRP 感应加热测温"
            assert "模糊LADRC" in window.serial_state.toolTip()
            assert "34.8,0.0,33.01" in record.with_suffix(".power.csv").read_text("utf-8-sig")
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
         patch("camera_discovery.direct_link_candidate", return_value=None), \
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

    with patch("camera_discovery.discover_cameras", side_effect=[[], [second]]) as discover, \
         patch("camera_discovery.direct_link_candidate", return_value=None), \
         patch("camera_discovery.stream_url", return_value=destination) as resolve:
        dialog = CameraDialog(window)
        dialog.retry_search.setInterval(10)
        dialog.show()
        await_result(lambda: dialog.result() == QDialog.Accepted)
        assert discover.call_count == 2 and dialog.url == destination
        resolve.assert_called_once_with(second)
        assert not dialog.retry_search.isActive()
        dialog.deleteLater()

    link = Mock()
    link.index.return_value = 7
    link.humanReadableName.return_value = "以太网 2"
    with patch("camera_discovery.discover_cameras", side_effect=[[], [second]]), \
         patch("camera_discovery.direct_link_candidate", return_value=link), \
         patch("camera_discovery.configure_direct_link") as configure, \
         patch("camera_discovery.stream_url", return_value=destination):
        dialog = CameraDialog(window)
        dialog.show()
        await_result(dialog.direct_button.isEnabled)
        assert dialog.direct_button.isVisible() and "192.168.1.200" in dialog.status.text()
        dialog.direct_button.click()
        await_result(lambda: dialog.result() == QDialog.Accepted)
        configure.assert_called_once_with(7)
        dialog.deleteLater()

    info = XML.fromstring(f'<r xmlns="{DEVICE}"><Manufacturer>FOTRIC</Manufacturer><Model>628C</Model></r>')
    with patch("camera_discovery.ipv4_links", return_value=[(None, (IPv4Interface("192.168.1.200/24"),))]), \
         patch("camera_discovery.socket.socket"), \
         patch("camera_discovery.time") as clock, \
         patch("camera_discovery.request", return_value=info) as request:
        clock.monotonic.side_effect = [0.0, 0.36, 0.4, 1.7]
        assert discover_cameras() == [Camera("628C", first.ip, FOTRIC_SERVICE)]
        request.assert_called_once_with(FOTRIC_SERVICE, DEVICE, "GetDeviceInformation", timeout=0.6)


def check_camera_reconnect():
    video = VideoReader(url="rtsp://192.168.1.100/video/pri")
    disconnected, recovered = Mock(), Mock()
    image = np.zeros((240, 320, 3), dtype=np.uint8)
    disconnected.open.return_value = True
    disconnected.read.return_value = False, None
    recovered.open.return_value = True

    def read_recovered():
        video.stop.set()
        return True, image

    recovered.read.side_effect = read_recovered
    with patch("run_fotric.cv2.VideoCapture", side_effect=[disconnected, recovered]), \
         patch.object(video.stop, "wait") as delay:
        video.run()
    delay.assert_called_once_with(1.0)
    disconnected.release.assert_called_once()
    recovered.release.assert_called_once()
    assert video.take() is not None and video.error == ""


def check_rtsp_estimation(window):
    heat = cv2.applyColorMap(np.linspace(255, 0, 118).astype(np.uint8)[:, None], cv2.COLORMAP_INFERNO)

    def thermal_image(background, foreground):
        image = np.empty((240, 320, 3), dtype=np.uint8)
        image[:] = background
        image[37:155, 301:309] = heat
        image[228:235, 6:15][CELSIUS] = foreground
        image[60:110, 70:130] = heat[59, 0]
        for row, name in ((27, "24.8"), (159, "12.2")):
            end = 311
            for char in reversed(name):
                glyph = TEMPLATES[char]
                start = end - glyph.shape[1]
                image[row:row+7, start:end][glyph] = foreground
                end = start - 1
        return image

    image = thermal_image(0, 210)
    legend = read_legend(image)
    assert legend is not None and legend[-2:] == (12.2, 24.8)
    # On a warm background the 628C switches between black and white ink
    # inside one glyph, including the unit and decimal point.
    mixed = thermal_image(154, 230)
    rows, cols = np.indices(mixed.shape[:2])
    mixed[(mixed == 230).all(axis=2) & ((rows + cols) % 2 == 0)] = 64
    assert read_legend(mixed) == legend
    assert read_legend(cv2.resize(mixed, (640, 480), interpolation=cv2.INTER_NEAREST))[-2:] == legend[-2:]
    mixed[228:235, 6:15] = 154
    assert read_legend(mixed) is None
    compressed = image.copy()
    compressed[27:34, 268:314] = 0
    for x, digit in ((292,"1"), (295,"7"), (301,"."), (306,"8")):
        mask = TEMPLATES[digit]
        compressed[27:34, x:x+mask.shape[1]][mask] = 210
    compressed[28, 292] = 0
    compressed[32:34, 302] = 0
    assert read_legend(compressed)[-1] == 17.8
    noisy = compressed.copy()
    noisy[32:34, 302] = 210
    noisy[27:29, 304] = 61
    noisy[27:29, 313] = 70
    assert read_legend(noisy)[-1] == 17.8
    ambiguous = compressed.copy()
    ambiguous[31,306] = 0  # one stroke away from both 8 and 9
    assert read_legend(ambiguous) is None
    compressed[32:34, 301] = 0
    assert read_legend(compressed) is None
    selection = (image.shape[:2], (70, 60, 60, 50))
    sample = live_analysis(image, selection=selection, colorbar=legend)
    assert sample.stats and abs(sample.stats[0] - 18.45) < 0.2
    assert sample.estimated and not sample.calibrated and sample.region == selection[1]
    for background, foreground in ((40, 57), ((35, 244, 250), (190, 250, 255))):
        faint = thermal_image(background, foreground)
        recovered = read_legend(faint)
        assert recovered == legend
        assert live_analysis(faint, selection=selection, colorbar=recovered).stats == sample.stats
    assert read_legend(thermal_image(0, 7)) is None

    # The white end of a compressed palette can skip several Lab units.
    hot = image.copy()
    hot[37, 301:309] = (255, 224, 244)
    hot[38, 301:309] = (205, 239, 232)
    hot[60:110, 70:130] = (229, 240, 226)
    hot_sample = live_analysis(hot, selection=selection, colorbar=legend)
    assert hot_sample.at_scale_top and hot_sample.stats[0] <= legend[-1]
    guard = ScaleGuard()
    assert guard.check(hot_sample, legend, 0).stats
    saturated = guard.check(hot_sample, legend, 1.1)
    assert saturated.stats is None and saturated.preview_stats == hot_sample.stats
    assert guard.check(sample, legend, 1.3).stats
    assert guard.check(hot_sample, legend, 1.5).stats
    masked = image.copy()
    masked[159:166, 268:314] = 0
    assert read_legend(masked) is None
    missing = live_analysis(masked, selection=selection)
    assert missing.stats is None and "色标未读出" in missing.source
    overlay = live_analysis(image, selection=(image.shape[:2], (298, 45, 14, 80)), colorbar=legend)
    assert overlay.stats is None and "叠字区域" in overlay.source
    assert overlay.preview_stats is None
    for x, y, width, height in ((105, 0, 75, 12), (100, 230, 45, 10), (312, 72, 8, 50),
                                (0, 85, 5, 32), (268, 25, 10, 10)):
        edge = image.copy()
        edge[y:y+height, x:x+width] = heat[59, 0]
        box = (x, y, width, height)
        result = live_analysis(edge, selection=(edge.shape[:2], box), colorbar=legend)
        assert np.allclose(result.stats, sample.stats)
    for box in ((3, 4, 28, 7), (222, 5, 85, 6), (6, 228, 52, 7), (290, 27, 21, 7)):
        result = live_analysis(image, selection=(image.shape[:2], box), colorbar=legend)
        assert result.stats is None and result.preview_stats is None
    tiny = live_analysis(image, selection=(image.shape[:2], (86, 77, 2, 2)), colorbar=legend)
    assert tiny.stats is None and np.allclose(tiny.preview_stats, sample.stats)
    flat = thermal_image(heat[59, 0], 240)
    flat[60:110, 70:130] = heat[59, 0]
    preview = live_analysis(flat, colorbar=legend)
    assert preview.stats is None and np.allclose(preview.preview_stats, sample.stats)
    right_side = image.copy()
    right_side[60:110, 270:298] = heat[59, 0]
    right_box = (270, 60, 42, 50)
    result = live_analysis(right_side, selection=(image.shape[:2], right_box), colorbar=legend)
    assert result.region == right_box and np.allclose(result.stats, sample.stats)
    mismatched = image.copy()
    mismatched[60:110, 70:130] = (0, 255, 0)
    result = live_analysis(mismatched, selection=selection, colorbar=legend)
    assert result.stats is None and result.preview_stats is None and "框内颜色" in result.source
    shifted = image.copy()
    shifted[60:110, 70:130, 1] += 30
    marginal = live_analysis(shifted, selection=selection, colorbar=legend)
    assert marginal.stats is None and marginal.preview_stats and "颜色偏差" in marginal.source

    video = VideoReader()
    video.set_selection(selection)
    _, revision = video.selection_state()
    captured_at = time.monotonic()
    video.publish(sample, revision, captured_at)
    video.publish(missing, revision, captured_at + 0.03)
    assert video.take()[2] is sample
    video.publish(missing, revision, captured_at + 0.06)
    assert video.take()[2] is missing

    try:
        window.sample = sample
        window.sample_at = time.monotonic()
        window.last_send_at = 0
        with patch.object(window, "reader") as reader, patch.object(window.link, "send_temperature") as send:
            reader.take.return_value = None
            reader.error = ""
            window.refresh()
            send.assert_not_called()
            time.sleep(0.020)
            feed(window, "S,3,1,16000,16001,0,2,60,4")
            window.refresh()
            send.assert_not_called()
            feed(window, "S,3,1,16000,16200,0,2,60,4")
            window.sample_at = time.monotonic()
            window.last_log_at = 0
            send.return_value = False
            window.refresh()
            send.assert_called_once_with(sample.stats)
            assert "色标估算" in window.source_label.text()
            assert window.last_sent_frame != window.sample_at
            window.sample = missing
            window.sample_at = time.monotonic()
            send.return_value = True
            window.last_send_at = 0
            window.refresh()
            assert send.call_count == 2 and send.call_args.args == (sample.stats,)
            assert "色标未读出" in window.source_label.text()
            window.last_send_at = 0
            window.refresh()
            assert send.call_count == 2
            window.recent_measurement = time.monotonic() - 0.4, sample
            window.last_sent_frame = 0
            window.refresh()
            assert send.call_count == 2 and window.recent_measurement is None
            for view in (preview, tiny, saturated, marginal):
                window.recent_measurement = time.monotonic(), sample
                window.sample, window.sample_at = view, time.monotonic()
                window.last_send_at = 0
                window.refresh()
                assert send.call_count == 2 and window.recent_measurement is None
                assert window.value_labels[1].text() == f"{view.preview_stats[0]:.1f} °C"
                assert "仅预览" in window.source_label.text()
            feed(window, "S,3,0,16000,16210,100,2,0,0")
            window.sample = sample
            window.sample_at = time.monotonic()
            window.refresh()
            assert send.call_count == 3 and send.call_args.args == (sample.stats,)
            feed(window, "S,3,0,16000,16220,20,2,0,0")
            window.sample_at = time.monotonic()
            window.last_send_at = 0
            window.refresh()
            assert send.call_count == 3
        window.sample = sample
        assert any(point[1] == sample.stats for point in window.chart.points)
        assert "RTSP 色标估算" in window.record.path.read_text(encoding="utf-8-sig")
        previous = set(window.captures_dir.iterdir())
        window.save_capture()
        snapshot = next(p for p in window.captures_dir.iterdir() if p not in previous)
        assert "RTSP 色标估算" in (snapshot / "温度数据.txt").read_text(encoding="utf-8-sig")
    finally:
        feed(window, "S,3,0,16000,16400,0,2,0,0")


def check_chart_rendering(app):
    chart = TemperatureChart()
    chart.resize(760, 330)
    chart.stages = ((50, 600),)
    chart.append(2, (30, 40, 20), 50)
    chart.append(3.5, None, 50)
    chart.append(5, (34, 44, 24), 50)
    chart.append(6.5, None, 50)
    chart.append(8.2, (36, 46, 26), 50)
    for sec in range(20, 29):
        chart.append(sec, (30, 55 + abs(sec-24)*3.75, 20), 50)
    chart.show()
    app.processEvents()
    pixmap = chart.grab()
    image = pixmap.toImage()
    ratio = pixmap.devicePixelRatio()
    mean = QColor(SERIES[1][1])

    def mean_stroke_at(seconds, temperature):
        x = round((50 + seconds * (chart.width() - 68)/60) * ratio)
        y = round((chart.height() - 40 - temperature * (chart.height() - 66)/80) * ratio)
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                color = image.pixelColor(x + dx, y + dy)
                if abs(color.red()-mean.red()) + abs(color.green()-mean.green()) + abs(color.blue()-mean.blue()) < 70:
                    return True
        return False

    assert mean_stroke_at(3.5, 32), 'a three-second interval should connect neighboring valid samples'
    assert not mean_stroke_at(6.6, 35), 'an interval over three seconds should stay unconnected'
    assert not mean_stroke_at(24, 62), 'an earlier series color must not fill the next path'
    chart.close()


def main():
    check_camera_reconnect()
    assert not list(Decoder().feed(b"$S,1,1,100,200,0,1*0000\n"))
    assert math.isclose(Status.parse("S,1,1,4294967280,16,0,1".split(",")).elapsed, 0.032)
    app = QApplication([])
    setup_app(app)
    check_chart_rendering(app)
    with TemporaryDirectory() as base:
        path = Path(base)
        window = FotricWindow(path, auto_port=False)
        window.show()
        window.timer.stop()
        app.processEvents()
        check_camera_selection(app, window)
        feed(window, "S,0,0,0,500,0,1,0,0")
        feed(window, "D,0,502,0,4096,221,0,0,0,0,0")
        assert "禁止启动" in window.drive_label.text() and "22.1 V" in window.drive_label.text()
        feed(window, "D,9,503,0,0,280,0,0,0,0,0")
        assert "禁止启动" in window.drive_label.text()
        for row in ("0,3,40,60", "1,3,120,300", "2,3,30,30"):
            feed(window, "P,1," + row)
        feed(window, "L,1,300,150,50")
        feed(window, "D,0,505,0,8192,258,0,0,0,0,0")
        assert "低于 50" in window.drive_label.text() and "禁止启动" in window.drive_label.text()
        for row in ("0,2,43,45", "1,2,32,15"):
            feed(window, "P,1," + row)
        feed(window, "D,0,510,0,0,258,0,0,0,0,0")
        assert "温控上限 150 W" in window.drive_label.text() and "禁止启动" not in window.drive_label.text()
        feed(window, "L,1,80,80,50")
        assert "温控上限" not in window.drive_label.text()
        feed(window, "S,0,0,0,600,4,1,0,0")
        feed(window, "D,0,604,3,0,220,0,0,1,9,182")
        assert "电流基波质量 0.182" in window.drive_label.text()
        feed(window, "S,0,0,0,650,1000,1,0,0")
        feed(window, "D,0,656,3,0,218,0,0,2,9,130")
        assert "持续负功率" in window.drive_label.text() and "0.130" in window.drive_label.text()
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
        assert any(line.split("\t")[2:] == ["", "", "", "RTSP 热像画面"] for line in saved.splitlines())
        check_manual_region(window, path, app)
        record_path = window.record.path.with_suffix(".mp4")
        check_rtsp_estimation(window)
        window.close()
        assert destination.with_suffix(".png").is_file()
        movie = cv2.VideoCapture(str(record_path))
        assert movie.isOpened() and movie.read()[0]
        movie.release()
    print("PASS: live ROI, legend estimates, wait/resume, snapshots and recording")


if __name__ == "__main__":
    main()
