"""每局训练结果记录/汇总的单元测试（2026-11-21）。"""

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.tasks.training import results  # noqa: E402


class FakeTask:

    def __init__(self, mcp=False, with_results=True):
        self.config = {"目标分": 9000}
        self.mcp_driven = mcp
        self._round_no = 1
        self._style_name = "望月透"
        self.logs = []
        self.alerts = []
        if with_results:
            self._run_results = []

    def configured_captain(self):
        return "望月透"

    def log_info(self, message, notify=False):
        self.logs.append(message)

    def log_warning(self, message, notify=False):
        self.logs.append(message)

    def alert(self, title, text):
        self.alerts.append((title, text))


class ResultsTest(unittest.TestCase):

    def test_record_and_update_same_round(self):
        task = FakeTask()
        results.begin_run(task)
        results.record(task, 7000, "S", persist=False)
        results.record(task, 7100, "SS", persist=False)
        self.assertEqual(len(task._run_results), 1)
        item = task._run_results[0]
        self.assertEqual(item["score"], 7100)
        self.assertEqual(item["rating"], "SS")
        self.assertEqual(item["target"], 9000)
        self.assertFalse(item["met"])

    def test_record_persists_immediately(self):
        """每局立刻落盘：关窗口/进程退出不丢已完成局。"""
        task = FakeTask()
        results.begin_run(task)
        with tempfile.TemporaryDirectory() as folder:
            task._results_folder = folder
            results.record(task, 7000, "S")
            path = os.path.join(
                folder, f"training_results_{task._results_run_id}.json")
            self.assertTrue(os.path.exists(path))
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["results"][0]["score"], 7000)
            self.assertEqual(data["results"][0]["rating"], "S")

    def test_two_rounds_and_summary(self):
        task = FakeTask()
        results.begin_run(task)
        task._round_no = 1
        results.record(task, 7000, "S", persist=False)
        task._round_no = 2
        results.record(task, 9100, persist=False)
        self.assertTrue(task._run_results[1]["met"])
        text = results.summary_text(task)
        self.assertIn("第1局", text)
        self.assertIn("第2局", text)
        self.assertIn("未达标", text)
        self.assertIn("达标", text)

    def test_finish_writes_files_and_alerts_once(self):
        """收尾弹一次常驻提示（不自动关闭）；第二次收尾不再弹。"""
        sent = []
        from src.ui import toast_center
        from ok.core.events import communicate
        with communicate.notification.subscribed(lambda *a: sent.append(a)):
            task = FakeTask()
            results.begin_run(task)
            results.record(task, 9100, "SS", persist=False)
            with tempfile.TemporaryDirectory() as folder:
                paths = results.finish_run(task, folder=folder)
                self.assertEqual(len(sent), 1)
                self.assertTrue(toast_center.is_sticky(sent[0][1]),
                                "训练结果提示必须常驻")
                self.assertIn("训练结果", sent[0][1])
                self.assertIn(folder, sent[0][0])
                self.assertTrue(os.path.exists(paths[0]))
                self.assertTrue(os.path.exists(paths[1]))
                with open(paths[0], encoding="utf-8") as f:
                    data = json.load(f)
                self.assertEqual(data["results"][0]["score"], 9100)
                self.assertEqual(data["results"][0]["rating"], "SS")
                results.finish_run(task, folder=folder)
                self.assertEqual(len(sent), 1)

    def test_mcp_no_alert(self):
        task = FakeTask(mcp=True)
        results.begin_run(task)
        results.record(task, 9100, persist=False)
        with tempfile.TemporaryDirectory() as folder:
            results.finish_run(task, folder=folder)
        self.assertEqual(task.alerts, [])

    def test_empty_run_no_alert(self):
        task = FakeTask()
        results.begin_run(task)
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(results.finish_run(task, folder=folder))
        self.assertEqual(task.alerts, [])

    def test_toasts_are_centered(self):
        """2026-12-24：提示整体垂直居中，不再从标题栏下方往下排。"""
        from src.ui import toast_center

        class Toast:
            def __init__(self, h):
                self.h = h

            def isVisible(self):
                return True

            def height(self):
                return self.h

            def width(self):
                return 100

            pos = None

            def move(self, x, y):
                self.pos = (x, y)

        class Host:
            SPACING = 8
            top_margin = 16
            toasts = [Toast(50), Toast(30)]

            class window:
                width = staticmethod(lambda: 800)
                height = staticmethod(lambda: 600)

        host = Host()
        toast_center._center_layout(host)
        # 总高 50+8+30=88 → 起点 (600-88)//2=256
        self.assertEqual(host.toasts[0].pos, (350, 256))
        self.assertEqual(host.toasts[1].pos, (350, 314))
        # 窗口太矮时贴顶
        Host.window.height = staticmethod(lambda: 40)
        toast_center._center_layout(host)
        self.assertEqual(host.toasts[0].pos[1], 16)

    def test_toast_click_anywhere_closes(self):
        """2027-01-01：点提示标签内容任意处即可关闭，不必去点小 X。"""
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QWidget
        from ok.ui.qt.kit import feedback
        from src.ui import toast_center

        app = QApplication.instance() or QApplication([])
        toast_center.install()
        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        toast = feedback.show_toast(parent, "消息内容", "标题", duration=0)
        app.processEvents()
        QTest.mouseClick(toast.message_label, Qt.MouseButton.LeftButton)
        app.processEvents()
        self.assertTrue(toast.isHidden(), "点标签文字区域应关闭提示")

    def test_recent_returns_newest_first_across_runs(self):
        """「最近训练」卡的数据：跨 run 读文件，最新的局排最前。"""
        with tempfile.TemporaryDirectory() as folder:
            for run_id, rounds in (
                    ("20260101-100000", [
                        {"round": 1, "captain": "甲", "score": 7000,
                         "at": "2026-01-01 10:10:00"},
                        {"round": 2, "captain": "甲", "score": 7100,
                         "at": "2026-01-01 10:20:00"},
                    ]),
                    ("20260102-100000", [
                        {"round": 1, "captain": "乙", "score": 9000,
                         "at": "2026-01-02 10:10:00"},
                    ])):
                path = os.path.join(folder, f"training_results_{run_id}.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"run_id": run_id, "results": rounds}, f)
                os.utime(path, (int(run_id[:8]) * 100000,
                                int(run_id[:8]) * 100000))

            rows = results.recent(3, folder=folder)

        self.assertEqual([r["score"] for r in rows], [9000, 7100, 7000])

    def test_quickmatch_without_results_is_ignored(self):
        task = FakeTask(with_results=False)
        self.assertIsNone(results.record(task, 9100, persist=False))


if __name__ == "__main__":
    unittest.main()
