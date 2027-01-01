"""训练日、科目选择、加强训练。

从 TrainingTask 拆出；方法仍通过 self 访问任务状态。
禁止在这里 import TrainingTask（循环依赖），需要类时用 handler.__name__ 判断。
"""

import re
import time

from ok.feature.Box import Box

from src.tasks import retention
from src.tasks.training import attributes, page_signatures, params, records, roster, season
from src.tasks.training import pages as page_registry
from src.tasks.training import results as round_results
from src.tasks.ui import labels
from src.tasks.ui import zoom_reread


class TrainingHandlers:

    # 训练日「出行」按钮是页面淡入后出现的：实测（2026-10-31 19:31 / 2026-11-02
    # 01:03 起共 13 次）**下一拍**（约 0.45 秒）就能 OCR 到。
    # 台词「今天可以出行哦！要不」是静态提示，点它什么都不会推进
    # （用户 2026-11-02：队长的头像右边的对话框里出现了无用的空点击），
    # 所以先等几拍；等不到才退回「点台词推进」这条老路。
    GO_OUT_WAIT_TICKS = 2

    # 额外事件（额外周末 / 周六加训）浮层出来以后，入口按钮还会再晚一两拍。
    # 第二段等待从**浮层第一次出现的那一拍**重新数，不占第一段（页面淡入）的配额。
    # 2026-12-07 第3周星期五实跑：浮层第 2 拍才出，旧写法从页面第一拍数 2 拍，
    # 浮层出现时只剩 1 拍，第 3 拍还没读到「出行」就点了训练，当天额外出行白丢。
    EVENT_ACTION_WAIT_TICKS = 2

    # 训练日主界面的「决策拍」同样要躲开淡入：整页刚出现的那一拍，右侧「出行」
    # 还没画出来，`outing_offer` 返回 None → 直接按默认去训练（专注一去不回）
    # 或去休息（这一天就过去了）。实测 2026-11-02 08:56:47 / 08:57:36 两次都是
    # 头一拍没读到「出行」，隔一拍（08:57:38）就读到了。
    # 代价：每天多等一拍（≈0.5 秒）。换的是一次不可撤销的错误点击。
    HUB_SETTLE_TICKS = 1

    # 位置优先属性的系数（用户 2026-11-16 口径）：乘在**最终分**上，1.1。
    # 含义：愿意让 10% 的分数去练优先属性（10000 分的优先科目能压过 11000 分的普通科目）。
    # 放最终分而不是基数，和放基数数学等价，只是只剩一处可调。
    PRIORITY_GAIN_FACTOR = 1.1

    # 周六加训页（上一格「训练」、下一格「出行」）：点「训练」最多试几次。
    # 用户 2026-11-15 口径：「有就进，万一是意识训练还能回复一点精力，不行就退出来
    # 继续出行」——所以不看精力阈值，但点了没翻页（精力真不够时游戏不认）就改出行。
    EXTRA_TRAIN_TRIES = 2

    # 训练日「出行」按钮最多点几次。
    # 2026-11-03 14:48 实测（用户：「星期5没进出行地图」）：那一拍点「出行」
    # @(1373,465) 没生效，下一拍页面还停在训练日主界面、直接去点了「训练」；
    # 而旧代码点完就记 `outing_done`（不管有没有真的进地图），于是
    # `handle_go_out` 对周五（非周末）直接 `exit_page()` → 当天的额外周末
    # **整天都进不去**。现在：点完不记账（记账挪到真的看到地图那一拍），
    # 页面没翻就下一拍重试；点够这么多次还没进地图才放弃
    # （放弃时按「今天出过行」处理并告警，不要死循环在这一页）。
    OUTING_CLICK_LIMIT = 3

    # 加强训练（「球队经理的帮助」那页）同样要躲淡入：头一拍只观察不点。
    # 2026-11-02 用户实机反馈「两次空点击」：第一拍卡片还在滑入，点下去不生效，
    # 紧接着的「确定」也就白点了。
    #
    # 等待时长**可调**（用户 2026-11-02：「等待时间减少 1 秒，看看效果」）：
    # 旧值 0.35 + (0.55-0.35) + 0.35 ≈ 0.9 秒额外等待，现在 ≈ 0.05 秒，
    # 剩下的「躲淡入」靠**跳过一整拍**（BOOST_SETTLE_TICKS）实现，不再叠加 sleep。
    # 调这页速度只改这三个数，别再去动 handler 结构。
    BOOST_SETTLE_TICKS = 1        # 头一拍只观察、不点（躲淡入，别设 0）
    BOOST_SETTLE_SLEEP = 0.0      # 那一拍不额外等（原 0.35）
    BOOST_CARD_SLEEP = 0.40       # 点完卡片的等待（原 0.55）
    BOOST_CONFIRM_GAP = 0.05      # 卡片→确定 的额外间隔（原 0.35）
    BOOST_CONFIRM_LOCK = 1.2      # 点过确定后的静默期（原 2.0）
    BOOST_GAIN_MISSING_MAX = 3    # 收益列连缺 N 拍后不再等，只从读全的卡里选（防永远停页）
    # 收益漏读时「裁这一张卡重读」的裁切范围（归一化）：卡心 ±0.12，
    # 纵向 0.25~0.65 同时覆盖卡上小号（y≈0.35）与大号（y≈0.56）两组收益数字。
    BOOST_GAIN_DX = 0.12
    BOOST_GAIN_Y = (0.25, 0.65)

    # 科目页「失败率」读不到时先等几拍重读：科目页必有这个数字（前置判据就是它），
    # 漏读通常是淡入。直接开练会绕过「失败率上限(%)」配置（2026-11-10 19:09 实跑 1 次）。
    FAIL_MISS_TICKS = 2

    def handle_training_result(self, texts):
        """训练结果浮层：精力降低了X / 属性提升了 / 触发训练后事件。

        这个浮层没有「下一步」按钮，点屏幕中央或等几秒就会收起。
        旧代码认不出来，会走「没见过」兜底，每天多存 2~3 张图。
        """
        if self.match_text(texts, ("精力降低了", "属性提升了", "触发训练后事件")) is None:
            self._training_result_since = 0.0
            return False
        # 这页会自己收起（原注释：「点屏幕中央或等几秒就会收起」）。
        # 不点猜测位置：等待；连续 3 秒还在 → 存证 + 停任务。
        now = time.monotonic()
        since = getattr(self, "_training_result_since", 0.0)
        if not since:
            self._training_result_since = since = now
        if now - since >= 3.0:
            self._training_result_since = 0.0
            self.blind_fallback(
                texts, "training_result_stuck",
                finder=lambda t: self.match_text(
                    t, ("精力降低了", "属性提升了", "触发训练后事件")) is None)
            return True
        self.sleep(0.3)
        return True

    def handle_boost_status(self, texts):
        """训练动画的倍率画面（`NNN% Bonus`）：破纪录就记数字，开关控制是否存图。

        用户 2026-11-24：门槛 500%，且必须超过上一次纪录；**数字始终保存**，
        「自动存图」开关只决定要不要同时截图（口径与落点见 `training/records.py`）。
        这一页原来没人认领，落到 unknown 兜底；兜底 5 秒限流，倍率帧基本留不下来。
        读不准的数字不猜（宁可漏记）。
        """
        if not page_registry.is_page(self, texts, "boost_status"):
            return False
        value = self.read_training_multiplier(texts)
        if value is not None:
            key = getattr(self, "_day_key", None)
            day = f"第{key[0]}周 星期{key[1]}" if key else ""
            name = records.record(self, value, self.frame,
                                  captain=round_results._captain(self), day=day,
                                  save_image=retention.log_enabled("newrecord", self.config))
            if name is not None:
                where = f" → newrecord/{name}" if name else "（只记数字，未存图）"
                self.log_info(f"倍率破纪录：{value}%{where}", notify=True)
        self.click(int(self.width * 0.5), int(self.height * 0.5), after_sleep=0.5)
        return True

    def handle_note_study(self, texts):
        """笔记/球星卡「学习」页：**不可跳过的动画 + 右下角「学习」按钮**。

        用户 2026-11-02 口径：这是**开局装备的笔记**触发的界面，动画跳不过，
        动画放完右下角才出现「学习」按钮，点它才算过、才能拿加成。

        坑（2026-11-02 01:22 实跑，用户当场看到）：
        - 动画期间 OCR 只剩「契合度：优 / 评分 / 技能名」，没有一个 handler 认 →
          落 unknown 兜底，**点屏幕中央两次空点击**；
        - 更糟：这页带「评分」，被 handle_street 当成扭蛋详情页 →
          **点右上角「返回」找关闭键**。
        所以这个 handler 必须排在 handle_street / handle_event_choice 之前。

        两条动作：
        - 读到整词「学习」→ 点它**真实的文本框**（不写死坐标，按钮位置随分辨率变）；
        - 只有「契合度」、还没读到按钮 → **等**，一下都不点（动画没放完，点了是空点击）。

        同一页最多点 3 下：点完游戏要放过场，这一拍 OCR 可能还是旧帧；
        不限次数就会变成连点（用户 2026-11-02 说的「空点击」）。

        2026-11-28 实跑（`logs/1128-110420_第3局_野上泷/debug/1128-121901_noresp3s/`）：
        界面/动画切换后约 1 秒内的点击会被游戏**丢弃** —— 第 1 下、第 3 下都点在
        元素出现 0.2 秒内，页面纹丝不动；第 2 下等了 1.4 秒才生效。
        被丢弃的点击也计进「最多 3 下」→ 配额烧光后 handler 只等不点，卡 70 分钟。
        所以点完**下一拍先裁决**：按钮还在且没进动画 = 这一下被吞，**不计次**，
        等一拍再点（正好越过输入锁）；只有真的进入动画才计数。
        """
        if self.match_text(texts, labels.NOTE_STUDY_MARKS) is None:
            return False
        # 选卡页（选择笔记/选择器材）也可能弹出卡片详情带「契合度」——
        # 那是开局流程的页，交给 handle_note_select / handle_equipment，别在这儿等。
        # 阶段 2：收口到签名表（`note_select` / `equipment`）。
        if (page_signatures.page_has(self, texts, "note_select")
                or page_signatures.page_has(self, texts, "equipment")):
            return False
        study = self.exact_text(texts, labels.BUTTONS["study"])
        clicked = getattr(self, "_note_study_clicks", 0)
        # 上一拍点过：这一拍裁决那一下有没有被游戏吞掉（见 docstring）。
        if getattr(self, "_note_study_pending", False):
            self._note_study_pending = False
            if study is not None and clicked > 0:
                self._note_study_clicks = clicked - 1
                self.log_debug("笔记学习：上一次点击被吞（页面没进入动画）→ "
                               "不计次，等一拍重试")
                self.sleep(0.5)
                return True
        if study is not None:
            if clicked >= 3:
                self.log_debug("笔记学习页：本页已点 3 下「学习」，等过场")
                self.sleep(0.5)
                return True
            self._note_study_wait = 0
            self._note_study_clicks = clicked + 1
            self._note_study_pending = True
            self.click_button("study", texts=texts, after_sleep=0.8)
            self.log_info(f"笔记学习：点「学习」完成触发事件（第 {clicked + 1} 下）")
            return True
        # 动画中：等按钮出来。等太久（10 拍≈10 秒）就放手交给兜底，避免死等。
        self._note_study_wait = getattr(self, "_note_study_wait", 0) + 1
        if self._note_study_wait > 10:
            self.log_warning("笔记学习页：等了 10 拍仍没读到「学习」→ 交给兜底")
            return False
        self.log_debug(f"笔记学习页：动画中，等「学习」按钮（第 {self._note_study_wait} 拍）")
        self.sleep(0.5)
        return True

    def handle_training_hub(self, texts):
        """休息室（主按钮为 `比赛 / VS / 训练 / 迎战` 的页面）：六维属性 + 右下角主按钮。

        判据 = `parsers.main_button_box`（右下角主按钮所在的**精确格**，
        中心 cx≈0.888 / cy≈0.860、字号 ≥0.08）。2026-12-28 之前用的是
        `main_action` 大区域 + 包含匹配，那块区域里混着 决定 / MAX / 确定 /
        前往比赛 / 六维数字，只能靠一条条排除打补丁（12-27 加的临时守卫就是）。

        比赛日休息室与训练日一样显示六维面板，训练日按钮判据（休息/训练）让它
        落到这里，所以快照也要在这里拍（2026-12-16：之前只在 handle_training_day 拍，
        剩下 3 天没更新）。头一拍只等不拍不点，躲开整页淡入时的半截数字。
        """
        button = self.main_button_box(texts)
        name = button.name.strip() if button is not None else None

        # 主按钮是「出行」→ 周末 / 雪原出行首页，交给 handle_go_out。
        # 雪原出行首页同样显示球场/餐车/营舍，所以不能靠三座建筑判断；
        # 而主按钮格是「出行」这件事本身已经说清了（全量 80 帧零例外）。
        if name == "出行":
            self._winter_hub_wait = 0
            return False

        if name in ("训练", "比赛", "VS", "迎战"):
            self._winter_hub_wait = 0
            # 商店面板叠在训练日页面上时，右下主按钮虽然还渲染着，但它在面板
            # **下面**、点不动 → 交给排在后面的 handle_shop（2026-12-28 全量
            # 实测 6 帧「hub 判据为真 + 商店签名」，全是商店页；hub 抢走会导致
            # 商店没买完就跳出）。和 handle_training_day 的让位同一口径。
            if page_signatures.page_has(self, texts, "shop"):
                self.log_debug("休息室：商店面板叠在上面 → 让给 handle_shop")
                return False
            self._training_hub_ticks = getattr(self, "_training_hub_ticks", 0) + 1
            if self._training_hub_ticks <= self.HUB_SETTLE_TICKS:
                return True
            self.snapshot_lounge_once(texts, "_training_hub_snapshot_done")
            # 雪原越冬（2026-12-24 实拍）：周日/暴风雪日右下角是黄色「迎战」按钮，
            # 不是「训练/VS」；按文字框点，避免随机点主按钮区域落空。
            # 2026-12-30：迎战是冬季专属规则，只在「雪原越冬」训练代码下启用。
            if name == "迎战" and season.is_winter(self):
                self.click_box(button, after_sleep=0.8)
                self.log_info("雪原休息室：点「迎战」")
                return True
            self.click_main_action(after_sleep=0.5)
            return True

        # 主按钮格读不到词：只有雪原休息室过渡帧（结算/升级动画时主按钮文字
        # 还没画出来）才等几拍，别让未标注页/未知兜底去点场上角色名或属性数字。
        if (season.is_winter(self)
                and self.match_text(texts, "球场") is not None
                and self.match_text(texts, "餐车") is not None
                and self.match_text(texts, "营舍") is not None):
            wait = getattr(self, "_winter_hub_wait", 0) + 1
            self._winter_hub_wait = wait
            if wait <= 20:
                self.sleep(0.15)
                return True
        self._winter_hub_wait = 0
        return False

    def handle_vacation(self, texts):
        """度假 / 海边合宿：第 4 周期有 4 天高加成训练，界面与平时不同。

        只做最保守的推进：确认/开始训练/主按钮。遇到日历页（带「训练计划」）直接跳过，
        避免在行程表上乱点。
        """
        if self.match_text(texts, "训练计划") is not None:
            return False
        if self.match_text(texts, labels.VACATION_TEXTS) is None:
            return False

        # 底部成行黄框 = **通用事件页**（合宿事件这种「两张黄卡片」）。
        # 用户 2026-11-20 口径：这类页面归 `handle_event_choice` 统一处理，
        # 不要一个事件一个 handler。这里只放行，让全量遍历轮到它。
        group, _kind = self._yellow_choice_group()
        if len(group) >= 2:
            return False

        confirm = self.match_text(self._ocr_region("confirm"), labels.CONFIRM_TEXTS)
        if confirm is not None:
            self.click_box(confirm, after_sleep=0.5)
            self.log_info("度假：决定")
            return True
        # 按钮必须**整词**：旁白「合宿训练恰逢…交叉训练」里也有「训练」，
        # 子串匹配会点到旁白上（2026-11-20 实跑，页面 3 秒没变化）。
        button = next((t for t in texts
                       if t.name.strip() in ("开始训练", "出发", "训练")), None)
        if button is not None:
            self.click_box(button, after_sleep=0.5)
            self.log_info("度假：开始训练")
            return True
        self.click_main_action(after_sleep=0.5)
        self.log_info("度假：点主按钮")
        return True

    def _close_training_plan(self, texts):
        """关掉日历页：OCR 读到顶部 X 就点它，没读到就点右上角 X 固定坐标。

        2026-12-30 16:48 实跑（`logs/1230-164801_接手/debug/1230-164831_noresp3s`）：
        这页 OCR 读不出 X，`exit_page` 的 (0.945w, 0.040h) 落在日历弹窗外/顶栏空白上，
        连点 20 多次关不掉 → 接管 3 次后停任务。

        2026-12-31 实拍 1600x900（`logs/1231-165231_接手/events/1231-165234_handle_training_plan.jpg`）：
        X 包围盒 (1427,104)-(1460,131)，中心 (1443.5, 117.5)，取整 (1444, 118)
        = (0.9025w, 0.1312h)；旧值 (0.895w, 0.185h) 偏低 48px 落在标题栏下方空白上。
        """
        box = self.find_exit_control(texts)
        if box is not None:
            self.click_box(box, after_sleep=0.8)
        else:
            self.click(int(self.width * 0.9025), int(self.height * 0.1312),
                       after_sleep=0.8)

    def handle_training_plan(self, texts):
        """训练计划（日历）页：读左上角「XX 的训练计划」，定流派，然后关掉日历。

        用户 2026-10-29 口径（快速接手流程）：进训练时流派是空的，
        打开日历，左上角显示的 XX 就是队长，去角色表里查 XX 属于哪个流派，
        然后按队长的流派继续跑。

        坑（2026-10-27 00:54 实跑）：这一页同时有「野餐/划船/转动扭蛋/训练」等词，
        旧版被 handle_street 抢走 —— 当成扭蛋页「退出」，还误记了一次「步行街已去」；
        在 15:17 那局里还被 handle_park 点了一下「野餐」。
        所以这个 handler 必须排在所有地点 handler 前面（见 handlers/__init__.py）。
        """
        if not self.is_training_plan(texts):
            return False
        # 2026-10-30：每到新一天/新一周游戏都会自己弹这页。流派一旦定了就不再解析，
        # 只把日历关掉（用户口径：流派非空就不用一直看，又不会变）。
        if self.style_known:
            # 没指定队长时，顺手把日历上的实际队长记到运行期（只识别、不回写），
            # 位置/评分才有名字可用。
            if not self.configured_captain():
                name = self.read_plan_captain(texts)
                if name and self.style_for_name(name):
                    self._style_name = name
            self._close_training_plan(texts)
            self.log_debug(f"日历：流派已定（{self.style}）→ 直接关掉")
            return True
        name = self.read_plan_captain(texts)
        style = self.style_for_name(name) if name else None
        if style:
            self.remember_style(style, name)
            self.log_info(f"训练计划：队长「{name}」→ 流派「{style}」", notify=True)
        elif name:
            # 名字看着像人名但角色表里没有（SR/R 卡没收录 / OCR 认错）：
            # 先按训练流跑，下一天再弹训练计划时还会重试（style_known 仍为 False）。
            self._style_name = name
            self.log_warning(f"训练计划：队长「{name}」不在角色表里 → 先按「{self.style}」跑")
        else:
            self.log_warning("训练计划：没读出队长名字 → 关掉日历，下一拍再试")
        self._close_training_plan(texts)
        return True

    def handle_training_day(self, texts):
        """训练日主界面：右下「训练 / 休息」。

        **判断在 `training/daycycle.py`**（用户 2026-11-01 的架构）：
        「今天练还是休」「今天要不要外出」这两个**新一天入口**是同级的，
        都归那个模块；这里只负责「照它说的做」。

        2026-11-15 用户口径：训练日**一律先进科目页**（不看精力数字），
        科目页判「失败率超限 / 没有合适的科目」才退出来休息；加训页
        没有「休息」按钮，那里改点「出行」。

        2027-01-01 用户口径（百目鬼周六/周日加训，二星灵活加训）：
        - 只有**队伍流派是训练流**才在加训页进训练；其它流派按流派策略点「出行」；
        - 不看队长/队员（页面出现加训页就说明事件已触发，按界面事实判断）；
        - 因休息/进不去训练改点出行的，记 `rest_outing`：进地图后不探卡池。
        """
        if self.match_text(texts, "星期") is None:
            return False
        # 2026-11-16 实跑（`logs/1116-120249_真崎辉世/debug/1116-122126_noresp3s`）：
        # 商店右栏的效果文案落进 `extra_train` 区域（「器材暴击训练收益+40%」），
        # 「休息」也会出现在详情里 → 这一页被当训练日，每拍点的是详情文字，
        # 点不动 → 3 次接管后停任务。商店一律让给 `handle_shop`
        # （和 `handle_subject_select` 让商店同一个判据）。
        if page_signatures.page_has(self, texts, "shop"):
            return False
        # 2026-11-15 用户口径（百目鬼的「周六加训」）：那一页**没有「休息」**，
        # 上一格是带彩框的「训练」，下一格被「出行」占掉。所以判这一页 =
        # 有「休息」**或**按钮区里有「训练」。
        # 「训练」只看**两格按钮区**：`main_action`（下一格）+ `extra_train`（上一格）。
        # 整页搜会把扭蛋页/器材页抢过来（`check_handlers` 的「抢错人」直接报红）。
        # 彩框（里面有彩框科目时按钮会亮一圈）不参与识别：那是科目属性，不是按钮身份。
        area = self.texts_in_region(texts, "main_action")
        top = self.texts_in_region(texts, "extra_train")
        has_rest = self.match_text(texts, "休息") is not None
        top_train = self.match_text(top, "训练")
        has_train = (self.match_text(area, "训练") is not None
                     or top_train is not None)
        # 「额外周末 / 周六加训」横幅是这一页的**强特征**（全量 2313 张存证帧里
        # 只出现 6 帧）。雪原越冬的加训页是「横幅先出、入口按钮后画」，所以
        # 按钮还没画出来的那几拍 `has_rest`/`has_train` 全是 False —— 门槛会把
        # 这一页整个判成「不是训练日」，于是连等待段都进不去，直接去点那半张
        # 按钮（点空）→ 连点 2 次 → 兜底改点「出行」→ 一天白练
        # （2026-12-30 实跑 logs/1230-013016_闪堂电 01:36:38~01:36:41）。
        # 横幅在时认领这一页，让下面的等待段去等按钮画出来。
        event_banner = self.match_text(texts, labels.EXTRA_EVENT_TEXTS) is not None
        if not (has_rest or has_train or event_banner):
            return False
        # 这一页的第几次命中（0 = 刚出现的第一拍）。离开这页时由 LEAVE_RESETS 清零。
        self._hub_ticks = getattr(self, "_hub_ticks", 0) + 1
        hub_seen = self._hub_ticks - 1
        # 头一拍不碰倍速：整页还在淡入时，右上角图标可能还没画出来，
        # 像素判据会把「没画出三角」读成「还有空心三角」（2026-11-02 23:41:34
        # 炒股页回来后的第一拍就这么把 3x 点成了 OFF）。下一页拍图标就位了。
        if hub_seen >= self.HUB_SETTLE_TICKS and self.ensure_speed(texts):
            return True
        # 2026-10-29 用户补充：野上泷周五也能出行 —— 训练日主界面上出现「出行」时，
        # 先把这次外出机会用掉（一天一次），再回来训练/休息；否则练完这天就过去了。
        #
        # 2026-11-03 修（用户：「星期5没进出行地图」），三条一起才成立：
        #   1. **头一拍不点「出行」**：整页还在淡入，右侧按钮虽然能被 OCR 读到、
        #      点下去却常常不生效（14:48:50 实测就是这一拍点的，页面没翻）；
        #   2. **点完不记「今天出过行」** —— 记账挪到真的看到地图的那一拍
        #      （`weekend.handle_weekend`）。旧写法点完就记，一点空，
        #      周五当天就被 `handle_go_out`（`outing_done and 非周末 → 退出`）锁死；
        #   3. **点了没进地图 → 下一拍重试**，最多 `OUTING_CLICK_LIMIT` 次。
        # 出行的两种身份（2026-11-15 用户口径）：
        #   - 有「休息」按钮 → 这是**额外的一次外出**（野上泷周五）：先出行，
        #     回来再按训练/休息走；
        #   - 没有「休息」按钮（百目鬼「周六加训」）→ 出行就是**休息的替代**：
        #     先点「训练」进科目页，科目页判不合适才退出来点「出行」。
        extra_train = not has_rest and top_train is not None
        action, reason = self.outing_offer(texts) if has_rest else (None, "")
        if action == "点按钮":
            self._outing_wait = 0
            if hub_seen < self.HUB_SETTLE_TICKS:
                # 与下面「训练/休息」的决策拍同理：这一拍只等，不点。
                # 不再叠加 sleep：主循环本来就有操作间隔，再等 0.5 秒只是拖慢。
                self.log_info(f"训练日：头一拍先不点「出行」（整页还在淡入）→ {reason}")
                return True
            clicks = getattr(self, "_outing_clicks", 0)
            if clicks >= self.OUTING_CLICK_LIMIT:
                # 点了这么多次都没进地图（游戏卡在淡入 / 按钮被挡）：记成「今天出过行」，
                # 回去训练/休息。不这么兜底就会一直点「出行」，把这一天耗完。
                self.mark_outing_used()
                self.log_warning(
                    f"训练日：「出行」连续点了 {clicks} 次都没进地图"
                    "（页面没翻）→ 今天不再试，按训练/休息继续", notify=True)
            else:
                self._outing_clicks = clicks + 1
                button = self.find_go_out_button(texts)
                # 点完先等地图切换（原来的 0.6 秒在过场动画里偏短，
                # 下一拍又回到这一页会重复判断）。
                self.click_box(button, after_sleep=1.0)
                self.log_info(f"训练日有「出行」按钮 → 先外出（一天一次）：{reason}"
                              f"（第 {clicks + 1}/{self.OUTING_CLICK_LIMIT} 次点）")
                return True
        if action == "推进对话":
            # 只等按钮淡入，**不点台词**：台词点不出任何东西，
            # 反而在对话框里留一下空点击（用户 2026-11-02 反馈）。
            self._outing_wait = getattr(self, "_outing_wait", 0) + 1
            if self._outing_wait <= self.GO_OUT_WAIT_TICKS:
                self.log_info(f"训练日：{reason}（先等按钮淡入，不点台词）")
                return True
            line = self.match_text(texts, "出行")
            self.click_box(line, after_sleep=0.6)
            self.log_info(f"训练日：{reason}"
                          f"（等 {self.GO_OUT_WAIT_TICKS} 拍还没有按钮 → 才点台词）")
            return True
        self._outing_wait = 0
        # ---- 额外事件：两段等待（2026-12-07 用户口径）----
        # 第一段：整页淡入时先不决策，等「额外周末 / 周六加训」这种事件画出来；
        # 第二段：浮层出来以后，它对应的入口按钮（出行）还会再晚一两拍 ——
        # 从**浮层第一次出现的那一拍**重新数，不占第一段的配额。
        # 只有「今天还没出过行」时才等 —— 已经出过的日子不必为空等。
        #
        # **周六加训页同样是「横幅先出、按钮后画」**（2026-12-27 实测纠正）：
        # 旧注释以为加训页「没有休息、事件判据就是上一格的训练、和按钮同一拍」，
        # 所以等待段没带它 → 横幅刚出、按钮还没画时就点了「训练」→ 点空 →
        # 连点 2 次不翻页 → `EXTRA_TRAIN_TRIES` 兜底改点「出行」→ 一天白练
        # （logs/1230-013016_闪堂电 2026-12-30 01:36:38~01:36:41 实况）。
        # 所以等待条件用**横幅**（横幅出现 = 按钮即将画出来），而不是等按钮画出来
        # 才等 —— 后者永远等不到（按钮没画出来时 `extra_train` 为 False）。
        if (event_banner and not self.outing_used()
                and getattr(self, "_event_at", None) is None):
            self._event_at = hub_seen          # 浮层第一次出现是这一页的第几拍
        wait_limit = self.GO_OUT_WAIT_TICKS
        if event_banner and not self.outing_used() and self._event_at is not None:
            wait_limit = max(wait_limit,
                             self._event_at + 1 + self.EVENT_ACTION_WAIT_TICKS)
        if (has_rest or event_banner) and not self.outing_used() and hub_seen < wait_limit:
            what = "额外事件已出现，等入口按钮" if event_banner else "等额外事件出现"
            # 加训页没有「休息」，`outing_offer` 不跑 → reason 是空串，
            # 直接拼进日志会变成「→ 」（空尾巴）。
            tail = f"→ {reason}" if reason else ""
            self.log_info(f"训练日：{what}"
                          f"（第 {hub_seen + 1}/{wait_limit} 拍）{tail}")
            return True
        # 进休息室 = 训练日主界面出现。**只在这一刻**给监控页拍一次快照：
        # 六维 + 精力 + 零用钱（2026-11-03 用户口径）。
        # 校门口/地图没有六维面板；周末加的是零碎属性，回头累加对不上面板。
        # 放在「决策拍」之后：躲开整页淡入时读到的半截数字。
        # 一次性由 `_lounge_snapshot_done` 保证，离开页面时由 LEAVE_RESETS 清掉。
        self.snapshot_lounge_once(texts, "_lounge_snapshot_done")
        # 加训页（没有「休息」）：只有训练流才进训练；其它流派按流派策略出行。
        # 横幅/按钮淡入的等待已在上面做完；这里不判断队长/队员。
        if not has_rest and self.style != "训练流":
            forced = bool(getattr(self, "_force_rest", False))
            if forced:
                self._force_rest = False
                self.day_state().rest_outing = True
                self.log_info("加训页：非训练流 + 强制休息 → 出行休息")
            else:
                self.log_info("加训页：非训练流 → 不训练，按流派策略出行")
            out = self.find_go_out_button(texts)
            if out is None:
                out = self.match_text(area, "出行")
            if out is None:
                self.log_info("加训页：还没读到「出行」按钮 → 等下一拍")
                return True
            self.click_box(out, after_sleep=0.6)
            return True
        # 加训：连点几次「训练」页面都没翻（精力真的不够时游戏不认）→
        # 退出来按「出行」处理（用户 2026-11-15 口径：有就进，不行就继续出行）。
        if extra_train and getattr(self, "_extra_train_tries", 0) >= self.EXTRA_TRAIN_TRIES:
            out = self.match_text(area, "出行")
            if out is not None:
                self.day_state().rest_outing = True
                self.click_box(out, after_sleep=0.6)
                self.log_warning(
                    f"加训页：连点 {self.EXTRA_TRAIN_TRIES} 次「训练」都没进科目页"
                    " → 退出来改「出行」")
                return True
        action, reason = self.training_day_action(texts)
        if action == "休息":
            target = self.match_text(area, "休息")
            if target is None:
                # 加训页没有「休息」，下一格是「出行」（强制休息 / 进不去训练时走这里）
                target = self.match_text(area, "出行")
                if target is not None:
                    self.day_state().rest_outing = True
                    self.log_info("加训页：没有「休息」按钮 → 出行（本次不探卡池）")
            if target is not None:
                self.click_box(target, after_sleep=0.15)
            else:
                self.flow_click("day_rest", after_sleep=0.15)
        else:
            # 加训：「训练」在上一格（平时「休息」的位置，可能带彩框），
            # 按文字点它自己那个框；`day_train` 固定坐标是**下一格**，那天会点成「出行」。
            target = None if has_rest else top_train
            if target is None:
                target = self.match_text(area, "训练")
            if target is not None:
                if extra_train:
                    self._extra_train_tries = getattr(self, "_extra_train_tries", 0) + 1
                self.click_box(target, after_sleep=0.6)
            else:
                self.flow_click("day_train", after_sleep=0.6)
        self.log_info(reason)
        return True

    def _boost_text_cards(self, texts):
        """把「文字效果版」加强训练的两张卡按左右分半，算各自的分数。

        返回 (left, right)，每个是 {"x","y","label","score"} 或 None。
        判据（用户口径：优先级 = 属性/等级 > 精力）：
        - 出现「等级 / 属性 / 训练」→ 100 分（这类是给训练等级或六维的）；
        - 只有「精力」（含别名「体力」）→ 0 分（纯回精力，不选）；
        - 其它能用 `_effect_ev` 读出 +N 的，按真实属性总量算。
        """
        h = self.height
        bands = {"left": [], "right": []}
        for t in texts:
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / h
            if not (0.05 <= cx <= 0.95 and 0.25 <= cy <= 0.88):
                continue
            if len(t.name.strip()) < 2:
                continue
            if any(k in t.name for k in ("加强训练", "球队经理")):
                continue                     # 标题，不算卡片内容
            if t.name.strip() in ("失败", "成功", "确定", "取消"):
                continue                     # UI 词，不是卡片效果
            bands["left" if cx < 0.5 else "right"].append(t)

        def score_of(items):
            # 统一口径（同事件选项）：回精力=flat→0 分；其余按期望值
            ev, flat = self.effect_value(items)
            if flat:
                return 0.0
            return ev if ev is not None else 1.0

        out = []
        for name, key in (("left", "left"), ("right", "right")):
            items = bands[key]
            if not items:
                # 2026-10-30 实跑：页面切换途中 OCR 只剩标题，「这一半」一个框都没有，
                # 下面 sum(...) / len(items) 直接 ZeroDivisionError，整个 handler 中断。
                out.append(None)
                continue
            sc = score_of(items)
            if sc is None:
                out.append(None)
                continue
            # 点这一半的中心偏下一点（卡片正文区）
            cx = sum(t.x + t.width / 2 for t in items) / len(items) / self.width
            label = max(items, key=lambda t: len(t.name.strip())).name.strip()
            out.append({"x": min(max(cx, 0.12), 0.88), "y": 0.55,
                        "label": label, "score": sc})
        return out[0], out[1]

    def _boost_gain_reread(self, cx):
        """只裁这一张卡的数字区放大重读，补回整帧漏掉的收益 `+N`。

        2026-11-08 实跑（`logs/unknown/1108-101106_boost_gain_missing_s308`）：
        左卡是**浅蓝底 + 白字「+48」**，整帧 OCR 大小两条都漏（对比度太低）；
        只裁这张卡再读，x1 就 1.00 命中。所以漏读不是噪声，是这类卡面的固定病。

        `cx` 是卡心（归一化 x）。只用来**读值**，点击仍用整帧的百分比列坐标。
        读不到返回 None；读到就返回一个只用于聚到这一列的 Box。
        """
        frame = getattr(self, "frame", None)
        if frame is None or not getattr(frame, "size", 0):
            return None
        h, w = frame.shape[:2]
        x1 = int(max(0.0, cx - self.BOOST_GAIN_DX) * w)
        x2 = int(min(1.0, cx + self.BOOST_GAIN_DX) * w)
        y1 = int(self.BOOST_GAIN_Y[0] * h)
        y2 = int(self.BOOST_GAIN_Y[1] * h)
        got = zoom_reread.reread_px(frame, self, (x1, y1, x2, y2))
        nums = []
        for text, _score in got:
            m = labels.GAIN_RE.match(str(text).replace(" ", ""))
            if m:
                nums.append(int(m.group(1)))
        if not nums:
            return None
        # 卡上小号/大号是同一个数字；取出现最多的（并列取大）
        v = max(set(nums), key=lambda n: (nums.count(n), n))
        self.log_info(f"加强训练：卡 x={cx:.2f} 的收益整帧漏读 → 卡面重读 +{v}")
        return Box(name=f"+{v}", x=int(cx * w) - 10, y=y1,
                   width=20, height=y2 - y1)

    def handle_subject_select(self, texts):
        """训练科目页：探测候选科目，按「基数 × 人数倍率表 + 经理 22」选。

        实机（2026-10-26）：
        - 每点一个科目，被选中的科目会移到右上「大按钮」位，其余按钮整体上移，
          所以**不能复用上一帧的坐标**，每次探测都要重新 OCR 找名字；
        - 预览界面会显示：场上角色名（队友）、底部 1~3 张器材卡、器材经验条；
        - **器材数值已经写在预览主+副里**（2026-12-10 六张实拍），所以基数维
          直接读 `base_main + base_sub`；金框/彩框只差暴击触发率，不单列器材。
        """
        subjects = self.texts_in_region(texts, "subject_list")
        if self.match_text(subjects, labels.TRAINING_SUBJECTS) is None:
            return False
        # 已经点过「决定」：等过场/结算，不点属性文本、也不让未知兜底乱点。
        if time.monotonic() - getattr(self, "_subject_confirmed_at", 0) < 2.5:
            if self.click_button("decide", after_sleep=0.6, must=False):
                return True
            self.sleep(0.2)
            return True
        # 训练科目页铁定有「失败率」；商店右栏也有「防守秘籍+/防守+40」，
        # 只按科目名匹配会把商店当成科目页（实训 2026-10-26，400 步全耗在商店里）。
        if self.match_text(texts, "失败率") is None:
            return False
        # 商店 / 扭蛋页的特征收口到 `page_signatures`（阶段 2）：
        # 「上新时间/能力详情」= 商店内页；「扭蛋/本局训练中/小游戏强化/
        # 器材熟练度/熟练度」= 扭蛋页说明文字（2026-10-25 死循环：
        # 扭蛋页说明里也有「体能」「投射」，被当成科目页后疯狂点卡片）。
        if page_signatures.page_has(self, texts, "shop"):
            return False
        if page_signatures.page_has(self, texts, "gacha_page"):
            return False

        fail = self.read_fail_rate(texts, subject=self.current_subject(texts))
        if fail is None:
            # 科目页必有「失败率」（上面的前置判据就是它），读不到通常是页面淡入。
            # 这里只用来确认页面已经稳定；真正的「练还是休息」等所有科目探完再判。
            miss = getattr(self, "_fail_miss", 0) + 1
            self._fail_miss = miss
            if miss <= self.FAIL_MISS_TICKS:
                self.log_debug(f"失败率读不到（第 {miss} 拍）→ 等一拍重读")
                return True
            self.log_warning(f"失败率连续 {miss} 拍读不到 → 按 0 处理继续训练")
        else:
            self._fail_miss = 0

        # 用 subjects_from_texts：它会把被 OCR 拆成两个字的科目名合起来
        # （2026-10-27 第 4 周度假页「防守」被读成「防」「守」→ 整个科目漏掉）
        boxes = self.subjects_from_texts(texts)
        # 按屏幕从上到下探测（旧版按配置表扫，看起来像随机乱点 —— 用户 2026-10-26）
        boxes = dict(sorted(boxes.items(), key=lambda kv: kv[1].y))

        if not boxes:
            self.log_warning("认不出任何训练科目")
            return False

        # 候选科目 = **彩框 / 金框 / 队友 满足其一**（2026-12-10 用户口径）。
        # 判定顺序按「越好认的越靠前」：彩框 > 金框 > 小人。Python 的 `or`
        # 从左到右短路，写在最前面的先求值、先满足；`ring_hit` 也放在
        # `with_team` 前面，仅框的科目就不依赖更难认的小人识别。
        # 旧规则（2026-11-20「没有队友不能入选」）的前提是「队友=基数」；
        # 现在基数来自预览主+副（已含器材/等级），队友只是乘数，所以
        # 「只有金框/彩框、没有小人」的科目同样可能赢（实拍 71×1.25 > 25×1.4）。
        winter_page = self.is_winter_subject_page(texts)
        if winter_page and not season.is_winter(self):
            self._abort_reason = (
                "训练剧本选的是「东部大师」，但当前是雪原越冬科目页"
                " → 请先停止并把训练剧本切到「雪原越冬」")
            self.log_error(self._abort_reason, notify=True)
            return True
        winter = winter_page and season.is_winter(self)
        ring_hit = [n for n in boxes
                    if self.has_crit_border(texts, subject=n, quiet=True)
                    or self.has_gold_border(texts, subject=n, quiet=True)]
        if winter:
            # 冬季：小人换成彩色头像（绿球场/黄餐车/紫营舍），仍表示队友/候选
            wicons = self.read_winter_icons(texts)
            with_team = [n for n in boxes if n in wicons]
            current = self.current_subject(texts)
            candidates = [n for n in boxes if n in ring_hit or n in with_team]
            if current in boxes and current not in candidates:
                candidates.append(current)
            if not candidates:
                candidates = list(boxes)
            icon_text = "、".join(f"{n}:{wicons[n]['building']}"
                                  for n in with_team) or "无"
            self.log_info("候选科目（小人 " + icon_text
                          + "｜圈亮 " + ("、".join(ring_hit) if ring_hit else "无")
                          + "｜当前 " + (current or "无") + "）："
                          + "、".join(candidates))
        else:
            rest = [n for n in boxes if n not in ring_hit]
            icons = self.find_teammate_icons() if rest else []
            with_team = [n for n in rest if self.has_teammate_icon(boxes[n], icons)]
            current = self.current_subject(texts)
            candidates = [n for n in boxes if n in ring_hit or n in with_team]
            self.log_info("候选科目（小人 " + ("、".join(with_team) if with_team else "无")
                          + "｜圈亮 " + ("、".join(ring_hit) if ring_hit else "无")
                          + "｜当前 " + (current or "无") + "）：" + "、".join(candidates))
        # 2026-12-02：圈亮却不认小人 = 最可能被跳过的漏检，留一帧给事后核对。
        # 2026-12-10 起这类科目已进候选（仅框），这帧仍留作「框没认错」的证据。
        missed = [n for n in ring_hit if n not in with_team]
        if missed:
            self.dump_candidate_frame(texts, "仅框候选:" + "、".join(missed))

        # 当前已经选中的科目（右边有「决定」的那一行）不要点：点它有直接开练的风险。
        # 它的预览信息直接读当前帧（彩虹边框在开页第一帧就有，器材卡随后出现）。
        results = {}
        if current in boxes:
            results[current] = self.analyze_preview(texts, subject=current)
            results[current]["after"] = self.preview_stamina(texts)
            results[current]["fail"] = fail
            # 当前科目不 probe，但也要留一帧：+45 暴击漏读那次只有面板裁图，
            # 没有整帧，事后只能靠 OCR 文本猜（2026-12-09）。
            self.dump_subject_frame(current, texts)
            # 当前科目不用点，面板本来就显示着它的增量 —— 也读出来参与排名。
            # 不读的话它永远没有基数，预览再好也进不了 with_base（2026-11-17 实跑：
            # 投射 3 队友 + 2 器材 = 5.0，却被排除，最后选了一个 3.0 的科目）。
            # 2026-12-10：进页第一拍主行金 ⇈ 徽章还没出现（实拍投射 主0+副19），
            # 和探测一样换成「主 0 就换帧重读」。
            if winter:
                results[current].update(self.analyze_winter_subject(texts, current))
            else:
                base = self.read_panel_gains_settled(current, texts=texts)
                if base is not None and (base[0] + base[1]) > 0:
                    results[current]["base_main"], results[current]["base_sub"] = base
                    self.dump_panel_crop(current)
            r = results[current]
            base_info = ""
            if r.get("base_main") is not None:
                base_info = (f"｜主{r['base_main']}+副{r['base_sub']}"
                             f"={r['base_main']+r['base_sub']}")
            elif r.get("winter"):
                base_info = ("｜建材" + str(r.get("winter_materials") or {})
                             + f"｜属性净 {r.get('winter_attr_net')}")
            self.log_info(
                f"当前已选「{current}」：队友 {r['mates']}｜经理 {r['manager']}"
                f"｜装备 {r['equip']}｜满经验 {r['full']}｜金框 {r['gold']}"
                f"｜彩虹 {int(r['crit'])}｜人 {self.subject_people(r)}"
                f"｜训练后精力 {r['after'] if r['after'] is not None else '?'}"
                f"｜失败率 {r['fail'] if r['fail'] is not None else '?'}%"
                f"{base_info}")

        last_probed = None

        def probe_one(name, is_retry=False):
            """探测一个候选并返回 preview（未取到返回 None），日志统一在这里打。"""
            nonlocal last_probed
            if winter:
                preview = self.probe_subject(
                    name, box=boxes.get(name), cached_icons=wicons, retry=is_retry)
            else:
                preview = self.probe_subject(name)
            if preview is None:
                return None
            results[name] = preview
            last_probed = name
            r = results[name]
            base_info = ""
            if r.get("base_main") is not None:
                base_info = (f"｜主{r['base_main']}+副{r['base_sub']}"
                             f"={r['base_main']+r['base_sub']}")
            self.log_info(
                f"探测「{name}」：队友 {r['mates']}｜经理 {r['manager']}"
                f"｜装备 {r['equip']}｜满经验 {r['full']}｜金框 {r['gold']}"
                f"｜彩虹 {int(r['crit'])}｜人 {self.subject_people(r)}"
                f"｜训练后精力 {r['after'] if r['after'] is not None else '?'}"
                f"｜失败率 {r.get('fail') if r.get('fail') is not None else '?'}%"
                f"{base_info}")
            return preview

        pending_retry = []
        for name in candidates:
            if name == current:
                continue
            # 非雪原页列表上移需每轮重定位（probe_subject 内部完成）；雪原页复用首拍框。
            # 2026-12-27：雪灯祭进页第一下有背景色切换动效会吞点击，若当场连点同一标签，
            # 一旦延迟生效会凑成双击直接开练。所以雪原页本轮只点一次，没取到数字的
            # 候选放进 pending_retry，等第一轮全部探完后再统一回头补 1 次。
            if probe_one(name) is None:
                if winter:
                    pending_retry.append(name)
                    self.log_info(f"本轮未取到「{name}」有效预览，待本轮探完后回头补 1 次")
                else:
                    self.log_warning(f"找不到「{name}」的按钮框，跳过（未参与打分）")

        for name in pending_retry:
            # 回头补点时 retry=True：probe_subject 内部会重新抓帧定位按钮，不拿旧坐标盲点。
            if probe_one(name, is_retry=True) is None:
                results.pop(name, None)
                self.log_warning(f"补点后仍未取到「{name}」的有效预览，跳过（未参与打分）")

        # 失败率是每个科目各一个数。2026-11-17 起**不再用它筛候选池**：
        # 分数排第一的科目失败率 > 上限就休息，不再为了「不浪费一天」
        # 退而求其次去练一个低分科目（用户口径：不凑数）。
        fail_limit = int(self.config.get("失败率上限(%)"))
        probed = [n for n in candidates if n in results]
        fails = {n: results[n].get("fail") for n in probed}
        if fails:
            self.log_info("失败率：" + "、".join(
                f"{n} {v if v is not None else '?'}%" for n, v in fails.items()))

        # 六维当前值：进休息室时已经拍过快照（`parsers.snapshot_lounge`），
        # 这里**优先用那一份**，只有独立调用（回归 / 不带主循环）时才现场补读一次。
        # 注意：这里读它只为了排行「当前值低的科目优先」，**不是**面板的刷新点。
        attr_values = dict(self.info.get("attrs") or {}) or self.read_attribute_values(texts)

        # 属性取向（用户 2026-11-13）：位置优先属性乘最终分 ×1.1（2026-11-16），
        # 缺口不足阈值排除，过减半门槛打 0.5 折。阈值从配置读。
        info = roster.lookup(self.effective_captain())
        priority = attributes.priority_attrs(info.get("position"))
        soft_cap = int(params.attributes.soft_cap)
        gap_limit = int(params.attributes.gap_limit)
        caps = getattr(self, "_attr_caps", None) or {}

        def priority_tilt(name, value):
            """优先属性的倾斜**只在这里**：乘在最终分上（2026-11-16 口径；
            2026-12-09 删掉旧的兜底 +0.5，两条路径统一 ×1.1）。"""
            return value * self.PRIORITY_GAIN_FACTOR if name in priority else value

        def rank(name):
            """**兜底**：一个科目的面板基数都没读到时，用旧权重 + 缺口/减半规则。"""
            r = results.get(name) or {}
            score = priority_tilt(name, self.subject_score(r))
            pri = attributes.subject_priority(
                score, attr_values.get(name), caps.get(name), boxes[name].y,
                soft_cap=soft_cap, gap_limit=gap_limit)
            if pri is None:                 # 缺口不足 → 排除（旧规则保留）
                return None
            return (0, *pri)

        # 候选池 = **有队友的科目**（用户 2026-11-20：没有队友不能入选）。
        # 但只保留**真正探测过**的科目：探测失败的名字没有分数，留在池里等于按 0 分
        # 跟别人比，还可能被选去盲点；一个都没探到时退回当前已选，别乱点。
        pool = [n for n in candidates if n in results]
        if not pool:
            if self.stamina_gate_day(texts):
                gate_day = ("周五" if self.day_name(texts) == "五"
                            else "第4周周三")
                self._force_rest = True
                self._force_reason = f"{gate_day}：没有探测到任何候选"
                self.log_warning(f"{gate_day}：没有探测到任何候选 → 当天休息")
                self.exit_page(after_sleep=0.15)
                return True
            pool = [current] if current in boxes else list(boxes)
        # 选科评分（2026-12-11 用户口径）：基数(点) × people_mult(人数, 流派) + 22（经理）。
        # 2026-12-24 雪原越冬：流派加权建材 × 属性净收益 × 人数倍率（无 +22，见 scoring）。
        # 优先属性 ×1.1 仍放在最终分上（priority_tilt）。
        base_of = {}
        with_base = []
        if winter:
            base_of = {n: 0 for n in pool if (results.get(n) or {}).get("winter")}
            with_base = list(base_of)
            ranked = {n: priority_tilt(
                n, self.subject_value(results[n], 0, self.style))
                for n in with_base}
            self.log_info("选科目打分（雪原）：" + "、".join(
                f"{n}{'*' if n in priority else ''}={ranked[n]:.2f}"
                for n in sorted(ranked, key=ranked.get, reverse=True)))
        else:
            with_base = [n for n in pool
                         if (results.get(n) or {}).get("base_main") is not None]
            if with_base:
                for n in with_base:
                    r = results[n]
                    base_of[n] = (r.get("base_main") or 0) + (r.get("base_sub") or 0)
                ranked = {n: priority_tilt(
                    n, self.subject_value(results[n], base_of[n], self.style))
                    for n in with_base}
                self.log_debug("选科目打分：" + "、".join(
                    f"{n}{'*' if n in priority else ''}={ranked[n]:.2f}"
                    for n in sorted(ranked, key=ranked.get, reverse=True)))
            else:
                ranked = {n: rank(n) for n in pool}
                ranked = {n: key for n, key in ranked.items() if key is not None}
        if not ranked:
            self.log_warning("六维都接近上限，没有可练的科目 → 按原顺序选")
            plain_order = True
            ranked = {n: (priority_tilt(n, self.subject_score(results.get(n) or {})),
                          0, 0)
                      for n in pool}
        else:
            plain_order = False
        name = max(ranked, key=ranked.get)
        # 暴风雪前最后升温日（第1/3/5周周五）：优先练能升级建筑的项目；
        # 多个能升级的仍按原评分取最高，没人能升级就照常选。
        if winter and not plain_order:
            week = day = None
            for _r in results.values():
                if not _r.get("winter"):
                    continue
                week = week if week is not None else _r.get("winter_week")
                day = day if day is not None else _r.get("winter_day")
            if self.winter_upgrade_day(week, day):
                ups = {}
                for n in with_base:
                    will = self.winter_upgrade_buildings(
                        (results.get(n) or {}).get("winter_buildings") or {})
                    if will:
                        ups[n] = will
                if ups:
                    picked = max(ups, key=lambda n: ranked.get(n, 0))
                    detail = "、".join(
                        f"{n}({'/'.join(bs)})" for n, bs in ups.items())
                    self.log_info(
                        f"雪原最后升温日（第{week}周周{day}）：升级优先 "
                        f"{detail} → 选「{picked}」")
                    name = picked
        # 失败率只卡**第一名**（2026-11-17 用户口径）：分数最高的科目超限就休息，
        # 不再为了「不浪费一天」退而求其次去练低分科目。
        # 2026-11-18：去掉「失败率超限改休息」开关 —— 超限一律休息，不再暴露硬练选项。
        # 2026-12-24：雪原仍按上限严格执行（不再因训练后精力高而放行）。
        # 2026-12-30 用户口径：第一名失败率**读不到（?%）**时按打分依次往下找第一个
        # 可读且 ≤ 上限的科目兜底（明确超限有数字仍休息，不凑数）。
        top_fail = (results.get(name) or {}).get("fail")
        if top_fail is None:
            backup = next((n for n in sorted(ranked, key=ranked.get, reverse=True)
                           if n != name
                           and (results.get(n) or {}).get("fail") is not None
                           and results[n]["fail"] <= fail_limit), None)
            if backup is not None:
                self.log_info(
                    f"最优科目「{name}」失败率 ?%（读不到）→ 用「{backup}」"
                    f"（失败率 {results[backup]['fail']}%）兜底")
                name, top_fail = backup, results[backup]["fail"]
        if top_fail is None or top_fail > fail_limit:
            rates = "、".join(f"{n} {v if v is not None else '?'}%"
                              for n, v in fails.items())
            shown = top_fail if top_fail is not None else "?"
            self._force_rest = True
            self._force_reason = (f"最优科目「{name}」失败率 {shown}%"
                                  f" 超过上限 {fail_limit}%")
            self.log_warning(f"{self._force_reason}（{rates}）"
                             " → 退出科目页，回主界面休息")
            # 右上角返回箭头回训练日主界面；下一拍 handle_training_day 强制休息
            self.exit_page(after_sleep=0.15)
            return True
        # 第4周周三 / 商店流周五（`stamina_gate_day`）：第一名还要满足「训练后精力 ≥ 阈值」，
        # 不满足就休息，**不换第二名**（换人就是凑数）。
        # 商店流周五（2026-12-26 用户口径）：训练后精力 ≥ 25 就练；第4周周三仍是 ≥ 50。
        if self.stamina_gate_day(texts):
            gate_day = "周五" if self.day_name(texts) == "五" else "第4周周三"
            limit = self.rest_threshold(self.day_name(texts))
            after = (results.get(name) or {}).get("after")
            if after is None or after < limit:
                shown = after if after is not None else "?"
                self._force_rest = True
                self._force_reason = (f"{gate_day}：「{name}」训练后精力 {shown}"
                                      f" < {limit}")
                self.log_warning(f"{self._force_reason} → 退出去休息")
                self.exit_page(after_sleep=0.15)
                return True
        r = results.get(name) or self.empty_preview()
        # 2026-10-27：这一行必须同时打「金框」和「彩虹」。
        # 代码里彩框会让金框恒为 0（互斥），只打金框时彩框会被统计成「无框」，
        # 事后无法校准彩框权重（实测 118 次训练里彩框就是这么丢的）。
        value = attr_values.get(name)
        cap = caps.get(name)
        gap = cap - value if cap is not None and value is not None else None
        # 评分 = 基数(点) × people_mult(人数, 流派) + 22（经理）；优先 ×1.1 已进 ranked。
        if with_base:
            score_shown = self.subject_value(
                r, base_of.get(name, 0), self.style)
        else:
            score_shown = self.subject_score(r)
        self.log_info(
            f"选科目「{name}」（队友 {r['mates']}｜经理 {r['manager']}｜装备 {r['equip']}"
            f"｜满经验 {r['full']}｜金框 {r['gold']}｜彩虹 {int(r['crit'])}"
            f"｜评分 {score_shown:.2f}"
            f"｜当前值 {value if value is not None else '?'}"
            f"/{cap if cap is not None else '?'}"
            f"（缺口 {gap if gap is not None else '?'}）"
            f"｜{'优先' if name in priority else '普通'}）")

        # 若最佳科目不是当前选中的那个，先点一下选中（点两下会直接开练，
        # 所以统一只点一下，再按右上角「决定」）
        selected = last_probed or current
        if name != selected:
            box = self.find_subject_box(name)
            if box is not None:
                self.click_box(box, after_sleep=0.3)

        if not self.click_button("decide", after_sleep=0.6, must=False):
            box = self.find_subject_box(name)
            if box is not None:
                self.click_box(box, after_sleep=0.6)
        self._subject_confirmed_at = time.monotonic()
        chosen_fail = (results.get(name) or {}).get("fail")
        if chosen_fail is not None:
            self.info_set("当前失败率", f"{chosen_fail}%")
        self.log_info(f"训练「{name}」（失败率 "
                      f"{chosen_fail if chosen_fail is not None else '?'}%）")
        # 监控页「最近事件」：每个识别到的科目各写一条（用户 2026-12-10）。
        # 格式：<总分> 主M+副S=基数 ×人数倍率（流派·人N） [+22经理] 标记
        # 总分 = `subject_value`（优先属性再 ×1.1）；没有基数的科目走兜底。
        rows = []
        for n in boxes:
            r = results.get(n)
            key = ranked.get(n)
            notes = []
            if n == name:
                notes.append("★")
            if n in priority and key is not None:
                notes.append("优先")
            if not with_base and n in candidates and not plain_order:
                if key is None:
                    notes.append("缺口不足，排除")
                else:
                    cur_val, attr_cap = attr_values.get(n), caps.get(n)
                    if (cur_val is not None and attr_cap is not None
                            and cur_val >= soft_cap):
                        notes.append("已减半")
            suffix = ("  " + "  ".join(notes)) if notes else ""
            if key is None:
                if r is None:
                    if n == current:
                        cond = "当前已选（没有探测数据）"
                    elif n in candidates:
                        cond = "候选（预览未读到）"
                    else:
                        cond = "未入候选（无小人无框）"
                    rows.append((n, f"<—> {n} -> {cond}{suffix}"))
                else:
                    base = (r.get("base_main") or 0) + (r.get("base_sub") or 0)
                    cond = ("未参与排名（没读到基数）" if n in candidates
                            else "未入候选")
                    rows.append((n, f"<—> {n} "
                                     f"{self.subject_value_text(r, base, self.style)}"
                                     f" -> {cond}{suffix}"))
                continue
            if isinstance(key, tuple):
                total = key[1] if len(key) == 4 else key[0]
                rows.append((n, f"<{total:.2f}> {n} 兜底（没有基数）{suffix}"))
                continue
            base = (r.get("base_main") or 0) + (r.get("base_sub") or 0)
            rows.append((n, f"<{key:.2f}> {n} "
                             f"{self.subject_value_text(r, base, self.style)}"
                             f"{suffix}"))
        # _ui_event 每写一条就插到最前；从低分往高分写，最优的排最上面。
        def order(n):
            key = ranked.get(n)
            if key is None:
                return -1e9
            if isinstance(key, tuple):
                return key[1] if len(key) == 4 else key[0]
            return key

        for _n, text in sorted(rows, key=lambda kv: order(kv[0])):
            self._ui_event(self.handle_subject_select, event="选科", detail=text)
        return True

    def find_subject_box(self, name):
        """重新 OCR 当前帧，按名字找科目框（选中后按钮会整体上移，不能复用旧坐标）。

        必须**整词匹配**：match_text 的「拼接兜底」在没有匹配时会返回最大的那个框
        （2026-10-27 17:04 实跑：找「防守」返回了「失败率0%」框，点到 (895,118)，
        等于没点开科目，预览还是别人的）。
        """
        return self.subjects_from_texts(self._ocr_region()).get(name)

    def find_shop_button(self, texts):
        """比赛日右上角的商店入口按钮。

        2026-10-30 两次实跑的教训：
        * logs/debug/1030-150147_prematch_noshop_一/ocr.txt：OCR 把「商店」拆成
          「商」(1396,178)「店」(1426,178) 两个单字，中心 y=0.216 —— 旧版用
          top_right（y<0.20）去筛，两个字被切在区域外，整局不进店。
        * 同一块区域里还有顶栏的「新品上市」(1421,101)，旧版把「新品/新品上市」
          当候选，结果点在 y=0.10 的导航条上，店面根本没打开（15:04:04 那次）。
        所以：区域换成 shop_entry（放宽到 y<0.32），去掉「新品」类候选，
        「商」+「店」单字合并排最前 —— 那才是入口按钮本身。
        """
        from ok.feature.Box import Box
        area = self.texts_in_region(texts, "shop_entry")
        singles = [t for t in area if t.name.strip() in ("商", "店")]
        left = next((t for t in singles if t.name.strip() == "商"), None)
        right = next((t for t in singles if t.name.strip() == "店"), None)
        if left is not None and right is not None and right.x > left.x:
            if abs((left.y + left.height / 2) - (right.y + right.height / 2)) < left.height:
                x = min(left.x, right.x)
                y = min(left.y, right.y)
                w = max(left.x + left.width, right.x + right.width) - x
                h = max(left.y + left.height, right.y + right.height) - y
                return Box(name="商店", x=x, y=y, width=w, height=h)
        for name in ("商店", "商品", "商品手册", "手册"):
            btn = self.exact_text(area, (name,))
            if btn is not None:
                self.log_debug(f"商店按钮：整词命中「{name}」")
                return btn
        # 包含匹配兜底（OCR 拼接/多字）：长度限制住，别把正文当按钮。
        # 「新品上市」那块**提示标签**排在后面：真入口是它下面那个「商店」，
        # 标签点下去可能没反应（用户 2026-11-05 截图：标签在商店正上方）。
        # 标签和按钮被读成一个框（「新品上市 商店」）时允许长一点（≤10 字）。
        plain, fresh = [], []
        for t in area:
            name = t.name.strip()
            if "商店" not in name and "商品" not in name:
                continue
            is_fresh = any(m in name for m in labels.SHOP_FRESH_MARKS)
            if len(name) > (10 if is_fresh else 6):
                continue
            (fresh if is_fresh else plain).append(t)
        for t in plain + fresh:
            return t
        # 只剩一个单字（另一个字没识别出来）：点这个字，总比整局不进店强
        single = left or right
        if single is not None:
            return Box(name="商店", x=single.x, y=single.y,
                       width=single.width, height=single.height)
        return self.exact_text(texts, ("商店",))

    def handle_boost_training(self, texts):
        """加强训练二选一：按 **收益 × 成功率** 的期望值选（2026-10-26 用户口径）。

        实测 36×0.8=28.8 > 12×1.0=12；30×0.95=28.5、30×0.65=19.5 也都高于 10×1.0。
        点选中卡片的成功率文字中心，再点「确定」——不要点两张卡中间的空白。

        2026-10-27 用户录屏反馈：每张卡上其实有**两组数字**（卡顶气泡的「100%」+
        卡内大号「+36」，卡内还有一个小号同名数字），旧写法「每个百分比各算一张卡」
        会把同一张卡算成两张，还会出现「100%/+12、80%/+36」这种凭空的成功率。
        现在先按 x 坐标把数字**聚类成列**（一张卡一列），每列只取一组。
        """
        if self.match_text(texts, "加强训练") is None:
            return False

        # 2026-11-02 用户实机反馈：「每次经理的帮助事件，鼠标都有两次空点击——
        # 第一下点卡片没点下去，然后又点了继续又没点中」。日志（22:34:49~52）：
        #   22:34:49 训练结果：点屏幕继续      ← 页面在切换，中央是空的
        #   22:34:51/52 连点两次「确定」       ← 卡片那一下没生效，确定也跟着白点
        # 两个原因，各修一处：
        # 1. **页面淡入那一拍就点**：卡片还在滑入，点下去不生效 → 头一拍只观察；
        # 2. **点完卡片立刻点确定**（0.35s）：选中还在动画里 → 卡片与确定之间留出
        #    间隔，并且确定只点一次（`_boost_confirmed_at` 锁），避免下一拍重复点。
        # 计数**只在离开这页时**清零（LEAVE_RESETS），不要按「指纹变了」清零：
        # 这页的百分比/收益数字每次 OCR 都可能少一个字，指纹一变就重新「等一拍」，
        # 实测同一页会连打两次「头一拍先不点」，白等两拍（2026-11-02 22:57 日志）。
        self._boost_ticks = getattr(self, "_boost_ticks", 0) + 1
        if self._boost_ticks <= self.BOOST_SETTLE_TICKS:
            self.log_info("加强训练：头一拍先不点（卡片还在淡入）→ 等一拍")
            self.sleep(self.BOOST_SETTLE_SLEEP)
            return True
        if (time.monotonic() - getattr(self, "_boost_confirmed_at", 0.0)
                < self.BOOST_CONFIRM_LOCK):
            # 刚点过「确定」，页面正在切走：这一拍什么都别点
            self.log_debug("加强训练：已点过确定，等页面切走（不重复点）")
            self.sleep(0.3)
            return True

        rates = [t for t in texts if labels.PERCENT_RE.match(t.name.strip())]
        gains = [t for t in texts if labels.GAIN_RE.match(t.name.strip())]
        if not rates:
            # 2026-10-30：这一版加强训练是**文字效果**（「训练等级提升 / 精力提升+30」），
            # 没有百分比。以前直接点「确定」= 吃默认（正好是回精力那张）。
            # 现在按左右两半算分：等级/属性类算 100 分，纯「精力提升」排除，
            # 其余读得到 +N 的用 _effect_ev。
            left, right = self._boost_text_cards(texts)
            cards = [c for c in (left, right) if c is not None]
            if cards:
                best = max(cards, key=lambda c: (c["score"], -c["x"]))
                self.click(int(best["x"] * self.width),
                           int(best["y"] * self.height),
                           after_sleep=self.BOOST_CARD_SLEEP)
                self.log_info("加强训练（文字效果）："
                              + "｜".join(f"{c['label']}={c['score']:.0f}"
                                          for c in cards)
                              + f" → 选「{best['label']}」")
                self.sleep(self.BOOST_CONFIRM_GAP)   # 同上：等选中生效再点确定
                self.click_button("confirm", after_sleep=0.6, must=False)
                self._boost_confirmed_at = time.monotonic()
                return True
            # 实在认不出卡片：不盲点卡片，先按默认选择点「确定」，下一拍再判
            self.click_button("confirm", must=False)
            return True

        # 2026-11-07 实跑踩坑（logs/events/1107-223718）：OCR 漏读一张卡的收益数字
        # （「+48」没进框），旧版回退「成功率当收益」→ 100%×100=100 分反而全场最高，
        # 选了期望最低的左卡。当时改成「收益列不全就整拍跳过」，但兜底仍是同一条错规则。
        # 2026-11-08 又中一次（logs/unknown/1108-101106_boost_gain_missing_s308）：
        # 左卡浅蓝底白字 +48 整帧两处都漏，等 3 拍后 100% 当 +100 → 又选了左卡。
        # 现在两层修：
        #   ① 缺收益的卡**先裁卡面重读一次**（这类浅底白字整帧必漏，裁一次就中）；
        #   ② 重读仍缺就只从**读全了的卡**里选，**永不拿百分比当收益**；
        #      一张都读不全时按成功率选（同分布下成功率高的期望更高），不选左卡兜底。
        # 存证限流 10 秒一张（dump_unknown 没有自带限流）。
        def cluster(items, tol=0.08):
            """按 x 聚类成一列（同一张卡的所有数字）。返回 [(中心 x, [框...]), ...]。"""
            cols = []
            for t in sorted(items, key=lambda b: b.x):
                cx = (t.x + t.width / 2) / self.width
                if cols and abs(cx - cols[-1][0]) < tol:
                    cols[-1][1].append(t)
                else:
                    cols.append([cx, [t]])
            return [(c[0], c[1]) for c in cols]

        rate_cols = cluster(rates)
        gain_cols = cluster(gains)

        def gain_for(cx):
            """离这一列最近的收益框；太远（>0.20）算没有。"""
            if not gain_cols:
                return None
            _gcx, ggroup = min(gain_cols, key=lambda c: abs(c[0] - cx))
            if abs(_gcx - cx) < 0.20:
                return max(ggroup, key=lambda b: b.height)
            return None

        for cx, _group in rate_cols:
            if gain_for(cx) is not None:
                continue
            box = self._boost_gain_reread(cx)
            if box is not None:
                gains.append(box)
                gain_cols = cluster(gains)

        # 收益列和百分比列必须一一对上：少一个（收益漏读）或多一个（百分比漏读，
        # 收益会被邻卡抢走）都不能按缺数决策。
        if len(gain_cols) != len(rate_cols):
            self._boost_gain_missing = getattr(self, "_boost_gain_missing", 0) + 1
            if self._boost_gain_missing <= self.BOOST_GAIN_MISSING_MAX:
                if (time.monotonic()
                        - getattr(self, "_boost_gain_missing_at", 0.0) > 10.0):
                    # 这类漏读通常下一拍就自愈（2026-11-10 实跑 22 次全是两拍解决），
                    # 第一拍就报 warning 会刷屏；连续对不上才升到下面那条 warning。
                    self.log_debug(
                        f"加强训练：百分比 {len(rate_cols)} 列 / 收益 "
                        f"{len(gain_cols)} 列对不上，本拍不选，等下一拍重读")
                    self.dump_debug_once(texts, "boost_gain_missing")
                    self._boost_gain_missing_at = time.monotonic()
                return True
            self.log_warning(
                "加强训练：连续 "
                f"{self._boost_gain_missing} 拍「百分比 {len(rate_cols)} / 收益 "
                f"{len(gain_cols)}」列对不上（百分比或收益数字漏读）"
                " → 只从读全的卡里选（不拿成功率当收益）")
        else:
            self._boost_gain_missing = 0

        self.log_debug(
            "加强训练：百分比列 " + "｜".join(
                f"{c:.2f}:{','.join(b.name.strip() for b in bs)}" for c, bs in rate_cols)
            + " 收益列 " + "｜".join(
                f"{c:.2f}:{','.join(b.name.strip() for b in bs)}" for c, bs in gain_cols))

        picks = []
        unknown = []
        for cx, group in rate_cols:
            # 同一列里取字号最大的那个（大号才是卡片主数字）
            rate_box = max(group, key=lambda b: b.height)
            p = int(labels.PERCENT_RE.match(rate_box.name.strip()).group(1))
            gain = gain_for(cx)
            if gain is None:
                # 这张卡的收益读不出来：**不参与打分**，更不能拿 p 顶替
                unknown.append((p, cx))
                continue
            v = int(labels.GAIN_RE.match(gain.name.strip()).group(1))
            picks.append((v * p / 100.0, v, p, cx))
        if not picks:
            # 一张卡的收益都读不到：同分布假设下成功率越高期望越高 → 按成功率选
            p, card_cx = max(unknown, key=lambda u: u[0])
            self.click(int(card_cx * self.width), int(self.height * 0.5),
                       after_sleep=self.BOOST_CARD_SLEEP)
            self.sleep(self.BOOST_CONFIRM_GAP)
            self.click_button("confirm", after_sleep=0.6, must=False)
            self._boost_confirmed_at = time.monotonic()
            self.log_warning(f"加强训练：收益全部漏读 → 按成功率选 {p}% 那张")
            return True

        # 2026-10-29 用户：训练等级上调后加强训练从 2 张变 3 张。
        # 这里本来就是按列聚类、逐列算期望，2/3 张通用；只有「列数 < 2」或
        # 「同一列出现多组数字」才说明 OCR 把别的数字算进来了。
        if len(rate_cols) < 2 or any(len(bs) > 1 for _c, bs in rate_cols):
            # 数字列数不对 = 大概率 OCR 把卡上别的数字算进来了，存证一张人工核对
            self.log_warning(
                f"加强训练：识别到 {len(rate_cols)} 个百分比列"
                f"（{'；'.join(','.join(b.name.strip() for b in bs) for _c, bs in rate_cols)}），已存证")
            self.dump_debug_once(texts, "boost")

        ev, v, p, card_cx = max(picks, key=lambda x: x[0])
        # 点**卡片正中**：只点成功率文字框（在卡片顶部）实测会落在两卡之间偏上的位置
        # （用户 2026-10-27 录屏：两张卡中间出现了一次多余点击）。
        # 点**卡片正中**：只点成功率文字框（在卡片顶部）实测会落在两卡之间偏上的位置
        # （用户 2026-10-27 录屏：两张卡中间出现了一次多余点击）。
        # 2026-11-02：点完卡片**等选中动画走完**再点确定（旧版 0.35s 太短，
        # 用户看到「点卡片没点下去 → 又点确定也没点中」两次空点击）。
        self.click(int(card_cx * self.width), int(self.height * 0.5),
                   after_sleep=self.BOOST_CARD_SLEEP)
        self.sleep(self.BOOST_CONFIRM_GAP)
        self.click_button("confirm", after_sleep=0.6, must=False)
        self._boost_confirmed_at = time.monotonic()
        detail = "  ".join(f"{pp}%/+{vv}={e:.0f}" for e, vv, pp, _cx in picks)
        if unknown:
            detail += "（收益漏读、未参与：" + "、".join(f"{pp}%" for pp, _cx in unknown) + "）"
        self.log_info(f"加强训练：{detail} → 选 {p}%/+{v}")
        return True

    # 「选择憋气难度」页（2026-11-04 实跑落到这里，落到 unknown 兜底连点中央 → 任务停）
    BREATH_MARKS = ("憋气难度", "选择憋气")
    BREATH_CARD_RE = re.compile(r"(\d+)\s*分钟")
    BREATH_CONFIRM_POINT = (0.472, 0.878)     # 1549x871 实测「确定」@ (731,765)
    # 卡底的体力消耗（⚡20 / ⚡0 / ⚡10）：OCR 读成「B 20」「B10」或纯数字。
    BREATH_COST_RE = re.compile(r"(\d+)\s*$")
    BREATH_COST_ROW = (0.60, 0.72)             # 1549x871 实测 y=567~621
    BREATH_SETTLE_TICKS = 1                    # 头一拍只观察，不点卡
    BREATH_SETTLE_SLEEP = 0.3

    def handle_breath_difficulty(self, texts):
        """憋气难度页：先选**时长最长**的那档卡，再点「确定」。

        2026-11-04 两次实跑都栽在这一页（`logs/debug/1104-102510_nochange3/ocr.txt`、
        `logs/mcp/f7b666eb…/run.log` 第 77~1200 步）：

            「选择憋气难度」+ 两张卡
               进阶 / 2分钟 / 随机获得属性或零用钱
               进阶 / 3分钟 / 有机会获得大量零用钱
            + 底部「确定」

        **第一版只点「确定」→ 点了 1019 次页面一动不动**（卡片没选中时「确定」是废的），
        白烧 1200 步 27 分钟。所以必须先点卡再确定。

        选哪档：**时长更长的档收益更高**（3分钟那张写的是「有机会获得大量零用钱」），
        但卡底那排数字是**体力消耗**（⚡20 / ⚡0 / ⚡10），当前体力不够的档点了也选不中
        （2026-11-25 实跑：4 分钟档要 20、体力只有 16 → 卡片点不中，「确定」连点无效）。
        所以先按体力筛掉买不起的档，再取时长最长。
        """
        if self.match_text(texts, self.BREATH_MARKS) is None:
            return False
        # 页面刚淡入时卡片还在滑入，这一拍点卡必空（2026-11-30 18:57 实跑：
        # 读到页面后 0.15 秒点卡，卡片没选中 → 确定连点两次无效 → 降档）。
        # 头一拍只等，下一拍再选卡（同 handle_boost_training / handle_stock_pick）。
        self._breath_ticks = getattr(self, "_breath_ticks", 0) + 1
        if self._breath_ticks <= self.BREATH_SETTLE_TICKS:
            self.log_info("憋气难度页：头一拍先不点（卡片还在淡入）→ 等一拍")
            self.sleep(self.BREATH_SETTLE_SLEEP)
            return True
        if not getattr(self, "_breath_picked", False):
            cards = [(int(m.group(1)), t) for t in texts
                     for m in [self.BREATH_CARD_RE.search(t.name.strip())] if m]
            if cards:
                minutes, card, stamina = self.pick_breath_card(cards, texts)
                x, y = self._breath_card_point(card, texts)
                # 2026-11-14 实跑（logs/1114-230254_野上泷/debug/
                # 1114-230512_noresp3s）：这一下点击被「让路」闸门吞掉了
                # （clicks.jsonl 里没有记录），但 `_breath_picked` 照样设成 True
                # → 之后每拍只点「确定」，卡片永远是灰的，连点到看门狗接管。
                # 所以**只认真的发出去的点击**：`_last_click_at` 只在点击完成时更新。
                before = getattr(self, "_last_click_at", 0.0)
                self.log_info(f"憋气难度页：选 {minutes} 分钟那档"
                              f"（体力 {stamina}，在买得起的档里取最长）@({x},{y})")
                # 卡片淡入：这一拍 OCR 已经读到卡，但按钮还在滑入，点早了会点空
                # （2026-11-17 实跑：进来第一拍没点中左边金卡，之后一直空点确定）。
                # 0.05 秒不够：2026-11-26 11:41 又点空一次（4 分钟档 → 降成 0 消耗档），
                # 实战经验 0.15 秒最合适。
                self.sleep(0.15)
                self.click(x, y, after_sleep=0.5)
                picked = getattr(self, "_last_click_at", 0.0) != before
                if not picked:
                    self.log_warning("憋气难度页：选卡那次点击被让路跳过 → 下一拍重试")
                self._breath_picked = picked
                return True
            self.log_warning(f"憋气难度页：认不出「N分钟」卡片 → 直接点确定"
                             f"（读到 {[t.name.strip() for t in texts][:6]}…）")
        # 连点两次「确定」还在这页：卡片没选中（点空，或这一档体力不够）。
        # 重置 `_breath_picked` 并**换下一档**，别一直重选同一张。
        confirms = getattr(self, "_breath_confirms", 0)
        if confirms >= 2 and getattr(self, "_breath_picked", False):
            self._breath_picked = False
            self._breath_confirms = 0
            self._breath_rank = getattr(self, "_breath_rank", 0) + 1
            self.log_warning("憋气难度页：确定点了两次没反应 → 换下一档重选")
            return True
        self._breath_confirms = confirms + 1
        if self.click_button("confirm", texts=texts, after_sleep=0.9, must=False):
            self.log_info("憋气难度页：确定")
            return True
        x, y = self.BREATH_CONFIRM_POINT
        self.click(int(self.width * x), int(self.height * y), after_sleep=0.9)
        self.log_warning("憋气难度页：没认出「确定」文字 → 按实测坐标点（0.472, 0.878）")
        return True

    def pick_breath_card(self, cards, texts):
        """从「N分钟」卡里选一档：**先按体力筛，再取时长最长**。

        卡底那排数字（⚡20 / ⚡0 / ⚡10）是**体力消耗**，不是零花钱 ——
        2026-11-25 实跑（logs/1125-093234_野上泷/debug/1125-094543_nochange3）：
        4 分钟档要 20 体力、当前只有 16，点卡只弹「请选择一个选项」，
        「确定」连点无效 → 卡死到看门狗。同页零花钱 441，一分都没扣。

        体力/单卡消耗读不到时不拦（沿用旧行为）；`_breath_rank` 是
        「连续两次点确定没反应」后的降档序号，见 handle_breath_difficulty。
        返回 (分钟, 卡片框, 当前体力)。
        """
        stamina = self.top_bar(texts).get("stamina")
        ranked = sorted(cards, key=lambda c: -c[0])
        if stamina is not None:
            ranked = [c for c in ranked
                      if (self.breath_card_cost(c[1], texts) or 0) <= stamina] or ranked
        rank = getattr(self, "_breath_rank", 0)
        minutes, card = ranked[min(rank, len(ranked) - 1)]
        return minutes, card, stamina

    def breath_card_cost(self, card, texts):
        """卡底闪电旁的数字 → 这一档消耗的体力；读不到返回 None（不拦）。"""
        cx = (card.x + card.width / 2) / self.width
        lo, hi = self.BREATH_COST_ROW
        best = None
        for t in texts:
            m = self.BREATH_COST_RE.search(t.name.strip())
            if m is None:
                continue
            tx = (t.x + t.width / 2) / self.width
            if not lo <= (t.y + t.height / 2) / self.height <= hi:
                continue
            if abs(tx - cx) > 0.10:
                continue
            if best is None or abs(tx - cx) < best[0]:
                best = (abs(tx - cx), int(m.group(1)))
        return best[1] if best else None

    def _breath_card_point(self, card, texts):
        """卡片的点击点：**标签下沿和说明文字上沿之间的空白区**。

        2026-11-04 实机（同一页两次踩）：
          - 点「4分钟」文字框中心 (307, 408) → **选不中**，「确定」一直是灰的，
            点了 1000+ 次也不动；
          - 点卡身 (400, 450) → 立刻选中（「确定」由灰转黄）。

        2026-11-14 实跑又栽一次（`logs/1114-201708_野上泷/debug/1114-202055_noresp3s`）：
        当时的写法取**说明文字中心** (406, 490)，落在「更高概率获得大量零用钱」
        这行字上 —— 游戏把点击吃掉了（「确定」一直是灰的，连点 4 次没反应）。
        说明文字在卡里，但**点文字不等于点卡**。

        所以取「标签下沿」和「说明文字上沿」的**中点**：
        那一带是纯卡身空白，不会有文字层拦截。
        上面那次的坐标正好回到实测有效的 450。
        """
        cx = (card.x + card.width / 2) / self.width
        cy = (card.y + card.height / 2) / self.height
        below = [t for t in texts
                 if cy + 0.02 < (t.y + t.height / 2) / self.height < cy + 0.22]
        if below:
            t = min(below, key=lambda b: abs((b.x + b.width / 2) / self.width - cx))
            if abs((t.x + t.width / 2) / self.width - cx) <= 0.09:
                # 标签下沿 → 说明文字上沿，取中点（纯空白区）
                gap_y = (card.y + card.height + t.y) / 2
                return int(t.x + t.width / 2), int(gap_y)
        return int(self.width * cx), int(self.height * (cy + 0.09))


