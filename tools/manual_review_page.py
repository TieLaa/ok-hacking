"""把手动记录的 records.jsonl 渲染成可浏览的 index.html。

用法：
    python tools/manual_review_page.py [会话目录]
不带参数：刷新 logs/manual_review/ 下所有有记录的会话。

每个 #编号 一张卡片：原图 / 备注 / 判定动作与依据 / 可展开的 OCR 文字与坐标。
manual_record.py 每次追加记录后也会自动调用这里刷新同一个 index.html。
"""

import html
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.path.join(ROOT, "logs", "manual_review")

STYLE = """
body{font:14px/1.65 system-ui,'Microsoft YaHei',sans-serif;margin:0;padding:20px;
     background:#f4f6f8;color:#222}
h1{margin:0 0 6px;font-size:22px}
.sub{color:#666;margin-bottom:10px}
.nav{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 18px}
.nav a{background:#fff;border:1px solid #d0d7de;border-radius:6px;padding:2px 8px;
       color:#0969da;text-decoration:none}
.nav a:hover{background:#eaf3ff}
.card{background:#fff;border:1px solid #d0d7de;border-radius:10px;padding:14px;
      margin:0 0 16px;box-shadow:0 1px 3px rgba(0,0,0,.06)}
.head{display:flex;align-items:baseline;gap:10px;margin-bottom:8px}
.num{font-size:20px;font-weight:700;color:#0969da}
.time{color:#666;font-size:12px}
.body{display:flex;gap:16px;align-items:flex-start}
.shot{flex:0 0 620px;max-width:58%}
.shot img{width:100%;border-radius:6px;display:block;border:1px solid #eee}
.links{font-size:12px;margin-top:4px;color:#666}
.links a{color:#0969da}
.info{flex:1;min-width:280px}
.note{white-space:pre-wrap;background:#fff8e1;border:1px solid #f0d58a;
      border-radius:6px;padding:8px 10px;margin-bottom:8px}
table{border-collapse:collapse;width:100%}
th,td{border-bottom:1px solid #eee;padding:4px 6px;text-align:left;vertical-align:top}
th{width:84px;color:#666;font-weight:500;white-space:nowrap}
.act{color:#0969da;font-weight:600}
details{margin-top:8px}
summary{cursor:pointer;color:#555}
pre{white-space:pre-wrap;background:#f7f7f7;padding:8px;border-radius:6px;
    max-height:320px;overflow:auto;font-size:12px;line-height:1.5}
@media(max-width:950px){.body{flex-direction:column}.shot{flex:auto;max-width:100%}}
"""


def _card(rec):
    idx = rec.get("index", "")
    frame = str(rec.get("frame") or "").replace("\\", "/")
    shot = str(rec.get("ocr_shot") or "").replace("\\", "/")
    note = html.escape(str(rec.get("note") or ""))
    shot_html = (f'<a href="{html.escape(frame)}" target="_blank">'
                 f'<img src="{html.escape(frame)}" loading="lazy" alt="#{idx}"></a>'
                 if frame else "（无截图）")
    links = []
    if frame:
        links.append(f'<a href="{html.escape(frame)}" target="_blank">原图</a>')
    if shot:
        links.append(f'<a href="{html.escape(shot)}" target="_blank">OCR 框选图</a>')
    dec = rec.get("decision") or {}
    actions = dec.get("actions") or []
    if dec.get("wait"):
        wait = dec["wait"]
        action_text = f"停下等确认（未知「{wait.get('name', '')}」）"
    elif actions:
        action_text = "；".join(str(a) for a in actions)
    else:
        action_text = "不点击（等待/无动作）"
    page = dec.get("page") or "未分类"
    cands = "、".join(dec.get("candidates") or []) or "无"
    rows = [
        ("判定动作", f'<span class="act">{html.escape(action_text)}</span>'),
        ("页面分类", f"{html.escape(str(page))}（候选：{html.escape(cands)}）"),
        ("判定入口", html.escape(str(dec.get("rule") or ""))),
    ]
    if dec.get("error"):
        rows.append(("判定异常", html.escape(str(dec["error"]))))
    logs = [str(x) for x in (dec.get("logs") or []) if str(x).strip()]
    if logs:
        rows.append(("判定依据", "<br>".join(html.escape(x) for x in logs)))
    events = dec.get("events") or []
    if events:
        evs = []
        for e in events:
            if e.get("kind") == "shelf":
                evs.append(f"货架上新（{e.get('detail', '')}）")
            else:
                evs.append(f"{e.get('kind', '')}「{e.get('name', '')}」")
        rows.append(("附带事件", html.escape("；".join(evs))))
    table = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows)
    ocr = rec.get("ocr") or []
    ocr_lines = []
    for o in ocr:
        if isinstance(o, dict):
            box = o.get("box") or [0, 0, 0, 0]
            box_s = ",".join(str(x) for x in box)
            score = o.get("score")
            score_s = f"  {float(score):.2f}" if score is not None else ""
            ocr_lines.append(f"{o.get('text', '')} ({box_s}){score_s}")
        else:
            ocr_lines.append(str(o))
    ocr_html = (f"<details><summary>OCR 识别文字（{len(ocr)} 条）</summary>"
                f"<pre>{html.escape(chr(10).join(ocr_lines))}</pre></details>")
    return f"""
<section class="card" id="r{html.escape(str(idx))}">
  <div class="head"><span class="num">#{html.escape(str(idx))}</span>
    <span class="time">{html.escape(str(rec.get('time') or ''))}</span></div>
  <div class="body">
    <div class="shot">{shot_html}
      <div class="links">{' · '.join(links) or '（无链接）'}</div></div>
    <div class="info">
      <div class="note">{note}</div>
      <table>{table}</table>
      {ocr_html}
    </div>
  </div>
</section>"""


def render_session(session_dir):
    """把会话目录的 records.jsonl 渲染成 index.html，返回 index 路径。"""
    rec_path = os.path.join(session_dir, "records.jsonl")
    rows = []
    if os.path.isfile(rec_path):
        with open(rec_path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    name = os.path.basename(os.path.normpath(session_dir))
    cards = "\n".join(_card(r) for r in rows)
    nav = "".join(
        f'<a href="#r{r.get("index")}">#{r.get("index")}</a>' for r in rows)
    raw = os.path.relpath(rec_path, session_dir).replace("\\", "/")
    doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>手动记录 {html.escape(name)}</title><style>{STYLE}</style></head>
<body>
<h1>雪原手动记录 · {html.escape(name)}</h1>
<div class="sub">{len(rows)} 条记录 ｜ 截图 + 备注 + 判定动作 + OCR ｜
  <a href="{html.escape(raw)}" target="_blank">records.jsonl</a></div>
<div class="nav">{nav or '（还没有记录）'}</div>
{cards}
</body></html>"""
    out = os.path.join(session_dir, "index.html")
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(doc)
    return out


def main():
    args = sys.argv[1:]
    if args:
        dirs = [os.path.abspath(args[0])]
    else:
        dirs = [os.path.join(BASE, d) for d in sorted(os.listdir(BASE))
                if os.path.isfile(os.path.join(BASE, d, "records.jsonl"))
                ] if os.path.isdir(BASE) else []
    for d in dirs:
        if os.path.isfile(os.path.join(d, "records.jsonl")):
            print(render_session(d))
        else:
            print(f"skip (no records): {d}")


if __name__ == "__main__":
    main()
