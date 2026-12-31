"""比赛全流程：赛前准备、开场 ▶▶、比赛内快进、赛程结算、技能三选一、事件选项、倍速。

这些 handler 同时被 `TrainingTask`（养成）和 `TrialTask`（常驻快速比赛）复用，
所以不要在这里假设「当前一定在养成流程里」。
"""

import time

import os

import cv2
import numpy as np

from ok.feature.Box import Box

from src.tasks.training import page_signatures, pages, results
from src.tasks.training.constants import STAMINA_RECOVER_GAP_MIN
from src.tasks.ui import Defs
from src.tasks.ui import labels


def new_match_flags():
    """比赛内「手动修正 / 快进」标记的初始值。

    三处默认值（训练任务初始化、跨天重置、离开比赛界面重置）共用这一个工厂。
    之前是三份字典字面量，改一处忘另一处就会让某个入口读到旧结构（2026-11-15 收敛）。
    """
    return {"manual_fixed": False, "fast_clicked": False, "last_fast_at": 0.0}


class MatchHandlers:

    # 点「跳过比赛」后的确认窗（秒）：窗内赛前页/赛前按钮残影一律不点，等干净横幅。
    # 实测跳过成功后赛前残影最晚约 3.16s 退净，纯横幅一出立即点（不等窗）；
    # 真跳不过一直停在原赛前页，窗口到期后照常降级点「开始比赛」。
    SKIP_CONFIRM_SECONDS = 3.5

    # --- PT 活动积分结算页：背景层两颗按钮中间的缝隙（用户 2026-12-30 指出）---
    # 实测 1600x900 存证帧：左（蓝）按钮 x 418..776 / 中轴 y=800，
    # 右（黄）按钮 x 823..1169 / 中轴 y=798，缝隙 x 776..823 → 点击 (800, 799)。
    # 换算成比例：(0.4997w, 0.8878h)。x 几乎正中，分辨率变化时按比例取即可。
    PT_GAP_X = 0.4997
    PT_GAP_Y = 0.8878

    # --- 左下角 ▶▶ 快进按钮的像素判据（见 Defs.MATCH_FF_ROI）---
    # 标定：历史 4895 帧（docs/shots + logs/unknown）只有 18 帧过，
    # 全是「准备跳球 / 对位 / 比赛内二选一」这些比赛画面，无一误判（2026-10-31）。
    # 药丸=深藏青实心块（灰度<80），双三角=白；信箱黑边/整块黑会被
    # 「贴边」「面积上限」「横长条」三条挡掉。
    FF_DARK = 80             # 药丸底色上限（灰度）
    FF_BRIGHT = 150          # 双三角白色下限（灰度）
    FF_MIN_DARK = 0.20       # 药丸面积 / ROI 面积
    FF_MAX_DARK = 0.75       # 整块黑（信箱黑边）会到 0.9 以上
    FF_ASPECT = (2.0, 6.0)   # 药丸是横长条
    FF_BRIGHT_RANGE = (0.03, 0.45)   # 双三角在药丸内的占比（实拍 0.089~0.136）

    # --- 活动闯关星数页（2026-11-21 用户截图，1548x871）---
    # 星星在每行最前面，位置随文字长度变；文字过长会截断换行，所以只认星星。
    # 实心金色 = 已获得，灰色 = 未获得（用户口径）。
    # 下边界留到按钮上方：文字换行会把最后一行往下推，但不能吃进「继续」按钮。
    STAR_ROI = (0.20, 0.32, 0.80, 0.78)   # 条件列表区域（画面比例）
    STAR_GOLD_HSV = ((10, 100, 150), (40, 255, 255))
    STAR_GRAY_HSV = ((0, 0, 80), (180, 60, 170))
    STAR_AREA = (0.00020, 0.0030)         # 星形连通块面积 / 整帧面积
    STAR_SIZE = (0.012, 0.010, 0.065, 0.065)  # 宽下限/高下限/宽上限/高上限（画面比例）
    # 填充率上限 0.75 挡掉整行黄色高光条（实拍 0.96~0.99）；长宽比上限 2.6 挡横向光条。
    STAR_SHAPE = (0.20, 0.75, 2.6)        # 填充率下限/上限、长宽比上限
    GRAY_STAR = (0.00045, 0.42)           # 灰星面积下限、填充率下限（灰字碎块 0.00025/0.34）

    def match_ff_visible(self, frame=None):
        """左下角 ▶▶ 快进按钮在不在（像素判定，不依赖 OCR）。

        为什么必须看像素：比赛开场（跳球前）整屏只有球场/「准备跳球」，
        OCR 一个可点控件都读不出来（实拍 logs/unknown/1026-155558：只有
        「坚行」「一心一意」两条噪声），而按钮本身是无文字图标
        （偶尔读成 "I"，位置也不稳）。所以不能用文字判「在比赛里」。

        2026-10-31 事故：`_match_intro_at` 只在「前往比赛」分支置位，
        但实战里点完「跳过比赛」游戏会直接进场 → 时间戳没置上 →
        整段开场一次没点，等跳球后 HUD 出来才开始点快进（用户现场复现）。
        """
        frame = frame if frame is not None else getattr(self, "_tick_frame", None)
        if frame is None:
            frame = getattr(self, "frame", None)
        if frame is None or not hasattr(frame, "shape"):
            return False
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = Defs.MATCH_FF_ROI
        roi = frame[int(height * y1):int(height * y2), int(width * x1):int(width * x2)]
        if roi.size == 0:
            return False
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        rh, rw = gray.shape[:2]
        dark = (gray < self.FF_DARK).astype(np.uint8)
        if float(dark.mean()) < self.FF_MIN_DARK:
            return False
        _, _, stats, _ = cv2.connectedComponentsWithStats(dark, 8)
        lo, hi = self.FF_ASPECT
        best = None
        for i in range(1, len(stats)):
            bx, by, bw, bh, area = (int(v) for v in stats[i])
            if not (self.FF_MIN_DARK * dark.size <= area <= self.FF_MAX_DARK * dark.size):
                continue
            if not (lo <= bw / max(bh, 1) <= hi):
                continue
            # 贴边 = 整块黑边/背景，不是按钮
            if bx <= 1 or by <= 1 or bx + bw >= rw - 1 or by + bh >= rh - 1:
                continue
            if best is None or area > best[4]:
                best = (bx, by, bw, bh, area)
        if best is None:
            return False
        bx, by, bw, bh = best[:4]
        pill = gray[by:by + bh, bx:bx + bw]
        bright = float((pill > self.FF_BRIGHT).mean())
        bright_lo, bright_hi = self.FF_BRIGHT_RANGE
        return bright_lo <= bright <= bright_hi

    def handle_match_intro(self, texts):
        """NBA 转场：**跳过比赛 / 赛后结算之后**一闪而过的 NBA logo，没有可点的控件。

        2026-10-26 复盘：这个页面从不出现在比赛开场，只在「跳过比赛」成功和结算
        返回之后出现，约 1 秒自己走完。点左下角（比赛内快进的位置）不会有任何反应，
        所以这里只等，不点。
        2026-10-31：左下角要是有 ▶▶（VS/开场页 OCR 有时会读成 VS），
        让给 handle_in_match 去点，别在这里干等 0.4 秒。
        """
        if pages.win_banner_skip(self, texts) is not None:
            return False
        if pages.skip_transition_waiting(self, texts):
            return False
        if self.match_ff_visible():
            return False
        names = {t.name.strip() for t in texts}
        if not (names & {"NBA", "VS"}):
            return False
        # 纯转场页：文字很少，避免在比赛结算/数据页误判
        if len([t for t in texts if len(t.name.strip()) >= 2]) > 6:
            return False
        self._no_stall_until = time.monotonic() + 3
        self.sleep(0.4)
        return True

    def handle_in_match(self, texts):
        """比赛内：先把手动切成自动，再连点「快进」。

        开场阶段（跳球前）左下角**只有一个 ▶▶ 快进按钮**，没有「自动/手动」，
        旧代码因为找不到这两个词直接 return False，整段开场一次都不点
        （用户 2026-10-26 现场截图确认）。现在用两条判据认这个窗口：
        ① `_match_intro_at`（还留着：给「前往比赛 / 总是进比赛」分支用）；
        ② `match_ff_visible()` 直接看左下角有没有 ▶▶ —— 比赛进场路径太多
        （跳过比赛后游戏自己进场、用户手动点进场、外部战斗脚本接管），
        只靠时间戳会漏（2026-10-31 用户现场复现：整段开场没点）。
        """
        if pages.win_banner_skip(self, texts) is not None:
            self._match_intro_at = 0.0
            return False
        if pages.skip_transition_waiting(self, texts):
            return False
        hud = self.texts_in_region(texts, "match_hud")
        intro = bool(self._match_intro_at) and time.monotonic() - self._match_intro_at < 90
        ff = self.match_ff_visible()
        if not hud and not intro and not ff:
            return False
        # 赛前准备页还没点掉：交给 handle_prepare 继续点「跳过/前往比赛」
        if self.match_text(texts, ("跳过比赛", "前往比赛")) is not None:
            return False

        auto = self.match_text(hud, "自动")
        manual = self.match_text(hud, "手动")
        if auto is not None or manual is not None:
            self._match_intro_at = 0.0          # 跳球完成，开场窗口关闭
        if manual is not None:
            self.click_box(manual, after_sleep=0.35)
            self.log_info("比赛：手动 → 自动")
            return True
        if auto is None and not intro and not ff:
            return False

        self.click_match_fast_forward(after_sleep=0.6)
        if auto is None:
            self.log_debug("比赛开场：点左下角 ▶▶ 快进")
        return True

    def handle_match_result(self, texts):
        """比赛结算 / 赛程页 / 目标达成：一路点「下一步」或「点击屏幕继续」。

        判定必须**整词**：「失败率 0%」里也有「失败」，科目页会被误判成结算页。

        一局的终点（用户 2026-10-26）：最终结算页（A 级评价大字那张）点「下一步」
        会进入**注册球员编队** —— 那是这一局的终点，任务停在这里。
        判据：只有评价等级大字（A/S/B 单独成框）+ 没有顶栏周数，才点「下一步」；
        点完看到「选择器材/确认编队」等编队页文字后，run() 直接 return 结束。

        限时比赛活动（2026-11-03 用户截图，活动赛赛程页）：页面上是
        「第1轮进行中 / 已晋级A组 / 胜利·失败 / 暂时退出 / 继续匹配」，
        **没有「下一步」**。但它有单独的「胜利」「失败」大字，会被下面的
        RESULT_TITLE_RE 认成结算页，然后掉进兜底 —— 点不动。
        所以「继续匹配」必须在这条兜底之前认领，且优先级最高。
        """
        # 跳过确认窗内的赛前残影统一让路等干净横幅。
        if pages.skip_transition_waiting(self, texts):
            return False
        # 活动赛：只有一个可靠的推进按钮。放在最前，别让任何其它判据抢先。
        resume = self.exact_text(texts, labels.BUTTONS["continue_match"])
        if resume is not None:
            self.click_box(resume, after_sleep=1.2)
            self.log_info("活动赛：继续匹配")
            self._match_intro_at = 0.0          # 上一局的开场窗口作废
            self._skip_requested_at = 0.0
            return True
        # 「赛前准备」胜利预测页（跳过比赛后两队战力对比 + 确认）：不是结算页，交给 handle_prepare。
        if pages.is_page(self, texts, "prepare"):
            return False
        # 干净胜利横幅（右下角「跳过」，无赛前残影）：RESULT_TITLE_RE 可能被「胜利S」漏掉，
        # 且 must 点横幅的「跳过」框本身（不能点右下角重叠位置以外的坐标）。
        banner_skip = pages.win_banner_skip(self, texts)
        if banner_skip is not None:
            self._skip_tries = 0
            self._skip_requested_at = 0.0
            self._match_intro_at = 0.0
            self._result_wait_since = 0.0
            self.click_box(banner_skip, after_sleep=0.6)
            self.log_info("结算：跳过胜利动画")
            return True
        # 排除「关卡列表页」（关卡加成 + 奖励预览）。
        # 2026-11-14 改名：签名表里这一条原来叫 `match_result`，
        # 和 `pages.py` 的 `match_result`（比赛结算页）同名不同义 ——
        # 同名两套答案，实测有 331 帧判定不一致。现在叫 `stage_list`。
        if page_signatures.page_is_other(self, texts, "stage_list"):
            return False
        # 锦标赛对阵图：只有「赛程已完成 / 距离下场比赛 / 下一场」和学校名，
        # 没有「结算/赛程」这种整词标题，旧判据认不出来会被事件 handler 当成竖排选项。
        if self.match_text(texts, labels.STAGE_LIST_MARKS) is not None:
            nxt = self.match_text(texts, "下一步")
            if nxt is None:
                nxt = self.match_text(texts, "下一场")
            if nxt is not None:
                self.click_box(nxt, after_sleep=0.6)
                self.log_info("赛程：下一步")
            return True
        nxt_match = self.match_text(texts, "下一场")
        if nxt_match is not None:
            self.click_box(nxt_match, after_sleep=0.6)
            self.log_info("赛程：下一场")
            return True
        # 2026-12-08 实拍：「结算」标题被读成「十」、「下一步」也漏读时，
        # 靠奖励行 + 底部黄色按钮认领这一页并点掉（判据与 pages 同源）。
        if pages.settlement_reward(self, texts):
            self._skip_tries = 0
            self._click_advance_button("结算")
            return True
        if self.match_text(texts, (labels.RESULT_TITLE_RE,)) is None:
            return False
        self._skip_tries = 0                # 下一场赛前准备重新尝试跳过
        self._skip_requested_at = 0.0
        self._match_intro_at = 0.0          # 结算已出，上一局开场快进窗口作废
        # 2026-12-07 新页面：整屏「胜利」大字 + 右下角「跳过」。
        # 点屏幕中央不会推进（中央是胜利动画），必须点「跳过」。
        skip = self.exact_text(texts, ("跳过",))
        if skip is not None:
            self.click_box(skip, after_sleep=0.6)
            self.log_info("结算：跳过胜利动画")
            return True
        nxt = self.match_text(texts, "下一步")
        if nxt is not None:
            self.click_box(nxt, after_sleep=0.5)
            self.log_info("结算：下一步")
            return True
        hint = self.match_text(texts, labels.TAP_TO_CONTINUE_HINTS)
        if hint is not None:
            self._result_wait_since = 0.0
            self.click_continue_hint(hint, tag="结算")
            return True
        # OCR 漏读推进文字时，按底部居中的黄色按钮兜底（2026-12-08 实拍：
        # 「结算 / 获得 / 零用钱70 / 下一步」，白字黄底的「下一步」没被读出）。
        if self._click_advance_button("结算"):
            self._result_wait_since = 0.0
            return True
        # 2026-12-08 实跑：结算/胜利/目标达成的转场页先出现比分或标题，
        # 「下一步 / 点击屏幕继续 / 奖励弹层」晚 1~2 秒才出来。没有控件时先等
        # 最多 3 秒，不要立刻 blind_fallback（那会把任务直接停掉）。
        since = getattr(self, "_result_wait_since", 0.0)
        if not since:
            self._result_wait_since = time.monotonic()
            self.log_info("结算转场：等推进控件出现")
            return True
        if time.monotonic() - since < 3.0:
            return True
        self._result_wait_since = 0.0
        # 找不到任何推进控件：不点屏幕中央，交给统一兜底（存证→重读→停）
        self.blind_fallback(texts, "result_no_next", finder=self._result_recovered)
        return True

    def _click_advance_button(self, tag):
        """OCR 没读出「下一步」时，点底部居中的黄色按钮。

        只认「底部 + 居中 + 足够宽」的黄色按钮 —— 结算页的推进按钮是那颗
        大按钮；页面上别的小黄块（图标、价格）不会被点到。
        """
        box = pages.bottom_advance_button(self)
        if box is None:
            return False
        bx, by, bw, bh = box
        self.click(int(bx + bw / 2), int(by + bh / 2), after_sleep=0.6)
        self.log_info(f"{tag}：OCR 没读出文字 → 点底部黄色按钮")
        return True

    def _result_recovered(self, texts):
        """重读后：结算页已经翻走，或又找到了推进控件，都算恢复。"""
        if self.match_text(texts, (labels.RESULT_TITLE_RE,)) is None:
            return True
        return self._advance_result(texts)

    def _advance_result(self, texts):
        """重读后的结算页再找一次推进控件；找到就点，返回是否恢复。"""
        if (skip := self.exact_text(texts, ("跳过",))) is not None:
            self.click_box(skip, after_sleep=0.6)
            self.log_info("结算：重读后点「跳过」")
            return True
        if (nxt := self.match_text(texts, "下一步")) is not None:
            self.click_box(nxt, after_sleep=0.5)
            self.log_info("结算：重读后点「下一步」")
            return True
        if (hint := self.match_text(texts, labels.TAP_TO_CONTINUE_HINTS)) is not None:
            self.click_continue_hint(hint, tag="结算重读")
            return True
        if self._click_advance_button("结算重读"):
            return True
        return False

    def handle_first_clear_reward(self, texts):
        """首通奖励遮罩：只点底部的「点击任意区域关闭」，**不要点屏幕中央**。

        2026-12-03 用户口径：中间奖品图标可以交互，点中间会误开奖品；
        只点底部这行提示文字。点完露出下面的星数页，由星数 handler 接着处理。
        """
        hint = self.exact_text(texts, labels.BUTTONS["close_anywhere"])
        if hint is None:
            return False
        self.click_box(hint, after_sleep=0.6)
        self.log_info("首通奖励：点击任意区域关闭（点文字）")
        return True

    def match_stars(self, frame=None):
        """数闯关星数页的星：返回 (金色实心星, 灰色未达成星)，读不到画面返回 None。

        2026-11-21 用户口径：星星在每行最前面，位置随文字长度变；行数 = 关卡
        要求星数；文字过长会截断换行，所以**只认星星、不认文字行**。
        实心金色 = 已获得，灰色 = 未获得。
        """
        frame = frame if frame is not None else getattr(self, "_tick_frame", None)
        if frame is None:
            frame = getattr(self, "frame", None)
        if frame is None or not hasattr(frame, "shape"):
            return None
        height, width = frame.shape[:2]
        area = width * height
        x1, y1, x2, y2 = self.STAR_ROI
        roi = frame[int(y1 * height):int(y2 * height),
                    int(x1 * width):int(x2 * width)]
        if roi.size == 0:
            return None
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

        def count(mask, min_area, min_fill):
            total = 0
            n, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
            for i in range(1, n):
                _, _, ww, hh, a = stats[i]
                if ww <= 0 or hh <= 0:
                    continue
                fill = a / float(ww * hh)
                aspect = max(ww, hh) / float(min(ww, hh))
                if (area * min_area <= a <= area * self.STAR_AREA[1]
                        and width * self.STAR_SIZE[0] <= ww <= width * self.STAR_SIZE[2]
                        and height * self.STAR_SIZE[1] <= hh <= height * self.STAR_SIZE[3]
                        and min_fill <= fill <= self.STAR_SHAPE[1]
                        and aspect <= self.STAR_SHAPE[2]):
                    total += 1
            return total

        gold = cv2.inRange(hsv, np.array(self.STAR_GOLD_HSV[0]),
                           np.array(self.STAR_GOLD_HSV[1]))
        gray = cv2.inRange(hsv, np.array(self.STAR_GRAY_HSV[0]),
                           np.array(self.STAR_GRAY_HSV[1]))
        return (count(gold, self.STAR_AREA[0], self.STAR_SHAPE[0]),
                count(gray, self.GRAY_STAR[0], self.GRAY_STAR[1]))

    def handle_match_star_result(self, texts):
        """闯关星数页：满星点「继续」，缺星点「重新挑战」（**只给快速比赛用**）。

        2026-11-21 用户截图：`胜利 / 第三章第6关 / 5 行条件 / 返回 / 重新挑战 / 继续`。
        有的关卡要 3 星、有的要 5 星，行数由要求决定；实心金色 = 已获得，
        灰色 = 未获得。文字过长会换行，所以只数星星。
        """
        retry = self.exact_text(texts, labels.BUTTONS["retry_match"])
        cont = self.exact_text(texts, labels.BUTTONS["continue"]
                               + labels.BUTTONS["next_stage"])
        if retry is None or cont is None:
            return False
        stars = self.match_stars()
        if stars is None:
            return False
        gold, gray = stars
        if gold + gray < 3:
            self.log_warning(f"闯关星数页：只识别到 {gold + gray} 颗星，先不动")
            return False
        self._skip_tries = 0                     # 下一场赛前准备重新尝试跳过
        self._skip_requested_at = 0.0
        self._match_intro_at = 0.0               # 上一局的开场窗口作废
        if gray:
            self.click_box(retry, after_sleep=1.0)
            self.log_info(f"闯关：{gold}/{gold + gray} 星，{gray} 颗灰星 → 重新挑战")
            return True
        self.click_box(cont, after_sleep=1.0)
        self.log_info(f"闯关：满星 {gold}/{gold} → 继续")
        return True

    def handle_match_retry(self, texts):
        """活动赛/关卡失败页：「重新挑战」重开一局（**只给快速比赛用**）。

        2026-11-21 用户截图（第三章第6关）：
        `失败 / 提高球员评分后再来试试吧！ / 返回 / 重新挑战`。
        旧路径先被 handle_match_result 的「失败」认成结算页，再点屏幕中央，
        点不动。不要加进 TrainingTask 的注册表：养成流程遇到这页应当停下，
        不能替用户把一局反复重开。
        """
        # 只在真正的失败页重开。满星/胜利页也有「重新挑战」，盲点会再进一局
        # （2026-12-03 实况：3 星已满仍被重新挑战带进比赛）。
        if self.match_text(texts, "失败率") is not None:
            return False
        if self.match_text(texts, "失败") is None:
            return False
        # 闯关星数页也有「重新挑战」，但它还有「继续 / 下一关」；
        # 让给星数 handler 判满星。
        if self.exact_text(texts, labels.BUTTONS["continue"]
                           + labels.BUTTONS["next_stage"]) is not None:
            return False
        retry = self.exact_text(texts, labels.BUTTONS["retry_match"])
        if retry is None:
            return False
        self.click_box(retry, after_sleep=1.0)
        self.log_info("活动赛：重新挑战")
        self._match_intro_at = 0.0          # 上一局的开场窗口作废
        self._skip_tries = 0                # 下一场赛前准备重新尝试跳过
        self._skip_requested_at = 0.0
        return True

    def handle_match_start(self, texts):
        """活动赛「赛前准备」页：点「开始比赛」开赛（**只给快速比赛用**）。

        2026-11-21 用户截图：重新挑战后回到
        `赛前准备 / 完成条件 / 两场比赛净胜分总和≥… / 开始比赛`。
        这页没有「跳过比赛 / 前往比赛」，handle_prepare 认不出来，
        快速比赛会一直等。不要加进 TrainingTask 的注册表。
        """
        # 跳过确认窗内的赛前残影、以及干净胜利横幅（跳过与开始比赛位置重叠），都不点。
        if (pages.skip_transition_waiting(self, texts)
                or pages.win_banner_skip(self, texts) is not None):
            return False
        # 同屏有「跳过比赛」时先让 handle_prepare 跳过一次；只有它已试过
        # （_skip_tries > 0）才允许这里开赛。
        if (self.match_text(texts, labels.BUTTONS["skip_match"]) is not None
                and getattr(self, "_skip_tries", 0) == 0):
            return False
        start = self.exact_text(texts, labels.BUTTONS["start_match"])
        if start is None:
            return False
        self._match_intro_at = time.monotonic()
        self._skip_requested_at = 0.0
        self.click_box(start, after_sleep=0.8)
        self.log_info("活动赛：开始比赛")
        self._skip_tries = 0                # 下一场赛前准备重新尝试跳过
        return True

    def init_match_state(self):
        """比赛相关的共享状态：养成任务和「快速比赛」模块都要初始化（两个任务共用）。"""
        self._skip_tries = 0
        self._skip_requested_at = 0.0
        self._match_intro_at = 0.0
        # 倍速：week 变了就重来；stalls 是看门狗（点击没让状态变化几次就锁本周）
        self._speed_week = None
        self._speed_clicks = 0
        self._speed_stalls = 0
        self._speed_sig = None
        self._speed_locked = False

    def _card_choices(self, texts):
        """底排横向大卡：同一行 2~3 块短标题 + 每块自己下方一行效果文字。

        返回 [(标题框, [效果框...]), ...]；不只是「按摩」，温泉/强化训练等
        三选一大卡都是这个形态。
        """
        h = self.height
        w = self.width
        rows = {}
        for t in texts:
            s = t.name.strip()
            cy = (t.y + t.height / 2) / h
            if not (0.62 <= cy <= 0.88):
                continue
            if not (2 <= len(s) <= 8) or any(ch.isdigit() for ch in s):
                continue
            if self.is_label(s) or self.is_decor(s):
                continue
            key = round(cy, 1)
            rows.setdefault(key, []).append(t)
        best = []
        for key, group in rows.items():
            if not (2 <= len(group) <= 3):
                continue
            items = []
            for t in group:
                cx = (t.x + t.width / 2) / w
                effs = [o for o in texts
                        if o is not t
                        and abs((o.x + o.width / 2) / w - cx) < 0.12
                        and (o.y + o.height / 2) / h > key
                        and (o.y + o.height / 2) / h < key + 0.16
                        and any(k in o.name for k in ("属性", "精力", "概率", "%"))
                        and o.name.strip() != t.name.strip()]
                if effs:
                    items.append((t, effs))
            if len(items) >= 2 and len(items) > len(best):
                best = items
        return best

    def handle_prepare(self, texts):
        """赛前准备页：跳过比赛 / 前往比赛 / 胜利预测确认。

        规则（用户实测）：只有**打赢过**的比赛才能跳过；没打赢的必须进比赛，
        而且只能在比赛里点加速。所以这里做两级降级：
        先点「跳过比赛」，下一拍如果还在这一页，就改点「前往比赛」。
        「赛前准备 + 胜利 + 确认」是跳过比赛后的战力预测页，只点「确认」。
        """
        # 跳过确认窗内的赛前残影、干净胜利横幅都不在这里处理。
        if (pages.skip_transition_waiting(self, texts)
                or pages.win_banner_skip(self, texts) is not None):
            return False
        skip = self.match_text(texts, labels.BUTTONS["skip_match"])
        go = self.match_text(texts, "前往比赛")
        if skip is None and go is None:
            confirm = self.exact_text(texts, labels.BUTTONS["confirm"])
            if confirm is None or self.match_text(texts, "赛前准备") is None:
                return False
            self._skip_tries = 0
            self._skip_requested_at = 0.0
            self.click_box(confirm, after_sleep=0.6)
            self.log_info("赛前准备：确认（胜利预测页）")
            return True

        if self.ensure_speed(texts):
            return True

        mode = self.config.get("比赛日处理") or ""
        if mode.startswith("总是进比赛") and go is not None:
            self._match_intro_at = time.monotonic()
            self.click_box(go, after_sleep=0.6)
            self.log_info("进比赛（等外部战斗脚本接管）")
            return True

        if skip is not None and self._skip_tries == 0:
            self._skip_tries = 1
            self._skip_requested_at = time.monotonic()
            self.click_box(skip, after_sleep=0.5)
            self.log_info("尝试跳过比赛")
            return True

        if go is not None:
            self._skip_tries = 0
            self._skip_requested_at = 0.0
            # 从这一刻进入比赛开场：只有左下角 ▶▶，由 handle_in_match 点
            self._match_intro_at = time.monotonic()
            self.click_box(go, after_sleep=0.6)
            self.log_info("跳过不可用，进比赛（开场点 ▶▶ 加速）")
            return True

        return False

    def handle_training_score(self, texts):
        """一局结束的「训练评分」页：读**个人评分** → 记录 → 达标就收工。

        为什么必须加（2026-11-04 实跑，`logs/mcp/a0e2b1ea…/run.log` 20:53:21）：
        这版游戏一局结算页写的是

            训练评分  7728  SS  点击屏幕继续

        而旧代码只认「恭喜获得 / 训练奖励」标题（`SQUAD_AWARD_MARKS`），
        这一页读不到 → **评分一次都没记**（队列里永远停在上一次的 7096）→
        一局结束后没人收账 → 大厅又开新局，表现就是「明明 7700 分了还在跑」。

        用户的判定口径（`docs/RULES.md §12`）就是「这个球员的评分 ≥ 目标」。
        2026-11-20 用户口径：**这一页就是最终得分页** —— 停 1 秒读到最终值后
        写进 `_run_score`，局末由 `continue_after_round` 收账。
        """
        score, rating = self.read_training_score(texts)
        if score is None:
            return False
        if time.time() - getattr(self, "_score_click_at", 0.0) < 1.0:
            return True                          # 刚点过，等翻页
        if not getattr(self, "_round_score_seen", False):
            self._round_score_seen = True
            # 用户 2026-11-20 口径（B）：**这一页就是最终得分页**，判分取它。
            # 数字是滚动出来的（实测 5245→9016、6978→…），所以停 1 秒再读一次，
            # 拿最终值；读不到就沿用第一拍，不空等。
            self.sleep(1.0)
            self.next_frame()
            settled_texts = self._ocr_region()
            settled, settled_rating = self.read_training_score(settled_texts)
            if settled is not None:
                texts, score, rating = settled_texts, settled, settled_rating
            self._run_score = score
            self._run_rating = rating
            results.record(self, score, rating)
            target = getattr(self, "_run_target", None) or None
            self.log_info(f"本局评分：{score}（评级 {rating or '?'}）/ 目标 {target}"
                          "（训练评分页，停 1 秒后的最终值）", notify=True)
            # 2026-11-06 曾把判分点改到注册球员页（弹层 8026 vs 注册球员 8380）；
            # 2026-11-20 用户重新确认「这一页就是最终得分页」，且实测两页最终值一致
            # （训练评分 5245→9016 / 注册球员 9016），所以判分回到这里：
            # `note_run_score` 看到 `_run_score` 已有值就不再覆盖。
        self._score_click_at = time.time()
        # 推进这一页：点「点击屏幕继续」的文字框；认不出走统一兜底（存证→重读→停）
        target_box = self.match_text(texts, labels.TAP_TO_CONTINUE_HINTS)
        if target_box is not None:
            self.click_box(target_box, after_sleep=0.6)
            return True
        self.blind_fallback(texts, "training_score_no_advance",
                            finder=self._score_recovered)
        return True

    def _score_recovered(self, texts):
        """重读后：评分页已经翻走，或又找到了推进控件，都算恢复。"""
        if self.read_training_score(texts)[0] is None:
            return True
        return self._advance_result(texts)

    def handle_pt_points(self, texts):
        """PT 活动积分结算页：点背景层底部两颗按钮的**中间缝隙**推进。

        这一页是**模态弹窗盖在背景上**（背景被虚化）。推进方式不是页面里的
        任何文字，而是点背景层最下方那颗蓝按钮与黄按钮**中间的空隙**
        （用户 2026-12-30 指出并确认）。

        实测几何（1600x900，存证帧
        `screenshots/2026-12-30_01-48-57-921_winter_page_…_original.png`）：
            左（蓝）按钮 x 418..776，y 766..834，中轴 y=800
            右（黄）按钮 x 823..1169，y 771..825，中轴 y=798
            缝隙 x 776..823（47px）→ **点击 (800, 799)** = (0.4997w, 0.8878h)
        x 几乎正中（0.4997），分辨率变化时按比例取即可。

        旧版为什么卡住：没人认领这一页 → 落到「点最大的非按钮文字」兜底
        （`flow._unknown_anchor`）→ 每拍点**积分数字**（838,563）。那个数字
        是纯展示文本，点了没反应（用户 2026-12-30 确认），只是让数字自己
        滚到最终值；页面不推进，13 拍后被冬季未知拦截挂起
        （2026-12-29 22:49、12-30 01:48 两局都卡）。

        「下一步」出现后直接点掉（这一页的「下一步」在右下角，和别的结算页一样）。
        """
        if not pages.is_page(self, texts, "pt_points"):
            return False
        # 1) 「下一步」已经出现 → 点掉，结束这一页
        nxt = self.exact_text(texts, labels.BUTTONS["next"])
        if nxt is not None:
            cx = (nxt.x + nxt.width / 2) / self.width
            if cx > 0.60:                       # 右下角那颗才是真的
                self.click_box(nxt, after_sleep=0.6)
                self.log_info("活动积分页：点「下一步」")
                return True
        # 2) 还没推进 → 点背景层两颗按钮中间的缝隙
        self.click(int(self.width * self.PT_GAP_X), int(self.height * self.PT_GAP_Y),
                   after_sleep=0.45)
        self.log_info("活动积分页：点背景层按钮缝隙（推进）")
        return True

    def handle_register_player(self, texts):
        """一局打完的**注册球员**收尾流程（用户 2026-10-27 提供 6 屏截图）。

        2026-12-29 用户口径：局末**不再编队**，只回大厅。所以流程缩成两步：

        1. 恭喜获得 / 注册球员页：点「下一步」（左下还有「记录笔记」，不要点）
        2. 「训练结束」弹窗：点「前往主界面」（另一个「编队」会进阵容编辑页，不点）

        旧版是六步（还有编队 → 自动编队 → 保存调整 → 关闭 → « 回大厅），
        2026-12-29 起删掉：走「编队」会进阵容编辑页改阵容，主人不需要。
        少了那几步之后 `_register_stage` 只剩 next → back，
        一局终点判据（`flow.py`：`_register_stage == "back"` 且认到大厅）照样成立。
        """
        stage = getattr(self, "_register_stage", None)
        # 活动积分结算页（PT 活动：分数进池换奖品）是正常展示，不是「卡住」：
        # 这页停留十几拍，旧判据会误报 register_stuck（2026-11-12 17:28 实跑 21 拍）。
        # 只清计数、不认领页面 —— 这页归 `handle_pt_points`（排在前面）。
        # 2026-12-30 修正：判据收紧成「页面锚点」（同时要有「获得活动积分」
        # 和「游戏进度」），否则正文里提到「获得活动积分」的别的页面也会被误清。
        if pages.is_page(self, texts, "pt_points"):
            self._reg_tick_stage, self._reg_ticks = None, 0
            return False
        # 拍数上限：连续 20 拍停在同一 stage 上（页面没推进）就存证 + 放弃，
        # 绝不允许无限重试（2026-10-28 18:17 空烧 890 拍）。
        # 2026-10-29 修正：stage 为 None = **还没进注册流程**（普通训练/剧情页），
        # 这时也累加会让 21 拍就报一次 ERROR + 存一张废图（一轮 25 张）。
        if stage is None:
            self._reg_tick_stage, self._reg_ticks = None, 0
        else:
            ticks = getattr(self, "_reg_ticks", 0) + 1
            if getattr(self, "_reg_tick_stage", None) == stage:
                self._reg_ticks = ticks
            else:
                self._reg_tick_stage, self._reg_ticks, ticks = stage, 1, 1
            if ticks > 20:
                self.dump_debug_once(texts, "register_stuck")
                self.log_error(f"注册球员流程连续 {ticks} 拍没推进（stage={stage}）"
                               "→ 存证到本局 debug/ 后放弃")
                self._reg_ticks = 0
                return False

        # 2) 训练结束弹窗：**必须排在第 1 步前面**。
        # 这个弹窗正文是「成为注册球员后，可以编队加入队伍。」，里面有「注册球员」，
        # 而它背后还露着上一页的「下一步」按钮 —— 旧顺序会让第 1 步抢到，
        # 去点被弹窗盖住的「下一步」（2026-10-28 18:17 空烧 890 拍）。
        #
        # 2026-12-29 用户口径：点「前往主界面」直接回大厅，**不再点「编队」**
        # （走「编队」会进阵容编辑页，见 docs/shots/2026-10-27-register-2-team.png：
        #  弹窗左「前往主界面」= 蓝色，右侧黄色那颗是「编队」）。
        if self.exact_text(texts, ("训练结束",)) is not None:
            target = self.exact_text(texts, ("前往主界面",))
            if target is not None:
                self.click_box(target, after_sleep=0.8)
                self._register_stage = "back"
                self._reg_step1_tries = 0
                self.log_info("注册球员 2/2：前往主界面")
                return True
            # OCR 认不出「前往主界面」时：这页固定左「前往主界面」右「编队」，
            # 拿右边那颗黄色按钮关于弹窗中线镜像过去。
            right = self.exact_text(texts, ("编队",))
            body = next((t for t in texts if "成为注册球员" in t.name), None)
            if right is not None and body is not None:
                mid = body.x + body.width / 2
                x = int(2 * mid - (right.x + right.width / 2))
                y = int(right.y + right.height / 2)
                self.click(x, y, after_sleep=0.8)
                self._register_stage = "back"
                self._reg_step1_tries = 0
                self.log_info(f"注册球员 2/2：前往主界面（镜像右侧按钮 @{x},{y}）")
                return True
            btns = self._yellow_buttons()
            if len(btns) >= 2:
                bx, by, bw, bh = min(btns, key=lambda b: b[0])
                self.click(int(bx + bw / 2), int(by + bh / 2), after_sleep=0.8)
                self._register_stage = "back"
                self._reg_step1_tries = 0
                self.log_info("注册球员 2/2：前往主界面（左侧黄色按钮兜底）")
                return True

        # 1) 注册球员页（标题「注册球员」+ 黄色「下一步」）
        # **必须整词**：弹窗正文「成为注册球员后…」里的「注册球员」不算，
        # 否则会点在弹窗背后的「下一步」（2026-10-28 18:17 空烧 890 拍）。
        if self.exact_text(texts, ("注册球员", "球员登录", "签约", "入部申请")) is not None:
            # 刷到目标分的达标判据就写在这一页之前（用户 2026-11-04）：
            # 「恭喜获得 / 训练奖励」页上按位置列了五个球员的四位数评分，
            # 这里读一次记进 `_run_score`，一局真正结束时由 `flow.finish_run` 判定。
            # 放在点「下一步」之前：点了就翻页，评分再也读不到了。
            self.note_run_score(texts)
            target = self.exact_text(texts, labels.BUTTONS["next"])
            if target is None:
                # OCR 偶尔把「下一步」读成「下一」（丢字），按前缀兜底
                target = next((t for t in texts
                               if t.name.strip().startswith("下一")
                               and len(t.name.strip()) <= 4), None)
            if target is None:
                # 2026-12-07 PP-OCRv6：这一页的黄色 CTA 带闪光特效，整块可能一个框都不出
                # （v5 也常只读到「下一」）。按钮固定在同一行的「记录笔记」右侧，
                # 用它的框当锚点算出位置，再交给下面的重试/存证逻辑统一处理。
                # 偏移量量自 docs/shots/2026-10-27-register-1.png：记录笔记右边缘到
                # 「下一步」中心 274px，占屏宽 0.21。锚点也没有就不猜，交给下一拍。
                note = self.exact_text(texts, ("记录笔记",))
                if note is not None:
                    center_x = note.x + note.width + self.width * 0.21
                    target = Box(int(center_x - note.width / 2), note.y,
                                 note.width, note.height, name="下一步")
            # 右下角那颗「下一步」是上一页（比赛结算）的残留：注册球员页的在 0.66w。
            # 2026-11-10 / 11-12 三局实测第一次都点 (1333,780) 不动，第二次重新 OCR
            # 读到 (1019,759) 才推进（s858/s840 存证）。先排除，让结算页的 handler 去点。
            if target is not None:
                cx = (target.x + target.width / 2) / self.width
                if cx > 0.80:
                    self.log_debug(f"注册球员：右下角「下一步」({int(cx * 100)}%w) "
                                   "是上一页残留，本拍不点")
                    target = None
            if target is not None:
                tries = getattr(self, "_reg_step1_tries", 0) + 1
                now = time.monotonic()
                if now - getattr(self, "_register_click_at", 0.0) < 2.0:
                    return True
                # 点不动就换位置再试：某些分辨率下「下一步」的点击热区比 OCR 文字框高/低
                # （2026-10-28 1549x871 实跑连点 60 秒都没推进）
                offs = (0.0, -0.015, 0.015, -0.03, 0.03)
                dy = offs[min(tries - 1, len(offs) - 1)] * self.height
                self._register_click_at = now
                self._reg_step1_tries = tries
                if tries > 6:
                    self.dump_debug_once(texts, "register_step1_stuck")
                    self.log_error("注册球员第 1 步点了 6 次都没推进 → 存证到本局 debug/ 后放弃")
                    self._reg_step1_tries = 0
                    return False
                if tries == 2:
                    # 第一次没推进就存一帧，方便事后核对按钮真实位置
                    self.dump_debug_once(texts, "register_step1_fail")
                if stage is None:
                    self.sleep(0.45)
                x = int(target.x + target.width / 2)
                y = int(target.y + target.height / 2 + dy)
                self.click(x, y, after_sleep=1.0)
                self._register_stage = "next"
                self.log_info(f"注册球员 1/2：下一步 @({x},{y})"
                              f"{'' if tries == 1 else f' 第{tries}次'}")
                return True

        if stage is None:
            return False

        # 2026-12-29 起局末不再编队：第 2 步点「前往主界面」直接回大厅，
        # 下面那几步（编队详情 → 自动编队 → 保存调整 → 关闭 → « 回大厅）全部删掉。
        # 「前往主界面」点完游戏会自己回大厅，`flow.py` 认到大厅就判一局结束。

        return False

    def handle_tap_to_continue(self, texts):
        """「点击屏幕继续」类过场：MVP 结算、胜负动画 —— 点提示文字推进。

        2026-10-28 用户实测：比赛打赢后的 MVP 页只有一行「点击屏幕继续」，
        没有任何按钮，训练流程和快速比赛的 handler 都不认领，于是卡在那儿。

        排在专属 handler 之后（顺序见 handlers/__init__.py）：
        带「下一步 / 确定 / 跳过 / 放弃 / 继续」按钮的页面不抢，交给对应 handler。
        """
        if self.exact_text(texts, ("下一步", "确定", "跳过", "继续", "放弃")) is not None:
            return False
        return self.tap_hint_advance(texts)

    def handle_result(self, texts):
        """比赛/训练结算页：确认、继续、领取、下一步。

        一局的终点（用户 2026-10-26）：最终结算点「下一步」会进入**注册球员编队**，
        任务到这里就算跑完，不要再往下点。

        2026-10-26 补充：地点活动（划船/野餐）成功页也是「成功！+ 属性 + 下一步」，
        顶栏还在、没有评价大字，handle_match_result 的 RESULT_TITLE_RE 认不出来，
        这里必须兜住「下一步」，否则会在结果页点中央空转到卡死。
        """
        # 必须是整词按钮：match_text 的子串匹配会把台词里的「继续」当成按钮
        # （2026-10-26 实测：点了「…请继续保持这份斗志…」这句台词）。
        target = self.exact_text(texts, ("确认", "继续", "领取", "下一步"))
        if not target:
            return False
        # 结算页的「确认」可能连点两次
        self.click_box(target, after_sleep=0.45)
        self.log_info(f"结算页「{target.name}」")
        return True

    def handle_skill_select(self, texts):
        """技能三选一：**按品质算分**（评分公式见 docs/score-model/README.md）。

        评分里技能价值：彩色 75 / 金色 50 / 白色 25（蓝、绿图标都算白）。
        排序是**显式档位**，不是加权和（2026-11-03）：
        品质 → 左上角道具图标 → 技能标签是否与配置优先项匹配。
        旧版 `gem*100 + quality*10 + has_pref` 里道具权重是品质的 3 倍多，
        判据一旦误判（左上角金橙像素占比 > 0.03 就算），白卡能压过彩卡 ——
        和扭蛋「恢复量 38 分压掉有队友的卡」是同一类错误：不同量纲不能加总分。
        """
        if self.match_text(texts, "请选择1个技能") is None:
            return False
        # 2026-10-31 用户核对「监控页 7240 vs 注册球员页 7376」：本局白技能记成 6 个
        # （注册球员页真值 2 个），金 4 个是对的。存证帧
        # logs/events/1031-162657 / _162658_handle_skill_select.jpg 对比可见：
        # 点完卡后游戏把选中的那张飞出、剩下两张左移变暗，但「请选择1个技能」还在 →
        # handler 又跑一拍，空槽位读成「道具0(0.000)」、变暗的卡全判白，
        # 于是白送一个「技能+1（白）」。一局 5 次三选一 = 多 5 个白（+125 分）。
        # 判据：名字行三张都在才算真·三选一；退场帧直接放行，不选也不计数。
        slots = self.skill_card_slots(texts)
        if len(slots) < 3:
            self.log_info(f"技能卡位只剩 {sorted(i + 1 for i in slots)} 有名字"
                          "（选中后的退场帧），本拍不选也不计数")
            return True
        if os.environ.get("OK_DUMP_CHOICES"):
            self.dump_debug_once(texts, "choice_skill")

        pref = list(self.config.get("技能标签优先"))
        frame = self.frame
        icons = self.find_teammate_icons(0.0, 1.0) if frame is not None else []

        def cx_of(i):
            return Defs.SKILL_CARDS[i][0]

        def cy_of(i):
            return Defs.SKILL_CARDS[i][1]

        best_idx, best_key, best_quality = 0, (-1, -1, -1), 1
        names = self.skill_card_names(texts)     # 只用于日志/对账，不参与排序
        detail = []
        for i in range(3):
            card_texts = self._card_texts(texts, i)
            has_pref = 1 if self.match_text(card_texts, tuple(pref)) is not None else 0
            quality = self._card_quality(frame, i)      # 3 彩 / 2 金 / 1 白
            # 2026-10-30 用户口径：左上角带装备/道具图标的优先。
            # 但它只是「左上角金橙像素占比 > 0.03」的猜测，2026-10-29 就误判过一次
            # （压过两张真金边卡），所以**只能排在品质后面**，不进分数。
            gem = 1 if self.skill_card_item_gem(cx_of(i), cy_of(i)) else 0
            key = (quality, gem, has_pref)
            detail.append(f"{i + 1}:{labels.QUALITY_LABEL[quality]}"
                          f"「{names.get(i, '?')}」/标签{has_pref}"
                          f"/道具{gem}({getattr(self, '_gem_ratio', 0):.3f})")
            if key > best_key:
                best_idx, best_key, best_quality = i, key, quality
        self.log_info("技能评分 " + " ".join(detail)
                      + f" → 选第 {best_idx + 1} 张「{names.get(best_idx, '?')}」")
        self.dump_skill_frame(texts)

        cx, cy = Defs.SKILL_CARDS[best_idx]
        self.click(int(self.width_of_screen(cx)), int(self.height_of_screen(cy)), after_sleep=0.4)
        confirm = self.find_text(labels.BUTTONS["confirm"])
        if confirm is not None:
            self.click_box(confirm, after_sleep=0.5)
            self.log_info("技能：确定")

        # 本局新拿到的技能：按品质记进 info，监控页「分数预测」会实时累加。
        # info 在每次 enable 时清空（= 本局统计），配置里的「技能-彩色/金色/白色」
        # 是开局已有数量，两者相加就是当前总数。
        key = {3: "color", 2: "gold", 1: "white"}.get(best_quality, "white")
        gained = self.info.get("skill_gained")
        if not isinstance(gained, dict):
            gained = {"color": 0, "gold": 0, "white": 0}
        gained[key] = int(gained.get(key, 0)) + 1
        self.info["skill_gained"] = gained
        self.info["skill_last"] = labels.QUALITY_LABEL.get(best_quality, "白")
        self.log_info(
            f"技能+1（{self.info['skill_last']}"
            f"「{names.get(best_idx, '?')}」）本局累计："
            f"彩{gained['color']} 金{gained['gold']} 白{gained['white']}")
        return True

    def skill_card_item_gem(self, cx, cy):
        """卡片**左上角**是不是「装备/道具」图标（橙色卡包）。

        2026-10-30 用户口径：三选一优先拿左上角带装备图标的那张。
        实测帧 logs/events/1030-151056_handle_skill_select.jpg（1549x871）：
        - 第 1/2 张左上角是**书/纸**图标（浅黄白、低饱和）→ 金橙像素占比 0.0000；
        - 第 3 张左上角是**橙色卡包 + 绿色小人徽章** → 金橙像素占比 0.1608。
        另两帧（150859 / 151057）也是 0.0000 / 0.0000 / 0.1060。

        旧版判据找的是紫/粉宝石（hue 125~165 / <=8 / >=170），而这套装备图标
        是橙色 —— 占比只有 0.0065，永远判 0，于是每次都退回按品质选第一张。
        现在改成「金橙色占比 > 0.05」，紫/粉宝石作为旧版图标兼容保留。
        """
        frame = self.frame
        if frame is None:
            self._gem_ratio = 0.0
            return False
        h, w = frame.shape[:2]
        x1 = int(w * (cx - 0.14))
        x2 = int(w * (cx - 0.06))
        y1 = int(h * (cy - 0.34))
        y2 = int(h * (cy - 0.24))
        roi = frame[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
        if roi.size == 0:
            self._gem_ratio = 0.0
            return False
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        hue, sat, val = cv2.split(hsv)
        gold = (sat > 120) & (val > 140) & (hue >= 10) & (hue <= 40)
        gem = (sat > 110) & (val > 110) & (((hue >= 125) & (hue <= 165))
                                           | (hue <= 8) | (hue >= 170))
        gold_ratio, gem_ratio = float(gold.mean()), float(gem.mean())
        self._gem_ratio = max(gold_ratio, gem_ratio)
        # 2026-10-30 实测装备图标的金橙占比：0.074 / 0.106 / 0.131 / 0.161 / 0.532，
        # 书/纸图标三帧都是 0.0000。阈值从 0.05 降到 0.03，留 2.5 倍余量，
        # 免得带彩色翅膀徽章那种金色面积小的图标（0.074）哪天掉到线下漏判。
        return gold_ratio > 0.03 or gem_ratio > 0.02


    def dump_skill_frame(self, texts):
        """三选一限流存帧（每局最多 6 张），用于校准「有队友/有道具」判据。"""
        if getattr(self, "_skill_dumps", 0) >= 6:
            return
        frame = self.frame
        if frame is None or not frame.any():
            return
        idx = getattr(self, "_skill_dumps", 0)
        if self.evidence.dump_frame("skill", texts, frame, idx=idx):
            self._skill_dumps = idx + 1

    def has_long_dialog(self, texts):
        """台词条区域里有没有一整行长句（有就说明这是剧情页，不是选项页）。

        用于 `handle_event_choice`：没有「跳过」时，靠「没有长台词」来区分
        「事件选项」和「剧情对话」（2026-10-26 把台词当选项点过）。
        """
        x1, y1, x2, y2 = Defs.region("dialog_text")
        for t in texts:
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (x1 <= cx <= x2 and y1 <= cy <= y2):
                continue
            s = t.name.strip()
            if len(s) < 12:
                continue
            if any("\u4e00" <= ch <= "\u9fff" for ch in s):
                return True
        return False

    def stamina_room(self, texts):
        """当前精力离上限还剩多少；顶栏读不到返回 None。

        「这次真能用上多少精力」必须按余量封顶：满精力时回 30 点一分钱不值
        （2026-11-03，和扭蛋 `recover_bonus` 同一口径）。
        """
        bar = self.top_bar(texts) or {}
        cur, mx = bar.get("stamina"), bar.get("stamina_max")
        if cur is None or not mx:
            return None
        return max(mx - cur, 0)

    def usable_stamina(self, effs, room):
        """这组效果**这次真能用上**多少精力（`room` = 离上限还剩多少）。

        属性分永远在前一档，所以读不到精力余量时不猜、直接用原样点数 ——
        宁可把回精力当同级参考，也不能因为读不到顶栏就让属性卡判输。
        """
        gain = self.stamina_gain(effs)
        if not gain:
            return 0
        return gain if room is None else min(gain, room)

    # 2026-12-31 用户口径：器材事件（旧：精力恢复/资金援助）与冬季提灯事件
    # （恢复精力/获得零用钱）统一按精力缺口选：缺口 ≥ 60 选精力，否则选零用钱；
    # 属性选项暂不选；精力读不到时兜底选零用钱。
    STAMINA_PICK_WORDS = ("恢复精力", "精力恢复", "回复精力")
    MONEY_PICK_WORDS = ("获得零用钱", "资金援助", "零用钱")

    def _pick_stamina_or_money(self, names, texts):
        """在选项名里按精力缺口挑「精力」或「零用钱」；无这两类返回 (None, "")。"""
        stamina_idx = next((i for i, n in enumerate(names)
                            if any(w in n for w in self.STAMINA_PICK_WORDS)), None)
        money_idx = next((i for i, n in enumerate(names)
                          if any(w in n for w in self.MONEY_PICK_WORDS)), None)
        if stamina_idx is None and money_idx is None:
            return None, ""
        bar = self.top_bar(texts) or {}
        cur, mx = bar.get("stamina"), bar.get("stamina_max")
        gap = int(mx) - int(cur) if (cur is not None and mx is not None and mx > 0) else None
        if gap is not None and gap >= STAMINA_RECOVER_GAP_MIN:
            if stamina_idx is not None:
                return stamina_idx, f"精力缺口 {gap} ≥ {STAMINA_RECOVER_GAP_MIN} → 精力"
            return money_idx, (f"精力缺口 {gap} ≥ {STAMINA_RECOVER_GAP_MIN}，"
                               f"无精力选项 → 零用钱")
        if money_idx is not None:
            if gap is None:
                return money_idx, "精力缺口读不到 → 零用钱"
            return money_idx, f"精力缺口 {gap} < {STAMINA_RECOVER_GAP_MIN} → 零用钱"
        return stamina_idx, (f"精力缺口 {gap if gap is not None else '?'} < "
                             f"{STAMINA_RECOVER_GAP_MIN}，无零用钱选项 → 精力")

    @staticmethod
    def _pick_choice(infos, kind):
        """按用户规则挑选项，返回 (选中项, 理由)。

        用户口径（2026-10-26，2026-10-27 确认多选同样适用）：
        1. **纯回精力**的选项不参与竞争（只补 10 点精力，不如一点属性）；
           全部都是回精力时才退回按数值取最大；
        2. 其余按六维属性的「收益×概率」期望取最高；
        3. 属性打平时才比**能用上的精力**（`sta`，调用方已按余量封顶），
           最后取靠右（二选一时）。
        竖向排列是剧情三选一，仍然固定选第一个。

        2026-11-03：精力**不再折成属性分**（旧口径 ×0.2 混进 ev）。
        「属性+3，精力+30」= ev 3 + 精力 30，不会再变成 9 分去压「属性+8」；
        满精力时 `sta` 会被调用方封成 0，也不会为了回不上的精力加分。
        """
        if kind == "v":
            return min(infos, key=lambda i: i["y"]), "竖向排列 → 第一个"

        def key(i):
            return (i["ev"] if i["ev"] is not None else -1,
                    i.get("sta") or 0, i["x"])

        pool = [i for i in infos if not i["flat"]]
        if not pool:
            # 全都是回精力：没有别的选择，取数值最高的那个（不能因此不选）
            pick = max(infos, key=key)
            return pick, "全是回精力 → 取数值最高的"
        pick = max(pool, key=key)
        why = ("二选一 → 排除纯回精力，取期望最高" if len(infos) == 2
               else "横向多选 → 排除纯回精力，取期望最高")
        if pick["ev"] is None:
            # 2026-10-30 实机：`以逸待劳(2·回精力)、紧张准备(?)` —— 收益读不出来的
            # 那个也**必须**选它：用户口径是「永远不选回精力的」，
            # 之前「未知→选第一个」正好又选回了回精力那张。
            why = "另一个是纯回精力 → 选收益未知的那个"
        return pick, why

    def _colored_dialog_option(self, texts):
        """角色事件二选一：一彩一白两条对白，返回**彩色那条**的框（没有则 None）。

        2026-11-17 用户口径：带角色头像 + 彩色底的那条是默认选项。
        两条都是台词，文字上分不出来，只能看底色：彩色条饱和度明显、白条接近中性。
        """
        frame = self.frame
        if frame is None or not getattr(frame, "any", lambda: True)():
            return None
        h, w = frame.shape[:2]
        cands = []
        for t in texts or []:
            name = t.name.strip()
            if len(name) < 4 or "跳过" in name:
                continue
            cy = (t.y + t.height / 2) / h
            if not (0.25 <= cy <= 0.68 and 0.18 <= t.width / w <= 0.85):
                continue
            x1 = max(0, t.x - int(t.height * 0.9))
            x2 = min(w, t.x + t.width)
            y1 = max(0, t.y - 4)
            y2 = min(h, t.y + t.height + 4)
            roi = frame[y1:y2, x1:x2]
            if roi.size == 0:
                continue
            b, g, r = [float(roi[:, :, i].mean()) for i in range(3)]
            bright = (b + g + r) / 3
            sat = max(b, g, r) - min(b, g, r)
            cands.append((t, bright, sat))
        colored = [c for c in cands if c[1] >= 170 and c[2] >= 20]
        white = [c for c in cands if c[1] >= 190 and c[2] <= 10]
        if not colored or not white:
            return None
        return min(colored, key=lambda c: c[0].y)[0]

    def _yellow_choice_group(self):
        """底部黄框里「成行 / 成列、尺寸相近」的那一组（事件选项）。

        返回 `(组, "h"/"v")`；组内元素是 `(x, y, w, h)`。没有成形的组返回 `([], None)`。

        2026-11-15 用户口径：**这类事件只看下面两个选择框** —— 形态就是页面身份。
        入口靠它跳过正文类页面签名（正文里「训练计划」四个字曾让整页没人认领）。
        实测回归集：底部成行两个黄框只出现在事件二选一页；扭蛋页那两个在 y≈0.67。
        """
        buttons = self._yellow_buttons()
        if len(buttons) < 2:
            return [], None

        def center(b):
            return b[0] + b[2] / 2, b[1] + b[3] / 2

        def similar(a, b):
            return (max(a[2], b[2]) / max(min(a[2], b[2]), 1) < 2.6
                    and max(a[3], b[3]) / max(min(a[3], b[3]), 1) < 2.2)

        best_group, best_kind = [], None
        by_y = sorted(buttons, key=lambda b: b[1])
        for i, b in enumerate(by_y):
            group = [b]
            for c in by_y[i + 1:]:
                if abs(center(b)[1] - center(c)[1]) < self.height * 0.05 and similar(b, c):
                    group.append(c)
            if len(group) > len(best_group):
                best_group, best_kind = group, "h"
        by_x = sorted(buttons, key=lambda b: b[0])
        for i, b in enumerate(by_x):
            group = [b]
            for c in by_x[i + 1:]:
                if abs(center(b)[0] - center(c)[0]) < self.width * 0.12 and similar(b, c):
                    group.append(c)
            if len(group) > len(best_group):
                best_group, best_kind = group, "v"
        if len(best_group) < 2:
            return [], None
        # 2026-10-29 实机：上下两个选项被当成横向，机器人选了下面那个。
        # 用几何形状兜底：一组按钮的纵向跨度 > 横向跨度，就是竖排 → 选最上面。
        centers = [center(b) for b in best_group]
        dx = max(c[0] for c in centers) - min(c[0] for c in centers)
        dy = max(c[1] for c in centers) - min(c[1] for c in centers)
        if dy > dx:
            best_kind = "v"
        return best_group, best_kind

    def handle_event_choice(self, texts):
        """突发事件二/三选一：必须点其中一个选项（右上「跳过」是灰的）。

        用户规则（2026-10-26）：
        1. **左右二选一不要选纯回精力的那个**（只回 10 精力，另一个期望值更高）；
           有「X%概率 +N」就按 收益×概率 算期望；
        2. **竖向三选一默认选第一个**（最上面那个）。

        判据用**黄色按钮边框**而不是底部短文字：训练动画页底部也有
        「投射/体能/防守」等 2 字属性名，旧判据会把它们当选项乱点。
        """
        # 这些是地点页的短标签。2026-11-13 实跑：二选一事件的台词
        # 「篮球社集体在公园打街球时…」含「在公园」被判成地点页 → 事件页没人认领，
        # handle_weekend 去点「划船」，点不动 → 接管 3 次后停任务
        # （logs/mcp/6250c6a6…/1113-131116_第2局_百目鬼剑/debug/1113-132147_noresp3s）。
        # 地名标签都很短，长台词不算。
        # 跳过转场残影里的「胜利S / SS / VS」、干净胜利横幅都不是事件选项。
        if (pages.skip_transition_waiting(self, texts)
                or pages.win_banner_skip(self, texts) is not None):
            return False
        place_words = ("在公园", "在餐厅", "在渔港食堂", "野餐", "散步", "划船",
                       "雪见便当", "雾湖泛舟", "后山鹿道",
                       "当服务员", "桌游", "食堂帮厨", "渔获搬运", "扭蛋",
                       "林中小屋", "湖边步道", "渔港食堂", "商业街")
        if any(len(t.name.strip()) <= 8 and any(w in t.name for w in place_words)
               for t in texts):
            return False
        # 周末地图：地点名是导航，不是选项（2026-10-26 把「游戏厅/公园」当选项点了）。
        if len([t for t in texts if t.name.strip() in labels.WEEKEND_PLACES]) >= 2:
            return False
        # ---- 阶段 2：互斥声明收口到 `page_signatures` ----
        # 原来这里有 20 个排除词（失败率 / 决定 / 上新时间 / 能力详情 /
        # 继续匹配 / 暂时退出 / 关卡加成 / 奖励预览 / 对手实力 / 前往挑战 /
        # 本周总结 / 球队评分 / 球员 / 位置 / 评分 / 下一步 / main_action…），
        # 全是在说「我不是这些页面」。现在改成一次签名查询：
        # 「这一帧命中了别的页面签名吗」。
        # 签名表在 `src/tasks/training/page_signatures.py`，各页面只声明一次。
        # 底部成行的那两个黄框 = 这页的**形态身份**（用户 2026-11-15 口径：
        # 这种事件只看下面两个选择框）。有它就不许正文词把整页排掉 ——
        # 「独一无二的训练计划」曾让同一段剧情两次没人认领、卡死。
        # 0.78 是实测分界：事件按钮在 0.87；扭蛋页那两个黄卡在 0.67。
        group_yellow, _ = self._yellow_choice_group()
        bottom_pair = (len(group_yellow) >= 2
                       and min((b[1] + b[3] / 2) / self.height for b in group_yellow) >= 0.78)
        if not bottom_pair and page_signatures.page_is_other(self, texts, "event_choice"):
            return False
        # 训练科目页也有黄色卡片（器材卡）和底部属性面板，但它们不是选项。
        # 科目页必有「失败率」，并且「决定」是**独立的按钮框**（实训 2026-10-26）。
        # 2026-10-27 事故（第3周「球星卡训练事件·广播站支持」）：正文里有
        # 「成功后，决定通过广播站平台支持球队。」——旧判据用包含匹配找「决定」，
        # 把事件页当成科目页直接 return False，结果 3 次点屏幕中央没反应、卡死停止。
        # 「决定」必须是**独立按钮框**（正文里的不算），所以单独判。
        if self.exact_text(texts, labels.BUTTONS["decide"]) is not None:
            return False
        # 右下角主按钮（VS / 比赛 / 训练）是训练日主界面、比赛开场页的特征。
        if self.match_text(self.texts_in_region(texts, "main_action"),
                           ("VS", "比赛", "训练")) is not None:
            return False
        # 2026-10-27 事故（第2周周日划船结算页）：中间「工资／获得／获得」
        # 三行奖励条目被 choice_candidates 当成竖排三选一，连点 9 次都不动，
        # 任务被判卡死停止。结算页底部一定有「下一步」，事件选项页没有。
        # 「下一步」是**推进按钮**，很多页面都有（结算/商店/公告…），
        # 放签名表会把事件页也排除掉，所以单独判。
        if self.match_text(texts, "下一步") is not None:
            return False
        # ---- 角色事件二选一：一彩一白两条对白（2026-11-17 用户口径）----
        # 实拍 `1117-104001_nochange3/frame.jpg`：粉条带角色头像「可以是可以……」+
        # 白条「拜托别这么幼稚了好吗？」+ 右上「跳过」（点了不响应）。
        # 用户口径：**默认点带头像+颜色的那条**。两条都是台词，只能靠底色分。
        colored = self._colored_dialog_option(texts)
        if colored is not None:
            self.log_info(f"角色事件选项（头像+颜色）：{colored.name.strip()} → 默认选它")
            self.click_box(colored, after_sleep=0.45)
            return True
        # ---- 竖向 2/3 选 1（白底彩边，跳过是灰的）----
        # **不要求白底**：事件页背景有时偏暖/偏暗，_has_white_band 会漏判；
        # 漏判后 dialog_continue 会去点灰的「跳过」，表现是一直点跳过、
        # 不选第一个（用户 2026-10-26 反馈）。形态判据见 choice_candidates。
        has_skip = (self.match_text(texts, "训练计划") is None
                    and self.match_text(
                        self.texts_in_region(texts, "top_right"), "跳过") is not None)

        # ---- 固定位置的两个黄色卡片：先走卡片实例化（技能 > 精力 > 属性）----
        # 必须排在 _card_choices 之前：旧横向大卡分支会命中也带
        # 「标题 + 下方效果行」的两张黄卡，把「精力+10」按纯回精力排除
        # （2026-12-30 15:59「姑且看一下(推荐属性+10) / 还是下次再说吧(精力+10)」
        # 缺口 18 仍选了前者）。
        yellow = self._handle_yellow_cards(texts)
        if yellow is not None:
            return yellow

        # ---- 底排横向 3 选 1 大卡片（按摩/温泉/强化训练这类）----
        # 2026-10-28 实跑卡死：按摩事件「放弃按摩 属性+10 / 安心按摩 70%概率属性+30 /
        # 神秘按摩 30%概率属性+60」，三个选项是白底大卡（不是黄色按钮），
        # 既不成居中一列、也不被 _yellow_buttons 认出 → 没人认领 → 卡死停任务。
        cards = self._card_choices(texts)
        if len(cards) >= 2:
            room = self.stamina_room(texts)
            infos = []
            for box, effs in cards:
                # 统一口径：属性=ev（不含精力）、纯回精力=flat（不选）、
                # 精力只做属性打平后的次级比较（2026-11-03）
                ev, flat = self.effect_value(effs)
                infos.append({"x": box.x, "y": box.y, "box": (box.x, box.y, box.width, box.height),
                              "name": box.name.strip(), "name_box": box,
                              "ev": ev, "flat": flat,
                              "sta": self.usable_stamina(effs, room)})
            pick, why = self._pick_choice(infos, "h")
            detail = "、".join(
                f"{i['name']}({('%.0f' % i['ev']) if i['ev'] is not None else '?'}"
                f"{'·精力+' + str(i['sta']) if i.get('sta') else ''}"
                f"{'·回精力' if i['flat'] else ''})" for i in infos)
            self.log_info(f"事件选项（横向卡片）：{detail} → 选「{pick['name']}」（{why}）")
            self.click_box(pick["name_box"], after_sleep=0.45)
            return True

        # 竖向 2/3 选 1 的「水平圆角长条」：认形只看图像（choice_bars），
        # 文字只用来挑哪条（精力缺口 ≥60 选精力，否则/读不到选零用钱；属性暂不选）。
        # 2026-12-19 礼物三选一「数位板和手绘笔 / 8090显卡 / 冬季大促」就是这里
        # 以前被数字过滤+间距阈值漏掉、连点灰「跳过」停任务的。
        bars = self.choice_bar_options(texts)
        if len(bars) >= 2:
            idx, why = self._pick_stamina_or_money([o["name"] for o in bars], texts)
            if idx is not None:
                pick = bars[idx]
            else:
                non_stamina = [o for o in bars
                               if not any(w in o["name"] for w in self.STAMINA_PICK_WORDS)]
                pick = (non_stamina or bars)[0]       # choice_bars 已按 y 从上到下
                why = ""
            self.log_info("事件选项（长条）：" + "、".join(o["name"] for o in bars)
                          + f" → 选「{pick['name']}」" + (f"（{why}）" if why else ""))
            self.click_box(pick["name_box"] or pick["bar"], after_sleep=0.45)
            return True

        # 2026-10-29 新事件（docs/shots/2026-10-29-event-sim-software.png）：
        # 「只是模拟软件而已，让她们试试 / 不许她们乱来」是各自居中的整句，
        # choice_candidates 的「短名词、无句读」判据会把它们全筛掉，
        # 于是 dialog_continue 一直点灰的「跳过」，卡在原地不动。
        # 这里先认「非段落式整句选项」，再走原来的短名词判据。
        lenient = self.options_not_paragraph(texts)
        if len(lenient) >= 2:
            pick = min(lenient, key=lambda t: t.y)
            self.log_info("事件选项（整句）："
                          + "、".join(t.name.strip() for t in lenient)
                          + f" → 选第一个「{pick.name.strip()}」")
            self.click_box(pick, after_sleep=0.45)
            return True

        group = self.choice_candidates(texts)
        # 事件只可能二/三选一：组里出现 4 项以上，说明把表格列或信息栏捞进来了
        # （2026-10-27 00:02 周结算页 5 个位置名「控卫…中锋」就是这样被当成选项的）
        if group and len(group) > 3:
            return False
        # 竖向选项是**居中**的一列卡片：实测 `2026-10-26-story-choice.png` 三项
        # cx 全是 0.50。靠这条排除「贴边的一列短文本」——这类几乎都是表格列或字幕：
        #   周结算左列「控卫/分卫/小前/大前/中锋」cx≈0.26，
        #   周末前对话「我要去和小式一起去看电影」cx≈0.68。
        # 比按文字内容/符号做排除可靠：台词里什么符号都可能出现。
        if group:
            centers = [(t.x + t.width / 2) / self.width for t in group]
            if (max(centers) - min(centers) > 0.06
                    or not 0.38 <= sum(centers) / len(centers) <= 0.62):
                return False
        # 只有 1 项也不是选项：剧情页右上角同样有「跳过」，has_skip 会把它放进来
        # （2026-10-27 10:07 周末前对话「我要去和小式一起去看电影」被点 5 次空点）
        # 2026-10-29 器材事件：`精力恢复 / 资金援助` 两行选项、**没有「跳过」**。
        # 旧条件要求 has_skip，导致这里放弃 → 兜底点中央正好压中下面那个选项。
        # 判据不能按「字数」：用户另一次上下选项里上面那行有 10 个字以上。
        # 真正的区别是**选项压在白色圆角底板上**，剧情台词直接浮在画面上：
        #   - 短标签（≤8 字，器材事件这种）也算；
        #   - 或者整组都检测到白色底板（不限字数）。
        short_pair = (len(group) >= 2
                      and all(len(t.name.strip()) <= 8 for t in group)
                      and not self.has_long_dialog(texts))
        plate_pair = (len(group) >= 2
                      and all(self._has_white_band(t) for t in group))
        if group and len(group) >= 2 and (has_skip or len(group) >= 3
                                          or short_pair or plate_pair):
            # 2026-12-31 用户口径：精力恢复/零用钱类选项按精力缺口选——
            # 缺口 ≥ 60 选精力，否则（含读不到）选零用钱；属性选项暂不选。
            names = [t.name.strip() for t in group]
            weekend_hub = (any("出行" in n for n in names)
                           and any("训练" in n for n in names)
                           and not any("休息" in n for n in names))
            if weekend_hub and getattr(self, "_force_rest", False):
                # 2026-11-20 用户口径：周末加训页没有「休息」，科目页判失败率超限
                # 退出来之后就直接「出行」；再点回「训练」会来回死循环。
                self._force_rest = False
                pick = next(t for t in group if "出行" in t.name)
                why = "训练退出来 → 出行（周末没有休息）"
            else:
                idx, why = self._pick_stamina_or_money(names, texts)
                if idx is not None:
                    pick = group[idx]
                else:
                    non_stamina = [t for t in group
                                   if not any(w in t.name for w in self.STAMINA_PICK_WORDS)]
                    pick = min(non_stamina or group, key=lambda t: t.y)
                    why = ""
            if os.environ.get("OK_DUMP_CHOICES"):
                self.dump_debug_once(texts, "choice_vertical")
            self.log_info("事件选项（竖向）：" + "、".join(t.name.strip() for t in group)
                          + f" → 选「{pick.name.strip()}」"
                          + (f"（{why}）" if why else ""))
            self.click_box(pick, after_sleep=0.45)
            return True

        return False

    def _handle_yellow_cards(self, texts):
        """固定位置的两个黄色卡片选项页。返回 True/False = 已认领；None = 不是这种页。"""
        # 只接受「排成一行」或「排成一列」且尺寸相近的按钮组。
        # 训练剧本页也有黄色「启程」大按钮 + 标题里的黄色碎片，但两者是斜对角，
        # 既不成行也不成列，必须排除（实训 2026-10-26）。
        buttons, best_kind = self._yellow_choice_group()
        if len(buttons) < 2:
            return None

        # ---- 2026-12-29：几何闸 + 卡片实例化 + 优先级选卡 ----
        # 选项页 = **固定位置的两个黄色卡片**（主人参照帧反推，跨 5 种分辨率一致）。
        # 旧判据「任何两个成行/成列的黄框都算选项」会把状态播报页、科目页属性面板、
        # 面板数字碎片全当选项（采集 33 组里 28 组误抓）→ 这里先过几何闸。
        from src.tasks.training import choices
        card_boxes = [{"rect": list(b)} for b in buttons]
        passed, diag = choices.is_choice_page(card_boxes, self.width, self.height)
        if not passed:
            # 几何不达标 = **不是**选项页（状态播报页 / 科目页属性面板 / 数字碎片）。
            # 这类页面不该复检等待 —— 等一拍也还是这些框，白等。
            # 只有「像选项页却没认全」才需要等（见下面内容不完整那段）。
            self.log_debug(f"选项页几何未达标（{diag.get('reason', '')}）→ 不是选项页")
            return None

        # 卡片实例：标题 + 效果（效果条在框内下部，且不一定带数字 —— 「获得防守」就没有）
        text_boxes = [{"text": t.name.strip(), "x": t.x, "y": t.y,
                       "w": t.width, "h": t.height,
                       "cx": t.x + t.width / 2, "cy": t.y + t.height / 2}
                      for t in texts]
        cards = choices.build_cards(card_boxes, text_boxes, self.width, self.height)

        # 开发版采集素材（2026-12-29 用户口径）：整帧 + 卡片裁图 + OCR + 几何。
        # 采集失败绝不能影响选卡流程。
        try:
            from src.tasks.training import choice_samples
            choice_samples.collect_choice_samples(self, texts, buttons, best_kind,
                                                 cards=cards, geometric="pass")
        except Exception as e:                       # noqa: BLE001
            self.log_debug(f"选项页采样失败：{type(e).__name__}: {e}")

        # 内容不完整（卡名或效果读不出来）→ 可能是动画没出来，等一拍再看
        incomplete = [c for c in cards if not c["name"] or not c["effect_texts"]]
        if incomplete:
            self._choice_retry = True
            self.log_debug(
                f"选项页内容不完整（{len(incomplete)}/{len(cards)} 张卡缺名称或效果）→ 等一拍再看")
            return False
        self._choice_retry = False

        # 优先级选卡（主人 2026-12-29 拍板：技能 > 精力 > 属性）
        order = self.config.get("选项卡优先级") or choices.params.get("choice.categories")
        gate = int(self.config.get("选项卡精力门槛")
                   or choices.params.get("choice.stamina_gate"))
        gap = self.stamina_room(texts)
        pick, why = choices.pick_card(cards, gap, list(order), gate)
        if pick is None:
            return False
        detail = "、".join(
            f"{c['name'] or '?'}[{choices.effect_category(c)}]"
            f"{'·' + '、'.join(c['effect_texts']) if c['effect_texts'] else ''}"
            for c in cards)
        self.log_info(f"事件选项：{detail} → 选「{pick['name']}」（{why}）")
        if os.environ.get("OK_DUMP_CHOICES"):
            self.dump_debug_once(texts, "choice_yellow")
        # 点文字框中心，不点黄色外框中心：外框可能横跨两卡，
        # 中心落在中间空白上（用户 2026-10-26 反馈）。
        box = pick.get("name_rect")
        if not box:
            return False
        target = next((t for t in texts
                       if t.x == box[0] and t.y == box[1]), None)
        if target is None:
            return False
        self.click_box(target, after_sleep=0.45)
        return True


# 比赛类任务共用的 handler 顺序（TrialTask / NationalCupTask）。
# 顺序即优先级：先认比赛类界面；活动赛的「重新挑战 / 开始比赛」必须排在
# handle_match_result 之前，否则会被结算页的「失败」判据抢走。
# handle_prepare 必须排在 handle_match_start 前：同屏「跳过比赛 / 开始比赛」
# 时先跳过，跳不了再开赛（2026-12-03 用户口径）。
MATCH_HANDLERS = (
    MatchHandlers.handle_first_clear_reward,
    MatchHandlers.handle_match_intro,
    MatchHandlers.handle_in_match,
    MatchHandlers.handle_match_star_result,
    MatchHandlers.handle_match_retry,
    MatchHandlers.handle_prepare,
    MatchHandlers.handle_match_start,
    MatchHandlers.handle_match_result,
    MatchHandlers.handle_skill_select,
    MatchHandlers.handle_event_choice,
    MatchHandlers.handle_tap_to_continue,
)
