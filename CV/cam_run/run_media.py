"""Save time-aligned thermograms without blocking control on video encoding."""
import csv
import queue
from pathlib import Path
import subprocess
import sys
from threading import Thread

import cv2
import numpy as np

from vision_link import Recording

MODES = ("LADRC", "PID", "模糊LADRC")


def render_curve(path):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    rows = []
    plan = ""
    outcome = ""
    with path.open(encoding="utf-8-sig") as file:
        for row in csv.reader(file, delimiter="\t"):
            if row and row[0].startswith("# 设定 "):
                plan = row[0][5:]
            elif row and row[0].startswith(("# HMI 停止", "# 温控程序完成", "# 板端故障")):
                outcome = row[0][2:]
            elif len(row) >= 6 and row[0][:1].isdigit():
                rows.append([float(x) if x else np.nan for x in row[:5]])
    if not rows:
        return
    sec, target, mean, high, low = np.array(rows).T
    fig = Figure(figsize=(10, 4.8), dpi=160, constrained_layout=True)
    FigureCanvasAgg(fig)
    ax = fig.subplots()
    ax.fill_between(sec, low, high, color="#c4dfef", alpha=.55, label="ROI min to max")
    ax.step(sec, target, where="post", color="#bc552c", ls="--", label="Setpoint")
    ax.plot(sec, mean, lw=1.6, color="#006768", label="ROI mean")
    ax.set(title=path.stem, xlabel="Elapsed time (s)", ylabel="Temperature (°C)")
    if plan:
        fig.suptitle(f"已应用温段：{plan}　{outcome}", fontfamily="Microsoft YaHei", fontsize=12)
    ax.grid(alpha=.18)
    ax.legend(ncol=3, loc="best")
    fig.savefig(path.with_suffix(".png"))


class Movie(Thread):
    fps = 10

    def __init__(self, path):
        super().__init__(daemon=False)
        self.path = path
        self.frames = queue.Queue(maxsize=30)
        self.error = ""
        self.start()

    def run(self):
        writer = None
        try:
            with self.path.with_suffix(".frames.csv").open("w", newline="") as file:
                index = csv.writer(file)
                index.writerow(("frame", "run_s", "source_s", "x", "y", "width", "height"))
                last = -1
                while True:
                    item = self.frames.get()
                    if item is None:
                        break
                    elapsed, sample = item
                    slot = round(elapsed*self.fps)
                    if slot <= last:
                        continue
                    image = sample.image
                    if writer is None:
                        size = image.shape[1], image.shape[0]
                        writer = cv2.VideoWriter(str(self.path.with_suffix(".mp4")),
                                                 cv2.VideoWriter_fourcc(*"mp4v"), self.fps, size)
                        if not writer.isOpened():
                            raise OSError("MP4 encoder unavailable")
                        gap = np.zeros_like(image)
                        cv2.putText(gap, "NO FRAME", (12, size[1]//2), 0, .6, (255,255,255))
                        last = slot-1
                    if image.shape != gap.shape:
                        raise ValueError("Camera resolution changed")
                    for n in range(last+1, slot):
                        writer.write(gap)
                        index.writerow((n, n/self.fps, ""))
                    writer.write(image)
                    index.writerow((slot, slot/self.fps, round(elapsed, 4), *(sample.region or ())))
                    last = slot
                    file.flush()
        except Exception as exc:
            self.error = str(exc)
            self.path.with_suffix(".video-error.txt").write_text(self.error, encoding="utf-8")
        finally:
            if writer is not None:
                writer.release()


class RunRecording(Recording):
    def __init__(self, folder):
        super().__init__(folder)
        self.workers = []

    def wait_for_exports(self):
        for worker in self.workers:
            worker.join()
        self.workers.clear()

    movie = None
    power = None

    def add_frame(self, elapsed, sample):
        if self.file is None or elapsed < 0:
            return
        if self.movie is None:
            self.movie = Movie(self.path)
        if self.movie.error:
            return
        try:
            self.movie.frames.put_nowait((elapsed, sample))
        except queue.Full:
            self.note("视频编码队列已满，跳帧")

    def details(self, elapsed, mode, ceiling, requested, hold, feedback):
        if self.file is None:
            return
        if self.power is None:
            self.note(f"算法 {MODES[mode]}  上限 {ceiling} W")
            self.power = self.path.with_suffix(".power.csv").open("x", encoding="utf-8-sig", newline="")
            self.power.write("run_s,mode,limit_W,request_W,hold_s,filtered_feedback_W\n")
        value = "" if feedback == -1 else feedback / 100
        csv.writer(self.power).writerow((elapsed, MODES[mode], ceiling, requested/100, hold/1000, value))
        self.power.flush()

    def finish(self, reason):
        if self.file is None:
            return
        movie, power, path = self.movie, self.power, self.path
        pipe = self.stages == ((40, 60), (30, 30))
        self.movie = self.power = None
        try:
            super().finish(reason)
        finally:
            if power:
                power.close()
            def finalize():
                if movie:
                    while movie.is_alive():
                        try:
                            movie.frames.put(None, timeout=.25)
                            break
                        except queue.Full:
                            pass
                    movie.join()
                try:
                    render_curve(path)
                    if pipe:
                        tool = Path(__file__).resolve().parents[2] / "Tools" / "compare_pipe.py"
                        if tool.is_file():
                            subprocess.run([sys.executable, str(tool), "--measured-dir",
                                            str(path.parent), "--out", str(path.parent / "pipe_runs")],
                                           capture_output=True, check=True, timeout=90,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except Exception as exc:
                    path.with_suffix(".plot-error.txt").write_text(str(exc), encoding="utf-8")
            self.workers = [w for w in self.workers if w.is_alive()]
            worker = Thread(target=finalize, daemon=False)
            self.workers.append(worker)
            worker.start()
