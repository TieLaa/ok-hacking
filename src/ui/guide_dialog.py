"""监控页【开始】引导弹窗（2026-12-30 新开局流程）。

模态样式覆盖层（照 ok kit `Dialog` 的 scrim + 居中卡片），但**不阻塞**主窗口：
点【开始】后保持打开，随任务进度在「选择笔记」→「选择器材」之间切换，
任务走到「确认编队」时由 `MonitorTab` 关闭。

文案保持一句话（2026-12-30 用户口径：字太多，简洁风格）。

素材在 `assets/ui/guide/`：
- team_setup.jpg  「选择队友」页（整页 1600x900）
- note_guide.jpg  「选择笔记」页（裁掉右侧卡池与底部六维）
- equip_guide.jpg 「选择器材」页（同上）
"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ok.ui.qt.kit import Button, Label
from ok.ui.qt.kit.dialogs import DialogPanel
from ok.ui.qt.kit.theme import theme
from ok.util.file import get_relative_path

GUIDE_DIR = os.path.join("assets", "ui", "guide")
IMAGES = {
    "team": "team_setup.jpg",
    "note": "note_guide.jpg",
    "equip": "equip_guide.jpg",
}

CAPTIONS = {
    "team": "在「选择队友」页配好队伍后点「开始」",
    "note": "等待您在「选择笔记」页选笔记",
    "equip": "等待您在「选择器材」页选器材",
}


class GuideOverlay(QWidget):
    """盖在主窗口上的引导卡片（`show_team` / `set_stage` / `hide`）。"""

    def __init__(self, parent: QWidget, on_start=None, on_cancel=None):
        super().__init__(parent)
        self._on_start = on_start
        self._on_cancel = on_cancel
        self._stage = "team"
        self._image_name = ""
        self._pixmaps: dict[str, QPixmap] = {}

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
        self._apply_stage()
        self._fit()
        self.show()
        self.raise_()
        self.setFocus()

    def set_stage(self, stage: str):
        if stage not in ("team", "note", "equip"):
            return
        self._stage = stage
        self._apply_stage()
        self._fit()

    def stage(self) -> str:
        return self._stage

    # ---------- 内容 ----------

    def _pixmap(self, filename: str) -> QPixmap:
        pix = self._pixmaps.get(filename)
        if pix is None:
            path = get_relative_path(os.path.join(GUIDE_DIR, filename))
            pix = QPixmap(path) if os.path.exists(path) else QPixmap()
            self._pixmaps[filename] = pix
        return pix

    def _apply_stage(self):
        self.caption_label.setText(CAPTIONS[self._stage])
        self.cancel_button.setVisible(self._stage == "team")
        self.start_button.setVisible(self._stage == "team")
        self._image_name = IMAGES[self._stage]
        self._scale_image()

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

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            # 任务启动失败/卡住时也能关掉弹窗，别把主窗口锁死
            self._cancel()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._stage == "team":
                self._start()
            return
        super().keyPressEvent(event)

    def _start(self):
        if self._stage == "team" and self._on_start is not None:
            self._on_start()

    def _cancel(self):
        if self._on_cancel is not None:
            self._on_cancel()
