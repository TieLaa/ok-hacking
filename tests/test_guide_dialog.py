"""监控页新开局引导弹窗（2026-12-30）的界面与阶段测试。

离屏跑：不启动游戏、不 OCR。验证初始「选择队友」引导图 + 「正在识别队长和流派…」
阶段，以及 MonitorTab 在写回下拉/进入流程后自动关闭弹窗（不再有笔记/器材引导页）。
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from src.ui.guide_dialog import GUIDE_DIR, GuideOverlay  # noqa: E402


def _app():
    return QApplication.instance() or QApplication([])


class GuideOverlayTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def _overlay(self):
        self.parent = QWidget()
        self.parent.resize(900, 800)
        self.parent.show()
        self.app.processEvents()
        self.started, self.cancelled = [], []
        overlay = GuideOverlay(self.parent,
                               on_start=lambda: self.started.append(True),
                               on_cancel=lambda: self.cancelled.append(True))
        self.addCleanup(self.parent.deleteLater)
        self.addCleanup(overlay.deleteLater)
        return overlay

    def test_assets_exist(self):
        for name in ("team_setup.jpg",):
            path = os.path.join(ROOT, GUIDE_DIR, name)
            self.assertTrue(os.path.exists(path), path)
            self.assertGreater(os.path.getsize(path), 10000)
        # 笔记/器材引导页已删除（2026-12-31 用户口径）
        for name in ("note_guide.jpg", "equip_guide.jpg"):
            self.assertFalse(os.path.exists(os.path.join(ROOT, GUIDE_DIR, name)))

    def test_team_stage_shows_image_caption_and_buttons(self):
        overlay = self._overlay()
        overlay.show_team()
        self.assertTrue(overlay.isVisible())
        self.assertEqual(overlay.stage(), "team")
        self.assertEqual(overlay.caption_label.text(),
                         "在能点开「日历」的位置，或者配置好「队友/笔记/器材」后回到「休息室」页面，然后点「开始」进行识别")
        self.assertTrue(overlay.start_button.isVisible())
        self.assertTrue(overlay.cancel_button.isVisible())
        self.assertFalse(overlay.image_label.pixmap().isNull())
        # 点【开始】通知 MonitorTab；点【取消】通知取消
        overlay.start_button.click()
        self.assertEqual(self.started, [True])
        self.assertEqual(overlay.stage(), "team")      # 阶段由 MonitorTab 切
        overlay.cancel_button.click()
        self.assertEqual(self.cancelled, [True])

    def test_recognizing_stage_shows_one_line_caption(self):
        overlay = self._overlay()
        overlay.show_team()
        overlay.show_recognizing()
        self.assertEqual(overlay.stage(), "recognizing")
        self.assertEqual(overlay.caption_label.text(), "正在识别队长和流派…")
        self.assertTrue(overlay.start_button.isHidden())
        self.assertEqual(overlay.cancel_button.text(), "取消")
        self.assertFalse(overlay.image_label.pixmap().isNull())

    def test_escape_can_close_running_stage(self):
        """启动失败/卡住时按 Esc 也能关掉弹窗，不把主窗口锁死。"""
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        overlay = self._overlay()
        overlay.show_team()
        overlay.show_recognizing()
        overlay.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Escape,
            Qt.KeyboardModifier.NoModifier))
        self.assertEqual(self.cancelled, [True])


class _FakeGuide:
    def __init__(self):
        self.visible = False
        self.stage = "team"

    def show_team(self):
        self.visible = True
        self.stage = "team"

    def isVisible(self):
        return self.visible

    def hide(self):
        self.visible = False


class MonitorGuideSyncTest(unittest.TestCase):
    """MonitorTab 在识别写回/进入流程后关闭弹窗（不再切笔记/器材引导页）。"""

    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def _tab(self, stage="recognizing"):
        from src.ui.MonitorTab import MonitorTab
        tab = MonitorTab.__new__(MonitorTab)
        tab._guide_dialog = _FakeGuide()
        tab._guide_dialog.visible = True
        tab._guide_dialog.stage = stage
        tab._guide_stage = stage
        tab._guide_seen_active = False
        tab._guide_seen_progress = False
        tab._guide_handover = False
        return tab

    @staticmethod
    def _data(**over):
        data = {"action": "入口 · team", "prep_wait": "", "captain": "",
                "style_choice": "未选择", "training_enabled": True,
                "training_active": True, "state": "running"}
        data.update(over)
        return data

    def test_recognizing_waits_for_progress_before_close(self):
        """点【开始】后先识别中；残留的上一局动作不关，看到本局流程页才关。"""
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="入口 · confirm_team", captain="",
                                   style_choice="未选择"))
        self.assertEqual(tab._guide_stage, "recognizing")
        self.assertFalse(tab._guide_seen_progress)
        self.assertTrue(tab._guide_dialog.isVisible())
        tab._sync_guide(self._data(action="入口 · team", captain="野上泷",
                                   style_choice="商店流"))
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertIsNone(tab._guide_stage)

    def test_recognizing_closes_directly_on_equipment_when_fast(self):
        """手快跳过笔记页：首个流程动作就是器材页也直接关闭。"""
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="入口 · equipment", prep_wait=""))
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertIsNone(tab._guide_stage)

    def test_handover_calendar_recognition_closes_guide_when_done(self):
        """中途接手（日历识别队长）：识别中保持提示，识别完直接关弹窗。"""
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="训练 · training_day",
                                   style_pending=True))
        self.assertTrue(tab._guide_dialog.isVisible())
        self.assertEqual(tab._guide_stage, "recognizing")
        tab._sync_guide(self._data(action="训练 · training_day",
                                   style_pending=False))
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertIsNone(tab._guide_stage)

    def test_note_page_also_closes_guide_immediately(self):
        """到达选择笔记页也直接关（去掉笔记/器材引导页）。"""
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="准备页 · note_select",
                                   prep_wait="选择笔记", style_pending=True))
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertIsNone(tab._guide_stage)

    def test_stale_equipment_before_task_active_does_not_close(self):
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="入口 · equipment", prep_wait="",
                                   training_enabled=False,
                                   training_active=False, state="idle"))
        self.assertTrue(tab._guide_dialog.isVisible())
        self.assertEqual(tab._guide_stage, "recognizing")
        self.assertFalse(tab._guide_seen_progress)

    def test_closes_when_task_stops_after_running(self):
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="空闲", training_enabled=True,
                                   training_active=True))
        self.assertTrue(tab._guide_seen_active)
        tab._sync_guide(self._data(action="空闲", training_enabled=False,
                                   training_active=False, state="idle"))
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertIsNone(tab._guide_stage)


if __name__ == "__main__":
    unittest.main()
