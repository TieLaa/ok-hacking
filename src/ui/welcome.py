"""首次进入界面的欢迎说明（简单使用说明）。

2026-12-27 用户口径：第一次进入界面展示一份简单的说明书。走 ok-script 自带的
`Dialog`（主题、遮罩、居中与其它弹窗一致）。文案里把新用户最常踩的坑写进来：
PC 版要管理员 + 先手动开一次游戏；MuMu 模拟器截图方式选 ADB、窗口别最小化
（默认抓帧回退见 `src/config.py` 顶部的 `fallback_capture`）。

2026-12-30 用户口径：版本号跟随 hacking 版本（`pyappify.app_version`），
每次更新后再弹一次；`configs/welcome.json` 记已看过的版本。
"""

import pyappify
from ok import Logger

logger = Logger.get_logger(__name__)

WELCOME_TITLE = "欢迎使用 ok-hacking"
WELCOME_OK = "开始使用"
WELCOME_WIDTH = 560

WELCOME_TEXT = """第一次使用先看这几条（之后可在 About 页重新查看）：

① 连接游戏
· PC 客户端：受限于 Unity 架构，运行时必须独占前台，推荐用 MuMu 模拟器。
· MuMu 模拟器：默认 ADB 模式，有条件选 Ipc 模式（识别快很多）；窗口别最小化。

② 开始训练
· 「流派」「队长」可不选，新开局会自动从「选择队友」页读回；手动改流派立即生效。
· 点【开始】弹引导弹窗：配好队伍后点弹窗【开始】，按提示选「选择笔记」→「选择器材」，
  确认编队时自动关闭。
· 「懒鬼模式」默认关：笔记/器材手动选，填满稍等再推进；打开则自动选。
· 「训练代码」在「准备与扭蛋」卡：东部大师 / 雪原越冬（默认），运行中锁定，停止后切换、下次生效。
· 要连续刷分就勾「连续刷至」并填目标分，下一局自动重开。
· 开局不在「选择队友」页会自动点日历识别，视为中途接手。

③ 其他赛事入口
· 【全国大赛】：自动爬塔。
· 【满星通关】：活动关卡刷满星。

④ 常用页面
· 监控：进度、精力、六维、分数预测。
· Tasks：详细配置；Log：运行日志，出问题先看这里。"""


def current_version():
    """当前 hacking 版本（pyappify 注入）；开发检出无版本时回落到 "dev"。"""
    return getattr(pyappify, "app_version", None) or "dev"


def welcome_message() -> str:
    return WELCOME_TEXT


def welcome_due(state) -> bool:
    """当前 hacking 版本还没看过这份说明（更新版本后会再弹一次）。"""
    return (state.get("version") or "") != current_version()


def mark_welcome_done(state) -> None:
    state["version"] = current_version()


def show_welcome(parent):
    """弹一次欢迎说明（模态，点「开始使用」关闭）。"""
    from ok.ui.qt.kit.dialogs import Dialog

    dialog = Dialog(parent, WELCOME_TITLE, welcome_message(), ok_text=WELCOME_OK,
                    width=WELCOME_WIDTH, scroll_message=True)
    dialog.set_cancel_visible(False)
    try:
        return dialog.exec()
    finally:
        dialog.deleteLater()


def add_about_entry(main_window, on_open) -> None:
    """在 About 页追加一个可随时重看说明的入口（不影响首次弹窗）。"""
    about = getattr(main_window, "about_tab", None)
    layout = getattr(about, "vBoxLayout", None)
    if layout is None or not hasattr(about, "_add_section"):
        return
    try:
        from PySide6.QtWidgets import QHBoxLayout, QWidget

        from ok.ui.qt.kit.buttons import Button
        from ok.ui.qt.kit.labels import Label

        content = QWidget()
        row = QHBoxLayout(content)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(Label("首次使用或换设备时可以先看一遍。", "secondary"), 1)
        button = Button("查看使用说明", "help", "secondary")
        button.clicked.connect(lambda _=False: on_open())
        row.addWidget(button)
        section = about._add_section("使用说明", content)
        # _add_section 追加在末尾 stretch 之后；挪到 stretch 前面才贴着其它区段。
        if layout.indexOf(section) == layout.count() - 1:
            layout.removeWidget(section)
            layout.insertWidget(layout.count() - 1, section)
    except Exception as exc:  # noqa: BLE001 - ok-script 升级改了 AboutTab 也不能挡住启动
        logger.warning(f"add about help entry failed: {exc}")
