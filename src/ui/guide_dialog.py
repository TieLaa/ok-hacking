"""监控页【开始】引导弹窗（2026-12-30 新开局流程）。

模态样式覆盖层（照 ok kit `Dialog` 的 scrim + 居中卡片），但**不阻塞**主窗口：
点【开始】后先显示「正在识别队长和流派…」，任务从「选择队友」页把队长/流派
写回下拉后再切到「选择笔记」→「选择器材」（配裁剪图），任务走到「确认编队」时
由 `MonitorTab` 关闭。笔记/器材页可点击跳过（或按 Esc），避免用户手快自己点完
流程时弹窗盖住窗口卡死。

文案保持一句话（2026-12-30 用户口径：字太多，简洁风格）。

素材在 `assets/ui/guide/`：
- team_setup.jpg  第一周星期一「休息室」+「选择队友」页斜切拼图（1600x900）
- note_guide.jpg  「选择笔记」页（裁掉右侧卡池与底部六维）
- equip_guide.jpg 「选择器材」页（同上）
"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ok.ui.qt.kit import Button, Label
from ok.ui.qt.kit.dialogs import DialogPanel
from ok.ui.qt.kit.theme import theme
from ok.util.file import get_relative_path

GUIDE_DIR = os.path.join("assets", "ui", "guide")
IMAGES = {
    "recognizing": "team_setup.jpg",
    "team": "team_setup.jpg",
    "note": "note_guide.jpg",
    "equip": "equip_guide.jpg",
}

CAPTIONS = {
    "recognizing": "正在识别队长和流派…",
    "team": "在能点开「日历」的位置，或者配置好「队友/笔记/器材」后回到「休息室」页面，然后点「开始」进行识别",
    "note": "进入「选择笔记」页选笔记",
    "equip": "进入「选择器材」页选器材",
}

# 笔记/器材引导页倒计时秒数，倒数到 0 自动跳过
SKIP_SECONDS = 3


class GuideOverlay(QWidget):
    """盖在主窗口上的引导卡片（`show_team` / `set_stage` / `hide`）。"""

    def __init__(self, parent: QWidget, on_start=None, on_cancel=None):
        super().__init__(parent)
        self._on_start = on_start
        self._on_cancel = on_cancel
        self._stage = "team"
        self._image_name = ""
        self._pixmaps: dict[str, QPixmap] = {}
        # 笔记/器材引导页 3/2/1 倒计时，到 0 自动跳过（只关引导，不停任务）
        self._skip_left = 0
        self._skip_timer = QTimer(self)
        self._skip_timer.setInterval(1000)
        self._skip_timer.timeout.connect(self._tick_skip)

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._panel = DialogPanel(self)
        outer = QVBoxLayout(self._panel)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(12)

        self.image_label = QLabel(self._panel)
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.image_label)

        self.caption_label = Label("", "strong", self._panel, word_wrap=True)
        self.caption_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.caption_label)

        self.foot = QHBoxLayout()
        self.foot.setSpacing(8)
        self.foot.addStretch(1)
        self.cancel_button = Button("取消", parent=self._panel)
        self.start_button = Button("开始", variant="primary", parent=self._panel)
        self.cancel_button.clicked.connect(self._cancel)
        self.start_button.clicked.connect(self._start)
        self.foot.addWidget(self.cancel_button)
        self.foot.addWidget(self.start_button)
        outer.addLayout(self.foot)

        theme.install(self)
        parent.installEventFilter(self)
        self.hide()

    # ---------- 对外接口 ----------

    def show_team(self):
        self._stage = "team"
        self._skip_timer.stop()
        self._apply_stage()
        self._fit()
        self.show()
        self.raise_()
        self.setFocus()

    def show_recognizing(self):
        """点了【开始】后、还没写回下拉前：提示正在识别队长和流派。"""
        self._stage = "recognizing"
        self._skip_timer.stop()
        self._apply_stage()
        self._fit()

    def set_stage(self, stage: str):
        if stage not in ("team", "note", "equip"):
            return
        self._stage = stage
        if stage in ("note", "equip"):
            self._skip_left = SKIP_SECONDS
            self._skip_timer.start()
        else:
            self._skip_timer.stop()
        self._apply_stage()
        self._fit()

    def stage(self) -> str:
        return self._stage

    def _tick_skip(self):
        """每秒减 1 并刷新倒计时文字；到 0 自动跳过。"""
        if self._stage not in ("note", "equip"):
            self._skip_timer.stop()
            return
        self._skip_left -= 1
        if self._skip_left <= 0:
            self._skip_timer.stop()
            self._auto_skip()
            return
        self._update_caption()

    def _auto_skip(self):
        """笔记/器材引导页倒计时到点自动跳过。"""
        if self._stage in ("note", "equip") and self.isVisible():
            self._cancel()

    def hideEvent(self, event):
        self._skip_timer.stop()
        super().hideEvent(event)

    # ---------- 内容 ----------

    def _pixmap(self, filename: str) -> QPixmap:
        pix = self._pixmaps.get(filename)
        if pix is None:
            path = get_relative_path(os.path.join(GUIDE_DIR, filename))
            pix = QPixmap(path) if os.path.exists(path) else QPixmap()
            self._pixmaps[filename] = pix
        return pix

    def _apply_stage(self):
        self._update_caption()
        skip_by_click = self._stage in ("note", "equip")
        # 笔记/器材页不显示按钮：点击画面任意处跳过（弹窗整层透明让点击落到 overlay）
        self._panel.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, skip_by_click)
        self.cancel_button.setText("取消")
        self.cancel_button.setVisible(not skip_by_click)
        self.start_button.setVisible(self._stage == "team")
        self._image_name = IMAGES[self._stage]
        self._scale_image()

    def _update_caption(self):
        text = CAPTIONS[self._stage]
        if self._stage in ("note", "equip"):
            text = f"{text} ………… ({self._skip_left})"
        self.caption_label.setText(text)

    def _scale_image(self):
        pix = self._pixmap(self._image_name) if self._image_name else QPixmap()
        if pix.isNull():
            self.image_label.setVisible(False)
            return
        self.image_label.setVisible(True)
        panel_w = self._panel.width() or 620
        content_w = max(240, panel_w - 40)
        parent = self.parentWidget()
        max_h = max(160, min(390, (parent.height() if parent else 600) - 180))
        self.image_label.setPixmap(pix.scaled(
            content_w, max_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    # ---------- 布局 / 绘制 / 输入 ----------

    def _fit(self):
        parent = self.parentWidget()
        if parent is None:
            return
        self.setGeometry(parent.rect())
        width = max(360, min(620, self.width() - 48))
        self._panel.setFixedWidth(width)
        self._scale_image()
        self._panel.adjustSize()
        x = max(0, (self.width() - self._panel.width()) // 2)
        y = max(0, (self.height() - self._panel.height()) // 2)
        self._panel.move(x, y)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            if self.isVisible():
                self._fit()
        return False

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme.color("scrim"))

    def mousePressEvent(self, event):
        event.accept()
        if self._stage in ("note", "equip"):
            # 点击画面任意处跳过（只关引导，不停任务）
            self._cancel()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            # 任务启动失败/卡住时也能关掉弹窗，别把主窗口锁死
            self._cancel()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._stage == "team":
                self._start()
            elif self._stage in ("note", "equip"):
                self._cancel()
            return
        super().keyPressEvent(event)

    def _start(self):
        if self._stage == "team" and self._on_start is not None:
            self._on_start()

    def _cancel(self):
        if self._on_cancel is not None:
            self._on_cancel()
