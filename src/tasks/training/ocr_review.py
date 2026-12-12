"""OCR 复盘探针：每次科目预览存一张原图 + OCR 文本 + 识别结果。

用户 2026-12-12 口径：下一局每张训练 OCR 都存图，一次训练 6 科、一周 6 天、
7 周约 200 多张，生成一个页面把「OCR 原图 / OCR 文本 / 识别结果」放在一起对比。

不参与任何判断：写盘失败只打 debug 日志，绝不影响训练。
开关是配置项 `OCR复盘`（默认关；开发版配置里打开）。
"""

import json
import os
import time

import cv2

from src.tasks.training.constants import JPEG_PARAMS, PROJECT_ROOT

BASE = os.path.join(PROJECT_ROOT, "logs", "ocr_review")


def enabled(task):
    return bool(task.config.get("OCR复盘"))


def capture(task, texts, subject, preview, frame, source):
    """存一帧 + 一条 JSON；返回图片路径，失败返回 None。"""
    if not enabled(task):
        return None
    if frame is None or not getattr(frame, "any", lambda: True)():
        return None
    try:
        run = os.path.basename(getattr(task.evidence, "round_dir", "") or "run")
        out_dir = os.path.join(BASE, run)
        os.makedirs(out_dir, exist_ok=True)
        stamp = time.strftime("%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}"
        stem = f"{stamp}_{subject}_{source}"
        img_path = os.path.join(out_dir, stem + ".jpg")
        ok, buf = cv2.imencode(".jpg", frame, JPEG_PARAMS)
        if not ok:
            return None
        buf.tofile(img_path)
        week = day = None
        try:
            week, day = task.current_day(texts)
        except Exception:                                # noqa: BLE001
            pass
        data = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "run": run,
            "week": week,
            "day": day,
            "subject": subject,
            "source": source,
            "frame": os.path.relpath(img_path, BASE).replace("\\", "/"),
            "ocr": [{"name": b.name, "x": int(b.x), "y": int(b.y),
                     "w": int(b.width), "h": int(b.height),
                     "conf": None if b.confidence is None
                     else round(float(b.confidence), 3)}
                    for b in (texts or [])],
            "preview": dict(preview or {}),
        }
        with open(os.path.join(out_dir, stem + ".json"), "w",
                  encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        return img_path
    except Exception as e:                               # noqa: BLE001
        if hasattr(task, "log_debug"):
            task.log_debug(f"OCR复盘存图失败: {e}")
        return None
