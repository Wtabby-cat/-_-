"""Heated-region analysis for calibrated, color-encoded, and offline frames."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

import cv2
import numpy as np

import fotric_recognition as ir
from fotric_legend import image_area, region_pixels

CV_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Analysis:
    image: np.ndarray
    stats: Optional[Tuple[float, float, float]]
    source: str
    calibrated: bool
    region: Optional[Tuple[int, int, int, int]] = None
    estimated: bool = False
    at_scale_top: bool = False
    # A preview is never a measurement for the controller or recorder.
    preview_stats: Optional[Tuple[float, float, float]] = None


def load_matrix(path):
    if path.suffix.lower() == ".npy":
        values = np.load(path, allow_pickle=False)
    else:
        values = ir.read_temperature(path)
    if not isinstance(values, np.ndarray) or values.ndim != 2 or min(values.shape) < 16:
        raise ValueError("请输入二维逐像素摄氏温度矩阵")
    if values.dtype.kind not in "iuf" or not np.isfinite(values).any():
        raise ValueError("温度矩阵没有有效数值")
    # Preserve invalid pixels explicitly so they can never contribute to extrema.
    return np.where((values >= -273.15) & (values <= 9999), values, np.nan).astype(np.float32)


def statistics(values):
    values = values[np.isfinite(values)]
    if values.size:
        return float(values.mean()), float(values.max()), float(values.min())
    return None


def estimate_pixels(frame, pixels, colorbar):
    values = ir.colorbar_values(frame, pixels, colorbar, interpolate=True)
    if values.size >= max(9, 0.7 * len(pixels)):
        return values
    return np.array([], dtype=np.float32)


def analysis(frame, temperatures=None, colorbar=None, retain_figures=False, require_tube=False, roi=None):
    h, w = frame.shape[:2]
    if min(h, w) < 16:
        raise ValueError("热像尺寸太小")
    if temperatures is not None and temperatures.shape != (h, w):
        raise ValueError("温度矩阵必须与热像逐像素对齐")
    if roi is None:
        if colorbar is not None:
            roi = ir.SAMPLE_ROI
        else:
            # Fixed camera and a near-horizontal tube centered in the image.
            x, y = round(0.02*w), round(0.18*h)
            roi = x, y, round(0.89*w), round(0.60*h)
    gray = temperatures if temperatures is not None else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    x, y, width, height = roi
    crop = np.s_[y:y + height, x:x + width]
    mask, figures = ir.process_roi(frame, gray, roi, False, True,
                                   keep_figures=retain_figures, require_tube=require_tube)
    values = None
    if temperatures is not None:
        mask &= np.isfinite(temperatures[crop])
        values = temperatures[crop][mask]
        source = "逐像素摄氏温度"
    elif colorbar is not None:
        if mask.any():
            pixels = frame[crop][mask]
            values = (estimate_pixels(frame, pixels, colorbar) if require_tube else
                      ir.colorbar_values(frame, pixels, colorbar))
        source = "样图色标估算"
    else:
        source = "图片未包含温度数据"
    stats = statistics(values) if values is not None else None
    region = None
    if stats is not None:
        left, top, width, height = cv2.boundingRect(mask.astype(np.uint8))
        region = x+left, y+top, width, height
    return Analysis(frame, stats, source, temperatures is not None, region), figures


def live_analysis(frame, temperatures=None, selection=None, colorbar=None):
    if temperatures is None and colorbar is not None:
        return estimate_live(frame, selection, colorbar)
    if selection is not None:
        shape, region = selection
        x, y, width, height = region
        if shape != frame.shape[:2]:
            return Analysis(frame, None, "画面尺寸已变化，请重新框选", temperatures is not None)
        if temperatures is None:
            return Analysis(frame, None, "手动框选 · 当前帧色标未读出", False, region)
        values = temperatures[y:y+height, x:x+width]
        return Analysis(frame, statistics(values), "逐像素摄氏温度 · 手动框选", True, region)
    if temperatures is None:
        return Analysis(frame, None, "RTSP 热像 · 当前帧色标未读出", False)
    return analysis(frame, temperatures, require_tube=True)[0]


def estimate_live(frame, selection, colorbar):
    low, high = colorbar[-2:]
    source = f"RTSP 色标估算 · {low:.1f}～{high:.1f} °C"
    if selection is None:
        h, w = frame.shape[:2]
        area = image_area(frame.shape, (round(.02*w), round(.18*h), round(.89*w), round(.60*h)))
        result, _ = analysis(frame, colorbar=colorbar, require_tube=True, roi=area)
        if result.stats is None:
            # Do not silently change the feedback region to the background
            # when a close-up lacks both pipe edges.
            pixels = region_pixels(frame, (0, 0, w, h))
            preview = statistics(estimate_pixels(frame, pixels, colorbar))
            source = ("全画面色标估算 · 仅预览，请框选管件" if preview else
                      "已读到色标 · 未找到可测温的管件区域，请手动框选")
            return Analysis(frame, None, source, False, estimated=True, preview_stats=preview)
        return Analysis(frame, result.stats, source, False, result.region, estimated=True)
    shape, region = selection
    if shape != frame.shape[:2]:
        return Analysis(frame, None, "画面尺寸已变化，请重新框选", False, estimated=True)
    pixels = region_pixels(frame, region)
    if not len(pixels):
        return Analysis(frame, None, "选区落在色标或叠字区域，请重新框选", False, region, estimated=True)
    nearest, distance = ir.colorbar_values(frame, pixels, colorbar, interpolate=True, with_distance=True)
    values = nearest[distance <= ir.MAX_LAB_DISTANCE]
    required = 0.7 * len(pixels)
    if values.size < required:
        # Motion compression can shift a patch away from the color strip.
        # Never use the wider display tolerance for feedback or logging.
        approximate = nearest[distance <= 18]
        if approximate.size >= required:
            source = "框内颜色偏差较大 · 仅预览，未反馈"
            return Analysis(frame, None, source, False, region, estimated=True, preview_stats=statistics(approximate))
        return Analysis(frame, None, "已读到色标 · 框内颜色与色带匹配不足", False, region, estimated=True)
    if values.size < 9 or min(region[2:]) < 3:
        source = "小选区色标估算 · 仅预览，请扩大选区"
        return Analysis(frame, None, source, False, region, estimated=True, preview_stats=statistics(values))
    at_top = bool(np.mean(values >= high-.01*(high-low)) >= .60)
    return Analysis(frame, statistics(values), source, False, region, estimated=True, at_scale_top=at_top)


def render(temperatures):
    return cv2.applyColorMap(ir.gray8(temperatures), cv2.COLORMAP_INFERNO)


def read_image(path):
    image = ir.read_image(path)
    if image.ndim == 2:
        return cv2.cvtColor(ir.gray8(image), cv2.COLOR_GRAY2BGR)
    return np.ascontiguousarray(ir.gray8(image[:, :, :3]))


def read_preview(path):
    if path.suffix.lower() in (".csv", ".npy"):
        return render(load_matrix(path))
    return read_image(path)


def process_file(path, parent, paired=None):
    path = Path(path).resolve()
    temperatures = colorbar = None
    if path.suffix.lower() in (".csv", ".npy"):
        temperatures = load_matrix(path)
        frame = render(temperatures)
    else:
        frame = read_image(path)
        sidecar = path.with_suffix(".csv")
        if paired is not None or sidecar.is_file():
            temperatures = load_matrix(Path(paired) if paired else sidecar)
        if path.parent == CV_ROOT and path.name in ir.SAMPLE_COLORBARS:
            colorbar = ir.SAMPLE_COLORBARS[path.name]
    result, figures = analysis(frame, temperatures, colorbar, retain_figures=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    directory = Path(parent) / f"{path.stem}_{stamp}"
    directory.mkdir(parents=True, exist_ok=False)
    ir.save_figures(figures, directory)
    readings = "未取得有效温度\n" if not result.stats else (
        f"平均_℃\t最高_℃\t最低_℃\n" + "\t".join(f"{v:.2f}" for v in result.stats) + "\n")
    (directory / "温度结果.txt").write_text(
        f"来源文件\t{path.name}\n温度来源\t{result.source}\n{readings}", encoding="utf-8-sig")
    return result, directory
