"""把排查用的截图 / OCR 框存成 ok-script 自带「诊断」页认得的 PNG 对。

诊断页（`ok.ui.qt.debug.diagnosis_page`）只扫 `og.ok.screenshot.screenshot_folder`
根目录下的扁平 PNG：`<timestamp>_<name>_original.png` 和
`<timestamp>_<name>_boxed.png`。子目录、JPEG、单独的 txt 它都不显示，
所以这里按同样的命名和目录写，文件名统一带 `winter_` 前缀方便在列表里找。
"""

import os
import re
import shutil
import time

import cv2
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def screenshot_folder():
    """诊断页扫的目录（以运行中的 ok-script 为准）。"""
    try:
        from ok import og
        folder = getattr(getattr(og.ok, "screenshot", None),
                         "screenshot_folder", None)
        if folder:
            return str(folder)
    except Exception:                                # noqa: BLE001
        pass
    return os.path.join(os.getcwd(), "screenshots")


def _safe(text):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(text or "")).strip("_")[:48] or "shot"


def _font(size=16):
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for name in ("msyh.ttc", "msyh.ttf", "simsun.ttc", "arial.ttf"):
        path = os.path.join(fonts, name)
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                pass
    return ImageFont.load_default()


def save_shot(frame, texts, tag, folder=None):
    """写 `<stem>_original.png` + `<stem>_boxed.png`，返回不含后缀的 stem 路径。

    `frame` 为空或不是图像时返回 None。文件名带当前时间，避免覆盖旧图。
    """
    if frame is None or not hasattr(frame, "shape") or not getattr(frame, "size", 0):
        return None
    folder = folder or screenshot_folder()
    os.makedirs(folder, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S-") + f"{int(time.time() * 1000) % 1000:03d}"
    stem = f"{stamp}_{_safe(tag)}"
    base = os.path.join(folder, stem)
    n = 2
    while os.path.exists(base + "_original.png"):
        base = os.path.join(folder, f"{stem}_{n}")
        n += 1
    if frame.ndim == 2:
        rgb = cv2.cvtColor(frame, cv2.COLOR_GRAY2RGB)
    else:
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    image = Image.fromarray(rgb)
    image.save(base + "_original.png")
    boxed = image.copy()
    draw = ImageDraw.Draw(boxed)
    font = _font()
    for t in texts or []:
        try:
            x, y = int(t.x), int(t.y)
            w, h = int(t.width), int(t.height)
        except (AttributeError, TypeError, ValueError):
            continue
        if w <= 0 or h <= 0:
            continue
        draw.rectangle([x, y, x + w, y + h], outline=(255, 60, 60), width=2)
        text = str(getattr(t, "name", "") or "").strip()
        if text:
            draw.text((x, max(0, y - 16)), text, fill=(255, 60, 60),
                      font=font, stroke_width=1, stroke_fill=(0, 0, 0))
    boxed.save(base + "_boxed.png")
    return base


def copy_pair(stem, dest_dir):
    """把一张 shot 的 original/boxed 复制到审查包目录，返回复制了几张。"""
    if not stem:
        return 0
    os.makedirs(dest_dir, exist_ok=True)
    copied = 0
    for suffix in ("_original.png", "_boxed.png"):
        src = stem + suffix
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(dest_dir, os.path.basename(src)))
            copied += 1
    return copied
