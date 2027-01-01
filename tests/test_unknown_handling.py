"""未知内容的分版处理（2026-12-31 用户口径）。

主人口令：**两版都停**，只是提示不同：
- **开发版**：挂起**等待推理** —— 清单补上后自动继续；
- **安装版**：**暂停 + 提示手动前进**，等适配更新（没人能做推理）。

（旧做法：安装版只弹提示然后跳过继续 → 会买错卡/丢卡，已改。）
"""

import inspect
import unittest
from unittest import mock


class FakeTask:
    """跟真实 `BaseTask` 对齐：`pause()` 是**无参**的，`paused` 是只读 property。

    （2026-12-31：原来写 `pause(self, flag=True)`，签名和真实框架不一致，
    把「`_pause` 调 `task.pause(True)` 抛 TypeError」这个 bug 掩盖了。）
    """

    def __init__(self, mcp=False):
        self.logs = []
        self.notes = []
        self._paused = False
        self.pause_calls = []
        self._winter_wait = None
        self.mcp_driven = mcp
        # `winter_review.guard_active` 的两个前提：真实运行 + 雪原赛季
        self._winter_guard = True

    def log_info(self, msg, **kw):
        self.logs.append(msg)

    log_warning = log_info
    log_error = log_info
    log_debug = log_info

    def ui_note(self, event, detail, result=""):
        self.notes.append((event, detail, result))

    def pause(self):
        self.pause_calls.append(())
        self._paused = True

    @property
    def paused(self):
        return self._paused


class UnknownHandlingByBuild(unittest.TestCase):

    def _guard(self, task, kind="gacha", name="极寒苦行"):
        """跑一次 guard_unknown（`guard_active` 需要雪原赛季 → mock 掉）。"""
        from src.tasks.training import winter_review
        with mock.patch.object(winter_review, "guard_active", return_value=True):
            return winter_review.guard_unknown(task, kind, name, [])

    def test_shop_wait_resolves_via_fragment_candidates(self):
        """残名挂起「超·白神特制饮」→ 详情标题全名「超·白神特制饮料」已登记 → 自动解除。"""
        from src.tasks.training.flow import TrainingFlowMixin

        class Task(FakeTask):
            def sleep(self, t):
                pass

        task = Task()
        task._winter_wait = {"kind": "shop", "name": "超·白神特制饮",
                             "since": 0, "last_log": 0}
        self.assertFalse(TrainingFlowMixin._winter_waiting(task, 0.5))
        self.assertIsNone(task._winter_wait)
        self.assertIn("冬季推理已补齐", "".join(task.logs))

    def test_shop_wait_keeps_waiting_for_unregistered_fragment(self):
        from src.tasks.training.flow import TrainingFlowMixin

        class Task(FakeTask):
            def sleep(self, t):
                pass

        task = Task()
        task._winter_wait = {"kind": "shop", "name": "完全不存在的残名",
                             "since": 0, "last_log": 0}
        self.assertTrue(TrainingFlowMixin._winter_waiting(task, 0.5))
        self.assertIsNotNone(task._winter_wait)

    def test_install_pauses_and_prompts_manual(self):
        """安装版：暂停 + 提示手动前进（等适配），不再「跳过继续」。"""
        from src.tasks.training import winter_review
        with mock.patch.object(winter_review.config_spec, "is_dev_build",
                               return_value=False), \
                mock.patch.object(winter_review, "record_unknown",
                                  return_value={"name": "X"}), \
                mock.patch.object(winter_review, "notify_install_unknown",
                                  wraps=winter_review.notify_install_unknown) as notified:
            task = FakeTask()
            self._guard(task)
            notified.assert_called_once()
            self.assertTrue(task.paused, "安装版必须暂停")
            self.assertEqual(task.pause_calls, [()])

    def test_dev_waits_for_reasoning_without_pausing(self):
        """开发版：挂起等推理（清单补上后自动继续），不暂停。"""
        from src.tasks.training import winter_review
        with mock.patch.object(winter_review.config_spec, "is_dev_build",
                               return_value=True), \
                mock.patch.object(winter_review, "record_unknown",
                                  return_value={"name": "X"}), \
                mock.patch.object(winter_review, "request_wait") as rw:
            task = FakeTask()
            self.assertTrue(self._guard(task))
            rw.assert_called_once()
            self.assertFalse(task.paused, "开发版不暂停，等推理自动继续")

    def test_mcp_only_logs(self):
        """MCP：只记日志，不暂停（不能卡住自动化）。"""
        from src.tasks.training import winter_review
        with mock.patch.object(winter_review.config_spec, "is_dev_build",
                               return_value=False), \
                mock.patch.object(winter_review, "record_unknown",
                                  return_value={"name": "X"}):
            task = FakeTask(mcp=True)
            self._guard(task)
            self.assertFalse(task.paused)
            self.assertTrue(any("只提示" in l for l in task.logs), task.logs)

    def test_install_pause_text_says_manual_advance(self):
        """安装版提示文案要说「暂停 + 手动前进 + 等适配」。"""
        from src.tasks.training import winter_review
        with mock.patch.object(winter_review.config_spec, "is_dev_build",
                               return_value=False), \
                mock.patch.object(winter_review, "record_unknown",
                                  return_value={"name": "X"}):
            task = FakeTask()
            self._guard(task)
            joined = " ".join(task.logs)
            self.assertIn("已暂停", joined)
            self.assertIn("手动推进", joined)


class GachaPageEvidenceTest(unittest.TestCase):
    """2026-12-31 用户口径：每局**第一次**扭蛋页无条件存一张原图。

    起因：主人说「闪一下就跳过了，你没存证」—— 以前只有「未收录的卡」
    才存证，已收录的卡不留任何痕迹，出问题只能靠 OCR 文本反推列归属。
    """

    class FakeTask:
        def __init__(self):
            self.dump_calls = []
            self._gacha_page_dumped = False
            self.logs = []

        def dump_unmark(self, texts, tag, cards=None, picked=None, note=""):
            self.dump_calls.append((tag, note))
            return "/tmp/x"

        def log_debug(self, msg, **kw):
            pass

        def log_info(self, msg, **kw):
            pass

    @staticmethod
    def _card(name, quality, price):
        return {"name": name, "quality": quality, "price": price}

    def test_first_page_only_dumps_once(self):
        from src.tasks.training.handlers.weekend import WeekendHandlers
        task = self.FakeTask()
        cards = [self._card("以寒淬骨", "紫", 80)]
        for _ in range(3):
            WeekendHandlers.dump_gacha_page_once(task, [], cards)
        self.assertEqual(len(task.dump_calls), 1, "只存第一次")
        self.assertEqual(task.dump_calls[0][0], "gacha_page")
        self.assertIn("以寒淬骨", task.dump_calls[0][1])

    def test_flag_reset_each_round(self):
        """跨局要重置（否则第二局就不存了）。"""
        from src.tasks.training.flow import TrainingFlowMixin
        self.assertIn("_gacha_page_dumped",
                      inspect.getsource(TrainingFlowMixin.reset_run_state))


class PausedGuardsTest(unittest.TestCase):
    """2026-12-31：暂停后不再继续动作（flow 未知页面 / entry 未知角色）。"""

    def test_pause_helper_uses_no_arg_framework_signature(self):
        """真实 `BaseTask.pause(self)` 无参、`paused` 只读 → 调无参 `pause()`。"""
        from src.tasks.training import winter_review
        task = FakeTask()
        self.assertTrue(winter_review._pause(task))
        self.assertTrue(task.paused)
        self.assertEqual(task.pause_calls, [()])

    def test_flow_unknown_page_checks_paused(self):
        """flow 未知页面分支：安装版暂停（guard_unknown 返回 False）也不能往下走。"""
        from src.tasks.training.flow import TrainingFlowMixin
        src = inspect.getsource(TrainingFlowMixin._run_one_round)
        self.assertIn('getattr(self, "paused", False)', src)

    def test_entry_unknown_captain_checks_paused(self):
        from src.tasks.training.handlers.entry import EntryHandlers
        src = inspect.getsource(EntryHandlers.handle_captain)
        self.assertIn('getattr(self, "paused", False)', src)


if __name__ == "__main__":
    unittest.main()
