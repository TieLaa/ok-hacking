"""监控页渲染层（kit 版）：同一份 layout + data，用 `ok.ui.qt.kit` 画。

分工：
- 数据、定时器、动作全在 `MonitorTab`（本文件只接收 `update_data(data)`）；
- 布局仍读 `configs/monitor_layout.json` 的 `sections`；
- 不实现旧页的拖动分隔条（kit 版用固定比例）。

区块、控件、更新逻辑和旧 qfluentwidgets 页一一对位，只换成 kit/native Qt；
旧页已于 2026-12-08 删除。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ok.ui.qt.kit import Button, Card, ComboBox, Label, Switch
from ok.util.file import get_relative_path

from src.tasks.training import prep, season
from src.ui.MonitorTab import (
    ATTR_ICON_DIR,
    ATTR_PANEL_ORDER,
    GROUP,
    MISSING,
    MonitorActions,
    _render,
)

# 旧页的 mRole → kit Label 的 role（只影响字号/颜色层级）
ROLE = {
    "kicker": "caption",
    "heroText": "title",
    "statKey": "caption",
    "statValue": "display",
    "statSuffix": "caption",
    "scoreValue": "display",
    "skillTag": "caption",
    "skillValue": "body",
    "skillGain": "caption",
    "attrName": "secondary",
    "attrValue": "strong",
    "cardTitle": "section",
    "rowLeft": "body",
    "rowRight": "strong",
    "hintText": "caption",
    "connName": "strong",
    "connMeta": "secondary",
    "tlTime": "caption",
    "tlEvent": "body",
    "tlDetail": "secondary",
    "tlResult": "strong",
}

STATE_COLOR = {
    "running": "#4ecb8d",
    "queued": "#f0a44a",
    "paused": "#f0a44a",
    "idle": "#6f6f6f",
}

# 卡片内每一行的统一高度（2026-12-12）：带按钮/开关的行本来会被 28px 控件撑高，
# 和纯文字行错开，三张卡的行距看起来不一样。都固定成这个值后三张卡逐行对齐；
# 32 = 按钮 28 + 上下各 2px，同时保证准备页卡「等待用户」那行仍塞得进 160 高的卡片。
ROW_HEIGHT = 32


class FadeScrollBar(QScrollBar):
    """会淡出的滚动条（2026-12-12 用户口径）：滚动或悬停时淡入，停 1.2 秒后淡出。"""

    FADE_MS = 200
    IDLE_MS = 1200

    def __init__(self, parent=None):
        super().__init__(parent)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setDuration(self.FADE_MS)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.IDLE_MS)
        self._timer.timeout.connect(lambda: self._animate(0.0))
        self.valueChanged.connect(self.reveal)

    def reveal(self, *_args):
        self._timer.start()
        self._animate(1.0)

    def _animate(self, target: float):
        self._anim.stop()
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(target)
        self._anim.start()

    def enterEvent(self, event):
        self.reveal()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._timer.start()
        super().leaveEvent(event)


class MonitorKitView(QWidget):
    """按 layout 描述生成卡片树，并在 `update_data(data)` 时刷新。"""

    def __init__(self, layout: dict, actions: MonitorActions | None = None,
                 captains: dict | None = None,
                 style_options: list[str] | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.layout_spec = layout or {}
        self.actions = actions or MonitorActions()
        self.captains = captains or {}
        self.style_options = list(style_options or [])

        self._captain_combo: ComboBox | None = None
        self._style_combo: ComboBox | None = None
        self._btn_capture: QPushButton | None = None
        self._btn_conn: QPushButton | None = None
        self._conn_text: tuple[str, str] = ("开始", "暂停")
        self._conn_state: str | None = None
        self._switch_auto_save: Switch | None = None
        self._switch_player_position: Switch | None = None
        self._btn_train: QPushButton | None = None
        self._action_buttons: dict[str, tuple[QPushButton, str]] = {}
        self._action_active: dict[str, bool] = {}
        self._btn_stop: QPushButton | None = None
        self._stop_visible: bool | None = None
        self._check_score_stop: QCheckBox | None = None
        self._edit_target: QLineEdit | None = None
        self._check_stamina: QCheckBox | None = None
        self._switch_lazy: Switch | None = None
        self._combo_training_code: ComboBox | None = None
        self._prep_hint: QLabel | None = None
        self._prep_hint_text = "队友/笔记/器材"
        self._syncing_prep = False
        self._syncing_extras = False
        self._train_text: tuple[str, str] = ("开始", "暂停")
        self._train_state: str | None = None
        self._score_value: QLabel | None = None
        self._skill_labels: dict = {}
        self._skill_gain: QLabel | None = None
        self._attr_labels: dict = {}
        self._last_captain = ""
        self._last_valid_index = -1
        self._syncing_captain = False
        self._syncing_style = False
        self._last_valid_style_index = -1
        self._filled_style = None
        self._callbacks: list = []
        self._bindings: list[tuple[QLabel, str, str | None]] = []
        self._timeline_box: QVBoxLayout | None = None
        self._timeline_spec: dict = {}
        self._recent_box: QVBoxLayout | None = None
        self._recent_spec: dict = {}
        self._recent_seen: list | None = None
        self._stat_bars: dict[str, QProgressBar] = {}
        self._dot: QLabel | None = None

        self.setObjectName("monitorKitRoot")
        self.vBox = QVBoxLayout(self)
        self.vBox.setContentsMargins(0, 0, 0, 0)
        self.vBox.setSpacing(12)
        self.vBox.setAlignment(Qt.AlignmentFlag.AlignTop)

        # 目标分输入防抖：打字停 0.5 秒落盘（与旧页一致）
        self._target_timer = QTimer(self)
        self._target_timer.setSingleShot(True)
        self._target_timer.setInterval(500)
        self._target_timer.timeout.connect(self._on_target_edited)

        self._build()

    # ---------- 构建 ----------

    def _build(self):
        self._target = self.vBox
        for section in self.layout_spec.get("sections", []):
            self._build_section(section)

    def _build_section(self, section: dict):
        if section.get("_hidden"):
            return
        kind = section.get("type")
        if kind == "connection":
            self._build_connection(section)
        elif kind == "hero":
            self._build_hero(section)
        elif kind == "cards":
            self._build_cards(section)
        elif kind == "captain":
            self._build_captain(section)
        elif kind == "timeline":
            self._build_timeline(section)
        elif kind == "split":
            self._build_split(section)

    def _build_split(self, spec: dict):
        """左右分栏：左列（准备页/按钮 + 当前进度）和右列（最近训练）等高。"""
        outer = self._target
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        ratio = (list(spec.get("ratio") or [2, 1]) + [1, 1])[:2]
        sides = (("left", ratio[0], spec.get("left")),
                 ("right", ratio[1], spec.get("right")))
        for _key, stretch, sections in sides:
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(12)
            self._target = col
            for section in sections or []:
                self._build_section(section)
            holder = QWidget()
            holder.setLayout(col)
            row.addWidget(holder, int(stretch))
        self._target = outer
        outer.addLayout(row)

    def _card(self, height: int | None = None) -> Card:
        card = Card()
        if height:
            card.setFixedHeight(int(height))
        return card

    def _label(self, text: str = "", role: str = "") -> QLabel:
        return Label(text, ROLE.get(role, "body"))

    def _row(self, height: int = ROW_HEIGHT) -> tuple[QFrame, QHBoxLayout]:
        """卡片内一行：默认高度固定成 `ROW_HEIGHT`，按钮行和文字行不再各撑各的。"""
        frame = QFrame()
        frame.setFixedHeight(height)
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        return frame, lay

    def _bind(self, label: QLabel, template: str, fallback: str | None = None):
        self._bindings.append((label, template, fallback))
        return label

    def _keep(self, callback):
        """保住槽的强引用（PySide6 对 lambda 只持弱引用）。"""
        self._callbacks.append(callback)
        return callback

    def _button(self, text, handler, height=28, tooltip=None, min_width=None):
        btn = Button(text, variant="secondary", size="small")
        btn.setFixedHeight(height)
        if min_width:
            btn.setMinimumWidth(min_width)
        if tooltip:
            btn.setToolTip(tooltip)
        btn.clicked.connect(self._keep(lambda _checked=False, h=handler: h()))
        return btn

    def _make_primary(self, text, handler, height=30, icon_name=None):
        btn = Button(text, icon=icon_name, variant="primary", size="small")
        btn.setFixedHeight(height)
        btn.clicked.connect(self._keep(lambda _checked=False, h=handler: h()))
        return btn

    def _make_icon_button(self, icon_name, handler, size=30, tooltip=None):
        btn = Button("", icon=icon_name, variant="primary", size="small")
        btn.setFixedSize(int(size), int(size))
        if tooltip:
            btn.setToolTip(tooltip)
        btn.clicked.connect(self._keep(lambda _checked=False, h=handler: h()))
        return btn

    def _attr_icon(self, name: str, width: int = 18):
        path = get_relative_path(os.path.join(ATTR_ICON_DIR, f"{name}.png"))
        if not os.path.exists(path):
            return None
        from PySide6.QtGui import QPixmap
        pix = QPixmap(path)
        if pix.isNull():
            return None
        height = max(1, round(width * pix.height() / max(1, pix.width())))
        label = QLabel()
        label.setPixmap(pix.scaled(width, height, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation))
        label.setFixedSize(width, height)
        return label

    # ---------- 各区块 ----------

    def _build_connection(self, spec: dict):
        card = self._card(spec.get("height", 54))
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(10)

        self._dot = QLabel("●")
        self._dot.setFixedWidth(16)
        self._dot.setStyleSheet(f"color:{STATE_COLOR['idle']};")
        lay.addWidget(self._dot)

        lay.addWidget(self._bind(self._label("", "connName"),
                                 spec.get("title", "{device_title}")))
        lay.addWidget(self._bind(self._label("", "connMeta"),
                                 spec.get("meta", "{device_meta}")))
        lay.addStretch(1)

        if spec.get("show_capture", False):
            self._btn_capture = self._button(
                spec.get("capture_text", "开始截图"), self._slot_capture,
                tooltip="等同「截图方式」页的截图按钮")
            lay.addWidget(self._btn_capture)

        if spec.get("show_run", True):
            self._conn_text = (spec.get("run_text", "启动"),
                               spec.get("stop_text", "停止"))
            self._btn_conn = self._make_primary(
                self._conn_text[0], self._slot_run, icon_name="play")
            self._btn_conn.setToolTip(
                "执行器总开关（等价起始页的【开始(F9)】）：开始 = 连接并启动执行器；暂停 = 暂停执行器")
            lay.addWidget(self._btn_conn)

        lay.addWidget(self._button("重新检测", self._slot_refresh))
        self._target.addWidget(card)

    def _build_hero(self, spec: dict):
        card = self._card(spec.get("height", 184))
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 16, 14, 16)
        lay.setSpacing(16)

        # 左半边（2026-12-12 用户口径）：当前进度 / 流派+零用钱 / 精力 / 已运行 四行。
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(8)
        head_row = QHBoxLayout()
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.setSpacing(6)
        head_row.addWidget(self._label(spec.get("kicker", "当前进度"), "kicker"))
        head_row.addWidget(self._bind(
            self._label("", "heroText"),
            spec.get("title", "第 {week} 周 {day}"), spec.get("fallback")))
        head_row.addStretch(1)
        left.addLayout(head_row)

        line = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(6)
        line.addWidget(self._label("流派", "statKey"))
        line.addWidget(self._bind(self._label("", "statValue"), "{style}"))
        line.addSpacing(28)
        line.addWidget(self._label("零用钱", "statKey"))
        line.addWidget(self._bind(self._label("", "statValue"), "{coin}"))
        line.addStretch(1)
        left.addLayout(line)

        sta = QHBoxLayout()
        sta.setContentsMargins(0, 0, 0, 0)
        sta.setSpacing(8)
        sta.addWidget(self._label("精力", "statKey"))
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(0)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setFixedWidth(96)
        self._stat_bars["stamina_pct"] = bar
        sta.addWidget(bar)
        sta.addWidget(self._bind(self._label("", "statValue"), "{stamina}"))
        sta.addWidget(self._bind(self._label("", "statSuffix"), "/{stamina_max}"), 0,
                       Qt.AlignmentFlag.AlignBottom)
        sta.addStretch(1)
        left.addLayout(sta)

        run = QHBoxLayout()
        run.setContentsMargins(0, 0, 0, 0)
        run.setSpacing(10)
        run.addWidget(self._label("已运行", "statKey"))
        run.addWidget(self._bind(self._label("", "statValue"), "{uptime}"))
        run.addStretch(1)
        left.addLayout(run)
        left.addStretch(1)

        left_box = QWidget()
        left_box.setLayout(left)
        left_box.setMinimumWidth(int(spec.get("left_min_width", 240)))

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(20)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(self._label(spec.get("score_label", "分数预测"), "kicker"))
        self._score_value = self._label("", "scoreValue")
        head.addWidget(self._score_value)
        head.addSpacing(16)
        for key, text in (("color", "彩"), ("gold", "金"), ("white", "白")):
            head.addWidget(self._label(text, "skillTag"))
            value = self._label("", "skillValue")
            head.addWidget(value)
            self._skill_labels[key] = value
            head.addSpacing(4)
        self._skill_gain = self._label("", "skillGain")
        head.addWidget(self._skill_gain)
        head.addStretch(1)
        right.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(22)
        grid.setVerticalSpacing(20)
        for idx, name in enumerate(spec.get("attrs") or ATTR_PANEL_ORDER):
            cell = QHBoxLayout()
            cell.setContentsMargins(0, 0, 0, 0)
            cell.setSpacing(6)
            attr_icon = self._attr_icon(name)
            if attr_icon is not None:
                cell.addWidget(attr_icon, 0, Qt.AlignmentFlag.AlignVCenter)
            cell.addWidget(self._label(name, "attrName"))
            cell.addStretch(1)
            value = self._label("", "attrValue")
            cell.addWidget(value)
            self._attr_labels[name] = value
            holder = QWidget()
            holder.setLayout(cell)
            grid.addWidget(holder, idx % 3, idx // 3)
        right.addLayout(grid)
        right.addStretch(1)

        right_box = QWidget()
        right_box.setLayout(right)
        # 旧页是 setFixedWidth(232)：qfluentwidgets 字号小，正好塞得下；
        # kit 的字宽一点，固定宽度会把 4 位属性值/分数截断。
        # 用最小宽度 + 让布局按内容撑开，不改 layout JSON 里的 right_width。
        right_box.setMinimumWidth(int(spec.get("right_width", 232)))

        lay.addWidget(left_box, 1)
        lay.addWidget(right_box)
        self._target.addWidget(card)

    def _build_captain(self, spec: dict):
        card = self._card(spec.get("height", 54))
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(10)

        # 2026-12-30：去掉「流派」「指定队长」文字标签，两个下拉框保留。
        # 两个值都由程序从画面读出来写回（选择队友页 / 点日历），也可手改：
        # 改流派立即生效（清掉不属于新流派的队长）。
        if self.style_options:
            style_combo = ComboBox()
            style_combo.setMinimumWidth(int(spec.get("style_width", 104)))
            for option in self.style_options:
                style_combo.addItem(option, option)
            style_combo.setPlaceholderText("── 未选择 ──")
            style_combo.setCurrentIndex(-1)
            style_combo.setToolTip(
                "训练逻辑按哪个流派跑（程序从画面读回；可手改，立即生效）")
            self._style_combo = style_combo
            lay.addWidget(style_combo)

        combo = ComboBox()
        combo.setMinimumWidth(int(spec.get("combo_width", 220)))
        combo.setPlaceholderText("── 未选择 ──")
        combo.setToolTip("队长（程序从画面读回；只列当前流派的角色）")
        combo.setEnabled(False)
        self._captain_combo = combo
        lay.addWidget(combo)

        if spec.get("show_auto_training", True):
            self._train_text = (spec.get("start_text", "开始"),
                                spec.get("pause_text", "暂停"))
            self._btn_train = self._make_primary(
                self._train_text[0], self._slot_train, icon_name="play")
            self._btn_train.setToolTip(
                "自动训练脚本开关：开始 / 暂停（没接上游戏时按【开始】会自动接入，"
                "接入进度显示在第一栏【启动】按钮上）")
            lay.addWidget(self._btn_train)

            if spec.get("show_stop", True):
                self._btn_stop = self._make_icon_button(
                    "stop", self._slot_stop,
                    size=int(spec.get("stop_size", 30)),
                    tooltip="停止自动训练（＝任务卡的【停止】：停脚本，不断开游戏）")
                self._btn_stop.setVisible(False)
                self._stop_visible = False
                lay.addWidget(self._btn_stop)

        if spec.get("show_score_stop", True):
            self._check_score_stop = QCheckBox("连续刷至")
            self._check_score_stop.setToolTip(
                "勾上后反复练到一局结束的「训练评分」≥ 目标分才停"
                "（取消勾选 = 跑完一局就结束）")
            self._check_score_stop.toggled.connect(self._on_score_stop)
            lay.addWidget(self._check_score_stop)

            self._edit_target = QLineEdit()
            self._edit_target.setPlaceholderText("目标分")
            self._edit_target.setFixedWidth(int(spec.get("target_width", 96)))
            self._edit_target.setClearButtonEnabled(True)
            self._edit_target.setValidator(QIntValidator(0, 99999))
            self._edit_target.setToolTip("训练评分达到这个数就停止（勾选「连续刷至」后生效）")
            self._edit_target.textEdited.connect(self._on_target_typed)
            self._edit_target.editingFinished.connect(self._on_target_edited)
            lay.addWidget(self._edit_target)

        if spec.get("show_stamina_toggle", True):
            self._check_stamina = QCheckBox("允许吃专注药")
            self._check_stamina.setToolTip(
                "勾上：专注低于开一局所需 30 时自动喝饮料（+30/+60，绝不花钻石）；\n"
                "取消勾选：专注不足时点「取消」并停止自动训练，绝不喝药/钻石")
            self._check_stamina.toggled.connect(self._on_stamina_toggle)
            lay.addWidget(self._check_stamina)

        lay.addStretch(1)

        combo.currentIndexChanged.connect(self._on_captain_index)
        if self._style_combo is not None:
            self._style_combo.currentIndexChanged.connect(self._on_style_index)

        self._fill_captain_combo("")
        self._target.addWidget(card)

    def _build_cards(self, spec: dict):
        row = QHBoxLayout()
        row.setSpacing(12)
        for item in spec.get("items", []):
            if item.get("_hidden"):
                continue
            if item.get("id") == "prep":
                row.addWidget(self._build_prep(spec, item), 1)
                continue
            if item.get("id") == "recent":
                row.addWidget(self._build_recent(spec, item), 1)
                continue
            card = self._card(spec.get("height", 126))
            lay = QVBoxLayout(card)
            lay.setContentsMargins(16, 10, 16, 8)
            lay.setSpacing(9)
            if item.get("title"):
                lay.addWidget(self._label(item["title"], "cardTitle"))
            for row_spec in item.get("rows", []):
                row_frame, row_lay = self._row()
                row_lay.addWidget(self._label(row_spec[0], "rowLeft"))
                row_lay.addStretch(1)
                right = self._label("", "rowRight")
                if len(row_spec) > 1:
                    row_lay.addWidget(self._bind(right, row_spec[1]))
                else:
                    row_lay.addWidget(right)
                lay.addWidget(row_frame)
            for ctrl in item.get("controls", []):
                row_frame, row_lay = self._row()
                row_lay.addWidget(self._label(ctrl.get("label", ""), "rowLeft"))
                row_lay.addStretch(1)
                kind = ctrl.get("type")
                if kind == "switch":
                    holder = QHBoxLayout()
                    holder.setSpacing(6)
                    hint = self._label("关", "hintText")
                    switch = Switch()
                    switch.toggled.connect(
                        lambda checked, lb=hint: lb.setText("开" if checked else "关"))
                    if ctrl.get("tooltip"):
                        switch.setToolTip(ctrl["tooltip"])
                    if ctrl.get("action") == "auto_save":
                        self._switch_auto_save = switch
                        switch.toggled.connect(self._slot_auto_save)
                    holder.addWidget(hint)
                    holder.addWidget(switch)
                    row_lay.addLayout(holder)
                elif kind == "button":
                    action = ctrl.get("action") or ""
                    text = ctrl.get("text", "开始")
                    btn = self._make_primary(text, self._handler_for(action), height=28)
                    if ctrl.get("tooltip"):
                        btn.setToolTip(ctrl["tooltip"])
                    if action:
                        self._action_buttons[action] = (btn, text)
                    row_lay.addWidget(btn)
                lay.addWidget(row_frame)
            lay.addStretch(1)
            row.addWidget(card, 1)
        self._target.addLayout(row, 0 if spec.get("height") else 1)

    def _build_prep(self, spec: dict, item: dict):
        card = self._card(spec.get("height", 160))
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 8)
        lay.setSpacing(9)

        head = QHBoxLayout()
        head.addWidget(self._label(item.get("title", "准备与扭蛋"), "cardTitle"))
        head.addStretch(1)
        self._prep_hint = self._label(self._prep_hint_text, "hintText")
        head.addWidget(self._prep_hint)
        lay.addLayout(head)

        # 2026-12-30 用户口径：训练剧本下拉 → 购买球员位置 → 懒鬼模式（放最后）。
        # 下拉自身带 kit 样式 min-height（36），这一行单独给 36 高，其余行仍 32；
        # 卡片内容总高 159 ≤ 160，不裁下拉也不改卡片结构。
        row_frame, row = self._row(36)
        row.addWidget(self._label("训练剧本", "rowLeft"))
        row.addStretch(1)
        combo = ComboBox()
        combo.setMinimumWidth(120)
        for option in season.OPTIONS:
            combo.addItem(option, option)
        combo.setCurrentIndex(combo.findData(season.DEFAULT))
        combo.setToolTip("选择要装载的训练剧本（运行中锁定，停止后可切换）")
        combo.currentIndexChanged.connect(self._on_training_code)
        self._combo_training_code = combo
        row.addWidget(combo)
        lay.addWidget(row_frame)

        # 2026-12-14 用户口径：预配置删除，换成球员位置扭蛋开关
        # （与任务配置卡的「扭蛋购买球员位置」是同一个键）。
        row_frame, row = self._row()
        row.addWidget(self._label("购买球员位置", "rowLeft"))
        row.addStretch(1)
        hint = self._label("关", "hintText")
        switch = Switch()
        switch.setToolTip("关掉后步行街不买「球员位置」，也不为它留 120；"
                          "「笔记继承」不受影响")
        switch.toggled.connect(
            lambda checked, lb=hint: lb.setText("开" if checked else "关"))
        switch.toggled.connect(self._on_player_position)
        self._switch_player_position = switch
        row.addWidget(hint)
        row.addWidget(switch)
        lay.addWidget(row_frame)

        row_frame, row = self._row()
        row.addWidget(self._label("懒鬼模式", "rowLeft"))
        row.addStretch(1)
        hint = self._label("关", "hintText")
        switch = Switch()
        switch.setToolTip("开：选择笔记/器材直接点「自动选择」；"
                          "关：等你手动选（填满确认期后下一步）。"
                          "队友页不自动选择（游戏自动沿用上一把队友）")
        switch.toggled.connect(
            lambda checked, lb=hint: lb.setText("开" if checked else "关"))
        switch.toggled.connect(self._on_lazy_mode)
        self._switch_lazy = switch
        row.addWidget(hint)
        row.addWidget(switch)
        lay.addWidget(row_frame)

        lay.addStretch(1)
        return card

    def _build_recent(self, spec: dict, item: dict):
        """「最近训练」卡：最近几局的最终结果（队长 / 分数 / 结束时间），最新在最上面。"""
        height = int(spec.get("height") or 0)
        card = self._card(height or None)
        if not height:
            # 右列通栏：高度由分栏里左列决定，自身 sizeHint 不参与（否则会比左列高）。
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 14, 12, 10)
        lay.setSpacing(0)

        lay.addWidget(self._label(item.get("title", "最近训练"), "cardTitle"))
        lay.addSpacing(4)

        # 固定卡片高度里放可滚动列表：全局 QSS 已给 QScrollArea/QScrollBar 配了主题。
        # 内容层必须叫 scrollContents：kit QSS 靠这个 id 把它设为透明，
        # 否则滚动区会用自身浅色调色板铺底，和卡片底色对不上。
        inner = QWidget()
        inner.setObjectName("scrollContents")
        inner.setAutoFillBackground(False)
        box = QVBoxLayout(inner)
        box.setContentsMargins(0, 0, 14, 0)
        box.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 滚动条：保留 8px 宽度（内容不跳动），不滚动时淡出到全透明
        scroll.setVerticalScrollBar(FadeScrollBar(scroll))
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        # 滚动条调淡（2026-12-12 用户口径）：8px 半透明灰，别抢卡片内容的注意力
        scroll.setStyleSheet(
            "QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 0; }"
            "QScrollBar::handle:vertical { background: rgba(128, 128, 128, 80);"
            " border-radius: 3px; min-height: 24px; }"
            "QScrollBar::handle:vertical:hover { background: rgba(128, 128, 128, 110); }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }"
        )
        scroll.setWidget(inner)
        lay.addWidget(scroll, 1)
        self._recent_box = box
        self._recent_spec = item
        return card

    def _build_timeline(self, spec: dict):
        card = self._card()
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(0)
        lay.addWidget(self._label(spec.get("title", "最近事件"), "cardTitle"))
        lay.addSpacing(6)
        box = QVBoxLayout()
        box.setSpacing(7)
        lay.addLayout(box)
        lay.addStretch(1)
        self._timeline_box = box
        self._timeline_spec = spec
        self._target.addWidget(card, 1)

    # ---------- 槽 ----------

    def _slot_capture(self):
        self.actions.toggle_capture()

    def _slot_run(self):
        self.actions.toggle_connection()

    def _slot_refresh(self):
        self.actions.refresh_connection()

    def _slot_trial(self):
        self.actions.toggle_trial()

    def _slot_national_cup(self):
        self.actions.toggle_national_cup()

    def _slot_train(self):
        self.actions.toggle_auto_training()

    def _slot_stop(self):
        self.actions.stop_auto_training()

    def _slot_auto_save(self, checked):
        self.actions.set_auto_save(bool(checked))

    def _handler_for(self, action):
        return {"national_cup": self._slot_national_cup,
                "trial": self._slot_trial}.get(action, lambda: None)

    def _on_score_stop(self, checked: bool):
        if self._syncing_extras:
            return
        self.actions.set_score_stop(checked)

    def _on_target_typed(self, _text: str):
        if self._syncing_extras:
            return
        self._target_timer.start()

    def _on_target_edited(self):
        if self._target_timer.isActive():
            self._target_timer.stop()
        if self._syncing_extras or self._edit_target is None:
            return
        text = self._edit_target.text().strip()
        self.actions.set_score_target(int(text) if text.isdigit() else 0)

    def _on_stamina_toggle(self, checked: bool):
        if self._syncing_extras:
            return
        self.actions.set_stamina_allowed(checked)

    def _on_lazy_mode(self, checked: bool):
        if self._syncing_prep:
            return
        self.actions.set_lazy_mode(bool(checked))

    def _on_training_code(self, index: int):
        combo = self._combo_training_code
        if self._syncing_prep or combo is None:
            return
        value = combo.itemData(index)
        if value:
            self.actions.set_training_code(str(value))

    def _on_player_position(self, checked: bool):
        self.actions.set_buy_player_position(bool(checked))

    # ---------- 队长 / 流派 ----------

    def _style_names(self) -> list[str]:
        """当前流派下拉里能选的队长（``captains`` 已按可见流派裁过）。"""
        return list(self.captains.get(self._filled_style or "", []))

    def _fill_captain_combo(self, style: str):
        """按流派重建队长下拉；同一个流派不重复清空（update_data 每秒一次）。"""
        combo = self._captain_combo
        if combo is None:
            return
        style = (style or "").strip()
        if style == self._filled_style:
            return
        names = list(self.captains.get(style, []))
        # 4 带 1：队长可以不属于当前流派，已选队长仍要留在下拉里显示。
        cur = self._last_captain or ""
        if cur and cur not in names:
            names.append(cur)
        self._syncing_captain = True
        try:
            combo.clear()
            if names:
                for name in names:
                    combo.addItem(name, name)
            combo.setCurrentIndex(-1)
            self._filled_style = style
            self._last_valid_index = -1
            self._refresh_captain_enabled()
        finally:
            self._syncing_captain = False

    def _refresh_captain_enabled(self):
        combo = self._captain_combo
        if combo is None:
            return
        combo.setEnabled(bool(self._style_names()))

    def _index_of(self, name: str) -> int:
        combo = self._captain_combo
        if combo is None or not name:
            return -1
        for i in range(combo.count()):
            if combo.itemData(i) == name:
                return i
        try:
            from src.tasks.ui.labels import name_matches
        except Exception:  # noqa: BLE001
            return -1
        for i in range(combo.count()):
            data = combo.itemData(i)
            if isinstance(data, str) and data != GROUP and name_matches(name, data):
                return i
        return -1

    def _select_index(self, index: int):
        if self._captain_combo is None:
            return
        self._syncing_captain = True
        try:
            self._captain_combo.setCurrentIndex(index if index >= 0 else -1)
        finally:
            self._syncing_captain = False

    def _combo_name(self) -> str:
        combo = self._captain_combo
        if combo is None:
            return ""
        data = combo.itemData(combo.currentIndex())
        return str(data) if isinstance(data, str) and data != GROUP else ""

    def _on_captain_index(self, index: int):
        combo = self._captain_combo
        if self._syncing_captain or combo is None:
            return
        data = combo.itemData(index)
        if data == GROUP:
            self._select_index(self._last_valid_index)
            return
        if data:
            self._last_captain = str(data)
            self._last_valid_index = index
            self.actions.set_captain(str(data))

    def _on_style_index(self, index: int):
        combo = self._style_combo
        if self._syncing_style or combo is None:
            return
        data = combo.itemData(index)
        if not data:
            return
        self._last_valid_style_index = index
        old = self._last_captain or self._combo_name()
        self.actions.set_style(str(data))
        # 2026-12-30：流派与队长解耦（4 带 1），改流派不清队长；旧队长不在新流派
        # 列表里也保留在下拉中显示（_fill_captain_combo 会把它补回去）。
        self._fill_captain_combo(str(data))
        if old:
            idx = self._index_of(old)
            if idx >= 0:
                self._last_valid_index = idx
                self._select_index(idx)

    def _select_style_index(self, index: int):
        combo = self._style_combo
        if combo is None:
            return
        self._syncing_style = True
        try:
            combo.setCurrentIndex(index if index >= 0 else -1)
        finally:
            self._syncing_style = False

    def _sync_style(self, choice: str):
        combo = self._style_combo
        if combo is None:
            return
        if combo.view().isVisible():
            return
        index = combo.findData(choice) if choice else -1
        if index >= 0:
            self._last_valid_style_index = index
        if combo.currentIndex() != index:
            self._select_style_index(index)
        style = str(combo.itemData(index)) if index >= 0 else ""
        if style != self._filled_style:
            self._fill_captain_combo(style)

    def _sync_captain(self, name: str):
        combo = self._captain_combo
        if combo is None:
            return
        if combo.view().isVisible():
            return
        # 4 带 1：队长可能不属于当前流派（列表里没有）——把配置里的队长补进下拉，
        # 否则从画面读回并写回的队长显示不出来。
        if name and self._index_of(name) < 0:
            self._syncing_captain = True
            try:
                combo.addItem(name, name)
            finally:
                self._syncing_captain = False
        valid = bool(name) and self._index_of(name) >= 0
        shown = name if valid else ""
        self._syncing_captain = True
        try:
            index = self._index_of(shown)
            if index >= 0:
                self._last_captain = shown
                self._last_valid_index = index
                if combo.currentIndex() != index:
                    combo.setCurrentIndex(index)
            else:
                self._last_captain = ""
                if combo.currentIndex() != -1:
                    combo.setCurrentIndex(-1)
            self._refresh_captain_enabled()
        finally:
            self._syncing_captain = False

    # ---------- 刷新 ----------

    def update_data(self, data: dict):
        for label, template, fallback in self._bindings:
            text, complete = _render(template, data)
            label.setText(text if complete or fallback is None else fallback)

        for key, bar in self._stat_bars.items():
            raw = data.get(key)
            try:
                bar.setValue(max(0, min(100, int(round(float(raw))))))
            except (TypeError, ValueError):
                bar.setValue(0)

        state = data.get("state", "idle")
        if self._dot is not None:
            self._dot.setStyleSheet(f"color:{STATE_COLOR.get(state, STATE_COLOR['idle'])};")

        if self._timeline_box is not None:
            self._fill_timeline(data.get("timeline") or [])

        if self._recent_box is not None:
            self._fill_recent(data.get("recent") or [])

        self._sync_style(data.get("style_choice") or "")
        self._sync_captain(data.get("captain") or "")
        self._sync_run_button(data)
        self._sync_switches(data)
        self._sync_action_buttons(data)
        self._sync_score(data)
        self._sync_prep(data)

    def _sync_prep(self, data: dict):
        if self._switch_lazy is not None:
            value = bool(data.get("lazy_mode"))
            if self._switch_lazy.isChecked() != value:
                self._syncing_prep = True
                try:
                    self._switch_lazy.setChecked(value)
                finally:
                    self._syncing_prep = False
        if self._combo_training_code is not None:
            value = data.get("training_code") or season.DEFAULT
            index = self._combo_training_code.findData(value)
            self._syncing_prep = True
            try:
                if (index >= 0
                        and self._combo_training_code.currentIndex() != index):
                    self._combo_training_code.setCurrentIndex(index)
            finally:
                self._syncing_prep = False
            locked = bool(data.get("training_locked"))
            self._combo_training_code.setEnabled(not locked)
            self._combo_training_code.setToolTip(
                "运行中锁定，停止后可切换" if locked else "选择要装载的训练剧本")
        if self._prep_hint is not None:
            page = data.get("prep_wait") or ""
            hint = data.get("prep_hint") or ""
            if page:
                text = f"等待用户：{page}"
                if hint:
                    text = f"{text} · {hint}"
                self._prep_hint.setText(text)
                self._prep_hint.setStyleSheet("color:#f0a44a;")
            else:
                self._prep_hint.setText(self._prep_hint_text)
                self._prep_hint.setStyleSheet("")

    def _sync_score(self, data: dict):
        if self._score_value is not None:
            score = data.get("score")
            self._score_value.setText(str(score) if score is not None else MISSING)
        attrs = data.get("attrs") or {}
        for name, label in self._attr_labels.items():
            value = attrs.get(name)
            label.setText(str(value) if value is not None else MISSING)
        for key, label in self._skill_labels.items():
            value = data.get(f"skill_{key}")
            label.setText(str(value) if value is not None else MISSING)
        if self._skill_gain is not None:
            gained = int(data.get("skill_gained") or 0)
            self._skill_gain.setText(f"本局 +{gained}" if gained else "")
            self._skill_gain.setToolTip(
                f"本局三选一拿到的技能数；上一次：{data.get('skill_last') or '—'}")

    def _sync_run_button(self, data: dict):
        if self._btn_conn is None:
            return
        if data.get("paused"):
            state, text, icon_name = "idle", self._conn_text[0], "play"
        else:
            state, text, icon_name = "running", self._conn_text[1], "pause"
        if self._btn_conn.text() != text:
            self._btn_conn.setText(text)
        if self._conn_state != state:
            self._btn_conn.set_icon(icon_name)
            self._conn_state = state

    def _sync_switches(self, data: dict):
        if self._btn_train is not None and "training_active" in data:
            if data.get("training_paused"):
                state, text, icon_name = "paused", self._train_text[0], "play"
            elif data.get("training_active"):
                state, text, icon_name = "running", self._train_text[1], "pause"
            else:
                state, text, icon_name = "idle", self._train_text[0], "play"
            if self._btn_train.text() != text:
                self._btn_train.setText(text)
            if self._train_state != state:
                self._btn_train.set_icon(icon_name)
                self._train_state = state
            self._sync_stop_button(data)
        for key, switch in (("auto_save", self._switch_auto_save),
                            ("buy_player_position", self._switch_player_position)):
            if switch is None or key not in data:
                continue
            value = bool(data.get(key))
            if switch.isChecked() != value:
                switch.blockSignals(True)
                switch.setChecked(value)
                switch.blockSignals(False)
        self._sync_extras(data)

    def _sync_stop_button(self, data: dict):
        if self._btn_stop is None:
            return
        if "training_enabled" in data:
            visible = bool(data.get("training_enabled"))
        else:
            visible = bool(data.get("training_active") or data.get("training_paused"))
        if self._stop_visible != visible:
            self._btn_stop.setVisible(visible)
            self._stop_visible = visible

    def _sync_action_buttons(self, data: dict):
        for action, (btn, text) in self._action_buttons.items():
            key = f"{action}_active"
            if key not in data:
                continue
            active = bool(data.get(key))
            want = "停止" if active else text
            if btn.text() != want:
                btn.setText(want)
            if self._action_active.get(action) != active:
                btn.set_icon("stop" if active else "play")
                self._action_active[action] = active

    def _sync_extras(self, data: dict):
        if self._syncing_extras:
            return
        self._syncing_extras = True
        try:
            if self._check_score_stop is not None and "score_stop" in data:
                checked = bool(data.get("score_stop"))
                if self._check_score_stop.isChecked() != checked:
                    self._check_score_stop.setChecked(checked)
            if (self._edit_target is not None and "score_target" in data
                    and not self._edit_target.hasFocus()):
                text = str(data.get("score_target") or "")
                if self._edit_target.text() != text:
                    self._edit_target.setText(text)
            if self._check_stamina is not None and "stamina_allowed" in data:
                allowed = bool(data.get("stamina_allowed"))
                if self._check_stamina.isChecked() != allowed:
                    self._check_stamina.setChecked(allowed)
        finally:
            self._syncing_extras = False

    def _fill_timeline(self, events: list):
        box = self._timeline_box
        while box.count():
            item = box.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        limit = int(self._timeline_spec.get("max_rows", 9))
        for ev in events[:limit]:
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(12)
            time_lb = self._label(str(ev.get("time", "")), "tlTime")
            time_lb.setFixedWidth(int(self._timeline_spec.get("time_width", 62)))
            lay.addWidget(time_lb)
            ev_lb = self._label(str(ev.get("event", "")), "tlEvent")
            ev_lb.setFixedWidth(int(self._timeline_spec.get("event_width", 80)))
            lay.addWidget(ev_lb)
            lay.addWidget(self._label(str(ev.get("detail", "")), "tlDetail"), 1)
            lay.addWidget(self._label(str(ev.get("result", "")), "tlResult"))
            box.addWidget(row)

    def _fill_recent(self, rows: list):
        # 每拍都重建会把用户的滚动位置顶回顶部，只在数据变了才重画
        signature = [(r.get("captain"), r.get("score"), r.get("at")) for r in rows]
        if signature == self._recent_seen:
            return
        self._recent_seen = signature
        box = self._recent_box
        while box.count():
            item = box.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        if not rows:
            box.addWidget(self._label("暂无训练结果", "hintText"))
            box.addStretch(1)
            return
        limit = int(self._recent_spec.get("max_rows", 20))
        name_w = int(self._recent_spec.get("name_width", 64))
        score_w = int(self._recent_spec.get("score_width", 66))
        for rec in rows[:limit]:
            row, lay = self._row()
            name = self._label(str(rec.get("captain") or "—"), "rowLeft")
            name.setFixedWidth(name_w)
            name.setToolTip(str(rec.get("captain") or ""))
            lay.addWidget(name)
            score = rec.get("score")
            value = self._label(
                f"{score} 分" if score is not None else MISSING, "rowRight")
            value.setFixedWidth(score_w)
            value.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(value)
            lay.addStretch(1)
            at = str(rec.get("at") or "")
            stamp = self._label(at[5:16] if len(at) >= 16 else at, "hintText")
            stamp.setFixedWidth(int(self._recent_spec.get("time_width", 80)))
            stamp.setAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(stamp)
            box.addWidget(row)
        box.addStretch(1)
