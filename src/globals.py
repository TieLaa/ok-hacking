"""全局单例（my_app）：首次进入主窗口弹欢迎说明，并在 About 页留重看入口。"""

from PySide6.QtCore import QObject, QTimer

from ok import Logger, og
from ok.util.config import Config

from src.ui import welcome

logger = Logger.get_logger(__name__)

WELCOME_RETRY_MS = 100
WELCOME_RETRY_MAX = 100  # 最多等 10 秒，主窗口还没显示就不弹


class Globals(QObject):

    def __init__(self, exit_event):
        super().__init__()
        self.exit_event = exit_event
        self._welcome_checked = False
        self._welcome_state = None

    def on_show_main_window(self, main_window):
        """ok-script 建好主窗口（还没 show）时回调。"""
        welcome.add_about_entry(main_window, lambda: welcome.show_welcome(main_window))
        if self._welcome_checked:
            return
        self._welcome_checked = True
        self._welcome_state = Config("welcome", {"seen": False})
        if not welcome.welcome_due(self._welcome_state):
            return
        self._wait_window_then_welcome()

    def _wait_window_then_welcome(self, tries: int = 0):
        if self.exit_event.is_set():
            return
        window = getattr(og, "main_window", None)
        if window is None or not getattr(window, "shown", False):
            if tries < WELCOME_RETRY_MAX:
                QTimer.singleShot(WELCOME_RETRY_MS, lambda: self._wait_window_then_welcome(tries + 1))
            return
        # 先落盘再弹：弹窗期间直接退出/被杀也不会下次再弹（只显示第一次）。
        welcome.mark_welcome_done(self._welcome_state)
        welcome.show_welcome(window)
