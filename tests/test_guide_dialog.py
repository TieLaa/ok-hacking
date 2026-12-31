"""监控页新开局引导弹窗（2026-12-30）的界面与阶段测试。

离屏跑：不启动游戏、不 OCR。验证三阶段内容（团队/笔记/器材）、图片素材、
以及 MonitorTab 按 `prep_wait` / `action` 切换与关闭弹窗。
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from src.ui.guide_dialog import GUIDE_DIR, SKIP_SECONDS, GuideOverlay  # noqa: E402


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
        for name in ("team_setup.jpg", "note_guide.jpg", "equip_guide.jpg"):
            path = os.path.join(ROOT, GUIDE_DIR, name)
            self.assertTrue(os.path.exists(path), path)
            self.assertGreater(os.path.getsize(path), 10000)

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

    def test_note_and_equip_stages_show_one_line_caption(self):
        overlay = self._overlay()
        overlay.show_team()
        overlay.set_stage("note")
        self.assertEqual(overlay.stage(), "note")
        self.assertEqual(overlay.caption_label.text(),
                         "进入「选择笔记」页选笔记 ………… (3)")
        self.assertTrue(overlay.start_button.isHidden())
        self.assertTrue(overlay.cancel_button.isHidden())
        self.assertTrue(overlay._panel.testAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertTrue(overlay._skip_timer.isActive())
        self.assertFalse(overlay.image_label.pixmap().isNull())
        # 器材页
        overlay.set_stage("equip")
        self.assertEqual(overlay.stage(), "equip")
        self.assertEqual(overlay.caption_label.text(),
                         "进入「选择器材」页选器材 ………… (3)")
        self.assertTrue(overlay.cancel_button.isHidden())
        self.assertTrue(overlay._panel.testAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertTrue(overlay._skip_timer.isActive())
        self.assertFalse(overlay.image_label.pixmap().isNull())

    def test_note_or_equip_auto_skips_after_3_seconds(self):
        overlay = self._overlay()
        overlay.show_team()
        self.assertFalse(overlay._skip_timer.isActive())
        overlay.set_stage("note")
        self.assertEqual(SKIP_SECONDS, 3)
        self.assertEqual(overlay.caption_label.text(),
                         "进入「选择笔记」页选笔记 ………… (3)")
        overlay._tick_skip()
        self.assertEqual(overlay.caption_label.text(),
                         "进入「选择笔记」页选笔记 ………… (2)")
        overlay._tick_skip()
        self.assertEqual(overlay.caption_label.text(),
                         "进入「选择笔记」页选笔记 ………… (1)")
        self.assertEqual(self.cancelled, [])
        overlay._tick_skip()
        self.assertEqual(self.cancelled, [True])
        self.assertFalse(overlay._skip_timer.isActive())
        overlay.set_stage("team")
        self.assertFalse(overlay._skip_timer.isActive())

    def test_recognizing_stage_then_recognition_switches(self):
        overlay = self._overlay()
        overlay.show_team()
        overlay.show_recognizing()
        self.assertEqual(overlay.stage(), "recognizing")
        self.assertEqual(overlay.caption_label.text(), "正在识别队长和流派…")
        self.assertTrue(overlay.start_button.isHidden())
        self.assertEqual(overlay.cancel_button.text(), "取消")
        self.assertFalse(overlay.image_label.pixmap().isNull())

    def test_click_on_note_or_equip_skips_guide(self):
        """点笔记/器材引导页任意处跳过（只关引导，不停任务）。"""
        class _Ev:
            def accept(self):
                pass

        overlay = self._overlay()
        overlay.show_team()
        overlay.set_stage("note")
        overlay.mousePressEvent(_Ev())
        self.assertEqual(self.cancelled, [True])
        self.cancelled.clear()
        overlay.set_stage("equip")
        overlay.mousePressEvent(_Ev())
        self.assertEqual(self.cancelled, [True])
        self.cancelled.clear()
        overlay.set_stage("team")
        overlay.mousePressEvent(_Ev())       # 选择队友页还没点开始，不跳过
        self.assertEqual(self.cancelled, [])

    def test_escape_can_close_running_stage(self):
        """启动失败/卡住时按 Esc 也能关掉弹窗，不把主窗口锁死。"""
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        overlay = self._overlay()
        overlay.show_team()
        overlay.set_stage("note")
        overlay.keyPressEvent(QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Escape,
            Qt.KeyboardModifier.NoModifier))
        self.assertEqual(self.cancelled, [True])


class _FakeGuide:
    def __init__(self):
        self.visible = False
        self.stage = "team"
        self.stage_history = []

    def show_team(self):
        self.visible = True
        self.stage = "team"

    def set_stage(self, stage):
        self.stage = stage
        self.stage_history.append(stage)

    def isVisible(self):
        return self.visible

    def hide(self):
        self.visible = False


class MonitorGuideSyncTest(unittest.TestCase):
    """MonitorTab 按准备页等待与动作切换弹窗、确认编队后关闭。"""

    @classmethod
    def setUpClass(cls):
        cls.app = _app()

    def _tab(self, stage="note"):
        from src.ui.MonitorTab import MonitorTab
        tab = MonitorTab.__new__(MonitorTab)
        tab._guide_dialog = _FakeGuide()
        tab._guide_dialog.visible = True
        tab._guide_dialog.stage = stage
        tab._guide_stage = stage
        tab._guide_seen_active = False
        tab._guide_seen_progress = False
        return tab

    @staticmethod
    def _data(**over):
        data = {"action": "入口 · team", "prep_wait": "", "captain": "",
                "style_choice": "未选择", "training_enabled": True,
                "training_active": True, "state": "running"}
        data.update(over)
        return data

    def test_recognizing_waits_for_progress_before_note(self):
        """点【开始】后先识别中；看到流程页（写回下拉）才切笔记/器材。"""
        tab = self._tab("recognizing")
        # 残留的上一局 confirm_team 不算进度，也不关闭
        tab._sync_guide(self._data(action="入口 · confirm_team", captain="",
                                   style_choice="未选择"))
        self.assertEqual(tab._guide_stage, "recognizing")
        self.assertFalse(tab._guide_seen_progress)
        self.assertTrue(tab._guide_dialog.isVisible())
        # 看到选择队友页（已写回下拉）→ 切到笔记引导
        tab._sync_guide(self._data(action="入口 · team", captain="野上泷",
                                   style_choice="商店流"))
        self.assertEqual(tab._guide_stage, "note")
        self.assertEqual(tab._guide_dialog.stage, "note")

    def test_recognizing_switches_directly_to_equip_when_fast(self):
        """手快跳过笔记页：首个流程动作就是器材页也能直接切到器材。"""
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="入口 · equipment", prep_wait=""))
        self.assertEqual(tab._guide_stage, "equip")
        self.assertEqual(tab._guide_dialog.stage, "equip")

    def test_handover_calendar_recognition_closes_guide_when_done(self):
        """中途接手（日历识别队长）：识别中保持提示，识别完直接关弹窗。

        2026-12-30 用户反馈：中途接手点【开始】走日历识别，识别完成后
        弹窗一直卡在「正在识别队长和流派…」（当前局在训练页，没有笔记/器材引导）。
        """
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="训练 · training_day",
                                   style_pending=True))
        self.assertTrue(tab._guide_dialog.isVisible())
        self.assertEqual(tab._guide_stage, "recognizing")
        tab._sync_guide(self._data(action="训练 · training_day",
                                   style_pending=False))
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertIsNone(tab._guide_stage)

    def test_handover_recognition_into_note_page_still_shows_note_guide(self):
        """中途接手识别完正好停在准备页：仍按流程切到笔记引导。"""
        tab = self._tab("recognizing")
        tab._sync_guide(self._data(action="准备页 · note_select",
                                   prep_wait="选择笔记", style_pending=True))
        self.assertEqual(tab._guide_dialog.stage, "note")
        tab._sync_guide(self._data(action="准备页 · note_select",
                                   prep_wait="选择笔记", style_pending=False))
        self.assertTrue(tab._guide_dialog.isVisible())
        self.assertEqual(tab._guide_dialog.stage, "note")

    def test_switches_note_to_equipment_by_prep_wait(self):
        tab = self._tab("note")
        tab._sync_guide(self._data(action="入口 · team", captain="野上泷",
                                   style_choice="扭蛋流"))
        self.assertTrue(tab._guide_seen_progress)
        tab._sync_guide(self._data(action="入口 · note_select",
                                   prep_wait="选择笔记"))
        self.assertEqual(tab._guide_stage, "note")
        tab._sync_guide(self._data(action="入口 · equipment",
                                   prep_wait="选择器材"))
        self.assertEqual(tab._guide_stage, "equip")
        self.assertEqual(tab._guide_dialog.stage, "equip")
        self.assertTrue(tab._guide_dialog.isVisible())

    def test_closes_at_confirm_team(self):
        tab = self._tab("equip")
        tab._sync_guide(self._data(action="入口 · equipment"))
        self.assertTrue(tab._guide_dialog.isVisible())
        tab._sync_guide(self._data(action="入口 · confirm_team"))
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertIsNone(tab._guide_stage)

    def test_stale_confirm_before_progress_does_not_close(self):
        """刚点弹窗【开始】时 info["action"] 可能还是上一局的 confirm_team。"""
        tab = self._tab("note")
        tab._sync_guide(self._data(action="入口 · confirm_team"))
        self.assertTrue(tab._guide_dialog.isVisible())
        self.assertFalse(tab._guide_seen_progress)

    def test_switches_to_equipment_by_action_when_lazy_on(self):
        """懒鬼开时没有 prep_wait，靠 handler 动作从笔记页切到器材页。"""
        tab = self._tab("note")
        tab._sync_guide(self._data(action="入口 · team", prep_wait="",
                                   training_enabled=True))
        self.assertEqual(tab._guide_stage, "note")
        tab._sync_guide(self._data(action="入口 · equipment", prep_wait="",
                                   training_enabled=True))
        self.assertEqual(tab._guide_stage, "equip")
        self.assertEqual(tab._guide_dialog.stage, "equip")

    def test_stale_equipment_before_task_active_does_not_switch(self):
        tab = self._tab("note")
        tab._sync_guide(self._data(action="入口 · equipment", prep_wait="",
                                   training_enabled=False,
                                   training_active=False, state="idle"))
        self.assertEqual(tab._guide_stage, "note")
        self.assertFalse(tab._guide_seen_progress)

    def test_closes_when_task_stops_after_running(self):
        tab = self._tab("note")
        tab._sync_guide(self._data(action="入口 · team", training_enabled=True))
        self.assertTrue(tab._guide_seen_active)
        tab._sync_guide(self._data(action="入口 · team", training_enabled=False,
                                   training_active=False, state="idle"))
        self.assertFalse(tab._guide_dialog.isVisible())


if __name__ == "__main__":
    unittest.main()
