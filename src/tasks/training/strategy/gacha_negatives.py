"""扭蛋卡片的**负面接受条件**（2026-12-31 用户口径）。

负面不是「能买 / 不能买」两分：每类负面挂一组**接受条件** ——

    增强 / 周数 / 星期 / 精力门槛

**满足其中之一就能买**；一个都不满足才不买。

| 负面（卡面原文） | 接受条件（任一满足即可买） |
|---|---|
| 训练失败率+N% | 增强 / 周数+星期（第 7 周周五起） |
| 本局精力上限-N | 增强 / 周数（第 7 周起） |
| 消耗/清空所有精力 | 增强 / 精力门槛（精力 < 40） |
| 六维暴涨（主力不再能从训练中获得 X） | 周数（第 7 周起） |
| 超前消费（打工基础零用钱 -60） | 周数（第 4 周起） |
| 训练精力消耗+N% / 扭蛋价格+N / 六维猛增 / 立刻扣除 N 精力 | 无条件 → 任意接受（不过闸） |

**增强**条件 = 卡面另写的一句机制型增强说明（`labels.GACHA_ENHANCE_CANCEL_PHRASES`：
「不受负面效果影响」/「精力上限不降低」/「不需消耗所有精力」）—— 它明说抵消了
这个负面。**数值型增强不算**（只加数值，不抵消任何负面，见 `docs/RULES.md`）。

**精力门槛** = `扭蛋清空精力阈值`（默认 40）：清空卡在精力 **<** 阈值时才买
（清掉不可惜）；读不到精力 → 保守不买。

闸的入口是 `reject_reason()`：返回 None = 有接受条件满足（可买），否则是拒绝理由。
"""

from src.tasks.training.constants import SHOP_SEASON_WEEKS
from src.tasks.ui import labels

# 四类接受条件（2026-12-31 用户口径）
COND_ENHANCE = "增强"
COND_WEEK = "周数"
COND_DAY = "星期"
COND_STAMINA = "精力门槛"

# 六维「XX暴涨」= 一次性 +250 该属性，但主力之后不能再从训练中获得该属性
# （2026-11-15 用户口径）。名单只列六维：同名的「熟练度暴涨」是器材熟练度，
# 不在名单里；运行时**不要**改成泛匹配「暴涨」。
# 接受条件：周数（第 7 周 = 赛季最后一周起）。
SURGE_NAMES = tuple(f"{a}暴涨" for a in labels.TRAINING_SUBJECTS)

# 「超前消费」：立刻 +300 零用钱，但所有打工基础收入 -60。
# 2026-12-07 用户口径：第 4 周起可买。算账（野上泷天赋下）：
# 第 4–6 周各 3 天 + 第 7 周周六 = 剩余 10 次出行，按一次休息一次打工
# 约 5 次打工 × 60 = 300，正好抵平；更早买剩余打工更多，净亏。
# 接受条件：周数（第 4 周起）。
LATE_CASH_NAMES = ("超前消费",)
LATE_CASH_WEEK = 4

# 「本局精力上限-N」（2026-12-29 用户口径：「以寒淬骨」普通款）。
# 接受条件：增强 / 周数（第 7 周起）。
# 门槛为什么是第 7 周起：第 7 周**没有任何训练日**（日志实测：wk7 只剩商店/
# 事件/度假），上限掉了也没有训练可以浪费 → 第 7 周起买是零成本。
# （2026-12-31 用户口径：从第 6 周宽到过一版，最后定成**第 7 周起**；
#   按周数判、不认星期，不绑死某个角色天赋。）
# 读不到周数 → 接受条件判不了 → 按保守不买。
GACHA_STAMINA_CAP_NAMES = ("以寒淬骨",)
GACHA_STAMINA_CAP_WEEK = SHOP_SEASON_WEEKS          # 第 7 周

# 「训练失败率+N%」（2026-12-31 用户口径：「风雪强训」）。
# 接受条件：增强 / 周数+星期（第 7 周周五起）。
# 失败率上限默认 1%（配置 `失败率上限(%)`），+15% 直接顶穿 → 之后每场训练都判
# 「超限」→ 频繁休息。第 7 周周五起已经没训练要练（第 7 周只剩商店/事件/度假）
# → 这时买不亏，2026-12-31 用户口径加了这条日期接受条件。
GACHA_NEEDS_CANCEL_NAMES = ("风雪强训",)
GACHA_FAIL_WEEK = SHOP_SEASON_WEEKS              # 第 7 周
GACHA_FAIL_DAYS = ("五", "六", "日", "天")        # 周五起（含 OCR 的「星期天」）


def _squash(text):
    """去掉空白（OCR 把一句话拆成几框，拼回效果文本时会带空格）。"""
    return (text or "").replace(" ", "").replace("　", "")


def reject_reason(card, *, week, day, stamina, clear_limit, cancelled):
    """负面接受条件闸 → None（可买）或拒绝理由（写进 `card["reject"]`）。

    `cancelled` = 卡面有机制型抵消说明（`street.gacha_cap_drop_cancelled`）。
    `clear_limit` = 精力门槛（`扭蛋清空精力阈值`，默认 40）。
    `day` = 星期（训练失败率的「第 7 周周五起」用到）。

    顺序：暴涨 → 超前消费 → 失败率 → 精力上限 → 清空；
    任一接受条件满足就放行（继续后面的检查）。
    """
    if cancelled:
        return None                         # 接受条件「增强」满足

    name = card.get("name") or ""
    text = _squash(card.get("effect"))

    # 六维暴涨 → 接受条件：周数（第 7 周起）
    if any(n in name for n in SURGE_NAMES):
        if week is None or week < SHOP_SEASON_WEEKS:
            return "属性暴涨卡（第7周后才买）"

    # 超前消费 → 接受条件：周数（第 4 周起）
    if any(n in name for n in LATE_CASH_NAMES):
        if week is None or week < LATE_CASH_WEEK:
            return f"超前消费（第{LATE_CASH_WEEK}周后才买）"

    # 训练失败率+N% → 接受条件：增强 / 周数+星期（第 7 周周五起）
    if "失败率" in text or any(n in name for n in GACHA_NEEDS_CANCEL_NAMES):
        fail_ok = (week is not None
                   and (week > GACHA_FAIL_WEEK
                        or (week == GACHA_FAIL_WEEK
                            and day in GACHA_FAIL_DAYS)))
        if not fail_ok:
            return "负面没被增强抵消（第7周周五起才买）"

    # 本局精力上限-N → 接受条件：增强 / 周数（第 7 周起）
    if "精力上限-" in text or any(n in name for n in GACHA_STAMINA_CAP_NAMES):
        if week is None:
            return "降精力上限的卡：周数读不到，不买"
        if week < GACHA_STAMINA_CAP_WEEK:
            return f"降精力上限的卡（第{GACHA_STAMINA_CAP_WEEK}周起才买）"

    # 消耗/清空所有精力 → 接受条件：增强（`clear` 已按抵消说明优先判过）/
    # 精力门槛（精力 < 阈值）
    if card.get("clear") and not (stamina is not None and stamina < clear_limit):
        return f"清空卡（精力 {stamina} ≥ {clear_limit}）"

    return None
