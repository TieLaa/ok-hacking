"""黄框选项页采集器（2026-12-29 用户口径）：开发版把这类页面的素材抓全。

主人要拿这些图**重写卡片实例化方案**，所以采集器不只存图，还要存下重建实例所需的
全部事实：每个卡片的矩形、标题 OCR 文本、效果文本（卡片下方那条）、几何关系。

为什么单独一个模块而不是塞进 evidence：
- 存证（evidence）是**按局清理**的临时素材，3 天就没了；这里要的是**长期素材**
  （主人跑几轮游戏后拿来回看、重写判据），所以落在 `logs/choice_samples/`，人工清。
- 只在开发版写（`retention.LOG_NAMES` 里登记为 `dev`），安装版不落盘。

采集时机：`handle_event_choice` 认出黄框选项组时（`_yellow_choice_group` 非空）调用。
同一页会连续多帧命中 → 用「内容指纹」去重，同一组合只存一份。
"""

import hashlib
import json
import os
import time

from src.tasks import retention

#: 采集根目录（与 logs/ 平级但在 logs/ 里，主人一眼能找到）
SAMPLE_ROOT = os.path.join(retention.LOG_ROOT, "choice_samples")

#: 同一页最多留几张（内容指纹相同的后续帧只更新计数，不重复存图）
MAX_PER_FINGERPRINT = 3


def _enabled(task):
    """只在开发版 + 登记表开关打开时采集。"""
    return retention.log_enabled("choice_samples", getattr(task, "config", None))


def _write_png(path, bgr):
    """写 PNG（中文路径安全：imencode + 字节写，见 evidence.write_jpg 的同款理由）。"""
    import cv2
    ok, buf = cv2.imencode(".png", bgr)
    if not ok:
        return False
    with open(path, "wb") as f:
        f.write(buf.tobytes())
    return True


def _card_texts(task, texts, rect):
    """卡片内的标题文字（取最高的一个框 = 标题字号最大）。"""
    bx, by, bw, bh = rect
    inside = [t for t in texts
              if bx <= (t.x + t.width / 2) <= bx + bw
              and by <= (t.y + t.height / 2) <= by + bh]
    names = [t for t in inside
             if 2 <= len(t.name.strip()) <= 12 and not t.name.strip().isdigit()]
    name_box = max(names, key=lambda t: t.height) if names else None
    return name_box, inside


def _effect_texts(task, texts, rect, name_box=None):
    """卡片**下半部**的效果文字（白色圆角条里的那一行）。

    为什么不能用「框内 + 含数字」：实测（主人 2026-12-29 提供的实帧
    `1226-182951_handle_event_choice.jpg`，1600x900）——黄色卡片框是
    (338,717,433,133)，标题「泡茶一起吃吧」在 y=732（框内**上部**），
    效果条「精力+10」在 y=796（框内**下部**，中心 811.5）；另一张卡的效果
    「获得防守」**没有数字**，旧判据 `any(ch.isdigit())` 把它整个漏掉。

    规则：标题中心之下、卡片框底（含往下 0.10 屏高的容差）之内、
    水平中心与卡片中心相差 < 0.12 屏宽的文字 = 该卡的效果。
    """
    bx, by, bw, bh = rect
    h, w = task.height, task.width
    cx = (bx + bw / 2) / w
    if name_box is not None:
        below_title = (name_box.y + name_box.height) - 8
    else:
        below_title = by + bh * 0.45
    limit = by + bh + h * 0.10
    return [t for t in texts
            if below_title <= (t.y + t.height / 2) <= limit
            and abs((t.x + t.width / 2) / w - cx) < 0.12]


def collect_choice_samples(task, texts, group, kind, cards=None, geometric=None):
    """把一个黄框选项页存下来。返回存的目录（没存返回 None）。

    `group` = `_yellow_choice_group()` 的结果（每个元素 (x, y, w, h)）。
    `cards` = `choices.build_cards()` 的卡片实例（有就复用，省一次归属计算）。
    `geometric` = 几何闸结果（"pass"/"fail"），写进 meta 供复检用。
    """
    if not _enabled(task):
        return None
    frame = task.frame
    if frame is None or not getattr(frame, "any", lambda: True)():
        return None
    try:
        import cv2
    except Exception:                              # noqa: BLE001
        return None

    if not cards:
        cards = []
        for (bx, by, bw, bh) in group:
            rect = (bx, by, bw, bh)
            name_box, inside = _card_texts(task, texts, rect)
            effects = _effect_texts(task, texts, rect, name_box)
            cards.append({
                "rect": list(rect),
                "name": name_box.name.strip() if name_box else "",
                "name_rect": ([name_box.x, name_box.y, name_box.width, name_box.height]
                              if name_box else None),
                "inside_texts": [t.name.strip() for t in inside],
                "effect_texts": [t.name.strip() for t in effects],
                "effect_rects": [[t.x, t.y, t.width, t.height] for t in effects],
                "rel": [round((bx + bw / 2) / task.width, 4),
                        round((by + bh / 2) / task.height, 4),
                        round(bw / task.width, 4),
                        round(bh / task.height, 4)],
            })

    # 内容指纹：卡片名 + 效果文本（同一页多帧只存一份）
    fingerprint_src = "|".join(
        f"{c['name']}>{','.join(c['effect_texts'])}" for c in cards)
    fingerprint = hashlib.sha1(fingerprint_src.encode("utf-8")).hexdigest()[:12]

    day_dir = os.path.join(SAMPLE_ROOT, time.strftime("%Y%m%d"))
    os.makedirs(day_dir, exist_ok=True)
    existing = [n for n in os.listdir(day_dir) if fingerprint in n]
    if len(existing) >= MAX_PER_FINGERPRINT:
        return None

    stamp = time.strftime("%H%M%S")
    stem = f"{stamp}_{fingerprint}_{kind}"

    # 整帧（PNG，无损）
    _write_png(os.path.join(day_dir, f"{stem}_full.png"), frame)

    # 每张卡片裁图（含效果条区域）
    for i, c in enumerate(cards, 1):
        x, y, bw, bh = c["rect"]
        pad_x = int(bw * 0.15)
        pad_y = int((task.height - y) * 0.12) + 20
        x1 = max(0, x - pad_x)
        y1 = max(0, y - 10)
        x2 = min(task.width, x + bw + pad_x)
        y2 = min(task.height, y + bh + pad_y)
        if x2 - x1 > 4 and y2 - y1 > 4:
            _write_png(os.path.join(day_dir, f"{stem}_card{i}.png"), frame[y1:y2, x1:x2])

    # 识别复检信息（2026-12-29 用户口径）：跑完几局扫一遍这些 json，
    # 就能列出所有「没认全的选项页」，不用人肉翻图。
    missing = []
    for i, c in enumerate(cards, 1):
        if not c.get("name") or not c.get("effect_texts"):
            missing.append("card%d" % i)
    recognition = {
        "geometric": geometric or "unknown",
        "cards_expected": 2,
        "cards_found": len(cards),
        "missing": missing,
        "incomplete": bool(missing),
    }

    meta = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "round": getattr(getattr(task, "evidence", None), "round_id", ""),
        "kind": kind,
        "width": task.width,
        "height": task.height,
        "fingerprint": fingerprint,
        "cards": cards,
        "recognition": recognition,
        "all_texts": [t.name.strip() for t in texts],
    }
    with open(os.path.join(day_dir, f"{stem}.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    task.log_info(f"选项页采样已存：{os.path.join(day_dir, stem)}（{len(cards)} 张卡）")
    return os.path.join(day_dir, stem)
