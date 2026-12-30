"""欢迎页每个 hacking 版本只显示一次：同版本重启不再弹，更新版本后再弹一次。

锁住 `Globals` 的执行：
  1. 第一次进主窗口弹一次，标记写盘 `configs/welcome.json` 的 version=当前版本；
  2. 同进程里主窗口重建（切语言）不再弹；
  3. 新进程（再次启动程序）读同一份配置也不再弹；
  4. 主窗口还没 shown 时等，不许提前弹也不许提前标记；
  5. 先标记再弹，弹窗期间退出也下次不会再弹；
  6. 旧版 `{"seen": true}` 文件和换新版本号后的文件都会弹一次并更新标记。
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
            return json.load(f).get("version")

    def _write_seen(self, data):
        with open(os.path.join(self.tmp, "welcome.json"), "w",
                  encoding="utf-8") as f:
            json.dump(data, f)

    def test_first_launch_shows_once_then_never_again(self):
        g = globals_mod.Globals(threading.Event())
        g.on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)
        self.assertEqual(self._seen(), welcome.current_version())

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
        self.assertEqual(self._seen(), welcome.current_version())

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
        self.assertEqual(self._seen(), "")
        self.assertEqual(len(pending), 1)

        self.win.shown = True
        pending[0]()
        self.assertEqual(self.show.call_count, 1)
        self.assertEqual(self._seen(), welcome.current_version())

    def test_legacy_seen_file_shows_again(self):
        """老用户更新前只有 seen=true：更新后要再弹一次并把 version 写上。"""
        self._write_seen({"seen": True})
        globals_mod.Globals(threading.Event()).on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)
        self.assertEqual(self._seen(), welcome.current_version())
        globals_mod.Globals(threading.Event()).on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)

    def test_new_hacking_version_shows_again(self):
        """hacking 发新版本后，已看过旧版本的用户再弹一次。"""
        self._write_seen({"version": "v0.0.1"})
        globals_mod.Globals(threading.Event()).on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)
        self.assertEqual(self._seen(), welcome.current_version())
        globals_mod.Globals(threading.Event()).on_show_main_window(self.win)
        self.assertEqual(self.show.call_count, 1)


if __name__ == "__main__":
    unittest.main()
