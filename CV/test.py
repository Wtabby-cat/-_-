import os
import sys
import csv
import json
import tkinter as tk

from pathlib import Path
from tkinter import ttk, filedialog, messagebox

import cv2 as cv
import numpy as np

from PIL import Image, ImageTk, ImageDraw, ImageFont

if not hasattr(Image, "Resampling"):
    Image.Resampling = Image


# ============================================================
# 1. 基本参数设置
# ============================================================

# 最终轮廓颜色，OpenCV采用BGR格式
CONTOUR_COLOR = (0, 255, 0)

# 最终绿色轮廓线宽
# 设置为0时根据图片分辨率自动调整
CONTOUR_WIDTH = 0

# 初始处理区域颜色
ROI_COLOR = (255, 230, 0)

# 搜索范围宽度系数
SEARCH_WIDTH = 1.10

# 搜索范围上下扩展系数
SEARCH_HEIGHT = 0.235

# 管件上下边缘内缩比例
EDGE_MARGIN = 0.009

# 轮廓平滑系数
SMOOTH_FACTOR = 0.05

# 连通域最小面积比例
MIN_AREA_RATIO = 0.025

# 中值滤波核大小
MEDIAN_SIZE = 3


# ============================================================
# 2. 图片读取与保存
# ============================================================

def read_image(path):
    """
    读取图像，兼容中文路径。
    """

    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError(f"找不到图片：{path}")

    data = np.frombuffer(path.read_bytes(), dtype=np.uint8)

    if data.size == 0:
        raise ValueError("图片文件为空")

    image = cv.imdecode(data, cv.IMREAD_COLOR)

    if image is None:
        raise ValueError("图片读取失败，请检查图片格式")

    return image


def save_image(path, image):
    """
    保存PNG图片，兼容中文路径。
    """

    path = Path(path)

    path.parent.mkdir(parents=True, exist_ok=True)

    success, encoded = cv.imencode(".png", image)

    if not success:
        raise ValueError("图片保存失败")

    path.write_bytes(encoded.tobytes())


def to_pil(image):
    """
    OpenCV图像转换为PIL图像。
    """

    if image.ndim == 2:
        return Image.fromarray(image)

    return Image.fromarray(
        cv.cvtColor(image, cv.COLOR_BGR2RGB)
    )


def make_output_folder(path):
    """
    建立输出文件夹，避免覆盖之前的实验结果。
    """

    path = Path(path)

    new_path = path

    index = 1

    while new_path.exists():

        index += 1

        new_path = path.with_name(
            f"{path.name}_{index}"
        )

    new_path.mkdir(parents=True, exist_ok=True)

    return new_path


# ============================================================
# 3. 管件上下边缘识别
# ============================================================

def detect_tube_edges(gray_image):
    """
    根据图像列灰度分布、纵向梯度及鲁棒直线拟合，
    识别横向CFRP管件的上下边缘。
    """

    height, width = gray_image.shape

    if min(height, width) < 40:
        raise ValueError("图片尺寸太小")

    scale = max(0.65, width / 640)

    # 高斯滤波
    smooth = cv.GaussianBlur(
        gray_image.astype(np.float32),
        (0, 0),
        2 * scale,
        sigmaY=1.35 * scale
    )

    # 计算每列平均灰度
    column_mean = smooth.mean(axis=0)

    low, high = np.percentile(
        column_mean,
        [10, 95]
    )

    # 判断图像是否具有足够的灰度差异
    if high - low < 12:

        raise ValueError(
            "当前图像温差较小，请手动圈选区域或载入固定掩膜"
        )

    # 获取主要高亮区域
    threshold = low + 0.5 * (high - low)

    column_binary = (
        column_mean > threshold
    ).astype(np.uint8)

    column_binary = column_binary[np.newaxis, :]

    number, labels, stats, centers = (
        cv.connectedComponentsWithStats(
            column_binary,
            connectivity=8
        )
    )

    if number < 2:
        raise ValueError("未找到明显的加热区域")

    main_index = 1 + np.argmax(
        stats[1:, cv.CC_STAT_AREA]
    )

    x, _, hot_width, _, _ = map(
        int,
        stats[main_index]
    )

    if hot_width < 0.07 * width:
        raise ValueError("加热区域过小，请手动选取")

    if hot_width > 0.8 * width:
        raise ValueError("加热区域边界不明显，请手动选取")

    center_x = x + hot_width / 2

    # 在主加热区域两侧选择梯度采样点
    columns = np.arange(
        max(0, int(x - 0.75 * hot_width)),
        min(width, int(x + 1.75 * hot_width)),
        max(1, round(3 * scale))
    )

    if len(columns) < 7:
        raise ValueError("管件边缘采样点不足")

    # 计算纵向灰度梯度
    derivative = np.gradient(
        smooth[:, columns],
        axis=0
    ) * scale

    def fit_edge(sign):
        """
        sign = 1  识别上边缘
        sign = -1 识别下边缘
        """

        gradient = sign * derivative

        # 梯度归一化
        score = np.clip(
            gradient / np.maximum(
                2.2,
                gradient.max(axis=0)
            ),
            0,
            1
        )

        # 跨列梯度投票
        vote = cv.GaussianBlur(
            score,
            (1, 0),
            max(1.5, 2.5 * scale)
        ).sum(axis=1)

        # 排除图像最上方和最下方的边框干扰
        rim = max(1, round(0.014 * height))

        vote[:rim] = 0
        vote[-rim:] = 0

        y = int(vote.argmax())

        radius = max(
            4,
            round(
                0.045 * len(columns)
                * (columns[1] - columns[0])
            )
        )

        start = max(rim, y - radius)

        end = min(
            height - rim,
            y + radius + 1
        )

        if end <= start:
            raise ValueError("管件边缘定位失败")

        peaks = (
            gradient[start:end].argmax(axis=0)
            + start
        )

        index = np.arange(len(columns))

        valid = (
            (gradient[peaks, index] > 1.1)
            &
            (score[peaks, index] > 0.32)
        )

        # 使用Huber距离进行鲁棒直线拟合
        for _ in range(2):

            if valid.sum() < max(
                7,
                0.21 * len(columns)
            ):
                raise ValueError(
                    "管件边缘不连续，请手动圈选"
                )

            if np.ptp(columns[valid]) < 0.65 * hot_width:

                raise ValueError(
                    "管件有效边缘长度不足"
                )

            points = np.column_stack(
                (
                    columns[valid],
                    peaks[valid]
                )
            ).astype(np.float32)

            vx, vy, x0, y0 = cv.fitLine(
                points,
                cv.DIST_HUBER,
                0,
                0.01,
                0.01
            ).ravel()

            if abs(vx) < 1e-6:
                raise ValueError("管件方向异常")

            if abs(vy) > 0.16 * abs(vx):

                raise ValueError(
                    "管件倾角过大，请手动圈选"
                )

            edge = (
                y0
                + (np.arange(width) - x0)
                * vy / vx
            )

            error = np.abs(
                peaks - edge[columns]
            )

            valid &= error < max(
                2.5,
                4 * scale
            )

        return edge

    # 分别拟合上下边缘
    top_edge = fit_edge(1)

    bottom_edge = fit_edge(-1)

    tube_height = float(
        np.median(bottom_edge - top_edge)
    )

    # 管件几何特征检查
    if tube_height < 0.15 * height:

        raise ValueError("上下边缘识别异常")

    if np.min(bottom_edge - top_edge) < 0.65 * tube_height:

        raise ValueError("管件上下边缘发生交叉")

    slope_difference = abs(
        (top_edge[-1] - top_edge[0])
        -
        (bottom_edge[-1] - bottom_edge[0])
    )

    if slope_difference > 0.24 * tube_height:

        raise ValueError(
            "管件边缘拟合异常，请手动圈选"
        )

    return (
        top_edge,
        bottom_edge,
        center_x,
        hot_width,
        tube_height
    )


# ============================================================
# 4. 绿色闭合轮廓绘制
# ============================================================

def draw_green_contour(image, mask):
    """
    在原始红外热像上绘制绿色闭合轮廓。
    对应论文图4-8(d)。
    """

    result = image.copy()

    # 提取最外层真实轮廓
    contours, hierarchy = cv.findContours(
        mask.copy(),
        cv.RETR_EXTERNAL,
        cv.CHAIN_APPROX_NONE
    )

    if CONTOUR_WIDTH > 0:

        line_width = CONTOUR_WIDTH

    else:

        line_width = max(
            1,
            round(image.shape[1] / 540)
        )

    for contour in contours:

        if cv.contourArea(contour) < 5:
            continue

        points = contour[:, 0, :].astype(
            np.float32
        )

        # 轮廓坐标平滑
        if len(points) > 12:

            points = sum(
                np.roll(
                    points,
                    shift=i,
                    axis=0
                )
                for i in range(-2, 3)
            ) / 5.0

        # 亚像素坐标，减少锯齿
        points = np.rint(
            points * 16
        ).astype(np.int32)

        # 绘制绿色闭合边界
        cv.polylines(
            result,
            [points],
            True,
            CONTOUR_COLOR,
            line_width,
            cv.LINE_AA,
            shift=4
        )

    return result


# ============================================================
# 5. 判断图像中是否含有温度色标
# ============================================================

def has_temperature_scale(image):

    height, width = image.shape[:2]

    right_region = image[
        :,
        int(0.86 * width):
    ]

    gray = cv.cvtColor(
        right_region,
        cv.COLOR_BGR2GRAY
    )

    smooth = cv.blur(
        gray,
        (1, max(3, height // 30))
    )

    samples = smooth[
        int(height * 0.115):
        int(height * 0.885):
        max(1, height // 50)
    ].astype(float)

    if len(samples) < 3:
        return False

    span = np.abs(
        samples[0] - samples[-1]
    )

    total_change = np.abs(
        np.diff(samples, axis=0)
    ).sum(axis=0)

    valid = (
        (span > 80)
        &
        (span > 0.82 * total_change)
    )

    return (
        np.count_nonzero(valid)
        >= max(2, round(0.004 * width))
    )


# ============================================================
# 6. 论文最终轮廓图
# ============================================================

def make_paper_overlay(image, mask, overlay):
    """
    调整论文图片的显示范围。
    原始测温掩膜保持不变。
    """

    height, width = mask.shape

    x, y, w, h = cv.boundingRect(mask)

    # 含有温度色标时保留完整视场
    if has_temperature_scale(image):

        return overlay, [
            0, 0, width, height
        ]

    # 没有色标时，适当裁剪两侧背景
    crop_width = min(
        width,
        max(
            round(w / 0.615),
            round(h * 2.6)
        )
    )

    crop_height = min(
        height,
        max(
            round(h / 0.43),
            round(crop_width / 1.9)
        )
    )

    x0 = min(
        width - crop_width,
        max(
            0,
            round(
                x + w / 2
                - crop_width / 2
            )
        )
    )

    y0 = min(
        height - crop_height,
        max(
            0,
            round(
                y + h / 2
                - crop_height / 2
            )
        )
    )

    cropped = overlay[
        y0:y0 + crop_height,
        x0:x0 + crop_width
    ]

    return cropped, [
        x0,
        y0,
        crop_width,
        crop_height
    ]


# ============================================================
# 7. 自动提取CFRP管件加热区域
# ============================================================

def process_image(image, adjust=0):

    height, width = image.shape[:2]

    # --------------------------------------------------------
    # 第一步：原图灰度化，用于确定管件初始位置
    # --------------------------------------------------------

    original_gray = cv.cvtColor(
        image,
        cv.COLOR_BGR2GRAY
    )

    initial_median = cv.medianBlur(
        original_gray,
        MEDIAN_SIZE
    )

    (
        top_edge,
        bottom_edge,
        center_x,
        hot_width,
        tube_height
    ) = detect_tube_edges(initial_median)

    # --------------------------------------------------------
    # 第二步：自动确定初始矩形处理范围
    # --------------------------------------------------------

    x = max(
        0,
        round(
            center_x
            - SEARCH_WIDTH * hot_width
        )
    )

    right = min(
        width,
        round(
            center_x
            + SEARCH_WIDTH * hot_width
        )
    )

    y = max(
        0,
        round(
            top_edge[int(center_x)]
            - SEARCH_HEIGHT * tube_height
        )
    )

    bottom = min(
        height,
        round(
            bottom_edge[int(center_x)]
            + SEARCH_HEIGHT * tube_height
        ) + 1
    )

    roi = image[
        y:bottom,
        x:right
    ].copy()

    if roi.size == 0:
        raise ValueError("初始处理范围为空")

    # 图4-7(a) 原始图像及初始处理范围
    initial_roi_image = image.copy()

    cv.rectangle(
        initial_roi_image,
        (x, y),
        (right - 1, bottom - 1),
        ROI_COLOR,
        max(1, round(width / 340)),
        cv.LINE_AA
    )

    # --------------------------------------------------------
    # 第三步：灰度化
    # --------------------------------------------------------

    # 图4-7(b)
    gray = cv.cvtColor(
        roi,
        cv.COLOR_BGR2GRAY
    )

    # --------------------------------------------------------
    # 第四步：中值滤波
    # --------------------------------------------------------

    # 图4-7(c)
    median = cv.medianBlur(
        gray,
        MEDIAN_SIZE
    )

    # --------------------------------------------------------
    # 第五步：直方图均衡化
    # --------------------------------------------------------

    # 图4-7(d)
    equalized = cv.equalizeHist(
        median
    )

    # --------------------------------------------------------
    # 第六步：Otsu自适应阈值分割
    # --------------------------------------------------------

    # 图4-8(a)
    threshold_value, binary = cv.threshold(
        equalized,
        0,
        255,
        cv.THRESH_BINARY | cv.THRESH_OTSU
    )

    # --------------------------------------------------------
    # 第七步：形态学开闭运算
    # --------------------------------------------------------

    def ellipse_kernel(radius):

        size = (
            2 * max(1, round(radius))
            + 1
        )

        return cv.getStructuringElement(
            cv.MORPH_ELLIPSE,
            (size, size)
        )

    kernel = ellipse_kernel(
        tube_height * 0.016
    )

    # 开运算，去除小噪声
    opened = cv.morphologyEx(
        binary,
        cv.MORPH_OPEN,
        kernel
    )

    # 闭运算，填补局部缺口
    closed = cv.morphologyEx(
        opened,
        cv.MORPH_CLOSE,
        kernel
    )

    # 图4-8(b)
    morphology_result = closed.copy()

    # --------------------------------------------------------
    # 第八步：管件上下边缘约束
    # --------------------------------------------------------

    rows = np.arange(
        y,
        bottom
    )[:, None]

    upper_limit = (
        top_edge[x:right]
        + EDGE_MARGIN * tube_height
    )

    lower_limit = (
        bottom_edge[x:right]
        - EDGE_MARGIN * tube_height
    )

    inside_tube = (
        (rows >= upper_limit)
        &
        (rows <= lower_limit)
    )

    constrained = closed.copy()

    constrained[~inside_tube] = 0

    # --------------------------------------------------------
    # 第九步：连通域筛选
    # --------------------------------------------------------

    number, labels, stats, centers = (
        cv.connectedComponentsWithStats(
            constrained,
            connectivity=8
        )
    )

    keep = np.zeros(
        number,
        dtype=bool
    )

    minimum_area = (
        MIN_AREA_RATIO
        * hot_width
        * tube_height
    )

    for i in range(1, number):

        area = stats[
            i,
            cv.CC_STAT_AREA
        ]

        component_center_x = (
            x + centers[i, 0]
        )

        distance = abs(
            component_center_x
            - center_x
        )

        # 面积约束与位置约束
        if (
            area > minimum_area
            and distance < 0.92 * hot_width
        ):

            keep[i] = True

    mask = (
        keep[labels].astype(np.uint8)
        * 255
    )

    if not np.any(mask):

        raise ValueError(
            "未找到有效加热区域，请手动圈选"
        )

    # --------------------------------------------------------
    # 第十步：去除边缘异常凸起
    # --------------------------------------------------------

    large_kernel = ellipse_kernel(
        0.065 * tube_height
    )

    mask = cv.morphologyEx(
        mask,
        cv.MORPH_OPEN,
        large_kernel
    )

    # --------------------------------------------------------
    # 第十一步：轮廓平滑
    # --------------------------------------------------------

    sigma = max(
        0.8,
        tube_height * SMOOTH_FACTOR
    )

    smooth_mask = cv.GaussianBlur(
        mask,
        (0, 0),
        sigma
    )

    mask = (
        (smooth_mask >= 128)
        .astype(np.uint8)
        * 255
    )

    # --------------------------------------------------------
    # 第十二步：人工微调加热区域宽度
    # --------------------------------------------------------

    if adjust != 0:

        adjust_kernel = np.ones(
            (1, 2 * abs(adjust) + 1),
            dtype=np.uint8
        )

        if adjust > 0:

            mask = cv.dilate(
                mask,
                adjust_kernel,
                borderType=cv.BORDER_CONSTANT,
                borderValue=0
            )

        else:

            mask = cv.erode(
                mask,
                adjust_kernel,
                borderType=cv.BORDER_CONSTANT,
                borderValue=0
            )

    # 再次限制管件上下边界
    mask[~inside_tube] = 0

    if cv.countNonZero(mask) < (
        0.16 * hot_width * tube_height
    ):

        raise ValueError(
            "有效区域过小，请减小收缩量"
        )

    # 图4-8(c)
    final_roi_mask = mask.copy()

    # --------------------------------------------------------
    # 第十三步：恢复到原始图像坐标
    # --------------------------------------------------------

    full_mask = np.zeros(
        (height, width),
        dtype=np.uint8
    )

    full_mask[
        y:bottom,
        x:right
    ] = mask

    # --------------------------------------------------------
    # 第十四步：绘制绿色闭合轮廓
    # --------------------------------------------------------

    # 图4-8(d)
    overlay = draw_green_contour(
        image,
        full_mask
    )

    paper_overlay, paper_crop = (
        make_paper_overlay(
            image,
            full_mask,
            overlay
        )
    )

    # 保存各阶段处理结果
    results = {

        "original": image.copy(),

        "roi": initial_roi_image,

        "gray": gray,

        "median": median,

        "equalized": equalized,

        "binary": binary,

        "morphology": morphology_result,

        "roi_mask": final_roi_mask,

        "mask": full_mask,

        "overlay": overlay,

        "paper_overlay": paper_overlay

    }

    information = {

        "mode": "auto",

        "otsu_threshold": float(
            threshold_value
        ),

        "search_roi": [
            int(x),
            int(y),
            int(right - x),
            int(bottom - y)
        ],

        "paper_crop": paper_crop,

        "adjust": int(adjust),

        "area": int(
            cv.countNonZero(full_mask)
        ),

        "bbox": list(
            cv.boundingRect(full_mask)
        )

    }

    return results, information


# ============================================================
# 8. 手动框选和多点圈选
# ============================================================

def create_rectangle_mask(shape, x, y, w, h):

    height, width = shape[:2]

    if min(w, h) < 3:
        raise ValueError("选取区域过小")

    if (
        x < 0
        or y < 0
        or x + w > width
        or y + h > height
    ):
        raise ValueError("选取区域越界")

    mask = np.zeros(
        (height, width),
        dtype=np.uint8
    )

    mask[
        y:y + h,
        x:x + w
    ] = 255

    return mask


def create_polygon_mask(shape, points):

    height, width = shape[:2]

    polygon = np.asarray(
        points,
        dtype=np.int32
    ).reshape(-1, 2)

    if len(polygon) < 3:

        raise ValueError(
            "至少需要选择三个点"
        )

    if abs(cv.contourArea(polygon)) < 9:

        raise ValueError(
            "选择的区域面积过小"
        )

    mask = np.zeros(
        (height, width),
        dtype=np.uint8
    )

    cv.fillPoly(
        mask,
        [polygon],
        255
    )

    return mask


def process_fixed_mask(image, mask, mode="fixed"):

    if mask.shape != image.shape[:2]:

        raise ValueError(
            "固定掩膜尺寸与当前图片不一致"
        )

    if not np.any(mask):

        raise ValueError(
            "固定掩膜为空"
        )

    mask = (
        (mask > 0).astype(np.uint8)
        * 255
    )

    overlay = draw_green_contour(
        image,
        mask
    )

    paper_overlay, paper_crop = (
        make_paper_overlay(
            image,
            mask,
            overlay
        )
    )

    results = {

        "original": image.copy(),

        "mask": mask,

        "overlay": overlay,

        "paper_overlay": paper_overlay

    }

    information = {

        "mode": mode,

        "paper_crop": paper_crop,

        "area": int(
            cv.countNonZero(mask)
        ),

        "bbox": list(
            cv.boundingRect(mask)
        )

    }

    return results, information


# ============================================================
# 9. 区域温度计算
# ============================================================

def calculate_temperature(csv_path, mask):
    """
    读取原始逐像素温度矩阵。
    仅利用原始温度数据进行计算。
    """

    temperature = np.loadtxt(
        csv_path,
        delimiter=",",
        encoding="utf-8-sig",
        ndmin=2
    )

    if temperature.shape != mask.shape:

        raise ValueError(
            f"温度矩阵尺寸为 {temperature.shape}，"
            f"图像尺寸为 {mask.shape}，两者不一致"
        )

    valid = (
        (mask > 0)
        &
        np.isfinite(temperature)
    )

    values = temperature[valid]

    if values.size == 0:

        raise ValueError(
            "选取区域内没有有效温度数据"
        )

    return {

        "min_temperature": float(
            np.min(values)
        ),

        "max_temperature": float(
            np.max(values)
        ),

        "mean_temperature": float(
            np.mean(values)
        ),

        "std_temperature": float(
            np.std(values)
        ),

        "valid_pixels": int(
            values.size
        )

    }


# ============================================================
# 10. 生成论文四子图
# ============================================================

def get_chinese_font(size):

    font_paths = [

        "C:/Windows/Fonts/simsun.ttc",

        "C:/Windows/Fonts/msyh.ttc",

        "C:/Windows/Fonts/simhei.ttf",

        "/usr/share/fonts/opentype/noto/"
        "NotoSerifCJK-Regular.ttc",

        "/System/Library/Fonts/"
        "Supplemental/Songti.ttc"

    ]

    for font_path in font_paths:

        if os.path.exists(font_path):

            try:

                return ImageFont.truetype(
                    font_path,
                    size,
                    index=2 if "Noto" in font_path else 0
                ), True

            except OSError:

                continue

    return ImageFont.load_default(), False


def create_paper_figure(
        image_list,
        titles,
        save_path,
        binary_indices=None
):

    if binary_indices is None:
        binary_indices = []

    canvas_width = 2048

    canvas_height = 1190

    canvas = Image.new(
        "RGB",
        (canvas_width, canvas_height),
        "white"
    )

    draw = ImageDraw.Draw(canvas)

    font, chinese_available = (
        get_chinese_font(40)
    )

    for i, image in enumerate(image_list):

        row = i // 2

        col = i % 2

        center_x = 520 + 1008 * col

        center_y = 255 + 586 * row

        pil_image = to_pil(image)

        scale = min(
            968 / pil_image.width,
            480 / pil_image.height
        )

        new_width = round(
            pil_image.width * scale
        )

        new_height = round(
            pil_image.height * scale
        )

        if i in binary_indices:

            interpolation = (
                Image.Resampling.NEAREST
            )

        else:

            interpolation = (
                Image.Resampling.LANCZOS
            )

        pil_image = pil_image.resize(
            (new_width, new_height),
            interpolation
        )

        left = (
            center_x
            - new_width // 2
        )

        top = (
            center_y
            - new_height // 2
        )

        canvas.paste(
            pil_image,
            (left, top)
        )

        letter = "abcd"[i]

        if chinese_available:

            text = (
                f"（{letter}）"
                f"{titles[i]}"
            )

        else:

            text = f"({letter})"

        draw.text(
            (
                center_x,
                541 + row * 586
            ),
            text,
            font=font,
            fill="black",
            anchor="mm"
        )

    canvas.save(
        save_path,
        dpi=(300, 300)
    )


# ============================================================
# 11. 导出处理结果
# ============================================================

def export_results(
        output_folder,
        results,
        information,
        temperature_csv=None
):

    output_folder = Path(output_folder)

    output_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    original = results["original"]

    mask = results["mask"]

    # 保存原图
    save_image(
        output_folder / "原始红外图像.png",
        original
    )

    # 保存完整区域掩膜
    save_image(
        output_folder / "ROI_mask.png",
        mask
    )

    # 保存完整轮廓图
    save_image(
        output_folder / "绿色轮廓原图.png",
        results["overlay"]
    )

    # 保存论文最终区域图
    save_image(
        output_folder / "最终加热区域.png",
        results["paper_overlay"]
    )

    # 保存加热区域原始裁剪图
    x, y, w, h = cv.boundingRect(
        mask
    )

    cropped = original[
        y:y + h,
        x:x + w
    ]

    save_image(
        output_folder / "加热区域裁剪.png",
        cropped
    )

    # 保存透明背景加热区域
    transparent = cv.cvtColor(
        cropped,
        cv.COLOR_BGR2BGRA
    )

    transparent[:, :, 3] = mask[
        y:y + h,
        x:x + w
    ]

    save_image(
        output_folder / "加热区域透明背景.png",
        transparent
    )

    # 自动模式下保存完整论文处理步骤
    if information["mode"] == "auto":

        figure_7 = [

            results["roi"],

            results["gray"],

            results["median"],

            results["equalized"]

        ]

        figure_8 = [

            results["binary"],

            results["morphology"],

            results["roi_mask"],

            results["paper_overlay"]

        ]

        # 保存独立子图
        for i in range(4):

            letter = "abcd"[i]

            save_image(
                output_folder
                / f"图4-7({letter}).png",
                figure_7[i]
            )

            save_image(
                output_folder
                / f"图4-8({letter}).png",
                figure_8[i]
            )

        # 生成图4-7
        create_paper_figure(

            figure_7,

            [

                "原始图像及初始处理范围",

                "灰度化结果",

                "中值滤波结果",

                "直方图均衡化结果"

            ],

            output_folder
            / "图4-7_红外图像预处理结果.png"

        )

        # 生成图4-8
        create_paper_figure(

            figure_8,

            [

                "阈值分割结果",

                "形态学开、闭运算结果",

                "管壁约束与轮廓平滑结果",

                "有效区域边界叠加图"

            ],

            output_folder
            / "图4-8_加热区域提取结果.png",

            binary_indices=[0, 1, 2]

        )

    # 如有关联温度矩阵，则计算温度
    if temperature_csv:

        temperature_result = (
            calculate_temperature(
                temperature_csv,
                mask
            )
        )

        information.update(
            temperature_result
        )

        with open(
            output_folder / "区域温度数据.txt",
            "w",
            encoding="utf-8"
        ) as file:

            file.write(
                "CFRP管件加热区域温度统计\\n"
                .replace("\\n", "\n")
            )

            file.write(
                f"最低温度："
                f"{temperature_result['min_temperature']:.2f} ℃\n"
            )

            file.write(
                f"最高温度："
                f"{temperature_result['max_temperature']:.2f} ℃\n"
            )

            file.write(
                f"平均温度："
                f"{temperature_result['mean_temperature']:.2f} ℃\n"
            )

            file.write(
                f"温度标准差："
                f"{temperature_result['std_temperature']:.2f} ℃\n"
            )

    # 保存参数
    with open(

        output_folder / "处理参数.json",

        "w",

        encoding="utf-8"

    ) as file:

        json.dump(
            information,
            file,
            ensure_ascii=False,
            indent=4
        )


# ============================================================
# 12. 图形化操作界面
# ============================================================

class FOTRICApp:

    def __init__(self, root):

        self.root = root

        self.root.title(
            "FOTRIC CFRP管件红外热像处理系统"
        )

        self.root.geometry("1150x760")

        self.root.minsize(850, 550)

        self.root.configure(
            bg="#F1F4F7"
        )

        # 当前图像
        self.image = None

        self.image_path = None

        self.results = None

        self.information = None

        self.temperature_csv = None

        # 图像显示相关参数
        self.photo = None

        self.current_view = "original"

        self.display_mapping = None

        # 鼠标选择模式
        self.selection_mode = None

        self.drag_start = None

        self.polygon_points = []

        # 宽度调整
        self.adjust = 0

        # 创建界面
        self.create_widgets()

    # --------------------------------------------------------
    # 创建界面
    # --------------------------------------------------------

    def create_widgets(self):

        title_frame = tk.Frame(
            self.root,
            bg="#17324D"
        )

        title_frame.pack(
            fill="x"
        )

        self.title_label = tk.Label(

            title_frame,

            text="CFRP管件红外图像处理与加热区域提取",

            bg="#17324D",

            fg="white",

            font=(
                "Microsoft YaHei",
                15,
                "bold"
            ),

            anchor="w",

            padx=20,

            pady=15

        )

        self.title_label.pack(
            fill="x"
        )

        # 顶部操作区域
        toolbar = tk.Frame(
            self.root,
            bg="#F1F4F7"
        )

        toolbar.pack(
            fill="x",
            padx=12,
            pady=10
        )

        buttons = [

            ("打开热像", self.open_image),

            ("自动识别", self.auto_detect),

            ("手动框选", self.rectangle_mode),

            ("手动圈选", self.polygon_mode),

            ("载入掩膜", self.load_mask),

            ("关联温度CSV", self.load_csv),

            ("保存结果", self.save_results)

        ]

        for text, command in buttons:

            ttk.Button(

                toolbar,

                text=text,

                command=command,

                width=13

            ).pack(

                side="left",

                padx=4,

                ipady=6

            )

        # 底部状态栏
        self.status_var = tk.StringVar()

        self.status_var.set(

            "请打开红外热像图片"

        )

        status_label = tk.Label(

            self.root,

            textvariable=self.status_var,

            bg="#E1E9F0",

            fg="#17324D",

            anchor="w",

            font=(
                "Microsoft YaHei",
                10
            ),

            padx=15,

            pady=10

        )

        status_label.pack(

            side="bottom",

            fill="x"

        )

        # 区域调整按钮
        adjust_frame = tk.Frame(

            self.root,

            bg="#F1F4F7"

        )

        adjust_frame.pack(

            side="bottom",

            fill="x",

            padx=12,

            pady=8

        )

        ttk.Button(

            adjust_frame,

            text="区域收窄",

            command=lambda: self.adjust_width(-3),

            width=12

        ).pack(

            side="left",

            padx=4,

            ipady=5

        )

        ttk.Button(

            adjust_frame,

            text="区域加宽",

            command=lambda: self.adjust_width(3),

            width=12

        ).pack(

            side="left",

            padx=4,

            ipady=5

        )

        ttk.Button(

            adjust_frame,

            text="恢复默认",

            command=self.auto_detect,

            width=12

        ).pack(

            side="left",

            padx=4,

            ipady=5

        )

        self.adjust_label = tk.Label(

            adjust_frame,

            text="单侧调整量：0 px",

            bg="#F1F4F7",

            font=(
                "Microsoft YaHei",
                10
            )

        )

        self.adjust_label.pack(

            side="left",

            padx=15

        )

        ttk.Button(

            adjust_frame,

            text="批量复用固定区域",

            command=self.batch_process,

            width=20

        ).pack(

            side="right",

            padx=4,

            ipady=5

        )

        # 各处理步骤显示按钮
        view_frame = tk.Frame(

            self.root,

            bg="#F1F4F7"

        )

        view_frame.pack(

            side="bottom",

            fill="x",

            padx=12,

            pady=5

        )

        views = [

            ("原始图像", "original"),

            ("初始范围", "roi"),

            ("灰度化", "gray"),

            ("中值滤波", "median"),

            ("均衡化", "equalized"),

            ("阈值分割", "binary"),

            ("形态学", "morphology"),

            ("最终掩膜", "mask"),

            ("绿色轮廓", "overlay"),

            ("论文图", "paper_overlay")

        ]

        for text, key in views:

            ttk.Button(

                view_frame,

                text=text,

                width=10,

                command=lambda k=key: self.show_view(k)

            ).pack(

                side="left",

                padx=2,

                ipady=5

            )

        # 图像显示区域
        self.canvas = tk.Canvas(

            self.root,

            bg="#101D2A",

            highlightthickness=0,

            cursor="crosshair"

        )

        self.canvas.pack(

            fill="both",

            expand=True,

            padx=15,

            pady=8

        )

        # 绑定鼠标事件
        self.canvas.bind(

            "<Configure>",

            self.refresh_image

        )

        self.canvas.bind(

            "<ButtonPress-1>",

            self.mouse_press

        )

        self.canvas.bind(

            "<B1-Motion>",

            self.mouse_move

        )

        self.canvas.bind(

            "<ButtonRelease-1>",

            self.mouse_release

        )

        self.canvas.bind(

            "<Button-3>",

            self.undo_polygon_point

        )

        self.root.bind(

            "<Return>",

            self.finish_polygon

        )

        self.root.bind(

            "<Escape>",

            self.cancel_selection

        )

    # --------------------------------------------------------
    # 打开图片
    # --------------------------------------------------------

    def open_image(self):

        path = filedialog.askopenfilename(

            title="选择红外热像图片",

            filetypes=[

                (
                    "图片文件",
                    "*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff"
                ),

                ("所有文件", "*.*")

            ]

        )

        if not path:
            return

        try:

            self.image = read_image(path)

            self.image_path = Path(path)

            self.results = None

            self.information = None

            self.temperature_csv = None

            self.selection_mode = None

            self.polygon_points = []

            self.drag_start = None

            self.adjust = 0

            self.title_label.config(

                text=(
                    "CFRP管件红外图像处理    |    "
                    + self.image_path.name
                )

            )

            self.auto_detect()

        except Exception as error:

            messagebox.showerror(
                "打开失败",
                str(error)
            )

    # --------------------------------------------------------
    # 自动识别
    # --------------------------------------------------------

    def auto_detect(self, reset=True):

        if self.image is None:

            messagebox.showinfo(

                "提示",

                "请先打开热像图片"

            )

            return

        self.selection_mode = None

        self.polygon_points = []

        self.drag_start = None

        if reset:

            self.adjust = 0

        self.adjust_label.config(

            text=f"单侧调整量：{self.adjust} px"

        )

        try:

            self.results, self.information = (

                process_image(

                    self.image,

                    self.adjust

                )

            )

            self.current_view = "overlay"

            self.refresh_image()

            self.update_status()

        except Exception as error:

            self.results = None

            self.information = None

            self.current_view = "original"

            self.refresh_image()

            self.status_var.set(

                f"自动识别失败：{error}，"
                f"可使用手动框选或手动圈选。"

            )

    # --------------------------------------------------------
    # 更新状态栏
    # --------------------------------------------------------

    def update_status(self):

        if self.information is None:
            return

        mode_map = {

            "auto": "自动识别",

            "manual": "手动框选",

            "polygon": "手动圈选",

            "fixed": "固定掩膜"

        }

        mode = mode_map.get(

            self.information["mode"],

            "区域提取"

        )

        x, y, w, h = self.information["bbox"]

        area = self.information["area"]

        self.status_var.set(

            f"{mode}    |    "

            f"区域位置：({x}, {y})    |    "

            f"区域尺寸：{w} × {h}    |    "

            f"有效像素：{area:,}"

        )

    # --------------------------------------------------------
    # 显示指定处理阶段
    # --------------------------------------------------------

    def show_view(self, key):

        if self.image is None:
            return

        if key != "original":

            if self.results is None:

                return

            if key not in self.results:

                self.status_var.set(

                    "该步骤仅适用于自动识别模式"

                )

                return

        self.selection_mode = None

        self.drag_start = None

        self.polygon_points = []

        self.current_view = key

        self.refresh_image()

    # --------------------------------------------------------
    # 刷新图像显示
    # --------------------------------------------------------

    def refresh_image(self, event=None):

        self.canvas.delete("all")

        canvas_width = self.canvas.winfo_width()

        canvas_height = self.canvas.winfo_height()

        if canvas_width < 5 or canvas_height < 5:
            return

        if self.image is None:

            self.canvas.create_text(

                canvas_width / 2,

                canvas_height / 2,

                text="请点击“打开热像”选择红外图像",

                fill="#D4E3EE",

                font=(
                    "Microsoft YaHei",
                    16
                )

            )

            return

        if (

            self.results is not None

            and self.current_view in self.results

        ):

            display_image = self.results[
                self.current_view
            ]

        else:

            display_image = self.image

        height, width = display_image.shape[:2]

        scale = min(

            canvas_width / width,

            canvas_height / height

        )

        display_width = max(

            1,

            round(width * scale)

        )

        display_height = max(

            1,

            round(height * scale)

        )

        x0 = (
            canvas_width - display_width
        ) // 2

        y0 = (
            canvas_height - display_height
        ) // 2

        self.display_mapping = (

            x0,

            y0,

            display_width,

            display_height

        )

        pil_image = to_pil(
            display_image
        )

        if self.current_view in [

            "binary",

            "morphology",

            "mask"

        ]:

            interpolation = (

                Image.Resampling.NEAREST

            )

        else:

            interpolation = (

                Image.Resampling.BILINEAR

            )

        pil_image = pil_image.resize(

            (
                display_width,
                display_height
            ),

            interpolation

        )

        self.photo = ImageTk.PhotoImage(

            pil_image

        )

        self.canvas.create_image(

            x0,

            y0,

            image=self.photo,

            anchor="nw"

        )

        # 显示多点圈选过程
        if self.selection_mode == "polygon":

            self.draw_polygon_preview()

    # --------------------------------------------------------
    # 手动矩形框选
    # --------------------------------------------------------

    def rectangle_mode(self):

        if self.image is None:
            return

        self.selection_mode = "rectangle"

        self.current_view = "original"

        self.polygon_points = []

        self.drag_start = None

        self.refresh_image()

        self.status_var.set(

            "按住鼠标左键拖动，选取最终测温区域。"

        )

    # --------------------------------------------------------
    # 手动多点圈选
    # --------------------------------------------------------

    def polygon_mode(self):

        if self.image is None:
            return

        if self.selection_mode == "polygon":

            self.finish_polygon()

            return

        self.selection_mode = "polygon"

        self.current_view = "original"

        self.polygon_points = []

        self.drag_start = None

        self.refresh_image()

        self.canvas.focus_set()

        self.status_var.set(

            "沿加热区域边界依次单击鼠标左键，"
            "右键撤销，Enter闭合轮廓，Esc取消。"

        )

    # --------------------------------------------------------
    # 坐标转换
    # --------------------------------------------------------

    def canvas_to_image(self, x, y):

        if self.display_mapping is None:
            return None

        x0, y0, dw, dh = (

            self.display_mapping

        )

        height, width = self.image.shape[:2]

        image_x = round(

            (x - x0) * width / dw

        )

        image_y = round(

            (y - y0) * height / dh

        )

        image_x = int(

            np.clip(
                image_x,
                0,
                width - 1
            )

        )

        image_y = int(

            np.clip(
                image_y,
                0,
                height - 1
            )

        )

        return image_x, image_y

    # --------------------------------------------------------
    # 鼠标按下
    # --------------------------------------------------------

    def mouse_press(self, event):

        if self.image is None:
            return

        if self.display_mapping is None:
            return

        x0, y0, dw, dh = (

            self.display_mapping

        )

        if not (

            x0 <= event.x < x0 + dw

            and

            y0 <= event.y < y0 + dh

        ):

            return

        if self.selection_mode == "rectangle":

            self.drag_start = (

                event.x,

                event.y

            )

        elif self.selection_mode == "polygon":

            point = self.canvas_to_image(

                event.x,

                event.y

            )

            self.polygon_points.append(

                point

            )

            self.refresh_image()

    # --------------------------------------------------------
    # 鼠标拖动
    # --------------------------------------------------------

    def mouse_move(self, event):

        if self.drag_start is None:
            return

        if self.selection_mode != "rectangle":
            return

        self.canvas.delete("selection")

        self.canvas.create_rectangle(

            self.drag_start[0],

            self.drag_start[1],

            event.x,

            event.y,

            outline="#00FF00",

            width=2,

            tags="selection"

        )

    # --------------------------------------------------------
    # 鼠标释放
    # --------------------------------------------------------

    def mouse_release(self, event):

        if self.drag_start is None:
            return

        if self.selection_mode != "rectangle":
            return

        start = self.canvas_to_image(

            self.drag_start[0],

            self.drag_start[1]

        )

        end = self.canvas_to_image(

            event.x,

            event.y

        )

        self.drag_start = None

        x1, x2 = sorted(

            [start[0], end[0]]

        )

        y1, y2 = sorted(

            [start[1], end[1]]

        )

        try:

            mask = create_rectangle_mask(

                self.image.shape,

                x1,

                y1,

                x2 - x1 + 1,

                y2 - y1 + 1

            )

            self.results, self.information = (

                process_fixed_mask(

                    self.image,

                    mask,

                    mode="manual"

                )

            )

            self.selection_mode = None

            self.current_view = "overlay"

            self.refresh_image()

            self.update_status()

        except Exception as error:

            messagebox.showerror(

                "区域选择失败",

                str(error)

            )

    # --------------------------------------------------------
    # 多点圈选预览
    # --------------------------------------------------------

    def draw_polygon_preview(self):

        if not self.polygon_points:
            return

        x0, y0, dw, dh = (

            self.display_mapping

        )

        height, width = self.image.shape[:2]

        points = []

        for x, y in self.polygon_points:

            px = x0 + x * dw / width

            py = y0 + y * dh / height

            points.append((px, py))

            self.canvas.create_oval(

                px - 2,

                py - 2,

                px + 2,

                py + 2,

                fill="#00FF00",

                outline="#00FF00"

            )

        if len(points) >= 2:

            coordinates = [

                value

                for point in points

                for value in point

            ]

            self.canvas.create_line(

                *coordinates,

                fill="#00FF00",

                width=2

            )

        if len(points) >= 3:

            self.canvas.create_line(

                points[-1][0],

                points[-1][1],

                points[0][0],

                points[0][1],

                fill="#00FF00",

                dash=(4, 3),

                width=1

            )

    # --------------------------------------------------------
    # 撤销上一个点
    # --------------------------------------------------------

    def undo_polygon_point(self, event=None):

        if self.selection_mode != "polygon":
            return

        if self.polygon_points:

            self.polygon_points.pop()

            self.refresh_image()

    # --------------------------------------------------------
    # 完成多点圈选
    # --------------------------------------------------------

    def finish_polygon(self, event=None):

        if self.selection_mode != "polygon":
            return

        try:

            mask = create_polygon_mask(

                self.image.shape,

                self.polygon_points

            )

            self.results, self.information = (

                process_fixed_mask(

                    self.image,

                    mask,

                    mode="polygon"

                )

            )

            self.selection_mode = None

            self.polygon_points = []

            self.current_view = "overlay"

            self.refresh_image()

            self.update_status()

        except Exception as error:

            messagebox.showerror(

                "圈选失败",

                str(error)

            )

    # --------------------------------------------------------
    # 取消选择
    # --------------------------------------------------------

    def cancel_selection(self, event=None):

        self.selection_mode = None

        self.polygon_points = []

        self.drag_start = None

        if self.results is not None:

            self.current_view = "overlay"

        else:

            self.current_view = "original"

        self.refresh_image()

        self.status_var.set("已取消选择")

    # --------------------------------------------------------
    # 微调自动识别区域宽度
    # --------------------------------------------------------

    def adjust_width(self, change):

        if self.results is None:
            return

        if self.information["mode"] != "auto":

            messagebox.showinfo(

                "提示",

                "宽度调整仅适用于自动识别模式"

            )

            return

        self.adjust += change

        self.adjust = int(

            np.clip(

                self.adjust,

                -48,

                48

            )

        )

        self.auto_detect(reset=False)

    # --------------------------------------------------------
    # 载入固定掩膜
    # --------------------------------------------------------

    def load_mask(self):

        if self.image is None:

            messagebox.showinfo(

                "提示",

                "请先打开待处理图片"

            )

            return

        path = filedialog.askopenfilename(

            title="选择之前保存的ROI_mask.png",

            filetypes=[

                ("PNG掩膜", "*.png")

            ]

        )

        if not path:
            return

        try:

            data = np.fromfile(

                path,

                dtype=np.uint8

            )

            mask = cv.imdecode(

                data,

                cv.IMREAD_UNCHANGED

            )

            if mask is None:

                raise ValueError("掩膜读取失败")

            if mask.ndim != 2:

                raise ValueError(
                    "请选择单通道黑白掩膜"
                )

            if not np.all(

                (mask == 0)
                |
                (mask == 255)

            ):

                raise ValueError(
                    "掩膜必须只包含0和255"
                )

            self.results, self.information = (

                process_fixed_mask(

                    self.image,

                    mask,

                    mode="fixed"

                )

            )

            self.selection_mode = None

            self.current_view = "overlay"

            self.refresh_image()

            self.update_status()

        except Exception as error:

            messagebox.showerror(

                "载入失败",

                str(error)

            )

    # --------------------------------------------------------
    # 关联温度数据
    # --------------------------------------------------------

    def load_csv(self):

        if self.results is None:

            messagebox.showinfo(

                "提示",

                "请先确定加热区域"

            )

            return

        path = filedialog.askopenfilename(

            title="选择原始温度矩阵CSV",

            filetypes=[

                ("CSV文件", "*.csv")

            ]

        )

        if not path:
            return

        try:

            result = calculate_temperature(

                path,

                self.results["mask"]

            )

            self.temperature_csv = path

            self.status_var.set(

                f"平均温度："
                f"{result['mean_temperature']:.2f} ℃    "

                f"最高温度："
                f"{result['max_temperature']:.2f} ℃    "

                f"最低温度："
                f"{result['min_temperature']:.2f} ℃"

            )

            messagebox.showinfo(

                "区域温度统计",

                f"平均温度："
                f"{result['mean_temperature']:.2f} ℃\n"

                f"最高温度："
                f"{result['max_temperature']:.2f} ℃\n"

                f"最低温度："
                f"{result['min_temperature']:.2f} ℃\n"

                f"温度标准差："
                f"{result['std_temperature']:.2f} ℃"

            )

        except Exception as error:

            messagebox.showerror(

                "温度读取失败",

                str(error)

            )

    # --------------------------------------------------------
    # 保存当前处理结果
    # --------------------------------------------------------

    def save_results(self):

        if self.selection_mode == "polygon":

            self.finish_polygon()

            if self.selection_mode == "polygon":
                return

        if self.results is None:

            messagebox.showinfo(

                "提示",

                "请先完成区域识别"

            )

            return

        folder = filedialog.askdirectory(

            title="选择处理结果保存位置"

        )

        if not folder:
            return

        try:

            output_folder = make_output_folder(

                Path(folder)

                / self.image_path.stem

            )

            export_results(

                output_folder,

                self.results,

                self.information.copy(),

                self.temperature_csv

            )

            self.status_var.set(

                f"保存成功：{output_folder}"

            )

            open_folder = messagebox.askyesno(

                "保存成功",

                f"结果已保存至：\n"
                f"{output_folder}\n\n"
                f"是否打开保存文件夹？"

            )

            if open_folder and os.name == "nt":

                os.startfile(

                    str(output_folder.resolve())

                )

        except Exception as error:

            messagebox.showerror(

                "保存失败",

                str(error)

            )

    # --------------------------------------------------------
    # 批量复用固定测温区域
    # --------------------------------------------------------

    def batch_process(self):

        if self.results is None:

            messagebox.showinfo(

                "提示",

                "请先确定需要复用的测温区域"

            )

            return

        files = filedialog.askopenfilenames(

            title="选择相同机位的多张热像图片",

            filetypes=[

                (

                    "图片文件",

                    "*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff"

                )

            ]

        )

        if not files:
            return

        use_csv = messagebox.askyesnocancel(

            "批量温度计算",

            "是否读取每张图片对应的同名CSV温度矩阵？\n\n"
            "选择“否”仅输出区域轮廓图。"

        )

        if use_csv is None:
            return

        folder = filedialog.askdirectory(

            title="选择批量处理结果保存位置"

        )

        if not folder:
            return

        output = make_output_folder(

            Path(folder)

            / "固定区域批量处理"

        )

        mask = self.results["mask"].copy()

        save_image(

            output / "ROI_mask.png",

            mask

        )

        success_count = 0

        with open(

            output / "温度统计汇总.csv",

            "w",

            encoding="utf-8-sig",

            newline=""

        ) as file:

            writer = csv.writer(file)

            writer.writerow([

                "序号",

                "图片名称",

                "有效区域像素数",

                "最低温度℃",

                "平均温度℃",

                "最高温度℃",

                "温度标准差℃",

                "处理状态"

            ])

            for index, path in enumerate(

                sorted(files),

                start=1

            ):

                path = Path(path)

                try:

                    image = read_image(path)

                    if (
                        image.shape[:2]
                        != mask.shape
                    ):

                        raise ValueError(
                            "图像尺寸与掩膜不一致"
                        )

                    overlay = draw_green_contour(

                        image,

                        mask

                    )

                    save_image(

                        output

                        / f"{index:04d}_{path.stem}_轮廓.png",

                        overlay

                    )

                    if use_csv:

                        csv_path = path.with_suffix(

                            ".csv"

                        )

                        temperature = (

                            calculate_temperature(

                                csv_path,

                                mask

                            )

                        )

                        writer.writerow([

                            index,

                            path.name,

                            cv.countNonZero(mask),

                            temperature[
                                "min_temperature"
                            ],

                            temperature[
                                "mean_temperature"
                            ],

                            temperature[
                                "max_temperature"
                            ],

                            temperature[
                                "std_temperature"
                            ],

                            "成功"

                        ])

                    else:

                        writer.writerow([

                            index,

                            path.name,

                            cv.countNonZero(mask),

                            "",

                            "",

                            "",

                            "",

                            "仅输出轮廓图"

                        ])

                    success_count += 1

                except Exception as error:

                    writer.writerow([

                        index,

                        path.name,

                        "",

                        "",

                        "",

                        "",

                        "",

                        str(error)

                    ])

                self.status_var.set(

                    f"正在处理："
                    f"{index}/{len(files)}"

                )

                self.root.update_idletasks()

        messagebox.showinfo(

            "批量处理完成",

            f"成功处理："
            f"{success_count}/{len(files)} 张\n\n"

            f"保存位置：\n{output}"

        )


# ============================================================
# 13. 程序主入口
# ============================================================

if __name__ == "__main__":

    root = tk.Tk()

    app = FOTRICApp(root)

    root.mainloop()