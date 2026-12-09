"""生成队友名字标注网页（本地单文件，图片内嵌）。

用法：
    python tools/mate_label.py                    # 今天的所有局，每局抽 12 帧
    python tools/mate_label.py --day 1203 --per-round 15

输出 logs/mate_ocr/label6.html：每帧一张选科名字区域裁图，OCR 框可勾选/改字，
导出 JSON 给训练判据用。
"""
import base64
import datetime
import glob
import json
import os
import re
import argparse

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "logs", "mate_ocr")
_ap = argparse.ArgumentParser()
_ap.add_argument("--out", default="label6.html")
_ap.add_argument("--day", default=datetime.datetime.now().strftime("%m%d"),
                 help="日志目录前缀（MMDD），默认今天")
_ap.add_argument("--per-round", type=int, default=12, help="每局抽多少帧")
_ap.add_argument("--exclude", default="mate_labels.json,mate_labels2.json,mate_labels3.json,mate_labels4.json,mate_labels5.json")
ARGS = _ap.parse_args()
OUT_HTML = os.path.join(OUT_DIR, ARGS.out)

# 当天的每个局目录 = 一局；按目录名排序（时间顺序）
ROUNDS = [(os.path.basename(d), ARGS.per_round)
          for d in sorted(glob.glob(os.path.join(ROOT, "logs", ARGS.day + "-*")))
          if os.path.isdir(d)]

DONE = set()
for _name in ARGS.exclude.split(","):
    _ex = os.path.join(OUT_DIR, _name.strip())
    if os.path.exists(_ex):
        DONE |= {item["frame"] for item in json.load(open(_ex, encoding="utf-8"))}

X1, Y1, X2, Y2 = 0.05, 0.33, 0.70, 0.52
LINE = re.compile(r"^(.*?)\s*\((\d+),\s*(\d+),\s*(\d+),\s*(\d+)\)\s*$")
CJK = re.compile(r"^[\u4e00-\u9fff]{1,4}$")


def pick(paths, count):
    if count is None or len(paths) <= count:
        return paths
    step = (len(paths) - 1) / (count - 1) if count > 1 else 0
    return [paths[round(i * step)] for i in range(count)]


def imread(path):
    buf = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def read_boxes(txt_path, crop_w, crop_h, ox, oy):
    boxes = []
    if not os.path.exists(txt_path):
        return boxes
    for raw in open(txt_path, encoding="utf-8"):
        m = LINE.match(raw.strip())
        if not m:
            continue
        s, x, y, w, h = m.group(1), *map(int, m.groups()[1:])
        if not CJK.match(s):
            continue
        cx, cy = x + w / 2, y + h / 2
        if not (ox <= cx <= ox + crop_w and oy <= cy <= oy + crop_h):
            continue
        boxes.append({
            "text": s,
            "left": round((x - ox) / crop_w * 100, 2),
            "top": round((y - oy) / crop_h * 100, 2),
            "width": round(w / crop_w * 100, 2),
            "height": round(h / crop_h * 100, 2),
        })
    return boxes


cards = []
for round_name, count in ROUNDS:
    jpgs = [p for p in sorted(glob.glob(os.path.join(
        ROOT, "logs", round_name, "debug", "*_subject*.jpg")))
        if os.path.basename(p)[:-4] not in DONE]
    for jpg in pick(jpgs, count):
        img = imread(jpg)
        if img is None:
            continue
        h, w = img.shape[:2]
        ox, oy = int(w * X1), int(h * Y1)
        cw, ch = int(w * X2) - ox, int(h * Y2) - oy
        crop = img[oy:oy + ch, ox:ox + cw]
        ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        if not ok:
            continue
        b64 = base64.b64encode(buf.tobytes()).decode()
        boxes = read_boxes(jpg[:-4] + ".txt", cw, ch, ox, oy)
        cards.append({
            "round": round_name,
            "frame": os.path.basename(jpg).replace(".jpg", ""),
            "img": "data:image/jpeg;base64," + b64,
            "boxes": boxes,
        })

html = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>队友名字标注</title>
<style>
body{font-family:system-ui,sans-serif;background:#f4f5f7;margin:0;padding:16px}
h1{font-size:18px;margin:4px 0 12px}
.toolbar{position:sticky;top:0;background:#fff;padding:10px 12px;border-radius:8px;
  box-shadow:0 2px 6px #0002;display:flex;gap:10px;align-items:center;z-index:9;flex-wrap:wrap}
.card{background:#fff;border-radius:8px;box-shadow:0 1px 4px #0001;margin:14px 0;padding:10px 12px}
.head{font-size:13px;color:#555;margin-bottom:6px}
.wrap{position:relative;display:inline-block;max-width:100%}
.wrap img{display:block;width:100%;border-radius:4px}
.box{position:absolute;border:2px solid #2a2;box-sizing:border-box;pointer-events:none}
.box.single{border-color:#d33}
.box .tag{position:absolute;left:0;top:-16px;font-size:11px;background:#fff;padding:0 3px;color:#222}
.rows{margin-top:8px;display:flex;flex-direction:column;gap:4px}
.row{display:flex;gap:8px;align-items:center;font-size:13px}
.row input[type=text]{width:180px;padding:3px 6px}
.extra{background:#f0f6ff}
button{padding:6px 12px;border:0;border-radius:6px;background:#2a62d2;color:#fff;cursor:pointer}
button.ghost{background:#e6e9ef;color:#333}
textarea{width:100%;height:90px;font-family:monospace;font-size:12px}
</style></head><body>
<h1>队友名字标注（绿框=2~4字，红框=单字）</h1>
<div class="toolbar">
  <span id="stat"></span>
  <button onclick="exportJson()">导出 JSON</button>
  <button class="ghost" onclick="copyJson()">复制 JSON</button>
  <span style="font-size:12px;color:#666">勾掉不是名字的框；漏掉的在“新增名字”里填；写完整名字（如 野上）。</span>
</div>
<div id="cards"></div>
<textarea id="out" placeholder="导出结果会显示在这里"></textarea>
<script>
const DATA = __DATA__;
const cards = document.getElementById('cards');
for (const [i, it] of DATA.entries()) {
  const card = document.createElement('div');
  card.className = 'card';
  card.dataset.i = i;
  const head = document.createElement('div');
  head.className = 'head';
  head.textContent = `${i+1}/${DATA.length}  ${it.round}  ${it.frame}`;
  card.appendChild(head);
  const wrap = document.createElement('div');
  wrap.className = 'wrap';
  const img = document.createElement('img');
  img.src = it.img;
  wrap.appendChild(img);
  it.boxes.forEach((b, j) => {
    const box = document.createElement('div');
    box.className = 'box' + (b.text.length === 1 ? ' single' : '');
    box.style.left = b.left + '%';
    box.style.top = b.top + '%';
    box.style.width = b.width + '%';
    box.style.height = b.height + '%';
    const tag = document.createElement('span');
    tag.className = 'tag';
    tag.textContent = '#' + j;
    box.appendChild(tag);
    wrap.appendChild(box);
  });
  card.appendChild(wrap);
  const rows = document.createElement('div');
  rows.className = 'rows';
  it.boxes.forEach((b, j) => {
    const row = document.createElement('div');
    row.className = 'row';
    row.innerHTML = `<input type="checkbox" checked data-k="box" data-j="${j}">
      <span>#${j}</span><input type="text" value="${b.text.replace(/"/g,'&quot;')}" data-k="text" data-j="${j}">`;
    rows.appendChild(row);
  });
  const extra = document.createElement('div');
  extra.className = 'row extra';
  extra.innerHTML = `<span>新增名字</span><input type="text" placeholder="多个用逗号分隔（野上,和泉）" data-k="extra">`;
  rows.appendChild(extra);
  card.appendChild(rows);
  cards.appendChild(card);
}
function refreshStat(){
  const n = document.querySelectorAll('.card').length;
  document.getElementById('stat').textContent = `共 ${n} 帧`;
}
function collect(){
  return [...document.querySelectorAll('.card')].map(card => {
    const i = +card.dataset.i;
    const it = DATA[i];
    const boxes = it.boxes.map((b, j) => {
      const cb = card.querySelector(`input[data-k=box][data-j="${j}"]`);
      const tx = card.querySelector(`input[data-k=text][data-j="${j}"]`);
      return {text: tx.value.trim(), checked: cb.checked};
    });
    const extra = card.querySelector('input[data-k=extra]').value
      .split(/[,，、\\s]+/).filter(Boolean);
    return {round: it.round, frame: it.frame, boxes, extra};
  });
}
function exportJson(){
  const data = collect();
  document.getElementById('out').value = JSON.stringify(data, null, 1);
  const blob = new Blob([JSON.stringify(data, null, 1)], {type:'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '__DOWNLOAD__';
  a.click();
}
function copyJson(){
  const data = collect();
  document.getElementById('out').value = JSON.stringify(data, null, 1);
  navigator.clipboard.writeText(document.getElementById('out').value);
}
refreshStat();
</script></body></html>"""

os.makedirs(OUT_DIR, exist_ok=True)
download_name = ARGS.out.replace("label", "mate_labels").replace(".html", ".json")
html = html.replace("__DATA__", json.dumps(cards, ensure_ascii=False))
html = html.replace("__DOWNLOAD__", download_name)
with open(OUT_HTML, "w", encoding="utf-8") as f:
    f.write(html)
print(len(cards), OUT_HTML, download_name)
