"""欢迎页只显示一次：同进程重建窗口、重启进程都不许再弹。

锁住 `Globals` 的执行：
  1. 第一次进主窗口弹一次，标记写盘 `configs/welcome.json` 的 seen=true；
  2. 同进程里主窗口重建（切语言）不再弹；
  3. 新进程（再次启动程序）读同一份配置也不再弹；
  4. 主窗口还没 shown 时等，不许提前弹也不许提前标记；
  5. 先标记再弹，弹窗期间退出也不会下次再弹。
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ok.util.config import Config as RealConfig  # noqa: E402
from src import globals as globals_mod  # noqa: E402
from src.ui import welcome  # noqa: E402


class WelcomeOnceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.win = SimpleNamespace(shown=True)
        self._patch(mock.patch.object(
            globals_mod, "Config",
            side_effect=lambda name, default: RealConfig(name, default, folder=self.tmp)))
        self._patch(mock.patch.object(globals_mod.og, "main_window", self.win, create=True))
        self.show = mock.patch.object(welcome, "show_welcome", return_value=True).start()
        self.addCleanup(mock.patch.stopall)

    def _patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def _seen(self):
        path = os.path.join(self.tmp, "welcome.json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("seen")

    def test_first_launch_shows_once_then_never_again(self):
        g = globals_mod.Globals(threading.Event())
        g.on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)
        self.assertIs(self._seen(), True)

        # 同进程主窗口重建（切语言）不再弹
        g.on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)

        # 模拟重启程序：新 Globals 读同一份配置，仍然不弹
        globals_mod.Globals(threading.Event()).on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)

    def test_marks_seen_before_dialog_opens(self):
        def killed(_parent):
            raise RuntimeError("app killed while dialog open")

        self.show.side_effect = killed
        g = globals_mod.Globals(threading.Event())
        with self.assertRaises(RuntimeError):
            g.on_show_main_window(self.win)
        self.assertIs(self._seen(), True)

        self.show.side_effect = None
        globals_mod.Globals(threading.Event()).on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)  # 只有被杀那次，没有再弹

    def test_waits_until_window_shown_before_marking(self):
        self.win.shown = False
        pending = []
        self._patch(mock.patch.object(
            globals_mod.QTimer, "singleShot", side_effect=lambda _ms, fn: pending.append(fn)))
        g = globals_mod.Globals(threading.Event())
        g.on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 0)
        self.assertIs(self._seen(), False)
        self.assertEqual(len(pending), 1)

        self.win.shown = True
        pending[0]()
        self.assertEqual(self.show.call_count, 1)
        self.assertIs(self._seen(), True)


if __name__ == "__main__":
    unittest.main()
