"""Read the numeric temperature legend rendered by the FOTRIC 628C video OSD."""

import re

import cv2
import numpy as np


# The 628C uses a seven-pixel bitmap font in its 320×240 OSD. The digit 1
# and the decimal point are narrower than the other digits.
GLYPHS = {
    "0": "01110 10001 10001 10101 10001 10001 01110",
    "1": "01 11 01 01 01 01 01",
    "2": "01110 10001 10001 00010 00100 01000 11111",
    "3": "11111 00010 00100 01110 00001 10001 01110",
    "4": "00010 01010 01010 10010 11111 00010 00010",
    "5": "11111 10000 10000 11110 00001 00001 11110",
    "6": "01110 10001 10000 10110 11001 10001 01110",
    "7": "11111 00001 00010 00010 00100 00100 00100",
    "8": "01110 10001 10001 01110 10001 10001 01110",
    "9": "01110 10001 10001 01111 00001 10001 01110",
    ".": "00 00 00 00 00 11 11",
    "-": "00000 00000 00000 11111 00000 00000 00000",
}
TEMPLATES = {key: np.array([[bit == "1" for bit in row] for row in glyph.split()])
             for key, glyph in GLYPHS.items()}
CELSIUS = np.array([[bit == "1" for bit in row] for row in
                    "101001110 010010001 000010000 000010000 000010000 000010001 000001110".split()])
KERNEL = np.ones((3, 3), np.uint8)
NUMBER = re.compile(r"-?[0-9]{1,3}\.[0-9]\Z")


def read_glyph(pixels):
    candidates = sorted((np.count_nonzero(pixels != template), char)
                        for char, template in TEMPLATES.items() if pixels.shape == template.shape)
    if not candidates or candidates[0][0] > 2:
        return "?"
    if len(candidates) > 1 and candidates[1][0] - candidates[0][0] < 2:
        return "?"
    return candidates[0][1]


def contrast_thresholds(pixels):
    # Lift faint digits with their local contrast, without treating texture in
    # a nearly flat patch as text.
    background, foreground = np.percentile(pixels, (50, 92))
    contrast = foreground - background
    if contrast < 12:
        return ()
    return tuple(dict.fromkeys(max(8, round(background + contrast * fraction))
                               for fraction in (.34, .46, .58)))


def read_osd_number(bits, groups):
    # The 320 px OSD puts the two integer digits directly before column
    # 301 and the last digit against column 310. Accept a missing serif
    # or one missing decimal column only at these exact positions.
    chars = [read_glyph(bits[:, g[0]:g[-1]+1]) for g in groups]
    if (bits.shape == (7, 46) and len(groups) == 4 and
            groups[1][0] == 27 and groups[1][-1] == 31 and
            groups[2][0] in (33, 34) and groups[2][-1] in (33, 34) and
            groups[3][-1] == 42):
        if groups[0].tolist() == [25] and bits[:, 25].all():
            chars[0] = "1"
        if len(groups[2]) == 1 and np.array_equal(bits[:, groups[2][0]], TEMPLATES["."][:, 0]):
            chars[2] = "."
    return "".join(chars)


def read_label(pixels, thresholds):
    numbers = []
    for threshold in thresholds:
        bits = pixels >= threshold
        columns = np.flatnonzero(bits.any(axis=0))
        if not columns.size or columns[-1] < pixels.shape[1] - 6:
            continue  # The camera right-aligns both scale labels.
        groups = np.split(columns, np.flatnonzero(np.diff(columns) > 1) + 1)
        number = read_osd_number(bits, groups)
        if NUMBER.fullmatch(number):
            numbers.append(float(number))
    if len(numbers) >= 2 and len(set(numbers)) == 1:
        return numbers[0]
    return None


def adaptive_label(pixels):
    value = read_label(pixels, contrast_thresholds(pixels[:, -28:]))
    if value is not None:
        return value
    # Reject isolated top-hat speckles from H.264 blocks. A real decimal
    # point occupies two rows, and every digit has at least two strokes.
    filtered = pixels.copy()
    for threshold in contrast_thresholds(pixels[:, -28:]):
        bits = (pixels >= threshold).astype(np.uint8)
        isolated = (bits != 0) & (cv2.filter2D(bits, -1, KERNEL, borderType=cv2.BORDER_CONSTANT) == 1)
        filtered[isolated] = 0
    return read_label(filtered, contrast_thresholds(filtered[:, -28:]))


def celsius_visible(detail, thresholds):
    return sum(np.count_nonzero((detail >= threshold) != CELSIUS) <= 4
               for threshold in thresholds)


def stroke_contrast(gray, y, left, right):
    # The camera switches ink polarity even within a digit. Estimate the
    # local background per column from the strips just outside the text.
    strip = gray[y-3:y+10, left:right]
    background = np.median(np.vstack((strip[:3], strip[-3:])), axis=0)
    return np.abs(strip[3:10] - background).astype(np.uint8)


def scale_label(gray, row):
    strokes = stroke_contrast(gray, row, 268, 314)
    # The last stroke ends at x=310. With the wide fractional glyph and
    # the two-column decimal present, x=303..305 is a fixed empty gap.
    strokes[:, 43:] = 0
    if (np.all(strokes[5:, 33:35] >= 30) and
            np.all(strokes[:, [38, 42]].max(axis=0) >= 45)):
        strokes[:, 35:38] = 0
    # The short right tip of '4' can be much fainter than its stem.
    # Still require agreement across thresholds including the faint end.
    value = read_label(strokes, range(30, 62, 3))
    return value if value is not None else adaptive_label(strokes)


def read_legend(frame):
    """Return the legend geometry and Celsius endpoints, or None for an unreadable OSD."""
    height, width = frame.shape[:2]
    if width * 3 != height * 4 or height < 240:
        return None
    reference = frame if (width, height) == (320, 240) else cv2.resize(frame, (320, 240), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY)
    unit = stroke_contrast(gray, 228, 6, 15)
    celsius = celsius_visible(unit, (38, 45, 52, 59)) >= 2
    high = scale_label(gray, 27)
    low = scale_label(gray, 159)
    if not celsius or high is None or low is None:
        # Retain the white-text detector for steep gradients behind a label.
        detail = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, KERNEL)
        if not celsius:
            celsius = celsius_visible(detail[228:235, 6:15], (35,)) == 1
        if high is None:
            high = read_label(detail[27:34, 268:314], (29, 35, 41))
        if low is None:
            low = read_label(detail[159:166, 268:314], (29, 35, 41))
    if not celsius or high is None or low is None:
        # White OSD strokes over a warm false color can have little grayscale
        # contrast and still be visible in one color channel.
        detail = cv2.morphologyEx(reference, cv2.MORPH_TOPHAT, KERNEL).max(axis=2)
        if not celsius:
            unit = detail[228:235, 6:15]
            if celsius_visible(unit, contrast_thresholds(unit)) < 2:
                return None
        if high is None:
            high = adaptive_label(detail[27:34, 268:314])
        if low is None:
            low = adaptive_label(detail[159:166, 268:314])
    if high is None or low is None or not -50 <= low < high <= 999:
        return None
    palette = np.median(reference[37:155, 303:308], axis=1)
    if np.linalg.norm(palette[0] - palette[-1]) < 40:
        return None
    return round(width * 305 / 320), round(height * 37 / 240), round(height * 154 / 240), low, high


def image_area(shape, region):
    """Clip a rectangle to the thermogram, excluding the camera's OSD margins."""
    height, width = shape[:2]
    x, y, span_x, span_y = region
    margin = round(height * 14 / 240)
    right = min(x + span_x, round(width * 268 / 320))
    bottom = min(y + span_y, height - margin)
    left, top = max(x, 0), max(y, margin)
    if right - left < 3 or bottom - top < 3:
        return None
    return left, top, right - left, bottom - top


def region_pixels(frame, region):
    """Take pixels in a manual selection, excluding the OSD overlays."""
    height, width = frame.shape[:2]
    x, y, span_x, span_y = region
    left, top = max(0, x), max(0, y)
    right, bottom = min(width, x + span_x), min(height, y + span_y)
    if right <= left or bottom <= top:
        return np.empty((0, 3), dtype=frame.dtype)

    valid = np.ones((bottom - top, right - left), dtype=bool)
    # Keep the usable portions of the top and bottom rows. Allow for the
    # logo, timestamp, unit/emissivity, signed labels and H.264 edge bleed.
    for x0, y0, x1, y1 in ((0, 2, 36, 15), (214, 2, 316, 15), (0, 225, 64, 240),
                            (278, 24, 314, 36), (298, 35, 312, 157), (278, 157, 314, 169)):
        x0, x1 = max(left, round(x0 * width / 320)), min(right, round(x1 * width / 320))
        y0, y1 = max(top, round(y0 * height / 240)), min(bottom, round(y1 * height / 240))
        if x0 < x1 and y0 < y1:
            valid[y0 - top:y1 - top, x0 - left:x1 - left] = False
    return frame[top:bottom, left:right][valid]
