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
from PyQt5.QtWidgets import QApplication, QFileDialog, QLabel, QPushButton

from cfrp_thermal_ui import setup_app
from run_fotric import FotricWindow
from thermal_data import Analysis, analysis, process_file, render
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
        assert all(stats is None or stats == sample.stats for _, stats in window.chart.points)
        if len(sys.argv) > 1:
            app.processEvents()
            assert window.grab().save(sys.argv[1])
        window.return_button.click()
        assert window.image_heading.text() == "实时红外热像"
        assert window.image_stack.currentWidget() is window.image_view
        assert window.image_view.original.cacheKey() == live_image
        window.sample = Analysis(image, None, "RTSP 热像画面", False)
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
        window.close()
    print("PASS: simplified layout, original image preview and live return, 3 images/matrix, 9 PNGs, run TXT and fault stop")


if __name__ == "__main__":
    main()
