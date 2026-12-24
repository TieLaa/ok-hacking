"""雪原越冬（winter）赛季：未知对象记录 + 每局审查包。

2026-12-24 用户口径：
- 开发版遇到没识别过的商品/扭蛋/角色/天赋/事件/页面 → 存诊断页截图 + 停下等推理；
  安装版只弹窗口正中的常驻提示，不等待。
- 每局结束生成审查包（index.html + items.json），里面带 OCR 对照图和待审查信息。
- 商店「上新」时整架记录一次（按卡片名字/价格指纹去重，不按每拍）。
"""

import html
import json
import os
import time

from src.tasks.diagnosis_shots import copy_pair, save_shot
from src.tasks.training import config_spec

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REPORT_ROOT = os.path.join(ROOT, "logs", "reports", "winter_review")
PENDING_PATH = os.path.join(ROOT, "logs", "winter_pending.json")
RESUME_PATH = os.path.join(ROOT, "logs", "winter_resume.json")

KIND_LABEL = {
    "shop": "商品",
    "gacha": "扭蛋",
    "character": "角色",
    "talent": "天赋",
    "event": "事件",
    "page": "页面",
}


def reset(task):
    task._winter_unknown_seen = set()
    task._winter_findings = []
    task._winter_shelves = []
    task._winter_shelf_sig = None
    task._winter_wait = None


def _safe(text):
    return "".join(c for c in str(text or "") if c not in '<>:"/\\|?*\n\r\t').strip()[:32]


def _log(task, level, message):
    fn = getattr(task, level, None) or getattr(task, "log_info", None)
    if callable(fn):
        try:
            fn(message)
        except Exception:                            # noqa: BLE001
            pass


def _ui_note(task, event, detail, result=""):
    fn = getattr(task, "ui_note", None)
    if callable(fn):
        try:
            fn(event, detail, result)
        except Exception:                            # noqa: BLE001
            pass


def _ocr_lines(texts):
    return [str(t.name).strip() for t in (texts or []) if str(t.name).strip()]


def record_unknown(task, kind, name, texts=None, detail="", extra=None):
    """记一个未识别对象（同名一局一次）；返回条目，重复返回 None。"""
    name = (str(name or "")).strip()
    if not name:
        return None
    seen = getattr(task, "_winter_unknown_seen", None)
    if seen is None:
        seen = task._winter_unknown_seen = set()
    key = (kind, name)
    if key in seen:
        return None
    seen.add(key)
    frame = getattr(task, "_tick_frame", None)
    if frame is None:
        frame = getattr(task, "frame", None)
    tag = f"winter_{kind}_{_safe(name)}"
    shot = save_shot(frame, texts, tag)
    entry = {
        "kind": kind,
        "kind_label": KIND_LABEL.get(kind, kind),
        "name": name,
        "round": getattr(task.evidence, "round_id", "") if hasattr(task, "evidence") else getattr(task, "round_id", ""),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "style": getattr(task, "_style", None) or getattr(task, "style", "") or "",
        "detail": detail or "",
        "ocr": _ocr_lines(texts)[:80],
        "shot": shot,
        "review": "pending_review",
    }
    if extra:
        entry.update(extra)
    findings = getattr(task, "_winter_findings", None)
    if findings is None:
        findings = task._winter_findings = []
    findings.append(entry)
    _ui_note(task, "冬季图鉴", f"未识别{KIND_LABEL.get(kind, kind)}：{name}（待推理）", "待审查")
    _log(task, "log_info", f"冬季图鉴：未识别{KIND_LABEL.get(kind, kind)}「{name}」"
                           + (f" → {shot}" if shot else ""))
    return entry


def record_shop_unknown(task, item, texts, detail=""):
    extra = {k: item.get(k) for k in ("price", "quality", "stock", "detail_category",
                                      "stamina_amount") if item.get(k) is not None}
    return record_unknown(task, "shop", item.get("name"), texts,
                          detail=detail or item.get("detail") or "", extra=extra)


def record_gacha_unknown(task, card, texts):
    extra = {k: card.get(k) for k in ("quality", "price", "effect", "recover", "clear")
             if card.get(k) is not None}
    return record_unknown(task, "gacha", card.get("name"), texts, extra=extra)


def shelf_signature(cards=None, items=None):
    """货架指纹：商品名 + 价格（不含库存/售罄，补货不算上新）。"""
    rows = cards if cards else (items or [])
    out = []
    for c in rows:
        name = (c.get("name") or "").strip()
        if name:
            out.append((name, c.get("price")))
    return tuple(sorted(out, key=lambda p: (p[0], -1 if p[1] is None else p[1])))


def record_shelf(task, texts, cards=None, items=None):
    """上新时整架记录一次；返回条目，未变返回 None。"""
    sig = shelf_signature(cards, items)
    if not sig or sig == getattr(task, "_winter_shelf_sig", None):
        return None
    task._winter_shelf_sig = sig
    frame = getattr(task, "_tick_frame", None)
    if frame is None:
        frame = getattr(task, "frame", None)
    shot = save_shot(frame, texts, "winter_shelf")
    entry = {
        "kind": "shelf",
        "kind_label": "货架上新",
        "names": [name for name, _price in sig],
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "shot": shot,
    }
    shelves = getattr(task, "_winter_shelves", None)
    if shelves is None:
        shelves = task._winter_shelves = []
    shelves.append(entry)
    _log(task, "log_info", f"冬季图鉴：货架上新记录（{len(sig)} 件）"
                           + (f" → {shot}" if shot else ""))
    return entry


def request_wait(task, kind, name):
    """开发版：把当前对象挂起为等待推理状态，并写待处理文件。"""
    state = {"kind": kind, "name": name, "since": time.time()}
    task._winter_wait = state
    _write_pending(task, state)
    try:
        from src.ui.toast_center import sticky_notification
        sticky_notification(
            f"等待推理：{KIND_LABEL.get(kind, kind)}「{name}」\n"
            "补进 winter 清单后自动继续（或点 X 关闭）",
            title="发现未识别内容")
    except Exception:                                # noqa: BLE001
        pass
    return state


def _write_pending(task, state):
    if not getattr(getattr(task, "evidence", None), "save", False):
        return
    try:
        os.makedirs(os.path.dirname(PENDING_PATH), exist_ok=True)
        with open(PENDING_PATH, "w", encoding="utf-8") as f:
            json.dump({**state, "round": getattr(task.evidence, "round_id", "")},
                      f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def notify_install_unknown(task, kind, name):
    """安装版：只弹窗口正中常驻提示，不等待。"""
    try:
        from src.ui.toast_center import sticky_notification
        sticky_notification(
            f"发现未识别{KIND_LABEL.get(kind, kind)}：{name}（已跳过，等后续更新）",
            title="发现未识别内容")
    except Exception:                                # noqa: BLE001
        pass
    _log(task, "log_info", f"发现未识别{KIND_LABEL.get(kind, kind)}「{name}」→ 已跳过")


def wait_key(state):
    return f"{state.get('kind')}:{state.get('name')}"


def resume_signal():
    """外部放行信号（非商品/扭蛋类未知推理后写 logs/winter_resume.json）。"""
    try:
        with open(RESUME_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def clear_resume():
    try:
        os.remove(RESUME_PATH)
    except OSError:
        pass


def guard_active(task):
    """真实运行（含开发版界面）才启用未知拦截；单测直接调 handler 不启用。"""
    return bool(getattr(task, "_winter_guard", False))


def guard_unknown(task, kind, name, texts=None, detail="", extra=None):
    """记下未知对象并按开发版/安装版分别处理。

    开发版（非 MCP）：挂起等待推理；安装版/MCP：只提示（MCP 只写日志）并跳过。
    返回是否进入等待。
    """
    if not guard_active(task):
        return False
    name = (str(name or "")).strip()
    if not name:
        return False
    entry = record_unknown(task, kind, name, texts, detail=detail, extra=extra)
    if entry is None:
        return False
    dev = config_spec.is_dev_build()
    if dev and not getattr(task, "mcp_driven", False):
        request_wait(task, kind, name)
        return True
    _log(task, "log_info", f"发现未识别{KIND_LABEL.get(kind, kind)}「{name}」→ 只提示，不等待")
    if not getattr(task, "mcp_driven", False):
        notify_install_unknown(task, kind, name)
    return False


def clear_wait(task):
    task._winter_wait = None


def write_round_report(task):
    """每局结束写审查包：index.html + items.json + shots/；无发现返回 None。"""
    findings = list(getattr(task, "_winter_findings", []) or [])
    shelves = list(getattr(task, "_winter_shelves", []) or [])
    if not findings and not shelves:
        return None
    round_id = ""
    ev = getattr(task, "evidence", None)
    if ev is not None:
        round_id = getattr(ev, "round_id", "") or ""
    if not round_id:
        round_id = time.strftime("%m%d-%H%M%S")
    folder = os.path.join(REPORT_ROOT, _safe(round_id) or time.strftime("%m%d-%H%M%S"))
    shots_dir = os.path.join(folder, "shots")
    os.makedirs(shots_dir, exist_ok=True)
    for entry in findings + shelves:
        copy_pair(entry.get("shot"), shots_dir)
    with open(os.path.join(folder, "items.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"round": round_id, "findings": findings, "shelves": shelves},
                  f, ensure_ascii=False, indent=2)

    def shot_html(stem):
        if not stem:
            return "（无截图）"
        name = os.path.basename(stem)
        bits = []
        for suffix, label in (("_boxed.png", "OCR 对照图"), ("_original.png", "原图")):
            rel = os.path.join("shots", name + suffix)
            if os.path.isfile(os.path.join(folder, rel)):
                bits.append(f'<a href="{html.escape(rel)}" target="_blank">'
                            f'<img src="{html.escape(rel)}" alt="{label}" '
                            f'style="max-width:520px"></a>')
        return "".join(bits) or "（截图缺失）"

    cards = []
    for i, entry in enumerate(findings, 1):
        rows = "".join(
            f"<tr><th>{html.escape(k)}</th><td>{html.escape(str(entry.get(k) or ''))}</td></tr>"
            for k in ("kind_label", "name", "detail", "price", "quality", "stock",
                      "detail_category", "stamina_amount", "style", "at", "review"))
        ocr = html.escape(" / ".join(entry.get("ocr") or [])[:1000])
        cards.append(
            f'<section class="card"><h2>#{i} [{html.escape(entry.get("kind_label", ""))}] '
            f'{html.escape(entry.get("name", ""))}</h2>'
            f'<table>{rows}</table><p class="ocr">OCR：{ocr}</p>'
            f'<div>{shot_html(entry.get("shot"))}</div></section>')
    shelf_html = []
    for i, entry in enumerate(shelves, 1):
        if entry.get("shot"):
            shelf_html.append(
                f'<section class="card"><h2>货架 #{i}</h2>'
                f'<p>{html.escape("、".join(entry.get("names") or []))}</p>'
                f'{shot_html(entry.get("shot"))}</section>')

    page = (
        "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
        f"<title>winter 审查包 {html.escape(round_id)}</title>"
        "<style>body{font:14px/1.6 sans-serif;margin:20px;max-width:1000px}"
        "section.card{border:1px solid #ddd;border-radius:8px;padding:12px;margin:16px 0}"
        "table{border-collapse:collapse}th{text-align:left;padding-right:12px;color:#555}"
        ".ocr{color:#444;word-break:break-all}</style>"
        f"<h1>雪原越冬（winter）审查包 · {html.escape(round_id)}</h1>"
        f"<p>待审查 {len(findings)} 条未识别对象；货架上新记录 {len(shelves)} 次。</p>"
        + "".join(cards) + "".join(shelf_html) + "</html>"
    )
    index = os.path.join(folder, "index.html")
    with open(index, "w", encoding="utf-8", newline="\n") as f:
        f.write(page)
    _log(task, "log_info", f"冬季审查包：{index}")
    return index
