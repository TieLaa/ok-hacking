"""首次进入界面的欢迎说明（简单使用说明）。

2026-12-27 用户口径：第一次进入界面展示一份简单的说明书。走 ok-script 自带的
`Dialog`（主题、遮罩、居中与其它弹窗一致）。文案里把新用户最常踩的坑写进来：
PC 版要管理员 + 先手动开一次游戏；MuMu 模拟器截图方式选 ADB、窗口别最小化
（默认抓帧回退见 `src/config.py` 顶部的 `fallback_capture`）。
"""

from ok import Logger

logger = Logger.get_logger(__name__)

WELCOME_TITLE = "欢迎使用 ok-hacking"
WELCOME_OK = "开始使用"
WELCOME_WIDTH = 560

WELCOME_TEXT = """第一次使用先看这几条（之后可在 About 页重新查看）：

① 连接游戏
· PC 客户端：程序会自动以管理员身份运行；第一次先手动打开一次游戏，程序会自动记住路径。
· MuMu 模拟器：点左上角设备名 →「截图方式」选 ADB（MuMu 12 4.0+ 可选 Ipc）；窗口不要最小化。

② 开始训练
· 在「监控」页选「指定流派」；「指定队长」可不选（留空沿用上次队长）。
· 全自动默认自动选择队友笔记器材；半自动有空位就停下等你选，填满后稍等一下再推进。
· 要连续刷分就勾「刷到目标分」并填目标分；下一局按选好的配置自动重开。

③ 配好队以后，点【全国大赛】/【满星通关】按钮开始。
· 全国大赛：自动爬塔。
· 满星通关：活动关卡刷满星。

④ 常用页面
· 监控：当前进度、精力、六维、分数预测。
· Tasks：详细配置，改完自动保存；Log：运行日志，出问题先看这里。"""


def welcome_message() -> str:
    return WELCOME_TEXT


def welcome_due(state) -> bool:
    """还没看过这份说明（state 是 ok-script 的 Config / 普通 dict）。"""
    return not bool(state.get("seen"))


def mark_welcome_done(state) -> None:
    state["seen"] = True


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
