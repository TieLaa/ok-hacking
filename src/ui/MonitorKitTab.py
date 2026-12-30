"""监控页（kit 渲染）：数据、定时器、动作全部继承 `MonitorTab`，只换渲染层。

为什么继承而不是复制：`_collect` / `_tick` / `_sticky` / `_Actions` 这些是
**同一件事**（读状态、拼展示数据），两套页面共用一份才不会漂。

旧 `MonitorView` 页面已删除（2026-12-08 用户口径），本页是唯一监控页。
"""

from src.tasks.training.strategy import styles
from src.ui.MonitorTab import MonitorTab, _Actions
from src.ui.monitor_kit_view import MonitorKitView
from src.ui import toast_center


class MonitorKitTab(MonitorTab):
    """左侧导航的「监控」页。"""

    def __init__(self):
        super().__init__()
        # ok-hacking 的提示一律在窗口正中（2026-12-24 用户口径）。
        toast_center.install()
        # 基类 objectName 叫 "MonitorTabView"；保留独立名字，导航 key 不与其它页冲突。
        self.setObjectName("MonitorKitTabView")

    @property
    def name(self):
        return "监控"

    @property
    def add_after_default_tabs(self):
        return False

    def _build_view(self):
        if self._view is not None:
            self.vBoxLayout.removeWidget(self._view)
            self._view.deleteLater()
        task = self._task()
        config = dict(getattr(task, "config", {}) or {}) if task else {}
        # 当前队长要带上：流派就算被 `CAPTAIN_DROPDOWN_STYLES` 隐藏，
        # 下拉里也得留着这个人，否则回填不到 / 一勾就被换成训练流。
        # 不再带「队长下拉选择」记忆：先流派后队长，记忆不能把隐藏流派带出来。
        captain = (config.get("指定队长") or "").strip()
        self._view = MonitorKitView(self._layout_data, _Actions(self),
                                    captains=self._captains(captain),
                                    style_options=list(styles.MONITOR_STYLE_OPTIONS))
        self.add_widget(self._view)
        self._update_data()
