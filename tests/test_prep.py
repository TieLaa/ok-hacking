"""准备页决策层的单元测试（2026-11-21）。

不启动游戏、不 OCR：只钉住「模式 × 首局/后续局 × 空/满 × MCP」的决策表。
"""

import os
import sys
import unittest

import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.tasks.training import params  # noqa: E402
from src.tasks.training import prep  # noqa: E402
from src.tasks.training.handlers.entry import EntryHandlers  # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures", "prep")


class FakeTask:
    def __init__(self, mode=prep.MODE_AUTO, round_no=1, mcp=False):
        self.config = {prep.KEY: mode}
        self._round_no = round_no
        self.mcp_driven = mcp
        self.logs = []
        self.info = {}

    def log_info(self, message, notify=False):
        self.logs.append(message)

    def log_debug(self, message, notify=False):
        self.logs.append(message)


class PrepDecisionTest(unittest.TestCase):

    def decide(self, mode=prep.MODE_AUTO, round_no=1, empty=(True,), mcp=False):
        return prep.decide(
            FakeTask(mode, round_no, mcp), "team", list(empty) if empty is not None else None)

    # ---------- 自动选择 ----------
    def test_auto_first_round_always_clicks(self):
        self.assertEqual(self.decide(round_no=1, empty=(True, False)), "auto")
        self.assertEqual(self.decide(round_no=1, empty=(False, False)), "auto")

    def test_auto_later_round(self):
        self.assertEqual(self.decide(round_no=2, empty=(False, True)), "auto")
        self.assertEqual(self.decide(round_no=2, empty=(False, False)), "next")
        self.assertEqual(self.decide(round_no=2, empty=None), "auto")

    # ---------- 半自动 ----------
    def test_semi_waits_on_empty_or_unknown(self):
        self.assertEqual(self.decide(prep.MODE_SEMI, empty=(True,)), "wait")
        self.assertEqual(self.decide(prep.MODE_SEMI, empty=None), "wait")

    def test_semi_full_enters_confirm_then_next(self):
        """半自动：填满先进确认期，确认期走完才 next（2026-12-27 用户口径）。"""
        task = FakeTask(prep.MODE_SEMI)
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")
        # 确认期没过 → 仍然 confirm（不点下一步）
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")
        # 确认期走完 → next
        state = task._prep_wait
        state["full_since"] = state["full_since"] - 999
        self.assertEqual(prep.decide(task, "team", [False, False]), "next")

    def test_semi_single_frame_empty_does_not_cancel_confirm(self):
        """单帧读到空位（图像抖动）不该作废确认期；连续两帧才算改选。"""
        task = FakeTask(prep.MODE_SEMI)
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")
        state = task._prep_wait
        state["full_since"] -= 999          # 确认期早就过了
        # 只有一帧读到空位 → 还是 confirm（不能作废）
        self.assertEqual(prep.decide(task, "team", [True, False]), "confirm")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_CONFIRM)
        # 紧接着又读到填满 → 抖动作废，计时照旧
        self.assertEqual(prep.decide(task, "team", [False, False]), "next")

    def test_semi_two_frames_empty_cancels_confirm(self):
        """连续两帧读到空位 → 认定用户改选，计时作废。"""
        task = FakeTask(prep.MODE_SEMI)
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")
        state = task._prep_wait
        state["full_since"] -= 999
        self.assertEqual(prep.decide(task, "team", [True, False]), "confirm")
        # 第二帧连续读到空位 → 作废
        self.assertEqual(prep.decide(task, "team", [True, False]), "wait")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_WAIT)

    def test_semi_reempty_cancels_confirm(self):
        """确认期里用户改选（槽位又空了）→ 计时作废，回到 wait。

        连续两帧读到空位才认定改选（单帧是图像抖动，见
        `prep.EMPTY_CONFIRM_FRAMES`）。
        """
        task = FakeTask(prep.MODE_SEMI)
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")
        state = task._prep_wait
        state["full_since"] = state["full_since"] - 999
        # 用户改选了 → 空位（第一帧：先记着，计时不动）
        self.assertEqual(prep.decide(task, "team", [True, False]), "confirm")
        # 第二帧连续读到空位 → 认定改选，计时作废
        self.assertEqual(prep.decide(task, "team", [True, False]), "wait")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_WAIT)
        # 重新填满 → 重新计时（不是沿用旧的计时）
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_CONFIRM)
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")

    def test_semi_confirm_uses_params_seconds(self):
        """确认期时长来自 strategy/params.json（prep.full_confirm_seconds）。"""
        task = FakeTask(prep.MODE_SEMI)
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")
        state = task._prep_wait
        # 差一点点没到 → 还是 confirm
        state["full_since"] = state["full_since"] - (params.prep.full_confirm_seconds - 0.2)
        self.assertEqual(prep.decide(task, "team", [False, False]), "confirm")
        # 差够 → next
        state["full_since"] = state["full_since"] - (params.prep.full_confirm_seconds + 0.2)
        self.assertEqual(prep.decide(task, "team", [False, False]), "next")

    def test_semi_zero_seconds_keeps_old_behavior(self):
        """确认期 = 0 → 填满立刻 next（旧行为）。"""
        task = FakeTask(prep.MODE_SEMI)
        original = params.prep.full_confirm_seconds
        params._params["prep"]["full_confirm_seconds"] = 0.0
        try:
            self.assertEqual(prep.decide(task, "team", [False, False]), "next")
        finally:
            params._params["prep"]["full_confirm_seconds"] = original

    def test_semi_is_same_first_and_later(self):
        for round_no in (1, 2, 5):
            self.assertEqual(
                self.decide(prep.MODE_SEMI, round_no=round_no, empty=(True,)),
                "wait")

    # ---------- MCP 覆盖 ----------
    def test_mcp_never_waits(self):
        self.assertEqual(self.decide(prep.MODE_SEMI, empty=(True,), mcp=True), "auto")
        self.assertEqual(self.decide(prep.MODE_SEMI, empty=(False,), mcp=True), "next")
        self.assertEqual(self.decide(prep.MODE_SEMI, empty=None, mcp=True), "auto")

    # ---------- 配置兜底 ----------
    def test_unknown_mode_falls_back_to_auto(self):
        self.assertEqual(prep.mode(FakeTask("不存在")), prep.MODE_AUTO)
        self.assertEqual(prep.mode(FakeTask("")), prep.MODE_AUTO)

    def test_legacy_alias(self):
        self.assertEqual(prep.mode(FakeTask("全自动")), prep.MODE_AUTO)
        # 2026-12-14：预配置模式删除，老存档里的值回落到自动选择。
        self.assertEqual(prep.mode(FakeTask("预配置")), prep.MODE_AUTO)


class PrepActionTask(EntryHandlers):
    """只给 `prep_action` 用的最小任务：不点击、不 OCR。"""

    def __init__(self, frame, mode=prep.MODE_AUTO, round_no=1):
        self.config = {prep.KEY: mode}
        self._round_no = round_no
        self._tick_frame = frame
        self.info = {}
        self.logs = []

    def log_info(self, message, notify=False):
        self.logs.append(message)

    def log_warning(self, message, notify=False):
        self.logs.append(message)


class PrepActionTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.frames = {}
        for name in ("team_empty", "team_full", "note_empty", "note_full",
                     "equipment_empty", "equipment_full"):
            cls.frames[name] = cv2.imread(os.path.join(FIXTURES, name + ".jpg"))

    def test_semi_note_empty_waits(self):
        task = PrepActionTask(self.frames["note_empty"], prep.MODE_SEMI)
        self.assertEqual(task.prep_action("note"), "wait")
        self.assertEqual(prep.waiting_page(task), "note")
        self.assertEqual(task.info.get("prep_wait"), "选择笔记")

    def test_semi_note_full_enters_confirm_then_next(self):
        """半自动填满 → 先确认期，期满才 next 并清掉等待态。"""
        task = PrepActionTask(self.frames["note_full"], prep.MODE_SEMI)
        prep.begin_wait(task, "note")
        self.assertEqual(task.prep_action("note"), "confirm")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_CONFIRM)
        # 确认期走完 → next
        state = task._prep_wait
        state["full_since"] -= 999
        self.assertEqual(task.prep_action("note"), "next")
        self.assertIsNone(prep.waiting_page(task))
        self.assertNotIn("prep_wait", task.info)
        self.assertNotIn("prep_hint", task.info)

    def test_auto_first_round_team_empty_auto(self):
        task = PrepActionTask(self.frames["team_empty"], prep.MODE_AUTO, 1)
        self.assertEqual(task.prep_action("team"), "auto")

    def test_auto_later_round_equipment(self):
        task = PrepActionTask(self.frames["equipment_empty"], prep.MODE_AUTO, 2)
        self.assertEqual(task.prep_action("equipment"), "auto")
        task = PrepActionTask(self.frames["equipment_full"], prep.MODE_AUTO, 2)
        self.assertEqual(task.prep_action("equipment"), "next")


class PrepWaitTest(unittest.TestCase):

    def test_begin_wait_logs_once(self):
        task = FakeTask()
        prep.begin_wait(task, "note")
        prep.begin_wait(task, "note")
        self.assertEqual(prep.waiting_page(task), "note")
        self.assertEqual(len(task.logs), 1)

    def test_switch_page_logs_again(self):
        task = FakeTask()
        prep.begin_wait(task, "team")
        prep.begin_wait(task, "equipment")
        self.assertEqual(prep.waiting_page(task), "equipment")
        self.assertEqual(len(task.logs), 2)

    def test_clear_wait(self):
        task = FakeTask()
        prep.begin_wait(task, "team")
        self.assertEqual(prep.clear_wait(task), "team")
        self.assertIsNone(prep.waiting_page(task))
        self.assertIsNone(prep.clear_wait(task))

    def test_heartbeat(self):
        task = FakeTask()
        state = prep.begin_wait(task, "team")
        self.assertFalse(prep.wait_heartbeat(task, now=state["since"] + 10))
        self.assertTrue(prep.wait_heartbeat(task, now=state["since"] + 31))
        self.assertFalse(prep.wait_heartbeat(task, now=state["since"] + 40))
        self.assertTrue(prep.wait_heartbeat(task, now=state["since"] + 65))

    def test_confirm_phase_is_visible(self):
        """确认期里监控页能看出「已填满，即将推进」。"""
        task = FakeTask(prep.MODE_SEMI)
        prep.decide(task, "team", [False, False])
        self.assertEqual(task.info.get("prep_wait"), "选择队友")
        self.assertIn("已填满", task.info.get("prep_hint", ""))


if __name__ == "__main__":
    unittest.main()
