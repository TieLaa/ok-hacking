r"""商店页卡片探针（只读测试工具，不点击，直接调正式解析）。

用法：
    .venv\Scripts\python.exe tools\shop_card_probe.py
    .venv\Scripts\python.exe tools\shop_card_probe.py --image some_shop.jpg
    .venv\Scripts\python.exe tools\shop_card_probe.py --out logs\shop_card_probe\run1

抓当前游戏窗口整帧（或读 --image），跑一次 OCR，调用正式
TrainingParsersMixin.read_shop_items / shop_cards_parse：
1. 输出每张卡字段、完整性、被裁切的第 7 件文字；
2. 同时跑旧 read_shop_items_by_text 对比差异；
3. 保存 frame.jpg / marked.jpg / ocr.txt / result.txt / result.json。
"""
import argparse
import datetime
import json
import os
import re
import sys
import time

import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ok.feature.Box import Box  # noqa: E402
from src.tasks.training import codex  # noqa: E402
from src.tasks.training.constants import JPEG_PARAMS  # noqa: E402
from src.tasks.training.parsers import TrainingParsersMixin  # noqa: E402
from tools import _capture, _ocr  # noqa: E402
from tools._console import utf8_stdout  # noqa: E402


def imread_unicode(path):
    import numpy as np
    data = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def imwrite_jpg(path, img):
    ok, buf = cv2.imencode(".jpg", img, JPEG_PARAMS)
    if not ok:
        raise RuntimeError(f"imencode failed: {path}")
    buf.tofile(path)


class ProbeTask(TrainingParsersMixin):
    def __init__(self, frame, texts):
        self.frame = frame
        self.width = frame.shape[1]
        self.height = frame.shape[0]
        self._texts = texts

    def log_warning(self, msg, **kwargs):
        pass

    def log_debug(self, msg, **kwargs):
        pass


def ocr_boxes(frame):
    return [
        Box(x=x, y=y, width=w, height=h, name=text, confidence=score)
        for text, x, y, w, h, score in _ocr.items(frame)
    ]


def looks_like_shop_page(texts):
    names = [t.name.strip() for t in texts]
    if any("上新时间" in s for s in names):
        return True
    return ("商店" in names
            and any("剩余" in s or "能力详情" in s or "售罄" in s for s in names))


def parse_refresh_days(texts, width, height):
    bottom = []
    for t in texts:
        cx = (t.x + t.width / 2) / width
        cy = (t.y + t.height / 2) / height
        if 0.76 <= cy <= 0.90 and cx <= 0.55:
            bottom.append(t)
    bottom.sort(key=lambda t: (round((t.y + t.height / 2) / (height * 0.045)), t.x))
    line = "".join(t.name.replace(" ", "") for t in bottom)
    m = re.search(r"上新时间.*?(\d+)\s*天后", line) or re.search(r"(\d+)\s*天?后", line)
    return int(m.group(1)) if m else None


def _box_brief(t):
    if t is None:
        return None
    return {"text": t.name, "box": [t.x, t.y, t.width, t.height]}


def annotate(frame, cards, clipped, unassigned):
    img = frame.copy()
    colors = {
        "name": (255, 160, 0), "price": (0, 0, 255),
        "stock": (0, 165, 255), "sold": (255, 0, 255),
    }
    for idx, card in enumerate(cards, 1):
        rx, ry, rw, rh = card["rect"]
        cv2.rectangle(img, (rx, ry), (rx + rw, ry + rh), (0, 255, 0), 2)
        cv2.putText(img, f"C{idx}", (rx + 4, ry + 18),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)
        for key, color_key in (("name_box", "name"), ("price_box", "price"),
                               ("stock_box", "stock"), ("sold_box", "sold")):
            t = card.get(key)
            if t is None:
                continue
            color = colors[color_key]
            cv2.rectangle(img, (t.x, t.y), (t.x + t.width, t.y + t.height), color, 2)
            cv2.putText(img, key.split("_")[0], (t.x, max(12, t.y - 3)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)
    for item in clipped:
        x, y, w, h = item["box"]
        cv2.rectangle(img, (x, y), (x + w, y + h), (128, 128, 128), 1)
    for t in unassigned:
        cv2.rectangle(img, (t.x, t.y), (t.x + t.width, t.y + t.height),
                      (160, 160, 160), 1)
    return img


def compare_items(new_items, old_items):
    diffs = []
    if len(new_items) != len(old_items):
        diffs.append(f"数量不同：卡片 {len(new_items)} vs 旧解析 {len(old_items)}")
    for i in range(min(len(new_items), len(old_items))):
        a, b = new_items[i], old_items[i]
        for field in ("name", "price", "quality", "stock"):
            if a.get(field) != b.get(field):
                diffs.append(
                    f"第 {i + 1} 件 {field} 不同：卡片={a.get(field)!r} "
                    f"旧解析={b.get(field)!r}（卡片名={a.get('name')!r}）")
    return diffs


def save_outputs(out_dir, frame, texts, info, old_items, meta):
    os.makedirs(out_dir, exist_ok=True)
    imwrite_jpg(os.path.join(out_dir, "frame.jpg"), frame)
    cards = info.get("cards") or []
    clipped = info.get("clipped") or []
    unassigned = info.get("unassigned") or []
    imwrite_jpg(os.path.join(out_dir, "marked.jpg"),
                annotate(frame, cards, clipped, unassigned))
    with open(os.path.join(out_dir, "ocr.txt"), "w", encoding="utf-8", newline="\n") as f:
        for t in texts:
            f.write(f"{t.name}\t({t.x},{t.y},{t.width},{t.height})\t{t.confidence:.2f}\n")

    lines = ["== 商店卡片探针 =="]
    lines.append(f"画面 {frame.shape[1]}x{frame.shape[0]}｜零用钱 {meta.get('money')}"
                 f"｜下次上新 {meta.get('refresh_days')} 天后")
    lines.append(f"检测到卡片 {len(cards)} 张｜完整={info.get('complete')}"
                 f"｜legacy={info.get('legacy')}")
    simple_cards = []
    for idx, c in enumerate(cards, 1):
        state = "售罄" if c["sold_out"] else "在售"
        stock = "?" if c["stock"] is None else c["stock"]
        mark = "完整" if c["complete"] else "不完整"
        unknown = "｜未收录" if c.get("name") and not codex.known(c["name"]) else ""
        backfill = "（表价补0元）" if c.get("price_backfilled") else ""
        lines.append(
            f"C{idx} {c['rect']}｜{c['name']}｜价格 {c['price']}{backfill}"
            f"｜品质 {c['quality']}｜剩余 {stock}｜{state}｜{mark}{unknown}")
        simple_cards.append({
            "rect": c["rect"], "name": c["name"], "price": c["price"],
            "quality": c["quality"], "stock": c["stock"],
            "sold_out": c["sold_out"], "complete": c["complete"],
            "known": bool(c.get("name") and codex.known(c["name"])),
            "name_box": _box_brief(c.get("name_box")),
            "price_box": _box_brief(c.get("price_box")),
            "stock_box": _box_brief(c.get("stock_box")),
            "sold_box": _box_brief(c.get("sold_box")),
        })
    if clipped:
        lines.append("已排除底部裁切的第7件文字：" + "、".join(
            f"{t['text']}@({t['box'][0]},{t['box'][1]},{t['box'][2]},{t['box'][3]})"
            for t in clipped))
    if unassigned:
        lines.append("未归属文字框：" + "、".join(
            f"{t.name}@({t.x},{t.y},{t.width},{t.height})" for t in unassigned))
    lines.append("旧 read_shop_items_by_text：" + "、".join(
        f"{i.get('name')}({i.get('price')}/{i.get('quality')}/剩余{i.get('stock')})"
        for i in old_items))
    lines.append("差异：" + ("无" if not meta.get("diffs") else "；".join(meta["diffs"])))
    with open(os.path.join(out_dir, "result.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as f:
        json.dump({
            "source": meta.get("source"),
            "size": [frame.shape[1], frame.shape[0]],
            "money": meta.get("money"),
            "refresh_days": meta.get("refresh_days"),
            "complete": info.get("complete"),
            "legacy": info.get("legacy"),
            "cards": simple_cards,
            "clipped": clipped,
            "unassigned": [_box_brief(t) for t in unassigned],
            "diffs": meta.get("diffs"),
        }, f, ensure_ascii=False, indent=2)
    return lines, simple_cards


def main():
    utf8_stdout()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", help="离线用：直接读这张截图，不抓当前窗口")
    ap.add_argument("--out", help="输出目录（默认 logs\\shop_card_probe\\<时间戳>）")
    args = ap.parse_args()

    if args.out:
        out_dir = os.path.abspath(args.out)
    else:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = os.path.join(ROOT, "logs", "shop_card_probe", stamp)

    started = time.monotonic()
    source = args.image or "live"
    if args.image:
        frame = imread_unicode(args.image)
        if frame is None:
            print(f"读不到图片：{args.image}")
            return 2
    else:
        frame = _capture.grab_frame()
    texts = ocr_boxes(frame)
    if not looks_like_shop_page(texts):
        print("当前画面不像商店内页（没读到「上新时间」/「商店+剩余」）；"
              "请等商店页完全打开后再跑。")
        save_outputs(out_dir, frame, texts, {}, [], {
            "source": source, "money": None, "refresh_days": None,
            "diffs": ["非商店页"]})
        print(f"存证：{out_dir}")
        return 2

    task = ProbeTask(frame, texts)
    items = task.read_shop_items(texts)
    info = task._shop_parse
    old_items = task.read_shop_items_by_text(texts)
    diffs = compare_items(items, old_items)
    meta = {
        "source": source,
        "money": task.read_money(texts),
        "refresh_days": parse_refresh_days(texts, frame.shape[1], frame.shape[0]),
        "diffs": diffs,
    }
    lines, simple_cards = save_outputs(out_dir, frame, texts, info, old_items, meta)
    print("\n".join(lines))
    print(f"存证：{out_dir}")
    print(f"标框图：{os.path.join(out_dir, 'marked.jpg')}")
    print(f"耗时 {time.monotonic() - started:.2f}s｜OCR 1 次")

    issues = []
    cards = info.get("cards") or []
    if not info.get("legacy") and len(cards) not in (4, 5, 6):
        issues.append("卡片数不是 4/5/6")
    if any(not c["complete"] for c in cards):
        issues.append("有卡片不完整")
    if info.get("suspicious"):
        issues.append("有价格/剩余字段落在卡片外（疑似漏检卡）")
    if any(c.get("name") and not codex.known(c["name"]) for c in cards):
        issues.append("有未收录商品名（疑似 OCR 错字或新商品）")
    if issues:
        print("注意：" + "、".join(issues) + "；可能是动画没停或 OCR 漏读，"
              "请等画面稳定后重跑一次。")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
