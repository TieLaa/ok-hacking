"""训练规则的纯逻辑测试（不启动游戏、不跑 OCR）。

为什么要这些测试：
    回归图只能验证「这张图命中哪个 handler」，验证不了「选哪张卡 / 点哪里」。
    2026-10-26 的两次事故（72 精力买清空扭蛋、事件二选一点中间空白）
    都属于「handler 命中了但决策错了」，必须用构造数据测。

运行：
    .venv\\Scripts\\python.exe -m unittest discover -s tests -p "test_training_rules.py" -v
"""

import collections
import glob
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

import numpy as np

try:
    import cv2
except ImportError:                        # noqa: N816
    cv2 = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ok.feature.Box import Box  # noqa: E402
from tools.check_handlers import DryRunTask  # noqa: E402
from src.tasks.training.parsers import (  # noqa: E402
    CRIT_RING_FACTOR, CRIT_RING_MIN, ring_is_border)
from src.tasks.training import params  # noqa: E402
from src.tasks.training import records  # noqa: E402
from src.tasks.training.strategy.styles import style_spec  # noqa: E402

# 门槛已进策略参数表：测试按当前值取边界，不写死 360/180。
WEEKEND_WORK_MONEY_GATE = int(params.get("weekend.work_money_gate"))
WEEKEND_DISCOUNT_MONEY_GATE = int(params.get("weekend.discount_money_gate"))
from src.tasks.training.attributes import subject_priority  # noqa: E402
from src.tasks.training.places.map import WeekendStep  # noqa: E402
from src.tasks.ui import topbar_day  # noqa: E402


def box(x, y, name, w=240, h=60, conf=None):
    """构造一个 OCR 文本框。

    `conf=None` 时**不传** confidence（Box 默认 1.0）——
    传 None 会让 `drop_icon_noise` 的 `confidence < 阈值` 比较炸掉。
    """
    if conf is None:
        return Box(x=x, y=y, width=w, height=h, name=name)
    return Box(x=x, y=y, width=w, height=h, name=name, confidence=conf)


def image_task(frame, ocr=None):
    """只带帧/OCR 的解析器任务（图像回归用）。"""
    from src.tasks.training.parsers import TrainingParsersMixin
    from src.tasks.ui import Defs
    from tools import _ocr

    class Task(TrainingParsersMixin):
        width = frame.shape[1]
        height = frame.shape[0]

        def __init__(self):
            self.frame = frame

        def ocr(self, box=None, frame=None, **kwargs):
            return (ocr or _ocr.boxes)(frame)

        def texts_in_region(self, texts, region_name):
            x1, y1, x2, y2 = Defs.region(region_name)
            picked = []
            for t in texts or []:
                cx = (t.x + t.width / 2) / self.width
                cy = (t.y + t.height / 2) / self.height
                if x1 <= cx <= x2 and y1 <= cy <= y2:
                    picked.append(t)
            return picked

    return Task()


def tick_boost(task, texts, ticks=2):
    """跑加强训练 handler 到「真正动手」的那一拍，清掉之前的观察拍动作。

    2026-11-02 起这个 handler **头一拍只观察不点**（躲页面淡入，用户反馈
    「第一下点卡片没点下去」），所以只调一次只能看到「头一拍先不点」。
    """
    for _ in range(max(0, ticks - 1)):
        task.handle_boost_training(texts)
    task.actions.clear()
    return task.handle_boost_training(texts)


def tick_stock(task, texts):
    """炒股页头一拍只观察（躲滑入动画），第二拍才真正选卡。

    2026-11-16 用户反馈「第一拍点击没生效，然后点确定也不生效」。
    """
    task.handle_stock_pick(texts)
    task.actions.clear()
    return task.handle_stock_pick(texts)


class FakeTask(DryRunTask):
    """可注入品质/队友的 DryRunTask（取色逻辑被替换）。"""

    def __init__(self, texts, qualities=None, mates=None, config=None):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        super().__init__(frame, texts)
        # config 用**真实的 default_config**（DryRunTask 已经填好了），
        # 只覆盖「无队长不接开局」和测试自己传进来的项。
        #
        # 2026-11-01 之前这里是 `{"无队长不接开局": False, **config}` ——
        # 只留一个键，靠「每个调用处都写 config.get(key, 默认值)」兜底。
        # 去掉调用处的死默认值之后（默认值只留在 config_spec 一处），
        # 缺键会拿到 **None**（falsy）→ 布尔开关被当成 False，
        # 一批测试挂掉。**夹具必须和生产一样**，否则测的就不是真实行为。
        self.config.update(config or {})
        self._qualities = list(qualities or [])
        self._mates = list(mates or [])
        self.ocr_calls = 0
        self.ocr_queue = []          # 依次弹出的「下一帧」OCR 结果（模拟动画）

    def _ocr_region(self, region_name=None, box=None):
        self.ocr_calls += 1
        if self.ocr_queue:
            return self.ocr_queue.pop(0)
        return super()._ocr_region(region_name, box)

    @staticmethod
    def _card_idx(cx):
        """扭蛋三张卡的列索引（gacha_texts 的卡心 x ≈ 0.32 / 0.57 / 0.82）。"""
        return 0 if cx < 0.42 else (1 if cx < 0.70 else 2)

    def card_band_quality(self, cx):
        # 按**列**取品质，而不是按读取次数 pop：任务现在会为了确认动画稳定多读一帧，
        # 次数会变，但同一张卡的品质不应该跟着变。
        idx = self._card_idx(cx)
        q = self._qualities[idx] if idx < len(self._qualities) else "其他"
        return q, 0, 0

    def has_mate_badge(self, cx):
        idx = self._card_idx(cx)
        return self._mates[idx] if idx < len(self._mates) else False


def gacha_texts(cards, stamina=None, money=None, price="60", refresh=False,
                discounted=False):
    """cards = [(名字, 效果), ...]，生成扭蛋页的 OCR 框。

    某张卡的 price 给 `("原价", "实付价")` 二元组，就生成「打折」卡：
    价格药丸里两个数字都被 OCR 读到（截图里 100 被划掉、右边 90 才是实付价）。
    `refresh=True` 加上右上角「转运刷新」按钮（新角色天赋）。
    `discounted=True` 给每张卡加「打折」标签（2026-12-14 蓝卡放开判据）。
    """
    texts = [box(760, 80, "请选择1个扭蛋i", 400, 70)]
    if refresh:
        texts.append(box(1500, 120, "转运刷新", 220, 60))
    if stamina:
        texts.append(box(380, 16, stamina, 210, 53))
    if money:
        texts.append(box(1050, 20, money, 80, 40))
    xs = [480, 960, 1440]
    for i, (name, effect) in enumerate(cards):
        texts.append(box(xs[i], 330, name, 280, 60))
        texts.append(box(xs[i], 520, effect, 280, 60))
        if discounted:
            texts.append(box(xs[i] - 40, 640, "打折", 80, 30))
        p = price[i] if isinstance(price, (list, tuple)) else price
        if isinstance(p, (list, tuple)):
            texts.append(box(xs[i] - 70, 703, p[0], 60, 22))    # 划掉的原价（小字，左边）
            texts.append(box(xs[i], 700, p[1], 80, 55))         # 实付价
        else:
            texts.append(box(xs[i], 700, p, 80, 55))
    texts.append(box(860, 950, "确定", 200, 60))
    return texts


class GachaRules(unittest.TestCase):

    def test_gacha_price_icon_not_read_as_digit(self):
        """2026-12-07 实跑：价格药丸的硬币图标被 OCR 读成带圈数字「④80」。

        `'④80'.isdigit()` 是 True 但 `int()` 抛 ValueError，handle_street
        整拍异常（日志 `④80_0.73`）。图标要按图标剥掉 → 80，不能洗成 480。
        """
        texts = gacha_texts([
            ("投射专注", "消耗所有精力，训练主力获得投射+48"),
            ("意识暴涨", "获得250意识，主力不再能从训练中获得意识"),
            ("精力恢复+", "立刻恢复60精力，之后每天恢复20点，持续4天"),
        ], stamina="111/130", money="309", price=["60", "100", "④80"])
        task = FakeTask(texts, qualities=["蓝", "金", "紫"])
        cards = task.read_gacha_cards(texts)
        self.assertEqual([c["price"] for c in cards], [60, 100, 80])

    def test_gacha_waits_for_open_animation(self):
        """2026-10-27 用户反馈：第一次进步行街会先播扭蛋开场动画。

        动画期间 OCR 只有街道招牌，读不到卡；旧代码立刻退出，白丢一次扭蛋。
        现在必须原地重试 3 次（约 2 秒）再决定退出。
        """
        texts = [box(760, 80, "请选择1个扭蛋i", 400, 70),
                 box(640, 950, "确定", 120, 60),
                 box(30, 990, "能力详情", 150, 40)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_street(texts))
        self.assertGreaterEqual(task.ocr_calls, 3)          # 确实等了动画
        self.assertEqual(task.actions[-1][0], "click")      # 仍无卡才退出
        self.assertGreater(task.actions[-1][1], task.width * 0.9)   # 右上角 ↩

    def test_gacha_attr_result_page_is_waited_not_unknown(self):
        """2026-12-30 实跑（16:07、16:20）：买完扭蛋的「属性提升」过场页。

        整页只有顶栏 + 六维面板，没有按钮/建筑卡 → 兜底 anchor=None，和前一拍
        「购买了扭蛋：…」提示页（含按钮词「购买」被排除）共用空 key 连续累加
        到 10 拍 → 冬季未知拦截挂起。handle_street 要认领它、只等不点。
        """
        texts = [
            box(55, 19, "第3周", 89, 37), box(182, 18, "星期五", 91, 36),
            box(385, 17, "95/130", 121, 39), box(892, 21, "417", 59, 31),
            box(400, 660, "投射", 80, 40), box(520, 650, "1,089", 100, 50),
            box(900, 660, "体能", 80, 40), box(1020, 650, "983", 100, 50),
            box(400, 740, "弹跳", 80, 40), box(400, 820, "运控", 80, 40),
            box(900, 740, "防守", 80, 40), box(900, 820, "意识", 80, 40),
        ]
        task = FakeTask(texts)
        self.assertTrue(task.gacha_result_page(texts))
        self.assertTrue(task.handle_street(texts))
        self.assertEqual(task.actions, [])          # 只等不点

    def test_gacha_attr_result_page_skips_other_pages(self):
        """休息室/科目页/扭蛋页都不是这个过场（有建筑卡/按钮/扭蛋标题）。"""
        stats = [box(400, 660, "投射", 80, 40), box(900, 660, "体能", 80, 40),
                 box(400, 740, "弹跳", 80, 40), box(900, 740, "防守", 80, 40),
                 box(400, 820, "运控", 80, 40), box(900, 820, "意识", 80, 40)]
        task = FakeTask(stats)
        self.assertTrue(task.gacha_result_page(stats))
        self.assertFalse(task.gacha_result_page(
            stats + [box(100, 250, "球场Lv.3", 140, 44),
                     box(100, 359, "餐车 Lv.2", 140, 44)]))
        self.assertFalse(task.gacha_result_page(
            stats + [box(1100, 200, "失败率0%", 160, 40),
                     box(1500, 200, "决定", 80, 40)]))
        self.assertFalse(task.gacha_result_page(
            stats + [box(700, 130, "请选择1个扭蛋", 220, 36)]))

    def test_gacha_refresh_when_nothing_to_buy(self):
        """2026-12-03 用户口径：没可买先点一次「转运刷新」（零用钱 ≥ 120）。"""
        texts = gacha_texts([
            ("体能增加", "主力体能+20"),
            ("投射增加", "主力投射+20"),
            ("防守增加", "主力防守+20"),
        ], money="300", refresh=True)
        task = FakeTask(texts, qualities=["蓝", "蓝", "蓝"])
        self.assertTrue(task.handle_street(texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "转运刷新")

    def test_gacha_refresh_uses_latest_frame(self):
        """2026-12-03 16:05 实跑：按钮比卡片后渲染，入口帧里没有「转运刷新」。

        探卡池退出时拿入口帧找按钮 → 找不到 → 不刷新直接退出。刷新判定必须
        用 settle_gacha_cards 已经推进到的最新帧。
        """
        cards = [("体能增加", "主力体能+20"),
                 ("投射增加", "主力投射+20"),
                 ("防守增加", "主力防守+20")]
        entry = gacha_texts(cards, money="300", refresh=False)
        latest = gacha_texts(cards, money="300", refresh=True)
        task = FakeTask(latest, qualities=["蓝", "蓝", "蓝"])
        self.assertTrue(task.handle_street(entry))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "转运刷新")

    def test_gacha_divination_waits_before_settle(self):
        """和歌初咲「观星占卜」：买卡/刷新后的占星动画期间先等 1.5 秒再判。

        2026-12-03 实跑：确定后马上判稳定、点刷新，点击被动画吃掉。
        """
        cards = [("体能增加", "主力体能+20"),
                 ("投射增加", "主力投射+20"),
                 ("防守增加", "主力防守+20")]
        texts = gacha_texts(cards, money="300", refresh=True)
        texts.append(box(760, 120, "观星占卜", 200, 50))
        task = FakeTask(texts, qualities=["蓝", "蓝", "蓝"])
        sleeps = []
        task.sleep = lambda seconds: sleeps.append(seconds)
        self.assertTrue(task.handle_street(texts))
        self.assertIn(2.0, sleeps)
        self.assertEqual(task.actions[-1][1], "转运刷新")

    def test_gacha_without_divination_does_not_wait(self):
        """没有「观星占卜」的角色不额外等待，保持原来的扭蛋速度。"""
        cards = [("体能增加", "主力体能+20"),
                 ("投射增加", "主力投射+20"),
                 ("防守增加", "主力防守+20")]
        texts = gacha_texts(cards, money="300", refresh=True)
        task = FakeTask(texts, qualities=["蓝", "蓝", "蓝"])
        sleeps = []
        task.sleep = lambda seconds: sleeps.append(seconds)
        self.assertTrue(task.handle_street(texts))
        self.assertNotIn(2.0, sleeps)

    def test_gacha_refresh_skipped_when_money_below_120(self):
        """零用钱 < 120 不刷（刷了也买不起，浪费一次）→ 直接退出。"""
        texts = gacha_texts([
            ("体能增加", "主力体能+20"),
            ("投射增加", "主力投射+20"),
            ("防守增加", "主力防守+20"),
        ], money="100", refresh=True)
        task = FakeTask(texts, qualities=["蓝", "蓝", "蓝"])
        self.assertTrue(task.handle_street(texts))
        self.assertEqual(task.actions[-1][0], "click")
        self.assertGreater(task.actions[-1][1], task.width * 0.9)   # 右上角 ↩

    def test_gacha_refresh_only_once_per_empty_page(self):
        """刷过一次还是没可买 → 不再点第二次，走原退出（防死循环）。"""
        texts = gacha_texts([
            ("体能增加", "主力体能+20"),
            ("投射增加", "主力投射+20"),
            ("防守增加", "主力防守+20"),
        ], money="300", refresh=True)
        task = FakeTask(texts, qualities=["蓝", "蓝", "蓝"])
        self.assertTrue(task.handle_street(texts))
        self.assertEqual(task.actions[-1][1], "转运刷新")
        task.actions.clear()
        self.assertTrue(task.handle_street(texts))
        self.assertEqual(task.actions[-1][0], "click")
        self.assertGreater(task.actions[-1][1], task.width * 0.9)

    def test_settle_ignores_animation_frame(self):
        """2026-10-27 10:07 实机：卡片飞入/翻转的中途也能读出 3 张卡。

        脚本当时 0.3 秒就点「确定」，买下中间那张紫卡；1.7 秒后重进才看清
        同价位的金卡。settle_gacha_cards 必须返回**稳定帧**，不能返回动画中间态。
        """
        mid = gacha_texts([
            ("体能增加+", "主力体能+48"),
            ("防守增加+", "主力防守+48"),
            ("弹跳增加", "主力弹跳+20"),
        ], stamina="106/130", money="150", price="80")
        stable = gacha_texts([
            ("防守增加++", "主力防守+72，队友属性大幅提升"),
            ("防守增加++", "主力防守+72，队友属性大幅提升"),
            ("弹跳增加", "主力弹跳+20"),
        ], stamina="106/130", money="150", price=["100", "80", "48"])
        task = FakeTask(mid, qualities=["紫", "紫", "蓝"],
                        mates=[False, False, False])
        task.ocr_queue = [stable, stable, stable]
        names = [c["name"] for c in task.settle_gacha_cards(mid)]
        self.assertEqual(names, ["防守增加++", "防守增加++", "弹跳增加"])

    def test_settle_returns_when_two_frames_agree(self):
        """同一帧连读两次一致 → 直接认账，不多等。"""
        same = gacha_texts([
            ("投射增加++", "主力投射+72"),
            ("运控增加++", "主力运控+72"),
            ("体能增加++", "主力体能+72"),
        ], stamina="45/130", money="200", price="60")
        task = FakeTask(same, qualities=["金", "金", "金"])
        task.ocr_queue = [same, same, same]
        cards = task.settle_gacha_cards(same)
        self.assertEqual(len(cards), 3)
        self.assertEqual(task.ocr_calls, 1)     # 第 2 帧一致就返回，不跑满 3 轮

    def test_settle_takes_frame_after_slow_wait(self):
        """3 拍都还在变 → 再等一拍慢的，用**定下来那帧**，不是循环里最后一帧。

        2026-10-31 23:41 实跑就是拿快速循环的最后一帧（淡入中间态）去买的。
        """
        def frame(p):
            return gacha_texts([
                ("运控增加", "主力运控+30，队友属性小幅提升"),
                ("防守升级包++", "防守属性+40，防守训练的训练等级+3"),
                ("弹跳专注", "消耗所有精力，训练主力获得弹跳+48"),
            ], stamina="25/130", money="359", price=[("60", p[0]), ("100", p[1]), ("60", p[2])])

        task = FakeTask(frame(("50", "90", "50")), qualities=["蓝", "金", "蓝"],
                        mates=[False, True, False])
        # 前 3 帧价格一直在滚动（每次都不一样），第 4 帧才定在 50/90/50
        task.ocr_queue = [frame(("48", "88", "47")),
                          frame(("49", "87", "49")),
                          frame(("48", "85", "48")),
                          frame(("50", "90", "50"))]
        cards = task.settle_gacha_cards(frame(("100", "100", "100")))
        self.assertEqual([c["price"] for c in cards], [50, 90, 50])
        self.assertEqual([c["mate"] for c in cards], [False, True, False])

    def test_gacha_signature_includes_quality_and_mate(self):
        """名字+价格一致、品质/队友不一致 → 指纹不算一致（画面还没定下来）。"""
        def sig(quality, mate):
            return FakeTask._gacha_signature([{
                "name": "运控增加", "price": 50, "quality": quality, "mate": mate,
            }])

        self.assertNotEqual(sig("金", True), sig("蓝", False))
        self.assertNotEqual(sig("金", True), sig("金", False))
        self.assertEqual(sig("金", True), sig("金", True))

    def test_discount_price_pill_is_one_card(self):
        """打折卡的价格药丸里两个数字（原价 + 实付价）只算一张卡，取实付价。

        2026-10-31 23:41 实跑：左边那张 运控增加 被读成 60 币和 50 币两张，
        日志里 5 张卡、两个 321 分打平 → max() 取了第一张（最左边）。
        """
        texts = gacha_texts([
            ("运控增加", "主力运控+30，队友属性小幅提升"),
            ("防守升级包++", "防守属性+40，防守训练的训练等级+3"),
            ("弹跳专注", "消耗所有精力，训练主力获得弹跳+48"),
        ], stamina="25/130", money="359",
            price=[("60", "50"), ("100", "90"), ("60", "50")])
        task = FakeTask(texts, qualities=["蓝", "金", "蓝"],
                        mates=[False, True, False])
        cards = task.read_gacha_cards(texts)
        self.assertEqual([c["name"] for c in cards],
                         ["运控增加", "防守升级包++", "弹跳专注"])
        self.assertEqual([c["price"] for c in cards], [50, 90, 50])

    def test_discount_page_picks_gold_mate_card(self):
        """2026-10-31 23:41 用户截图：左蓝(60→50) / 中金+队友(100→90) / 右蓝(60→50)。

        精力 25（低于清空阈值 30），右边那张「消耗所有精力」也是候选，
        但金+队友那张分最高 → 必须点中间那张。
        """
        texts = gacha_texts([
            ("运控增加", "主力运控+30，队友属性小幅提升"),
            ("防守增加++", "主力防守+72，队友属性大幅提升"),
            ("弹跳专注", "消耗所有精力，训练主力获得弹跳+48"),
        ], stamina="25/130", money="359",
            price=[("60", "50"), ("100", "90"), ("60", "50")])
        task = FakeTask(texts, qualities=["蓝", "金", "蓝"],
                        mates=[False, True, False])
        self.assertTrue(task.handle_street(texts))
        self.assertEqual(task.actions[0][0], "click")
        self.assertEqual(task.actions[0][1], 1100)          # 中间那张卡的卡名中心

    def test_tie_breaks_towards_cheaper_not_leftmost(self):
        """同分不再「按 OCR 顺序取第一张」：一样有队友时选便宜的那张。"""
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("防守增加++", "主力防守+72，队友属性大幅提升"),
            ("弹跳增加", "主力弹跳+20"),
        ], stamina="25/130", money="359", price=[("100", "90"), ("80", "70"), "50"]),
            qualities=["金", "金", "蓝"], mates=[True, True, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 1100)          # 70 币那张，不是左边的 90 币

    def test_colorful_card_beats_gold(self):
        """2026-11-01 实拍（第3周周日 57/130、零用钱 524）：左金 / **中彩色** / 右金。

        彩色卡的卡头是整条彩虹渐变，中位色相落在紫区（H≈121），旧判据判成「紫」→
        200 分，被 300 分的金卡压掉，于是买了左边那张。现在彩色 400 分必须胜出。
        """
        task = FakeTask(gacha_texts([
            ("推荐属性++", "主力两项推荐属性+36，队友属性大幅提升"),
            ("体能增加+++", "主力体能+100，队友属性巨幅提升"),
            ("运控增加+++", "主力运控+100，队友属性巨幅提升"),
        ], stamina="57/130", money="524",
            price=[("100", "90"), ("120", "110"), ("100", "90")]),
            qualities=["金", "彩", "金"])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][0], "click")
        self.assertEqual(task.actions[0][1], 1100)          # 中间那张彩色卡

    def test_same_quality_prefers_enhanced_over_mate(self):
        """同分先看「增强款」，再看队友（用户 2026-11-01：「同分排序 增强款 > 队友」）。

        两者都只做同分比较（不再各自 +30/+20 塞进 score），但增强排在前面。
        """
        texts = gacha_texts([
            ("投射增加++", "主力投射+72"),
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("弹跳增加", "主力弹跳+20"),
        ], stamina="57/130", money="524", price="90")
        texts.append(box(430, 260, "增强", 80, 40))         # 左卡右上角「增强」斜标
        task = FakeTask(texts, qualities=["金", "金", "蓝"], mates=[False, True, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 620)           # 增强款那张（左）

    def test_mate_breaks_tie_when_nobody_enhanced(self):
        """都没有增强款时，队友优先（同品质同价 → 选带队友的）。"""
        task = FakeTask(gacha_texts([
            ("投射增加++", "主力投射+72"),
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
        ], stamina="57/130", money="524", price="90"),
            qualities=["金", "金"], mates=[False, True])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 1100)          # 带队友的右边那张

    def test_preferred_attr_beats_single_attr(self):
        """同品质同价：两个推荐属性优先于单个其他属性。

        2026-11-13 实跑（卧云真昼，分卫）：金「弹跳升级包++」赢了
        金「推荐属性++」。原因：item_attr_target 不认「推荐属性」，
        两者都归「其他专项」，最后按卡片顺序取了左边的弹跳。
        现在按商店同一条属性档位：推荐属性排在其他专项之前
        （全属性 2026-12-09 起在扭蛋里排到其他专项之后）。
        """
        task = FakeTask(gacha_texts([
            ("弹跳升级包++", "主力弹跳+48"),
            ("推荐属性++", "主力两项推荐属性+36"),
        ], stamina="58/130", money="612", price="50"),
            qualities=["金", "金"])
        # 本条测「推荐属性 vs 单个属性」的属性档；弹跳升级包自 2027-01-01 起是
        # 训练流专属（同品质专属 > 普通卡），所以这里指定扭蛋流避开专属身份
        task._style = "扭蛋流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 1100)          # 推荐属性（右）

    def test_item_attr_target_prefers(self):
        from src.tasks.training.attributes import item_attr_target
        self.assertEqual(item_attr_target("全属性增加++"), "ALL")
        self.assertEqual(item_attr_target("推荐属性++"), "PREFERRED")
        self.assertEqual(item_attr_target("弹跳升级包++"), "弹跳")
        self.assertIsNone(item_attr_target("专属饮料+"))

    def test_effect_all_attribute_card_ranks_as_all(self):
        """2026-11-14：卡名认不出时，效果文本里的「全属性」按 ALL 档。

        实跑：「延迟满足」（紫）效果是「5天后，全队成员获得全属性+13」，
        实际是全属性卡（六项各 +13 = 78 点），卡名认不出 → 旧代码归
        「其他专项」后同品质里输给优先专项卡。
        """
        from src.tasks.training.attributes import effect_attr_target
        self.assertEqual(
            effect_attr_target("5天后，全队成员获得全属性+13"), "ALL")
        self.assertEqual(
            effect_attr_target("立刻恢复40精力，之后每天恢复10点"), None)
        self.assertIsNone(effect_attr_target(""))

    def test_single_attribute_beats_all_attribute(self):
        """同品质时：其他专项卡排在全属性之前（2026-12-09 用户口径）。"""
        task = FakeTask(gacha_texts([
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
            ("延迟满足", "5天后，全队成员获得全属性+13"),
        ], stamina="128/130", money="344", price="80"),
            qualities=["金", "金"])
        task._style = "扭蛋流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 620)      # 左边那张投射卡

    def test_other_style_card_is_excluded(self):
        """别的流派的独占卡一律跳过（小游戏强化 / 器材暴击）。"""
        from src.tasks.training.attributes import is_other_style_card
        effect = "本局训练中，所有小游戏都可以额外获得30点体能。队友属性大幅提升"
        self.assertTrue(is_other_style_card("小游戏强化+", effect, "扭蛋流"))
        self.assertFalse(is_other_style_card("小游戏强化+", effect, "小游戏流"))
        # 器材暴击归训练流独占：训练流该买，别的流派跳过
        self.assertTrue(is_other_style_card("器材暴击++", "", "扭蛋流"))
        self.assertFalse(is_other_style_card("器材暴击++", "", "训练流"))
        # 必定成功现在是 never（所有流派都不买），不算流派独占
        self.assertFalse(is_other_style_card("必定成功", "2天内训练必定成功", "扭蛋流"))

    def test_card_style_target_by_name(self):
        """流派归属看 catalog：训练流器材三张 / 小游戏流小游戏强化。"""
        from src.tasks.training.attributes import card_style_target
        self.assertEqual(card_style_target("器材暴击++", ""), "训练流")
        self.assertEqual(card_style_target("训练增强++", ""), "训练流")
        self.assertEqual(card_style_target("小游戏强化+", ""), "小游戏流")
        # 升级包：2027-01-01 用户口径 → 训练流专属（rank=3）
        self.assertEqual(card_style_target("投射升级包++", ""), "训练流")
        # 必定成功 / 熟练度暴涨 是 never，不是流派卡
        for name in ("必定成功", "熟练度暴涨"):
            self.assertIsNone(card_style_target(name, ""), name)
        self.assertIsNone(card_style_target("投射增加+", "主力投射+48，队友属性大幅提升"))

    def test_style_matching_card_wins_first(self):
        """训练流里符合流派的独占卡（器材暴击）排最前。"""
        task = FakeTask(gacha_texts([
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
            ("器材暴击++", "接下来的训练中，器材的暴击加成提高20%"),
            ("意识增加+", "主力意识+48，队友属性中幅提升"),
        ], stamina="128/130", money="344", price="80"),
            qualities=["金", "金", "金"])
        task._style = "训练流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 1100)      # 中间那张器材暴击++

    def test_gacha_style_skips_arcade_card(self):
        """扭蛋流遇到小游戏强化+ → 不买它，改选另一张。"""
        task = FakeTask(gacha_texts([
            ("延迟满足", "5天后，全队成员获得全属性+13"),
            ("小游戏强化+", "本局训练中，所有小游戏都可以额外获得30点体能。队友属性大幅提升"),
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
        ], stamina="128/130", money="344", price="80"),
            qualities=["金", "金", "金"])
        task._style = "扭蛋流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertNotEqual(task.actions[0][1], 1100)   # 不是小游戏强化+

    def test_shop_name_uses_fixed_row_above_price(self):
        """商品名取**价格正上方固定距离**处的框（2026-11-14 用户口径）。

        实跑「大乐透」卡上 OCR 读到卡名「透」(cy 0.277) 和卡内图标上的
        「边」(cy 0.344)，两者只差 0.067 —— 靠置信度或「最靠上」都会选错。
        位置固定且有排他性：卡名永远在价格正上方 ≈0.20 处
        （第一行 名0.277/价0.479，第二行 名0.543/价0.746）。
        """
        w, h = 1920, 1080
        texts = [
            # 第一张卡：卡名 + 图标上的错字 + 价格
            box(int(w * 0.223) - 60, int(h * 0.277) - 20, "大乐透", 120, 40),
            box(int(w * 0.223) - 60, int(h * 0.344) - 15, "大乐边", 120, 30),
            box(int(w * 0.223) - 30, int(h * 0.479) - 15, "60", 60, 30),
        ]
        task = FakeTask(texts)
        items = task.read_shop_items(texts)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "大乐透")

    def test_shop_banner_is_not_an_item(self):
        """商店内页左上角「额外周末！」横幅不是商品名（2026-12-15 实拍）。"""
        texts = [
            box(223, 262, "额外周末！", 290, 72),
            box(600, 288, "体能秘籍++", 172, 48),
            box(421, 506, "130", 72, 36),
            box(868, 288, "专属饮料+", 148, 48),
            box(678, 506, "130", 72, 36),
            box(934, 506, "100", 72, 36),
        ]
        task = FakeTask(texts)
        names = [i["name"] for i in task.read_shop_items(texts)]
        self.assertNotIn("额外周末！", names)
        self.assertEqual(sorted(names), ["专属饮料+", "体能秘籍++"])

    def test_shop_second_row_name_also_found(self):
        """第二行的卡名靠「相对价格的距离」定位，不是固定 cy 区间。"""
        w, h = 1920, 1080
        texts = [
            box(int(w * 0.223) - 60, int(h * 0.543) - 20, "专属饮料", 120, 40),
            box(int(w * 0.223) - 60, int(h * 0.610) - 15, "专属饮科", 120, 30),
            box(int(w * 0.223) - 30, int(h * 0.746) - 15, "60", 60, 30),
        ]
        task = FakeTask(texts)
        items = task.read_shop_items(texts)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "专属饮料")

    def test_shop_items_sorted_top_to_bottom_left_to_right(self):
        """点卡顺序按空间排：OCR 检出顺序是乱的时候也要先上后下、先左后右。

        2026-11-17 用户反馈：扫商店时鼠标东一块西一块。
        2026-12-07 实跑：同一行三件的 y 只差 1~2px 却点了 3→1→2，因为
        round(y/0.15h) 的桶边界正压在第一行上。这里把第一行左整张往下
        挪 8px（仍在同一行内，行距 265px）——旧算法会把它排到右卡后面。
        """
        w, h = 1920, 1080
        # 故意打乱 OCR 顺序：第二行左 → 第一行右 → 第一行左
        texts = [
            box(int(w * 0.223) - 60, int(h * 0.543) - 20, "第二行左", 120, 40),
            box(int(w * 0.223) - 30, int(h * 0.746) - 15, "80", 60, 30),
            box(int(w * 0.40) - 60, int(h * 0.277) - 20, "第一行右", 120, 40),
            box(int(w * 0.40) - 30, int(h * 0.479) - 15, "60", 60, 30),
            box(int(w * 0.223) - 60, int(h * 0.277) - 12, "第一行左", 120, 40),
            box(int(w * 0.223) - 30, int(h * 0.479) - 7, "50", 60, 30),
        ]
        task = FakeTask(texts)
        names = [i["name"] for i in task.read_shop_items(texts)]
        self.assertEqual(names, ["第一行左", "第一行右", "第二行左"])

    def test_cash_item_survives_missing_zero_price(self):
        """0 元价格框 OCR 漏读时，「老板的馈赠」不能被整件丢掉（2026-11-20 实跑）。"""
        w, h = 1920, 1080
        texts = [
            box(int(w * 0.223) - 60, int(h * 0.277) - 20, "老板的馈赠", 120, 40),
            box(int(w * 0.40) - 60, int(h * 0.277) - 20, "投射秘籍++", 120, 40),
            box(int(w * 0.40) - 30, int(h * 0.479) - 15, "130", 60, 30),
        ]
        task = FakeTask(texts)
        items = task.read_shop_items(texts)
        names = [i["name"] for i in items]
        self.assertIn("老板的馈赠", names)
        gift = next(i for i in items if i["name"] == "老板的馈赠")
        self.assertEqual(gift["price"], 0)

    def test_shop_detail_title_tolerates_one_wrong_char(self):
        """详情标题 OCR 差一个字也要认（大乐边 vs 大乐透）。"""
        from src.tasks.ui import labels
        self.assertTrue(labels.name_matches_loose("大乐边", "大乐透"))
        self.assertTrue(labels.name_matches_loose("大乐透", "大乐边"))
        self.assertFalse(labels.name_matches_loose("意织", "意识"))

    def test_shop_detail_title_tolerates_wrong_char_with_suffix_dropped(self):
        """2026-12-26 实拍：丰收补货残名「运拉秘籍」→ 详情「运控秘籍+」（1 字错 + 缺 +）。"""
        from src.tasks.ui import labels
        self.assertTrue(labels.name_matches_loose("运拉秘籍", "运控秘籍+"))
        task = FakeTask([
            box(int(1920 * 0.80) - 100, int(1080 * 0.26) - 20,
                "运控秘籍+", 260, 40),
            box(int(1920 * 0.80) - 100, int(1080 * 0.58) - 20,
                "运控+40", 220, 36),
        ])
        item = {"name": "运拉秘籍", "price": 100, "quality": "紫",
                "x": 561, "y": 346}
        title, _ = task.shop_select(item)
        self.assertEqual(title, "运控秘籍+")
        detail = task.probe_shop_detail(dict(item))
        self.assertEqual(detail, "运控+40")

    def test_shop_detail_title_accepts_subsequence_fragment(self):
        """2026-12-25 实拍：残片「摆专饮料」→ 详情标题「摇摆专属饮料+」按有序包含采信。"""
        from src.tasks.ui import labels
        self.assertTrue(labels.name_matches_fragment("摆专饮料", "摇摆专属饮料+"))
        self.assertFalse(labels.name_matches_fragment("摆专饮料", "招牌三明治"))
        self.assertFalse(labels.name_matches_fragment("饮料", "摇摆专属饮料+"))
        task = FakeTask([
            box(int(1920 * 0.80) - 100, int(1080 * 0.26) - 20,
                "摇摆专属饮料+", 260, 40),
        ])
        title, _ = task.shop_select({"name": "摆专饮料", "x": 400, "y": 300})
        self.assertEqual(title, "摇摆专属饮料+")

    def test_shop_money_card_bought_when_name_read_wrong(self):
        """名字读错时，详情里的「零用钱」仍要把它认成现金类并买下。"""
        task = FakeTask([])
        items = [{"name": "大乐边", "price": 60, "quality": "金", "y": 300,
                  "detail": "随机获得20~200零用钱",
                  "detail_category": "cash"}]
        pick, why = task.pick_shop_item(items, money=190, policy="红包→彩→金→紫")
        self.assertIsNotNone(pick)
        self.assertEqual(pick["name"], "大乐边")

    def test_money_card_beats_quality(self):
        """2026-11-14 用户口径：增加零用钱的卡最高优先（扭蛋流）。

        实跑：金「器材暴击++」赢了紫「额外零用钱+」——零用钱才是这些流派的瓶颈。
        """
        texts = gacha_texts([
            ("器材暴击++", "全部器材熟练度+10"),
            ("额外零用钱+", "接下来每个周六开始前，获得80零用钱。"),
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
        ], stamina="128/130", money="322", price="80")
        texts.append(box(30, 20, "第1周", 120, 40))
        task = FakeTask(texts, qualities=["金", "紫", "紫"])
        task._style = "扭蛋流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 1100)      # 中间那张额外零用钱+

    def test_money_card_first_for_all_styles(self):
        """2026-11-24 分类板 essential：零用钱卡所有流派都优先。"""
        texts = gacha_texts([
            ("器材暴击++", "全部器材熟练度+10"),
            ("额外零用钱+", "接下来每个周六开始前，获得80零用钱。"),
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
        ], stamina="128/130", money="322", price="80")
        texts.append(box(30, 20, "第1周", 120, 40))
        task = FakeTask(texts, qualities=["金", "紫", "紫"])
        task._style = "训练流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 1100)      # 零用钱卡跨流派优先

    def test_blue_extra_allowance_bought_over_higher_quality(self):
        """2026-12-16 用户口径：蓝「额外零用钱」不被蓝卡白名单拦，按零用钱卡优先。"""
        from src.tasks.training.attributes import is_extra_allowance
        self.assertTrue(is_extra_allowance("额外零用钱"))
        self.assertTrue(is_extra_allowance("额外零用钱++"))
        self.assertFalse(is_extra_allowance("超前消费"))
        texts = gacha_texts([
            ("器材暴击++", "全部器材熟练度+10"),
            ("额外零用钱", "接下来每个周六开始前，获得40零用钱。"),
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
        ], stamina="128/130", money="322", price="60")
        texts.append(box(30, 20, "第1周", 120, 40))
        task = FakeTask(texts, qualities=["金", "蓝", "紫"])
        task._style = "扭蛋流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertIn("选「额外零用钱」", "".join(task.logs))
        self.assertEqual(task.actions[0][1], 1100)      # 中间那张蓝零用钱

    def test_blue_chaoyue_still_rejected(self):
        """例外只管额外零用钱：蓝「超前消费」仍按蓝卡不买（第 5 周过了周数门槛也拒）。"""
        texts = gacha_texts([
            ("超前消费", "立刻获取300零用钱。所有打工的基础零用钱-60。队友属性大幅提升"),
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
            ("意识增加+", "主力意识+48，队友属性中幅提升"),
        ], stamina="128/130", money="344", price="80")
        texts.append(box(30, 20, "第5周", 120, 40))
        task = FakeTask(texts, qualities=["蓝", "金", "金"])
        task._style = "训练流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertIn("超前消费(蓝·蓝卡不买", "".join(task.logs))

    def test_chaoyue_blocked_before_week4(self):
        """2026-12-07 用户口径：超前消费第 4 周前不买（剩余打工次数多，净亏）。"""
        texts = gacha_texts([
            ("超前消费", "立刻获取300零用钱。所有打工的基础零用钱-60。队友属性大幅提升"),
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
            ("意识增加+", "主力意识+48，队友属性中幅提升"),
        ], stamina="128/130", money="344", price="80")
        texts.append(box(30, 20, "第3周", 120, 40))
        task = FakeTask(texts, qualities=["金", "金", "金"])
        task._style = "训练流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertNotIn("选「超前消费」", "".join(task.logs))

    def test_chaoyue_bought_from_week4(self):
        """2026-12-07 用户口径：第 4 周起买（放宽自第 5 周）。"""
        texts = gacha_texts([
            ("超前消费", "立刻获取300零用钱。所有打工的基础零用钱-60。队友属性大幅提升"),
            ("投射增加+", "主力投射+48，队友属性大幅提升"),
            ("意识增加+", "主力意识+48，队友属性中幅提升"),
        ], stamina="128/130", money="344", price="80")
        texts.append(box(30, 20, "第4周", 120, 40))
        task = FakeTask(texts, qualities=["金", "金", "金"])
        task._style = "训练流"
        self.assertTrue(task.handle_street(task._texts))
        self.assertIn("选「超前消费」", "".join(task.logs))

    def test_money_card_names(self):
        from src.tasks.training.attributes import item_attr_target, is_money_card
        for name in ("额外零用钱+", "额外零用钱++", "超前消费", "超可消费"):
            self.assertEqual(item_attr_target(name), "CASH", name)
            self.assertTrue(is_money_card(name), name)
        self.assertIsNone(item_attr_target("训练增强++"))
        self.assertFalse(is_money_card("投射增加+"))

    def test_street_page_rejects_boost_status_panel(self):
        """2026-11-14：「扭蛋加成」状态说明页不是扭蛋页。

        实跑 11:37:52：千圣·贝尔丝的「扭蛋加成」技能说明页，OCR 读到
        「扭蛋加成 / 获得了扭蛋加成状态…」→ 旧判据（含「扭蛋」就认）把它
        当成扭蛋页 → 在那页上找三张卡 → 一张都找不到 → 白丢一次扭蛋。
        """
        texts = [box(30, 20, "第1周", 120, 40), box(200, 20, "星期四", 130, 40),
                 box(305, 13, "87/130", 172, 43),
                 box(200, 300, "获得状态", 160, 40),
                 box(200, 340, "扭蛋加成", 160, 40),
                 box(200, 400, "获得了扭蛋加成状态，所有扭蛋效果+10%(持续时间：7天)",
                      700, 40)]
        task = FakeTask(texts)
        self.assertFalse(task.street_page(texts))
        self.assertFalse(task.handle_street(texts))
        self.assertEqual(task.actions, [])

    def test_street_page_accepts_real_title(self):
        """真扭蛋页的标题仍要认（OCR 把 1 读成 i）。"""
        for title in ("请选择1个扭蛋", "请选择1个扭蛋i", "超级扭蛋机"):
            texts = [box(760, 80, title, 400, 70),
                     box(860, 950, "确定", 200, 60)]
            task = FakeTask(texts)
            self.assertTrue(task.street_page(texts), title)

    def test_street_page_accepts_extra_gacha_banner(self):
        """2026-12-28：额外扭蛋页页头是「带来额外的扭蛋收益！」，漏认会被兜底乱买。"""
        for title in ("带来额外的扭蛋收益！", "请选1个扭蛋", "个扭蛋"):
            texts = gacha_texts(
                [("弹跳增加+++", "主力弹跳+100+57，队友属性巨幅提升"),
                 ("精力恢复", "立刻恢复40精力，之后每天恢复10点，持续4天"),
                 ("弹跳增加+", "主力弹跳+48，队友属性大幅提升")],
                stamina="130/130", money="552", price=["120", "60", "80"])
            texts[0] = box(760, 80, title, 400, 70)
            task = FakeTask(texts, qualities=["彩", "蓝", "紫"])
            self.assertTrue(task.street_page(texts), title)
            cards = task.read_gacha_cards(texts)
            self.assertEqual([(c["quality"], c["price"]) for c in cards],
                             [("彩", 120), ("蓝", 60), ("紫", 80)], title)
            self.assertTrue(task.handle_street(texts), title)

    def test_mate_card_beats_stamina_recovery(self):
        """2026-11-03 10:11 实跑：三张卡全带「增强款」，买错了中间那张恢复卡。

        实拍（第2周星期五，54/130、398 币）：左蓝「运控专注」50 币 /
        中紫「精力恢复+」70 币 / 右紫「意识增加+」70 币（**卡头有队友标记**）。
        日志原文：
            `精力恢复+(紫·增强·恢复110/70币/138)、意识增加+(紫+队友·增强/70币/100) → 选「精力恢复+」`
        识别全对 —— 错在恢复量**直接加进了 score**（+38），而队友只是
        「分数完全相同」时的 tie-break，于是永远轮不到。
        现在顺序是 品质 → 增强款 → 队友 → 恢复价值 → 便宜：右边那张必须胜出。
        """
        texts = gacha_texts([
            ("运控专注", "消耗所有精力，训练主力获得运控+48"),
            ("精力恢复+", "立刻恢复60精力，之后每天恢复20点，持续4天"),
            ("意识增加+", "主力意识+48，队友属性中幅提升"),
        ], stamina="54/130", money="398",
            price=[("60", "50"), ("80", "70"), ("80", "70")])
        # 「增强款」斜标签贴在卡头（y≈0.30），三张都有 —— 实拍帧 OCR 同样读到三份。
        for x in (480, 960, 1440):
            texts.append(box(x - 60, 300, "增强款", 100, 40))
        task = FakeTask(texts, qualities=["蓝", "紫", "紫"],
                        mates=[False, False, True])
        self.assertTrue(task.handle_street(texts))
        self.assertGreaterEqual(task.actions[0][1], 1300)   # 最右边那张（带队友）

    def test_plus_suffix_is_not_score(self):
        """名字里的「+」不算分（用户 2026-11-02）。

        实拍（第6周周日 105/130、零用钱 561）：左紫「运控增加+」80→70 /
        中金「随机加成」100→90（带队友）/ 右金「体能增加++」100→90。
        旧代码给名字带「+」的卡 +1 分 → 右边 301 > 中间 300，买了没队友的那张
        （日志原文 `随机加成(金·+队友/90币/200)、体能增加++(金/90币/201)`）。
        「+」只表示**同名卡片**之间的档位差，没「+」的同名卡本来就是紫/蓝，
        已经由品质体现，不能再算一次分 → 同分时队友胜出，必须点中间那张。

        注：中间那张原本叫「随机加成」，2026-11-14 起**随机效果卡降档**
        （`is_random_effect`），会排到最后 —— 那条规则另有测试覆盖。
        这里换成确定效果的「运控增加++」，保持本测试只验「+」不计分。
        """
        task = FakeTask(gacha_texts([
            ("运控增加+", "主力运控+48，队友属性中幅提升"),
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("体能增加++", "主力体能+72，队友属性大幅提升"),
        ], stamina="105/130", money="561",
            price=[("80", "70"), ("100", "90"), ("100", "90")]),
            qualities=["紫", "金", "金"], mates=[False, True, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 1100)          # 中间那张带队友的金卡

    def test_quality_beats_mate_bonus(self):
        """品质是第一权重：金卡没队友，也压过紫卡+队友（用户 2026-11-01）。"""
        task = FakeTask(gacha_texts([
            ("投射增加++", "主力投射+72"),
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
        ], stamina="57/130", money="524", price="90"),
            qualities=["金", "紫"], mates=[False, True])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][1], 620)           # 左边那张金卡

    def test_blue_card_never_bought_even_with_mate(self):
        """蓝卡再带队友也不买（配置「扭蛋品质优先」里没有蓝）。"""
        task = FakeTask(gacha_texts([
            ("训练增强", "训练可以额外获得1点主属性，队友属性大幅提升"),
            ("防守增加", "主力防守+30"),
        ], stamina="57/130", money="524", price="90"),
            qualities=["蓝", "蓝"], mates=[True, True])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions, [("click", 1837, 50)])   # 右上角 ↩ 退出

    def test_no_buy_writes_timeline_with_reasons(self):
        """不买时把每张卡的理由写进「最近事件」（2026-12-14 用户口径：
        金卡一闪而过看不清，事后要能看出为什么没买）。"""
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72"),
            ("防守增加", "主力防守+30"),
        ], stamina="57/130", money="50", price="90"),
            qualities=["金", "紫"])
        self.assertTrue(task.handle_street(task._texts))
        ev = task.info["timeline"][0]
        self.assertEqual((ev["event"], ev["result"]), ("扭蛋", "不买"))
        self.assertIn("运控增加++(金)：买不起（90>50）", ev["detail"])

    def test_buy_writes_timeline_with_choice(self):
        """买到卡也写一条：被跳过的卡显示「未选中，选了X」。"""
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72"),
            ("防守增加", "主力防守+30"),
        ], stamina="57/130", money="524", price="90"),
            qualities=["金", "紫"])
        self.assertTrue(task.handle_street(task._texts))
        ev = task.info["timeline"][0]
        self.assertEqual((ev["event"], ev["result"]), ("扭蛋", "购买"))
        self.assertTrue(ev["detail"].startswith("选「运控增加++」"))
        self.assertIn("未选中", ev["detail"])

    def test_all_three_rejected_written_one_row_each(self):
        """三张都不符合：一张一行，第三张的理由不会被合并行截掉。"""
        task = FakeTask(gacha_texts([
            ("投射增加+", "主力投射+48"),
            ("防守增加+", "主力防守+48"),
            ("运控增加+", "主力运控+48"),
        ], stamina="130/130", money="50", price="60"),
            qualities=["紫", "紫", "紫"])
        self.assertTrue(task.handle_street(task._texts))
        events = [e for e in task.info["timeline"] if e["event"] == "扭蛋"]
        self.assertEqual([e["detail"].split()[0] for e in events],
                         ["1/3", "2/3", "3/3"])
        self.assertTrue(all(e["result"] == "不买" for e in events))
        self.assertIn("买不起（60>50）", events[2]["detail"])

    def test_all_three_rejected_written_before_refresh(self):
        """三张都不买且有「转运刷新」：先把三张理由写进时间线，再刷新。"""
        task = FakeTask(gacha_texts([
            ("投射增加+", "主力投射+48"),
            ("防守增加+", "主力防守+48"),
            ("运控增加+", "主力运控+48"),
        ], stamina="130/130", money="200", price="300", refresh=True),
            qualities=["紫", "紫", "紫"])
        self.assertTrue(task.handle_street(task._texts))
        events = [e for e in task.info["timeline"] if e["event"] == "扭蛋"]
        self.assertEqual(len(events), 3)
        self.assertEqual([e["result"] for e in events], ["刷新"] * 3)
        self.assertIn("刷新前：1/3", events[0]["detail"])
        self.assertEqual(task.actions[-1][:2], ("click_box", "转运刷新"))

    def test_gacha_animation_then_cards_appear(self):
        """动画播完后刷出三张卡：要正常选卡，不能退出。"""
        empty = [box(760, 80, "请选择1个扭蛋i", 400, 70),
                 box(1075, 20, "200", 60, 30),      # 顶栏零用钱
                 box(640, 950, "确定", 120, 60)]
        real = gacha_texts([
            ("投射增加++", "主力投射+72"),
            ("运控增加++", "主力运控+72"),
            ("体能增加++", "主力体能+72"),
        ], stamina="45/130", money="200", price="60")
        task = FakeTask(empty, qualities=["金", "金", "金"])
        task.ocr_queue = [real, real]                # 动画结束后卡片持续存在
        self.assertTrue(task.handle_street(empty))
        self.assertEqual(task.actions[0][0], "click")        # 选了卡
        self.assertEqual(task.actions[-1][1], "确定")        # 并点确定

    # ---------- 2026-11-01 15:09 事故：卡面出来了、价格还没出来 ----------

    def _no_price_page(self, money="169"):
        """卡面已经画出来、但价格数字还没渲染的那一拍。

        实拍 OCR（15:09:19,564）：`请选择1个扭蛋i / 训练增强 / 运控增加+++ /
        防守增加+ / 主力运控+100，队友属性 / 主力防守+48，队友属性 / 确定 / 能力详情`
        —— **没有任何价格数字**。对比 10:22 成功那帧有 `80`/`00`/`70`/`100`。

        版式跟 `gacha_texts` 一致（同样 1920x1080、同样三列），只是少了价格药丸。
        `money` 可覆盖：留 120 给目标卡之后，169 买 80 的卡会被留钱规则拒掉。
        """
        texts = [box(760, 80, "请选择1个扭蛋i", 400, 70),
                 box(380, 16, "130/130", 210, 53),
                 box(1050, 20, money, 80, 40)]
        xs = [480, 960, 1440]
        names = ["训练增强", "运控增加+++", "防守增加+"]
        effects = ["训练可以额外获得1点主属性", "主力运控+100，队友属性巨幅提升",
                   "主力防守+48，队友属性大幅提升"]
        for i in range(3):
            texts.append(box(xs[i], 330, names[i], 280, 60))
            texts.append(box(xs[i], 520, effects[i], 300, 60))
        texts.append(box(860, 950, "确定", 200, 60))
        return texts

    def test_cards_found_without_price(self):
        """价格没渲染出来时，卡面**照样要认出来**（价格是 None）。

        旧代码靠价格药丸定位卡片 → 没价格 = 没卡 → 白丢一次扭蛋。
        """
        page = self._no_price_page()
        task = FakeTask(page, qualities=["紫", "金", "紫"])
        cards = task.read_gacha_cards(page)
        self.assertEqual(len(cards), 3)
        self.assertEqual([c["name"] for c in cards],
                         ["训练增强", "运控增加+++", "防守增加+"])
        self.assertEqual([c["price"] for c in cards], [None, None, None])

    def test_settlement_page_is_not_gacha_cards(self):
        """2026-12-06 实跑：结算页「全体队友投射/弹跳/防守…」落在卡名行，
        被当成 4 张无价假卡，把上一帧的真卡覆盖掉了。没有扭蛋页标题的帧
        必须返回空。"""
        page = [box(760, 80, "浅井屋", 300, 40),
                box(480, 330, "全体队友投射", 280, 60),
                box(960, 330, "全体队友弹跳", 280, 60),
                box(1440, 330, "全体队友防守", 280, 60)]
        task = FakeTask(page, qualities=["金", "其他", "其他"])
        self.assertEqual(task.read_gacha_cards(page), [])

    def test_waits_for_price_to_render(self):
        """卡面先出、价格后出：必须**继续等**，等价格出来再买。

        2026-11-01 15:09 实跑：19.5s 那拍卡面已出、价格未出，旧判据
        「连续两拍读不到卡就退出」正好卡在这个中间态 → 退出 → 白丢一次扭蛋。
        """
        page = self._no_price_page("200")
        priced = gacha_texts([
            ("训练增强", "训练可以额外获得1点主属性"),
            ("运控增加+++", "主力运控+100，队友属性巨幅提升"),
            ("防守增加+", "主力防守+48，队友属性大幅提升"),
        ], stamina="130/130", money="200", price="80")
        task = FakeTask(page, qualities=["紫", "金", "紫"], mates=[False, True, False])
        task.ocr_queue = [priced, priced, priced, priced]
        self.assertTrue(task.handle_street(page))
        # 专属压品质：训练增强（紫·训练流独占）赢 运控增加+++（金·普通属性卡）
        self.assertEqual(task.actions[0][0], "click")
        self.assertEqual(task.actions[0][1], 620)      # 训练增强（紫，左）
        self.assertEqual(task.actions[-1][1], "确定")

    def test_no_price_never_buys(self):
        """价格一直读不到 → 不买、退出（买不起点「确定」会卡在扭蛋页）。"""
        page = self._no_price_page()
        task = FakeTask(page, qualities=["紫", "金", "紫"], mates=[False, True, False])
        task.ocr_queue = [page] * 8
        self.assertTrue(task.handle_street(page))
        self.assertEqual(task.actions, [("click", 1837, 50)])   # 只有右上角 ↩

    def test_failed_read_marks_tried_not_spent(self):
        """没买成 → 记「试过了」，但**不能**记「已经消费」。

        2026-11-01 15:09：原来 `mark_visited` 写在读卡之前，所以没买到也记上了
        「今天来过」，后面再想重进步行街就不可能了。
        现在：进过 = visited；试过 = gacha_tried；买成 = gacha_spent。
        """
        page = self._no_price_page()
        task = FakeTask(page, qualities=["紫", "金", "紫"])
        task.ocr_queue = [page] * 8
        self.assertTrue(task.handle_street(page))
        self.assertIn("步行街", task.day_state().gacha_tried)
        self.assertFalse(task.day_state().gacha_spent)

    def test_street_not_entered_twice_after_failure(self):
        """买失败后回到地图，**不能再点一次步行街**（否则无限循环）。

        2026-11-01 15:09 的衍生问题：如果「没买成」不登记，地图上 todo 里
        还留着步行街 → 又点进去 → 又失败 → 循环。
        """
        page = self._no_price_page()
        task = FakeTask(page, qualities=["紫", "金", "紫"])
        task.ocr_queue = [page] * 8
        self.assertTrue(task.handle_street(page))
        # 现在回到地图
        map_texts = [
            box(35, 16, "第1周", 92, 40), box(163, 18, "星期五", 84, 35),
            box(250, 628, "餐厅", 104, 60), box(1010, 897, "步行街", 148, 58),
            box(258, 748, "餐厅", 104, 60), box(1075, 20, "169", 80, 40),
        ]
        task._texts = map_texts
        task._style = "扭蛋流"
        task.day_state().date = (1, "五")
        task.handle_weekend(map_texts)
        clicked = [a for a in task.actions if a[0] == "click_box"]
        self.assertTrue(clicked)
        self.assertNotEqual(clicked[-1][1], "步行街", "不能再次点步行街")
        self.assertEqual(clicked[-1][1], "餐厅")

    def test_successful_buy_marks_visited(self):
        """真的买成了 → 记「步行街已去过」+「已经消费」。"""
        priced = gacha_texts([
            ("训练增强", "训练可以额外获得1点主属性"),
            ("运控增加+++", "主力运控+100，队友属性巨幅提升"),
            ("防守增加+", "主力防守+48，队友属性大幅提升"),
        ], stamina="130/130", money="200", price="80")
        task = FakeTask(priced, qualities=["紫", "金", "紫"], mates=[False, True, False])
        task.ocr_queue = [priced, priced, priced, priced]
        self.assertTrue(task.handle_street(priced))
        self.assertIn("步行街", task.day_state().visited)
        self.assertTrue(task.day_state().gacha_spent)

    def test_stamina_recover_parse(self):
        """2026-10-27 用户截图：精力恢复++ 的两种写法要能算出总量。"""
        self.assertEqual(FakeTask.stamina_recover(
            "立刻恢复90精力，之后每天恢复30点，持续4天，队友属性大幅提升"), 210)
        self.assertEqual(FakeTask.stamina_recover("立刻恢复40精力"), 40)
        self.assertEqual(FakeTask.stamina_recover("每天恢复10点，持续4天"), 40)
        # 2026-11-03 实拍：「增强款」那句额外恢复是**叠加**在正文恢复量上的
        # （「增强 立刻额外恢复30精力」+「立刻恢复60精力，之后每天20×4天」= 170）。
        # 旧版只取第一处 → 110，恢复价值被低估。
        self.assertEqual(FakeTask.stamina_recover(
            "增强立刻额外恢复30精力立刻恢复60精力，之后每天恢复20点，持续4天"), 170)
        # 相反效果不能当成恢复
        self.assertEqual(FakeTask.stamina_recover("消耗所有精力，意识训练"), 0)
        self.assertEqual(FakeTask.stamina_recover("清空精力，运气+30"), 0)
        self.assertEqual(FakeTask.stamina_recover("主力运控+72，队友属性大幅提升"), 0)

    def test_codex_gacha_recover_texts_parse(self):
        """2026-11-08 图鉴实抓：三款精力恢复扭蛋（OCR 会把「每天」拆成「每 | 天」）。

        图鉴原文：精力恢复=立刻40+每天10×4；+ = 60+20×4；++ = 90+30×4。
        另外「精力补充」= 提高精力上限10点 + 恢复所有精力 → 属于「全部恢复」型。
        """
        cases = [
            ("立刻恢复40精力，之后每 天恢复10点，持续4天", 80, 40),
            ("立刻恢复60精力，之后每 天恢复20点，持续4天", 140, 60),
            ("立刻恢复90精力，之后每 天恢复30点，持续4天", 210, 90),
        ]
        for text, total, immediate in cases:
            self.assertEqual(FakeTask.stamina_recover(text), total, text)
            self.assertEqual(FakeTask.stamina_recover_immediate(text), immediate, text)
        self.assertTrue(FakeTask.is_stamina_full_recover(
            "提高精力上限10点，并恢 复所有精力，队友属性大幅提升"))

    def test_attribute_card_beats_equal_recover_card(self):
        """2026-11-07 用户口径：同等条件下恢复精力的优先级最低。

        同品质同队友同价，且门槛也过了（20/130 + 立刻90=110 ≤ 130 不溢出）
        ——属性卡仍然胜出。取代 2026-10-27 的「恢复卡平分要赢」（当时口径）。
        """
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("精力恢复++", "立刻恢复90精力，之后每天恢复30点，持续4天，队友属性大幅提升"),
        ], stamina="20/130", money="300", price=["100", "100"]),
            qualities=["金", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertLess(task.actions[0][1], 900)            # 属性卡胜出

    def test_recover_immediate_overflow_rejected(self):
        """2026-11-08 用户口径①：立刻恢复xx，当前+xx 超上限就拒买。

        45/130 + 立刻90 = 135 > 130，回不上的 85 点白花钱 → 不买它。
        """
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("精力恢复++", "立刻恢复90精力，之后每天恢复30点，持续4天，队友属性大幅提升"),
        ], stamina="45/130", money="300", price=["100", "100"]),
            qualities=["金", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertLess(task.actions[0][1], 900)            # 选第一张运控卡
        self.assertIn("溢出", "".join(task.logs))

    def test_recover_immediate_needs_gap_over_60(self):
        """2026-12-24 用户口径：恢复精力扭蛋也要精力缺口 >60 才买；不设当前精力<60。"""
        card = ("精力恢复",
                "立刻恢复45精力，之后每天恢复10点，持续4天，队友属性小幅提升")
        # 75/130：缺口 55，+45 不溢出也拒（缺口≤60）
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            card,
        ], stamina="75/130", money="300", price=["100", "100"]),
            qualities=["金", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertLess(task.actions[0][1], 900)            # 改选属性卡
        self.assertIn("缺口 55 ≤ 60", "".join(task.logs))
        # 64/130：缺口 66（当前 64 也买，不要求 <60），+45=109 不溢出
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            card,
        ], stamina="64/130", money="300", price=["100", "100"]),
            qualities=["蓝", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertGreaterEqual(task.actions[0][1], 900)    # 只剩金恢复卡 → 买

    def test_full_recover_needs_big_gap(self):
        """2026-11-08 用户口径②：「全部恢复」缺口 >100 才买，≤100 拒。

        同一张卡：40/130（缺口 90）拒（日志带理由）；25/130（缺口 105）过门槛，
        池里只剩它（属性卡是蓝卡、不在白名单）→ 买。
        """
        card = ("精力补充", "恢复全部精力，队友属性小幅提升")
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            card,
        ], stamina="40/130", money="300", price=["100", "100"]),
            qualities=["金", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertLess(task.actions[0][1], 900)            # 缺口 90 ≤ 100 → 不买
        self.assertIn("缺口 90 ≤ 100", "".join(task.logs))
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            card,
        ], stamina="25/130", money="300", price=["100", "100"]),
            qualities=["蓝", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertGreaterEqual(task.actions[0][1], 900)    # 过门槛且只剩它 → 买

    def test_daily_recover_only_when_below_half(self):
        """2026-11-08 用户口径③：「接下来几日恢复xx」精力占比 < 1/2 才买。
        纯持续卡（每天恢复10点×4天）：70/130（0.54 ≥ 0.5）拒；
        60/130（0.46 < 0.5）过门槛，池里只剩它（属性卡蓝卡）→ 买。
        """
        card = ("精力恢复", "每天恢复10点，持续4天，队友属性小幅提升")
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            card,
        ], stamina="70/130", money="300", price=["100", "100"]),
            qualities=["金", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertLess(task.actions[0][1], 900)            # 过半 → 不买
        self.assertIn("一半", "".join(task.logs))
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            card,
        ], stamina="60/130", money="300", price=["100", "100"]),
            qualities=["蓝", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertGreaterEqual(task.actions[0][1], 900)    # 不过半且只剩它 → 买

    def test_mixed_card_immediate_counts_for_gate(self):
        """混合卡（立刻60 + 每天20×4）：溢出门只看立刻量，60/130 可买。

        2026-11-08 实拍（第4周星期六）：「立刻恢复60精力，之后每 / 天恢复20点，
        持续4天」——持续段不占这次的口子（60+60=120 ≤ 130 过门槛）。
        池里只剩它（属性卡蓝卡）→ 买。
        """
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("精力恢复+", "立刻恢复60精力，之后每天恢复20点，持续4天"),
        ], stamina="60/130", money="300", price=["100", "100"]),
            qualities=["蓝", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertGreaterEqual(task.actions[0][1], 900)    # 过门槛且只剩它 → 买

    def test_recover_immediate_enhanced_counts_half(self):
        """2026-12-07 用户口径：立刻恢复拆基础/增强，增强只算一半，持续段不参与。

        卡面：立刻恢复60 + 增强立刻额外恢复30 + 每天20×4（总 170）。
        - 55/130：60 + 30÷2 = 75，55+75=130 刚好装下 → 买
          （旧规则按 90 判：55+90=145 溢出 → 白丢）；
        - 57/130（实况）：57+75=132 > 130 → 仍拒，日志写清 60+30÷2。
        """
        card = ("精力恢复+",
                "增强立刻额外恢复30精力 立刻恢复60精力，之后每天恢复20点，持续4天")
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            card,
        ], stamina="55/130", money="300", price=["100", "80"]),
            qualities=["蓝", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertGreaterEqual(task.actions[0][1], 900)    # 过门槛且只剩它 → 买
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            card,
        ], stamina="57/130", money="300", price=["100", "80"]),
            qualities=["蓝", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertIn("60+30÷2=75", "".join(task.logs))     # 溢出 2 点 → 拒
        self.assertGreater(task.actions[-1][1], task.width * 0.9)   # 直接退出

    def test_full_recover_card_is_lowest_priority(self):
        """「精力补充」（全部恢复型，recover=0）也是恢复卡：同等条件必须垫底。

        2026-11-08 修：旧排序键用 `recover > 0` 判「是否恢复卡」，全部恢复卡
        recover=0 会被当成非恢复卡、反而排最前（模拟：20/130 时它压过三张精力恢复）。
        现在按效果文本判（`is_stamina_recover_card`），属性卡恒排在它前面。
        """
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("精力补充", "提高精力上限10点，并恢 复所有精力，队友属性大幅提升"),
        ], stamina="20/130", money="300", price=["100", "100"]),
            qualities=["金", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertLess(task.actions[0][1], 900)            # 属性卡胜出（垫底规则）
        # 池里只剩它（属性卡蓝卡不在白名单）→ 缺口 110 > 100，过门槛 → 买
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("精力补充", "提高精力上限10点，并恢 复所有精力，队友属性大幅提升"),
        ], stamina="20/130", money="300", price=["100", "100"]),
            qualities=["蓝", "金"], mates=[False, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertGreaterEqual(task.actions[0][1], 900)

    def test_recover_card_not_bought_at_full_stamina(self):
        """精力满时恢复卡不加分：别为了回不上的精力白花钱。"""
        task = FakeTask(gacha_texts([
            ("运控增加++", "主力运控+72，队友属性大幅提升"),
            ("精力恢复++", "立刻恢复90精力，之后每天恢复30点，持续4天，队友属性大幅提升"),
        ], stamina="130/130", money="300", price=["100", "100"]),
            qualities=["金", "金"], mates=[True, True])
        self.assertTrue(task.handle_street(task._texts))
        self.assertLess(task.actions[0][1], 1300)           # 仍选第一张运控卡

    def test_all_blue_should_exit_without_buying(self):
        """三张全蓝：直接退出，不能买（用户规则：只买黄紫）。"""
        task = FakeTask(gacha_texts([
            ("训练增强", "训练可以额外获得1点主属性"),
            ("防守增加", "主力防守+30"),
            ("投射增加", "主力投射+30"),
        ], stamina="72/121"), qualities=["蓝", "蓝", "蓝"])
        self.assertTrue(task.handle_street(task._texts))
        # leave_street -> 文字退路都没有时点右上角 ↩ (0.957w, 0.047h)
        self.assertEqual(task.actions, [("click", 1837, 50)])

    def test_clear_card_rejected_when_stamina_high(self):
        """精力 72 时，金卡但清空精力 → 拒绝，退出。"""
        task = FakeTask(gacha_texts([
            ("精力转换", "消耗所有精力，意识训练"),
            ("防守增加", "主力防守+30"),
            ("投射增加", "主力投射+30"),
        ], stamina="72/121"), qualities=["金", "蓝", "蓝"])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions, [("click", 1837, 50)])

    def test_clear_card_with_attribute_boosts_still_counts_as_clear(self):
        """2026-12-15 实跑：满精力 130/130 买了「体能专注」（蓝，消耗所有精力）。

        效果原文：「消耗所有精力，训练主力 / 获得体能+48 / 队友属性中幅提升」。
        旧判据一看到「获得 / 提升」就当恢复卡 → clear=False，满精力照买，
        体力清到 0。清空卡顺带加属性很常见，不能用这些词反推方向。
        """
        text = "消耗所有精力，训练主力 获得体能+48 队友属性中幅提升"
        self.assertTrue(FakeTask.is_stamina_clear(text))
        self.assertFalse(FakeTask.is_stamina_clear("恢复全部精力，队友属性小幅提升"))
        task = FakeTask(gacha_texts([
            ("精力转换-意识", text),
            ("防守增加", "主力防守+30"),
            ("投射增加", "主力投射+30"),
        ], stamina="130/130", money="300"), qualities=["紫", "蓝", "蓝"])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions, [("click", 1837, 50)])   # 清空卡不买，退出
        self.assertIn("清空卡（精力 130 ≥ 40）", "".join(task.logs))

    def test_enhanced_clear_card_is_not_treated_as_clear(self):
        """2026-12-31：增强版「弹跳专注」不是清空卡（增强抵消了消耗）。

        卡面正文仍留着「消耗所有精力」，但另有一行增强说明
        「增强 | 不需消耗所有精力」—— 两句矛盾，以增强说明为准。
        旧判据只看正文 → clear=True → 被「精力 ≥ 阈值 不买」误拦，
        而增强版根本不消耗精力（实跑日志 1228-115758 复现）。
        """
        enhanced = ("不需消耗所有精力 消耗所有精力，训练主力 "
                    "获得弹跳+48+26 队友属性巨幅提升")
        self.assertFalse(FakeTask.is_stamina_clear(enhanced))
        # 非增强版仍然是清空卡
        self.assertTrue(FakeTask.is_stamina_clear(
            "消耗所有精力，训练主力 获得弹跳+48 队友属性中幅提升"))

        # 满精力也照买（增强版不吃消耗，不受清空阈值限制）
        task = FakeTask(gacha_texts([
            ("弹跳专注", enhanced),
            ("防守增加", "主力防守+30"),
            ("投射增加", "主力投射+30"),
        ], stamina="130/130", money="300"), qualities=["蓝", "蓝", "蓝"])
        self.assertTrue(task.handle_street(task._texts))
        log = "".join(task.logs)
        self.assertNotIn("清空卡（精力 130 ≥ 40）", log)

    def test_enhance_two_kinds_numeric_vs_mechanism(self):
        """2026-12-31 用户口径：增强分**两类**，只有机制型抵消负面。

        - 数值型（额外获得+6 / 立刻额外恢复20 / 最低获得35）→ 不抵消任何负面；
        - 机制型（不受负面效果影响 / 精力上限不降低 / 不需消耗所有精力）→ 抵消。

        样本全部用**实跑 OCR 原文**（含标签和说明粘成一框的读法）。
        """
        from src.tasks.training.places.street import StreetPlace
        place = StreetPlace()
        numeric = (
            "额外获得弹跳+6 弹跳属性+20+9，弹跳训练的训练等级+1 队友属性小幅提升",
            "立刻额外恢复20精力 立刻恢复40精力，之后每天恢复10点，持续4天 队友属性小幅提升",
            "最低获得35属性 随机获得1项推荐属性+15~55+12，队友属性小幅提升",
            "最低获得82属性 随机获得1项推荐属性+36~128+59，队友属性大幅提升",
            # 「冰湖冬钓+」是**无增强款**的中档（「+」是卡面档位，不是增强）
            "随机获得1项推荐属性+24~88+17，队友属性中幅提升",
            "额外获得全属性+3 主力全属性+10+1，队友属性大幅提升",
            "额外获得10精力上限 提高精力上限10点，并恢复所有精力，队友属性大幅提升",
            "主力体能+30+14，队友属性小幅提升",
        )
        mechanism = (
            "不受负面效果影响 主力两项推荐属性各+52 +19，本局训练精力消耗+10%。队友属性大幅提升",
            "不受负面效果影响 主力两项推荐属性各+36 +9，接下来5回合训练精力消耗+15%。队友属性中幅提升",
            "不受负面效果影响 主力全属性+28+4，接下来6回合训练失败率+15%。队友属性大幅提升",
            "精力上限不降低 主力体能、意识各+105，本局精力上限-20。队友属性大幅提升",
            "不需消耗所有精力 消耗所有精力，训练主力 获得弹跳+48+26 队友属性巨幅提升",
        )
        for text in numeric:
            self.assertFalse(place.gacha_cap_drop_cancelled(text), text)
        for text in mechanism:
            self.assertTrue(place.gacha_cap_drop_cancelled(text), text)

    def test_shop_price_with_circled_digit_does_not_crash(self):
        """2026-11-05 实跑（用户：「怎么停住了」）：商店第二行价格「10」被 OCR
        读成「①0」，`'①0'.isdigit()` 是 True 但 `int('①0')` 抛 ValueError，
        `read_shop_items` 每拍异常（被 flow 吞掉）→ 商店页永远推不动，任务原地停。

        修法：价格数字过 `labels.norm_digits`（带圈数字洗成普通数字）。
        测试走 `shop_items`（纯解析），判「①0 → 10」这一条就够；
        handler 级的推进由 expected.json 的真实帧回归兜着。
        """
        texts = [box(310, 220, "防守秘籍", 130, 35),
                 box(310, 600, "剩余：1", 80, 30),
                 box(305, 629, "①0", 70, 40)]          # ← 就是这个 ①0
        task = FakeTask(texts)
        items = task.shop_items(texts)
        self.assertEqual([(i["name"], i["price"]) for i in items],
                         [("防守秘籍", 10)])            # ①0 → 10，不再炸
    def test_blue_clear_card_never_bought_at_low_stamina(self):
        """2026-11-04 23:56 实跑：精力 23（低于清空阈值 30）时买了**蓝卡**，精力清到 0。

        日志原文：`体能增加(蓝/50币/0)、精力转换-体能(蓝+队友·清空/50币/0)、
        全属性增加(蓝/50币/0) → 选「精力转换-体能」（蓝，50币，零用钱 231，精力 23）`
        用户当场问「怎么买了一个蓝色的，不是不买吗」。

        根因：品质白名单写成了 `elif`，只挂在**非清空卡**上 → 清空卡绕过白名单。
        现在「蓝/其他一律不买」对清空卡同样成立：一张都不点，直接退出。
        """
        task = FakeTask(gacha_texts([
            ("体能增加", "主力体能+20"),
            ("精力转换-体能", "消耗所有精力，主力体能+48"),
            ("全属性增加", "主力三项推荐属性+20"),
        ], stamina="23/130", money="231", price="50"),
            qualities=["蓝", "蓝", "蓝"], mates=[False, True, False])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions, [("click", 1837, 50)])   # 只有右上角 ↩ 退出

    def test_unknown_money_exits_without_buying(self):
        """读不到零用钱时不能盲买：买不起会卡在扭蛋页（2026-10-26 实测）。"""
        task = FakeTask(gacha_texts([
            ("体能增加++", "主力体能+72"),
            ("弹跳增加", "主力弹跳+30"),
            ("体能增加+", "主力体能+48"),
        ], stamina="52/121"), qualities=["金", "蓝", "紫"])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions, [("click", 1837, 50)])

    def test_clear_card_allowed_when_stamina_low(self):
        """精力 10 < 阈值 40：允许买清空卡（拿精力换属性）。

        2026-11-04 补：清空卡**也要过品质白名单**（当天买了蓝卡清空精力，
        用户：「怎么买了一个蓝色的，不是不买吗」），所以这里用紫卡当夹具，
        蓝清空卡的拒绝交给 `test_blue_clear_card_never_bought_at_low_stamina`。
        """
        task = FakeTask(gacha_texts([
            ("精力转换-意识", "消耗所有精力，意识训练"),
            ("防守增加", "主力防守+30"),
            ("投射增加", "主力投射+30"),
        ], stamina="10/121", money="200"), qualities=["紫", "蓝", "蓝"])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][0], "click")      # 点卡片
        self.assertNotEqual(task.actions[0][1], 1837)      # 不是退出

    def test_cannot_afford_should_exit(self):
        """零用钱 50、卡片 60：买不起就退出，不能点确定卡在扭蛋页。"""
        task = FakeTask(gacha_texts([
            ("训练增强", "训练可以额外获得1点主属性"),
            ("器材暴击+", "器材的暴击加成提高10%"),
            ("投射增加", "主力投射+30"),
        ], stamina="72/121", money="50", price="60"), qualities=["蓝", "紫", "蓝"])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions, [("click", 1837, 50)])

    def test_affordable_pick_next(self):
        """前两张买不起（或买完留不住 120）时，选买得起的第三张（不是直接退出）。"""
        task = FakeTask(gacha_texts([
            ("训练增强", "训练可以额外获得1点主属性"),
            ("器材暴击+", "器材的暴击加成提高10%"),
            ("投射增加", "主力投射+30"),
        ], stamina="72/121", money="180", price=["80", "80", "60"]),
            qualities=["紫", "紫", "紫"])
        self.assertTrue(task.handle_street(task._texts))
        self.assertEqual(task.actions[0][0], "click")
        self.assertEqual(task.actions[0][1], 1580)

    def test_purple_beats_blue(self):
        """金/紫优先，蓝卡不参与排序。"""
        task = FakeTask(gacha_texts([
            ("训练增强", "训练可以额外获得1点主属性"),
            ("器材暴击+", "器材的暴击加成提高10%"),
            ("投射增加", "主力投射+30"),
        ], stamina="72/121", money="200"), qualities=["蓝", "紫", "蓝"])
        self.assertTrue(task.handle_street(task._texts))
        # 第二张卡的卡名中心 x=960+280/2=1100
        self.assertEqual(task.actions[0][0], "click")
        self.assertEqual(task.actions[0][1], 1100)


class GachaSurgeCards(unittest.TestCase):
    """2026-11-15 用户口径：六维「XX暴涨」第 7 周（赛季最后一周）之前不买。

    它给一次性 +250 该属性，代价是之后不能再从训练中获得该属性；
    前期买等于封掉一门训练。名单只列六维，**不带「熟练度暴涨」**
    （那是器材熟练度），所以生产代码里没有「例外」分支。
    """

    @staticmethod
    def _surge_card(name="防守暴涨",
                    effect="获得250防守，主力不再能从训练中获得防守"):
        return {"name": name, "quality": "金", "price": 100, "mate": False,
                "enhanced": False, "clear": False, "effect": effect,
                "recover": 0, "x": 0, "y": 0}

    def test_names_are_six_attributes_only(self):
        from src.tasks.training.places.street import SURGE_NAMES
        self.assertEqual(set(SURGE_NAMES),
                         {a + "暴涨" for a in ("投射", "弹跳", "防守",
                                               "体能", "运控", "意识")})
        self.assertNotIn("熟练度暴涨", SURGE_NAMES)

    def test_not_bought_before_week7(self):
        task = FakeTask([])
        best, detail, _ = task.gacha_candidates(
            [self._surge_card()], stamina=100, stamina_max=130, money=500, week=6)
        self.assertIsNone(best)
        self.assertIn("属性暴涨卡", detail)

    def test_week_unreadable_is_not_bought(self):
        task = FakeTask([])
        best, _detail, _ = task.gacha_candidates(
            [self._surge_card()], stamina=100, stamina_max=130, money=500, week=None)
        self.assertIsNone(best)

    def test_bought_from_week7(self):
        task = FakeTask([])
        best, _detail, _ = task.gacha_candidates(
            [self._surge_card()], stamina=100, stamina_max=130, money=500, week=7)
        self.assertIsNotNone(best)
        self.assertEqual(best["name"], "防守暴涨")

    def test_week7_saturday_drops_reserve(self):
        """第7周周六起不再留 120（2026-11-17 用户口径）。

        钱只够买一张 130 的金卡时（180-130=50 < 120），周六以前会被预留挡住，
        周六当天必须放行 —— 最后一次出行，再留也买不到下一张目标卡。
        """
        card = {"name": "投射增加+++", "quality": "金", "price": 130, "mate": False,
                "enhanced": True, "clear": False, "effect": "投射+30",
                "recover": 0, "x": 0, "y": 0}
        task = FakeTask([])
        best_sat, _d, _ = task.gacha_candidates(
            [card], stamina=100, stamina_max=130, money=180, week=7, day="六")
        self.assertIsNotNone(best_sat)
        best_week6, _d6, _ = task.gacha_candidates(
            [card], stamina=100, stamina_max=130, money=180, week=6, day="六")
        self.assertIsNone(best_week6)

    def test_week7_saturday_buys_blue_without_spending(self):
        """第7周周六最后一次出行：第一张也放开品质（2026-12-16 用户口径）。"""
        card = {"name": "投射增加", "quality": "蓝", "price": 60, "mate": False,
                "enhanced": False, "clear": False, "effect": "投射+30",
                "recover": 0, "x": 0, "y": 0}
        task = FakeTask([])
        first, _detail, _ = task.gacha_candidates(
            [card], stamina=100, stamina_max=130, money=200,
            week=7, day="六", gacha_spent=False)
        self.assertEqual(first["name"], "投射增加")
        # 平时（第6周周六）即使已经买过也不放开
        normal, _detail, _ = task.gacha_candidates(
            [card], stamina=100, stamina_max=130, money=200,
            week=6, day="六", gacha_spent=True)
        self.assertIsNone(normal)
        # 打折日仍需当天已买过一张才放开（非第7周最后一次出行）
        discount, _detail, _ = task.gacha_candidates(
            [card], stamina=100, stamina_max=130, money=200,
            week=6, day="六", discounted=True, gacha_spent=False)
        self.assertIsNone(discount)

    def test_non_attribute_surge_is_never_card(self):
        """「熟练度暴涨」归 never：第 6 周也不买（2026-12-14 用户口径）。"""
        task = FakeTask([])
        card = self._surge_card(name="熟练度暴涨",
                                effect="立刻将随机1个器材的熟练度提升至100")
        best, detail, _ = task.gacha_candidates(
            [card], stamina=100, stamina_max=130, money=500, week=6)
        self.assertIsNone(best)
        self.assertIn("不买", detail)

    def test_handle_street_passes_week(self):
        """接线：周数从顶栏传到选卡；第 6 周不买，第 7 周才买。"""
        for week, should_buy in ((6, False), (7, True)):
            texts = gacha_texts([
                ("防守暴涨", "获得250防守，主力不再能从训练中获得防守"),
            ], stamina="100/130", money="500", price="100")
            texts.append(box(60, 20, f"第{week}周", 120, 40))
            task = FakeTask(texts, qualities=["金"])
            self.assertTrue(task.handle_street(texts))
            log = "".join(task.logs)
            if should_buy:
                self.assertIn("选「防守暴涨」", log)
            else:
                self.assertNotIn("选「防守暴涨」", log)
                self.assertIn("属性暴涨卡", log)

    def test_handle_street_last_saturday_buys_blue_first_card(self):
        """接线：第7周周六第一张就放开品质 → 三张蓝卡也不退出（2026-12-16）。"""
        texts = gacha_texts([
            ("投射增加", "主力投射+30"),
            ("运控增加", "主力运控+30"),
            ("防守增加", "主力防守+30"),
        ], stamina="100/130", money="200", price="60")
        texts.append(box(60, 20, "第7周", 120, 40))
        texts.append(box(200, 20, "星期六", 130, 40))
        task = FakeTask(texts, qualities=["蓝", "蓝", "蓝"])
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertIn("选「", log)
        self.assertNotIn("没有可买", log)


class EventRules(unittest.TestCase):

    def test_result_page_not_vertical_choice(self):
        """2026-10-27 事故：划船结算页「工资／获得／获得」被当成竖向三选一。

        页面同时有「成功！…下一步」，是结算页；事件选项页没有「下一步」。
        """
        texts = [
            box(500, 300, "成功！", 160, 40),
            box(337, 235, "工资", 90, 34),
            box(560, 300, "多精力+4", 120, 30),
            box(900, 470, "获得", 90, 34),
            box(900, 600, "获得", 90, 34),
            box(1160, 680, "下一步", 140, 46),
        ]
        task = FakeTask(texts)
        self.assertTrue(len(task.choice_candidates(texts)) >= 2)   # 形态上确实像三行
        self.assertFalse(task.handle_event_choice(texts))          # 但不能当选项点
        self.assertEqual(task.actions, [])
        self.assertTrue(task.handle_result(texts))                 # 交给结算页
        self.assertEqual(task.actions[-1][1], "下一步")

    def test_note_study_two_card_not_event_choice(self):
        """2026-12-12 实跑：双卡学习页被事件 handler 当成「整句选项」点「控卫」。

        这一页的「控卫/东部/运控上限 + 契合度：极优」同时满足
        `options_not_paragraph` 的整句选项形态，分类器又按优先级先给 `event_choice`，
        于是每拍点卡片名「控卫」→ 3.7 秒没变化 → 接管 3 次后停任务。
        修法：签名表里 `note_study` 只认「契合度」（点完「学习」后的过场也要让位），
        `handle_event_choice` 见到就让位；「学习」仍只是点击条件。
        """
        from src.tasks.training import page_signatures
        # 坐标按用户实拍 1600x900 等比放大到夹具的 1920x1080
        texts = [
            box(635, 437, "控卫", 58, 31),
            box(643, 480, "东部", 44, 30),
            box(529, 514, "防守", 71, 42),
            box(532, 562, "运控上限", 130, 35),
            box(1144, 515, "体能", 71, 42),
            box(1146, 563, "防守上限 +142", 224, 34),
            box(533, 601, "评分：", 85, 40),
            box(691, 601, "647", 66, 41),
            box(1146, 601, "评分：", 86, 40),
            box(1307, 602, "634", 68, 36),
            box(698, 712, "契合度：极优", 248, 68),
            box(1620, 881, "学习", 205, 118),
        ]
        task = FakeTask(texts)
        # 形态上确实像事件选项 —— 必须靠页面签名让位，不能靠几何判据
        self.assertGreaterEqual(len(task.options_not_paragraph(texts)), 2)
        self.assertTrue(page_signatures.page_is_other(task, texts, "event_choice"))
        self.assertFalse(task.handle_event_choice(texts))
        self.assertEqual(task.actions, [])
        # 有「学习」按钮 → 点它（没按钮的过场帧由 NoteStudyPacing 测「只等不点」）
        self.assertTrue(task.handle_note_study(texts))
        self.assertIn("学习", str(task.actions[-1]))

    def test_weekend_movie_dialogue_not_choice(self):
        """2026-10-27 10:07 实机：周末前「和角色去看电影」的对话被当成竖向三选一。

        日志原文：`事件选项（竖向）：我要去和小式一起去看电影、《飞天鱼人、大战十三头鲨》
        → 选第一个「我要去和小式一起去看电影」`，连点 5 拍都是空点；
        这页正确做法是点一下推进，回到周末首页再点「出行」。
        """
        texts = [
            box(1073, 202, "我要去和小式一起去看电影", 444, 50),
            box(1073, 305, "《飞天鱼人、大战十三头鲨》", 444, 50),
            box(1600, 50, "跳过", 90, 40),
        ]
        task = FakeTask(texts)
        # 右上角「跳过」确实在 top_right 区域（has_skip 成立，旧逻辑就靠它命中）
        self.assertIsNotNone(
            task.match_text(task.texts_in_region(texts, "top_right"), "跳过"))
        self.assertFalse(task.handle_event_choice(texts))
        self.assertEqual(task.actions, [])

    def test_movie_dialogue_without_punct_still_not_choice(self):
        """OCR 漏读顿号时，靠「居中」判据挡住：字幕在 cx≈0.68，选项在 0.50。"""
        texts = [
            box(1073, 202, "我要去和小式一起去看电影", 444, 50),
            box(1073, 305, "《飞天鱼人大战十三头鲨》", 444, 50),
            box(1600, 50, "跳过", 90, 40),
        ]
        task = FakeTask(texts)
        self.assertFalse(task.handle_event_choice(texts))
        self.assertEqual(task.actions, [])

    def test_centered_vertical_choice_still_hits(self):
        """真竖向三选一必须仍然命中（几何取自 2026-10-26-story-choice.png：cx=0.50）。"""
        texts = [
            box(810, 331, "更衣室加设空衣柜", 300, 50),
            box(810, 483, "JellyRabbit毛绒玩具", 300, 50),
            box(810, 612, "了解千圣的想法", 300, 50),
            box(1700, 120, "跳过", 90, 40),
        ]
        task = FakeTask(texts)
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "更衣室加设空衣柜")

    def test_prose_with_decision_word_is_not_subject_page(self):
        """2026-10-27 事故：「球星卡训练事件·广播站支持」正文里有「决定」二字。

        旧判据用包含匹配找「决定」→ 事件页被当成科目页，3 次点屏幕中央没反应，
        任务被判「点不动」停止。科目页的「决定」永远是独立按钮框（整词匹配）。
        端到端回归见 docs/shots/2026-10-27-broadcast-event.png。
        """
        texts = [
            box(353, 366, "成功后，决定通过广播站平台支持球队。", 492, 33),
            box(313, 594, "开设球队广播时段", 284, 44),
        ]
        task = FakeTask(texts)
        self.assertIsNotNone(task.match_text(texts, "决定"))     # 包含匹配会命中正文
        self.assertIsNone(task.exact_text(texts, ("决定",)))     # 但没有独立的按钮框

    def test_manager_help_animation_is_claimed(self):
        """2026-10-27 用户截图：「球队经理的帮助！」过场动画以前被当成未知界面。

        代价是每 3 秒存证一张（一局 16 张「没见过这个界面」），日志也误导成识别不了。
        """
        texts = [box(300, 30, "第3周", 120, 40),
                 box(400, 120, "球队经理的帮助！", 600, 90)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_popup(texts))
        # 2026-12-08：过场点标题文字框（不点屏幕中央）
        self.assertEqual(task.actions[-1][0], "click_box")

    def test_boost_training_not_stolen_by_manager_help(self):
        """加强训练页左上角也写着「球队经理的帮助」，不能被过场 handler 点掉。

        那页有真正的二选一卡（handle_boost_training 处理），抢走就等于随机选一张。
        """
        texts = [box(60, 200, "球队经理的帮助", 240, 60),
                 box(700, 180, "请选择一种加强训练", 600, 60),
                 box(590, 260, "100%", 80, 40),
                 box(990, 260, "100%", 80, 40),
                 box(590, 430, "+12", 90, 50),
                 box(990, 430, "+36", 90, 50),
                 box(590, 640, "确定", 200, 60)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_popup(texts))
        self.assertTrue(tick_boost(task, texts))

    def test_boost_two_numbers_per_card(self):
        """2026-10-27 用户录屏：每张卡上有卡顶「100%」+ 卡内两个同名「+36」。

        旧写法按「每个百分比算一张卡」处理，同一张卡会被算成两张，
        还会冒出图上看不见的 80%（日志：`100%/+12=12  80%/+36=29`）。
        """
        texts = [box(700, 180, "请选择一种加强训练", 600, 60),
                 box(590, 250, "100%", 90, 40),
                 box(990, 250, "100%", 90, 40),
                 box(560, 400, "+12", 80, 45),
                 box(570, 700, "+12", 80, 45),
                 box(960, 400, "+36", 80, 45),
                 box(970, 700, "+36", 80, 45),
                 box(590, 1000, "确定", 200, 60)]
        task = FakeTask(texts)
        self.assertTrue(tick_boost(task, texts))
        joined = " ".join(task.logs)
        self.assertIn("100%/+12=12", joined)
        self.assertIn("选 100%/+36", joined)
        self.assertNotIn("80%", joined)

    def test_multi_choice_skips_flat_stamina(self):
        """2026-10-27 10:09 实机：三个选项里「不理会(精力+10)」被选中，实际该选属性。

        日志原文：`事件选项：不理会(10·回精力)、稍微靠近他(4)、迎面走向他(3)
        → 选「不理会」（横向多选 → 期望最高）`——多选分支原来没排除纯回精力。
        """
        from src.tasks.training.handlers.match import MatchHandlers
        infos = [
            {"name": "不理会", "ev": 10, "flat": True, "x": 100, "y": 300},
            {"name": "稍微靠近他", "ev": 4, "flat": False, "x": 500, "y": 300},
            {"name": "迎面走向他", "ev": 3, "flat": False, "x": 900, "y": 300},
        ]
        pick, why = MatchHandlers._pick_choice(infos, "h")
        self.assertEqual(pick["name"], "稍微靠近他")
        self.assertIn("回精力", why)

    def test_multi_choice_all_flat_falls_back(self):
        """三个都是回精力时，退回按数值取最大（不能因此不选）。"""
        from src.tasks.training.handlers.match import MatchHandlers
        infos = [
            {"name": "A", "ev": 10, "flat": True, "x": 100, "y": 300},
            {"name": "B", "ev": 20, "flat": True, "x": 500, "y": 300},
        ]
        pick, _why = MatchHandlers._pick_choice(infos, "h")
        self.assertEqual(pick["name"], "B")

    def test_week_summary_not_choice(self):
        """2026-10-27 00:02 实机：本周总结页左列位置名被当成竖向三选一。

        日志原文：`事件选项（竖向）：控卫、分卫、小前、大前、中锋 → 选第一个「控卫」`
        连点 4~5 拍。页面在播动画（分数每拍都在变），「3 次无变化」的看门狗判不出来。
        """
        texts = [
            box(300, 40, "本周总结", 220, 40),
            box(120, 40, "球队评分：国", 180, 40),
            box(700, 120, "球员", 90, 40),
            box(810, 120, "位置", 90, 40),
            box(930, 120, "评分", 90, 40),
            box(495, 287, "控卫", 80, 40),
            box(495, 370, "分卫", 80, 40),
            box(495, 452, "小前", 80, 40),
            box(495, 535, "大前", 80, 40),
            box(495, 617, "中锋", 80, 40),
        ]
        task = FakeTask(texts)
        self.assertTrue(len(task.choice_candidates(texts)) >= 3)   # 形态上确实像一列
        self.assertFalse(task.handle_event_choice(texts))          # 但这是球队表格
        self.assertEqual(task.actions, [])

    def test_race_ladder_not_choice(self):
        """2026-10-27 事故：全国大赛关卡列表被当成竖向三选一。

        右侧信息栏「对手实力／关卡加成／奖励预览」同列竖排，全中 choice_candidates
        的形态判据；TriggerTask 没有看门狗，于是每 0.5 秒点一次「对手实力」点了 30 秒。
        """
        texts = [
            box(1274, 397, "对手实力", 143, 50),
            box(1274, 554, "关卡加成", 144, 47),
            box(1274, 708, "奖励预览", 147, 48),
            box(1468, 894, "前往挑战", 187, 68),
            box(404, 464, "10-9", 181, 120),
        ]
        task = FakeTask(texts)
        self.assertTrue(len(task.choice_candidates(texts)) >= 3)   # 形态上确实像三行
        self.assertFalse(task.handle_event_choice(texts))          # 但这是关卡页
        self.assertEqual(task.actions, [])

    def test_option_with_price_in_parens_still_an_option(self):
        """2026-12-10 实跑：二选一「让我接着玩吧(消耗10零用钱) / 再也不玩了」。

        带数字的那条被 `[0-9%]` 判据整条排掉 → 只剩 1 项 → 两条判据都认不出选项，
        `handle_dialog_continue` 一直点右上「跳过」（灰的），再看门狗兜底点屏幕中间，
        正好压中**第二个**选项（logs/1210-134513_接手/debug/1210-134754_noresp3s）。
        括号里是价格/消耗，不是选项正文 —— 判数字前先剥掉。
        """
        texts = [
            box(1724, 121, "跳过", 85, 49),
            box(608, 399, "让我接着玩吧(消耗10零用钱)", 698, 67),
            box(823, 539, "再也不玩了", 266, 64),
        ]
        task = FakeTask(texts)
        self.assertEqual(len(task.choice_candidates(texts)), 2)
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "让我接着玩吧(消耗10零用钱)")

    def test_equal_length_pair_not_swallowed_by_signs(self):
        """2026-12-10 实跑：事件二选一「答应她们 / 拒绝她们」两条等长。

        两个独立成因叠在一起：
        1. 等长（左边缘差 2px、宽差 5px）→ `options_not_paragraph` 判成段落；
        2. 杯子上的 TEA / SODA 也是短文本、同形态各成一组，平票时抢走真选项组，
           居中差 0.069 > 0.06 → `handle_event_choice` 放弃 → 全表没人认领。
        存证：logs/1210-125208_接手/unknown/1210-125338_unknown_s96。
        坐标按该帧 1463x823 归一化后放到 1920x1080。
        """
        texts = [
            box(1724, 121, "跳过", 85, 49),
            box(597, 181, "C+", 39, 22),
            box(542, 270, "TEA", 38, 24),
            box(668, 273, "SODA", 49, 24),
            box(847, 399, "答应她们", 227, 67),
            box(849, 541, "拒绝她们", 221, 63),
        ]
        task = FakeTask(texts)
        self.assertEqual(task.options_not_paragraph(texts), [])     # 等长 → 当段落
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "答应她们")           # 先选第一个

    def test_choice_candidates_ignore_big_titles(self):
        """训练入口页的「备战 / 东部大赛」是大标题，不能当成竖向选项。"""
        texts = [
            box(505, 478, "备战", 232, 160),
            box(320, 540, "东部大赛", 602, 270),
            box(1534, 903, "启程", 134, 74),
        ]
        task = FakeTask(texts)
        self.assertEqual(task.choice_candidates(texts), [])

    def test_weekend_dialogue_not_choice(self):
        """周末首页的对话气泡（带逗号/问号/学校名）不能当选项。"""
        texts = [
            box(900, 250, "眼镜的度数又上涨了，教练", 400, 50),
            box(900, 320, "您可以陪我去配一副新的吗？", 400, 50),
            box(900, 390, "北空之丘女子高校", 400, 50),
        ]
        self.assertEqual(FakeTask(texts).choice_candidates(texts), [])

    def test_map_places_not_choice(self):
        """周末地图上的地点名是导航，不是事件选项。"""
        texts = [
            box(900, 250, "游戏厅", 200, 60),
            box(900, 350, "公园", 200, 60),
            box(900, 450, "步行街", 200, 60),
        ]
        self.assertEqual(FakeTask(texts).choice_candidates(texts), [])

    def test_weekend_visited_not_reentered(self):
        """餐厅已经去过 → 不再进，改去公园兜底（训练流缺口读不到）。"""
        texts = [
            box(900, 250, "游戏厅", 200, 60),
            box(900, 350, "公园", 200, 60),
            box(900, 450, "餐厅", 200, 60),
        ]
        task = FakeTask(texts)
        task.day_state().visited = {"餐厅"}
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[0], ("click_box", "公园", 1000, 380))

    def test_dialog_continue_yields_to_choice(self):
        """三选一页的「跳过」是灰的，dialog_continue 必须让位。"""
        texts = [
            box(1720, 121, "跳过", 84, 46),
            box(750, 332, "更衣室加设空衣柜", 424, 59),
            box(700, 471, "JellyRabbit毛绒玩具", 528, 65),
            box(780, 612, "了解千圣的想法", 370, 59),
        ]
        task = FakeTask(texts)
        self.assertFalse(task.handle_dialog_continue(texts))


class PanelGainParsing(unittest.TestCase):
    """科目页面板「主+副」读数（2026-11-16 新排序的输入）。

    误抓一次就会让排序选错科目，所以把已知的三种 OCR 写法都钉住。
    """

    @staticmethod
    def _task(texts):
        return FakeTask(texts)

    def _panel(self, rows):
        """按真实版式摆六维面板：左列 投射/弹跳/运控，右列 体能/防守/意识。"""
        texts = []
        left = [("投射", 210, 831), ("弹跳", 210, 905), ("运控", 210, 979)]
        right = [("体能", 787, 831), ("防守", 787, 905), ("意识", 787, 979)]
        for name, x, y in left + right:
            texts.append(box(x, y, name, 90, 50))
            value = rows.get(name)
            if value:
                texts.append(box(x + 100, y, value, 200, 50))
        return texts

    def test_slash_gain_is_read(self):
        """`551/+88` 读成 88；`C+354` 的评级 `+` 不算（纯文本兜底也不认 `±`）。

        `±` 是红 `+` 的误读，但这里没有笔画宽度可估位数，`±90` 会读成 90；
        还原 `±` 只在 `panel_gains_all` 里做，见下方 `test_plus_misread_as_pm`。
        """
        texts = self._panel({"投射": "551/+88", "防守": "C+354/±90"})
        task = self._task(texts)
        self.assertEqual(task.read_panel_gains(texts, "投射"), (88, 0))

    def test_grade_letter_gain_not_matched(self):
        """`C +354`（OCR 把字母和加号拆开）不能当成 +354 的增量。"""
        texts = self._panel({"投射": "C +354/1755"})
        task = self._task(texts)
        self.assertIsNone(task.read_panel_gains(texts, "投射"))

    def test_sub_bigger_than_main_is_kept(self):
        """副比主大是**正常**的（同日实测：弹跳 9 / 意识 80），不能当旧帧丢掉。"""
        texts = self._panel({"投射": "+9", "防守": "+28"})
        task = self._task(texts)
        self.assertEqual(task.read_panel_gains(texts, "投射"), (9, 28))

    def test_glued_value_over_max_is_dropped(self):
        """`S+30` 被读成 303 这类黏连值要丢掉，不能当成 303 分。"""
        texts = self._panel({"投射": "303"})
        task = self._task(texts)
        self.assertIsNone(task.read_panel_gains(texts, "投射"))


class FailRateBanner(unittest.TestCase):
    """失败率药丸：蓝底白字必须读 0。

    2026-12-09 实拍：弹跳 0% 被读成 9%，超过 1% 上限，白休息了一天。
    存盘裁图 `tests/fixtures/fail_rate_0.png` 就是那帧的失败率药丸。
    """

    def _pill(self):
        path = os.path.join(ROOT, "tests", "fixtures", "fail_rate_0.png")
        img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(img)
        return img

    def test_zero_not_nine(self):
        if cv2 is None:
            self.skipTest("没有 cv2")
        self.assertEqual(image_task(self._pill()).fail_rate_from_banner(self._pill()), 0)

    def test_digit_gap_crop_reads_zero(self):
        """用「失败率」和「%」的框夹数字缝，不能把标签带进来。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        pill = self._pill()
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.6021 * 1463), int(0.2537 * 823)
        frame[y:y + pill.shape[0], x:x + pill.shape[1]] = pill
        texts = [box(948, 218, "失败率", 71, 31),
                 box(1041, 223, "%", 22, 22)]
        self.assertEqual(
            image_task(frame).read_fail_rate(texts, subject="弹跳"), 0)

    def test_leading_zero_vote_is_dropped(self):
        """`09` 是 `0` 粘上被裁掉一半的 `%`，不是 9%：前导零整票作废。

        2026-12-09：原彩 `09` / 白字 `0` 两票打平，旧规则取原彩 → 9% > 1%
        白休一天；作废后只剩白字 0。
        """
        if cv2 is None:
            self.skipTest("没有 cv2")
        task = image_task(np.zeros((823, 1463, 3), dtype=np.uint8))
        queue = ["09", "0"]

        def fake(img):
            return task._fail_rate_number(queue.pop(0))

        task._fail_rate_ocr = fake
        crop = np.ones((10, 10, 3), dtype=np.uint8)
        self.assertEqual(task.fail_rate_from_banner(crop, None), 0)
        self.assertIsNone(task._fail_rate_number("09失败率"))
        self.assertEqual(task._fail_rate_number("0%"), 0)
        self.assertEqual(task._fail_rate_number("24%"), 24)
        self.assertEqual(task._fail_rate_number("100%"), 100)


class SceneNameReread(unittest.TestCase):
    """名字带重读：2026-12-12 起只跑 1 次 OCR。"""

    def test_single_band_ocr(self):
        """整条带 1 次 OCR；不再用 20 个滑窗（多出来的全是单字碎片）。"""
        frame = np.ones((823, 1463, 3), dtype=np.uint8)
        calls = []

        def fake(img):
            calls.append(img.shape)
            return [box(0, 0, "球队经理", 80, 20),
                    box(100, 0, "和歌初咲", 100, 20)]

        task = image_task(frame, ocr=fake)
        names = task.reread_scene_names()
        self.assertEqual(len(calls), 1)
        self.assertEqual(names, ["球队经理", "和歌初咲"])


class SceneManagerCount(unittest.TestCase):
    """2026-12-20：识别经理/队友数不能用上一科/上一天的旧名字。"""

    @staticmethod
    def _task(captain=""):
        task = FakeTask([])
        task.config["指定队长"] = captain
        task.reread_scene_names = lambda: []
        return task

    def test_roster_name_is_mingyao_and_ocr_typo_aliases(self):
        task = self._task()
        self.assertEqual(task.canon_scene_name("洺瑶"), "洺瑶")
        self.assertEqual(task.canon_scene_name("洛瑶"), "洺瑶")
        self.assertEqual(task.canon_scene_name("SSR洺瑶"), "洺瑶")

    def test_manager_not_carried_from_previous_scene(self):
        """上一科/上一天留下的经理不能带进这一帧（空帧就是 0）。"""
        task = self._task()
        task._last_scene_names = ["球队经理", "真崎辉世", "洺瑶"]
        self.assertEqual(task.read_scene([]),
                         {"names": [], "manager": 0, "mates": 0})

    def test_captain_not_counted_as_mate_even_when_alone(self):
        task = self._task(captain="洺瑶")
        r = task.read_scene([box(700, 400, "洺瑶", 100, 40)])
        self.assertEqual(r["names"], ["洺瑶"])
        self.assertEqual(r["manager"], 0)
        self.assertEqual(r["mates"], 0)

    def test_missing_captain_does_not_subtract_a_real_mate(self):
        """洺瑶漏读时画面里有 2 个队友就该是 2，不能再盲减 1。"""
        task = self._task(captain="洺瑶")
        r = task.read_scene([
            box(500, 400, "希雅", 100, 40),
            box(700, 400, "真崎", 100, 40),
        ])
        self.assertEqual(r["names"], ["希雅·奥黛拉", "真崎辉世"])
        self.assertEqual(r["mates"], 2)

    def test_body_manager_and_three_mates(self):
        task = self._task(captain="洺瑶")
        r = task.read_scene([
            box(300, 400, "球队经理", 100, 40),
            box(450, 400, "真崎", 100, 40),
            box(600, 400, "闪堂", 100, 40),
            box(750, 400, "百目鬼", 100, 40),
            box(900, 400, "洺瑶", 100, 40),
        ])
        self.assertEqual(r["manager"], 1)
        self.assertEqual(r["mates"], 3)


class PanelGainImage(unittest.TestCase):
    """六维面板暴击 +45：红/金分色，不能被金色图标粘成 +458。"""

    def test_crit_45_read(self):
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "panel_gain_45.jpg")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        out = image_task(frame).panel_gains_all([])
        self.assertEqual(out.get("投射"), 45)
        self.assertEqual(out.get("运控"), 20)

    def test_small_secondary_gain(self):
        """小号 +9 不能被上限尾数读成 +90（2026-12-09 人工复核）。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "panel_gain_9.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        out = image_task(frame).panel_gains_all([])
        self.assertEqual(out.get("防守"), 9)
        self.assertEqual(out.get("运控"), 18)

    def test_small_text_only_gain(self):
        """+8 只有全帧文本带 `+`，mask/原彩都读不到时也要补回。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "panel_gain_8.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        texts = [box(167, 634, "投射", 70, 42),
                 box(360, 634, "/+80", 100, 42),
                 box(599, 692, "防守", 71, 42),
                 box(681, 691, "B+541/+16", 150, 42)]
        out = image_task(frame).panel_gains_all(texts)
        self.assertEqual(out.get("投射"), 8)
        self.assertEqual(out.get("防守"), 16)

    def test_plus_misread_as_pm(self):
        """红 `+` 压在上限上被读成 `±`：`414/±80` 仍是 +8，不能整行丢成 0。

        2026-12-09 18:32:24 实跑：防守预览时 投射 行读成 `414/±80`，
        mask 对两笔画的红 `+8` 又认不出 → 副报 0，防守 18 分输给体能 26 分。
        """
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "panel_gain_8.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        texts = [box(167, 634, "投射", 70, 42),
                 box(360, 634, "/±80", 100, 42),
                 box(599, 692, "防守", 71, 42),
                 box(681, 691, "B+541/+16", 150, 42)]
        out = image_task(frame).panel_gains_all(texts)
        self.assertEqual(out.get("投射"), 8)

    def test_grade_letter_widens_mask(self):
        """左边红色评级 `B` 落在值框边缘：不能被当成本行增量，`+8` 也不能读成 80。

        2026-12-09 实跑（1207-134902）：`489/+80` 是白字上限被红 +8 压住，
        旧实现拿**整块红 mask** 定位原彩裁图 → 左边界吃到评级、位宽估成两位，
        副报 80。几何范围只能取本行保留下来的连通块。
        """
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "panel_grade_widens.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        texts = [box(166, 634, "投射", 72, 41),
                 box(291, 631, "489/+80", 139, 45),
                 box(597, 691, "防守", 72, 46),
                 box(719, 690, "765/±16", 152, 43)]
        out = image_task(frame).panel_gains_all(texts)
        self.assertEqual(out.get("投射"), 8)
        self.assertEqual(out.get("防守"), 16)

    def test_right_col_two_digit_gain(self):
        """右列两字增量 +12 不能被 0.02 右缘裁掉（2026-12-09 人工复核）。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "panel_defense_12.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        out = image_task(frame).panel_gains_all([])
        self.assertEqual(out.get("防守"), 12)
        self.assertEqual(out.get("投射"), 10)

    def test_tineng_two_digit_gain(self):
        """体能两字增量 +14 不能被 0.02 右缘裁成 +1（2026-12-10 实拍 主报 0）。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "panel_tineng_14.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        out = image_task(frame).panel_gains_all([])
        self.assertEqual(out.get("体能"), 14)

    def test_tineng_gain_beside_fail_rate_pill(self):
        """体能 +6 紧挨失败率药丸：要读全增量，也不能把 0% 的 0 粘成 +60。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures",
                            "panel_tineng_6_pill.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        out = image_task(frame).panel_gains_all([])
        self.assertEqual(out.get("体能"), 6)
        self.assertEqual(out.get("意识"), 25)

    def test_decoration_plus2_dropped(self):
        """面板上的 +2 是评级/装饰，不是训练增量（游戏最低 +4）。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "panel_no_plus2.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.03 * 1463), int(0.66 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        out = image_task(frame).panel_gains_all([])
        self.assertEqual(out.get("运控"), 0)


class PanelGainSettle(unittest.TestCase):
    """主增量 0 = 预览徽章还没画完 → 换帧重读到出现（2026-12-10）。"""

    @staticmethod
    def _task(seq):
        task = image_task(np.zeros((823, 1463, 3), dtype=np.uint8))
        calls = []

        def fake(texts, subject=None):
            calls.append(subject)
            return seq[min(len(calls), len(seq)) - 1]

        task._ocr_region = lambda *a, **k: []
        task.next_frame = lambda: None
        task.read_panel_gains = fake
        return task, calls

    def test_retries_until_main_gain_renders(self):
        task, calls = self._task([(0, 7), (0, 7), (14, 7)])
        self.assertEqual(task.read_panel_gains_settled("防守"), (14, 7))
        self.assertEqual(len(calls), 3)

    def test_no_retry_when_main_gain_present(self):
        task, calls = self._task([(20, 10), (0, 0)])
        self.assertEqual(task.read_panel_gains_settled("防守"), (20, 10))
        self.assertEqual(len(calls), 1)

    def test_gives_up_after_tries(self):
        task, calls = self._task([(0, 12)])
        self.assertEqual(task.read_panel_gains_settled("防守"), (0, 12))
        self.assertEqual(len(calls), 3)


class PanelCropDevOnly(unittest.TestCase):
    """六维面板裁图只给开发版写（2026-12-28）：安装版每局 120 张全堆 run/。

    安装版「保存调试存证」默认关 → round_dir 为空 → 目录兜底成 run，
    实测堆到 5.1 GB；而且没有任何代码读它。
    """

    def _task(self, save=True):
        from unittest import mock
        task = image_task(np.full((823, 1463, 3), 60, dtype=np.uint8))
        task.evidence = mock.Mock(save=save, round_dir="")
        task.log_debug = lambda *a, **k: None
        return task

    def _run(self, task, dev, tmp):
        from unittest import mock
        from src.tasks.training import config_spec, constants
        with mock.patch.object(config_spec, "is_dev_build", return_value=dev), \
                mock.patch.object(constants, "PROJECT_ROOT", tmp):
            task.dump_panel_crop("防守")
        return [name for _dp, _dn, files in os.walk(tmp) for name in files]

    def test_packaged_build_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._run(self._task(), False, tmp), [])

    def test_dev_build_with_save_writes_crop(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(len(self._run(self._task(), True, tmp)), 1)

    def test_dev_build_without_save_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._run(self._task(save=False), True, tmp), [])


class EquipmentCounting(unittest.TestCase):
    """器材卡按 x 聚类：MAX 卡的深色胶囊底不能再算一张。"""

    def test_three_cards_two_full(self):
        if cv2 is None:
            self.skipTest("没有 cv2")
        path = os.path.join(ROOT, "tests", "fixtures", "equip_bars_3cards.png")
        crop = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        x, y = int(0.18 * 1463), int(0.700 * 823)
        frame[y:y + crop.shape[0], x:x + crop.shape[1]] = crop
        texts = [box(517, 579, "MAX", 60, 28),
                 box(668, 579, "MAX", 59, 27)]
        self.assertEqual(image_task(frame).read_equipment(texts), (3, 2))


class SubjectScoreWeights(unittest.TestCase):
    """科目打分权重（2026-10-27 定稿，2026-11-14 进 `strategy/params.json`）。"""

    def test_weights(self):
        r = {"mates": 2, "equip": 1, "manager": 1, "gold": 1, "color": 1}
        self.assertAlmostEqual(FakeTask.subject_score(r), 2 + 1 + 2.2 + 1.1 + 1.3, places=4)

    def test_crit_plus_equip_outranks_manager(self):
        """2026-11-17 口径：彩框 1.3 + 器材 1.0 = 2.3，压过经理 2.2。

        框是器材/经理经验满了才点亮的，所以比较的是「框 + 器材」的总档位。
        """
        crit = {"mates": 0, "equip": 1, "manager": 0, "gold": 0, "color": 1}
        mgr = {"mates": 0, "equip": 0, "manager": 1, "gold": 0, "color": 0}
        self.assertGreater(FakeTask.subject_score(crit), FakeTask.subject_score(mgr))

    def test_weights_live_in_params(self):
        """2026-11-14：五个权重进策略参数表，代码不再写死。"""
        from src.tasks.training import params
        w = params.get("scoring")
        for key in ("mate", "equip", "manager", "gold_ring", "color_ring"):
            self.assertIn(key, w)
        # 2026-11-17 排序口径：彩框+器材(2.3) > 经理(2.2) > 金框+器材(2.1)
        self.assertGreater(w["color_ring"] + w["equip"], w["manager"])
        self.assertGreater(w["manager"], w["gold_ring"] + w["equip"])

    def test_crit_border_excludes_gold_border(self):
        """彩框和金框互斥：彩虹边框里有一段橙黄，不能不互斥地双重计分。

        两者同源（装备/经理经验满了才亮），用户 2026-10-27 截图确认：
        科目按钮彩框 ↔ 中间装备卡彩框，是同一个来源。
        """
        task = FakeTask([])
        task.has_crit_border = lambda texts=None, subject=None: True
        task.has_gold_border = lambda texts=None, subject=None: True   # 即使金框也判 True
        task.read_equipment = lambda texts: (1, 1)
        task.read_scene = lambda texts: {"names": [], "mates": 0, "manager": 0}
        r = task.analyze_preview([])
        self.assertTrue(r["crit"])
        self.assertEqual(r["color"], 1)
        self.assertEqual(r["gold"], 0)                     # 彩框优先，金框不计
        self.assertAlmostEqual(task.subject_score(r), 1 + 1.3, places=4)

    def test_borders_come_from_button_not_from_cards(self):
        """金框/彩框只看科目按钮外圈；器材卡再多也不额外加分（避免重复计分）。"""
        task = FakeTask([])
        task.has_gold_border = lambda texts=None, subject=None: True
        task.has_crit_border = lambda texts=None, subject=None: False
        task.read_equipment = lambda texts: (3, 2)          # 3 张卡、2 张满经验
        task.read_scene = lambda texts: {"names": [], "mates": 0, "manager": 0}
        r = task.analyze_preview([])
        self.assertEqual(r["gold"], 1)
        self.assertEqual(r["color"], 0)
        self.assertEqual(r["equip"], 3)
        # 装备只按张数算一次，不会因为「卡是金框」翻倍
        self.assertAlmostEqual(task.subject_score(r), 3 + 1.1, places=4)
        # 旧实现「数器材卡上的金框」已经删掉，防止有人再把它加回来重复计分
        self.assertFalse(hasattr(task, "count_gold_cards"))

    def test_ring_threshold_ignores_selection_highlight(self):
        """选中行天然就比别的行橙（0.075~0.114），不能当成金框。

        2026-10-27 第六局：21 次选科目报 13 次金框，用户当场指出「刚才没有金框」。
        真彩虹框实测 0.333，西瓜图标那行 0.100。
        """
        self.assertFalse(ring_is_border(0.114, 0.027))      # 旧门限 0.10 会误判
        self.assertFalse(ring_is_border(0.103, 0.027))
        self.assertFalse(ring_is_border(0.100, 0.024))      # 西瓜图标
        self.assertFalse(ring_is_border(0.150, 0.005))      # 低于绝对下限
        self.assertTrue(ring_is_border(0.333, 0.024))       # 真彩虹/金框
        self.assertFalse(ring_is_border(0.431, 0.554))      # 度假页：整屏都黄，基线也高
        self.assertTrue(ring_is_border(0.333, None, floor=CRIT_RING_MIN))


class PtPointsPage(unittest.TestCase):
    """PT 活动积分结算页（2026-12-30 修：这一页以前会把机器人卡死）。

    实跑证据（logs/ok-script.log 2026-12-30 01:48、ok-script.2026-12-29.log 22:49）：
    这一页**没有按钮**，推进方式是点「游戏进度」下面那条积分横幅，每点一下
    奖励预览往前滚一格，滚到底才出现右下角「下一步」。

    旧版没人认领它 → 机器人退到「点最大的非按钮文字」兜底（flow._unknown_anchor）
    → 每拍点积分数字（837,564）→ 数字只是滚动、页面不推进 → 13 拍后被冬季
    未知拦截挂起（「冬季图鉴：未识别页面「活动积分580000pt」」）。

    夹具坐标取自 2026-12-30 01:48 实跑 OCR（1600x900）。
    """

    def page(self, with_next=False):
        """这一页的 OCR 框（1600x900 实拍坐标，项目自己的 OCR 量出来的）。"""
        texts = [
            box(685, 147, "恭喜获得", 221, 60),
            box(715, 253, "获得活动积分", 166, 31),
            box(375, 309, "· 评分", 78, 38),
            box(1097, 311, "+14764pt", 128, 35),
            box(375, 363, "·活动加成总计", 180, 31),
            box(1148, 363, "+40%", 75, 30),
            box(376, 416, "· 获得的活动积分", 204, 28),
            box(1097, 413, "+15000pt", 129, 34),
            box(741, 488, "游戏进度", 117, 35),
            box(674, 540, "活动积分580000pt", 327, 46),
            box(481, 630, "冰岚结晶", 115, 36),
            box(512, 679, "下一奖励", 94, 29),
            box(670, 680, "剩余37150pt", 153, 28),
        ]
        if with_next:
            texts.append(box(1275, 800, "下一步", 260, 65))
        return texts

    def test_page_is_recognized(self):
        from src.tasks.training.pages import is_page
        task = FakeTask(self.page())
        self.assertTrue(is_page(task, self.page(), "pt_points"))

    def test_regular_settlement_page_is_not_pt_points(self):
        """普通「恭喜获得 / 训练奖励」页不是活动积分页（别抢走）。"""
        from src.tasks.training.pages import is_page
        texts = [box(561, 118, "恭喜获得", 182, 55),
                 box(607, 211, "训练奖励", 93, 32),
                 box(682, 622, "下一步", 282, 59)]
        task = FakeTask(texts)
        self.assertFalse(is_page(task, texts, "pt_points"))

    def test_never_clicks_the_point_number(self):
        """绝不点积分数字：它是纯展示文本，点了没反应（用户 2026-12-30 确认）。

        旧版每拍点它 (838,563)，数字只是自己滚到最终值、页面不推进 ——
        点了 13 下后被冬季未知拦截挂起。
        """
        texts = self.page()
        number = next(t for t in texts if "活动积分" in t.name and "pt" in t.name)
        num_cx = number.x + number.width / 2
        num_cy = number.y + number.height / 2
        task = FakeTask(texts)
        self.assertTrue(task.handle_pt_points(texts))
        x, y = task.actions[-1][1], task.actions[-1][2]
        self.assertNotAlmostEqual(x / task.width, num_cx / task.width, places=2)
        self.assertNotAlmostEqual(y / task.height, num_cy / task.height, places=2)

    def test_clicks_gap_between_background_buttons(self):
        """还没推进 → 点背景层两颗按钮中间的缝隙（用户 2026-12-30 指出）。"""
        task = FakeTask(self.page())
        self.assertTrue(task.handle_pt_points(self.page()))
        self.assertEqual(task.actions[-1][0], "click")
        x, y = task.actions[-1][1], task.actions[-1][2]
        # 实测 1600x900 → (800, 799)：缝隙在两颗背景按钮中间、正中偏下
        # （断言放宽到 0.3%：比例换算后 int 截断有 1px 误差）
        self.assertAlmostEqual(x / task.width, 0.4997, places=2)
        self.assertAlmostEqual(y / task.height, 0.8878, places=2)

    def test_clicks_next_when_it_appears(self):
        """滚到底出现「下一步」→ 点掉它。"""
        texts = self.page(with_next=True)
        task = FakeTask(texts)
        self.assertTrue(task.handle_pt_points(texts))
        self.assertEqual(task.actions[-1][1], "下一步")

    def test_register_player_does_not_claim_this_page(self):
        """这页归 handle_pt_points，注册球员 handler 不许抢（也不许误报卡住）。"""
        texts = self.page()
        task = FakeTask(texts)
        task._register_stage = "next"
        self.assertFalse(task.handle_register_player(texts))
        self.assertEqual(task.actions, [])

    def test_handler_order_pt_before_register(self):
        """顺序表里 handle_pt_points 必须排在 handle_register_player 前面。"""
        from src.tasks.training.handlers import HANDLERS
        names = [h.__name__ for h in HANDLERS]
        self.assertIn("handle_pt_points", names)
        self.assertLess(names.index("handle_pt_points"),
                        names.index("handle_register_player"))

    def test_classifier_picks_pt_points_not_result(self):
        """分类器必须判成 pt_points（这页带「恭喜获得」，会被 result 也命中）。

        `PRIORITY` 没登记的话这里会 KeyError —— 页面一多就炸。
        """
        from src.tasks.training.pages import classify_page
        texts = self.page()
        task = FakeTask(texts)
        page, candidates = classify_page(task, texts)
        self.assertEqual(page, "pt_points")
        self.assertIn("result", candidates)      # 有意重叠：登记在白名单里

    def test_priority_table_covers_all_anchors(self):
        """每个页面锚点都要在 PRIORITY 里登记（漏一个 = 分类时 KeyError）。"""
        from src.tasks.training.pages import PRIORITY, _ANCHORS
        self.assertEqual(set(_ANCHORS) - set(PRIORITY), set())
        self.assertEqual(set(PRIORITY) - set(_ANCHORS), set())

    def test_pt_points_beats_result_in_priority(self):
        """pt_points 必须排在 result 前面，否则路由交给 handle_result 会卡住。"""
        from src.tasks.training.pages import PRIORITY
        self.assertLess(PRIORITY["pt_points"], PRIORITY["result"])

    def test_overlap_is_registered_as_expected(self):
        """pt_points/result 的重叠要登记，否则每局刷「分类冲突」告警。"""
        from src.tasks.training.pages import only_expected_overlaps
        self.assertTrue(only_expected_overlaps(
            "pt_points", ("pt_points", "result")))


class RegisterPlayerFlow(unittest.TestCase):
    """一局打完的注册球员收尾（用户 2026-10-27 提供的 6 屏截图）。

    2026-12-29 用户口径：局末**不再编队**，只回大厅 —— 下一步 → 前往主界面。
    旧版是六步（还有编队 → 自动编队 → 保存调整 → 关闭 → « 返回），已删。
    """

    def test_band_page_without_entry_is_untouched(self):
        """玩家自己从阵容菜单进的战术板：没走过第 1 步，一个字都不能点。"""
        texts = [
            box(100, 80, "战术板", 160, 40),
            box(1120, 980, "自动编队", 280, 60),
            box(600, 980, "保存调整", 280, 60),
        ]
        task = FakeTask(texts)
        self.assertFalse(task.handle_register_player(texts))
        self.assertEqual(task.actions, [])

    def test_two_steps_in_order(self):
        task = FakeTask([])

        p1 = [box(700, 240, "注册球员", 200, 40),
              box(1150, 950, "下一步", 300, 60),
              box(400, 950, "记录笔记", 300, 60)]
        self.assertTrue(task.handle_register_player(p1))
        # 点的是「下一步」文字框中心（第一次 tries=1 不加偏移）
        self.assertEqual(task.actions[-1][0], "click")
        self.assertEqual(task.actions[-1][1:], (1300, 980))
        self.assertEqual(task._register_stage, "next")

        # 第 2 步：点「前往主界面」回大厅，**不点「编队」**（2026-12-29 用户口径）
        p2 = [box(600, 200, "训练结束", 240, 40),
              box(1600, 800, "编队", 200, 60),
              box(700, 800, "前往主界面", 260, 60)]
        self.assertTrue(task.handle_register_player(p2))
        self.assertEqual(task.actions[-1][1], "前往主界面")
        self.assertEqual(task._register_stage, "back")

    def test_team_edit_page_is_not_touched(self):
        """局末不再编队：编队详情页（重置/自动选择/保存编队）一个字都不能点。"""
        page = [box(940, 550, "重置", 90, 34),
                box(1120, 550, "自动选择", 190, 40),
                box(1000, 645, "保存编队", 240, 50)]
        task = FakeTask(page)
        task._register_stage = "next"
        self.assertFalse(task.handle_register_player(page))
        self.assertEqual(task.actions, [])

    def test_band_page_is_not_touched_after_next(self):
        """走过第 1 步后，战术板页也不碰（自动编队会改玩家阵容）。"""
        page = [box(100, 80, "战术板", 160, 40),
                box(1120, 980, "自动编队", 280, 60),
                box(600, 980, "保存调整", 280, 60)]
        task = FakeTask(page)
        task._register_stage = "next"
        self.assertFalse(task.handle_register_player(page))
        self.assertEqual(task.actions, [])

    def test_event_prose_with_training_end_is_not_register_popup(self):
        """事件页正文含「训练结束后…」不能被当成本局收尾弹窗。

        2026-10-27 18:12 实跑：「训练结束后，米歇尔理事长拿来了一本穴位按摩秘籍」
        三选一事件被判成收尾弹窗，随手点了最右边的黄按钮，事件等于乱选。
        """
        texts = [
            box(360, 300, "训练结束后，米歇尔理事长拿来了一本穴位按摩秘籍", 700, 30),
            box(300, 620, "放弃按摩", 200, 40),
            box(700, 620, "安心按摩", 200, 40),
        ]
        task = FakeTask(texts)
        self.assertIsNotNone(task.match_text(texts, "训练结束"))     # 包含匹配会命中正文
        self.assertIsNone(task.exact_text(texts, ("训练结束",)))      # 但没有独立标题框
        self.assertFalse(task.handle_register_player(texts))

    def test_training_end_popup_wins_over_next_step(self):
        """弹窗正文含「注册球员」、背后还露着「下一步」时，必须点「前往主界面」。

        2026-10-28 18:17 实跑：训练结束弹窗上「注册球员」出现在正文
        「成为注册球员后，可以编队加入队伍。」，而背景页的「下一步」仍在右侧下方，
        结果第 1 步抢到了，一直点被弹窗盖住的「下一步」，空烧 890 拍。

        2026-12-29 用户口径：点「前往主界面」回大厅，不再点「编队」。
        """
        texts = [
            box(323, 138, "训练结束", 138, 43),
            box(702, 333, "辛苦了！", 123, 40),
            box(487, 383, "成为注册球员后，可以编队加入队伍。", 552, 36),
            box(499, 621, "前往主界面", 182, 48),
            box(913, 620, "编队", 79, 49),
            box(921, 757, "下一步", 87, 29),        # 被弹窗盖住的背景按钮
        ]
        task = FakeTask(texts)
        self.assertTrue(task.handle_register_player(texts))
        self.assertEqual(task.actions[-1][1], "前往主界面")
        self.assertEqual(task._register_stage, "back")

    def test_tick_cap_gives_up(self):
        """同一个 stage 连续 20 拍没推进 → 放弃（不许无限重试）。"""
        texts = [box(499, 621, "前往主界面", 182, 48),
                 box(323, 138, "训练结束", 138, 43)]
        task = FakeTask(texts)
        task.click_box = lambda box, **kw: None            # 点了也不动
        gave_up = None
        for i in range(1, 31):
            if not task.handle_register_player(texts):
                gave_up = i
                break
        self.assertIsNotNone(gave_up, "连续 30 拍都没放弃，说明拍数上限没生效")
        self.assertLessEqual(gave_up, 25)

    def test_register_player_still_before_popup(self):
        """注册流程必须排在 handle_popup 前面。

        原因：「训练结束」弹窗叠在上一页（注册球员页）上面，
    背景那页的「下一步」仍读得到 —— 排序错了会点被盖住的按钮。
        """
        from src.tasks.training.handlers import HANDLERS
        names = [h.__name__ for h in HANDLERS]
        self.assertLess(names.index("handle_register_player"), names.index("handle_popup"))


class RingDetection(unittest.TestCase):
    """金框/彩框必须量**指名科目的那一行**；指名的行不存在时判无框。

    2026-10-27 17:04 事故：探测「防守」时 OCR 没认出防守那行，代码兜底退回
    「决定所在行」= 投射，于是投射的金框 0.482 被记到防守头上，
    两个科目同分 4.30，真正的金框科目被挤掉。
    """

    def _frame_with_gold_ring(self, cy, cx=1555, color=(25, 225, 255)):
        """在 (cx, cy) 这一行画一圈**真金框**：左右两条窄金柱 + 上下横边。

        几何照实拍（1463x823 量到竖边宽 6~10px、两条间距 270px≈0.185w、
        横边在 cy-55 / cy+45 → 0.058h）。2026-12-10 二次修订后判据只认**竖边**，
        横边也画上是为了让合成分帧和真帧同形 —— 邻居行的横边正是旧判据的误判源。

        2026-11-02 `f0deeef` 把判据改成「按 G 通道分色」之后，金框像素额外要求
        `G >= GOLD_PIX_G_MIN(200)` 且 `hue >= GOLD_PIX_HUE_MIN(18)`
        —— 因为**橙黄按钮体本身就是 G≈171 / hue≈15**，只用饱和+亮度分不开。
        真金框实测 G≈221+、hue≈25：`color` 默认 `(25, 225, 255)` → HSV(26,230,255)。
        `color` 可覆盖，供 `test_orange_button_body_is_not_gold` 反证用。
        """
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        h, w = frame.shape[:2]
        bar = max(6, int(w * 0.006))
        half_w = int(w * 0.185 / 2)
        half_h = int(h * 0.058)
        x1, x2 = cx - half_w, cx + half_w
        frame[cy - half_h - bar:cy + half_h + bar, x1 - bar:x1] = color    # 左
        frame[cy - half_h - bar:cy + half_h + bar, x2:x2 + bar] = color    # 右
        frame[cy - half_h - bar:cy - half_h, x1:x2] = color                # 上
        frame[cy + half_h:cy + half_h + bar, x1:x2] = color                # 下
        return frame

    def test_named_row_only(self):
        cy_hit, cy_other = 300, 700
        frame = self._frame_with_gold_ring(cy_hit)
        texts = [
            box(1500, cy_hit - 33, "投射", 110, 66),
            box(1500, cy_other - 33, "体能", 110, 66),
        ]
        task = DryRunTask(frame, texts)
        self.assertTrue(task.has_gold_border(texts, subject="投射"))
        self.assertFalse(task.has_gold_border(texts, subject="体能"))

    def test_horizontal_edges_only_is_not_gold(self):
        """只有横边、没有竖边的不算金框（2026-12-10：邻居行的框边从上方扫进来）。"""
        cy = 300
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        h, w = frame.shape[:2]
        x1, x2 = 1555 - int(w * 0.185 / 2), 1555 + int(w * 0.185 / 2)
        frame[cy - int(h * 0.062):cy - int(h * 0.055), x1:x2] = (25, 225, 255)
        frame[cy + int(h * 0.055):cy + int(h * 0.062), x1:x2] = (25, 225, 255)
        texts = [
            box(1500, cy - 33, "投射", 110, 66),
            box(1500, 667, "体能", 110, 66),
        ]
        task = DryRunTask(frame, texts)
        self.assertFalse(task.has_gold_border(texts, subject="投射"))

    def test_neighbour_frames_do_not_mark_middle_row(self):
        """两行金框夹一行无框时，中间那行不能被判成有框（实拍 1210-121742_candidate00）。"""
        frame = self._frame_with_gold_ring(300) | self._frame_with_gold_ring(500)
        texts = [
            box(1500, 267, "投射", 110, 66),
            box(1500, 367, "弹跳", 110, 66),
            box(1500, 467, "防守", 110, 66),
            box(1500, 567, "体能", 110, 66),
            box(1500, 667, "运控", 110, 66),
            box(1500, 767, "意识", 110, 66),
        ]
        task = DryRunTask(frame, texts)
        self.assertTrue(task.has_gold_border(texts, subject="投射"))
        self.assertFalse(task.has_gold_border(texts, subject="弹跳"))
        self.assertTrue(task.has_gold_border(texts, subject="防守"))
        self.assertFalse(task.has_gold_border(texts, subject="体能"))

    def test_decide_button_gold_is_not_ring(self):
        """选中行右侧「决定」的金色不能被算成这一行的金框。"""
        cy = 300
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        frame[cy - 24:cy + 24, 1768:1880] = (25, 225, 255)         # 决定底板
        texts = [
            box(1500, cy - 33, "投射", 110, 66),
            box(1500, 667, "体能", 110, 66),
            box(1768, cy - 24, "决定", 158, 48),
        ]
        task = DryRunTask(frame, texts)
        self.assertFalse(task.has_gold_border(texts, subject="投射"))

    def test_missing_row_is_not_gold(self):
        """指名的科目这一帧没认出来 → 不能拿「决定所在行」顶替。"""
        frame = self._frame_with_gold_ring(300)
        texts = [
            box(1500, 270, "投射", 110, 66),
            box(1500, 670, "体能", 110, 66),
            box(1700, 830, "决定", 158, 111),
        ]
        task = DryRunTask(frame, texts)
        self.assertFalse(task.has_gold_border(texts, subject="防守"))

    def test_stray_gold_pixel_does_not_shift_span(self):
        """行带里孤立的金像素不能把「跨度」顶出去（2026-12-10 17:57 运控漏识别现场：
        行带里混进 x≈1009 的两个杂散金像素，跨度被撑到 0.267，真框反而判无）。"""
        frame = self._frame_with_gold_ring(300)
        frame[300:302, 1000:1002] = (25, 225, 255)     # 框外的一个孤立金点
        texts = [
            box(1500, 267, "投射", 110, 66),
            box(1500, 667, "体能", 110, 66),
        ]
        task = DryRunTask(frame, texts)
        self.assertTrue(task.has_gold_border(texts, subject="投射"))

    def test_orange_button_body_is_not_gold(self):
        """橙黄**按钮体**色（G=140 / hue=15）不能算金框。

        `f0deeef` 加 `G >= 200` 就是为了把这种色分出去（度假页整页橙黄按钮）。
        这条闸要是被谁「顺手放宽」，度假页 6 行会被判成 6 个金框 —— 用测试钉住。
        """
        frame = self._frame_with_gold_ring(300, color=(30, 140, 255))   # 橙黄按钮体
        texts = [
            box(1500, 270, "投射", 110, 66),
            box(1500, 670, "体能", 110, 66),
        ]
        task = DryRunTask(frame, texts)
        self.assertFalse(task.has_gold_border(texts, subject="投射"))


class CritBorderRules(unittest.TestCase):
    """彩框不该在噪声行上点亮（2026-10-31 用户：「只有一个彩框，怎么出现了两个」）。

    实拍帧 logs/debug/1031-195131_subject04.jpg 里只有「投射」带彩虹边，日志却给
    「弹跳」也记了彩虹 1（占比 0.214，旧半窗 ±0.06h + 旧门限 0.20）。
    在存盘帧上重算：半窗 0.050h 后真彩框 0.27~0.39、噪声行 0.00~0.11。
    """

    SUBJECTS = [("投射", 210), ("弹跳", 340), ("防守", 470),
                ("体能", 600), ("运控", 730), ("意识", 860)]

    def _frame(self, rainbow_rows=(), noise_rows=()):
        """1549x871 的科目页：rainbow_rows 画满彩边，noise_rows 画一点杂色。"""
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        h, w = frame.shape[:2]
        half = int(h * 0.050)
        x1, x2 = int(w * 0.74), int(w * 0.98)
        magenta = (255, 0, 255)                    # BGR
        for name, cy in self.SUBJECTS:
            if name in rainbow_rows:
                # 上下两条边各画 6px（真彩框）
                frame[cy - half + 2:cy - half + 8, x1 + 30:x2 - 30] = magenta
                frame[cy + half - 8:cy + half - 2, x1 + 30:x2 - 30] = magenta
            elif name in noise_rows:
                # 只盖住一小块（≈ 0.09 占比），模拟选中行/图标蹭到的那点杂色
                frame[cy - half + 2:cy - half + 5, x1 + 30:x1 + 180] = magenta
        return frame

    def _texts(self):
        return [box(1500, cy - 24, name, 110, 48) for name, cy in self.SUBJECTS]

    def test_only_real_rainbow_row(self):
        frame = self._frame(rainbow_rows=("投射",), noise_rows=("弹跳",))
        texts = self._texts()
        task = DryRunTask(frame, texts)
        self.assertTrue(task.has_crit_border(texts, subject="投射"))
        self.assertFalse(task.has_crit_border(texts, subject="弹跳"))
        self.assertFalse(task.has_crit_border(texts, subject="体能"))

    def test_weak_rainbow_still_counts(self):
        """0.157 这种「弱彩边」也要认（2026-10-31 20:31 周四实机：满经验 1、真彩边）。"""
        self.assertTrue(ring_is_border(0.157, 0.0,
                                       floor=CRIT_RING_MIN,
                                       factor=CRIT_RING_FACTOR))

    def test_noise_band_is_below_floor(self):
        """噪声带上限 0.109 / 选中行旧口径 0.213 那一类，不能被当成彩框。"""
        self.assertFalse(ring_is_border(0.109, 0.0,
                                        floor=CRIT_RING_MIN,
                                        factor=CRIT_RING_FACTOR))

    def test_all_rows_colorful_is_not_all_rainbow(self):
        """整页都带杂色时，光有绝对门限会把 6 行全判成彩框 —— 相对判据要挡住。"""
        frame = self._frame(rainbow_rows=[n for n, _ in self.SUBJECTS])
        texts = self._texts()
        task = DryRunTask(frame, texts)
        self.assertFalse(task.has_crit_border(texts, subject="投射"))

    def test_missing_row_is_not_crit(self):
        frame = self._frame(rainbow_rows=("投射",))
        texts = self._texts()
        task = DryRunTask(frame, texts)
        self.assertFalse(task.has_crit_border(texts, subject="防守流"))


class RainbowGachaBand(unittest.TestCase):
    """彩色扭蛋卡（2026-11-01 训练等级提升后解锁）：判据见 RAINBOW_BAND_*。

    实拍帧 logs/now.jpg（1549x871）重算：中间那张彩色卡的卡头横带色相摊在
    75~165，30° 一档有 3 档 ≥0.14（最大档 0.51）；同页两张金卡最大档 0.96~1.00。
    """

    def _frame(self, hues):
        """1920x1080 空帧，在中间那张卡的卡头横带（y 0.37~0.42、x 0.45~0.55）画竖条。

        hues = [(h, 占比), ...]，色相按下标均分宽度。
        """
        hsv = np.zeros((1080, 1920, 3), dtype=np.uint8)
        h, w = hsv.shape[:2]
        y1, y2 = int(h * 0.37), int(h * 0.42)
        x1, x2 = int(w * 0.45), int(w * 0.55)
        step = (x2 - x1) // len(hues)
        for i, hue in enumerate(hues):
            hsv[y1:y2, x1 + i * step:x1 + (i + 1) * step] = (hue, 255, 255)
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)

    def test_rainbow_band_is_color(self):
        task = DryRunTask(self._frame([30, 90, 150]), [])
        self.assertEqual(task.card_band_quality(0.5)[0], "彩")

    def test_gold_band_is_gold(self):
        task = DryRunTask(self._frame([22]), [])
        self.assertEqual(task.card_band_quality(0.5)[0], "金")

    def test_purple_band_is_purple(self):
        task = DryRunTask(self._frame([130]), [])
        self.assertEqual(task.card_band_quality(0.5)[0], "紫")

    def test_two_colors_is_not_color(self):
        """只有两档（金卡边缘蹭到背景那种）不能算彩色 —— 要 ≥3 档。"""
        task = DryRunTask(self._frame([22, 130]), [])
        self.assertNotEqual(task.card_band_quality(0.5)[0], "彩")

    def test_rainbow_in_extended_title_band(self):
        """2026-12-24：彩色「笔记继承」绿档在 0.34~0.36，旧 0.36~0.43 会误判成紫卡。"""
        hsv = np.zeros((1080, 1920, 3), dtype=np.uint8)
        h, w = hsv.shape[:2]
        y1, y2 = int(h * 0.34), int(h * 0.36)
        x1, x2 = int(w * 0.45), int(w * 0.55)
        step = (x2 - x1) // 3
        for i, hue in enumerate((75, 105, 135)):
            hsv[y1:y2, x1 + i * step:x1 + (i + 1) * step] = (hue, 255, 255)
        frame = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        task = DryRunTask(frame, [])
        self.assertEqual(task.card_band_quality(0.5)[0], "彩")

    def test_frosted_card_quality_uses_price_as_auxiliary(self):
        texts = gacha_texts([
            ("笔记继承", "立刻触发1次笔记继承"),
            ("推荐属性+", "主力两项推荐属性+24"),
            ("体能专注", "消耗所有精力，训练主力"),
        ], price=["120", "80", "60"])
        task = FakeTask(texts, qualities=["紫", "紫", "蓝"])
        real_q = task.card_band_quality
        task.card_band_quality = lambda cx: (real_q(cx)[0], 120, 95)
        cards = task.read_gacha_cards(texts)
        self.assertEqual([c["quality"] for c in cards], ["彩", "紫", "蓝"])

    def test_arcade_card_band_skips_rainbow(self):
        """游戏厅卡面不判彩色（`card_quality_at` 默认 rainbow=False），
        免得卡面高光/渐变被误判成彩色。"""
        task = DryRunTask(self._frame([30, 90, 150]), [])
        self.assertNotEqual(task.card_quality_at(0.5, 0.37, 0.42)[0], "彩")


class IconNoiseFilter(unittest.TestCase):
    """顶栏图标被 OCR 读成的假汉字要丢掉（用户 2026-11-01）：

    「那不是字，是**历史记录**和**菜单**两个图标」。OCR 硬读成 `早三/昆三/数目三/…`，
    置信度 0.5~0.8，累计上万次，还会污染 `match_text` 的整段拼接判据。
    """

    def _task(self, boxes):
        return DryRunTask(np.zeros((1080, 1920, 3), dtype=np.uint8), boxes)

    def _icon(self, name, conf=0.6):
        # 右上角图标带里（cx≈0.82w, cy≈0.04h）
        return Box(x=1550, y=20, width=120, height=50, name=name, confidence=conf)

    def test_icon_garbage_is_dropped(self):
        names = ("早三", "昆三", "数目三", "战昆三色")
        for n in names:
            task = self._task([self._icon(n)])
            self.assertEqual(task.drop_icon_noise(task._texts), [], n)

    def test_real_text_with_san_is_kept(self):
        """三分威 / 三张卡 / 事件三选一 / 三倍经 / 降序三 是真文本，不能杀。"""
        for n in ("三分威", "三张卡", "事件三选一", "三倍经", "降序三"):
            task = self._task([box(700, 500, n, 200, 60)])
            self.assertEqual([t.name for t in task.drop_icon_noise(task._texts)], [n], n)

    def test_same_string_off_band_is_kept(self):
        """`三色` 这种串在屏幕中间（比如商品名）不能因为长得像就丢。"""
        task = self._task([box(700, 500, "三色", 200, 60)])
        self.assertEqual(len(task.drop_icon_noise(task._texts)), 1)


class StaminaBarFallback(unittest.TestCase):
    """专注条像素兜底：OCR 把 `/` 读成 `1`（571130 / 301130 / 333115）。

    药丸总宽是固定版式 0.2885w（实测 554/1920、447/1549、377/1307），
    填充比例反推专注与 OCR 正读值差 ≤1，所以斜杠读错时不再无解。
    """

    W, H = 1920, 1080
    LEFT, TOTAL = 386, 554          # 1920 宽实拍帧量出来的药丸位置/总宽

    def _frame(self, cur=57, mx=130, **kw):
        frame = np.full((self.H, self.W, 3), (250, 247, 240), dtype=np.uint8)
        left, total = kw.get("left", self.LEFT), kw.get("total", self.TOTAL)
        right = left + total
        fill_end = left + int(round(total * cur / float(mx)))
        y1, y2 = 10, 70
        frame[y1:y2, left:right] = (184, 195, 199)          # 灰色空段
        frame[y1:y2, left:fill_end] = (0, 238, 255)         # 黄色填充（H≈27）
        return frame

    def _pill_box(self, name, y=10):
        return box(self.LEFT, y, name, self.TOTAL, 40)

    def test_slash_read_as_one_is_recovered(self):
        """`571130`（= 57/130）用填充比例还原成 57。"""
        task = DryRunTask(self._frame(57, 130), [self._pill_box("571130")])
        state = task.top_bar(task._texts)
        self.assertEqual(state["stamina"], 57)
        self.assertEqual(state["stamina_max"], 130)
        self.assertTrue(any("专注条" in s for s in task.logs))

    def test_clean_ocr_is_kept(self):
        """OCR 读对了（57/130）就用 OCR 的值，不扰动。"""
        task = DryRunTask(self._frame(57, 130), [self._pill_box("57/130")])
        state = task.top_bar(task._texts)
        self.assertEqual((state["stamina"], state["stamina_max"]), (57, 130))
        self.assertEqual(task.logs, [])

    def test_wrong_digit_is_corrected(self):
        """OCR 某一位读错（87/115，实际 57/115）→ 以像素为准（±1，见 STAMINA_BAR 校准）。"""
        task = DryRunTask(self._frame(57, 115), [self._pill_box("87/115")])
        state = task.top_bar(task._texts)
        self.assertLessEqual(abs(state["stamina"] - 57), 1)
        self.assertTrue(any("按像素值算" in s for s in task.logs))

    def test_no_bar_means_no_guess(self):
        """没有专注条的帧（黑屏/其它页面）不许瞎猜。"""
        frame = np.zeros((self.H, self.W, 3), dtype=np.uint8)
        task = DryRunTask(frame, [self._pill_box("571130")])
        self.assertIsNone(task.top_bar(task._texts)["stamina"])

    def test_bar_at_odd_position_is_rejected(self):
        """药丸左沿不在 0.2010w（小游戏页那种 7/10 的条）→ 不采信像素值。"""
        task = DryRunTask(self._frame(57, 130, left=700),
                          [self._pill_box("571130", )])
        task._texts = [box(700, 10, "571130", self.TOTAL, 40)]
        self.assertIsNone(task.top_bar(task._texts)["stamina"])

    def test_blob_max_reused_when_digits_unreadable(self):
        """斜杠串整个没读到时，沿用本局读过的上限再按比例还原（±1）。"""
        task = DryRunTask(self._frame(57, 130), [])
        task._stamina_max_seen = 130
        state = task.top_bar([])
        self.assertEqual(state["stamina_max"], 130)
        self.assertLessEqual(abs(state["stamina"] - 57), 1)

    def test_same_frame_resolves_once(self):
        """同一帧里 top_bar 被调两次，结论必须一致（别 57/56 来回跳）。"""
        task = DryRunTask(self._frame(57, 130), [])
        task._stamina_max_seen = 130
        first = task.top_bar([])["stamina"]
        second = task.top_bar([])["stamina"]
        self.assertEqual(first, second)

    def test_candidates_disambiguate_which_digit_to_drop(self):
        """粘连串拆出来的候选里既有 71 也有 57 → 由专注条填充（约 44%）仲裁成 57。"""
        task = DryRunTask(self._frame(57, 130), [self._pill_box("571130")])
        mx, cands = task.stamina_candidates(task._texts, self.LEFT,
                                           self.LEFT + self.TOTAL)
        self.assertEqual(mx, 130)
        self.assertIn(57, cands)
        self.assertIn(71, cands)
        self.assertEqual(task.top_bar(task._texts)["stamina"], 57)

    def test_week_digit_glued_head(self):
        """周数也粘在头上（`333115` = 33/115）：候选仍在，仲裁取 33。"""
        task = DryRunTask(self._frame(33, 115), [self._pill_box("333115")])
        self.assertEqual(task.top_bar(task._texts)["stamina"], 33)


class TrialGate(unittest.TestCase):
    """快速比赛：三选一/二选一必须先进比赛才处理（2026-10-28 用户反馈）。"""

    def test_match_hud_detected(self):
        from src.tasks.TrialTask import TrialTask
        texts = [box(100, 20, "第2节", 80, 30), box(400, 20, "比分", 60, 30)]
        self.assertTrue(TrialTask._has_match_hud(texts))

    def test_lobby_page_is_not_match(self):
        from src.tasks.TrialTask import TrialTask
        texts = [box(60, 60, "强化", 90, 40), box(300, 660, "+99", 90, 40)]
        self.assertFalse(TrialTask._has_match_hud(texts))


class LobbySubpage(unittest.TestCase):
    """大厅子菜单（强化/招募/卡池）任务一律不动（2026-10-28 用户反馈）。"""

    def test_upgrade_page_is_ignored(self):
        texts = [
            box(60, 60, "强化", 90, 40),
            box(300, 420, "等级27", 120, 36),
            box(300, 600, "额外零用钱", 140, 32),
            box(300, 660, "+99", 90, 40),
        ]
        task = FakeTask(texts)
        self.assertTrue(task.is_lobby_subpage(texts))

    def test_training_flow_not_ignored(self):
        """真正训练页里也有「强化」字样（器材强化），不能误伤。"""
        texts = [box(60, 60, "强化", 90, 40),
                 box(600, 120, "失败率0%", 120, 32),
                 box(1700, 800, "决定", 150, 60)]
        task = FakeTask(texts)
        self.assertFalse(task.is_lobby_subpage(texts))

    def test_training_scenario_page_is_not_lobby_subpage(self):
        """训练剧本页右侧有「强化/图鉴/成就」页签，但它必须放行。

        2026-10-29 实跑：从大厅点「训练」进来后整页被判成大厅子菜单，
        任务不点「启程」也不走兜底，5 秒后看门狗点屏幕中央，连续 3 轮直接停任务。
        """
        texts = [box(47, 38, "《", 47, 40),
                 box(124, 40, "训练剧本", 137, 38),
                 box(897, 112, "大师模式", 125, 37),
                 box(1413, 171, "强化", 75, 44),
                 box(1347, 327, "训练记录", 141, 43),
                 box(409, 398, "备战", 186, 104),
                 box(1238, 729, "启程", 108, 59)]
        task = FakeTask(texts)
        self.assertFalse(task.is_lobby_subpage(texts))
        called = {}
        task.click_text_and_expect = (
            lambda t, name, expect, **kw: called.setdefault("name", name) or True)
        self.assertTrue(task.handle_training_entry(texts))
        self.assertEqual(called.get("name"), "启程")


class EventCardChoices(unittest.TestCase):
    """底排横向 3 选 1 大卡（按摩事件那种）：按期望值选，不能卡死。

    2026-10-28 实跑：放弃按摩(属性+10) / 安心按摩(70%属性+30) / 神秘按摩(30%属性+60)，
    三个白底大卡既不是居中一列也不是黄色按钮 → 没有 handler 认领 → 卡死停任务。
    """

    def test_massage_event_picks_best_ev(self):
        texts = [
            box(60, 40, "第2周", 90, 34), box(200, 40, "星期四", 90, 34),
            box(420, 330, "训练结束后，米歇尔理事长拿来了一本穴位按摩秘籍", 700, 37),
            box(240, 700, "放弃按摩", 170, 45),
            box(700, 700, "安心按摩", 170, 45),
            box(1170, 700, "神秘按摩", 170, 45),
            box(240, 760, "属性+10", 130, 33),
            box(640, 760, "70%概率 属性+30", 260, 37),
            box(1110, 760, "30%概率 属性+60", 260, 37),
        ]
        task = FakeTask(texts)
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "安心按摩")     # EV 21 > 18 > 10

    def test_stamina_does_not_buy_attribute_points(self):
        """2026-11-03：混合选项里的精力不能再折成属性分。

        旧实现「属性+3，精力+30」= 3 + 6 = 9 分，会压过「属性+8」= 8 分；
        精力是好事，但它和属性不是同一把尺子 —— 差的那 5 点属性
        不可能靠回 30 精力补回来（用户口径：回精力不如一点属性）。
        精力现在只在属性打平时当次级比较（且要按余量封顶）。
        """
        texts = [
            box(60, 40, "第2周", 90, 34), box(200, 40, "星期四", 90, 34),
            box(380, 16, "54/130", 210, 53),
            box(240, 700, "普通训练", 170, 45),
            box(900, 700, "特训", 170, 45),
            box(240, 760, "属性+3，精力+30", 260, 37),
            box(900, 760, "属性+8", 130, 33),
        ]
        task = FakeTask(texts)
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "特训")

    def test_usable_stamina_capped_by_room(self):
        """精力按「这次真能用上」封顶：满精力时回 30 点 = 0 分。"""
        effs = [box(0, 0, "精力+30", 200, 40)]
        task = FakeTask([])
        self.assertEqual(task.usable_stamina(effs, 0), 0)       # 满精力
        self.assertEqual(task.usable_stamina(effs, 12), 12)     # 只剩 12 点余量
        self.assertEqual(task.usable_stamina(effs, None), 30)   # 读不到顶栏 → 原样

    def test_park_story_body_does_not_hide_choice(self):
        """事件正文含「在公园」时仍由 handle_event_choice 认领，并选非回精力项。

        2026-11-13 实跑：篮球事故正文「篮球社集体在公园打街球时…」+
        「和大爷道歉(精力+10) / 把大爷扶起来」。旧判据用包含匹配把事件页排除，
        又被 weekend_map_page 当成地图，点不到按钮空转 3 次后停任务。
        """
        if cv2 is None:
            self.skipTest("没有 cv2")
        texts = [
            box(522, 479, "篮球社集体在公园打街球时，身为主力的她一个", 863, 40),
            box(536, 878, "和大爷道歉", 262, 60),
            box(1098, 878, "把大爷扶起来", 314, 60),
            box(585, 954, "精力+10", 166, 41),
            box(1130, 954, "获得体能上限", 244, 46),
        ]
        task = FakeTask(texts)
        # 两个黄色按钮边框（BGR：R>200 / G>150 / B<120），实测 419x128
        cv2.rectangle(task.frame, (406, 861), (926, 1020), (0, 180, 255), 5)
        cv2.rectangle(task.frame, (992, 861), (1512, 1020), (0, 180, 255), 5)
        self.assertTrue(task.handle_event_choice(texts))
        # 2026-12-30 用户口径：优先级改成「技能 > 精力 > 属性」，精力+10 只要
        # 缺口（上限−当前）> 门槛就选 —— 这帧缺口 39 > 10 → 选精力那张。
        # 旧规则（排除纯回精力）选的是「把大爷扶起来」（属性上限）。
        self.assertEqual(task.actions[-1][1], "和大爷道歉")

    def test_park_story_keeps_stamina_when_gap_unknown(self):
        """缺口**读不到**时：不猜、但也不放弃精力这一档 → 选精力那张。

        这页顶栏没有精力数据，门槛调大也不该把精力档直接丢掉
        （「能不能用上」由后面的「能用上的精力」决定）。
        门槛生效的场景见 tests/test_choices.py 的 test_stamina_skipped_when_gap_small。
        """
        if cv2 is None:
            self.skipTest("没有 cv2")
        texts = [
            box(522, 479, "篮球社集体在公园打街球时，身为主力的她一个", 863, 40),
            box(536, 878, "和大爷道歉", 262, 60),
            box(1098, 878, "把大爷扶起来", 314, 60),
            box(585, 954, "精力+10", 166, 41),
            box(1130, 954, "获得体能上限", 244, 46),
        ]
        task = FakeTask(texts)
        cv2.rectangle(task.frame, (406, 861), (926, 1020), (0, 180, 255), 5)
        cv2.rectangle(task.frame, (992, 861), (1512, 1020), (0, 180, 255), 5)
        task.config = dict(task.config)
        task.config["选项卡精力门槛"] = 999
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "和大爷道歉")

    def test_character_event_colored_line_is_default(self):
        """角色事件二选一：彩条（带头像）vs 白条 → 默认点彩条（2026-11-17 用户口径）。

        实拍 `1117-104001_nochange3/frame.jpg`：粉条「可以是可以……」+
        白条「拜托别这么幼稚了好吗？」+ 不响应的「跳过」。
        """
        if cv2 is None:
            self.skipTest("没有 cv2")
        texts = [box(600, 320, "可以是可以……", 420, 56),
                 box(537, 439, "拜托别这么幼稚了好吗？", 460, 48)]
        task = FakeTask(texts)
        cv2.rectangle(task.frame, (560, 310), (1200, 390), (233, 187, 211), -1)  # BGR 粉
        cv2.rectangle(task.frame, (490, 430), (1200, 500), (222, 225, 222), -1)  # 白
        pick = task._colored_dialog_option(texts)
        self.assertIsNotNone(pick)
        self.assertEqual(pick.name, "可以是可以……")


class PageRegistry(unittest.TestCase):
    """旁路页面分类（2026-11-13 阶段 1）：页面用 UI 锚点认，正文长句不参与。"""

    def test_known_overlap_pairs_are_expected(self):
        """已知「包含关系」不报冲突；新的重叠仍然要报。"""
        from src.tasks.training.pages import only_expected_overlaps
        self.assertTrue(only_expected_overlaps(
            "register_player", ("register_player", "result")))
        self.assertTrue(only_expected_overlaps(
            "match_result", ("match_result", "popup")))
        self.assertTrue(only_expected_overlaps(
            "park", ("park", "park_detail")))
        self.assertFalse(only_expected_overlaps(
            "lobby", ("lobby", "popup")))

    def test_empty_page(self):
        from src.tasks.training.pages import classify_page
        task = FakeTask([])
        self.assertEqual(classify_page(task, []), (None, ()))

    def test_regression_shots_match_expected_handler(self):
        """每一张回归图的 PageID 必须和 expected.json 的 handler 对得上。

        这是页面分类器的**回归网**：新增/改动锚点后，哪张图认错了这里直接红。
        OCR 复用 `tools/check_handlers.py` 的缓存（`docs/shots/.ocr_cache/`），
        跑得慢也不会重复识别。
        """
        import json
        import os
        from src.tasks.training.pages import classify_page
        from tools.check_handlers import load_boxes
        from tools.check_pages import SHOTS_OVERRIDE
        root = os.path.join("docs", "shots")
        expected = json.load(open(os.path.join(root, "expected.json"),
                                  encoding="utf-8"))
        # PageID ← handler 的一一对应（分类器只登记这些页面）
        by_handler = {
            "handle_weekend": "weekend_map",
            "handle_restaurant": "restaurant",
            "handle_activity_go": "restaurant",
            "handle_street": "street",
            "handle_park": "park",
            "handle_shop": "shop",
            "handle_event_choice": "event_choice",
            "handle_subject_select": "training_subject",
            "handle_register_player": "register_player",
            "handle_construction": "construction",
            "handle_play_game": "game_play",
            # 同一张图可能由**不同** handler 处理（地点详情页是 activity_go，
            # 地点首页是 park/restaurant）。分类器认哪个都算对，这里只要求
            # 「认领的页面和 expected 的 handler 属于同一族」。
            "handle_activity_go": "restaurant",
        }
        holder = {}
        # 按 handler 分组：每组**至少一张图**要被正确认领。
        # （不是每张图都要认领 —— 未登记的页面返回 None 是正常的。）
        groups = {}
        for name, handler in expected.items():
            page = SHOTS_OVERRIDE.get(name) or by_handler.get(handler)
            if page is None:
                continue
            path = os.path.join(root, name)
            if not os.path.exists(path):
                continue
            frame = cv2.imread(path)
            if frame is None:
                continue
            texts = load_boxes(path, holder, use_cache=True)
            task = DryRunTask(frame, texts)
            got, _cands = classify_page(task, texts)
            ok = got == page
            groups.setdefault(page, []).append((name, ok))
            if got is not None and not ok:
                # 认领了但认错了 = 真 bug（会误分派）
                self.fail(f"{name}: expected {page}, got {got}")
        for page, items in groups.items():
            self.assertTrue(any(ok for _n, ok in items),
                            f"{page} 没有一张图被正确认领")
        self.assertGreaterEqual(len(groups), 8)

    def test_two_page_tables_do_not_collide(self):
        """两张页面表的重名必须是**有意为之**，且理由写在表里。

        2026-11-14 实测：`page_signatures` 的 `match_result`（判据=关卡加成+
        奖励预览，指关卡列表页）和 `pages` 的 `match_result`（比赛结算页）
        同名不同义，两表判定结果有 331 帧不一致 —— 这是**真 bug**，
        已把前者改名 `stage_list`。

        现在两表允许重名，但重名分三类：
        - **判据等价**（在 docs/shots 人工确认过的图上两表都命中）：
          register_player / training_plan / weekend_map / announcement /
          captain / confirm_team / equipment / team / stock_pick /
          training_hub / **stamina_recover**（签名表直接 `Anchor` 复用页面锚点，
          结构上就是同一份判据，见 2026-11-15 事件三选一抢拍事故）；
        - **有意不等价**：shop / training_subject —— 认页要严（能独立认出
          这一页），排除要宽（宁可多排），理由写在两张表的 docstring 里；
        - **同一页面的两种形态**：stage_list —— 签名表认「关卡加成+奖励预览」，
          页面表认「赛程已完成+距离下场比赛」，是同一类页面的两种样子。
        """
        from src.tasks.training import pages, page_signatures
        overlap = set(pages.PRIORITY) & set(page_signatures.SIGNATURES)
        known_equal = {"register_player", "training_plan", "weekend_map",
                       "announcement", "captain", "confirm_team",
                       "equipment", "team", "stock_pick", "training_hub",
                       "stamina_recover"}
        known_different = {"shop", "training_subject", "story_arrow", "note_study",
                           "winter_outing_pick"}
        # note_study：签名只认「契合度」（点完学习后的过场也要让位），页面锚点要
        # 契合度+评分（认页要严）—— 2026-12-12 漏读评分被 event_choice 抢拍那次。
        # story_arrow：签名只覆盖「球星卡生效」这一种剧情变体（识别要严、排除要宽），
        # 页面锚点认的是「右下 ▼ + 长台词」的通用形态。
        # winter_outing_pick：签名只认横幅「今日出行可额外获得建筑材料」或底部提示
        # 「确认出行前可以随时进行调整」（排除要宽），页面锚点还要整词「预选」按钮
        # 和「球场/餐车/营舍」三个建筑名都在（认页要严）—— 2026-12-27 新增。
        known_two_forms = {"stage_list"}
        self.assertEqual(
            overlap, known_equal | known_different | known_two_forms,
            "页面表和签名表的重名集合变了：新增 %s / 少了 %s。"
            "新增重名必须先确认判据是否等价"
            "（logs/dev/probe_dup4.py 在 docs/shots 上测），"
            "不等价就改名（如 match_result → stage_list）"
            % (sorted(overlap - known_equal - known_different - known_two_forms),
               sorted(known_equal | known_different | known_two_forms - overlap)))

    def test_breath_card_click_avoids_text(self):
        """憋气难度页：卡片点击点必须落在**空白区**，不能压在说明文字上。

        2026-11-14 实跑事故（logs/1114-201708_野上泷/debug/
        1114-202055_noresp3s）：旧算法取说明文字中心 (406,490)，
        点在那行字上被游戏吃掉 ——「确定」一直是灰的，连点 4 次没反应，
        看门狗接管 3 次后停任务。

        修法：取「标签下沿」到「说明文字上沿」的中点（纯卡身空白）。
        2026-11-04 实测能选中的坐标是 (400,450)，这次算出来正好 450。
        """
        from src.tasks.training.handlers.training import TrainingHandlers
        # 那帧的真实 OCR 框（从 ocr.txt 抄的）
        label = box(269, 391, "4分钟", 76, 35)
        desc = box(250, 474, "更高概率获得大量零用钱", 313, 32)
        texts = [
            label,
            box(640, 391, "2分钟", 78, 35),
            box(1008, 384, "3分钟", 81, 44),
            desc,
            box(635, 474, "随机获得属性或零用钱", 286, 32),
            box(1006, 474, "有机会获得大量零用钱", 286, 32),
        ]
        task = FakeTask(texts)
        x, y = TrainingHandlers._breath_card_point(task, label, texts)
        # 必须落在标签下沿和说明文字上沿之间（空白区）
        self.assertGreaterEqual(y, label.y + label.height)
        self.assertLessEqual(y, desc.y)
        # 接近 2026-11-04 实测有效的 (400,450)
        self.assertLessEqual(abs(x - 400), 30)
        self.assertLessEqual(abs(y - 450), 30)

    def test_route_matches_sequence_scan(self):
        """路由（先分类、再分派）不能改变行为 —— 除非是登记过的「修 bug」。

        2026-11-14 阶段 2 第 4 步：`flow._handle_any` 从「顺序遍历 58 个 handler」
        改成「先分类成 PageID，再按 PageID 路由到对应 handler」。

        路由**只当加速器**：路由到的 handler 跑不到就照旧全量遍历，
        绝不排除任何 handler —— 最坏情况 = 现在的行为。

        这个测试跑的是**真实流程**（同一个 task 顺序跑），
        所以能测出调用顺序变化带来的差异；
        `tools/check_behavior.py` 测不出（它每个 handler 单独跑）。
        """
        import os
        from tools import check_route
        if not os.path.exists(check_route.replay_frames.CACHE):
            self.skipTest("没有实跑存证帧缓存，跳过路由回归")
        diffs = collections.Counter()
        total = 0
        for _tag, _path, frame, data in check_route.replay_frames.frames_with_cache():
            total += 1
            seq = check_route.run(frame, data, False)
            rt = check_route.run(frame, data, True)
            if seq[0] != rt[0] or seq[1] != rt[1]:
                diffs[(seq[0], rt[0])] += 1
        for (a, b), n in diffs.items():
            # 上限按存证帧总量缩放（tools/check_route.py: shop_overlay_limit），
            # 所以要把总帧数传进去，和 check_route.py 自己的报告同口径。
            limit, why = check_route.allowance(a, b, total)
            self.assertLessEqual(
                n, limit,
                "路由引入了未登记的行为差异 %d 帧：顺序=%s → 路由=%s（%s）"
                % (n, a, b, why))

    def test_shop_overlay_limit_scales_with_frame_count(self):
        """「同类叠加」类上限必须跟着存证帧总量缩放，不能写死一个常数。

        2026-12-27：上限写死 50，而存证帧从 4114 涨到 5855，
        「面板叠在训练日页面上」那一族累积到 71 帧 → 整轮全量测试红。
        存证帧只增不减，写死的上限必然被撑爆（每跑几十局就要手动加一次），
        所以上限按总量缩放：这一族的上限语义是「防整类失效」，不是「卡帧数」。

        **两类语义要分开**（2026-12-27）：
        - 同类叠加（面板/弹窗叠在底下那页上）→ 随总量缩放；
        - 精确计数（修 bug 的帧数、两者行为等价）→ 写死，**不缩放**，
          否则真 bug 复发时也不会报红。
        """
        from tools import check_route
        # 帧少时用下限
        self.assertEqual(check_route.shop_overlay_limit(None),
                         check_route.SCALING_MIN)
        self.assertEqual(check_route.shop_overlay_limit(100),
                         check_route.SCALING_MIN)
        # 帧多时按比例放大，且严格单调递增
        small = check_route.shop_overlay_limit(4000)
        big = check_route.shop_overlay_limit(8000)
        self.assertGreater(big, small)
        self.assertEqual(big, max(check_route.SCALING_MIN,
                                  int(8000 * check_route.SCALING_RATIO)))
        # allowance() 走同一条路径：族内拿到缩放后的上限
        limit, why = check_route.allowance("handle_training_hub",
                                           "handle_go_out", 8000)
        self.assertEqual(limit, check_route.shop_overlay_limit(8000))
        self.assertIn("面板叠在训练日页面上", why)
        # 弹窗叠结算（ALLOWED_SCALING）同样缩放
        limit, why = check_route.allowance("handle_popup",
                                           "handle_match_result", 8000)
        self.assertEqual(limit, check_route.shop_overlay_limit(8000))
        # 精确计数语义的两条：写死，不随帧量变
        for pair in (("handle_event_choice", "handle_go_out"),
                     ("handle_match_result", "handle_result")):
            small_limit = check_route.allowance(*pair, 100)[0]
            big_limit = check_route.allowance(*pair, 8000)[0]
            self.assertEqual(small_limit, big_limit, pair)
        # 未登记的差异对仍然是 0（不许因为缩放就放宽到别处）
        limit, why = check_route.allowance("handle_in_match",
                                           "handle_event_choice", 8000)
        self.assertEqual(limit, 0)

    def test_event_choice_excludes_match_in_progress(self):
        """比赛进行中不能被认成事件选项页（2026-12-27 路由回放发现）。

        比赛画面里有大量「像选项」的东西：中央的球员名（`羽田`/`渐入佳境`）、
        黄色技能卡（`得分高手`）、底部队容栏（`控卫 羽田 / 分卫 降旗 …`），
        形态和竖排事件选项一模一样 → 被认成 event_choice 后，路由会去点
        「渐入佳境」这种球员名，**比赛里点这个是错的**（该点左下角 ▶▶ 快进）。

        排除条件：左下角比赛 HUD（快进/倍速/自动·手动）里有「自动/手动」
        → 比赛在进行中，不可能有事件选项。
        安全核查：全量 6170 帧里，被判成 event_choice 的 286 帧中带比赛 HUD 的
        正好 18 帧，全是比赛进行中的画面，没有真正的选项页被误伤。
        """
        from src.tasks.training.pages import classify_page

        # 比赛进行中：中央球员名 + 黄色技能卡 + 底部队容栏 + 左下角 HUD
        # （坐标按 FakeTask 的 1920x1080 画布给：实拍是 1600x900，等比放大 1.2 倍）
        in_match = [
            box(896, 2, "04:30", 127, 48),          # 顶栏比分
            box(1063, 0, "15", 101, 80),
            box(720, 250, "渐入佳境", 107, 35),      # 中央球员名（中心 x≈0.40）
            box(775, 307, "羽田", 43, 23),           # 中心 x≈0.41
            box(229, 288, "得分高手", 263, 80),      # 黄色技能卡
            box(986, 929, "控卫", 62, 32),           # 底部队容栏
            box(1195, 929, "分卫", 62, 32),
            box(288, 990, "2x", 66, 49),             # 比赛 HUD
            box(474, 990, "自动", 94, 52),
        ]
        task = FakeTask(in_match)
        page, _cands = classify_page(task, in_match)
        self.assertNotEqual(page, "event_choice",
                            "比赛进行中不能认成事件选项页（实际 %s）" % page)

        # 同样的形态但**没有比赛 HUD**（真事件页）→ 仍然要认成 event_choice
        real_event = [
            box(720, 250, "渐入佳境", 107, 35),
            box(775, 307, "羽田", 43, 23),
            box(229, 288, "得分高手", 263, 80),
            box(986, 929, "控卫", 62, 32),
            box(1195, 929, "分卫", 62, 32),
        ]
        task2 = FakeTask(real_event)
        page2, _cands2 = classify_page(task2, real_event)
        self.assertEqual(page2, "event_choice")

    def test_stamina_short_popup_beats_underlying_page(self):
        """专注不足弹框叠在器材页上时，必须认成弹框、路由到 handle_stamina_short。

        2026-11-14 实跑死循环（logs/1114-231948_第2局_野上泷，23:20:10）：
        点「开始训练」时专注差 20 弹出「是否进行恢复」的框，
        但底下的「选择器材 / 自动选择」还在 → 分类器认成 equipment →
        路由把 handle_equipment 提到最前，抢走了 handle_stamina_short 的活 →
        「点自动选择 → 点开始训练 → 弹框 → 再点自动选择」死循环，
        一天点了 101 下后被看门狗停任务。
        """
        from src.tasks.training.pages import classify_page
        from src.tasks.training import page_handlers
        names = ["到余0次", "选择器材", "我的", "筛选T", "提示",
                 "训练所需专注还差20，是否进行恢复呢？", "自动选择",
                 "取消", "确认", "投射", "下一步"]
        texts = [box(100 + i * 70, 300, n, 60, 28) for i, n in enumerate(names)]
        task = FakeTask(texts)
        page, cands = classify_page(task, texts)
        self.assertEqual(page, "stamina_short",
                         "弹框要优先于底下的器材页，实际 %s（候选 %s）"
                         % (page, list(cands)))
        self.assertEqual(page_handlers.handlers_for(page),
                         ("handle_stamina_short",))

    def test_replay_real_shots_match_expected_page(self):
        """实跑存证帧回放：认对率不能低于 90%。

        这是页面分类器的**主回归网**（`docs/shots/` 那 50 张覆盖面太窄）。
        数据源是真实对局留下的 4000+ 张存证帧，文件名自带 handler 名
        = 现成的 ground truth。2026-11-14 首次跑只有 38.6%，
        补完页面锚点后 95.7%。

        OCR 结果缓存在 `logs/dev/.replay_cache.json`，第一次跑要几分钟；
        缓存不在时**跳过**（CI 上没有存证帧，跑不了）。
        """
        if cv2 is None:
            self.skipTest("没有 cv2")
        import os
        from tools import check_pages
        if not os.path.exists(check_pages.CACHE):
            self.skipTest("没有实跑存证帧缓存，跳过回放")
        before = len(check_pages.load_cache())
        rate, _ok = check_pages.run(sample=False, min_rate=0.0)
        after = len(check_pages.load_cache())
        self.assertTrue(rate, "回放没跑起来")
        if after == before:
            # 缓存没变 → 帧都在，认对率是真的
            self.assertGreaterEqual(rate, 90.0,
                                    "实跑存证帧认对率掉到 %.1f%%（门槛 90%%）" % rate)

    def test_weekend_map_needs_two_place_labels(self):
        from src.tasks.training.pages import classify_page
        texts = [box(100, 300, "公园", 120, 40),
                 box(100, 500, "餐厅", 120, 40)]
        task = FakeTask(texts)
        self.assertEqual(classify_page(task, texts)[0], "weekend_map")
        # 事件正文里的「公园」不是地点名，不能单独把画面判成地图
        body = [box(400, 386, "篮球社集体在公园打街球时…", 700, 32)]
        self.assertEqual(classify_page(task, body), (None, ()))

    def test_event_choice_yields_to_tap_to_continue(self):
        """训练日弹窗有「点击屏幕继续」时，不能被当成事件选项页。"""
        from src.tasks.training.pages import classify_page
        task = FakeTask([box(700, 900, "点击屏幕继续", 200, 40),
                         box(500, 500, "投射训练", 160, 40),
                         box(900, 500, "体能训练", 160, 40)])
        page, cands = classify_page(task, task._texts)
        self.assertNotIn("event_choice", cands)
        self.assertEqual(page, "popup")

    def test_event_choice_yields_to_map(self):
        """同一帧既有黄框又有 ≥2 个整框地点名：只出地图，不出事件页。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        from src.tasks.training.pages import classify_page
        texts = [box(100, 300, "公园", 120, 40),
                 box(100, 500, "餐厅", 120, 40),
                 box(536, 878, "和大爷道歉", 262, 60),
                 box(1098, 878, "把大爷扶起来", 314, 60)]
        task = FakeTask(texts)
        cv2.rectangle(task.frame, (406, 861), (926, 1020), (0, 180, 255), 5)
        cv2.rectangle(task.frame, (992, 861), (1512, 1020), (0, 180, 255), 5)
        page, candidates = classify_page(task, texts)
        self.assertEqual(page, "weekend_map")
        self.assertNotIn("event_choice", candidates)

    def test_construction_and_game_title(self):
        from src.tasks.training.pages import classify_page
        task = FakeTask([box(600, 300, "工地", 150, 40),
                         box(900, 600, "进行施工", 200, 50)])
        self.assertEqual(classify_page(task, task._texts)[0], "construction")
        task2 = FakeTask([box(700, 900, "点击进入", 300, 60),
                          box(200, 200, "账号", 150, 40)])
        self.assertEqual(classify_page(task2, task2._texts)[0], "game_title")

    def test_play_game_needs_title_and_hint(self):
        from src.tasks.training.pages import classify_page
        both = FakeTask([box(176, 160, "玩游戏", 142, 56),
                         box(815, 336, "越多，越有可能获得高额奖励", 464, 41),
                         box(948, 611, "玩游戏", 118, 44)])
        self.assertEqual(classify_page(both, both._texts)[0], "game_play")
        # 只有标题没有说明（或反过来）不算这一页（2027-01-02 主人口径）
        task = FakeTask([box(176, 160, "玩游戏", 142, 56)])
        self.assertNotEqual(classify_page(task, task._texts)[0], "game_play")
        task2 = FakeTask([box(815, 336, "越多，越有可能获得高额奖励", 464, 41)])
        self.assertNotEqual(classify_page(task2, task2._texts)[0], "game_play")


class DivinationEvent(unittest.TestCase):
    """天赋「占卜」（先斗月绮）结果页：只有「确定」，必须点它，不能落到 unknown。"""

    def test_confirm_button(self):
        texts = [box(710, 91, "占卜时间", 130, 45),
                 box(727, 259, "中吉", 91, 61),
                 box(672, 567, "训练基础值+2", 202, 38),
                 box(737, 731, "确定", 72, 48)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_divination(texts))
        self.assertEqual(task.actions[-1][1], "确定")

    def test_pick_top_middle_card(self):
        """选牌页没有「确定」：默认点中上那张卡片的正中间（用户 2026-12-08 口径）。

        6 张牌 3 列 × 2 行；中上那张中心 (0.508w, 0.366h)。
        """
        texts = [box(660, 91, "占卜时间", 130, 45)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_divination(texts))
        self.assertEqual(task.actions[-1], ("click", 975, 395))

    def test_classified_as_divination(self):
        from src.tasks.training.pages import classify_page
        texts = [box(660, 91, "占卜时间", 130, 45)]
        task = FakeTask(texts)
        self.assertEqual(classify_page(task, texts)[0], "divination")

    def test_does_not_claim_without_title(self):
        task = FakeTask([box(737, 731, "确定", 72, 48)])
        self.assertFalse(task.handle_divination(task._texts))


class TrpgDiceEvent(unittest.TestCase):
    """天赋「跑团」（羽濑川湊）丢骰子事件（2026-12-10 实跑，logs/1210-132629_接手）。

    两页：投掷页「目标点数 / 投掷」+ 结果页「成功 / 目标点数 / 掷出的点数 / 确定」。
    目标值、掷出的点数每局都不同（夹具里故意用 7 / 13），判据不看数字。
    存档帧 1463x823，坐标归一化后放到 1920x1080。
    """

    def test_roll_page_clicks_roll(self):
        texts = [box(870, 316, "目标点数", 181, 54),
                 box(932, 378, "7", 50, 73),
                 box(907, 933, "投掷", 98, 54)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_trpg_dice(texts))
        self.assertEqual(task.actions[-1][1], "投掷")

    def test_result_page_clicks_confirm(self):
        """结果页（大字「成功」+ 掷出的点数 + 台词）点「确定」。

        2026-12-10 13:30 实跑：这页被 handle_event_choice 当成事件选项，
        点的是标题「目标点数」，154 拍没推进。
        """
        texts = [box(809, 173, "成功", 299, 186),
                 box(885, 338, "目标点数", 152, 45),
                 box(942, 387, "7", 29, 50),
                 box(893, 497, "13", 126, 112),
                 box(726, 706, "虽然有些困难，但还是成功了！", 560, 51),
                 box(907, 932, "确定", 98, 54)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_trpg_dice(texts))
        self.assertEqual(task.actions[-1][1], "确定")

    def test_not_claimed_without_title(self):
        task = FakeTask([box(900, 300, "选择笔记", 200, 50)])
        self.assertFalse(task.handle_trpg_dice(task._texts))


class StuckTakeoverClick(unittest.TestCase):
    """看门狗接管不再点屏幕正中（用户 2026-12-10 口径）。

    正中在二选一页正好压中**第二个**选项，误点发生过很多次。
    """

    def test_clicks_first_option_not_center(self):
        texts = [box(1724, 121, "跳过", 85, 49),
                 box(608, 399, "让我接着玩吧(消耗10零用钱)", 698, 67),
                 box(823, 539, "再也不玩了", 266, 64)]
        task = FakeTask(texts)
        self.assertTrue(task._stuck_first_button(texts))
        self.assertEqual(task.actions[-1][1], "让我接着玩吧(消耗10零用钱)")

    def test_no_center_click_when_nothing_to_click(self):
        task = FakeTask([box(900, 300, "一些说明文字而已", 300, 50)])
        self.assertFalse(task._stuck_first_button(task._texts))
        self.assertEqual(task.actions, [])


class ChoiceBarForm(unittest.TestCase):
    """事件选项「水平长条」形态识别（2026-12-19）。

    认形只看图像（choice_bars），文字只用来决定点哪条。复现的卡死：
    礼物三选一「数位板和手绘笔 / 8090显卡 / 冬季大促」——
    旧文本判据被「8090显卡」数字过滤 + 剩余两条间距 0.26h > 0.25 双双漏掉。
    """

    W, H = 1920, 1080

    GIFT_BARS = [
        (0.50, 0.34, 0.54, 0.075, (245, 245, 245)),
        (0.50, 0.47, 0.54, 0.075, (245, 245, 245)),
        (0.50, 0.60, 0.54, 0.075, (245, 245, 245)),
    ]

    def _fill_frame(self, task, bars):
        if cv2 is None:
            self.skipTest("没有 cv2")
        frame = task.frame
        for cx, cy, wr, hr, color in bars:
            bw, bh = int(self.W * wr), int(self.H * hr)
            x1 = int(self.W * cx - bw / 2)
            y1 = int(self.H * cy - bh / 2)
            cv2.rectangle(frame, (x1, y1), (x1 + bw, y1 + bh), color, -1)

    def _gift_texts(self):
        def t(cx, cy, name, wr):
            hh = int(self.H * 0.045)
            ww = int(self.W * wr)
            return box(int(self.W * cx - ww / 2), int(self.H * cy - hh / 2),
                       name, ww, hh)
        return [
            t(0.50, 0.34, "数位板和手绘笔", 0.20),
            t(0.50, 0.47, "8090显卡", 0.12),
            t(0.50, 0.60, "冬季大促", 0.11),
            box(int(self.W * 0.88), int(self.H * 0.12), "跳过", 90, 40),
        ]

    def test_gift_three_choice_bars(self):
        texts = self._gift_texts()
        task = FakeTask(texts)
        self._fill_frame(task, self.GIFT_BARS)
        # 旧文本判据确实两个都返回空（这就是卡死根因）
        self.assertEqual(task.choice_candidates(texts), [])
        self.assertEqual(task.options_not_paragraph(texts), [])
        self.assertEqual(len(task.choice_bars()), 3)
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "数位板和手绘笔")

    def test_colored_bar_with_avatar_two_choice(self):
        if cv2 is None:
            self.skipTest("没有 cv2")
        texts = [
            box(int(self.W * 0.50 - 160), int(self.H * 0.39 - 28),
                "答应她们", 320, 56),
            box(int(self.W * 0.50 - 180), int(self.H * 0.53 - 24),
                "拒绝她们", 360, 48),
            box(int(self.W * 0.88), int(self.H * 0.12), "跳过", 90, 40),
        ]
        task = FakeTask(texts)
        self._fill_frame(task, [
            (0.50, 0.39, 0.53, 0.09, (130, 220, 250)),   # 黄底（BGR）
            (0.50, 0.53, 0.54, 0.085, (245, 245, 245)),  # 白底
        ])
        # 彩条左侧的圆形头像只挖掉一块，不应破坏长条连通
        cv2.circle(task.frame, (int(self.W * 0.26), int(self.H * 0.39)),
                   int(self.H * 0.05), (60, 60, 60), -1)
        self.assertEqual(len(task.choice_bars()), 2)
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "答应她们")

    def test_torch_event_three_choice_uses_stamina_gap(self):
        """2026-12-31：冬季提灯事件（薪火之灯）三选一按精力缺口选，属性暂不选。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        bars = self.GIFT_BARS
        def t(cx, cy, name, wr):
            hh = int(self.H * 0.045)
            ww = int(self.W * wr)
            return box(int(self.W * cx - ww / 2), int(self.H * cy - hh / 2),
                       name, ww, hh)
        for stamina, stamina_max, want in ((18, 130, "恢复精力"),
                                           (105, 130, "获得零用钱"),
                                           (70, 130, "恢复精力")):
            texts = [
                box(int(self.W * 0.24), int(self.H * 0.04), f"{stamina}/{stamina_max}", 220, 52),
                box(int(self.W * 0.06), int(self.H * 0.16), "器材事件", 115, 34),
                box(int(self.W * 0.06), int(self.H * 0.21), "薪火之灯-70熟练度", 231, 36),
                t(0.50, 0.34, "随机属性上限+100", 0.20),
                t(0.50, 0.47, "恢复精力", 0.12),
                t(0.50, 0.60, "获得零用钱", 0.15),
                box(int(self.W * 0.88), int(self.H * 0.12), "跳过", 90, 40),
            ]
            task = FakeTask(texts)
            self._fill_frame(task, bars)
            task.top_bar = lambda texts=None, s=stamina, m=stamina_max: {
                "stamina": s, "stamina_max": m}
            self.assertTrue(task.handle_event_choice(texts))
            self.assertEqual(task.actions[-1][1], want)

    def test_torch_event_unreadable_stamina_falls_back_to_money(self):
        """提灯事件精力读不到 → 兜底获得零用钱。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        def t(cx, cy, name, wr):
            hh = int(self.H * 0.045)
            ww = int(self.W * wr)
            return box(int(self.W * cx - ww / 2), int(self.H * cy - hh / 2),
                       name, ww, hh)
        texts = [
            t(0.50, 0.34, "获得属性", 0.14),
            t(0.50, 0.47, "恢复精力", 0.12),
            t(0.50, 0.60, "获得零用钱", 0.15),
            box(int(self.W * 0.88), int(self.H * 0.12), "跳过", 90, 40),
        ]
        task = FakeTask(texts)
        self._fill_frame(task, self.GIFT_BARS)
        task.top_bar = lambda texts=None: {}
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "获得零用钱")

    def test_report_page_bars_rejected(self):
        texts = [
            box(500, 180, "成功！", 200, 50),
            box(420, 330, "工资", 100, 40),
            box(1200, 360, "精力+30", 200, 40),
            box(420, 440, "获得", 100, 40),
            box(1150, 470, "投射+10", 200, 40),
            box(860, 880, "下一步", 200, 60),
        ]
        task = FakeTask(texts)
        self._fill_frame(task, [
            (0.50, 0.34, 0.52, 0.07, (245, 245, 245)),
            (0.50, 0.46, 0.52, 0.07, (180, 220, 250)),
        ])
        self.assertGreaterEqual(len(task.choice_bars()), 2)   # 形态确实像长条
        self.assertEqual(task.choice_bar_options(texts), [])  # 但报告页被闸门挡掉
        self.assertFalse(task.handle_event_choice(texts))
        self.assertEqual(task.actions, [])

    def test_dialog_continue_yields_to_bars(self):
        texts = self._gift_texts()
        task = FakeTask(texts)
        self._fill_frame(task, self.GIFT_BARS)
        self.assertFalse(task.handle_dialog_continue(texts))
        self.assertEqual(task.actions, [])

    def test_stuck_takeover_clicks_first_bar(self):
        texts = self._gift_texts()
        task = FakeTask(texts)
        self._fill_frame(task, self.GIFT_BARS)
        self.assertTrue(task._stuck_first_button(texts))
        self.assertEqual(task.actions[-1][1], "数位板和手绘笔")

    def test_real_shots_bar_shapes(self):
        if cv2 is None:
            self.skipTest("没有 cv2")
        shots = os.path.join(ROOT, "docs", "shots")
        positives = [
            "2026-10-26-event-item3.png",
            "2026-10-26-event-vertical3.png",
            "2026-10-26-story-choice.png",
            "2026-10-29-event-sim-software.png",
            "2026-11-07-izumi-question.png",
            "2026-12-10-event-choice-agree.png",
            "2026-12-10-event-choice-pay-to-play.png",
        ]
        for name in positives:
            path = os.path.join(shots, name)
            self.assertTrue(os.path.exists(path), path)
            frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8),
                                 cv2.IMREAD_COLOR)
            task = DryRunTask(frame, [])
            self.assertGreaterEqual(len(task.choice_bars()), 2, name)
        path = os.path.join(shots, "2026-10-26-park-result.png")
        frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8),
                             cv2.IMREAD_COLOR)
        self.assertEqual(DryRunTask(frame, []).choice_bars(), [])


class ConstructionNoMaterial(unittest.TestCase):
    """工地页钢材不足（2026-11-15）：点「进行施工」只弹提示，要关弹窗。"""

    def test_insufficient_material_closes_popup(self):
        from src.tasks.ui import labels
        texts = [box(173, 154, "工地", 91, 54),
                 box(861, 255, "消耗获得奖励", 245, 38),
                 box(666, 416, "建筑材料不足", 214, 37),
                 box(901, 591, "进行施工", 147, 45)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_construction(texts))
        self.assertEqual(task.actions, [(
            "click",
            int(task.width * labels.CONSTRUCTION_CLOSE[0]),
            int(task.height * labels.CONSTRUCTION_CLOSE[1]))])

    def test_material_available_still_constructs(self):
        texts = [box(173, 154, "工地", 91, 54),
                 box(861, 255, "消耗获得奖励", 245, 38),
                 box(979, 532, "-21", 42, 30),
                 box(901, 591, "进行施工", 147, 45)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_construction(texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "进行施工")


class PlayGamePopup(unittest.TestCase):
    """天赋事件「玩游戏」（降旗千红纱；2027-01-02 实拍）：点下半部的「玩游戏」按钮，
    不能点到上面同词的标题，也不能被 handle_training_day 当加训页空转。"""

    def test_clicks_button_not_title(self):
        texts = [box(176, 160, "玩游戏", 142, 56),
                 box(874, 260, "消耗", 83, 47),
                 box(1008, 260, "获得奖励", 148, 44),
                 box(815, 336, "越多，越有可能获得高额奖励", 464, 41),
                 box(1003, 543, "-23", 58, 42),
                 box(948, 611, "玩游戏", 118, 44),
                 box(1336, 729, "训练", 171, 92)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_play_game(texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "玩游戏")
        # 点的是下半部按钮（中心 y≈633），不是上面同词的标题（y≈188）
        self.assertEqual(task.actions[-1][3], 611 + 44 // 2)

    def test_no_hint_does_not_claim(self):
        texts = [box(176, 160, "玩游戏", 142, 56),
                 box(948, 611, "玩游戏", 118, 44)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_play_game(texts))

    def test_no_response_closes_popup(self):
        """券 0 时点「玩游戏」没反应：下一拍还在同一弹窗 → 改点右上 ✕ 关闭。"""
        from src.tasks.ui import labels
        texts = [box(176, 160, "玩游戏", 142, 56),
                 box(815, 336, "越多，越有可能获得高额奖励", 464, 41),
                 box(948, 611, "玩游戏", 118, 44)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_play_game(texts))
        self.assertEqual(task.actions[-1][:2], ("click_box", "玩游戏"))
        self.assertTrue(task._play_game_click_at)
        # 下一拍还是同一弹窗（点了没反应）→ 点 ✕ 关闭，并清掉过场窗口
        self.assertTrue(task.handle_play_game(texts))
        self.assertEqual(task.actions[-1], (
            "click",
            int(task.width * labels.GAME_PLAY_CLOSE[0]),
            int(task.height * labels.GAME_PLAY_CLOSE[1])))
        self.assertFalse(task._play_game_at)
        # 关掉后再遇到弹窗（新的一次）：照常先点按钮
        self.assertTrue(task.handle_play_game(texts))
        self.assertEqual(task.actions[-1][:2], ("click_box", "玩游戏"))

    def test_no_response_window_expires(self):
        texts = [box(176, 160, "玩游戏", 142, 56),
                 box(815, 336, "越多，越有可能获得高额奖励", 464, 41),
                 box(948, 611, "玩游戏", 118, 44)]
        task = FakeTask(texts)
        task.handle_play_game(texts)
        task.actions.clear()
        task._play_game_click_at = time.monotonic() - 3.0
        self.assertTrue(task.handle_play_game(texts))
        self.assertEqual(task.actions[-1][:2], ("click_box", "玩游戏"))


class PlayGameScene(unittest.TestCase):
    """「玩游戏」点完后的过场（2027-01-02 主人口径）：只在刚点过「玩游戏」的
    30 秒窗口内认领「跳过 / ▼ 结算页 / 转场空帧」，不累计 unknown；回主界面清状态。"""

    def _after_click(self):
        texts = [box(176, 160, "玩游戏", 142, 56),
                 box(815, 336, "越多，越有可能获得高额奖励", 464, 41),
                 box(948, 611, "玩游戏", 118, 44)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_play_game(texts))
        self.assertTrue(task._play_game_at)
        task.actions.clear()
        return task

    def test_skip_button_inside_window(self):
        task = self._after_click()
        # (1471,121)/1600x900 换算到 1920x1080，落在 top_right (0.6~1.0, 0~0.2)
        self.assertTrue(task.handle_play_game_scene([box(1765, 145, "跳过", 60, 30)]))
        self.assertEqual(task.actions[-1][:2], ("click_box", "跳过"))

    def test_blank_transition_frame_is_claimed_without_click(self):
        task = self._after_click()
        self.assertTrue(task.handle_play_game_scene([]))
        self.assertEqual(task.actions, [])

    def test_result_page_with_arrow_presses_bottom(self):
        from src.tasks.ui import Defs
        task = self._after_click()
        x1, y1, x2, y2 = Defs.region("story_arrow")
        h, w = task.frame.shape[:2]
        task.frame[int(h * y1):int(h * y2), int(w * x1):int(w * x2)] = 255
        texts = [box(400, 300, "弹跳+5，防守+5", 300, 40)]
        self.assertTrue(task.handle_play_game_scene(texts))
        self.assertEqual(task.actions[-1],
                         ("click", int(w * 0.5), int(h * 0.88)))

    def test_outside_window_does_not_claim(self):
        task = self._after_click()
        task._play_game_at = time.monotonic() - task.GAME_SCENE_WINDOW - 1
        self.assertFalse(task.handle_play_game_scene(
            [box(1765, 145, "跳过", 60, 30)]))
        self.assertEqual(task.actions, [])

    def test_back_to_hub_clears_window(self):
        task = self._after_click()
        texts = [box(1300, 900, "训练", 150, 80),
                 box(1380, 640, "休息", 110, 60)]
        self.assertFalse(task.handle_play_game_scene(texts))
        self.assertFalse(task._play_game_at)


class SkipButtonUnknownExempt(unittest.TestCase):
    """有「跳过」按钮的画面是剧情/过场：清 unknown 计数并点掉，不算未知页面。"""

    def test_skip_button_resets_unknown_count(self):
        task = FakeTask([])
        task._unknown_count = 7
        task._unknown_key = "旧锚点"
        self.assertTrue(task._skip_button_exempt([box(1471, 121, "跳过", 60, 30)]))
        self.assertEqual(task._unknown_count, 0)
        self.assertIsNone(task._unknown_key)
        self.assertEqual(task.actions[-1][:2], ("click_box", "跳过"))

    def test_skip_inside_sentence_does_not_exempt(self):
        task = FakeTask([])
        task._unknown_count = 7
        texts = [box(300, 500, "这里应该跳过这一步才对", 300, 40)]
        self.assertFalse(task._skip_button_exempt(texts))
        self.assertEqual(task._unknown_count, 7)


class CaptainFilterFlow(unittest.TestCase):
    """选队长前的「显示设定 → 筛选」四步（2026-11-13 用户口径）。"""

    @staticmethod
    def _texts():
        return [
            box(200, 100, "显示设定", 300, 50),
            box(500, 260, "排序", 200, 40),
            box(1300, 260, "筛选", 200, 40),
            box(300, 320, "显示顺序", 300, 40),
            box(180, 410, "R", 60, 40),
            box(500, 410, "SR", 80, 40),
            box(850, 410, "SSR", 100, 40),
            box(180, 745, "控卫", 100, 40),
            box(500, 745, "分卫", 100, 40),
            box(850, 745, "小前", 100, 40),
            box(1200, 745, "大前", 100, 40),
            box(1500, 745, "中锋", 100, 40),
            box(1500, 929, "重置", 100, 40),
            box(1000, 929, "确定", 100, 40),
            box(700, 929, "取消", 100, 40),
        ]

    def test_filter_stages_keep_captain_rarity_and_position(self):
        """春澄永远 = SR/大前：重置后只勾 SR + 大前。"""
        task = FakeTask(self._texts(), config={"指定队长": "春澄永远"})
        task._captain_filter_stage = "tab"
        self.assertTrue(task.handle_captain_filter(task._texts))
        task._texts = self._texts()
        self.assertTrue(task.handle_captain_filter(task._texts))
        task._texts = self._texts()
        self.assertTrue(task.handle_captain_filter(task._texts))
        task._texts = self._texts()
        self.assertTrue(task.handle_captain_filter(task._texts))
        names = [a[1] for a in task.actions if a[0] == "click_box"]
        self.assertEqual(names, ["筛选", "重置", "SR复选框", "大前复选框", "确定"])
        self.assertTrue(task._captain_filter_done)
        self.assertIsNone(task._captain_filter_stage)

    def test_confirmed_filter_skips_scroll_to_top(self):
        """用户 2026-11-22 口径：点完「确定」列表已归位第一屏，别再上翻一屏。

        实跑 10:15:16 点确定 → 10:15:19「队长列表已翻到顶（往上翻 1 次）」，
        白花 3 秒。
        """
        task = FakeTask(self._texts(), config={"指定队长": "春澄永远"})
        task._captain_filter_stage = "confirm"
        self.assertTrue(task.handle_captain_filter(task._texts))
        self.assertTrue(task._captain_list_at_top)
        scrolled = []
        task._captain_scroll_to_top = lambda *a, **k: scrolled.append(1)
        task.read_captain_name = lambda: "SR-春澄永远"
        self.assertTrue(task.pick_captain_by_name("春澄永远"))
        self.assertEqual(scrolled, [])

    def test_plain_list_still_scrolls_to_top(self):
        """没走筛选（接手/后续局）时照旧先上翻到顶，别漏掉列表上半部分。"""
        task = FakeTask(self._texts(), config={"指定队长": "春澄永远"})
        scrolled = []
        task._captain_scroll_to_top = lambda *a, **k: scrolled.append(1)
        task.read_captain_name = lambda: "SR-春澄永远"
        self.assertTrue(task.pick_captain_by_name("春澄永远"))
        self.assertEqual(scrolled, [1])

    def test_merged_checkbox_label_clicks_fallback_point(self):
        """OCR 把勾和标签连成「√SR」→ 走兜底坐标，而兜底点本身就是复选框中心。

        2026-11-22 实跑：那一下又被减了 21px「文字→复选框」偏移，点在
        (427,371)，真实复选框在 (440,334) → SR 没勾上，筛选没缩小、白翻 4 屏。
        """
        from src.tasks.ui import Defs
        texts = [
            box(131, 77, "显示设定", 166, 54),
            box(121, 251, "稀有度", 106, 40),
            box(202, 319, "R", 25, 30),
            box(418, 311, "√SR", 90, 46),          # 勾和字连成一个框
            box(711, 312, "SSR", 66, 42),
            box(194, 557, "控卫", 74, 42),
        ]
        task = FakeTask(texts, config={"指定队长": "先斗月绮"})
        task._choose_captain_filters(texts)
        sr = next(a for a in task.actions
                  if a[0] == "click_box" and a[1] == "SR兜底")
        cx, cy = Defs.CAPTAIN_FILTER["rarity"]["SR"]
        self.assertLessEqual(abs(sr[2] - task.width * cx), 2)
        self.assertLessEqual(abs(sr[3] - task.height * cy), 2)

    def test_roster_has_rarity(self):
        from src.tasks.training import roster
        info = roster.lookup("春澄永远")
        self.assertEqual(info.get("rarity"), "SR")
        self.assertEqual(info.get("position"), "大前")

    def test_first_beat_skips_filter_when_captain_already_selected(self):
        """底部中间已经是目标队长 → 第一拍不开筛选，直接下一步。

        用户 2026-11-15 口径：反复跑同一队长时，游戏会沿用上次的选择，
        名字早就在那儿（实跑首帧 OCR 就有 `SSR闪堂电_1.00`）。
        """
        texts = [
            box(200, 100, "训练核心", 300, 50),
            box(1500, 800, "下一步", 100, 40),
            box(820, 730, "SSR 闪堂电", 300, 50),     # 底部中间的当前队长
        ]
        task = FakeTask(texts, config={"指定队长": "闪堂电"})
        self.assertTrue(task.handle_captain(texts))
        self.assertEqual([a[1] for a in task.actions if a[0] == "click_box"], [])
        self.assertTrue(task._captain_filter_done)
        self.assertTrue(task._captain_matched_config)

    def test_first_beat_opens_filter_when_other_captain_selected(self):
        """底部中间是别人（上一位队长的残留）→ 照旧开筛选。"""
        texts = [
            box(200, 100, "训练核心", 300, 50),
            box(1400, 100, "筛选", 100, 40),
            box(820, 730, "SR-先斗月绮", 300, 50),
        ]
        task = FakeTask(texts, config={"指定队长": "闪堂电"})
        self.assertTrue(task.handle_captain(texts))
        self.assertEqual([a[1] for a in task.actions if a[0] == "click_box"],
                         ["筛选"])
        self.assertFalse(getattr(task, "_captain_filter_done", False))

    def test_no_captain_reuses_saved_captain_and_next(self):
        """接手 / 半自动：底部是游戏恢复的上次队长 → 不点卡，直接下一步，
        并把名字记成本局队长（勾了刷分才有队列，用户 2026-12-10 口径）。"""
        texts = [
            box(200, 100, "训练核心", 300, 50),
            box(1500, 800, "下一步", 100, 40),
            box(820, 730, "SSR 闪堂电", 300, 50),
        ]
        task = FakeTask(texts, config={"指定队长": "", "刷到目标分": True,
                                       "目标分": 9500})
        self.assertTrue(task.handle_captain(texts))
        self.assertEqual([a for a in task.actions if a[0] == "click"], [])
        self.assertTrue(any(a[0] == "click_and_expect" for a in task.actions))
        self.assertEqual(task.config["指定队长"], "")   # 只记运行期，不回写配置
        self.assertIn("闪堂电", task._style_name)
        self.assertTrue(task.config["刷到目标分"])

    def test_unknown_captain_paused_does_not_click_next(self):
        """2026-12-31：安装版遇到未知角色会暂停 → 暂停后本拍不点「下一步」。

        `guard_unknown` 在安装版返回 False（≠ 开发版的「等待推理」），
        只看返回值会漏掉 → 要再看 `paused`。
        """
        from unittest import mock
        from src.tasks.training import winter_review
        texts = [
            box(200, 100, "训练核心", 300, 50),
            box(1500, 800, "下一步", 100, 40),
            box(820, 730, "SSR 查无此人", 300, 50),
        ]
        task = FakeTask(texts, config={"指定队长": ""})
        task._winter_guard = True
        task._paused = True
        with mock.patch.object(winter_review, "guard_unknown", return_value=False) \
                as guarded:
            self.assertTrue(task.handle_captain(texts))
        guarded.assert_called_once()
        self.assertNotIn("click_and_expect", [a[0] for a in task.actions])

    def test_no_captain_empty_picks_first_card_then_next(self):
        """没有指定队长、底部也没有名字 → 点第一张卡兜底，再点下一步。"""
        texts = [
            box(200, 100, "训练核心", 300, 50),
            box(1500, 800, "下一步", 100, 40),
        ]
        task = FakeTask(texts, config={"指定队长": ""})
        self.assertTrue(task.handle_captain(texts))
        self.assertEqual(1, len([a for a in task.actions if a[0] == "click"]))
        self.assertTrue(any(a[0] == "click_and_expect" for a in task.actions))


class PageSignatures(unittest.TestCase):
    """页面签名表（阶段 2）：互斥声明的唯一出处。

    签名写错会让两个页面互相判错 —— 用回归图守住。
    """

    def test_event_page_not_taken_as_subject_page(self):
        """事件页正文含「决定」→ 不能被判成训练科目页。

        2026-10-27 事故：正文「成功后，决定通过广播站平台支持球队。」
        里含「决定」，包含匹配把事件页判成科目页 → 事件选项没人认领。
        """
        from src.tasks.training.page_signatures import matched_signatures
        task = FakeTask([box(400, 300, "成功后，决定通过广播站平台支持球队。", 600, 40)])
        hits = matched_signatures(task, task._texts)
        self.assertNotIn("training_subject", hits)

    def test_weekly_summary_needs_all_three_words(self):
        """本周总结页要「球员+位置+评分」同时出现才算。"""
        from src.tasks.training.page_signatures import matched_signatures
        task = FakeTask([box(400, 300, "球员", 80, 40),
                         box(500, 300, "位置", 80, 40)])
        self.assertNotIn("weekly_summary", matched_signatures(task, task._texts))
        task = FakeTask([box(400, 300, "球员", 80, 40),
                         box(500, 300, "位置", 80, 40),
                         box(600, 300, "评分", 80, 40)])
        self.assertIn("weekly_summary", matched_signatures(task, task._texts))

    def test_match_detail_needs_both_columns(self):
        """关卡详情页要「对手实力+前往挑战」同时出现。"""
        from src.tasks.training.page_signatures import matched_signatures
        task = FakeTask([box(400, 300, "对手实力", 100, 40)])
        self.assertNotIn("match_detail", matched_signatures(task, task._texts))
        task = FakeTask([box(400, 300, "对手实力", 100, 40),
                         box(600, 300, "前往挑战", 100, 40)])
        self.assertIn("match_detail", matched_signatures(task, task._texts))

    def test_weekend_map_needs_two_place_labels(self):
        """周末地图要 ≥2 个整框地点名；正文里的地名不算。"""
        from src.tasks.training.page_signatures import matched_signatures
        task = FakeTask([box(400, 300, "告诉她公园的草坪是假的", 400, 40)])
        self.assertNotIn("weekend_map", matched_signatures(task, task._texts))
        task = FakeTask([box(200, 300, "公园", 80, 40),
                         box(400, 300, "餐厅", 80, 40)])
        self.assertIn("weekend_map", matched_signatures(task, task._texts))


class ResumeTrainingNeverWipes(unittest.TestCase):
    """「训练确认」弹窗只许点「继续训练」，永不删档（2026-11-02 用户口径）。

    开训练消耗的专注在删档时**不返还** → 删档是纯亏损操作。
    旧开关「新一局删档」已从 config_spec 删除；即使配置里残留 True，
    handler 也不许再出现任何点「删档」的动作。
    """

    @staticmethod
    def confirm_texts():
        return [box(760, 300, "训练确认", 400, 70),
                box(500, 780, "删档", 200, 70),          # 青色（左）
                box(1300, 780, "继续训练", 280, 70)]     # 黄色（右）

    def test_never_clicks_wipe_even_if_config_lingers(self):
        task = FakeTask(self.confirm_texts(), config={"新一局删档": True})
        self.assertTrue(task.handle_resume_training(task._texts))
        clicked = [a[1] for a in task.actions if a[0] == "click_box"]
        self.assertEqual(clicked, ["继续训练"])
        self.assertNotIn("删档", clicked)

    def test_without_continue_text_clicks_fixed_yellow_spot(self):
        """只 OCR 到「删档」时，宁可点固定坐标（黄按钮）也不点删档。"""
        texts = [box(760, 300, "训练确认", 400, 70),
                 box(500, 780, "删档", 200, 70)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_resume_training(texts))
        self.assertEqual(len(task.actions), 1)
        kind, x, y = task.actions[0]
        self.assertEqual(kind, "click")
        self.assertGreater(x, task.width * 0.5)      # 黄按钮在右半屏
        self.assertNotIn("删档", [a[1] for a in task.actions])

    def test_config_key_is_gone(self):
        from src.tasks.training import config_spec
        keys = {s.key for s in config_spec.ALL}
        self.assertNotIn("新一局删档", keys)


class TapToContinue(unittest.TestCase):
    """MVP / 胜负过场：只有一行「点击屏幕继续」，必须点一下推进（2026-10-28 用户实测）。"""

    def test_mvp_screen_is_clicked(self):
        texts = [
            box(500, 300, "MVP", 300, 120),
            box(900, 300, "真崎", 200, 90),
            box(305, 477, "得分", 90, 40),
            box(560, 700, "点击屏幕继续", 200, 32),
        ]
        task = FakeTask(texts)
        self.assertTrue(task.handle_tap_to_continue(texts))
        # 必须点在「点击屏幕继续」这行字上（点屏幕正中无效）
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "点击屏幕继续")

    def test_page_with_buttons_is_not_stolen(self):
        texts = [box(560, 700, "点击屏幕继续", 200, 32),
                 box(1000, 900, "下一步", 200, 60)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_tap_to_continue(texts))
        self.assertEqual(task.actions, [])


class BoostRecord(unittest.TestCase):
    """倍率破纪录：>500% 且超过上一次才存图到 newrecord/（用户 2026-11-24）。

    - 门槛和“破上一次”合成一条判据：best 初始 500，`v > best` 才记录；
    - 读不准的数字不猜（`1309` 这种 4 位直接判失败）；
    - 数字始终保存；开关 `自动存图` 只控制截图。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ok-newrecord-")
        self._folder = records.FOLDER
        self._path = records.RECORD_PATH
        records.FOLDER = self.tmp
        records.RECORD_PATH = os.path.join(self.tmp, "boost_records.json")

    def tearDown(self):
        records.FOLDER = self._folder
        records.RECORD_PATH = self._path
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def texts(value, bonus=True, split=False):
        out = [box(180, 207, "倍率加成", 198, 60),
               box(181, 312, "额外队友", 201, 61)]
        if split:
            out += [box(120, 200, str(value), 90, 50),
                    box(216, 202, "%", 30, 40)]
        else:
            out.append(box(120, 200, f"{value}%", 120, 50))
        if bonus:
            out.append(box(120, 260, "Bonus:", 90, 30))
        return out

    def _json(self):
        with open(records.RECORD_PATH, encoding="utf-8") as f:
            return json.load(f)

    def test_reads_percent_box_and_split_boxes(self):
        texts = self.texts(560)
        task = FakeTask(texts)
        self.assertEqual(task.read_training_multiplier(texts), 560)
        split = self.texts(560, split=True)
        self.assertEqual(task.read_training_multiplier(split), 560)

    def test_rejects_four_digits_and_frames_without_bonus(self):
        task = FakeTask(self.texts(1309))
        self.assertIsNone(task.read_training_multiplier(self.texts(1309)))
        no_bonus = self.texts(560, bonus=False)
        self.assertIsNone(task.read_training_multiplier(no_bonus))

    def test_only_new_records_above_floor_are_saved(self):
        task = FakeTask(self.texts(560))
        self.assertTrue(task.handle_boost_status(self.texts(560)))
        self.assertEqual(self._json()["best"], 560)
        self.assertTrue(any(n.endswith(".jpg") for n in os.listdir(self.tmp)))

        # 同分 / 更低：不存
        task.handle_boost_status(self.texts(560))
        task.handle_boost_status(self.texts(520))
        self.assertEqual(len(self._json()["records"]), 1)

        # 更高：再存一条
        task.handle_boost_status(self.texts(600))
        self.assertEqual(self._json()["best"], 600)
        self.assertEqual(len(self._json()["records"]), 2)

    def test_five_hundred_is_not_a_record(self):
        task = FakeTask(self.texts(500))
        task.handle_boost_status(self.texts(500))
        self.assertFalse(os.path.exists(records.RECORD_PATH))

    def test_switch_off_still_saves_number_without_image(self):
        task = FakeTask(self.texts(560), config={"自动存图": False})
        self.assertTrue(task.handle_boost_status(self.texts(560)))
        self.assertEqual(self._json()["best"], 560)
        self.assertFalse([n for n in os.listdir(self.tmp) if n.endswith(".jpg")])

    def test_corrupt_file_is_kept_aside(self):
        os.makedirs(self.tmp, exist_ok=True)
        with open(records.RECORD_PATH, "w", encoding="utf-8") as f:
            f.write("{not json")
        task = FakeTask(self.texts(600))
        task.handle_boost_status(self.texts(600))
        self.assertTrue([n for n in os.listdir(self.tmp) if ".corrupt-" in n])
        self.assertEqual(self._json()["best"], 600)

    def test_captain_page_is_not_this_page(self):
        texts = [box(500, 300, "训练加成", 200, 40),
                 box(800, 300, "扭蛋加成", 200, 40)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_boost_status(texts))
        self.assertFalse(os.path.exists(records.RECORD_PATH))

    def test_training_core_page_is_not_this_page(self):
        """2026-12-03 08:47 实跑：训练核心页的 tab 也叫「额外队友」。

        旧判据把它当加成状态页 → 每拍点屏幕中央，连点 33 拍点不动，
        看门狗接管才冲过去。
        """
        texts = [box(119, 35, "训练核心", 129, 41),
                 box(806, 73, "额外队友", 116, 37),
                 box(1187, 702, "下一步", 110, 48)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_boost_status(texts))
        self.assertFalse(os.path.exists(records.RECORD_PATH))


class ArcadeRules(unittest.TestCase):
    """游戏厅：「自动」= 打过的小游戏，只能买带它那几张（用户 2026-10-27）。"""

    def _task(self, texts, money=300, pay=True, quality="金"):
        task = FakeTask(texts, config={"小游戏流-游戏厅付费（预留开关）": pay})
        task.read_money = lambda texts=None: money
        # 品质靠帧取色，测试里直接给结论（金/紫才买）
        task.card_quality_at = lambda cx, y1, y2: (quality, 30 if quality == "金" else 100, 150)
        return task

    def test_only_auto_card_is_bought(self):
        texts = [
            box(600, 115, "请选择一个小游戏", 220, 36),
            box(199, 236, "自动", 64, 30),
            box(308, 238, "弹跳", 70, 42),
            box(251, 370, "弹跳20~70", 155, 31),
            box(355, 484, "64", 44, 32),
            box(520, 236, "运控", 70, 39),          # 没有「自动」= 没打过，不能买
            box(539, 370, "运控20~70", 178, 31),
            box(615, 646, "确定", 71, 39),
        ]
        task = self._task(texts)
        self.assertTrue(task.handle_arcade(texts))
        self.assertEqual(task.actions[-2][1], "弹跳20~70")
        # 买完要先等小游戏自己打完（进场动画没有按钮，别让看门狗判卡死）
        self.assertGreater(task._arcade_wait_since, 0)

    def test_blue_card_is_never_bought(self):
        """蓝色品质不买（用户 2026-11-06 口径：彩 > 金 > 紫，**没有蓝**）。

        2026-11-03 的旧口径是「蓝卡最后兜底」；11-05 实跑 60 块买了蓝卡
        （金 100/紫 80 都买不起 → 轮到蓝 60 成交）。用户明确：所有判断环节
        都没有蓝这一档 —— 只剩蓝卡 → 退出游戏厅，不花钱。
        """
        texts = [
            box(600, 115, "请选择一个小游戏", 220, 36),
            box(199, 236, "自动", 64, 30),
            box(308, 238, "弹跳", 70, 42),
            box(251, 370, "弹跳20~70", 155, 31),
            box(355, 484, "64", 44, 32),
            box(615, 646, "确定", 71, 39),
        ]
        task = self._task(texts, quality="蓝")
        self.assertTrue(task.handle_arcade(texts))
        # 停手原因里写明「没有彩/金/紫」；一张卡都没点，也没点「确定」
        self.assertIn("彩/金/紫", " ".join(task.logs))
        bought = [a for a in task.actions if a[0] == "click_box"]
        self.assertEqual(bought, [])

    def test_discount_price_takes_the_lower_number(self):
        """打折时卡片上有两个价格、位置还会偏（用户 2026-10-27），取折后那个。

        OCR 还会把原价和现价粘成 "10080"，按 3 位切回来当 100 / 80 取小值。
        """
        texts = [
            box(600, 115, "请选择一个小游戏", 220, 36),
            box(199, 236, "自动", 64, 30),
            box(308, 238, "弹跳", 70, 42),
            box(251, 370, "弹跳20~70", 155, 31),
            box(184, 453, "打折", 68, 55),
            box(355, 484, "80", 44, 32),
            box(392, 486, "64", 46, 31),
            box(615, 646, "确定", 71, 39),
        ]
        task = self._task(texts, money=300)
        self.assertTrue(task.handle_arcade(texts))
        self.assertEqual(task.actions[-2][1], "弹跳20~70")
        self.assertIn("价格 64", task.logs[-1])

    def test_no_auto_card_exits(self):
        texts = [
            box(600, 115, "请选择一个小游戏", 220, 36),
            box(520, 236, "运控", 70, 39),
            box(539, 370, "运控20~70", 178, 31),
            box(615, 646, "确定", 71, 39),
        ]
        task = self._task(texts)
        self.assertTrue(task.handle_arcade(texts))
        self.assertEqual(task.actions[-1][0], "click")      # exit_page：点右上角返回

    def test_paid_flag_off_exits(self):
        texts = [
            box(600, 115, "请选择一个小游戏", 220, 36),
            box(199, 236, "自动", 64, 30),
            box(308, 238, "弹跳", 70, 42),
            box(251, 370, "弹跳20~70", 155, 31),
            box(615, 646, "确定", 71, 39),
        ]
        task = self._task(texts, pay=False)
        self.assertTrue(task.handle_arcade(texts))
        self.assertEqual(task.actions[-1][0], "click")


class EffectExpectation(unittest.TestCase):
    """效果文本 → 真实属性总量（用户 2026-10-27 口径）。"""

    def ev(self, *lines):
        return FakeTask._effect_ev([box(400, 300, t, 300, 40) for t in lines])

    def test_full_attributes_count_six_times(self):
        """「全属性+5」是六项各 +5 = 30 点，不是 5 点。"""
        self.assertEqual(self.ev("全属性+5"), 30)
        self.assertEqual(self.ev("全属性+10"), 60)

    def test_single_and_double_attributes_add_up(self):
        self.assertEqual(self.ev("投射+3"), 3)
        self.assertEqual(self.ev("投射+2，弹跳+3"), 5)

    def test_stamina_is_not_attribute_value(self):
        """2026-11-03：精力**不进属性分**（旧口径 ×0.2）。

        旧实现「属性+3，精力+30」= 3 + 6 = 9 分，会压过「属性+8」= 8 分 ——
        满精力时也一样，等于「回精力不如一点属性」这条口径没生效。
        现在 ev 只算六维属性，精力由 `stamina_gain` 单独算，
        只在属性打平、且精力还没满时当次级比较。
        """
        self.assertIsNone(self.ev("精力+10"))
        self.assertAlmostEqual(self.ev("精力+10，投射+5"), 5.0)
        self.assertEqual(
            FakeTask.stamina_gain([box(400, 300, "精力+10", 300, 40)]), 10)
        self.assertEqual(
            FakeTask.stamina_gain([box(400, 300, "精力提升+30", 300, 40)]), 30)
        # 「消耗/清空精力换属性」是开销，不是收益
        self.assertEqual(
            FakeTask.stamina_gain([box(400, 300, "消耗精力，意识+30", 300, 40)]), 0)
        # 「精力上限+10」是永久上限，不是这次能用的精力
        self.assertEqual(
            FakeTask.stamina_gain([box(400, 300, "精力上限+10", 300, 40)]), 0)

    def test_probability_multiplies(self):
        self.assertAlmostEqual(self.ev("50%概率 全属性+5"), 15.0)
        self.assertIsNone(self.ev("没有数值"))


class GoldBorderRules(unittest.TestCase):
    """金框 = 科目按钮外圈的**相对**亮度（海边度假那套界面所有按钮都黄）。"""

    NAMES = ["投射", "弹跳", "防守", "体能", "运控", "意识"]
    YS = [0.22, 0.35, 0.47, 0.59, 0.71, 0.84]

    def _frame(self, ring_row, all_orange):
        img = np.zeros((1080, 1920, 3), dtype=np.uint8)
        for i, y in enumerate(self.YS):
            cy = int(1080 * y)
            x1, x2 = int(1920 * 0.71), int(1920 * 0.90)
            y1, y2 = cy - 40, cy + 40
            # BGR：橙黄按钮（度假/全 MAX）或蓝色按钮（普通）
            color = (80, 170, 245) if all_orange else (230, 160, 60)
            cv2.rectangle(img, (x1, y1), (x2, y2), color, -1)
            if ring_row == i:
                cv2.rectangle(img, (x1 - 6, y1 - 6), (x2 + 6, y2 + 6), (60, 200, 250), 8)
        return img

    def _task(self, ring_row, all_orange):
        texts = [box(int(1920 * 0.80), int(1080 * y) - 20, name, 120, 40)
                 for name, y in zip(self.NAMES, self.YS)]
        sel = ring_row or 0
        texts.append(box(int(1920 * 0.945), int(1080 * self.YS[sel]) - 20, "决定", 100, 40))
        task = FakeTask(texts)
        task._executor.frame = self._frame(ring_row, all_orange)
        return task

    def test_gold_ring_on_selected_row(self):
        task = self._task(ring_row=0, all_orange=False)
        self.assertTrue(task.has_gold_border(task._texts))

    def test_no_ring_means_false(self):
        task = self._task(ring_row=None, all_orange=False)
        self.assertFalse(task.has_gold_border(task._texts))

    def test_resort_page_all_yellow_is_not_gold_ring(self):
        """海边度假：6 个科目按钮全被强制 MAX → 按钮本身全是橙黄。

        绝对阈值会把 6 行都判成有金框；相对判据要求选中行明显亮于其它行。
        """
        task = self._task(ring_row=None, all_orange=True)
        self.assertFalse(task.has_gold_border(task._texts))


class TopBarRules(unittest.TestCase):

    def test_zero_stamina_parsed(self):
        """0/121 必须解析成 0，不能是 None（否则公园会误判精力充足）。"""
        task = FakeTask([box(380, 16, "0/121", 210, 53)])
        self.assertEqual(task.top_bar()["stamina"], 0)

    def test_glued_week_prefix(self):
        task = FakeTask([box(380, 16, "369/115", 210, 53)])
        self.assertEqual(task.top_bar()["stamina"], 69)


class TopBarDayDropout(unittest.TestCase):
    """星期几被 OCR **丢字**时的兜底（2026-11-02 实测 1136 帧定案）。

    实测结论：整帧 OCR **从来没读错**星期几，但会丢字 ——
    「一」只有一条横线，检测框把它并进「期」里，整词变成「星期」两字。
    丢字率 9.9%，其中「星期一」丢 67.7%、「星期六」被读成「期大」。

    星期几是**当天状态**的日期键（`daycycle.day_state` 用 (周, 星期)），
    读不到 → 整天状态都不对 → 周末去处、休息阈值全走错。
    所以 `top_bar` 读不出时必须用「裁那块放大重读」兜底。
    """

    def _task(self, boxes, frame=None):
        img = frame if frame is not None else np.zeros((1080, 1920, 3), dtype=np.uint8)
        return DryRunTask(img, boxes)

    def test_reads_day_when_present(self):
        task = self._task([box(160, 14, "星期二", 90, 42)])
        self.assertEqual(task.top_bar()["day"], "二")

    def test_dropped_char_triggers_region_reread(self):
        """框里只剩「星期」（第三字丢了）→ 必须走区域重读，而不是直接 None。"""
        calls = []

        def fake_read_day(ocr, frame):
            calls.append(frame)
            return "一"

        old = topbar_day.read_day
        topbar_day.read_day = fake_read_day
        try:
            task = self._task([box(160, 14, "星期", 70, 40)])
            task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            self.assertEqual(task.top_bar()["day"], "一")
            self.assertEqual(len(calls), 1)
        finally:
            topbar_day.read_day = old

    def test_region_reread_is_cached_per_frame(self):
        """`top_bar()` 一拍里被调用 20 多次，区域重读必须按帧缓存。"""
        calls = []

        def fake_read_day(ocr, frame):
            calls.append(frame)
            return "一"

        old = topbar_day.read_day
        topbar_day.read_day = fake_read_day
        try:
            task = self._task([box(160, 14, "星期", 70, 40)])
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            task._tick_frame = frame
            for _ in range(5):
                task.top_bar()
            self.assertEqual(len(calls), 1)
        finally:
            topbar_day.read_day = old

    def test_no_reread_when_day_already_read(self):
        """整帧读得出时**不**做区域重读（省一次 OCR）。"""
        calls = []

        def fake_read_day(ocr, frame):
            calls.append(frame)
            return "九"

        old = topbar_day.read_day
        topbar_day.read_day = fake_read_day
        try:
            task = self._task([box(160, 14, "星期三", 90, 42)])
            task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            self.assertEqual(task.top_bar()["day"], "三")
            self.assertEqual(calls, [])
        finally:
            topbar_day.read_day = old

    def test_day_from_texts_requires_whole_word(self):
        """只认整词「星期X」：正文里的「星期日要训练」不算，「比赛后期」更不算。"""
        self.assertEqual(topbar_day.day_from_texts(["星期三"]), "三")
        self.assertEqual(topbar_day.day_from_texts(["星期天"]), "日")
        self.assertIsNone(topbar_day.day_from_texts(["星期日要训练"]))
        self.assertIsNone(topbar_day.day_from_texts(["比赛后期提升自己两项推荐"]))
        self.assertIsNone(topbar_day.day_from_texts(["星期"]))
        self.assertIsNone(topbar_day.day_from_texts([]))

    def test_week_from_texts_requires_whole_word(self):
        self.assertEqual(topbar_day.week_from_texts(["第4周"]), 4)
        self.assertIsNone(topbar_day.week_from_texts(["第4周星期"]))
        self.assertIsNone(topbar_day.week_from_texts(["4周"]))


class AttributeValues(unittest.TestCase):
    """底部六维面板取值：OCR 会把「999/1450」拆开、把等级粘在数值前。"""

    def test_reads_all_six_values(self):
        texts = [
            box(214, 830, "投射", 100, 57), box(330, 834, "B+", 68, 55),
            box(384, 834, "501/1300", 186, 55),
            box(792, 834, "体能", 84, 51), box(883, 821, "C+354/±90", 246, 77),
            box(222, 909, "弹跳", 92, 54), box(334, 913, "A+", 62, 52),
            box(388, 917, "999", 86, 46), box(460, 919, "/1450", 104, 44),
            box(784, 907, "防守", 94, 60), box(898, 913, "B", 46, 48),
            box(946, 911, "424/1300", 188, 56),
            box(218, 987, "运控", 92, 51), box(336, 989, "B+", 62, 49),
            box(380, 986, "526/1300", 188, 59),
            box(788, 987, "意识", 88, 53), box(900, 989, "B", 46, 47),
            box(946, 989, "475/", 110, 51), box(1028, 979, "/+29", 126, 63),
        ]
        task = FakeTask(texts)
        self.assertEqual(task.read_attribute_values(texts),
                         {"投射": 501, "体能": 354, "弹跳": 999,
                          "防守": 424, "运控": 526, "意识": 475})

    def test_refresh_merges_and_keeps_unread(self):
        """refresh_attr_info 是**合并**：这一帧没读到的属性保留旧值，不掉成「—」。

        场景（2026-11-02 实机）：停在训练日主界面时，鼠标停在某一格上会弹
        「提高看破对手意图…」，正好盖住体能那一行 —— 整块替换会把体能写成空。
        """
        texts = [box(214, 830, "投射", 100, 57), box(384, 834, "501/1300", 186, 55)]
        task = FakeTask(texts)
        task.info["attrs"] = {"投射": 400, "弹跳": 300, "体能": 200}
        merged = task.refresh_attr_info(texts)
        self.assertEqual(merged, {"投射": 501, "弹跳": 300, "体能": 200})
        self.assertEqual(task.info["attrs"], merged)


class LoungeSnapshot(unittest.TestCase):
    """进休息室（训练日 / 比赛日主界面）时的一次性快照：六维 + 精力 + 零用钱。

    2026-11-03 用户口径：**只在这一页更新**。校门口/地图没有六维面板；
    周末加的是零碎属性（属性+10 / 精力+…），回头累加既对不上面板也没意义。
    """

    TOPBAR = [box(46, 22, "第1周", 108, 42), box(202, 22, "星期三", 130, 44),
              box(384, 20, "115/130", 232, 48), box(1066, 28, "80", 44, 32)]
    PANEL = [box(214, 830, "投射", 100, 57), box(384, 834, "501/1300", 186, 55),
             box(222, 909, "弹跳", 92, 54), box(388, 917, "999/1450", 86, 46)]
    # 主按钮格 (0.822~0.956, 0.791~0.929) / 第二格 (0.836~0.933, 0.614~0.715)
    # 在 1920x1080 的 FakeTask 画布上：主按钮中心 ≈(0.888, 0.861)、
    # 第二格 ≈(0.885, 0.664)，字号分别过 0.08 / 0.065 门槛
    # （位置和门槛都来自 2026-12-28 全量 6170 帧实测）。
    HUB = [box(1625, 885, "训练", 160, 90), box(1619, 677, "休息", 160, 80)]

    def _task(self):
        task = FakeTask(self.TOPBAR + self.PANEL + self.HUB)
        task.ensure_speed = lambda *a, **k: False
        return task

    def test_coin_from_top_bar(self):
        """零用钱 = 金币图标右边那个纯数字（cx≈0.567），别把「-100」当成钱。"""
        texts = list(self.TOPBAR)
        task = FakeTask(texts)
        self.assertEqual(task.top_bar(texts)["coin"], 80)
        # 周末购物飘出来的「-100」在 cx=0.649，不在竖带里
        noisy = texts + [box(1226, 32, "-100", 98, 32)]
        self.assertEqual(FakeTask(noisy).top_bar(noisy)["coin"], 80)

    def test_top_bar_miss_keeps_last_visible_values(self):
        """某一拍 OCR 没读到 → `info` 里的旧值不许被 None 覆盖（监控页不闪「—」）。

        2026-11-09 用户反馈：第三栏左半边时不时闪一下「—」。根因是
        `top_bar()` 每拍都整批写 `info`（含 None），而它一拍里会被多个
        调用点用**局部 texts** 调用 —— 解析不到 ≠ 游戏里的数字变了。
        """
        task = FakeTask(list(self.TOPBAR))
        task.top_bar(list(self.TOPBAR))
        self.assertEqual(task.info["stamina"], 115)
        self.assertEqual(task.info["coin"], 80)
        # 下一拍顶栏只读到了周数（斜杠/金币都丢了）→ info 保持上一拍
        task.top_bar([box(46, 22, "第2周", 108, 42)])
        self.assertEqual(task.info["stamina"], 115)
        self.assertEqual(task.info["stamina_max"], 130)
        self.assertEqual(task.info["coin"], 80)

    def test_snapshot_written_once_per_entry(self):
        """决策拍拍一次快照，六维 / 精力 / 零用钱一起进 info；同一页不重复拍。"""
        texts = self.TOPBAR + self.PANEL + self.HUB
        task = self._task()
        # 头两拍只等「出行」按钮出现（GO_OUT_WAIT_TICKS），不拍快照也不点
        task.handle_training_day(texts)
        task.handle_training_day(texts)
        self.assertNotIn("attrs", task.info)
        task.handle_training_day(texts)          # 决策拍：先快照，再点训练
        self.assertEqual(task.info["attrs"], {"投射": 501, "弹跳": 999})
        self.assertEqual(task.info["coin"], 80)
        self.assertEqual(task.info["stamina"], 115)
        self.assertEqual(task.actions[-1][1], "训练")
        self.assertTrue(task._lounge_snapshot_done)
        # 同一个页面（点击没生效、又停一拍）不重复拍
        before = dict(task.info["attrs"])
        task.handle_training_day(texts)
        self.assertEqual(task.info["attrs"], before)

    def test_match_day_hub_snapshot_once(self):
        """比赛日休息室也显示六维面板：handle_training_hub 同样拍快照、且每次进页只拍一次。"""
        # 主按钮必须落在 `main_button` 格里（中心 ≈0.888, 0.861、字号 ≥0.08）
        texts = self.TOPBAR + self.PANEL + [box(1625, 885, "比赛", 160, 90)]
        task = self._task()
        self.assertTrue(task.handle_training_hub(texts))    # 头一拍只等淡入
        self.assertNotIn("attrs", task.info)
        self.assertEqual(task.actions, [])
        self.assertTrue(task.handle_training_hub(texts))    # 第二拍：拍快照再点主按钮
        self.assertEqual(task.info["attrs"], {"投射": 501, "弹跳": 999})
        self.assertEqual(task.info["coin"], 80)
        self.assertEqual(task.info["stamina"], 115)
        self.assertEqual(len(task.actions), 1)
        self.assertTrue(task._training_hub_snapshot_done)
        newer = [box(384, 834, "601/1300", 186, 55) if b.name == "501/1300" else b
                 for b in texts]
        task.handle_training_hub(newer)                     # 同一页不重复拍
        self.assertEqual(task.info["attrs"], {"投射": 501, "弹跳": 999})
        task._reset_handler_leave_states("handle_shop")     # 离开后重进：重新拍
        task.handle_training_hub(newer)                     # 头一拍仍等淡入
        self.assertEqual(task.info["attrs"], {"投射": 501, "弹跳": 999})
        task.handle_training_hub(newer)
        self.assertEqual(task.info["attrs"], {"投射": 601, "弹跳": 999})


class MainButtonSlots(unittest.TestCase):
    """右下角两颗按钮的**精确格**判据（2026-12-28，全量 6170 帧实测）。

    主按钮格 `main_button` (0.822,0.791,0.956,0.929)：训练/比赛/VS/迎战/出行，
    字号门槛 0.08（实测最小 0.098；赛前准备页的「前往比赛」高只有 0.051）；
    第二格 `second_button` (0.836,0.614,0.933,0.715)：休息/训练，门槛 0.065
    （实测 0.068~0.078；弹窗标题「休息」只有 0.050~0.056，比它小一圈）。

    两格互斥：没有一帧同时读到两种主按钮词，四种组合就是全部页面形态
    （出行+空=周末/雪原出行首页、训练+休息=训练日、比赛+空=比赛日、
    空+休息=弹窗挡住主按钮的残留）。
    """

    # FakeTask 画布 1920x1080：主按钮格中心 ≈(1705, 930)、第二格 ≈(1699, 717)
    TRAIN = box(1625, 885, "训练", 160, 90)
    MATCH = box(1625, 885, "比赛", 160, 90)
    OUT = box(1625, 885, "出行", 160, 90)
    REST = box(1619, 677, "休息", 160, 80)
    TRAIN_MID = box(1619, 677, "训练", 160, 80)      # 百目鬼加训：训练在第二格

    def test_reads_words_in_main_slot(self):
        """主按钮格读得到 训练/比赛/出行（三词同位置同尺寸）。"""
        task = FakeTask([])
        for label, b in (("训练", self.TRAIN), ("比赛", self.MATCH),
                         ("出行", self.OUT)):
            got = task.main_button_box([b])
            self.assertIsNotNone(got, label)
            self.assertEqual(got.name.strip(), label)

    def test_reads_rest_in_second_slot(self):
        task = FakeTask([])
        got = task.second_button_box([self.REST])
        self.assertIsNotNone(got)
        self.assertEqual(got.name.strip(), "休息")
        # 百目鬼加训那天第二格是「训练」
        self.assertEqual(task.second_button_box([self.TRAIN_MID]).name.strip(),
                         "训练")

    def test_non_button_words_rejected(self):
        """决定 / MAX / 确定 不是主按钮——白名单 + 字号两道闸都挡。

        「决定」中心 (0.918, 0.833) 其实擦进了主按钮格，所以真正挡住它的是
        **整词白名单**；MAX(0.808) 在格外，字号也不到 0.08。
        """
        task = FakeTask([])
        decide = box(1698, 860, "决定", 130, 80)      # 中心 (0.918, 0.833)
        maxx = box(1480, 890, "MAX", 100, 60)         # 中心 (0.802, 0.861)
        sure = box(1537, 938, "确定", 100, 55)        # 中心 (0.816, 0.905)
        for b in (decide, maxx, sure):
            self.assertIsNone(task.main_button_box([b]), b.name)

    def test_prepare_page_go_to_match_rejected(self):
        """赛前准备页的「前往比赛」：中心在格内，但整词≠白名单、高 0.051<0.08。

        2026-12-28 之前用 `main_action` 包含匹配，它会被当成「比赛」→
        误认成休息室（全量实测 20 帧）。
        """
        go = box(1560, 940, "前往比赛", 182, 55)      # 中心 (0.860, 0.896)
        task = FakeTask([go])
        self.assertIsNone(task.main_button_box([go]))
        from src.tasks.training import pages
        self.assertFalse(pages._is_training_hub(task, [go]))

    def test_small_fragment_rejected(self):
        """单字残读（OCR 把「训练」读成「练」、宽度 0.065）不过 0.08 门槛。"""
        frag = box(1740, 875, "练", 60, 106)         # 0.031×0.098
        self.assertIsNone(FakeTask([]).main_button_box([frag]))

    def test_training_hub_by_slot_combo(self):
        """分类器：主=比赛 → 休息室；主=出行 → 不是（交给 go_out）。"""
        from src.tasks.training import pages
        task = FakeTask([self.MATCH])
        self.assertTrue(pages._is_training_hub(task, [self.MATCH]))
        task = FakeTask([self.OUT])
        self.assertFalse(pages._is_training_hub(task, [self.OUT]))
        # 百目鬼加训：主=出行、第二格=训练 → 仍是训练日
        texts = [self.OUT, self.TRAIN_MID]
        self.assertTrue(pages._is_training_hub(FakeTask(texts), texts))

    def test_go_out_needs_main_button(self):
        """出行首页只认主按钮=出行：台词里的「出行」不再算。"""
        from src.tasks.training import pages
        self.assertTrue(pages._is_go_out(FakeTask([self.OUT]), [self.OUT]))
        line = box(400, 200, "今天可以出行哦！要不", 330, 40)
        self.assertFalse(pages._is_go_out(FakeTask([line]), [line]))
        texts = [self.OUT, self.TRAIN_MID]
        self.assertFalse(pages._is_go_out(FakeTask(texts), texts))

    def test_hub_gives_way_to_shop_overlay(self):
        """商店面板叠在训练日页面上时，主按钮在面板下面点不动 → 让给 handle_shop。

        2026-12-28 全量实测 6 帧「hub 判据为真 + 商店签名」，全是商店页；
        顺序遍历里 hub 抢走会导致商店没买完就跳出（和 handle_training_day 同款让位）。
        """
        texts = [self.MATCH, box(800, 140, "本期商店已补给：0/6次", 400, 40),
                 box(1500, 200, "上新时间", 200, 30)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_training_hub(texts))
        self.assertEqual(task.actions, [])

    def test_hub_gives_way_on_go_out(self):
        """主按钮=出行 → hub 不认领（周末/雪原出行首页归 handle_go_out）。"""
        task = FakeTask([self.OUT])
        self.assertFalse(task.handle_training_hub([self.OUT]))
        self.assertEqual(task.actions, [])

    def test_hub_waits_on_transition_frame(self):
        """主按钮读不到、三座建筑都在 → 等（雪原休息室结算/升级过渡帧）。"""
        texts = [box(200, 400, "球场 Lv.3", 300, 80),
                 box(200, 520, "餐车 Lv.7", 300, 80),
                 box(200, 640, "营舍Lv.1", 300, 80)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_training_hub(texts))
        self.assertEqual(task.actions, [])


class SubjectRanking(unittest.TestCase):
    """科目排序：分数 → 数值低的 → 屏幕靠上（2026-11-13 起含缺口/减半）。"""

    def test_score_wins_first(self):
        self.assertGreater(subject_priority(3.0, 999, 2000, 900),
                           subject_priority(2.0, 100, 2000, 100))

    def test_lower_value_wins_when_score_tied(self):
        self.assertGreater(subject_priority(2.0, 400, 2000, 900),
                           subject_priority(2.0, 800, 2000, 300))

    def test_unknown_value_loses(self):
        self.assertGreater(subject_priority(2.0, 900, 2000, 900),
                           subject_priority(2.0, None, 2000, 100))

    def test_gap_below_limit_excluded(self):
        """2026-11-13：缺口 < 100 直接排除（接近上限，再练会溢出）。"""
        self.assertIsNone(subject_priority(2.0, 1500, 1575, 100))
        self.assertIsNotNone(subject_priority(2.0, 1400, 1575, 100))

    def test_soft_cap_halves_score(self):
        """2026-11-13：当前值 >= 1200 → score × 0.5（2026-11-18 门槛 1300 → 1200）。"""
        low = subject_priority(2.0, 1100, 1575, 100)
        high = subject_priority(2.0, 1400, 1575, 100)
        self.assertEqual(low[0], 2.0)
        self.assertEqual(high[0], 1.0)

    def test_subject_score_is_pure_weights(self):
        """兜底权重分只算五项；主路径已改用 subject_value（2026-12-10）。"""
        task = FakeTask([])
        r = {"mates": 2, "equip": 0, "manager": 0, "gold": 0, "color": 0}
        self.assertEqual(task.subject_score(r), 2.0)
        # 过 1200 后：(2.0) × 0.5 = 1.0
        key = subject_priority(task.subject_score(r), 1400, 1575, 100)
        self.assertEqual(key[0], 1.0)

    def test_subject_value_uses_style_table_plus_manager(self):
        """2026-12-11：基数 × people_mult(人数, 流派) + 22 经理；训练流查训练表。"""
        task = FakeTask([])
        r = {"mates": 2, "manager": 1, "gold": 0, "crit": True}
        # 训练流 3 人 → 2.47；50×2.47 + 22 = 145.5
        self.assertAlmostEqual(task.subject_value(r, 50, "训练流"), 145.5,
                               places=4)
        # 其它流派 3 人 → 1.85；50×1.85 + 22 = 114.5
        self.assertAlmostEqual(task.subject_value(r, 50, "商店流"), 114.5,
                               places=4)
        # 框不影响评分（暴击已在面板里）
        plain = {"mates": 2, "manager": 1, "gold": 0, "crit": False}
        self.assertAlmostEqual(task.subject_value(plain, 50, "训练流"), 145.5,
                               places=4)
        # 无经理：没有 22 项；训练流 2 人 → 1.64
        no_mgr = {"mates": 2, "manager": 0, "gold": 0, "crit": False}
        self.assertAlmostEqual(task.subject_value(no_mgr, 50, "训练流"), 82.0,
                               places=4)

    def test_people_mult_tables_and_extrapolation(self):
        """两张人数表：n≤6 查表，n>6 按 训练 0.60 / 其它 0.35 外推。"""
        task = FakeTask([])
        self.assertEqual(task.people_mult(0, "训练流"), 1.00)
        self.assertEqual(task.people_mult(6, "训练流"), 4.34)
        self.assertAlmostEqual(task.people_mult(7, "训练流"), 4.94, places=4)
        self.assertEqual(task.people_mult(3, "商店流"), 1.85)
        self.assertAlmostEqual(task.people_mult(7, "商店流"), 3.29, places=4)

    def test_position_priority_table(self):
        from src.tasks.training import attributes
        self.assertEqual(attributes.priority_attrs("控卫"), {"运控"})
        self.assertEqual(attributes.priority_attrs("分卫"), {"运控", "防守"})
        self.assertEqual(attributes.priority_attrs("大前"), {"弹跳", "防守"})
        self.assertEqual(attributes.priority_attrs("查无此位"), set())


class ResultButtonRules(unittest.TestCase):
    """结算页按钮必须整词匹配，台词里的「继续」不能当成按钮。"""

    def test_dialog_line_is_not_a_button(self):
        texts = [box(400, 600, "呵呵，那就请继续保持这份斗志，向着目标再次出发吧！", 900, 50)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_result(texts))
        self.assertEqual(task.actions, [])

    def test_exact_next_step_clicks(self):
        texts = [box(800, 900, "下一步", 100, 50)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_result(texts))
        self.assertEqual(task.actions[0][0], "click_box")


class DayCycleRules(unittest.TestCase):
    """全局日期 + 两个新一天入口（用户 2026-11-01 的架构）。

    架构要点：
      - **一天只有一个标识**：顶栏「第N周 星期X」。游戏里交互就过天，
        所以日期变了就是新的一天，不需要另外维护「今天过没过」。
      - **新一天有两个入口，同级**：训练日主界面、周末出行首页。
        它们的判断都在 `training/daycycle.py`，handler 只负责照做。
    """

    TOPBAR = [box(30, 20, "第1周", 120, 40), box(200, 20, "星期五", 130, 40),
              box(380, 16, "120/130", 210, 53)]

    def test_current_day_reads_topbar(self):
        task = FakeTask(list(self.TOPBAR))
        self.assertEqual(task.current_day(), (1, "五"))
        self.assertEqual(task.day_name(), "五")
        self.assertFalse(task.is_weekend())

    def test_current_day_cached_per_frame(self):
        """同一帧只读一次顶栏（各模块各读一次会读到不同的值）。"""
        task = FakeTask(list(self.TOPBAR))
        task._tick_frame = task.frame
        task.current_day()
        # 换掉 OCR 结果，同一帧不该重新读
        task._texts = [box(30, 20, "第9周", 120, 40), box(200, 20, "星期日", 130, 40)]
        self.assertEqual(task.current_day(), (1, "五"))
        # 换帧 → 重读
        task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(task.current_day(), (9, "日"))

    def test_current_day_fallback_when_week_missing(self):
        """2027-01-01：日期栏在、周读不到 → 取上次读到的周。"""
        task = FakeTask(list(self.TOPBAR))
        self.assertEqual(task.current_day(), (1, "五"))
        task._texts = [box(200, 20, "星期六", 130, 40),
                       box(380, 16, "120/130", 210, 53)]
        task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(task.current_day(), (1, "六"))

    def test_current_day_fallback_when_weekday_missing(self):
        """2027-01-01：日期栏在、星期读不到 → 上次星期 +1；周日跨周回周一。"""
        task = FakeTask(list(self.TOPBAR))
        self.assertEqual(task.current_day(), (1, "五"))
        task._texts = [box(30, 20, "第1周", 120, 40),
                       box(380, 16, "120/130", 210, 53)]
        task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(task.current_day(), (1, "六"))
        # 连续丢字不重复推进（锚点只记成功读到的日期）
        task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(task.current_day(), (1, "六"))
        # 上次是周日 → 周 +1、星期一
        task2 = FakeTask(list(self.TOPBAR))
        task2._last_known_day = (1, "日")
        task2._texts = [box(30, 20, "第1周", 120, 40),
                        box(380, 16, "120/130", 210, 53)]
        task2._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(task2.current_day(), (2, "一"))

    def test_current_day_no_date_bar_still_unknown(self):
        """2027-01-01：整块日期栏不在（内页/无日期页）→ 不推断，仍返回未知。"""
        task = FakeTask(list(self.TOPBAR))
        self.assertEqual(task.current_day(), (1, "五"))
        task._texts = [box(380, 16, "120/130", 210, 53)]
        task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(task.current_day(), (None, None))

    def test_day_state_survives_topbar_dropout(self):
        """顶栏读不到周/星期 → 沿用旧状态，**不清空**当天行程。

        2026-11-01 的真实 bug：原来 key 一变就整个重建 `_weekend`，
        顶栏抖一帧 → visited/gacha_spent 全丢 → 当天「已经买过扭蛋」的事实没了。
        """
        task = FakeTask(list(self.TOPBAR))
        st = task.day_state()
        st.visited.add("步行街")
        st.gacha_spent = True
        # 顶栏坏掉（只剩专注）
        task._texts = [box(380, 16, "120/130", 210, 53)]
        task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        st2 = task.day_state()
        self.assertIn("步行街", st2.visited)
        self.assertTrue(st2.gacha_spent)

    def test_day_state_resets_on_new_day(self):
        """日期变了 → 新的一天，状态重置。"""
        task = FakeTask(list(self.TOPBAR))
        task.day_state().visited.add("步行街")
        # 换到星期六
        task._texts = [box(30, 20, "第1周", 120, 40), box(200, 20, "星期六", 130, 40),
                       box(380, 16, "120/130", 210, 53)]
        task._tick_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        st = task.day_state()
        self.assertNotIn("步行街", st.visited)
        self.assertEqual(st.date, (1, "六"))

    def test_training_day_action_always_enters_training(self):
        """训练日入口①：精力再低也先进科目页（2026-11-15 用户口径）。

        旧的「精力 < 50 直接休息」已删除 —— 万一是意识训练还能回一点精力；
        科目页里「失败率超限 / 没有合适的科目」才退出来休息。
        `rest.stamina_threshold` 只剩第4周周三挑科目时用。
        """
        for stamina in ("20/130", "45/130", "50/130", "120/130"):
            task = FakeTask([box(30, 20, "第1周", 120, 40),
                             box(200, 20, "星期五", 130, 40),
                             box(380, 16, stamina, 210, 53)])
            action, reason = task.training_day_action(task._texts)
            self.assertEqual(action, "训练", (stamina, reason))

    def test_training_day_action_forced_rest_still_wins(self):
        """科目页判了「失败率超限」→ 下一拍回主界面就是休息（不再进科目页）。"""
        task = FakeTask([box(30, 20, "第1周", 120, 40),
                         box(200, 20, "星期五", 130, 40),
                         box(380, 16, "120/130", 210, 53)])
        task._force_rest = True
        task._force_reason = "失败率 56% 超过上限 50%"
        action, reason = task.training_day_action(task._texts)
        self.assertEqual(action, "休息")
        self.assertIn("失败率", reason)

    def test_outing_offer_requires_button_not_dialogue(self):
        """出行入口②：只有**按钮**才算，台词不算。"""
        texts = [box(30, 20, "第1周", 120, 40), box(200, 20, "星期五", 130, 40),
                 box(380, 16, "120/130", 210, 53),
                 box(945, 168, "今天可以出行哦！要不", 330, 40)]
        task = FakeTask(texts)
        action, reason = task.outing_offer(texts)
        self.assertEqual(action, "推进对话")
        self.assertIn("对话", reason)

    def test_saturday_without_the_label_still_goes_out(self):
        """普通队长的周六：没有「休息」按钮也照旧出行（这条是既有行为）。"""
        texts = [box(30, 20, "第1周", 120, 40), box(200, 20, "星期六", 130, 40),
                 box(380, 16, "86/130", 210, 53),
                 box(1300, 660, "训练", 120, 50),
                 box(1377, 748, "出行", 120, 50)]
        task = FakeTask(texts)
        action, _reason = task.outing_offer(texts)
        self.assertEqual(action, "点按钮")

    def test_outing_offer_blocked_after_used(self):
        """今天的额外出行用过了 → 不再点（block_if_used=True）。"""
        texts = [box(30, 20, "第1周", 120, 40), box(200, 20, "星期五", 130, 40),
                 box(380, 16, "120/130", 210, 53),
                 box(1150, 700, "出行", 160, 70)]
        task = FakeTask(texts)
        task.mark_outing_used()
        action, reason = task.outing_offer(texts)
        self.assertIsNone(action)
        self.assertIn("用过", reason)
        # 周末首页不受限制（周末出行是主流程）
        action2, _ = task.outing_offer(texts, block_if_used=False)
        self.assertEqual(action2, "点按钮")

    def test_two_entry_points_are_siblings(self):
        """两个入口同级：训练日和出行首页的判断都在同一个模块里。"""
        from src.tasks.training import daycycle
        self.assertTrue(hasattr(daycycle.DayCycleMixin, "training_day_action"))
        self.assertTrue(hasattr(daycycle.DayCycleMixin, "outing_offer"))
        # handler 只做「照它说的做」
        self.assertTrue(hasattr(FakeTask, "training_day_action"))
        self.assertTrue(hasattr(FakeTask, "outing_offer"))


class ConfigSpecRules(unittest.TestCase):
    """配置项的**唯一声明**（training/config_spec.py）。

    2026-11-01 实测的三个问题，这里逐条锁住：
      ① 默认值写在两处（调用处的那个是死代码）；
      ② 有配置项用户在 GUI 里配不到（没在 spec 里声明）；
      ③ 有配置项声明了但没人读（GUI 上的无效项）。
    """

    def test_spec_declares_all_used_keys(self):
        """training/ 里读的每个 config 键都在 spec 里声明了。

        缺键时 `config.get(key)` 返回 **None**（falsy）→
        布尔开关被当成 False —— 2026-11-01 去掉调用处默认值后，
        25 条测试就是这么挂的（FakeTask 的 config 只有 1 个键）。
        """
        import ast
        from src.tasks.training import config_spec
        declared = {s.key for s in config_spec.ALL}
        used = set()
        for path in glob.glob(r"src\tasks\training\**\*.py", recursive=True):
            if path.endswith("config_spec.py"):
                continue
            tree = ast.parse(open(path, encoding="utf-8").read())
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "get"):
                    continue
                fn = node.func
                if not (isinstance(fn.value, ast.Attribute)
                        and fn.value.attr == "config"):
                    continue
                if not node.args:
                    continue
                kn = node.args[0]
                if isinstance(kn, ast.Constant) and isinstance(kn.value, str):
                    used.add(kn.value)
        missing = used - declared
        self.assertEqual(missing, set(),
                         "这些键在 src/ 里被读但没在 config_spec 里声明：%s" % missing)

    def test_no_default_value_at_call_site(self):
        """调用处不许再写默认值（默认值只许在 spec 里）。"""
        import ast
        offenders = []
        for path in glob.glob(r"src\tasks\training\**\*.py", recursive=True):
            if path.endswith("config_spec.py"):
                continue
            tree = ast.parse(open(path, encoding="utf-8").read())
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "get"):
                    continue
                fn = node.func
                if not (isinstance(fn.value, ast.Attribute)
                        and fn.value.attr == "config"):
                    continue
                if len(node.args) >= 2:
                    offenders.append("%s:%d" % (path, node.lineno))
        self.assertEqual(offenders, [],
                         "调用处还写着默认值（死代码）：%s" % offenders)

    def test_dead_config_removed(self):
        """失效的「扭蛋优先属性」已从 spec 里删掉。

        10-26 选卡策略重写（金紫优先/队友优先）之后就没有读取点了，
        但声明和 GUI 说明一直留着 —— 而且说明写的是老口径
        「会消耗所有精力」，与现行规则（精力 < 30 才买清空卡）**相反**。
        """
        from src.tasks.training import config_spec
        keys = {s.key for s in config_spec.ALL}
        self.assertNotIn("扭蛋优先属性", keys)

    def test_second_bar_settings_are_persisted(self):
        """第二栏的勾选框/下拉/目标分都是配置项（落盘、启动装载）。

        2026-11-09 用户口径：指定队长勾选框、队长下拉菜单、刷取目标分勾选框、
        目标分数框 —— 全部要重启还在。
        前四个在 TrainingTask 的 config_spec 里。
        """
        from src.tasks.training import config_spec
        spec = {s.key: s for s in config_spec.ALL}
        for key in ("指定队长", "队长下拉选择", "刷到目标分", "目标分"):
            self.assertIn(key, spec, "第二栏的控件必须是配置项：%s" % key)
        self.assertFalse(spec["刷到目标分"].default)
        self.assertEqual(spec["目标分"].default, 0)

    def test_target_score_is_read_from_config(self):
        """刷分目标直接从配置读：没勾 → None；勾了 → 目标分（0 = 一直练）。"""
        task = FakeTask([])
        task.config["指定队长"] = "希雅·奥黛拉"
        task.config["刷到目标分"] = False
        self.assertIsNone(task.target_score(),
                          "没勾「刷到目标分」→ 跑完一局就结束")
        task.config["刷到目标分"] = True
        task.config["目标分"] = 8000
        self.assertEqual(task.target_score(), 8000)
        task.config["目标分"] = 0
        self.assertEqual(task.target_score(), 0,
                         "勾了刷分但没填分 → 一直练，由最大局数兜底")

    def test_trial_is_onetime(self):
        """试炼赛是一次性任务：启用状态只在内存，reload 不会写配置。

        2026-12-03 用户口径：快速比赛的历史使命结束，改成活动试炼赛按钮。
        必须是 BaseTask（不是 TriggerTask）——否则 `reload_tasks` 的
        `old.disable()` 会把 `_enabled: false` 落盘，下次启动开关自己变关。
        """
        from ok.task.task import TriggerTask
        from src.tasks.TrialTask import TrialTask
        self.assertFalse(issubclass(TrialTask, TriggerTask),
                         "试炼赛不能是 TriggerTask：reload 会写坏启用状态")

    def test_gacha_clear_threshold_is_configurable(self):
        """「扭蛋清空精力阈值」在 spec 里（以前用户配不到）。"""
        from src.tasks.training import config_spec
        spec = {s.key: s for s in config_spec.ALL}
        self.assertIn("扭蛋清空精力阈值", spec)
        self.assertEqual(spec["扭蛋清空精力阈值"].default, 40)

    def test_fixture_uses_real_defaults(self):
        """测试夹具必须用**真实的 default_config**（和生产一样）。

        夹具只有 1 个键 → 缺键拿到 None → 一批测试挂掉。
        """
        from src.tasks.training import config_spec
        task = FakeTask([])
        self.assertEqual(task.config["允许进步行街"], True)   # 内部键：GUI 隐藏，代码照读
        self.assertNotIn("休息精力阈值", task.config)   # 已升为策略参数（params.json）
        self.assertEqual(task.config["扭蛋清空精力阈值"], 40)
        self.assertEqual(task.config["训练流-周末野餐缺口"], 70)
        self.assertEqual(task.config["训练流-周末划船缺口"], 30)
        self.assertEqual(task.config["最大局数"], 10)
        self.assertEqual(len(task.config), len(config_spec.ALL))

    def test_hidden_spec_is_default_but_not_rendered(self):
        """隐藏项只从 GUI 隐藏：默认值仍在、代码能读、config_type 标 hidden。"""
        from src.tasks.training import config_spec
        spec = {s.key: s for s in config_spec.ALL}
        self.assertTrue(spec["允许进步行街"].hidden)
        self.assertTrue(spec["比赛日处理"].hidden)
        self.assertTrue(spec["技能标签优先"].hidden)
        self.assertTrue(spec["点击无响应判定(秒)"].hidden)
        self.assertTrue(spec["操作间隔(秒)"].hidden)
        self.assertTrue(spec["单局最大操作数"].hidden)
        self.assertTrue(spec["队长下拉选择"].hidden)
        for key in ("技能-彩色", "技能-金色", "技能-白色"):
            self.assertTrue(spec[key].hidden)
        self.assertEqual(config_spec.build_default_config()["允许进步行街"], True)
        self.assertEqual(config_spec.build_config_type()["允许进步行街"],
                         {"hidden": True})
        self.assertTrue(config_spec.build_config_type()["比赛日处理"]["hidden"])
        self.assertEqual(config_spec.build_config_type()["技能标签优先"],
                         {"hidden": True})
        for key in ("技能-彩色", "技能-金色", "技能-白色"):
            self.assertEqual(config_spec.build_config_type()[key], {"hidden": True})

    def test_json_and_spec_agree(self):
        """configs/TrainingTask.json 的键集合与 spec 一致。

        不一致的话，`ok.util.config.Config.verify_config` 会把 json 里
        多出来的键**删掉**（用户改过的值就丢了）。
        """
        import json
        import os
        from src.tasks.training import config_spec

        path = os.path.join("configs", "TrainingTask.json")
        if not os.path.exists(path):
            self.skipTest("本机没有 configs/TrainingTask.json（configs/ 不进仓库）")
        spec = {s.key for s in config_spec.ALL}
        cfg = json.load(open(path, encoding="utf-8"))
        extra = set(cfg) - spec
        self.assertEqual(extra, set(),
                         "json 里多出来的键会被 verify_config 删掉：%s" % extra)
        self.assertIn("扭蛋清空精力阈值", cfg,
                      "json 里要有它（GUI 才能配上）")

    def test_legacy_stamina_keys_are_migrated(self):
        """配置键改名后旧值要能搬过来；键名不许再出现「体力」。

        2026-11-15 用户口径（纠正 2026-11-02 的旧结论）：**专注和精力是两个资源** ——
        专注只用来「开」训练（顶栏 150 上限，靠「+」页饮料补）；精力是每次训练扣的
        （训练条 130 上限，靠商品/扭蛋/事件/休息补）。所以专注相关的键叫「专注」，
        训练相关的叫「精力」，不再用一个词套两个数。
        """
        import json
        import os
        import tempfile
        from src.tasks.training import config_spec

        keys = {s.key for s in config_spec.ALL}
        self.assertEqual([k for k in keys if "体力" in k], [],
                         "配置键里不许再出现「体力」")
        # 专注是独立资源，这个键按资源命名（不是打错的「精力」）
        self.assertIn("自动恢复专注", keys)
        self.assertNotIn("恢复专注下限", keys)   # 2026-11-18 已删除，固定按开一局所需 30
        self.assertNotIn("自动恢复精力", keys)

        # 2026-11-14：「休息精力阈值」升为策略参数（params.json），不再是配置项，
        # 所以只剩「扭蛋清空精力阈值」需要改名；休息类的旧键由 verify_config 丢弃。
        self.assertNotIn("休息精力阈值", keys)

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"扭蛋清空体力阈值": 12, "小游戏流-允许进游戏厅": False,
                           "自动恢复精力": False, "恢复精力下限": 45},
                          f, ensure_ascii=False)
            self.assertTrue(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            # 再跑一次不该有任何改动（幂等）
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))

        self.assertEqual(saved["扭蛋清空精力阈值"], 12)
        self.assertNotIn("扭蛋清空体力阈值", saved)
        self.assertEqual(saved["小游戏流-允许进游戏厅"], False)
        # 2026-11-15：专注相关键改名，值必须搬过去
        self.assertEqual(saved["自动恢复专注"], False)
        # 2026-11-18：恢复专注下限已删除，旧键和旧值一起丢掉
        self.assertNotIn("恢复专注下限", saved)
        self.assertNotIn("自动恢复精力", saved)
        self.assertNotIn("恢复精力下限", saved)

    def test_style_config_matches_monitor_options(self):
        """2026-11-23：任务卡片和监控页对「未选择」同一口径。"""
        from src.tasks.training import config_spec
        from src.tasks.training.strategy import styles

        spec = next(s for s in config_spec.ALL if s.key == "指定流派")
        self.assertEqual(spec.default, styles.UNSET_STYLE)
        self.assertIn(styles.UNSET_STYLE, spec.options)
        self.assertEqual(list(spec.options)[1:], list(styles.STYLE_OPTIONS))

    def test_old_save_gets_style_from_captain(self):
        """2026-11-23：流派改成存储值；老存档没有该键时按「指定队长」补一次。"""
        import json
        import os
        import tempfile
        from src.tasks.training import config_spec

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"指定队长": "野上泷"}, f, ensure_ascii=False)
            self.assertTrue(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            # 再跑一次不该有任何改动（幂等）
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))

        self.assertEqual(saved["指定流派"], "扭蛋流")

    def test_legacy_shop_policy_is_migrated(self):
        """2026-11-08：旧的通用「购买策略」搬进「商店购买策略」，旧选项落到新顺序。"""
        import json
        import os
        import tempfile
        from src.tasks.training import config_spec

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"购买策略": "只买器材手册+"}, f, ensure_ascii=False)
            self.assertTrue(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            # 再跑一次不该有任何改动（幂等）
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))

        self.assertEqual(saved["商店购买策略"], "红包→彩→金→紫")
        self.assertNotIn("购买策略", saved)

    def test_legacy_match_mode_skip_is_mapped_to_auto(self):
        """「总是跳过」没有实现，旧存档值搬到「自动」，下拉也不再显示它。"""
        import json
        import os
        import tempfile
        from src.tasks.training import config_spec
        from src.tasks.ui import labels

        self.assertNotIn("总是跳过", labels.MATCH_DAY_OPTIONS)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"比赛日处理": "总是跳过"}, f, ensure_ascii=False)
            self.assertTrue(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            # 再跑一次不该有任何改动（幂等）
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))

        self.assertEqual(saved["比赛日处理"],
                         "自动（先跳过，跳不了就进比赛加速）")

    def test_legacy_clear_threshold_migrates_30_to_40(self):
        """2026-12-31：清空卡精力门槛 30 → 40，老存档里的旧默认 30 自动升。

        只有改 config_spec 默认值对老存档不生效（ok Config.verify_config 保留
        已保存的值），所以走 LEGACY_VALUES 迁移；用户自己调过的值不动。
        """
        import json
        import os
        import tempfile
        from src.tasks.training import config_spec

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"扭蛋清空精力阈值": 30}, f, ensure_ascii=False)
            self.assertTrue(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            # 再跑一次不该有任何改动（幂等）
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))
        self.assertEqual(saved["扭蛋清空精力阈值"], 40)

        # 用户自己改过的值（12）不迁
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"扭蛋清空精力阈值": 12}, f, ensure_ascii=False)
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
        self.assertEqual(saved["扭蛋清空精力阈值"], 12)

    def test_legacy_picnic_threshold_is_dropped(self):
        """2026-11-11 起「野餐阈值」是缺口（旧口径是绝对精力），旧值没有对应值，只删旧键。"""
        import json
        import os
        import tempfile
        from src.tasks.training import config_spec

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"周末野餐阈值": 60, "小游戏流-允许进游戏厅": False}, f, ensure_ascii=False)
            self.assertTrue(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            # 再跑一次不该有任何改动（幂等）
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))

        self.assertNotIn("周末野餐阈值", saved)
        # 不搬值：新键由 verify_config 填默认 70（60 是绝对精力，不是缺口）
        self.assertNotIn("训练流-周末野餐缺口", saved)
        self.assertEqual(saved["小游戏流-允许进游戏厅"], False)

    def test_legacy_arcade_switch_is_renamed(self):
        """2026-11-18：游戏厅两个开关加「小游戏流-」前缀，老存档的 false 不能丢。"""
        import json
        import os
        import tempfile
        from src.tasks.training import config_spec

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"允许进游戏厅": False, "游戏厅付费": False},
                          f, ensure_ascii=False)
            self.assertTrue(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            # 再跑一次不该有任何改动（幂等）
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))

        self.assertEqual(saved["小游戏流-允许进游戏厅"], False)
        self.assertEqual(saved["小游戏流-游戏厅付费（预留开关）"], False)
        self.assertNotIn("允许进游戏厅", saved)
        self.assertNotIn("游戏厅付费", saved)

    def test_legacy_multi_captain_queue_keys_are_dropped(self):
        """2026-12-12：多角色队列删除，老存档的两个键直接丢弃（不搬值）。"""
        import json
        import os
        import tempfile
        from src.tasks.training import config_spec

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "TrainingTask.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"多角色队列": True, "队长队列": "野上泷:7500"},
                          f, ensure_ascii=False)
            self.assertTrue(config_spec.migrate_saved_config("TrainingTask", folder))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertFalse(config_spec.migrate_saved_config("TrainingTask", folder))

        self.assertNotIn("多角色队列", saved)
        self.assertNotIn("队长队列", saved)


class PlaceModulesRules(unittest.TestCase):
    """地点模块：每个地点只管自己的判断（2026-11-01 架构第 3 步）。

    地点模块**只给判断，不点击**；互相之间不许知道对方
    （「今天该去哪」是地图模块的职责）。
    """

    def test_all_five_places_have_modules(self):
        """5 个地点 + 1 个决策模块（地图）都有独立模块。"""
        from src.tasks.training import places
        for name in ("StreetPlace", "RestaurantPlace", "ParkPlace",
                     "ArcadePlace", "ShopPlace", "MapPlace"):
            self.assertTrue(hasattr(places, name), name)

    def test_each_place_declares_its_own_name(self):
        """每个地点模块声明自己的地名（门禁靠它识别归属）。"""
        from src.tasks.training.places import (arcade, park, restaurant, shop,
                                              street)
        self.assertEqual(street.PLACE, "步行街")
        self.assertEqual(restaurant.PLACE, "餐厅")
        self.assertEqual(park.PLACE, "公园")
        self.assertEqual(arcade.PLACE, "游戏厅")
        self.assertEqual(shop.PLACE, "商店")

    def test_training_park_pick_by_gap(self):
        """训练流公园：缺口 ≥70 野餐；缺口 <70 划船（2026-11-11）。"""
        cases = (("60/130", "野餐"),     # 缺口 70
                 ("70/130", "划船"),     # 缺口 60
                 ("90/130", "划船"),     # 缺口 40
                 ("110/130", "划船"))    # 缺口 20
        for stamina, want in cases:
            task = self._park_task(stamina=stamina)
            self.assertEqual(
                task.park_order(task._texts, "训练流", day="日")[0], want, stamina)

    def test_park_order_by_style_and_day(self):
        """公园：训练流按缺口，其它流派用配置项。"""
        task = FakeTask([box(30, 20, "第1周", 120, 40), box(200, 20, "星期日", 130, 40),
                         box(380, 16, "20/130", 210, 53)])
        task._style = "训练流"
        task.weekend_state()
        order = task.park_order(task._texts, "训练流", day="日")
        self.assertEqual(order[0], "野餐")      # 精力 20 < 60 → 野餐补精力

        task2 = FakeTask([box(30, 20, "第1周", 120, 40), box(200, 20, "星期日", 130, 40),
                          box(380, 16, "120/130", 210, 53)])
        task2._style = "训练流"
        task2.weekend_state()
        order2 = task2.park_order(task2._texts, "训练流", day="日")
        self.assertEqual(order2[0], "划船")      # 精力够 → 划船（属性+）

        task3 = FakeTask([box(30, 20, "第1周", 120, 40), box(200, 20, "星期日", 130, 40)])
        task3._style = "扭蛋流"
        order3 = task3.park_order(task3._texts, "扭蛋流", day="日")
        self.assertEqual(order3[0], "野餐")      # 其它流派用配置项（默认野餐）

    # ---------- 公园：划船的队友比野餐多 2 个 → 优先划船（2026-11-08） ----------

    def _park(self, stamina=None, race=False, week=1, day="日"):
        """真实布局（docs/shots/2026-10-26-park.png）：散步 / 划船 / 野餐 横排。"""
        texts = [box(760, 80, "在公园干点什么好呢?", 460, 60),
                 box(430, 400, "散步", 120, 40),
                 box(790, 400, "划船", 120, 40),
                 box(1150, 400, "野餐", 120, 40),
                 box(30, 20, f"第{week}周", 120, 40),
                 box(200, 20, f"星期{day}", 130, 40)]
        if stamina:
            texts.append(box(380, 16, stamina, 210, 53))
        if race:
            # 「划船比赛！」浮层贴在划船图标上方（实拍 y 比选项文字高约 40px）
            texts.append(box(790, 360, "划船比赛！", 170, 36))
        return texts

    def _park_task(self, stamina="20/130", mates=None, style="训练流", race=False,
                   week=1, day="日"):
        """`mates` 按选项名给队友个数（测试帧是黑的，数脸数不出人 → 直接覆盖判据）。"""
        task = FakeTask(self._park(stamina, race, week, day))
        task._style = style
        task.weekend_state()
        counts = dict(mates or {})
        task.mate_face_count = lambda b, **k: counts.get(b.name.strip(), 0)
        return task

    def test_park_boat_with_two_more_teammates_wins_other_styles(self):
        """其它流派：划船 2 人 / 野餐 0 人（多两个）→ 划船。

        训练流 2026-11-11 起按缺口选，队友改判不再抢野餐（见下面
        `test_training_gap_beats_boat_mate`）。
        """
        task = self._park_task(mates={"划船": 2, "野餐": 0}, style="扭蛋流")
        self.assertEqual(task.park_order(task._texts, "扭蛋流", day="日")[0], "划船")

    def test_park_boat_with_three_more_teammates_wins_other_styles(self):
        """其它流派多三个也一样（口径是「多两个及以上」）。"""
        task = self._park_task(mates={"划船": 3, "野餐": 1}, style="扭蛋流")
        self.assertEqual(task.park_order(task._texts, "扭蛋流", day="日")[0], "划船")

    def test_training_gap_beats_boat_mate(self):
        """训练流缺口 110 ≥ 70 → 野餐；划船队友多 2 个也不改（缺口规则优先）。"""
        task = self._park_task(mates={"划船": 2, "野餐": 0})
        self.assertEqual(task.park_order(task._texts, "训练流", day="日")[0], "野餐")

    def test_training_gap_beats_boat_race_badge(self):
        """2026-11-15 实跑修正：标签是添头 → 训练流缺口 110 照样野餐。

        比赛只把推荐属性 +20/+10 换成 +40（多 10 点），换不回野餐那 40 点精力。
        """
        task = self._park_task(race=True)     # 20/130，缺口 110 → 野餐
        self.assertEqual(task.park_order(task._texts, "训练流", day="日")[0], "野餐")

    def test_boat_race_badge_prefers_boat_other_styles(self):
        """其它流派同样：标签优先于默认野餐和队友判断。"""
        task = self._park_task(mates={"划船": 0, "野餐": 0},
                               style="扭蛋流", race=True)
        self.assertEqual(task.park_order(task._texts, "扭蛋流", day="日")[0], "划船")

    def test_boat_race_label_elsewhere_does_not_trigger(self):
        """地图上的同一个标签不在划船选项上方 → 不触发（按缺口选野餐）。"""
        texts = self._park("20/130")
        texts.append(box(430, 200, "划船比赛！", 170, 36))   # 散步那一列上方
        task = FakeTask(texts)
        task._style = "训练流"
        task.weekend_state()
        self.assertEqual(task.park_order(texts, "训练流", day="日")[0], "野餐")

    def test_boat_race_label_merged_into_option_counts(self):
        """标签和选项被 OCR 读成一整块（框名本身带「划船比赛」）也算。

        用其它流派验：训练流按缺口走，标签不参与。
        """
        texts = self._park("20/130")
        texts = [t for t in texts if t.name.strip() != "划船"]
        texts.append(box(790, 400, "划船比赛！ 划船", 220, 60))
        task = FakeTask(texts)
        task._style = "扭蛋流"
        task.weekend_state()
        self.assertEqual(task.park_order(texts, "扭蛋流", day="日")[0], "划船")

    def test_final_week_park_prefers_boat(self):
        """第7周周六：没有训练日了，精力不再兑现 → 划船（属性+），不按缺口野餐。"""
        task = self._park_task(stamina="58/130", week=7, day="六")
        self.assertEqual(task.park_order(task._texts, "训练流", day="六")[0], "划船")

    def test_week6_park_still_picnic_on_big_gap(self):
        """第6周同样缺口仍按缺口野餐（最后一周规则不影响前面）。"""
        task = self._park_task(stamina="58/130", week=6, day="六")
        self.assertEqual(task.park_order(task._texts, "训练流", day="六")[0], "野餐")

    def test_park_boat_with_one_more_teammate_still_picnic(self):
        """训练流缺口 110 ≥70 → 野餐；划船只多 1 个也不改（缺口规则优先）。"""
        task = self._park_task(mates={"划船": 1, "野餐": 0})
        self.assertEqual(task.park_order(task._texts, "训练流", day="日")[0], "野餐")

    def test_park_boat_two_but_picnic_one_still_picnic(self):
        """训练流缺口 110 ≥70 → 野餐；2 人 vs 1 人也不改。"""
        task = self._park_task(mates={"划船": 2, "野餐": 1})
        self.assertEqual(task.park_order(task._texts, "训练流", day="日")[0], "野餐")

    def test_park_mate_rule_ignores_style(self):
        """队友口径和餐厅一样**不分流派**：其它流派配置项是野餐也照样划船。"""
        task = self._park_task(mates={"划船": 2, "野餐": 0}, style="扭蛋流")
        self.assertEqual(task.park_order(task._texts, "扭蛋流", day="日")[0], "划船")

    def test_training_gap_picnic_with_more_picnic_teammates(self):
        """训练流缺口 110 ≥ 70 → 野餐；野餐队友多也不改成划船。"""
        task = self._park_task(mates={"划船": 0, "野餐": 2})
        self.assertEqual(task.park_order(task._texts, "训练流", day="六")[0], "野餐")

    def test_park_counts_faces_on_real_frame(self):
        """真帧（docs/shots/park_boat_mates.png，1549x871，第1周周日 40/130）：

        划船头顶 3 个 chibi（数到 2~3 个）、野餐 0 个 —— 数脸判据要对。
        选择按其它流派的队友规则验证（训练流 2026-11-11 起改按缺口，
        缺口 90 ≥ 70 会直接野餐，不再由队友改判）。
        """
        path = os.path.join(ROOT, "docs", "shots", "park_boat_mates.png")
        if cv2 is None or not os.path.exists(path):
            self.skipTest("缺少样本 %s" % path)
        frame = cv2.imread(path)
        texts = [box(760, 80, "在公园干点什么好呢?", 460, 60),
                 box(395, 455, "散步", 100, 40),
                 box(740, 455, "划船", 100, 40),
                 box(1045, 455, "野餐", 100, 40),
                 box(30, 20, "第1周", 120, 40),
                 box(200, 20, "星期日", 130, 40),
                 box(380, 16, "40/130", 210, 53)]
        task = DryRunTask(frame, texts)
        task._style = "扭蛋流"
        task.weekend_state()
        boat, picnic = box(740, 455, "划船", 100, 40), box(1045, 455, "野餐", 100, 40)
        self.assertGreaterEqual(task.mate_face_count(boat), 2)
        self.assertEqual(task.mate_face_count(picnic), 0)
        self.assertEqual(task.park_order(texts, "扭蛋流", day="日")[0], "划船")

    def test_shop_page_key_is_shop_title(self):
        """2026-12-25：商店内页以「商店」为关键，辅助词不能单独当商店。

        商店页是盖在主界面上的遮罩，背景台词/拼接里可能带「出行」：
        有「上新时间」（内页独有）时不能被误杀；没有「上新时间」时只认短词「出行」。
        """
        from src.tasks.training.pages import classify_page
        base = [box(300, 140, "商店", 200, 80),
                box(1200, 860, "上新时间", 200, 30),
                box(520, 430, "剩余:2", 100, 30),
                box(60, 830, "能力详情", 150, 50),
                box(30, 20, "第1周", 120, 40),
                box(200, 20, "星期一", 130, 40),
                box(1100, 20, "20", 80, 40)]
        task = FakeTask(base)
        self.assertTrue(task.shop_page(base))
        self.assertEqual(classify_page(task, base)[0], "shop")
        # 背景台词带「出…行…」（长句）不能误杀
        bg = base + [box(200, 70, "请外出采购后再回来进行训练吧！", 600, 40)]
        self.assertTrue(task.shop_page(bg))
        self.assertEqual(classify_page(task, bg)[0], "shop")
        # 没有「商店」二字，辅助词再多也不算商店
        no_title = [t for t in base if t.name != "商店"]
        self.assertFalse(task.shop_page(no_title))
        # 周末首页：商店按钮 + 短词「出行」→ 不是商店（即使有辅助词）
        hub = [box(1440, 200, "商店", 80, 40),
               box(1300, 780, "出行", 120, 50),
               box(60, 830, "能力详情", 150, 50),
               box(30, 20, "第1周", 120, 40),
               box(200, 20, "星期一", 130, 40)]
        task2 = FakeTask(hub)
        self.assertFalse(task2.shop_page(hub))

    def test_winter_park_page_and_parallel_option_names(self):
        """2026-12-25 雪原：湖边步道=旧公园，三圆卡改名（后山鹿道/雾湖泛舟/雪见便当）。

        该页还有右上「商店」按钮和左下「能力详情」，不能被当成商店页，
        否则会走到商店关店 → 兜底坐标反点到「商店」按钮 → 死循环。
        """
        from src.tasks.training.pages import classify_page
        texts = [box(600, 140, "在湖边步道干点什么好呢?", 460, 50),
                 box(430, 520, "后山鹿道", 160, 50),
                 box(790, 520, "雾湖泛舟", 160, 50),
                 box(1150, 520, "雪见便当", 160, 50),
                 box(1379, 173, "商店", 79, 48),
                 box(30, 830, "能力详情", 150, 50),
                 box(30, 20, "第1周", 120, 40),
                 box(200, 20, "星期日", 130, 40),
                 box(380, 16, "34/130", 210, 53),
                 box(1050, 20, "20", 60, 40)]
        task = FakeTask(texts)
        task._style = "训练流"
        task.weekend_state()
        self.assertTrue(task.park_page(texts))
        self.assertFalse(task.shop_page(texts))
        page, _cands = classify_page(task, texts)
        self.assertEqual(page, "park")
        order = task.park_order(texts, "训练流", day="日")
        self.assertEqual(order[0], "雪见便当")   # 缺口 96 ≥ 70 → 野餐
        self.assertEqual(order[1], "雾湖泛舟")
        task.actions.clear()
        self.assertTrue(task.handle_park(texts))
        self.assertEqual(task.actions[0][1], "雪见便当")

    def test_winter_park_option_boxes_find_aliases(self):
        """冬季别名选项也能找到划船/野餐框（数队友用）。"""
        texts = [box(150, 20, "第1周", 120, 40), box(300, 20, "星期日", 130, 40),
                 box(430, 520, "后山鹿道", 160, 50),
                 box(790, 520, "雾湖泛舟", 160, 50),
                 box(1150, 520, "雪见便当", 160, 50)]
        task = FakeTask(texts)
        task._style = "扭蛋流"
        task.weekend_state()
        boat, picnic = task.park_option_boxes(texts)
        self.assertIsNotNone(boat)
        self.assertIsNotNone(picnic)
        self.assertEqual(boat.name.strip(), "雾湖泛舟")
        self.assertEqual(picnic.name.strip(), "雪见便当")
        self.assertEqual(task.park_order(texts, "扭蛋流", day="日")[0], "雪见便当")

    def test_winter_park_detail_go_button(self):
        """冬季公园详情「前往雾湖泛舟」也要被 handle_activity_go 认出来。"""
        from src.tasks.training.pages import classify_page
        texts = [box(760, 80, "雾湖泛舟", 300, 50),
                 box(1300, 700, "前往雾湖泛舟", 250, 60),
                 box(30, 20, "第1周", 120, 40)]
        task = FakeTask(texts)
        page, _cands = classify_page(task, texts)
        self.assertEqual(page, "park_detail")
        task.actions.clear()
        self.assertTrue(task.handle_activity_go(texts))
        self.assertEqual(task.actions[0][1], "前往雾湖泛舟")

    def test_option_mate_counts_three_faces_with_narrow_name_box(self):
        """名字框只有名字宽时，3 个队友头像也要数全（2026-12-03 餐厅实跑数成 2）。"""
        frame = np.zeros((823, 1463, 3), np.uint8)
        for cx in (466, 546, 632, 872):
            cv2.circle(frame, (cx, 244), 18, (190, 205, 232), -1)  # BGR 肤色
        gm = box(534, 425, "桌游GM", 80, 47)
        sv = box(829, 430, "当服务员", 128, 41)
        task = DryRunTask(frame, [])
        counts, how = task.option_mate_counts([gm, sv])
        self.assertEqual(counts, [3, 1])
        self.assertEqual(how, "数脸")


    def test_arcade_picks_free_card_first(self):
        """游戏厅：免费（0 元）的卡优先拿（钱读不到也能买）。"""
        from src.tasks.training.places.arcade import ArcadePlace
        cards = [
            {"attr": "投射", "hi": 100, "box": None, "auto": True, "price": 80,
             "quality": "金", "hue": 0, "sat": 0, "mate": False},
            {"attr": "弹跳", "hi": 70, "box": None, "auto": True, "price": 0,
             "quality": "紫", "hue": 0, "sat": 0, "mate": False},
        ]
        task = FakeTask([])
        pick, reason = task.pick_arcade_card(cards, money=None)
        self.assertEqual(pick["attr"], "弹跳")
        self.assertIn("免费", reason)

    def test_arcade_blue_is_never_bought(self):
        """游戏厅：品质优先 彩>金>紫（用户 2026-11-03）。

        2026-11-06 用户口径修订：**没有蓝** —— 蓝/白不是「最后兜底」，
        是根本不买。11-05 实跑 60 块买了蓝卡（金 100/紫 80 都买不起 →
        轮到蓝 60 成交），就是旧口径「蓝是最后兜底」的直接后果。
        现在只剩蓝卡 → 退出游戏厅，钱留着。
        """
        blue = {"attr": "投射", "hi": 100, "box": None, "auto": True, "price": 80,
                "quality": "蓝", "hue": 0, "sat": 0, "mate": False}
        gold = {"attr": "弹跳", "hi": 40, "box": None, "auto": True, "price": 80,
                "quality": "金", "hue": 0, "sat": 0, "mate": False}
        task = FakeTask([])
        pick, _ = task.pick_arcade_card([blue, gold], money=500)
        self.assertEqual(pick["attr"], "弹跳")             # 金卡奖励更低也先买金
        pick2, reason2 = task.pick_arcade_card([blue], money=500)
        self.assertIsNone(pick2)                           # 只剩蓝卡 → 不买
        self.assertIn("彩/金/紫", reason2)

    def test_arcade_quality_beats_two_teammates(self):
        """游戏厅：品质永远第一档（用户 2026-11-03）。

        紫卡挂 2 个队友、金卡没队友 → 买金卡。2026-10-29 的「有队友优先」
        是在**同品质**内部比的，不能把品质翻过去。
        """
        cards = [
            {"attr": "投射", "hi": 40, "box": None, "auto": True, "price": 80,
             "quality": "金", "hue": 0, "sat": 0, "mate": False},
            {"attr": "弹跳", "hi": 100, "box": None, "auto": True, "price": 80,
             "quality": "紫", "hue": 0, "sat": 0, "mate": True, "mates": 2},
        ]
        task = FakeTask([])
        pick, _ = task.pick_arcade_card(cards, money=500)
        self.assertEqual(pick["attr"], "投射")

    def test_arcade_more_teammates_wins(self):
        """游戏厅：同品质都带队友时，队友多的优先（用户 2026-11-03）。"""
        cards = [
            {"attr": "投射", "hi": 100, "box": None, "auto": True, "price": 80,
             "quality": "金", "hue": 0, "sat": 0, "mate": True, "mates": 1},
            {"attr": "弹跳", "hi": 70, "box": None, "auto": True, "price": 80,
             "quality": "金", "hue": 0, "sat": 0, "mate": True, "mates": 2},
        ]
        task = FakeTask([])
        pick, _ = task.pick_arcade_card(cards, money=500)
        self.assertEqual(pick["attr"], "弹跳")

    def test_arcade_prefers_teammate_card(self):
        """游戏厅：同品质时有队友的优先（2026-10-29 口径）。"""
        cards = [
            {"attr": "投射", "hi": 100, "box": None, "auto": True, "price": 80,
             "quality": "金", "hue": 0, "sat": 0, "mate": False},
            {"attr": "弹跳", "hi": 70, "box": None, "auto": True, "price": 60,
             "quality": "金", "hue": 0, "sat": 0, "mate": True},
        ]
        task = FakeTask([])
        pick, _ = task.pick_arcade_card(cards, money=500)
        self.assertEqual(pick["attr"], "弹跳")     # 队友优先（尽管奖励上限低）

    def test_shop_pick_by_policy(self):
        """2026-12-17：同品质内按新口径；「不买」策略总否决。

        流派白名单见新用例（`test_shop_decision`）；这里用训练专属教科书验证
        彩/金/紫策略与蓝卡不买。
        """
        items = [
            {"name": "投射教科书", "price": 100, "quality": "紫", "x": 100, "y": 100},
            {"name": "防守教科书", "price": 100, "quality": "金", "x": 100, "y": 200},
            {"name": "旧货", "price": 45, "quality": "蓝", "x": 100, "y": 300},
        ]
        task = FakeTask([])
        task._style = "训练流"
        pick, _ = task.pick_shop_item(items, 500, "红包→彩→金→紫")
        self.assertEqual(pick["name"], "防守教科书")      # 金 > 紫；蓝卡直接不买
        pick3, reason3 = task.pick_shop_item(items, 500, "不买")
        self.assertIsNone(pick3)
        self.assertIn("不买", reason3)

    def test_shop_milk_beats_crit(self):
        """2026-11-12 用户口径：牛奶排在品质之前 —— 金牛奶 > 彩属性。"""
        items = [
            {"name": "特训牛奶", "price": 50, "quality": "金", "x": 100, "y": 100},
            {"name": "投射秘籍++", "price": 130, "quality": "彩", "x": 100, "y": 200},
        ]
        task = FakeTask([])
        pick, _ = task.pick_shop_item(items, 500, "红包→彩→金→紫")
        self.assertEqual(pick["name"], "特训牛奶")

    def test_shop_stamina_beats_crit_attribute(self):
        """2026-11-12 用户口径：精力商品排在品质之前 —— 紫精力 > 彩属性。"""
        items = [
            {"name": "精力饮料++", "price": 70, "quality": "紫", "x": 100, "y": 100},
            {"name": "投射秘籍++", "price": 130, "quality": "彩", "x": 100, "y": 200},
        ]
        task = FakeTask([])
        pick, _ = task.pick_shop_item(items, 500, "红包→彩→金→紫")
        self.assertEqual(pick["name"], "精力饮料++")

    def test_shop_unknown_quality_known_name_still_buys(self):
        """2026-11-12 方案 A：品质读成「其他」，名字认得出就照类别买。

        实跑证据：同一件「器材指导教程+」一帧判「其他」、一帧判「金」
        （logs/run.log 00:51:41 vs 00:52:28，选中黄框污染了采样）。
        旧逻辑会把整件商品跳过，用户口径「没识别过的名字不要直接跳过」。
        """
        items = [{"name": "器材指导教程+", "price": 120,
                  "quality": "其他", "x": 100, "y": 100}]
        task = FakeTask([])
        pick, _ = task.pick_shop_item(items, 500, "红包→彩→金→紫")
        self.assertIsNotNone(pick)
        self.assertEqual(pick["name"], "器材指导教程+")

    def test_shop_unknown_quality_unregistered_name_still_buys(self):
        """2026-11-12：品质未知 + 名字完全没登记 → **照买**。

        「有没有登记」不能当购买前提：那等于要求把整个图鉴人工补一遍。
        取色失败只让它排序垫底（`SHOP_QUALITY_RANK` 给 9），不是不买的理由。
        """
        items = [{"name": "投射教科书", "price": 120,
                  "quality": "其他", "x": 100, "y": 100}]
        task = FakeTask([])
        task._style = "训练流"
        pick, _ = task.pick_shop_item(items, 500, "红包→彩→金→紫")
        self.assertIsNotNone(pick)
        self.assertEqual(pick["name"], "投射教科书")

    def test_shop_base_name_covers_variants(self):
        """2026-11-12 用户口径：只认**基础名**，+/++ 变体不用单独登记。

        老板的馈赠 / 大乐透 / 特训牛奶 / 精力饮料 / 酸奶 各一个基础名；
        六个属性 × 教科书 = 18 种 → 6 个基础名；
        器材指导书 / 器材指导教程 / 器材手册 = 9 种 → 3 个基础名。
        """
        task = FakeTask([])
        cases = {
            "老板的馈赠": "cash", "老板的馈赠+": "cash", "老板的馈赠++": "cash",
            "大乐透": "cash", "大乐透++": "cash",
            "特训牛奶++": "stamina_enhance",
            "精力饮料++": "stamina", "酸奶++": "stamina",
            "投射教科书++": "textbook", "意识教科书": "textbook",
            "器材指导书++": "equipment_boost",
            "器材指导教程+": "equipment_boost",
            "器材手册++": "equipment_boost",
            "奇妙防守秘籍+": "attribute",
            "全能饮料++": "attribute",
            "苦味饮料++": "stamina",
            "神之庇佑++": "training",
            "同心护符": "training",
        }
        for name, want in cases.items():
            self.assertEqual(task.shop_category(name), want, name)
            self.assertTrue(task.shop_known(name), name)
        self.assertEqual(task.shop_base_name("酸奶＋"), "酸奶")
        self.assertEqual(task.shop_base_name("  大乐透+  "), "大乐透")

    def test_shop_parse_detail_effect(self):
        """详情面板效果文本 → 类别（2026-11-12：不依赖图鉴点亮）。

        文案取自 `logs/captures/codex/codex_items.tsv` 的真实效果行。
        """
        task = FakeTask([])
        cases = {
            "精力+60，随机属性+10": "stamina",       # 酸奶
            "精力+100，随机属性+20": "stamina",      # 酸奶+
            "全部器材熟练度+10": "equipment_boost",  # 器材手册+
            "投射训练等级+1": "textbook",
            "训练消耗精力-40%": "stamina_enhance",  # 特训牛奶（精力增益）
            "随机获得20~200零用钱": "cash",
            "全属性+6": "attribute",
            "两个推荐属性+10": "attribute",
            "随机一个属性+20": "attribute",
            "精力+80，随机属性-10": "stamina",       # 苦味饮料
            "精力+60，或是什么都没发生": "stamina",   # 怪味饮料
            "2天内训练必定成功": "training",          # 神之庇佑
            "队友训练表现+5%": "training",            # 同心护符
            "3天内，训练精力消耗+10%，器材暴击训练收益+40%": "equipment_boost",
        }
        for text, want in cases.items():
            self.assertEqual(task.parse_shop_detail(text), want, text)

    def test_shop_parse_stamina_amount(self):
        """详情里的恢复量优先于登记表（溢出判断用真值）。"""
        task = FakeTask([])
        self.assertEqual(task.parse_shop_stamina("精力+60，随机属性+10"), 60)
        self.assertEqual(task.parse_shop_stamina("精力+100，随机属性+20"), 100)
        self.assertIsNone(task.parse_shop_stamina("全部器材熟练度+10"))

    def test_shop_detail_beats_name_table(self):
        """详情读到的类别优先于名字表 —— 新商品/OCR 错字都不怕。"""
        items = [{"name": "神秘道具", "price": 120, "quality": "金",
                  "x": 100, "y": 100, "detail_category": "stamina"}]
        task = FakeTask([])
        pick, _ = task.pick_shop_item(items, 500, "红包→彩→金→紫")
        self.assertEqual(pick["name"], "神秘道具")
        self.assertEqual(task.item_category(pick), "stamina")

    def test_shop_stamina_gate_blocks_overflow(self):
        """2026-11-12：满精力不买酸奶/精力饮料。

        实跑事故：130/130 买了酸奶+（+100）和精力饮料（未知量），一直溢出。
        根因是登记表把这两样写成 `("immediate", None)`，而旧 gate 对 None
        直接放行。现在酸奶系补实了恢复量；未知量只走缺口 >60 门槛（2027-01-01）。
        """
        task = FakeTask([])
        yogurt_plus = {"name": "酸奶+", "price": 130, "quality": "金"}
        self.assertIn("溢出", task.shop_stamina_gate(yogurt_plus, 130, 130))
        # 基础款精力饮料：图鉴实抓精力+20（2026-11-24），不溢出且缺口 >60 才买
        drink = {"name": "精力饮料", "price": 30, "quality": "蓝"}
        self.assertIn("溢出", task.shop_stamina_gate(drink, 115, 130))
        self.assertIn("缺口", task.shop_stamina_gate(drink, 110, 130))  # 缺口 20
        self.assertIsNone(task.shop_stamina_gate(drink, 69, 130))       # 缺口 61
        # 酸奶 +60：缺口 50 溢出；缺口 60 不溢出但 ≤60 拒；缺口 71 买
        # （2026-12-24 口径：缺口 >60 才买，不设当前精力 <60 门槛）
        yogurt = {"name": "酸奶", "price": 100, "quality": "紫"}
        self.assertIn("溢出", task.shop_stamina_gate(yogurt, 80, 130))
        self.assertIn("缺口", task.shop_stamina_gate(yogurt, 70, 130))
        self.assertIsNone(task.shop_stamina_gate(yogurt, 59, 130))

    def test_shop_skips_blue_when_only_blue(self):
        """2026-11-12 用户口径：默认不买蓝色 —— 店里只剩蓝/白就关店。"""
        items = [
            {"name": "全能饮料", "price": 60, "quality": "蓝", "x": 100, "y": 100},
        ]
        task = FakeTask([])
        task._style = "商店流"
        pick, reason = task.pick_shop_item(items, 500, "红包→彩→金→紫")
        self.assertIsNone(pick)
        self.assertIn("蓝/白", reason)

    def test_shop_free_item_first(self):
        """商店：0 元功能商品优先拿（钱读不到也能拿）。"""
        items = [
            {"name": "投射教科书", "price": 100, "quality": "金", "x": 100, "y": 100},
            {"name": "精力饮料", "price": 0, "quality": "蓝", "x": 100, "y": 200},
        ]
        task = FakeTask([])
        task._style = "训练流"
        pick, _ = task.pick_shop_item(items, None, "红包→彩→金→紫")
        self.assertEqual(pick["name"], "精力饮料")

    def test_shop_never_spends_all(self):
        """2026-11-05：**任何日子都不清空**（比赛日也不清空）。

        没有「把钱花光」分支：钱不够就停手，不会为了清空去买买不起的东西。
        """
        items = [
            {"name": "投射教科书", "price": 100, "quality": "金", "x": 100, "y": 100},
        ]
        task = FakeTask([])
        task._style = "训练流"
        pick, reason = task.pick_shop_item(items, 0, "红包→彩→金→紫")
        self.assertIsNone(pick)
        self.assertIn("没有买得起", reason)
        # 签名里不许再出现「把钱花光」的那个开关
        import inspect
        params = inspect.signature(task.pick_shop_item).parameters
        self.assertEqual(list(params)[:3], ["items", "money", "policy"])

    def test_shop_buys_crit_card_when_policy_enabled(self):
        """2026-11-06：策略白名单 = 彩/金/紫（训练专属教科书彩 > 金）。"""
        items = [
            {"name": "投射教科书", "price": 120, "quality": "彩", "x": 100, "y": 50},
            {"name": "防守教科书", "price": 100, "quality": "金", "x": 100, "y": 200},
        ]
        task = FakeTask([])
        task._style = "训练流"
        pick, _ = task.pick_shop_item(items, 500, "红包→彩→金→紫")
        self.assertEqual(pick["quality"], "彩")            # 彩 > 金

    def test_map_knows_all_places(self):
        """地图模块是**决策层** —— 它知道所有地点（地点模块不许知道别的）。"""
        from src.tasks.training.places.map import MapPlace
        self.assertTrue(hasattr(MapPlace, "today_places"))
        self.assertTrue(hasattr(MapPlace, "prefer_venue"))
        self.assertTrue(hasattr(MapPlace, "weekend_map_page"))

    def test_handlers_are_now_thin(self):
        """handler 只做「认页面 → 问模块 → 照它说的做」。

        判据：handler 里不该再有「买哪张卡」「选哪个选项」的判断逻辑，
        那些应该在 places/ 的模块里。
        """
        import os
        path = os.path.join("src", "tasks", "training", "handlers", "weekend.py")
        src = open(path, encoding="utf-8").read()
        # 这些判断逻辑应该已经搬进 places/
        for moved in ("def restaurant_order(", "def option_selectable(",
                      "def card_stamina_cost(", "def prefer_venue("):
            self.assertNotIn(moved, src, "%s 还在 handler 里" % moved)


class InteractionsRules(unittest.TestCase):
    """通用交互层：跨地点复用的动作，**零地点知识**。

    2026-11-01 收口时列的 5 个问题，这里逐条锁住。
    """

    def test_confirm_is_region_limited(self):
        """「确定」**不再全屏找** —— 正文里的「确定」不能被点。

        `labels.py` 记过两次同类事故：「点休息确认点到对话框标题」
        「找决定命中正文『…决定通过…』」。全屏找「确定」是同一类问题的
        新入口 —— 地点内页正文里出现「确定」两个字就会点到正文。
        """
        # 正文里有个「确定」，底部条里也有个「确定」→ 必须点底部的那个
        texts = [box(200, 300, "确定要不要休息？", 400, 50),   # 正文
                 box(860, 950, "确定", 200, 60)]              # 底部条
        task = FakeTask(texts)
        task.confirm_after_choice()
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "确定")
        # 点的是**底部条**那个（y 中心 980），不是正文那个（y 中心 325）
        self.assertEqual(task.actions[-1][3], 980)

    def test_confirm_not_found_does_not_click(self):
        """找不到「确定」就**不点**（原来会全屏乱找）。"""
        texts = [box(200, 300, "确定要不要休息？", 400, 50)]
        task = FakeTask(texts)
        self.assertFalse(task.confirm_after_choice())
        self.assertEqual(task.actions, [])

    def test_buy_counter_is_per_scene(self):
        """每个地点一份购买计数，互不干扰。

        2026-11-01 之前是共享的一对 `self._buy_key/_buy_tries`，
        商店和游戏厅各自手工把对方的状态清零 —— 漏一处就串。
        """
        task = FakeTask([])
        shop = task.buy_counter("商店")
        arcade = task.buy_counter("游戏厅")
        self.assertIsNot(shop, arcade)
        # 商店点不动 3 次
        for _ in range(2):
            self.assertFalse(task.buy_stalled("商店", 100, ("a", 60), counter=shop))
        self.assertTrue(task.buy_stalled("商店", 100, ("a", 60), counter=shop))
        # 游戏厅的计数**不受影响**
        self.assertFalse(task.buy_stalled("游戏厅", 100, ("b", 60), counter=arcade))

    def test_buy_counter_resets_after_reset(self):
        """清掉计数后重新计数。"""
        task = FakeTask([])
        counter = task.buy_counter("商店")
        for _ in range(2):
            task.buy_stalled("商店", 100, ("a", 60), counter=counter)
        task.reset_buy_counter(counter)
        self.assertFalse(task.buy_stalled("商店", 100, ("a", 60), counter=counter))

    def test_exit_with_coords_uses_given_coords(self):
        """退出兜底按**给定**坐标点（通用层不认识页面长什么样）。"""
        task = FakeTask([])
        task.exit_with_coords((0.5, 0.5))
        self.assertEqual(task.actions[-1][0], "click")
        self.assertEqual(task.actions[-1][1], int(task.width * 0.5))

    def test_find_go_button_takes_pattern_from_caller(self):
        """「前往XXX」的正则由**调用方**给（通用层不认识地点）。"""
        task = FakeTask([box(300, 600, "前往划船", 200, 50)])
        found = task.find_go_button(task._texts, r"^前往(划船|野餐|散步)")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "前往划船")
        # 换个正则就匹配不到（通用层自己不知道有哪些地点）
        self.assertIsNone(task.find_go_button(task._texts, r"^前往(当服务员)"))


class WeekendMapRules(unittest.TestCase):
    """周末地图：地点都去过要退回首页，且地图不能被当成剧情页连点 ▼。"""
    MAP = [box(814, 461, "游戏厅", 148, 57), box(1538, 606, "公园", 102, 51),
           box(258, 748, "餐厅", 104, 60), box(1010, 897, "步行街", 148, 58)]

    def _map(self, day, week=1):
        """地图页 + 顶栏日期（weekend_priority 现在按「星期+流派」排行程）。"""
        return list(self.MAP) + [box(30, 20, f"第{week}周", 120, 40),
                                 box(200, 20, day, 130, 40)]

    def _home_texts(self, day):
        return [box(30, 20, "第1周", 120, 40),
                box(200, 20, day, 130, 40),
                box(380, 16, "120/130", 210, 53),
                box(950, 560, "商店", 130, 50),
                box(1150, 700, "出行", 160, 70)]

    @staticmethod
    def styled(style, texts, probe=False, **kwargs):
        """流派现在只由队长决定：测试里直接写运行期变量（= 日历已解析）。

        默认跳过探卡池（`gacha_probe` 直接原样返回）：本类绝大多数用例测的是
        主计划/改道，探卡池由 `GachaProbeRules` 专门测（构造时传 `probe=True`）。
        不能靠 `gacha_tried` 跳过 —— 那会把步行街从主计划里一起过滤掉。
        """
        task = FakeTask(texts, **kwargs)
        task._style = style
        if not probe:
            task.gacha_probe = lambda steps, st=None: steps
        return task

    def test_sunday_never_enters_shop(self):
        """2026-10-29：周末首页不再进店，训练流/商店流也只点「出行」。"""
        for style in ("商店流", "训练流"):
            task = self.styled(style, self._home_texts("星期日"))
            for _ in range(task.GO_OUT_SETTLE_TICKS + 1):
                self.assertTrue(task.handle_go_out(task._texts))
                if task.actions:
                    break
            self.assertEqual(task.actions[-1][1], "出行", style)

    def test_saturday_does_not_enter_shop(self):
        """2026-10-29：周六所有人都不进商店 —— 其他流派去餐厅打工。"""
        for style in ("商店流", "训练流", "扭蛋流", "小游戏流"):
            task = self.styled(style, self._home_texts("星期六"))
            for _ in range(task.GO_OUT_SETTLE_TICKS + 1):
                self.assertTrue(task.handle_go_out(task._texts))
                if task.actions:
                    break
            self.assertEqual(task.actions[-1][1], "出行", style)

    def test_training_style_weekend_go_out_waits_before_click(self):
        """训练流周末首页先等两拍：防加训页按钮/横幅没画出来时误判 go_out。"""
        task = self.styled("训练流", self._home_texts("星期六"))
        for i in range(task.GO_OUT_SETTLE_TICKS):
            self.assertTrue(task.handle_go_out(task._texts))
            self.assertEqual(task.actions, [], f"第{i + 1}拍不该点")
        self.assertTrue(task.handle_go_out(task._texts))
        self.assertEqual(task.actions[-1][1], "出行")

    def test_sunday_non_shop_styles_go_out_directly(self):
        """周日只有训练流/商店流先逛店；扭蛋流、小游戏流直接出行。"""
        for style in ("扭蛋流", "小游戏流"):
            task = self.styled(style, self._home_texts("星期日"))
            self.assertTrue(task.handle_go_out(task._texts))
            self.assertEqual(task.actions[-1][1], "出行", style)

    def test_dialogue_line_is_not_the_go_out_button(self):
        """对话框台词「今天可以出行哦！要不…」不是「出行」按钮（2026-10-30 实跑）。"""
        texts = self._home_texts("星期五") + [
            box(945, 168, "今天可以出行哦！要不", 330, 40)]
        task = self.styled("扭蛋流", texts)
        self.assertTrue(task.handle_go_out(texts))
        self.assertEqual(task.actions[-1][1], "出行")
        # 只有台词、右侧按钮还没出来 → 这一拍什么都不点（等对话推进）
        only_line = [t for t in texts if t.name != "出行"]
        task2 = self.styled("扭蛋流", only_line)
        self.assertFalse(task2.handle_go_out(only_line))
        self.assertEqual(task2.actions, [])

    def test_final_week_saturday_works_without_boat_race(self):
        """第7周周六零花钱读不到 → 打工（不赌），钱留给周日商店买属性。"""
        texts = self._weekend_map("星期六", week=7)
        task = self.styled("训练流", texts)
        self.assertEqual(task.today_places(day="六", texts=texts), ["餐厅"])

    def test_final_week_saturday_probes_street_when_rich(self):
        """第7周周六零花钱 > 120 → 先去步行街刷最后一次彩卡，没买成再打工。"""
        texts = self._weekend_map("星期六", money=300, week=7)
        task = self.styled("训练流", texts)
        self.assertEqual(task.today_places(day="六", texts=texts),
                         ["步行街", "餐厅"])

    def test_final_week_saturday_works_when_poor(self):
        """零花钱只有 120（不够买彩卡）→ 直接打工，不去白跑一趟。"""
        texts = self._weekend_map("星期六", money=120, week=7)
        task = self.styled("训练流", texts)
        self.assertEqual(task.today_places(day="六", texts=texts), ["餐厅"])

    def test_final_week_saturday_stops_after_buying(self):
        """步行街买到卡了 → 今天不再去餐厅。"""
        texts = self._weekend_map("星期六", money=300, week=7)
        task = self.styled("训练流", texts)
        st = task.day_state()
        st.visited.add("步行街")
        st.gacha_spent = True
        self.assertEqual(task.today_places(day="六", texts=texts), [])

    def test_final_week_saturday_works_after_empty_street(self):
        """步行街没买成（卡都买不起/不要）→ 回餐厅打工。"""
        texts = self._weekend_map("星期六", money=300, week=7)
        task = self.styled("训练流", texts)
        st = task.day_state()
        st.visited.add("步行街")
        st.gacha_spent = False
        self.assertEqual(task.today_places(day="六", texts=texts), ["餐厅"])

    def test_final_week_saturday_works_even_with_boat_race(self):
        """第7周周六有「划船比赛！」也照样打工（2026-11-15 实跑：比赛不给钱）。

        比赛只比普通划船多 +10 属性；第7周精力不兑现，235 零用钱 →
        周日商店 +80~90 属性，明显更值。
        """
        texts = self._weekend_map("星期六", week=7) + [
            box(1250, 540, "划船比赛！", 260, 80)]
        task = self.styled("训练流", texts)
        self.assertEqual(task.today_places(day="六", texts=texts), ["餐厅"])

    def test_week6_saturday_big_gap_goes_park(self):
        """第6周周六、缺口大：直接公园，不再先餐厅。

        2026-12-04：缺口 ≥30 不打工（恢复量按缺口封顶）；
        急招仍会由 `event_detour` 插到公园前面。
        """
        texts = self._weekend_map("星期六", week=6) + [
            box(380, 16, "72/130", 210, 53),
            box(1250, 540, "划船比赛！", 260, 80)]
        task = self.styled("训练流", texts)
        self.assertEqual(task.today_places(day="六", texts=texts), ["公园"])

    def test_sunday_big_gap_goes_straight_to_park(self):
        """周日缺口大：直接公园，不看餐厅（花光精力下周就少一天训练）。"""
        texts = self._weekend_map("星期日", week=6) + [
            box(380, 16, "72/130", 210, 53)]
        task = self.styled("训练流", texts)
        self.assertEqual(task.today_places(day="日", texts=texts), ["公园"])

    def test_restaurant_split_cards_go_back_to_park(self):
        """训练流·周六·缺口大：两张卡 2/2 分散 → 返回空（退出餐厅回公园）。"""
        texts = [box(600, 120, "在餐厅干点什么好呢?", 420, 60),
                 box(400, 700, "桌游GM", 200, 60),
                 box(900, 700, "当服务员", 220, 60)]
        task = self.styled("训练流", texts)
        task.current_day = lambda texts=None: (3, "六")
        task.weekend_gap = lambda texts=None: 99
        task.card_mate_counts = lambda found: ([2, 2], "数脸")
        self.assertEqual(task.restaurant_order(texts, allow_fallback=True), ())

    def test_restaurant_single_card_three_mates_works(self):
        """同样条件下单卡 3 人 → 正常打工（不退出）。"""
        texts = [box(600, 120, "在餐厅干点什么好呢?", 420, 60),
                 box(400, 700, "桌游GM", 200, 60),
                 box(900, 700, "当服务员", 220, 60)]
        task = self.styled("训练流", texts)
        task.current_day = lambda texts=None: (3, "六")
        task.weekend_gap = lambda texts=None: 99
        task.card_mate_counts = lambda found: ([1, 3], "数脸")
        order = task.restaurant_order(texts, allow_fallback=True)
        self.assertIn("当服务员", order)

    def test_map_with_gacha_hint_is_not_gacha_page(self):
        """2026-10-31 实跑（野上泷额外周末 · 第3周星期五）：

        地图上步行街的奖励提示写的是「扭蛋增强」（平时是「零用钱+」），
        `STREET_TITLE` 里的「扭蛋」包含匹配把**地图**判成扭蛋页 →
        三张卡读不出来 → 点返回 → 回到训练日主界面，当天的出行白跑。
        用户反馈：「进了出行地图，然后就退回来了，又点了训练」。
        """
        texts = self._map("星期五") + [box(1150, 470, "扭蛋增强", 130, 40)]
        task = self.styled("扭蛋流", texts)
        # 地图不是扭蛋页，而且不能留下「步行街已去过」的错误记忆
        self.assertFalse(task.handle_street(texts))
        self.assertNotIn("步行街", task.weekend_state().visited or set())
        # 交给 handle_weekend：扭蛋流周五去步行街
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[-1][1], "步行街")

    # ---------- 「扭蛋增强！」标签必须**贴在步行街上**（2026-11-01） ----------

    # 实测真实地图帧（logs/events/1031-194957_handle_weekend.jpg，1549x871）：
    #   标签「扭蛋增强」box=(597,669,225,71)  cx=0.457 cy=0.809
    #   步行街          box=(810,722,126,50)  cx=0.564 cy=0.858
    #   → Δcx=0.106（标签在左边）、Δcy=0.049（标签在上方）
    # 10 张真实帧（1031-173714 / 1031-180755 / 1031-181353 / 1031-193340 /
    # 1031-194957 / 1031-195001 / 1031-234532 / 1101-122549 / 1101-150917 /
    # 1101-150921）几何一致，Δcx=0.105~0.107、Δcy=0.048~0.049。
    # 换算到 1920x1080 的测试版式：标签 (710,829,279,88)、步行街 (1004,894,157,62)。
    BOOST = box(710, 829, "扭蛋增强", 279, 88)
    STREET = box(1004, 894, "步行街", 157, 62)

    def _map_with_boost(self, boost_box=None, day="星期五"):
        """地图 + 贴对位置的「扭蛋增强」标签。"""
        texts = [box(30, 20, "第1周", 120, 40), box(200, 20, day, 130, 40),
                 box(380, 16, "120/130", 210, 53),
                 box(814, 461, "游戏厅", 148, 57), box(1538, 606, "公园", 102, 51),
                 box(258, 748, "餐厅", 104, 60), self.STREET]
        if boost_box is not None:
            texts.append(boost_box)
        return texts

    def test_boost_label_next_to_street_is_detected(self):
        """标签贴在步行街左上 → 认得出来。"""
        task = self.styled("扭蛋流", self._map_with_boost(self.BOOST))
        vb = task._venue_box(task._texts, "步行街")
        self.assertTrue(task.has_boost_label(task._texts, vb))

    def test_boost_label_elsewhere_is_ignored(self):
        """标签出现在**别处** → 不算数（原来只 match_text，全屏命中就误判）。

        位置取地图右上角（远离步行街），模拟队友台词/别的说明文字。
        """
        far = box(1400, 200, "扭蛋增强", 279, 88)
        task = self.styled("扭蛋流", self._map_with_boost(far))
        vb = task._venue_box(task._texts, "步行街")
        self.assertFalse(task.has_boost_label(task._texts, vb))

    def test_boost_label_on_right_of_street_is_ignored(self):
        """标签在步行街**右边** → 不算数（判据要求在左上方）。"""
        right = box(1200, 829, "扭蛋增强", 279, 88)
        task = self.styled("扭蛋流", self._map_with_boost(right))
        vb = task._venue_box(task._texts, "步行街")
        self.assertFalse(task.has_boost_label(task._texts, vb))

    def test_boost_label_wrong_text_is_ignored(self):
        """只有「扭蛋增强」/「扭蛋加强」算数；「零用钱+」不算。"""
        task = self.styled("扭蛋流", self._map_with_boost(
            box(710, 829, "零用钱+", 279, 88)))
        vb = task._venue_box(task._texts, "步行街")
        self.assertFalse(task.has_boost_label(task._texts, vb))

    def test_boost_label_does_not_affect_venue_choice(self):
        """2026-11-10 用户口径：标签不再参与「去不去」，只看零用钱门槛。

        「扭蛋增强！」仍然能被 `has_boost_label` 认出来（上面三条位置判据的
        测试保留），但它不改变地点决策 —— 钱不到门槛时贴了标签也照样去餐厅。
        """
        # 钱够：贴了标签 → 步行街
        texts = (self._map_with_boost(self.BOOST)
                 + [box(1000, 20, str(WEEKEND_WORK_MONEY_GATE), 120, 45)])
        task = self.styled("扭蛋流", texts)
        task.weekend_state()
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[-1][1], "步行街")
        # 钱不够：贴了标签也去餐厅（打折不豁免钱门槛）
        texts = (self._map_with_boost(self.BOOST)
                 + [box(1000, 20, str(WEEKEND_WORK_MONEY_GATE - 1), 120, 45)])
        task = self.styled("扭蛋流", texts)
        task.weekend_state()
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[-1][1], "餐厅")

    def test_sunday_place_by_style(self):
        """周日地点：训练流（缺口读不到）→餐厅、商店流→餐厅、扭蛋流→步行街、小游戏流→游戏厅。"""
        want = {"训练流": "餐厅", "商店流": "餐厅", "扭蛋流": "步行街",
                "小游戏流": "游戏厅"}
        for style, place in want.items():
            task = self.styled(style, self._map("星期日"))
            task.weekend_state()
            self.assertTrue(task.handle_weekend(task._texts), style)
            self.assertEqual(task.actions[-1][1], place, style)

    def test_sunday_spend_then_work(self):
        """周日扭蛋流/小游戏流：先花钱，再去餐厅打工（表里两条，无条件）。"""
        for style, place in (("扭蛋流", "步行街"), ("小游戏流", "游戏厅")):
            task = self.styled(style, self._map("星期日"))
            task.weekend_state()
            self.assertTrue(task.handle_weekend(task._texts), style)
            self.assertEqual(task.actions[-1][1], place, style)     # 先主地点
            task.actions.clear()
            task.day_state().visited = {place}                      # 走完了
            self.assertTrue(task.handle_weekend(task._texts), style)
            self.assertEqual(task.actions[-1][1], "餐厅", style)     # 接着打工

    def test_saturday_shop_style_goes_to_restaurant(self):
        """周六：商店流去餐厅打工（不进步行街/游戏厅）。

        扭蛋流 / 小游戏流各自有一条完整的「主地点 vs 餐厅」决策链
        （2026-11-08 用户表格，见下面 `test_minigame_*` / `test_gacha_*`）。
        """
        task = self.styled("商店流", self._map("星期六"))
        task.weekend_state()
        self.assertTrue(task.handle_weekend(task._texts))
        self.assertEqual(task.actions[-1][1], "餐厅")

    # ---------- 出行日：扭蛋流 / 小游戏流只看零用钱门槛（用户 2026-11-10） ----------
    #
    #   - 零用钱读不到     → 主地点
    #   - 零用钱 < 360     → 只去餐厅打工
    #   - 零用钱 ≥ 360     → 主地点
    #
    # 队友（地图气泡）和标签都**不参与**，星期也不参与：
    #   气泡看不到品质（带队友的可能是根本不买的蓝卡）、也看不到刷新后的批次
    #   （买一颗刷一批），对「去不去」没有预测力；标签不豁免钱门槛；
    #   训练日的额外出行日（二星野上泷第 9/16/30 天）走同一条逻辑。

    # 游戏厅名字 (814,461,148,57) 左边同一行的「打折」标签。
    ARCADE_DISCOUNT = box(650, 465, "打折", 70, 55)
    # 名字左边同一行的「打折」标签（venue_on_discount 判据：tcx < cx、Δcy ≤ 0.12h）
    STREET_DISCOUNT = box(900, 895, "打折", 70, 55)
    RESTAURANT_DISCOUNT = box(150, 750, "打折", 70, 55)
    # 2026-11-12 实拍：橙色「急招！」贴在餐厅名字左侧、同一水平带内。
    RESTAURANT_URGENT = box(120, 700, "急招！", 110, 60)

    # 星期二 = 训练日的额外出行日（二星野上泷），以前只测五/六/日。
    ALL_DAYS = ("星期五", "星期六", "星期日", "星期二")

    def test_money_unknown_goes_main_venue(self):
        """零用钱读不到 → 主地点（不拿打工赌今天的消费），星期不影响。"""
        want = {"扭蛋流": "步行街", "小游戏流": "游戏厅"}
        for style, place in want.items():
            for day in self.ALL_DAYS:
                texts = self._weekend_map(day)
                task = self.styled(style, texts)
                task.weekend_state()
                self.assertTrue(task.handle_weekend(texts), (style, day))
                self.assertEqual(task.actions[-1][1], place, (style, day))

    def test_low_money_goes_restaurant_any_day(self):
        """零用钱 < 360 → 只去餐厅打工；星期和标签都不豁免。"""
        for style in ("扭蛋流", "小游戏流"):
            for day in self.ALL_DAYS:
                for money in (0, WEEKEND_WORK_MONEY_GATE - 50,
                              WEEKEND_WORK_MONEY_GATE - 1):
                    texts = self._weekend_map(day, money)
                    task = self.styled(style, texts)
                    task.weekend_state()
                    self.assertTrue(task.handle_weekend(texts), (style, day, money))
                    self.assertEqual(task.actions[-1][1], "餐厅", (style, day, money))

    def test_money_at_gate_goes_main_venue_any_day(self):
        """零用钱 ≥ 360（含 360 整）→ 主地点；星期不影响。"""
        want = {"扭蛋流": "步行街", "小游戏流": "游戏厅"}
        for style, place in want.items():
            for day in self.ALL_DAYS:
                for money in (WEEKEND_WORK_MONEY_GATE,
                              WEEKEND_WORK_MONEY_GATE + 50, 501):
                    texts = self._weekend_map(day, money)
                    task = self.styled(style, texts)
                    task.weekend_state()
                    self.assertTrue(task.handle_weekend(texts), (style, day, money))
                    self.assertEqual(task.actions[-1][1], place,
                                     (style, day, money))

    def test_mates_do_not_affect_venue_choice(self):
        """队友气泡不参与地点选择（2026-11-10 用户口径）。

        此前是「只有一边有队友 → 去那边」「都没队友 → 周五/六去打工」。
        地图气泡看不到品质、也看不到刷新后的批次，所以删掉：
        钱够就去主地点、钱不够就打工，和哪边有队友无关。
        """
        for style, place in (("扭蛋流", "步行街"), ("小游戏流", "游戏厅")):
            for mate, money, want in (
                    ("主地点", WEEKEND_WORK_MONEY_GATE, place),
                    ("餐厅", WEEKEND_WORK_MONEY_GATE, place),
                    ("主地点", WEEKEND_WORK_MONEY_GATE - 1, "餐厅"),
                    ("餐厅", WEEKEND_WORK_MONEY_GATE - 1, "餐厅")):
                texts = self._weekend_map("星期六", money)
                task = self.styled(style, texts)
                target = place if mate == "主地点" else "餐厅"
                task.venue_has_mate = (
                    lambda name: lambda b: b.name == name)(target)
                task.weekend_state()
                self.assertTrue(task.handle_weekend(texts), (style, mate, money))
                self.assertEqual(task.actions[-1][1], want, (style, mate, money))

    def test_street_discount_lowers_gate_for_gacha_style(self):
        """2026-11-14 用户口径：步行街名字左侧有「打折！」→ 扭蛋流门槛降到 180。

        折后 180 = 原 360 的一半，覆盖同样的卡数；错过打折是实打实的损失。
        """
        for money, want in ((WEEKEND_DISCOUNT_MONEY_GATE, "步行街"),
                            (WEEKEND_DISCOUNT_MONEY_GATE - 1, "餐厅"),
                            (WEEKEND_WORK_MONEY_GATE - 1, "步行街")):
            texts = (self._weekend_map("星期六", money) + [self.STREET_DISCOUNT])
            task = self.styled("扭蛋流", texts)
            task.weekend_state()
            self.assertTrue(task.handle_weekend(texts), money)
            self.assertEqual(task.actions[-1][1], want, money)

    def test_other_discount_labels_do_not_lower_gate(self):
        """游戏厅/餐厅打折不改道；小游戏流也不因游戏厅打折降门槛。"""
        cases = (("扭蛋流", self.ARCADE_DISCOUNT),
                 ("扭蛋流", self.RESTAURANT_DISCOUNT),
                 ("小游戏流", self.ARCADE_DISCOUNT))
        for style, label in cases:
            texts = (self._weekend_map("星期六", WEEKEND_DISCOUNT_MONEY_GATE)
                     + [label])
            task = self.styled(style, texts)
            task.weekend_state()
            self.assertTrue(task.handle_weekend(texts), (style, label.name))
            self.assertEqual(task.actions[-1][1], "餐厅", (style, label.name))

    def test_discount_label_elsewhere_does_not_lower_gate(self):
        """「打折」没贴在步行街名字左侧（这里放右上角）→ 钱 180 也去餐厅。"""
        texts = (self._weekend_map("星期六", WEEKEND_DISCOUNT_MONEY_GATE)
                 + [box(1400, 200, "打折！", 70, 55)])
        task = self.styled("扭蛋流", texts)
        task.weekend_state()
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[-1][1], "餐厅")

    def test_urgent_beats_street_discount_when_money_enough(self):
        """钱够时急招优先：先餐厅赚双倍，步行街留在下一站。"""
        texts = (self._weekend_map("星期六", WEEKEND_WORK_MONEY_GATE)
                 + [self.STREET_DISCOUNT, self.RESTAURANT_URGENT])
        task = self.styled("扭蛋流", texts)
        st = task.weekend_state()
        self.assertEqual(
            task.weekend_plan("星期六", st, texts),
            [WeekendStep("餐厅", True), WeekendStep("步行街", False)])

    def test_discount_beats_urgent_when_money_below_gate(self):
        """钱在 180~359：基准是餐厅，打折改道胜出（急招插不了队）。"""
        texts = (self._weekend_map("星期六", WEEKEND_DISCOUNT_MONEY_GATE)
                 + [self.STREET_DISCOUNT, self.RESTAURANT_URGENT])
        task = self.styled("扭蛋流", texts)
        st = task.weekend_state()
        self.assertEqual(
            task.weekend_plan("星期六", st, texts),
            [WeekendStep("步行街", False), WeekendStep("餐厅", False)])

    def test_final_saturday_ignores_urgent(self):
        """第7周周六是最后一次出行：急招不插队，直接去步行街。"""
        texts = self._weekend_map("星期六", WEEKEND_WORK_MONEY_GATE)
        texts[-3] = box(30, 20, "第7周", 120, 40)
        texts.append(self.RESTAURANT_URGENT)
        task = self.styled("扭蛋流", texts)
        st = task.weekend_state()
        self.assertEqual(
            task.weekend_plan("星期六", st, texts),
            [WeekendStep("步行街", False), WeekendStep("餐厅", False)])

    def test_ensure_day_keeps_visited_without_date(self):
        """地点内页读不到顶栏时，`_ensure_day()` 不能把 visited 清空。"""
        task = self.styled("扭蛋流", [box(1000, 200, "请选择1个扭蛋", 300, 50)])
        task.day_state().visited.add("餐厅")
        self.assertIn("餐厅", task._ensure_day().visited)

    def test_day_state_style_follows_runtime(self):
        """快速接手：流派当天才识别出来，当天实例的 style 要跟着变。"""
        task = self.styled("训练流", [box(30, 20, "第1周", 120, 40),
                                      box(200, 20, "星期六", 130, 40)])
        self.assertEqual(task.day_state().style, "训练流")
        task._style = "扭蛋流"
        self.assertEqual(task.day_state().style, "扭蛋流")

    def test_urgent_restaurant_is_detour_for_main_venue_styles(self):
        """扭蛋/小游戏钱够时，急招是 detour；原主地点还在后面。"""
        for style, main in (("扭蛋流", "步行街"), ("小游戏流", "游戏厅")):
            texts = (self._weekend_map("星期日", WEEKEND_WORK_MONEY_GATE)
                     + [self.RESTAURANT_URGENT])
            task = self.styled(style, texts)
            st = task.weekend_state()
            plan = task.weekend_plan("星期日", st, texts)
            self.assertEqual(plan, [WeekendStep("餐厅", True),
                                    WeekendStep(main, False)], style)

            self.assertTrue(task.handle_weekend(texts), style)
            self.assertEqual(task.actions[-1][1], "餐厅", style)
            self.assertTrue(task.day_state().current_step.urgent, style)

            # 餐厅走完后，原主地点仍在计划里。
            task.actions.clear()
            task.day_state().visited = {"餐厅"}
            self.assertTrue(task.handle_weekend(texts), style)
            self.assertEqual(task.actions[-1][1], main, style)
            self.assertFalse(task.day_state().current_step.urgent, style)

    def test_urgent_restaurant_is_not_detour_when_planned(self):
        """商店流 / 扭蛋小游戏钱不够：主计划首选就是餐厅 → urgent=False。"""
        cases = [("商店流", None), ("扭蛋流", WEEKEND_WORK_MONEY_GATE - 1),
                 ("小游戏流", WEEKEND_WORK_MONEY_GATE - 1)]
        for style, money in cases:
            texts = self._weekend_map("星期日", money) + [self.RESTAURANT_URGENT]
            task = self.styled(style, texts)
            st = task.weekend_state()
            self.assertEqual(task.weekend_plan("星期日", st, texts),
                             [WeekendStep("餐厅", False)], style)
            self.assertTrue(task.handle_weekend(texts), style)
            self.assertFalse(task.day_state().current_step.urgent, style)

    def test_urgent_restaurant_training_gap(self):
        """训练流：缺口小本来去餐厅 → 主计划；缺口大只去公园 → 急招 detour。"""
        for stamina, want in (
                ("115/130", [WeekendStep("餐厅", False),
                             WeekendStep("公园", False)]),
                ("10/130", [WeekendStep("餐厅", True),
                            WeekendStep("公园", False)])):
            texts = (self._map("星期日")
                     + [box(380, 16, stamina, 210, 53),
                        self.RESTAURANT_URGENT])
            task = self.styled("训练流", texts)
            st = task.weekend_state()
            self.assertEqual(task.weekend_plan("星期日", st, texts), want,
                             stamina)
            self.assertTrue(task.handle_weekend(texts), stamina)
            self.assertEqual(task.actions[-1][1], "餐厅", stamina)
            self.assertEqual(task.day_state().current_step.urgent,
                             want[0].urgent, stamina)

    def test_urgent_detour_skipped_after_restaurant_visited(self):
        """餐厅今天已经去过 → 急招不再插队，继续原主地点。"""
        texts = (self._weekend_map("星期日", WEEKEND_WORK_MONEY_GATE)
                 + [self.RESTAURANT_URGENT])
        task = self.styled("扭蛋流", texts)
        st = task.weekend_state()
        st.visited = {"餐厅"}
        self.assertEqual(task.weekend_plan("星期日", st, texts),
                         [WeekendStep("步行街", False)])
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[-1][1], "步行街")

    def test_urgent_label_elsewhere_is_not_detour(self):
        """「急招！」必须在餐厅名字左侧；别处的同字不算数。"""
        texts = (self._weekend_map("星期日", WEEKEND_WORK_MONEY_GATE)
                 + [box(1400, 200, "急招！", 110, 60)])
        task = self.styled("扭蛋流", texts)
        st = task.weekend_state()
        self.assertEqual(task.weekend_plan("星期日", st, texts),
                         [WeekendStep("步行街", False),
                          WeekendStep("餐厅", False)])
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[-1][1], "步行街")

    def test_weekday_unknown_still_uses_main_venue(self):
        """读不到星期也不影响：候选固定是「主地点 + 餐厅」（不再查星期表）。"""
        texts = list(self.MAP)              # 没有顶栏日期、也没有零用钱
        for style, place in (("扭蛋流", "步行街"), ("小游戏流", "游戏厅")):
            task = self.styled(style, texts)
            task.weekend_state()
            self.assertTrue(task.handle_weekend(texts), style)
            self.assertEqual(task.actions[-1][1], place, style)

    def test_saturday_gacha_style_goes_street_then_restaurant(self):
        """周六扭蛋流：先进步行街；走完没消费才去餐厅打工（读不到钱 → 主地点）。"""
        task = self.styled("扭蛋流", self._map("星期六"))
        task.weekend_state()
        self.assertTrue(task.handle_weekend(task._texts))
        self.assertEqual(task.actions[-1][1], "步行街")
        task.actions.clear()
        task.day_state().visited = {"步行街"}          # 步行街走完，但没买东西
        self.assertTrue(task.handle_weekend(task._texts))
        self.assertEqual(task.actions[-1][1], "餐厅")

    def test_gacha_spent_skips_restaurant(self):
        """买到扭蛋（gacha_spent）→ 当天不再去餐厅打工。"""
        task = self.styled("扭蛋流", self._weekend_map("星期六", 1000))
        st = task.weekend_state()
        st.visited = {"步行街"}
        st.gacha_spent = True
        self.assertEqual(task.today_places("六", st), ["步行街"])

    def test_friday_row_is_explicit_for_shop_style(self):
        """周五（野上泷「额外周末」）与周六行程一致，四条流派都要守住。

        2026-11-03：以前表里只有 ("五","扭蛋流")，其它流派靠 `today_places`
        的「读不到星期 → 按周六兜底」隐式拿到周六那行 —— 改周六会顺手改掉周五，
        从表里也看不出周五到底去哪。现在周五各行与周六一致（行为不变）。
        2026-11-10：扭蛋流 / 小游戏流已不看表（固定主地点 + 餐厅）。
        2026-11-11：训练流也退出这张表（按缺口决策），表里只剩商店流按星期走。
        2026-11-17：行程已进 `strategy/styles.py`，与星期无关（额外出行日同一条）。
        """
        for style in ("训练流", "商店流", "扭蛋流", "小游戏流"):
            task = self.styled(style, self._map("星期五"))
            st = task.weekend_state()
            self.assertEqual(task.today_places("五", st),
                             task.today_places("六", st), style)
        self.assertEqual(list(style_spec("商店流").weekend_plan), ["餐厅"])

    def _arcade_switch_off(self, task):
        task.config["小游戏流-允许进游戏厅"] = False
        return task

    def test_training_gap_rule(self):
        """训练流缺口规则：缺口 ≥30 → 公园；<30 → 餐厅打工、公园兜底。

        2026-12-04：周六不再先餐厅「看一眼」。恢复量按缺口封顶：
        缺口 ≥30 时公园划船 +30 刚好不溢出，打工 −25 反而压低下周体力；
        缺口 <30 时体力 >100，打工 −25 仍富余。
        急招不受限：`event_detour` 会把餐厅插到公园前面。
        """
        cases = (
            ("100/130", ["公园"]),           # 缺口 30 → 公园
            ("60/130", ["公园"]),            # 缺口 70 → 公园（内部分野餐/划船）
            ("110/130", ["餐厅", "公园"]),   # 缺口 20 → 打工，公园兜底
        )
        for stamina, want in cases:
            task = self.styled("训练流",
                               self._map("星期六") + [box(380, 16, stamina, 210, 53)])
            st = task.weekend_state()
            self._arcade_switch_off(task)
            self.assertEqual(task.today_places("六", st, task._texts), want, stamina)

    def test_sunday_big_gap_skips_restaurant(self):
        """周日缺口 ≥30 → 直接公园（不看餐厅）。"""
        task = self.styled("训练流",
                           self._map("星期日") + [box(380, 16, "100/130", 210, 53)])
        st = task.weekend_state()
        self._arcade_switch_off(task)
        self.assertEqual(task.today_places("日", st, task._texts), ["公园"])

    def test_training_gap_unknown_stamina_goes_park(self):
        """读不到体力（精力/上限）→ 不赌消费，回退「餐厅 → 公园」。"""
        task = self.styled("训练流", self._map("星期六"))
        st = task.weekend_state()
        self._arcade_switch_off(task)
        self.assertEqual(task.today_places("六", st), ["餐厅", "公园"])

    def test_training_style_ignores_arcade_switch(self):
        """训练流候选里没有步行街/游戏厅：游戏厅开关关不关，结果一样。"""
        for switch in (True, False):
            task = self.styled("训练流",
                               self._map("星期六") + [box(380, 16, "110/130", 210, 53)])
            st = task.weekend_state()
            task.config["小游戏流-允许进游戏厅"] = switch
            for day in ("六", "日"):
                self.assertEqual(task.today_places(day, st, task._texts),
                                 ["餐厅", "公园"], (switch, day))

    def test_map_entry_marks_outing_used(self):
        """**进了地图**才记「今天的出行机会用掉了」（记账点在 handle_weekend）。"""
        for day in ("星期五", "星期六", "星期日"):
            task = self.styled("扭蛋流", self._map(day))
            task.weekend_state()
            self.assertFalse(task.weekend_state().outing_done, day)
            self.assertTrue(task.handle_weekend(task._texts), day)
            self.assertTrue(task.weekend_state().outing_done, day)

    def _weekend_map(self, day, money=None, week=1):
        """周末地图（扭蛋流 / 小游戏流共用）：可带顶栏零用钱（不传 = OCR 读不到）。"""
        texts = self._map(day, week)
        if money is not None:
            texts.append(box(1000, 20, str(money), 120, 45))
        return texts

    # ---------- 第3周周末：2026-12-04 起走普通训练流缺口规则 ----------
    #
    # 旧「海边守卫」（第3周周末把体力拉回 100）已删除。原因：
    #   · 第4周周三会在科目页判「训练后精力 <50 → 休息」
    #     （flow.stamina_gate_day），周四那一练已经由它自己保；
    #   · 旧的 100 只看周日结束，没算周一到周三的训练消耗；
    #   · 它会在周六体力 <55 时把餐厅（包括急招）一起删掉，白丢工资。
    # 现在第3周和普通周末同一套：
    #   缺口 ≥30 → 公园（不打工；急招仍由 event_detour 插队）
    #   缺口 <30 → 餐厅 → 公园（体力富余，打一工再公园兜底）
    # 公园内部仍按缺口：≥70 野餐，<70 划船。

    def _vacation_map(self, day, stamina=None, money=None):
        texts = [box(30, 20, "第3周", 120, 40),
                 box(200, 20, day, 130, 40),
                 box(814, 461, "游戏厅", 148, 57),
                 box(1538, 606, "公园", 102, 51),
                 box(258, 748, "餐厅", 104, 60),
                 box(1010, 897, "步行街", 148, 58)]
        if stamina is not None:
            texts.append(box(380, 16, "%d/130" % stamina, 210, 53))
        if money is not None:
            texts.append(box(1000, 20, str(money), 120, 45))
        return texts

    def _vacation_plan(self, style, day, stamina=None, money=None):
        texts = self._vacation_map(day, stamina, money)
        task = self.styled(style, texts)
        return task.weekend_plan(day, task.weekend_state(), texts)

    def test_training_third_week_gap_walks_park_only(self):
        """第3周缺口 ≥30：周六/周日都直接公园，不再先餐厅「看一眼」。"""
        self.assertEqual(
            self._vacation_plan("训练流", "星期六", 50),
            [WeekendStep("公园", False)])
        self.assertEqual(
            self._vacation_plan("训练流", "星期日", 50),
            [WeekendStep("公园", False)])

    def test_training_third_week_low_gap_works_then_park(self):
        """第3周缺口 <30（体力 >100）：餐厅打工，公园兜底。"""
        self.assertEqual(
            self._vacation_plan("训练流", "星期六", 110),
            [WeekendStep("餐厅", False), WeekendStep("公园", False)])

    def test_third_week_urgent_still_interjects(self):
        """第3周缺口 ≥30 + 餐厅急招：先插队打双倍工，再公园。

        旧守卫在周六 <55 时会把「餐厅」整支删掉，急招也跟着丢；
        删守卫后急招照常插队（`MAP_DETOURS`）。
        """
        texts = self._vacation_map("星期六", 50)
        texts.append(box(150, 745, "急招！", 90, 36))
        task = self.styled("训练流", texts)
        plan = task.weekend_plan("星期六", task.weekend_state(), texts)
        self.assertEqual(
            plan, [WeekendStep("餐厅", True), WeekendStep("公园", False)])

    def test_third_week_other_styles_follow_their_own_rule(self):
        """第3周不是训练流：不再被海边守卫改道，按各自规则走。"""
        self.assertEqual(
            self._vacation_plan("商店流", "星期六", 50),
            [WeekendStep("餐厅", False)])
        self.assertEqual(
            self._vacation_plan("扭蛋流", "星期六", 50, WEEKEND_WORK_MONEY_GATE),
            [WeekendStep("步行街", False), WeekendStep("餐厅", False)])

    def test_training_third_week_park_pick_by_gap(self):
        """第3周公园不再按目标 100，按训练流缺口：≥70 野餐，<70 划船。"""
        texts = self._vacation_map("星期六", 50)   # 缺口 80
        task = self.styled("训练流", texts)
        task.weekend_state()
        self.assertEqual(task.park_pick(texts, "训练流"), "野餐")
        texts = self._vacation_map("星期六", 90)   # 缺口 40
        task = self.styled("训练流", texts)
        task.weekend_state()
        self.assertEqual(task.park_pick(texts, "训练流"), "划船")

    def test_other_week_unchanged(self):
        """第1周周日体力 110（缺口 20）：训练流照旧餐厅 → 公园。"""
        texts = self._map("星期日") + [box(380, 16, "110/130", 210, 53)]
        task = self.styled("训练流", texts)
        plan = task.weekend_plan("星期日", task.weekend_state(), texts)
        self.assertEqual(plan, [WeekendStep("餐厅", False),
                                WeekendStep("公园", False)])


    # ---------- 第 7 周以后：看到「新品上市」提示才进店（用户 2026-11-05） ----------
    # 判据本体在 `daycycle.late_shop_step`（一天的入口 ③），调用点是 flow.run 主循环里、
    # `_handle_any` 之前 —— 所以这里直接测那个方法，不再另立 handler。
    # 旧口径（2026-11-03「每天都进店」）已作废：没有提示就一下都不点。

    # 训练日主界面实测「商店」框 (1724,216,76,38)（logs/debug/1026-112852_nochange3/ocr.txt），
    # 周末首页是 (1389,170,66,37)（logs/debug/1029-140118_stall5s/ocr.txt）—— 都在 shop_entry 里。
    SHOP_BTN = box(1724, 216, "商店", 76, 38)
    # 提示 = 橙色标签「新品上市」，挂在「商店」按钮**正上方**同一列
    # （用户 2026-11-05 实机截图：第 3 周 星期一 比赛日主界面，1552×871 里
    #   标签中心 ≈(0.920,0.156)、按钮中心 ≈(0.920,0.230)，Δcy ≈ 0.07 屏高/75px@1080）。
    SHOP_BADGE = box(1702, 142, "新品上市", 120, 36)

    def _late_hub(self, week, day="星期三", with_shop=True, badge=None, extra=(),
                  money=None, stamina="100/130"):
        texts = [box(30, 20, f"第{week}周", 120, 40), box(200, 20, day, 130, 40),
                 box(380, 16, stamina, 210, 53),
                 box(1450, 900, "训练", 120, 60), box(1600, 900, "休息", 120, 60)]
        if money is not None:
            texts.append(box(1100, 20, str(money), 80, 40))
        if with_shop:
            texts.append(self.SHOP_BTN)
        if badge is not None:
            texts.append(badge)
        return texts + list(extra)

    def test_late_shop_enters_when_fresh_badge(self):
        """第 7 周起：商店上方有「新品上市」→ 进店（先于训练/休息）。"""
        for week in (7, 8, 12):
            task = self.styled("扭蛋流",
                               self._late_hub(week, badge=self.SHOP_BADGE))
            self.assertTrue(task.late_shop_step(task._texts), week)
            self.assertEqual(task.actions[-1][1], "商店", week)

    def test_late_shop_tracks_temp_keeps_frozen_list(self):
        """2026-12-25：主界面温度记到 `_shop_temp`；寒冷不清跳过名单（过滤时忽略）。"""
        texts = self._late_hub(7, extra=[box(40, 300, "寒冷", 80, 30),
                                         box(30, 340, "-8℃", 70, 30)])
        task = self.styled("训练流", texts)
        task._shop_frozen_names = {"精力饮料"}
        task.late_shop_step(texts)
        self.assertEqual((task._shop_temp or {}).get("label"), "寒冷")
        self.assertEqual(task._shop_frozen_names, {"精力饮料"})

    def test_late_shop_skips_without_fresh_badge(self):
        """没有「新品上市」提示 → 一天都不进店（2026-11-05 取代「每天都进」）。"""
        for week in (7, 8, 12):
            task = self.styled("扭蛋流", self._late_hub(week))
            self.assertFalse(task.late_shop_step(task._texts), week)
            self.assertEqual(task.actions, [], week)

    def test_late_shop_badge_may_be_read_as_single_word(self):
        """OCR 只读出「新品」（或「上新」）也认。"""
        for name in ("新品", "上新"):
            task = self.styled("扭蛋流",
                               self._late_hub(7, badge=box(1724, 168, name, 60, 30)))
            self.assertTrue(task.late_shop_step(task._texts), name)
            self.assertEqual(task.actions[-1][1], "商店", name)

    def test_late_shop_badge_merged_into_button(self):
        """提示和按钮被 OCR 读成一整块（框名带「新品上市」）→ 也算有提示。"""
        merged = box(1702, 142, "新品上市 商店", 120, 110)
        task = self.styled("扭蛋流", self._late_hub(7, with_shop=False,
                                                    badge=merged))
        self.assertTrue(task.late_shop_step(task._texts))
        self.assertEqual(task.actions[-1][1], "新品上市 商店")

    def test_late_shop_covers_weekend_home(self):
        """周末首页（同时有「出行」）同样只在有上新提示时进店。"""
        home = self._home_texts("星期六")
        home[0] = box(30, 20, "第8周", 120, 40)
        task = self.styled("扭蛋流", home + [self.SHOP_BTN, self.SHOP_BADGE])
        self.assertTrue(task.late_shop_step(task._texts))
        self.assertEqual(task.actions[-1][1], "商店")

    def test_late_shop_enters_any_week(self):
        """2026-11-08 用户口径：只要有「新品上市」标签就进店，不分周数。"""
        for week in (1, 5, 6, 7, 12):
            task = self.styled("扭蛋流",
                               self._late_hub(week, badge=self.SHOP_BADGE))
            self.assertTrue(task.late_shop_step(task._texts), week)
            self.assertEqual(task.actions[-1][1], "商店", week)

    def test_late_shop_badge_must_sit_above_button(self):
        """提示必须挂在按钮**头上**：同一行的左边、太高、太远都不算。"""
        cases = [
            box(1580, 216, "新品上市", 120, 38),      # 同一行的左边（不是头上）
            box(1702, 40, "新品上市", 120, 40),       # 太高（贴顶栏）
            box(400, 170, "新品上市", 200, 40),       # 离太远（正文台词）
        ]
        for badge in cases:
            task = self.styled("扭蛋流", self._late_hub(7, badge=badge))
            self.assertFalse(task.late_shop_step(task._texts), badge.name)
            self.assertEqual(task.actions, [], badge.name)

    def test_fresh_badge_ignores_shop_page_timestamp(self):
        """商店**内页**底部的「上新时间」不是入口提示（`SHOP_FRESH_EXCLUDE`）。"""
        task = self.styled("扭蛋流", self._late_hub(
            7, badge=box(1724, 160, "上新时间", 76, 34)))
        self.assertFalse(task.late_shop_step(task._texts))
        badge, _ = task.shop_fresh_badge(task._texts, self.SHOP_BTN)
        self.assertIsNone(badge)

    def test_late_shop_once_per_day_but_retries_empty_click(self):
        """点空要重试（最多 SHOP_ENTRY_TRIES 次）；真进过店当天就不点了。"""
        task = self.styled("扭蛋流", self._late_hub(7, badge=self.SHOP_BADGE))
        self.assertTrue(task.late_shop_step(task._texts))
        self.assertTrue(task.late_shop_step(task._texts))     # 点空 → 允许再点一次
        task.actions.clear()
        self.assertFalse(task.late_shop_step(task._texts))    # 第 3 次停手
        self.assertEqual(task.actions, [])
        # handle_shop 确认看到商店页之后记的账
        task2 = self.styled("扭蛋流", self._late_hub(7, badge=self.SHOP_BADGE))
        task2._shop_day = (7, "三")
        self.assertFalse(task2.late_shop_step(task2._texts))

    def test_late_shop_ignores_store_word_in_dialogue(self):
        """台词里有「商店」但右上角没有入口 → 一下都不点。"""
        texts = self._late_hub(
            7, with_shop=False,
            extra=[box(600, 800, "那家商店早上六点会卖打折商品", 520, 40)])
        task = self.styled("扭蛋流", texts)
        self.assertFalse(task.late_shop_step(texts))
        self.assertEqual(task.actions, [])

    def test_late_shop_steps_aside_on_shop_page(self):
        """已经在商店内页 → 交给 handle_shop 买/关，别再点入口。"""
        texts = self._late_hub(7, badge=self.SHOP_BADGE,
                               extra=[box(200, 300, "能力详情", 150, 40),
                                      box(300, 300, "剩余", 100, 40)])
        task = self.styled("扭蛋流", texts)
        self.assertFalse(task.late_shop_step(texts))
        self.assertEqual(task.actions, [])

    # ---------- 待买清单：非上新日按当天状态进店（2026-12-20） ----------

    @staticmethod
    def _stock_item(name, price, quality="金"):
        return {"name": name, "price": price, "quality": quality,
                "stock": 1, "y": 300}

    def _late_page(self, week, day, kind="training", money=500,
                   stamina="100/130"):
        texts = self._late_hub(week, day=day, money=money, stamina=stamina)
        texts = [t for t in texts if t.name not in ("训练", "休息")]
        if kind == "training":
            texts += [box(1450, 900, "训练", 120, 60),
                      box(1600, 900, "休息", 120, 60)]
        elif kind == "match":
            texts += [box(1450, 900, "比赛", 120, 60),
                      box(1600, 900, "VS", 80, 60)]
        else:
            texts += [box(1450, 900, "出行", 120, 60)]
        return texts

    def test_wait_list_enters_without_badge_when_item_ready(self):
        """没有新品标签也能进店：清单里的精力饮料过了门槛且买得起。"""
        texts = self._late_page(6, "星期六", "training", money=500,
                                stamina="40/130")
        task = self.styled("训练流", texts)
        task._shop_stock = {"from": (6, "六"), "items": [
            self._stock_item("精力饮料++", 50, "紫")]}
        self.assertTrue(task.late_shop_step(task._texts))
        self.assertEqual(task.actions[-1][1], "商店")
        # 满精力会溢出 → 今天不可买，不进店
        texts = self._late_page(6, "星期六", "training", money=500,
                                stamina="130/130")
        task2 = self.styled("训练流", texts)
        task2._shop_stock = {"from": (6, "六"), "items": [
            self._stock_item("精力饮料++", 50, "紫")]}
        self.assertFalse(task2.late_shop_step(task2._texts))
        self.assertEqual(task2.actions, [])

    def test_wait_list_skips_frozen_item_until_temp_warm(self):
        """2026-12-26 实拍：待买清单里的防守秘籍++已冻结，严寒仍天天进店空手出来；
        低温按冻结名单过滤不进店，回暖（寒冷）忽略名单照常进店。"""
        texts = self._late_page(3, "星期三", "training", money=500,
                                stamina="40/130")
        task = self.styled("商店流", texts)
        task._shop_stock = {"from": (3, "三"), "items": [
            self._stock_item("精力饮料++", 50, "紫")]}
        task._shop_frozen_names = {"精力饮料++"}
        task._shop_temp = {"label": "严寒", "value": -27}
        self.assertFalse(task.late_shop_step(task._texts))
        self.assertEqual(task.actions, [])
        task._shop_temp = {"label": "寒冷", "value": -18}
        self.assertTrue(task.late_shop_step(task._texts))
        self.assertEqual(task.actions[-1][1], "商店")

    def test_wait_list_training_buff_skips_match_and_weekend(self):
        """比赛日 / 周末不买限时训练增益，训练日同件清单可进店。"""
        for kind, day, date in (("match", "星期一", "一"),
                                ("weekend", "星期日", "日")):
            texts = self._late_page(6, day, kind, money=500)
            task = self.styled("训练流", texts)
            task._shop_stock = {"from": (6, date), "items": [
                self._stock_item("特训牛奶+", 60)]}
            self.assertFalse(task.late_shop_step(task._texts), kind)
            self.assertEqual(task.actions, [], kind)
        texts = self._late_page(6, "星期六", "training", money=500)
        task = self.styled("训练流", texts)
        task._shop_stock = {"from": (6, "六"), "items": [
            self._stock_item("特训牛奶+", 60)]}
        self.assertTrue(task.late_shop_step(task._texts))
        self.assertEqual(task.actions[-1][1], "商店")

    def test_shop_day_kind_reads_buttons_not_weekday(self):
        """百目鬼周六「训练」在 extra_train；野上泷页有出行仍是训练日。"""
        # 百目鬼周六：main_action 被「出行」占了，训练在上一格 extra_train
        texts = self._late_page(6, "星期六", "weekend", money=500)
        texts.append(box(1450, 700, "训练", 120, 60))
        task = self.styled("训练流", texts)
        self.assertEqual(task.shop_day_kind(task._texts), "training")
        # 野上泷周五：训练/休息 + 出行，仍是训练日
        texts = self._late_page(6, "星期五", "training", money=500)
        texts.append(box(1450, 700, "出行", 120, 60))
        task = self.styled("训练流", texts)
        self.assertEqual(task.shop_day_kind(task._texts), "training")
        for kind in ("match", "weekend"):
            task = self.styled(
                "训练流", self._late_page(6, "星期六", kind, money=500))
            self.assertEqual(task.shop_day_kind(task._texts), kind)

    def test_last_week_saturday_goto_venue_without_money_check(self):
        """第7周周六是最后一次出行：不看零花钱，直接去步行街。"""
        def texts(week, money):
            t = self._map("星期六")
            t[-2] = box(30, 20, f"第{week}周", 120, 40)
            t.append(box(1000, 20, str(money), 120, 45))
            return t

        for money in (250, 0):
            task = self.styled("扭蛋流", texts(7, money))
            self.assertEqual(
                task.prefer_venue(task._texts, ["步行街", "餐厅"], day="六")[0],
                "步行街", money)
        task = self.styled("扭蛋流", texts(6, 250))
        self.assertEqual(
            task.prefer_venue(task._texts, ["步行街", "餐厅"], day="六"),
            ["餐厅"])

    def test_last_week_sunday_has_no_outing(self):
        """第7周周日不能再出行：所有流派都不规划地点。"""
        for style in ("训练流", "商店流", "扭蛋流", "小游戏流"):
            texts = self._map("星期日")
            texts[-2] = box(30, 20, "第7周", 120, 40)
            task = self.styled(style, texts)
            self.assertEqual(
                task.today_places(day="日", st=task.weekend_state(), texts=texts),
                [], style)

    def test_final_match_sunday_enters_without_badge(self):
        """第7周周日只能进商店：没有新品标签也进店，买完一天不再进。"""
        task = self.styled("扭蛋流", self._late_hub(7, day="星期日"))
        self.assertTrue(task.late_shop_step(task._texts))
        self.assertEqual(task.actions[-1][1], "商店")
        task._shop_day = (7, "日")
        task.actions.clear()
        self.assertFalse(task.late_shop_step(task._texts))

    def test_final_match_saturday_still_needs_badge(self):
        task = self.styled("扭蛋流", self._late_hub(7, day="星期六"))
        self.assertFalse(task.late_shop_step(task._texts))

    def test_final_week_sunday_does_not_go_out(self):
        task = self.styled("扭蛋流", self._late_hub(
            7, day="星期日", extra=[box(1150, 700, "出行", 160, 70)]))
        self.assertFalse(task.handle_go_out(task._texts))
        self.assertEqual(task.actions, [])

    def test_training_style_gap_unknown_falls_back_to_work(self):
        """缺口读不到时回退「餐厅 → 公园」：不再去步行街/游戏厅（2026-11-11）。"""
        for day in ("星期六", "星期日", "星期五"):
            task = self.styled("训练流", self._map(day))
            task.weekend_state()
            self.assertTrue(task.handle_weekend(task._texts), day)
            self.assertEqual(task.actions[-1][1], "餐厅", day)

    def test_training_gap_unknown_money_works(self):
        """训练流缺口 20、零用钱读不到 → 不赌消费，去餐厅打工（公园兜底）。"""
        texts = self._map("星期六") + [box(380, 16, "110/130", 210, 53)]
        task = self.styled("训练流", texts)
        st = task.weekend_state()
        self.assertEqual(task.today_places("六", st, texts), ["餐厅", "公园"])

    def test_training_gap_drives_weekend_action(self):
        """2026-11-11：训练流按缺口选动作；2026-12-04 起缺口 ≥30 直接公园。

        周六缺口大 → 公园（不打工）；周日缺口大 → 公园；缺口小 → 餐厅打工。
        """
        cases = (
            ("星期六", "70/130", None, "公园"),      # 缺口 60 → 公园
            ("星期六", "90/130", None, "公园"),      # 缺口 40 → 公园
            ("星期六", "110/130", "200", "餐厅"),    # 缺口 20：有钱也只打工
            ("星期六", "110/130", "80", "餐厅"),     # 缺口 20 → 打工
            ("星期日", "110/130", "200", "餐厅"),    # 缺口小，不分星期
            ("星期日", "70/130", None, "公园"),      # 周日缺口大 → 直接公园
        )
        for day, stamina, money, want in cases:
            texts = self._map(day) + [box(380, 16, stamina, 210, 53)]
            if money is not None:
                texts.append(box(1000, 20, money, 120, 45))
            task = self.styled("训练流", texts)
            task.weekend_state()
            self.assertTrue(task.handle_weekend(texts), (day, stamina))
            self.assertEqual(task.actions[-1][1], want, (day, stamina, money))

    def test_training_style_never_enters_shop_on_saturday(self):
        """训练流周六不逛商店（钱优先换步行街/游戏厅的黄道具）。"""
        task = self.styled("训练流", self._home_texts("星期六"))
        for _ in range(task.GO_OUT_SETTLE_TICKS + 1):
            task.handle_go_out(task._texts)
            if task.actions:
                break
        self.assertEqual(task.actions[-1][1], "出行")

    def test_all_places_visited_exits_map(self):
        task = FakeTask(list(self.MAP))
        task.weekend_state()                      # 先固定 date，避免 handle_weekend 清空 visited
        task.day_state().visited = {"餐厅", "公园"}   # 训练流的两个候选都走完
        self.assertTrue(task.handle_weekend(task._texts))
        self.assertEqual(task.actions[-1][0], "click")
        self.assertGreaterEqual(task.actions[-1][1], int(task.width * 0.9))   # 右上角返回

    def test_clicking_place_does_not_mark_visited(self):
        """地图上点一下不等于进去过：visited 必须等地点的内页确认（2026-10-26）。"""
        task = FakeTask(list(self.MAP))
        task.weekend_state()
        self.assertTrue(task.handle_weekend(task._texts))
        self.assertEqual(task.day_state().visited, set())

    def test_park_page_marks_visited(self):
        texts = [box(600, 100, "在公园干点什么好呢?", 600, 50),
                 box(700, 700, "划船", 100, 50),
                 box(900, 700, "野餐", 100, 50),
                 box(1100, 700, "散步", 100, 50)]
        task = FakeTask(texts)
        task.weekend_state()
        task.handle_park(texts)
        self.assertIn("公园", task.day_state().visited)

    def test_street_exit_clicks_give_up(self):
        """扭蛋页右上角 ↩ 点不动，退出必须点底部「放弃」（2026-10-26 实测）。"""
        texts = [box(700, 100, "请选择1个扭蛋", 300, 50),
                 box(400, 660, "放弃", 260, 60)]
        task = FakeTask(texts)
        task.leave_street()
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "放弃")

    def test_street_exit_without_give_up_clicks_back_arrow(self):
        """2026-10-27：第一次进店的扭蛋页底部只有「能力详情/确定」，没有「放弃」。

        旧兜底点 (0.346w, 0.896h) 落在两个按钮中间的空白，连续 9 拍点不动。
        没有文字退路时必须点右上角 ↩ (0.957w, 0.047h)。
        """
        texts = [box(700, 100, "请选择1个扭蛋", 300, 50),
                 box(640, 950, "确定", 120, 60),
                 box(30, 990, "能力详情", 150, 40)]
        task = FakeTask(texts)
        task.leave_street()
        self.assertEqual(task.actions[-1][0], "click")
        ax, ay = task.actions[-1][1], task.actions[-1][2]
        self.assertGreaterEqual(ax, int(task.width * 0.94))
        self.assertLessEqual(ay, int(task.height * 0.08))

    def test_map_dialogue_is_not_a_park_page(self):
        """2026-10-27：地图页对白「…要去野餐」「…公园的草坪是假的」含判据词。

        旧逻辑把地图页当成公园内页并 mark_visited，之后「都去过了 → 返回」
        死循环 9 拍、任务被判卡死。有「出行」按钮就必须不是公园内页。
        """
        texts = self.MAP + [
            box(400, 260, "小澪奈总是吵着要去野餐，我", 700, 40),
            box(400, 320, "告诉她公园的草坪是假的，她", 700, 40),
            box(1700, 930, "出行", 160, 60),
        ]
        task = FakeTask(texts)
        task.weekend_state()
        self.assertFalse(task.handle_park(texts))
        self.assertEqual(task.day_state().visited, set())

    def test_place_click_ignores_dialogue_text(self):
        """地图上点地点必须点地点名那一整框，不能点含「公园」的对白长句。"""
        texts = self.MAP + [box(400, 260, "告诉她公园的草坪是假的，她", 700, 40)]
        task = FakeTask(texts)
        task.weekend_state()
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertNotIn("告诉她", task.actions[-1][1])
        self.assertIn(task.actions[-1][1], ("公园", "步行街", "游戏厅", "餐厅"))

    def test_weekend_home_is_not_map(self):
        """2026-10-27 实机：首页台词含「公园」+ 商店按钮 + 出行按钮。

        旧判据把首页当地图，台词被点、公园被误记已去，todo 空 → 点右上角。
        首页独有「出行」，地图上没有 → 有出行就不是地图。
        """
        texts = [box(1700, 930, "出行", 160, 60),
                 box(1700, 300, "商店", 60, 30),
                 box(400, 260, "告诉她公园的草坪是假的，她", 700, 40)]
        task = FakeTask(texts)
        task.weekend_state()
        task.day_state().visited = {"公园"}
        self.assertFalse(task.handle_weekend(texts))
        self.assertEqual(task.actions, [])

    def test_map_is_not_treated_as_dialog(self):
        task = FakeTask(list(self.MAP))
        self.assertFalse(task.handle_story_arrow(task._texts))
        self.assertEqual(task.actions, [])


class GachaProbeRules(unittest.TestCase):
    """所有流派的出行日：第一步先去步行街找「笔记继承/球员位置」（2026-11-15）。

    卡池进店才知道（三张随机），所以只能靠「先看一眼」实现「不管什么流派
    都买得到」；看一眼没买到就退出，不耗一天，继续走原计划。
    """

    def _map(self, day, week=1, money=None, stamina=None):
        texts = [box(30, 20, f"第{week}周", 120, 40),
                 box(200, 20, day, 130, 40),
                 box(814, 461, "游戏厅", 148, 57),
                 box(1538, 606, "公园", 102, 51),
                 box(258, 748, "餐厅", 104, 60),
                 box(1010, 897, "步行街", 148, 58)]
        if money is not None:
            texts.append(box(1000, 20, str(money), 120, 45))
        if stamina is not None:
            texts.append(box(380, 16, "%d/130" % stamina, 210, 53))
        return texts

    @staticmethod
    def _task(style, texts):
        return WeekendMapRules.styled(style, texts, probe=True)

    def test_training_style_probes_street_first(self):
        texts = self._map("星期六", stamina=110)
        task = self._task("训练流", texts)
        plan = task.weekend_plan("星期六", task.weekend_state(), texts)
        self.assertEqual(plan[0], WeekendStep("步行街", False, True))
        self.assertIn(WeekendStep("公园", False), plan)

    def test_shop_style_probes_street_first(self):
        texts = self._map("星期日")
        task = self._task("商店流", texts)
        plan = task.weekend_plan("星期日", task.weekend_state(), texts)
        self.assertEqual(plan[0], WeekendStep("步行街", False, True))
        self.assertEqual(plan[1], WeekendStep("餐厅", False))

    def test_minigame_style_probes_then_arcade(self):
        texts = self._map("星期六", money=WEEKEND_WORK_MONEY_GATE)
        task = self._task("小游戏流", texts)
        plan = task.weekend_plan("星期六", task.weekend_state(), texts)
        self.assertEqual(plan[0], WeekendStep("步行街", False, True))
        self.assertEqual(plan[1], WeekendStep("游戏厅", False))

    def test_gacha_style_with_money_does_not_duplicate(self):
        """扭蛋流钱够：主计划本来就是步行街，不再插探卡池（进店正常买）。"""
        texts = self._map("星期六", money=WEEKEND_WORK_MONEY_GATE)
        task = self._task("扭蛋流", texts)
        plan = task.weekend_plan("星期六", task.weekend_state(), texts)
        self.assertEqual(plan[0], WeekendStep("步行街", False))
        self.assertFalse(plan[0].probe)

    def test_gacha_style_low_money_probes_then_works(self):
        """扭蛋流钱不够 360：先探卡池（只买这两张），没有就去餐厅。"""
        texts = self._map("星期六", money=WEEKEND_DISCOUNT_MONEY_GATE)
        task = self._task("扭蛋流", texts)
        plan = task.weekend_plan("星期六", task.weekend_state(), texts)
        self.assertEqual(plan[0], WeekendStep("步行街", False, True))
        self.assertEqual(plan[1], WeekendStep("餐厅", False))

    def test_probe_once_per_day(self):
        texts = self._map("星期六", stamina=110)
        task = self._task("训练流", texts)
        st = task.weekend_state()
        st.gacha_tried.add("步行街")
        plan = task.weekend_plan("星期六", st, texts)
        self.assertNotIn("步行街", [s.place for s in plan])

    def test_rest_outing_skips_gacha_probe(self):
        """加训页低精力/休息改点出行：本次出行不探卡池，直接走休息计划。"""
        texts = self._map("星期六", stamina=110)
        task = self._task("训练流", texts)
        st = task.weekend_state()
        st.rest_outing = True
        plan = task.weekend_plan("星期六", st, texts)
        self.assertNotIn("步行街", [s.place for s in plan])
        self.assertEqual(plan[0], WeekendStep("餐厅", False))

    def test_final_week_sunday_never_probes(self):
        """第7周周日不能出行：计划为空，不插探卡池。"""
        texts = self._map("星期日", week=7)
        task = self._task("训练流", texts)
        plan = task.weekend_plan("星期日", task.weekend_state(), texts)
        self.assertEqual(plan, [])

    def test_third_week_still_probes_street_first(self):
        """第3周也是出行日：第一步照探卡池（2026-11-15 口径，不看体力）。"""
        texts = self._map("星期日", week=3, stamina=90)
        task = self._task("商店流", texts)
        plan = task.weekend_plan("星期日", task.weekend_state(), texts)
        self.assertEqual(plan[0], WeekendStep("步行街", False, True))
        self.assertIn(WeekendStep("餐厅", False), plan)

    def test_third_week_gacha_style_keeps_planned_street(self):
        """第3周扭蛋流：原计划去步行街就正常买卡，不再被守卫插进公园。

        2026-12-04 删海边守卫后，第3周和其它周走同一条流派计划。
        """
        texts = self._map("星期日", week=3, money=755, stamina=57)
        task = self._task("扭蛋流", texts)
        plan = task.weekend_plan("星期日", task.weekend_state(), texts)
        self.assertEqual(plan, [WeekendStep("步行街", False),
                                WeekendStep("餐厅", False)])

    def test_probe_stops_when_both_top_cards_got(self):
        """两张目标卡都到手后不再探卡池（2026-11-17）。"""
        texts = self._map("星期六", stamina=110)
        task = self._task("训练流", texts)
        task.top_gacha_got().update(("笔记继承", "球员位置"))
        plan = task.weekend_plan("星期六", task.weekend_state(), texts)
        self.assertNotIn("步行街", [s.place for s in plan])

    def test_probe_stops_after_note_when_player_position_off(self):
        """2026-12-14：关闭球员位置后，笔记继承到手就不再探卡池。"""
        texts = self._map("星期六", stamina=110)
        task = self._task("训练流", texts)
        task.config["扭蛋购买球员位置"] = False
        task.top_gacha_got().add("笔记继承")
        plan = task.weekend_plan("星期六", task.weekend_state(), texts)
        self.assertNotIn("步行街", [s.place for s in plan])

    def test_probe_continues_for_player_position_when_open(self):
        """开关打开时只拿到笔记继承仍要探（对照）。"""
        texts = self._map("星期六", stamina=110)
        task = self._task("训练流", texts)
        task.top_gacha_got().add("笔记继承")
        plan = task.weekend_plan("星期六", task.weekend_state(), texts)
        self.assertEqual(plan[0], WeekendStep("步行街", False, True))

    def test_handle_weekend_clicks_street_with_probe_step(self):
        texts = self._map("星期六", stamina=110)
        task = self._task("训练流", texts)
        self.assertTrue(task.handle_weekend(texts))
        self.assertEqual(task.actions[-1][1], "步行街")
        self.assertTrue(task.day_state().current_step.probe)


class GachaTopCardRules(unittest.TestCase):
    """「笔记继承 / 球员位置」彩色版：全局第一优先（用户 2026-11-15）。"""

    @staticmethod
    def _card(name, quality="彩", price=120, effect="", mate=False, enhanced=False):
        return {"name": name, "quality": quality, "price": price, "mate": mate,
                "enhanced": enhanced, "clear": False, "effect": effect,
                "recover": 0, "recover_immediate": 0, "full_recover": False,
                "x": 0, "y": 0}

    def test_probe_mode_only_buys_top_cards(self):
        task = FakeTask([])
        cards = [self._card("笔记继承", effect="继承一个学习笔记"),
                 self._card("运控增加+++"),
                 self._card("运控增加++", quality="金", price=100)]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=500, week=6,
            allow_others=False)
        self.assertEqual(best["name"], "笔记继承")

    def test_probe_buy_any_card_switches_to_normal(self):
        """探卡池买到任何一张卡（如零用钱卡）后，当天转正常模式继续买。

        2026-12-03 实跑第2周星期六：探卡池买了「额外零用钱+」后仍只认目标卡，
        金卡「训练增强++」被拒直接退出；可这一天已经耗掉了（点放弃同样过一天）。
        """
        cards = [("额外零用钱+", "获得零用钱+100"),
                 ("器材暴击", "训练暴击率+"),
                 ("防守增加", "主力防守+20")]
        texts = gacha_texts(cards, money="332")
        texts.append(box(30, 20, "第2周", 120, 40))
        task = FakeTask(texts, qualities=["紫", "蓝", "蓝"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        self.assertFalse(task.day_state().current_step.probe)

    def test_handle_street_probe_money_gate_switches_to_normal_for_gacha(self):
        """2026-12-14 用户口径：扭蛋流探卡池钱 ≥ 360 → 转正常购买流程。

        探卡池本来是给扭蛋流钱不够时进街用的；进店读到够钱还按「只买目标卡」
        处理会空手退出，而当天已记 `gacha_tried`，就买不到卡了。
        """
        texts = gacha_texts([
            ("运控增加+++", "主力运控+72"),
            ("防守增加", "主力防守+20"),
            ("投射增加", "主力投射+20"),
        ], stamina="100/130", money="400", price="120")
        task = FakeTask(texts, qualities=["彩", "蓝", "蓝"])
        task._style = "扭蛋流"
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertIn("转正常购买", log)
        self.assertIn("选「运控增加+++」", log)
        self.assertFalse(task.day_state().current_step.probe)

    def test_handle_street_probe_money_gate_ignored_for_other_styles(self):
        """其它流派钱 ≥ 360 也不转正常：不拿一张普通卡换掉一整天。"""
        texts = gacha_texts([
            ("运控增加+++", "主力运控+72"),
            ("防守增加", "主力防守+20"),
            ("投射增加", "主力投射+20"),
        ], stamina="100/130", money="400", price="120")
        task = FakeTask(texts, qualities=["彩", "蓝", "蓝"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertNotIn("转正常购买", log)
        self.assertNotIn("选「运控增加+++」", log)
        self.assertIn("探卡池", log)

    def test_probe_buys_own_style_card(self):
        """探卡池也买本流派独占卡（训练流 → 器材暴击，金色也买）。"""
        texts = gacha_texts([
            ("器材暴击++", "接下来的训练中，器材的暴击加成提高20%"),
            ("运控增加+++", "主力运控+72"),
            ("防守增加", "主力防守+20"),
        ], stamina="100/130", money="400", price="100")
        task = FakeTask(texts, qualities=["金", "彩", "蓝"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertIn("选「器材暴击++」", log)

    def test_probe_skips_other_style_card(self):
        """探卡池不买别的流派专属卡（训练流看小游戏强化）。"""
        texts = gacha_texts([
            ("小游戏强化+", "本局训练中，所有小游戏都可以额外获得30点体能"),
            ("运控增加+++", "主力运控+72"),
            ("防守增加", "主力防守+20"),
        ], stamina="100/130", money="400", price="100")
        task = FakeTask(texts, qualities=["金", "彩", "蓝"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertNotIn("选「小游戏强化+」", log)

    def test_probe_buys_minigame_style_card_for_minigame_style(self):
        """小游戏流探卡池买小游戏强化：专属卡按当前流派判。"""
        texts = gacha_texts([
            ("小游戏强化+", "本局训练中，所有小游戏都可以额外获得30点体能"),
            ("运控增加+++", "主力运控+72"),
            ("防守增加", "主力防守+20"),
        ], stamina="100/130", money="400", price="100")
        task = FakeTask(texts, qualities=["金", "彩", "蓝"])
        task._style = "小游戏流"
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertIn("选「小游戏强化+」", log)

    def test_probe_style_card_keeps_120(self):
        """独占卡也守 120 储备：199 买 80 只剩 119 → 不买。"""
        texts = gacha_texts([
            ("器材暴击++", "接下来的训练中，器材的暴击加成提高20%"),
            ("运控增加+++", "主力运控+72"),
            ("防守增加", "主力防守+20"),
        ], stamina="100/130", money="199", price="80")
        task = FakeTask(texts, qualities=["金", "彩", "蓝"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertNotIn("选「器材暴击++」", log)
        self.assertIn("要留 120", log)

    def test_handle_street_probe_money_card_needs_120(self):
        """2026-12-14：探卡池买零用钱卡也要留 120，钱不够就不买。"""
        texts = gacha_texts([
            ("额外零用钱+", "获得零用钱+100"),
            ("器材暴击", "训练暴击率+"),
            ("防守增加", "主力防守+20"),
        ], money="150", price="60")
        texts.append(box(30, 20, "第2周", 120, 40))
        task = FakeTask(texts, qualities=["紫", "蓝", "蓝"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertNotIn("选「额外零用钱+」", log)
        self.assertIn("没有", log)

    def test_probe_mode_rejects_non_top_cards(self):
        """探卡池不买非目标卡：彩/金都拒（钱够也只买目标卡/零用钱卡）。"""
        task = FakeTask([])
        cards = [self._card("运控增加+++"),
                 self._card("运控增加++", quality="金")]
        best, detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=200, week=6,
            allow_others=False)
        self.assertIsNone(best)
        self.assertIn("留 120", detail)

    def test_probe_mode_rejects_color(self):
        """2026-12-14 用户口径：探卡池只买目标卡/零用钱卡，彩卡转正常后才买。"""
        task = FakeTask([])
        cards = [self._card("运控增加+++", price=120),
                 self._card("运控增加++", quality="金", price=100)]
        best, detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=500, week=6,
            allow_others=False)
        self.assertIsNone(best)
        self.assertIn("留 120", detail)

    def test_probe_mode_color_blocked_when_money_unknown(self):
        task = FakeTask([])
        cards = [self._card("运控增加+++", price=120)]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=None, week=6,
            allow_others=False)
        self.assertIsNone(best)

    def test_probe_mode_still_rejects_gold_and_purple(self):
        task = FakeTask([])
        cards = [self._card("运控增加++", quality="金", price=100),
                 self._card("运控增加+", quality="紫", price=80)]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=999, week=6,
            allow_others=False)
        self.assertIsNone(best)

    def test_probe_mode_buys_money_card_with_spare(self):
        """2026-12-03 用户口径：探卡池里零用钱卡也买，但不能动 120 储备。"""
        task = FakeTask([])
        cards = [self._card("额外零用钱+", quality="紫", price=80,
                            effect="接下来每个周六开始前，获得80零用钱")]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=200, week=5,
            allow_others=False)
        self.assertEqual(best["name"], "额外零用钱+")

    def test_probe_mode_money_card_keeps_120(self):
        """199 买 80 只剩 119 < 120 → 不买。"""
        task = FakeTask([])
        cards = [self._card("额外零用钱+", quality="紫", price=80)]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=199, week=5,
            allow_others=False)
        self.assertIsNone(best)

    def test_extra_allowance_payback_by_week_tier_discount(self):
        """2026-12-16 用户口径：额外零用钱回本门槛。

        第 1–5 周：三档无条件买（还能拿第 6/7 周两次到账）；
        第 6 周：只剩第 7 周 1 次到账，打折或卡面「增强款」斜标占一个才买，
        两者都没有就不买（+ / ++ 后缀不算增强款）；
        第 7 周：无后续周六，打折/增强也拒；周数读不到拒。
        """
        task = FakeTask([])
        blue = self._card("额外零用钱", quality="蓝", price=60)
        purple = self._card("额外零用钱+", quality="紫", price=80)
        gold = self._card("额外零用钱++", quality="金", price=100)
        blue_enh = self._card("额外零用钱", quality="蓝", price=60, enhanced=True)
        purple_enh = self._card("额外零用钱+", quality="紫", price=80, enhanced=True)
        gold_enh = self._card("额外零用钱++", quality="金", price=100, enhanced=True)

        def buy(card, week, discounted=False):
            best, _d, _ = task.gacha_candidates(
                [card], stamina=100, stamina_max=130, money=500,
                week=week, discounted=discounted)
            return best["name"] if best else None

        for week in (1, 5):
            for card in (blue, purple, gold):
                self.assertEqual(buy(card, week), card["name"])
        # 第 6 周：无折扣、无增强款斜标 → 三档都不买（增益档位本身不算）
        for card in (blue, purple, gold):
            self.assertIsNone(buy(card, 6))
        # 第 6 周：打折或增强款斜标占一个就买
        for card in (blue, purple, gold):
            self.assertEqual(buy(card, 6, discounted=True), card["name"])
        for card in (blue_enh, purple_enh, gold_enh):
            self.assertEqual(buy(card, 6), card["name"])
        # 第 7 周：打折/增强款也拒（增强版不是+后缀，见上；这里试斜标）
        for card in (blue_enh, purple_enh, gold_enh):
            self.assertIsNone(buy(card, 7, discounted=True))
        self.assertIsNone(buy(blue, None))
        self.assertIsNone(buy(purple_enh, None))

        best, detail, _ = task.gacha_candidates(
            [blue], stamina=100, stamina_max=130, money=500, week=6)
        self.assertIsNone(best)
        self.assertIn("不回本", detail)
        best, detail, _ = task.gacha_candidates(
            [purple], stamina=100, stamina_max=130, money=500, week=7)
        self.assertIsNone(best)
        self.assertIn("无后续周六", detail)

    def test_top_card_beats_everything(self):
        """压过同屏彩卡和「额外零用钱」卡。"""
        task = FakeTask([])
        cards = [self._card("额外零用钱+", effect="获得110零用钱"),
                 self._card("运控增加+++"),
                 self._card("球员位置", effect="增加一个比赛位置")]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=500, week=5)
        self.assertEqual(best["name"], "球员位置")

    def test_non_color_top_name_is_not_special(self):
        """只认彩色版本：金色同名卡按普通金卡走，探卡池不买。"""
        task = FakeTask([])
        card = self._card("笔记继承", quality="金", price=100)
        best, _detail, _ = task.gacha_candidates(
            [card], stamina=100, stamina_max=130, money=500, week=6,
            allow_others=False)
        self.assertIsNone(best)

    def test_handle_street_probe_buys_only_top_card(self):
        """接线：探卡池进店，同屏有彩属性卡也选「笔记继承」。"""
        texts = gacha_texts([
            ("运控增加+++", "主力运控+72"),
            ("笔记继承", "继承一个学习笔记"),
            ("运控增加++", "主力运控+48"),
        ], stamina="100/130", money="500", price="120")
        task = FakeTask(texts, qualities=["彩", "彩", "金"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertIn("选「笔记继承」", log)

    def test_handle_street_probe_buys_blue_extra_allowance(self):
        """探卡池：蓝「额外零用钱」也过品质白名单并买（同屏彩/金普通卡不买）。"""
        texts = gacha_texts([
            ("运控增加+++", "主力运控+72"),
            ("额外零用钱", "接下来每个周六开始前，获得40零用钱。"),
            ("运控增加++", "主力运控+48"),
        ], stamina="100/130", money="300", price="60")
        texts.append(box(30, 20, "第1周", 120, 40))
        task = FakeTask(texts, qualities=["彩", "蓝", "金"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        self.assertIn("选「额外零用钱」", "".join(task.logs))

    def test_handle_street_probe_skips_other_cards(self):
        """探卡池模式：没有目标卡/零用钱卡就退出，彩/金/紫都不买。"""
        texts = gacha_texts([
            ("运控增加+++", "主力运控+72"),
            ("运控增加++", "主力运控+48"),
            ("运控增加", "主力运控+24"),
        ], stamina="100/130", money="200", price="120")
        task = FakeTask(texts, qualities=["彩", "金", "紫"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertIn("没有笔记继承/球员位置", log)
        self.assertNotIn("选「", log)

    def test_probe_buying_top_card_switches_to_normal(self):
        """探卡池买到目标卡 → 这一趟转正常逻辑（2026-11-17 用户口径）。"""
        texts = gacha_texts([
            ("笔记继承", "立刻触发1次笔记继承"),
            ("运控增加+", "主力运控+48"),
            ("运控增加", "主力运控+30"),
        ], stamina="100/130", money="500", price=["120", "80", "60"])
        task = FakeTask(texts, qualities=["彩", "紫", "金"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        self.assertIn("选「笔记继承」", "".join(task.logs))
        self.assertFalse(task.day_state().current_step.probe)

    def test_probe_upgrade_buys_purple_next_page(self):
        """转正常逻辑后「再买一次」页的紫卡照买（2026-11-17 用户口径）。"""
        first = gacha_texts([
            ("笔记继承", "立刻触发1次笔记继承"),
            ("运控增加+", "主力运控+48"),
            ("运控增加", "主力运控+30"),
        ], stamina="100/130", money="500", price=["120", "80", "60"])
        task = FakeTask(first, qualities=["彩", "紫", "金"])
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(first))
        second = gacha_texts([
            ("防守增加", "主力防守+30"),
            ("运控增加", "主力运控+30"),
            ("弹跳增加+", "主力弹跳+48"),
        ], stamina="100/130", money="380", price=["60", "60", "80"])
        task._texts = second
        task._qualities = ["蓝", "蓝", "紫"]
        task.actions.clear()
        self.assertTrue(task.handle_street(second))
        self.assertIn("选「弹跳增加+」", "".join(task.logs))

    def test_normal_mode_keeps_120_for_top_cards(self):
        """正常模式也留 120：200 买 80 → 剩 120 可以；199 → 不行。"""
        for money, want in ((200, True), (199, False)):
            task = FakeTask([])
            cards = [self._card("运控增加+", quality="紫", price=80)]
            best, detail, _ = task.gacha_candidates(
                cards, stamina=100, stamina_max=130, money=money, week=6)
            self.assertEqual(best is not None, want, money)
            if not want:
                self.assertIn("留 120", detail)

    def test_normal_mode_reserve_dropped_after_both_top_got(self):
        """两张目标卡都到手后正常模式不再留 120。"""
        task = FakeTask([])
        task._top_gacha_got = {"笔记继承", "球员位置"}
        cards = [self._card("运控增加+", quality="紫", price=80)]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=100, week=6)
        self.assertEqual(best["name"], "运控增加+")

    def test_normal_mode_top_card_ignores_reserve(self):
        """目标卡自己不受 120 储备限制。"""
        task = FakeTask([])
        cards = [self._card("笔记继承", quality="彩", price=120)]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=130, week=6)
        self.assertEqual(best["name"], "笔记继承")

    # ---------- 「球员位置」独立开关（2026-12-14） ----------

    def test_player_position_off_not_bought_in_any_mode(self):
        """关掉后探卡池和正常模式都不买「球员位置」。"""
        task = FakeTask([], config={"扭蛋购买球员位置": False})
        for allow_others in (False, True):
            cards = [self._card("球员位置", effect="增加一个比赛位置")]
            best, detail, _ = task.gacha_candidates(
                cards, stamina=100, stamina_max=130, money=500, week=6,
                allow_others=allow_others)
            self.assertIsNone(best)
            self.assertIn("开关关闭", detail)

    def test_player_position_off_reserve_drops_after_note(self):
        """关闭后 120 只为笔记继承留：它到手后正常模式就能花光。"""
        task = FakeTask([], config={"扭蛋购买球员位置": False})
        task._top_gacha_got = {"笔记继承"}
        cards = [self._card("运控增加+++", price=120)]
        best, _detail, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=150, week=6,
            allow_others=True)
        self.assertEqual(best["name"], "运控增加+++")


class CodexCatalogRules(unittest.TestCase):
    """2026-12-14：扭蛋分类以 catalog 为准（目标卡顺序 / 独占 / never / 延迟满足）。"""

    @staticmethod
    def _card(name, quality="金", price=100, effect="", mate=False):
        return {"name": name, "quality": quality, "price": price, "mate": mate,
                "enhanced": False, "clear": False, "effect": effect,
                "recover": 0, "recover_immediate": 0, "full_recover": False,
                "x": 0, "y": 0}

    def test_target_order_note_beats_position(self):
        """两张目标卡同时出现：笔记继承优先于球员位置。"""
        task = FakeTask([])
        best, _detail, _ = task.gacha_candidates(
            [self._card("球员位置", "彩", 120),
             self._card("笔记继承", "彩", 120)],
            stamina=100, stamina_max=130, money=500, week=6)
        self.assertEqual(best["name"], "笔记继承")

    def test_never_cards_rejected_for_every_style(self):
        """熟练度暴涨 / 必定成功：所有流派都不买（升级包 2027-01-01 已改归训练流）。"""
        for name in ("必定成功", "熟练度暴涨"):
            for style in ("训练流", "商店流", "扭蛋流", "小游戏流"):
                task = FakeTask([])
                task._style = style
                best, detail, _ = task.gacha_candidates(
                    [self._card(name, "金", 100)], stamina=100, stamina_max=130,
                    money=500, week=7)
                self.assertIsNone(best, (name, style))
                self.assertIn("不买", detail)

    def test_cap_drop_card_needs_week7(self):
        """2026-12-31 用户口径：「以寒淬骨」普通款掉精力上限 → **第 7 周起才买**。

        第 7 周没有任何训练日（日志实测：wk7 只剩商店/事件/度假），上限掉了也
        没有训练可以浪费 → 第 7 周起买是零成本。只认周数，不认星期（不绑死某个
        角色天赋；中途试过「第 6 周起」，2026-12-31 定稿为第 7 周起）。

        效果文本用 **2026-12-31 实跑 OCR 原文**（紫卡）：
        「主力体能、意识各+60(+28)，本局精力上限-15」—— 没有增强 → 真负面。
        """
        # 实跑原文（logs/1231-103232/events/1231-105606_handle_street.json）
        plain = "主力体能、意识各+60 +22 +28，本局精力上限-15。队友属性中幅提升"
        # 第 5/6 周 → 不买（第 6 周任意一天也不买）
        for week, day in ((5, "六"), (5, "五"), (6, "一"), (6, "五"), (6, "日")):
            task = FakeTask([])
            best, detail, _ = task.gacha_candidates(
                [self._card("以寒淬骨", "紫", 80, effect=plain)],
                stamina=100, stamina_max=130, money=500, week=week, day=day)
            self.assertIsNone(best, (week, day))
            self.assertIn("降精力上限", detail)

        # 第 7 周任意一天 → 买（第7周没有训练日，掉了也不亏）
        for day in ("一", "五", "日"):
            task = FakeTask([])
            best, _detail, _ = task.gacha_candidates(
                [self._card("以寒淬骨", "紫", 80, effect=plain)],
                stamina=100, stamina_max=130, money=500, week=7, day=day)
            self.assertEqual(best["name"], "以寒淬骨", day)

        # 周数读不到 → 保守不买（跟「XX暴涨」同一口径）
        task = FakeTask([])
        best, detail, _ = task.gacha_candidates(
            [self._card("以寒淬骨", "紫", 80, effect=plain)],
            stamina=100, stamina_max=130, money=500, week=None, day=None)
        self.assertIsNone(best)
        self.assertIn("读不到", detail)

    def test_enhanced_cap_drop_card_bypasses_week_gate(self):
        """增强款抵消负面：卡面写「增强 | 精力上限不降低」→ 不受第7周周数的闸。

        判据是**卡面那行抵消说明**（实跑 OCR 读到的是一整框
        「增强精力上限不降低」），不是卡名带不带 +。

        2026-12-31 用户口径补：增强分两类，**数值型增强不抵消任何负面** ——
        所以**不能**拿「卡头有增强款斜标」当抵消依据（数值型也有那个斜标）。
        下面这条断言就是这条口径的护栏。
        """
        task = FakeTask([])
        best, _detail, _ = task.gacha_candidates(
            [self._card("以寒淬骨+", "金", 100,
                        effect="增强精力上限不降低 主力体能、意识各+105，"
                               "本局精力上限-20")],
            stamina=100, stamina_max=130, money=500, week=2, day="六")
        self.assertEqual(best["name"], "以寒淬骨+")

        # 只有卡头「增强款」斜标、说明没渲染出来 → **不**当成抵消
        # （数值型增强也有斜标，不能凭斜标放行）→ 走第7周周数的闸，不买
        card = self._card("以寒淬骨+", "金", 100,
                          effect="主力体能、意识各+105，本局精力上限-20")
        card["enhanced"] = True
        task = FakeTask([])
        best, detail, _ = task.gacha_candidates(
            [card], stamina=100, stamina_max=130, money=500,
            week=2, day="六")
        self.assertIsNone(best)
        self.assertIn("降精力上限", detail)

    def test_snow_training_needs_enhance_or_week7_friday(self):
        """2026-12-31 用户口径：「风雪强训」接受条件 = **增强 或 第 7 周周五起**。

        卡面「接下来6回合训练失败率+15%」是真负面，而失败率上限默认 1%
        → +15% 会顶穿，训练频繁判「超限」而休息。
        增强款（「不受负面效果影响」）→ 照买；
        非增强款 → 第 7 周周五起也能买（第 7 周只剩商店/事件/度假，没训练可练）；
        第 7 周周一到周四、第 6 周及更早 → 不买。
        """
        enhanced = ("不受负面效果影响 主力全属性+28+4，接下来6回合训练失败率+15%。"
                    "队友属性大幅提升")
        plain = ("主力全属性+28+4，接下来6回合训练失败率+15%。队友属性大幅提升")
        # 增强版（抵消了）→ 照买（任意周）
        task = FakeTask([])
        task._style = "训练流"
        best, _detail, _ = task.gacha_candidates(
            [self._card("风雪强训", "金", 100, effect=enhanced)],
            stamina=100, stamina_max=130, money=500, week=1, day="六")
        self.assertEqual(best["name"], "风雪强训")

        # 非增强版 → 第 7 周周五、六、日 → 买
        for day in ("五", "六", "日"):
            task = FakeTask([])
            task._style = "训练流"
            best, _detail, _ = task.gacha_candidates(
                [self._card("风雪强训", "金", 100, effect=plain)],
                stamina=100, stamina_max=130, money=500, week=7, day=day)
            self.assertEqual(best["name"], "风雪强训", day)

        # 非增强版 → 第 7 周周一到周四、第 6 周及更早 → 不买
        for week, day in ((7, "一"), (7, "四"), (6, "五"), (6, "六"), (1, "六")):
            task = FakeTask([])
            task._style = "训练流"
            best, detail, _ = task.gacha_candidates(
                [self._card("风雪强训", "金", 100, effect=plain)],
                stamina=100, stamina_max=130, money=500, week=week, day=day)
            self.assertIsNone(best, (week, day))
            self.assertIn("负面没被增强抵消", detail)

        # 周数/星期读不到 → 保守不买
        task = FakeTask([])
        task._style = "训练流"
        best, detail, _ = task.gacha_candidates(
            [self._card("风雪强训", "金", 100, effect=plain)],
            stamina=100, stamina_max=130, money=500, week=None, day=None)
        self.assertIsNone(best)
        self.assertIn("负面没被增强抵消", detail)

    def test_gacha_discount_card_is_gacha_style_exclusive(self):
        """2026-12-31 实拍「扭蛋折扣卡」→ 扭蛋流专属（用户口径）。

        卡面「明天开始，步行街扭蛋价格-10。队友属性巨幅提升」—— 是**价格卡**
        不是属性卡，只有抽卡的流派用得上。
        """
        eff = "明天开始，步行街扭蛋价格-10。队友属性巨幅提升"
        task = FakeTask([])
        task._style = "扭蛋流"
        best, _detail, _ = task.gacha_candidates(
            [self._card("扭蛋折扣卡", "彩", 120, effect=eff),
             self._card("意识增加+", "紫", 70)],
            stamina=100, stamina_max=130, money=500, week=6, day="五")
        self.assertEqual(best["name"], "扭蛋折扣卡")

        for style in ("训练流", "商店流", "小游戏流"):
            task = FakeTask([])
            task._style = style
            best, detail, _ = task.gacha_candidates(
                [self._card("扭蛋折扣卡", "彩", 120, effect=eff),
                 self._card("意识增加+", "紫", 70)],
                stamina=100, stamina_max=130, money=500, week=6, day="五")
            self.assertEqual(best["name"], "意识增加+", style)
            self.assertIn("扭蛋流专属", detail)

    def test_high_value_card_beats_same_quality_normal_card(self):
        """2026-12-29 用户口径：「以寒淬骨」属性/元价值远超其他扭蛋 → 优先买。

        压过**同品质**普通卡；不压过刚需卡（笔记继承 / 零用钱）。
        """
        task = FakeTask([])
        best, _detail, _ = task.gacha_candidates(
            [self._card("以寒淬骨+", "金", 100,
                        effect="增强精力上限不降低 主力体能、意识各+105"),
             self._card("意识增加++", "金", 100)],
            stamina=100, stamina_max=130, money=500, week=6, day="五")
        self.assertEqual(best["name"], "以寒淬骨+")

        # 刚需卡仍然压过它
        task = FakeTask([])
        best, _detail, _ = task.gacha_candidates(
            [self._card("以寒淬骨+", "金", 100,
                        effect="增强精力上限不降低 主力体能、意识各+105"),
             self._card("笔记继承", "彩", 120)],
            stamina=100, stamina_max=130, money=500, week=6, day="五")
        self.assertEqual(best["name"], "笔记继承")

    def test_training_exclusive_skipped_by_other_style(self):
        """器材暴击是训练流独占：扭蛋流跳过它，选普通金卡。"""
        task = FakeTask([])
        task._style = "扭蛋流"
        best, detail, _ = task.gacha_candidates(
            [self._card("器材暴击++", "金", 100),
             self._card("运控增加+", "金", 80)],
            stamina=100, stamina_max=130, money=500, week=6)
        self.assertEqual(best["name"], "运控增加+")
        self.assertIn("训练流专属", detail)

    def test_style_beats_quality(self):
        """专属压品质：紫器材暴击压过彩运控增加+++（紫流派专属天然大于金/彩普通）。"""
        task = FakeTask([])
        task._style = "训练流"
        best, _detail, _ = task.gacha_candidates(
            [self._card("器材暴击+", "紫", 80),
             self._card("运控增加+++", "彩", 120)],
            stamina=100, stamina_max=130, money=500, week=6)
        self.assertEqual(best["name"], "器材暴击+")

    def test_cold_training_is_training_style_exclusive(self):
        """2026-12-29 实拍「苦寒训练」→ 训练流专属（同「训练增强」档）。

        同品质里训练流优先买；别的流派跳过（紫卡也不买）。
        """
        eff = "本局训练主属性+3、副属性+3，训练精力消耗+10%。队友属性中幅提升"
        task = FakeTask([])
        task._style = "训练流"
        best, _detail, _ = task.gacha_candidates(
            [self._card("苦寒训练", "紫", 70, effect=eff),
             self._card("意识增加+", "紫", 70)],
            stamina=100, stamina_max=130, money=500, week=1, day="六")
        self.assertEqual(best["name"], "苦寒训练")

        for style in ("商店流", "扭蛋流", "小游戏流"):
            task = FakeTask([])
            task._style = style
            best, detail, _ = task.gacha_candidates(
                [self._card("苦寒训练", "紫", 70, effect=eff),
                 self._card("意识增加+", "紫", 70)],
                stamina=100, stamina_max=130, money=500, week=1, day="六")
            self.assertEqual(best["name"], "意识增加+", style)
            self.assertIn("训练流专属", detail)

    def test_training_style_exclusive_bought_in_probe_mode(self):
        """探卡池模式也买本流派专属卡（2026-12-29 用户口径）。

        探卡池只买「目标卡 / 零用钱卡 / 本流派专属卡」，其中本流派专属卡
        同样要**留够 120** 给目标卡 —— 钱不够就两样都买不了。
        """
        task = FakeTask([])
        task._style = "训练流"
        best, _detail, _ = task.gacha_candidates(
            [self._card("苦寒训练", "紫", 70),
             self._card("运控增加++", "金", 100)],
            stamina=100, stamina_max=130, money=500, week=1, day="六",
            allow_others=False)
        self.assertEqual(best["name"], "苦寒训练")

        # 钱不够留 120 → 专属卡和普通卡都买不了
        task = FakeTask([])
        task._style = "训练流"
        best, detail, _ = task.gacha_candidates(
            [self._card("苦寒训练", "紫", 70),
             self._card("运控增加++", "金", 100)],
            stamina=100, stamina_max=130, money=100, week=1, day="六",
            allow_others=False)
        self.assertIsNone(best)
        self.assertIn("探卡池只买", detail)

        # 别的流派的专属卡在探卡池里照旧跳过
        task = FakeTask([])
        task._style = "商店流"
        best, _detail, _ = task.gacha_candidates(
            [self._card("苦寒训练", "紫", 70),
             self._card("运控增加++", "金", 100)],
            stamina=100, stamina_max=130, money=500, week=1, day="六",
            allow_others=False)
        self.assertIsNone(best)

    def test_training_style_exclusive_internal_priority(self):
        """2027-01-01 用户口径：专属内部优先级 ——
        训练增强 > 升级包 > 器材暴击 > 器材熟练度（同品质内比较）。"""
        for a, b in (("训练增强+", "运控升级包+"),
                     ("运控升级包+", "器材暴击+"),
                     ("器材暴击+", "器材熟练度+"),
                     ("器材熟练度+", "运控增加++")):
            task = FakeTask([])
            task._style = "训练流"
            eff_b = ("运控属性+30，运控训练的训练等级+2" if "升级包" in b
                     else "主力运控+72")
            best, _detail, _ = task.gacha_candidates(
                [self._card(a, "金", 100), self._card(b, "金", 100, effect=eff_b)],
                stamina=100, stamina_max=130, money=500, week=6, priority={"投射"})
            self.assertEqual(best["name"], a, (a, b))

    def test_probe_buys_training_three(self):
        """训练流探卡池买器材暴击 / 器材熟练度 / 训练增强。"""
        for name in ("器材暴击++", "器材熟练度+", "训练增强+"):
            texts = gacha_texts([(name, ""), ("运控增加+++", ""), ("防守增加", "")],
                                stamina="100/130", money="400", price="100")
            task = FakeTask(texts, qualities=["金", "彩", "蓝"])
            task.day_state().current_step = WeekendStep("步行街", False, True)
            self.assertTrue(task.handle_street(texts))
            self.assertIn(f"选「{name}」", "".join(task.logs))

    def test_probe_skips_training_card_for_other_style(self):
        """其它流派探卡池不买训练流独占卡。"""
        texts = gacha_texts([("器材暴击++", ""), ("运控增加+++", ""), ("防守增加", "")],
                            stamina="100/130", money="400", price="100")
        task = FakeTask(texts, qualities=["金", "彩", "蓝"])
        task._style = "扭蛋流"
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        self.assertNotIn("选「器材暴击++」", "".join(task.logs))

    def test_reserve_stays_for_note_when_position_switch_on(self):
        """勾选球员位置后仍要为笔记继承留 120：199 买 80 的独占卡不买。"""
        task = FakeTask([], config={"扭蛋购买球员位置": True})
        best, detail, _ = task.gacha_candidates(
            [self._card("器材暴击++", "金", 80)],
            stamina=100, stamina_max=130, money=199, week=6)
        self.assertIsNone(best)
        self.assertIn("要留 120", detail)

    def test_delayed_satisfaction_below_random(self):
        """延迟满足排在随机效果之后（同品质随机加成赢它）。"""
        task = FakeTask([])
        task._style = "扭蛋流"
        best, _detail, _ = task.gacha_candidates(
            [self._card("延迟满足", "金", 80, "5天后，全队成员获得全属性+13"),
             self._card("随机加成", "金", 80, "训练主力随机一项属性+80")],
            stamina=100, stamina_max=130, money=500, week=6)
        self.assertEqual(best["name"], "随机加成")

    def test_unknown_gacha_logs_timeline_and_dumps(self):
        """catalog 未收录的扭蛋：监控「图鉴」事件 + 存证一次，且不当场买。"""
        texts = gacha_texts([
            ("神秘新卡", "未知效果"),
            ("运控增加+", "主力运控+48"),
            ("防守增加", "主力防守+30"),
        ], stamina="100/130", money="400", price="100")
        task = FakeTask(texts, qualities=["金", "彩", "蓝"])
        dumped = []
        task.dump_unknown = lambda t, tag: dumped.append(tag)
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(texts))
        log = "".join(task.logs)
        self.assertIn("图鉴未分类扭蛋：神秘新卡", log)
        self.assertNotIn("选「神秘新卡」", log)
        self.assertTrue(any(e.get("event") == "图鉴"
                            for e in (task.info.get("timeline") or [])))
        self.assertEqual(len(dumped), 1)
        self.assertIn("codex_扭蛋_神秘新卡", dumped[0])
        task.read_gacha_cards(texts)
        self.assertEqual(len(dumped), 1)

    def test_unknown_not_triggered_by_animation_frame(self):
        """翻牌/刷新动画的中间帧读到假卡名不触发未分类；只认稳定帧。"""
        mid = gacha_texts([
            ("投射增加", "主力投射+30"),
            ("刀恢", "增强立刻恢复20精力"),
        ], stamina="130/130", money="358", price="60")
        stable = gacha_texts([
            ("投射增加", "主力投射+30"),
            ("精力恢复", "增强立刻恢复20精力"),
            ("意识增加++", "主力意识+72"),
        ], stamina="130/130", money="358", price=["60", "60", "100"])
        task = FakeTask(mid, qualities=["蓝", "蓝", "金"])
        task._style = "扭蛋流"
        dumped = []
        task.dump_unknown = lambda t, tag: dumped.append(tag)
        task.ocr_queue = [stable, stable]
        task._gacha_sig = None
        cards = task.settle_gacha_cards(mid)
        self.assertEqual([c["name"] for c in cards],
                         ["投射增加", "精力恢复", "意识增加++"])
        self.assertNotIn("图鉴未分类扭蛋：刀恢", "".join(task.logs))
        self.assertEqual(dumped, [])

    def test_page_left_during_settle_no_stale_click(self):
        """扭蛋页中途切回主界面：不能拿上一拍的旧卡去点坐标/底部兜底。"""
        gacha = gacha_texts([
            ("投射增加+", "主力投射+48"),
            ("体能专注", "消耗所有精力，训练体能+48"),
        ], stamina="140/140", money="248", price="80")
        main = [box(900, 500, "浅井屋", 200, 50),
                box(700, 200, "第5周", 120, 40)]
        task = FakeTask(gacha, qualities=["紫", "蓝"])
        task._style = "扭蛋流"
        task.ocr_queue = [main, main, main, main]
        task.day_state().current_step = WeekendStep("步行街", False, True)
        self.assertTrue(task.handle_street(gacha))
        self.assertEqual([a for a in task.actions if a[0] == "click"], [])
        self.assertIn("页面已离开", "".join(task.logs))


class GachaDiscountRules(unittest.TestCase):
    """2026-12-14 用户口径：步行街打折时，「今天已买过扭蛋」才放开蓝/其他。

    未买过时先买彩/金/紫（第一张买蓝卡就结束会浪费一周）；买过之后蓝卡
    也买，但非目标卡仍要留 120（笔记继承/球员位置最高优先，不受 120）。
    """

    @staticmethod
    def _card(name, quality="蓝", price=60):
        return {"name": name, "quality": quality, "price": price, "mate": False,
                "enhanced": False, "clear": False, "effect": "",
                "recover": 0, "recover_immediate": 0, "full_recover": False,
                "x": 0, "y": 0}

    def test_discount_blue_rejected_before_spent(self):
        task = FakeTask([])
        best, _d, _ = task.gacha_candidates(
            [self._card("运控增加")], stamina=100, stamina_max=130,
            money=300, week=6, discounted=True, gacha_spent=False)
        self.assertIsNone(best)

    def test_discount_blue_bought_after_spent(self):
        task = FakeTask([])
        best, _d, _ = task.gacha_candidates(
            [self._card("运控增加")], stamina=100, stamina_max=130,
            money=300, week=6, discounted=True, gacha_spent=True)
        self.assertEqual(best["name"], "运控增加")

    def test_discount_blue_keeps_120(self):
        task = FakeTask([])
        best, detail, _ = task.gacha_candidates(
            [self._card("运控增加")], stamina=100, stamina_max=130,
            money=170, week=6, discounted=True, gacha_spent=True)
        self.assertIsNone(best)
        self.assertIn("留 120", detail)

    def test_blue_rejected_without_discount(self):
        task = FakeTask([])
        best, _d, _ = task.gacha_candidates(
            [self._card("运控增加")], stamina=100, stamina_max=130,
            money=300, week=6, gacha_spent=True)
        self.assertIsNone(best)

    def test_discount_color_still_first(self):
        task = FakeTask([])
        cards = [self._card("运控增加"),
                 self._card("运控增加+++", quality="彩", price=120)]
        best, _d, _ = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=300, week=6,
            discounted=True, gacha_spent=True)
        self.assertEqual(best["name"], "运控增加+++")

    def test_probe_mode_unchanged_with_discount(self):
        task = FakeTask([])
        best, _d, _ = task.gacha_candidates(
            [self._card("运控增加")], stamina=100, stamina_max=130,
            money=200, week=6, allow_others=False, discounted=True,
            gacha_spent=True)
        self.assertIsNone(best)

    def test_handle_street_discount_buys_blue_after_spent(self):
        texts = gacha_texts([
            ("运控增加", "主力运控+30"),
            ("器材暴击", "训练暴击率+"),
            ("防守增加", "主力防守+20"),
        ], stamina="100/130", money="300", price="60", discounted=True)
        task = FakeTask(texts, qualities=["蓝", "蓝", "蓝"])
        st = task.day_state()
        st.current_step = WeekendStep("步行街", False)
        st.gacha_spent = True
        self.assertTrue(task.handle_street(texts))
        self.assertIn("选「", "".join(task.logs))

    def test_handle_street_discount_blue_rejected_before_spent(self):
        texts = gacha_texts([
            ("运控增加", "主力运控+30"),
            ("器材暴击", "训练暴击率+"),
            ("防守增加", "主力防守+20"),
        ], stamina="100/130", money="300", price="60", discounted=True)
        task = FakeTask(texts, qualities=["蓝", "蓝", "蓝"])
        st = task.day_state()
        st.current_step = WeekendStep("步行街", False)
        self.assertTrue(task.handle_street(texts))
        self.assertNotIn("选「", "".join(task.logs))

    def test_final_weekend_blue_allowed_without_spent_when_discounted(self):
        # 第 7 周最后一次出行时打折也直接放开；上面的打折日限制只针对平时。
        task = FakeTask([])
        best, _d, _ = task.gacha_candidates(
            [self._card("运控增加")], stamina=100, stamina_max=130,
            money=300, week=7, day="六", discounted=True, gacha_spent=False)
        self.assertEqual(best["name"], "运控增加")


class StylePlanRules(unittest.TestCase):
    """流派识别 + 按「星期+流派」排行程（用户 2026-10-29 口径）。"""

    CALENDAR = [box(184, 74, "望月", 158, 91),
                box(339, 96, "的训练计划", 294, 62)]

    def _home(self, day):
        return [box(30, 20, "第1周", 120, 40),
                box(200, 20, day, 130, 40),
                box(380, 16, "120/130", 210, 53),
                box(950, 560, "商店", 130, 50),
                box(1150, 700, "出行", 160, 70)]

    # ---------- 日历认队长 ----------

    def test_calendar_name_split_boxes(self):
        """实测帧里名字和标题是两个框（望月 / 的训练计划），要能拼出「望月」。"""
        task = FakeTask(list(self.CALENDAR))
        self.assertEqual(task.read_plan_captain(task._texts), "望月")

    def test_calendar_name_in_one_box(self):
        task = FakeTask([box(184, 74, "真崎的训练计划", 450, 90)])
        self.assertEqual(task.read_plan_captain(task._texts), "真崎")

    def test_calendar_name_overlaps_title(self):
        """真帧（logs/live_run/plan_*）：名字右边缘压过标题左边 11px，不能被排除。

        闪堂 (187,74,163,89) ／ 的训练计划 (339,91,295,71) ／ 星期 (182,170,68,35)
        """
        texts = [box(187, 74, "闪堂", 163, 89),
                 box(339, 91, "的训练计划", 295, 71),
                 box(182, 170, "星期", 68, 35),
                 box(365, 170, "星期二", 87, 35),
                 box(357, 280, "投射训练", 108, 37),
                 box(539, 283, "弹跳训练", 106, 34),
                 box(721, 283, "意识训练", 108, 32)]
        task = FakeTask(texts)
        self.assertEqual(task.read_plan_captain(texts), "闪堂")
        self.assertEqual(FakeTask.style_for_name("闪堂"), "训练流")
        self.assertTrue(task.handle_training_plan(texts))
        self.assertEqual(task.style, "训练流")

    def test_week_prefix_is_not_captain(self):
        """顶栏「第」/「第5周」不能当队长（真帧里它们在 (37,22) 和 (192,21)）。"""
        texts = [box(37, 22, "第", 34, 28),
                 box(192, 21, "第", 31, 27),
                 box(339, 91, "的训练计划", 295, 71),
                 box(182, 170, "星期", 68, 35),
                 box(365, 170, "星期二", 87, 35),
                 box(357, 280, "投射训练", 108, 37),
                 box(539, 283, "弹跳训练", 106, 34),
                 box(721, 283, "意识训练", 108, 32)]
        task = FakeTask(texts)
        self.assertIsNone(task.read_plan_captain(texts))

    def test_calendar_week_header_is_not_captain(self):
        """2026-10-29 实跑：名字漏识别时只剩「星期」列头，不能被当成队长。

        日志原文：`训练计划：队长「星期」不在角色表里 → 沿用「训练流」`。
        """
        texts = [box(184, 170, "星期", 68, 37),
                 box(339, 96, "的训练计划", 294, 62),
                 box(365, 170, "星期二", 87, 35),
                 box(547, 171, "星期三", 90, 34),
                 box(357, 280, "运控训练", 108, 37),
                 box(539, 283, "投射训练", 108, 34),
                 box(721, 283, "意识训练", 108, 32)]
        task = FakeTask(texts)
        self.assertIsNone(task.read_plan_captain(texts))
        self.assertTrue(task.handle_training_plan(texts))
        self.assertIsNone(task._style)                 # 不能写成「星期」
        self.assertEqual(task.style, "训练流")          # 兜底

    def test_calendar_prefers_roster_name_over_week_header(self):
        """名字和「星期」列头同时在时，取能查到流派的那个人名。"""
        texts = [box(184, 74, "真崎", 158, 91),
                 box(339, 96, "的训练计划", 294, 62),
                 box(184, 170, "星期", 68, 37),
                 box(365, 170, "星期二", 87, 35),
                 box(357, 280, "投射训练", 108, 37)]
        task = FakeTask(texts)
        self.assertEqual(task.read_plan_captain(texts), "真崎")

    def test_training_day_dialogue_is_not_calendar_title(self):
        """训练日台词「今天的训练计划，我看看」不在左上角，不能当队长名。"""
        texts = [box(600, 400, "今天的训练计划，我看看", 500, 50),
                 box(30, 20, "第1周", 120, 40),
                 box(200, 20, "星期五", 130, 40)]
        task = FakeTask(texts)
        self.assertIsNone(task.read_plan_captain(texts))

    def test_style_for_name_uses_roster_prefix(self):
        """日历只显示姓氏，按前缀查角色表的流派。"""
        self.assertEqual(FakeTask.style_for_name("真崎"), "训练流")
        self.assertEqual(FakeTask.style_for_name("佐久间"), "训练流")
        self.assertEqual(FakeTask.style_for_name("雨森"), "商店流")
        self.assertEqual(FakeTask.style_for_name("远野"), "小游戏流")
        self.assertEqual(FakeTask.style_for_name("羽漱川"), "扭蛋流")
        self.assertEqual(FakeTask.style_for_name("羽田"), "商店流")
        self.assertEqual(FakeTask.style_for_name("希雅"), "训练流")
        self.assertEqual(FakeTask.style_for_name("稻叶"), "小游戏流")
        self.assertEqual(FakeTask.style_for_name("林原"), "小游戏流")
        self.assertEqual(FakeTask.style_for_name("日向"), "商店流")
        self.assertIsNone(FakeTask.style_for_name("查无此人"))

    def test_calendar_page_sets_style_and_closes(self):
        """日历页：读到队长 → 写流派 → 点右上角关掉（不能留给地点 handler）。"""
        task = FakeTask(list(self.CALENDAR))
        self.assertTrue(task.handle_training_plan(task._texts))
        self.assertEqual(task.style, "训练流")
        self.assertEqual(task.actions[-1][0], "click")
        # 2026-12-31 实拍（logs/1231-165231_接手/events/1231-165234_handle_training_plan.jpg）：
        # 日历 X 包围盒 (1427,104)-(1460,131)，中心 (1443.5, 117.5) → (0.9025w, 0.1312h)
        self.assertGreaterEqual(task.actions[-1][1], int(task.width * 0.897))
        self.assertLessEqual(task.actions[-1][1], int(task.width * 0.907))
        self.assertGreaterEqual(task.actions[-1][2], int(task.height * 0.126))
        self.assertLessEqual(task.actions[-1][2], int(task.height * 0.136))

    def test_calendar_records_captain_without_config(self):
        """流派已定但没指定队长：日历上的队长只记运行期，不回写配置。"""
        task = FakeTask(list(self.CALENDAR),
                        config={"指定流派": "训练流", "指定队长": ""})
        task._style = "训练流"
        self.assertTrue(task.handle_training_plan(task._texts))
        self.assertEqual(task._style_name, "望月")
        self.assertEqual(task.config["指定队长"], "")

    def test_calendar_page_closed_even_when_name_unknown(self):
        """名字认成乱码也要关日历（否则整页挡住训练日，天天卡这里）。"""
        texts = [box(184, 74, "NITAVNIN", 158, 91),
                 box(339, 96, "的训练计划", 294, 62),
                 box(365, 170, "星期二", 87, 35),
                 box(547, 171, "星期三", 90, 34),
                 box(357, 280, "运控训练", 108, 37),
                 box(539, 283, "投射训练", 108, 34),
                 box(721, 283, "意识训练", 108, 32)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_training_plan(texts))
        # 2026-12-31 实拍：关日历点 X 中心 (0.902w, 0.131h)
        self.assertGreaterEqual(task.actions[-1][1], int(task.width * 0.897))
        self.assertLessEqual(task.actions[-1][1], int(task.width * 0.907))
        self.assertEqual(task.style, "训练流")       # 查不到 → 兜底

    def test_training_day_dialogue_not_claimed_as_calendar(self):
        """训练日台词「今天的训练计划，我看看」不能被当成日历页（否则会点右上角跳过）。"""
        texts = [box(300, 500, "今天的训练计划，我看看", 600, 50),
                 box(200, 20, "星期四", 130, 40),
                 box(1200, 900, "训练", 120, 60),
                 box(1500, 300, "投射", 100, 40),
                 box(1500, 400, "体能", 100, 40)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_training_plan(texts))
        self.assertEqual(task.actions, [])

    # ---------- 识别队长（2026-12-11：不再主动点日历）----------
    # 旧 handle_style_probe / daycycle._resolve_style_step 已删除：
    # 流派只在监控页/配置里定，缺失时开局提示并停止（不保底）。
    # 游戏每天自动弹的「训练计划页」仍会读左上角队长，见 handle_training_plan。

    def test_start_training_resets_style(self):
        """点「开始训练」= 新的一局：流派清空，等训练计划页/监控页重新定。"""
        texts = [box(700, 100, "确认编队", 300, 50),
                 box(900, 800, "开始训练", 240, 60)]
        task = FakeTask(texts)
        task._style = "商店流"
        self.assertTrue(task.handle_confirm_team(texts))
        self.assertIsNone(task._style)
        self.assertEqual(task.style, "训练流")      # 还没认出来时的兜底

    def test_register_limit_aborts_instead_of_clicking_confirm_team(self):
        """「注册球员达到上限无法开始新的训练」叠在确认编队页上：停任务，别反复点开始训练。

        2026-12-16 14:08 实跑（logs/1216-140752_第3局_和歌初咲）：没认出这个提示，
        handle_confirm_team 连点 12 次「开始训练」直到用户手动停。
        """
        from src.tasks.training.pages import classify_page
        from src.tasks.training import page_handlers
        from src.tasks.training.handlers import HANDLERS
        texts = [box(700, 100, "确认编队", 300, 50),
                 box(900, 800, "开始训练", 240, 60),
                 box(500, 500, "注册球员达到上限无法开始新的训练", 700, 40),
                 box(700, 900, "开始训练，确定要继续吗？", 400, 40)]
        task = FakeTask(texts)
        page, _cands = classify_page(task, texts)
        self.assertEqual(page, "register_limit")
        self.assertEqual(page_handlers.handlers_for(page), ("handle_register_limit",))
        self.assertTrue(task.handle_register_limit(texts))
        self.assertIn("注册球员达到上限", task._abort_reason or "")
        self.assertEqual(task.actions, [], "只停任务，不许再点「开始训练」")
        names = [h.__name__ for h in HANDLERS]
        self.assertLess(names.index("handle_register_limit"),
                        names.index("handle_confirm_team"))
        self.assertLess(names.index("handle_register_limit"),
                        names.index("handle_popup"))

    def test_start_training_keeps_run_captain_name(self):
        """没有指定队长时，选队长页识别到的实际队长不能在这一步被清掉。"""
        texts = [box(700, 100, "确认编队", 300, 50),
                 box(900, 800, "开始训练", 240, 60)]
        task = FakeTask(texts, config={"指定流派": "训练流", "指定队长": ""})
        task._style_name = "真崎辉世"
        self.assertTrue(task.handle_confirm_team(texts))
        self.assertEqual(task._style_name, "真崎辉世")

    # ---------- 周四休息阈值 ----------

    def test_thursday_rest_threshold_by_style(self):
        """周四硬阈值只对**扭蛋流 / 小游戏流**生效（50）；其它流派周四没有特殊限制。

        用户 2026-11-04 口径（`params: rest.thursday_threshold` +
        `Style.thursday_rest`）：
        「周二的 65 改成周四精力低于 60 就休息」，流派白名单不变
        （扭蛋流 / 小游戏流）。**周二现在没有任何特殊阈值。**
        2026-11-17 用户口径：周四硬阈值 60 → 50。
        """
        def limit(style, day):
            task = FakeTask([])          # 阈值来自 params.json（rest.stamina_threshold = 50）
            task._style = style
            return task.rest_threshold(day)

        for style in ("扭蛋流", "小游戏流"):
            self.assertEqual(limit(style, "四"), 50, style)
        for style in ("训练流", "商店流"):
            self.assertEqual(limit(style, "四"), 50, style)
        for style in ("训练流", "商店流", "扭蛋流", "小游戏流"):
            self.assertEqual(limit(style, "二"), 50, style)
            self.assertEqual(limit(style, "一"), 50, style)
        # 2026-12-26 用户口径：商店流周五训练后精力 ≥ 25 即可（单列参数），其它流派周五不动。
        self.assertEqual(limit("商店流", "五"), 25)
        for style in ("训练流", "扭蛋流", "小游戏流"):
            self.assertEqual(limit(style, "五"), 50, style)
        # 参数调得更高时以参数为准（取 max，不能因为周四就下调）；
        # 只覆盖基础阈值，周四的按流派表保持不变。
        # 2026-11-15：flow 改成属性式访问（params.rest.*），这里要换掉整个 rest 节点。
        from types import SimpleNamespace
        from unittest import mock
        from src.tasks.training import params as _params
        real_rest = _params.rest
        fake_rest = SimpleNamespace(
            stamina_threshold=80,
            thursday_threshold=real_rest.thursday_threshold)

        for style in ("扭蛋流", "小游戏流", "训练流"):
            with mock.patch.object(_params, "rest", fake_rest):
                task = FakeTask([])
                task._style = style
                self.assertEqual(task.rest_threshold("四"), 80, style)

    def test_rest_threshold_is_strategy_param(self):
        """2026-11-14：休息阈值升为策略参数，旧配置键不再生效。

        v0.1.13 把默认 40 改成 50，但 `verify_config` 保留旧值，
        装了旧版的用户永远停在 40。改走 params.json 后发版即生效。
        """
        from src.tasks.training import params
        self.assertEqual(int(params.get("rest.stamina_threshold")), 50)
        self.assertEqual(int(params.get("rest.friday_after_threshold")), 25)
        self.assertEqual(int(params.get("rest.friday_training_after_threshold")), 50)
        # 旧配置里还留着 40：不能影响运行
        task = FakeTask([], config={"休息精力阈值": 40})
        self.assertEqual(task.rest_threshold("一"), 50)

    # ---------- 第4周周三：选科目要保证训练后精力（用户 2026-11-15） ----------

    def test_stamina_gate_day_week4_wednesday_or_shop_friday(self):
        """第4周周三所有流派；周五只有商店流（2026-12-19）；别推广到别的日子。"""
        cases = ((4, "三", True), (4, "二", False), (4, "四", False),
                 (3, "三", False), (5, "三", False))
        for week, day, want in cases:
            task = FakeTask([box(30, 20, "第%d周" % week, 120, 40),
                             box(200, 20, "星期" + day, 130, 40)])
            self.assertEqual(task.stamina_gate_day(task._texts), want, (week, day))
        for style, day, want in (("商店流", "五", True),
                                 ("商店流", "四", False),
                                 ("商店流", "六", False),
                                 ("训练流", "五", True),
                                 ("训练流", "四", False),
                                 ("扭蛋流", "五", False),
                                 ("小游戏流", "五", False)):
            task = FakeTask([box(30, 20, "第3周", 120, 40),
                             box(200, 20, "星期" + day, 130, 40)])
            task._style = style
            self.assertEqual(task.stamina_gate_day(task._texts), want,
                             (style, day))

    def test_preview_stamina_reads_subject_page_number(self):
        """科目页药丸的数字是**训练后**精力（实测 130/130 选投射 → 107/130）。"""
        task = FakeTask([box(380, 16, "107/130", 210, 53)])
        self.assertEqual(task.preview_stamina(task._texts), 107)

    def test_pick_by_stamina_skips_subject_below_threshold(self):
        """按权重顺序挑，不够 50 就换下一个。"""
        ranked = {"投射": (3.0, 0, 0), "防守": (2.0, 0, 0), "意识": (1.0, 0, 0)}
        after = {"投射": 30, "防守": 48, "意识": 70}
        self.assertEqual(FakeTask([]).pick_by_stamina(ranked, after, 50), "意识")

    def test_pick_by_stamina_keeps_best_when_enough(self):
        ranked = {"投射": (3.0, 0, 0), "防守": (2.0, 0, 0)}
        after = {"投射": 50, "防守": 90}
        self.assertEqual(FakeTask([]).pick_by_stamina(ranked, after, 50), "投射")

    def test_pick_by_stamina_unreadable_is_not_enough(self):
        """读不到训练后精力 → 当天算不合格（2026-11-17 用户口径）。

        那天是第4周周三，目的是保住周四那一练；`?` 不能当合格用。
        """
        ranked = {"投射": (3.0, 0, 0), "防守": (2.0, 0, 0)}
        after = {"投射": None, "防守": 20}
        self.assertIsNone(FakeTask([]).pick_by_stamina(ranked, after, 50))

    def test_pick_by_stamina_all_below_returns_none(self):
        """全都低于阈值 → None（调用方改休息）。"""
        ranked = {"投射": (3.0, 0, 0), "防守": (2.0, 0, 0)}
        after = {"投射": 10, "防守": 20}
        self.assertIsNone(FakeTask([]).pick_by_stamina(ranked, after, 50))

    # ---------- 失败率：每个科目各一个数（2026-11-16） ----------

    def test_subjects_within_fail_keeps_low_rate_subject(self):
        """首帧投射 96% 不能代表全部：弹跳/意识在限内就还留在候选池。"""
        task = FakeTask([])
        fails = {"投射": 96, "弹跳": 15, "意识": 0}
        self.assertEqual(task.subjects_within_fail(fails, 50), ["弹跳", "意识"])

    def test_subjects_within_fail_all_over_returns_empty(self):
        """所有科目都超限 → 空列表（调用方按配置休息）。"""
        task = FakeTask([])
        self.assertEqual(task.subjects_within_fail({"投射": 96, "防守": 54}, 50), [])

    def test_subjects_within_fail_unreadable_is_excluded(self):
        """读不到失败率的科目**不再**默认放行（2026-11-16 收紧）。

        实测 13 次训练失败全部发生在失败率读成 `?` 的那次训练上；
        只要有别的科目读到了数字，读不到的就不算「安全」。
        """
        task = FakeTask([])
        fails = {"投射": None, "意识": 40}
        self.assertEqual(task.subjects_within_fail(fails, 50), ["意识"])

    def test_subjects_within_fail_all_unreadable_still_passes(self):
        """全都没读到 → 恢复「不拦」，否则整页读不出时会白白休息一天。"""
        task = FakeTask([])
        fails = {"投射": None, "意识": None}
        self.assertEqual(task.subjects_within_fail(fails, 50), ["投射", "意识"])

    def test_read_fail_rate_recovers_digit_hidden_by_label(self):
        """2026-11-17 实拍：`失败率 71%` 的首位贴着标签，整屏 OCR 只给 `1%`。

        旧逻辑直接采用标签右边那个框 → 71 读成 1，门槛等于没生效，
        带着 71% 的失败率练了一场。放大重读标签右侧必须拿到 71。
        """
        texts = [box(947, 552, "失败率", 119, 28), box(1053, 551, "1%", 43, 30)]
        task = FakeTask(texts)
        # FakeTask 的帧是全黑（`frame.any()` 为假会跳过放大重读），这里给张非空帧
        task._executor.frame = np.ones((1080, 1920, 3), dtype=np.uint8)
        task.ocr = lambda **kw: [box(0, 0, "71", 40, 40), box(50, 0, "%", 20, 20)]
        self.assertEqual(task.read_fail_rate(texts), 71)

    def test_current_subject_accepts_traditional_decide(self):
        """OCR 把「决定」读成「決定」时也要认出当前科目（2026-12-08 实拍）。

        认不出 → 当前科目当候选再点一次 → 直接开练，右侧六个标签全消失。
        """
        texts = [box(1500, 150, "投射", 120, 40),
                 box(1750, 150, "決定", 100, 40),
                 box(1500, 300, "弹跳", 120, 40)]
        task = FakeTask(texts)
        self.assertEqual(task.current_subject(texts), "投射")

    def test_fail_rate_uses_label_digit_when_crop_out_of_range(self):
        """手框读到越界值（999）时，采用全帧「失败率92%」里的 92。

        2026-12-09：全帧文本是独立的一票；手框越界不代表整帧没有数字。
        """
        texts = [box(900, 120, "失败率92%", 200, 40)]
        task = FakeTask(texts)
        task._executor.frame = np.ones((1080, 1920, 3), dtype=np.uint8)
        task.fail_boxes = lambda: {"投射": {"x": 0.5, "y": 0.1,
                                            "w": 0.2, "h": 0.1}}
        task.ocr = lambda **kw: [box(0, 0, "999", 40, 40)]
        self.assertEqual(task.read_fail_rate(texts, subject="投射"), 92)

    def test_fail_rate_split_number_near_label(self):
        """数字和百分号被拆成多个框时，取同一行右侧的数字（2026-12-08 `?`）。"""
        texts = [box(900, 120, "失败率", 100, 30),
                 box(1005, 120, "%", 20, 30),
                 box(1100, 118, "2", 30, 30)]
        task = FakeTask(texts)
        task._executor.frame = np.ones((1080, 1920, 3), dtype=np.uint8)
        task.ocr = lambda **kw: []          # 放大重读也读不到
        self.assertEqual(task.read_fail_rate(texts), 2)

    def _subject_page_task(self, fails):
        """科目页夹具：投射=当前已选、意识=有队友；失败率按科目给。"""
        texts = [box(1150, 150, "失败率%d%%" % fails["投射"], 220, 40),
                 box(1700, 300, "决定", 120, 50),
                 box(1700, 300, "投射", 120, 40),
                 box(1700, 420, "意识", 120, 40)]
        task = FakeTask(texts)
        # 这两个用例测的是「先探完候选再判」，和默认门槛无关：显式钉 50，
        # 不然默认值一改（2026-11-16 50 → 1）用例就跟着变红。
        task.config["失败率上限(%)"] = 50
        boxes = task.subjects_from_texts(texts)
        base = {"names": [], "mates": 0, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}
        task.find_teammate_icons = lambda *a, **k: [(1820, 420)]
        task.has_gold_border = lambda *a, **k: False
        task.has_crit_border = lambda *a, **k: False
        task.find_subject_box = lambda name: boxes.get(name)
        task.analyze_preview = lambda t, subject=None: dict(base)
        task.preview_stamina = lambda t: 50
        task.read_attribute_values = lambda t: {}
        task.stamina_gate_day = lambda t: False
        task.probe_subject = lambda name: dict(
            base, mates=1, after=50, fail=fails[name])
        task.click_button = lambda name, **kw: task.actions.append(
            ("button", name)) or True
        return task

    def test_high_first_frame_fail_still_probes_and_trains_other_subject(self):
        """首帧投射 96% 也要先探完候选：分数最高的意识 0% 就练意识。"""
        task = self._subject_page_task({"投射": 96, "意识": 0})
        # 当前科目也有队友标志：它仍要参与比较，但失败率 96% 不能拦住意识。
        task.find_teammate_icons = lambda *a, **k: [(1820, 300), (1820, 420)]
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertFalse(task._force_rest)
        self.assertTrue(any("失败率：投射 96%、意识 0%" in m for m in task.logs),
                        task.logs)
        self.assertTrue(any("训练「意识」（失败率 0%）" in m for m in task.logs),
                        task.logs)
        self.assertEqual(task.actions[-1], ("button", "decide"))

    def _fail_after_task(self, after, fail=9):
        """最优科目失败率 9%、训练后精力 after 的科目页。"""
        base = {"names": [], "mates": 0, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}
        task = self._subject_page_task({"投射": 0, "意识": 0})
        task.config["失败率上限(%)"] = 1
        task.probe_subject = lambda name: dict(
            base, mates=1, after=after, fail=fail)
        return task

    def test_high_fail_high_after_still_rests(self):
        """2026-12-24 用户口径：失败率仍超限休息（不再按训练后精力高放行）。"""
        task = self._fail_after_task(60)
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(task._force_rest)
        self.assertTrue(any("超过上限 1%" in m for m in task.logs), task.logs)

    def test_high_fail_low_after_still_rests(self):
        """训练后精力 ≤50 时仍按老规则休息（两个条件不能只靠精力兜底）。"""
        task = self._fail_after_task(50)
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(task._force_rest)
        self.assertTrue(any("超过上限 1%" in m for m in task.logs), task.logs)

    def test_current_without_teammate_is_not_candidate(self):
        """2026-11-19：current 没有队友标志时，不再靠「当前已选」进候选池。"""
        task = self._subject_page_task({"投射": 0, "意识": 0})
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(any(
            "候选科目（小人 意识｜圈亮 无｜当前 投射）：意识" in m
            for m in task.logs), task.logs)
        self.assertFalse(any("探测「投射」" in m for m in task.logs))
        self.assertFalse(any("训练「投射」" in m for m in task.logs))

    def test_timeline_lists_each_subject_condition_and_weights(self):
        """「选科」每条 = <总分> 科目 基数 [基数归一]×[人数归一]；兜底写「没有基数」。"""
        task = self._subject_page_task({"投射": 0, "意识": 0})
        task.find_teammate_icons = lambda *a, **k: [(1820, 300), (1820, 420)]
        self.assertTrue(task.handle_subject_select(task._texts))
        details = [e["detail"] for e in task.info["timeline"]
                   if e["event"] == "选科"]
        self.assertEqual(len(details), 2)
        self.assertTrue(any("意识 兜底（没有基数）" in d and "★" in d
                            for d in details), details)
        self.assertTrue(any("投射 兜底（没有基数）" in d for d in details),
                        details)

    def test_timeline_shows_base_multiplier(self):
        """有基数：<总分> 主M+副S=基数 ×人数归一(人N)（2026-12-11）。"""
        task = self._subject_page_task({"投射": 0, "意识": 0})
        task.find_teammate_icons = lambda *a, **k: [(1820, 300), (1820, 420)]
        task.read_panel_gains = lambda texts, subject=None: (20, 5)
        self.assertTrue(task.handle_subject_select(task._texts))
        details = [e["detail"] for e in task.info["timeline"]
                   if e["event"] == "选科"]
        line = next(d for d in details if "投射 主20+副5=25" in d)
        self.assertTrue(line.startswith("<25.00>"), line)
        self.assertIn("×1.00（训练流·人0）", line)
        self.assertIn("★", line)
        self.assertTrue(any("意识" in d and "没读到基数" in d for d in details),
                        details)

    def test_current_selected_retries_until_main_gain_renders(self):
        """当前已选的科目也不能把「徽章还没画出来」当成主 0（2026-12-10 实拍）。

        进科目页第一拍只读得到副行 `+19`，主行金 `⇈` 还没出现 → 旧代码把投射
        记成 主0+副19=19，少了一半基数。
        """
        task = self._subject_page_task({"投射": 0, "意识": 0})
        task.find_teammate_icons = lambda *a, **k: [(1820, 300), (1820, 420)]
        seq = [(0, 19), (22, 19)]
        task.read_panel_gains = lambda texts, subject=None: seq.pop(0)
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(any("主22+副19=41" in m for m in task.logs), task.logs)

    def test_priority_tilt_applies_on_both_paths(self):
        """优先属性两条路径都乘最终分 ×1.1。"""
        from unittest import mock
        from src.tasks.training import attributes

        base = {"names": [], "mates": 0, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}

        def details(task):
            return [e["detail"] for e in task.info["timeline"]
                    if e["event"] == "选科"]

        with mock.patch.object(attributes, "priority_attrs", return_value={"投射"}):
            # 训练流 1 人 → 1.10；25×1.10=27.5，优先 ×1.1=30.25
            task = self._subject_page_task({"投射": 0, "意识": 0})
            task.find_teammate_icons = lambda *a, **k: [(1820, 300), (1820, 420)]
            task.analyze_preview = lambda t, subject=None: dict(base, mates=1)
            task.read_panel_gains = lambda texts, subject=None: (20, 5)
            self.assertTrue(task.handle_subject_select(task._texts))
            line = next(d for d in details(task) if "投射 主20+副5=25" in d)
            # 训练流 1 人 → 1.10；25×1.10=27.5，优先 ×1.1=30.25
            self.assertTrue(line.startswith("<30.25>"), line)
            self.assertIn("×1.10（训练流·人1）", line)
            self.assertIn("★  优先", line)

            # 兜底（没基数）：1.00 × 1.1 = 1.10
            task = self._subject_page_task({"投射": 0, "意识": 0})
            task.find_teammate_icons = lambda *a, **k: [(1820, 300), (1820, 420)]
            task.analyze_preview = lambda t, subject=None: dict(base, mates=1)
            self.assertTrue(task.handle_subject_select(task._texts))
            line = next(d for d in details(task) if "兜底" in d)
            self.assertIn("<1.10>", line)
            self.assertIn("★  优先", line)

    def test_priority_tilt_applied_once_when_all_excluded(self):
        """六维全被缺口排除、退回原顺序时，优先属性也只乘一次 1.1。"""
        from unittest import mock
        from src.tasks.training import attributes

        base = {"names": [], "mates": 0, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}
        task = self._subject_page_task({"投射": 0, "意识": 0})
        task.find_teammate_icons = lambda *a, **k: [(1820, 300), (1820, 420)]
        task.analyze_preview = lambda t, subject=None: dict(base, mates=1)
        task.info["attrs"] = {"投射": 1500, "意识": 1500}
        task._attr_caps = {"投射": 1575, "意识": 1575}   # 缺口 75 < 100 → 全部排除
        with mock.patch.object(attributes, "priority_attrs", return_value={"投射"}):
            self.assertTrue(task.handle_subject_select(task._texts))
            line = next(d for d in
                        [e["detail"] for e in task.info["timeline"]
                         if e["event"] == "选科"]
                        if "投射" in d)
            self.assertIn("<1.10>", line)
            self.assertIn("★  优先", line)

    def test_ring_only_subject_is_not_candidate(self):
        """2027-01-01：只有金框/彩框、没有队友小人的科目不进候选（老版本）。"""
        base = {"names": [], "mates": 0, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}
        for field in ("gold", "crit"):
            task = self._subject_page_task({"投射": 0, "意识": 0})
            if field == "gold":
                task.has_gold_border = (
                    lambda texts, subject=None, **k: subject == "投射")
            else:
                task.has_crit_border = (
                    lambda texts, subject=None, **k: subject == "投射")
            task.analyze_preview = lambda t, subject=None: dict(
                base, **{field: 1 if subject == "投射" else 0})
            self.assertTrue(task.handle_subject_select(task._texts))
            self.assertTrue(any(
                "候选科目（小人 意识｜圈亮 投射｜当前 投射）：意识" in m
                for m in task.logs), task.logs)
            self.assertFalse(any("训练「投射」" in m for m in task.logs), task.logs)

    def test_best_subject_over_limit_forces_rest(self):
        """分数最高的科目超限 → 直接休息，不再退而求其次练低分科目。

        2026-11-17 用户口径：权重算法已经能挑出收益最高的一条，没必要为了
        「不浪费一天」去练一个低分科目。
        """
        task = self._subject_page_task({"投射": 96, "意识": 60})
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(task._force_rest)
        self.assertIn("最优科目", task._force_reason)
        self.assertIn("超过上限 50%", task._force_reason)

    def test_unreadable_top_fail_falls_back_to_next_subject(self):
        """2026-12-30 用户口径：第一名失败率读不到（?%）→ 用次优可读且不超限的科目兜底。"""
        task = self._subject_page_task({"投射": 0, "意识": None})
        task.find_teammate_icons = lambda *a, **k: [(1820, 300), (1820, 420)]
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertFalse(task._force_rest)
        self.assertTrue(any("最优科目「意识」失败率 ?%（读不到）→ 用「投射」"
                            in m for m in task.logs), task.logs)
        self.assertTrue(any("训练「投射」（失败率 0%）" in m for m in task.logs),
                        task.logs)
        self.assertEqual(task.actions[-1], ("button", "decide"))

    def test_unreadable_top_fail_skips_over_limit_and_falls_back_further(self):
        """第一名读不到、第二名超限 → 依次往下找第三名可读且不超限的兜底。"""
        texts = [box(1150, 150, "失败率0%", 220, 40),
                 box(1700, 300, "决定", 120, 50),
                 box(1700, 300, "投射", 120, 40),
                 box(1700, 420, "意识", 120, 40),
                 box(1700, 540, "弹跳", 120, 40)]
        task = self._subject_page_task({"投射": 0, "意识": 0})
        task._texts = texts
        task.find_teammate_icons = lambda *a, **k: [
            (1820, 300), (1820, 420), (1820, 540)]
        base = {"names": [], "mates": 0, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}
        mates = {"意识": 3, "弹跳": 2, "投射": 1}
        task.analyze_preview = lambda t, subject=None: dict(
            base, mates=mates.get(subject, 0))
        task.probe_subject = lambda name: dict(
            base, mates=mates.get(name, 0), after=50,
            fail={"意识": None, "弹跳": 60, "投射": 0}[name])
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertFalse(task._force_rest)
        self.assertTrue(any("最优科目「意识」失败率 ?%（读不到）→ 用「投射」"
                            in m for m in task.logs), task.logs)
        self.assertTrue(any("训练「投射」（失败率 0%）" in m for m in task.logs),
                        task.logs)

    def test_stamina_gate_day_rests_when_best_cannot_keep_stamina(self):
        """第4周周三：最优科目训练后精力 < 50 → 休息，不换第二名（2026-11-17）。"""
        task = self._subject_page_task({"投射": 0, "意识": 0})
        task.stamina_gate_day = lambda t: True
        base = {"names": [], "mates": 1, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}
        task.probe_subject = lambda name: dict(base, mates=1, after=30, fail=0)
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(task._force_rest)
        self.assertIn("训练后精力", task._force_reason)

    def test_shop_style_friday_rests_when_after_training_below_25(self):
        """商店流周五（2026-12-26 口径）：训练后精力 < 25（或读不到）→ 休息；≥ 25 照常训练。"""
        base = {"names": [], "mates": 1, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}
        for after, want_rest in ((24, True), (None, True), (25, False), (26, False)):
            task = self._subject_page_task({"投射": 0, "意识": 0})
            del task.stamina_gate_day          # 用真实门槛（夹具默认钉成 False）
            task._style = "商店流"
            task._texts.extend([box(30, 20, "第3周", 120, 40),
                                box(200, 20, "星期五", 130, 40)])
            task.probe_subject = lambda name, _a=after: dict(
                base, mates=1, after=_a, fail=0)
            self.assertTrue(task.handle_subject_select(task._texts))
            self.assertEqual(getattr(task, "_force_rest", False), want_rest,
                             after)
            if want_rest:
                self.assertIn("周五", task._force_reason)
                self.assertIn("训练后精力", task._force_reason)

    def test_training_style_friday_rests_when_after_training_below_50(self):
        """训练流周五（2027-01-01 口径）：训练后精力 < 50（或读不到）→ 休息；≥ 50 照练。"""
        base = {"names": [], "mates": 1, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}
        for after, want_rest in ((49, True), (None, True), (50, False), (51, False)):
            task = self._subject_page_task({"投射": 0, "意识": 0})
            del task.stamina_gate_day
            task._style = "训练流"
            task._texts.extend([box(30, 20, "第3周", 120, 40),
                                box(200, 20, "星期五", 130, 40)])
            task.probe_subject = lambda name, _a=after: dict(
                base, mates=1, after=_a, fail=0)
            self.assertTrue(task.handle_subject_select(task._texts))
            self.assertEqual(getattr(task, "_force_rest", False), want_rest,
                             after)
            if want_rest:
                self.assertIn("周五", task._force_reason)
                self.assertIn("训练后精力", task._force_reason)

    def test_unlocatable_subject_is_skipped_with_warning(self):
        """2026-12-03：probe_subject 在新帧里读不出这一行 → 跳过 + 告警。

        两遍 OCR 合并后，定位只在 probe_subject 里做。它返回 None 必须当成
        「这一科没测」：不能塞进 results（`results[n].get` 会炸），也不能拿
        进页时的旧坐标盲点。
        """
        task = self._subject_page_task({"投射": 0, "意识": 0})
        warnings = []
        task.probe_subject = lambda name: None
        task.log_warning = lambda msg, **kw: warnings.append(str(msg))
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(any("找不到「意识」的按钮框" in m for m in warnings),
                        warnings)
        # 唯一候选没测到 → 退回当前已选的投射，仍然点「决定」。
        self.assertEqual(task.actions[-1], ("button", "decide"))

    def test_thursday_low_stamina_rests(self):
        """周四 49 精力：扭蛋流直接休息（门槛 50）。

        2026-11-15 用户口径：这条**不是**「精力低于阈值就休息」的旧设计，
        而是扭蛋流保证**周五能进出行地图**的专用规则，别跟其它日子的
        「有就进」一起删掉。2026-11-17 门槛 60 → 50。
        """
        texts = [box(30, 20, "第3周", 120, 40), box(200, 20, "星期四", 130, 40),
                 box(380, 16, "49/130", 210, 53),
                 box(1450, 900, "训练", 120, 60), box(1600, 900, "休息", 120, 60)]
        task = FakeTask(texts)
        task._style = "扭蛋流"
        task.ensure_speed = lambda *a, **k: False   # 零帧永远判不出 2x，跳过那一拍
        task._hub_ticks = task.GO_OUT_WAIT_TICKS    # 模拟「出行」按钮已淡入
        self.assertTrue(task.handle_training_day(texts))
        self.assertEqual(task.actions[-1][1], "休息")

    def test_thursday_gacha_rests_at_base_threshold(self):
        """2026-11-17 用户口径：扭蛋流 / 小游戏流周四门槛 50，其它流派周四没有特殊限制。

        精力 49：扭蛋流、小游戏流（< 50）→ 休息；训练流/商店流 → 训练。
        """
        def run(style, stamina, day="星期四"):
            texts = [box(30, 20, "第3周", 120, 40), box(200, 20, day, 130, 40),
                     box(380, 16, f"{stamina}/130", 210, 53),
                     box(1450, 900, "训练", 120, 60), box(1600, 900, "休息", 120, 60)]
            task = FakeTask(texts)
            task._style = style
            task.ensure_speed = lambda *a, **k: False
            task._hub_ticks = task.GO_OUT_WAIT_TICKS
            self.assertTrue(task.handle_training_day(texts))
            return task.actions[-1][1]

        self.assertEqual(run("扭蛋流", 49), "休息")
        self.assertEqual(run("小游戏流", 49), "休息")
        self.assertEqual(run("训练流", 49), "训练")
        self.assertEqual(run("商店流", 49), "训练")
        # 50 是下限（不含）：精力 50 仍照常训练
        self.assertEqual(run("扭蛋流", 50), "训练")
        self.assertEqual(run("小游戏流", 50), "训练")
        # 周二不再有任何硬阈值：精力 49（< 旧的 65）也照常训练
        self.assertEqual(run("扭蛋流", 49, day="星期二"), "训练")
        self.assertEqual(run("小游戏流", 49, day="星期二"), "训练")

    def test_training_and_shop_styles_thursday_train(self):
        """周四 50 精力：训练流 / 商店流没有特殊限制 → 照常进科目页。"""
        texts = [box(30, 20, "第3周", 120, 40), box(200, 20, "星期四", 130, 40),
                 box(380, 16, "50/130", 210, 53),
                 box(1450, 900, "训练", 120, 60), box(1600, 900, "休息", 120, 60)]
        for style in ("训练流", "商店流"):
            task = FakeTask(texts)
            task._style = style
            task.ensure_speed = lambda *a, **k: False
            task._hub_ticks = task.GO_OUT_WAIT_TICKS
            self.assertTrue(task.handle_training_day(texts), style)
            self.assertEqual(task.actions[-1][1], "训练", style)

    # ---------- 餐厅：默认当服务员，桌游GM 队友多 2 人才改选左边 ----------

    def _restaurant(self, stamina=None, urgent=None):
        # 真实布局（docs/shots/restaurant_cards.png）：桌游GM 在左、当服务员在右。
        texts = [box(700, 100, "在餐厅", 300, 50),
                 box(600, 500, "桌游GM", 200, 60),
                 box(1000, 500, "当服务员", 200, 60)]
        # 急招标签在对应卡片的左上（2026-11-12 实拍：桌游GM 卡左侧）。
        if urgent == "桌游GM":
            texts.append(box(480, 440, "急招！", 120, 60))
        elif urgent == "当服务员":
            texts.append(box(880, 440, "急招！", 120, 60))
        if stamina:
            texts.append(box(380, 16, stamina, 210, 53))
        return texts

    def _restaurant_task(self, stamina=None, mates=None, urgent=None,
                         step=None):
        """mates 按选项名给队友个数（覆盖数脸判据，帧是黑的数不出人）。"""
        task = FakeTask(self._restaurant(stamina, urgent))
        task._style = "商店流"
        counts = dict(mates or {})
        task.mate_face_count = lambda b, **k: counts.get(b.name.strip(), 0)
        if step is not None:
            task.day_state().current_step = step
        return task

    def test_restaurant_tie_picks_servant(self):
        """队友一样多（都数不到）→ 默认选当服务员（右边、耗精力）。"""
        task = self._restaurant_task()
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "当服务员")

    def test_restaurant_gm_urgent_wins(self):
        """GM急招贴在桌游GM 上 → 优先桌游GM（双倍工资）。"""
        task = self._restaurant_task(urgent="桌游GM")
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "桌游GM")

    def test_restaurant_servant_urgent_wins(self):
        """服务员急招 → 优先当服务员，压过「桌游GM 队友多 2 人」的旧规则。"""
        task = self._restaurant_task(
            mates={"桌游GM": 2, "当服务员": 0}, urgent="当服务员")
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "当服务员")

    def test_restaurant_urgent_unselectable_planned_falls_back_gm(self):
        """急招卡精力不够 + 今天主计划就是餐厅 → 改打桌游GM（普通工资）。"""
        task = self._restaurant_task(
            stamina="10/130", urgent="当服务员",
            step=WeekendStep("餐厅", False))
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "桌游GM")

    def test_restaurant_urgent_unselectable_detour_exits(self):
        """急招卡精力不够 + 餐厅是急招插队 → 不选另一张，退出餐厅。"""
        task = self._restaurant_task(
            stamina="10/130", urgent="当服务员",
            step=WeekendStep("餐厅", True))
        self.assertEqual(task.restaurant_order(task._texts,
                                               allow_fallback=False), ())
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][0], "click")      # exit_page 的返回

    def test_restaurant_urgent_unreadable_detour_exits(self):
        """急招插队但没认出急招卡 → 不赌普通卡（吃不到双倍就没意义）。"""
        task = self._restaurant_task(step=WeekendStep("餐厅", True))
        self.assertEqual(task.restaurant_order(task._texts,
                                               allow_fallback=False), ())
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][0], "click")      # exit_page 的返回

    def test_restaurant_urgent_unselectable_and_gm_blocked_exits(self):
        """急招卡和 GM 都不可选 → 退出，不再逐张试。"""
        task = self._restaurant_task(
            stamina="10/130", urgent="当服务员",
            step=WeekendStep("餐厅", False))
        task.blocked_activities().add("桌游GM")
        self.assertEqual(task.restaurant_order(task._texts), ())
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][0], "click")      # exit_page 的返回

    def test_restaurant_gm_with_two_more_teammates_wins(self):
        """桌游GM 队友 2 个、当服务员 0 个（多两个）→ 选左边的桌游GM。"""
        task = self._restaurant_task(mates={"桌游GM": 2, "当服务员": 0})
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "桌游GM")

    def test_restaurant_gm_with_three_more_teammates_wins(self):
        """多三个也比多两个更该选（口径是「多两个及以上」）。"""
        task = self._restaurant_task(mates={"桌游GM": 3, "当服务员": 1})
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "桌游GM")

    def test_restaurant_gm_with_one_more_teammate_still_servant(self):
        """只多一个不够 —— 仍然选当服务员（2026-11-03 用户口径）。"""
        task = self._restaurant_task(mates={"桌游GM": 1, "当服务员": 0})
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "当服务员")

    def test_restaurant_gm_two_but_servant_one_still_servant(self):
        """2 个 vs 1 个只差 1 个 → 仍然当服务员。"""
        task = self._restaurant_task(mates={"桌游GM": 2, "当服务员": 1})
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "当服务员")

    def test_restaurant_low_stamina_takes_gm(self):
        """精力不够当服务员（默认按 25 算）→ 改选不耗精力的桌游GM。"""
        task = self._restaurant_task(stamina="10/130")
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "桌游GM")

    def test_restaurant_enough_stamina_takes_servant(self):
        """精力够 → 选当服务员（默认那张）。"""
        task = self._restaurant_task(stamina="90/130")
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "当服务员")

    def test_restaurant_reward_text_is_not_a_cost(self):
        """卡片上的「精力+30」是收益，不能当成消耗（否则好选项会被挡掉）。"""
        texts = self._restaurant(stamina="25/130")
        texts.append(box(1000, 620, "精力+30", 200, 50))
        task = FakeTask(texts)
        task._style = "商店流"
        task.mate_face_count = lambda b, **k: 0
        self.assertTrue(task.handle_restaurant(texts))
        self.assertEqual(task.actions[-1][1], "当服务员")

    def test_restaurant_uses_cost_printed_on_card(self):
        """卡片写明「精力-30」时以卡片为准：精力 25 不够 → 选桌游GM。"""
        texts = self._restaurant(stamina="25/130")
        texts.append(box(1000, 620, "精力-30", 200, 50))
        task = FakeTask(texts)
        task._style = "商店流"
        task.mate_face_count = lambda b, **k: 0
        self.assertTrue(task.handle_restaurant(texts))
        self.assertEqual(task.actions[-1][1], "桌游GM")

    def test_restaurant_counts_faces_on_real_frame(self):
        """真帧（2026-10-31 1549x871）：桌游GM 头顶 2 个队友、当服务员 1 个。

        旧判据（深蓝胶囊「有/没有」）两张都读成 1 → 平局 → 用户要的
        「多两个选左边」永远不生效。
        """
        path = os.path.join(ROOT, "docs", "shots", "restaurant_cards.png")
        if cv2 is None or not os.path.exists(path):
            self.skipTest("缺少样本 %s" % path)
        frame = cv2.imread(path)
        task = DryRunTask(frame, self._restaurant())
        got = {
            b.name: task.mate_face_count(b)
            for b in [box(544, 450, "桌游GM", 132, 50),
                      box(873, 453, "当服务员", 139, 43)]
        }
        self.assertEqual(got, {"桌游GM": 2, "当服务员": 1})

    # ---------- 餐厅：数脸准了，但「数不到就退回深蓝兜底」会把人数加脏 ----------

    @staticmethod
    def _restaurant_frame(faces_on_left=0, navy_on_right=True):
        """合成一帧：左卡头顶画 N 张 chibi 脸，右卡兜底带里画一块深蓝（= 背心图标）。

        颜色抄生产判据：脸 = 亮暖肤色（r240/g215/b205），深蓝 = (b150,g40,r30)。
        """
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        for i in range(faces_on_left):
            x = 560 + i * 80
            frame[260:292, x:x + 32] = (205, 215, 240)      # BGR
        if navy_on_right:
            frame[270:330, 1040:1100] = (150, 40, 30)       # BGR：深蓝（r<120）
        return frame

    def test_restaurant_face_count_wins_over_deep_fallback(self):
        """2026-11-03 实跑（logs/events/1103-203745）：左卡 2 张脸、右卡 0 张。

        右卡自己的深蓝背心图标让 `mates_on_card` 的深蓝占比 0.107 > 0.08 →
        白送 1 个队友 → 「2 人 vs 1 人」只多 1 个 → 规则不生效，点到当服务员。
        数到脸就只认脸：桌游GM（2）比当服务员（0）多 2 个 → 选左边。
        """
        if cv2 is None:
            self.skipTest("没有 cv2")
        task = FakeTask(self._restaurant())
        task._style = "商店流"
        task._executor.frame = self._restaurant_frame(faces_on_left=2)
        called = []
        task.mates_on_card = lambda b, icons: called.append(b.name) or 1
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(task.actions[-1][1], "桌游GM")
        self.assertEqual(called, [], "数到脸就不该再走深蓝兜底")

    def test_restaurant_deep_fallback_still_used_without_any_face(self):
        """整页一个脸都没数到（旧版深蓝圆标记）→ 仍然用深蓝兜底，规则不失效。"""
        if cv2 is None:
            self.skipTest("没有 cv2")
        task = FakeTask(self._restaurant())
        task._style = "商店流"
        task._executor.frame = self._restaurant_frame(faces_on_left=0)
        seen = []
        task.mates_on_card = lambda b, icons: seen.append(b.name) or 0
        self.assertTrue(task.handle_restaurant(task._texts))
        self.assertEqual(sorted(seen), ["当服务员", "桌游GM"])


class EmergencyStopSmoke(unittest.TestCase):
    """F8 轮询兜底：注册失败也要能启动，ready 必须置位（旧版有竞态）。"""

    def test_ready_is_set_after_start(self):
        from src.util.emergency_stop import EmergencyStop
        stop = EmergencyStop()
        stop.ensure_started(wait=2.0)
        self.assertTrue(stop.ready.is_set())
        self.assertIsNotNone(stop._poll_thread)


class CaptainRoster(unittest.TestCase):
    """队长列表（监控页下拉）的数据源：一个角色只能出现一次。

    2026-11-03 用户发现下拉里有两个「羽?川湊」——采集脚本把「濑」认成「漱」，
    旧表为了兼容把两种写法都收进角色表，而那张表同时是下拉的数据源。
    现在错字走 STYLE_ALIASES，只做查询兼容、不进列表。
    """

    def test_no_duplicate_names_in_dropdown(self):
        from src.ui.MonitorTab import MonitorTab
        from src.tasks.ui.labels import norm_name
        groups = MonitorTab._captains()
        names = [n for names in groups.values() for n in names]
        norms = [norm_name(n) for n in names]
        self.assertEqual(len(norms), len(set(norms)), f"下拉里有重复角色: {names}")

    def test_dropdown_shows_shop_and_hides_minigame(self):
        """2026-12-24：商店流分组打开；小游戏流仍隐藏。"""
        from src.ui.MonitorTab import MonitorTab
        groups = MonitorTab._captains()
        self.assertEqual(list(groups), ["训练流", "商店流", "扭蛋流"])
        shown = [n for ns in groups.values() for n in ns]
        self.assertNotIn("远野桐", shown)      # 小游戏流
        self.assertIn("雨森琉璃", shown)       # 商店流
        self.assertIn("岚山吟子", shown)       # 商店流（新角色）

    def test_dropdown_keeps_group_of_configured_captain(self):
        """正跑着的队长属于被隐藏的流派 → 它那一组要补回来。

        否则 `_sync_captain` 回填不到（下拉里没这个人），勾一下勾选框
        就会退回第一个训练流角色，把正在跑的队长悄悄换掉。
        """
        from src.ui.MonitorTab import MonitorTab
        groups = MonitorTab._captains("远野桐")      # 小游戏流
        self.assertEqual(list(groups), ["训练流", "商店流", "扭蛋流", "小游戏流"])
        self.assertIn("远野桐", groups["小游戏流"])
        # 可见流派里的队长不该改变分组和顺序
        self.assertEqual(list(MonitorTab._captains("近江奏")), ["训练流", "商店流", "扭蛋流"])

    def test_wrong_spelling_still_resolves_style(self):
        from src.tasks.training.parsers import TrainingParsersMixin
        self.assertEqual(TrainingParsersMixin.style_for_name("羽漱川湊"), "扭蛋流")
        self.assertEqual(TrainingParsersMixin.style_for_name("羽濑川湊"), "扭蛋流")

    def test_ocr_typo_matches_captain_and_roster(self):
        """选队长页把「洺瑶」读成「SSR洛瑶」也得认成同一个人（2026-12-26 实跑）。"""
        from src.tasks.training import roster
        from src.tasks.ui import labels
        self.assertTrue(labels.name_matches("洺瑶", "SSR洛瑶"))
        self.assertEqual(labels.norm_name("SSR洛瑶"), "洺瑶")
        self.assertEqual(roster.position_of("洛瑶"), roster.position_of("洺瑶"))
        self.assertTrue(roster.lookup("洛瑶"))

    def test_every_roster_character_has_a_style(self):
        """docs/roster 里的 SSR / SR / R 全部要能查到流派，否则当队长会掉回训练流。

        2026-11-14 起流派直接读 `docs/roster/*.json` 的 `style_tag`，
        所以这份 json 必须对每个角色都有值（缺的 10 个已补）。
        """
        from src.tasks.training import roster
        from src.tasks.training.constants import STYLE_ALIASES
        known = set(roster.style_by_name()) | set(STYLE_ALIASES)
        missing = []
        for f in ("ssr_roster.json", "sr_roster.json", "r_roster.json"):
            with open(os.path.join(ROOT, "docs", "roster", f),
                      encoding="utf-8") as fh:
                data = json.load(fh)
            missing += [c["name"] for c in data if c["name"] not in known]
        self.assertEqual(missing, [], f"角色表缺: {missing}")

    def test_monitor_style_from_config_is_stored_value(self):
        """流派是存储值：只看「指定流派」，不再按队长名查表（2026-11-23）。"""
        from src.ui.MonitorTab import MonitorTab
        self.assertEqual(MonitorTab._style_from_config({"指定队长": "羽漱川湊"}), "未选择")
        self.assertEqual(MonitorTab._style_from_config({"指定流派": "扭蛋流"}), "扭蛋流")

    def test_monitor_explicit_style_wins_over_captain(self):
        """监控页显示与业务同口径：配置里存了什么流派就显示什么。"""
        from src.ui.MonitorTab import MonitorTab
        cfg = {"指定队长": "真崎辉世", "指定流派": "扭蛋流"}
        self.assertEqual(MonitorTab._style_from_config(cfg), "扭蛋流")
        cfg["指定流派"] = ""
        self.assertEqual(MonitorTab._style_from_config(cfg), "未选择")


class TrialRepeatGuard(unittest.TestCase):
    """常驻任务没有看门狗：同一画面连点 N 拍必须自己停手（2026-10-27 实机连点 30 秒）。"""

    def _bare(self):
        class Bare:
            pass

        t = Bare()
        t._repeat_sig = None
        t._repeat_count = 0
        t._mute_sig = None
        t._mute_ticks = 0
        t.warnings, t.dumps = [], []
        t.log_warning = lambda msg: t.warnings.append(msg)
        t.dump_debug_once = lambda texts, tag: t.dumps.append(tag)
        return t

    def test_mute_after_three_same_screen_hits(self):
        from src.tasks.TrialTask import (TrialTask, REPEAT_LIMIT,
                                              REPEAT_RETRY_TICKS)
        t = self._bare()
        texts = [box(1274, 397, "对手实力", 143, 50)]
        sig = frozenset({"对手实力"})

        for i in range(REPEAT_LIMIT):
            self.assertFalse(TrialTask._is_muted(t, sig), f"第 {i + 1} 拍不该静音")
            TrialTask._note_hit(t, texts, sig, "handle_event_choice")

        self.assertEqual(len(t.dumps), 1, "第 3 拍应该存证一次")
        self.assertEqual(len(t.warnings), 1)
        self.assertTrue(TrialTask._is_muted(t, sig), "第 4 拍起必须停手")

        for _ in range(REPEAT_RETRY_TICKS):
            TrialTask._is_muted(t, sig)
        self.assertFalse(TrialTask._is_muted(t, sig), "停手期满要允许重试")

    def test_match_hud_is_exempt(self):
        """比赛内 HUD 本来就该连续点，不参与限流。"""
        from src.tasks.TrialTask import TrialTask
        t = self._bare()
        texts = [box(900, 300, "加速", 150, 50)]
        sig = frozenset({"加速"})
        for _ in range(10):
            TrialTask._note_hit(t, texts, sig, "handle_in_match")
        self.assertIsNone(t._mute_sig)
        self.assertEqual(t.dumps, [])

    # --- 指纹归一（2026-11-03 限时比赛活动实机）---
    # 比赛画面每拍都有倒计时（05:47→05:44）和比分（8:1→10:1）在变，
    # 旧指纹取整帧文字 → 同一页永远算「新画面」→ 限流一次都没触发，
    # handle_event_choice 在同一页连点了 20 次。

    def test_timer_and_score_do_not_change_sig(self):
        from src.tasks.TrialTask import TrialTask
        first = [box(60, 30, "05:47", 90, 40),
                 box(1120, 20, "8", 40, 30),
                 box(1258, 762, "佐久间", 90, 40)]
        later = [box(60, 30, "05:44", 90, 40),
                 box(1120, 20, "10", 40, 30),
                 box(1258, 762, "佐久间", 90, 40)]
        self.assertEqual(TrialTask._screen_sig(first),
                         TrialTask._screen_sig(later))

    def test_sig_still_separates_different_pages(self):
        from src.tasks.TrialTask import TrialTask
        a = [box(884, 644, "继续匹配", 144, 43)]
        b = [box(516, 644, "暂时退出", 141, 44)]
        self.assertNotEqual(TrialTask._screen_sig(a),
                            TrialTask._screen_sig(b))

    def test_repeat_guard_fires_while_timer_ticks(self):
        """端到端：倒计时在走也要能数到第 3 拍、存证停手。"""
        from src.tasks.TrialTask import TrialTask, REPEAT_LIMIT
        t = self._bare()
        texts = [box(60, 30, "05:47", 90, 40),
                 box(1258, 762, "佐久间", 90, 40)]
        for i in range(REPEAT_LIMIT):
            sig = TrialTask._screen_sig(texts)
            TrialTask._note_hit(t, texts, sig, "handle_event_choice")
            texts[0] = box(60, 30, f"05:{44 - i:02d}", 90, 40)     # 倒计时在走
        self.assertEqual(len(t.dumps), 1, "同一页第 3 拍必须存证停手")
        self.assertIsNotNone(t._mute_sig)


class TrialTaskSmoke(unittest.TestCase):
    """常驻快速比赛模块：类装配是否正确（不启动游戏）。"""

    def test_handlers_and_state_exist(self):
        from src.tasks.TrialTask import TrialTask
        self.assertTrue(TrialTask.HANDLERS)
        for handler in TrialTask.HANDLERS:
            self.assertTrue(callable(handler))
        for name in ("init_match_state", "handle_prepare", "handle_result",
                     "handle_in_match", "handle_match_intro"):
            self.assertTrue(hasattr(TrialTask, name), name)

    def test_system_ui_methods_available(self):
        """▶▶ 快进这类系统级控件搬到 SystemUIHandlers 后，装配必须跟上。

        2026-11-03 实机报错：`'TrialTask' object has no attribute
        'click_match_fast_forward'` —— handlers/match.py 的 handle_in_match
        已经改成调 SystemUIHandlers.click_match_fast_forward，但 TrialTask
        只继承了 MatchHandlers，没继承 SystemUIHandlers（TrainingTask 补了，它漏了）。
        单元测试当时只断言 handler 可调用，没跑进 handle_in_match 的那条分支。
        """
        from src.tasks.TrialTask import TrialTask
        from src.tasks.training.systemui import SystemUIHandlers
        missing = [name for name in dir(SystemUIHandlers)
                   if not name.startswith("_") and not hasattr(TrialTask, name)]
        self.assertEqual(missing, [])
        self.assertIs(TrialTask.click_match_fast_forward,
                      SystemUIHandlers.click_match_fast_forward)

    def test_registered_as_onetime_task(self):
        from src.config import config
        modules = [m for m, _ in config["onetime_tasks"]]
        self.assertIn("src.tasks.TrialTask", modules)


class MatchIntroFastForward(unittest.TestCase):
    """开场（跳球前）左下角只有一个 ▶▶：也要点，别等（用户 2026-10-26 现场截图）。"""

    LINEUP = [box(760, 300, "都立北空之丘", 300, 60),
              box(1000, 300, "崇德馆高等学校", 300, 60),
              box(700, 400, "真崎", 80, 40)]

    def test_clicks_fast_forward_during_intro(self):
        task = FakeTask(list(self.LINEUP))
        task._match_intro_at = time.monotonic()
        self.assertTrue(task.handle_in_match(task._texts))
        self.assertEqual(task.actions, [("click", 119, 1002)])

    def test_switches_manual_to_auto(self):
        texts = [box(40, 950, "手动", 80, 40)]
        task = FakeTask(texts)
        task._match_intro_at = time.monotonic()
        self.assertTrue(task.handle_in_match(texts))
        self.assertEqual(task.actions[0][0], "click_box")

    def test_auto_closes_intro_window(self):
        texts = [box(40, 950, "自动", 80, 40)]
        task = FakeTask(texts)
        task._match_intro_at = time.monotonic()
        self.assertTrue(task.handle_in_match(texts))
        self.assertEqual(task._match_intro_at, 0.0)

    def test_no_click_without_intro_or_hud(self):
        task = FakeTask(list(self.LINEUP))
        self.assertFalse(task.handle_in_match(task._texts))
        self.assertEqual(task.actions, [])

    def test_prepare_page_is_not_stolen(self):
        texts = [box(1100, 950, "前往比赛", 200, 50)]
        task = FakeTask(texts)
        task._match_intro_at = time.monotonic()
        self.assertFalse(task.handle_in_match(texts))
        self.assertEqual(task.actions, [])

    def test_nba_wipe_does_not_click(self):
        texts = [box(800, 400, "NBA", 200, 100)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_match_intro(texts))
        self.assertEqual(task.actions, [])

    # --- 左下角 ▶▶ 的像素判据 ---
    # 2026-10-31 事故：`_match_intro_at` 只在「前往比赛」分支置位，
    # 实战里点完「跳过比赛」游戏会自己进场 → 整段开场一次没点，
    # 跳球后 HUD 出来才开始点。所以「在比赛里」必须能直接看按钮。

    @staticmethod
    def frame_with_pill(w=1920, h=1080):
        """造一帧「左下角有 ▶▶」：深藏青药丸 + 白双三角 + 浅灰描边。"""
        frame = np.full((h, w, 3), 200, dtype=np.uint8)          # 亮球场
        x1, y1 = int(w * 0.020), int(h * 0.911)
        x2, y2 = int(w * 0.094), int(h * 0.969)
        frame[y1:y2, x1:x2] = (36, 30, 26)
        cv2.rectangle(frame, (x1, y1), (x2 - 1, y2 - 1), (150, 150, 150), 2)
        for k in (0.30, 0.56):                                   # 两个 ▶
            cx = x1 + int((x2 - x1) * k)
            cy = (y1 + y2) // 2
            r = int((y2 - y1) * 0.22)
            cv2.fillPoly(frame, [np.array([(cx, cy - r), (cx, cy + r),
                                           (cx + int(r * 1.5), cy)])], (255, 255, 255))
        return frame

    def test_ff_pill_detected_on_intro_frame(self):
        task = FakeTask(list(self.LINEUP))
        self.assertTrue(task.match_ff_visible(self.frame_with_pill()))

    def test_intro_fast_forward_without_timestamp(self):
        """没有 `_match_intro_at`（游戏自己进场）也要点 ▶▶。"""
        task = FakeTask(list(self.LINEUP))
        self.assertFalse(task.handle_in_match(task._texts))      # 黑帧：认不出按钮
        task._tick_frame = self.frame_with_pill()
        self.assertTrue(task.handle_in_match(task._texts))
        self.assertEqual(task.actions[-1], ("click", 119, 1002))

    def test_letterbox_bar_is_not_pill(self):
        """信箱黑边（整条贴边黑）不是按钮。"""
        frame = np.full((1080, 1920, 3), 200, dtype=np.uint8)
        frame[int(1080 * 0.90):, :] = 10
        task = FakeTask(list(self.LINEUP))
        self.assertFalse(task.match_ff_visible(frame))

    def test_plain_screen_is_not_pill(self):
        task = FakeTask(list(self.LINEUP))
        blank = np.full((1080, 1920, 3), 200, dtype=np.uint8)
        self.assertFalse(task.match_ff_visible(blank))

    def test_intro_with_pill_is_not_eaten_by_transition(self):
        """VS/转场页同时写着 VS 又有 ▶▶ 时，让给 handle_in_match，别在这里干等。"""
        texts = [box(800, 400, "VS", 200, 100)]
        task = FakeTask(texts)
        task._tick_frame = self.frame_with_pill()
        self.assertFalse(task.handle_match_intro(texts))
        self.assertEqual(task.actions, [])


class ActivityMatchResume(unittest.TestCase):
    """限时比赛活动赛程页（2026-11-03 用户截图）。

    页面文字：`第1轮进行中 / 已晋级A组 / 胜利·失败 / 暂时退出 / 继续匹配`，
    **没有「下一步」**。旧代码会被 RESULT_TITLE_RE 的「胜利/失败」认成结算页，
    再掉进「点屏幕中央」的兜底（点不动）；而事件 handler 更会把「暂时退出」
    当竖向选项点掉 = 直接退出活动。
    """

    TEXTS = [box(324, 138, "第1轮进行中", 186, 43),
             box(705, 235, "已晋级A组", 137, 34),
             box(450, 479, "胜利", 65, 37),
             box(595, 479, "失败", 67, 37),
             box(516, 644, "暂时退出", 141, 44),
             box(884, 644, "继续匹配", 144, 43)]

    def test_result_handler_clicks_continue_match(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task.actions[-1][1], "继续匹配")

    def test_event_handler_does_not_quit_activity(self):
        task = FakeTask(list(self.TEXTS))
        self.assertFalse(task.handle_event_choice(task._texts))
        self.assertEqual(task.actions, [])

    def test_quit_button_alone_is_still_excluded(self):
        """只剩「暂时退出」时也不能被当成事件选项点掉。"""
        texts = [box(516, 644, "暂时退出", 141, 44)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_event_choice(texts))
        self.assertEqual(task.actions, [])

    RETRY_TEXTS = [box(658, 43, "失败", 234, 130),
                   box(630, 237, "第三章第6关", 281, 53),
                   box(543, 444, "提高球员评分后再来试试吧！", 437, 36),
                   box(572, 695, "返回", 78, 40),
                   box(858, 693, "重新挑战", 143, 45)]

    def test_trial_retries_failed_event_stage(self):
        """2026-11-21 用户截图：失败页只有「返回/重新挑战」，快速比赛点重新挑战。"""
        from src.tasks.TrialTask import TrialTask
        from src.tasks.training.handlers.match import MatchHandlers
        handlers = list(TrialTask.HANDLERS)
        self.assertLess(handlers.index(MatchHandlers.handle_match_retry),
                        handlers.index(MatchHandlers.handle_match_result),
                        "重新挑战必须排在 handle_match_result 之前")
        task = FakeTask(list(self.RETRY_TEXTS))
        self.assertTrue(task.handle_match_retry(task._texts))
        self.assertEqual(task.actions[-1][1], "重新挑战")

    PREP_TEXTS = [box(42, 134, "完成条件", 114, 41),
                  box(92, 211, "两场比赛净胜分总和≥7分", 250, 28),
                  box(92, 250, "两场比赛净胜分总和≥20分", 266, 27),
                  box(740, 319, "VS", 73, 59),
                  box(1259, 756, "开始比赛", 149, 49)]

    def test_trial_starts_event_prep(self):
        """2026-11-21 用户截图：重新挑战后回到赛前准备，只有「开始比赛」。"""
        from src.tasks.TrialTask import TrialTask
        from src.tasks.training.handlers.match import MatchHandlers
        handlers = list(TrialTask.HANDLERS)
        self.assertLess(handlers.index(MatchHandlers.handle_match_start),
                        handlers.index(MatchHandlers.handle_event_choice),
                        "开始比赛必须排在技能/事件 handler 之前")
        task = FakeTask(list(self.PREP_TEXTS))
        self.assertFalse(task.handle_prepare(task._texts))
        self.assertTrue(task.handle_match_start(task._texts))
        self.assertEqual(task.actions[-1][1], "开始比赛")

    BOTH_TEXTS = [box(500, 700, "跳过比赛", 120, 40),
                  box(900, 700, "开始比赛", 120, 40)]

    def test_skip_wins_over_start(self):
        """2026-12-03 实况：新关卡同屏有「跳过比赛 / 开始比赛」，先跳过。"""
        from src.tasks.TrialTask import TrialTask
        from src.tasks.training.handlers.match import MatchHandlers
        handlers = list(TrialTask.HANDLERS)
        self.assertLess(handlers.index(MatchHandlers.handle_prepare),
                        handlers.index(MatchHandlers.handle_match_start),
                        "handle_prepare 必须排在 handle_match_start 前")
        task = FakeTask(list(self.BOTH_TEXTS))
        self.assertFalse(task.handle_match_start(task._texts))
        self.assertTrue(task.handle_prepare(task._texts))
        self.assertEqual(task.actions[-1][1], "跳过比赛")
        task._skip_tries = 1
        self.assertTrue(task.handle_match_start(task._texts))
        self.assertEqual(task.actions[-1][1], "开始比赛")

    def test_retry_only_on_failure_page(self):
        """满星/胜利页也有「重新挑战」，不能盲点再进一局。"""
        win = [box(500, 400, "胜利", 100, 40),
               box(700, 700, "重新挑战", 120, 40)]
        task = FakeTask(list(win))
        self.assertFalse(task.handle_match_retry(task._texts))
        self.assertEqual(task.actions, [])
        fail = [box(500, 400, "失败", 100, 40),
                box(700, 700, "重新挑战", 120, 40)]
        task = FakeTask(list(fail))
        self.assertTrue(task.handle_match_retry(task._texts))
        self.assertEqual(task.actions[-1][1], "重新挑战")


class EventStarPage(unittest.TestCase):
    """活动闯关星数页（2026-11-21 用户截图）。

    页面：`胜利 / 第三章第6关 / 5 行条件 / 返回 / 重新挑战 / 继续`。
    实心金色 = 已获得，灰色 = 未获得；文字过长会换行，所以只数星星。
    """

    TEXTS = [box(657, 46, "胜利", 232, 128),
             box(632, 235, "第三章第6关", 279, 55),
             box(705, 322, "获胜", 143, 57),
             box(548, 396, "两场比赛净胜分总和≥7分", 457, 43),
             box(542, 463, "两场比赛净胜分总和≥20分", 469, 43),
             box(524, 530, "全队中投和三分命中总数≥16", 511, 43),
             box(618, 602, "全队盖帽和抢断总数≥12", 377, 32),
             box(413, 692, "返回", 82, 46),
             box(698, 693, "重新挑战", 147, 45),
             box(1048, 693, "继续", 82, 50)]

    @staticmethod
    def _star(cx, cy, r):
        angles = [-np.pi / 2 + i * np.pi / 5 for i in range(10)]
        radii = [r if i % 2 == 0 else r * 0.58 for i in range(10)]
        return np.array([[cx + rr * np.cos(a), cy + rr * np.sin(a)]
                         for a, rr in zip(angles, radii)], np.int32)

    @classmethod
    def _frame(cls, colors):
        frame = np.full((871, 1548, 3), (235, 245, 250), np.uint8)
        for i, color in enumerate(colors):
            cv2.fillPoly(frame, [cls._star(700, 350 + i * 70, 26)], color)
        return frame

    def test_scan_counts_gold_and_gray_stars(self):
        if cv2 is None:
            self.skipTest("没有 cv2")
        from src.tasks.training.handlers.match import MatchHandlers
        task = MatchHandlers()
        gold = (114, 195, 235)          # 实拍星形填充色（BGR）
        gray = (139, 138, 118)
        self.assertEqual(task.match_stars(self._frame([gold] * 4 + [gray])), (4, 1))
        self.assertEqual(task.match_stars(self._frame([gold] * 5)), (5, 0))

    def test_not_full_retries(self):
        task = FakeTask(list(self.TEXTS))
        task.match_stars = lambda: (4, 1)
        self.assertTrue(task.handle_match_star_result(task._texts))
        self.assertEqual(task.actions[-1][1], "重新挑战")

    def test_full_continues(self):
        task = FakeTask(list(self.TEXTS))
        task.match_stars = lambda: (5, 0)
        self.assertTrue(task.handle_match_star_result(task._texts))
        self.assertEqual(task.actions[-1][1], "继续")

    NEW_TEXTS = [box(622, 44, "胜利", 216, 124),
                 box(596, 219, "第一章第1关", 268, 56),
                 box(664, 359, "☆获胜", 139, 59),
                 box(546, 428, "☆净胜分大于3分(31/3)", 376, 46),
                 box(546, 490, "★净胜分大于6分(31/6)", 376, 46),
                 box(390, 652, "返回", 78, 45),
                 box(660, 655, "重新挑战", 139, 42),
                 box(978, 652, "下一关", 107, 50)]

    def test_new_event_full_3_stars_clicks_next_stage(self):
        """2026-12-03 实况：满星 3/3，推进按钮是「下一关」而不是「继续」。"""
        task = FakeTask(list(self.NEW_TEXTS))
        task.match_stars = lambda: (3, 0)
        self.assertTrue(task.handle_match_star_result(task._texts))
        self.assertEqual(task.actions[-1][1], "下一关")

    def test_new_event_not_full_retries(self):
        task = FakeTask(list(self.NEW_TEXTS))
        task.match_stars = lambda: (2, 1)
        self.assertTrue(task.handle_match_star_result(task._texts))
        self.assertEqual(task.actions[-1][1], "重新挑战")


class FirstClearReward(unittest.TestCase):
    """首通奖励遮罩（2026-12-03 实况）。

    OCR：`首通奖励 / 返回 / 重新挑战 / 下一关 / 点击任意区域关闭`。
    中间奖品图标可交互，只能点底部提示文字。
    """

    TEXTS = [box(631, 135, "首通奖励", 200, 57),
             box(390, 654, "返回", 78, 43),
             box(658, 657, "重新挑战", 141, 40),
             box(980, 657, "下一关", 104, 43),
             box(631, 758, "点击任意区域关闭", 198, 30)]

    def test_clicks_hint_text_not_center(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_first_clear_reward(task._texts))
        self.assertEqual(task.actions[-1][1], "点击任意区域关闭")
        self.assertEqual((task.actions[-1][2], task.actions[-1][3]), (730, 773))

    def test_handler_runs_before_star_page(self):
        from src.tasks.TrialTask import TrialTask
        from src.tasks.training.handlers.match import MatchHandlers
        handlers = list(TrialTask.HANDLERS)
        self.assertLess(handlers.index(MatchHandlers.handle_first_clear_reward),
                        handlers.index(MatchHandlers.handle_match_star_result))


class DrawMatchResult(unittest.TestCase):
    """平局结算页（2026-11-22 用户截图）：21:21 + 统计表 + 下一步。"""

    TEXTS = [box(414, 50, "21", 204, 134),
             box(657, 46, "平局", 232, 128),
             box(937, 54, "21", 180, 127),
             box(600, 300, "得分", 80, 30),
             box(700, 300, "篮板", 80, 30),
             box(800, 300, "助攻", 80, 30),
             box(900, 900, "下一步", 100, 40)]

    def test_draw_clicks_next(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task.actions[-1][1], "下一步")


class PrepareVictoryConfirm(unittest.TestCase):
    """2026-12-15 全国大赛实跑：跳过比赛后出现「赛前准备 / 胜利 / 确认」战力预测页。

    旧判据被「胜利」大字认成比赛结算页，handle_match_result 等 3 秒找不到控件
    后 blind_fallback 停任务；这页实际要点右下「确认」继续。
    """

    TEXTS = [box(151, 39, "赛前准备", 151, 50),
             box(670, 28, "胜利", 258, 148),
             box(736, 222, "胜利", 129, 73),
             box(1335, 781, "确认", 85, 51)]

    def test_classified_as_prepare_not_match_result(self):
        from src.tasks.training.pages import classify_page
        task = FakeTask(list(self.TEXTS))
        page, candidates = classify_page(task, task._texts)
        self.assertEqual(page, "prepare")
        self.assertEqual(candidates, ("prepare",))

    def test_match_result_lets_prepare_through(self):
        task = FakeTask(list(self.TEXTS))
        self.assertFalse(task.handle_match_result(task._texts))
        self.assertEqual(task.actions, [])

    def test_prepare_clicks_confirm(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_prepare(task._texts))
        self.assertEqual(task.actions[-1][1], "确认")


class TrialSkipTransition(unittest.TestCase):
    """2026-12-28 试炼赛刷第三章第6关：跳过比赛后的转场残影与胜利横幅。

    现场（logs/ok-script.log 10:37:30 / 10:46:07 / 10:48:55）：
    1. 点「跳过比赛」成功后，黑场转场中（约 1.2~3.0s）会透出赛前准备背景残影
       （赛前准备 + 跳过比赛 + 开始比赛，常带 NBA / 胜利S，有时已透出右下「跳过」）。
    2. 残影里 handle_match_start 见 _skip_tries=1 误点背景「开始比赛」，置上
       _match_intro_at；随后纯「胜利 + 跳过」横幅出来，handle_in_match 排在
       handle_match_result 前面，每拍点左下角 ▶▶ 卡 90 秒，星数页也被抢点。
    3. 横幅「跳过」（1600x900 中心 1331,803）与赛前页「开始比赛」（中心 1378,805）
       位置重叠：背景残影还没退干净时不能提前点右下「跳过」，必须等干净横幅。
    4. 真跳不过（未通关支援未配 / 人数未满）从未离开赛前页，一直停在原页，
       确认窗过后仍须正常降级点「开始比赛」。
    """

    # 坐标按现场 1600x900 OCR 等比 ×1.2 到 1920x1080（FakeTask 画布）
    PURE_BANNER = [
        box(198, 120, "1", 24, 40),
        box(810, 278, "胜利", 824, 551),
        box(1547, 936, "跳过", 101, 55),
    ]
    GHOST_WITH_SKIP = [
        box(162, 46, "赛前准备", 173, 60),
        box(173, 120, "挑战情况口", 171, 38),
        box(887, 301, "胜利S", 148, 89),
        box(1063, 403, "SS", 44, 44),
        box(910, 620, "VS", 101, 82),
        box(1093, 938, "跳过比赛", 187, 55),
        box(1547, 936, "跳过", 101, 55),
    ]
    GHOST_NO_SKIP = [
        box(162, 46, "赛前准备", 173, 60),
        box(173, 120, "挑战情况", 171, 38),
        box(700, 160, "NBA", 120, 50),
        box(92, 318, "首发", 115, 65),
        box(593, 319, "48281", 156, 61),
        box(887, 403, "VS", 101, 82),
        box(263, 414, "控卫", 40, 23),
        box(1093, 938, "跳过比赛", 187, 55),
        box(1562, 938, "开始比赛", 180, 56),
    ]
    FULL_PREP = [
        box(162, 46, "赛前准备", 173, 60),
        box(173, 120, "挑战情况", 171, 38),
        box(92, 318, "首发", 115, 65),
        box(90, 566, "二队", 115, 66),
        box(910, 620, "VS", 101, 82),
        box(146, 947, "清空", 91, 49),
        box(1093, 938, "跳过比赛", 187, 55),
        box(1562, 938, "开始比赛", 180, 56),
    ] + [box(200 + i * 120, 414, name, 40, 23)
         for i, name in enumerate(("控卫", "分卫", "小前", "大前", "中锋",
                                   "控卫", "分卫", "小前", "大前", "中锋"))]
    BLOCKED_PREP = FULL_PREP + [
        box(600, 510, "请配置完成所有队伍的支援效果！", 578, 30)]
    SUPPORT_PANEL = [
        box(200, 40, "支援效果选择", 200, 50),
        box(100, 200, "弱化增强", 120, 40),
        box(100, 300, "每支队伍必须各配置1个支援效果", 380, 32),
        box(1335, 781, "确认", 85, 51),
        box(1093, 938, "跳过比赛", 187, 55),
        box(1562, 938, "开始比赛", 180, 56),
    ]

    @staticmethod
    def _fake(texts):
        task = FakeTask(list(texts))
        task.sleep = lambda *a, **k: None
        task.blind_fallback = lambda *a, **k: None
        task.ensure_speed = lambda *a, **k: False
        return task

    def test_pure_banner_not_eaten_by_in_match(self):
        """纯胜利横幅 + 残留 _match_intro_at：handle_in_match 让路，结算 handler 点跳过。"""
        from src.tasks.training.handlers.match import MatchHandlers

        task = self._fake(self.PURE_BANNER)
        task._match_intro_at = time.monotonic()
        self.assertFalse(task.handle_in_match(task._texts))
        self.assertEqual(task.actions, [])
        self.assertEqual(task._match_intro_at, 0.0)
        self.assertFalse(task.handle_match_intro(task._texts))
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task.actions, [("click_box", "跳过", 1597, 963)])
        self.assertEqual(task._match_intro_at, 0.0)

        # 顺序表扫描时第一个认领的必须是 handle_match_result（TrainingTask 顺序）
        from src.tasks.TrainingTask import TrainingTask
        task2 = self._fake(self.PURE_BANNER)
        task2._match_intro_at = time.monotonic()
        hit = None
        for handler in TrainingTask.HANDLERS:
            if handler in (MatchHandlers.handle_skill_select,
                           MatchHandlers.handle_event_choice):
                continue
            if handler(task2, task2._texts):
                hit = handler.__name__
                break
        self.assertEqual(hit, "handle_match_result")
        self.assertEqual(task2.actions, [("click_box", "跳过", 1597, 963)])

    def test_ghost_with_skip_waits_and_clicks_nothing(self):
        """残影里已透出右下「跳过」，但赛前按钮还在：所有 handler 零点击、安静等干净横幅。"""
        from src.tasks.training.pages import is_page

        task = self._fake(self.GHOST_WITH_SKIP)
        task._skip_tries = 1
        task._skip_requested_at = time.monotonic()
        task._match_intro_at = time.monotonic()
        self.assertFalse(is_page(task, task._texts, "prepare"))
        for fn in (task.handle_in_match, task.handle_match_intro,
                   task.handle_prepare, task.handle_match_start,
                   task.handle_match_result, task.handle_event_choice):
            self.assertFalse(fn(task._texts), f"{fn.__name__} 不该在残影帧认领")
        self.assertEqual(task.actions, [])

    def test_ghost_without_skip_not_started_during_confirm(self):
        """跳过确认窗内，转场残影里的「开始比赛」不是真跳不过，不能点。"""
        task = self._fake(self.GHOST_NO_SKIP)
        task._skip_tries = 1
        task._skip_requested_at = time.monotonic()
        self.assertFalse(task.handle_prepare(task._texts))
        self.assertFalse(task.handle_match_start(task._texts))
        self.assertEqual(task.actions, [])

    def test_confirm_window_prepare_no_repeat_skip_when_flag_reset(self):
        """确认窗内即使 _skip_tries 被其它过场 handler 清回 0，也不重复点残影「跳过比赛」。"""
        texts = [box(162, 46, "赛前准备", 173, 60),
                 box(1093, 938, "跳过比赛", 187, 55)]
        task = self._fake(texts)
        task._skip_tries = 0
        task._skip_requested_at = time.monotonic()
        self.assertFalse(task.handle_prepare(task._texts))
        self.assertEqual(task.actions, [])

    def test_real_skip_blocked_falls_back_to_start_after_window(self):
        """真跳不过一直停在赛前页：确认窗内不乱点，确认窗过后正常降级点开始比赛。"""
        task = self._fake(self.BLOCKED_PREP)
        task._skip_tries = 1
        task._skip_requested_at = time.monotonic()
        self.assertFalse(task.handle_match_start(task._texts))
        self.assertEqual(task.actions, [])

        task._skip_requested_at = (time.monotonic()
                                   - task.SKIP_CONFIRM_SECONDS - 0.5)
        self.assertTrue(task.handle_match_start(task._texts))
        self.assertEqual(task.actions[-1][1], "开始比赛")
        self.assertEqual(task._skip_requested_at, 0.0)

    def test_support_panel_not_blocked_by_confirm_window(self):
        """「支援效果选择」面板是降级开赛中间页，点开始比赛不被确认窗拦。"""
        task = self._fake(self.SUPPORT_PANEL)
        task._skip_tries = 1
        task._skip_requested_at = time.monotonic()
        self.assertTrue(task.handle_match_start(task._texts))
        self.assertEqual(task.actions[-1][1], "开始比赛")

    def test_intro_at_cleared_on_legacy_result_and_star_full(self):
        """点掉胜利横幅跳过、星数页满星继续时，都要清掉上一局 _match_intro_at。"""
        task = self._fake(VictorySkipAnimation.TEXTS)
        task._match_intro_at = time.monotonic()
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task._match_intro_at, 0.0)

        star = self._fake(EventStarPage.TEXTS)
        star.match_stars = lambda: (5, 0)
        star._match_intro_at = time.monotonic()
        self.assertTrue(star.handle_match_star_result(star._texts))
        self.assertEqual(star.actions[-1][1], "继续")
        self.assertEqual(star._match_intro_at, 0.0)

    def test_top_right_story_skip_is_not_win_banner(self):
        """右上角剧情「跳过」（cy≈0.13）不算胜利横幅跳过。"""
        from src.tasks.training.pages import win_banner_skip

        texts = [box(1560, 115, "跳过", 100, 44),
                 box(400, 300, "比赛胜利后触发剧情台词", 300, 40)]
        task = self._fake(texts)
        self.assertIsNone(win_banner_skip(task, task._texts))

    def test_clean_banner_not_delayed_by_skip_confirm_window(self):
        """跳过确认窗内出现干净胜利横幅（无赛前残影）：立即点跳过，不等窗口结束。"""
        from src.tasks.training.pages import skip_transition_waiting

        task = self._fake(self.PURE_BANNER)
        task._skip_tries = 1
        task._skip_requested_at = time.monotonic()
        self.assertFalse(skip_transition_waiting(task, task._texts))
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task.actions, [("click_box", "跳过", 1597, 963)])
        self.assertEqual(task._skip_requested_at, 0.0)

        ghost = self._fake(self.GHOST_NO_SKIP)
        ghost._skip_requested_at = time.monotonic()
        self.assertTrue(skip_transition_waiting(ghost, ghost._texts))

    def test_trial_run_end_to_end_transition(self):
        """用 TrialTask.run 真循环跑现场序列：点一次跳过 → 两类残影 → 纯横幅 → 星数页。"""
        from src.tasks.TrialTask import TrialTask
        from tools.check_handlers import _FakeExecutor

        star_page = list(EventStarPage.TEXTS)

        class ScriptedTrial(TrialTask):
            width = 1920
            height = 1080

            def __init__(self, script):
                self._executor = _FakeExecutor(
                    np.zeros((1080, 1920, 3), dtype=np.uint8))
                self.config = {
                    "比赛日处理": "自动（先跳过，跳不了就进比赛加速）",
                    "比赛内自动选技能和事件": True,
                    "空闲等待(秒)": 0,
                }
                self.name = "试炼赛"
                self.info = {}
                self.actions = []
                self.logs = []
                self.script = [list(frame) for frame in script]
                self._run_enabled = True
                self.init_match_state()
                self._in_match = False
                self._repeat_sig = None
                self._repeat_count = 0
                self._mute_sig = None
                self._mute_ticks = 0
                self._steps = 0
                self._page_id = None
                self._result_wait_since = 0.0
                self._tap_count = 0
                self._max_steps = len(self.script)
                self._tap_sig = None
                self._tap_step = -99

            @property
            def enabled(self):
                return self._run_enabled

            @enabled.setter
            def enabled(self, value):
                self._run_enabled = value

            def begin_attempt(self):
                pass

            def apply_user_idle_wait(self, *a, **k):
                pass

            def is_lobby_subpage(self, *a, **k):
                return False

            def is_loading(self, *a, **k):
                return False

            def ensure_speed(self, *a, **k):
                return False

            def match_stars(self, frame=None):
                return (4, 1)

            def sleep(self, *a, **k):
                pass

            def dump_debug_once(self, *a, **k):
                pass

            def dump_debug(self, *a, **k):
                pass

            def click_box(self, b, **kwargs):
                self.actions.append(
                    ("click_box", b.name.strip(),
                     int(b.x + b.width / 2), int(b.y + b.height / 2)))

            def click(self, x=-1, y=-1, **kwargs):
                self.actions.append(("click", int(x), int(y)))

            def log_info(self, msg, **kwargs):
                self.logs.append(str(msg))

            log_debug = log_info
            log_warning = log_info
            log_error = log_info

            def _ocr_region(self, *a, **k):
                if len(self.script) > 1:
                    return list(self.script.pop(0))
                return list(self.script[0])

        task = ScriptedTrial([
            self.FULL_PREP, self.GHOST_NO_SKIP, self.GHOST_WITH_SKIP,
            self.PURE_BANNER, star_page,
        ])
        result = task.run()
        self.assertEqual(result["stopped"], "max_steps")
        self.assertEqual(task.actions, [
            ("click_box", "跳过比赛", 1186, 965),
            ("click_box", "跳过", 1597, 963),
            ("click_box", "重新挑战", 771, 715),
        ], f"实际动作流水：{task.actions}；日志：{task.logs[-8:]}")
        self.assertEqual(task._match_intro_at, 0.0)


class NationalCupTapCounter(unittest.TestCase):
    """2026-12-15 全国大赛实跑：每局 MVP 页的「点击屏幕继续」第 4 次触发停任务。

    NationalCupTask 自己写 play_round/tick 循环，原来不递增 _steps 也不写 _page_id，
    tap_hint_advance 的「相邻拍」判定永远成立 → 整个 run 内各局 MVP 共用同一计数。
    """

    MVP = [box(543, 135, "MVP", 594, 357),
           box(1134, 284, "百目鬼", 263, 107),
           box(717, 455, "得分", 92, 58),
           box(878, 458, "篮板", 92, 50),
           box(997, 458, "成功防守", 173, 50),
           box(1196, 458, "助攻", 92, 50),
           box(1356, 458, "盖帽", 91, 51),
           box(722, 828, "点击屏幕继续", 160, 32)]
    OTHER = [box(760, 20, "第1周 星期一", 300, 40)]

    @staticmethod
    def _task():
        from src.tasks.NationalCupTask import NationalCupTask
        from src.tasks.training.handlers.match import MatchHandlers
        from tools.check_handlers import _FakeExecutor

        class Cup(NationalCupTask):

            def __init__(self):
                self._executor = _FakeExecutor(np.zeros((900, 1600, 3), dtype=np.uint8))
                self.config = {}
                self.actions = []
                self.logs = []
                self.info = {}
                self.name = "cup"
                self._texts = []
                self.init_match_state()
                self._pages = []
                self._started = False
                self._left_stage_list = False
                self._challenge_clicks = 0
                self._in_match = False
                self._steps = 0
                self._page_id = None
                self._result_wait_since = 0.0
                self._reset_tap_state()
                self.HANDLERS = (MatchHandlers.handle_tap_to_continue,)

            def click_box(self, b, **kwargs):
                self.actions.append(("click_box", b.name))

            def click(self, x=-1, y=-1, **kwargs):
                self.actions.append(("click", int(x), int(y)))

            def sleep(self, *args, **kwargs):
                pass

            def log_info(self, msg, **kwargs):
                self.logs.append(str(msg))

            log_debug = log_info
            log_warning = log_info
            log_error = log_info

            def _ocr_region(self, *args, **kwargs):
                return list(self._texts)

        return Cup()

    def test_fourth_mvp_still_clicks(self):
        cup = self._task()
        for i in range(4):
            page, acted = cup.tick(list(self.MVP))
            self.assertEqual(page, "match_result")
            self.assertTrue(acted, f"第 {i + 1} 个 MVP 应该点提示")
            self.assertEqual(cup.actions[-1], ("click_box", "点击屏幕继续"))
            cup.tick(list(self.OTHER))
        self.assertEqual(cup._steps, 8)
        self.assertEqual(cup._page_id, None)

    def test_hitting_other_handler_resets_leave_states(self):
        cup = self._task()
        cup._result_wait_since = 12.5
        cup.tick(list(self.MVP))
        self.assertEqual(cup._result_wait_since, 0.0)


class SettlementWithoutNextText(unittest.TestCase):
    """比赛结算弹层（2026-12-08 实拍）：OCR 漏读「下一步」时点底部黄色按钮。

    实拍 1463x823：`结算 / 获得 / 零用钱70`，白字黄底的「下一步」没被 OCR 读出。
    旧逻辑直接 blind_fallback 停任务；现在按像素找底部居中的黄色大按钮。
    """

    TEXTS = [box(690, 168, "结算", 120, 60),
             box(330, 280, "获得", 80, 40),
             box(640, 290, "零用钱70", 120, 40)]

    def test_classified_without_title_text(self):
        """「结算」被读成「十」时，靠奖励行 + 底部黄色按钮仍认成 match_result。"""
        from src.tasks.training.pages import classify_page
        task = FakeTask([box(330, 280, "获得", 80, 40),
                         box(640, 290, "零用钱70", 120, 40)])
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.rectangle(frame, (743, 868), (1173, 945), (0, 200, 255), -1)
        task._executor.frame = frame
        self.assertEqual(classify_page(task, task._texts)[0], "match_result")

    def test_handler_clicks_without_title_text(self):
        """标题漏读时 handler 也要认领这一页并点「下一步」位置。"""
        task = FakeTask([box(330, 280, "获得", 80, 40),
                         box(640, 290, "零用钱70", 120, 40)])
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.rectangle(frame, (743, 868), (1173, 945), (0, 200, 255), -1)
        task._executor.frame = frame
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task.actions[-1][0], "click")

    def test_clicks_bottom_yellow_button(self):
        task = FakeTask(list(self.TEXTS))
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.rectangle(frame, (743, 868), (1173, 945), (0, 200, 255), -1)
        task._executor.frame = frame
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task.actions[-1][0], "click")
        self.assertLessEqual(abs(task.actions[-1][1] - 958), 3)
        self.assertLessEqual(abs(task.actions[-1][2] - 907), 3)


class VictorySkipAnimation(unittest.TestCase):
    """2026-12-07 新页面：整屏「胜利」大字 + 右下角「跳过」。"""

    TEXTS = [box(549, 356, "胜利", 656, 170),
             box(1180, 713, "跳过", 76, 43)]

    def test_clicks_skip_not_center(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task.actions[-1][1], "跳过")


class GoalAchievedHintClick(unittest.TestCase):
    """目标达成/奖励页：点「点击屏幕继续」文字本身（0.975h 那条是误判，2026-12-08）。"""

    TEXTS = [box(690, 60, "目标达成", 200, 80),
             box(650, 480, "获得奖励", 180, 60),
             box(640, 550, "两项推荐属性+15，技能x1", 300, 50),
             box(850, 1005, "点击屏幕继续", 220, 31)]

    def test_clicks_hint_text(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "点击屏幕继续")
        self.assertLessEqual(abs(task.actions[-1][2] - 960), 3)
        self.assertLessEqual(abs(task.actions[-1][3] - 1020), 3)

    def test_popup_hint_clicks_text(self):
        """handle_popup 走的共享 tap_hint_advance 也点文字本身。"""
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.tap_hint_advance(task._texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "点击屏幕继续")

    def test_popup_hint_retries_before_fallback(self):
        """点击被吞时第二拍再点一次，不要立刻走停任务兜底。"""
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.tap_hint_advance(task._texts))
        self.assertTrue(task.tap_hint_advance(task._texts))
        self.assertEqual(task.actions[-1][0], "click_box")


class AffectionUpCutsceneHint(unittest.TestCase):
    """2026-12-09 实跑：好感度升级 8→9 的过场提示是「点击任意区域继续」。

    旧判据只认「点击屏幕继续」→ `_is_popup` 不命中 → 整页落进 unknown 兜底，
    连点背景字「解锁采访剧情」10 拍后停任务。这行提示文字本身可点，点它就推进。
    """

    TEXTS = [box(560, 170, "好感度升级", 220, 60),
             box(500, 330, "解锁采访剧情", 260, 40),
             box(600, 760, "点击任意区域继续", 260, 40)]

    def test_classified_as_popup(self):
        from src.tasks.training.pages import classify_page
        task = FakeTask(list(self.TEXTS))
        self.assertEqual(classify_page(task, task._texts)[0], "popup")

    def test_popup_clicks_variant_hint(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_popup(task._texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "点击任意区域继续")

    def test_retries_three_ticks_then_fallback(self):
        """点击被吞最多给 3 拍；第 4 拍还在 = 真卡住，存证停。

        3 拍是用户 2026-12-10 定的上限：识别不到靠多拍没用。
        """
        task = FakeTask(list(self.TEXTS))
        seen = []
        task.blind_fallback = lambda texts, tag, finder=None: seen.append(tag)
        for extra in ("★", "4", "5"):
            self.assertTrue(task.tap_hint_advance(task._texts))
            self.assertEqual(task.actions[-1][0], "click_box")
            task._texts = list(self.TEXTS) + [box(320, 500, extra, 30, 30)]
        self.assertTrue(task.tap_hint_advance(task._texts))
        self.assertEqual(seen, ["tap_no_advance"])

    def test_page_change_resets_count(self):
        """换了弹层就重新给两次点击机会（2026-12-10 新目标弹层实跑）。

        同一局连续三处「点击屏幕继续」：目标详情 → 技能三选一确认 → 新目标。
        旧 key 只看提示词，第三处一次都没点就被 blind_fallback 停任务；
        页面分类变了必须重置计数。
        """
        task = FakeTask(list(self.TEXTS))
        seen = []
        task.blind_fallback = lambda texts, tag, finder=None: seen.append(tag)
        task._page_id = "match_result"
        self.assertTrue(task.tap_hint_advance(task._texts))
        self.assertTrue(task.tap_hint_advance(task._texts))
        task._page_id = "popup"           # 新弹层，提示词相同
        self.assertTrue(task.tap_hint_advance(task._texts))
        self.assertEqual(seen, [])
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "点击任意区域继续")

    def test_gap_resets_count(self):
        """隔了别的画面再遇到同一提示词，重新给两次点击机会（2026-12-10 实跑）。

        01:01 的新目标弹层点过两下，4 分钟后 01:05 又弹一个同类弹层，页面分类
        同为 popup。旧计数跨了几百拍仍算第 3 拍，新弹层一次没点就被判死。
        """
        task = FakeTask(list(self.TEXTS))
        seen = []
        task.blind_fallback = lambda texts, tag, finder=None: seen.append(tag)
        task._steps = 1
        self.assertTrue(task.tap_hint_advance(task._texts))
        task._steps = 2
        self.assertTrue(task.tap_hint_advance(task._texts))
        task._steps = 60                  # 中间已经跑过别的页面
        self.assertTrue(task.tap_hint_advance(task._texts))
        self.assertEqual(seen, [])
        self.assertEqual(task.actions[-1][0], "click_box")


class FishingGroundSettle(unittest.TestCase):
    """2026-12-10 实跑三局：钓鱼场第一拍点卡 + 「确定」都白点（卡片还在滑入）。"""

    TEXTS = [box(640, 100, "请选择1个钓鱼场", 300, 50),
             box(300, 300, "家门口的小溪", 240, 60),
             box(640, 300, "普通的钓鱼场", 240, 60),
             box(980, 300, "专业的钓鱼场", 240, 60),
             box(300, 560, "0", 60, 40),
             box(640, 560, "10", 60, 40),
             box(980, 560, "20", 60, 40),
             box(640, 900, "确定", 120, 50)]

    def test_first_tick_only_observes(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_fishing_ground(task._texts))
        self.assertEqual(task.actions, [])

    def test_second_tick_clicks_card_and_confirm(self):
        task = FakeTask(list(self.TEXTS))
        task.handle_fishing_ground(task._texts)
        task.actions.clear()
        self.assertTrue(task.handle_fishing_ground(task._texts))
        names = [a[0] for a in task.actions]
        self.assertIn("click", names)
        self.assertIn("click_box", names)

    def test_waits_while_card_is_sliding(self):
        """卡片纵向滑入：y 每拍在变就继续等，停稳后才点（2026-12-10 14:51 实跑）。"""
        task = FakeTask(list(self.TEXTS))
        task.handle_fishing_ground(task._texts)        # 第一拍只记位置
        task.actions.clear()
        sliding = [t if t.name != "专业的钓鱼场"
                   else box(980, 340, "专业的钓鱼场", 240, 60)
                   for t in self.TEXTS]
        self.assertTrue(task.handle_fishing_ground(sliding))
        self.assertEqual(task.actions, [])             # y 还在变 → 不点
        self.assertTrue(task.handle_fishing_ground(sliding))
        self.assertIn("click", [a[0] for a in task.actions])


class FishingResultAdvance(unittest.TestCase):
    """2026-12-10 14:30 实跑：钓鱼成功结算页必须有自己的 handler。

    这页原来只凭「点击屏幕继续」归成 popup，交给通用兜底；跨局计数误判时
    一拍没点就停任务（logs/1210-142841_第2局_佐久间雨乃/debug/
    1210-143030_tap_no_advance_miss）。
    """

    TEXTS = [box(580, 139, "成功", 233, 137),
             box(585, 430, "小鱼也是鱼", 291, 72),
             box(537, 539, "钓鱼不是只为结果，而是享受过程", 475, 36),
             box(601, 652, "点击屏幕继续", 258, 48)]

    def test_classified_as_fishing_result_not_popup(self):
        from src.tasks.training.pages import classify_page
        task = FakeTask(list(self.TEXTS))
        self.assertEqual(classify_page(task, task._texts)[0], "fishing_result")

    def test_clicks_hint_text(self):
        task = FakeTask(list(self.TEXTS))
        self.assertTrue(task.handle_fishing_result(task._texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "点击屏幕继续")

    def test_hint_missing_clicks_measured_point(self):
        """提示文字 OCR 漏读时，页面已由独有文案确认 → 按实测坐标点。"""
        task = FakeTask([box(580, 139, "大成功", 233, 137),
                         box(585, 430, "满载而归！", 291, 72)])
        self.assertTrue(task.handle_fishing_result(task._texts))
        self.assertEqual(task.actions[-1][0], "click")
        self.assertLessEqual(abs(task.actions[-1][1] - 960), 3)
        self.assertLessEqual(abs(task.actions[-1][2] - 886), 3)


class DumpDebugOnceArrayFrame(unittest.TestCase):
    """`_tick_frame` 是 numpy 数组，dump_debug_once 不能用 `or` 判真假。

    2026-12-08 实跑（目标达成页）：blind_fallback → dump_debug_once 抛
    ValueError: truth value of an array is ambiguous，存证/重读兜底直接崩掉。
    """

    def test_array_tick_frame_is_not_truth_tested(self):
        texts = [box(300, 300, "获得", 80, 40)]
        task = FakeTask(texts)
        tick = np.zeros((10, 10, 3), dtype=np.uint8)
        task._tick_frame = tick
        seen = {}

        class Sink:
            def dump_debug(self, texts, tag, frame=None, **kwargs):
                seen["frame"] = frame
                return None

        task._evidence = Sink()
        task._debug_dumped = set()
        self.assertIsNone(task.dump_debug_once(texts, "unit"))
        self.assertIs(seen["frame"], tick)


class GoalTransitionWait(unittest.TestCase):
    """结算/胜利转场页：推进控件晚 1~2 秒出现，先等，不能立刻停任务（2026-12-08）。"""

    TEXTS = [box(700, 100, "目标达成", 200, 50),
             box(600, 300, "今天 赢得与白鸟学园的比赛", 400, 40)]
    SCOREBOARD = [box(400, 50, "31", 100, 60),
                  box(600, 50, "胜利", 200, 60),
                  box(850, 50, "25", 100, 60),
                  box(1100, 50, "MVP", 100, 40)]

    def test_first_tick_waits(self):
        task = FakeTask(list(self.TEXTS))
        task.blind_fallback = lambda *a, **k: self.fail("不应立刻走兜底")
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertIn("结算转场：等推进控件出现", task.logs)

    def test_scoreboard_waits(self):
        """比分板（31 胜利 25）也是转场页，不能一帧没有「下一步」就停。"""
        task = FakeTask(list(self.SCOREBOARD))
        task.blind_fallback = lambda *a, **k: self.fail("不应立刻走兜底")
        self.assertTrue(task.handle_match_result(task._texts))
        self.assertIn("结算转场：等推进控件出现", task.logs)


class BoostTrainingClicks(unittest.TestCase):
    """加强训练：按 收益×成功率 的期望值选卡，再点「确定」（2026-10-26 用户口径）。"""

    CARDS = [
        box(746, 125, "请选择一种加强训练", 426, 54),
        box(654, 256, "100%", 126, 58),
        box(1146, 256, "80%", 100, 58),
        box(674, 379, "+12", 94, 50),
        box(1152, 377, "+36", 92, 52),
        box(906, 874, "确定", 98, 51),
    ]

    def test_picks_right_card_when_ev_higher(self):
        task = FakeTask(list(self.CARDS))
        self.assertTrue(tick_boost(task, list(self.CARDS)))
        self.assertEqual(task.actions[0], ("click", 1196, 540))   # 80%/+36 = 28.8 > 12，点卡片正中
        self.assertTrue(any(a[0] == "click_box" and a[1] == "确定" for a in task.actions))

    def test_picks_left_card_when_ev_higher(self):
        texts = [
            box(746, 125, "请选择一种加强训练", 426, 54),
            box(654, 256, "100%", 126, 58),
            box(1146, 256, "80%", 100, 58),
            box(674, 379, "+50", 94, 50),
            box(1152, 377, "+30", 92, 52),
            box(906, 874, "确定", 98, 51),
        ]
        task = FakeTask(texts)
        self.assertTrue(tick_boost(task, texts))
        self.assertEqual(task.actions[0], ("click", 717, 540))    # 100%/+50 = 50 > 24

    # 2026-11-08 实跑三张卡（logs/unknown/1108-101106_boost_gain_missing_s308）：
    # 左 100%/+48（浅蓝底白字，整帧 OCR 两条都漏）/ 中 100%/+78 / 右 80%/+102
    # 卡心 x 按截图取 0.25 / 0.50 / 0.75（1549 宽 → 1920 宽同比例）。
    THREE_CARDS_LEFT_GAIN_MISSING = [
        box(600, 200, "加强训练", 720, 50),
        box(420, 208, "100%", 120, 45),
        box(900, 210, "100%", 120, 40),
        box(1380, 207, "80%", 120, 46),
        box(900, 304, "+78", 75, 42),
        box(900, 485, "+78", 82, 48),
        box(1380, 304, "+102", 97, 40),
        box(1380, 490, "+102", 103, 40),
        box(900, 900, "确定", 200, 60),
    ]

    def test_boost_missing_gain_excludes_card_not_percent_fallback(self):
        """收益漏读的卡不参与打分：**永不**拿「100%」当「+100」。

        旧兜底（成功率当收益）会让左卡 100%×100=100 分顶到最高 → 选了期望最低的
        左卡（用户当场看到「3 选 1 选了左边蓝卡」）。现在等满 MAX 拍后只在
        读全的卡里选：80%/+102=81.6 > 100%/+78=78。
        """
        texts = list(self.THREE_CARDS_LEFT_GAIN_MISSING)
        task = FakeTask(texts)
        task.dump_unknown = lambda *a, **k: None
        task._boost_gain_reread = lambda cx: None          # 重读也没救回来
        for _ in range(4):                                  # 头一拍 + 等满 MAX 拍
            task.handle_boost_training(texts)
        task.actions.clear()
        self.assertTrue(task.handle_boost_training(texts))
        self.assertIn("选 80%/+102", "".join(task.logs))
        self.assertEqual(task.actions[0], ("click", 1440, 540))

    def test_boost_gain_reread_recovers_missing_card(self):
        """缺收益的卡先裁卡面重读：左卡 +90 读回来（100%/+90=90）就该选它。"""
        texts = list(self.THREE_CARDS_LEFT_GAIN_MISSING)
        task = FakeTask(texts)
        task.dump_unknown = lambda *a, **k: None
        task._boost_gain_reread = lambda cx: box(
            int(cx * task.width) - 10, 300, "+90", 20, 40)
        self.assertTrue(tick_boost(task, texts))
        self.assertIn("0.25:+90", "".join(task.logs))     # 重读结果聚进了左卡这一列
        self.assertIn("选 100%/+90", "".join(task.logs))
        self.assertEqual(task.actions[0], ("click", 480, 540))

    def test_boost_all_gains_missing_falls_back_to_rate(self):
        """收益一张都读不到：按成功率选（同分布下成功率高的期望更高）。"""
        texts = [box(600, 200, "加强训练", 720, 50),
                 box(420, 208, "80%", 120, 45),
                 box(900, 210, "100%", 120, 40),
                 box(1380, 207, "90%", 120, 46),
                 box(900, 900, "确定", 200, 60)]
        task = FakeTask(texts)
        task.dump_unknown = lambda *a, **k: None
        task._boost_gain_reread = lambda cx: None
        for _ in range(4):
            task.handle_boost_training(texts)
        task.actions.clear()
        self.assertTrue(task.handle_boost_training(texts))
        self.assertIn("按成功率选 100%", "".join(task.logs))
        self.assertEqual(task.actions[0], ("click", 960, 540))


class StoryArrowClicks(unittest.TestCase):
    """剧情页一次只点一下，重试交给主循环（2026-10-26 用户观察）。

    旧实现无条件连点 3 下，对话一下就能推进时，第 2、3 下会点在空处或下一层 UI 上。
    """

    DIALOG = "训练辛苦了，尝试一下最新的特殊训练吧，大家都等着你"

    def test_clicks_once_per_tick(self):
        task = FakeTask([box(400, 850, self.DIALOG, 900, 50)])
        self.assertTrue(task.handle_story_arrow(task._texts))
        self.assertEqual(len(task.actions), 1)


class StoryCardPopup(unittest.TestCase):
    """球星卡生效的剧情页（2026-12-08 实拍）：台词带数字，event_choice 必须让位。"""

    TEXTS = [box(40, 12, "第3周", 120, 40),
             box(190, 12, "星期四", 130, 40),
             box(60, 160, "剧本事件", 150, 40),
             box(80, 190, "训练等级提升", 190, 40),
             box(560, 170, "球星卡生效", 260, 60),
             box(300, 690, "运控训练的等级增加至2", 520, 45)]

    def _task(self):
        task = FakeTask(list(self.TEXTS))
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        cv2.rectangle(frame, (1750, 950), (1810, 1010), (255, 255, 255), -1)
        task._executor.frame = frame
        return task

    def test_classified_as_story_arrow(self):
        from src.tasks.training.pages import classify_page
        task = self._task()
        self.assertEqual(classify_page(task, task._texts)[0], "story_arrow")

    def test_event_choice_yields(self):
        from src.tasks.training import page_signatures
        task = self._task()
        self.assertTrue(page_signatures.page_is_other(task, task._texts, "event_choice"))

    def test_handler_advances(self):
        task = self._task()
        self.assertTrue(task.handle_story_arrow(task._texts))
        self.assertEqual(task.actions[-1][0], "click")


class OcrTraditionalNormalization(unittest.TestCase):
    """PP-OCRv6 在 960/1280 会输出繁体；BaseGirlsTask 统一 t2s（2026-12-08）。"""

    def test_simplify_texts(self):
        task = FakeTask([])
        boxes = [box(0, 0, "決定", 60, 30),
                 box(100, 0, "贏得比赛", 120, 30),
                 box(300, 0, "投射", 60, 30)]
        task._simplify_texts(boxes)
        self.assertEqual([b.name for b in boxes],
                         ["决定", "赢得比赛", "投射"])


class StuckTakeover(unittest.TestCase):
    """卡住 → **立刻接管**（2026-11-04 用户口径，两条判据都要）。

    ① `点击无响应判定(秒)`（默认 3）：界面指纹超过 3 秒没变、而且这段时间里点过；
    ② `单日最大点击数`（默认 50）：同一天点击超过 50 下、日期还没更新。
    两条都走 `flow.stuck_takeover`：存证 + 清当天拦路标记 + 点页面上**第一个**按钮继续
    （2026-12-10 用户口径：**不许点屏幕正中**），同一天接管 3 次才停。
    **没有 2000 步的整局上限了**（用户明确去掉）。
    """

    # 校门口（休息日首页）：顶栏日期 + 右下「出行」
    GATE = [box(40, 12, "第3周", 120, 40),
            box(190, 12, "星期六", 130, 40),
            box(1600, 950, "出行", 160, 60)]
    # 休息室（训练日主界面）：顶栏日期 + 右下「训练 / 休息」
    LOUNGE = [box(40, 12, "第2周", 120, 40),
              box(190, 12, "星期二", 130, 40),
              box(1450, 950, "训练", 160, 60),
              box(1650, 950, "休息", 160, 60)]
    # 没有日期的页面（注册球员 / 比赛）
    NO_DATE = [box(700, 950, "关闭", 160, 60), box(900, 300, "注册球员", 200, 40)]

    def make(self, texts=None, limit=3, noresp=3):
        task = FakeTask(list(self.LOUNGE if texts is None else texts))
        task.config["单日最大点击数"] = limit
        task.config["点击无响应判定(秒)"] = noresp
        task.dump_debug = lambda *a, **k: None      # 不在测试里写真图
        return task

    def day_key(self, task, texts=None):
        """按指定页面更新日期键（清掉「同一帧只读一次」的缓存，模拟新的一帧）。"""
        task._day_cache = None
        task._day_retry_cache = None
        return task.day_counter_step(task._texts if texts is None else texts)

    def clicks(self, task, n):
        task._day_clicks = getattr(task, "_day_clicks", 0) + n

    # ---------- 判据②：同一天点击数 ----------

    def test_day_change_resets_training_hub_ticks(self):
        """换天要把训练日主界面的“第几拍”清零，否则第一拍会跳过等待。"""
        task = self.make()
        self.day_key(task)
        task._hub_ticks = 5
        texts = [box(40, 12, "第2周", 120, 40),
                 box(190, 12, "星期三", 130, 40),
                 box(1450, 950, "训练", 160, 60)]
        self.assertEqual(self.day_key(task, texts), (2, "三"))
        self.assertEqual(task._hub_ticks, 0)

    def test_click_count_resets_on_new_day(self):
        """日期更新以后计数器归零（用户口径）：第二天从头数。"""
        task = self.make()
        self.assertEqual(self.day_key(task), (2, "二"))
        self.clicks(task, 90)
        texts = [box(40, 12, "第2周", 120, 40),
                 box(190, 12, "星期三", 130, 40),
                 box(1450, 950, "训练", 160, 60)]
        self.assertEqual(self.day_key(task, texts), (2, "三"))
        self.assertEqual(task._day_clicks, 0)
        self.assertTrue(any("日期更新" in str(x) for x in task.logs))

    def test_under_click_limit_does_nothing(self):
        task = self.make()
        self.day_key(task)
        self.clicks(task, 3)
        task._sig_changed_at = time.time()          # 刚变过界面，3 秒判据不触发
        self.assertFalse(task.stuck_takeover(task._texts))
        self.assertEqual(task.actions, [])

    def test_over_click_limit_takes_over(self):
        task = self.make()
        self.day_key(task)
        self.clicks(task, 4)                        # 上限 3，「超过」= 第 4 下
        task._sig_changed_at = time.time()
        self.assertTrue(task.stuck_takeover(task._texts))
        self.assertEqual(task.actions, [])          # 没有按钮可点 → 不点（不再点中央）
        self.assertEqual(task._day_fixes, 1)
        self.assertEqual(task._day_clicks, 0)
        self.assertTrue(any("这一天已经点了" in str(x) for x in task.logs))

    def test_click_limit_counts_pages_without_date(self):
        """看不到日期的页面也算点击数（不许留「切个画面就绕过」的漏子）。"""
        task = self.make(self.NO_DATE)
        self.clicks(task, 4)
        task._sig_changed_at = time.time()
        self.assertTrue(task.stuck_takeover(task._texts))
        self.assertTrue(any("看不到日期" in str(x) for x in task.logs))

    # ---------- 接管动作：先点推进按钮，别只点中央（2026-11-08 炒股选股页） ----------

    # 炒股选股页真实布局（1549x871 → 这里按 1920x1080 放）：三张卡 + 确定。
    STOCK_PICK = [box(40, 12, "第2周", 120, 40),
                  box(190, 12, "星期二", 130, 40),
                  box(420, 465, "稳健型", 120, 50),
                  box(890, 464, "风险型", 120, 50),
                  box(1360, 462, "平衡型", 120, 50),
                  box(1150, 940, "确定", 95, 55)]

    def _takeover(self, texts):
        task = self.make(texts)
        self.day_key(task, texts)
        self.clicks(task, 4)                        # 超过上限 3
        task._sig_changed_at = time.time()
        self.assertTrue(task.stuck_takeover(texts))
        return task

    def test_captain_page_takeover_stops_instead_of_confirming(self):
        """2026-12-03 08:48 实跑：训练核心页卡住后接管点了「下一步」，
        游戏把恢复的旧队长希雅·奥黛拉确认成本局队长，配置的和歌初咲没用上。
        用户口径「指定队长找不到就停，不许自动改选」→ 这页接管直接停。
        """
        texts = [box(119, 35, "训练核心", 129, 41),
                 box(1187, 702, "下一步", 110, 48),
                 box(40, 12, "第2周", 120, 40),
                 box(190, 12, "星期二", 130, 40)]
        task = self.make(texts)
        self.day_key(task, texts)
        self.clicks(task, 4)
        task._sig_changed_at = time.time()
        self.assertTrue(task.stuck_takeover(texts))
        self.assertEqual(task.actions, [])
        self.assertIn("训练核心", task._abort_reason or "")

    def test_takeover_never_clicks_confirm(self):
        """「选卡 → 确定」两段式页面：接管既不点「确定」，也不点屏幕正中。

        2026-11-09 收紧：扭蛋选卡页（「请选择1个扭蛋」+ 60/80/100 + 确定）和
        游戏厅选卡页（「请选择一个小游戏」+ 价格 + 确定）整页没有「购买」字样，
        关键词黑名单挡不住 —— 点「确定」就是替用户花零用钱，还绕过了专属
        handler 的品质/精力判断。两段式页面推不动就让 3 次接管后停任务兜底。
        2026-12-10：兜底也不再点正中（选中列正好压中中间那张卡），什么都不点。
        """
        task = self._takeover(self.STOCK_PICK)
        self.assertEqual(task.actions, [])

    def test_takeover_gacha_pick_page_clicks_nothing(self):
        """真帧：扭蛋选卡页（请选择1个扭蛋 + 60/80/100 + 确定）→ 不点任何东西。"""
        texts = [box(26, 14, "第1周", 113, 40),
                 box(190, 14, "星期六", 130, 40),
                 box(700, 120, "请选择1个扭蛋", 300, 45),
                 box(560, 760, "60", 60, 40),
                 box(890, 760, "80", 60, 40),
                 box(1210, 760, "100", 60, 40),
                 box(1150, 940, "确定", 95, 55)]
        task = self._takeover(texts)
        self.assertEqual(task.actions, [])

    def test_takeover_prefers_next(self):
        """同屏有「下一步」时点它：它永远只是推进，不会确认任何选择。"""
        texts = self.STOCK_PICK + [box(900, 900, "下一步", 200, 55)]
        task = self._takeover(texts)
        self.assertEqual(task.actions[-1][:2], ("click_box", "下一步"))

    def test_takeover_clicks_tap_to_continue(self):
        """过场提示（「点击屏幕继续」）全等命中就点那行字。"""
        texts = [box(40, 12, "第2周", 120, 40),
                 box(190, 12, "星期二", 130, 40),
                 box(600, 780, "点击屏幕继续", 400, 50)]
        task = self._takeover(texts)
        self.assertEqual(task.actions[-1][:2], ("click_box", "点击屏幕继续"))

    def test_takeover_does_not_contain_match_continue(self):
        """包含匹配的坑：「继续倾听和泉的问题」不能被当成「继续」按钮点；也不点正中。"""
        texts = [box(40, 12, "第2周", 120, 40),
                 box(190, 12, "星期二", 130, 40),
                 box(600, 500, "继续倾听和泉的问题", 500, 50)]
        task = self._takeover(texts)
        self.assertEqual(task.actions, [])

    # ---------- 判据①：点击后 3 秒无响应 ----------

    def test_no_response_three_seconds_takes_over(self):
        """界面 3 秒没变化 + 这段时间点过 → 立刻接管。"""
        task = self.make()
        self.day_key(task)
        now = time.time()
        task._sig_changed_at = now - 3.5            # 3.5 秒没变
        task._last_click_at = now - 1.0             # 中间点过
        self.assertTrue(task.stuck_takeover(task._texts))
        self.assertTrue(any("秒没变化" in str(x) for x in task.logs))

    def test_no_response_without_click_is_not_stuck(self):
        """只是干等（没点过）不算无响应 —— 等动画不能误判。"""
        task = self.make()
        self.day_key(task)
        now = time.time()
        task._sig_changed_at = now - 10.0
        task._last_click_at = now - 20.0            # 最后一次点击在界面变化之前
        self.assertFalse(task.stuck_takeover(task._texts))
        self.assertEqual(task.actions, [])

    def test_screen_changed_is_not_stuck(self):
        task = self.make()
        self.day_key(task)
        task._sig_changed_at = time.time()          # 刚变过
        task._last_click_at = time.time()
        self.assertFalse(task.stuck_takeover(task._texts))

    def test_no_change_watchdog_only_arms_after_real_click(self):
        """等待型 handler 不点击的拍不能武装「点了没变化」判据。

        2026-12-04 实跑：专注恢复页喝药后有 2.5 秒禁点窗口，handler 每拍
        返回 True 但一下不点；旧写法每拍都重新武装 → 3 拍后点屏幕正中，
        正中是药剂图标，多开一层道具说明。证据见
        logs/1204-144517_第2局_和歌初咲/debug/1204-144531_nochange3/。
        """
        task = self.make()
        task._texts = [box(660, 590, "使用道具", 137, 41)]

        def idle(self, texts):
            return True

        def clicked(self, texts):
            self.click(10, 10)
            return True

        # 上一拍留下的「点过但没变化」计数被等待拍打断 → 挂起，不许到 3
        task._sig_after_click = 123
        task._no_change = 2
        task._try_handler(idle, task._texts, None)
        self.assertIsNone(task._sig_after_click)
        self.assertEqual(task._no_change, 0)

        # 真点了才武装，下一拍才开始比对指纹
        task._try_handler(clicked, task._texts, None)
        self.assertIsNotNone(task._sig_after_click)

    # ---------- 共同：3 次接管才停 / 声明表豁免 ----------

    def test_three_takeovers_then_abort(self):
        task = self.make()
        for _ in range(2):
            self.day_key(task)
            self.clicks(task, 4)
            task._sig_changed_at = time.time()
            self.assertTrue(task.stuck_takeover(task._texts))
            self.assertIsNone(getattr(task, "_abort_reason", None))
        self.day_key(task)
        self.clicks(task, 4)
        task._sig_changed_at = time.time()
        self.assertTrue(task.stuck_takeover(task._texts))
        self.assertIn("接管 3 次", task._abort_reason or "")

    def test_declared_long_runner_is_exempt(self):
        """比赛快进 / 注册球员（实测连跑 542 拍）声明了豁免 → 两条判据都不算。"""
        task = self.make()
        task._last_state = "handle_register_player"
        task._sig_changed_at = time.time() - 30
        task._last_click_at = time.time() - 1
        self.clicks(task, 500)
        self.assertFalse(task.stuck_takeover(task._texts))
        self.assertEqual(task.actions, [])
        # 换个普通页（科目页）就必须管
        task._last_state = "handle_subject_select"
        self.assertTrue(task.stuck_takeover(task._texts))

    def test_click_point_uses_box_center(self):
        task = self.make()
        self.assertEqual(task._click_point(box(100, 200, "x", 200, 60), -1), (200, 230))

    def test_clear_day_home_brakes_resets_marks(self):
        task = self.make()
        task._shop_try_key, task._shop_try_count = (2, "二"), 2
        task._no_change = 3
        task._loop_handler, task._loop_count = "handle_x", 9
        task.day_state().visited.add("公园")
        task._clear_day_home_brakes()
        self.assertIsNone(task._shop_try_key)
        self.assertEqual(task._shop_try_count, 0)
        self.assertEqual(task._no_change, 0)
        self.assertIsNone(task._loop_handler)
        self.assertEqual(task.day_state().visited, set())


class ShopGrid(unittest.TestCase):
    """商店网格容量：现在 5 件（3 + 2），强化「商品+1」后 6 件（3 + 3）。

    坐标来自 2026-10-27 商店帧实测（1920x1080）：
    列中心 0.223 / 0.357 / 0.490；行名称 0.276 / 0.544；行价格 0.479 / 0.746。

    第二行价格 0.746 距离旧上限 0.75 只有 4px，布局抖一下整行就会消失
    （表现是「第二行商品永远不买」，不报错）。这里把它钉死：
    谁把价格区上限改回 0.75 以下，这条测试直接红。
    """

    COLS = (0.223, 0.357, 0.490)
    ROWS = ((0.276, 0.479), (0.544, 0.746))
    NAMES = ("投射教科书+", "特训牛奶", "精力饮料",
             "器材手册", "弹跳秘籍", "防守教科书")
    PRICES = (150, 50, 30, 80, 60, 100)

    def make(self):
        texts = []
        for i, name in enumerate(self.NAMES):
            cx = self.COLS[i % 3]
            name_y, price_y = self.ROWS[i // 3]
            texts.append(box(int(1920 * cx) - 75, int(1080 * name_y) - 21, name, 150, 42))
            texts.append(box(int(1920 * cx) - 35, int(1080 * price_y) - 18,
                             str(self.PRICES[i]), 70, 36))
        return FakeTask(texts)

    def test_grid_capacity_is_six(self):
        self.assertEqual(FakeTask([]).SHOP_MAX_ITEMS, 6)

    def test_sixth_slot_is_parsed(self):
        """第 6 格（第二行第三列）必须被读出来，而且名称与价格配成对。"""
        task = self.make()
        items = task.read_shop_items(task._texts)
        self.assertEqual(
            sorted((i["name"], i["price"]) for i in items),
            sorted(zip(self.NAMES, self.PRICES)))

    def test_click_point_between_name_and_price(self):
        """点击点要落在名称与价格之间，否则会点到数量或空白。"""
        task = self.make()
        item = next(i for i in task.read_shop_items(task._texts) if i["name"] == "防守教科书")
        self.assertGreater(item["y"], int(1080 * 0.544))
        self.assertLess(item["y"], int(1080 * 0.746))

    def test_sold_out_card_with_price_is_dropped(self):
        """售罄卡即使有价格框（OCR 误读）也不进 items。"""
        task = FakeTask([
            box(int(1920 * 0.223) - 75, int(1080 * 0.277) - 21, "老板的馈赠+", 150, 42),
            box(int(1920 * 0.223) - 35, int(1080 * 0.479) - 18, "已售罄", 70, 36),
        ])
        self.assertEqual(task.read_shop_items(task._texts), [])

    def test_sold_out_cash_without_price_is_not_backfilled(self):
        """0 元现金补件不能把已售罄的老板的馈赠补回来（2026-11-28 实跑）。"""
        task = FakeTask([
            box(int(1920 * 0.223) - 75, int(1080 * 0.277) - 21, "老板的馈赠", 150, 42),
            box(int(1920 * 0.223) - 60, int(1080 * 0.400) - 15, "剩余：0", 120, 30),
            box(int(1920 * 0.223) - 35, int(1080 * 0.479) - 18, "已售罄", 70, 36),
        ])
        self.assertEqual(task.read_shop_items(task._texts), [])

    def test_stock_zero_without_badge_is_not_backfilled(self):
        """只读到「剩余：0」、没有「已售罄」时同样不补件。"""
        task = FakeTask([
            box(int(1920 * 0.223) - 75, int(1080 * 0.277) - 21, "老板的馈赠", 150, 42),
            box(int(1920 * 0.223) - 60, int(1080 * 0.400) - 15, "剩余：0", 120, 30),
        ])
        self.assertEqual(task.read_shop_items(task._texts), [])

    def test_in_stock_card_keeps_stock(self):
        """在售卡的 stock/sold_out 字段要读对，供下游统一判断。"""
        task = FakeTask([
            box(int(1920 * 0.223) - 75, int(1080 * 0.277) - 21, "器材手册", 150, 42),
            box(int(1920 * 0.223) - 60, int(1080 * 0.400) - 15, "剩余：1", 120, 30),
            box(int(1920 * 0.223) - 35, int(1080 * 0.479) - 18, "80", 70, 36),
        ])
        items = task.read_shop_items(task._texts)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0]["sold_out"])
        self.assertEqual(items[0]["stock"], 1)


class PurchaseRules(unittest.TestCase):
    """商店 / 游戏厅的购买控制（用户 2026-10-29 口径）。

    - **不限制购买次数**：羽漱川湊能买两次、卧云真昼能买到升级版、
      白神时久多一件免费商品，一天买几件都可能是正常的；
    - 要防的是「点了没成交还一直点」（2026-10-29 实跑：游戏厅买了 237 次）；
    - 免费商品（0 元）不花零用钱，余额不足 / 读不到钱时也应该拿。
    """

    COLS = (0.223, 0.357, 0.490)

    def _shop(self, items, money=80, quality="金", week=None, day="一",
              stamina=None, style="商店流"):
        """items = [(名字, 价格)]，价格写 "免费" 表示 0 元卡。

        `week` 给了就把「第N周 星期X」写进顶栏（`day=None` 只写周数，
        模拟星期读不到）。`stamina` 给了就把「当前/上限」写进顶栏。
        `style` 是流派：默认「商店流」（属性优先、精力 T5），测训练流时显式传。
        """
        texts = [box(760, 60, "商店", 160, 40),
                 box(1200, 60, "上新时间", 200, 30)]
        if week is not None:
            texts.append(box(30, 20, f"第{week}周", 120, 40))
            if day is not None:
                texts.append(box(200, 20, f"星期{day}", 130, 40))
        if stamina is not None:
            texts.append(box(380, 16, stamina, 210, 53))
        if money is not None:
            texts.append(box(1100, 20, str(money), 80, 40))
        for i, (name, price) in enumerate(items):
            cx = self.COLS[i % 3]
            texts.append(box(int(1920 * cx) - 75, int(1080 * 0.30) - 21, name, 150, 42))
            texts.append(box(int(1920 * cx) - 35, int(1080 * 0.45) - 18,
                             str(price), 70, 36))
        task = FakeTask(texts, config={"商店购买策略": "红包→彩→金→紫"})
        task._style = style
        task._style_name = "测试队长"
        task.read_money = lambda texts=None: money
        task.card_quality = lambda name, pt: (quality, 30, 150)
        # 默认视为「已完成当天进店初始化并停在第一页」（单页购买测试不触发进店扫描）；
        # 测进店流程的用例把 task._shop_day = None 即可走真实进店初始化。
        task._shop_day = (week, day) if week is not None else task.current_day(texts)
        task._shop_page = 1
        task._shop_seed_pages = {1, 2}
        task._shop_visit = {}
        task._shop_seeded = True
        task._shop_nav_done = True
        task._shop_browse_empty = set()
        task._shop_visit_touched = False
        return task, texts

    def _arcade(self, money=300, price="64", quality="金"):
        texts = [
            box(600, 115, "请选择一个小游戏", 220, 36),
            box(199, 236, "自动", 64, 30),
            box(308, 238, "弹跳", 70, 42),
            box(251, 370, "弹跳20~70", 155, 31),
            box(355, 484, price, 44, 32),
            box(615, 646, "确定", 71, 39),
        ]
        task = FakeTask(texts, config={"小游戏流-游戏厅付费（预留开关）": True})
        task.read_money = lambda texts=None: money
        task.card_quality_at = lambda cx, y1, y2: (quality, 30, 150)
        return task, texts

    def test_shop_buys_free_item_when_poor(self):
        """白神时久：0 元商品不花零用钱，余额 80 也要买。"""
        task, texts = self._shop([("器材手册+", 150), ("精力饮料", 0)])
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料」", "".join(task.logs))

    def test_shop_unknown_detail_miss_retries_without_skipping(self):
        """2027-01-01 用户口径：未识别商品先走详情二次确认；详情读不到（标题对不上）
        不算真未知 → 下一拍重读详情，不跳过该卡、不挂等待；详情确认后才定夺。"""
        from unittest import mock
        from src.tasks.training import winter_review
        task, texts = self._shop([("投射秘籍", 60)], money=500, style="商店流")
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        task._winter_guard = True
        task._shop_try_key = (2, "一")
        task._shop_day = (2, "一")
        ghost = {"name": "新芽", "price": 30, "quality": "金",
                 "sold_out": False, "complete": True, "x": 240, "y": 250}
        live = {"name": "投射秘籍", "price": 60, "quality": "紫",
                "sold_out": False, "complete": True, "x": 500, "y": 300}
        task._shop_parse = {
            "complete": True, "legacy": False, "cards": [ghost, live],
            "items": [ghost, live], "banners": [], "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: task._shop_parse["items"]

        def select(item):
            if item["name"] == "投射秘籍":
                return "投射秘籍", [box(950, 280, "投射秘籍", 200, 50)]
            return None, []

        task.shop_select = select
        with mock.patch.object(winter_review, "guard_unknown") as guarded:
            for _ in range(5):
                self.assertTrue(task.handle_shop(texts))
        guarded.assert_not_called()
        self.assertIsNone(getattr(task, "_winter_wait", None))
        self.assertIn("下一拍重读详情", "".join(task.logs))
        self.assertNotIn("跳过该卡", "".join(task.logs))
        self.assertNotIn("买「投射秘籍」", "".join(task.logs))

    def test_shop_unknown_with_detail_read_still_waits(self):
        """详情确认读到了（真未知商品）→ 仍走冬季等待推理。"""
        from unittest import mock
        from src.tasks.training import winter_review
        task, texts = self._shop([("投射秘籍", 60)], money=500, style="商店流")
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        task._winter_guard = True
        task._shop_try_key = (2, "一")
        task._shop_day = (2, "一")
        ghost = {"name": "未知新商品", "price": 30, "quality": "金",
                 "sold_out": False, "complete": True, "x": 240, "y": 250}
        task._shop_parse = {
            "complete": True, "legacy": False, "cards": [ghost],
            "items": [ghost], "banners": [], "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: task._shop_parse["items"]
        task.shop_select = lambda item: ("未知新商品", [
            box(950, 280, "未知新商品", 200, 50),
            box(950, 500, "随机属性+30", 200, 40)])
        with mock.patch.object(winter_review, "guard_unknown") as guarded:
            task.handle_shop(texts)
        guarded.assert_called_once()

    def test_shop_sold_out_overlay_closes(self):
        """2027-01-01 用户截图：中间固定区域蓝底白字「商品已售罄」→ 全店售罄直接关店。"""
        task, texts = self._shop([("投射秘籍+", "已售罄")], money=500)
        # 1920x1080 下中心 (0.358, 0.611) → (687, 660)，落在固定区域里
        texts.append(box(574, 630, "商品已售罄", 227, 49))
        closed = []
        task.finish_shop = lambda texts=None: closed.append(True)
        self.assertTrue(task.handle_shop(texts))
        self.assertTrue(closed)
        self.assertIn("全部商品已售罄", "".join(task.logs))

    def test_shop_sold_out_ignores_card_labels(self):
        """卡片上的「已售罄」小标签不在中间固定区域 → 不触发全店售罄。"""
        task, texts = self._shop([("投射秘籍+", "已售罄")], money=500)
        # 卡面标签位置 (0.225, 0.501) → (432, 541)，在区域外
        texts.append(box(390, 520, "已售罄", 88, 38))
        self.assertFalse(task.shop_sold_out(texts))

    def test_shop_empty_incomplete_frame_waits_instead_of_closing(self):
        """2026-12-25 实拍：买完回店空帧不能当「本页没有可买的」去上滑/关店。"""
        task, texts = self._shop([("精力饮料", 30)], money=500)
        task._shop_try_key = "T"
        task._shop_day = "T"

        def empty_items(texts=None):
            task._shop_parse = {
                "complete": False, "legacy": False, "cards": [],
                "items": [], "unassigned": [], "suspicious": []}
            return []

        task.shop_items = empty_items
        task._shop_empty_ticks = 0
        closed = []
        task.finish_shop = lambda texts=None: closed.append(True)
        task._shop_swipe = lambda up=True: closed.append("swipe")
        for _ in range(3):
            self.assertTrue(task.handle_shop(texts))
        self.assertEqual(closed, [])
        # 第 4 拍仍空才按原逻辑继续（不无限等）
        self.assertTrue(task.handle_shop(texts))
        self.assertTrue(closed)

    def test_buy_clears_empty_counter(self):
        """空帧等待额度买完就清零（回店重新给等待额度）。"""
        task, texts = self._shop([("精力饮料", 30)], money=500, quality="蓝")
        task._shop_try_key = "T"
        task._shop_day = "T"
        item = {"name": "精力饮料", "price": 30, "quality": "紫",
                "x": 400, "y": 300}

        def items(texts=None):
            task._shop_parse = {
                "complete": False, "legacy": False, "cards": [item],
                "items": [item], "unassigned": [], "suspicious": []}
            return [item]

        task.shop_items = items
        task._shop_empty_ticks = 3
        task.shop_select = lambda it: ("精力饮料", [])
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料」", "".join(task.logs))
        self.assertEqual(task._shop_empty_ticks, 0)

    def test_read_shop_details_normalizes_fragment_name(self):
        """残片名（守秘籍+）以详情标题「防守秘籍+」为准，缓存帧也一样。"""
        task, _ = self._shop([("守秘籍+", 90)], money=500)
        task.note_unknown_shop_detail = lambda *a, **k: None
        calls = []

        def select(it):
            calls.append(it["name"])
            return "防守秘籍+", [box(900, 500, "防守+40", 80, 30)]

        task.shop_select = select
        item = {"name": "守秘籍+", "price": 90, "quality": "紫",
                "x": 400, "y": 300}
        task.read_shop_details([item], 500)
        self.assertEqual(item["name"], "防守秘籍+")
        self.assertEqual(item["detail"], "防守+40")
        self.assertEqual(len(calls), 1)
        item2 = {"name": "守秘籍+", "price": 90, "quality": "紫",
                 "x": 400, "y": 300}
        task.read_shop_details([item2], 500)
        self.assertEqual(item2["name"], "防守秘籍+")
        self.assertEqual(len(calls), 1)          # 缓存命中不再点卡

    def test_shop_incomplete_card_recovers_via_detail_confirm(self):
        """2026-12-26 第7周实拍：白神的训练手册卡名读成「白神的训练手」且没读到 0 元价，
        卡不完整被丢出 items → 2026-12-31 用户口径：同一拍直接点详情二次确认补回名称，
        按免费回填 0 元并买到（不再等 4 拍）。"""
        task, texts = self._shop([], money=500, week=7, day="一")
        task._shop_try_key = (7, "一")
        task._shop_day = (7, "一")
        card = {"name": "白神的训练手", "price": None, "quality": "金",
                "hue": 30, "sat": 150, "x": 356, "y": 347,
                "sold_out": False, "complete": False, "stock": 1}
        filler = {"name": "占位", "price": 10, "quality": "蓝",
                  "hue": 0, "sat": 0, "x": 0, "y": 0,
                  "sold_out": True, "complete": True, "needs_detail": False}
        task._shop_parse = {
            "complete": False, "legacy": False, "banner_over": False,
            "banners": [], "cards": [card, dict(filler), dict(filler), dict(filler)],
            "items": [], "unassigned": [], "suspicious": [], "duplicate": False}
        task.shop_items = lambda texts=None: []
        task.shop_select = lambda item: ("白神的训练手册", [
            box(950, 280, "白神的训练手册", 240, 50),
            box(950, 500, "两个推荐属性+15", 240, 40)])
        self.assertTrue(task.handle_shop(texts))
        logs = "".join(task.logs)
        self.assertIn("卡片未完整「白神的训练手」→ 点详情二次确认", logs)
        self.assertIn("买「白神的训练手册」0", logs)
        # 2027-01-01 新口径：购买中只扣货架记忆，跨天库存表离店时才写
        self.assertNotIn("白神的训练手册", task._shop_visit)
        self.assertIsNone(getattr(task, "_shop_stock", None))

    def test_shop_banner_over_frame_waits_instead_of_swiping(self):
        """2026-12-26 实拍：效果提升横幅盖住防守秘籍++，只剩 5 张卡被当完整 →
        直接上滑关店漏买。横幅盖货架时按未完整帧等下一拍，横幅消失后照常买。"""
        task, texts = self._shop([("防守秘籍++", 130)], money=652,
                                 week=3, day="二")
        swipes, closed = [], []
        task._shop_swipe = lambda up=True: swipes.append(up)
        task.finish_shop = lambda texts=None: closed.append(True)
        banner = box(186, 215, "效果提升", 209, 64)
        self.assertTrue(task.handle_shop(texts + [banner]))
        self.assertEqual(swipes, [])
        self.assertEqual(closed, [])
        self.assertNotIn("买「", "".join(task.logs))
        # 下一拍横幅消失：正常买
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「防守秘籍++」130", "".join(task.logs))

    def test_shop_banner_over_waits_then_continues_after_limit(self):
        """2026-12-26：横幅持续超过上限时仍单独等（不消耗空帧等待额度），
        横幅消失照常买；超过 SHOP_BANNER_WAIT_TICKS 才放行按已解析商品继续。"""
        task, texts = self._shop([("防守秘籍++", 130)], money=652,
                                 week=3, day="二")
        swipes, closed = [], []
        task._shop_swipe = lambda up=True: swipes.append(up)
        task.finish_shop = lambda texts=None: closed.append(True)
        task._shop_banner_ticks = 0
        task._shop_empty_ticks = 0
        banner = box(186, 215, "效果提升", 209, 64)
        for _ in range(6):
            self.assertTrue(task.handle_shop(texts + [banner]))
        self.assertNotIn("买「", "".join(task.logs))
        self.assertEqual(swipes, [])
        self.assertEqual(closed, [])
        # 横幅消失：正常买
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「防守秘籍++」130", "".join(task.logs))
        # 横幅一直不消失：到上限后不再无限等
        task._shop_banner_ticks = task.SHOP_BANNER_WAIT_TICKS
        task.handle_shop(texts + [banner])
        self.assertEqual(task._shop_banner_ticks,
                         task.SHOP_BANNER_WAIT_TICKS + 1)

    def test_shop_incomplete_known_card_price_reads_from_detail_buy_bar(self):
        """2026-12-26 第6周实拍：常客气泡盖住「弹跳秘籍++」卡的价格 130 → 卡片未完整；
        已知商品缺价格也要点详情，从右侧购买条读回 130 并买到（不再被 codex.known 短路）；
        同一拍完成，不先等 4 拍。"""
        task, texts = self._shop([], money=500, week=6, day="一")
        task._shop_try_key = (6, "一")
        task._shop_day = (6, "一")
        card = {"name": "弹跳秘籍++", "price": None, "quality": "金",
                "hue": 30, "sat": 150, "x": 356, "y": 347,
                "sold_out": False, "complete": False, "stock": 1}
        task._shop_parse = {
            "complete": False, "legacy": False, "banner_over": False,
            "banners": [], "cards": [card], "items": [],
            "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: []
        task.shop_select = lambda item: ("弹跳秘籍++", [
            box(1150, 280, "弹跳秘籍++", 240, 50),
            box(1150, 560, "弹跳+60", 160, 40),
            box(1250, 860, "130", 110, 46)])       # 购买条 cy≈0.82
        self.assertTrue(task.handle_shop(texts))
        logs = "".join(task.logs)
        self.assertIn("卡片未完整「弹跳秘籍++」→ 点详情二次确认", logs)
        self.assertIn("买「弹跳秘籍++」130", logs)

    def test_shop_incomplete_card_detail_retry_is_bounded(self):
        """详情也读不到价格 → 同一张残缺卡最多点 SHOP_RECONFIRM_MAX 次详情，不再每拍空转。"""
        task, texts = self._shop([], money=500, week=6, day="一")
        task._shop_try_key = (6, "一")
        task._shop_day = (6, "一")
        card = {"name": "弹跳秘籍++", "price": None, "quality": "金",
                "hue": 30, "sat": 150, "x": 356, "y": 347,
                "sold_out": False, "complete": False, "stock": 1}
        task._shop_parse = {
            "complete": False, "legacy": False, "banner_over": False,
            "banners": [], "cards": [card], "items": [],
            "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: []
        old_stock = {"items": [{"name": "旧商品", "price": 10, "y": 0}]}
        task._shop_stock = old_stock
        calls = []

        def select(item):
            calls.append(item["name"])
            return "弹跳秘籍++", [
                box(1150, 280, "弹跳秘籍++", 240, 50),
                box(1150, 560, "弹跳+60", 160, 40)]   # 购买条没读到数字

        task.shop_select = select
        for i in range(5):
            # 售罄重排会让同一张卡换位置：重试计数不能按 (x, y) 走，仍只点 2 次。
            card["x"] = 356 + i * 120
            card["y"] = 347 - i * 20
            task._shop_parse["cards"] = [dict(card)]
            self.assertTrue(task.handle_shop(texts))
        self.assertEqual(len(calls), task.SHOP_RECONFIRM_MAX)
        self.assertNotIn("买「", "".join(task.logs))
        self.assertIn("详情二次确认仍缺价格", "".join(task.logs))
        # 确认失败/放弃期间不得覆盖跨天待买清单
        self.assertEqual(task._shop_stock, old_stock)

    def test_shop_few_or_duplicate_cards_do_not_overwrite_stock(self):
        """2027-01-01 review：卡数不足（<4）或同卡位重影（duplicate）的帧即使卡片完整，
        也不能覆盖跨天待买清单（旧逻辑靠 complete 门禁挡住）。"""
        card = {"name": "精力饮料", "price": 30, "quality": "紫",
                "x": 400, "y": 300, "sold_out": False, "complete": True,
                "needs_detail": False}
        for label, cards, duplicate in (
                ("few", [dict(card)], False),
                ("duplicate", [dict(card) for _ in range(4)], True),
        ):
            task, texts = self._shop([("精力饮料", 30)], money=500)
            task._shop_try_key = "T"
            task._shop_day = "T"
            task.config["商店购买策略"] = "不买"
            task.finish_shop = lambda texts=None: True
            old = {"items": [{"name": "旧商品", "price": 10, "y": 0}]}
            task._shop_stock = old
            task._shop_parse = {
                "complete": False, "legacy": False, "banner_over": False,
                "banners": [], "cards": cards, "items": list(cards),
                "unassigned": [], "suspicious": [], "duplicate": duplicate}
            task.shop_items = lambda texts=None, _c=list(cards): _c
            self.assertTrue(task.handle_shop(texts), label)
            self.assertEqual(task._shop_stock, old, label)

    def test_shop_detail_title_miss_waits_instead_of_closing(self):
        """2027-01-01 review：动画/转场里点详情标题对不上 → 不扣确认次数、本拍不关店，
        下一拍重试；动画过后详情确认补回并买到。"""
        task, texts = self._shop([], money=500, week=6, day="一")
        task._shop_try_key = (6, "一")
        task._shop_day = (6, "一")
        card = {"name": "弹跳秘籍++", "price": None, "quality": "金",
                "hue": 30, "sat": 150, "x": 356, "y": 347,
                "sold_out": False, "complete": False, "stock": 1}
        task._shop_parse = {
            "complete": False, "legacy": False, "banner_over": False,
            "banners": [], "cards": [card], "items": [],
            "unassigned": [], "suspicious": [], "duplicate": False}
        task.shop_items = lambda texts=None: []
        closed = []
        task.finish_shop = lambda texts=None: closed.append(True)
        calls = []

        def select(item):
            calls.append(item["name"])
            if len(calls) < 3:
                return None, []
            return "弹跳秘籍++", [
                box(1150, 280, "弹跳秘籍++", 240, 50),
                box(1250, 860, "130", 110, 46)]

        task.shop_select = select
        for _ in range(2):
            self.assertTrue(task.handle_shop(texts))
        self.assertEqual(closed, [])                     # 等确认，没关店
        self.assertNotIn("买「", "".join(task.logs))
        self.assertEqual(task._shop_reconfirm_fail, {})  # 动画没扣确认次数
        self.assertEqual(task._shop_reconfirm_miss.get(("弹跳秘籍++", None)), 2)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「弹跳秘籍++」130", "".join(task.logs))
        self.assertEqual(len(calls), 4)   # 3 次详情确认 + 1 次购买前标题校验

    def test_shop_collision_cards_kept_and_confirmed_via_detail(self):
        """同帧不同卡位两张撞名卡（特调专属饮料+ 130 金 / 100 紫）：不合并成一张；
        各点详情按右侧标题归一成 ++ / +，两件都进可买列表，按金优先先买 ++。"""
        task, texts = self._shop([], money=500, week=7, day="一")
        task._shop_try_key = (7, "一")
        task._shop_day = (7, "一")
        base = {"hue": 30, "sat": 150, "sold_out": False,
                "complete": True, "needs_detail": True,
                "collision": True, "stock": 1}
        c1 = dict(base, name="特调专属饮料+", price=130, quality="金",
                  x=356, y=347)
        c2 = dict(base, name="特调专属饮料+", price=100, quality="紫",
                  x=784, y=347, stock=2)
        task._shop_parse = {
            "complete": True, "legacy": False, "banner_over": False,
            "banners": [], "cards": [c1, c2], "items": [],
            "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: []
        calls = []

        def select(item):
            calls.append((item["name"], item["price"]))
            if item["price"] == 130:
                return "特调专属饮料++", [
                    box(1150, 280, "特调专属饮料++", 240, 50),
                    box(1150, 560, "随机1个推荐属性+60", 220, 40),
                    box(1250, 860, "130", 110, 46)]
            return "特调专属饮料+", [
                box(1150, 280, "特调专属饮料+", 240, 50),
                box(1150, 560, "随机1个推荐属性+40", 220, 40),
                box(1250, 860, "100", 110, 46)]

        task.shop_select = select
        self.assertTrue(task.handle_shop(texts))
        logs = "".join(task.logs)
        # 前两次是逐张确认（130 先、100 后），第三次是买 ++ 的购买前校验
        self.assertEqual(calls[:2], [("特调专属饮料+", 130),
                                     ("特调专属饮料+", 100)])
        self.assertIn("特调专属饮料++(130/金)", logs)
        self.assertIn("特调专属饮料+(100/紫)", logs)
        self.assertIn("买「特调专属饮料++」130", logs)

        # 下一拍：两张撞名卡的确认结果缓存命中，不再重点详情（只剩购买前校验）
        calls.clear()
        task.logs.clear()
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(calls, [("特调专属饮料++", 130)])
        self.assertNotIn("卡片档位/同名待确认", "".join(task.logs))

    def test_shop_known_name_price_above_table_confirms_tier(self):
        """卡面名是已知基础款（特调专属饮料）却标 100（表价 60）→ 丢了 + 档：
        点详情归一成「特调专属饮料+」并买到。"""
        task, texts = self._shop([], money=500, week=7, day="一")
        task._shop_try_key = (7, "一")
        task._shop_day = (7, "一")
        card = {"name": "特调专属饮料", "price": 100, "quality": "紫",
                "hue": 30, "sat": 150, "x": 356, "y": 347,
                "sold_out": False, "complete": True,
                "needs_detail": True, "stock": 2}
        task._shop_parse = {
            "complete": True, "legacy": False, "banner_over": False,
            "banners": [], "cards": [card], "items": [],
            "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: []
        task.shop_select = lambda item: ("特调专属饮料+", [
            box(1150, 280, "特调专属饮料+", 240, 50),
            box(1150, 560, "随机1个推荐属性+40", 220, 40)])
        self.assertTrue(task.handle_shop(texts))
        logs = "".join(task.logs)
        self.assertIn("卡片档位/同名待确认「特调专属饮料」", logs)
        self.assertIn("详情确认补回「特调专属饮料+」(100/紫)", logs)
        self.assertIn("买「特调专属饮料+」100", logs)

    def test_shop_banner_frame_goes_detail_confirm_without_sleep(self):
        """2026-12-25 用户口径：事件横幅休眠帧改成详情二次确认，不再 sleep 等横幅。"""
        task, texts = self._shop([("弹跳秘籍++", 120)], money=500)
        texts.append(box(186, 215, "丰收盛典", 209, 64))
        sleeps = []
        task.sleep = lambda s: sleeps.append(s)
        self.assertTrue(task.handle_shop(texts))
        logs = "".join(task.logs)
        self.assertEqual(sleeps, [])
        self.assertIn("点详情二次确认", logs)
        self.assertNotIn("0.3 秒", logs)

    def test_shop_unknown_item_confirms_via_detail_panel(self):
        """2026-12-25 用户口径：未识别商品不再 0.3s×8 休眠，直接点卡读详情二次确认。"""
        task, texts = self._shop([("意识秘籍+", 100)], money=500, style="商店流")
        task._winter_guard = True
        task._shop_try_key = (7, "一")
        task._shop_day = (7, "一")
        sleeps = []
        task.sleep = lambda s: sleeps.append(s)
        card = {"name": "意识秘籍音", "price": 100, "quality": "紫",
                "complete": True, "sold_out": False, "x": 300, "y": 250}
        task._shop_parse = {
            "complete": True, "legacy": False, "cards": [card],
            "items": [card], "banners": [], "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: task._shop_parse["items"]
        task.shop_select = lambda item: ("意识秘籍+", [
            box(950, 280, "意识秘籍+", 200, 50),
            box(950, 500, "意识+40", 200, 40)])
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(sleeps, [])
        logs = "".join(task.logs)
        self.assertIn("点详情二次确认", logs)
        self.assertIn("意识+40", logs)
        self.assertNotIn("冬季等待推理", logs)
        self.assertIsNone(getattr(task, "_winter_wait", None))

    def test_shop_sold_out_unknown_does_not_wait(self):
        """2026-12-25 实拍：已售罄的未知残名卡（白神特制/饮料）不触发冬季等待推理。"""
        from unittest import mock
        from src.tasks.training import winter_review
        task, texts = self._shop([("器材手册+", 100)], money=500, style="训练流")
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        task._winter_guard = True
        task._shop_try_key = (6, "三")
        task._shop_day = (6, "三")
        sold = {"name": "白神特制", "price": 0, "quality": "金",
                "sold_out": True, "complete": True, "x": 300, "y": 500}
        live = {"name": "器材手册+", "price": 100, "quality": "紫",
                "sold_out": False, "complete": True, "x": 500, "y": 300}
        task._shop_parse = {
            "complete": True, "legacy": False, "cards": [live, sold],
            "items": [live], "banners": [], "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: task._shop_parse["items"]
        with mock.patch.object(winter_review, "guard_unknown") as guarded:
            self.assertTrue(task.handle_shop(texts))
        guarded.assert_not_called()
        self.assertIsNone(getattr(task, "_winter_wait", None))

    def test_shop_stale_unknown_fragment_confirms_via_detail(self):
        """2026-12-25 实拍：丰收动画把首位卡名遮成「秘籍」→ 点详情确认「意识秘籍+」，不挂等待。"""
        from unittest import mock
        from src.tasks.training import winter_review
        task, texts = self._shop([("意识秘籍+", 100)], money=500, style="商店流")
        texts.append(box(497, 121, "本期商店已补给：2/6次", 280, 30))
        task._winter_guard = True
        task._shop_try_key = (7, "一")
        task._shop_day = (7, "一")
        frag = {"name": "秘籍", "price": 100, "quality": "紫",
                "sold_out": False, "complete": True, "x": 300, "y": 250}
        task._shop_parse = {
            "complete": True, "legacy": False, "cards": [frag],
            "items": [frag], "banners": [], "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: task._shop_parse["items"]
        task.shop_select = lambda item: ("意识秘籍+", [
            box(950, 280, "意识秘籍+", 200, 50),
            box(950, 500, "意识+40", 200, 40)])
        with mock.patch.object(winter_review, "guard_unknown") as guarded:
            self.assertTrue(task.handle_shop(texts))
        guarded.assert_not_called()
        self.assertIsNone(getattr(task, "_winter_wait", None))
        self.assertIn("买「意识秘籍+」", "".join(task.logs))

    def test_shop_detail_confirm_clears_stale_frozen_skip(self):
        """2026-12-26 实拍：白神的训练手册昨天被记冻结，今天详情确认可点后要移出名单并买到。"""
        task, texts = self._shop([("白神的训练手册", 0)], money=120, style="商店流")
        task._shop_try_key = (1, "三")
        task._shop_day = (1, "三")
        task._shop_frozen_names = {"白神的训练手册"}
        task._shop_temp = {"label": "严寒", "value": -27}
        card = {"name": "白神的训练手", "price": 0, "quality": "金",
                "sold_out": False, "complete": True, "x": 300, "y": 250}
        task._shop_parse = {
            "complete": True, "legacy": False, "cards": [card],
            "items": [card], "banners": [], "unassigned": [], "suspicious": []}
        task.shop_items = lambda texts=None: task._shop_parse["items"]
        task.shop_select = lambda item: ("白神的训练手册", [
            box(950, 280, "白神的训练手册", 240, 50),
            box(950, 500, "两个推荐属性+15", 240, 40)])
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「白神的训练手册」", "".join(task.logs))
        self.assertNotIn("白神的训练手册", task._shop_frozen_names)

    def test_shop_enters_aligns_top_once_with_down_swipe(self):
        """2026-12-25 用户口径：新版货架进店先下滑一次对齐第一位商品，只滑一次。"""
        task, texts = self._shop([("精力饮料", 30)], money=500)
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        task._shop_try_key = (7, "一")
        task._shop_day = None
        swipes = []
        task._shop_swipe = lambda up=True: swipes.append(up)
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [False])
        self.assertNotIn("买「", "".join(task.logs))
        # 第二拍已对齐：不再下滑；进入进店两页扫描（上滑去第二页）
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [False, True])
        self.assertNotIn("买「", "".join(task.logs))

    def test_shop_checks_other_page_once_before_closing(self):
        """2027-01-01 用户口径：当前页没可买切另一页；两页都没可买直接关店写库存，不来回滑。"""
        task, texts = self._shop([("神之庇佑", 100)], money=500)
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        task._shop_try_key = (7, "一")
        task._shop_day = (7, "一")
        swipes, closed = [], []

        def swipe(up=True):
            swipes.append(up)
            task._shop_page = 2 if up else 1

        task._shop_swipe = swipe
        task.finish_shop = lambda texts=None: closed.append(True)
        # 第 1 页无货 → 切第 2 页
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [True])
        self.assertEqual(closed, [])
        # 第 2 页也无货 → 两页都空，直接关店，不再滑回第 1 页
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [True])
        self.assertEqual(closed, [True])

    def test_shop_purchase_resets_browse_empty(self):
        """2027-01-01：买完当前页优先，空了可再切另一页；两页都空就关店。"""
        task, texts = self._shop([("精力饮料", 30)], money=500)
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        task._shop_try_key = (7, "一")
        task._shop_day = (7, "一")
        swipes, closed = [], []

        def swipe(up=True):
            swipes.append(up)
            task._shop_page = 2 if up else 1

        task._shop_swipe = swipe
        task.finish_shop = lambda texts=None: closed.append(True)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料」", "".join(task.logs))
        # 买完当前页空了 → 允许切另一页（涵盖 0 元商品刷在后面）
        _, page_empty = self._shop([("神之庇佑", 100)], money=500)
        page_empty.append(box(497, 121, "本期商店已补给：1/6次", 280, 30))
        self.assertTrue(task.handle_shop(page_empty))
        self.assertEqual(swipes, [True])
        self.assertEqual(closed, [])
        # 另一页也没有 → 两页都空 → 关店（不再额外回第一页扫）
        self.assertTrue(task.handle_shop(page_empty))
        self.assertEqual(swipes, [True])
        self.assertTrue(closed)

    def test_shop_buy_deducts_visit_and_saves_stock_on_exit(self):
        """2027-01-01 用户口径：成交扣货架记忆（购买中不动跨天库存表），离店时整份写入。"""
        task, texts = self._shop([("投射秘籍", 60)], money=500, style="商店流")
        texts.append(box(497, 121, "本期商店已补给：4/6次", 280, 30))
        task._shop_try_key = (4, "二")
        task._shop_day = (4, "二")
        task._shop_page = 1
        item = {"name": "投射秘籍", "price": 60, "quality": "紫",
                "sold_out": False, "complete": True, "x": 500, "y": 300,
                "stock": 1}
        other = {"name": "神之庇佑", "price": 100, "quality": "蓝",
                 "sold_out": False, "complete": True, "x": 700, "y": 300,
                 "stock": 2}
        task._shop_parse = {
            "complete": True, "legacy": False, "cards": [item, other],
            "items": [item, other], "banners": [], "unassigned": [],
            "suspicious": []}
        cur = [[item]]
        task.shop_items = lambda texts=None: cur[0]
        task.shop_select = lambda it: (
            "投射秘籍", [box(950, 280, "投射秘籍", 200, 50)])
        task.close_shop = lambda texts=None: None
        task._shop_stock = {"items": [{"name": "旧货", "price": 1}]}
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「投射秘籍」60", "".join(task.logs))
        # 成交后从记忆扣掉，跨天库存表还没动
        self.assertNotIn("投射秘籍", task._shop_visit)
        self.assertEqual(task._shop_stock["items"][0]["name"], "旧货")
        # 下一拍当前页只剩买不了的（非商店流第4周不买属性）→ 切第 2 页
        swipes = []
        task._shop_swipe = lambda up=True: (
            swipes.append(up), setattr(task, "_shop_page", 2 if up else 1))
        cur[0] = [other]
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [True])
        # 第 2 页也没有可买的 → 离店写库存表
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual({i["name"] for i in task._shop_stock["items"]},
                         {"神之庇佑"})
        self.assertEqual(task._shop_stock["items"][0]["stock"], 2)

    def test_shop_stock_bought_decrements_remaining(self):
        """库存>1 扣 1 保留；买光（<=1/未知）从库存表与冬季累计移除。"""
        task, _ = self._shop([], money=500)
        task._shop_visit = {
            "精力饮料": {"name": "精力饮料", "stock": 2},
            "投射秘籍": {"name": "投射秘籍", "stock": 1}}
        task._winter_shelf_acc = {
            "精力饮料": {"name": "精力饮料", "stock": 2},
            "投射秘籍": {"name": "投射秘籍", "stock": 1}}
        task.shop_stock_bought("精力饮料")
        self.assertEqual(task._shop_visit["精力饮料"]["stock"], 1)
        self.assertEqual(task._winter_shelf_acc["精力饮料"]["stock"], 1)
        task.shop_stock_bought("投射秘籍")
        self.assertEqual(list(task._shop_visit), ["精力饮料"])
        self.assertNotIn("投射秘籍", task._winter_shelf_acc)

    def test_shop_frozen_skip_ignored_when_temp_warm(self):
        """2026-12-25：跳过名单不释放；寒冷时忽略名单；确认可点后移出名单（12-26）。"""
        task, texts = self._shop([("精力饮料", 30)], money=500)
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        task._shop_try_key = (7, "一")
        task._shop_day = (7, "一")
        task._shop_frozen_names = {"精力饮料"}
        swipes = []
        task._shop_swipe = lambda up=True: swipes.append(up)
        # 仍严寒：名单生效 → 被过滤，当前页没有可买的 → 上滑看下一页
        task._shop_temp = {"label": "严寒", "value": -22}
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「精力饮料」", "".join(task.logs))
        self.assertEqual(swipes, [True])
        self.assertIn("精力饮料", task._shop_frozen_names)
        # 升温到寒冷：忽略名单 → 照买；标题确认可点后从名单移除
        task._shop_temp = {"label": "寒冷", "value": -8}
        task.handle_shop(texts)
        self.assertIn("买「精力饮料」", "".join(task.logs))
        self.assertNotIn("精力饮料", task._shop_frozen_names)

    def test_handle_shop_saves_shelf_stock(self):
        """2027-01-01 用户口径：购买中只更新货架记忆 `_shop_visit`，离店时才整份写库存表。"""
        task, texts = self._shop([("神之庇佑", 120), ("精力饮料", 30)],
                                 money=500, style="训练流")
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        task.close_shop = lambda texts=None: None
        self.assertTrue(task.handle_shop(texts))                # 买下精力饮料
        self.assertIsNone(getattr(task, "_shop_stock", None))
        self.assertNotIn("精力饮料", task._shop_visit)
        self.assertIn("神之庇佑", task._shop_visit)
        # 下一拍精力饮料已买走，只剩不买的神之庇佑 → 当前页无可买切另一页，另一页也无 → 离店写表
        left = [dict(v) for v in task._shop_visit.values()]
        task.shop_items = lambda texts=None: left
        swipes = []

        def fake_swipe(up=True):
            swipes.append(up)
            task._shop_page = 2 if up else 1

        task._shop_swipe = fake_swipe
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [True])
        self.assertIsNone(getattr(task, "_shop_stock", None))  # 仍在店里，没写表
        self.assertTrue(task.handle_shop(texts))               # 第 2 页也无 → 离店
        names = {i["name"] for i in task._shop_stock["items"]}
        self.assertEqual(names, {"神之庇佑"})

    def _shop_flow_task(self, page1, page2, money=500, week=3, day="三",
                        style="训练流"):
        """模拟两页真实货架：点购买条会把当前页商品下架，滑动会切换当前页。"""
        task, texts = self._shop(page1, money=money, week=week, day=day,
                                 style=style)
        texts.append(box(497, 121, "本期商店已补给：0/6次", 280, 30))
        pages = {
            1: [self._flow_card(n, p, i) for i, (n, p) in enumerate(page1)],
            2: [self._flow_card(n, p, i) for i, (n, p) in enumerate(page2)],
        }
        swipes, closed = [], []
        selected = []

        def current_items(texts=None):
            items = [dict(c) for c in pages.get(task._shop_page, [])]
            task._shop_parse = {
                "complete": True, "legacy": False, "banner_over": False,
                "cards": [dict(c) for c in items],
                "items": items, "banners": [], "unassigned": [],
                "suspicious": [], "duplicate": False}
            return items

        def select(item):
            selected.append((task._shop_page, item["name"]))
            found = any(c["name"] == item["name"]
                        for c in pages.get(task._shop_page, []))
            if not found:
                return None, []
            return item["name"], [box(950, 280, item["name"], 200, 50)]

        def click(x, y, **kw):
            # 购买条点击 = 成交（把已选中的当前页商品扣库存 1）
            if abs(x - int(task.width * 0.79)) < 5:
                for c in list(pages.get(task._shop_page, [])):
                    if c["name"] == selected[-1][1]:
                        left = (c.get("stock") or 1) - 1
                        if left > 0:
                            c["stock"] = left
                        else:
                            pages[task._shop_page].remove(c)
                        break

        def swipe(up=True):
            swipes.append(up)
            task._shop_page = 2 if up else 1
            task._shop_pages_swiped = True

        def close(texts=None):
            closed.append(True)

        task._shop_day = None        # 走真实进店初始化
        task.shop_items = current_items
        task.shop_select = select
        task.click = click
        task.find_text = lambda *a, **k: None
        task._shop_swipe = swipe
        task.close_shop = close
        return task, texts, pages, swipes, closed

    @staticmethod
    def _flow_card(name, price, i):
        return {"name": name, "price": price, "quality": "金",
                "x": 400 + (i % 3) * 200, "y": 300 + (i // 3) * 220,
                "sold_out": False, "complete": True, "stock": 1}

    def test_shop_visit_scans_two_pages_then_navigates_to_pick_page(self):
        """2027-01-01 用户口径：进店先扫第1、2页 → 挑中的商品在第1页就切回第1页买。"""
        task, texts, pages, swipes, closed = self._shop_flow_task(
            page1=[("精力饮料", 30)],
            page2=[("神之庇佑", 100)])
        # 1. 进店下滑对齐第一位商品
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [False])
        # 2. 第 1 页识别完 → 上滑扫第 2 页（不买东西）
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [False, True])
        self.assertEqual(closed, [])
        # 3. 第 2 页识别完 → 整架挑中第 1 页的精力饮料，当前屏没有 → 切回第 1 页
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [False, True, False])
        self.assertEqual(task._shop_page, 1)
        # 4. 回到第 1 页见到目标商品 → 买下精力饮料，整架导航完成
        self.assertTrue(task.handle_shop(texts))
        self.assertTrue(task._shop_nav_done)
        self.assertIn("买「精力饮料」30", "".join(task.logs))
        self.assertEqual(pages[1], [])
        self.assertEqual(closed, [])          # 买完不立刻关店

    def test_shop_visit_current_page_first_then_other_then_exit_writes_stock(self):
        """买完看当前页 → 当前页空切另一页 → 另一页也没有（两页都空）→ 离店写库存。"""
        task, texts, pages, swipes, closed = self._shop_flow_task(
            page1=[("神之庇佑", 100)],
            page2=[("精力饮料", 30), ("神之庇佑", 100)])
        for _ in range(3):
            self.assertTrue(task.handle_shop(texts))
        # 扫完两页后当前停在第 2 页，精力饮料就在当前页 → 原地买，不再切页
        self.assertEqual(swipes, [False, True])
        self.assertIn("买「精力饮料」30", "".join(task.logs))
        # 当前页（第 2 页）只剩神之庇佑 → 切去另一页（第 1 页）
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(swipes, [False, True, False])
        self.assertEqual(task._shop_page, 1)
        # 第 1 页也只有神之庇佑（另一页也确认没货）→ 离店写库存，不再回滑
        self.assertTrue(task.handle_shop(texts))
        self.assertEqual(closed, [True])
        self.assertEqual(swipes, [False, True, False])
        names = [i["name"] for i in task._shop_stock["items"]]
        self.assertEqual(names, ["神之庇佑"])
        self.assertNotIn("精力饮料", names)

    def test_shop_partial_overlap_both_empty_closes_without_extra_swipes(self):
        """一页不满/重叠画面（第二屏只露出第一屏末尾几件）且都没货：直接关店，不来回滑。"""
        task, texts, pages, swipes, closed = self._shop_flow_task(
            page1=[("神之庇佑", 100), ("神之庇佑", 100), ("神之庇佑", 100),
                   ("神之庇佑", 100), ("神之庇佑", 100), ("神之庇佑", 100)],
            page2=[("神之庇佑", 100), ("神之庇佑", 100)])  # 只是末尾重叠
        # 进店第 1 页无货 → 照样上滑扫第 2 页；第 2 页也没货 → 关店，不回头空滑
        self.assertTrue(task.handle_shop(texts))   # 对齐下滑
        self.assertTrue(task.handle_shop(texts))   # 上滑看第 2 页
        self.assertTrue(task.handle_shop(texts))   # 第 2 页也没货 → 关店
        self.assertEqual(swipes, [False, True])
        self.assertEqual(closed, [True])

    def test_shop_one_page_store_closes_without_looping(self):
        """一页店（商品不足 6 件，上滑后还是同一批）：能买到本页商品，买完后至多核对一次就关店。"""
        task, texts, pages, swipes, closed = self._shop_flow_task(
            page1=[("精力饮料", 30), ("神之庇佑", 100)],
            page2=[("精力饮料", 30), ("神之庇佑", 100)])
        self.assertTrue(task.handle_shop(texts))   # 对齐下滑
        self.assertTrue(task.handle_shop(texts))   # 上滑扫第 2 页
        self.assertEqual(swipes, [False, True])
        # 第 2 页有精力饮料 → 直接买下
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料」30", "".join(task.logs))
        # 同一屏共享货架：两屏的精力饮料都买光
        pages[1] = [c for c in pages[1] if c["name"] != "精力饮料"]
        for _ in range(3):
            task.handle_shop(texts)               # 关店后 flow 主循环不再调 handle_shop
        self.assertEqual(closed[:1], [True])       # 确实离店
        self.assertLessEqual(len(swipes), 4)       # 至多来回核对一次，不无限往返

    def test_shop_global_pick_does_not_get_stuck_buying_blue_on_page2(self):
        """2027-01-01 实跑 bug 回归：
        第 1 页有金「防守秘籍++」(130 金)，第 2 页有 0 元「白神的馈赠」和多张蓝秘籍。
        正确顺序 = 先买 0 元馈赠 → 回第 1 页买金「防守秘籍++」→ 才轮到蓝秘籍。
        绝不留在第 2 页把蓝秘籍先买光。
        """
        task, texts, pages, swipes, closed = self._shop_flow_task(
            page1=[("防守秘籍++", 130), ("神之庇佑", 100)],
            page2=[("白神的馈赠", 0), ("运控秘籍", 60), ("专属饮料", 60)],
            money=1067, week=6, day="一", style="商店流")

        # 按商品真实品质取色：防守秘籍++ 是金，运控/专属饮料是蓝，白神的馈赠是金。
        def q_of(name):
            return "蓝" if name in ("运控秘籍", "专属饮料") else "金"

        task.card_quality = lambda name, pt: (q_of(name), 30, 150)
        for cards in pages.values():
            for c in cards:
                c["quality"] = q_of(c["name"])

        # 1. 对齐下滑；2. 第1页扫完上滑去第2页；3. 第2页见到0元馈赠 → 原地买下
        for _ in range(3):
            self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「白神的馈赠」0", "".join(task.logs))

        # 关键断言：买完馈赠后不能就地买第 2 页的蓝卡，而是先切回第 1 页，再买下金防守秘籍++
        self.assertTrue(task.handle_shop(texts))       # 第 4 拍：切回第 1 页
        self.assertEqual(task._shop_page, 1,
                         "买完 0 元馈赠后必须回第 1 页买金防守秘籍++，不能留在第 2 页买蓝卡")
        self.assertNotIn("买「运控秘籍」", "".join(task.logs))
        self.assertTrue(task.handle_shop(texts))       # 第 5 拍：在第 1 页买下金防守秘籍++
        self.assertIn("买「防守秘籍++」", "".join(task.logs))

        for _ in range(12):
            if closed:
                break
            task.handle_shop(texts)
        self.assertTrue(closed)
        logs = "".join(task.logs)
        self.assertLess(logs.index("买「防守秘籍++」"), logs.index("买「运控秘籍」"))
        self.assertLess(logs.index("买「防守秘籍++」") if "买「防守秘籍++」" in logs
                        else logs.index("买「防守秘籍++」"), logs.index("买「专属饮料」"))

    def test_shop_global_pick_removes_gone_item_after_two_misses(self):
        """记忆里的商品已不在架上、且页面有残缺未确认卡无法整页覆盖时，最多找 2 次就移出记忆。"""
        task, texts, pages, swipes, closed = self._shop_flow_task(
            page1=[("防守秘籍++", 130), ("投射秘籍+", 100)],
            page2=[("神之庇佑", 100)],
            money=1067, week=6, day="一", style="商店流")
        for _ in range(3):
            self.assertTrue(task.handle_shop(texts))
        self.assertIn("防守秘籍++", task._shop_visit)

        # 模拟：金防守秘籍已被补货刷走，且画面处于旧文本兜底模式（legacy=True → 不按页清空记忆）
        pages[1] = [c for c in pages[1] if c["name"] != "防守秘籍++"]
        real_parse = task.shop_parse if hasattr(task, "shop_parse") else None

        orig_items = task.shop_items
        def legacy_items(texts=None):
            it = orig_items(texts)
            task._shop_parse["legacy"] = True
            return it
        task.shop_items = legacy_items

        for _ in range(14):
            if closed:
                break
            task.handle_shop(texts)
        logs = "".join(task.logs)
        self.assertIn("移出货架记忆", logs)
        self.assertTrue(closed, "清掉幻影记忆后必须能正常买剩余商品或确认两页无货后离店")

    def test_shop_global_pick_keeps_item_when_swipe_not_settled_yet(self):
        """找金商品途中第一次滑没到位（画面还在第 2 页）→ 第一次扑空不删记忆，第二次滑到位买下。"""
        task, texts, pages, swipes, closed = self._shop_flow_task(
            page1=[("防守秘籍++", 130)],
            page2=[("白神的馈赠", 0)],
            money=1067, week=6, day="一", style="商店流")
        for _ in range(3):
            self.assertTrue(task.handle_shop(texts))
        # 前 3 拍：下滑对齐 → 上滑扫第2页 → 买下第2页 0 元馈赠
        self.assertIn("买「白神的馈赠」0", "".join(task.logs))
        self.assertIn("防守秘籍++", task._shop_visit)

        state = {"down": 0}

        def sticky_swipe(up=True):
            swipes.append(up)
            if not up:
                state["down"] += 1
                # 第一次下滑惯性没到位（仍在第 2 页），第二次才回第 1 页
                if state["down"] == 1:
                    return
            task._shop_page = 2 if up else 1

        task._shop_swipe = sticky_swipe
        # 第 4 拍：发起回第 1 页（没滑到位）
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("防守秘籍++", task._shop_visit)
        # 第 5 拍：发现仍不在屏 → 再滑一次（这次到位）
        self.assertTrue(task.handle_shop(texts))
        # 第 6 拍：在第 1 页看到并买下金防守秘籍++
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「防守秘籍++」", "".join(task.logs))


    def test_shop_select_rejects_stale_detail_title(self):
        """购买前标题校验：右侧还是上一件时返回 None。"""
        task = FakeTask([
            box(int(1920 * 0.80) - 100, int(1080 * 0.26) - 20, "大乐透", 200, 40),
        ])
        title, _ = task.shop_select({"name": "老板的馈赠+", "x": 400, "y": 300})
        self.assertIsNone(title)

    def test_shop_select_accepts_window_resolved_long_name(self):
        """长名截成「导妙防守秘籍+」时，右侧完整标题应通过候选校验。"""
        task = FakeTask([
            box(int(1920 * 0.80) - 100, int(1080 * 0.26) - 20,
                "奇妙防守秘籍++", 200, 40),
        ])
        title, _ = task.shop_select(
            {"name": "导妙防守秘籍+", "x": 400, "y": 300})
        self.assertEqual(title, "奇妙防守秘籍++")

    def test_shop_four_regions_resolve_super_shirakami_manual_from_fixture(self):
        """2027-01-01 用户实拍（1264×711 游戏画面，主人指定四框）：
        卡面截断成「白神的训练手」，旧详情框右边界 0.90 把详情标题「册」切掉 → 未识别暂停。
        新四框：红框读全名「超·白神的训练手册」、蓝框读效果「两个推荐属性+28+5」、
        黑框购买条无数字（只写「购买」）回填 0 元；冬季守卫开启也不进 guard_unknown。"""
        import os
        from unittest import mock
        from src.tasks.training import winter_review
        fixture = os.path.join(
            os.path.dirname(__file__), "fixtures", "shop",
            "winter_super_shirakami_manual.txt")
        texts = []
        with open(fixture, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                name, coords, _conf = line.split("\t")
                x, y, w, h = (int(v) for v in coords.strip("()").split(","))
                texts.append(box(x, y, name, w, h))
        task = FakeTask(texts, config={"商店购买策略": "红包→彩→金→紫",
                                       "训练代码": "雪原越冬"})
        task._style = task._style_name = None
        task._style = "商店流"
        task._style_name = "白神时久"
        task._shop_try_key = (3, "一")
        task._shop_day = (3, "一")
        task._shop_page = 2
        task._shop_seeded = True
        task._shop_seed_pages = {1, 2}
        task._shop_visit = {}
        task._winter_guard = True
        task.read_money = lambda texts=None: 1683
        # 冬季守卫在开发版会置 _winter_wait、安装版会置 paused；测试里模拟「一旦误触即暂停」
        task._winter_wait = None

        with mock.patch.object(winter_review, "guard_unknown") as guarded:
            self.assertTrue(task.handle_shop(texts))

        guarded.assert_not_called()
        self.assertIsNone(task._winter_wait)
        logs = "".join(task.logs)
        self.assertIn("买「超·白神的训练手册」0", logs)

    def test_shop_four_regions_reconcile_name_effect_price_fields(self):
        """单件残名卡走 probe_shop_detail：名字/效果/价格三字段分别归位、不串「购买」后缀。"""
        import os
        fixture = os.path.join(
            os.path.dirname(__file__), "fixtures", "shop",
            "winter_super_shirakami_manual.txt")
        all_texts = []
        with open(fixture, encoding="utf-8") as f:
            for line in f:
                name, coords, _ = line.strip().split("\t")
                x, y, w, h = (int(v) for v in coords.strip("()").split(","))
                all_texts.append(box(x, y, name, w, h))
        task = FakeTask(all_texts)
        orig_ocr_region = task._ocr_region

        def region_ocr(region_name=None, box=None):
            if box is None:
                return all_texts
            return [t for t in all_texts
                    if box.x <= t.x + t.width / 2 <= box.x + box.width
                    and box.y <= t.y + t.height / 2 <= box.y + box.height]

        task._ocr_region = region_ocr
        item = {"name": "·白神的训练手", "price": None, "quality": "金",
                "x": 940, "y": 680}
        detail = task.probe_shop_detail(item)
        self.assertEqual(item["name"], "超·白神的训练手册")
        self.assertEqual(detail, "两个推荐属性+28")   # 不含标题字、不混「购买」后缀
        self.assertEqual(item["price"], 0)

    def test_shop_price_above_200_triggers_detail_and_overwrites_with_bar_price(self):
        """主人 2027-01-01 指定：卡面价格 >= 200（如原价 30 + 现价 0 粘连成「300」）→ 详情二次确认，
        用黑框购买条的真实价格覆盖误读价；150/130 正常档位不受影响；黑框只写「购买」无数字 → 0。"""
        task = FakeTask([])
        # 1) 价格 >=200 一律 needs_detail（哪怕名字是截断残名）；150 正常价不触发
        card = {"name": "超·白神特制饮", "price": 300, "orig_price": 300}
        self.assertTrue(task._shop_price_above_tier(card))
        self.assertTrue(task._shop_price_above_tier(
            {"name": "超·白神特制饮料", "price": 200, "orig_price": 200}))
        self.assertFalse(task._shop_price_above_tier(
            {"name": "投射教科书+", "price": 150, "orig_price": 150}))
        self.assertFalse(task._shop_price_above_tier(
            {"name": "超·白神特制饮料", "price": 30, "orig_price": 30}))

        # 2) probe_shop_detail 对 >=200 的价格用黑框读到的 30 覆盖
        bar30 = [box(int(1920 * 0.80) - 30, int(1080 * 0.82) - 15, "30", 60, 30)]
        task.shop_select = lambda item: ("超·白神的训练手册", list(bar30))
        item = {"name": "超·白神的训练", "price": 300, "quality": "金", "x": 500, "y": 300}
        task.probe_shop_detail(item)
        self.assertEqual(item["price"], 30)
        self.assertEqual(item["name"], "超·白神的训练手册")

        # 3) 黑框只写「购买」无数字 → 覆盖为 0（免费）
        bar_free = [box(int(1920 * 0.80) - 30, int(1080 * 0.82) - 15, "购买", 60, 30)]
        task.shop_select = lambda item: ("超·白神特制饮料", list(bar_free))
        item2 = {"name": "超·白神特制饮", "price": 300, "quality": "金", "x": 500, "y": 300}
        task.probe_shop_detail(item2)
        self.assertEqual(item2["price"], 0)
        self.assertEqual(item2["name"], "超·白神特制饮料")

        # 4) 完整流程：>=200 卡先点详情确认，下一拍命中 verified 缓存直接按真实价买，不重复点详情
        c1 = {"name": "超·白神特制饮", "price": 300, "quality": "金",
              "hue": 30, "sat": 150, "x": 400, "y": 300,
              "sold_out": False, "complete": False, "stock": 1,
              "needs_detail": True}
        task2, shop_texts = self._shop([("超·白神特制饮", 300)], money=500, week=3, day="二")
        task2._shop_parse = {
            "complete": False, "legacy": False, "banner_over": False,
            "banners": [], "cards": [dict(c1)], "items": [],
            "unassigned": [], "suspicious": [], "duplicate": False}
        task2.shop_items = lambda texts=None: []
        calls = []

        def fake_details(items, money):
            # 与真实 read_shop_details 一致：已知且不缺价/不需详情的卡直接跳过
            from src.tasks.training import codex
            pending_items = [
                it for it in items
                if not (codex.known(it.get("name")) and it.get("price") is not None
                        and not it.get("needs_detail"))
            ]
            if not pending_items:
                return
            for it in pending_items:
                calls.append(1)
                it["name"] = "超·白神特制饮料"
                it["price"] = 30
                it["detail"] = "精力+70"
                it["detail_category"] = "stamina"
                it["stamina_amount"] = 70

        task2.read_shop_details = fake_details
        task2.top_bar = lambda texts=None: {"stamina": 20, "stamina_max": 130}
        task2.handle_shop(shop_texts)
        self.assertEqual(calls, [1])     # 详情确认了 1 次
        task2.handle_shop(shop_texts)    # 第二拍缓存命中，不再点详情
        self.assertEqual(len(calls), 1)
        self.assertIn("买「超·白神特制饮料」30", "".join(task2.logs))

    def test_real5_engine_style_exclusive_priority(self):
        """2027-01-01 主人指定：Real5现实引擎（原价 100，7 折 70）不新增类别，
        放进流派专属（shop_effect + exclusive）→ 只要出现就优先购买（与鹿神护符同一最优先档）。"""
        from src.tasks.training import codex, season
        from src.tasks.training.strategy import styles as styles_mod
        codex.set_season(season.WINTER)
        item = codex.lookup("Real5现实引擎")
        self.assertIsNotNone(item)
        self.assertEqual(item["category"], "shop_effect")   # 不新增 spec 类别
        self.assertTrue(item["exclusive"])
        self.assertEqual(item["base_value"], 100)
        for st in styles_mod.STYLES:
            self.assertIn(st, item["styles"])

        # 各流派下它都在「商店专属效果优先」档位，优先于现金/免费/精力商品
        for st in ("商店流", "训练流", "扭蛋流"):
            task = FakeTask([], config={"商店购买策略": "红包→彩→金→紫"})
            task._style = st
            task.shop_date = lambda: (3, "三")
            task.training_days_left = lambda: 10
            items = [
                {"name": "Real5现实引擎", "price": 70, "quality": "金", "y": 0},
                {"name": "白神的馈赠", "price": 0, "quality": "金", "y": 1},
                {"name": "精力饮料", "price": 20, "quality": "紫", "y": 2},
            ]
            pick, why = task.pick_shop_item(items, 500, "红包→彩→金→紫")
            self.assertEqual(pick["name"], "Real5现实引擎", st)
            self.assertIn("专属效果优先", why)

        # 不破 120 预留（与流派专属一致）：钱只有 160（扣 120 预留剩 40 < 70）时不提前买
        t2 = FakeTask([], config={"商店购买策略": "红包→彩→金→紫"})
        t2._style = "商店流"
        t2.shop_date = lambda: (3, "三")
        t2.training_days_left = lambda: 10
        pick_low, _ = t2.pick_shop_item(
            [{"name": "Real5现实引擎", "price": 70, "quality": "金", "y": 0}],
            160, "红包→彩→金→紫")
        self.assertIsNone(pick_low)
        # 策略「不买」仍否决
        pick_none, _ = t2.pick_shop_item(
            [{"name": "Real5现实引擎", "price": 70, "quality": "金", "y": 0}],
            500, "不买")
        self.assertIsNone(pick_none)

    def test_unknown_shop_detail_saved_once_in_dev(self):
        """2026-12-17：未收录商品详情页存图（源码直跑=开发版），同名每局一次。"""
        from unittest import mock
        from src.tasks.training import config_spec
        task = FakeTask([])
        calls = []

        class Ev:
            round_id = "TEST"

            def dump_unknown(self, texts, tag, frame=None, step=0, header=""):
                calls.append((tag, header))
                return "unknown/base"

        task.evidence = Ev()
        item = {"name": "未收录测试品", "price": 100, "quality": "金"}
        task.note_unknown_shop_detail(item, "全属性+3", [])
        task.note_unknown_shop_detail(item, "全属性+3", [])
        self.assertEqual(len(calls), 1)
        tag, header = calls[0]
        self.assertEqual(tag, "codex_商品详情_未收录测试品")
        self.assertIn("详情=全属性+3", header)
        self.assertIn("初步分类=attribute", header)
        # 图鉴已知商品不存详情样本
        task.note_unknown_shop_detail(
            {"name": "摇摆专属饮料", "price": 130, "quality": "金"},
            "全属性+3", [])
        self.assertEqual(len(calls), 1)
        # 打包版不落盘（开发版判定 = 源码直跑）
        with mock.patch.object(config_spec, "is_dev_build", return_value=False):
            task.note_unknown_shop_detail(
                {"name": "另一个未收录", "price": 60, "quality": "紫"},
                "全属性+3", [])
        self.assertEqual(len(calls), 1)

    def test_shop_details_skip_known_and_cache_unknown(self):
        """2026-12-17：catalog 已知商品不点详情；未收录的点一次并存缓存。"""
        task = FakeTask([])
        calls = []
        task.probe_shop_detail = (
            lambda item: calls.append(item["name"]) or "全属性+3")
        known = [{"name": "摇摆专属饮料", "price": 130, "quality": "金",
                  "x": 785, "y": 338}]
        task.read_shop_details(known, 1500)
        self.assertEqual(calls, [])
        self.assertNotIn("detail_category", known[0])
        unknown = [{"name": "未收录测试品", "price": 100, "quality": "金",
                    "x": 357, "y": 338}]
        task.read_shop_details(unknown, 1500)
        self.assertEqual(calls, ["未收录测试品"])
        self.assertEqual(unknown[0]["detail_category"], "attribute")
        # 同一名字下一拍走缓存，不再点
        task.read_shop_details(
            [{"name": "未收录测试品", "price": 100, "quality": "金",
              "x": 357, "y": 338}], 1500)
        self.assertEqual(calls, ["未收录测试品"])

    def test_close_shop_clicks_x_ink_center_not_box_center(self):
        """OCR 框左右留白不对称 → 点框内墨迹质心（框中心会偏左一两个像素）。"""
        task, texts = self._shop([("精力饮料", 30)])
        texts.append(box(1344, 120, "X", 26, 27))
        frame = np.full((1080, 1920, 3), 255, dtype=np.uint8)
        frame[126:141, 1356:1367] = (40, 40, 40)     # 墨迹在框内偏右
        task._executor.frame = frame
        task.close_shop(texts)
        self.assertEqual(task.actions[-1], ("click", 1361, 133))

    def test_close_shop_fallback_is_measured_x_center(self):
        """2026-12-10 实跑：关店那拍 OCR 漏读 X → 兜底必须落在真 X 上。

        旧值 (0.94, 0.11) 在 823 高的窗口点 (1375,90)，真 X 在 (1357,133)，
        用户看到的就是「点高了一点点」。
        """
        task, texts = self._shop([("精力饮料", 30)])
        task.close_shop(texts)
        self.assertEqual(task.actions[-1],
                         ("click", int(1920 * 0.931), int(1080 * 0.162)))

    def test_close_shop_ignores_card_x_and_merged_x1(self):
        """售罄卡的大 X、OCR 拼出的「X1」都不是关闭按钮 → 走兜底坐标。"""
        for decoy in (box(1254, 563, "X", 49, 50), box(1344, 120, "X1", 26, 27)):
            task, texts = self._shop([("精力饮料", 30)])
            texts.append(decoy)
            task.close_shop(texts)
            self.assertEqual(
                task.actions[-1][1:],
                (int(1920 * 0.931), int(1080 * 0.162)), decoy.name)

    def test_shop_purchase_stops_when_title_does_not_match(self):
        """点卡后右侧对不上（售罄/冻结，点了也没用）→ 不点购买条，跳过该件。"""
        task, texts = self._shop([("精力饮料", 30)], money=200)
        task.shop_select = lambda item: (None, [])
        closed = []
        task.finish_shop = lambda texts=None: closed.append(True)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("右侧详情对不上", "".join(task.logs))
        self.assertNotIn("买「精力饮料」", "".join(task.logs))
        self.assertEqual(closed, [])

    def test_shop_frozen_toast_does_not_skip_before_retry(self):
        """2026-12-25 实拍：首拍标题没切出残留冻结提示 → 不能直接判白神的馈赠冻结跳过。"""
        task, texts = self._shop([("白神的馈赠", 0)], money=530)
        selects = []

        def select(item):
            selects.append(item["name"])
            if len(selects) == 1:
                return None, []
            return "白神的馈赠", [box(950, 500, "零用钱+50", 200, 40)]

        task.shop_select = select
        task._ocr_region = lambda *a, **k: [
            box(600, 450, "该商品已冻结，将温度提升至-20°以上以解锁", 500, 30)]
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("下一拍重试", "".join(task.logs))
        self.assertNotIn("已冻结", "".join(task.logs))
        self.assertNotIn("白神的馈赠", task._shop_frozen_names)
        task.handle_shop(texts)
        self.assertIn("买「白神的馈赠」", "".join(task.logs))
        self.assertNotIn("白神的馈赠", task._shop_frozen_names)

    def test_shop_true_frozen_toast_skips_after_retry(self):
        """连续两次对不上且屏幕有冻结提示 → 才判定冻结并加入跳过名单。"""
        task, texts = self._shop([("白神的馈赠", 0)], money=530)
        task.shop_select = lambda item: (None, [])
        task._ocr_region = lambda *a, **k: [
            box(600, 450, "该商品已冻结，将温度提升至-20°以上以解锁", 500, 30)]
        self.assertTrue(task.handle_shop(texts))     # 第 1 次：重试
        self.assertNotIn("白神的馈赠", task._shop_frozen_names)
        self.assertTrue(task.handle_shop(texts))     # 第 2 次：确认冻结
        self.assertIn("白神的馈赠", task._shop_frozen_names)
        self.assertIn("已冻结", "".join(task.logs))
        self.assertNotIn("买「白神的馈赠」", "".join(task.logs))

    def test_shop_skips_title_mismatch_and_buys_other(self):
        """2026-12-25：连续两次标题对不上才跳过该件，同屏其它可买的继续买。

        2027-01-01 精力商品改成低级先买后，先被选中的是 精力饮料（基础款）。
        """
        task, texts = self._shop([("精力饮料", 30), ("精力饮料+", 50)],
                                 money=500)
        task.shop_select = lambda item: (None, []) if item["name"] == "精力饮料" \
            else (item["name"], [])
        self.assertTrue(task.handle_shop(texts))     # 第 1 次：先重试下一拍
        self.assertIn("右侧详情对不上", "".join(task.logs))
        self.assertNotIn("买「精力饮料」", "".join(task.logs))
        self.assertTrue(task.handle_shop(texts))     # 第 2 次：仍对不上 → 跳过
        self.assertTrue(task.handle_shop(texts))     # 第 3 次：挑下一个买
        self.assertIn("买「精力饮料+」", "".join(task.logs))

    def test_shop_title_mismatch_retries_then_buys_gift(self):
        """2026-12-25 实拍 21:57：补货/转场帧点神秘补给箱详情还是上一件 → 下一拍重试成功。"""
        task, texts = self._shop([("神秘补给箱", 0)], money=121, quality="蓝")
        selects = []

        def select(item):
            selects.append(item["name"])
            if len(selects) == 1:
                return None, []
            return "神秘补给箱", [box(950, 500, "随机一个属性+20", 200, 40)]

        task.shop_select = select
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("下一拍重试", "".join(task.logs))
        self.assertNotIn("买「神秘补给箱」", "".join(task.logs))
        task.handle_shop(texts)
        self.assertIn("买「神秘补给箱」", "".join(task.logs))

    def test_shop_week6_nugget_style_only_cash_and_stamina(self):
        """2026-12-17：扭蛋流/小游戏流最后一天前只买现金+精力；预留 120 照旧。"""
        for style in ("扭蛋流", "小游戏流"):
            task, texts = self._shop([("精力饮料", 30)], money=120, week=6,
                                     style=style)
            self.assertTrue(task.handle_shop(texts))
            self.assertNotIn("买「精力饮料」", "".join(task.logs))
            self.assertIn("要留 120", "".join(task.logs))
            # 必拿（老板的馈赠）照拿
            task, texts = self._shop([("老板的馈赠", 0)], money=0, week=6,
                                     style=style)
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("买「老板的馈赠」", "".join(task.logs))
            # 教科书不买；特训牛奶改精力增益类、流派通用，照买
            task, texts = self._shop([("投射教科书", 100)],
                                     money=300, week=6, style=style)
            self.assertTrue(task.handle_shop(texts))
            self.assertNotIn("买「", "".join(task.logs))
            task, texts = self._shop([("特训牛奶", 50)],
                                     money=300, week=6, style=style)
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("买「特训牛奶」", "".join(task.logs))

    def test_shop_week7_saturday_nugget_style_only_cash(self):
        """2026-12-17：最后一天前属性不买；第 7 周周六扭蛋/小游戏只剩现金。"""
        for style in ("扭蛋流", "小游戏流"):
            task, texts = self._shop([("弹跳秘籍+", 100)], money=300, week=7,
                                     day="六", style=style)
            task.info["attrs"] = {"弹跳": 800}
            task._attr_caps = {"弹跳": 1575}
            self.assertTrue(task.handle_shop(texts))
            self.assertNotIn("买「弹跳秘籍+」", "".join(task.logs))
            self.assertIn("最后一周", "".join(task.logs))
            # 第 7 周周日（最后一天）：只买属性清余额
            task, texts = self._shop([("弹跳秘籍+", 100)], money=300, week=7,
                                     day="日", style=style)
            task.info["attrs"] = {"弹跳": 800}
            task._attr_caps = {"弹跳": 1575}
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("买「弹跳秘籍+」", "".join(task.logs))

    def test_shop_week6_training_style_buys_allowed_categories(self):
        """2026-12-17：训练流/商店流第 6 周可买精力（预留 120 照旧）。"""
        for style in ("训练流", "商店流"):
            task, texts = self._shop([("精力饮料+", 50)], money=300,
                                     week=6, style=style)
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("买「精力饮料+」", "".join(task.logs))

    def test_shop_attribute_special_beats_all_attr(self):
        """2026-12-09：属性类内部全属性排在其他专项之后。"""
        task, texts = self._shop(
            [("全能饮料+", 110), ("意识秘籍+", 100)],
            money=500, quality="金", week=7, day="日")
        task.configured_captain = lambda: "佐久间雨乃"   # 大前 → 弹跳/防守
        task.info["attrs"] = {"意识": 800}
        task._attr_caps = {"意识": 1575}
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「意识秘籍+」", "".join(task.logs))

    def test_shop_same_color_kind_order(self):
        """2026-12-17：训练流专属档内 教程/指导书 > 教科书；教程与指导书同级按数值。"""
        task, texts = self._shop(
            [("投射教科书", 100), ("器材指导教程", 100)],
            money=500, quality="紫", style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「器材指导教程」", "".join(task.logs))

        task, texts = self._shop(
            [("投射教科书", 100), ("器材指导书", 100)],
            money=500, quality="紫", style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「器材指导书」", "".join(task.logs))

        # 同档：教程(40%) 比 指导书(20%) 先
        task, texts = self._shop(
            [("器材指导书", 100), ("器材指导教程", 100)], money=500,
            quality="紫", style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「器材指导教程」", "".join(task.logs))

    def test_shop_tier_beats_quality(self):
        """2026-12-17：专属档位先于品质（紫教程 > 金教科书）。"""
        task, texts = self._shop([("投射教科书", 100), ("器材指导教程", 100)],
                                 money=500, style="训练流")
        task.card_quality = lambda name, pt: (
            "金" if "教科书" in name.name else "紫", 30, 150)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「器材指导教程」", "".join(task.logs))

    def test_shop_attribute_sub_order(self):
        """2026-11-13：属性内 优先属性 > 专属饮料 > 奇妙秘籍 > 其他。"""
        def task_with(items):
            task, texts = self._shop(items, money=500, quality="金",
                                     week=7, day="日")
            task.configured_captain = lambda: "佐久间雨乃"   # 大前 → 弹跳/防守
            task.info["attrs"] = {"弹跳": 800, "投射": 800}
            task._attr_caps = {"弹跳": 1575, "投射": 1575}
            return task, texts

        # 优先属性 > 专属
        task, texts = task_with([("专属饮料++", 130), ("弹跳秘籍++", 130)])
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「弹跳秘籍++」", "".join(task.logs))
        # 专属 > 奇妙 > 普通
        task, texts = task_with(
            [("投射秘籍++", 130), ("奇妙投射秘籍++", 70), ("专属饮料++", 130)])
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「专属饮料++」", "".join(task.logs))

    def test_shop_skips_attr_with_small_gap(self):
        """2026-11-13：属性缺口 < 100 → 不买该属性的商品（最后一天也适用）。"""
        task, texts = self._shop([("弹跳秘籍+", 100), ("意识秘籍+", 100)],
                                 money=500, quality="金", week=7, day="日")
        task.configured_captain = lambda: "佐久间雨乃"
        task.info["attrs"] = {"弹跳": 1500, "意识": 800}
        task._attr_caps = {"弹跳": 1575, "意识": 1575}
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「弹跳秘籍+」", "".join(task.logs))
        self.assertIn("买「意识秘籍+」", "".join(task.logs))

    def test_arcade_skips_card_with_small_gap(self):
        """2026-11-13：属性缺口 < 100 → 不买该属性小游戏。"""
        task, texts = self._arcade()
        task.configured_captain = lambda: "佐久间雨乃"   # 大前 → 弹跳/防守
        task.info["attrs"] = {"弹跳": 1500}
        task._attr_caps = {"弹跳": 1575}
        self.assertTrue(task.handle_arcade(texts))
        self.assertIn("没有「自动」", "".join(task.logs))

    def test_gacha_skips_attr_with_small_gap(self):
        """2026-11-13：属性缺口 < 100 → 不买该属性扭蛋。"""
        task = FakeTask([])
        cards = [{"name": "弹跳增加++", "quality": "金", "price": 100,
                  "mate": False, "enhanced": False, "clear": False,
                  "effect": "", "recover": 0, "x": 0, "y": 0}]
        best, _detail, _all = task.gacha_candidates(
            cards, stamina=100, stamina_max=130, money=500,
            priority={"弹跳"}, attrs={"弹跳": 1500},
            caps={"弹跳": 1575}, gap_limit=100)
        self.assertIsNone(best)

    def test_random_effect_item_ranked_last(self):
        """随机效果商品（偶然饮料）排最后；专属饮料是确定的、不降档。

        2026-11-14 用户口径：偶然饮料 = 随机一个属性+N，期望值只有 N/6；
        专属饮料 = 两个推荐属性+N，效果**确定**，保持原档。
        """
        from src.tasks.training.attributes import is_random_effect
        self.assertTrue(is_random_effect("偶然饮料+"))
        self.assertTrue(is_random_effect("随机加成"))
        self.assertFalse(is_random_effect("专属饮料+"))
        self.assertFalse(is_random_effect("弹跳秘籍+"))

    def test_shop_random_drink_ranked_after_determined(self):
        task, texts = self._shop(
            [("偶然饮料+", 50), ("弹跳秘籍+", 100)], money=300, week=7,
            day="日", quality="紫")
        task.info["attrs"] = {"弹跳": 800}
        task._attr_caps = {"弹跳": 1575}
        self.assertTrue(task.handle_shop(texts))
        log = "".join(task.logs)
        self.assertIn("买「弹跳秘籍+」", log)

    def test_shop_week7_skips_paid_drink(self):
        """2026-12-17：最后一天前属性不买（非商店流）；第 7 周整周牛奶/精力也被滤掉 →
        周一到周六只剩现金可买。2026-12-19 起商店流可以买属性，这里用训练流测。"""
        task, texts = self._shop([("精力饮料", 30), ("弹跳秘籍++", 100)],
                                 money=300, week=7, style="训练流")
        self.assertTrue(task.handle_shop(texts))
        log = "".join(task.logs)
        self.assertNotIn("买「精力饮料」", log)
        self.assertNotIn("买「弹跳秘籍++」", log)
        # 只剩付费饮料 → 关店
        task, texts = self._shop([("精力饮料", 30)], money=300, week=7)
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「精力饮料」", "".join(task.logs))

    # ---------- 第7周周日：最后一场比赛，只买属性商品（蓝/白也买） ----------

    def test_final_match_buys_blue_attribute(self):
        """第7周周日：平时不买的蓝色属性，这时可以买。"""
        task, texts = self._shop(
            [("弹跳秘籍+", 100)], money=300, week=7, day="日", quality="蓝")
        task.info["attrs"] = {"弹跳": 800}
        task._attr_caps = {"弹跳": 1575}
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「弹跳秘籍+」", "".join(task.logs))

    def test_final_week_skips_attribute_and_equipment(self):
        """2026-12-17：第 7 周平日属性留到最后一天；器材/教科书也被滤掉 → 关店。"""
        task, texts = self._shop(
            [("器材指导书", 80), ("弹跳教科书+", 100), ("弹跳秘籍+", 100)],
            money=300, week=7, day="六", quality="金", style="训练流")
        task.info["attrs"] = {"弹跳": 800}
        task._attr_caps = {"弹跳": 1575}
        self.assertTrue(task.handle_shop(texts))
        log = "".join(task.logs)
        self.assertNotIn("买「弹跳秘籍+」", log)
        self.assertNotIn("买「器材指导书」", log)
        self.assertNotIn("买「弹跳教科书+」", log)
        self.assertIn("最后一周", log)

    def test_final_match_skips_equipment_and_textbook(self):
        """第7周周日（最后一场比赛）：器材/教科书兑现不了 → 不买。

        2026-11-14 用户口径恢复：a994fc0 定的「最后一场只买属性商品」，
        被 e98140d（改成「跟平时一样」）误删了。
        """
        task, texts = self._shop(
            [("器材指导书", 80), ("弹跳教科书+", 100), ("弹跳秘籍+", 100)],
            money=300, week=7, day="日", quality="金")
        task.info["attrs"] = {"弹跳": 800}
        task._attr_caps = {"弹跳": 1575}
        self.assertTrue(task.handle_shop(texts))
        log = "".join(task.logs)
        self.assertIn("买「弹跳秘籍+」", log)
        self.assertNotIn("买「器材指导书」", log)
        self.assertNotIn("买「弹跳教科书+」", log)

    def test_final_match_still_checks_attribute_gap(self):
        """缺口 < 缺口排除阈值 → 最后一场比赛也不买。"""
        task, texts = self._shop(
            [("弹跳秘籍+", 100)], money=300, week=7, day="日", quality="彩")
        task.info["attrs"] = {"弹跳": 1500}
        task._attr_caps = {"弹跳": 1575}      # 缺口 75 < 100
        self.assertTrue(task.handle_shop(texts))
        log = "".join(task.logs)
        self.assertIn("关店", log)
        self.assertNotIn("买「弹跳秘籍+」", log)

    def test_final_match_still_skips_white(self):
        """唯一放开的是蓝色；白色仍不买。"""
        task, texts = self._shop(
            [("弹跳秘籍+", 100)], money=300, week=7, day="日", quality="白")
        task.info["attrs"] = {"弹跳": 800}
        task._attr_caps = {"弹跳": 1575}
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("只剩蓝/白商品", "".join(task.logs))

    def test_final_match_only_on_sunday(self):
        """最终日规则只在周日启用；第 6 周起蓝卡已放开，周六蓝属性也买。"""
        task, texts = self._shop(
            [("弹跳秘籍+", 100)], money=300, week=7, day="六", quality="蓝")
        task.info["attrs"] = {"弹跳": 800}
        task._attr_caps = {"弹跳": 1575}
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「弹跳秘籍+」", "".join(task.logs))

    def test_final_match_needs_day(self):
        """星期读不到时不猜「最后一场」：保守不买属性。"""
        task, texts = self._shop(
            [("弹跳秘籍+", 100)], money=300, week=7, day=None, quality="蓝")
        task.info["attrs"] = {"弹跳": 800}
        task._attr_caps = {"弹跳": 1575}
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「弹跳秘籍+」", "".join(task.logs))

    def test_shop_still_buys_free_drink_from_week7(self):
        """第 7 周以后：免费的精力饮料照样拿（0 元不花零用钱）。"""
        task, texts = self._shop([("器材手册+", 150), ("精力饮料", "免费")],
                                 money=80, week=7)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料」", "".join(task.logs))

    def test_shop_missing_week_buys_normally(self):
        """顶栏 OCR 抖一下、周数读不到：按第 7 周以后处理，正常买（不整拍罢工）。"""
        task, texts = self._shop([("精力饮料", 30)], money=300)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料」", "".join(task.logs))

    def test_shop_stamina_drink_beats_attribute(self):
        """2026-11-11 用户口径：精力 T2，排在属性商品 T5 前面。"""
        task, texts = self._shop([("精力饮料+", 50), ("弹跳秘籍++", 130)],
                                 money=200)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料+」", "".join(task.logs))

    def test_shop_stamina_drink_preferred_when_affordable(self):
        """精力 T2：同屏有买得起的属性货时也先买饮料。"""
        task, texts = self._shop([("精力饮料+", 50), ("旧货", 45)],
                                 money=200, quality="紫")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料+」", "".join(task.logs))
        # 只剩饮料买得起（留 120 之后预算 40，旧货 45 买不起）
        task, texts = self._shop([("精力饮料+", 35), ("旧货", 45)],
                                 money=160, quality="紫")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料+」", "".join(task.logs))

    def test_shop_free_drink_still_first(self):
        """0 元免费的饮料不受垫底影响（免费商品优先分支在策略之前）。"""
        task, texts = self._shop([("器材手册+", 150), ("精力饮料", "免费")],
                                 money=80)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料」", "".join(task.logs))

    def test_shop_must_take_boss_gift(self):
        """2026-11-08 用户口径：「老板的馈赠」（0 元 +50 零用钱）必定优先拿。

        实抓 shop_20261108_2.jpg：价格 0、详情「零用钱+50」。即使店里有别的
        买得起的商品，也先拿它。
        """
        task, texts = self._shop([("老板的馈赠", 0), ("器材手册+", 150)],
                                 money=500)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「老板的馈赠」", "".join(task.logs))

    def test_shop_must_take_survives_price_misread(self):
        """OCR 把 0 元价格读错（读成 200）也照拿：按名字兜底、不看余额。"""
        task, texts = self._shop([("老板的馈赠", 200)], money=50)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「老板的馈赠」", "".join(task.logs))

    def test_shop_must_take_blocked_by_policy(self):
        """「商店购买策略 = 不买」仍是否决开关：必拿商品也不买。"""
        task, texts = self._shop([("老板的馈赠", 0)], money=500)
        task.config["商店购买策略"] = "不买"
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「老板的馈赠」", "".join(task.logs))

    def test_shop_must_take_lottery_before_rules(self):
        """2026-11-11 用户口径：「大乐透」（60 元换 20~200 零用钱）跟老板的馈赠一样必拿。

        第 6 周 + 同屏还有更贵的金卡，也先买大乐透（不受「第 7 周之前只买 0 元」
        和品质顺序限制）。
        """
        task, texts = self._shop([("大乐透", 60), ("器材手册+", 150)],
                                 money=500, week=6)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「大乐透」", "".join(task.logs))

    def test_shop_must_take_lottery_needs_money(self):
        """花钱档必拿商品买不起就不买（不盲点，免得撞看门狗把整店关掉）。"""
        task, texts = self._shop([("大乐透", 60)], money=50, week=6)
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「大乐透」", "".join(task.logs))
        # 余额读不到时同样不盲买
        task, texts = self._shop([("大乐透", 60)], money=None)
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「大乐透」", "".join(task.logs))

    def test_shop_must_take_free_before_lottery(self):
        """同屏既有 0 元纯赚又有多彩票：先拿不花钱的，不占用买彩票的钱。"""
        task, texts = self._shop([("老板的馈赠", 0), ("大乐透", 60)], money=500)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「老板的馈赠」", "".join(task.logs))
        self.assertNotIn("买「大乐透」", "".join(task.logs))

    def test_shop_must_take_lottery_blocked_by_policy(self):
        """「不买」策略对花钱档必拿商品同样有效。"""
        task, texts = self._shop([("大乐透", 60)], money=500)
        task.config["商店购买策略"] = "不买"
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「大乐透」", "".join(task.logs))

    def test_shop_negative_drinks_use_stamina_gate(self):
        """2026-11-24 用户口径：苦味/怪味归「有条件优先」，按精力缺口判。

        精力 <30 时买；满精力时立刻量溢出 → 不买。负面效果照旧（苦味 -10 属性）。
        """
        for name in ("苦味饮料+", "苦味饮料", "怪味饮料", "怪味饮料+", "怪味饮料++"):
            task, texts = self._shop([(name, 100)], money=500, stamina="5/130")
            self.assertTrue(task.handle_shop(texts))
            self.assertIn(f"买「{name}」", "".join(task.logs))
        for name in ("苦味饮料+", "苦味饮料", "怪味饮料", "怪味饮料+", "怪味饮料++"):
            task, texts = self._shop([(name, 100)], money=500, stamina="130/130")
            self.assertTrue(task.handle_shop(texts))
            self.assertNotIn(f"买「{name}」", "".join(task.logs))

    def test_shop_training_buff_only_training_style(self):
        """2026-12-17：神之庇佑永不买；同心护符仍训练流专属（最后一周过滤）。"""
        for name in ("神之庇佑", "神之庇佑+", "神之庇佑++"):
            task, texts = self._shop([(name, 70)], money=500, style="训练流")
            self.assertTrue(task.handle_shop(texts))
            self.assertNotIn(f"买「{name}」", "".join(task.logs))
        task, texts = self._shop([("同心护符", 100)], money=500, style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「同心护符」", "".join(task.logs))
        task, texts = self._shop([("同心护符", 100)], money=500, style="商店流")
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「同心护符」", "".join(task.logs))
        task, texts = self._shop([("同心护符", 100)], money=500,
                                 week=7, style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertNotIn("买「同心护符」", "".join(task.logs))

    def test_shop_attribute_drinks_are_buyable(self):
        """2026-12-17：属性/秘籍最后一天才买；牛奶仅训练流专属。"""
        for name in ("全能饮料+", "专属饮料+", "偶然饮料+"):
            task, texts = self._shop([(name, 60)], money=500, week=7, day="日")
            self.assertTrue(task.handle_shop(texts))
            self.assertIn(f"买「{name}」", "".join(task.logs))
        task, texts = self._shop([("特训牛奶+", 60)], money=500, style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「特训牛奶+」", "".join(task.logs))

    def test_shop_unknown_item_goes_last(self):
        """未登记商品（不在表里、不匹配前缀）排最后，不抢已知商品的位。"""
        task, texts = self._shop([("弹跳秘籍++", 130), ("神秘手册", 150)],
                                 money=500, week=7, day="日")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「弹跳秘籍++」", "".join(task.logs))
        self.assertIn("未登记商品", "".join(task.logs))
        # 只剩未登记商品时照买（属性类兜底，仅最后一天）
        task, texts = self._shop([("神秘手册", 60)], money=500,
                                 week=7, day="日")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「神秘手册」", "".join(task.logs))

    def test_shop_priority_order_new_rules(self):
        """2026-12-17：训练流按 精力→专属档 排序；其他流派只买精力；属性最后一天前不买。"""
        # 训练流：牛奶 > 属性（属性最后一天前不买）
        task, texts = self._shop([("特训牛奶+", 60), ("弹跳秘籍++", 130)],
                                 money=500, style="训练流")
        self.assertTrue(task.handle_shop(texts))
        log = "".join(task.logs)
        self.assertIn("买「特训牛奶+」", log)
        self.assertNotIn("买「弹跳秘籍++」", log)
        # 精力 > 牛奶（专属档）
        task, texts = self._shop([("精力饮料++", 70), ("特训牛奶+", 60)],
                                 money=500, style="训练流", stamina="40/130")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「精力饮料++」", "".join(task.logs))
        # 教科书 > 属性（最后一天前）
        task, texts = self._shop([("投射教科书", 100), ("弹跳秘籍++", 130)],
                                 money=500, style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「投射教科书」", "".join(task.logs))
        # 非训练流：精力恢复 > 精力增益；特训牛奶流派通用，单独出现也买
        for style in ("商店流", "扭蛋流", "小游戏流"):
            task, texts = self._shop([("特训牛奶+", 60), ("精力饮料++", 70)],
                                     money=500, style=style, stamina="40/130")
            self.assertTrue(task.handle_shop(texts))
            log = "".join(task.logs)
            self.assertIn("买「精力饮料++」", log)
            self.assertNotIn("买「特训牛奶+」", log)
            task, texts = self._shop([("特训牛奶+", 60)], money=500, style=style)
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("买「特训牛奶+」", "".join(task.logs))

    def test_shop_yogurt_beats_attribute(self):
        """2026-11-11 用户口径：酸奶（精力 T2）排在属性商品（T5）前面。"""
        task, texts = self._shop([("酸奶", 60), ("弹跳秘籍", 60)], money=500)
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「酸奶」", "".join(task.logs))

    def test_shop_stamina_gate_blocks_overflow(self):
        """2026-12-17：精力门槛照旧：100+70 > 130 溢出拒买，其余可买项照买。"""
        task, texts = self._shop([("精力饮料++", 50), ("投射教科书", 100)],
                                 money=300, stamina="100/130", style="训练流")
        self.assertTrue(task.handle_shop(texts))
        log = "".join(task.logs)
        self.assertIn("买「投射教科书」", log)
        self.assertNotIn("买「精力饮料++」", log)
        # 只剩饮料且溢出 → 关店，日志带拒因
        task, texts = self._shop([("精力饮料++", 50)], money=300,
                                 stamina="100/130", style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("恢复精力商品不满足门槛", "".join(task.logs))
        self.assertIn("溢出", "".join(task.logs))

    def test_shop_stamina_gate_full_and_daily(self):
        """2026-11-08 用户口径②③：全部恢复缺口 >100、持续型精力 < 一半才买。"""
        from src.tasks.training.constants import SHOP_ITEMS, SHOP_STAMINA_ITEMS
        SHOP_STAMINA_ITEMS["测试回满"] = ("full", None)
        SHOP_ITEMS["测试回满"] = ("stamina", 50, None)
        SHOP_STAMINA_ITEMS["测试持续"] = ("daily", None)
        SHOP_ITEMS["测试持续"] = ("stamina", 50, None)
        try:
            task, texts = self._shop([("测试回满", 50)], money=200, stamina="40/130")
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("缺口 90 ≤ 100", "".join(task.logs))
            task, texts = self._shop([("测试回满", 50)], money=200, stamina="25/130")
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("买「测试回满」", "".join(task.logs))
            task, texts = self._shop([("测试持续", 50)], money=200, stamina="70/130")
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("≥ 一半", "".join(task.logs))
            task, texts = self._shop([("测试持续", 50)], money=200, stamina="60/130")
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("买「测试持续」", "".join(task.logs))
        finally:
            del SHOP_STAMINA_ITEMS["测试回满"]
            del SHOP_ITEMS["测试回满"]
            del SHOP_STAMINA_ITEMS["测试持续"]
            del SHOP_ITEMS["测试持续"]

    def test_shop_stamina_unregistered_amount_uses_gap_margin(self):
        """2027-01-01 用户口径：恢复量未登记不按估值拦溢出，60 缺口就是余量。

        满精力（缺口 0）仍被缺口门槛拒；缺口 >60（59/130 → 缺口 71）照常买。
        """
        from src.tasks.training.constants import SHOP_STAMINA_ITEMS
        SHOP_STAMINA_ITEMS["测试精力饮料"] = ("immediate", None)
        try:
            task, texts = self._shop([("测试精力饮料", 50)], money=200, stamina="130/130")
            self.assertTrue(task.handle_shop(texts))
            self.assertNotIn("买「测试精力饮料」", "".join(task.logs))
            # 2026-12-24：缺口>60 才买（59/130 满足）
            task, texts = self._shop([("测试精力饮料", 50)], money=200, stamina="59/130")
            self.assertTrue(task.handle_shop(texts))
            self.assertIn("买「测试精力饮料」", "".join(task.logs))
        finally:
            del SHOP_STAMINA_ITEMS["测试精力饮料"]

    def test_shop_buys_affordable_purple_without_gate(self):
        """2026-10-29 实跑回归：钱够就买，没有 300 那种余额门槛。

        2026-11-15 起只多一条「留 120 给扭蛋」的储备线，所以给 300 测「没有别的门槛」；
        储备线本身见 `test_shop_decision.test_keeps_120_for_gacha_before_last_day`。
        """
        task, texts = self._shop([("弹跳教科书", 100)], money=300, quality="紫",
                                 style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("买「弹跳教科书」", "".join(task.logs))

    def test_shop_closes_when_nothing_affordable(self):
        """买不起任何东西才关店（不是「余额低于门槛」）。"""
        task, texts = self._shop([("投射教科书+", 150)], money=80,
                                 style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertIn("没有买得起的商品了", "".join(task.logs))

    def test_shop_unknown_money_buys_nothing_paid(self):
        """零用钱读不到时不盲买（旧游戏厅死循环就是这么来的）。"""
        task, texts = self._shop([("投射教科书", 100)], money=None,
                                 style="训练流")
        self.assertTrue(task.handle_shop(texts))
        self.assertFalse(any("投射教科书" in str(a) for a in task.actions))

    def test_arcade_buys_twice_when_money_changes(self):
        """羽漱川湊能买两次：钱变了就不算「没成交」，不设次数上限。"""
        task, texts = self._arcade(money=300)
        self.assertTrue(task.handle_arcade(texts))
        self.assertIn("买了", task.logs[-1])
        task.read_money = lambda texts=None: 200          # 第一件已扣钱
        self.assertTrue(task.handle_arcade(texts))
        self.assertIn("买了", task.logs[-1])

    def test_arcade_stops_after_three_stalled_clicks(self):
        """零用钱没变 + 同一张卡还在 → 第 3 次判定「点不动」，退出而不是继续买。"""
        task, texts = self._arcade(money=300)
        self.assertTrue(task.handle_arcade(texts))
        self.assertTrue(task.handle_arcade(texts))
        self.assertTrue(task.handle_arcade(texts))
        self.assertIn("没成交", "".join(task.logs))
        self.assertEqual(task.actions[-1][0], "click")     # exit_page 的右上角返回

    def test_arcade_unknown_money_buys_nothing(self):
        task, texts = self._arcade(money=None, price="100")
        self.assertTrue(task.handle_arcade(texts))
        self.assertNotIn("买了", "".join(task.logs))
        self.assertIn("零用钱读不到", "".join(task.logs))

    def test_arcade_free_card_bought_without_money(self):
        task, texts = self._arcade(money=None, price="0")
        self.assertTrue(task.handle_arcade(texts))
        self.assertIn("买了", task.logs[-1])


class OutingOnTrainingDay(unittest.TestCase):
    """野上泷：周五的训练日主界面也会出现「出行」入口（用户 2026-10-29）。"""

    # 同一张户外地图（1549x871 实测版式，见 logs/events/*_handle_weekend.jpg）
    MAP = [box(814, 461, "游戏厅", 148, 57), box(1538, 606, "公园", 102, 51),
           box(258, 748, "餐厅", 104, 60), box(1010, 897, "步行街", 148, 58)]

    def _texts(self):
        return [
            box(37, 18, "第3周", 120, 33),
            box(163, 18, "星期五", 130, 35),
            box(310, 16, "130/130", 185, 38),
            box(850, 21, "80", 55, 30),
            box(1320, 548, "休息", 105, 59),
            box(1299, 708, "训练", 156, 83),
            box(1378, 748, "出行", 110, 40),
        ]

    def _map(self):
        return list(self.MAP) + [box(37, 18, "第3周", 120, 33),
                                 box(163, 18, "星期五", 130, 35)]

    def test_goes_out_before_training_once(self):
        """周五先外出：点「出行」→ **真的看到地图**才算「今天出过行」。

        2026-11-03 用户：「星期5没进出行地图」。实跑日志（logs/clicks.jsonl）：
            14:48:50 left_click 出行 (1373,465)   ← 点了，页面没翻
            14:48:51 left_click 训练 (1377,750)   ← 下一拍直接去训练
        旧写法点完就记 `outing_done`，于是 `handle_go_out` 对周五（非周末）
        整天都直接返回 —— 那天的额外周末白丢。现在只在进地图那一拍记账。
        """
        task = FakeTask(self._texts())
        task.ensure_speed = lambda texts: False
        task._hub_ticks = task.HUB_SETTLE_TICKS        # 整页已淡入
        self.assertTrue(task.handle_training_day(task._texts))
        self.assertEqual(task.actions[-1][1], "出行")
        # 点完**不算**用过：还没进地图（否则点空一次就锁死这一天）
        self.assertFalse(task.weekend_state().outing_done)
        # 进了地图（handle_weekend 认到地图）→ 才记账
        self.assertTrue(task.handle_weekend(self._map()))
        self.assertTrue(task.weekend_state().outing_done)

    def test_first_tick_does_not_click_go_out(self):
        """整页刚出现的第一拍不点「出行」（躲淡入，与训练/休息的决策拍同理）。"""
        task = FakeTask(self._texts())
        task.ensure_speed = lambda texts: False
        self.assertTrue(task.handle_training_day(task._texts))   # hub_seen = 0
        self.assertEqual(task.actions, [])
        # 第二拍按钮已经画稳 → 正常外出
        self.assertTrue(task.handle_training_day(task._texts))
        self.assertEqual(task.actions[-1][1], "出行")

    def _extra_weekend_texts(self, banner=True, outing=False):
        texts = [t for t in self._texts() if t.name != "出行"]
        if banner:
            texts.append(box(1150, 430, "额外周末！", 220, 50))
        if outing:
            texts.append(box(1378, 748, "出行", 110, 40))
        return texts

    def test_extra_weekend_banner_restarts_button_wait(self):
        """两段等待（2026-12-07 用户口径）：浮层晚出，也不能吃掉按钮的等待拍。

        实跑 `logs/1207-110510_和歌初咲`（第3周星期五）：浮层第 2 拍才画出来，
        旧写法从页面第一拍数 2 拍，浮层出现时只剩 1 拍，第 3 拍还没读到「出行」
        就点了训练，当天额外出行白丢。现在从浮层出现那一拍重新数。
        """
        task = FakeTask(self._extra_weekend_texts())
        task.ensure_speed = lambda texts: False
        # 第 1 拍：整页还在淡入，浮层和按钮都没出来
        self.assertTrue(task.handle_training_day(self._extra_weekend_texts(banner=False)))
        # 浮层出来了、按钮还没有 → 从这一拍重新数，继续等，不点训练
        for _ in range(task.EVENT_ACTION_WAIT_TICKS + 1):
            self.assertTrue(task.handle_training_day(self._extra_weekend_texts()))
        self.assertEqual(task.actions, [])
        # 按钮终于画出来 → 先外出
        self.assertTrue(task.handle_training_day(self._extra_weekend_texts(outing=True)))
        self.assertEqual(task.actions[-1][1], "出行")

    def test_extra_weekend_wait_has_cap(self):
        """浮层一直在、按钮始终没出来 → 等满两段就按训练/休息走，不能卡死在主界面。"""
        task = FakeTask(self._extra_weekend_texts())
        task.ensure_speed = lambda texts: False
        # 浮层从第一拍就在：等「事件那拍 + 第二段 2 拍」共 3 拍
        for _ in range(task.EVENT_ACTION_WAIT_TICKS + 1):
            self.assertTrue(task.handle_training_day(self._extra_weekend_texts()))
        self.assertEqual(task.actions, [])
        self.assertTrue(task.handle_training_day(self._extra_weekend_texts()))
        self.assertIn("进入训练科目", task.logs[-1])

    # ---------- 百目鬼「周六加训」：训练在**上一格**，下一格是「出行」 ----------

    def _saturday_texts(self, stamina):
        # 实拍版式（1548x871 实测，换算到 FakeTask 的 1920x1080）：
        #   训练框 (1332,548,119,64) → 中心 ≈ (0.90w, 0.67h)，落在 `extra_train`
        #   出行框 (1296,702,162,93) → 中心 ≈ (0.89w, 0.86h)，落在 `main_action`
        # 上一格平时是「休息」，那天换成「训练」；按钮带不带彩框不影响识别
        # （彩框只说明里面有彩框科目，用户 2026-11-15 口径）。
        return [
            box(37, 18, "第1周", 120, 33),
            box(163, 18, "星期六", 130, 35),
            box(310, 16, stamina, 185, 38),
            box(850, 21, "80", 55, 30),
            box(980, 300, "周六加训！", 200, 44),
            # 第二格：中心 (0.917, 0.685)，文字框 0.104×0.074（门槛 0.065）
            box(1660, 700, "训练", 200, 80),
            # 主按钮格：中心 (0.888, 0.875)，文字框 0.104×0.083（门槛 0.08）
            box(1605, 900, "出行", 200, 90),
        ]

    def _saturday_task(self, stamina):
        texts = self._saturday_texts(stamina)
        task = FakeTask(texts)
        task._style = "训练流"
        task.ensure_speed = lambda t: False
        task._hub_ticks = task.HUB_SETTLE_TICKS
        task._lounge_snapshot_done = True     # 跳过休息室快照（这里不需要）
        return task, texts

    def _sunday_texts(self, stamina):
        return [
            box(37, 18, "第1周", 120, 33),
            box(163, 18, "星期日", 130, 35),
            box(310, 16, stamina, 185, 38),
            box(850, 21, "80", 55, 30),
            box(980, 300, "周日加训！", 200, 44),
            box(1660, 700, "训练", 200, 80),
            box(1605, 900, "出行", 200, 90),
        ]

    def test_saturday_extra_training_always_trains(self):
        """精力够不够都先训练（用户 2026-11-15 口径：「有就进」）。

        训练按钮在**上一格**（实拍 1332,548），点它自己那个框；
        `day_train` 的固定坐标是下一格，那天会点成「出行」。
        真进不去会在下一拍退出来改「出行」
        （见 `test_saturday_extra_training_falls_back_to_outing`）。

        注意：加训横幅出现后要先等按钮画出来（`EVENT_ACTION_WAIT_TICKS` 拍），
        所以第一拍不点，跑到决策拍才点「训练」。
        """
        for stamina in ("80/130", "30/130"):
            task, texts = self._saturday_task(stamina)
            for _ in range(task.EVENT_ACTION_WAIT_TICKS + 2):
                self.assertTrue(task.handle_training_day(texts))
                if task.actions:
                    break
            action = task.actions[-1]
            self.assertEqual(action[1], "训练", stamina)
            self.assertLess(action[3], task.height * 0.78,
                            "点到下一格去了（那里是「出行」）：%s" % (action,))

    def test_saturday_extra_training_falls_back_to_outing(self):
        """连点「训练」都没进科目页 → 退出来改「出行」（不再死盯这一页）。"""
        task, texts = self._saturday_task("5/130")
        # 先把等待段走完，再连点「训练」；每一拍都当成「同一页还在」：点了不翻
        for _ in range(task.EVENT_ACTION_WAIT_TICKS + 2):
            task.handle_training_day(texts)
        for _ in range(task.EXTRA_TRAIN_TRIES):
            self.assertTrue(task.handle_training_day(texts))
        self.assertTrue(task.handle_training_day(texts))
        action = task.actions[-1]
        self.assertEqual(action[1], "出行")
        self.assertGreater(action[3], task.height * 0.78)   # 下一格那个「出行」
        self.assertTrue(any("都没进科目页" in m for m in task.logs), task.logs)
        self.assertTrue(task.day_state().rest_outing)

    def test_sunday_extra_training_trains_for_training_style(self):
        """二星灵活加训：周日出现「周日加训」加训页，训练流照样进训练。"""
        texts = self._sunday_texts("80/130")
        task = FakeTask(texts)
        task._style = "训练流"
        task.ensure_speed = lambda t: False
        task._hub_ticks = task.HUB_SETTLE_TICKS
        task._lounge_snapshot_done = True
        for _ in range(task.EVENT_ACTION_WAIT_TICKS + 2):
            self.assertTrue(task.handle_training_day(texts))
            if task.actions:
                break
        self.assertEqual(task.actions[-1][1], "训练")
        self.assertLess(task.actions[-1][3], task.height * 0.78)

    def test_non_training_style_add_training_page_goes_out(self):
        """非训练流遇到加训页：不训练，按流派策略点出行（且不算休息型出行）。"""
        for style in ("扭蛋流", "小游戏流", "商店流"):
            task, texts = self._saturday_task("80/130")
            task._style = style
            for _ in range(task.EVENT_ACTION_WAIT_TICKS + 2):
                self.assertTrue(task.handle_training_day(texts))
                if task.actions:
                    break
            self.assertEqual(task.actions[-1][1], "出行", style)
            self.assertFalse(task.day_state().rest_outing, style)
            self.assertTrue(any("非训练流" in m for m in task.logs), task.logs)

    def test_saturday_banner_up_waits_for_button(self):
        """加训横幅已出、按钮还没画出来的那几拍：**不点**，等按钮画出来。

        2026-12-30 实跑（logs/1230-013016_闪堂电 01:36:38~01:36:41）：
        雪原越冬的「周六加训！」横幅**先出**、入口按钮**后画**。
        旧代码的等待段只带「有休息按钮」的页（加训页没有休息）→ 横幅刚出、
        按钮还没画时就点了「训练」→ 点空 → 连点 2 次不翻页 →
        `EXTRA_TRAIN_TRIES` 兜底改点「出行」→ 这一天白练。

        现在等待条件带 `event_banner`（横幅出现 = 按钮即将画出来）。
        注意判据不能用「上一格有训练」：按钮没画出来时那个条件为假，
        等于永远等不到。
        """
        # 横幅在了，但两个按钮都还没画出来（实拍那一帧就是 18 个框的半渲染画面）
        banner_only = [
            box(37, 18, "第1周", 120, 33),
            box(163, 18, "星期六", 130, 35),
            box(310, 16, "80/130", 185, 38),
            box(980, 300, "周六加训！", 200, 44),
        ]
        task = FakeTask(banner_only)
        task.ensure_speed = lambda t: False
        task._hub_ticks = task.HUB_SETTLE_TICKS
        task._lounge_snapshot_done = True
        # 按钮还没画出来的那几拍：一拍都不点
        for _ in range(task.EVENT_ACTION_WAIT_TICKS + 1):
            self.assertTrue(task.handle_training_day(banner_only))
            self.assertEqual(task.actions, [],
                             "横幅刚出、按钮没画出时不该点任何东西")
            task.actions.clear()
        self.assertTrue(any("等" in m for m in task.logs), task.logs)

        # 按钮画出来了 → 正常点「训练」（上一格）
        ready = banner_only + [
            box(1660, 700, "训练", 200, 80),
            box(1605, 900, "出行", 200, 90),
        ]
        self.assertTrue(task.handle_training_day(ready))
        self.assertEqual(task.actions[-1][1], "训练")
        self.assertLess(task.actions[-1][3], task.height * 0.78)

    def test_saturday_extra_training_keeps_forced_rest(self):
        """「有就进」只跳过精力阈值：失败率超限的强制休息照旧。"""
        task, texts = self._saturday_task("80/130")
        task._force_rest = True
        task._force_reason = "失败率 90% 超过上限 50%"
        # 加训横幅出现后要先等按钮画出来，等到决策拍才处理「强制休息」。
        for _ in range(task.EVENT_ACTION_WAIT_TICKS + 2):
            self.assertTrue(task.handle_training_day(texts))
            if task.actions:
                break
        self.assertEqual(task.actions[-1][1], "出行")
        self.assertTrue(task.day_state().rest_outing)

    def test_saturday_extra_training_page_is_not_go_out(self):
        """分类器：上一格有「训练」时这是训练日，不是周末首页。

        2026-11-15 实跑（logs/1115-155619_百目鬼剑 16:01:20）只查 main_action，
        整页判成 `go_out` → 路由先跑 handle_go_out → 直接点「出行」，
        周六的加训一次都没做。
        """
        from src.tasks.training.pages import classify_page
        task, texts = self._saturday_task("80/130")
        page, candidates = classify_page(task, texts)
        self.assertEqual(page, "training_hub")
        self.assertNotIn("go_out", candidates)

    def test_saturday_extra_training_page_is_training_hub_signature(self):
        """页面签名也要认出周六加训页，否则 handle_event_choice 会把它当二选一。

        2026-12-10 实跑（logs/1210-153244_接手）：签名只认 main_action，漏了
        上一格的「训练」；event_choice 走黄色按钮分支，把训练当竖排第一个连点，
        科目页失败率超限退出来后永远到不了「出行」。
        """
        from src.tasks.training import page_handlers, page_signatures
        task, texts = self._saturday_task("36/130")
        self.assertIn("training_hub",
                      page_signatures.matched_signatures(task, texts))
        self.assertTrue(page_signatures.page_is_other(task, texts, "event_choice"))
        # 路由表直接交给训练日 handler（漏登记时会退回全量遍历，被 event_choice 抢走）
        self.assertEqual(page_handlers.handlers_for("training_hub"),
                         ("handle_training_day",))

    def test_go_out_click_is_retried_then_given_up(self):
        """点了「出行」页面没翻 → 下一拍重试；点够上限才放弃（放弃时记账+告警）。"""
        task = FakeTask(self._texts())
        task.ensure_speed = lambda texts: False
        for _ in range(task.OUTING_CLICK_LIMIT + 3):
            task.handle_training_day(task._texts)
        clicks = [a for a in task.actions if a[0] == "click_box" and a[1] == "出行"]
        self.assertEqual(len(clicks), task.OUTING_CLICK_LIMIT)
        # 放弃之后不能死盯这一页：记账（这一天按「出过行」处理）+ 告警 + 回去训练/休息
        self.assertTrue(task.weekend_state().outing_done)
        self.assertTrue(any("今天不再试" in m for m in task.logs), task.logs)

    def test_outing_used_home_page_does_not_click_again(self):
        """出过行以后停回「有出行」的首页：直接返回，不点第二次（防打转）。"""
        task = FakeTask(self._texts())
        task.weekend_state()                            # 先固定 date
        task.mark_outing_used()
        self.assertTrue(task.handle_go_out(task._texts))
        self.assertFalse([a for a in task.actions
                          if a[0] == "click_box" and a[1] == "出行"])
        self.assertEqual(task.actions[-1][0], "click")   # exit_page 的返回箭头

    def _dialog_texts(self):
        """同一帧里只有对话框台词、右侧按钮还没出来（2026-10-31 实跑那一拍）。"""
        return ([t for t in self._texts() if t.name != "出行"]
                + [box(945, 168, "今天可以出行哦！要不", 330, 40)])

    def test_dialogue_line_is_not_the_button(self):
        """台词里有「出行」不算入口，**也不点它**，更不烧掉当天唯一的外出机会。

        2026-10-31 实跑日志：`left_click 今天可以出行哦！要不 (950, 182)` ——
        旧版 click_text("出行") 是包含匹配，把台词当按钮点了，而 outing_done
        已经置 True，下一拍就掉进 else 点「训练」。用户：「为什么没有点出行，
        反而默认进了训练」。

        2026-11-02 用户再反馈：按钮淡入前，每局都会在队长的对话框里空点一下。
        所以这一步改成**只等不点**，下一拍按钮自己出来。
        """
        texts = self._dialog_texts()
        task = FakeTask(texts)
        task.ensure_speed = lambda texts: False
        self.assertTrue(task.handle_training_day(texts))
        self.assertEqual(task.actions, [])          # 台词不是按钮，一个都不点
        self.assertFalse(task.weekend_state().outing_done)
        # 下一拍按钮出来了 → 正常外出
        self.assertTrue(task.handle_training_day(self._texts()))
        self.assertEqual(task.actions[-1][1], "出行")

    def test_dialogue_clicked_only_if_button_never_shows(self):
        """等了两拍还没有按钮 → 才退回「点台词推进」（老行为，不能卡死）。"""
        texts = self._dialog_texts()
        task = FakeTask(texts)
        task.ensure_speed = lambda texts: False
        for _ in range(task.GO_OUT_WAIT_TICKS + 1):
            self.assertTrue(task.handle_training_day(texts))
        self.assertEqual(task.actions[-1][1], "今天可以出行哦！要不")
        self.assertFalse(task.weekend_state().outing_done)

    def test_split_button_still_found(self):
        """OCR 把按钮拆成「出」「行」两个单字框时也要认出来（商店 商/店 同款坑）。"""
        texts = ([t for t in self._texts() if t.name != "出行"]
                 + [box(1380, 750, "出", 52, 40), box(1440, 750, "行", 52, 40)])
        task = FakeTask(texts)
        task.ensure_speed = lambda texts: False
        task._hub_ticks = task.HUB_SETTLE_TICKS      # 头一拍不点（躲淡入），先跳过
        self.assertTrue(task.handle_training_day(texts))
        self.assertEqual(task.actions[-1][1], "出行")

    def test_short_button_with_glyph_still_found(self):
        """按钮上带箭头（OCR 读成「出行▶」）也算按钮；长台词仍然不算。"""
        texts = ([t for t in self._texts() if t.name != "出行"]
                 + [box(1378, 748, "出行▶", 110, 40)])
        task = FakeTask(texts)
        self.assertEqual(task.find_go_out_button(texts).name, "出行▶")
        # 同一帧再加一句台词，长度差就是判据：台词永远不是按钮
        long_line = box(945, 168, "今天可以出行哦！要不", 330, 40)
        self.assertIsNone(task.find_go_out_button([long_line]))


class GachaMateBadge(unittest.TestCase):
    """金卡的橙黄卡头不能当成队友角标（2026-10-31 20:35 实跑）。

    用户现场：三张金卡只有右边那张有队友角标，日志却是
    `随机加成(金+队友/100币/320)、意识升级包++(金+队友/100币/321)、运控升级包++(金+队友/100币/321)`
    —— 每张金卡都被加了 20 分队友分，最后按顺序选了中间那张。

    2026-11-07 重写夹具（用户：「识别区域有问题」——复现证实旧判据在徽章
    完全可见的帧上也返回 False，1408 帧回归见 `tools/check_mate_badge.py`）：
    - 徽章胶囊色值按**实测**重定：BGR≈(137,91,74)（b-r≈63、S≈117），
      旧夹具的 (82,60,55) 是 10-30 的估算值（b-r=27），新判据按实测色定阈值；
    - 旧版橙色「!」气泡兜底分支**已删除**——它就是 10-31 金卡全误报的根源，
      且 1408 帧回归证明当前版本徽章一律是深蓝胶囊，橙色分支从未正确命中过。
    """

    W, H = 1549, 871

    def _frame(self):
        return np.zeros((self.H, self.W, 3), dtype=np.uint8)

    def _gold_card(self, frame, cx):
        x1, x2 = int(self.W * (cx - 0.17)), int(self.W * (cx + 0.17))
        frame[int(self.H * 0.30):int(self.H * 0.78), x1:x2] = (35, 160, 245)

    def _gold_ornament(self, frame, cx):
        """卡头装饰圆/高光：橙黄一块，形状和大小都像角标，落在 ROI 内。"""
        x = int(self.W * (cx - 0.09))
        frame[int(self.H * 0.305):int(self.H * 0.362), x:x + int(self.W * 0.055)] = (40, 170, 250)

    def _navy_chip(self, frame, cx):
        """当前版本的队友角标：深蓝胶囊 + 头像（色值 2026-11-07 实测帧采样）。"""
        x = int(self.W * (cx - 0.10))
        frame[int(self.H * 0.265):int(self.H * 0.325), x:x + int(self.W * 0.060)] = (137, 91, 74)

    def _old_orange_bubble(self, frame, cx):
        """旧版橙色「!」气泡：浮在卡片上沿之上（y < 0.30h）。"""
        x = int(self.W * (cx - 0.09))
        frame[int(self.H * 0.235):int(self.H * 0.275), x:x + int(self.W * 0.045)] = (40, 170, 250)

    def test_gold_card_head_is_not_mate(self):
        frame = self._frame()
        self._gold_card(frame, 0.50)
        self._gold_ornament(frame, 0.50)
        self.assertFalse(DryRunTask(frame, []).has_mate_badge(0.50))

    def test_navy_chip_is_mate(self):
        frame = self._frame()
        self._gold_card(frame, 0.74)
        self._gold_ornament(frame, 0.74)
        self._navy_chip(frame, 0.74)
        self.assertTrue(DryRunTask(frame, []).has_mate_badge(0.74))

    def test_old_orange_bubble_no_longer_counts(self):
        """橙色气泡兜底已删（10-31 金卡全误报的根源）：单独一块橙色不再是队友。"""
        frame = self._frame()
        self._old_orange_bubble(frame, 0.26)
        self.assertFalse(DryRunTask(frame, []).has_mate_badge(0.26))


class ArcadeAnimationWait(unittest.TestCase):
    """游戏厅小游戏会自己打完，期间只能等（用户 2026-10-29 口径）。"""

    def _task(self):
        task = FakeTask([])
        task._arcade_wait_since = time.time()
        return task

    def test_blank_animation_keeps_waiting(self):
        """只剩顶栏文字（角色站球场上）→ 继续等，不能点也不能算卡死。"""
        texts = [box(37, 18, "第3周", 89, 35), box(161, 18, "星期六", 89, 35),
                 box(305, 13, "38/130", 169, 45), box(862, 22, "20", 34, 24)]
        self.assertTrue(self._task().arcade_still_playing(texts))

    def test_known_page_ends_the_wait(self):
        texts = [box(37, 18, "第3周", 89, 35),
                 box(1320, 548, "休息", 105, 59),
                 box(1299, 708, "训练", 156, 83)]
        self.assertFalse(self._task().arcade_still_playing(texts))

    def test_no_flag_is_not_waiting(self):
        texts = [box(37, 18, "第3周", 89, 35)]
        self.assertFalse(FakeTask([]).arcade_still_playing(texts))


class ArcadeTeammatePriority(unittest.TestCase):
    """游戏厅选卡：有队友的优先（用户 2026-10-29）。

    旧逻辑只按「奖励上限」排序，中间那张带队友的金卡会被上限更高的无队友卡压掉。
    """

    def _texts(self, cards):
        """cards = [(属性, 下限, 上限, 价格)]，三列并排（列中心 0.19/0.50/0.81）。"""
        texts = [box(600, 60, "请选择一个小游戏", 400, 40)]
        for i, (attr, lo, hi, price) in enumerate(cards):
            cx = int(1920 * (0.19 + 0.31 * i))
            texts.append(box(cx - 40, 120, "自动", 64, 30))
            texts.append(box(cx - 35, 180, attr, 70, 42))
            texts.append(box(cx - 80, 300, f"{attr}{lo}~{hi}", 160, 40))
            texts.append(box(cx - 20, 420, str(price), 60, 40))
        texts.append(box(860, 950, "确定", 200, 60))
        return texts

    def _task(self, teammate_col):
        task = FakeTask([])
        task.card_quality_at = lambda cx, y1, y2: ("金", 40, 200)
        task.read_money = lambda texts=None: 300
        def icons(x_from=0.78, x_to=1.0):
            if teammate_col is None:
                return []
            cx = int(1920 * (0.19 + 0.31 * teammate_col))
            return [(cx, 200), (cx + 20, 200)]
        task.find_teammate_icons = icons
        return task

    def test_prefers_card_with_teammate(self):
        texts = self._texts([("弹跳", 20, 70, 64), ("运控", 20, 60, 64),
                             ("投射", 30, 100, 80)])
        task = self._task(teammate_col=1)          # 中间那张有队友
        self.assertTrue(task.handle_arcade(texts))
        self.assertIn("买了「运控」", "".join(task.logs))

    def test_without_teammate_falls_back_to_reward(self):
        texts = self._texts([("弹跳", 20, 70, 64), ("运控", 20, 60, 64),
                             ("投射", 30, 100, 80)])
        task = self._task(teammate_col=None)
        self.assertTrue(task.handle_arcade(texts))
        self.assertIn("买了「投射」", "".join(task.logs))


class WeekendHomeDialogNotChoice(unittest.TestCase):
    """2026-11-02 实跑（第3周 星期六 校门口）：队长气泡被当成「整句选项」。

    真帧 OCR（1549x871，日志 01:25:22）：
        和名雪同学约好了在游戏厅见 / 面，快迟到了一    ← 同一个气泡的两行
        北空之丘女子高校                                ← 学校名
        今天餐厅缺人，快去看看吧！                      ← 另一条提示
        出行                                            ← 主界面按钮
    气泡是**居中**文本，左边缘和宽度都不齐 → 骗过「非段落式整句」判据，
    于是 `left_click 面，快迟到了一 (1014, 245)`，在对话里空点一下。
    """

    def _texts(self):
        return [box(804, 236, "和名雪同学约好了在游戏厅见", 296, 27),
                box(949, 231, "面，快迟到了一", 130, 28),
                box(847, 254, "北空之丘女子高校", 138, 24),
                box(850, 300, "今天餐厅缺人，快去看看吧！", 300, 30),
                box(1379, 749, "出行", 138, 83)]

    def test_dialog_bubble_is_not_options(self):
        task = FakeTask(self._texts())
        self.assertEqual(task.options_not_paragraph(task._texts), [])

    def test_no_click_in_the_bubble(self):
        task = FakeTask(self._texts())
        self.assertFalse(task.handle_event_choice(task._texts))
        self.assertEqual(task.actions, [])


class VacationCampEvent(unittest.TestCase):
    """合宿事件页（2026-11-20 实跑）：底部两张黄卡片，归通用事件处理。"""

    def page(self):
        return [box(37, 16, "第1周", 87, 35),
                box(161, 16, "星期", 66, 37),
                box(82, 207, "合宿区长", 95, 27),
                box(416, 384, "合宿训练恰逢其他队伍也在合宿期间，交叉训练", 703, 37),
                box(422, 437, "卓有成效，理事长决定延长合宿一周！", 546, 32),
                box(374, 711, "抓紧时间好好练习", 332, 42),
                box(864, 708, "观光计划加倍！", 273, 48),
                box(471, 769, "精力+10", 134, 33),
                box(938, 769, "获得意识", 142, 33)]

    def task(self):
        """带两张黄色卡片画面的 FakeTask（`_yellow_buttons` 读像素）。

        2026-12-30：卡片矩形按**实拍几何**画（两张等宽、宽 0.271w、
        中心 cx 0.347 / 0.651、cy 0.870）—— 几何闸只认这个位置。
        旧画法两张卡不等宽（0.215 vs 0.177），是测试自己画歪了。
        """
        from tools.check_handlers import _FakeMethod
        texts = self.page()
        img = np.zeros((871, 1548, 3), dtype=np.uint8)
        # 左卡 (327,694) 419x128；右卡 (800,694) 419x128（1548x871 下 cx≈0.347/0.652）
        cv2.rectangle(img, (327, 694), (746, 822), (0, 200, 240), -1)
        cv2.rectangle(img, (800, 694), (1219, 822), (0, 200, 240), -1)
        task = FakeTask(texts)
        task._executor.frame = img
        task._executor.method = _FakeMethod(img.shape[1], img.shape[0])
        return task

    def test_vacation_delegates_event_page(self):
        """度假 handler 认到底部成行黄框 → 放行，不再点中间旁白。"""
        task = self.task()
        self.assertFalse(task.handle_vacation(task._texts))
        self.assertEqual(task.actions, [])

    def test_event_choice_picks_attribute_card(self):
        """2026-12-30 用户口径：精力缺口够大就选精力，不再「排除纯回精力」。

        旧规则（排除纯回精力 → 按属性期望）会选「观光计划加倍！」；
        新规则（技能 > 精力 > 属性，精力缺口 > 门槛才选）在这帧
        （缺口 20 > 门槛 10）选「抓紧时间好好练习」（精力+10）。
        """
        task = self.task()
        self.assertTrue(task.handle_event_choice(task._texts))
        self.assertEqual(task.actions[-1][1], "抓紧时间好好练习")

    def test_event_choice_skips_stamina_when_gap_small(self):
        """缺口不够 → 顺延到属性那张（主人口径的「否则顺延」）。

        这页顶栏没有精力数据（缺口读不到），所以「顺延」要靠**能读到缺口**的
        场景验证 —— 用 `choices.pick_card` 直接测（见 tests/test_choices.py
        的 test_stamina_skipped_when_gap_small）。
        """
        task = self.task()
        task.config = dict(task.config)
        task.config["选项卡精力门槛"] = 999
        self.assertTrue(task.handle_event_choice(task._texts))
        # 缺口读不到 → 不猜、但也不放弃精力这一档 → 选精力那张
        self.assertEqual(task.actions[-1][1], "抓紧时间好好练习")


class TalentStockEvent(unittest.TestCase):
    """2026-10-29 闪堂电天赋「股神!」事件：选项是整句，右上是灰的「跳过」。

    真帧 docs/shots/2026-10-29-event-sim-software.png（1549x871）：
        含只是模拟软件而已，让她们试试 (371,299,714,97)
        不许她们乱来                 (647,440,253,44)
    旧判据认为「选项=短名词、不带句读」，这两条全被筛掉 → dialog_continue
    反复点灰「跳过」，卡在原地（用户当场看到）。
    """

    def _texts(self):
        return [box(371, 299, "含只是模拟软件而已，让她们试试", 714, 97),
                box(647, 440, "不许她们乱来", 253, 44),
                box(1347, 96, "跳过", 110, 40)]

    def test_options_are_recognised(self):
        task = FakeTask(self._texts())
        names = [b.name for b in task.options_not_paragraph(task._texts)]
        self.assertEqual(names, ["含只是模拟软件而已，让她们试试", "不许她们乱来"])

    def test_clicks_the_first_option(self):
        task = FakeTask(self._texts())
        self.assertTrue(task.handle_event_choice(task._texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertIn("只是模拟软件", task.actions[-1][1])

    def test_dialog_continue_yields_to_choice(self):
        """有整句选项时不能再点「跳过」（点了没反应，每拍重复）。"""
        task = FakeTask(self._texts())
        self.assertFalse(task.handle_dialog_continue(task._texts))
        self.assertEqual(task.actions, [])

    def test_stock_page_picks_left_card(self):
        """天赋「股神!」后续：请选择你要投资的股票 → 选买得起的第一张，再确定。"""
        texts = [box(700, 130, "请选择你要投资的股票", 500, 50),
                 box(1150, 90, "104", 80, 40),
                 box(430, 495, "稳健型", 120, 50),
                 box(815, 495, "平衡型", 120, 50),
                 box(1200, 495, "风险型", 120, 50),
                 box(480, 760, "24", 60, 40),
                 box(870, 760, "120", 60, 40),
                 box(1255, 760, "200", 60, 40),
                 box(540, 960, "放弃", 280, 60),
                 box(1030, 960, "确定", 280, 60)]
        task = FakeTask(texts)
        task.read_money = lambda texts=None: 104
        self.assertTrue(tick_stock(task, texts))
        first = task.actions[0]
        self.assertEqual(first[0], "click")
        self.assertLess(first[1], int(task.width * 0.33))      # 最左那张
        self.assertIn("选「稳健型」", "".join(task.logs))
        self.assertEqual(task.actions[-1][1], "确定")

    def test_stock_page_skips_unaffordable(self):
        """最左那张买不起（24 > 10）→ 往右挑第一张买得起的。"""
        texts = [box(700, 130, "请选择你要投资的股票", 500, 50),
                 box(430, 495, "稳健型", 120, 50),
                 box(815, 495, "平衡型", 120, 50),
                 box(480, 760, "24", 60, 40),
                 box(870, 760, "8", 60, 40),
                 box(1030, 960, "确定", 280, 60)]
        task = FakeTask(texts)
        task.read_money = lambda texts=None: 10
        self.assertTrue(tick_stock(task, texts))
        self.assertIn("选「平衡型」", "".join(task.logs))

    def test_stock_page_price_beats_teammate_bubble(self):
        """151 币、41/120/50：价格 120 最高（中间），气泡只是同价时的次序。"""
        texts = [box(700, 130, "请选择你要投资的股票", 500, 50),
                 box(1150, 95, "151", 80, 40),
                 box(430, 495, "稳健型", 120, 50),
                 box(815, 495, "平衡型", 120, 50),
                 box(1200, 495, "稳健型", 120, 50),
                 box(480, 760, "41", 60, 40),
                 box(870, 760, "120", 60, 40),
                 box(1255, 760, "50", 60, 40),
                 box(900, 330, "一定能赚!", 200, 40),
                 box(1290, 330, "我梭哈了", 200, 40),
                 box(1030, 960, "确定", 280, 60)]
        task = FakeTask(texts)
        task.read_money = lambda texts=None: 151
        self.assertTrue(tick_stock(task, texts))
        self.assertIn("选「平衡型」(120)", "".join(task.logs))
        self.assertIn("队友1", "".join(task.logs))

    # ---------- 2026-11-02 起数头像；2026-12-17 口径改为价格优先、同价才比队友 ----------

    # 实拍取色（logs/debug/1102-234130_stock03.jpg），BGR：
    # 皮肤 (163,192,236) → r-g=44；张开的嘴 (160,172,238) → r-g=66。差 22。
    SKIN_BGR = (163, 192, 236)
    MOUTH_BGR = (160, 172, 238)

    def _stock_frame(self, mates, card_xs=(490, 875, 1260), mouth_y=425):
        """画一张炒股选股页的帧：第 i 张卡头顶画 `mates[i]` 个队友头像。

        只画「脸 + 嘴」两块，因为判据就是靠这两块分人的：脸 48x48（又高又方，
        宽高比 1.0）、嘴 18x8（横窄条，宽高比 2.25 且更红）。
        头像一排的**右端固定在卡心 +175**，往左每 75 一个 —— 实拍是 +160 / 间距 67
        （1549 宽），按 1920 折算过来的。
        """
        frame = np.full((1080, 1920, 3), 210, np.uint8)
        for cx, n in zip(card_xs, mates):
            for dx in sorted(175 - 75 * i for i in range(n)):
                mx = int(cx + dx)
                frame[mouth_y - 62:mouth_y - 14, mx - 24:mx + 24] = self.SKIN_BGR  # 脸
                frame[mouth_y:mouth_y + 8, mx - 9:mx + 9] = self.MOUTH_BGR         # 嘴
        return frame

    def test_stock_teammate_counts_count_mouths_not_faces(self):
        """数的是头像的嘴：脸/头发那两块不能算成人头。"""
        cards = [box(430, 495, "风险型", 120, 50),
                 box(815, 495, "风险型", 120, 50),
                 box(1200, 495, "稳健型", 120, 50)]
        task = FakeTask(cards)
        task._executor.frame = self._stock_frame([1, 0, 2])
        self.assertEqual(task.stock_teammate_counts(cards), [1, 0, 2])

    def test_stock_page_prefers_price_over_teammates(self):
        """用户 2026-12-17：左边 40（1 队友）、右边 12（2 队友）→ 选更贵的左边。

        中间 200 买不起（零用钱 90）；旧口径按队友数会挑右边，现在价格优先。
        """
        texts = [box(700, 130, "请选择你要投资的股票", 500, 50),
                 box(1150, 90, "90", 80, 40),
                 box(430, 495, "风险型", 120, 50),
                 box(815, 495, "风险型", 120, 50),
                 box(1200, 495, "稳健型", 120, 50),
                 box(480, 760, "40", 60, 40),
                 box(870, 760, "200", 60, 40),
                 box(1255, 760, "12", 60, 40),
                 box(1030, 960, "确定", 280, 60)]
        task = FakeTask(texts)
        task.read_money = lambda texts=None: 90
        task.dump_stock_frame = lambda texts: None       # 测试不许往 logs/debug 写图
        task._executor.frame = self._stock_frame([1, 0, 2])
        self.assertTrue(tick_stock(task, texts))
        self.assertEqual(task.actions[0][0], "click")
        self.assertLess(task.actions[0][1], int(task.width * 0.4))       # 最左那张
        self.assertIn("选「风险型」(40)", "".join(task.logs))

    def test_stock_page_same_price_prefers_more_teammates(self):
        """用户 2026-12-17：左右同价 50 时，左边 1 个队友、中间 2 个 → 选中间。"""
        texts = [box(700, 130, "请选择你要投资的股票", 500, 50),
                 box(1150, 90, "100", 80, 40),
                 box(430, 495, "风险型", 120, 50),
                 box(815, 495, "平衡型", 120, 50),
                 box(1200, 495, "稳健型", 120, 50),
                 box(480, 760, "50", 60, 40),
                 box(870, 760, "50", 60, 40),
                 box(1255, 760, "200", 60, 40),
                 box(1030, 960, "确定", 280, 60)]
        task = FakeTask(texts)
        task.read_money = lambda texts=None: 100
        task.dump_stock_frame = lambda texts: None
        task._executor.frame = self._stock_frame([1, 2, 0])
        self.assertTrue(tick_stock(task, texts))
        self.assertEqual(task.actions[0][0], "click")
        self.assertTrue(int(task.width * 0.38) <= task.actions[0][1] < int(task.width * 0.55))
        self.assertIn("队友2", "".join(task.logs))

    # ---------- 2026-11-08 实跑：handle_event_choice 抢走选股页，连点 120+ 次 ----------

    # 真实帧 logs/debug/1108-231656_noresp3s/ocr.txt（1549x871，第1周星期三，零用钱 200）：
    # 三张卡「稳健型/风险型/平衡型」+ 股票名 + 卡片说明**全在 cx≈0.50 那一列**，
    # 于是「竖向 3 选 1」形态判据认领了这一页 —— 每拍只点中间那张卡、从不点「确定」，
    # 界面不动，接管 3 次后任务停（用户看到的就是「又卡住了」）。
    def _stuck_stock_texts(self):
        return [box(616, 115, "请选择你要投资的股票", 317, 37),
                box(1389, 99, "跳过", 66, 35),
                box(402, 186, "灵猫娱乐宣布裁员2000人。", 326, 37),
                box(455, 315, "相信奇迹！", 142, 39),
                box(340, 370, "稳健型", 102, 40),
                box(720, 369, "风险型", 109, 40),
                box(1104, 368, "平衡型", 106, 45),
                box(319, 418, "北海石油", 141, 43),
                box(704, 418, "灵猫娱乐", 141, 43),
                box(1088, 418, "丰川重工", 143, 43),
                box(255, 463, "石油，无需多言，懂的", 271, 32),
                box(641, 463, "人类游戏史上战国题材", 269, 32),
                box(1021, 463, "豪车缔造者，造车企业", 273, 32),
                box(381, 608, "30", 47, 40),
                box(757, 610, "200", 64, 37),
                box(1138, 607, "120", 67, 41),
                box(536, 747, "放弃", 78, 54),
                box(928, 753, "确定", 76, 43)]

    def test_event_choice_yields_to_stock_page(self):
        """选股页必须让给 handle_stock_pick：通用选项 handler 点了卡不点「确定」。"""
        task = FakeTask(self._stuck_stock_texts())
        self.assertFalse(task.handle_event_choice(task._texts))
        self.assertEqual(task.actions, [])          # 一下都不许点

    def test_stock_pick_runs_before_event_choice(self):
        """注册表顺序：炒股页在 handle_event_choice 之前（否则同上，只点卡不点确定）。"""
        from src.tasks.training.handlers import HANDLERS
        names = [h.__name__ for h in HANDLERS]
        self.assertLess(names.index("handle_stock_pick"),
                        names.index("handle_event_choice"))

    def test_stock_result_clicks_sell(self):
        """股票走势页只能点「卖出」。"""
        texts = [box(600, 240, "第2周股票走势", 500, 60),
                 box(950, 620, "涨跌幅-20.0%", 260, 50),
                 box(700, 940, "卖出", 300, 60)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_stock_result(texts))
        self.assertEqual(task.actions[-1][1], "卖出")

    def test_stock_ranking_clicks_next(self):
        """炒股日全部结束后的「炒股队收益排名」→ 点下一步。"""
        texts = [box(550, 180, "炒股队收益排名", 500, 60),
                 box(600, 300, "清水 万里", 300, 50),
                 box(600, 400, "亚理纱 贾斯敏", 300, 50),
                 box(650, 810, "下一步", 290, 60)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_stock_result(texts))
        self.assertEqual(task.actions[-1][1], "下一步")

    def test_skill_prefers_item_card(self):
        """技能三选一：左上角有道具宝石（紫/粉）的卡优先。

        2026-10-29 真机：左卡是书图标、中/右卡是道具小卡+宝石；
        机器人当时选了左边那张 → 用户要求优先有道具的。
        """
        from src.tasks.ui import Defs
        texts = [box(600, 200, "请选择1个技能", 400, 50),
                 box(200, 420, "好斗者", 200, 60),
                 box(700, 420, "远投擅长", 200, 60),
                 box(1200, 420, "看破擅长", 200, 60)]
        task = FakeTask(texts)
        task._card_quality = lambda frame, i: 1          # 三张同品质
        task.skill_card_item_gem = lambda cx, cy: cx > 0.4   # 中/右有道具
        self.assertTrue(task.handle_skill_select(texts))
        self.assertAlmostEqual(task.actions[0][1] / task.width_of_screen(1),
                               Defs.SKILL_CARDS[1][0], places=2)
        self.assertIn("道具1", "".join(task.logs))

    def test_skill_quality_beats_item_badge(self):
        """2026-11-03：品质是第一档，道具图标只做同品质比较。

        旧版 `score = gem*100 + quality*10 + has_pref`：白卡带道具 = 110 > 彩卡 = 30。
        道具判据只是「左上角金橙像素占比 > 0.03」的猜测，2026-10-29 就误判过
        （压过两张真金边卡），和扭蛋「恢复量压掉有队友的卡」是同一类错误。
        """
        from src.tasks.ui import Defs
        texts = [box(600, 200, "请选择1个技能", 400, 50),
                 box(200, 420, "好斗者", 200, 60),
                 box(700, 420, "远投擅长", 200, 60),
                 box(1200, 420, "看破擅长", 200, 60)]
        task = FakeTask(texts)
        task._card_quality = lambda frame, i: 3 if i == 0 else 1   # 左彩，其余白
        task.skill_card_item_gem = lambda cx, cy: cx > 0.4          # 中/右有道具
        self.assertTrue(task.handle_skill_select(texts))
        self.assertAlmostEqual(task.actions[0][1] / task.width_of_screen(1),
                               Defs.SKILL_CARDS[0][0], places=2)    # 仍选彩色那张

    def test_skill_select_ignores_flyout_frame(self):
        """点完卡后的「退场帧」不能再记一个技能。

        2026-10-31 用户核对：监控页「分数预测 7240」vs 注册球员页「7376」，
        白技能记成 6 个（注册球员页真值 2 个），金 4 个是对的。
        实拍 logs/events/1031-162657 / _162658_handle_skill_select.jpg：
        第 1 张被点走后飞出、剩两张左移变暗，但「请选择1个技能」还在 →
        handler 又认领一拍，空槽位读成「白 0.000」、变暗的两张也判白，
        于是白送一个「技能+1（白）」。一局 5 次三选一 = 虚增 5 个白（+125 分）。
        """
        texts = [box(775, 51, "请选择1个技能", 270, 40),
                 box(865, 450, "快速盯防", 145, 32),      # 名字行只剩中间/右边两个槽位
                 box(1483, 450, "后期加持", 143, 32),
                 box(493, 934, "得分手", 84, 34),          # 底部信息栏：不是技能名
                 box(497, 985, "控卫", 64, 35),
                 box(1264, 978, "确定", 82, 47)]
        task = FakeTask(texts)
        task._card_quality = lambda frame, i: 1
        task.skill_card_item_gem = lambda cx, cy: False
        self.assertTrue(task.handle_skill_select(texts))
        self.assertEqual(task.actions, [])                 # 不点卡、不点确定
        self.assertNotIn("skill_gained", task.info)        # 不计数
        self.assertIn("退场帧", "".join(task.logs))

    def test_trial_has_is_label(self):
        """2026-10-29 实机：TrialTask 报 AttributeError: 'is_label'。

        match.py 的选卡判据调用 self.is_label，但 Trial 不继承 TrainingFlowMixin，
        所以这个方法必须在基类上。
        """
        from src.tasks.TrialTask import TrialTask
        self.assertTrue(hasattr(TrialTask, "is_label"))
        self.assertTrue(TrialTask.is_label("一定能赚!"))
        self.assertFalse(TrialTask.is_label("防守"))

    def test_reset_run_state_clears_register_stage(self):
        """连开第二把秒退：_register_stage 停在上次 "back" 必须先清掉。"""
        task = FakeTask([])
        task._register_stage = "back"
        task._shop_day = (3, "一")
        task._no_change = 5
        task._day_key, task._day_clicks = (2, "二"), 90
        task.reset_run_state()
        self.assertIsNone(task._register_stage)
        self.assertIsNone(task._shop_day)
        self.assertEqual(task._no_change, 0)
        # 上一局攒到 90 多次的点击计数不能带进新的一局（否则开局就误判卡住）
        self.assertIsNone(task._day_key)
        self.assertEqual(task._day_clicks, 0)

    def test_reset_run_state_clears_tap_counters(self):
        """跨局残留的「点击屏幕继续」计数必须清：步号每局从 0 重数。

        2026-12-10 14:30 实跑：上一局 `_tap_step=1109` 带进本局，
        `97 - 1109` 被当成「相邻拍」→ 本局第一拍就判成第 3 拍，停任务。
        """
        task = FakeTask([])
        task._tap_sig = ("点击屏幕继续", "popup")
        task._tap_count = 3
        task._tap_step = 1109
        task.reset_run_state()
        self.assertIsNone(task._tap_sig)
        self.assertEqual(task._tap_count, 0)
        self.assertEqual(task._tap_step, -99)

    def test_unknown_effect_falls_back_to_first_option(self):
        """收益读不出来但**另一个是纯回精力** → 必须选这个未知的（2026-10-30 口径）。

        实机：`以逸待劳(2·回精力)、紧张准备(?)` —— 旧规则「未知→选第一个」又选回了回精力。
        """
        infos = [{"name": "以逸待劳", "ev": 2, "flat": True, "x": 100, "y": 300},
                 {"name": "紧张准备", "ev": None, "flat": False, "x": 800, "y": 300}]
        pick, why = FakeTask._pick_choice(infos, "h")
        self.assertEqual(pick["name"], "紧张准备")
        self.assertIn("未知", why)

    def test_all_flat_takes_biggest(self):
        """两个都是回精力时退回到「取数值最高的」。"""
        infos = [{"name": "休息", "ev": 2, "flat": True, "x": 100, "y": 300},
                 {"name": "睡觉", "ev": 3, "flat": True, "x": 800, "y": 300}]
        pick, _why = FakeTask._pick_choice(infos, "h")
        self.assertEqual(pick["name"], "睡觉")

    def test_short_pair_without_skip_is_a_choice(self):
        """器材事件：两行短选项、没有「跳过」也要认；纯回精力的排掉，选剩下的第一个。

        2026-10-29 实机：`精力恢复 / 资金援助` 被放弃 → 兜底点中央正好压中
        下面那个（用户看到「选了下面那个」）。
        2026-11-17：满精力还选「精力恢复」是浪费（器材事件三选一实拍），
        改成先排掉纯回精力项。
        """
        texts = [box(69, 165, "器材事件", 115, 34),
                 box(70, 206, "器材加成-70熟练度", 231, 36),
                 box(686, 322, "精力恢复", 176, 54),
                 box(684, 434, "资金援助", 179, 56)]
        task = FakeTask(texts)
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "资金援助")

    def test_low_stamina_picks_recovery(self):
        """2026-11-20：`精力恢复 / 资金援助` 看精力比例，低于一半选回精力。"""
        texts = [box(69, 165, "器材事件", 115, 34),
                 box(70, 206, "器材加成-70熟练度", 231, 36),
                 box(686, 322, "精力恢复", 176, 54),
                 box(684, 434, "资金援助", 179, 56)]
        task = FakeTask(texts)
        task.top_bar = lambda texts=None: {"stamina": 40, "stamina_max": 130}
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "精力恢复")

    def test_weekend_hub_after_rest_goes_out(self):
        """2026-11-20：周末加训页没有休息，训练退出来后点出行，不能再点回训练。"""
        texts = [box(69, 165, "校门口", 115, 34),
                 box(686, 322, "出行", 176, 54),
                 box(684, 434, "训练", 179, 56)]
        task = FakeTask(texts)
        task._force_rest = True
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "出行")
        self.assertFalse(task._force_rest)

    def test_three_choice_ignores_attribute_cap_picks_recovery(self):
        """2026-12-31：精力恢复 / 属性上限 / 资金援助 → 不选属性，缺口 ≥60 选精力恢复。"""
        texts = [box(69, 165, "器材事件", 115, 34),
                 box(70, 206, "器材加成-70熟练度", 231, 36),
                 box(686, 300, "精力恢复", 176, 54),
                 box(686, 410, "获得属性上限", 196, 54),
                 box(684, 520, "资金援助", 179, 56)]
        task = FakeTask(texts)
        task.top_bar = lambda texts=None: {"stamina": 10, "stamina_max": 130}
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "精力恢复")

    def test_three_choice_picks_money_when_gap_under_60(self):
        """同上三选一：缺口 <60 选资金援助，仍不选属性上限。"""
        texts = [box(69, 165, "器材事件", 115, 34),
                 box(70, 206, "器材加成-70熟练度", 231, 36),
                 box(686, 300, "精力恢复", 176, 54),
                 box(686, 410, "获得属性上限", 196, 54),
                 box(684, 520, "资金援助", 179, 56)]
        task = FakeTask(texts)
        task.top_bar = lambda texts=None: {"stamina": 100, "stamina_max": 130}
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "资金援助")

    def test_stamina_gap_exactly_60_picks_recovery(self):
        """缺口正好 60 归精力档（≥60 选精力）。"""
        texts = [box(69, 165, "器材事件", 115, 34),
                 box(70, 206, "器材加成-70熟练度", 231, 36),
                 box(686, 322, "精力恢复", 176, 54),
                 box(684, 434, "资金援助", 179, 56)]
        task = FakeTask(texts)
        task.top_bar = lambda texts=None: {"stamina": 70, "stamina_max": 130}
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "精力恢复")

    def test_stamina_unreadable_falls_back_to_money(self):
        """精力读不到 → 兜底选零用钱（资金援助）。"""
        texts = [box(69, 165, "器材事件", 115, 34),
                 box(70, 206, "器材加成-70熟练度", 231, 36),
                 box(686, 322, "精力恢复", 176, 54),
                 box(684, 434, "资金援助", 179, 56)]
        task = FakeTask(texts)
        task.top_bar = lambda texts=None: {}
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "资金援助")

    def test_enough_stamina_picks_money(self):
        """2026-11-20：精力够一半 → 仍然选资金援助。"""
        texts = [box(69, 165, "器材事件", 115, 34),
                 box(70, 206, "器材加成-70熟练度", 231, 36),
                 box(686, 322, "精力恢复", 176, 54),
                 box(684, 434, "资金援助", 179, 56)]
        task = FakeTask(texts)
        task.top_bar = lambda texts=None: {"stamina": 100, "stamina_max": 130}
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "资金援助")

    def test_note_select_auto_then_next(self):
        """懒鬼模式开：选择笔记先自动选择，再点下一步。"""
        texts = [box(150, 80, "选择笔记", 300, 50),
                 box(560, 780, "重置", 160, 50),
                 box(700, 780, "自动选择", 200, 50),
                 box(1150, 900, "下一步", 300, 60)]
        task = FakeTask(texts, config={"懒鬼模式": True})
        self.assertTrue(task.handle_note_select(texts))
        self.assertEqual(task.actions[0][1], "自动选择")
        # 下一步走 click_and_expect（x, y 在前），坐标 = 按钮中心
        self.assertEqual(task.actions[-1][:2], ("click_and_expect", 1300))
        self.assertIn("选择笔记：自动选择", "".join(task.logs))

    def test_note_select_ignores_confirm_team_page(self):
        """确认编队页有「未选择笔记」，不能被当成「选择笔记」页（2026-10-29 实机）。"""
        texts = [box(71, 72, "确认编队", 136, 43),
                 box(1295, 157, "训练笔记", 132, 30),
                 box(1171, 213, "未选择笔记", 134, 32),
                 box(1113, 251, "请携带笔记一起训练吧", 254, 28)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_note_select(texts))
        self.assertEqual(task.actions, [])

    def test_pick_choice_generic_for_three_options(self):
        """二选一/三选一共用一套：按期望取最高，纯回精力仍被排除。"""
        infos = [{"name": "甲", "ev": 12, "flat": False, "x": 200, "y": 400},
                 {"name": "乙", "ev": 30, "flat": False, "x": 600, "y": 400},
                 {"name": "丙", "ev": 40, "flat": True, "x": 1000, "y": 400}]
        pick, why = FakeTask._pick_choice(infos, "h")
        self.assertEqual(pick["name"], "乙")

    def test_boost_three_cards_takes_best_ev(self):
        """加强训练从 2 张变 3 张：按列聚类算期望，取最高那列。"""
        texts = [box(600, 200, "加强训练", 400, 50),
                 box(200, 380, "100%", 120, 60), box(200, 520, "+12", 120, 60),
                 box(900, 380, "80%", 120, 60), box(900, 520, "+36", 120, 60),
                 box(1500, 380, "55%", 120, 60), box(1500, 520, "+66", 120, 60),
                 box(1200, 900, "确定", 200, 60)]
        task = FakeTask(texts)
        self.assertTrue(tick_boost(task, texts))
        self.assertIn("选 55%/+66", "".join(task.logs))

    def test_boost_text_cards_skip_stamina_card(self):
        """文字效果版加强训练：左边纯「精力提升+30」→ 选右边的等级提升。"""
        texts = [box(615, 263, "球队经理的加强训练", 314, 36),
                 box(250, 319, "失败", 65, 41),
                 box(200, 560, "精力提升+30", 200, 40),
                 box(1100, 460, "训练等级提升", 220, 45),
                 box(1100, 560, "意识训练的等级增加至2", 260, 40),
                 box(1200, 900, "确定", 200, 60)]
        task = FakeTask(texts)
        self.assertTrue(tick_boost(task, texts))
        self.assertIn("加强训练（文字效果）", "".join(task.logs))
        self.assertGreater(task.actions[0][1], int(task.width * 0.5))   # 点了右边

    def test_effect_value_shared_rule(self):
        """统一口径：纯回精力=flat；等级/属性按 100；属性 +N 按真实总量。

        2026-11-03：精力不再折成属性分（`精力提升+30` 的 ev 是 0，不是 6）。
        """
        def val(*names):
            return FakeTask.effect_value([box(0, 0, n, 100, 40) for n in names])

        self.assertEqual(val("精力提升+30"), (0.0, True))
        self.assertEqual(val("意识训练的等级增加至2"), (100.0, False))
        self.assertEqual(val("投射+10"), (10.0, False))
        # 同一张卡既给等级又回精力：不算纯回精力
        ev, flat = val("意识训练的等级增加至2", "精力提升+30")
        self.assertFalse(flat)
        self.assertEqual(ev, 100.0)

    def test_no_separate_stock_button_on_training_day(self):
        """炒股**不是**训练日主按钮：入口只有「二选一」选第一个。

        用户 2026-10-29 纠正：主界面没有「炒股」按钮，别在训练日乱点。
        """
        texts = [box(30, 20, "第2周", 120, 40), box(200, 20, "星期四", 130, 40),
                 box(380, 16, "92/130", 210, 53),
                 box(1450, 900, "训练", 120, 60), box(1600, 900, "休息", 120, 60)]
        task = FakeTask(texts)
        task.ensure_speed = lambda *a, **k: False
        task._hub_ticks = task.GO_OUT_WAIT_TICKS     # 模拟等待拍数已满（没有出行按钮）
        self.assertTrue(task.handle_training_day(texts))
        self.assertEqual(task.actions[-1][1], "训练")


class NoteStudyPacing(unittest.TestCase):
    """「学习」页的点击节奏（2026-11-28 实跑卡 70 分钟的回归）。

    界面/动画切换后约 1 秒内的点击会被游戏丢弃（`debug/1128-121901_noresp3s`：
    第 1、3 下都点在元素出现 0.2 秒内，页面没动；第 2 下等 1.4 秒才生效）。
    被丢弃的点击不能计入「本页最多 3 下」，否则配额烧光后 handler 只等不点。
    """

    @staticmethod
    def _texts(with_button=True):
        texts = [box(402, 389, "投射", 55, 36),
                 box(405, 457, "评分：", 67, 32),
                 box(529, 458, "730", 52, 29),
                 box(531, 550, "契合度：优", 175, 38)]
        if with_button:
            texts.append(box(1234, 672, "学习", 154, 89))
        return texts

    def test_swallowed_click_not_counted(self):
        """下一拍按钮还在且没进动画 = 被吞 → 退回配额，这一拍不点。"""
        texts = self._texts()
        task = FakeTask(texts)
        self.assertTrue(task.handle_note_study(texts))
        self.assertEqual(task._note_study_clicks, 1)
        self.assertTrue(task._note_study_pending)
        self.assertEqual(len(task.actions), 1)

        # 下一拍：同一页（点击被吞）
        self.assertTrue(task.handle_note_study(texts))
        self.assertEqual(task._note_study_clicks, 0)
        self.assertFalse(task._note_study_pending)
        self.assertEqual(len(task.actions), 1)      # 这一拍不许点

        # 再下一拍才重点
        self.assertTrue(task.handle_note_study(texts))
        self.assertEqual(task._note_study_clicks, 1)
        self.assertEqual(len(task.actions), 2)

    def test_animation_click_counts_and_resumes_after_return(self):
        """点击后进入动画 = 有效；动画结束回到原页仍会继续点（不会提前放弃）。"""
        texts = self._texts()
        task = FakeTask(texts)
        self.assertTrue(task.handle_note_study(texts))
        # 下一拍动画中：按钮消失
        self.assertTrue(task.handle_note_study(self._texts(with_button=False)))
        self.assertEqual(task._note_study_clicks, 1)
        self.assertFalse(task._note_study_pending)
        # 动画结束回到原页：继续点（第 2 下）
        self.assertTrue(task.handle_note_study(texts))
        self.assertEqual(task._note_study_clicks, 2)

    def test_three_effective_clicks_stop(self):
        """3 次**有效**点击之后才等过场。"""
        texts = self._texts()
        task = FakeTask(texts)
        for _ in range(3):
            task.handle_note_study(texts)                          # 点击
            task.handle_note_study(self._texts(with_button=False))  # 动画
        self.assertEqual(task._note_study_clicks, 3)
        n = len(task.actions)
        task.handle_note_study(texts)                              # 回到原页，配额已满
        self.assertEqual(len(task.actions), n)
        self.assertIn("已点 3 下", "".join(task.logs))

    def test_pending_declared_in_leave_resets(self):
        from src.tasks.training.handlers import LEAVE_RESETS
        self.assertIn("_note_study_pending", LEAVE_RESETS["handle_note_study"])


class CaptainNameMatch(unittest.TestCase):
    """队长名字匹配（2026-10-31 用户反馈「列表的亚理纱和游戏的亚理纱没匹配上」）。

    实测差异来自 logs/mcp/sento_summary.txt：
        「队长卡 1（第1屏）：SR-亚理纱贾斯敏」
    而角色表 / 监控页列表里写的是「亚理纱·贾斯敏」：
    间隔点被 OCR 吃掉、底部名字行前面还带稀有度（SR-）。
    旧判据 `want in name` 直接比字符串，于是 16 张卡全被当成「不是她」。
    """

    def test_middle_dot_and_rarity_prefix_ignored(self):
        from src.tasks.ui.labels import name_matches
        self.assertTrue(name_matches("亚理纱·贾斯敏", "SR-亚理纱贾斯敏"))
        self.assertTrue(name_matches("亚理纱·贾斯敏", "亚理纱贾斯敏"))
        self.assertTrue(name_matches("亚理纱", "SSR 亚理纱·贾斯敏"))
        self.assertTrue(name_matches("克拉丽丝·波洛", "克拉丽丝波洛"))

    def test_known_typos_are_listed_exactly(self):
        """单字错只在别名表里精确列出，四种组合都归到同一个规范名（2026-12-28）。"""
        from src.tasks.ui.labels import name_matches, norm_name
        for name in ("羽濑川湊", "羽濑川凑", "羽漱川湊", "羽漱川凑", "SSR羽漱川凑"):
            self.assertTrue(name_matches("羽濑川湊", name), name)
            self.assertEqual(norm_name(name), "羽濑川湊")
        self.assertFalse(name_matches("羽濑川湊", "羽田朱志香"))

    def test_unlisted_typo_is_not_guessed(self):
        """没进别名表的错字不猜：模糊匹配会撞上名字相近的别人（2026-12-28 扫出 16 对）。"""
        from src.tasks.ui.labels import name_matches
        self.assertFalse(name_matches("羽濑川湊", "羽濑川奏"))

    def test_different_people_do_not_match(self):
        from src.tasks.ui.labels import name_matches
        self.assertFalse(name_matches("近江奏", "SR-亚理纱贾斯敏"))
        self.assertFalse(name_matches("", "亚理纱"))
        self.assertFalse(name_matches("亚理纱", ""))

    def test_style_lookup_accepts_game_spelling(self):
        task = FakeTask([])
        self.assertEqual(task.style_for_name("亚理纱贾斯敏"), "训练流")
        self.assertEqual(task.style_for_name("SR-亚理纱贾斯敏"), "训练流")
        self.assertEqual(task.style_for_name("亚理纱·贾斯敏"), "训练流")
        self.assertEqual(task.style_for_name("克拉丽丝波洛"), "训练流")
        self.assertEqual(task.style_for_name("毒岛黛也"), "小游戏流")

    def test_pick_captain_matches_without_middle_dot(self):
        """选队长页：配置「亚理纱·贾斯敏」，游戏卡上读到「SR-亚理纱贾斯敏」也要选中。"""
        task = FakeTask([box(30, 20, "第1周", 120, 40),
                         box(200, 20, "星期六", 130, 40),
                         box(380, 16, "130/130", 210, 53),
                         box(1480, 900, "下一步", 180, 60)])
        task.config = {"指定队长": "亚理纱·贾斯敏"}
        task.read_captain_name = lambda: "SR-亚理纱贾斯敏"
        task._captain_scroll_to_top = lambda *a, **k: None
        task._captain_scroll_page = lambda *a, **k: None
        self.assertTrue(task.pick_captain_by_name("亚理纱·贾斯敏"))
        self.assertTrue(any("选定队长「SR-亚理纱贾斯敏」" in m for m in task.logs))
        # 选中后要顺着点「下一步」（回归桩里 click_text_and_expect 只记录坐标）
        self.assertTrue(any(act[0] == "click_and_expect" for act in task.actions))


class RegisterWatchdog(unittest.TestCase):
    """注册球员看门狗的拍数上限只在**进入流程后**才计（2026-10-29 实跑误报 25 次）。"""

    def test_outside_flow_does_not_count_ticks(self):
        texts = [box(37, 18, "第3周", 120, 33),
                 box(163, 18, "星期三", 130, 35),
                 box(310, 16, "80/130", 185, 38)]
        task = FakeTask(texts)
        for _ in range(30):
            self.assertFalse(task.handle_register_player(texts))
        self.assertEqual(getattr(task, "_reg_ticks", 0), 0)
        self.assertFalse(any("没推进" in m for m in task.logs))


class MonitorTimeline(unittest.TestCase):
    """监控页「最近事件」详情列 = 本拍识别到的文字（2026-11-01 用户口径）。

    旧版详情列写「第 N 步 · handler 名」，只能看出流程走到哪一步，看不出
    当时屏幕上是什么；步数/全名改成另外两个键存着，不占列。
    """

    def test_detail_is_recognized_text(self):
        task = FakeTask([box(30, 20, "第1周", 120, 40),
                         box(200, 20, "星期六", 130, 40)])
        task._steps = 7
        task._ui_event(task.handle_training_score, task._texts)
        ev = task.info["timeline"][0]
        self.assertEqual(ev["detail"], "第1周 / 星期六")
        self.assertEqual(ev["step"], 7)
        self.assertEqual(ev["handler"], "training_score")

    def test_match_events_are_not_added(self):
        """比赛流程（in_match / 结算）不写最近事件，只更新「当前动作」。"""
        task = FakeTask([box(0, 0, "对手实力")])
        task._ui_event(task.handle_in_match, task._texts)
        self.assertEqual(task.info.get("timeline", []), [])
        self.assertEqual(task.info["action"], "比赛 · in_match")

    def test_score_kept_but_register_not_added(self):
        """评分是有意义的一次性节点（event 列「评分」）；注册球员不再显示。"""
        task = FakeTask([box(0, 0, "训练评分 7728 SS")])
        task._ui_event(task.handle_training_score, task._texts)
        task._ui_event(task.handle_register_player, task._texts)
        events = task.info["timeline"]
        self.assertEqual([e["event"] for e in events], ["评分"])

    def test_subject_select_ticks_are_skipped_and_scores_kept(self):
        """科目页每拍不写时间线（刷屏），只在选科时写一条权重评分。"""
        task = FakeTask([box(0, 0, "投射")])
        task._ui_event(task.handle_subject_select, task._texts)
        self.assertEqual(task.info.get("timeline", []), [])
        self.assertEqual(task.info["action"], "训练 · subject_select")

        task._ui_event(task.handle_subject_select, event="选科",
                       detail="投射 3.00★ 防守 2.00")
        ev = task.info["timeline"][0]
        self.assertEqual((ev["event"], ev["detail"]), ("选科", "投射 3.00★ 防守 2.00"))

    def test_training_page_ticks_are_not_added(self):
        """训练日／科目页每拍都不写最近事件（详情就是整屏 OCR，会刷满 8 行）。"""
        task = FakeTask([box(0, 0, "第4周"), box(0, 0, "星期四")])
        task._ui_event(task.handle_training_day, task._texts)
        self.assertEqual(task.info.get("timeline", []), [])
        self.assertEqual(task.info["action"], "训练 · training_day")

    def test_tick_pages_are_not_added(self):
        """没声明的一次性节点（专注恢复 / 炒股 / 转盘等每拍页面）一律不写时间线。"""
        task = FakeTask([box(0, 0, "专注恢复")])
        task._ui_event(task.handle_stamina_recover, task._texts)
        task._ui_event(task.handle_stock_pick, task._texts)
        self.assertEqual(task.info.get("timeline", []), [])
        self.assertEqual(task.info["action"], "流程 · stock_pick")

    def test_weekend_events_are_not_added(self):
        """周末（地图 / 商店 / 扭蛋 / 游戏厅）每拍命中，不写最近事件。"""
        task = FakeTask([box(0, 0, "请选择1个扭蛋")])
        task._ui_event(task.handle_street, task._texts)
        self.assertEqual(task.info.get("timeline", []), [])
        self.assertEqual(task.info["action"], "周末 · street")

    def test_popup_events_are_not_added(self):
        """弹窗（休息确认 / 公告 / 抽卡）每拍命中，不写最近事件。"""
        task = FakeTask([box(0, 0, "休息确认")])
        task._ui_event(task.handle_popup, task._texts)
        self.assertEqual(task.info.get("timeline", []), [])
        self.assertEqual(task.info["action"], "弹窗 · popup")

    def test_entry_events_are_not_added(self):
        """「入口」流程（含注册球员）不写最近事件，只更新「当前动作」。"""
        task = FakeTask([box(0, 0, "选择笔记")])
        task._ui_event(task.handle_note_select, task._texts)
        task._ui_event(task.handle_register_player, task._texts)
        self.assertEqual(task.info.get("timeline", []), [])
        self.assertEqual(task.info["action"], "比赛 · register_player")

    def test_summary_texts_dedupes_and_skips_blank(self):
        from src.tasks.training.flow import summary_texts
        texts = [box(0, 0, "训练"), box(0, 0, "训练"), box(0, 0, "   "),
                 box(0, 0, "第 2 周")]
        self.assertEqual(summary_texts(texts), "训练 / 第 2 周")
        self.assertEqual(summary_texts([]), "")

    def test_summary_texts_is_bounded(self):
        """一帧几十条文字也不能把一行撑爆：条数和总长都要限。"""
        from src.tasks.training.flow import summary_texts
        texts = [box(0, 0, f"文字{i}") for i in range(30)]
        out = summary_texts(texts)
        self.assertLessEqual(len(out), 50)
        self.assertEqual(len(out.split(" / ")), 8)


class StyleResolution(unittest.TestCase):
    """流派来源：监控页「指定流派」/ 配置队长（2026-12-11 口径）。

    事故（2026-11-01 19:19 实跑）：扭蛋流跑成了训练流。
    根因：旧逻辑只在 `is_lobby()` 时才套用配置队长，而**接手的局不是大厅**，
    于是 `_style` 一直是空的 → `style` 兜底成「训练流」。

    现行规则（2026-12-11）：流派只在监控页/配置里定，不再回训练室点日历。
      A. 有「指定流派」→ 直接用；
      B. 没有流派但有队长 → 查表定流派；
      C. 两者都没有 → **提示并停止本局**，让用户去监控页选流派。
    """

    def _task(self, config):
        task = FakeTask([])
        task.config = dict(config)
        task.is_lobby = lambda *a, **k: False     # 接手别人的局
        return task

    def test_configured_captain_wins_even_when_not_lobby(self):
        """路径 A：配置里有队长 → 查表定流派（不管是不是大厅开局），并写死。"""
        task = self._task({"指定队长": "野上泷"})
        self.assertTrue(task.resolve_style_by_config())
        self.assertEqual(task.style, "扭蛋流")
        self.assertTrue(task.style_known)
        self.assertEqual(task.config["指定流派"], "扭蛋流")

    def test_configured_train_captain(self):
        task = self._task({"指定队长": "真崎辉世"})
        self.assertTrue(task.resolve_style_by_config())
        self.assertEqual(task.style, "训练流")
        self.assertTrue(task.style_known)

    def test_no_captain_or_style_cannot_resolve(self):
        """配置为空 → 不定流派；调用方（run/apply_style_choice）会提示并停止。"""
        task = self._task({"指定队长": ""})
        self.assertFalse(task.resolve_style_by_config())
        self.assertFalse(task.style_known)

    def test_unknown_captain_cannot_resolve(self):
        """配置的名字不在角色表 → 不能瞎定流派，交给调用方提示。"""
        task = self._task({"指定队长": "查无此人"})
        self.assertFalse(task.resolve_style_by_config())
        self.assertFalse(task.style_known)

    def test_explicit_style_wins_over_captain(self):
        """2026-11-23：明确「指定流派」→ 直接用，不查队长、不点日历。"""
        task = self._task({"指定队长": "真崎辉世", "指定流派": "扭蛋流"})
        self.assertTrue(task.resolve_style_by_config())
        self.assertEqual(task.style, "扭蛋流")
        self.assertEqual(task._style_name, "真崎辉世")

    def test_explicit_style_without_captain_needs_no_calendar(self):
        """没指定队长也能定流派（接手局）：不弹窗、不回日历。"""
        task = self._task({"指定队长": "", "指定流派": "商店流"})
        self.assertTrue(task.resolve_style_by_config())
        self.assertEqual(task.style, "商店流")
        self.assertIsNone(task._style_name)

    def test_mismatched_captain_is_kept_for_4_plus_1(self):
        """4 带 1：流派按队伍能力多数派、队长按指导徽章 → 两者可以不同，不清队长。"""
        task = self._task({"指定队长": "野上泷", "指定流派": "训练流"})
        self.assertFalse(task.normalize_captain_style())
        self.assertEqual(task.config["指定队长"], "野上泷")
        self.assertEqual(task.config["指定流派"], "训练流")

    def test_matching_captain_is_kept(self):
        task = self._task({"指定队长": "野上泷", "指定流派": "扭蛋流"})
        self.assertFalse(task.normalize_captain_style())
        self.assertEqual(task.config["指定队长"], "野上泷")

    def test_style_change_applies_immediately(self):
        """运行中改流派 → 立即换（用户 2026-11-23 口径）。"""
        task = self._task({"指定队长": "真崎辉世", "指定流派": ""})
        self.assertTrue(task.resolve_style_by_config())
        self.assertEqual(task.style, "训练流")
        task.config["指定流派"] = "扭蛋流"
        self.assertTrue(task.apply_style_choice())
        self.assertEqual(task.style, "扭蛋流")
        # 改成别的流派也立即生效
        task.config["指定流派"] = "商店流"
        self.assertTrue(task.apply_style_choice())
        self.assertEqual(task.style, "商店流")

    def test_clearing_style_stops_the_run(self):
        """流派被清空且没有指定队长 → 提示并停止（不再回日历）。"""
        task = self._task({"指定队长": "", "指定流派": "扭蛋流"})
        task.apply_style_choice()
        task.config["指定流派"] = ""
        self.assertFalse(task.apply_style_choice())
        self.assertIn("流派", task._abort_reason)
        self.assertFalse(task.style_known)

class NextRoundStyleSync(unittest.TestCase):
    """下一局流派只认配置：换队长不再带出新流派（2026-12-13）。"""

    def _task(self):
        task = FakeTask([])
        task.log_info = lambda *a, **k: None
        task.config["指定队长"] = "真崎辉世"
        task.config["指定流派"] = "商店流"
        task._style_name = "真崎辉世"
        return task

    def test_captain_change_keeps_manual_style(self):
        task = self._task()
        task.config["指定队长"] = "野上泷"
        task.prepare_next_round()
        self.assertEqual(task.config["指定流派"], "商店流")

    def test_no_captain_keeps_style(self):
        task = self._task()
        task.config["指定队长"] = ""
        task.prepare_next_round()
        self.assertEqual(task.config["指定流派"], "商店流")


class MonitorCaptainLogic(unittest.TestCase):
    """监控页「先流派、后队长」：队长只决定开局选谁（2026-12-13）。

    - 勾选队长不改「指定流派」；
    - 取消队长也不清「指定流派」；
    - 运行中取消队长同样只改配置，本局 `_style` 不动。
    """

    def _tab(self, captain=""):
        from src.ui.MonitorTab import MonitorTab

        class _FakeTask:
            def __init__(self):
                self.config = {"指定队长": captain}
                self.enabled = False
                self.running = False

            def enable(self):
                self.enabled = True

            def disable(self):
                self.enabled = False

            def unpause(self):
                pass

        tab = MonitorTab.__new__(MonitorTab)
        task = _FakeTask()
        tab._task = lambda: task
        tab._update_data = lambda: None
        return tab, task

    def test_uncheck_keeps_style(self):
        """取消队长只清 `指定队长`，流派保留。"""
        tab, task = self._tab("野上泷")
        task.config["指定流派"] = "扭蛋流"
        tab.set_captain("")
        self.assertEqual(task.config["指定队长"], "")
        self.assertEqual(task.config["指定流派"], "扭蛋流")

    def test_select_captain_keeps_style(self):
        """勾选/换队长不改流派。"""
        tab, task = self._tab("")
        task.config["指定流派"] = "商店流"
        tab.set_captain("真崎辉世")
        self.assertEqual(task.config["指定队长"], "真崎辉世")
        self.assertEqual(task.config["指定流派"], "商店流")

    def test_paused_uncheck_keeps_style(self):
        """暂停中取消队长：配置流派同样保留。"""
        tab, task = self._tab("野上泷")
        task.paused = True
        task.config["指定流派"] = "扭蛋流"
        tab.set_captain("")
        self.assertEqual(task.config["指定流派"], "扭蛋流")

    def test_unknown_captain_keeps_style(self):
        """队长不在角色表：流派保持不动，不瞎猜。"""
        tab, task = self._tab("")
        task.config["指定流派"] = "商店流"
        tab.set_captain("查无此人")
        self.assertEqual(task.config["指定流派"], "商店流")

    def test_clear_captain_keeps_score_stop(self):
        """取消队长**不清**「刷到目标分」（用户 2026-11-11 口径）。"""
        from unittest import mock

        tab, task = self._tab("野上泷")
        task.config["刷到目标分"] = True
        task.config["目标分"] = 7500
        with mock.patch("ok.core.notifications.alert_info"):
            tab.set_captain("")
        self.assertTrue(task.config["刷到目标分"])
        self.assertEqual(task.config["目标分"], 7500)

    def test_running_uncheck_keeps_style(self):
        """运行中取消队长：本局 `_style` 和配置流派都不清。"""
        from unittest import mock

        tab, task = self._tab("野上泷")
        task.running = True
        task.config["指定流派"] = "扭蛋流"
        task.config["刷到目标分"] = True
        with mock.patch("ok.core.notifications.alert_info"):
            tab.set_captain("")
        self.assertEqual(task.config["指定队长"], "")
        self.assertEqual(task.config["指定流派"], "扭蛋流")


class TrainingCaptainAdoption(unittest.TestCase):
    """局末识别/评分：不指定队长时不回写配置（2026-12-13）。"""

    @staticmethod
    def _fake(captain="", score_stop=True, target=0):
        from src.tasks.training.flow import TrainingFlowMixin

        class _Fake(TrainingFlowMixin):
            def __init__(self):
                self.config = {"指定队长": captain, "刷到目标分": score_stop,
                               "目标分": target, "队长下拉选择": ""}
                self._run_captain = captain
                self._run_target = target if score_stop else 0
                self._round_no = 1
                self._run_score = None
                self._style_name = ""
                self.logs = []
                self.next_rounds = 0

            def log_info(self, message="", **kwargs):
                self.logs.append(message)

            log_warning = log_info

            def prepare_next_round(self):
                self.next_rounds += 1

        return _Fake()

    def test_effective_captain_prefers_configured(self):
        task = self._fake(captain="近江奏")
        task._style_name = "野上泷"
        self.assertEqual(task.effective_captain(), "近江奏")

    def test_effective_captain_falls_back_to_run_name(self):
        task = self._fake()
        task._style_name = "野上泷"
        self.assertEqual(task.effective_captain(), "野上泷")

    def test_no_captain_round_does_not_write_config(self):
        """没指定队长：局末继续开新局，但配置里仍为空（只记运行期）。"""
        task = self._fake(score_stop=True, target=7500)
        task._style_name = "野上泷"
        task._run_score = 7000
        self.assertTrue(task.continue_after_round())
        self.assertEqual(task.config["指定队长"], "")
        self.assertEqual(task.next_rounds, 1)

    def test_cancel_score_stop_stops_next_round(self):
        """一局结束读勾选：取消了就这局结束，不再开新局。"""
        task = self._fake(captain="野上泷", score_stop=False, target=7500)
        task._run_score = 7000
        self.assertFalse(task.continue_after_round())
        self.assertEqual(task.next_rounds, 0)

    def test_score_stop_on_continues_after_round(self):
        """勾着且没达标 → 继续练同一个人。"""
        task = self._fake(captain="野上泷", score_stop=True, target=7500)
        task._run_score = 7000
        self.assertTrue(task.continue_after_round())
        self.assertEqual(task.next_rounds, 1)

    def test_reaching_target_stops(self):
        """本局评分达标 → 提前终止。"""
        task = self._fake(captain="野上泷", score_stop=True, target=7500)
        task._run_score = 7500
        self.assertFalse(task.continue_after_round())
        self.assertEqual(task.next_rounds, 0)

    def test_unreadable_score_is_not_met(self):
        """读不到评分 → 按未达标，再练一局（不假达标）。"""
        task = self._fake(captain="野上泷", score_stop=True, target=7500)
        task._run_score = None
        self.assertTrue(task.continue_after_round())

    def test_change_captain_between_rounds(self):
        """局末发现界面换了队长 → 本局按旧队长记分，下一局按新队长。"""
        task = self._fake(captain="野上泷", score_stop=True, target=7500)
        task._run_score = 7000
        task.config["指定队长"] = "近江奏"
        self.assertTrue(task.continue_after_round())
        self.assertEqual(task.configured_captain(), "近江奏")
        self.assertEqual(task._run_target, 7500)
        self.assertEqual(task.next_rounds, 1)

    def test_change_target_between_rounds(self):
        """局末改了目标分 → 下一局按新目标分。"""
        task = self._fake(captain="野上泷", score_stop=True, target=7500)
        task._run_score = 7000
        task.config["目标分"] = 8000
        self.assertTrue(task.continue_after_round())
        self.assertEqual(task._run_target, 8000)

    def test_clear_captain_between_rounds_stops(self):
        """局末发现队长已取消 → 这局跑完就停，不再按旧队长续跑。"""
        task = self._fake(captain="野上泷", score_stop=True, target=7500)
        task._run_score = 7000
        task.config["指定队长"] = ""     # _run_captain 仍是本局开始时的「野上泷」
        self.assertFalse(task.continue_after_round())
        self.assertEqual(task.next_rounds, 0)

    def test_handover_round_continues_when_score_stop(self):
        """接手一局进行中的训练：这局没有队长，
        勾了刷分就再开一局，下一局在选队长页认队长（2026-12-10）。"""
        task = self._fake(captain="", score_stop=True, target=9500)
        self.assertTrue(task.continue_after_round())

    def test_handover_round_stops_without_score_stop(self):
        """没勾刷分 → 仍是单队长模式，接手这局跑完就停。"""
        task = self._fake(captain="", score_stop=False, target=9500)
        self.assertFalse(task.continue_after_round())


class MonitorButtonActions(unittest.TestCase):
    """监控页两栏按钮的**动作**（不只是文案）—— 用户 2026-11-01/02 口径。

    这里测的是「点了之后到底调了什么」，因为根因就在调用序列里：
    旧版第二栏点【暂停】调了 `task.unpause()`，它的实体是 `executor.start()`，
    会把整个执行器从暂停里放出来 —— 于是「停自动训练」顺手撤销了
    「断开游戏」，第一栏自己跳回【停止】。
    """

    def _tab(self, connected=True, running=False):
        from src.ui.MonitorTab import MonitorTab

        class _Guide:
            def __init__(self):
                self.visible = False
                self.stage = "team"
                self.progress = ("", "")
                self.hidden = 0

            def show_team(self):
                self.visible = True
                self.stage = "team"

            def show_recognizing(self):
                # 2026-12-30：点【开始】后先显示「正在识别队长和流派…」
                self.visible = True
                self.stage = "recognizing"

            def set_stage(self, stage):
                self.stage = stage

            def set_progress(self, captain="", style=""):
                self.progress = (captain, style)

            def isVisible(self):
                return self.visible

            def hide(self):
                self.visible = False
                self.hidden += 1

        class _FakeTask:
            def __init__(self):
                self.config = {"指定队长": ""}
                self.enabled = False
                self.running = running
                self._paused = False       # 框架 task.pause() 的挂起态（真实字段是 _paused）
                self.calls = []

            @property
            def paused(self):
                return self._paused

            def enable(self):
                self.calls.append("enable")
                self.enabled = True

            def disable(self):
                self.calls.append("disable")
                self.enabled = False
                self.running = False

            def pause(self):
                # 框架 TaskCard.pause_clicked：task.pause()（可无损恢复）
                self.calls.append("pause")
                self._paused = True

            def unpause(self):
                # 框架实体：_paused=False + executor.start()（这里只记调用，不唤醒）
                self.calls.append("unpause")
                self._paused = False

        class _FakeExecutor:
            def __init__(self):
                self.paused = True
                self.calls = []

            def start(self):
                self.calls.append("executor.start()")
                self.paused = False

            def pause(self):
                self.calls.append("executor.pause()")
                self.paused = True

        class _FakeCapture:
            def __init__(self):
                self.closed = False

            def connected(self):
                return not self.closed

            def close(self):
                self.closed = True

        class _FakeDeviceManager:
            def __init__(self, capture):
                self.capture_method = capture

        tab = MonitorTab.__new__(MonitorTab)
        task = _FakeTask()
        executor = _FakeExecutor()
        capture = _FakeCapture()
        device_manager = _FakeDeviceManager(capture)
        tab._task = lambda: task
        tab.executor = executor
        tab._update_data = lambda: None
        tab._guide_dialog = _Guide()
        tab._guide_stage = None
        tab._guide_seen_active = False
        tab._guide_seen_progress = False
        import ok
        old = getattr(ok.og, "device_manager", None)
        ok.og.device_manager = device_manager
        self.addCleanup(lambda: setattr(ok.og, "device_manager", old))
        return tab, task, executor, capture

    def test_pause_running_task_pauses_it(self):
        """第二栏【暂停】= 框架 pause_clicked：task.pause()（可无损恢复）。

        2026-11-07 对齐框架 TaskCard：暂停改用 task.pause()，
        不再 disable（disable 后恢复只能重跑 run()）。
        """
        tab, task, executor, _ = self._tab()
        task.enabled = True
        task.running = True
        tab.toggle_auto_training()
        self.assertIn("pause", task.calls)
        self.assertNotIn("disable", task.calls)
        self.assertTrue(task.paused)
        # 执行器没被碰
        self.assertEqual(executor.calls, [])

    def test_pause_auto_training_does_not_touch_executor(self):
        """第二栏【暂停】不能暂停/唤醒执行器（那是第一栏的语义）。"""
        tab, task, executor, _ = self._tab()
        executor.paused = False
        task.enabled = True
        task.running = True
        tab.toggle_auto_training()
        self.assertFalse(executor.paused)
        self.assertEqual(executor.calls, [])

    def test_stop_disables_task_without_waking_executor(self):
        """第二栏【■】只停这一个任务：`disable()` + 清暂停标志，**不调 unpause()**。

        `task.unpause()` 的实体是 `executor.start()`，会唤醒快速比赛这类
        `_enabled: true` 的触发任务（2026-11-17 用户复现：只按第一栏【启动】，
        鼠标被快速比赛拽走）。执行器归第一栏，这里一概不碰。
        """
        tab, task, executor, _ = self._tab()
        task.enabled = True
        task.running = True
        task._paused = True
        tab.stop_auto_training()
        self.assertIn("disable", task.calls)
        self.assertNotIn("unpause", task.calls)
        self.assertFalse(task.enabled)
        self.assertFalse(task.paused)
        self.assertEqual(executor.calls, [])
        self.assertEqual(task.config["指定队长"], "")

    def _fake_app(self, starting=False):
        """给 `og.app.start_controller` 换成一个只记账的假货。"""
        import ok

        calls = []

        class _Controller:
            def __init__(self):
                self.starting = starting

            def start(self, task=None):
                calls.append(("start", task))

        class _App:
            def __init__(self):
                self.start_controller = _Controller()

        app = _App()
        old = getattr(ok.og, "app", None)
        ok.og.app = app
        self.addCleanup(lambda: setattr(ok.og, "app", old))
        app.calls = calls
        return app

    def test_start_auto_training_opens_guide_then_starts_from_dialog(self):
        """点【开始】先弹引导弹窗；点弹窗【开始】才 `start_controller.start(task)`。

        2026-12-30 新开局流程：用户先在游戏里走到「选择队友」页配好队伍，
        再切回来点弹窗【开始】；弹窗先停在「正在识别队长和流派…」，
        写回下拉/进入流程后自动关闭（不再有笔记/器材引导页）。
        """
        tab, task, executor, capture = self._tab(connected=False)
        capture.close()          # 模拟已断开
        app = self._fake_app()
        tab.toggle_auto_training()
        # 还没启动，只弹了引导（初始阶段 team）
        self.assertEqual(app.calls, [])
        self.assertTrue(tab._guide_dialog.isVisible())
        self.assertEqual(tab._guide_dialog.stage, "team")
        self.assertEqual(tab._guide_stage, "team")
        # 点弹窗【开始】→ 真正启动任务，弹窗不关，先停在「正在识别队长和流派…」
        tab._on_guide_start()
        self.assertEqual(len(app.calls), 1)
        self.assertIs(app.calls[0][1], task)
        self.assertNotIn("enable", task.calls)
        self.assertFalse(task.enabled)
        self.assertTrue(tab._guide_dialog.isVisible())
        self.assertEqual(tab._guide_dialog.stage, "recognizing")
        self.assertEqual(tab._guide_stage, "recognizing")

        # 任务推进到笔记/器材流程页 → 不再切引导页，直接关闭弹窗
        tab._sync_guide({"action": "准备页 · note_select", "prep_wait": "选择笔记"})
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertIsNone(tab._guide_stage)

    def test_guide_cancel_does_not_start(self):
        tab, task, executor, capture = self._tab(connected=False)
        app = self._fake_app()
        tab.toggle_auto_training()
        tab._on_guide_cancel()
        self.assertFalse(tab._guide_dialog.isVisible())
        self.assertEqual(app.calls, [])
        self.assertEqual(executor.calls, [])

    def test_guide_start_refused_while_previous_run_stopping(self):
        """停止后旧 run 还在收尾时点【开始】：不调 start_controller，别让旧 run 复活。"""
        tab, task, executor, capture = self._tab(connected=False)
        task.running = True
        app = self._fake_app()
        tab.toggle_auto_training()
        tab._on_guide_start()
        self.assertEqual(app.calls, [])
        self.assertFalse(tab._guide_dialog.isVisible())

    def test_stop_closes_guide_dialog(self):
        tab, task, executor, capture = self._tab()
        tab.toggle_auto_training()
        self.assertTrue(tab._guide_dialog.isVisible())
        tab.stop_auto_training()
        self.assertFalse(tab._guide_dialog.isVisible())

    def test_switch_captain_keeps_score_stop_state(self):
        """换队长要**保留**「刷到目标分」的勾选和目标分（用户 2026-11-08 口径）。

        这两项是**配置键**（落盘），换队长只改 `指定队长`，设置不会被抹掉。
        """
        from src.ui.MonitorTab import MonitorTab

        class _FakeTask:
            def __init__(self):
                self.config = {"指定队长": "望月透", "刷到目标分": False, "目标分": 0,
                               "队长下拉选择": "望月透"}

            def reset_style(self):
                pass

        tab = MonitorTab.__new__(MonitorTab)
        task = _FakeTask()
        tab._task = lambda: task
        tab._update_data = lambda: None
        tab._view = None
        tab.set_score_stop(True)        # 勾上（目标分还没填）
        tab.set_score_target(8000)      # 填 8000
        self.assertTrue(task.config["刷到目标分"])
        self.assertEqual(task.config["目标分"], 8000)
        tab.set_captain("近江奏")        # 换队长
        self.assertTrue(task.config["刷到目标分"])              # 勾选保留
        self.assertEqual(task.config["目标分"], 8000)           # 目标分保留
        self.assertEqual(task.config["指定队长"], "近江奏")

    def test_score_stop_without_captain_waits_for_calendar(self):
        """没指定队长勾「刷到目标分」→ **允许**，开局沿用游戏恢复的队长。

        用户 2026-12-13 口径：不勾队长 = 不指定；开局沿用游戏恢复的队长
        读位置/评分，**不回写**「指定队长」。
        """
        from unittest import mock
        from src.ui.MonitorTab import MonitorTab

        class _FakeTask:
            def __init__(self):
                self.config = {"指定队长": "", "刷到目标分": False, "目标分": 0}

        tab = MonitorTab.__new__(MonitorTab)
        task = _FakeTask()
        tab._task = lambda: task
        tab._update_data = lambda: None
        tab._view = None
        with mock.patch("ok.core.notifications.alert_error") as alert_error, \
                mock.patch("ok.core.notifications.alert_info") as alert_info:
            tab.set_score_stop(True)
        self.assertTrue(task.config["刷到目标分"])        # 允许勾上
        alert_error.assert_not_called()
        self.assertEqual(alert_info.call_count, 1)
        self.assertIn("游戏恢复的队长", alert_info.call_args[0][0])

    def test_notify_never_raises(self):
        """提示通道炸了也不能连累主流程（比如没 QApplication 的 headless 场景）。"""
        from unittest import mock
        from src.ui.MonitorTab import MonitorTab

        with mock.patch("ok.core.notifications.alert_error",
                        side_effect=RuntimeError("no gui")):
            MonitorTab._notify("随便一句话", error=True)   # 不抛异常即通过

    def test_disconnect_second_bar_text_resets_immediately(self):
        """断开后第二栏**立刻**回到【开始】，不等任务线程收尾。

        `_active_of` 的判据是 `enabled`（同步生效）—— disable 后立刻为假，
        `running` 的滞后不影响按钮文案。
        2026-11-07：暂停态（enabled+paused）也算 active（显示【暂停】），
        恢复与停止都由按钮语义处理。
        """
        from src.ui.MonitorTab import MonitorTab

        class _Task:
            enabled = False
            running = False
            paused = False

        tab = MonitorTab.__new__(MonitorTab)
        # 模拟「刚 disable、任务线程还没收尾」的中间态
        task = _Task()
        task.enabled = False
        task.running = True
        self.assertFalse(MonitorTab._active_of(task))
        # 真在跑：enabled 为真即 active（暂停态也算）
        task.enabled = True
        task.running = True
        self.assertTrue(MonitorTab._active_of(task))
        # 暂停态（enabled + paused）也算已启动
        task.paused = True
        self.assertTrue(MonitorTab._active_of(task))
        # 只排队没跑
        task.enabled = True
        task.running = False
        self.assertTrue(MonitorTab._active_of(task))

    def test_connect_does_not_disable_training(self):
        """第一栏【启动】不会停训练任务（它的语义是接入+开跑）。"""
        tab, task, executor, _ = self._tab()
        task.enabled = True
        task.running = True
        tab.toggle_auto_training()    # 第二栏暂停（pause，非 disable）
        self.assertIn("pause", task.calls)
        self.assertNotIn("disable", task.calls)


class MonitorExecutorLifecycle(unittest.TestCase):
    """执行器（`og.executor`）= 唯一运行基础，只有第一栏能动（用户 2026-11-02 口径）。

    - 第一栏【开始/暂停】= `executor.paused` ? pause() : start_controller.start()
      —— 2026-11-09 起与起始页【开始(F9)】完全一致，不再管连接/截图会话/任务；
    - 第二栏【开始/暂停】走 `start_controller` / `task.pause()`。
    """

    def _tab(self, paused=True):
        from src.ui.MonitorTab import MonitorTab

        class _FakeExecutor:
            def __init__(self):
                self.paused = paused
                self.calls = []

            def start(self):
                self.calls.append("start")
                self.paused = False

            def pause(self):
                self.calls.append("pause")
                self.paused = True

        class _FakeTask:
            def __init__(self, name):
                self.name = name
                self.enabled = False
                self.running = False
                self.paused = False        # 框架 task.pause() 的挂起态
                self.executor = executor   # 框架 Task.unpause() 会联动 executor.start()
                self.calls = []

            def enable(self):
                self.calls.append("enable")
                self.enabled = True

            def disable(self):
                self.calls.append("disable")
                self.enabled = False
                self.running = False

            def pause(self):
                # 框架 TaskCard.pause_clicked：task.pause()
                self.calls.append("pause")
                self.paused = True

            def unpause(self):
                # 框架 Task.unpause() 实体：_paused=False + executor.start()
                self.calls.append("unpause")
                self.paused = False
                self.executor.start()

        executor = _FakeExecutor()
        tab = MonitorTab.__new__(MonitorTab)
        quick, train = _FakeTask("试炼赛"), _FakeTask("自动训练")
        tab._task = lambda: train
        tab._task_by_name = lambda name: quick if name == "TrialTask" else None
        tab._update_data = lambda: None
        tab.executor = executor
        return tab, quick, train, executor

    def test_pause_auto_training_never_pauses_executor(self):
        """第二栏【暂停】= task.pause()，执行器不被暂停（关执行器归第一栏）。"""
        tab, quick, train, executor = self._tab(paused=False)
        train.enabled, train.running = True, True
        tab.toggle_auto_training()
        self.assertIn("pause", train.calls)
        self.assertEqual(executor.calls, [])
        self.assertFalse(executor.paused)

    def test_auto_training_wakes_paused_executor(self):
        """第二栏【开始】（任务已暂停态）→ task.unpause() 恢复。

        框架 TaskCard.start_clicked 第一分支：enabled 且 paused → unpause。
        unpause 实体含 executor.start()，执行器会被唤醒 —— 这是框架口径。
        """
        tab, quick, train, executor = self._tab(paused=True)
        train.enabled = True
        train.paused = True
        tab.toggle_auto_training()
        self.assertIn("unpause", train.calls)
        self.assertEqual(executor.calls, ["start"])

    def test_card_button_stops_active_task_without_touching_executor(self):
        """赛事卡【停止】= task.disable()，执行器不动（停止归这个任务自己）。"""
        from src.ui.MonitorTab import MonitorTab

        tab, trial, _, executor = self._tab()
        trial.enabled = True
        tab.toggle_trial()
        self.assertEqual(trial.calls, ["disable"])
        self.assertEqual(executor.calls, [])
        # disable 后按钮立即回【开始】：running 残留不算 active
        trial.running = True
        self.assertFalse(MonitorTab._task_active(trial))

    def test_card_button_does_not_restart_while_stopping(self):
        """刚 disable、线程还没退出（enabled=False, running=True）→ 不重新启动。"""
        tab, trial, _, _ = self._tab()
        trial.enabled = False
        trial.running = True
        notes = []
        tab._notify = lambda msg, error=False: notes.append(msg)
        tab.toggle_trial()
        self.assertEqual(notes, ["满星通关正在停止，等任务线程退出再点"])
        self.assertEqual(trial.calls, [])

    def test_card_button_ignores_click_while_start_controller_is_starting(self):
        """启动流程还没结束：不再排队一个 start（否则停止会被后一个启动覆盖）。"""
        import ok

        tab, _, _, _ = self._tab()

        class _Cup:
            enabled = False
            running = False
            calls = []

            def disable(self):
                self.calls.append("disable")

        cup = _Cup()
        tab._task_by_name = lambda name: cup if name == "NationalCupTask" else None
        notes = []
        tab._notify = lambda msg, error=False: notes.append(msg)

        class _App:
            class start_controller:
                starting = True
                calls = []

                @classmethod
                def start(cls, task=None):
                    cls.calls.append(task)

        old = getattr(ok.og, "app", None)
        ok.og.app = _App()
        self.addCleanup(lambda: setattr(ok.og, "app", old))

        tab.toggle_national_cup()
        self.assertEqual(notes, ["正在连接游戏，稍等再点开始"])
        self.assertEqual(_App.start_controller.calls, [])
        self.assertEqual(cup.calls, [])

    def test_national_cup_button_starts_when_idle(self):
        """赛事卡【开始】：没启用时交给 start_controller，不自己 enable。"""
        import ok

        tab, _, _, executor = self._tab()

        class _Cup:
            enabled = False
            running = False
            calls = []

            def disable(self):
                self.calls.append("disable")

        cup = _Cup()
        tab._task_by_name = lambda name: cup if name == "NationalCupTask" else None

        class _App:
            class start_controller:
                calls = []

                @classmethod
                def start(cls, task=None):
                    cls.calls.append(task)

        old = getattr(ok.og, "app", None)
        ok.og.app = _App()
        self.addCleanup(lambda: setattr(ok.og, "app", old))

        tab.toggle_national_cup()
        self.assertEqual(_App.start_controller.calls, [cup])
        self.assertEqual(cup.calls, [])
        self.assertEqual(executor.calls, [])


class MonitorButtons(unittest.TestCase):
    """监控页按钮职责（2026-11-09 用户口径）。

    - 队长栏【开始/暂停】= 只 enable/disable 自动训练任务；
    - 不碰执行器/截图会话；「接入中」也不归它显示。
    - 旧「连接」第一栏已在 v4 布局删除（2026-12-08）：3.0 顶栏 run bar 已覆盖。
    """

    def _view(self):
        import json
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from src.ui.MonitorTab import MonitorActions
        from src.ui.monitor_kit_view import MonitorKitView
        from src.tasks.training import roster
        from src.tasks.training.strategy import styles

        app = QApplication.instance() or QApplication([])
        groups = {}
        for name, style in roster.style_by_name().items():
            groups.setdefault(style, []).append(name)
        order = ["训练流", "商店流", "扭蛋流", "小游戏流"]
        caps = {k: sorted(groups[k]) for k in order if k in groups}
        layout_path = os.path.join("configs", "monitor_layout.json")
        if not os.path.exists(layout_path):
            self.skipTest("本机没有 configs/monitor_layout.json（configs/ 不进仓库）")
        with open(layout_path, encoding="utf-8") as f:
            layout = json.load(f)

        class _Actions(MonitorActions):
            def __init__(self):
                self.log = []

            def toggle_connection(self):
                self.log.append("connection")

            def toggle_auto_training(self):
                self.log.append("training")

            def stop_auto_training(self):
                self.log.append("stop")

            def toggle_trial(self):
                self.log.append("trial")

            def toggle_national_cup(self):
                self.log.append("national_cup")

            def set_captain(self, name, memory=""):
                self.log.append(("captain", name))
                if memory:
                    self.log.append(("captain_memory", memory))

            def set_style(self, name):
                self.log.append(("style", name))

            def set_auto_save(self, enabled):
                self.log.append(("auto_save", enabled))

            def set_score_target(self, target):
                self.log.append(("target", target))

            def set_lazy_mode(self, enabled):
                self.log.append(("lazy_mode", bool(enabled)))

            def set_training_code(self, value):
                self.log.append(("training_code", value))

        actions = _Actions()
        return MonitorKitView(layout, actions, captains=caps,
                              style_options=list(styles.MONITOR_STYLE_OPTIONS)), actions

    @staticmethod
    def _data(**over):
        """一份最小可用数据（键名 = MonitorTab._collect 的键）。"""
        data = {"captain": "", "connected": False, "paused": True,
                "training_running": False, "training_active": False,
                "training_enabled": False}
        data.update(over)
        return data

    def test_second_bar_is_start_pause(self):
        view, _ = self._view()
        self.assertEqual(view._btn_train.text(), "开始")
        view.update_data(self._data(training_active=True))
        self.assertEqual(view._btn_train.text(), "暂停")

    def test_card_buttons_show_stop_while_active(self):
        """赛事卡动作按钮：任务已启动（enabled 含排队）→ 【停止】，结束回【开始】。

        之前按钮文案写死在布局里，任务在跑也一直显示【开始】，
        和实际生效状态对不上（2026-12-04 用户反馈）。
        """
        view, actions = self._view()
        self.assertTrue(view._action_buttons, "当前布局里应该有动作按钮")
        for action in ("national_cup", "trial"):
            if action not in view._action_buttons:
                continue
            btn, _ = view._action_buttons[action]
            view.update_data(self._data(**{f"{action}_active": False}))
            self.assertEqual(btn.text(), "开始")
            view.update_data(self._data(**{f"{action}_active": True}))
            self.assertEqual(btn.text(), "停止")
            btn.click()
            self.assertIn(action, actions.log)
            view.update_data(self._data(**{f"{action}_active": False}))
            self.assertEqual(btn.text(), "开始")

    def test_captain_combo_enabled_after_style_selected(self):
        """没有勾选框了：未选流派 → 队长下拉禁用；选了流派 → 下拉可用。"""
        view, _ = self._view()
        self.assertFalse(hasattr(view, "_captain_check"))
        self.assertFalse(view._captain_combo.isEnabled())
        view.update_data(self._data(style_choice="训练流"))
        self.assertTrue(view._captain_combo.isEnabled())
        view.update_data(self._data(captain="真崎辉世", style_choice="训练流"))
        self.assertTrue(view._captain_combo.isEnabled())
        self.assertEqual(view._combo_name(), "真崎辉世")

    def test_captain_combo_only_lists_current_style(self):
        """队长下拉只列所选流派的角色。"""
        view, _ = self._view()
        view.update_data(self._data(style_choice="训练流", captain="真崎辉世"))
        names = {view._captain_combo.itemData(i)
                 for i in range(view._captain_combo.count())}
        self.assertIn("真崎辉世", names)
        self.assertNotIn("野上泷", names)

    def test_style_change_keeps_captain_selection(self):
        """4 带 1：流派与队长解耦，改流派不清已选队长。"""
        view, actions = self._view()
        view.update_data(self._data(style_choice="训练流", captain="真崎辉世"))
        self.assertEqual(view._combo_name(), "真崎辉世")
        actions.log.clear()
        view._style_combo.setCurrentIndex(view._style_combo.findData("扭蛋流"))
        self.assertIn(("style", "扭蛋流"), actions.log)
        self.assertNotIn(("captain", ""), actions.log)
        self.assertEqual(view._combo_name(), "真崎辉世")
        self.assertEqual(view._style_combo.currentData(), "扭蛋流")

    def test_captain_outside_style_still_shown_after_readback(self):
        """4 带 1：队长（野上泷·扭蛋流）可以不属于当前流派（商店流），下拉仍要显示。"""
        view, _ = self._view()
        view.update_data(self._data(style_choice="商店流", captain="野上泷"))
        self.assertEqual(view._style_combo.currentData(), "商店流")
        self.assertEqual(view._combo_name(), "野上泷")

    def test_style_combo_syncs_and_emits_immediately(self):
        """流派下拉：按配置回填；用户改 → 立即回调 set_style（2026-11-23）。"""
        view, actions = self._view()
        view.update_data(self._data(style_choice="扭蛋流"))
        self.assertEqual(view._style_combo.currentData(), "扭蛋流")
        view._style_combo.setCurrentIndex(view._style_combo.findData("商店流"))
        self.assertIn(("style", "商店流"), actions.log)

    def test_first_bar_labels_renamed_and_minigame_hidden(self):
        """2026-12-30：去掉「指定流派 / 指定队长」文字标签；「连续刷至」改名；
        流派下拉隐藏「小游戏流」（两个下拉框保留）。"""
        from PySide6.QtWidgets import QCheckBox, QLabel
        from src.tasks.training.strategy import styles
        view, _ = self._view()
        labels = ([w.text() for w in view.findChildren(QLabel)]
                  + [w.text() for w in view.findChildren(QCheckBox)])
        self.assertNotIn("指定流派", labels)
        self.assertNotIn("指定队长", labels)
        self.assertEqual(view._check_score_stop.text(), "连续刷至")
        options = [view._style_combo.itemData(i)
                   for i in range(view._style_combo.count())]
        self.assertEqual(options, ["训练流", "商店流", "扭蛋流"])
        self.assertNotIn("小游戏流", options)
        self.assertEqual(tuple(styles.MONITOR_STYLE_OPTIONS),
                         ("训练流", "商店流", "扭蛋流"))

    def test_prep_card_has_lazy_switch_and_training_code(self):
        """「准备与扭蛋」卡：训练剧本下拉默认雪原越冬且排最上；懒鬼开关默认关放最后；
        下拉高度不超出固定行高（否则底部被裁）。"""
        from PySide6.QtWidgets import QLabel
        view, actions = self._view()
        self.assertIsNotNone(view._switch_lazy)
        self.assertFalse(view._switch_lazy.isChecked())
        self.assertEqual(
            [view._combo_training_code.itemData(i)
             for i in range(view._combo_training_code.count())],
            ["雪原越冬", "东部大师"])
        self.assertEqual(view._combo_training_code.currentData(), "雪原越冬")
        combo_row = view._combo_training_code.parentWidget()
        self.assertGreaterEqual(combo_row.maximumHeight(),
                                view._combo_training_code.sizeHint().height())
        card = view._combo_training_code.parentWidget().parentWidget()
        texts = [w.text() for w in card.findChildren(QLabel)]
        self.assertIn("训练剧本", texts)
        self.assertLess(texts.index("训练剧本"), texts.index("购买球员位置"))
        self.assertLess(texts.index("购买球员位置"), texts.index("懒鬼模式"))
        # 懒鬼开关切换 → 回调 set_lazy_mode
        view._switch_lazy.setChecked(True)
        self.assertIn(("lazy_mode", True), actions.log)
        view._switch_lazy.setChecked(False)
        self.assertIn(("lazy_mode", False), actions.log)
        # 训练剧本下拉切换 → 回调 set_training_code
        actions.log.clear()
        view._combo_training_code.setCurrentIndex(
            view._combo_training_code.findData("东部大师"))
        self.assertIn(("training_code", "东部大师"), actions.log)

    def test_training_code_locked_while_running(self):
        view, actions = self._view()
        view.update_data(self._data(training_code="雪原越冬",
                                    training_locked=False))
        self.assertTrue(view._combo_training_code.isEnabled())
        view.update_data(self._data(training_code="雪原越冬",
                                    training_locked=True))
        self.assertFalse(view._combo_training_code.isEnabled())
        view.update_data(self._data(training_code="雪原越冬",
                                    training_locked=False))
        self.assertTrue(view._combo_training_code.isEnabled())

    def test_lazy_switch_defaults_off_in_data(self):
        view, _ = self._view()
        view.update_data(self._data(lazy_mode=False))
        self.assertFalse(view._switch_lazy.isChecked())
        view.update_data(self._data(lazy_mode=True))
        self.assertTrue(view._switch_lazy.isChecked())

    def test_auto_save_switch_defaults_on_and_saves(self):
        """赛事卡第一行「自动存图」：默认开，拨动写配置（落盘）。"""
        view, actions = self._view()
        view.update_data(self._data(auto_save=True))
        self.assertTrue(view._switch_auto_save.isChecked())
        view._switch_auto_save.setChecked(False)
        self.assertIn(("auto_save", False), actions.log)

    def test_score_target_editable_without_check(self):
        """目标分输入框始终可编辑：允许先填分、后勾「刷到目标分」。"""
        view, _ = self._view()
        self.assertTrue(view._edit_target.isEnabled())
        view.update_data(self._data(score_stop=False, score_target=""))
        self.assertTrue(view._edit_target.isEnabled())

    def test_score_target_saved_while_typing(self):
        """打字停 0.5 秒就落盘，不用等输入框失焦。"""
        view, actions = self._view()
        view._edit_target.setText("8000")
        view._on_target_typed("8000")
        view._target_timer.timeout.emit()
        self.assertIn(("target", 8000), actions.log)

    def test_second_bar_queued_is_still_start(self):
        """只是排上队（enabled 但没 running）不算在跑 —— 按钮显示【开始】。

        旧判据 `running or enabled` 会让用户点完【开始】就看到【暂停】，
        但其实一帧都还没跑（执行器可能还停着）。
        """
        view, _ = self._view()
        view.update_data(self._data(training_running=True, training_active=False))
        self.assertEqual(view._btn_train.text(), "开始")

    def test_captain_combo_change_calls_set_captain(self):
        """下拉选队长 → 必须调 set_captain（写回配置）。"""
        view, actions = self._view()
        view.update_data(self._data(style_choice="扭蛋流"))
        actions.log.clear()
        idx = view._captain_combo.findData("野上泷")
        self.assertGreaterEqual(idx, 0)
        view._captain_combo.setCurrentIndex(idx)
        self.assertIn(("captain", "野上泷"), actions.log)

    def test_captain_combo_follows_config_readback(self):
        """流程从画面读回并写回下拉（指定流派/指定队长）→ 两个下拉同步显示。"""
        view, actions = self._view()
        view.update_data(self._data(style_choice="扭蛋流", captain=""))
        self.assertEqual(view._style_combo.currentData(), "扭蛋流")
        self.assertEqual(view._combo_name(), "")
        actions.log.clear()
        view.update_data(self._data(style_choice="扭蛋流", captain="野上泷"))
        self.assertEqual(view._combo_name(), "野上泷")
        self.assertEqual(actions.log, [])       # 回填不反写配置

    def test_sticky_keeps_last_value(self):
        """监控页展示用的「最后一拍好值」缓存：None 不覆盖，好值才更新。"""
        from src.ui.MonitorTab import MonitorTab
        tab = MonitorTab.__new__(MonitorTab)
        self.assertIsNone(tab._sticky("stamina", None))
        self.assertEqual(tab._sticky("stamina", 115), 115)
        self.assertEqual(tab._sticky("stamina", None), 115)   # 漏读一拍 → 不闪「—」
        self.assertEqual(tab._sticky("stamina", 96), 96)      # 真读到了 → 跟新
        self.assertEqual(tab._sticky("stamina", None), 96)

    def test_second_bar_icon_is_pause_not_stop(self):
        """第二栏文案是【暂停】，图标就该是 ‖；用 ■ 语义对不上。"""
        view, _ = self._view()
        view.update_data(self._data(training_active=False))
        self.assertEqual(view._btn_train._icon_source, "play")
        view.update_data(self._data(training_active=True))
        self.assertEqual(view._btn_train._icon_source, "pause")

    def test_second_bar_stop_button_exists_icon_only(self):
        """【■】是**纯图标**按钮（用户 2026-11-10 口径）：无文字、方形、有图标。"""
        view, _ = self._view()
        btn = view._btn_stop
        self.assertIsNotNone(btn)
        self.assertEqual(btn.text(), "")
        self.assertEqual((btn.width(), btn.height()), (30, 30))
        self.assertEqual(btn._icon_source, "stop")

    def test_second_bar_stop_follows_task_enabled(self):
        """照框架 `TaskCard.update_buttons`：enabled 才有【■】，disabled 只剩【开始】。

        `enabled+paused`（挂起）也在 —— 框架那颗 Stop 一样在，点了是
        `disable()`（不调 `unpause()`，它会 `executor.start()`）。
        """
        view, _ = self._view()
        self.assertTrue(view._btn_stop.isHidden())          # 一开始没启用
        view.update_data(self._data(training_enabled=True, training_active=True))
        self.assertFalse(view._btn_stop.isHidden())
        view.update_data(self._data(training_enabled=True, training_paused=True))
        self.assertFalse(view._btn_stop.isHidden())
        view.update_data(self._data(training_enabled=False))
        self.assertTrue(view._btn_stop.isHidden())

    def test_second_bar_stop_click_calls_stop_action(self):
        """点【■】走 `stop_auto_training`（不是 `toggle_auto_training`）。"""
        view, actions = self._view()
        view.update_data(self._data(training_enabled=True, training_active=True))
        actions.log.clear()
        view._btn_stop.click()
        self.assertEqual(actions.log, ["stop"])

    def test_second_bar_stop_icon_is_actually_painted(self):
        """无文字按钮的坑：`minimumSizeHint` 不给死，qfw 把图标算到按钮外面。

        `PushButton.paintEvent` 的 x = 12 + (width - hint)/2，无文字 hint=106 →
        30px 按钮上 x = -26，画出来是**纯色白板**。2026-11-07 像素取证过，
        这里按像素钉住回归（`_IconButton` 钉死 hint=40 → 图标落在中间）。
        """
        view, _ = self._view()
        view.update_data(self._data(training_enabled=True, training_active=True))
        img = view._btn_stop.grab().toImage()
        white = sum(1 for x in range(img.width()) for y in range(img.height())
                    if all(c > 200 for c in img.pixelColor(x, y).getRgb()[:3]))
        self.assertGreater(white, 20, "图标没画出来（一片纯色按钮底）")


class StartupPage(unittest.TestCase):
    """启动默认页：3.0 的 MainWindow 方法叫 switch_to，不是旧版 switchTo。"""

    def test_select_on_startup_uses_switch_to(self):
        from unittest import mock

        import src.ui.MonitorTab as mod

        calls = []

        class _Win:
            shown = True

            def switch_to(self, widget):
                calls.append(widget)

        tab = mod.MonitorTab.__new__(mod.MonitorTab)
        tab._started_selected = False
        with mock.patch.object(mod.og, "main_window", _Win(), create=True):
            tab._select_on_startup()
        self.assertEqual(calls, [tab])
        self.assertTrue(tab._started_selected)


class ThemeSelect(unittest.TestCase):
    """「请选择一个题材」三选一：**优先红色**，都一样就选中间。

    用户口径（2026-11-02，第三次修正为准）：
    - 有一张是**红字**（粉/洋红也算）→ 选它（天赋卡就是红的）；
    - 颜色都一样（三张全白，或三张**全红**）→ 选中间那张。
    判据**不是**「哪张跟别人不一样」，所以下面专门测「全红 → 中间」这条。
    """

    W, H = 1549, 871
    TAGS = [("#悬疑", 345), ("#治愈", 728), ("#爽文", 1111)]
    Y, TH, TW = 320, 42, 90

    def _frame(self, warm=()):
        """标题 + 三张卡 + 确定；`warm` 里列出的下标用**红字**（色相 0），其余白字。"""
        frame = np.zeros((self.H, self.W, 3), dtype=np.uint8)
        frame[:] = (200, 200, 200)                     # 浅灰底（低饱和，不进颜色统计）
        for idx, (_name, x) in enumerate(self.TAGS):
            roi = frame[self.Y:self.Y + self.TH, x:x + self.TW]
            roi[:] = (250, 180, 120) if idx in warm else (250, 250, 250)   # BGR 蓝底 / 白底
            # 文字像素：占框内约三成（模拟笔画），暖色卡用纯红
            band = frame[self.Y + 8:self.Y + self.TH - 8, x + 6:x + self.TW - 6]
            band[:, :] = (40, 40, 220) if idx in warm else (255, 255, 255)
        return frame

    def _texts(self, confirm=True):
        texts = [box(663, 122, "请选择一个题材", 221, 38)]
        texts += [box(x, self.Y, name, self.TW, self.TH) for name, x in self.TAGS]
        if confirm:
            texts.append(box(729, 743, "确定", 83, 46))
        return texts

    @staticmethod
    def _handler():
        from src.tasks.training.handlers import HANDLERS
        return next(h for h in HANDLERS if h.__name__ == "handle_theme_select")

    def test_unique_red_tag_wins(self):
        """只有第 3 张是红字 → 选它（不按位置、不看光标）。"""
        frame = self._frame(warm=(2,))
        texts = self._texts()
        task = DryRunTask(frame, texts)
        self.assertTrue(self._handler()(task, texts))
        clicks = [a for a in task.actions if a[0] == "click"]
        self.assertEqual(len(clicks), 1)
        self.assertAlmostEqual(clicks[0][1], 1111 + self.TW / 2, delta=3)
        self.assertTrue(any("选「#爽文」" in m for m in task.logs))
        self.assertTrue(any("唯一红字" in m for m in task.logs))

    def test_all_same_color_picks_middle(self):
        """三张全白（占比 0.00）→ 中间那张。"""
        task = DryRunTask(self._frame(), self._texts())
        self.assertTrue(self._handler()(task, self._texts()))
        clicks = [a for a in task.actions if a[0] == "click"]
        self.assertEqual(len(clicks), 1)
        self.assertAlmostEqual(clicks[0][1], 728 + self.TW / 2, delta=3)
        self.assertTrue(any("选「#治愈」" in m for m in task.logs))
        self.assertTrue(any("没有红字" in m for m in task.logs))

    def test_all_red_picks_middle(self):
        """三张**全是红字**（2026-11-02 第二次实报）→ 同色，仍选中间。"""
        frame = self._frame(warm=(0, 1, 2))
        texts = self._texts()
        task = DryRunTask(frame, texts)
        self.assertTrue(self._handler()(task, texts))
        clicks = [a for a in task.actions if a[0] == "click"]
        self.assertEqual(len(clicks), 1)
        self.assertAlmostEqual(clicks[0][1], 728 + self.TW / 2, delta=3)
        self.assertTrue(any("选「#治愈」" in m for m in task.logs))
        self.assertTrue(any("三张都红" in m for m in task.logs))


class StartablePages(unittest.TestCase):
    """`is_startable`：MCP 中途接手时允许「就地开始」的页面白名单。

    2026-11-02 实跑：游戏停在「WARD文档」汇报页，`reset_to_start()` 回大厅失败、
    这页又不在白名单 → 返回 False，整轮起不来（`logs/mcp/1798afc...`）。
    """

    def test_writing_event_pages_are_startable(self):
        for texts in (
            [box(663, 122, "请选择一个题材", 221, 38), box(729, 743, "确定", 83, 46)],
            [box(110, 98, "WARD文档", 179, 43), box(155, 183, "收集到的idea", 200, 38),
             box(1179, 687, "交稿", 75, 43)],
        ):
            task = FakeTask(texts)
            self.assertTrue(task.is_startable(texts))

    def test_match_page_is_not_startable(self):
        """比赛内部仍然不行：盲点返回会毁局。"""
        task = FakeTask([box(400, 850, "VS", 90, 40), box(300, 60, "比分", 200, 40)])
        self.assertFalse(task.is_startable(task._texts))

    def test_event_pages_without_back_are_startable(self):
        """2026-12-10：这两页都没有返回入口，但 handler 能处理，就地开始。

        - 跑团丢骰子的投掷页（`handle_trpg_dice`）；
        - 另一个角色事件的台词二选一「答应她们 / 拒绝她们」（`handle_event_choice`）。
        停在这两页上开跑时 `recover_to_lobby` 必然失败（无返回控件），
        不加白名单会直接 `recover_failed` → 整轮起不来。
        """
        for texts in (
            [box(870, 316, "目标点数", 181, 54), box(907, 933, "投掷", 98, 54)],
            [box(847, 399, "答应她们", 227, 67), box(849, 541, "拒绝她们", 221, 63)],
        ):
            task = FakeTask(texts)
            self.assertTrue(task.is_startable(texts))

    def test_training_start_transition_is_startable(self):
        """「训练开始」大字过场（2026-12-28）：开局撞上这 1~2 秒过场时，
        recover_to_lobby 会空点 8 轮并落 recover_failed（logs/pre 实证）。"""
        task = FakeTask([box(394, 305, "训练开始", 804, 286)])
        self.assertTrue(task.is_startable(task._texts))


class ManuscriptSubmit(unittest.TestCase):
    """「WARD文档」汇报页（写小说事件的收尾）：点右下角「交稿」。

    2026-11-02 用户截图：左栏「收集到的idea」列着这次用到的标签
    （#权谋 / #治愈 / #读心术），右侧是正文，右下角黄色「交稿」。
    """

    def _texts(self):
        return [
            box(110, 98, "WARD文档", 179, 43),
            box(1301, 99, "跳过", 111, 40),
            box(155, 183, "收集到的idea", 200, 38),
            box(207, 256, "#权谋", 95, 48),
            box(466, 176, "生死决斗的过程中，哈涅塔意外觉醒了“抽卡系统”", 907, 37),
            box(1179, 687, "交稿", 75, 43),
            box(224, 807, "WARD文档", 144, 34),      # 底部装饰，别被它带偏
        ]

    def test_clicks_submit(self):
        texts = self._texts()
        task = FakeTask(texts)
        self.assertTrue(task.handle_manuscript_submit(texts))
        self.assertTrue(any(a[0] == "click_box" and a[1] == "交稿" for a in task.actions))

    def test_needs_idea_column_not_just_title(self):
        """只有标题（页面淡入中间态 / 底部那个装饰）不算这页，避免误点。"""
        texts = [box(110, 98, "WARD文档", 179, 43), box(1179, 687, "交稿", 75, 43)]
        task = FakeTask(texts)
        self.assertFalse(task.handle_manuscript_submit(texts))
        self.assertEqual(task.actions, [])


class BoostSettle(unittest.TestCase):
    """加强训练（「球队经理的帮助」那页）：头一拍只观察，点完卡片等一会儿再点确定。

    用户 2026-11-02 实机反馈「每次都是两次空点击：第一下点卡片没点下去，
    然后又点了继续又没点中」——页面淡入那一拍就点，卡片还没吃到点击。
    """

    W, H = 1549, 871

    def _texts(self):
        return [
            box(60, 100, "球队经理的帮助", 300, 40),
            box(700, 60, "加强训练", 200, 40),
            box(300, 300, "100%", 120, 50), box(300, 420, "+24", 140, 70),
            box(1000, 300, "85%", 120, 50), box(1000, 420, "+78", 140, 70),
            box(729, 743, "确定", 83, 46),
        ]

    @staticmethod
    def _handler():
        from src.tasks.training.handlers import HANDLERS
        return next(h for h in HANDLERS if h.__name__ == "handle_boost_training")

    def test_first_tick_only_waits(self):
        frame = np.zeros((self.H, self.W, 3), dtype=np.uint8)
        texts = self._texts()
        task = DryRunTask(frame, texts)
        self.assertTrue(self._handler()(task, texts))
        self.assertEqual(task.actions, [])            # 淡入那一拍：一下都不点
        self.assertTrue(any("头一拍先不点" in m for m in task.logs))

    def test_second_tick_clicks_card_then_confirm(self):
        frame = np.zeros((self.H, self.W, 3), dtype=np.uint8)
        texts = self._texts()
        task = DryRunTask(frame, texts)
        handler = self._handler()
        handler(task, texts)                          # 第一拍：只等
        task.actions.clear()
        self.assertTrue(handler(task, texts))         # 第二拍：点卡片 + 确定
        kinds = [(a[0], a[1] if a[0] == "click_box" else a[1]) for a in task.actions]
        self.assertEqual(kinds[0][0], "click")        # 先点卡片
        self.assertIn("确定", [a[1] for a in task.actions if a[0] == "click_box"])
        self.assertGreaterEqual(len(task.actions), 2)

    def test_no_double_confirm(self):
        """点过确定之后的那一拍不能再点一次（2026-11-02 日志 22:34:51/52 连点两次）。"""
        frame = np.zeros((self.H, self.W, 3), dtype=np.uint8)
        texts = self._texts()
        task = DryRunTask(frame, texts)
        handler = self._handler()
        handler(task, texts)
        handler(task, texts)                          # 点卡片 + 确定
        task.actions.clear()
        self.assertTrue(handler(task, texts))         # 第三拍：页面还在 → 不重复点
        self.assertEqual(task.actions, [])


class SpeedEnsureGuard(unittest.TestCase):
    """倍速：判不出「这条横带里有没有倍速图标」时，一下都不许点。

    2026-11-02 23:41:34 实跑：炒股事件结束后回到训练日主界面，第一拍点了倍速
    一下，把正在跑的 3x 打成了 OFF，再补 3 下才回到 3x。
    根因：老判据「空心三角占比 ≥0.05 = 没到顶」在**没有图标**的画面上恒成立
    （实心 0.00 / 空心 1.00）。
    """

    W, H = 1549, 871
    STATE_DIR = os.path.join(ROOT, "logs", "topbar", "full_states")

    def _texts(self):
        return [box(30, 20, "第3周", 120, 40), box(200, 20, "星期四", 130, 40),
                box(380, 16, "130/130", 210, 53)]

    def _task(self, frame):
        task = DryRunTask(frame, self._texts())
        task.actions.clear()
        return task

    def _frame(self, name):
        path = os.path.join(self.STATE_DIR, name)
        if not os.path.exists(path):
            self.skipTest(f"缺少样本 {path}")
        return cv2.imread(path)

    def test_no_icon_no_click(self):
        """零帧：这条横带里什么都没有 → 判不了就不点。"""
        task = self._task(np.zeros((self.H, self.W, 3), dtype=np.uint8))
        self.assertFalse(task.ensure_speed(task._texts))
        self.assertEqual(task.actions, [])

    def test_stock_page_frame_no_click(self):
        """右上角是炒股页的金币徽章（就压在倍速图标的坐标旁）→ 不许点。"""
        task = self._task(self._frame("not_topbar_stock.png"))
        self.assertFalse(task.ensure_speed(task._texts))
        self.assertEqual(task.actions, [])

    def test_at_max_no_click(self):
        """3x 的真帧：已经到顶，不该再点。"""
        task = self._task(self._frame("full_0.png"))
        self.assertFalse(task.ensure_speed(task._texts))
        self.assertEqual(task.actions, [])

    def test_one_click_per_tick_when_not_at_max(self):
        """1x 的真帧：一拍只点一下（盲连点会把 3x 直接点回 1x）。"""
        task = self._task(self._frame("full_2.png"))
        self.assertTrue(task.ensure_speed(task._texts))
        self.assertEqual(len(task.actions), 1)
        self.assertEqual(task.actions[0][:1], ("click",))


class CookQualityCards(unittest.TestCase):
    """做饭食材三选一 + 品质卡排序（2026-11-03）。

    回归图（docs/shots/2026-11-03-cook-ingredient.png）只能证明「这张图被
    handle_ingredient_select 认领」，证明不了「选的是金卡」—— 决策必须用
    构造帧测（ENGINEERING §5：回归图管命中，这里管选哪张）。

    颜色取实机实测值（logs/live/cook_now.jpg）：蓝 103/121/197、
    紫 135/115/188、金 21/251/193（OpenCV 色相 0~180）。
    """

    H, W = 1080, 1920
    COLORS = {"蓝": (103, 121, 197), "紫": (135, 115, 188), "金": (21, 251, 193)}
    NAMES = ("隔夜饭", "菜市场的普通食材", "珍稀食材")

    def _frame(self, qualities):
        """三列品质色带（每列铺满标题框所在的那一条横带）。"""
        frame = np.zeros((self.H, self.W, 3), dtype=np.uint8)
        for cx, quality in zip((0.25, 0.50, 0.75), qualities):
            bgr = cv2.cvtColor(
                np.array(self.COLORS[quality], np.uint8).reshape(1, 1, 3),
                cv2.COLOR_HSV2BGR)[0, 0].tolist()
            x1, x2 = int(self.W * (cx - 0.06)), int(self.W * (cx + 0.06))
            frame[520:620, x1:x2] = bgr
        return frame

    def _texts(self):
        return [box(int(self.W * (0.25 + i * 0.25)) - 100, 540, name, 200, 60)
                for i, name in enumerate(self.NAMES)]

    def _task(self, qualities):
        return DryRunTask(self._frame(qualities), self._texts())

    def test_quality_read_from_title_bar(self):
        """标题条认品质：蓝/紫/金都要认对（名字 OCR 会截字，不能靠名字）。"""
        task = self._task(("蓝", "紫", "金"))
        cards = task.quality_cards(task._texts)
        self.assertEqual([c["quality"] for c in cards], ["蓝", "紫", "金"])

    def test_pick_gold_over_purple_over_blue(self):
        """默认顺序 金 > 紫 > 蓝：做饭页选最右的金卡（珍稀食材）。"""
        task = self._task(("蓝", "紫", "金"))
        pick, ordered = task.quality_card_order(task.quality_cards(task._texts))
        self.assertEqual(pick["name"], "珍稀食材")
        self.assertEqual([c["quality"] for c in ordered], ["金", "紫", "蓝"])

    def test_order_is_rainbow_gold_purple_blue(self):
        """未登记页面用 彩 > 金 > 紫 > 蓝（用户 2026-11-03 口径）。"""
        def card(quality, mates=0, x=0):
            return {"box": box(x, 0, quality), "name": quality,
                    "quality": quality, "mates": mates}
        cards = [card("蓝", x=100), card("紫", x=200),
                 card("彩", x=300), card("金", x=400)]
        from src.tasks.training.scoring import TrainingScoringMixin
        pick, ordered = TrainingScoringMixin.quality_card_order(cards)
        self.assertEqual([c["quality"] for c in ordered], ["彩", "金", "紫", "蓝"])

    def test_mates_break_quality_tie(self):
        """同品质比队友数：队友多的优先，有队友的优先于没队友的。"""
        def card(name, mates, x):
            return {"box": box(x, 0, name), "name": name,
                    "quality": "紫", "mates": mates}
        from src.tasks.training.scoring import TrainingScoringMixin
        pick, _ = TrainingScoringMixin.quality_card_order(
            [card("没队友", 0, 700), card("一队友", 1, 500), card("两队友", 2, 300)])
        self.assertEqual(pick["name"], "两队友")

    def test_handler_clicks_gold_then_confirm(self):
        """handler 的动作顺序：点金卡正文 → 点「确定」（2026-11-03 实机节奏）。"""
        texts = self._texts() + [box(700, 950, "确定", 110, 60)]
        texts.append(Box(x=600, y=130, width=280, height=50,
                         name="请选择要使用的食材"))
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertTrue(task.handle_ingredient_select(texts))
        kinds = [a[0] for a in task.actions]
        self.assertEqual(kinds, ["click", "click_box"])
        # 点的是最右那列（金卡）的卡片正文，而不是标题条
        self.assertGreater(task.actions[0][1], int(self.W * 0.70))
        self.assertEqual(task.actions[1][1], "确定")

    def test_wheel_clicks_once(self):
        """转盘（钓鱼啦！/ 开始做饭！共用）：只点一次，动画期间（8 秒内）不重复点。"""
        texts = [box(560, 20, "开始做饭！", 350, 100),
                 box(700, 780, "转一转", 120, 50)]
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertTrue(task.handle_spin_wheel(texts))
        self.assertEqual(len(task.actions), 1)
        self.assertTrue(task.handle_spin_wheel(texts))     # 动画中再进一拍
        self.assertEqual(len(task.actions), 1)             # 不许补点

    def test_wheel_ignores_lobby_entry(self):
        """大厅「玩法目录」里也有「转一转」入口，但那不在底部按钮带里 → 不许点。

        2026-11-03：判据从「只认文字」改成「底部居中那一条」，就是为这个。
        """
        texts = [box(600, 480, "转一转", 200, 60),      # cy≈0.48，卡片区
                 box(1100, 480, "赛事", 160, 60)]
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertFalse(task.handle_spin_wheel(texts))
        self.assertEqual(task.actions, [])

    def test_wheel_falls_back_on_known_title(self):
        """按钮没认出来时：已知转盘标题 + 固定坐标（两页实测同位置 0.5w/0.923h）。"""
        texts = [box(560, 20, "钓鱼啦！", 350, 100)]
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertTrue(task.handle_spin_wheel(texts))
        self.assertEqual(task.actions, [("click", int(task.width * 0.5),
                                         int(task.height * 0.923))])


class FavoriteDraw(unittest.TestCase):
    """天赋【最爱抽奖】（白神时久）的店铺三选一（用户 2026-12-04 截图）。

    截图：标题「请选择要前往的店铺」；三张竖卡 = 杂货铺(蓝/0 券) /
    百货商场(紫/5) / 玩偶店(金/10)，底部「确定」；顶栏抽奖券只有 5。
    卡片正文里有「商品」二字（会误挡 handle_unmarked_cards），所以专属
    handler 必须能认领这一页，并在买不起金卡时自动降一档。
    """

    H, W = 1080, 1920
    # 与做饭页同一套实机色值（logs/live/cook_now.jpg）
    COLORS = {"蓝": (103, 121, 197), "紫": (135, 115, 188), "金": (21, 251, 193)}
    NAMES = ("风格过时的杂货铺", "设计时尚的百货商场", "装修奢华的玩偶店")
    PRICES = (0, 5, 10)

    def _frame(self, qualities):
        """三列品质色带（每列铺满标题框所在的那一条横带）。"""
        frame = np.zeros((self.H, self.W, 3), dtype=np.uint8)
        for cx, quality in zip((0.25, 0.50, 0.75), qualities):
            bgr = cv2.cvtColor(
                np.array(self.COLORS[quality], np.uint8).reshape(1, 1, 3),
                cv2.COLOR_HSV2BGR)[0, 0].tolist()
            x1, x2 = int(self.W * (cx - 0.06)), int(self.W * (cx + 0.06))
            frame[520:620, x1:x2] = bgr
        return frame

    def _texts(self, title=True):
        texts = [box(int(self.W * (0.25 + i * 0.25)) - 100, 540, name, 200, 60)
                 for i, name in enumerate(self.NAMES)]
        texts += [box(int(self.W * (0.25 + i * 0.25)) - 20, 700, str(p), 40, 40)
                  for i, p in enumerate(self.PRICES)]
        # 中间卡片的正文（含「商品」二字）：不能影响品质卡判据
        texts.append(box(760, 640, "货架上是最近风靡的玩具，也许逛逛能够发现有趣的商品？", 400, 40))
        texts.append(box(700, 950, "确定", 110, 60))
        if title:
            texts.append(box(600, 130, "请选择要前往的店铺", 280, 50))
        return texts

    def test_picks_gold_then_confirm(self):
        """金卡（10 券）就是“品质优先”的第一选择：点卡正文 → 点确定。"""
        texts = self._texts()
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertTrue(task.handle_favorite_draw(texts))
        kinds = [a[0] for a in task.actions]
        self.assertEqual(kinds, ["click", "click_box"])
        self.assertGreater(task.actions[0][1], int(self.W * 0.70))   # 最右的金卡
        self.assertEqual(task.actions[1][1], "确定")

    def test_shared_gacha_banner_recalled_from_shop_cards(self):
        """2027-01-01 冬季实拍：页头变成和扭蛋页共用的「带来额外的扭蛋收益！」，
        靠三张商家卡名词根仍要认领这页并选金卡。"""
        texts = self._texts(title=False)
        texts.append(box(700, 130, "带来额外的扭蛋收益！", 360, 50))
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertTrue(task.favorite_draw_page(texts))
        self.assertTrue(task.handle_favorite_draw(texts))
        kinds = [a[0] for a in task.actions]
        self.assertEqual(kinds, ["click", "click_box"])
        self.assertGreater(task.actions[0][1], int(self.W * 0.70))
        self.assertEqual(task.actions[1][1], "确定")

    def test_real_gacha_page_with_same_banner_not_claimed(self):
        """同一句页头的真扭蛋页（卡名是属性效果）不能被最爱抽奖抢走。"""
        texts = [box(760, 130, "带来额外的扭蛋收益！", 400, 70),
                 box(480, 540, "意识增加+", 280, 60),
                 box(960, 540, "防守增加+", 280, 60),
                 box(1440, 540, "弹跳专注", 280, 60),
                 box(760, 950, "确定", 200, 60)]
        task = DryRunTask(self._frame(("紫", "紫", "紫")), texts)
        self.assertFalse(task.favorite_draw_page(texts))
        self.assertFalse(task.handle_favorite_draw(texts))
        self.assertEqual(task.actions, [])

    def test_split_title_row_uses_shop_titles_not_body_text(self):
        """2027-01-01 实拍坐标：中间商家卡标题 y=335 和另外两张 y=333 被
        QUALITY_ROW_TOL 分桶拆成 1+2，旧 quality_cards 会改选卡正文那行
        （名字变「保钱包饱满。」）；按商家卡名词根取应仍是三张店名。"""
        H, W = 900, 1600
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        for cx, quality in zip((409, 800, 1191), ("蓝", "紫", "金")):
            bgr = cv2.cvtColor(
                np.array(self.COLORS[quality], np.uint8).reshape(1, 1, 3),
                cv2.COLOR_HSV2BGR)[0, 0].tolist()
            frame[330:370, cx - 96:cx + 96] = bgr
        texts = [
            box(649, 129, "请选择要前往的店铺", 300, 38),
            box(277, 333, "风格过时的杂货铺", 264, 35),
            box(652, 335, "设计时尚的百货商场", 295, 32),
            box(1060, 335, "装修奢华的玩偶店", 263, 32),
            box(270, 450, "么好东西。", 124, 32),
            box(660, 450, "有趣的商品？", 156, 32),
            box(1052, 450, "保钱包饱满。", 151, 31),
            box(414, 582, "0", 26, 33),
            box(804, 580, "5", 29, 37),
            box(1188, 579, "10", 46, 39),
            box(757, 799, "确定", 83, 46),
        ]
        task = DryRunTask(frame, texts)
        cards = task.favorite_draw_cards(texts)
        self.assertEqual([c["name"] for c in cards],
                         ["风格过时的杂货铺", "设计时尚的百货商场", "装修奢华的玩偶店"])
        self.assertEqual([c["quality"] for c in cards], ["蓝", "紫", "金"])

    def test_please_select_prompt_reclicks_same_card(self):
        """页面提示「请选择一个选项」= 上拍点卡没选中 → 重选金卡，不许降档到紫卡。"""
        texts = self._texts()
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertTrue(task.handle_favorite_draw(texts))
        task.actions.clear()
        texts2 = texts + [box(650, 430, "请选择一个选项", 300, 50)]
        self.assertTrue(task.handle_favorite_draw(texts2))
        self.assertEqual([a[0] for a in task.actions], ["click", "click_box"])
        self.assertGreater(task.actions[0][1], int(self.W * 0.70))
        self.assertEqual(task.actions[1][1], "确定")

    def test_downgrades_when_confirm_does_nothing(self):
        """金卡买不起（点确定还停在这页）→ 下一拍改点紫卡（5 券）。"""
        texts = self._texts()
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertTrue(task.handle_favorite_draw(texts))
        task.actions.clear()
        # 模拟补点窗口（2.5 秒）已经过去，页面还是这一页
        task._draw_confirmed_at = time.monotonic() - 5
        self.assertTrue(task.handle_favorite_draw(texts))
        self.assertLess(task.actions[0][1], int(self.W * 0.60))      # 改点中间紫卡
        self.assertGreater(task.actions[0][1], int(self.W * 0.40))
        self.assertEqual(task.actions[1][1], "确定")

    def test_price_breaks_quality_tie(self):
        """同品质比价格：两张紫卡时选 8 券那张，不选靠右的 5 券。"""
        def card(name, quality, price, x):
            return {"box": box(x, 540, name), "name": name,
                    "quality": quality, "mates": 0, "price": price}
        from src.tasks.training.scoring import TrainingScoringMixin
        pick, _ = TrainingScoringMixin.quality_card_order(
            [card("左紫", "紫", 5, 300), card("中紫", "紫", 8, 700),
             card("右蓝", "蓝", 10, 1100)])
        self.assertEqual(pick["name"], "中紫")

    def test_other_pages_not_claimed(self):
        """没有这个标题的页面（例如题材三选一）不许认领。"""
        texts = self._texts(title=False)
        texts.append(box(600, 130, "请选择一个题材", 280, 50))
        task = DryRunTask(self._frame(("蓝", "紫", "金")), texts)
        self.assertFalse(task.handle_favorite_draw(texts))
        self.assertEqual(task.actions, [])


class LiveStreamPick(unittest.TestCase):
    """直播三选一（天赋「人气主播」：和泉香织，2026-11-07 实机×5）。

    回归数据取五次实录的 logs/debug/1107-*_noresp3s/ocr.txt（真坐标）；
    帧是纯黑 + 按列铺品质色带（FakeTask 注入品质， CookQualityCards 同款思路）。
    卡片标题条 y≈336、效果行 y≈515~605 @1080p，卡心 x ≈ 405/777/1150。
    """

    H, W = 1080, 1920
    # 五次实录的卡面（品质, 名字, [效果行...]），左→右
    SCENES = (
        (("紫", "紫", "蓝"),
         [("联机游戏回", ["可能粉丝翻倍", "可能粉丝-5万"]),
          ("动画杂谈回", ["粉丝+3万", "投射+30"]),
          ("正常回", ["粉丝+5万"])],
         "动画杂谈回"),                                   # 第1次：选①安全紫
        (("蓝", "紫", "紫"),
         [("闲聊回", ["精力+30", "と粉丝-1万"]),
          ("高难游戏回", ["精力-30", "と粉丝+15万"]),
          ("马拉松直播回", ["精力-10", "と粉丝+10万"])],
         "高难游戏回"),                                   # 第2次：②粉丝最大的紫
        (("金", "紫", "蓝"),
         [("点歌回", ["效果未知"]),
          ("联机游戏回", ["可能粉丝翻倍", "可能粉丝-5万"]),
          ("闲聊回", ["精力+30", "と粉丝-1万"])],
         "点歌回"),                                       # 第3次：③金卡>风险卡
        (("紫", "蓝", "紫"),
         [("动画杂谈回", ["粉丝+3万", "投射+30"]),
          ("闲聊回", ["精力+30", "粉丝-1万"]),
          ("高难游戏回", ["精力-30", "と粉丝+15万"])],
         "动画杂谈回"),                                   # 第4次：①安全紫（弃+15万）
        (("紫", "蓝", "金"),
         [("联机游戏回", ["可能粉丝翻倍", "可能粉丝-5万"]),
          ("抽奖回", ["零用钱-100", "粉丝+10万"]),
          ("点歌回", ["效果未知"])],
         "点歌回"),                                       # 第5次：③（蓝卡垫底）
    )

    def _frame(self, qualities):
        """三列品质色带铺在**标题条**位置（y 330~380，实测卡名 y≈336 高 40）。

        `card_quality_color` 先看标题框自己那条横带、再看框上方卡头，
        所以色带必须盖住 336~376 这一段（黑帧里卡头是黑的，靠标题条带兜底）。
        """
        frame = np.zeros((self.H, self.W, 3), dtype=np.uint8)
        colors = {"蓝": (103, 121, 197), "紫": (135, 115, 188), "金": (21, 251, 193)}
        for cx, quality in zip((405, 777, 1150), qualities):
            bgr = cv2.cvtColor(
                np.array(colors[quality], np.uint8).reshape(1, 1, 3),
                cv2.COLOR_HSV2BGR)[0, 0].tolist()
            x1, x2 = cx - 90, cx + 90
            frame[330:380, x1:x2] = bgr
        return frame

    def _texts(self, cards):
        """直播页 OCR 框：真坐标（第1次实录 ocr.txt），标题+卡名+效果行+确定。"""
        texts = [box(636, 139, "请选择1个直播主题", 274, 35)]
        xs = (405, 777, 1150)
        for cx, (name, effects) in zip(xs, cards):
            texts.append(box(cx - 80, 336, name, 165, 40))
            for i, eff in enumerate(effects):
                texts.append(box(cx - 78, 515 + i * 45, eff, 160, 45))
        texts.append(box(731, 765, "确定", 81, 47))
        return texts

    def _pick(self, scene):
        qualities, cards, _ = scene
        texts = self._texts(cards)
        task = DryRunTask(self._frame(qualities), texts)
        self.assertTrue(task.handle_live_stream(texts),
                        f"没认领：{qualities} / {cards}")
        return task, texts

    def test_five_recorded_scenes(self):
        """五次实录逐一对账：规则选择必须和用户当时点的那张一致（5/5）。"""
        for i, scene in enumerate(self.SCENES, 1):
            task, _ = self._pick(scene)
            self.assertEqual(len(task.actions), 2, f"第{i}次动作数")
            self.assertEqual(task.actions[0][0], "click", f"第{i}次先点卡")
            self.assertEqual(task.actions[1][1], "确定", f"第{i}次后点确定")
            self.assertTrue(any(f"选「{scene[2]}」" in m for m in task.logs),
                            f"第{i}次应选 {scene[2]}，日志：{task.logs}")

    def test_click_lands_on_card_body(self):
        """点的是卡片**正文区**（标题框下方），不是标题条边缘。"""
        task, _ = self._pick(self.SCENES[0])
        x, y = task.actions[0][1], task.actions[0][2]
        self.assertAlmostEqual(y / self.H, 336 / self.H + 0.06, delta=0.02)
        self.assertAlmostEqual(x / self.W, 777 / self.W, delta=0.02)  # 第1次选中间

    def test_no_title_no_claim(self):
        """没有直播标题（比如别处的三张上色卡）→ 不认领。"""
        qualities, cards, _ = self.SCENES[0]
        texts = self._texts(cards)
        texts = [t for t in texts if t.name != "请选择1个直播主题"]
        task = DryRunTask(self._frame(qualities), texts)
        self.assertFalse(task.handle_live_stream(texts))
        self.assertEqual(task.actions, [])

    def test_stamina_cost_is_ignored(self):
        """第2次的口径坐实：紫卡扣30精力也选它（粉丝+15万 > +10万）。"""
        scene = self.SCENES[1]
        task, _ = self._pick(scene)
        self.assertTrue(any("粉丝增益最大" in m for m in task.logs))
        # 点中间那张（cx≈777）
        self.assertAlmostEqual(task.actions[0][1] / self.W, 777 / self.W, delta=0.02)


class FallbackRecords(unittest.TestCase):
    """兜底记录：监控页「最近事件」两条 + 未知页锚点选择（2026-12-08）。"""

    def _task(self):
        frame = np.zeros((823, 1463, 3), dtype=np.uint8)
        return DryRunTask(frame, [])

    def test_ui_note_two_entries(self):
        task = self._task()
        task.info = {}
        task.ui_note("识别", "a：找不到目标，已存证，重抓重读", "重读")
        task.ui_note("识别", "a：重读仍失败，二次存证，任务停止", "停止")
        events = task.info["timeline"]
        self.assertEqual([e["result"] for e in events], ["停止", "重读"])
        self.assertTrue(all(e["event"] == "识别" for e in events))

    def test_unknown_anchor_skips_buttons_and_short_texts(self):
        task = self._task()
        texts = [box(100, 100, "下一步"), box(300, 300, "结算"),
                 box(500, 500, "X", 20, 20)]
        anchor = task._unknown_anchor(texts)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.name, "结算")

    def test_unknown_anchor_skips_top_bar(self):
        """顶栏专注值不是推进控件（2026-12-08 买扭蛋提示页点到 44/130）。"""
        task = self._task()
        texts = [box(394, 20, "44/130"), box(500, 500, "购买了扭蛋：意识猛增")]
        self.assertIsNone(task._unknown_anchor(texts))

    def test_unknown_stop_is_not_too_sensitive(self):
        """3 拍太灵敏，过场提示 2~3 秒会误停（用户 2026-12-08 口径）。"""
        self.assertGreaterEqual(self._task().UNKNOWN_STOP_TICKS, 6)

    def _fallback_task(self, again):
        task = self._task()
        task.dumps = []
        task.dump_debug_once = lambda texts, tag: task.dumps.append(tag)
        task.next_frame = lambda *a, **k: None
        task._ocr_region = lambda region_name=None, box=None, frame=None: again
        task.log_debug = lambda msg: None
        return task

    def test_blind_fallback_recovers_after_reread(self):
        task = self._fallback_task([box(100, 100, "下一步")])
        self.assertTrue(task.blind_fallback([], "x", finder=lambda texts: True))
        self.assertEqual(task.dumps, ["x_miss"])          # 恢复就不再二次存证
        self.assertEqual([e["result"] for e in task.info["timeline"]],
                         ["恢复", "重读"])

    def test_blind_fallback_stops_after_second_miss(self):
        from ok.task.exceptions import TaskDisabledException

        task = self._fallback_task([])
        with self.assertRaises(TaskDisabledException):
            task.blind_fallback([], "x", finder=lambda texts: False)
        self.assertEqual(task.dumps, ["x_miss", "x_miss2"])
        self.assertEqual(task.info["timeline"][0]["result"], "停止")


class NewStartTeamPage(unittest.TestCase):
    """2026-12-30 新开局：队长读「指导」徽章，流派读右上「队伍能力」人数最多的固定框。"""

    @staticmethod
    def _at(cx, cy, name, w=110, h=40):
        """按 1920x1080 基准把文字框中心放到归一化位置 (cx, cy)。"""
        return box(int(cx * 1920 - w / 2), int(cy * 1080 - h / 2), name, w, h)

    @classmethod
    def _team_texts(cls, top_style="商店流", second_style="扭蛋流"):
        return [
            box(90, 420, "选择队友", 260, 50),
            box(1100, 420, "队伍能力", 180, 44),
            # 固定位置：指导徽章 + 右侧队长名牌 + 下方位置字（1600x900 实拍归一化）
            cls._at(0.312, 0.638, "指导", 70, 40),
            cls._at(0.453, 0.624, "SSR野上", 110, 44),
            cls._at(0.446, 0.671, "大前", 60, 30),
            cls._at(0.100, 0.550, "羽田朱志香", 140, 40),
            cls._at(0.100, 0.610, "分卫", 40, 26),
            # 右上「队伍能力」第一行（人数最多）/ 第二行，固定框只圈第一行
            cls._at(0.657, 0.142, top_style),
            cls._at(0.622, 0.162, "x4", 40, 24),
            cls._at(0.657, 0.228, second_style),
            cls._at(0.622, 0.248, "x1", 40, 24),
        ]

    def test_read_captain_from_fixed_box(self):
        task = FakeTask(self._team_texts())
        self.assertEqual(task.read_team_captain(self._team_texts()), "野上泷")

    def test_read_captain_fixed_box_reads_other_captain(self):
        texts = [box(90, 420, "选择队友", 260, 50),
                 box(1100, 420, "队伍能力", 180, 44),
                 self._at(0.312, 0.638, "指导", 70, 40),
                 self._at(0.453, 0.624, "SSR百目鬼", 130, 50),
                 self._at(0.446, 0.671, "小前", 60, 30)]
        task = FakeTask(texts)
        self.assertEqual(task.read_team_captain(texts), "百目鬼剑")

    def test_read_style_from_top_right_box(self):
        texts = self._team_texts(top_style="商店流", second_style="扭蛋流")
        task = FakeTask(texts)
        self.assertEqual(task.read_team_style(texts), "商店流")

    def test_read_captain_none_when_fixed_box_missing(self):
        """队长名牌漏读时返回 None，不能把远处队友（羽田）当成队长。"""
        texts = [t for t in self._team_texts() if "野上" not in t.name]
        task = FakeTask(texts)
        self.assertIsNone(task.read_team_captain(texts))

    def test_team_page_fallback_when_ability_label_missing(self):
        """「队伍能力」小字漏读时，有选择队友标题 + 固定框内容仍认成选择队友页。"""
        from src.tasks.training import pages
        texts = [t for t in self._team_texts() if "队伍能力" not in t.name]
        task = FakeTask(texts)
        self.assertFalse(pages.is_page(task, texts, "team"))
        self.assertTrue(task._start_at_team_page(texts))

    def test_resolve_style_from_team_page_writes_back_dropdowns(self):
        from src.tasks.training import pages
        texts = self._team_texts()
        task = FakeTask(texts, config={
            "指定流派": "训练流", "指定队长": "百目鬼剑",
            "队长下拉选择": "百目鬼剑"})
        self.assertTrue(pages.is_page(task, texts, "team"))
        self.assertTrue(task.resolve_style_from_team_page(texts))
        self.assertEqual(task.style, "商店流")
        self.assertEqual(task.config["指定流派"], "商店流")
        self.assertEqual(task.config["指定队长"], "野上泷")
        self.assertEqual(task.config["队长下拉选择"], "野上泷")
        self.assertEqual(task._style_name, "野上泷")

    def test_4_plus_1_style_comes_from_majority_not_captain_roster(self):
        """4 带 1：4 个商店流 + 1 个扭蛋流队长（野上泷）→ 流派取商店流。"""
        texts = self._team_texts(top_style="商店流", second_style="扭蛋流")
        task = FakeTask(texts, config={"指定流派": "训练流", "指定队长": "百目鬼剑"})
        self.assertTrue(task.resolve_style_from_team_page(texts))
        self.assertEqual(task.config["指定流派"], "商店流")   # 人数最多的
        self.assertEqual(task.config["指定队长"], "野上泷")   # 指导徽章
        self.assertEqual(task.style, "商店流")
        self.assertEqual(task._style_name, "野上泷")

    def test_4_plus_1_captain_ye_xing_li_from_fixed_box(self):
        """2026-12-30 用户反馈：4 带 1 队长是稻叶（小游戏流），角色表缺人导致识别失败。"""
        texts = [box(90, 420, "选择队友", 260, 50),
                 box(1100, 420, "队伍能力", 180, 44),
                 self._at(0.312, 0.638, "指导", 70, 40),
                 self._at(0.453, 0.624, "SSR稻叶", 110, 44),
                 self._at(0.446, 0.671, "大前", 60, 30),
                 self._at(0.657, 0.142, "训练流"),
                 self._at(0.622, 0.162, "x4", 40, 24)]
        task = FakeTask(texts)
        self.assertEqual(task.read_team_captain(texts), "稻叶杏里")
        self.assertTrue(task.resolve_style_from_team_page(texts))
        self.assertEqual(task.config["指定队长"], "稻叶杏里")
        self.assertEqual(task.config["指定流派"], "训练流")

    def test_resolve_style_alerts_when_captain_missing(self):
        texts = [t for t in self._team_texts() if "野上" not in t.name]
        task = FakeTask(texts)
        alerts = []
        task.alert = lambda *a, **k: alerts.append(a)
        self.assertFalse(task.resolve_style_from_team_page(texts))
        self.assertEqual(len(alerts), 1)
        self.assertFalse(task.style_known)

    def test_resolve_style_alerts_when_style_box_missing(self):
        texts = [t for t in self._team_texts() if "流" not in t.name]
        task = FakeTask(texts)
        alerts = []
        task.alert = lambda *a, **k: alerts.append(a)
        self.assertFalse(task.resolve_style_from_team_page(texts))
        self.assertEqual(len(alerts), 1)
        self.assertFalse(task.style_known)


class TakeoverCalendarProbe(unittest.TestCase):
    """2026-12-30 中途接手：返回带日期页 → 点日历 → 读名字 → 写回下拉。"""

    HOME = [box(30, 20, "第1周", 120, 40), box(200, 20, "星期一", 130, 40),
            box(1625, 885, "训练", 160, 90), box(1619, 677, "休息", 160, 80)]
    CALENDAR = [box(184, 74, "野上", 158, 91),
                box(339, 96, "的训练计划", 294, 62)]

    @staticmethod
    def _task(texts, config=None):
        task = FakeTask(texts, config=config or {})
        task._style = None
        task._style_name = None
        task._style_pending = True
        task._style_probe_state = None
        task._style_return_tries = 0
        task._style_calendar_tries = 0
        return task

    def test_home_page_is_calendar_host(self):
        task = self._task(self.HOME)
        self.assertTrue(task._looks_like_calendar_host(self.HOME))
        self.assertFalse(task._looks_like_calendar_host(self.CALENDAR))

    def test_reward_overlay_with_skip_is_not_calendar_host(self):
        """奖励结算/过场页（有顶栏日期+「跳过」）不算带日历页：交给主循环点跳过。"""
        texts = [box(30, 20, "第3周", 120, 40),
                 box(200, 20, "星期五", 130, 40),
                 box(800, 40, "跳过", 100, 40),
                 box(500, 300, "获得属性", 160, 40),
                 box(500, 340, "恢复精力", 160, 40),
                 box(500, 380, "获得零用钱", 180, 40)]
        task = self._task(texts)
        self.assertFalse(task._looks_like_calendar_host(texts))
        self.assertFalse(task._resolve_style_step(texts))
        self.assertTrue(task.style_pending())
        self.assertEqual(task.actions, [])

    def test_state_machine_writes_back_and_style_change_applies(self):
        task = self._task(self.HOME, config={
            "指定流派": "训练流", "指定队长": "百目鬼剑",
            "队长下拉选择": "百目鬼剑"})
        # 1) 已在带日期页 → 进入「点日历」，这一拍不点击
        self.assertTrue(task._resolve_style_step(self.HOME))
        self.assertEqual(task._style_probe_state, "点日历")
        self.assertEqual(task.actions, [])
        # 2) 点日历
        self.assertTrue(task._resolve_style_step(self.HOME))
        self.assertEqual(task._style_probe_state, "抓名字")
        self.assertEqual(task.actions[-1][0], "click")
        self.assertAlmostEqual(task.actions[-1][1],
                               int(task.width * task.CALENDAR_POINT[0]), delta=2)
        # 3) 抓名字 → 查表 → 写回两个下拉
        self.assertTrue(task._resolve_style_step(self.CALENDAR))
        self.assertFalse(task.style_pending())
        self.assertEqual(task.style, "扭蛋流")
        self.assertEqual(task.config["指定流派"], "扭蛋流")
        self.assertEqual(task.config["指定队长"], "野上泷")
        self.assertEqual(task.config["队长下拉选择"], "野上泷")
        # 4) 之后改流派立即生效
        task.config["指定流派"] = "训练流"
        self.assertTrue(task.apply_style_choice())
        self.assertEqual(task.style, "训练流")

    def test_return_loop_alerts_after_max_tries(self):
        """已登记的地点内页返回不动：到上限就报错并结束本次 run，不无限点。"""
        texts = [box(100, 300, "步行街", 120, 40),
                 box(400, 300, "公园", 80, 40)]
        task = self._task(texts)
        alerts = []
        task.alert = lambda *a, **k: alerts.append(a)
        for _ in range(task.CAPTAIN_RETURN_MAX):
            self.assertTrue(task._resolve_style_step(texts))
        self.assertTrue(task._resolve_style_step(texts))
        self.assertFalse(task.style_pending())
        self.assertEqual(len(alerts), 1)
        self.assertTrue(task._abort_reason)       # 结束本次 run，不带着默认流派继续跑

    def test_unregistered_overlay_hands_back_to_handlers(self):
        """未登记页不猜返回/日历，交回主循环正常 handler 推进。"""
        texts = [box(500, 500, "随便一页", 200, 40)]
        task = self._task(texts)
        alerts = []
        task.alert = lambda *a, **k: alerts.append(a)
        self.assertFalse(task._resolve_style_step(texts))
        self.assertTrue(task.style_pending())
        self.assertEqual(task.actions, [])
        self.assertEqual(alerts, [])

    def test_prep_page_returns_via_top_left_back_control(self):
        """开局停在「选择笔记」页点开始：点左上角《 回选择队友页（右上角没箭头）。"""
        texts = [box(50, 40, "《", 40, 40),
                 box(260, 70, "选择笔记", 200, 50)]
        task = self._task(texts)
        self.assertTrue(task._resolve_style_step(texts))
        self.assertEqual(task.actions[-1][0], "click_box")
        self.assertEqual(task.actions[-1][1], "《")

    def test_team_page_reads_badge_after_returning_from_prep(self):
        """从选择笔记点返回落到选择队友页 → 直接读指导徽章+队伍能力写回下拉。"""
        texts = NewStartTeamPage._team_texts()
        task = self._task(texts)
        task._style_return_tries = 2
        alerts = []
        task.alert = lambda *a, **k: alerts.append(a)
        self.assertTrue(task._resolve_style_step(texts))
        self.assertFalse(task.style_pending())
        self.assertEqual(task.config["指定队长"], "野上泷")
        self.assertEqual(task.config["指定流派"], "商店流")
        self.assertEqual(alerts, [])

    def test_apply_style_choice_stops_calendar_pending(self):
        task = self._task(self.HOME, config={"指定流派": "扭蛋流"})
        task._style_probe_state = "抓名字"
        task.config["指定流派"] = "商店流"
        self.assertTrue(task.apply_style_choice())
        self.assertEqual(task.style, "商店流")
        self.assertFalse(task.style_pending())
        self.assertIsNone(task._style_probe_state)


if __name__ == "__main__":
    unittest.main()
