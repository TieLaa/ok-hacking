"""监控页基类：取数据 + 定时刷新 + 热重载 + 按钮回调。

职责边界：
- 本文件不画界面：渲染层见 `monitor_kit_view.py`（`MonitorKitTab` 装配）；
- 布局来自 configs/monitor_layout.json，运行时监听 mtime，改完存盘即生效；
- 不启动/不干扰任务逻辑，只在用户点按钮时调用框架已有的 executor 接口。
"""

from __future__ import annotations

import copy
import json
import os
import re
import time

from PySide6.QtCore import QTimer

from ok import Logger, og
from ok.core.events import communicate
from ok.ui.qt.widget.CustomTab import CustomTab
from ok.util.file import get_relative_path

from src.tasks.training import prep, results, season
from src.tasks.training.strategy import styles

logger = Logger.get_logger(__name__)

LAYOUT_PATH = "configs/monitor_layout.json"
# 启动后自动切到「监控」页（想回到「截图方式」页就改成 False）
START_ON_MONITOR = True
START_RETRY_MS = 100
START_RETRY_MAX = 100  # 最多等 10 秒，主窗口还没显示就不抢了
# 技能品质权重（docs/score-model/README.md：彩 75 / 金 50 / 白 25）
SKILL_WEIGHTS = {"color": 75, "gold": 50, "white": 25}
SKILL_KEYS = {"color": "技能-彩色", "gold": "技能-金色", "white": "技能-白色"}
# 六维必须**齐 6 项**才算「分数预测」（和 training/parsers.ATTR_KEYS 一致）。
# 面板被说明气泡挡住 / 这一帧漏读一项时，拿 4~5 项求和会给出偏低的分，
# 用户看到的就是「分数自己乱跳」——宁可不显示，也不显示错的。
ATTR_KEYS = 6

# ---------- 渲染层共用的常量和工具（kit 版从本文件导入） ----------
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
MISSING = "—"
GROUP = "__group__"
ATTR_ICON_DIR = os.path.join("assets", "ui", "attrs")
# 和游戏底部属性面板一致：三行两列，顺序不能改。
# 注意：这是**显示布局**，不是训练科目按钮的读字顺序（labels.TRAINING_SUBJECTS）。
# 两套顺序不同，别合并 —— 合并会让监控页的格子错位。
ATTR_PANEL_ORDER = ("投射", "弹跳", "运控", "体能", "防守", "意识")


class MonitorActions:
    """页面按钮 + 布局编辑的回调容器。MonitorTab 会把自己的方法挂进来。"""

    def refresh_connection(self):
        pass

    def open_logs(self):
        pass

    def set_captain(self, name, memory=""):
        pass

    def set_style(self, name):
        """流派下拉：训练流 / 商店流 / 扭蛋流 / 小游戏流（立即生效）。"""
        pass

    def toggle_capture(self):
        pass

    def toggle_connection(self):
        pass

    def set_skill(self, key, value):
        pass

    def toggle_trial(self):
        """赛事卡【满星通关】：未启动 → 开始连刷；已启动 → 停止。"""
        pass

    def set_auto_save(self, enabled):
        """赛事卡「自动存图」开关：训练倍率破纪录时是否存图（落盘配置）。"""
        pass

    def toggle_national_cup(self):
        """赛事卡【全国大赛】：未启动 → 开始；已启动 → 停止。"""
        pass

    def set_score_stop(self, enabled):
        """「刷到目标分」勾选框：开着就同一队长反复练到目标分。"""
        pass

    def set_score_target(self, target):
        """「目标分」输入框：达标判据 = 一局结束的训练评分 ≥ 目标。"""
        pass

    def set_stamina_allowed(self, allowed):
        """「允许吃专注药」勾选框：关掉后专注不够就休息，绝不喝饮料/钻石。"""
        pass

    def set_lazy_mode(self, enabled):
        """准备页「懒鬼模式」开关：开 = 笔记/器材自动选择，关 = 等用户手动选。"""
        pass

    def set_training_code(self, value):
        """「训练剧本」下拉：雪原越冬 / 东部大师（运行中锁定）。"""
        pass

    def set_buy_player_position(self, enabled):
        """「购买球员位置」开关：关掉后步行街不买球员位置（落盘配置）。"""
        pass

    def toggle_auto_training(self):
        """第二栏的【开始/继续/暂停】：与框架任务卡同源（start/pause/unpause）。"""
        pass

    def stop_auto_training(self):
        """第二栏的【■ 停止】：与框架任务卡同源（`TaskCard.stop_clicked`）。"""
        pass


def _render(template: str, data: dict) -> tuple[str, bool]:
    """把 `{key}` 换成值；返回 (文本, 是否全部有值)。"""
    if not template:
        return "", True
    complete = True

    def sub(m):
        nonlocal complete
        value = data.get(m.group(1))
        if value in (None, ""):
            complete = False
            return MISSING
        return str(value)

    return PLACEHOLDER.sub(sub, template), complete


DEFAULT_LAYOUT = {
    "version": 12,
    "sections": [
        {"type": "captain", "height": 54,
         "show_auto_training": True,
         "start_text": "开始", "pause_text": "暂停"},
        # 左右分栏（2026-12-12 用户口径）：左列放准备页/赛事按钮 + 当前进度，
        # 右列整列放最近训练，D 的上下边自然跟左列对齐。
        {"type": "split", "ratio": [2, 1],
         "left": [
             {"type": "cards", "height": 160, "items": [
                 {"id": "prep", "title": "准备与扭蛋"},
                 {"id": "race", "title": "增强功能", "controls": [
                     {"type": "switch", "label": "自动存图", "action": "auto_save",
                      "tooltip": "训练倍率破纪录（>500% 且超过上一次纪录）时，"
                                 "自动把当时的画面存到 newrecord/，并追加一条纪录。"
                                 "关闭后只记数字、不存截图。默认开。"},
                     {"type": "button", "label": "全国大赛", "action": "national_cup",
                      "text": "开始",
                      "tooltip": "自动进全国大赛连续挑战：能跳过就跳过，跳不了进比赛快进，"
                                 "挑战券用完自动停。"},
                     {"type": "button", "label": "满星通关", "action": "trial",
                      "text": "开始",
                      "tooltip": "活动关卡连刷：先手动进一关再点开始，满星回到活动地图页自动停；"
                                 "已经在地图页时点开始会立即停止（不替你选关）。"},
                 ]},
             ]},
             {"type": "hero", "height": 184,
              "kicker": "当前进度",
              "title": "第 {week} 周 {day}",
              "fallback": "等待开始",
              "left_min_width": 240, "right_width": 232},
         ],
         "right": [
             {"type": "cards", "items": [
                 {"id": "recent", "title": "最近训练", "max_rows": 20,
                  "name_width": 96, "score_width": 66, "time_width": 80},
             ]},
         ]},
        {"type": "timeline", "title": "最近事件", "max_rows": 9,
         "time_width": 62, "event_width": 80},
    ],
}


class _Actions(MonitorActions):
    def __init__(self, tab: "MonitorTab"):
        self.tab = tab

    def refresh_connection(self):
        self.tab.refresh()

    def open_logs(self):
        self.tab.open_logs()

    def set_captain(self, name, memory=""):
        self.tab.set_captain(name, memory)

    def set_style(self, name):
        self.tab.set_style(name)

    def toggle_capture(self):
        self.tab.toggle_capture()

    def toggle_connection(self):
        self.tab.toggle_connection()

    def set_skill(self, key, value):
        self.tab.set_skill(key, value)

    def toggle_trial(self):
        self.tab.toggle_trial()

    def set_auto_save(self, enabled):
        self.tab.set_auto_save(enabled)

    def toggle_national_cup(self):
        self.tab.toggle_national_cup()

    def set_score_stop(self, enabled):
        self.tab.set_score_stop(enabled)

    def set_score_target(self, target):
        self.tab.set_score_target(target)

    def set_stamina_allowed(self, allowed):
        self.tab.set_stamina_allowed(allowed)

    def set_lazy_mode(self, enabled):
        self.tab.set_lazy_mode(enabled)

    def set_training_code(self, value):
        self.tab.set_training_code(value)

    def set_buy_player_position(self, enabled):
        self.tab.set_buy_player_position(enabled)

    def toggle_auto_training(self):
        self.tab.toggle_auto_training()

    def stop_auto_training(self):
        self.tab.stop_auto_training()


def _layout_card_sections(data):
    """布局里所有 cards section：顶层 cards + split 的左右列。"""
    out = []
    for section in data.get("sections") or []:
        if section.get("type") == "cards":
            out.append(section)
        elif section.get("type") == "split":
            for key in ("left", "right"):
                for sub in section.get(key) or []:
                    if sub.get("type") == "cards":
                        out.append(sub)
    return out


class MonitorTab(CustomTab):
    """监控页基类：取数据 + 动作 + 布局迁移；界面由 `MonitorKitTab` 装配。"""

    @property
    def name(self):
        return "监控"

    @property
    def add_after_default_tabs(self):
        # False = 插在「截图方式」之后、任务/触发之前；启动时还会自动切过来（见 _select_on_startup）。
        return False

    def __init__(self):
        super().__init__()
        self.icon = "monitor"
        self.setObjectName("MonitorTabView")
        self._layout_data = self._load_layout()
        self._layout_mtime = self._mtime(self._layout_path())
        self._view = None
        # 监控页「最后一次读到的值」缓存（只用于展示，见 `_sticky`）：
        # 某一拍 OCR 没抓到 → 保持上一拍，不闪成「—」。
        self._last_seen: dict = {}
        # 新开局引导弹窗（懒创建；见 guide_dialog.py）
        self._guide_dialog = None
        self._guide_stage = None
        self._guide_seen_active = False
        self._guide_seen_progress = False
        self._guide_handover = False

        self._build_view()
        self._apply_style()
        self._bind_theme()

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

        self._started_selected = False
        if START_ON_MONITOR:
            QTimer.singleShot(0, self._select_on_startup)

    # ---------- 启动默认页 ----------

    def _select_on_startup(self, tries: int = 0):
        """启动后把左侧导航切到「监控」页。

        构造期间主窗口还没赋给 og.main_window、也还没显示，所以轮询等到
        showEvent 之后（win.shown）再切，避免和导航栏的初始化抢。
        """
        if self._started_selected:
            return
        win = getattr(og, "main_window", None)
        if win is None or not getattr(win, "shown", False):
            if tries < START_RETRY_MAX:
                QTimer.singleShot(START_RETRY_MS, lambda: self._select_on_startup(tries + 1))
            return
        self._started_selected = True
        try:
            # 3.0 的 MainWindow 方法是 snake_case；旧版叫 switchTo，升级后调用一直
            # 抛 AttributeError 被这里吞掉，启动页实际停在框架默认的「任务」页。
            win.switch_to(self)
            logger.info("启动默认页：监控")
        except Exception as e:  # noqa: BLE001
            logger.error(f"切换到监控页失败: {e}")

    # ---------- 布局文件 ----------

    @staticmethod
    def _layout_path() -> str:
        return get_relative_path(LAYOUT_PATH)

    @staticmethod
    def _mtime(path: str) -> float:
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0

    def _load_layout(self) -> dict:
        path = self._layout_path()
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            self._write_layout(path, DEFAULT_LAYOUT)
            return DEFAULT_LAYOUT
        except Exception as e:  # noqa: BLE001
            logger.error(f"monitor_layout.json 解析失败，用内置默认布局: {e}")
            return DEFAULT_LAYOUT
        data, changed = self._migrate_layout(data)
        if changed:
            self._write_layout(path, data)
            logger.info(f"监控页布局已迁移到 v{data.get('version')}")
        return data

    @staticmethod
    def _migrate_layout(data):
        """把旧布局升到 `DEFAULT_LAYOUT` 的当前版本；返回 (布局, 是否改过)。

        v1 → v2：风险卡换成准备页模式（最左），hero 移到 cards 下面。
        v2 → v3：cards 换成当前默认（「商店」卡已被赛事卡取代），队长栏去掉
                 已经不渲染的 `show_quick_match`。
        v3 → v4：删掉「连接」第一栏 —— 3.0 的顶栏 run bar 已经有状态点、
                 游戏名/分辨率、执行器启动/暂停，页内再放一张卡完全重复
                 （2026-12-08 用户口径）。
        v4 → v5：时间线标题「最近动作」改名「最近事件」（比赛信息不再写入）。
        v5 → v6：「今日计划」卡换成「最近训练」（最近几局的最终结果，最新在上）。
        v6 → v7：改成左右分栏 —— 左列放准备页/赛事按钮 + 当前进度，
                 右列整列放最近训练；hero 高度 204 → 184（四行排版）。
        v7 → v8：赛事卡补「增强功能」标题（旧布局已到 v7，不会自动拿到新默认值）。
        v8 → v9：准备页模式删「预配置」，卡片改名「准备与扭蛋」
                 （v12 又删掉模式单选，换成懒鬼开关 + 训练代码下拉）。
        v9 → v10：赛事卡【试炼赛】按钮改名【满星通关】。
        其它 section 和手工加的卡片项保留；用户对默认卡片自身的改动会被覆盖。
        """
        if not isinstance(data, dict):
            return data, False

        def _default_items():
            items = []
            for s in DEFAULT_LAYOUT["sections"]:
                if s.get("type") == "cards":
                    items.extend(s.get("items") or [])
                elif s.get("type") == "split":
                    for key in ("left", "right"):
                        for sub in s.get(key) or []:
                            if sub.get("type") == "cards":
                                items.extend(sub.get("items") or [])
            return items

        try:
            version = int(data.get("version", 1))
        except (TypeError, ValueError):
            version = 1
        if version >= DEFAULT_LAYOUT["version"]:
            return data, False
        sections = data.get("sections") or []
        cards = next((s for s in sections if s.get("type") == "cards"), None)
        if version < 2 and cards is not None:
            hero = next((s for s in sections if s.get("type") == "hero"), None)
            new_items = [{"id": "prep", "title": "准备与扭蛋"}]
            for item in cards.get("items") or []:
                if item.get("id") in ("prep", "risk"):
                    continue
                new_items.append(item)
            cards["items"] = new_items
            cards["height"] = max(int(cards.get("height", 126)), 160)
            if hero is not None:
                sections = [s for s in sections if s is not hero]
                idx = next(i for i, s in enumerate(sections) if s is cards)
                sections.insert(idx + 1, hero)
            data["sections"] = sections
        if version < 3 and cards is not None:
            default_items = _default_items()
            replaced = {item["id"] for item in default_items} | {"shop", "risk"}
            extra = [i for i in cards.get("items") or [] if i.get("id") not in replaced]
            cards["items"] = copy.deepcopy(default_items) + extra
        captain = next((s for s in sections if s.get("type") == "captain"), None)
        if version < 3 and captain is not None:
            captain.pop("show_quick_match", None)
        if version < 4:
            sections = [s for s in sections if s.get("type") != "connection"]
            # kit 版 hero 不用拖动分隔条，right_ratio 已废弃（2026-12-08）
            for s in sections:
                if s.get("type") == "hero":
                    s.pop("right_ratio", None)
            data["sections"] = sections
        if version < 5:
            for s in data.get("sections") or []:
                if s.get("type") == "timeline" and s.get("title") == "最近动作":
                    s["title"] = "最近事件"
        if version < 6 and cards is not None:
            recent_card = next(i for i in _default_items() if i.get("id") == "recent")
            items = [copy.deepcopy(recent_card) if i.get("id") == "today" else i
                     for i in cards.get("items") or []]
            if not any(i.get("id") == "recent" for i in items):
                items.insert(1 if items else 0, copy.deepcopy(recent_card))
            cards["items"] = items
        if version < 7:
            recent_card = next(i for i in _default_items() if i.get("id") == "recent")
            top_cards = next((s for s in data.get("sections") or []
                              if s.get("type") == "cards"), None)
            if top_cards is not None:
                hero = next((s for s in data.get("sections") or []
                             if s.get("type") == "hero"), None)
                items = top_cards.get("items") or []
                right_items = [i for i in items if i.get("id") == "recent"]
                left_items = [i for i in items if i.get("id") != "recent"]
                if not right_items:
                    right_items = [copy.deepcopy(recent_card)]
                split = {
                    "type": "split",
                    "ratio": [2, 1],
                    "left": [{"type": "cards",
                              "height": int(top_cards.get("height") or 160),
                              "items": left_items}],
                    "right": [{"type": "cards", "items": right_items}],
                }
                if hero is not None:
                    hero["height"] = min(int(hero.get("height") or 184), 184)
                    hero.pop("stats", None)
                    split["left"].append(hero)
                new_sections = []
                for s in data.get("sections") or []:
                    if s is top_cards:
                        new_sections.append(split)
                    elif s is hero:
                        continue
                    else:
                        new_sections.append(s)
                data["sections"] = new_sections
        if version < 8:
            # v7 已经把 cards 收进 split；这里把旧布局的赛事卡补上新默认标题
            for section in _layout_card_sections(data):
                for item in section.get("items") or []:
                    if item.get("id") == "race" and not item.get("title"):
                        item["title"] = "增强功能"
        if version < 9:
            # v8 → v9：准备页模式删「预配置」，卡片改名「准备与扭蛋」。
            for section in _layout_card_sections(data):
                for item in section.get("items") or []:
                    if item.get("id") == "prep":
                        item["title"] = "准备与扭蛋"
        if version < 10:
            # v9 → v10：赛事卡【试炼赛】按钮改名【满星通关】。
            for section in _layout_card_sections(data):
                for item in section.get("items") or []:
                    for ctrl in item.get("controls") or []:
                        if ctrl.get("action") == "trial":
                            ctrl["label"] = "满星通关"
        if version < 11:
            # v10 → v11：第一栏去掉「指定流派 / 指定队长」文字标签（2026-12-30），
            # label / hint 不再渲染，老布局里残留的键一并清掉。
            for s in data.get("sections") or []:
                if s.get("type") == "captain":
                    s.pop("label", None)
                    s.pop("hint", None)
        if version < 12:
            # v11 → v12：准备页模式单选删除（懒鬼开关 + 训练代码下拉内置），
            # 老布局 prep 项里的 options 键不再使用。
            for section in _layout_card_sections(data):
                for item in section.get("items") or []:
                    if item.get("id") == "prep":
                        item.pop("options", None)
        data["version"] = DEFAULT_LAYOUT["version"]
        return data, True

    @staticmethod
    def _write_layout(path: str, data: dict):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            logger.info(f"已写入监控页布局 {path}")
        except Exception as e:  # noqa: BLE001
            logger.error(f"写监控页布局失败 {path}: {e}")

    def _build_view(self):
        """界面由渲染层子类实现（见 `MonitorKitTab`）。"""
        raise NotImplementedError("MonitorTab 是数据/动作基类，界面见 MonitorKitTab")

    def _apply_style(self):
        """渲染层子类按需实现；kit 版用框架主题，不需要 QSS。"""

    def _bind_theme(self):
        """渲染层子类按需实现；kit 版跟随框架主题。"""

    # ---------- 刷新 ----------

    def _tick(self):
        if self._layout_path_changed():
            self._layout_data = self._load_layout()
            self._layout_mtime = self._mtime(self._layout_path())
            self._build_view()
            logger.info("检测到布局文件变更，已重建监控页")
        self._update_data()

    def _layout_path_changed(self) -> bool:
        return self._mtime(self._layout_path()) != self._layout_mtime

    def _update_data(self):
        data = self._collect()
        if getattr(self, "_view", None) is not None:
            self._view.update_data(data)
        self._sync_guide(data)

    # ---------- 数据 ----------

    def _task(self):
        try:
            from src.tasks.TrainingTask import TrainingTask
            return self.executor.get_task_by_class(TrainingTask) if self.executor else None
        except Exception:  # noqa: BLE001
            return None

    def _sticky(self, key, value):
        """取「最后一次读到的值」：这一拍为 None 就返回上一拍的值。

        为什么需要（2026-11-09 用户反馈）：监控页第三栏左半边（精力 / 零用钱 /
        六维 / 分数）每隔几拍就闪一下「—」。`info` 是任务每拍覆盖写的 UI 通道，
        OCR 漏读一拍、或 `top_bar()` 被局部 texts 调用时就会短暂变 None；
        直接渲染就是「好值 → — → 好值」。

        只用于**展示**：业务判据读的是 `top_bar()` 的返回值，None 语义不变。
        新一局 `info` 会被 `info_clear()` 清空，`_collect` 里同时清掉这个缓存，
        免得新角色开局先显示上一个人的数。
        """
        cache = getattr(self, "_last_seen", None)
        if cache is None:
            cache = self._last_seen = {}
        if value is not None:
            cache[key] = value
            return value
        return cache.get(key)

    def _collect(self) -> dict:
        task = self._task()
        cup_task = self._task_by_name("NationalCupTask")
        trial_task = self._task_by_name("TrialTask")
        info = dict(getattr(task, "info", {}) or {}) if task else {}
        # 新一局/重载：框架 `enable()` 会 info_clear() 把 info 清空 →
        # 上一局的展示缓存一并丢掉，否则新角色会先显示上一个人的数值。
        if not info:
            self._last_seen = {}
        config = dict(getattr(task, "config", {}) or {}) if task else {}
        attrs = self._sticky("attrs", dict(info.get("attrs") or {}) or None) or {}
        week = self._sticky("week", info.get("week"))
        day = self._sticky("day", info.get("day"))
        stamina = self._sticky("stamina", info.get("stamina"))
        stamina_max = self._sticky("stamina_max", info.get("stamina_max"))
        coin = self._sticky("coin", info.get("coin"))
        # 配置里是开局已有的技能数；info["skill_gained"] 是本局三选一拿到的，相加才是当前总数
        gained = info.get("skill_gained") if isinstance(info.get("skill_gained"), dict) else {}
        skills = {k: int(config.get(key, 0) or 0) + int(gained.get(k, 0) or 0)
                  for k, key in SKILL_KEYS.items()}
        # 评分 = 六维总和 + 75×彩 + 50×金 + 25×白（每角色开局恒 1 彩 + 1 白，见 docs/score-model）
        # **六维不齐就不算**（2026-11-04）：面板被挡/OCR 漏一项时，拿 4 项求和会给出
        # 一个偏低的分（用户看到「突然 9k / 1w4」的另一半原因），不如显示「—」。
        total_attr = sum(v for v in attrs.values() if isinstance(v, (int, float)))
        score = None
        if len(attrs) >= ATTR_KEYS and total_attr:
            score = int(round(total_attr)) + sum(
                SKILL_WEIGHTS[k] * v for k, v in skills.items())

        pct = 0
        if isinstance(stamina, (int, float)) and isinstance(stamina_max, (int, float)) and stamina_max:
            pct = round(stamina / stamina_max * 100)

        data = {
            "state": self._state(task),
            # 留 None 而不是「—」，这样 hero 标题能命中 fallback（等待开始）。
            # 这里的 None 已经是 `_sticky` 过滤后的：读不到时沿用上一拍的值。
            "week": week,
            "day": day,
            "stamina": stamina if stamina is not None else MISSING,
            "stamina_max": stamina_max if stamina_max is not None else MISSING,
            "stamina_pct": pct,
            "coin": coin if coin is not None else MISSING,
            # 流派以配置为准（空 = 未选择）；运行期 `_style` 只用于决策。
            "style": self._style_from_config(config),
            "action": info.get("action") or "空闲",
            "uptime": _fmt_uptime(task),
            "task_hint": info.get("task_hint") or "自动训练",
            "match_countdown": info.get("match_countdown") or MISSING,
            "weekend_plan": info.get("weekend_plan") or MISSING,
            "picnic_threshold": config.get("训练流-周末野餐缺口", MISSING),
            "buy_strategy": config.get("商店购买策略", MISSING),
            "shop_today": info.get("shop_today") or "否",
            "fail_rate": info.get("fail_rate") or info.get("当前失败率") or MISSING,
            "captain": (config.get("指定队长") or "").strip(),
            # 下拉框记忆：勾选框没勾时也要把「上次选过谁」回填到下拉，
            # 否则重启后一勾就又退回列表第一个（2026-11-09 用户口径：
            # 队长下拉菜单也要落盘、启动装载）。
            "captain_memory": (config.get("队长下拉选择") or "").strip(),
            # 流派下拉（2026-11-23）：空/未选择都显示占位项。
            "style_choice": (config.get("指定流派") or styles.UNSET_STYLE),
            # 第一栏按钮的**唯一**判据（2026-11-09 改成对齐框架 StartCard）：
            # 执行器是否暂停。A（起始页 F9）就只看这一条。
            "paused": self._executor_paused(),
            # 第二栏按钮的状态：自动训练任务在跑 / 在队列里等
            "training_running": self._running_of(task),
            # 第二栏按钮文案要区分「真在跑」和「只是排上队了」：
            # 只有 running 才算在跑；enabled 但没 running = 还没开始。
            "training_active": self._active_of(task),
            # 任务是否处于框架的 task.pause() 挂起态（enabled=True + paused=True）：
            # 暂停态下第二栏按钮显示【开始】（点击 = unpause 恢复），
            # 对齐框架 TaskCard.update_buttons 的「enabled+paused → Start(Resume)」。
            "training_paused": (bool(getattr(task, "enabled", False))
                                and bool(getattr(task, "paused", False))) if task else False,
            # 任务是否 enabled（判据与框架 TaskCard.update_buttons 一致）：
            # 第二栏【■ 停止】只在 enabled 时出现 —— disabled 时候框架那颗 Stop
            # 也是藏起来的，只剩【开始】。
            "training_enabled": bool(getattr(task, "enabled", False)) if task else False,
            # 赛事卡动作按钮：任务已启动（含排队 / 挂起）→ 按钮显示【停止】
            "national_cup_active": self._task_active(cup_task),
            "trial_active": self._task_active(trial_task),
            "attrs": attrs,
            "score": score,
            "skill_color": skills["color"],
            "skill_gold": skills["gold"],
            "skill_white": skills["white"],
            "skill_gained": (gained.get("color", 0) + gained.get("gold", 0)
                             + gained.get("white", 0)),
            "skill_last": info.get("skill_last") or "",
            # 赛事卡第一行「自动存图」：训练倍率破纪录是否存图（配置键，落盘）
            "auto_save": bool(config.get("自动存图")),
            # 准备与扭蛋卡：球员位置扭蛋是否购买（与任务配置卡同一个键）
            "buy_player_position": bool(config.get("扭蛋购买球员位置")),
            # 第二栏的「刷到目标分 / 目标分」是**配置项**（2026-11-09 用户口径：
            # 落盘、启动装载），不再借 `task._score_stop_on` 这个内存开关。
            # 刷分目标由 `TrainingFlowMixin.target_score()` 从这两个键读。
            "score_stop": bool(config.get("刷到目标分")),
            "score_target": str(config.get("目标分") or ""),
            "stamina_allowed": bool(config.get("自动恢复专注")),
            "lazy_mode": prep.lazy(task),
            "training_code": season.value_of(task),
            "training_locked": self._training_locked(task, self._start_busy()),
            "prep_wait": info.get("prep_wait") or "",
            "prep_hint": info.get("prep_hint") or "",
            # 中途接手（开局不在「选择队友」页）的日历识别是否还在进行：
            # 引导弹窗据此在识别结束后关闭，避免一直停在「正在识别队长和流派…」
            "style_pending": bool(task.style_pending()) if task is not None else False,
            "fail_limit": config.get("失败率上限(%)", MISSING),
            "stuck": info.get("stuck") or (
                f"3 秒无响应 / 日 {config.get('单日最大点击数', MISSING)} 次 · 未触发"),
            "timeline": info.get("timeline") or [],
            "recent": self._recent_results(),
            "device_title": "篮球少女：飞跃巅峰",
            "device_meta": self._device_meta(),
        }
        return data

    @staticmethod
    def _recent_results() -> list:
        """最近几局训练结果（跨 run）：读 `logs/reports/training_results_*.json`。"""
        try:
            return results.recent(20)
        except Exception as e:  # noqa: BLE001
            logger.error(f"读取最近训练结果失败: {e}")
            return []

    @staticmethod
    def _style_from_config(config: dict) -> str:
        """配置里的「指定流派」；还没选就显示「未选择」。

        2026-12-13 起流派优先：用户先选流派，队长只决定开局选谁，不再派生流派。
        老存档没有该键时才由 `config_spec.migrate_saved_config` 按队长补一次。
        """
        explicit = (config.get("指定流派") or "").strip()
        return explicit if explicit in styles.STYLES else styles.UNSET_STYLE

    def _state(self, task) -> str:
        if task is None:
            return "idle"
        if getattr(task, "running", False):
            return "running"
        if getattr(task, "enabled", False):
            return "paused" if getattr(task, "paused", False) else "queued"
        return "idle"

    @staticmethod
    def _executor_paused() -> bool:
        """执行器是否暂停 —— 第一栏按钮的唯一判据（对齐框架 `StartCard.update_status`）。

        A（起始页【开始(F9)】）就只看 `og.executor.paused` 这一个布尔：
        暂停 → 显示【开始】，非暂停 → 显示【暂停】。不再掺截图通道状态。
        """
        executor = getattr(og, "executor", None)
        return True if executor is None else bool(getattr(executor, "paused", True))


    @staticmethod
    def _active_of(task) -> bool:
        """任务是不是「已启动」（对齐框架 TaskCard.update_buttons 的判据）。

        框架口径：`task.enabled` 为真就显示 Stop/Pause 按钮（无论 paused 还是
        running）；只有未 enabled 才回到 Start。我们第二栏的【开始/暂停】
        现在用框架的 task.pause()/unpause()，「暂停态」也是 enabled=True ——
        所以这里的语义从「真在跑」放宽为「已启动（在跑或已暂停）」：
        - enabled=True（running 或 paused）→ 第二栏显示【暂停】、■ 可点；
        - enabled=False（未启动/已停止）→ 显示【开始】、■ 置灰。

        断开游戏后 `disable()` 同步生效 → enabled 立刻为假 → 回到【开始】，
        不用等任务线程收尾（用户 2026-11-02 口径保留）。
        """
        if task is None:
            return False
        return bool(getattr(task, "enabled", False))

    @staticmethod
    def _task_active(task) -> bool:
        """赛事卡动作按钮的判据：任务已启用（含排队 / 挂起）→ 显示【停止】。

        与第二栏 `_active_of` 同口径：**只看 enabled**。`disable()` 会让它
        立刻为假，按钮马上回【开始】；不再等任务线程收尾（那几秒里
        `running` 还是真，旧判据会让按钮一直停在【停止】，看着像没停下来）。
        """
        if task is None:
            return False
        return bool(getattr(task, "enabled", False))

    @staticmethod
    def _start_busy() -> bool:
        """`start_controller` 还在连游戏 / 刷设备：这期间再排队只会多一个启动。"""
        controller = getattr(getattr(og, "app", None), "start_controller", None)
        return bool(getattr(controller, "starting", False))

    def _device_meta(self) -> str:
        try:
            device = og.device_manager.get_preferred_device()
        except Exception:  # noqa: BLE001
            device = None
        if not device:
            return "未连接 · 请在「截图方式」页选择窗口"
        exe = device.get("nick") or device.get("selected_exe") or device.get("device") or "windows"
        status = "已连接" if device.get("connected") else "未连接"
        return f"{exe} · {status}"

    # ---------- 操作 ----------

    def set_captain(self, name, memory: str = ""):
        """勾选框/下拉改队长：只写 `指定队长` / `队长下拉选择`（Config 自动存盘）。

        2026-12-13 用户口径：**流派优先，队长可选**
        - 先选择流派；队长下拉只列该流派的角色；
        - 勾选队长只决定开局选谁，**不改流派**；
        - 取消勾选只清 `指定队长`，**`指定流派` 保留**；
        - 队长为空 = 不指定：开局沿用游戏恢复的队长（不回写配置）。

        **换队长时「刷到目标分」的勾选和目标分保留**（用户 2026-11-08 口径）。
        """
        task = self._task()
        if task is None:
            logger.warning("监控页：没有找到训练任务，队长改动未保存")
            return
        value = (name or "").strip()
        remember = (memory or value).strip()
        if (task.config.get("指定队长") or "") != value:
            task.config["指定队长"] = value
            if value:
                logger.info(f"监控页：指定队长 → {value}")
            else:
                logger.info("监控页：取消指定队长 → 清空变量（流派保留）")
        if remember and (task.config.get("队长下拉选择") or "") != remember:
            task.config["队长下拉选择"] = remember
        if not value and task.config.get("刷到目标分"):
            logger.info("监控页：取消指定队长 → 「刷到目标分」保留"
                        "（开局用游戏恢复的队长读评分）")
            self._notify("已取消指定队长：刷分设置保留，开局沿用游戏恢复的队长")
        self._update_data()

    def set_style(self, name):
        """流派下拉：写配置键 `指定流派`，并让任务**立即生效**（2026-11-23）。

        运行中也直接换 `_style`（下一拍决策就用新流派）；流派是独立存储值，
        不会再按队长自动变。
        """
        task = self._task()
        if task is None:
            logger.warning("监控页：没有找到训练任务，流派改动未保存")
            return
        value = (name or "").strip()
        if value not in styles.STYLES:
            return                       # 下拉占位/未知值不写配置
        if (task.config.get("指定流派") or "") != value:
            task.config["指定流派"] = value
        logger.info(f"监控页：指定流派 → {value}")
        apply = getattr(task, "apply_style_choice", None)
        if callable(apply):
            try:
                apply()
            except Exception as e:                    # noqa: BLE001
                logger.error(f"流派立即生效失败: {e}")
        self._update_data()

    @staticmethod
    def _captains(captain: str = "") -> dict:
        """流派 → [角色名]，数据来自 `docs/roster/*.json`（`roster.style_by_name`）。

        显示哪些分组由 `CAPTAIN_DROPDOWN_STYLES` 决定（训练流 / 商店流 / 扭蛋流，
        小游戏流隐藏）。

        `captain` = 配置里当前勾选的队长名：它那一组**不管隐藏与否都要在**——
        下拉里没有这个人，`_sync_captain` 就回填不到，勾选框一勾
        就会退回「第一个训练流角色」，把正在跑的队长悄悄换掉。

        2026-12-13：只给**已勾的队长**补回隐藏分组，不再因「队长下拉选择」
        记忆补回 —— 否则选商店流/小游戏流时，隐藏两名流派的队长又冒出来。
        """
        try:
            from src.tasks.training import roster
            from src.tasks.training.constants import CAPTAIN_DROPDOWN_STYLES
        except Exception as e:  # noqa: BLE001
            logger.error(f"读取角色表失败: {e}")
            return {}
        groups: dict[str, list[str]] = {}
        for name, style in roster.style_by_name().items():
            groups.setdefault(style, []).append(name)
        order = ["训练流", "商店流", "扭蛋流", "小游戏流"]
        keys = [key for key in order if key in CAPTAIN_DROPDOWN_STYLES]
        if not keys:                      # 常量写空了也别让下拉整个空掉
            keys = list(order)
        if captain:
            try:
                from src.tasks.training.parsers import TrainingParsersMixin
                style = TrainingParsersMixin.style_for_name(captain)
            except Exception:             # noqa: BLE001
                style = ""
            if style and style in groups and style not in keys:
                keys = [key for key in order if key in set(keys) | {style}]
        return {key: sorted(groups[key]) for key in keys if key in groups}

    # ---------- 快捷操作 ----------

    def toggle_capture(self):
        """等同「截图方式」页的截图按钮。"""
        try:
            og.main_window.start_tab.capture()
        except Exception as e:  # noqa: BLE001
            logger.error(f"开始截图失败: {e}")
        self._update_data()

    def toggle_connection(self):
        """第一栏【开始 / 暂停】—— 与框架 `StartCard.clicked` 完全一致。

        在跑 → 暂停；没跑 → 连接并启动执行器。没有其它判断、不切页。
        """
        if not og.executor.paused:
            og.executor.pause()
        else:
            og.app.start_controller.start()


    def set_skill(self, key, value):
        """技能品质数量：写回任务配置并立刻重算预计分数。"""
        task = self._task()
        name = SKILL_KEYS.get(key)
        if task is None or name is None:
            return
        task.config[name] = max(0, int(value))
        self._update_data()

    # ---------- 目标分停 / 专注药（用户 2026-11-05；2026-11-09 改落盘设置） ----------
    #
    # 「刷到目标分」「目标分」都是**配置键**（落盘、启动装载，2026-11-09 用户
    # 口径）。任务下一次 `run()` 的 `run_rounds()` 直接从这两个键 + `指定队长`
    # 读；界面不再往任务内存字段里挂参数。
    # 达标判定和提前终止由 `handlers/match.handle_training_score`（训练评分页）
    # 和 `flow.continue_after_round`（局末）做。
    # - 「允许吃专注药」= `自动恢复专注`。钻石购买在 `handlers/stamina.py`
    #   是结构性禁止（钻石行没有「使用」按钮 → `forbidden`）。

    def set_score_stop(self, enabled: bool):
        """勾选「刷到目标分」：写配置键 `刷到目标分`（Config 自动存盘）。

        **先勾后填也允许**：目标分可以之后填 —— 输入框一填数字
        （editingFinished）就写 `目标分`（set_score_target）。

        - 勾上：有队长 → 下次开局按这个队长刷分；
          没队长 → 开局沿用游戏恢复的队长，按他的训练评分刷分
          （只识别，不回写 `指定队长`）。
        - 取消勾选：`刷到目标分=False`，一局结束判定时读到就停
          （本局跑完，不再开新局）。

        **本局已开始才勾**：界面只提示「下次【开始】生效」，不偷偷改本局状态
        （用户 2026-11-11 口径：开始/停止的语义不动，界面只做监控和提示）。
        """
        task = self._task()
        if task is None:
            logger.warning("监控页：没有找到训练任务，「刷到目标分」未保存")
            return
        if not enabled:
            if task.config.get("刷到目标分"):
                task.config["刷到目标分"] = False
                logger.info("监控页：刷到目标分 → 关（跑完一局就结束；设置已保存）")
                if getattr(task, "running", False):
                    self._notify("已关闭「连续刷至」：本局跑完就停，不再开新局")
            self._update_data()
            return
        captain = (task.config.get("指定队长") or "").strip()
        target = self._read_target(task)
        if not captain:
            if target and int(task.config.get("目标分") or 0) != target:
                task.config["目标分"] = target
            task.config["刷到目标分"] = True
            logger.info("监控页：刷到目标分 → 开（未指定队长：开局用游戏恢复的队长读评分）")
            self._notify("已开启「连续刷至」：开局沿用游戏恢复的队长，按他的训练评分刷到停")
            self._update_data()
            return
        if target and int(task.config.get("目标分") or 0) != target:
            task.config["目标分"] = target
        task.config["刷到目标分"] = True
        # 本局已开始且开局前没勾（没有刷分目标）→ 只能下次开始生效；
        # 不在这里改本局状态（那是开始/停止的语义，界面不碰）。
        running_without_queue = (getattr(task, "running", False)
                                 and not getattr(task, "_run_target", None))
        if running_without_queue:
            logger.info("监控页：刷到目标分 → 开（本局已开始，下次 run 生效）")
            self._notify("已开启「连续刷至」：本局已开始，刷分从下次【开始】生效")
        elif target:
            logger.info(f"监控页：刷到目标分 → 开（{captain} 刷到 {target} 分后停止；设置已保存）")
        else:
            logger.warning(f"监控页：刷到目标分 → 开（{captain}，目标分未填 —— "
                           f"填入「目标分」输入框后自动生效）")
            self._notify(f"「连续刷至」已开（{captain}）：请在「目标分」里填分数，"
                         f"否则会一直刷到手动停止")
        self._update_data()

    def set_score_target(self, target: int):
        """目标分输入框：写配置键 `目标分`（落盘，重启后回填）。"""
        task = self._task()
        if task is None:
            return
        target = max(0, int(target or 0))
        if int(task.config.get("目标分") or 0) == target:
            return
        task.config["目标分"] = target
        logger.info(f"监控页：目标分 → {target}（设置已保存，下一次 run 生效）")
        self._update_data()

    def _read_target(self, task) -> int:
        """读输入框里用户刚填的目标分（勾选时还没触发 editingFinished）。"""
        view = getattr(self, "_view", None)
        edit = getattr(view, "_edit_target", None)
        if edit is None:
            return 0
        text = (edit.text() or "").strip()
        return int(text) if text.isdigit() else 0

    @staticmethod
    def _notify(message: str, error: bool = False):
        """在界面上弹一条提示（InfoBar + 托盘），失败绝不影响主流程。

        **别用 `logger.warning(..., notify=True)`**：`ok.Logger.info/warning` 只收
        一个 message，多传 `notify` 就是 `TypeError` —— 而它发生在 Qt 槽里，
        异常被事件循环吞掉，表现成「提示从来没出现过」（2026-11-08 实测，
        本文件里 6 处这种调用全都没生效过）。

        合规通道是框架自己的 `ok.core.notifications`：
        `alert_info / alert_error` → `communicate.notification.emit(...)` →
        `MainWindow.show_notification`（qfw InfoBar，必要时加托盘/外部通知）。
        走 signal 发送，跨线程安全（任务线程里调用也不会摸 Qt 控件）。
        """
        try:
            from ok.core.notifications import alert_error, alert_info
            (alert_error if error else alert_info)(message)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"界面提示发送失败（只写日志）: {e}")

    def set_stamina_allowed(self, allowed: bool):
        """「允许吃专注药」：映射到 `自动恢复专注`。

        关掉后 `ensure_stamina` 不再进恢复页；「训练所需专注还差 N」弹窗
        仍会点「回复」进页 —— 但没有可用饮料时（用户不勾 = 通常没饮料）
        `handle_stamina_recover` 会「没有可喝的 → 关页」，不会喝、更不会
        碰钻石行（钻石行永远 `forbidden`，写死在 stamina.py）。
        """
        task = self._task()
        if task is None:
            logger.warning("监控页：没有找到训练任务，「允许吃专注药」未保存")
            return
        value = bool(allowed)
        if bool(task.config.get("自动恢复专注")) != value:
            task.config["自动恢复专注"] = value
            logger.info("监控页：允许吃专注药 → " + ("开（专注不足自动喝饮料，不花钻石）"
                                              if value else "关（专注不足也不喝，宁停不耗）"))
        self._update_data()

    def set_lazy_mode(self, enabled):
        """监控页「懒鬼模式」开关：写配置键 `懒鬼模式`（落盘，重启保留）。"""
        task = self._task()
        if task is None:
            logger.warning("监控页：没有找到训练任务，「懒鬼模式」未保存")
            return
        value = bool(enabled)
        if bool(task.config.get(prep.KEY)) == value:
            self._update_data()
            return
        task.config[prep.KEY] = value
        label = "开" if value else "关"
        logger.info(f"监控页：懒鬼模式 → {label}（设置已保存）")
        self._notify(f"懒鬼模式：{label}")
        self._update_data()

    def set_training_code(self, value):
        """监控页「训练剧本」下拉：写配置键 `训练代码`（运行中锁定不允许改）。"""
        task = self._task()
        if task is None:
            logger.warning("监控页：没有找到训练任务，「训练剧本」未保存")
            return
        value = (value or "").strip()
        if value not in season.OPTIONS:
            logger.warning(f"监控页：未知训练剧本 {value!r}，忽略")
            return
        if self._training_locked(task, self._start_busy()):
            logger.warning("监控页：运行中不允许切换训练剧本")
            self._notify("运行中不能切换训练剧本，请先停止任务", error=True)
            self._update_data()
            return
        if (task.config.get(season.KEY) or season.DEFAULT) == value:
            self._update_data()
            return
        task.config[season.KEY] = value
        try:
            from src.tasks.training import codex
            codex.set_season(value)
        except Exception as e:  # noqa: BLE001
            logger.error(f"切换训练剧本图鉴清单失败: {e}")
        logger.info(f"监控页：训练剧本 → {value}（设置已保存，下次开始生效）")
        self._notify(f"训练剧本：{value}")
        self._update_data()

    @staticmethod
    def _training_locked(task, starting=False) -> bool:
        """训练剧本是否锁定（任务运行/排队/暂停/正在连接游戏都算运行中）。"""
        if starting:
            return True
        if task is None:
            return False
        return bool(getattr(task, "enabled", False)
                    or getattr(task, "running", False))

    def set_buy_player_position(self, enabled):
        """监控页「购买球员位置」：写配置键 `扭蛋购买球员位置`（落盘，重启保留）。

        与任务配置卡里的同名开关是同一个键，关掉后步行街两种模式都不买
        「球员位置」，也不为它留 120（判据在 `places/street.gacha_targets`）。
        """
        task = self._task()
        if task is None:
            logger.warning("监控页：没有找到训练任务，「购买球员位置」未保存")
            return
        enabled = bool(enabled)
        if bool(task.config.get("扭蛋购买球员位置")) == enabled:
            return
        task.config["扭蛋购买球员位置"] = enabled
        logger.info(f"监控页：购买球员位置 → {'开' if enabled else '关'}（设置已保存）")
        self._notify(f"球员位置扭蛋：{'开' if enabled else '关'}")
        self._update_data()

    def set_auto_save(self, enabled):
        """赛事卡「自动存图」：训练倍率破纪录时是否存图（配置键 `自动存图`，落盘）。

        只影响新纪录的存图；关掉时不写 newrecord/，已有文件与纪录都不动。
        """
        task = self._task()
        if task is None:
            logger.warning("监控页：没有找到训练任务，「自动存图」未保存")
            return
        task.config["自动存图"] = bool(enabled)
        logger.info(f"监控页：自动存图 → {'开' if enabled else '关'}（设置已保存）")
        self._update_data()

    def toggle_trial(self):
        """赛事卡【满星通关】：未启动 → 开始连刷；已启动 → 停止。

        一次性任务：先手动进一关，再点开始；刷到满星、游戏退回活动地图页
        就自动停。已经在地图页时点开始会立即停止（任务第一拍判定），
        不替你选关。停止只 `task.disable()`，不动执行器/截图会话。
        """
        task = self._task_by_name("TrialTask")
        if task is None:
            logger.warning("监控页：没找到「满星通关」任务")
            self._notify("没找到满星通关任务：可能还在加载，稍后再点一次", error=True)
            return
        if self._task_active(task):
            task.disable()
            logger.info("监控页：满星通关 → 停止（task.disable）")
            self._update_data()
            return
        if getattr(task, "running", False):
            self._notify("满星通关正在停止，等任务线程退出再点")
            return
        if self._start_busy():
            self._notify("正在连接游戏，稍等再点开始")
            return
        try:
            logger.info("监控页：满星通关 → 开始（start_controller.start(task)）")
            og.app.start_controller.start(task)
        except Exception as e:  # noqa: BLE001
            logger.error(f"启动满星通关失败: {e}")
            self._notify(f"启动满星通关失败: {e}", error=True)
        self._update_data()

    def toggle_national_cup(self):
        """赛事卡【全国大赛】：未启动 → 开始；已启动（含排队）→ 停止。

        开始与任务卡【开始】同源：`start_controller.start(task)` 会自己刷设备、
        必要时拉起游戏；停止只 `task.disable()`，不动执行器/截图会话
        （与第二栏【■ 停止】同口径）。
        """
        task = self._task_by_name("NationalCupTask")
        if task is None:
            logger.warning("监控页：没找到「全国大赛」任务")
            self._notify("没找到全国大赛任务：可能还在加载，稍后再点一次", error=True)
            return
        if self._task_active(task):
            task.disable()
            logger.info("监控页：全国大赛 → 停止（task.disable）")
            self._update_data()
            return
        if getattr(task, "running", False):
            self._notify("全国大赛正在停止，等任务线程退出再点")
            return
        if self._start_busy():
            self._notify("正在连接游戏，稍等再点开始")
            return
        try:
            logger.info("监控页：全国大赛 → 开始（start_controller.start(task)）")
            og.app.start_controller.start(task)
        except Exception as e:  # noqa: BLE001
            logger.error(f"启动全国大赛失败: {e}")
            self._notify(f"启动全国大赛失败: {e}", error=True)
        self._update_data()

    def toggle_auto_training(self):
        """第二栏【开始 / 继续 / 暂停】—— 与框架 `TaskCard` 同源（2026-11-09 用户口径）。

        - `enabled and paused`（挂起态）→ `task.unpause()`（框架那颗按钮此时显示 Resume）
        - 在跑（enabled 且 running）→ `task.pause()`
        - 其余（未启用 / 未连接 / 刚停）→ 先弹新开局引导弹窗；
          点弹窗里的【开始】才 `start_controller.start(task)`（自己刷设备、必要时拉起游戏，
          连上后 enable 这个任务）。

        没有 `_connected()` 判断，也不在这里抢前台 —— B（任务卡的【开始】）本来就不判断这些。
        """
        task = self._task()
        if task is None:
            logger.warning("监控页：没找到训练任务")
            self._notify("没找到训练任务：可能还在加载，稍后再点一次", error=True)
            return
        enabled = bool(getattr(task, "enabled", False))
        paused = enabled and bool(getattr(task, "paused", False))
        running = enabled and not paused and bool(getattr(task, "running", False))
        try:
            if running:
                # 在跑 → 暂停（框架 pause_clicked：task.pause()）
                try:
                    task.pause()
                except Exception as e:              # noqa: BLE001
                    # 框架的 pause(task) 在 current_task != 自己时会抛（刚好在换任务）。
                    # 暂停意图仍然要落地，否则按钮点了没反应、脚本继续抢鼠标。
                    logger.warning(f"框架 pause 失败，直接置暂停标志: {e}")
                    task._paused = True
                logger.info("监控页：自动训练 → 暂停（task.pause，可无损恢复）")
            elif paused:
                # 已暂停 → 恢复（框架 start_clicked 第一分支；框架按钮显示 Resume）
                task.unpause()
                logger.info("监控页：自动训练 → 继续（task.unpause）")
            else:
                # 未启用 / 未连接 / 刚停：先弹新开局引导（选择队友页 → 读队长/流派
                # → 选笔记/器材 → 确认编队）；弹窗【开始】才真正 start_controller。
                logger.info("监控页：自动训练 → 弹出新开局引导弹窗")
                self._show_guide()
        except Exception as e:  # noqa: BLE001
            logger.error(f"自动训练开关失败: {e}")
        self._update_data()

    # ---------- 新开局引导弹窗（2026-12-30） ----------

    def _ensure_guide(self):
        guide = getattr(self, "_guide_dialog", None)
        if guide is not None:
            return guide
        from src.ui.guide_dialog import GuideOverlay
        guide = GuideOverlay(
            self.window(),
            on_start=self._on_guide_start,
            on_cancel=self._on_guide_cancel)
        self._guide_dialog = guide
        return guide

    def _show_guide(self):
        guide = self._ensure_guide()
        self._guide_stage = "team"
        self._guide_seen_active = False
        self._guide_seen_progress = False
        self._guide_handover = False
        guide.show_team()

    def _on_guide_cancel(self):
        self._hide_guide()
        self._update_data()

    def _on_guide_start(self):
        task = self._task()
        if task is None:
            logger.warning("监控页：没找到训练任务")
            self._notify("没找到训练任务：可能还在加载，稍后再点一次", error=True)
            self._hide_guide()
            return
        guide = getattr(self, "_guide_dialog", None)
        if guide is not None:
            guide.show_recognizing()
        self._guide_stage = "recognizing"
        self._guide_seen_active = False
        self._guide_seen_progress = False
        self._guide_handover = False
        try:
            logger.info("监控页：自动训练 → 开始（引导弹窗【开始】→ "
                        "start_controller.start(task)）")
            og.app.start_controller.start(task)
        except Exception as e:  # noqa: BLE001
            logger.error(f"启动自动训练失败: {e}")
            self._notify(f"启动自动训练失败: {e}", error=True)
            self._hide_guide()
        self._update_data()

    def _hide_guide(self):
        guide = getattr(self, "_guide_dialog", None)
        if guide is not None:
            guide.hide()
        self._guide_stage = None
        self._guide_seen_active = False
        self._guide_seen_progress = False
        self._guide_handover = False

    @staticmethod
    def _action_name(action: str) -> str:
        """`info["action"]`（如 `入口 · confirm_team`）里的 handler 名。"""
        return (action or "").rsplit(" · ", 1)[-1].strip()

    def _sync_guide(self, data: dict):
        """随任务进度切换引导弹窗：识别中 → 选择笔记/器材 → 确认编队时关闭。"""
        guide = getattr(self, "_guide_dialog", None)
        if guide is None or not guide.isVisible():
            return
        stage = getattr(self, "_guide_stage", None)
        if stage not in ("recognizing", "note", "equip"):
            return
        action = data.get("action") or ""
        name = self._action_name(action)
        prep_wait = data.get("prep_wait") or ""
        style_pending = bool(data.get("style_pending"))
        active = bool(data.get("training_enabled") or data.get("training_active")
                      or data.get("state") in ("running", "queued", "paused"))
        # 刚点弹窗【开始】时 info["action"] 可能还是上一局的（比如 confirm_team）：
        # 先看到本局流程页（选择队友/队长/笔记/器材）才算「进流程了」，再认确认编队。
        if not getattr(self, "_guide_seen_progress", False):
            if prep_wait or name in ("team", "captain", "note_select"):
                self._guide_seen_progress = True
            elif name == "equipment" and active:
                # 懒鬼模式开/快速跳过笔记页时，监控 0.5 秒轮询可能直接看到器材页
                self._guide_seen_progress = True
        # 中途接手（开局不在「选择队友」页）走日历识别：识别期间保持「正在识别…」，
        # 识别结束（style_pending 由真变假）且没进准备页流程 → 关闭弹窗；
        # 当前局已经在训练页，后面不会经过选择笔记/器材引导。
        if style_pending:
            self._guide_handover = True
        if (getattr(self, "_guide_handover", False) and not style_pending
                and not getattr(self, "_guide_seen_progress", False)):
            self._hide_guide()
            return
        if name == "confirm_team" and getattr(self, "_guide_seen_progress", False):
            self._hide_guide()
            return
        if self._guide_seen_progress:
            # 看到流程页 = 任务已从「选择队友」页写回队长/流派并前进；
            # 这时才切到笔记/器材引导（识别中保持「正在识别队长和流派…」）。
            # 懒鬼开时笔记/器材直接自动选择，不会写 prep_wait —— 同时认 handler 动作切图
            if prep_wait == "选择器材" or name == "equipment":
                if stage != "equip":
                    guide.set_stage("equip")
                    self._guide_stage = "equip"
            elif prep_wait == "选择笔记" or name in ("team", "captain", "note_select"):
                if stage != "note":
                    guide.set_stage("note")
                    self._guide_stage = "note"
        if data.get("training_enabled") or data.get("training_active"):
            self._guide_seen_active = True
        elif getattr(self, "_guide_seen_active", False):
            # 跑起来了又停（任务停止 / 提前结束）→ 弹窗跟着关
            self._hide_guide()

    def stop_auto_training(self):
        """第二栏【■ 停止】—— 只停这一个任务，**不唤醒执行器**。

        为什么不照抄框架 `TaskCard.stop_clicked` 的 `disable() + unpause()`：
        框架的 `Task.unpause()` 实体是 `_paused = False` + **`executor.start()`**
        （`ok/task/task.py:1224`），会把整个执行器从暂停里放出来 —— 队列里
        其它已启用的 onetime 任务会立刻开始跑、随时点鼠标
        （2026-11-17 用户复现：只按第一栏【启动】，鼠标被快速比赛拽走）。
        详见 `docs/PROMPT_PLAYBOOK.md`「`task.unpause()` 是毒药」。

        所以这里只 `disable()` + 清暂停标志（下一次【开始】不会卡在挂起态）：
        - 执行器、截图会话、满星通关**都不碰**（执行器归第一栏）；
        - 配置**不清**（任务卡的 Stop 也不清）。
        """
        task = self._task()
        if task is None:
            logger.warning("监控页：没找到训练任务，停止未执行")
            return
        self._hide_guide()
        try:
            task.disable()
            task._paused = False    # 只清标志；不能用 unpause()，它会 executor.start()
        except Exception as e:  # noqa: BLE001
            logger.error(f"停止自动训练失败: {e}")
        else:
            logger.info("监控页：自动训练 → 停止（task.disable，不动执行器）")
        self._update_data()

    def _task_by_name(self, name):
        try:
            for task in getattr(self.executor, "trigger_tasks", []) or []:
                if task.__class__.__name__ == name:
                    return task
            for task in getattr(self.executor, "onetime_tasks", []) or []:
                if task.__class__.__name__ == name:
                    return task
        except Exception:  # noqa: BLE001
            pass
        return None

    @staticmethod
    def _running_of(task) -> bool:
        """任务是不是在跑（正在执行）或在队列里等。

        第二栏的【开始/暂停】按这个切文案：
        在跑 → 「暂停」；没跑 → 「开始」。
        """
        if task is None:
            return False
        return bool(getattr(task, "running", False) or getattr(task, "enabled", False))

    def refresh(self):
        """重新扫一遍窗口，再刷一次页面数据。"""
        try:
            refresh = getattr(og.device_manager, "refresh", None)
            if callable(refresh):
                refresh()
        except Exception as e:  # noqa: BLE001
            logger.error(f"刷新设备失败: {e}")
        self._update_data()

    def open_logs(self):
        try:
            from ok.util.explorer import open_explorer_folder
            open_explorer_folder(get_relative_path("logs"))
        except Exception as e:  # noqa: BLE001
            logger.error(f"打开日志目录失败: {e}")


def _fmt_uptime(task) -> str:
    start = getattr(task, "start_time", 0) or 0
    if not start:
        return MISSING
    seconds = max(0, int(time.time() - start))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
