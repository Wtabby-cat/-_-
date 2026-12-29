"""Compare the host C model OR recorded 40 -> 30 C temperature runs."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

NAMES = ["LADRC", "PID", "模糊LADRC"]
COLORS = {"LADRC": "#3166ac", "PID": "#ca662d", "模糊LADRC": "#00826d"}


def measured(path):
    lines = path.read_text("utf-8-sig").splitlines()
    name = next(line.split()[2] for line in lines if line.startswith("# 算法 "))
    rows = [line.split("\t") for line in lines if line[:1].isdigit()]
    data = np.array([[float(v) if v else np.nan for v in row[:3]] for row in rows])
    if not len(data) or set(data[:, 1]) - {30, 40}:
        raise ValueError(f"工况不一致 {path}")
    return name, data, lines[-1].strip("# ") if lines[-1].startswith("#") else "记录中"


def collect_measured(folder, out):
    """Index only the physical trial log format. Require matched runs for comparison."""
    groups = {}
    records = []
    for path in sorted(folder.glob("CFRP_*_run*.txt")):
        lines = path.read_text("utf-8-sig").splitlines()
        if "# 设定 40℃×60s / 30℃×30s" not in lines:
            continue
        label = next((s.split() for s in lines if s.startswith("# 算法 ")), [])
        if len(label) < 6 or label[2] not in NAMES:
            continue
        name = label[2]
        power = path.with_suffix(".power.csv")
        if not power.is_file():
            continue
        with power.open(encoding="utf-8-sig") as stream:
            samples = list(csv.DictReader(stream))
        if not samples:
            continue
        status = lines[-1][2:] if lines[-1].startswith("# ") else "记录中"
        if status == "记录中" or (status.startswith(("算法 ", "设定 "))):
            continue
        data = [s.split("\t") for s in lines if s[:1].isdigit()]
        valid = [r for r in data if len(r) >= 6 and r[2]]
        feedback = [float(p["filtered_feedback_W"]) for p in samples if p["filtered_feedback_W"]]
        requested = [float(p["request_W"]) for p in samples]
        reasons = []
        if status != "温控程序完成":
            reasons.append(status)
        if label[4] != "300" or any(p["mode"] != name or p["limit_W"] != "300" for p in samples):
            reasons.append("算法或上限不一致")
        if not feedback or max(feedback) <= 0:
            reasons.append("无有效功率反馈")
        targets = [float(r[1]) for r in valid if r[1]]
        if (not targets or set(targets) != {40, 30} or
                any(a < b for a, b in zip(targets, targets[1:]))):
            reasons.append("温段不完整")
        # While the controller is waiting for its first fresh ROI the bridge
        # is disabled. Keep these rows in the audit without failing the hold.
        if len(targets) != len(valid) or (valid and data[data.index(valid[0]):] != valid):
            reasons.append("温度缺测")
        times = [float(r[0]) for r in valid]
        if any(not 0 < b-a <= .6 for a,b in zip(times,times[1:])):
            reasons.append("时间戳断档")
        if not reasons:
            switch = targets.index(30)
            for begin,end,seconds,goal in ((0,switch,60,40),(switch,len(times),30,30)):
                i = end
                while i > begin and abs(float(valid[i-1][2])-goal) <= .805:
                    i -= 1
                if i == end or times[end-1]-times[i] < seconds-.6:
                    reasons.append(f"{goal}℃ 保温证据不足")
        sources = {r[5].split(" · ")[0] for r in valid}
        if len(sources) != 1:
            reasons.append("测温来源不一致")
        if not reasons:
            source = next(iter(sources))
            groups.setdefault(source, {})[name] = path
        records.append([name, path.name, label[4], max(requested), max(feedback,default=""),
                        valid[-1][0] if valid else "", valid[-1][2] if valid else "",
                        len(data)-len(valid), "、".join(reasons) or "完整"])
    out.mkdir(parents=True,exist_ok=True)
    with (out/"实测记录索引.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["算法","记录","设置上限_W","最大请求_W","最大滤波反馈_W",
                         "最后有效时间_s","最后有效均温_℃","缺测行数","判定"])
        writer.writerows(records)
    complete = [group for group in groups.values() if len(group)==3]
    if not complete:
        return []
    selected = max(complete,key=lambda group: max(p.name for p in group.values()))
    return [selected[n] for n in ("PID","LADRC","模糊LADRC")]


def metrics(data, complete):
    t, setpoint, y = data.T
    warm = setpoint == 40
    valid = warm & np.isfinite(y)
    if not valid.any():
        return [np.nan]*7
    start = y[valid][0]
    def cross(f):
        hits = t[valid & (y >= start+(40-start)*f)]
        return hits[0] if hits.size else np.nan
    def settled(mask, target, band):
        if not mask.any():
            return np.nan
        times, temp = t[mask], y[mask]
        bad = (~np.isfinite(temp)) | (np.abs(temp-target) > band)
        bad[:-1] |= np.diff(times) > .6
        i = np.flatnonzero(bad)[-1]+1 if bad.any() else 0
        if i >= len(temp) or times[-1]-times[i] < 10:
            return np.nan
        return times[i] - times[0]
    peak = np.max(y[valid])
    switched = np.any(~warm)
    return [start, cross(.9)-cross(.1), peak, max(0., peak-40)/40*100,
            settled(warm, 40, .8) if switched else np.nan,
            t[~warm][0] if switched else np.nan,
            settled(~warm, 30, .2) if complete else np.nan]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path)
    parser.add_argument("--measured-dir", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("runs", nargs="*", type=Path)
    args = parser.parse_args()
    if args.measured_dir:
        if args.model or args.runs:
            parser.error("实测目录须单独输入")
        args.runs = collect_measured(args.measured_dir, args.out)
        if not args.runs:
            print("尚无同一测温来源下三种算法的完整实测，已更新索引")
            return
    if bool(args.model) == bool(args.runs):
        parser.error("请选择模型 CSV 或一组实测 TXT")
    if args.model:
        a = np.loadtxt(args.model, skiprows=1, delimiter=",")
        runs = [(NAMES[i], a[a[:, 0] == i, 1:4], "模型完成") for i in (1, 0, 2)]
        title = "管件温控模型仿真"
        note = "根据首轮升温片段估算热增益 0.361 ℃/W、延迟 2.4 s，沿用论文时间常数 147.61 s。保温及冷却尚未实测。"
    else:
        runs = [measured(p) for p in args.runs]
        title = "管件温控实测"
        note = "温度来自加热记录，来源见原始 TXT。缺测时曲线断开，切换时刻按板端设定记录。"
        if args.measured_dir:
            (args.out/"对比来源.txt").write_text("\n".join(p.name for p in args.runs), encoding="utf-8")
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.sans-serif": ["Microsoft YaHei"], "axes.unicode_minus": False,
                         "font.size": 10, "axes.spines.top": False, "axes.spines.right": False})
    fig, axes = plt.subplots(1, 2, figsize=(12, 5.7))
    fig.subplots_adjust(left=.075, right=.975, top=.76, bottom=.22, wspace=.2)
    fig.text(.066,.905,title + "    40 ℃ → 30 ℃",fontsize=18,weight="bold",color="#18364c")
    fig.text(.066,.84,"每段从对应设定生效时开始计时，虚线表示目标温度。",color="#526778")
    fig.text(.066,.055,note,color="#526778")
    with (out/(title+"指标.csv")).open("w",encoding="utf-8-sig",newline="") as fp:
        writer=csv.writer(fp)
        writer.writerow(["算法","结束状态","初温_℃","10至90%上升时间_s","升温峰值_℃","相对40℃超调_%","40±0.8℃调节_s","切换_s","30±0.2℃调节_s"])
        for name,data,status in runs:
            vals = metrics(data,status in ("模型完成","温控程序完成"))
            writer.writerow([name,status]+[round(x,3) if np.isfinite(x) else "" for x in vals])
            for ax,target in zip(axes,(40,30)):
                stage = data[data[:,1]==target]
                if len(stage):
                    x = stage[:,0]-stage[0,0]
                    y = stage[:,2].copy()
                    y[1:][np.diff(x)>.6]=np.nan
                    ax.plot(x,y,label=name,color=COLORS[name],linewidth=2)
    for ax,target,band in zip(axes,(40,30),(.8,.2)):
        ax.grid(color="#e6edf0",lw=.7)
        ax.set_axisbelow(True)
        ax.axhspan(target-band,target+band,color="#dbe9ed",alpha=.6)
        ax.axhline(target,c="#344a54",ls="--",lw=1)
        ax.set_xlabel("本段时间 / s")
        ax.set_xlim(left=0)
        if not ax.lines[:-1]:
            ax.text(.5,.4,"尚未进入本段",ha="center",transform=ax.transAxes)
    axes[0].set_ylabel("区域平均温度 / ℃")
    axes[0].legend(frameon=False,loc="lower right")
    fig.savefig(out/(title+".png"),dpi=200)
    fig.savefig(out/(title+".svg"))
    plt.close(fig)


if __name__ == "__main__":
    main()
