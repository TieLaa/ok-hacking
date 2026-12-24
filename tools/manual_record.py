"""独立置顶浮窗：手动过一局时逐页记录说明，并查看当前 hacking OCR 结果。

用法：
    .venv\\Scripts\\python.exe -X utf8 tools\\manual_record.py
    或双击仓库根目录 manual_record.bat

- 「记录」：把当前游戏画面 + 输入框文字追加到 logs/manual_review/<时间>/
  （frames/NNN.jpg + records.jsonl），给之后修识别逻辑用。
- 「识别」：抓当前游戏帧，跑仓库同一套 PP-OCRv6（tools/_ocr.py，det 1536），
  弹出带识别框的截图 + 文字/坐标/置信度列表。

抓帧与运行时同路径：ADB `screencap -p`（优先 MuMu 的 127.0.0.1:16384，
其余已连接设备兜底）；OCR 用 tools/_ocr.py 同一套 PP-OCRv6（det 1536）。
加 --check 跑无头自检（不抓真设备、不跑 OCR 模型）。
"""

import json
import os
import sys
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

from src.tasks import diagnosis_shots  # noqa: E402
from tools import _ocr  # noqa: E402
from tools.wgc_capture import imwrite_auto  # noqa: E402

BASE = os.path.join(ROOT, "logs", "manual_review")

STYLE = """
QWidget { font-family: 'Microsoft YaHei', sans-serif; font-size: 13px;
          color: #e8eaed; background: #1f2329; }
QLabel#hint { color: #aab2bd; }
QLabel#status { color: #7fd1ff; }
QPlainTextEdit { background: #14171b; border: 1px solid #3a4048;
                 border-radius: 6px; padding: 6px; color: #f2f4f7; }
QPushButton { padding: 8px 18px; border-radius: 6px; border: 1px solid #3a4048;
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


def append_record(session_dir, note, frame):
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
    with open(rec_path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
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


def _box_list(items):
    return [SimpleNamespace(x=x, y=y, width=w, height=h, name=text)
            for text, x, y, w, h, _score in items]


class FitImage(QtWidgets.QLabel):
    """按控件大小等比缩放显示一张图。"""

    def __init__(self):
        super().__init__()
        self._pix = None
        self.setAlignment(QtCore.Qt.AlignCenter)
        self.setMinimumSize(640, 360)
        self.setStyleSheet("background:#111; color:#aaa;")

    def set_image(self, path):
        self._pix = QtGui.QPixmap(path)
        self._rescale()

    def resizeEvent(self, event):
        self._rescale()
        super().resizeEvent(event)

    def _rescale(self):
        if self._pix is None or self._pix.isNull():
            return
        self.setPixmap(self._pix.scaled(self.size(), QtCore.Qt.KeepAspectRatio,
                                        QtCore.Qt.SmoothTransformation))


class OcrDialog(QtWidgets.QDialog):
    """「识别」结果：左边带框截图，右边文字/坐标/置信度。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("OCR 识别结果")
        self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, True)
        self.resize(1320, 760)
        self.image = FitImage()
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMinimumWidth(360)
        self.text.setFont(QtGui.QFont("Consolas", 10))
        self.info = QtWidgets.QLabel()
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        splitter.addWidget(self.image)
        splitter.addWidget(self.text)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(splitter, 1)
        layout.addWidget(self.info)

    def show_result(self, boxed_path, items):
        self.image.set_image(boxed_path)
        self.text.setPlainText("\n".join(
            f"{i}. {text}   ({x},{y},{w},{h})  {score:.2f}"
            for i, (text, x, y, w, h, score) in enumerate(items, 1))
            or "未识别到任何文字")
        self.info.setText(f"识别 {len(items)} 条 ｜ 框选图：{boxed_path}")
        self.show()
        self.raise_()
        self.activateWindow()


class Recorder(QtWidgets.QWidget):
    def __init__(self, session_dir=None, base=BASE):
        super().__init__()
        self.setWindowTitle("雪原手动记录（置顶）")
        self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, True)
        self.session_dir = session_dir or new_session_dir(base)
        self.count = count_records(self.session_dir)
        self.ocr_dialog = OcrDialog(self)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        hint = QtWidgets.QLabel("每页输入说明 → 点「记录」；看当前 hacking OCR → 点「识别」")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.input = QtWidgets.QPlainTextEdit()
        self.input.setPlaceholderText("这一页是什么 / 哪里识别错了 / 应该怎么处理…")
        self.input.setFixedHeight(92)
        layout.addWidget(self.input)

        row = QtWidgets.QHBoxLayout()
        self.count_label = QtWidgets.QLabel(f"已记录 {self.count} 条")
        self.count_label.setObjectName("hint")
        row.addWidget(self.count_label)
        row.addStretch(1)
        self.identify_btn = QtWidgets.QPushButton("识别")
        self.record_btn = QtWidgets.QPushButton("记录")
        self.record_btn.setObjectName("record")
        row.addWidget(self.identify_btn)
        row.addWidget(self.record_btn)
        layout.addLayout(row)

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
        self.resize(500, 280)
        self.input.setFocus()

    def _grab(self):
        try:
            return grab_device_frame(), ""
        except Exception as exc:                       # noqa: BLE001
            return None, f"{type(exc).__name__}: {exc}"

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
        try:
            rec = append_record(self.session_dir, note, frame)
        except Exception as exc:                       # noqa: BLE001
            self.status.setText(f"记录失败：{exc}")
            return
        self.count = rec["index"]
        self.count_label.setText(f"已记录 {self.count} 条")
        self.input.clear()
        self.status.setText(f"已记录 #{rec['index']} → {rec['frame']}")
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
                items = _ocr.items(frame)
            except Exception as exc:                   # noqa: BLE001
                self.status.setText(f"OCR 失败：{type(exc).__name__}: {exc}")
                return
            ocr_dir = os.path.join(self.session_dir, "ocr")
            os.makedirs(ocr_dir, exist_ok=True)
            stem = diagnosis_shots.save_shot(
                frame, _box_list(items), "ocr", folder=ocr_dir)
            if not stem:
                self.status.setText("识别失败：截图保存失败")
                return
            boxed = stem + "_boxed.png"
            self.ocr_dialog.show_result(boxed, items)
            self.status.setText(f"识别完成：{len(items)} 条 → {boxed}")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()


def _run_check():
    import tempfile

    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        frame = np.zeros((90, 160, 3), dtype=np.uint8)
        rec1 = append_record(tmp, "测试页面：旧逻辑误点", frame)
        rec2 = append_record(tmp, "第二条", frame)
        assert rec1["index"] == 1 and rec2["index"] == 2
        assert os.path.isfile(os.path.join(tmp, rec1["frame"]))
        with open(os.path.join(tmp, "records.jsonl"), encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        assert len(rows) == 2 and rows[0]["note"] == "测试页面：旧逻辑误点"

        items = [("第6周", 4, 5, 30, 12, 0.99), ("牧场牛奶", 50, 40, 40, 12, 0.88)]
        stem = diagnosis_shots.save_shot(
            frame, _box_list(items), "ocr", folder=os.path.join(tmp, "ocr"))
        assert stem and os.path.isfile(stem + "_boxed.png")
        assert os.path.isfile(stem + "_original.png")

        win = Recorder(session_dir=tmp, base=tmp)
        win._grab = lambda: (frame, "")
        win.input.setPlainText("第三条：点按钮记录")
        win.on_record()
        assert win.count == 3 and "已记录 #3" in win.status.text()
        assert win.input.toPlainText() == ""
        win.ocr_dialog.show_result(stem + "_boxed.png", items)
        assert not win.ocr_dialog.image._pix.isNull()
        assert "牧场牛奶" in win.ocr_dialog.text.toPlainText()
        old_items = _ocr.items
        _ocr.items = lambda _frame, **kw: items
        try:
            win.on_identify()
        finally:
            _ocr.items = old_items
        assert "识别完成：2 条" in win.status.text()
        win.close()
    print("check ok: record append + buttons + boxed preview + ocr dialog")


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
