"""提示标签（toast）的位置与常驻时长。

2026-12-24 用户口径：ok-hacking 的提示一律显示在**窗口正中**，不再从标题栏
下方往下排 —— 那里正压着监控页第一行的「流派 / 队长」。
需要人确认的提示（训练结果、未识别对象）**不自动关闭**，点 X 或点标签内容任意处关掉。

为什么打补丁而不是逐个调用点改坐标：提示都走 ok-script 的
`kit.feedback._ToastHost.layout`，在那里改一次，`notify=True`、监控页
`_notify`、诊断页提示全部生效。只在界面模式安装
（`MonitorKitTab.__init__`）；无界面运行不提示。
"""

from ok.core.events import communicate
from ok.ui.qt.kit import feedback

#: 标题里的这个标记 = 常驻（通知总线的参数个数是框架定死的，只能借标题传递）
STICKY = "sticky"


def _center_layout(self):
    """一组可见提示整体垂直居中、逐条往下排；窗口太矮时贴顶。"""
    self.toasts = [toast for toast in self.toasts if toast.isVisible()]
    if not self.toasts:
        return
    total = (sum(toast.height() for toast in self.toasts)
             + self.SPACING * (len(self.toasts) - 1))
    y = max(self.top_margin, (self.window.height() - total) // 2)
    for toast in self.toasts:
        toast.move((self.window.width() - toast.width()) // 2, y)
        y += toast.height() + self.SPACING


def sticky_notification(message, title=None, error=False):
    """窗口正中的常驻提示（不自动关闭）。没有界面时什么都不做。"""
    communicate.notification.emit(message, f"{STICKY} {title or ''}".strip(),
                                   bool(error))


def install():
    """把 ok-script 的提示改成居中，并让标题带 STICKY 的提示常驻。"""
    if getattr(feedback._ToastHost.layout, "_okh_centered", False):
        return
    _center_layout._okh_centered = True
    feedback._ToastHost.layout = _center_layout

    # 2027-01-01 用户口径：点标签内容任意处即可关闭（常驻提示堆很多时不必逐个点小 X）。
    # 事件会从 Label/空白处冒泡到 Toast；Toast 里的按钮自己接收事件，不受影响。
    if not getattr(feedback.Toast.mousePressEvent, "_okh_click_close", False):
        from PySide6.QtCore import Qt

        original_press = feedback.Toast.mousePressEvent

        def _close_on_click(self, event):
            if event.button() == Qt.MouseButton.LeftButton:
                self.close()
                return
            original_press(self, event)

        _close_on_click._okh_click_close = True
        feedback.Toast.mousePressEvent = _close_on_click

    from ok.ui.qt import MainWindow as mw

    original = mw.MainWindow.show_notification

    def show(self, message, title=None, error=False, *rest):
        sticky = isinstance(title, str) and title.startswith(STICKY + " ")
        if not sticky:
            return original(self, message, title, error, *rest)
        title = title[len(STICKY) + 1:] or None
        real = mw.show_toast

        def _sticky_toast(*a, **k):
            k["duration"] = 0                 # 调用方通常传了 8000，这里强制常驻
            return feedback.show_toast(*a, **k)

        mw.show_toast = _sticky_toast
        try:
            return original(self, message, title, error, *rest)
        finally:
            mw.show_toast = real

    mw.MainWindow.show_notification = show


def is_sticky(title):
    """标题是不是常驻标记（给只拿到标题的调用方用）。"""
    return isinstance(title, str) and title.startswith(STICKY + " ")
