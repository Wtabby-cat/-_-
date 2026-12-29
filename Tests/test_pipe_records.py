"""Temporary protocol fixtures only. Never contact a board or produce trial plots."""
import csv
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"Tools"))
from compare_pipe import collect_measured


def fixture(d, mode, status="温控程序完成", source="逐像素摄氏温度", short=False):
    path = d/f"CFRP_{mode}_run1.txt"
    lines = ["# 设定 40℃×60s / 30℃×30s", f"# 算法 {mode}  上限 300 W"]
    for i in range(400 if short else 460):
        t = 40 if i < 305 else 30
        lines.append(f"{i/5:.1f}\t{t}\t{t}\t{t}\t{t}\t{source}")
    path.write_text("\n".join(lines+["# "+status]),encoding="utf-8")
    path.with_suffix(".power.csv").write_text("mode,limit_W,request_W,filtered_feedback_W\n"
                                             f"{mode},300,85,84.1\n",encoding="utf-8")
    return path


with TemporaryDirectory() as tmp:
    root = Path(tmp)
    out = root/"index"
    p = fixture(root, "PID")
    l = fixture(root, "LADRC")
    fixture(root, "模糊LADRC", status="板端故障 0x2")
    assert not collect_measured(root, out)
    fixture(root, "模糊LADRC", short=True)
    assert not collect_measured(root, out)
    fixture(root, "模糊LADRC", source="RTSP 色标估算")
    assert not collect_measured(root, out)
    f = fixture(root, "模糊LADRC")
    assert collect_measured(root, out) == [p,l,f]
    with (out/"实测记录索引.csv").open(encoding="utf-8-sig") as fp:
        assert all(row["最大滤波反馈_W"] == "84.1" for row in csv.DictReader(fp))
    f.with_suffix(".power.csv").write_text("mode,limit_W,request_W,filtered_feedback_W\nPID,300,85,84.1\n")
    assert not collect_measured(root, out)
print("PASS: incomplete, short, source mismatch and algorithm mismatch excluded")
