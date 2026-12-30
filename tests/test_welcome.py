"""欢迎说明的文案与首见标记（界面构造在 GUI 里，这里只测纯逻辑）。"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.ui import welcome  # noqa: E402


class WelcomeTest(unittest.TestCase):
    def test_text_covers_first_run_pitfalls(self):
        text = welcome.welcome_message()
        for word in ("ADB", "Ipc", "Unity", "独占前台", "最小化", "流派", "队长",
                     "懒鬼模式", "训练代码", "连续刷至", "自动重开",
                     "全国大赛", "满星通关", "Tasks", "Log"):
            self.assertIn(word, text)

    def test_due_until_current_version_marked(self):
        state = {}
        self.assertTrue(welcome.welcome_due(state))
        welcome.mark_welcome_done(state)
        self.assertEqual(state["version"], welcome.current_version())
        self.assertFalse(welcome.welcome_due(state))
        self.assertTrue(welcome.welcome_due({"version": "old-version"}))
        self.assertTrue(welcome.welcome_due({"seen": True}))  # 旧版只记 seen 的文件要再弹

    def test_about_entry_ignores_window_without_about_tab(self):
        welcome.add_about_entry(object(), lambda: None)  # 不应抛异常


if __name__ == '__main__':
    unittest.main()
