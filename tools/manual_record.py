"""独立置顶浮窗：手动过一局时逐页记录说明，并看 OCR + 脚本将执行的动作。

用法：
    .venv\\Scripts\\python.exe -X utf8 tools\\manual_record.py
    或双击仓库根目录 manual_record.bat

- 「记录」：抓当前游戏画面 + 输入框文字，连同 OCR/判定结果追加到
  logs/manual_review/<启动时间>/（frames/NNN.jpg + records.jsonl），给之后修识别逻辑用。
- 「识别」：抓当前游戏帧，跑仓库同一套 PP-OCRv6（tools/_ocr.py，det 1536），
  在同一窗口里显示：
    * 带 OCR 框（红框）和预测点击点（绿圈）的截图；
    * 识别文字 / 坐标 / 置信度；
    * 当前 hacking 代码根据这帧算出的页面分类、命中 handler、将执行的动作与依据日志。
      判定是用 tools/check_handlers.py 的 DryRunTask 干跑真实 handler，不碰设备、不落盘。

抓帧与运行时同路径：ADB `screencap -p`（优先 MuMu 的 127.0.0.1:16384，
其余已连接设备兜底）。加 --check 跑无头自检（不抓真设备、不跑 OCR 模型）。
"""

import html
import json
import os
import sys
import time
from contextlib import contextmanager
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from src.tasks import diagnosis_shots  # noqa: E402
from tools import _ocr  # noqa: E402
from tools.manual_review_page import render_session  # noqa: E402
from tools.wgc_capture import imwrite_auto  # noqa: E402

BASE = os.path.join(ROOT, "logs", "manual_review")
HANDLER_TICKS = 5

STYLE = """
QWidget { font-family: 'Microsoft YaHei', sans-serif; font-size: 13px;
          color: #e8eaed; background: #1f2329; }
QLabel { background: transparent; }
QLabel#hint { color: #aab2bd; }
QLabel#status { color: #7fd1ff; }
QFrame#card { background: #151a21; border: 1px solid #2b3440; border-radius: 6px; }
QPlainTextEdit { background: #14171b; border: 1px solid #3a4048;
                 border-radius: 6px; padding: 6px; color: #f2f4f7; }
QPushButton { padding: 7px 16px; border-radius: 6px; border: 1px solid #3a4048;
              background: #2b3138; color: #e8eaed; }
QPushButton:hover { background: #363d46; }
QPushButton#record { background: #2563eb; border-color: #2563eb;
                     color: white; font-weight: 600; }
QPushButton#record:hover { background: #1d4ed8; }
"""


def new_session_dir(base=BASE):
    """本次启动的记录目录：logs/manual_review/<启动时间>/（秒级重名加后缀）。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(base, stamp)
    n = 2
    while os.path.exists(path):
        path = os.path.join(base, f"{stamp}_{n}")
        n += 1
    os.makedirs(path, exist_ok=True)
    return path


def count_records(session_dir):
    path = os.path.join(session_dir, "records.jsonl")
    if not os.path.isfile(path):
        return 0
    with open(path, encoding="utf-8") as fh:
        return sum(1 for line in fh if line.strip())


def append_record(session_dir, note, frame, extra=None):
    """一帧 + 输入写进 frames/NNN.jpg 和 records.jsonl；返回记录 dict。"""
    frames = os.path.join(session_dir, "frames")
    os.makedirs(frames, exist_ok=True)
    rec_path = os.path.join(session_dir, "records.jsonl")
    index = count_records(session_dir) + 1
    name = f"{index:03d}.jpg"
    if not imwrite_auto(os.path.join(frames, name), frame):
        raise OSError("截图写入失败")
    rec = {
        "index": index,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": note,
        "frame": f"frames/{name}",
        "width": int(frame.shape[1]),
        "height": int(frame.shape[0]),
    }
    if extra:
        rec.update(extra)
    with open(rec_path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    try:
        render_session(session_dir)
    except Exception:                                  # noqa: BLE001
        pass
    return rec


def grab_device_frame(preferred="127.0.0.1:16384"):
    """按与运行时相同的方式抓游戏帧：adb shell screencap -p。"""
    import adbutils

    client = adbutils.AdbClient(host="127.0.0.1")
    serials = [d.serial for d in client.device_list()]
    if preferred not in serials:
        try:
            client.connect(preferred, timeout=3)
        except Exception:                              # noqa: BLE001
            pass
        serials = [d.serial for d in client.device_list()]
    if not serials:
        raise RuntimeError("没有已连接的 ADB 设备（请先启动模拟器和游戏）")
    serial = preferred if preferred in serials else serials[0]
    raw = client.device(serial=serial).shell("screencap -p", encoding=None)
    frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise RuntimeError(f"ADB 截图解码失败（{serial}）")
    return frame


# ---------- OCR 结果 + 脚本判定 ----------

def boxes_to_items(boxes):
    return [(b.name, int(b.x), int(b.y), int(b.width), int(b.height),
             float(getattr(b, "confidence", 1.0) or 0))
            for b in boxes]


def format_action(a):
    kind = a[0] if a else ""
    if kind == "click":
        return f"点击 ({a[1]}, {a[2]})"
    if kind == "click_box":
        return f"点击「{a[1]}」@ ({a[2]}, {a[3]})"
    if kind == "click_and_expect":
        return f"点击 ({a[1]}, {a[2]})（期望：{a[3]}）"
    if kind == "click_region":
        return f"点击区域「{a[1]}」"
    if kind == "back":
        return "按返回"
    if kind == "swipe":
        x1, y1, x2, y2 = a[1], a[2], a[3], a[4]
        direction = "上滑翻页" if y2 < y1 else "下滑回顶部"
        return f"{direction}（({x1},{y1})→({x2},{y2})）"
    return str(a)


def action_points(actions):
    pts = []
    for a in actions or []:
        if not a:
            continue
        if a[0] == "click":
            pts.append((int(a[1]), int(a[2])))
        elif a[0] == "click_box":
            pts.append((int(a[2]), int(a[3])))
        elif a[0] == "click_and_expect":
            pts.append((int(a[1]), int(a[2])))
    return pts


def _load_saved_config():
    path = os.path.join(ROOT, "configs", "TrainingTask.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:                                  # noqa: BLE001
        return {}


@contextmanager
def _quiet_winter(events):
    """判定干跑时截住冬季图鉴的记录/等待副作用（不写文件、不弹提示）。"""
    from src.tasks.training import config_spec
    from src.tasks.training import winter_review as wr

    orig_unknown, orig_shelf, orig_guard = (
        wr.record_unknown, wr.record_shelf, wr.guard_unknown)

    def record_unknown(task, kind, name, texts=None, detail="", extra=None):
        events.append({"kind": kind, "name": str(name or "").strip(),
                       "detail": detail or ""})
        return {"kind": kind, "name": name}

    def record_shelf(task, texts, cards=None, items=None):
        rows = cards or items or []
        names = [str(c.get("name") or "").strip() for c in rows if c.get("name")]
        events.append({"kind": "shelf", "name": "货架上新",
                       "detail": "、".join(names)[:80]})
        return {"kind": "shelf"}

    def guard_unknown(task, kind, name, texts=None, detail="", extra=None):
        events.append({"kind": kind, "name": str(name or "").strip(),
                       "detail": detail or ""})
        if not wr.guard_active(task):
            return False
        wait = bool(config_spec.is_dev_build()
                    and not getattr(task, "mcp_driven", False))
        label = wr.KIND_LABEL.get(kind, kind)
        if wait:
            task._winter_wait = {"kind": kind, "name": name}
            task.log_info(f"冬季图鉴：未识别{label}「{name}」→ 开发版停下等确认")
        else:
            task.log_info(f"冬季图鉴：未识别{label}「{name}」→ 只提示并跳过")
        return wait

    wr.record_unknown, wr.record_shelf, wr.guard_unknown = (
        record_unknown, record_shelf, guard_unknown)
    try:
        yield
    finally:
        wr.record_unknown, wr.record_shelf, wr.guard_unknown = (
            orig_unknown, orig_shelf, orig_guard)


def _make_task(ch, frame, boxes, config):
    class PreviewTask(ch.DryRunTask):
        def __init__(self):
            super().__init__(frame, boxes)
            self._tick_texts = boxes
            self._tick_frame = frame
            if config:
                self.config.update(config)
            try:
                self.resolve_style_by_config()
            except Exception as exc:                   # noqa: BLE001
                self.logs.append(f"流派解析失败：{type(exc).__name__}: {exc}")
            self._winter_guard = True

        def swipe(self, x1, y1, x2, y2, **kwargs):
            # 干跑只记手势，绝不向设备发 swipe
            self.actions.append(("swipe", int(x1), int(y1), int(x2), int(y2)))

        def ui_note(self, *args, **kwargs):
            pass

        def ocr(self, frame=None, **kwargs):
            from tools import _ocr as tools_ocr
            if frame is None:
                return []
            return tools_ocr.boxes(frame)

    return PreviewTask()


def _try_handler(handler, ch, frame, boxes, config):
    events = []
    logs = []
    with _quiet_winter(events):
        task = _make_task(ch, frame, boxes, config)
        for tick in range(1, HANDLER_TICKS + 1):
            mark = len(task.logs)
            try:
                hit = handler(task, boxes)
            except Exception as exc:                   # noqa: BLE001
                msg = f"判定抛异常：{type(exc).__name__}: {exc}"
                return {"handler": handler.__name__,
                        "actions": list(task.actions),
                        "logs": logs + [msg], "events": events,
                        "wait": None, "error": msg}
            logs.extend(str(x) for x in task.logs[mark:] if str(x).strip())
            if not hit:
                if tick == 1:
                    return None
                return {"handler": handler.__name__,
                        "actions": list(task.actions), "logs": logs,
                        "events": events, "wait": None, "error": ""}
            wait = getattr(task, "_winter_wait", None)
            if task.actions or wait:
                return {"handler": handler.__name__,
                        "actions": list(task.actions), "logs": logs,
                        "events": events, "wait": wait, "error": ""}
        return {"handler": handler.__name__, "actions": list(task.actions),
                "logs": logs, "events": events, "wait": None, "error": ""}


def evaluate_action(frame, boxes):
    """用真实 TrainingTask 干跑这帧，返回页面分类 + 命中规则 + 将执行的动作。"""
    result = {"page": None, "candidates": [], "rule": "", "handler": "",
              "actions": [], "logs": [], "events": [], "wait": None, "error": ""}
    try:
        from src.tasks.TrainingTask import TrainingTask
        from src.tasks.training import page_handlers
        from src.tasks.training.pages import classify_page
        from tools import check_handlers as ch
    except Exception as exc:                           # noqa: BLE001
        result["error"] = f"加载判定模块失败：{type(exc).__name__}: {exc}"
        return result

    config = _load_saved_config()
    try:
        task = _make_task(ch, frame, boxes, config)
        if task.is_loading(boxes):
            result.update(rule="加载中", handler="",
                          logs=["页面出现加载/进度 → 等待"])
            return result

        # 分类放前面仅用于显示：late_shop_step 在真实主循环里先于 _handle_any
        try:
            page, cands = classify_page(
                _make_task(ch, frame, boxes, config), boxes)
        except Exception:                              # noqa: BLE001
            page, cands = None, ()
        result["page"] = page
        result["candidates"] = list(cands or ())

        events = []
        with _quiet_winter(events):
            task = _make_task(ch, frame, boxes, config)
            try:
                acted = task.late_shop_step(boxes)
            except Exception as exc:                   # noqa: BLE001
                acted = False
                result["error"] = f"late_shop_step 异常：{type(exc).__name__}: {exc}"
        if acted:
            result.update(rule="late_shop_step（进店判断）",
                          actions=list(task.actions), logs=list(task.logs),
                          events=events)
            return result

        task0 = _make_task(ch, frame, boxes, config)
        try:
            lobby_sub = task0.is_lobby_subpage(boxes)
        except Exception:                              # noqa: BLE001
            lobby_sub = False
        if lobby_sub:
            result.update(rule="大厅子菜单",
                          logs=["玩家自己打开的大厅子菜单 → 脚本不动、不点击"])
            return result

        routed_names = list(page_handlers.handlers_for(page)) if page else []
        routers = [h for h in TrainingTask.HANDLERS
                   if h.__name__ in routed_names]
        ordered = routers + [h for h in TrainingTask.HANDLERS if h not in routers]
        for handler in ordered:
            hit = _try_handler(handler, ch, frame, boxes, config)
            if not hit:
                continue
            result.update(
                rule=("路由 " if handler in routers else "") + handler.__name__,
                handler=handler.__name__,
                actions=hit["actions"], logs=hit["logs"], events=hit["events"],
                wait=hit.get("wait"), error=hit.get("error") or "")
            return result

        anchor = task0._unknown_anchor(boxes)
        if anchor is not None:
            cx = int(anchor.x + anchor.width / 2)
            cy = int(anchor.y + anchor.height / 2)
            name = anchor.name.strip()
            result.update(
                rule="未知页面兜底（未命中任何 handler）",
                actions=[("click_box", name, cx, cy)],
                logs=[f"未命中 handler → 点最大非按钮文字「{name}」尝试推进"])
        else:
            result.update(
                rule="未知页面兜底（未命中任何 handler）", actions=[],
                logs=["未命中 handler，也没有可点的标题 → 等待"])
    except Exception as exc:                           # noqa: BLE001
        result["error"] = f"判定异常：{type(exc).__name__}: {exc}"
    return result


def decision_record(dec):
    return {
        "page": dec.get("page"),
        "candidates": dec.get("candidates") or [],
        "rule": dec.get("rule") or "",
        "handler": dec.get("handler") or "",
        "actions": [format_action(a) for a in dec.get("actions") or []],
        "logs": [str(x)[-300:] for x in (dec.get("logs") or [])[-3:]],
        "events": dec.get("events") or [],
        "wait": dec.get("wait"),
        "error": dec.get("error") or "",
    }


def _make_preview(boxed_path, points, out_path):
    """在 OCR 框选图上加绿圈（脚本将点击的位置），返回预览图路径。"""
    if not points:
        return boxed_path
    img = Image.open(boxed_path).convert("RGB")
    draw = ImageDraw.Draw(img)
    font = diagnosis_shots._font(20)
    for idx, (x, y) in enumerate(points, 1):
        r = 22
        draw.ellipse([x - r, y - r, x + r, y + r], outline=(0, 230, 80), width=5)
        draw.line([x - 32, y, x + 32, y], fill=(0, 230, 80), width=3)
        draw.line([x, y - 32, x, y + 32], fill=(0, 230, 80), width=3)
        label = f"将点击{idx}" if len(points) > 1 else "将点击"
        draw.text((x + r + 4, max(0, y - r - 8)), label, fill=(0, 255, 100),
                  font=font, stroke_width=2, stroke_fill=(0, 0, 0))
    img.save(out_path, quality=92, subsampling=0)
    return out_path


def _rel(path, base):
    if not path:
        return ""
    try:
        return os.path.relpath(path, base).replace("\\", "/")
    except ValueError:
        return path


def analyze_frame(frame, session_dir):
    """抓到的帧 → OCR boxes + 脚本判定 + 框选图/预览图。"""
    boxes = _ocr.boxes(frame)
    decision = evaluate_action(frame, boxes)
    items = boxes_to_items(boxes)
    ocr_dir = os.path.join(session_dir, "ocr")
    os.makedirs(ocr_dir, exist_ok=True)
    stem = diagnosis_shots.save_shot(frame, boxes, "ocr", folder=ocr_dir)
    preview = boxed = original = None
    if stem:
        boxed = stem + "_boxed.png"
        original = stem + "_original.png"
        points = action_points(decision.get("actions") or [])
        preview = _make_preview(boxed, points, stem + "_preview.jpg")
    return {"boxes": boxes, "items": items, "decision": decision,
            "preview": preview, "boxed": boxed, "original": original}


# ---------- 界面 ----------

class FitImage(QtWidgets.QLabel):
    """按控件大小等比缩放显示一张图。"""

    def __init__(self):
        super().__init__()
        self._pix = None
        self._placeholder = "点「识别」查看当前画面\n红框 = OCR 识别，绿圈 = 脚本将点击"
        self.setAlignment(QtCore.Qt.AlignCenter)
        self.setMinimumSize(480, 270)
        self.setWordWrap(True)
        self.setStyleSheet("background:#111; color:#8b949e;")
        self.setText(self._placeholder)

    def set_image(self, path):
        self._pix = QtGui.QPixmap(path)
        if self._pix.isNull():
            self.setText("图片加载失败：" + str(path))
            return
        self.setText("")
        self._rescale()

    def resizeEvent(self, event):
        self._rescale()
        super().resizeEvent(event)

    def _rescale(self):
        if self._pix is None or self._pix.isNull():
            return
        self.setPixmap(self._pix.scaled(self.size(), QtCore.Qt.KeepAspectRatio,
                                        QtCore.Qt.SmoothTransformation))


class Recorder(QtWidgets.QWidget):
    def __init__(self, session_dir=None, base=BASE):
        super().__init__()
        self.setWindowTitle("雪原手动记录（置顶）")
        self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, True)
        self.setMinimumSize(860, 580)
        self.session_dir = session_dir or new_session_dir(base)
        self.count = count_records(self.session_dir)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        hint = QtWidgets.QLabel(
            "每页输入说明 → 点「记录」；看 OCR + 脚本将执行的动作 → 点「识别」"
            "（红框=OCR，绿圈=将点击）")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        top = QtWidgets.QHBoxLayout()
        self.input = QtWidgets.QPlainTextEdit()
        self.input.setPlaceholderText("这一页是什么 / 哪里识别错了 / 应该怎么处理…")
        self.input.setFixedHeight(72)
        top.addWidget(self.input, 1)
        side = QtWidgets.QVBoxLayout()
        side.setSpacing(6)
        self.identify_btn = QtWidgets.QPushButton("识别")
        self.record_btn = QtWidgets.QPushButton("记录")
        self.record_btn.setObjectName("record")
        side.addWidget(self.identify_btn)
        side.addWidget(self.record_btn)
        side.addStretch(1)
        top.addLayout(side)
        layout.addLayout(top)

        card = QtWidgets.QFrame()
        card.setObjectName("card")
        card_layout = QtWidgets.QVBoxLayout(card)
        card_layout.setContentsMargins(10, 8, 10, 8)
        self.action_label = QtWidgets.QLabel(
            "判定动作：点「识别」后显示页面分类、命中规则和脚本要做的事")
        self.action_label.setObjectName("action")
        self.action_label.setTextFormat(QtCore.Qt.RichText)
        self.action_label.setWordWrap(True)
        self.action_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        card_layout.addWidget(self.action_label)
        layout.addWidget(card)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.image = FitImage()
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(QtGui.QFont("Consolas", 9))
        self.text.setMinimumWidth(300)
        self.text.setPlaceholderText("OCR 识别文字 / 坐标 / 置信度")
        splitter.addWidget(self.image)
        splitter.addWidget(self.text)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([840, 380])
        layout.addWidget(splitter, 1)

        foot = QtWidgets.QHBoxLayout()
        self.count_label = QtWidgets.QLabel(f"已记录 {self.count} 条")
        self.count_label.setObjectName("hint")
        foot.addWidget(self.count_label)
        foot.addStretch(1)
        layout.addLayout(foot)

        self.status = QtWidgets.QLabel("就绪")
        self.status.setObjectName("status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        path_label = QtWidgets.QLabel(f"记录目录：{self.session_dir}")
        path_label.setObjectName("hint")
        path_label.setWordWrap(True)
        path_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(path_label)

        self.identify_btn.clicked.connect(self.on_identify)
        self.record_btn.clicked.connect(self.on_record)
        self.resize(1240, 800)
        self.input.setFocus()

    def _grab(self):
        try:
            return grab_device_frame(), ""
        except Exception as exc:                       # noqa: BLE001
            return None, f"{type(exc).__name__}: {exc}"

    def _analyze(self, frame):
        return analyze_frame(frame, self.session_dir)

    def _show_analysis(self, analysis):
        decision = analysis.get("decision") or {}
        self.action_label.setText(_format_eval(decision))
        items = analysis.get("items") or []
        self.text.setPlainText("\n".join(
            f"{i}. {text}   ({x},{y},{w},{h})  {score:.2f}"
            for i, (text, x, y, w, h, score) in enumerate(items, 1))
            or "未识别到任何文字")
        if analysis.get("preview"):
            self.image.set_image(analysis["preview"])

    def on_record(self):
        note = self.input.toPlainText().strip()
        if not note:
            self.status.setText("请先在输入框写这一页的说明，再点「记录」")
            self.input.setFocus()
            return
        frame, err = self._grab()
        if frame is None:
            self.status.setText(f"记录失败：{err}")
            return
        analysis = None
        analysis_error = ""
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        self.status.setText("记录并判定中…")
        QtWidgets.QApplication.processEvents()
        try:
            try:
                analysis = self._analyze(frame)
            except Exception as exc:                   # noqa: BLE001
                analysis_error = f"{type(exc).__name__}: {exc}"
            extra = {}
            if analysis_error:
                extra["analysis_error"] = analysis_error
            if analysis:
                dec = analysis.get("decision") or {}
                extra = {
                    "ocr": [{"text": t, "box": [x, y, w, h], "score": round(s, 2)}
                            for t, x, y, w, h, s in analysis.get("items") or []],
                    "decision": decision_record(dec),
                    "ocr_shot": _rel(analysis.get("boxed"), self.session_dir),
                    "preview": _rel(analysis.get("preview"), self.session_dir),
                }
            try:
                rec = append_record(self.session_dir, note, frame, extra)
            except Exception as exc:                   # noqa: BLE001
                self.status.setText(f"记录失败：{exc}")
                return
            self.count = rec["index"]
            self.count_label.setText(f"已记录 {self.count} 条")
            self.input.clear()
            if analysis:
                self._show_analysis(analysis)
            if analysis_error:
                self.action_label.setText(
                    f"<span style='color:#ff7b72'>OCR/判定失败："
                    f"{html.escape(analysis_error)}</span>")
            self.status.setText(
                f"已记录 #{rec['index']} → {rec['frame']}"
                + (f"（判定失败：{analysis_error}）" if analysis_error else ""))
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            self.input.setFocus()

    def on_identify(self):
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        self.status.setText("识别中…")
        QtWidgets.QApplication.processEvents()
        try:
            frame, err = self._grab()
            if frame is None:
                self.status.setText(f"识别失败：{err}")
                return
            try:
                analysis = self._analyze(frame)
            except Exception as exc:                   # noqa: BLE001
                msg = f"{type(exc).__name__}: {exc}"
                self.action_label.setText(
                    f"<span style='color:#ff7b72'>识别失败：{html.escape(msg)}</span>")
                self.status.setText(f"识别失败：{msg}")
                return
            self._show_analysis(analysis)
            dec = analysis.get("decision") or {}
            page = dec.get("page") or "未分类"
            self.status.setText(
                f"识别完成：{len(analysis.get('items') or [])} 条 OCR"
                f" ｜ 页面分类：{page}"
                f" ｜ 框选图：{_rel(analysis.get('boxed'), self.session_dir)}")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()


def _events_text(events):
    seen = set()
    out = []
    for e in events or []:
        kind = e.get("kind", "")
        name = e.get("name", "")
        detail = e.get("detail", "")
        key = (kind, name, detail)
        if key in seen:
            continue
        seen.add(key)
        if kind == "shelf":
            out.append(f"记录货架上新（{detail or '?'}）")
        elif kind == "shop":
            out.append(f"未收录商品「{name}」" + (f"（{detail}）" if detail else ""))
        else:
            out.append(f"未收录「{name}」" + (f"（{detail}）" if detail else ""))
    return out


def _format_eval(dec):
    """把 evaluate_action 结果排成 HTML 给 QLabel 显示。"""
    esc = html.escape
    lines = []
    actions = [format_action(a) for a in dec.get("actions") or []]
    wait = dec.get("wait")
    if wait:
        name = wait.get("name", "")
        lines.append(
            "<b>判定动作：</b><span style='color:#ffd166'>停下等确认"
            f"（未知「{esc(str(name))}」）</span>")
    elif dec.get("error"):
        lines.append(
            "<b>判定动作：</b><span style='color:#ff7b72'>判定异常"
            f"（{esc(str(dec.get('error')))}）</span>")
    elif actions:
        lines.append(
            "<b>判定动作：</b><span style='color:#7fd1ff'>"
            + esc("；".join(actions)) + "</span>")
    else:
        lines.append(
            "<b>判定动作：</b><span style='color:#aab2bd'>不点击（等待/无动作）</span>")
    page = dec.get("page") or "未分类"
    cands = "、".join(dec.get("candidates") or []) or "无"
    lines.append(
        f"<span style='color:#aab2bd'>页面分类：{esc(str(page))}"
        f"（候选：{esc(cands)}）</span>")
    if dec.get("rule"):
        lines.append(
            f"<span style='color:#aab2bd'>判定入口：{esc(str(dec.get('rule')))}</span>")
    logs = [str(x).strip() for x in (dec.get("logs") or []) if str(x).strip()]
    if logs:
        reason = " ｜ ".join(logs[-2:])
        if len(reason) > 320:
            reason = reason[-320:]
        lines.append(
            f"<span style='color:#aab2bd'>依据：{esc(reason)}</span>")
    evs = _events_text(dec.get("events") or [])
    if evs:
        lines.append(
            "<span style='color:#ffd166'>附带："
            + esc("；".join(evs)) + "</span>")
    return "<div style='line-height:1.65'>" + "<br>".join(lines) + "</div>"


def _run_check():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        frame = np.zeros((90, 160, 3), dtype=np.uint8)
        rec1 = append_record(tmp, "测试页面：旧逻辑误点", frame)
        rec2 = append_record(tmp, "第二条", frame, {"decision": {"rule": "x"}})
        assert rec1["index"] == 1 and rec2["index"] == 2
        assert os.path.isfile(os.path.join(tmp, rec1["frame"]))
        with open(os.path.join(tmp, "records.jsonl"), encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        assert len(rows) == 2 and rows[0]["note"] == "测试页面：旧逻辑误点"
        assert rows[1]["decision"]["rule"] == "x"
        index = os.path.join(tmp, "index.html")
        assert os.path.isfile(index) and "#2" in open(index, encoding="utf-8").read()

        boxes = [SimpleNamespace(x=4, y=5, width=30, height=12, name="第6周"),
                 SimpleNamespace(x=50, y=40, width=40, height=12, name="牧场牛奶")]
        stem = diagnosis_shots.save_shot(
            frame, boxes, "ocr", folder=os.path.join(tmp, "ocr"))
        assert stem and os.path.isfile(stem + "_boxed.png")

        dec = {
            "page": "training_hub", "candidates": ["training_hub"],
            "rule": "路由 handle_training_day", "handler": "handle_training_day",
            "actions": [("click_box", "训练", 100, 60)],
            "logs": ["训练日：点「训练」"], "events": [], "wait": None, "error": "",
        }
        points = action_points(dec["actions"])
        assert points == [(100, 60)]
        preview = _make_preview(stem + "_boxed.png", points, stem + "_preview.jpg")
        assert os.path.isfile(preview)
        text = _format_eval(dec)
        assert "点击「训练」" in text and "training_hub" in text

        win = Recorder(session_dir=tmp, base=tmp)
        win._grab = lambda: (frame, "")
        fake = {"boxes": boxes, "items": boxes_to_items(boxes),
                "decision": dec, "preview": preview,
                "boxed": stem + "_boxed.png", "original": stem + "_original.png"}
        win._analyze = lambda _frame: fake
        win.input.setPlainText("第三条：点按钮记录")
        win.on_record()
        assert win.count == 3 and "已记录 #3" in win.status.text()
        assert win.input.toPlainText() == ""
        assert "点击「训练」" in win.action_label.text()
        assert "牧场牛奶" in win.text.toPlainText()
        assert not win.image._pix.isNull()
        win.on_identify()
        assert "识别完成：2 条" in win.status.text()
        with open(os.path.join(tmp, "records.jsonl"), encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        assert rows[-1]["decision"]["actions"] == ["点击「训练」@ (100, 60)"]
        assert rows[-1]["ocr"][1]["text"] == "牧场牛奶"
        win.close()
    print("check ok: record append + merged window + action preview + ocr list")


def main():
    if "--check" in sys.argv:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QtWidgets.QApplication(sys.argv[:1])
    app.setStyleSheet(STYLE)
    if "--check" in sys.argv:
        _run_check()
        return 0
    win = Recorder()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
