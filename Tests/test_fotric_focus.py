"""Test the autofocus button without connecting to a real camera or heater."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "CV/cam_run"))
import numpy as np
from PyQt5.QtWidgets import QApplication

import fotric_focus as af
from run_fotric import FotricWindow, STALE_FRAME
from thermal_data import Analysis

URL = "rtsp://192.168.1.100/video/pri"
DEVICE_INFO = ET.fromstring(f'<info xmlns="{af.DEVICE}"><Manufacturer>Fotric</Manufacturer></info>')


class FocusTests(unittest.TestCase):
    @patch.object(af, "sdk_directory", return_value=Path("unused"))
    @patch.object(af, "request", return_value=DEVICE_INFO)
    @patch.object(af, "_sdk_autofocus", return_value=204)
    def test_button(self, send, info, directory):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as path:
            w = FotricWindow(path, auto_port=False)
            w.timer.stop()
            w.reader = Mock(url=URL, error="")
            w.reader.take.return_value = None
            w.sample = Analysis(np.zeros((240, 320, 3), np.uint8), (20, 21, 19), "test", False, estimated=True)
            try:
                w.sample_at = time.monotonic() - STALE_FRAME - 1
                w.refresh()
                self.assertFalse(w.focus_button.isEnabled())
                w.sample_at = time.monotonic()
                w.board_status = Mock(recording=True)
                w.start_focus()
                self.assertIsNone(w.focus_cancel)
                w.board_status = None
                w.refresh()
                self.assertTrue(w.focus_button.isEnabled())
                w.focus_button.click()
                w.start_focus()
                self.assertFalse(w.focus_button.isEnabled())
                self.assertIsNone(w.recent_measurement)
                limit = time.monotonic()+3
                while w.focus_cancel is not None and time.monotonic() < limit:
                    app.processEvents()
                    time.sleep(.005)
                send.assert_called_once_with(directory.return_value, af.FOTRIC_ADDRESS, 10080)
                self.assertIn("已受理", w.statusBar().currentMessage())
                w.refresh()
                self.assertIsNone(w.recent_measurement)
                self.assertFalse(w.focus_button.isEnabled())
                w.focus_until = time.monotonic() - .01
                w.sample_at = time.monotonic()
                w.refresh()
                self.assertTrue(w.focus_button.isEnabled())
                self.assertIsNotNone(w.recent_measurement)
            finally:
                w.close()

    def test_guard_and_rejection(self):
        cancel = threading.Event()
        with patch.object(af, "sdk_directory", return_value=Path("unused")), \
             patch.object(af, "request", return_value=DEVICE_INFO) as device, \
             patch.object(af, "_sdk_autofocus", return_value=400) as send:
            for url in (None, "rtsp://192.168.1.100.example.org/test", "rtsp://example.org"):
                with self.assertRaises(ValueError):
                    af.autofocus(url, cancel)
            device.assert_not_called()
            cancel.set()
            with self.assertRaisesRegex(ValueError, "取消"):
                af.autofocus(URL, cancel)
            cancel.clear()
            device.return_value = ET.fromstring("<info/>")
            with self.assertRaisesRegex(ValueError, "未确认"):
                af.autofocus(URL, cancel)
            send.assert_not_called()
            device.return_value = DEVICE_INFO
            with self.assertRaisesRegex(ValueError, "400"):
                af.autofocus(URL, cancel)
            self.assertEqual(send.call_count, 1)

    @unittest.skipUnless(os.name == "nt", "Windows vendor SDK")
    def test_installed_sdk_loopback(self):
        try:
            root = af.sdk_directory()
        except ValueError as exc:
            self.skipTest(str(exc))
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, self.headers.get("Content-Length")))
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertEqual(af._sdk_autofocus(root, "127.0.0.1", server.server_port), 204)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(requests, [("/peri/ptz/af", "0")])


if __name__ == "__main__":
    unittest.main()
