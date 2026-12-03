"""生成整帧拖框标注网页：用户框名字牌位置 + 填名字，导出 JSON。

用法：
    python tools/mate_box_label.py

输出 logs/mate_ocr/box_label.html。
"""
import base64
import json
import os

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "mate_ocr", "box_label.html")

# 漏读最严重的帧（eval3 剩余漏读）
FRAMES = [
    ("1130-202729_第3局_野上泷", "1130-203442_subject25"),
    ("1130-194410_野上泷", "1130-194534_subject05"),
    ("1201-100117_野上泷", "1201-100747_subject22"),
    ("1130-201206_第2局_野上泷", "1130-201938_subject32"),
    ("1201-100117_野上泷", "1201-100835_subject32"),
    ("1130-204239_第4局_野上泷", "1130-204947_subject29"),
    ("1201-101637_第2局_野上泷", "1201-102312_subject29"),
    ("1202-192552_第3局_野上泷", "1202-193301_subject35"),
    ("1201-103146_第3局_野上泷", "1201-103847_subject30"),
    ("1130-194410_野上泷", "1130-194619_subject15"),
]


def imread(path):
    buf = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def main():
    cards = []
    for round_name, frame in FRAMES:
        path = os.path.join(ROOT, "logs", round_name, "debug", frame + ".jpg")
        img = imread(path)
        if img is None:
            continue
        small = cv2.resize(img, None, fx=0.7, fy=0.7, interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
        if not ok:
            continue
        cards.append({
            "round": round_name,
            "frame": frame,
            "img": "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode(),
            "w": small.shape[1],
            "h": small.shape[0],
        })

    html = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>名字框标注</title>
<style>
body{font-family:system-ui,sans-serif;background:#f4f5f7;margin:0;padding:14px}
h1{font-size:17px;margin:2px 0 10px}
.toolbar{position:sticky;top:0;background:#fff;padding:10px 12px;border-radius:8px;
 box-shadow:0 2px 6px #0002;display:flex;gap:10px;align-items:center;z-index:9;flex-wrap:wrap}
button{padding:6px 12px;border:0;border-radius:6px;background:#2a62d2;color:#fff;cursor:pointer}
button.ghost{background:#e6e9ef;color:#333}
.card{background:#fff;border-radius:8px;box-shadow:0 1px 4px #0001;margin:14px 0;padding:10px 12px}
.head{font-size:13px;color:#555;margin-bottom:6px}
.wrap{position:relative;display:inline-block;max-width:100%;user-select:none}
.wrap img{display:block;width:100%;border-radius:4px}
.rect{position:absolute;border:2px solid #2a2;box-sizing:border-box;cursor:pointer}
.rect .tag{position:absolute;left:0;top:-18px;font-size:11px;background:#2a2;color:#fff;
 padding:1px 4px;border-radius:3px;white-space:nowrap}
.rect.drawing{border-color:#e33;background:#e3323333}
textarea{width:100%;height:100px;font-family:monospace;font-size:12px;margin-top:10px}
</style></head><body>
<h1>名字牌框注（整帧）</h1>
<div class="toolbar">
  <span style="font-size:13px;color:#444">在图上拖一个框 → 输入名字（如：千圣）。点已有框可删除。</span>
  <button onclick="exportJson()">导出 JSON</button>
  <button class="ghost" onclick="copyJson()">复制 JSON</button>
</div>
<div id="cards"></div>
<textarea id="out" placeholder="导出结果"></textarea>
<script>
const DATA = __DATA__;
const cards = document.getElementById('cards');
for (const [i, it] of DATA.entries()) {
  const card = document.createElement('div');
  card.className = 'card';
  const head = document.createElement('div');
  head.className = 'head';
  head.textContent = `${i+1}/${DATA.length}  ${it.round}  ${it.frame}`;
  card.appendChild(head);
  const wrap = document.createElement('div');
  wrap.className = 'wrap';
  wrap.style.width = it.w + 'px';
  wrap.style.maxWidth = '100%';
  const img = document.createElement('img');
  img.src = it.img;
  wrap.appendChild(img);
  const boxes = [];
  let start = null, temp = null;
  function rectDiv(x, y, w, h) {
    const d = document.createElement('div');
    d.className = 'rect';
    d.style.left = x + 'px'; d.style.top = y + 'px';
    d.style.width = w + 'px'; d.style.height = h + 'px';
    return d;
  }
  wrap.addEventListener('mousedown', ev => {
    if (ev.target !== img) return;
    const r = wrap.getBoundingClientRect();
    start = {x: ev.clientX - r.left, y: ev.clientY - r.top};
    temp = rectDiv(start.x, start.y, 0, 0);
    temp.classList.add('drawing');
    wrap.appendChild(temp);
  });
  window.addEventListener('mousemove', ev => {
    if (!start || !temp) return;
    const r = wrap.getBoundingClientRect();
    const x = Math.max(0, Math.min(it.w, ev.clientX - r.left));
    const y = Math.max(0, Math.min(it.h, ev.clientY - r.top));
    temp.style.left = Math.min(start.x, x) + 'px';
    temp.style.top = Math.min(start.y, y) + 'px';
    temp.style.width = Math.abs(x - start.x) + 'px';
    temp.style.height = Math.abs(y - start.y) + 'px';
  });
  window.addEventListener('mouseup', ev => {
    if (!start || !temp) return;
    const r = wrap.getBoundingClientRect();
    const x2 = Math.max(0, Math.min(it.w, ev.clientX - r.left));
    const y2 = Math.max(0, Math.min(it.h, ev.clientY - r.top));
    const x = Math.min(start.x, x2), y = Math.min(start.y, y2);
    const w = Math.abs(x2 - start.x), h = Math.abs(y2 - start.y);
    temp.remove();
    start = null; temp = null;
    if (w < 8 || h < 8) return;
    const name = prompt('这个名字是？（可留空表示不是名字）', '');
    if (name === null) return;
    const d = rectDiv(x, y, w, h);
    const tag = document.createElement('span');
    tag.className = 'tag'; tag.textContent = name || '?';
    d.appendChild(tag);
    const rec = {name: name.trim(), x, y, w, h};
    boxes.push(rec);
    d.addEventListener('click', () => {
      if (!confirm('删除这个框？')) return;
      d.remove();
      const idx = boxes.indexOf(rec);
      if (idx >= 0) boxes.splice(idx, 1);
    });
    wrap.appendChild(d);
  });
  card.appendChild(wrap);
  card._boxes = boxes;
  cards.appendChild(card);
}
function collect(){
  return [...document.querySelectorAll('.card')].map((card, i) => {
    const it = DATA[i];
    return {
      round: it.round, frame: it.frame,
      boxes: (card._boxes || []).map(b => ({
        name: b.name,
        x: +(b.x / it.w).toFixed(4), y: +(b.y / it.h).toFixed(4),
        w: +(b.w / it.w).toFixed(4), h: +(b.h / it.h).toFixed(4),
      })),
    };
  });
}
function exportJson(){
  const data = collect();
  document.getElementById('out').value = JSON.stringify(data, null, 1);
  const blob = new Blob([JSON.stringify(data, null, 1)], {type:'application/json'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'name_boxes.json';
  a.click();
}
function copyJson(){
  document.getElementById('out').value = JSON.stringify(collect(), null, 1);
  navigator.clipboard.writeText(document.getElementById('out').value);
}
</script></body></html>"""
    html = html.replace("__DATA__", json.dumps(cards, ensure_ascii=False))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    print(len(cards), OUT)


if __name__ == "__main__":
    main()
