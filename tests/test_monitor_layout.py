"""监控页布局迁移：老用户手里的 configs/monitor_layout.json 要跟着默认布局升级。

2026-12-04：v0.2.12 把「商店」卡换成赛事卡，但布局文件只在自己不存在时才写默认，
已经落盘的 v2 布局永远不会变 → 老用户升级后监控页还是旧卡片。
"""

import copy
import unittest

from src.ui.MonitorTab import DEFAULT_LAYOUT, MonitorTab


def _section(layout, kind):
    return next(s for s in layout["sections"] if s.get("type") == kind)


class MonitorLayoutMigration(unittest.TestCase):
    def test_v2_drops_shop_card_and_keeps_hand_added(self):
        """v2 → v3：商店卡换成赛事卡，手工加的卡片项保留，默认布局不被就地改。"""
        snapshot = copy.deepcopy(DEFAULT_LAYOUT)
        layout = copy.deepcopy(DEFAULT_LAYOUT)
        layout["version"] = 2
        _section(layout, "cards")["items"] = [
            {"id": "prep", "title": "准备页模式", "options": ["自动选择"]},
            {"id": "shop", "title": "商店",
             "rows": [["今日已逛", "{shop_today}"]]},
            {"id": "mine", "title": "手工卡", "rows": [["a", "b"]]},
        ]
        _section(layout, "captain")["show_quick_match"] = True

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        self.assertEqual(data["version"], DEFAULT_LAYOUT["version"])
        items = _section(data, "cards")["items"]
        self.assertEqual([i["id"] for i in items], ["prep", "recent", "race", "mine"])
        self.assertEqual([c["action"] for c in items[2]["controls"]],
                         ["auto_save", "national_cup", "trial"])
        self.assertNotIn("show_quick_match", _section(data, "captain"))
        self.assertEqual(DEFAULT_LAYOUT, snapshot)

    def test_v1_gets_prep_card_and_hero_move(self):
        """v1 → v5：准备页卡插到最左、hero 移到 cards 下面，旧风险/商店卡不残留，
        「连接」第一栏按 2026-12-08 口径删除，时间线改名「最近事件」。"""
        layout = {
            "version": 1,
            "sections": [
                {"type": "connection", "height": 54},
                {"type": "cards", "height": 126, "items": [
                    {"id": "risk", "title": "风险"},
                    {"id": "shop", "title": "商店"},
                ]},
                {"type": "hero", "height": 204},
                {"type": "timeline", "title": "最近动作"},
            ],
        }

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        self.assertEqual(data["version"], DEFAULT_LAYOUT["version"])
        self.assertEqual([s["type"] for s in data["sections"]],
                         ["cards", "hero", "timeline"])
        self.assertEqual([i["id"] for i in _section(data, "cards")["items"]],
                         ["prep", "recent", "race"])
        self.assertEqual(_section(data, "timeline")["title"], "最近事件")

    def test_v5_today_card_becomes_recent(self):
        """v5 → v6：「今日计划」卡换成「最近训练」，位置不变、手工卡保留。"""
        layout = copy.deepcopy(DEFAULT_LAYOUT)
        layout["version"] = 5
        items = _section(layout, "cards")["items"]
        items[1] = {"id": "today", "title": "今日计划", "rows": [["a", "b"]]}
        items.append({"id": "mine", "title": "手工卡"})

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        self.assertEqual([i["id"] for i in _section(data, "cards")["items"]],
                         ["prep", "recent", "race", "mine"])

    def test_current_version_untouched(self):
        """已经是当前版本：原样返回，不重写文件。"""
        layout = copy.deepcopy(DEFAULT_LAYOUT)

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertFalse(changed)
        self.assertIs(data, layout)

    def test_bad_input_untouched(self):
        """坏数据（不是字典）不炸，也不改。"""
        data, changed = MonitorTab._migrate_layout(["not a layout"])

        self.assertFalse(changed)
        self.assertEqual(data, ["not a layout"])


if __name__ == "__main__":
    unittest.main()
