"""满星通关（原试炼赛）：新版本活动的闯关连刷。

定位（2026-12-03 用户口径）：
- 竞技场官方已有快速比赛，全国大赛另有 `NationalCupTask`；
  原来的常驻「快速比赛」使命结束，收窄成活动试炼赛专用。
- 一次性任务：用户先手动点进一关，再点监控页的【满星通关】按钮，
  任务从当前关卡开始刷；刷到满星、游戏退回活动地图页就停。
- 不做「从地图页选关」：不知道要进哪一关，也不该替用户猜。
  在地图页点按钮，第一拍就命中地图页直接结束。

比赛页全部复用 `MATCH_HANDLERS`（和 `NationalCupTask` 共用一张表）：
赛前准备先跳过 / 跳不了再开赛 → 比赛内点 ▶▶ → 星数页满星点下一关、
没满星重新挑战 → 首通奖励只点底部关闭。

常驻任务原有的看门狗保留：同一个 handler 在同一画面指纹上连续命中
N 拍就存证 + 停手，过一会儿再试（避免判据误命中时每 0.5 秒点同一处）。
"""

import re

from src.tasks.BaseGirlsTask import BaseGirlsTask
from src.tasks.training.handlers.match import MATCH_HANDLERS, MatchHandlers
from src.tasks.training.pages import is_page, skip_transition_waiting, win_banner_skip
from src.tasks.training.parsers import TrainingParsersMixin
from src.tasks.training.scoring import TrainingScoringMixin
from src.tasks.training.systemui import SystemUIHandlers
from src.tasks.ui import labels

REPEAT_LIMIT = 3
REPEAT_RETRY_TICKS = 20

# 比赛内 HUD / 开场 ▶▶ 本来就该连续点（画面对它来说是"同一页"），不参与限流
REPEAT_EXEMPT = ("handle_in_match", "handle_match_intro")

# 画面指纹里要抹掉的「会自己变、但不代表换了页面」的内容：数字。
# 比赛画面的倒计时（05:47→05:44）和比分（8:1→10:1）每拍都在变，
# 直接拿整帧文字做指纹的话同一页永远算「新画面」，限流一次都不会触发。
DIGITS_RE = re.compile(r"[0-9０-９]+")


class TrialTask(MatchHandlers, TrainingParsersMixin, TrainingScoringMixin,
                SystemUIHandlers, BaseGirlsTask):

    # 顺序即优先级：先认比赛类界面；活动赛的「重新挑战 / 开始比赛」必须排在
    # handle_match_result 之前，否则会被结算页的「失败」判据抢走。
    HANDLERS = MATCH_HANDLERS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "满星通关"
        self.description = ("活动关卡连刷：先手动进一关再点开始，"
                            "满星回到活动地图页自动停")
        self.default_config.update({
            "比赛日处理": "自动（先跳过，跳不了就进比赛加速）",
            "比赛内自动选技能和事件": True,
            "技能标签优先": ["得分手"],
            "空闲等待(秒)": 3,
        })
        self.config_type.update({
            "比赛日处理": {
                "type": "drop_down",
                "options": list(labels.MATCH_DAY_OPTIONS),
            },
        })
        self.config_description.update({
            "比赛日处理": "自动 = 先试跳过，跳不了就进比赛点 ▶▶；总是进比赛 = 直接进比赛，留给外部战斗脚本",
            "比赛内自动选技能和事件": "比赛内出现「选择技能 / 事件二选一」时自动点；自动模式下游戏自己会处理，可关闭",
            "空闲等待(秒)": "你动鼠标或敲键盘时脚本立刻停手，等你停手这么多秒后才重新拉起游戏继续挂机（期间绝不抢前台）。0 = 不等（用户操作时也照抢）",
            "技能标签优先": "同品质时优先的技能标签",
        })
        self.init_match_state()
        self._steps = 0                 # dump_unknown 的命名要这个；每次运行从 0 数
        self._repeat_sig = None
        self._repeat_count = 0
        self._mute_sig = None           # 正在停手的画面（OCR 文本集合）
        self._mute_ticks = 0
        # 技能三选一 / 事件二选一这两类 handler 形态太通用（大厅「强化」页
        # 三张升级卡也能凑成横向多选一），必须先进了比赛才允许动。
        self._in_match = False

    @staticmethod
    def _screen_sig(texts):
        """画面指纹：**把数字统一成 `#`** 后再比对。

        2026-11-03 实机（限时比赛活动）：比赛画面带 `05:47 → 05:44` 倒计时和
        `8:1 → 10:1` 比分，旧指纹 `frozenset(全部文本)` 每拍都不同，
        于是 `_note_hit` 的计数一直从 1 开始 —— `handle_event_choice` 在同一页
        连点 20 次，`REPEAT_LIMIT` 一次都没触发（10-27「对手实力」事故重演）。
        """
        sig = set()
        for t in texts:
            s = DIGITS_RE.sub("#", t.name.strip())
            if s:
                sig.add(s)
        return frozenset(sig)

    def _is_muted(self, sig):
        """停手期判断：同一画面已经连点 N 拍没变化就先不动，过期后自动重试一次。"""
        if self._mute_sig is None or sig != self._mute_sig:
            return False
        self._mute_ticks += 1
        if self._mute_ticks < REPEAT_RETRY_TICKS:
            return True
        self._mute_sig = None
        self._repeat_sig, self._repeat_count = None, 0
        return False

    def _note_hit(self, texts, sig, handler_name):
        """命中并点击后记账：同一 handler 在同一画面上连点 REPEAT_LIMIT 拍就存证停手。"""
        if handler_name in REPEAT_EXEMPT:
            return
        if sig == self._repeat_sig:
            self._repeat_count += 1
        else:
            self._repeat_sig, self._repeat_count = sig, 1
        if self._repeat_count >= REPEAT_LIMIT:
            self.log_warning(
                f"{handler_name} 连续 {self._repeat_count} 拍同一画面仍在点，"
                f"存证后停手 {REPEAT_RETRY_TICKS} 拍")
            self.dump_debug_once(texts, "repeat")
            self._mute_sig, self._mute_ticks = sig, 0

    # ---------- MCP 契约 ----------
    # 满星通关不回大厅：比赛打到一半点返回会毁局。
    # 所以 reset 只确认采集可用，verify 只断言当前界面是「认识的」场景之一。

    def reset_to_start(self):
        self.begin_attempt()
        frame = self.next_frame()
        return frame is not None

    def verify_start_state(self):
        texts = self._ocr_region()
        assert texts, "起始校验失败：这一帧没有识别到任何文字（窗口被遮挡？）"
        joined = "".join(t.name for t in texts)
        known = (self.is_lobby(texts)
                 or self._has_match_hud(texts)
                 or is_page(self, texts, "activity_map")
                 or any(k in joined for k in ("训练", "比赛", "商店", "公园",
                                              "出行", "跳过", "下一步", "失败率",
                                              "重新挑战")))
        assert known, ("起始校验失败：画面既不是大厅也不是比赛/试炼赛界面"
                       f"（识别到：{'/'.join(t.name for t in texts[:10])}）")
        return True

    def run(self):
        """从当前关卡一直刷；回到活动地图页（满星）就结束。

        用户点【停止】→ `disable()` → 下一拍 `self.sleep()` 抛
        `TaskDisabledException`，由执行器收尾。
        """
        self.begin_attempt()
        self._steps = 0
        # MCP 开发验证用：最多处理 N 拍（0 = 不限）。业务逻辑不复制到 harness。
        max_steps = int(getattr(self, "_max_steps", 0) or 0)
        while self.enabled:
            self.apply_user_idle_wait(self.config.get("空闲等待(秒)", 3))
            texts = self._ocr_region()
            if not texts or self.is_loading(texts):
                self.sleep(0.6)
                continue
            self._steps += 1

            # 活动地图页 = 这一轮已经刷完（满星退回）。也覆盖「在地图页点开始」：
            # 不知道要进哪一关，直接停，绝不替用户猜。
            if is_page(self, texts, "activity_map"):
                self.log_info("满星通关：已回到活动地图页（满星或无关卡可进），停止",
                              notify=True)
                return {"stopped": "activity_map", "steps": self._steps}
            if max_steps and self._steps > max_steps:
                return {"stopped": "max_steps", "steps": self._steps}

            if self.is_lobby_subpage(texts):        # 大厅子菜单：不操作
                self.sleep(0.5)
                continue

            # 跳过比赛后的赛前残影：整拍让路等干净横幅，不计入重复点击限流。
            if skip_transition_waiting(self, texts):
                self.sleep(0.5)
                continue

            sig = self._screen_sig(texts)
            if self._is_muted(sig):
                self.sleep(0.5)
                continue

            acted = False
            auto_pick = self.config.get("比赛内自动选技能和事件", True)
            in_match = ((self._in_match or self._has_match_hud(texts))
                        and win_banner_skip(self, texts) is None)
            for handler in self.HANDLERS:
                if (not auto_pick
                        and handler in (MatchHandlers.handle_skill_select,
                                        MatchHandlers.handle_event_choice)):
                    continue
                # 三选一 / 二选一只有在比赛里才处理：
                # 2026-10-28 用户反馈「只开了快速比赛，为什么在大厅强化页被点升级卡」。
                if (handler in (MatchHandlers.handle_skill_select,
                                MatchHandlers.handle_event_choice)
                        and not in_match):
                    continue
                if handler(self, texts):
                    self._last_state = handler.__name__
                    self._reset_handler_leave_states(handler.__name__)
                    self._note_hit(texts, sig, handler.__name__)
                    self.log_debug(f"命中 {handler.__name__}")
                    if handler in (MatchHandlers.handle_match_intro,
                                   MatchHandlers.handle_in_match):
                        self._in_match = True
                    elif handler is MatchHandlers.handle_match_result:
                        self._in_match = False
                    acted = True
                    break
            self.sleep(0.5)
            if not acted:
                self.log_debug("满星通关：这一拍没有可走的路")
        return {"stopped": "disabled", "steps": self._steps}

    @staticmethod
    def _has_match_hud(texts):
        """画面上有没有比赛 HUD（比分/节次/加速），用来判断「现在在比赛里」。"""
        joined = "".join(t.name for t in texts)
        return any(k in joined for k in (
            "比分", "第1节", "第2节", "第3节", "暂停", "跳过比赛", "VS"))
