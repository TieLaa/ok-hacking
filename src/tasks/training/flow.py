"""单拍状态机、存证、卡死检测。

从 TrainingTask 拆出；方法仍通过 self 访问任务状态。
禁止在这里 import TrainingTask（循环依赖），需要类时用 handler.__name__ 判断。
"""

import time

from ok.task.exceptions import TaskDisabledException

from src.tasks.training import codex, pages, params, prep, results, roster, season, winter_review
from src.tasks.training.handlers.match import new_match_flags
from src.tasks.training.strategy import styles
from src.tasks.ui import labels
from src.util.emergency_stop import STOP

# 点击流水 / 事件截图的落盘细节**全部在 src/tasks/evidence.py**（2026-11-10 归口：
# 原来这里和各 handler 各自拼路径，一共 7 个写入点）。本文件只决定「存什么」。

# 这些 handler 命中时存一帧（报告页要「事件 ↔ 截图」一一对应）。
# 训练科目/比赛内这种每几秒一次的就不存，避免每轮几十张图。
SNAP_HANDLERS = {
    "handle_event_choice", "handle_boost_training", "handle_restaurant",
    "handle_park", "handle_street", "handle_arcade", "handle_shop",
    "handle_stock_pick", "handle_stock_result", "handle_skill_select",
    "handle_weekend", "handle_go_out", "handle_training_plan",
    "handle_result", "handle_match_result", "handle_prepare",
    "handle_register_player", "handle_vacation", "handle_rest_confirm",
}

# 游戏厅小游戏播动画期间，用这些「真实界面标记」判断动画结束了没。
# 注意不能放「星期 / 比赛」这类顶栏文字：小游戏画面本身也带顶栏（第N周 星期六）。
ARCADE_WAIT_MARKS = ("出行", "公园", "步行街", "游戏厅", "失败率", "决定", "休息",
                     "训练", "商店", "获得奖励", labels.TAP_TO_CONTINUE, "跳过", "下一步",
                     "战术板", "赛程")

# 卡住接管时优先点的「推进型」按钮（按顺序试），点不到才回退点**页面上第一个按钮**。
#
# 为什么不能只点中央（2026-11-08 实跑，logs/debug/1108-231656_noresp3s）：
# 炒股选股页是「选卡 → 确定」两段式，屏幕中央正好是中间那张卡 —— 三次接管全
# 点在卡上，界面纹丝不动，一分钟后被判死停任务。两段式页面只有点按钮才推进。
#
# **接管永远不点「确定」**（2026-11-09 收紧）：扭蛋选卡页（「请选择1个扭蛋」+
# 60/80/100 + 确定）和游戏厅选卡页（「请选择一个小游戏」+ 价格 + 确定）整页
# 没有「购买/钻石」字样，用关键词黑名单根本挡不住 —— 点下去就是替用户花零用钱，
# 还绕过了 handle_street / handle_arcade 的品质与精力判断。所以只允许点
# 「下一步 / 决定 / 过场提示」这三类不会产生消费的按钮；两段式页面推不动就
# 让 3 次接管后的停任务兜底（停任务比乱花钱安全，正解在 handler 判据/顺序）。
STUCK_ADVANCE_BUTTONS = ("next", "decide")

# 监控页（src/ui/MonitorTab.py）只认「域」这一级，不逐个 handler 维护文案。
# 新增 handler 只要模块不变就自动归类，不会因为漏配而显示成技术名。
UI_AREAS = {
    "popup": "弹窗",
    "training": "训练",
    "weekend": "周末",
    "match": "比赛",
    "entry": "入口",
    "fishing": "钓鱼",
}

# 时间线只记**一次性的节点**（下面这张表 / handler 自己带 detail 写的事件）。
# 每拍都命中的页面（比赛、入口、训练日、科目页、弹窗、周末、天赋小游戏…）
# 全部不记：详情就是整屏 OCR，几秒钟就把 8 行刷满，把有用信息挤掉
# （2026-12-08 ~ 12-09 用户口径，逐类筛过之后定的总规则）。
# 以前按模块列过一个 `TIMELINE_SKIP_MODULES`，现在收口成「没声明就不记」。
TIMELINE_EVENT_NAMES = {
    "handle_training_score": "评分",
}

# 监控页时间线保留的条数（UI 那边最多显示 8 条）。
UI_EVENT_LIMIT = 12

#: 选项页复检等待拍数（2026-12-29 用户口径）：动画没出来 / 进早了 → 认不出
#: 两张黄卡 → 等这么多拍再看；等不到就放弃认领。1 拍 = 约 0.3~0.5 秒。
CHOICE_RETRY_TICKS = 1

# 监控页「最近事件」详情列 = 本拍识别到的文字。
# 一帧 OCR 常有 20~40 条（专注、金币、按钮、顶栏都算），单行放不下，
# 取前几条去重后截断；保留顺序（OCR 的检测顺序），不排序 —— 排序会让
# 「第 N 周」「训练」这些关键界面词乱序，反而不像原界面。
UI_TEXT_LIMIT = 8
UI_TEXT_MAXLEN = 50


def summary_texts(texts, limit=UI_TEXT_LIMIT, max_len=UI_TEXT_MAXLEN):
    """把本拍 OCR 结果压成一行短文案，给监控页时间线用。

    只做展示，不参与业务判断；`texts` 为空或元素没有 name 都容错。
    """
    seen, items = set(), []
    for t in texts or []:
        name = (getattr(t, "name", "") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        items.append(name)
        if len(items) >= limit:
            break
    text = " / ".join(items)
    if len(text) > max_len:
        text = text[:max_len - 1] + "…"
    return text


def _stall_limits():
    """`handlers/__init__.py: STALL_LIMITS` 的懒加载（flow 不能顶层 import handlers，会成环）。"""
    from src.tasks.training.handlers import STALL_LIMITS
    return STALL_LIMITS


class TrainingFlowMixin:

    # 未知页面连续多少拍没推进才停任务。2026-12-08 用户口径：3 拍太灵敏，
    # 「购买了扭蛋」这类 2~3 秒自动消失的过场会被误判成卡死。
    # 默认操作间隔 0.3 秒/拍 → 10 拍约 3 秒，够过场消失，又不至于卡太久。
    UNKNOWN_STOP_TICKS = 10

    def input_blocked(self):
        """输入层每一下动作前会问一次：现在该不该动手（True = 别动）。

        挂到 `interaction.abort_check` 上，供等待用户空闲的循环和点击前的二次校验用。
        覆盖三种：紧急停止键、任务被停、用户点了【暂停】。
        """
        if STOP.event.is_set() or not self._enabled:
            return True
        return bool(getattr(self, "paused", False))

    def wait_while_paused(self):
        """暂停 = 原地挂起，不退出、不丢本局进度。

        框架的 `Task.pause()`（ok/task/task.py:1214）对一次性任务只置 `_paused=True`，
        `TaskExecutor` 不会打断正在执行的 `task.run()`，所以本局会照常点下去——
        用户点【暂停】后鼠标仍然被抢，根因就在这里（2026-11-08）。这里自己挂住：
        暂停期间一拍都不做，继续后从当前这一拍接着跑。
        """
        if not getattr(self, "paused", False) or not self._enabled or STOP.event.is_set():
            return
        self.log_info("已暂停 → 挂起（鼠标已放手；点【开始】从当前进度接着跑）", notify=True)
        while self.paused and self._enabled and not STOP.event.is_set():
            self.sleep(0.2)
        if self._enabled and not STOP.event.is_set():
            self.log_info("已继续 → 恢复挂机")

    def run(self):
        """一次 run：跑一局；勾了「刷到目标分」就同一队长接着开，直到达标或撞上兜底。

        没勾刷分 → 老行为，跑完一局就结束（`run_one_round` 返回 True 即任务完成）。
        勾了 → 每局结束读一次评分，未达标再开一局，`最大局数` 兜底防止无限刷。
        """
        results.begin_run(self)
        try:
            return self.run_rounds()
        finally:
            prep.clear_wait(self)
            results.finish_run(self)
            # interaction 是框架全局单例：本任务退出后必须把 abort_check 摘掉，
            # 否则 TriggerTask（快速比赛）会被一个「已停止的训练任务」永远拦着。
            self.release_input_gate()

    def run_rounds(self):
        self._run_score = None           # 上一局的分不能带进这次 run
        self._run_captain = ""
        self._run_target = self.target_score() or 0
        codex.set_season(season.value_of(self))
        max_runs = max(1, int(self.config.get("最大局数")))
        runs = 0
        while True:
            runs += 1
            self._round_no = runs        # 局ID 里的「第N局」
            self.normalize_captain_style()
            self._run_captain = self.configured_captain()   # 本局开局时的队长
            if not self.run_one_round():
                return False
            if not self.continue_after_round():
                return True
            if runs >= max_runs:
                self.log_error(f"连跑 {runs} 局仍未达成目标分"
                               f"（最大局数 {max_runs}）→ 停止", notify=True)
                return False

    def release_input_gate(self):
        """把 abort_check 从共享 interaction 上摘掉（只摘自己挂的那个）。

        `og.device_manager.interaction` 是框架全局单例，TriggerTask 也在用它；
        训练任务退出后留着 `input_blocked`，快速比赛的点击会被永远拦掉。
        """
        interaction = getattr(self, "_gate_interaction", None)
        self._gate_interaction = None
        if interaction is None:
            return
        checker = getattr(interaction, "abort_check", None)
        if getattr(checker, "__self__", None) is self:
            interaction.abort_check = None

    def run_one_round(self):
        """跑**一局**：从当前界面一直到「注册球员完成、回大厅」。

        返回 True = 这一局正常跑完（可以接着开下一局），False = 出事了/被停止。
        多角色时上层（`run`）负责换队长再进来一次。

        存证按局分目录（2026-11-10）：本方法只负责「开局写 meta、收工写 meta」，
        目录布局和命名全在 `evidence.EvidenceSink.begin_round/end_round`。
        """
        try:
            return self._run_one_round()
        finally:
            # captain 要到收工才知道：接管局开局时没指定队长（目录已按「接手」命名），
            # 队长由日历识别出来、只写在 `_style_name` 里（2026-11-10 19:08 实跑）。
            self.evidence.end_round(
                getattr(self, "_abort_reason", "") or "",
                self._steps,
                captain=getattr(self, "_style_name", "") or self.configured_captain(),
                style=getattr(self, "_style", "") or "")
            if season.is_winter(self):
                try:
                    winter_review.write_round_report(self)
                except Exception as e:                    # noqa: BLE001
                    self.log_warning(f"冬季审查包写盘失败：{type(e).__name__}: {e}")

    def start_round_evidence(self, captain=None, handover=None):
        """定下本局的存证目录（回大厅/认出队长之后调用：那段时间不属于这一局）。"""
        if captain is None:
            captain = self.configured_captain()
        if handover is None:
            handover = not captain
        self.evidence.begin_round(
            captain=captain,
            handover=handover,
            round_no=getattr(self, "_round_no", 0),
            style=getattr(self, "_style", "") or "",
            entry="MCP" if self.mcp_driven else "GUI",
            keep_days=self.config.get("日志保留天数"),
            save=bool(self.config.get("保存调试存证")),
        )

    def _start_at_team_page(self, texts):
        """开局这一帧是不是「选择队友」页（新开局读队长/流派的入口）。

        主判据 `pages.is_page(..., "team")` 要求「选择队友」+「队伍能力」；
        小字「队伍能力」偶尔漏读时，只要页面有「选择队友」且读得到固定框里的
        队长或流派，也算选择队友页，避免误判成中途接手去点返回/日历。
        """
        if pages.is_page(self, texts, "team"):
            return True
        if self.match_text(texts, "选择队友") is None:
            return False
        return (self.read_team_captain(texts) is not None
                or self.read_team_style(texts) is not None)

    def _run_one_round(self):
        self._steps = 0
        # 每局重置：这一局已经买到过哪几张「笔记继承 / 球员位置」（见
        # `places/street.top_gacha_got`）。不清就会拿上一局的记录少留 120。
        self._top_gacha_got = set()
        # 日志由 ok-script 自己落盘（3.0.19 起走 QueueListener，3.0.29 起 UI 日志投递
        # 失败时文件日志也会保活）；旧的 logs/run.log 兜底已移除，见 docs/PROMPT_PLAYBOOK.md。
        # 暂停中不要开新局（刷分模式会在两局之间回来）：等着，继续后接着开
        self.wait_while_paused()
        # MCP / GUI 双入口：定本次运行的产物根。MCP 的 runner 已经 reset+verify 过，
        # GUI/CLI 走这里自己恢复基线（失败只告警，不打断用户手动起的任务）。
        self.begin_attempt()
        if not self.mcp_driven:
            # 2026-11-17：当前就在已知流程页（确认编队 / 训练日首页 / 素材页…）时
            # **不要先回大厅** —— 那些页面没有返回入口，recover_to_lobby 只会连点
            # 返回箭头 + ESC，把「确认编队」这种只差一步开练的页面搅乱。
            # 用户实测：在确认编队页点开始，机器人却在那一页点返回、不进训练。
            if self.is_startable():
                self.log_info("GUI 运行：当前是已知流程页 → 就地继续（不回大厅）")
            elif not self.recover_to_lobby():
                self.log_warning("GUI 运行：自动回大厅失败，按当前界面继续"
                                 "（MCP 运行遇到同样情况会直接判失败）")
            else:
                self.log_info("GUI 运行：已回到大厅，开始跑流程")
        # 回大厅之后再开局目录：局ID 的时间戳 = 真正开始跑这一局的时刻
        # （目录要等「选择队友」页认出队长/流派后再建，见下方）
        STOP.ensure_started()
        self.log_info(f"紧急停止热键：{STOP.label or '（注册失败，F8/F12 轮询兜底已启用）'}")
        # 代码版本戳：确认跑的是哪份 parsers.py（圈识别调效果时排查过「改了不生效」）
        try:
            from src.tasks.training import parsers as _p
            self.log_info(f"parsers: {_p.__file__} v{getattr(_p, 'CODE_VERSION', '?')}")
        except Exception:                        # noqa: BLE001
            pass
        interaction = self.apply_user_idle_wait(self.config.get("空闲等待(秒)"))
        # 等待用户空闲可能很久：紧急停止、任务被停、用户点了【暂停】都要能立刻
        # 中断等待（否则暂停后它还在等 3 秒才收手）。暂停后的常态拦截见
        # `wait_while_paused`：框架的 task.pause() 对一次性任务只置标志，不会打断 run()。
        if interaction is not None and hasattr(interaction, "abort_check"):
            interaction.abort_check = self.input_blocked
            self._gate_interaction = interaction      # 退出时按这个引用摘掉（见 run）
        # 2026-12-30：新开局在「选择队友」页读队长/流派；中途接手（开局不在
        # 那一页）恢复点日历识别队长：返回带日期页 → 点日历 → 读「XX的训练计划」
        # → 写回两个下拉。识别期间主循环不跑别的动作（见 `_resolve_style_step`）。
        mcp_driven = getattr(self, "mcp_driven", False)
        start_texts = [] if mcp_driven else (self._ocr_region() or [])
        if not mcp_driven and not start_texts:
            # 刚启动可能抓到空帧：再等半秒读一次，别把「选择队友」页误判成接手局
            self.sleep(0.3)
            start_texts = self._ocr_region() or []
        at_team_page = (not mcp_driven
                        and self._start_at_team_page(start_texts))
        self.reset_style()
        if at_team_page:
            if not self.resolve_style_from_team_page(start_texts):
                return False
            style_pending = False
        elif mcp_driven or getattr(self, "_round_no", 1) > 1:
            # MCP / 连续刷的后续局：配置已在（新开局读回 / 上一局写回），直接用。
            if not self.resolve_style_by_config():
                self.log_error(
                    "未指定流派：请在监控页选择流派（或指定队长）后再开始",
                    notify=True)
                return False
            style_pending = False
        else:
            style_pending = True
            self.log_info("开局不在「选择队友」页 → 中途接手：点日历识别队长")
        # 运行期状态每次开局都要清（2026-10-29 实机：连开第二把时任务秒退，
        # 因为 _register_stage 还停在上次的 "back"，run() 的终点判据立刻命中）
        self.reset_run_state()
        self._style_pending = style_pending
        self._winter_guard = season.is_winter(self)
        self.log_info(f"流派：{self.style}")
        # 队长/流派已定（或中途接手待日历识别）后再建局目录：
        # 新开局用刚读回的队长；接手局先标「接手」、队长留空，等日历认出后 end_round 合并。
        if style_pending:
            self.start_round_evidence(captain="", handover=True)
        else:
            self.start_round_evidence()
        self.log_info(f"本局存证：{self.evidence.round_dir}")
        # 用户 2026-11-04 口径：「2000 步的限制不要了」—— 正常运行**不封顶**。
        # 只有 MCP 的 tick harness（`tools/mcp/training_tick.py`）会用
        # `单局最大操作数` 注入一个临时上限（跑 N 拍就停），所以这里只在
        # 配置里**真的有**这个键时才生效（它已经不在 default_config 里了）。
        max_steps = self.config.get("单局最大操作数")
        max_steps = int(max_steps) if max_steps else None
        interval = float(self.config.get("操作间隔(秒)"))
        # 卡住判据（用户 2026-11-04 的**两条**口径，都做成「立刻接管」）：
        #   ① 点击后 `点击无响应判定(秒)`（默认 3 秒）界面没变化；
        #   ② 同一天点击超过 `单日最大点击数`（默认 50）下。
        # 见 flow.stuck_takeover。
        self.reset_day_home()
        self._sig_changed_at = time.time()
        last_sig = None                # 只用于上面那 3 秒判据

        while max_steps is None or self._steps < max_steps:
            # 业务侧主动喊停（例如指定队长不在池子里）：下一拍就退出，不再往下点。
            if getattr(self, "_abort_reason", None):
                self.log_error(f"主动停止：{self._abort_reason}", notify=True)
                return False
            # 本局已经收账（「训练评分」页读到达标分 / 注册球员流程走完）→ 回大厅开下一局
            if getattr(self, "_round_done", False):
                self._round_done = False
                self.log_info("本局结束（评分已收账）→ 交给局末判定/提前终止", notify=True)
                return True
            if STOP.consume():
                self.log_warning(f"按下紧急停止键（{STOP.last_press or STOP.label}）→ 立即中断，鼠标已释放",
                                 notify=True)
                return False
            if not self._enabled:
                self.log_info("任务已停止")
                return False
            # 暂停：框架不会打断 run()，这里自己挂住（不退出、不丢进度）
            self.wait_while_paused()
            # 冬季未知：开发版原地等推理（不点击、不涨步数、不触发看门狗）
            if self._winter_waiting(interval):
                continue
            self._steps += 1

            # 本拍只用这一帧：识别、存证、调试包都从它来。
            # 坑（2026-10-30 用户反馈「截图没截到正确时间点」）：snap_event 原来在
            # handler 返回后读 self.frame，那时采集线程已经给出**点击之后**的新帧，
            # 存下来的是「已经翻页」的画面，报告里自然对不上事件。
            frame = self.frame
            self._tick_frame = frame
            self._tick_clicks = []
            texts = self._ocr_region(frame=frame)
            # 本拍 OCR 结果留给 top_bar()：**裁剪顶栏再 OCR 会把专注条的「/」吃掉**
            # （`0/130` → `301130`），STAMINA_RE 要求有斜杠 → stamina 恒为 None，
            # 「精力不够就改选不耗精力那张」的规则全部失效（2026-10-31 餐厅实跑）。
            # 整帧这份是免费的，直接复用。
            self._tick_texts = texts
            if not texts:
                self.log_debug("本帧没有识别到文字，等待")
                self.sleep(0.3)
                continue

            if self.is_loading(texts):
                self.sleep(0.3)
                continue

            # 游戏厅买完小游戏：小游戏会**自己打完**，只等动画结束就行（用户 2026-10-29
            # 口径），不要点、也不要算卡死。等画面重新出现已知界面标记再交回 handler。
            if self.arcade_still_playing(texts):
                if time.time() - self._arcade_wait_since > 300:
                    self.log_warning("游戏厅小游戏 5 分钟还没结束 → 继续按普通流程处理")
                    self._arcade_wait_since = 0.0
                else:
                    last_sig = None                # 动画期间不算「界面没变」
                    self.sleep(0.5)
                    continue
            elif getattr(self, "_arcade_wait_since", 0.0):
                self._arcade_wait_since = 0.0
                last_sig = None

            # 上一拍被暂停/让路拉长（等用户停手、监控页暂停、抢前台失败）→ 这段空转
            # 里没有点击、界面当然不会变，不能算「点了没反应」。
            # 2026-11-10 19:10 实跑：让路 13.9 秒被判成 15.8 秒没变化，接管 3 次后停任务。
            now = time.time()
            if now - getattr(self, "_tick_at", 0.0) > 5.0:
                self._sig_changed_at = now
                self._last_click_at = 0.0
            self._tick_at = now

            # 同一天计数器：读到新日期就归零（用户口径：「日期更新以后计数器重置」）
            self.day_counter_step(texts)

            # 界面指纹：用于「点击后没变化」和「点了多久没响应」两条看门狗
            sig = self._signature(texts)
            changed = sig != last_sig
            if changed:
                last_sig = sig
                self._sig_changed_at = time.time()

            # 跳过比赛后的赛前残影：比赛 handler 统一让路等干净横幅，
            # 这里同步挂起未知页兜底与看门狗，不点残影上的标题/按钮。
            if pages.skip_transition_waiting(self, texts):
                self._unknown_key = None
                self._unknown_count = 0
                self._sig_after_click = None
                self._no_change = 0
                self._last_click_at = 0.0
                self._sig_changed_at = time.time()
                self.sleep(interval)
                continue

            # 准备页等人：脚本不点击，两套「点了没反应」看门狗必须挂起，
            # 否则 3 秒后会把用户正在选的页面点走（2026-11-21）。
            if getattr(self, "_prep_wait", None) is not None:
                self._sig_after_click = None
                self._no_change = 0
                self._last_click_at = 0.0
                self._sig_changed_at = time.time()
                prep.wait_heartbeat(self)

            # 选项页复检（2026-12-29 用户口径）：上一拍几何未达标或内容缺失 →
            # 没认全两张黄卡，可能是动画没出来/进早了。**这一拍什么都不点**，
            # 等下一拍再看；等不到就放弃认领。
            # 等待期要挂起看门狗：不点击却让「界面没变」计时器走，会被误判成
            # 「点了没反应」而接管 —— 接管会点错（点第一个按钮 = 选错卡）。
            if getattr(self, "_choice_retry", False):
                self._choice_retry_ticks += 1
                if self._choice_retry_ticks <= CHOICE_RETRY_TICKS:
                    self._sig_after_click = None
                    self._no_change = 0
                    self._last_click_at = 0.0
                    self._sig_changed_at = time.time()
                    self.sleep(interval)
                    continue
                self._choice_retry = False
                self._choice_retry_ticks = 0
            else:
                self._choice_retry_ticks = 0

            # ---- 卡住就**立刻接管**（用户 2026-11-04 两条口径）----
            # ① 点击后 3 秒界面没变化；② 同一天点击超过 100 下。
            # **必须优先于所有 handler** —— 否则「handler 一直命中、点了没反应」会空转到死
            # （剧情页「跳过」是灰的，连点 70+ 次，实训 2026-10-26）。
            if self.stuck_takeover(texts, frame):
                continue

            # ---- 点 3 次没变化 → 立刻进入 debug（用户 2026-10-26 口径）----
            # 这一条和第②条互补：②看「同一天点了多少下」，这条看「连点 3 下同一页没翻」。
            if self._sig_after_click is not None:
                if sig == self._sig_after_click:
                    self._no_change += 1
                else:
                    self._no_change = 0
                    self._sig_after_click = None
                    self._stuck_rounds = 0

            if self._no_change >= 3:
                self._stuck_rounds += 1
                self.dump_debug(texts, f"nochange{self._no_change}", frame)
                self.log_warning(
                    f"连续 {self._no_change} 次点击界面没变化（上次动作：{self._last_state}）"
                    f"→ 已存证（本局 debug/），等待重读")
                if self._stuck_rounds >= 3:
                    self.log_error("已经 3 轮「点不动」→ 停止任务，避免一直卡在同一界面")
                    self.ui_note("识别", "点击后界面 3 轮没变化，二次存证，任务停止", "停止")
                    return False
                # 不再点屏幕中央重试：只等下一拍重读，3 轮仍不动就停。
                self._no_change = 0
                self.sleep(interval)
                continue

            # ---- 队长/流派还没定 → 先专心认队长，不做别的 ----
            # 中途接手（开局不在「选择队友」页）：点返回回到带日期页 → 点日历
            # 读「XX的训练计划」→ 匹配角色表 → 写回下拉。识别期间不跑别的动作。
            if self.style_pending():
                if self._resolve_style_step(texts):
                    self.sleep(interval)
                    continue

            # ---- 一局的终点：注册球员收尾走完、**回到大厅**才算跑完 ----
            # 2026-10-27 用户补充：打完训练赛 → 注册球员 → 回大厅，
            # 才是完整一局；旧版停在「注册球员」页就算完成，把最后几步留给玩家。
            #
            # 2026-12-29 修正：局末不再编队 ——「训练结束」弹窗直接点「前往主界面」，
            # `_register_stage` 直接置 "back"，下面那几步编队流程（自动编队/保存调整/
            # 关闭/« 回大厅）已从 `handle_register_player` 删掉。
            #
            # 2026-11-10 修正（用户报「刷完提示后界面又点开训练页」）：旧判据是
            # 「不在战术板」，靠「战术板 / 首发 / 保存编队」三个**短词做子串匹配**，
            # 回大厅的过渡帧里「首发」很容易误中 → 这一拍不算收工，继续往下走 handler，
            # 被 handle_lobby 点了大厅「训练」（实跑 01:06:41 点了 (1203,788)）。
            # 现在**先认大厅**（`is_lobby`：社团GO / 赛事 / 转一转 / 冠军之路…），
            # 认到就收工；认不出大厅时再退回旧的「不在战术板」兜底。
            at_board = (self.match_text(texts, "战术板") is not None
                        or self.match_text(texts, "首发") is not None
                        or self.match_text(texts, "保存编队") is not None)
            if getattr(self, "_register_stage", None) == "back" and (
                    self.is_lobby(texts) or not at_board):
                self.log_info("注册球员流程完成（已回大厅）→ 本局结束", notify=True)
                return True

            # ---- 商店：看到「新品上市」标签就进店（2026-11-08 起不分周数）----
            # 放在所有 handler 之前 —— 一处盖住训练日 / 比赛日 / 周末首页三种入口，
            # 否则训练、前往比赛、出行会先把这一天用掉
            # （判据见 daycycle.late_shop_step + places/shop.py: shop_fresh_badge）。
            if self.late_shop_step(texts):
                self.sleep(interval)
                continue

            if self._handle_any(texts, frame):
                self._unknown_key = None
                self._unknown_count = 0
                self.sleep(interval)
                continue

            # 2027-01-02 主人口径：带「跳过」按钮的画面是剧情/过场，不是未知页面 ——
            # 不计 unknown（否则过场停留超过 10 拍会触发冬季未知拦截挂起）；
            # 顺手把「跳过」点掉推进（整词，防误点正文）。
            if self._skip_button_exempt(texts):
                continue

            # ---- 兜底：不认识的界面（2026-12-08 用户口径）----
            # 不点屏幕中央、也不立刻写 unknown：
            #   ① 先点「最大的非按钮文字」（标题）试一下推进；
            #   ② 页面变了 = 只是过场（结算/奖励页），计数归零，不留证据；
            #   ③ 同一个锚点连续 UNKNOWN_STOP_TICKS 拍还在：写 unknown + 停任务。
            # 计数只看锚点文字，不看整页指纹——顶栏数字每拍都在闪，指纹停不下来。
            # 2026-12-08 实跑：「购买了扭蛋」提示 3 拍（约 0.9 秒）内没消失就误停，
            # 改成 10 拍（约 3 秒）。
            anchor = self._unknown_anchor(texts)
            key = anchor.name.strip() if anchor is not None else ""
            if key != getattr(self, "_unknown_key", None):
                self._unknown_key = key
                self._unknown_count = 0
            self._unknown_count = getattr(self, "_unknown_count", 0) + 1
            if self._unknown_count >= self.UNKNOWN_STOP_TICKS:
                # 冬季赛季：认不出的页面先记证据；开发版原地等推理，
                # 安装版**暂停**等手动推进（2026-12-31 口径：两版都停）——
                # 暂停时本拍不推进，下一拍顶部 `wait_while_paused()` 挂住。
                if winter_review.guard_active(self):
                    waited = winter_review.guard_unknown(
                        self, "page", key or "未知页面", texts,
                        detail="未知页面连续多拍无进展")
                    if waited or getattr(self, "paused", False):
                        continue
                else:
                    self.dump_unknown(texts, "unknown")
                self.ui_note("识别", f"未知页面连续 {self.UNKNOWN_STOP_TICKS} 拍没有推进，"
                                    "已存证，任务停止", "停止")
                self.log_error(f"未知页面连续 {self.UNKNOWN_STOP_TICKS} 拍没推进"
                               " → 存证并停止任务")
                return False
            if anchor is not None:
                self.click_box(anchor, after_sleep=interval)
            else:
                self.sleep(interval)

        self.log_warning(f"达到最大操作数 {max_steps}，停止")
        return False

    def _winter_waiting(self, interval):
        """冬季未知等待：开发版停手保留当前页，清单补上后自动继续。"""
        state = getattr(self, "_winter_wait", None)
        if not state:
            return False
        now = time.time()
        self._sig_after_click = None
        self._no_change = 0
        self._last_click_at = 0.0
        self._sig_changed_at = now
        if now - state.get("last_log", state.get("since", now)) >= 30:
            state["last_log"] = now
            self.log_info(f"冬季等待推理：{state.get('kind')}「{state.get('name')}」"
                          f"已等 {int(now - state.get('since', now))} 秒")
        kind, name = state.get("kind"), state.get("name")
        if kind in ("shop", "gacha"):
            codex.reload()
            resolved = codex.known(name)
            if not resolved and kind == "shop":
                # 挂起名常是卡面截断残名（超·白神特制饮）：详情标题能归一到
                # 已登记全名（超·白神特制饮料）时，同样算补齐。
                resolved = any(codex.known(c.get("name"))
                               for c in codex.shop_candidates(name))
        else:
            sig = winter_review.resume_signal()
            resolved = (sig.get("kind") == kind and sig.get("name") == name)
            if resolved:
                winter_review.clear_resume()
        if resolved:
            winter_review.clear_wait(self)
            self.log_info(f"冬季推理已补齐：{kind}「{name}」→ 继续当前页面")
            self.ui_note("冬季图鉴", f"已补齐：{name}", "继续")
            return False
        self.sleep(0.5)
        return True

    def reset_run_state(self):
        """每次 run() 开始时清掉「上一局遗留」的运行期状态。

        ok-script 会复用同一个 Task 实例，不清就会：
        - `_register_stage == "back"` → 第二把秒退「任务完成」（2026-10-29 实机）；
        - 商品/商店标记、卡死计数、快进标记带到新的一局。
        """
        # 冬季赛季未知拦截（2026-12-24）：真实运行才启用，单测夹具不受影响
        self._winter_guard = False
        winter_review.reset(self)
        self._register_stage = None
        self._reg_ticks = 0
        self._prep_wait = None
        self._abort_reason = None
        self._force_rest = False
        self._shop_day = None
        self._shop_try_key = None
        self._shop_try_count = 0
        self._shop_seen = False
        self._shop_unmark_seen = set()      # 未登记商品一局只存一次样本
        self._shop_stock = None             # 待买清单（货架快照，跨天留到下次上新）
        self._shop_day_kind = None          # 今天训练日/比赛日/周末（现场读，按日期键）
        self._shop_parse = None             # 最近一次商店卡片解析信息（完整性门禁）
        self._shop_detail_cache = None      # 未登记商品详情缓存（跨局清）
        self._shop_frozen_names = set()     # 新版冻卡：跳过名单（不释放，升温到寒冷时忽略）
        self._shop_title_miss = {}          # 买前标题对不上重试计数（按商品名）
        self._shop_temp = None              # 最近读到的雪原温度 {value,label}
        self._gacha_refresh_pending = False  # 扭蛋转运刷新：上一局刷过后是否还没重判
        # 每局第一次扭蛋页存证（2026-12-31 用户口径：已收录的卡也要留原图，
        # 免得主人说「闪一下就跳过了、没存证」时无从查证）。跨局要清。
        self._gacha_page_dumped = False
        self._arcade_wait_since = 0.0
        self._skip_requested_at = 0.0
        # 选项页复检（2026-12-29 用户口径）：动画没出来 / 进早了 → 这一拍
        # 认不出两张黄卡 → 等一拍再看；等不到才放弃认领。
        self._choice_retry = False
        self._choice_retry_ticks = 0
        self._no_change = 0
        self._sig_after_click = None
        self._stuck_rounds = 0
        # 兜底存证的去重集合（每局清）：识别失败的 debug 包每局每 tag 只留一份
        self._debug_dumped = set()
        self._unknown_key = None
        self._unknown_count = 0
        # 卡住判据的计数器（同一天在休息室/校门口点了几下）：换局必须清，
        # 否则上一局攒到 90 多次的计数会带进新的一局，开局就误判「卡住」
        self.reset_day_home()
        self._last_known_day = None
        # 本局收账标记（「训练评分」弹层读到分 → `_round_done`）必须每局清干净，
        # 否则第二局开局就自己判「本局结束」（2026-11-04 加）
        self._round_done = False
        self._round_score_seen = False
        self._score_click_at = 0.0
        self._run_rating = None
        # 「同一个 handler 连续命中」计数（STALL_LIMITS 用），换局必须清
        self._loop_handler = None
        self._loop_count = 0
        # 「点击屏幕继续」的重试计数：**每局必须清**。步号每局从 0 重数，
        # 上一局的 `_tap_step`（1000+）带进本局会算出负差、被当成「相邻拍」
        # → 本局第一拍就判成第 3 拍，直接停任务（2026-12-10 14:30 钓鱼结算页实跑）。
        self._tap_sig = None
        self._tap_count = 0
        self._tap_step = -99
        # 旁路页面分类的缓存：换局重新记录「页面变化」，不要把上一局最后一页带进来
        self._page_id = None
        self._page_conflict = ()
        # 选队长前的筛选流程（显示设定 → 筛选 → 重置 → 缩池 → 确定）
        self._captain_filter_done = False
        self._captain_filter_stage = None
        # 刚点完「确定」→ 队长列表已回到第一屏，下一拍不必再上翻
        self._captain_list_at_top = False
        self._picked_subject = False
        self._picked_index = 0
        self._subject_confirmed_at = 0.0
        self._match_flags = new_match_flags()
        self._subject_dumps = 0
        self._skill_dumps = 0
        self._stock_dumps = 0
        # 选择笔记页的限流标记（2026-10-30：同一页重复点击）
        self._note_auto_done = False
        self._note_next_tries = 0
        # 转盘（钓鱼 / 做饭 等）：点一次后锁定 8 秒（后面是动画，界面文字不变）
        self._wheel_clicked_at = 0.0
        # 上一局的六维不能带进新的一局（换角色 / 换存档时监控页会显示别人的数值）。
        # 下一次进休息室会拍新快照（见 parsers.snapshot_lounge），很快就填回来。
        # `_attr_caps`（六维上限）同理：不同角色上限不同，沿用上一局会算错缺口。
        self._attr_caps = {}
        info = getattr(self, "info", None)
        if isinstance(info, dict):
            info.pop("attrs", None)
            # 「卡住干预」那一行的上一次结论也别留着（新一局从头数点击）
            info.pop("stuck", None)
            info.pop("prep_wait", None)
            info.pop("prep_hint", None)
            # 技能是**一局一个角色**的量（`handle_skill_select` 每选一次 +1），
            # 必须每局清零。2026-11-10 实跑：只在 enable 时清 → 8 局攒成
            # 「彩1 金37 白9」→ 监控页分数预测 9444，而注册球员页真值 7703
            # （真值 1 彩 + 4 金 + 2 白 = 325 分，一局只有 5 次三选一）。
            info.pop("skill_gained", None)
            info.pop("skill_last", None)

    # ---------- 刷到目标分（2026-12-12：多角色队列已删除） ----------

    def target_score(self):
        """刷分目标；没勾「刷到目标分」→ None（跑完一局就结束）。

        勾了但没填分（0）→ 一直练，由 `最大局数` 兜底。
        """
        if not self.config.get("刷到目标分"):
            return None
        try:
            return int(self.config.get("目标分") or 0)
        except (TypeError, ValueError):
            return 0

    def note_run_score(self, texts):
        """在「恭喜获得 / 训练奖励」页读**这一局要判定的球员评分**（每局只记第一次）。

        队长 → 位置（`roster.position_of`）→ 那一列的四位数评分。
        读不到就返回 None 且**不改** `_run_score`：这一局按「未达标」处理，
        同一个队长再练一局（宁可多练，不许假达标）。
        """
        if getattr(self, "_run_score", None) is not None:
            return self._run_score
        captain = self.effective_captain()
        if not captain:
            return None
        ratings = self.read_squad_ratings(texts)
        pos = roster.position_of(captain)
        score = ratings.get(pos) if pos else None
        if score is None:
            # 页面淡入的第一拍 OCR 必读不到（2026-11-10 实跑 4/4 都是下一拍才成功），
            # 这里报 warning 会每次都吓人一跳；真读不到由局末收账补一条。
            self.log_debug(f"读不到队长「{captain}」（位置 {pos}）的评分"
                           f"——这一页读到 {ratings or '空'}，下一拍再读")
            return None
        self._run_score = score
        self.log_info(f"本局评分：{captain}（{pos}）{score}"
                      f" / 目标 {getattr(self, '_run_target', 0) or '未填'}")
        return score

    def continue_after_round(self):
        """一局结束：刷到目标分就再开一局。返回 True = 接着跑。

        用户 2026-11-04 口径：「跑完当前局再换」——判定点在一局终点
        （`注册球员 → 回大厅`），不在训练中途；中途达标的也不打断这一局。
        """
        # 用户 2026-11-11 口径：一局结束读一次「刷到目标分」——
        # 中途取消 = 这局跑完就停，不再开新局。只在结束判定读，不碰开局。
        if not self.config.get("刷到目标分"):
            if getattr(self, "_run_target", 0):
                self.log_info("「刷到目标分」已取消 → 跑完这局就停，不再开新局", notify=True)
            return False
        target = self.target_score() or 0
        self._run_target = target
        configured = self.configured_captain()
        captain = self.effective_captain()
        score = getattr(self, "_run_score", None)
        results.record(self, score)
        if score is None:
            self.log_warning(f"整局都没读到队长「{captain or '未识别'}」的评分 → 本局按未达标算")
        if target and score is not None and score >= target:
            self.log_info(f"第 {self._round_no} 局收账：{captain} 评分 {score}"
                          f" / 目标 {target} → 达标", notify=True)
            self.log_info(f"已刷到目标分 {target} → 提前终止", notify=True)
            return False
        if not configured:
            if getattr(self, "_run_captain", ""):
                self.log_info("「指定队长」已取消 → 跑完这局就停，不再开新局", notify=True)
                return False
            # 没指定队长：游戏恢复上一次的选择，下一局开局会重新识别实际队长
            # （只写运行期 `_style_name`，不回写 `指定队长`）。
            self.log_info(f"未指定队长 → 沿用本局队长「{captain or '未识别'}」再开一局",
                          notify=True)
        else:
            self.log_info(f"第 {self._round_no} 局收账：{captain} 评分 {score}"
                          f" / 目标 {target or '未填（一直练）'} → 未达标，再练一局", notify=True)
        self.prepare_next_round()
        return True

    def prepare_next_round(self):
        """下一局前清流派与运行期状态；流派只认配置，队长只决定开局选谁。"""
        self.reset_style()
        captain = self.configured_captain()
        self._run_score = None
        self.reset_run_state()                 # 含 _register_stage / 卡死计数 / 六维快照
        self.log_info(f"下一局 → {captain or '（沿用游戏队长）'}"
                      f"｜目标 {getattr(self, '_run_target', 0) or '未填'} → 回大厅开新局",
                      notify=True)

    def snap_event(self, handler_name, texts, frame=None):
        """事件命中时存一帧 + 一份 OCR 摘要，供报告页「事件 ↔ 截图」配对。

        frame 必须是**本拍识别用的那一帧**（run() 里在 handler 之前取好）。
        不传才退回 self.frame —— 那时 handler 已经点过，可能已经是下一页，
        这就是 2026-10-30 用户反馈「截图没截到正确时间点」的原因。

        限流与落点都在 `evidence.EvidenceSink.snap_event`；这里只决定**哪些**
        handler 值得存一帧（业务口径，见 SNAP_HANDLERS）。
        """
        if handler_name not in SNAP_HANDLERS:
            return
        self.evidence.snap_event(
            handler_name, texts,
            self.frame if frame is None else frame,
            clicks=getattr(self, "_tick_clicks", None))

    @staticmethod
    def _signature(texts):
        """界面指纹：只看**文字内容**，不看位置。

        坑（2026-10-26）：之前把坐标也算进指纹，动画/滚动时文字位置抖动 20px 就变，
        结果每一拍都被当成"新界面"。

        现在它用于两处：①「点击后没变化」判据（`_sig_after_click`）；
        ② 卡住看门狗的「界面有没有变」（`_sig_changed_at`）。
        卡住另有一条「同一天攒了多少」（`day_stuck_step`）：顶栏数字/星标每拍都在闪，
        指纹一直在变，靠它判卡死只会永远判不出来。
        """
        return hash("|".join(sorted(t.name for t in texts)))

    #: 未知页面「试一下推进」时排除的按钮词——只点标题/正文，不点可能是按钮的文字
    UNKNOWN_BUTTON_WORDS = ("下一步", "关闭", "确定", "继续", "领取", "返回",
                            "开始", "购买", "取消", "跳过", "前往", "进入",
                            "退出", "放弃", "领取奖励")

    def _skip_button_exempt(self, texts):
        """带「跳过」按钮的画面是剧情/过场：清 unknown 计数并点「跳过」。

        只认整词「跳过」（exact_text），不按包含匹配——防正文里出现「跳过」误命中。
        """
        skip = self.exact_text(texts, ("跳过",))
        if skip is None:
            return False
        self._unknown_key = None
        self._unknown_count = 0
        self.click_box(skip, after_sleep=0.35)
        return True

    def _unknown_anchor(self, texts):
        """未知页面上用于「试一下推进」的文字：最大的非按钮文本。

        顶栏的日期/专注/零用钱不是推进控件（2026-12-08 买扭蛋提示页
        把 `44/130` 当锚点连点了两下），按 y 坐标排除顶栏。
        """
        def _panel_stat(t):
            """雪原属性面板/建筑卡/纯数字动画文字不是推进控件。"""
            s = t.name.strip()
            cx = (t.x + t.width / 2) / max(self.width, 1)
            cy = (t.y + t.height / 2) / max(self.height, 1)
            if cy >= 0.66 and cx < 0.72:
                return True
            if cx < 0.28 and 0.20 <= cy <= 0.72:
                return True
            if sum("\u4e00" <= ch <= "\u9fff" for ch in s) < 2:
                return True
            return ("/" in s or "%" in s) and any(ch.isdigit() for ch in s)

        # 雪原休息室/科目/结算过渡页：带建筑卡时任何文字都不是推进锚点，宁可等下一拍
        joined = " ".join((t.name or "") for t in texts)
        if "球场" in joined and "餐车" in joined and "营舍" in joined:
            return None
        cands = [t for t in texts
                 if len(t.name.strip()) >= 2
                 and (t.y + t.height / 2) / self.height >= 0.16
                 and not any(w in t.name for w in self.UNKNOWN_BUTTON_WORDS)
                 and not _panel_stat(t)]
        if not cands:
            return None
        return max(cands, key=lambda t: len(t.name.strip()))

    # ---------- 点击流水 ----------

    def click(self, x=-1, y=-1, *args, **kwargs):
        """转发 ok 的 click，同时把每次点击写进 logs/clicks.jsonl。

        为什么要再包一层：ok 自带 click 只在传了 name 时才打坐标日志，而业务代码
        大多不传 name，事后无法复盘「第几秒点了哪里、当时是什么界面」。
        另外卡住判据要**数点击**（`note_day_home_click`）：所有点击都走这一个漏斗，
        handler 里点几次就数几次，不怕漏。
        """
        at = time.time()
        px, py = self._click_point(x, y)
        record = {
            "at": round(at, 3),
            "iso": time.strftime("%H:%M:%S", time.localtime(at)) + f".{int(at % 1 * 1000):03d}",
            "step": self._steps,
            "state": self._last_state or "",
            "name": kwargs.get("name") or "",
            "x": px,
            "y": py,
            "key": kwargs.get("key", "left"),
            "ok": True,
        }
        try:
            return super().click(x, y, *args, **kwargs)
        except Exception as e:                       # noqa: BLE001
            record["ok"] = False
            record["error"] = f"{type(e).__name__}: {e}"
            raise
        finally:
            if self._click_skipped(at):
                # 闸门拦下的点击（暂停/停止/抢不到前台）根本没发出去：
                # 既不算「最近一次点击」（否则看门狗会以为点过），也不计入当天点击数。
                # 2026-11-10 19:10 实跑：暂停中点了「安心按摩」，日志里有 left_click，
                # 实际一下都没发，看门狗照样接管 3 次后停任务。
                record["ok"] = False
                record["skipped"] = True
            else:
                # 点击**完成**时刻才算「最近一次点击」：用户抢鼠标时 interaction 会在
                # click 里面暂停几秒，用开始时刻计时会让统计把这段让路算成空档。
                self._last_click_at = time.time()
                # 卡住判据②：同一天点击数 +1（`stuck_takeover` 用它判「一天点了多少下」）
                self.note_click()
            self._journal_click(record)
            # 记进本拍点击列表，snap_event 会把它写进事件 json（报告「内容」列）
            tick_clicks = getattr(self, "_tick_clicks", None)
            if tick_clicks is not None:
                tick_clicks.append({"name": record["name"], "x": px, "y": py})

    def _click_skipped(self, at):
        """这次 click 是不是被闸门拦下了（暂停/停止/抢不到前台），没真正发出去。"""
        interaction = getattr(self, "_gate_interaction", None)
        return getattr(interaction, "last_skip_at", 0.0) >= at

    @staticmethod
    def _click_point(x, y):
        """把 Box / Box 列表 / 相对坐标换算成可读的像素点，只用于存证。"""
        if isinstance(x, (list, tuple)):
            x = x[0] if x else -1
        if hasattr(x, "width") and hasattr(x, "height"):
            return int(x.x + x.width / 2), int(x.y + x.height / 2)
        return x, y

    # ---------- 卡住就立刻接管（2026-11-04 用户口径：两条判据都要） ----------
    #
    # 用户原话：「两个方法都要，点击 3 秒无响应要立刻接管，同一天点击超过 100 下要
    #            立刻接管，2000 步的限制不要了。」
    #
    #   判据①「点击无响应判定(秒)」=3：界面指纹超过 3 秒没变、而且这段时间里**点过**
    #        → 点了没反应（不是干等动画）→ 立刻接管；
    #   判据②「单日最大点击数」=50：同一天累计点击超过 50 下还没换天 → 立刻接管。
    #        **日期一更新就归零**（`day_counter_step`），正常的一天碰不到。
    #
    # 「接管」= 存证 logs/debug/ + 清掉当天拦路标记 + 点**页面上第一个按钮**继续推进，
    # **不**停任务；同一天接管 3 次还推不动才停（防无限空点）。
    # 声明表 `handlers/__init__.py: DAY_BUDGET_EXEMPT`（比赛快进 / 注册球员 / 赛前准备）
    # 两条都不算 —— 那些页合法连跑几百拍、也不换天。

    def day_counter_step(self, texts=None):
        """每拍更新「同一天」计数器（用户口径：**日期更新以后计数器重置**）。

        计数器都挂在当前日期键 `_day_key` 上：
          - `_day_clicks`：这一天点了多少下（判据②的输入，在 `note_click` 里累加）；
          - `_day_fixes`：这一天接管过几次（到 3 就停）。

        只认**读到新日期**才归零；看不到日期的帧不动日期键（分不清有没有换天就不猜），
        但点击照常累计 —— 否则停在无日期页面上空转就没人管了（2026-11-04 用户口径）。
        """
        week, day = self.current_day(texts)
        key = (week, day) if (week is not None and day is not None) else None
        if key is not None and key != getattr(self, "_day_key", None):
            prev = getattr(self, "_day_key", None)
            if prev is not None:
                self.log_info(
                    f"日期更新 {prev} → {key}：卡住计数器归零"
                    f"（上一天点击 {getattr(self, '_day_clicks', 0)} 下 / "
                    f"接管 {getattr(self, '_day_fixes', 0)} 次）")
            self._day_key = key
            # 换天=新的训练日主界面。_hub_ticks 是「这页已经看到第几拍」，
            # 不清零会让第一天的一拍被当成“不是第一拍”，直接在半黑画面上决策。
            self._hub_ticks = 0
            self._event_at = None
            self._day_clicks = 0
            self._day_fixes = 0
        return key

    def _stuck_exempt(self):
        """这一拍所在页的 handler 是否声明了「合法长跑、不算卡住」。

        声明表在 `handlers/__init__.py: DAY_BUDGET_EXEMPT`（谁长跑谁声明），
        flow 这边不认识任何具体 handler 名字 —— 和 `STALL_LIMITS` 同一套做法。

        `ImportError` 兜底：`reload_tasks` **不重载 `handlers/` 子包**（见
        `docs/PROMPT_PLAYBOOK.md`），热更时旧模块里可能没有这张表 —— 那就按
        「没有豁免」处理并告警一次，别把任务直接炸掉。
        """
        try:
            from src.tasks.training.handlers import DAY_BUDGET_EXEMPT  # 局部导入，避开环
        except ImportError:
            if not getattr(self, "_day_exempt_warned", False):
                self._day_exempt_warned = True
                self.log_warning("handlers.DAY_BUDGET_EXEMPT 不存在（热更未重载 handlers/）"
                                 "→ 长跑页也会被判卡住，建议重启进程")
            return False
        return getattr(self, "_last_state", None) in DAY_BUDGET_EXEMPT

    def reset_day_home(self, key=None):
        """同一天计数器归零（新的一局 / 换了一天 / 接管之后）。"""
        self._day_key = key
        self._day_clicks = 0
        self._day_fixes = 0

    def note_click(self):
        """`click()` 每点一下都会调这里：同一天点击数 +1（判据②的输入）。"""
        self._day_clicks = getattr(self, "_day_clicks", 0) + 1

    def stuck_takeover(self, texts, frame=None):
        """卡住 → 立刻接管。返回 True = 这一拍已处理（主循环 continue）。

        两条判据任一命中就动手（用户 2026-11-04 口径）：
          ① 界面指纹超过 `点击无响应判定(秒)` 没变化，且这段时间里点过（点了没反应）；
          ② 同一天累计点击超过 `单日最大点击数`，日期还没更新。

        接管三件事：存证 → 清掉当天拦路标记 → 点页面上第一个按钮继续；同一天 3 次才停。
        """
        if self._stuck_exempt():
            return False
        key = getattr(self, "_day_key", None)
        tag, why = None, ""
        noresp = float(self.config.get("点击无响应判定(秒)") or 3)
        click_limit = max(1, int(self.config.get("单日最大点击数") or 50))
        changed_at = getattr(self, "_sig_changed_at", 0.0)
        clicked_at = getattr(self, "_last_click_at", 0.0)
        idle = time.time() - changed_at
        clicks = getattr(self, "_day_clicks", 0)

        if changed_at and clicked_at >= changed_at and idle >= noresp:
            tag = f"noresp{int(noresp)}s"
            why = f"点了之后界面 {idle:.1f} 秒没变化（上次动作：{self._last_state}）"
        elif clicks > click_limit:
            tag = f"clicks{click_limit}"
            where = f"第{key[0]}周 星期{key[1]}" if key else "当前页看不到日期"
            why = f"{where}：这一天已经点了 {clicks} 下，日期还没更新"

        if tag is None:
            return False
        # 选队长页（训练核心）不能走接管：页面上的「下一步」= 确认**游戏恢复的旧队长**，
        # 2026-12-03 08:48 实跑就在这页点了「下一步」，配置的和歌初咲被静默换成了希雅·奥黛拉。
        # 用户 2026-10-30 口径：指定队长找不到就停，不许自动改选 → 这里也停。
        if self.exact_text(texts, ("训练核心",)) is not None:
            self._abort_reason = (
                "训练核心页（选队长）卡住：接管点「下一步」会确认游戏旧队长，"
                "按「指定队长不许自动改选」口径停任务")
            self.dump_debug(texts, f"{tag}_captain", frame)
            self.log_error(self._abort_reason, notify=True)
            return True
        self._day_clicks = 0                       # 先归零，接管这一下不算进新一轮
        self._day_fixes = getattr(self, "_day_fixes", 0) + 1
        self._sig_changed_at = time.time()
        self.dump_debug(texts, tag, frame)
        self.log_warning(
            f"{why} → 立刻接管：已存证（本局 debug/），清掉当天拦路标记后点第一个按钮继续"
            f"（第 {self._day_fixes}/3 次接管）", notify=True)
        info = getattr(self, "info", None)
        if isinstance(info, dict):
            who = f"第{key[0]}周 星期{key[1]}" if key else "无日期页"
            info["stuck"] = f"{who} · 已接管 {self._day_fixes} 次（{tag}）"
        if self._day_fixes >= 3:
            self._abort_reason = f"{why}；同一天接管 3 次仍然推不动（已存证（本局 debug/））"
            self.log_error(self._abort_reason, notify=True)
            return True                            # 下一拍 run() 看到 _abort_reason 就退出
        self._clear_day_home_brakes()
        if not self._stuck_advance(texts):
            self._stuck_first_button(texts)
        return True

    def _stuck_advance(self, texts):
        """卡住接管时先点「推进型」按钮；点不到返回 False（交给 `_stuck_first_button`）。

        只点这三类，**永远不点「确定」**：
          1. `下一步` / `决定`（`labels.BUTTONS`，全等匹配）；
          2. `labels.TAP_TO_CONTINUE_TEXTS` 的过场提示（全等，不用包含匹配）。

        为什么不点「确定」：扭蛋/游戏厅的选卡页整页没有「购买」字样，页面上
        只有「确定」—— 一点就是花零用钱，而且绕过专属 handler 的品质/精力判断。
        两段式页面（选卡 → 确定）推不动，就让 3 次接管后的停任务兜底。

        2026-11-08 事故：接管原本无条件点屏幕中央，而炒股选股页中央就是中间
        那张卡 → 三次接管全白费、一分钟后停任务（`logs/debug/1108-231656_noresp3s`）。
        """
        for key in STUCK_ADVANCE_BUTTONS:
            if self.click_button(key, texts=texts, after_sleep=0.35, must=False):
                self.log_warning(
                    f"卡住接管：点「{labels.BUTTONS[key][0]}」推进（不再点中央）")
                return True
        for text in labels.TAP_TO_CONTINUE_TEXTS:
            target = self.exact_text(texts, (text,))
            if target is not None:
                self.click_box(target, after_sleep=0.35)
                self.log_warning(f"卡住接管：点「{text}」过场提示推进（不再点中央）")
                return True
        return False

    def _stuck_first_button(self, texts):
        """兜底点击：点页面上**第一个**按钮（最上面那个），**绝不点屏幕正中**。

        2026-12-10 用户口径：「看门狗不允许点屏幕中间，把默认位置改到第一个按钮
        的位置，这个看门狗误点发生好多次了」——屏幕正中在二选一页正好压中
        **第二个**选项（「让我接着玩吧 / 再也不玩了」那次就是这么选错的），
        在选卡页则是中间那张卡（2026-11-08 炒股页三次接管全点在卡上）。

        顺序：
          1. 竖排选项组里最上面那个（`choice_candidates`，和「先选第一个」同源）；
          2. 底部居中的黄色推进按钮（结算页那种「下一步」）；
          3. 黄色按钮里最靠上的一个；
        都没有就**不点**：下一拍重读，同一天 3 次接管会停任务 —— 盲点正中只会
        再制造一次误选。
        """
        bars = self.choice_bar_options(texts)
        if bars:
            pick = bars[0]
            self.click_box(pick["name_box"] or pick["bar"], after_sleep=0.3)
            self.log_warning(
                f"卡住接管：点第一个长条选项「{pick['name']}」（不再点中央）")
            return True
        opts = self.choice_candidates(texts)
        if opts:
            pick = min(opts, key=lambda t: t.y)
            self.click_box(pick, after_sleep=0.3)
            self.log_warning(
                f"卡住接管：点第一个选项「{pick.name.strip()}」（不再点中央）")
            return True
        box = pages.bottom_advance_button(self)
        if box is not None:
            bx, by, bw, bh = box
            self.click(int(bx + bw / 2), int(by + bh / 2), after_sleep=0.3)
            self.log_warning("卡住接管：点底部黄色按钮（不再点中央）")
            return True
        buttons = sorted(self._yellow_buttons(), key=lambda b: b[1])
        if buttons:
            bx, by, bw, bh = buttons[0]
            self.click(int(bx + bw / 2), int(by + bh / 2), after_sleep=0.3)
            self.log_warning("卡住接管：点页面上第一个黄色按钮（不再点中央）")
            return True
        self.log_warning("卡住接管：本页没有按钮/选项可点 → 不点（不再点中央）")
        return False


    def _clear_day_home_brakes(self):
        """干预时的「纠错」：清掉会**把这一天堵死**的当天标记。

        这些标记都是「做过了就不再试」的语义，一旦它们在没成功的路径上被置位，
        这一天就彻底推不动了（商店点了两次没开、出行标记写脏、科目选过…）。
        清掉以后同一天的决策会从头再走一遍，**进程就继续往前了**。

        不动的东西：`_register_stage`（一局终点的账，清了下一次会重复注册）、
        `_shop_day`（今天真的进过店，清了会重复买东西）、`_style*`（流派是队长的属性）。
        """
        self._no_change = 0
        self._sig_after_click = None
        self._stuck_rounds = 0
        self._loop_handler = None
        self._loop_count = 0
        # 商店入口的「今天试过几次」（late_shop_step）
        self._shop_try_key = None
        self._shop_try_count = 0
        self._shop_at = 0.0
        # 训练日主界面的「等出行按钮」计数 / 头一拍不决策（handlers/__init__.py: LEAVE_RESETS）
        self._hub_ticks = 0
        self._event_at = None
        self._outing_wait = 0
        self._outing_clicks = 0
        # 笔记 / 科目 / 转盘这些「已经做过」的瞬时标记
        self._note_auto_done = False
        self._note_next_tries = 0
        self._picked_subject = False
        self._picked_index = 0
        self._wheel_clicked_at = 0.0
        # 今天去过的地点：卡住的很可能就是「记成去过了、其实没进去」
        state = self.day_state()
        state.visited = set()
        state.current_step = None
        self.log_info("干预纠错：已清掉当天拦路标记（商店试次/出行/笔记/科目/已去地点）")

    def _journal_click(self, record):
        """点击流水落盘（单点归口：`evidence.EvidenceSink.click`，每行带 round）。"""
        self.evidence.click(record)

    def dump_debug(self, texts, tag, frame=None):
        """点不动的时候存一份「调试包」：截图 + OCR + 最近动作 + 线程。

        用户口径（2026-10-26）：连续点 3 次界面没变化就要开始 debug。
        产物在当前局目录的 `debug/<时间>_<tag>/`（落点见 `evidence.EvidenceSink`）。
        frame 同样要传**本拍识别那一帧**，否则存的是点击后的画面。
        """
        summary = (f"step={self._steps} last={self._last_state} "
                   f"no_change={self._no_change} rounds={self._stuck_rounds} "
                   f"day={getattr(self, '_day_key', None)}"
                   f" clicks={getattr(self, '_day_clicks', 0)}"
                   f" fixes={getattr(self, '_day_fixes', 0)}")
        folder = self.evidence.dump_debug(
            texts, tag,
            self.frame if frame is None else frame,
            summary=summary, actions=list(self._recent_actions))
        if folder:
            self.log_info(f"调试包已保存：{folder}")

    def _note_page(self, texts):
        """旁路页面分类：记录「这一帧是什么页面」，并把 PageID 返回给调用方。

        2026-11-13 全局方案阶段 1：先把 PageID 和实际命中的 handler 对照，
        差异清零后再把 `_handle_any` 切成「先分类、再分派」。
        2026-11-14 阶段 2：已经切了 —— 调用方用返回值做**路由**，
        分类器只当加速器，路由失败照旧全量遍历。

        失败时只记 debug，绝不影响主流程。
        """
        from src.tasks.training.pages import (classify_page,      # 局部导入，避开导入环
                                              only_expected_overlaps)

        try:
            page, candidates = classify_page(self, texts)
        except Exception as e:                                  # noqa: BLE001
            self.log_debug(f"页面分类异常：{type(e).__name__}: {e}")
            return None
        prev = getattr(self, "_page_id", None)
        self._page_id = page
        if page != prev:
            self.log_info(f"页面分类：{prev or '?'} → {page or 'unknown'}"
                          f"（候选 {list(candidates)}）")
        elif (len(candidates) > 1 and candidates != getattr(self, "_page_conflict", ())
              and not only_expected_overlaps(page, candidates)):
            self.log_warning(f"页面分类冲突：{list(candidates)} → 暂取 {page}")
        self._page_conflict = candidates
        return page

    def _handle_any(self, texts, frame=None):
        page = self._note_page(texts)
        # 大厅子菜单（强化/招募/卡池…）：玩家自己点进去的，任务一律不动，
        # 也不要走「不认识的界面 → 点屏幕中央」兜底（2026-10-28 用户反馈：
        # 强化页被当成三选一点升级卡、招募页被 story_arrow 点了一下）。
        if self.is_lobby_subpage(texts):
            return True
        # 阶段 2：先分类、再分派（2026-11-14）。
        # 分类器认出页面 → 先试这个页面对应的 handler；**跑不到就照旧全量遍历**。
        # 顺序遍历里沉淀了踩坑的教训（「共用『下一步/确定』的必须排在专属
        # handler 之后」），所以分类器只当**加速器**，绝不排除任何 handler ——
        # 最坏情况 = 现在的行为（多跑几个 handler 的判据而已）。
        if page is not None:
            for first in self._routed_handlers(page):
                if self._try_handler(first, texts, frame):
                    return True
        for handler in self.HANDLERS:
            if self._try_handler(handler, texts, frame):
                return True
        # 选项页复检中：这一拍**什么都不点**（几何/内容没达标时可能是动画
        # 没出来，让别的 handler 接手就会点错 —— 2026-12-29 用户口径）。
        if getattr(self, "_choice_retry", False):
            return True
        return False

    def _routed_handlers(self, page):
        """这个页面对应的 handler 列表（按顺序表里的先后；没有就空）。"""
        from src.tasks.training import page_handlers   # 局部导入，避开导入环

        names = page_handlers.handlers_for(page)
        if not names:
            return []
        by_name = {h.__name__: h for h in self.HANDLERS}
        return [by_name[n] for n in names if n in by_name]

    def _try_handler(self, handler, texts, frame):
        """跑一个 handler；命中了就把这一拍记成它的动作。"""
        clicked_at = getattr(self, "_last_click_at", 0.0)
        try:
            if not handler(self, texts):
                return False
        except TaskDisabledException:
            # 识别失败兜底要求停任务：必须穿透，不能被这里的 catch-all 吃掉
            raise
        except Exception as e:
            self.log_error(f"{handler.__name__} 异常: {type(e).__name__}: {e}")
            return True  # 吞掉这一拍，避免同一异常反复刷屏
        self._last_state = handler.__name__
        self._ui_event(handler, texts)
        self.snap_event(handler.__name__, texts, frame)
        self._recent_actions.append(f"step{self._steps} {handler.__name__}")
        # 只有 handler **真点过**才武装「点击后没变化」判据：等待型 handler
        # （专注恢复喝药后的 2.5 秒禁点窗）每拍返回 True 但一下不点，旧写法
        # 每拍都重新武装 → 3 拍后点屏幕正中，正中是药剂图标
        # （2026-12-04 实跑 logs/1204-144517_第2局_和歌初咲/debug/1204-144531_nochange3）。
        if getattr(self, "_last_click_at", 0.0) != clicked_at:
            self._sig_after_click = self._signature(texts)
        else:
            self._sig_after_click = None
            self._no_change = 0
        self.log_debug(f"命中 {handler.__name__}（第 {self._steps} 步）")
        # 各 handler 的瞬时状态由它自己声明（handlers/__init__.py: LEAVE_RESETS），
        # 命中别的界面时自动清零。这里**不再用 handler 名字字符串判断** ——
        # 那种写法每加一个 handler 都要回来改本函数（2026-11-01 重构）。
        self._reset_handler_leave_states(handler.__name__)
        # ---- 同一个 handler 连续命中太多次 = 这一页怎么点都推不动 ----
        # 声明表在 handlers/__init__.py: STALL_LIMITS（谁需要谁声明）。
        # 「点 3 次没变化」那套看门狗靠**界面指纹不变**，而顶栏数字/星标
        # 每拍都在闪时指纹每拍都变 → 永远不触发（2026-10-04 实跑：
        # 「选择憋气难度」页把「确定」点了 1019 次、烧掉 1200 步）。
        if handler.__name__ == getattr(self, "_loop_handler", None):
            self._loop_count = getattr(self, "_loop_count", 0) + 1
        else:
            self._loop_handler, self._loop_count = handler.__name__, 1
        limit = _stall_limits().get(handler.__name__)
        if limit and self._loop_count >= limit:
            self.dump_debug(texts, f"loop{self._loop_count}", frame)
            self._abort_reason = (
                f"{handler.__name__} 连续 {self._loop_count} 拍命中同一页"
                "却推不动（已存证（本局 debug/））")
            self.log_error(self._abort_reason, notify=True)
        return True

    def _ui_event(self, handler, texts=None, detail=None, event=None):
        """把本拍命中的 handler 写进 info，供「监控」页显示。

        只写三个键：action（当前动作）、style（流派）、timeline（最近事件）。
        不参与业务逻辑，写失败也不影响流程。

        时间线的 `detail` 是**本拍识别到的文字**（`summary_texts`），
        看得到「当时屏幕上有什么」，比只写 handler 名好复盘；
        步数/全名另存 `step` / `handler`（UI 暂不显示，排障时用）。

        `detail` / `event` 传了就用传的（handler 自己算好评分再写一条）；
        不传时只有 `TIMELINE_EVENT_NAMES` 里声明过的一次性节点才记。
        """
        try:
            info = getattr(self, "info", None)
            if not isinstance(info, dict):
                return
            module = handler.__module__.rsplit(".", 1)[-1]
            area = UI_AREAS.get(module, "流程")
            name = handler.__name__.removeprefix("handle_")
            info["action"] = f"{area} · {name}"
            # 用 self.style：没识别队长时它自己会兜底成「训练流」，
            # 这才是脚本实际在跑的流派（旧版写「未定」，监控页就看不到真实值）
            info["style"] = self.style
            info["style_known"] = self.style_known
            # 只记一次性节点：没声明 event 名的每拍页面一律不写（只更新「当前动作」）
            if detail is None and handler.__name__ not in TIMELINE_EVENT_NAMES:
                return
            area = event or TIMELINE_EVENT_NAMES.get(handler.__name__, area)
            events = info.get("timeline")
            if not isinstance(events, list):
                events = []
            events.insert(0, {
                "time": time.strftime("%H:%M:%S"),
                "event": area,
                "detail": detail if detail is not None else summary_texts(texts),
                "result": "成功",
                "step": self._steps,
                "handler": name,
            })
            del events[UI_EVENT_LIMIT:]
            info["timeline"] = events
        except Exception as e:                       # noqa: BLE001
            self.log_debug(f"写入监控信息失败: {type(e).__name__}: {e}")

    def arcade_still_playing(self, texts):
        """游戏厅小游戏还在播动画吗？

        买完小游戏后画面只有顶栏、没有按钮（角色站在球场中间那种）。
        用户 2026-10-29 口径：小游戏会自己打完，**一直等到动画结束**就行。
        这里用「有没有重新出现已知界面标记」判断，不按时间猜。
        """
        if not getattr(self, "_arcade_wait_since", 0.0):
            return False
        names = "".join(t.name for t in texts)
        return not any(k in names for k in ARCADE_WAIT_MARKS)

    @property
    def style(self):
        """当前流派 —— 先选流派并存进「指定流派」，监控页可随时改。

        2026-12-13：队长只决定开局选谁，不改流派。
        快速接手流程：进训练时既没有流派也没有队长 → 不再点日历，
        开局直接提示去监控页选流派（2026-12-11 用户口径）。
        还没定下来时仍按「训练流」兜底（只作为异常路径的默认值）。
        """
        return getattr(self, "_style", None) or "训练流"

    @property
    def style_known(self):
        """流派定了没有？没定说明配置/监控页都没选（或队长不在角色表）。"""
        return bool(getattr(self, "_style", None))

    def reset_style(self):
        """清空流派（新的一局 / 接管一局）：下一拍由 `resolve_style_by_config` 重新定。

        日历识别的状态机和计数器必须一起清：ok-script 复用同一个 Task 实例，
        上一局停在「抓名字」且 tries 已到 3，新局会直接进「抓名字」→ 一次读不到就放弃。
        """
        self._style = None
        self._style_name = None
        self._style_pending = False
        self._style_probe_state = None
        self._style_return_tries = 0
        self._style_calendar_tries = 0

    def apply_style_choice(self):
        """监控页改了「指定流派」→ **立即生效**（用户 2026-11-23 口径）。

        配置的流派直接换 `_style`，下一拍决策就用新流派。当天已经去过/买过
        的记录是事实，不回滚；剩余行程按新流派重算（`DayState.style` 每拍同步）。
        正在点日历识别中途接手局时改流派 → 停止识别，按新流派跑。
        """
        name = getattr(self, "_style_name", None)   # 队长身份不是流派，保留
        self.reset_style()
        self._style_name = name
        if self.resolve_style_by_config():
            self.normalize_captain_style()
            return True
        self._abort_reason = "流派未选择：请在监控页选择流派（或指定队长）"
        self.log_error(f"{self._abort_reason} → 停止本局", notify=True)
        return False

    def configured_captain(self):
        """本次 run 的「指定队长」：只读界面配置，绝不写回（用户 2026-11-07 口径）。"""
        return (self.config.get("指定队长") or "").strip()

    def effective_captain(self):
        """这一局实际用的队长：指定队长优先，没有就用本局识别到的。

        不指定队长时，选队长页/日历读到的名字只写 `_style_name`（运行期），
        不回写 `指定队长` —— 配置里始终是「没指定」，但位置/评分照常可用。
        """
        return self.configured_captain() or (getattr(self, "_style_name", "") or "").strip()

    def normalize_captain_style(self):
        """流派与队长解耦（2026-12-30）：4 带 1 时队长可以不属于主流派，不清队长。

        流派由右上「队伍能力」人数最多的那行决定，队长由「指导」徽章决定，
        两者本来就可以不同（例：4 商店流 + 1 扭蛋流队长 → 跑商店流、队长仍是扭蛋流角色）。
        保留方法名给旧调用点用，不再修改配置。
        """
        return False

    def apply_configured_captain(self):
        """「指定流派」/ 选中的队长 → 定流派，**不点日历**。

        2026-10-30 用户反馈「星期二为什么开日历了，没这个设置吧」：
        旧代码的「指定队长」只用于在选择队长页挑卡（handlers/entry.py），
        从没写进 `_style`；而 `_style` 的唯一赋值点是日历解析
        （handlers/training.py:handle_training_plan）。于是只要队长不是从日历读的，
        第一个训练日就必然触发 `handle_style_probe` 去点左上角日历
        （该主动点日历机制已于 2026-12-11 删除），
        跟「配置里填了队长就开局有流派」的注释完全不一致。

        2026-11-23：与 `resolve_style_by_config` 合并（原来两处同一套查表）。
        """
        return self.resolve_style_by_config()

    def weekend_priority(self, day=None, st=None, texts=None):
        """今天该去的地点（有序）。

        **判断已搬到 `training/places/map.py`**（地图 = 决策模块）：
        训练流按缺口选动作、扭蛋流的「先抽扭蛋再打工」、两个开关过滤都在那里。
        这里保留旧名，让现有调用点不用改。
        """
        return self.today_places(day, st, texts)

    def rest_threshold(self, day=None):
        """「精力」门槛（**默认只给两处用，不再决定普通训练日是否休息**）。

        2026-11-15 用户口径：训练日一律先进科目页，精力低也先试
        （`daycycle.training_day_action`）；本函数的门槛还剩两处：
          1. **周四硬阈值**：扭蛋流 / 小游戏流 50 —— 低精力休息是为了保证
             周五能进出行地图（`training_day_action` 的例外分支）；
          2. **第4周周三挑科目**：要求「训练后精力 ≥ 这个值」（`stamina_gate_day`）；
          3. **商店流周五**：要求训练后精力 ≥ `rest.friday_after_threshold`
             （2026-12-26 用户口径：≥25 就练，<25 休息）；
          4. **训练流周五**：要求训练后精力 ≥ `rest.friday_training_after_threshold`
             （2027-01-01 用户口径：≥50 就练，<50 或读不到休息，保周六/周日加训）。
        2026-11-17 用户口径：周四硬阈值 60 → 50（与基础阈值相同，等于周四
        不再比平时早休息 10 点）。
        用户 2026-11-04：**扭蛋流 / 小游戏流**在周四有硬阈值 **50**
        （`rest.thursday_threshold` + `Style.thursday_rest`，取代旧的「周二 65」）；**其它流派
        （训练流 / 商店流）周四没有特殊限制**，只遵守策略参数
        `rest.stamina_threshold`（`strategy/params.json`）。
        周二现在没有任何特殊阈值（旧的周二 65 / 周二 60 已删除）。
        有硬阈值时取 max(策略参数, 硬阈值)，参数调高时以参数为准。
        """
        base = int(params.rest.stamina_threshold)
        style = styles.style_spec(self.style)
        if day == "四" and style.thursday_rest:
            return max(base, int(params.rest.thursday_threshold))
        if day == "五" and style.friday_after_gate:
            return int(params.rest.friday_after_threshold)
        if day == "五" and style.friday_training_gate:
            return int(params.rest.friday_training_after_threshold)
        return base

    def stamina_gate_day(self, texts=None):
        """今天选科目要不要保证「训练后精力 ≥ 休息阈值」。

        两种日子启用：
          - **第4周周三**（所有流派，用户 2026-11-15）：第4周是海边合宿，周四那天
            是全队友参与的训练（收益最高），周三练完精力掉到 50 以下就只能休息
            （1115 实跑：周三 73 → 练完 33 → 周四休息）；
          - **商店流每周五**（`Style.friday_after_gate`，2026-12-19）：保住周末
            探卡池 + 餐厅打工的精力；门槛 2026-12-26 起单列为 `rest.friday_after_threshold` = 25
            （≥ 25 即可，和打工只需 25 精力对齐）；
          - **训练流每周五**（`Style.friday_training_gate`，2027-01-01）：保周六/周日
            的加训精力，门槛 `rest.friday_training_after_threshold` = 50（≥ 50 才练）。

        只看排第一的科目（2026-11-17 用户口径：不换第二名凑数，也不为这一天
        额外全探六个科目）；调用方判「训练后精力不达标或读不到 → 休息」。
        """
        week, day = self.current_day(texts)
        if week == 4 and day == "三":
            return True
        if day != "五":
            return False
        style = styles.style_spec(self.style)
        return bool(style.friday_after_gate or style.friday_training_gate)
