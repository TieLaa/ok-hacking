"""准备页决策层的单元测试（2026-12-30：懒鬼开关；队友页不再自动选择/等待）。

不启动游戏、不 OCR：只钉住「懒鬼开关 × 页面 × 空/满 × MCP」的决策表。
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
    def __init__(self, lazy=prep.DEFAULT, round_no=1, mcp=False):
        self.config = {prep.KEY: lazy}
        self._round_no = round_no
        self.mcp_driven = mcp
        self.logs = []
        self.info = {}

    def log_info(self, message, notify=False):
        self.logs.append(message)

    def log_debug(self, message, notify=False):
        self.logs.append(message)


class PrepDecisionTest(unittest.TestCase):

    def decide(self, lazy=prep.DEFAULT, round_no=1, empty=(True,),
               mcp=False, page="note"):
        return prep.decide(
            FakeTask(lazy, round_no, mcp), page,
            list(empty) if empty is not None else None)

    # ---------- 队友页：一律下一步 ----------
    def test_team_always_next(self):
        for lazy in (False, True):
            for empty in ((True,), (False, False), None):
                self.assertEqual(
                    self.decide(lazy=lazy, empty=empty, page="team"), "next")
        self.assertEqual(
            self.decide(lazy=False, empty=None, mcp=True, page="team"), "next")

    # ---------- 懒鬼模式开 ----------
    def test_lazy_on_note_equipment_auto_when_empty(self):
        for page in ("note", "equipment"):
            self.assertEqual(
                self.decide(lazy=True, empty=(True,), page=page), "auto")
            self.assertEqual(
                self.decide(lazy=True, empty=None, page=page), "auto")

    def test_lazy_on_always_clicks_auto_select(self):
        for page in ("note", "equipment"):
            self.assertEqual(
                self.decide(lazy=True, empty=(False, False), page=page), "auto")

    # ---------- 懒鬼模式关（默认）：手动等用户 ----------
    def test_default_off_waits_on_empty_or_unknown(self):
        self.assertEqual(prep.DEFAULT, False)
        for page in ("note", "equipment"):
            self.assertEqual(
                self.decide(lazy=False, empty=(True,), page=page), "wait")
            self.assertEqual(
                self.decide(lazy=False, empty=None, page=page), "wait")

    def test_manual_full_enters_confirm_then_next(self):
        task = FakeTask(False)
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")
        # 确认期没过 → 仍然 confirm（不点下一步）
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")
        state = task._prep_wait
        state["full_since"] = state["full_since"] - 999
        self.assertEqual(prep.decide(task, "note", [False, False]), "next")

    def test_single_frame_empty_does_not_cancel_confirm(self):
        """单帧读到空位（图像抖动）不该作废确认期；连续两帧才算改选。"""
        task = FakeTask(False)
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")
        state = task._prep_wait
        state["full_since"] -= 999          # 确认期早就过了
        # 只有一帧读到空位 → 还是 confirm（不能作废）
        self.assertEqual(prep.decide(task, "note", [True, False]), "confirm")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_CONFIRM)
        # 紧接着又读到填满 → 抖动作废，计时照旧
        self.assertEqual(prep.decide(task, "note", [False, False]), "next")

    def test_two_frames_empty_cancels_confirm(self):
        """连续两帧读到空位 → 认定用户改选，计时作废。"""
        task = FakeTask(False)
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")
        state = task._prep_wait
        state["full_since"] -= 999
        self.assertEqual(prep.decide(task, "note", [True, False]), "confirm")
        # 第二帧连续读到空位 → 作废
        self.assertEqual(prep.decide(task, "note", [True, False]), "wait")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_WAIT)

    def test_reempty_cancels_confirm(self):
        """确认期里用户改选（槽位又空了）→ 计时作废，回到 wait。"""
        task = FakeTask(False)
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")
        state = task._prep_wait
        state["full_since"] = state["full_since"] - 999
        # 用户改选了 → 空位（第一帧：先记着，计时不动）
        self.assertEqual(prep.decide(task, "note", [True, False]), "confirm")
        # 第二帧连续读到空位 → 认定改选，计时作废
        self.assertEqual(prep.decide(task, "note", [True, False]), "wait")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_WAIT)
        # 重新填满 → 重新计时（不是沿用旧的计时）
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")
        self.assertEqual(prep.waiting_phase(task), prep.PHASE_CONFIRM)
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")

    def test_confirm_uses_params_seconds(self):
        """确认期时长来自 strategy/params.json（prep.full_confirm_seconds）。"""
        task = FakeTask(False)
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")
        state = task._prep_wait
        # 差一点点没到 → 还是 confirm
        state["full_since"] = state["full_since"] - (
            params.prep.full_confirm_seconds - 0.2)
        self.assertEqual(prep.decide(task, "note", [False, False]), "confirm")
        # 差够 → next
        state["full_since"] = state["full_since"] - (
            params.prep.full_confirm_seconds + 0.2)
        self.assertEqual(prep.decide(task, "note", [False, False]), "next")

    def test_zero_seconds_keeps_old_behavior(self):
        """确认期 = 0 → 填满立刻 next（旧行为）。"""
        task = FakeTask(False)
        original = params.prep.full_confirm_seconds
        params._params["prep"]["full_confirm_seconds"] = 0.0
        try:
            self.assertEqual(prep.decide(task, "note", [False, False]), "next")
        finally:
            params._params["prep"]["full_confirm_seconds"] = original

    # ---------- MCP 覆盖 ----------
    def test_mcp_never_waits(self):
        self.assertEqual(
            self.decide(lazy=False, empty=(True,), mcp=True), "auto")
        self.assertEqual(
            self.decide(lazy=False, empty=(False,), mcp=True), "next")
        self.assertEqual(
            self.decide(lazy=False, empty=None, mcp=True), "auto")

    # ---------- 配置兜底 ----------
    def test_lazy_switch_parsing(self):
        self.assertFalse(prep.lazy(FakeTask(False)))
        self.assertTrue(prep.lazy(FakeTask(True)))
        self.assertTrue(prep.lazy(FakeTask("开")))
        self.assertTrue(prep.lazy(FakeTask("true")))
        self.assertFalse(prep.lazy(FakeTask("关")))
        self.assertFalse(prep.lazy(FakeTask("不存在")))
        self.assertFalse(prep.lazy(type("T", (), {"config": None})()))


class PrepActionTask(EntryHandlers):
    """只给 `prep_action` 用的最小任务：不点击、不 OCR。"""

    def __init__(self, frame, lazy=prep.DEFAULT, round_no=1):
        self.config = {prep.KEY: lazy}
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

    def test_manual_note_empty_waits(self):
        task = PrepActionTask(self.frames["note_empty"], False)
        self.assertEqual(task.prep_action("note"), "wait")
        self.assertEqual(prep.waiting_page(task), "note")
        self.assertEqual(task.info.get("prep_wait"), "选择笔记")

    def test_manual_note_full_enters_confirm_then_next(self):
        """手动模式填满 → 先确认期，期满才 next 并清掉等待态。"""
        task = PrepActionTask(self.frames["note_full"], False)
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

    def test_team_always_next(self):
        task = PrepActionTask(self.frames["team_empty"], False, 1)
        self.assertEqual(task.prep_action("team"), "next")

    def test_lazy_note_equipment_empty_auto(self):
        task = PrepActionTask(self.frames["equipment_empty"], True, 2)
        self.assertEqual(task.prep_action("equipment"), "auto")

    def test_lazy_note_equipment_full_auto(self):
        task = PrepActionTask(self.frames["equipment_full"], True, 2)
        self.assertEqual(task.prep_action("equipment"), "auto")


class PrepWaitTest(unittest.TestCase):

    def test_begin_wait_logs_once(self):
        task = FakeTask()
        prep.begin_wait(task, "note")
        prep.begin_wait(task, "note")
        self.assertEqual(prep.waiting_page(task), "note")
        self.assertEqual(len(task.logs), 1)

    def test_switch_page_logs_again(self):
        task = FakeTask()
        prep.begin_wait(task, "note")
        prep.begin_wait(task, "equipment")
        self.assertEqual(prep.waiting_page(task), "equipment")
        self.assertEqual(len(task.logs), 2)

    def test_clear_wait(self):
        task = FakeTask()
        prep.begin_wait(task, "note")
        self.assertEqual(prep.clear_wait(task), "note")
        self.assertIsNone(prep.waiting_page(task))
        self.assertIsNone(prep.clear_wait(task))

    def test_heartbeat(self):
        task = FakeTask()
        state = prep.begin_wait(task, "note")
        self.assertFalse(prep.wait_heartbeat(task, now=state["since"] + 10))
        self.assertTrue(prep.wait_heartbeat(task, now=state["since"] + 31))
        self.assertFalse(prep.wait_heartbeat(task, now=state["since"] + 40))
        self.assertTrue(prep.wait_heartbeat(task, now=state["since"] + 65))

    def test_confirm_phase_is_visible(self):
        """确认期里监控页能看出「已填满，即将推进」。"""
        task = FakeTask(False)
        prep.decide(task, "note", [False, False])
        self.assertEqual(task.info.get("prep_wait"), "选择笔记")
        self.assertIn("已填满", task.info.get("prep_hint", ""))


if __name__ == "__main__":
    unittest.main()
