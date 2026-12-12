"""OCR 复盘页：把 logs/ocr_review/<局>/ 里的原图、OCR 文本、识别结果放在一起对比。

用法：
    .venv\\Scripts\\python.exe tools/ocr_review_page.py
生成 logs/ocr_review/index.html；原图旁边会生成一张画了 OCR 框的 `<原图>_boxes.jpg`。

每张卡片：
- 左边：OCR 原图（默认显示带绿框的版本，可点开原图）；
- 右上：识别结果（失败率/精力/队友/经理/器材/基数/名字）；
- 右下：OCR 原始文本（折叠），方便核对哪个字读错/漏读。
"""

import glob
import html
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.tasks.training.constants import JPEG_PARAMS, PROJECT_ROOT  # noqa: E402

BASE = os.path.join(PROJECT_ROOT, "logs", "ocr_review")
OUT = os.path.join(BASE, "index.html")


def imread(path):
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def imwrite(path, img):
    ok, buf = cv2.imencode(".jpg", img, JPEG_PARAMS)
    if ok:
        buf.tofile(path)
    return ok


def overlay(data):
    """画 OCR 框；返回相对 BASE 的 overlay 路径（失败返回 None）。"""
    rel = data.get("frame")
    if not rel:
        return None
    path = os.path.join(BASE, rel)
    img = imread(path)
    if img is None:
        return None
    copy = img.copy()
    for b in data.get("ocr") or []:
        x, y, w, h = b.get("x", 0), b.get("y", 0), b.get("w", 0), b.get("h", 0)
        cv2.rectangle(copy, (x, y), (x + w, y + h), (0, 200, 0), 1)
    out_rel = os.path.splitext(rel)[0] + "_boxes.jpg"
    imwrite(os.path.join(BASE, out_rel), copy)
    return out_rel


def val(pv, key, default="—"):
    v = pv.get(key)
    return default if v is None else v


def card(data, idx):
    pv = data.get("preview") or {}
    day = ""
    if data.get("week") or data.get("day"):
        day = f"第{data.get('week') or '?'}周 星期{data.get('day') or '?'}"
    rel = data.get("frame", "")
    boxes = data.get("_boxes")
    img_src = boxes or rel
    rows = [
        ("科目", data.get("subject", "")),
        ("来源", "当前已选（未点击）" if data.get("source") == "current" else "探测（点击后）"),
        ("失败率", f"{val(pv, 'fail')}%"),
        ("训练后精力", val(pv, "after")),
        ("队友", val(pv, "mates")),
        ("经理", val(pv, "manager")),
        ("器材", val(pv, "equip")),
        ("满经验", val(pv, "full")),
        ("金框", val(pv, "gold")),
        ("彩框", int(bool(pv.get("crit"))) if "crit" in pv else "—"),
        ("基数", f"{val(pv, 'base_main')} + {val(pv, 'base_sub')}"
                 if pv.get("base_main") is not None else "—"),
        ("名字", "、".join(pv.get("names") or []) or "—"),
    ]
    ocr_lines = "\n".join(
        f"{b.get('name')}  ({b.get('x')},{b.get('y')},{b.get('w')},{b.get('h')})"
        for b in (data.get("ocr") or []))
    return f"""
<section class="card" id="e{idx}">
  <div class="shot">
    <a href="{html.escape(rel)}" target="_blank"><img loading="lazy"
       src="{html.escape(img_src)}" alt="{html.escape(data.get('subject',''))}"></a>
    <div class="meta">{html.escape(data.get('time',''))} ｜ {html.escape(day)} ｜
      {html.escape(data.get('run',''))} ｜ <a href="{html.escape(rel)}"
      target="_blank">原图</a></div>
  </div>
  <div class="info">
    <table>{''.join(f'<tr><th>{html.escape(k)}</th><td>{html.escape(str(v))}</td></tr>' for k, v in rows)}</table>
    <details><summary>OCR 文本（{len(data.get('ocr') or [])} 行）</summary>
      <pre>{html.escape(ocr_lines)}</pre></details>
  </div>
</section>"""


def main():
    files = sorted(glob.glob(os.path.join(BASE, "**", "*.json"), recursive=True))
    entries = []
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:                                # noqa: BLE001
            continue
        data["_boxes"] = overlay(data)
        entries.append(data)
    if not entries:
        print(f"没有找到复盘数据：{BASE}（探针已移除，只能读已有的 logs/ocr_review）")
        return
    entries.sort(key=lambda d: (d.get("run") or "", d.get("time") or "",
                                 d.get("subject") or ""), reverse=True)
    cards = "\n".join(card(d, i) for i, d in enumerate(entries))
    runs = {}
    days = {}
    for d in entries:
        run = d.get("run") or "run"
        runs[run] = runs.get(run, 0) + 1
        key = f"第{d.get('week') or '?'}周 星期{d.get('day') or '?'}"
        days[key] = days.get(key, 0) + 1
    run_head = "".join(
        f"<li>{html.escape(k)}：{v} 张</li>"
        for k, v in sorted(runs.items(), reverse=True))
    head = "".join(f"<li>{html.escape(k)}：{v} 张</li>" for k, v in days.items())
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Cache-Control" content="no-store">
<title>OCR 复盘</title>
<style>
body{{font:14px/1.5 system-ui,'Microsoft YaHei',sans-serif;margin:0;padding:20px;background:#f4f6f8;color:#222}}
h1{{margin:0 0 8px;font-size:22px}}
.summary{{margin-bottom:16px;color:#555}}
.summary ul{{display:flex;flex-wrap:wrap;gap:12px;list-style:none;padding:0}}
.card{{display:flex;gap:16px;background:#fff;border-radius:10px;padding:14px;margin-bottom:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}}
.shot{{flex:0 0 620px;max-width:62%}}
.shot img{{width:100%;border-radius:6px;display:block}}
.meta{{font-size:12px;color:#666;margin-top:6px}}
.info{{flex:1;min-width:280px}}
table{{border-collapse:collapse;width:100%}}
th,td{{border-bottom:1px solid #eee;padding:4px 6px;text-align:left;vertical-align:top}}
th{{width:92px;color:#666;font-weight:500}}
pre{{white-space:pre-wrap;background:#f7f7f7;padding:8px;border-radius:6px;max-height:320px;overflow:auto}}
details{{margin-top:10px}}
@media(max-width:900px){{.card{{flex-direction:column}}.shot{{flex:auto;max-width:100%}}}}
</style></head><body>
<h1>OCR 复盘（最新一局在前）</h1>
<div class="summary">{len(entries)} 张 ｜ 绿色框 = 当帧 OCR 检测框
  <div><b>按局：</b><ul>{run_head}</ul></div>
  <div><b>按天：</b><ul>{head}</ul></div>
</div>
{cards}
</body></html>"""
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(doc)
    print(f"{len(entries)} 张 → {OUT}")


if __name__ == "__main__":
    main()
