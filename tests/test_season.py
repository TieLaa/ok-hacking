"""训练代码（东部大师 / 雪原越冬）与懒鬼开关配置的纯逻辑测试。"""

import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ok.feature.Box import Box  # noqa: E402
from tools.check_handlers import DryRunTask  # noqa: E402
from src.tasks.training import codex, config_spec, prep, season, winter_review  # noqa: E402


def box(x, y, name, w=100, h=40):
    return Box(x=x, y=y, width=w, height=h, name=name)


class SeasonChoiceTest(unittest.TestCase):

    def test_default_is_winter(self):
        self.assertEqual(season.DEFAULT, "雪原越冬")
        self.assertEqual(season.OPTIONS, ("东部大师", "雪原越冬"))
        task = types.SimpleNamespace(config={})
        self.assertEqual(season.value_of(task), "雪原越冬")
        self.assertTrue(season.is_winter(task))
        self.assertFalse(season.is_eastern(task))

    def test_explicit_choice_and_invalid_fallback(self):
        task = types.SimpleNamespace(config={season.KEY: "东部大师"})
        self.assertEqual(season.value_of(task), "东部大师")
        self.assertTrue(season.is_eastern(task))
        self.assertFalse(season.is_winter(task))
        task.config[season.KEY] = "不存在"
        self.assertEqual(season.value_of(task), "雪原越冬")
        self.assertEqual(season.value_of(None), "雪原越冬")

    def test_config_spec_defaults_and_legacy_drop(self):
        defaults = config_spec.build_default_config()
        self.assertIs(defaults[prep.KEY], False)
        self.assertEqual(defaults[season.KEY], "雪原越冬")
        types_ = config_spec.build_config_type()
        self.assertTrue(types_[prep.KEY]["hidden"])
        self.assertTrue(types_[season.KEY]["hidden"])
        self.assertEqual(types_[season.KEY]["options"],
                         ["东部大师", "雪原越冬"])
        tmp = tempfile.mkdtemp(prefix="season-cfg-")
        try:
            with open(os.path.join(tmp, "TrainingTask.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"准备页模式": "自动选择", "指定队长": ""}, f,
                          ensure_ascii=False)
            changed = config_spec.migrate_saved_config("TrainingTask", tmp)
            self.assertTrue(any("准备页模式" in c for c in changed), changed)
            with open(os.path.join(tmp, "TrainingTask.json"), encoding="utf-8") as f:
                saved = json.load(f)
            self.assertNotIn("准备页模式", saved)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SeasonCatalogTest(unittest.TestCase):

    def tearDown(self):
        codex.set_season(season.DEFAULT)

    def test_catalog_switches_with_training_code(self):
        codex.set_season(season.WINTER)
        self.assertTrue(codex.known("苦寒训练"))       # 冬季扭蛋清单
        self.assertTrue(codex.known("全属性增加++"))   # 旧清单兜底

        codex.set_season(season.EASTERN)
        self.assertFalse(codex.known("苦寒训练"))      # 东部大师不读冬季清单
        self.assertTrue(codex.known("全属性增加++"))   # 只读旧清单

    def test_winter_guard_only_in_winter_code(self):
        task = types.SimpleNamespace(_winter_guard=True,
                                     config={season.KEY: "雪原越冬"})
        self.assertTrue(winter_review.guard_active(task))
        task.config[season.KEY] = "东部大师"
        self.assertFalse(winter_review.guard_active(task))


class SeasonHandlerGateTest(unittest.TestCase):

    def _task(self, code, texts):
        task = DryRunTask(np.zeros((1080, 1920, 3), dtype=np.uint8), texts)
        task.config[season.KEY] = code
        return task

    def test_winter_static_disabled_in_eastern(self):
        texts = [box(700, 500, "雪原越冬合训", 300, 50),
                 box(1100, 800, "下一步", 150, 50)]
        self.assertFalse(
            self._task("东部大师", texts).handle_winter_static(texts))
        self.assertTrue(
            self._task("雪原越冬", texts).handle_winter_static(texts))

    def test_winter_outing_pick_disabled_in_eastern(self):
        from src.tasks.training import pages as page_registry
        task = self._task("东部大师", [])
        with mock.patch.object(page_registry, "is_page",
                               return_value=True) as is_page:
            self.assertFalse(task.handle_winter_outing_pick([]))
            is_page.assert_not_called()

    def test_subject_page_mismatch_alerts_and_stops(self):
        texts = [box(100, 500, "投射", 120, 40),
                 box(100, 200, "失败率", 120, 40)]
        task = self._task("东部大师", texts)
        task.texts_in_region = lambda texts, region: texts
        task.read_fail_rate = lambda *a, **k: 0
        task.current_subject = lambda texts: "投射"
        task.subjects_from_texts = lambda texts: {"投射": box(100, 500, "投射")}
        task.is_winter_subject_page = lambda texts: True
        self.assertTrue(task.handle_subject_select(texts))
        self.assertIn("东部大师", task._abort_reason or "")

    def test_eastern_does_not_map_winter_place_names(self):
        texts = [box(100, 400, "雪见便当", 160, 40)]
        task = self._task("东部大师", texts)
        self.assertEqual(task.park_option_label(texts, "野餐"), "野餐")
        task.config[season.KEY] = "雪原越冬"
        self.assertEqual(task.park_option_label(texts, "野餐"), "雪见便当")

    def test_start_round_evidence_overrides(self):
        task = self._task("雪原越冬", [])

        class _Ev:
            def __init__(self):
                self.kw = {}

            def begin_round(self, **kw):
                self.kw = kw

        task.evidence = _Ev()
        task.config["指定队长"] = "羽田朱志香"
        task._style = "商店流"
        task.start_round_evidence(captain="", handover=True)
        self.assertEqual(task.evidence.kw["captain"], "")
        self.assertTrue(task.evidence.kw["handover"])
        self.assertEqual(task.evidence.kw["style"], "商店流")
        task.start_round_evidence()
        self.assertEqual(task.evidence.kw["captain"], "羽田朱志香")
        self.assertFalse(task.evidence.kw["handover"])


class MonitorPrepConfigTest(unittest.TestCase):
    """监控页懒鬼开关 / 训练代码写配置与运行中锁定。"""

    def tearDown(self):
        codex.set_season(season.DEFAULT)

    def _tab(self):
        from src.ui.MonitorTab import MonitorTab

        class _Task:
            def __init__(self):
                self.config = config_spec.build_default_config()
                self.enabled = False
                self.running = False

        tab = MonitorTab.__new__(MonitorTab)
        task = _Task()
        tab._task = lambda: task
        tab._update_data = lambda: None
        tab._notify = lambda *a, **k: None
        return tab, task

    def test_set_lazy_mode_persists(self):
        tab, task = self._tab()
        self.assertFalse(task.config[prep.KEY])
        tab.set_lazy_mode(True)
        self.assertTrue(task.config[prep.KEY])
        tab.set_lazy_mode(False)
        self.assertFalse(task.config[prep.KEY])

    def test_training_code_locked_while_running(self):
        tab, task = self._tab()
        task.enabled = True
        tab.set_training_code("东部大师")
        self.assertEqual(task.config[season.KEY], "雪原越冬")
        task.enabled = False
        tab.set_training_code("东部大师")
        self.assertEqual(task.config[season.KEY], "东部大师")
        self.assertEqual(codex.active_season(), "东部大师")

    def test_training_code_locked_while_connecting(self):
        tab, task = self._tab()
        tab._start_busy = lambda: True
        tab.set_training_code("东部大师")
        self.assertEqual(task.config[season.KEY], "雪原越冬")
        self.assertTrue(tab._training_locked(task, True))
        self.assertFalse(tab._training_locked(task, False))


if __name__ == "__main__":
    unittest.main()
