"""只读解析（OCR 文本 + 帧取色），不产生点击。

从 TrainingTask 拆出；方法仍通过 self 访问任务状态。
禁止在这里 import TrainingTask（循环依赖），需要类时用 handler.__name__ 判断。
"""

import os
import re

import cv2
import numpy as np

from ok.feature.Box import Box

from src.tasks import retention
from src.tasks.ui import Defs
from src.tasks.ui import labels
from src.tasks.ui import zoom_reread
from src.ocr_tuning import DET_LIMIT_SIDE_LEN
from src.tasks.training import codex
from src.tasks.training import roster
from src.tasks.training.strategy import gacha_fields
from src.tasks.training.constants import SHOP_ITEMS, STYLE_ALIASES

# 科目按钮外圈「框」的判定门限（比例 = 环带上命中像素 / 环带总像素）。
# 2026-10-27 第六局实跑 + 用户当场复核：
#   - 普通科目页里被点开的那一行，环带天然就有 0.075~0.114 的橙黄（选中高亮 +
#     科目图标本身），旧门限 0.10 全被当成金框（21 次选科目报 13 次，用户指出
#     「刚才没有金框」）；
#   - 真彩虹框同一套环形采样是 0.333，西瓜图标那一行是 0.100。
# 所以两者都取 0.20 作下限，金框再加「明显高于其它行中位数」这一条。
# 2026-12-10 二次修订后**金框不再用环带占比**（见 GOLD_BTN_X 那段），这两个常量
# 只剩 `ring_is_border` 的默认值，实际调用方是彩框（has_crit_border 显式传 CRIT_*）。
GOLD_RING_MIN = 0.20
GOLD_RING_FACTOR = 2.0
# 金框几何（2026-12-10 二次修订，用户报「防守的金框没有被识别」）。
#
# 旧判据按「按钮矩形外侧 ±36px 采样上下两条横边」，实测（1463x823）框边根本不在那儿：
#   - 框边在行中心 cy-55 / cy+45，旧窗口落在按钮**内部**的白高光和发光圈上，跟着
#     呼吸/滑入动画抖：同一行同一分钟整圈读数 0.000~0.372，`1210-145207_subject41`
#     （14:52:07）上 0.085、整圈 0.148 没过门限 → 那一拍有金框的「防守」被判无框
#     （同帧像素里左右竖边都在，见 `1210-145117_subject40`）。
#   - 横边还会被邻居行骗：两行金框夹一行无框时，中间那行上下都读到金黄
#     （`1210-121742_candidate00` 的「弹跳」上 0.74 下 0.73，其实没框）。
#
# 现在量**「左右两条框边在哪儿」**：金框是闭合圆角框，每一行最左和最右都有金像素；
# 邻居的横边只出现在行带的两端、不会同时占住最左和最右。
#   - 取「覆盖率达标的列」（行中心 ±0.02h 里 ≥0.55 的行都是金）当框边：孤立杂散像素
#     凑不成边列。17:57 那帧运控就是被 x≈1009 的两个杂散像素顶掉了 —— 先算跨度
#     （0.267，超出 0.26 上限）再量「最左列」全落空，得分只剩 0.09（用户报漏识别）。
#   - 阳光地板是整块金黄、横向跨度 0.295w（比按钮宽），用 GOLD_FRAME_W 挡掉
#     （`1210-114615_candidate11` 的「运控」）。
GOLD_BTN_X = (0.69, 0.985)      # 扫描范围：整行按钮 + 两侧留量
GOLD_FRAME_BAND = 0.02          # 只取行中心 ±0.02h：这一段必落在框内，邻居的横边够不到
GOLD_FRAME_COV = 0.55           # 一列算「框边」的行覆盖率（真框 0.8~1.0）
GOLD_FRAME_W = (0.15, 0.26)     # 两条框边的跨度：真框 0.20~0.22，阳光地板 0.295
# 金框行的小人模板匹配下限（2026-12-02，48 张人工标注）：
# 真小人 0.76~0.88，纯金框右端 0.13~0.26，0.5 是两者中线。
MATE_ICON_MATCH_MIN = 0.5
# 雪原科目页三色小人（球场/餐车/营舍）统一色块模板匹配下限：
# 2027-01-01 实拍 2741 帧复核，颜色连通域会被金按钮/彩虹框/星光并块漏检；
# 背景峰值最高 0.422，真小人最低 ~0.53，0.5 落在空档内。
WINTER_MATE_MATCH_MIN = 0.5
# 金框像素的**颜色**判据（2026-11-02，用户报「最后一个意识有金框没识别到」）。
#
# 事故复盘（最后一局 23:59:57，日志原文）：
#     科目金框：意识 占比 0.274，其它行中位数 0.229
#     探测「意识」：… 金框 0 …
# 绝对门限 0.20 其实**已经过了**（0.274 > 0.20），是被「必须 > 2×其它行中位数」
# 这条相对判据挡掉的：0.229 × 2 = 0.458 > 0.274。
#
# 为什么会冒出 0.229 这么高的基线？度假页（第 4 周海边合宿那套界面）里
# **科目按钮本身就是橙黄色的 MAX 按钮**，采样区整块命中橙色，
# 把「其它行中位数」抬到了 0.229 —— 这时候「2 倍基线」这条间接判据就必然误杀。
#
# 正解是**按颜色分开**，而不是靠基线比大小。离线统计（441 张存证帧 / 2422 个科目行，
# scripts 见 logs/_eval_final.py）：
#     橙黄按钮体 RGB≈(255,171,93)  H=13~21  S≈125~175
#     真金框       RGB≈(255,225,95)  H=18~31  S≈135~235
# G 通道分得最开：按钮体 G≈171，真金框 G≈221~227。
# 所以金色像素额外要求 **G >= 200**（把橙黄的 171 挡在门外），
# 色相下限收到 18（真金框像素的 98% 都在 H>=18）。
#
# 效果（同一批 2422 行）：
#     现行 hue>=8          → ratio>0.20 的行 295 行，基线中位数最大 0.218
#     改后 hue>=18 & G>=200 → ratio>0.20 的行 4 行（**全是已知真金框**），
#                            基线中位数最大 0.071，噪声上界 0.114
# 绝对门限仍是 0.20（真金框在新口径下是 0.219~0.284）。
GOLD_PIX_HUE_MIN = 18
GOLD_PIX_G_MIN = 200
# 「整页大多数科目行都过绝对门限」→ 判定为界面整体偏色（不是某一科目的金框）。
# 取 max(2, 行数//2)：6 个科目时需要 ≥3 行同时过门限才算「整页都这样」。
# 单行/双行同时有金框是正常情况（每个科目各自升级），不能因此误杀。
GOLD_PAGE_WIDE_MIN = 2
# 彩框（2026-10-31 两次重标定，见 has_crit_border 的 docstring）：
#   ① 采样半窗 0.060h → 0.050h：旧半窗下噪声行（选中态/图标）能到 0.15~0.23，
#      与门限 0.20 重叠，日志里凭空多出一个彩框；收到 0.050h 后同一批存盘帧是
#      彩框 0.27~0.39 / 噪声 0.00~0.11。再窄到 0.045h 会把真边框切掉（真彩框掉到 0.09~0.16）。
#   ② 下限 0.22 → 0.13（用户 2026-10-31 20:31 周四当场指出「有个彩边没认到」）：
#      那次「投射」占比只有 0.157（满经验 1，真彩边），被 0.22 挡掉。
#      同一时刻其它行都是 0.000 → 新半窗下噪声其实塌到 0 附近，0.22 定高了。
#      现在：真彩框下界 0.157、噪声上界 0.109(仅 1 例，其余 0.00~0.003)，取 0.13。
CRIT_RING_MIN = 0.13
CRIT_RING_FACTOR = 2.0
CRIT_RING_HALF_H = 0.050
# 技能三选一：卡片名字行在 cy≈0.43（实测帧 logs/events/1031-162657_handle_skill_select.jpg，
# 1549x871 → 0.431），三张卡名字的 cx≈0.19 / 0.50 / 0.81（= Defs.SKILL_CARDS 的 x）。
# 名字行下面是 0.49 的「角色/行为卡/通用」标签行，底部 0.88/0.93 是「得分手/控卫/能力详情」。
SKILL_NAME_CY = 0.43
SKILL_NAME_CY_TOL = 0.035
# 扭蛋卡头横带的「彩色」判据（用户 2026-11-01：训练等级提升后解锁了**彩色扭蛋**，
# 优先级 彩色 > 金色 > 紫色）。
# 彩色卡那一带是**整条彩虹渐变**，不是单一色相：实拍帧 logs/now.jpg（1549x871）里
# 中间那张彩色卡的色相摊在 75~165，30° 一档有 3 档各占 ≥14%（最大档 0.51）；
# 同页两张金卡 0.96~1.00 全落在同一档、紫/蓝卡同理。
# 所以：**≥3 档各占 ≥10%，且最大档 < 0.70** 才算彩色 —— 单色卡永远过不了第二条。
RAINBOW_BAND_MIN_BINS = 3
RAINBOW_BAND_BIN_FRAC = 0.10
RAINBOW_BAND_MAX_TOP = 0.70
# 代码版本戳（run() 会打到日志里）：排查「改完不生效」时一眼看出跑的是哪份代码
CODE_VERSION = "2026-11-02b"


# ---------- 六维面板读数（2026-11-04）----------
# 面板每格是「名字 + 等级 + 当前值/上限」，OCR 实测四种写法：
#     投射B488/1680      3488/1680（等级粘在前面）      体能B 464/+16      意识C 261/1689
#
# 旧判据「取这一行第一个 ≥100 的数字」读出过**天文数字**：2026-11-04 实跑
# `体能 8116`（真值 1016）、`意识 3114`（真值 1114）→ 监控页六维和「分数预测」
# 从 9k 跳到 1w4。因为 `info["attrs"]` 是合并语义，错值会一直挂到下次进休息室。
#
# **只有一条护栏：这一格的值必须 ≤ 这一格的上限。** 上限来源二选一：
#   - 这帧自己写了（`/1680`）；
#   - 上次从同一格读到过（`_attr_caps`，面板上限一局内不变）。
# 上面两个事故值都超上限（8116 > 1680、3114 > 1689），一条规则全覆盖 ——
# 不做「砍前导位猜回 488」、也不拿「上一次的值 ±窗口」再判一次：
# 误读就这一格不动（保留上次的值），下一帧读干净了自然补上。
ATTR_PAIR_RE = re.compile(r"(\d{1,4})\s*/\s*(\d{1,4})")
ATTR_NUM_RE = re.compile(r"(\d{2,4})")
# 上限被 OCR 单独拆成一框（`476` + `/2208`，2026-12-03 实跑）。
ATTR_CAP_ONLY_RE = re.compile(r"^/\s*(\d{3,4})$")

# 面板「训练后增量」的红色 +N：主 = 点的那个科目，副 < 主的一半（2026-11-15 实测）。
# 排除两种误抓（2026-11-16 复查）：
#   - `C+354` 这类评级字母：OCR 常在字母和 + 之间留空格，所以先去掉空格再匹配；
#   - `S+30` 被读成 `303` 这种黏连，用 PANEL_GAIN_MAX 兜住。
# 红色 `+` 压在上限上时会被读成 `±`（`414/±80` = 红 +8 + 上限末位 0）。
# 2026-12-09 全量 116 帧复核：`±` 只出现在「当前值/上限」后面，全是红增量，
# 不是区间标记。`panel_gains_all` 先还原成 `+` 再走「只取第一位」；
# 纯文本兜底不还原 —— 那里没有笔画宽度估位数，`±90` 会整串读成 90。
PANEL_GAIN_RE = re.compile(r"(?<![A-Za-z±土])\+\s*(\d{1,3})")
PANEL_GAIN_MAX = 200        # OCR 黏连时「S+30」读成 303，超 200 直接丢弃
PANEL_GAIN_MIN = 4          # 游戏训练增量最低 +4；+1~+3 是装饰/评级噪声（2026-12-09 人工复核）
# 雪原面板实拍（2026-12-24）：橙金 +N 最高 +36（暴击带雪花图标），
# 上限 `/1872` 被 +9 压住后露出的残字会被 OCR 粘成 `+91`/`+81`/`+181`。
WINTER_GAIN_MAX = 45
# 面板名字框的横向边界（中心点，占整帧宽的比例）：名字列在 0.41~0.52w；
# 右侧科目按钮列从 0.68w 起，同名文字在 0.73w 以上（2026-11-19 实测）。
# `attr_panel` 区域横向到 0.80w，不排掉的话 `exact_text` 会先命中科目按钮上的
# 「意识」，拿它当这一格的名字 → 去别的行找值 → 整格丢。
PANEL_NAME_X = 0.66
ATTR_MIN_VALUE = 100
ATTR_CAP_MIN, ATTR_CAP_MAX = 500, 9999
ATTR_KEYS = 6                  # 六维齐全才算得出可信的「分数预测」


def attr_value_from(text, cap=None):
    """一格面板文字 → 当前值；读不出来或**超上限**返回 None。

    `cap` = 这一格的上限；本帧文字里带 `/上限` 时以它为准。
    保留原始空格边界：评级字母 A 被读成数字 4 时是 `4 747/2158`，
    整串去空格会粘成 `4747/2158` 被误判超上限。
    """
    s = (text or "").replace("　", " ").strip()
    m = ATTR_PAIR_RE.search(s)
    if m:
        value, cell_cap = int(m.group(1)), int(m.group(2))
        if ATTR_CAP_MIN <= cell_cap <= ATTR_CAP_MAX:
            cap = cell_cap
    else:
        m = ATTR_NUM_RE.search(s)
        if m is None:
            return None
        value = int(m.group(1))
    if value < ATTR_MIN_VALUE:
        return None
    if cap and value > cap:
        return None                      # 超上限 = 误读（8116/1680、3114/1689）
    return value


def ring_is_border(ratio, baseline=None, floor=GOLD_RING_MIN,
                   factor=GOLD_RING_FACTOR):
    """环带命中比例 → 是不是「真外圈」。

    绝对下限挡掉选中高亮/科目图标自带的那点颜色；给了 baseline（其它行中位数）
    时还要求明显高于基线，度假页那种整屏偏黄就不会误判。
    """
    if ratio <= floor:
        return False
    if baseline is None:
        return True
    return ratio > baseline * factor


class TrainingParsersMixin:

    # ---------- 扭蛋页几何（2026-11-01） ----------
    # 扭蛋卡「标题条」的行位置（比例）。品质色取这一条横带。
    # 实拍（logs/events/1101-122241_handle_street.jpg，1549x871）OCR：
    #   卡名「投射增加++/体能增加+/全属性增加」cy=0.407，
    #   品质横带铺在 cy 0.25~0.43（饱和像素占比 >0.5 的行）。
    # 2026-12-24 雪原实拍：彩色「笔记继承」标题条绿色区在 0.34~0.36，旧 0.36~0.43
    # 只取到蓝/紫两档，被误判成紫卡 → 探卡池不买；扩到 0.34~0.44 纳入绿档。
    GACHA_TITLE_BAND = (0.34, 0.44)
    # 卡名行所在的纵向范围（比例）：卡名文字本身。
    GACHA_NAME_ROW = (0.28, 0.44)
    # 卡片说明文字（卡名下方那段）在 0.44~0.58。
    GACHA_EFFECT_ROW = (0.44, 0.58)
    # 扭蛋卡名次中心：实拍 0.253 / 0.503 / 0.752（1549 宽）→ 约 0.25/0.50/0.75。
    # 价格药丸是**晚于**卡面渲染的：2026-11-01 15:09 实跑里卡面文字已经读到了，
    # 价格数字还没画出来，所以「读不到卡」≠「这一页没卡」。
    GACHA_CARD_CXS = (0.25, 0.50, 0.75)
    # 冰冻/淡色玻璃会把卡面品质色洗淡：非打折时用实付价格辅助判断品质
    # （雪原实拍与历史日志：60 蓝 / 80 紫 / 100 金 / 120 彩；打折价是半价需跳过）。
    GACHA_PRICE_QUALITY = {60: "蓝", 80: "紫", 100: "金", 120: "彩"}

    # 商店商品格：实测 3 列 × 2 行（2026-10-27 商店帧 1920x1080）。
    # 列中心 0.223 / 0.357 / 0.490（间距 0.134），行中心 0.368 / 0.634（间距 0.266）。
    # 件数沿革：原本 4 件（3+1）→ 全局强化「商品+1」→ 现在 5 件（3+2，第二行居中）
    #   → 新角色入队可能再 +1 = 6 件（3+3）。
    # 6 件时第 6 格与第 3 列同列（名称 y≈0.544、价格 y≈0.746），区域天然覆盖，不用改判据。
    # 会不会出现 7 件还不知道（也可能不止一位角色有这能力）。真到那一步，屏幕上放不下
    # 第 3 行（价格会到 y≈1.01），大概率变成可滚动列表 —— 到时上面的告警会响，
    # 再决定是滚一屏还是改网格，别凭猜先写。
    # 注意：名称与价格只靠「水平距离 < 0.10w」配对，列间距实测 0.134，
    # 余量只有 0.034。如果哪天变成 4 列（间距≈0.10）就会配错，必须同时改阈值。
    SHOP_COLS = 3
    SHOP_ROWS = 2
    SHOP_MAX_ITEMS = SHOP_COLS * SHOP_ROWS
    # 商品名在**价格正上方固定距离**处（2026-11-14 实拍 1548x871 商店帧）：
    #   第一行：名 cy=0.277 / 价 cy=0.479 → 差 0.202
    #   第二行：名 cy=0.543 / 价 cy=0.746 → 差 0.203
    # 两行的绝对 cy 差很多，靠**相对价格的距离**才通用。
    # 同时排除卡内图标上的字（cy=0.344，只比卡名低 0.067）——
    # 2026-11-14 实跑「大乐透」的图标字被读成「大乐边」（置信度 0.78），
    # 旧判据（取 y 最大）正好选中那个模糊框 → 名字对不上 →
    # 详情标题校验失败 → 这张 60 币的现金类白丢。
    SHOP_NAME_ABOVE_PRICE = (0.17, 0.24)
    # 右侧详情面板的**第一行**是商品名（实测 cy=0.276），
    # 效果文案在 cy≈0.58，中间是商品图。标题只在这一行里。
    SHOP_DETAIL_TITLE_ROW = (0.22, 0.34)
    # 底部黄色购买条的价格行（实拍 1600x900：价格 cy≈0.82；数量选择器在 0.72）。
    # 卡面价读不到（气泡/横幅遮挡）时从这里补回价格。
    SHOP_DETAIL_PRICE_ROW = (0.76, 0.87)

    def read_money(self, texts):
        """顶栏金币：专注条右边的独立数字（不含斜杠）。"""
        best = None
        for t in texts:
            s = labels.norm_digits(t.name)
            if s is None or len(s) > 5:
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if 0.50 <= cx <= 0.62 and cy < 0.09:
                best = int(s)
        return best

    # ---------- 顶栏专注条像素兜底（2026-11-01） ----------
    # OCR 把「/」读成「1」是固定毛病，不是偶发：57/130 → `571130`、30/130 → `301130`、
    # 33/115 → `333/115`、17/115 → `971115`（RULES.md 记过 301130 那次）。
    # 顶栏专注药丸 = 左边**黄色填充段** + 右边**灰色空段**，总宽是固定版式比例：
    # 实测 554/1920 = 447/1549 = 377/1307 = **0.2885w**（与上限 115/121/130 无关）。
    # 所以量填充比例就能反推专注，和 OCR 正读值比只差 ≤1 个单位
    # （58→58、40→39、50→49、75→74、61→60、94→93）。斜杠读错时，末 3 位当上限、
    # 比例当当前值即可还原，不必再指望 OCR 认斜杠。
    STAMINA_BAR_BOX = (0.10, 0.005, 0.75, 0.075)   # x1, y1, x2, y2（画面比例）
    STAMINA_BAR_WIDTH_F = 0.2885                   # 药丸总宽 / 画面宽（固定版式）
    STAMINA_BAR_LEFT_F = 0.2010                    # 药丸左沿 / 画面宽（固定版式）
    STAMINA_BAR_LEFT_TOL = 0.010                   # 左沿偏离这么多 = 不是专注条，别信
    STAMINA_BAR_TOL = 2                            # 像素换算 vs OCR 的容忍差（专注单位）

    def stamina_bar(self):
        """量顶栏专注条，返回 (填充比例, 左 px, 右 px)；量不出来返回 None。

        同一帧只算一次：一拍里 top_bar() 会被好几个 handler 调用。
        """
        frame = self.frame
        if frame is None:
            return None
        cache = getattr(self, "_stamina_bar_cache", None)
        if isinstance(cache, dict) and cache.get("frame") is frame:
            return cache.get("value")
        value = self._stamina_bar_measure(frame)
        self._stamina_bar_cache = {"frame": frame, "value": value}
        return value

    def _stamina_bar_measure(self, frame):
        """只量黄色填充段，总宽和左沿都用**版式常量**，不去找灰色空段。

        为什么不信灰段（2026-11-01 实测）：`2026-10-31-gacha-discount.png` 那帧
        带深色遮罩，灰段的 V 掉出灰底区间 → 找不到右沿 → 整帧被判「量歪」。
        而药丸左沿（0.2010w）和总宽（0.2885w）在 1920/1549/1307 三种画面上
        完全一致（386+554 / 312+447 / 263+377），直接当常量用更稳。
        """
        h, w = frame.shape[:2]
        x1f, y1f, x2f, y2f = self.STAMINA_BAR_BOX
        y1, y2 = int(h * y1f), min(h, int(h * y2f))
        xa, xb = int(w * x1f), int(w * x2f)
        roi = frame[y1:y2, xa:xb]
        if roi.size == 0:
            return None
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        hue, sat, val = cv2.split(hsv)
        yellow = (hue >= 18) & (hue <= 38) & (sat >= 150) & (val >= 200)
        cols = yellow.sum(axis=0)
        runs, start = [], None
        for i, c in enumerate(cols):
            if c >= 3:
                if start is None:
                    start = i
            elif start is not None:
                runs.append((start, i - 1))
                start = None
        if start is not None:
            runs.append((start, len(cols) - 1))
        runs = [r for r in runs if r[1] - r[0] >= 20]     # 够长的那段才是填充
        if not runs:
            return None
        left, fill_end = runs[0][0] + xa, runs[0][1] + xa
        # 版式校验：左沿必须是 0.2010w（小游戏页那种「7/10」的条位置完全不同）
        if abs(left - w * self.STAMINA_BAR_LEFT_F) > w * self.STAMINA_BAR_LEFT_TOL:
            return None
        total = w * self.STAMINA_BAR_WIDTH_F
        ratio = (fill_end - left + 1) / total
        if not (0.0 <= ratio <= 1.02):
            return None
        return min(ratio, 1.0), left, int(left + total)

    def top_bar(self, texts=None):
        """顶栏解析，外加**专注条像素兜底**（详见 STAMINA_BAR_* 的注释）。

        两条信息互相校验：
          - 斜杠被读成数字的粘连串（`571130` = 57/130）：能拆出**精确**的当前值候选；
          - 专注条填充比例：只知道大概（±1），但能仲裁候选里哪一个是对的。
        只在 OCR 解不出专注、或与像素差 > `STAMINA_BAR_TOL` 时才改判。

        另外把**零用钱**补进 `state` / `info`：取法直接用 `read_money()`（周末商店、
        游戏厅本来就在用它，别再造第二份判据）。监控页要显示这个数，业务侧不要
        反过来依赖 `info` —— 它们自己调 `read_money`。
        """
        state = super().top_bar(texts)
        pool = texts if texts is not None else getattr(self, "_tick_texts", None)
        coin = self.read_money(pool or [])
        if coin is not None and coin != state.get("coin"):
            state["coin"] = coin
            info = getattr(self, "info", None)
            if isinstance(info, dict):
                info["coin"] = coin
        ratio = self.stamina_bar()
        if ratio is None:
            return state
        frac, px_left, px_right = ratio
        cache = self._stamina_bar_cache if isinstance(self._stamina_bar_cache, dict) else {}
        if cache.get("resolved") and not state.get("stamina"):
            # 同一帧已经还原过：直接复用，别两次调用得出 56 / 57 两个值
            est, mx = cache["resolved"]
            state["stamina"], state["stamina_max"] = est, mx
            info = getattr(self, "info", None)
            if isinstance(info, dict):
                info.update({"stamina": est, "stamina_max": mx,
                             "stamina_pct": round(est / float(mx) * 100)})
            return state
        pool = texts if texts is not None else getattr(self, "_tick_texts", None)
        mx = state.get("stamina_max")
        cands = []
        if mx is None:
            mx, cands = self.stamina_candidates(pool, px_left, px_right)
        if mx is None:
            mx = getattr(self, "_stamina_max_seen", None)
        if not mx:
            return state                  # 上限都没读过：不猜（上层按「读不到」处理）
        # +0.5：填充段右沿永远是「半列黄 + 半列灰」，实测 8 帧正读值对照
        # （58/115、40/115、50/115、75/121、61/121、87/117、94/130、57/130）
        # 只按比例算都低 0.5~1 个单位，加上这个半格偏差后逐帧相等。
        est = int(round(frac * mx + 0.5))
        cur = state.get("stamina")
        if cur is not None and abs(cur - est) <= self.STAMINA_BAR_TOL:
            return state                  # OCR 和像素对得上，保持原样
        # 候选里挑离像素值最近的那个（同距取小的，斜杠「1」拆掉后一般就是它）
        pick = min(cands, key=lambda c: (abs(c - est), c)) if cands else None
        if pick is not None and abs(pick - est) <= 5:
            est = pick
        if cur is None:
            self.log_info(f"专注：OCR 没读出斜杠（粘成 {cands or '无'}），"
                          f"按专注条填充 {frac:.3f}×{mx} 还原为 {est}")
        else:
            # 像素和 OCR 差几个点是常态（2026-11-10 19:23 实跑顶栏一直 114 vs 117），
            # 每拍都报 warning 会把 GUI 告警区刷满（那一段刷了 30 多条）→ 值变了才记。
            key = (cur, est)
            if getattr(self, "_stamina_bar_logged", None) != key:
                self._stamina_bar_logged = key
                self.log_info(f"专注：OCR 读 {cur}，专注条填充 {frac:.3f}×{mx} → {est}，"
                              "按像素值算")
        state["stamina"], state["stamina_max"] = est, mx
        self._stamina_max_seen = mx
        if isinstance(self._stamina_bar_cache, dict):
            self._stamina_bar_cache["resolved"] = (est, mx)   # 同一帧结论固定，别算了又变
        info = getattr(self, "info", None)
        if isinstance(info, dict):
            info.update({"stamina": est, "stamina_max": mx,
                         "stamina_pct": round(est / float(mx) * 100)})
        return state

    def stamina_candidates(self, pool, px_left, px_right):
        """「斜杠/周数被读成数字」的粘连串 → (上限, [当前值候选])，没有返回 (None, None)。

        例：`571130` → (130, [5, 7, 11, 51, 57, 71, …] 里 ≤130 的那批)；
        `3251130`（第3周 + 25/130 粘成一串）同理。
        候选只负责「哪几位是粘进来的前缀」的穷举，具体哪个对由专注条填充比例仲裁
        （`top_bar` 取离像素值最近的那个，容差 5）。
        只在药丸的横向范围内找：顶栏金币也是纯数字，但它不在药丸里。
        """
        if not pool:
            return None, None
        for t in self.texts_in_region(pool, "top_bar"):
            s = labels.norm_digits(t.name.replace(" ", ""))
            if s is None or not (5 <= len(s) <= 8):
                continue
            if not (px_left - 8 <= t.x <= px_right + 8):
                continue
            mx = int(s[-3:])
            if not (100 <= mx <= 200):
                continue
            head = s[:-3]
            cands = set()
            # head 里所有连续子串都当候选：粘进来的「第N周」和「斜杠读成的 1」
            # 都在 head 的前/中段，切掉它们剩下的就是当前专注。
            for i in range(len(head)):
                for j in range(i + 1, len(head) + 1):
                    v = int(head[i:j])
                    if v <= mx:
                        cands.add(v)
            if not cands:
                continue
            return mx, sorted(cands)
        return None, None

    # ---------- 专注恢复页 / 球队评分（2026-11-04） ----------

    def stamina_plus_point(self, texts):
        """大厅 / 训练剧本页顶栏专注药丸右侧「+」的点击点，返回 (x, y) 像素或 None。

        为什么单独一个方法（用户 2026-11-04：「在大厅点击我标注的红框位置，
        进入恢复专注页面」）：那个「+」不是文字按钮，OCR 有时把它并进药丸
        （`108/150+`）、有时单独给一个 `+` 框、有时干脆不读。三条路都要兜住，
        全都失败就返回 None，由调用方决定要不要按固定坐标点（并告警留痕）。

        **训练内**的顶栏药丸（`40/115`，cx≈0.25）**没有**「+」，所以只在
        画面右半区的药丸上找，绝不会误点训练日 HUD。
        """
        pill = None
        for t in texts:
            s = t.name.strip().replace(" ", "")
            if not labels.STAMINA_RE.search(s):
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if cx < 0.45 or cy > 0.10:
                continue                      # 训练内 HUD 的药丸在左半边，跳过
            pill = (t, s, cx, cy)
            break
        if pill is None:
            return None
        t, s, cx, cy = pill
        if s.rstrip().endswith("+"):
            # 「108/150+」：'+' 就在框的最右端，往回收半个字宽
            return int(t.x + t.width - self.width * 0.006), int(t.y + t.height / 2)
        # 分开读的「+」：同一行、在药丸右侧
        for cand in texts:
            if cand.name.strip() != "+":
                continue
            ccy = (cand.y + cand.height / 2) / self.height
            ccx = (cand.x + cand.width / 2) / self.width
            if abs(ccy - cy) <= 0.04 and cx < ccx <= cx + labels.STAMINA_PILL_TOL:
                return (int(cand.x + cand.width / 2),
                        int(cand.y + cand.height / 2))
        # 只读到药丸、没读到 '+':按版式贴到药丸右沿外一点点（'+' 是固定宽度的小按钮）
        self.log_warning(f"专注药丸读到「{s}」但没有「+」框 → 按药丸右沿推算点击点")
        return (int(t.x + t.width + self.width * 0.010),
                int(t.y + t.height / 2))

    def in_stamina_item_detail(self, texts):
        """是不是「专注恢复」页里的**道具详情层**（已点开某一瓶饮料）？

        实测帧 `logs/debug/1104-190912_loop60`（1549x871）：
        `道具详情` + `专注能量饮料拥有：22` + `使用后可获得30专注。` + `拥有：22`
        + `1/22`（数量）+ **`使用道具`**（确认按钮）。

        这一层必须点「使用道具」才真的喝下去；点卡上的「使用」只是打开它。
        """
        return self.match_text(texts, labels.STAMINA_ITEM_DETAIL) is not None

    def stamina_recover_close_point(self, texts):
        """恢复页右上角 X 的点击点：优先用 OCR 到的「X」框，返回 (x, y) 或 None。

        为什么不能只用固定坐标：`Defs.STAMINA_RECOVER_CLOSE = (0.942, 0.157)` 在
        1549x871 上落到 (1459,136)，而实测 X 框中心是 (1448,105) —— y 偏了 31px，
        点空的 30 次全都没关上这一页（2026-11-04 死循环事故的最后一环）。
        """
        for t in texts:
            name = (t.name or "").strip().upper()
            if name not in ("X", "×"):
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if cx >= 0.80 and cy <= 0.20:                 # 只认右上角那个 X
                return int(t.x + t.width / 2), int(t.y + t.height / 2)
        return None

    def read_stamina_recover_options(self, texts):
        """「专注恢复」页的三张卡 → `[{title, gain, owned, use, forbidden}]`。

        纯识别，不选：选哪张由 `handlers/stamina.py` 决定。
        每张卡横向落在「标题/说明」列（x 左侧）→「按钮」列（x 右侧），
        所以按 **y 带** 把同一行的文字归组，再取带内最右那个按钮框。

        `forbidden=True` 的判据是**两条独立事实**，任一成立就算：
          1. 标题里出现「钻石」（钻石购买）；
          2. 按钮框的文字**不是**整词「使用」（钻石行是图标 + 价格数字）。
        用户口径：**禁止使用钻石恢复专注**，所以这一行连"候选"都不进，
        连日志里都要显式写出来（方便复盘时确认脚本确实看见了、也确实没点）。
        """
        band = 0.055                                  # 卡片内文字的竖向容差（画面比例）
        rows = []
        for title in texts:
            name = title.name.strip()
            if not name:
                continue
            if (labels.STAMINA_RECOVER_TITLE not in name
                    and not any(w in name for w in labels.STAMINA_RECOVER_FORBIDDEN)):
                continue
            cy = (title.y + title.height / 2) / self.height
            same = [t for t in texts
                    if abs((t.y + t.height / 2) / self.height - cy) <= band]
            gain, owned, use, price = None, None, None, None
            for t in same:
                s = t.name.strip()
                m = labels.STAMINA_GAIN_RE.search(s)
                if m and gain is None:
                    gain = int(m.group(1))
                    continue
                m = labels.STAMINA_OWNED_RE.search(s)
                if m and owned is None:
                    owned = int(m.group(1))
                    continue
                if s == "使用" and t.x > title.x + title.width * 0.5:
                    use = t
                    continue
                n = labels.norm_digits(s)
                if n and 1 <= len(n) <= 3 and t.x > title.x + title.width * 0.5:
                    price = int(n)                    # 钻石价格（只有付费行才有）
            forbidden = any(w in name for w in labels.STAMINA_RECOVER_FORBIDDEN)
            if price is not None and use is None:
                forbidden = True                      # 价格数字 = 付费按钮，不是「使用」
            rows.append({"title": name, "gain": gain, "owned": owned,
                         "use": use, "price": price, "forbidden": forbidden,
                         "box": title})
        rows.sort(key=lambda r: (r["gain"] is None, r["gain"] or 0))
        return rows

    def read_training_score(self, texts):
        """一局结束的「训练评分」弹层 → `(评分, 评级)`，不是这一页返回 `(None, None)`。

        实测（2026-11-04 20:53:21，`logs/mcp/a0e2b1ea…/run.log`）：

            训练评分  7728  SS  点击屏幕继续

        `7728` 就是**这个球员这一局的训练评分**（个人分），不是「本周总结」页那种
        全队评分（那个会从 7708 滚到 10485，不能当判据）。
        """
        if self.match_text(texts, labels.TRAINING_SCORE_MARKS) is None:
            return None, None
        score, rating = None, None
        for t in texts:
            s = labels.norm_digits(
                (t.name or "").strip().replace(",", "").replace(" ", ""))
            if score is None and s \
                    and labels.SQUAD_SCORE_MIN <= int(s) <= labels.SQUAD_SCORE_MAX:
                score = int(s)
                continue
            if rating is None and labels.TRAINING_RATING_RE.match((t.name or "").strip()):
                rating = t.name.strip()
        return score, rating

    def read_training_multiplier(self, texts):
        """加成页的倍率（`510%`，或 `510` 与 `%` 拆成两个框）→ int，读不准 None。

        只在出现 `Bonus` 标记的帧上认；范围 100~999。4 位（`1309` 这种粘连）
        或缺位的数字直接判失败 —— 门槛是 500%，记错比漏记更糟。
        shortcut: 只用整帧 OCR，漏读就跳过；实跑漏得多再裁左半屏放大重读。
        """
        bonus = self.match_text(texts, "Bonus")
        if bonus is None:
            return None
        best = None
        for t in texts:
            m = re.fullmatch(r"(\d{2,3})\s*[%％]", (t.name or "").strip())
            if not m:
                continue
            value = int(m.group(1))
            if not 100 <= value <= 999:
                continue
            d = abs((t.y + t.height / 2) - (bonus.y + bonus.height / 2))
            if best is None or d < best[0]:
                best = (d, value)
        if best is not None:
            return best[1]
        for pct in (t for t in texts if (t.name or "").strip() in ("%", "％")):
            for t in texts:
                m = re.fullmatch(r"(\d{2,3})", (t.name or "").strip())
                if not m:
                    continue
                h = max(t.height, pct.height, 1)
                if abs((t.y + t.height / 2) - (pct.y + pct.height / 2)) > h * 0.6:
                    continue
                if not 0 <= pct.x - (t.x + t.width) <= h * 2:
                    continue
                value = int(m.group(1))
                if 100 <= value <= 999:
                    return value
        return None

    def read_squad_ratings(self, texts):
        """「恭喜获得 / 训练奖励」页 → `{位置: 评分}`（读不到就是空 dict）。

        用户 2026-11-04 口径：刷到目标分的达标判据就是**这一页的球员评分**。
        这一页只列五个位置（控卫/分卫/小前/大前/中锋）+ 评级 + 四位数评分，
        **没有名字**，所以按「位置词与评分数字的横向最近」配对，
        再由调用方用 `roster.position_by_name()` 把队长换成位置。

        实测帧 `docs/shots/2026-10-27-register-1.png`（1307x735）：
        `4822 (0.219) / 3028 (0.336) / 3025 (0.450) / 2915 (0.565) / 2917 (0.679)`，
        位置词 cy≈0.60、评分 cy≈0.64 → 都在 `SQUAD_SECTION_BAND` 里。
        评级字母（A+/B/S+）**不参与**配对，只留着打日志。
        """
        y1, y2 = labels.SQUAD_SECTION_BAND

        def cy_of(t):
            return (t.y + t.height / 2) / self.height

        def cx_of(t):
            return (t.x + t.width / 2) / self.width

        band = [t for t in texts if y1 <= cy_of(t) <= y2]
        scores, positions, ratings = [], [], []
        for t in band:
            s = t.name.strip()
            if s in labels.SQUAD_POSITIONS:
                # 位置词先判（精确匹配），避免「中锋5937」这种黏连框被当成评分
                positions.append((cx_of(t), s))
                continue
            m = labels.SQUAD_SCORE_RE.search(s)
            if m and labels.SQUAD_SCORE_MIN <= int(m.group(1)) <= labels.SQUAD_SCORE_MAX:
                # 2026-11-14 实跑：OCR 会把评分和相邻文字黏在一起
                # （`7929箱`、`中锋5937`），旧写法要求整框 `isdigit()`，
                # 这两列直接丢了 → 只读到 3/5 个位置，队长评分读到 None、
                # 达标判断永远「未达标」（logs/1114-230254_野上泷 第 1 局）。
                scores.append((cx_of(t), int(m.group(1))))
            elif labels.SQUAD_RATING_RE.match(s):
                ratings.append((cx_of(t), s))
        if not scores or not positions:
            return {}
        # 每一列的实际版式（实测 register-1.png）：**评级字母在评分正上方**、
        # **位置名词在评级右边约 0.075w**、评分在下面。所以先按「位置→最近的评分」
        # 配对会错一整列（位置整体右移 0.075，正好够跳到下一列去）。
        # 正确做法：以评分为锚，取「右边 0～0.12w 内最近的那个位置词」。
        out = {}
        for sx, value in scores:
            right = [(px - sx, name) for px, name in positions
                     if -0.02 <= px - sx <= 0.12]
            if right:
                out.setdefault(min(right)[1], value)
                continue
            px, name = min(positions, key=lambda p: abs(p[0] - sx))
            if abs(px - sx) <= 0.12:            # 兜底：位置词落在评分左边
                out.setdefault(name, value)
        if out and ratings:
            self.log_debug(f"球队评分：{out}（评级 {[r[1] for r in ratings]}）")
        return out

    # ---------- 商店卡片：整帧 OCR + 卡片矩形归属（2026-12-20 实装） ----------
    # 2026-12-20 用户口径：先找卡片外框矩形，再把 OCR 文字框按中心落入归属；
    # 卡内按相对位置/内容分 名称 / 剩余·售罄 / 价格；第 7 个露头商品（被底栏裁切）
    # 单独排除。旧的「价格往上找同列名称」逻辑留作无卡片帧兜底。
    SHOP_CARD_SIZE = (0.085, 0.19, 0.19, 0.36)
    SHOP_CARD_ASPECT = (0.80, 1.75)
    SHOP_CARD_MIN_COUNT = 4

    def shop_card_rects(self):
        """在左侧货架区用 Canny 轮廓找卡片外框，返回按行/列排序的矩形列表。"""
        frame = getattr(self, "frame", None)
        if frame is None or not hasattr(frame, "shape"):
            return []
        height, width = frame.shape[:2]
        if height <= 0 or width <= 0:
            return []
        try:
            if not np.any(frame):
                return []                     # 测试黑帧 / 无画面
        except Exception:
            return []
        x0, x1 = int(0.11 * width), int(0.62 * width)
        y0, y1 = int(0.18 * height), int(0.86 * height)
        if x1 <= x0 or y1 <= y0:
            return []
        roi = frame[y0:y1, x0:x1]
        try:
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            edges = cv2.dilate(cv2.Canny(gray, 30, 90),
                               np.ones((3, 3), np.uint8), iterations=1)
            contours, _ = cv2.findContours(edges, cv2.RETR_LIST,
                                            cv2.CHAIN_APPROX_SIMPLE)
        except Exception:
            return []
        min_w, max_w, min_h, max_h = self.SHOP_CARD_SIZE
        aspect_lo, aspect_hi = self.SHOP_CARD_ASPECT
        raw = []
        for contour in contours:
            x, y, w, h = cv2.boundingRect(contour)
            rx, ry = x + x0, y + y0
            if not (min_w * width <= w <= max_w * width):
                continue
            if not (min_h * height <= h <= max_h * height):
                continue
            if not (aspect_lo <= h / max(w, 1) <= aspect_hi):
                continue
            raw.append((rx, ry, w, h))
        raw = sorted(set(raw), key=lambda r: r[2] * r[3], reverse=True)
        out = []
        for rect in raw:
            rx, ry, rw, rh = rect
            keep = True
            for qx, qy, qw, qh in out:
                ix = max(0, min(rx + rw, qx + qw) - max(rx, qx))
                iy = max(0, min(ry + rh, qy + qh) - max(ry, qy))
                if ix * iy / max(1, min(rw * rh, qw * qh)) > 0.5:
                    keep = False
                    break
            if keep:
                out.append(rect)
        out.sort(key=lambda r: (min(1, int(((r[1] + r[3] / 2) / height) * 2)),
                                r[0]))
        return out

    @staticmethod
    def _shop_split_price_digits(token):
        """把卡面上的原价+现价拆开（2026-12-24 新版商店）。

        新版卡面同时显示原价（划线）和现价，OCR 常粘成一个数字：
        「3020」= 30/20、「6050」= 60/50、「10090」= 100/90。拆出来按
        左→右顺序返回 [原价, 现价]；拆不成（单价格）返回 [价格]。
        """
        token = str(token or "").strip()
        if not token or not token.isdecimal():
            return []
        n = len(token)
        pairs = []
        if n == 4:
            pairs = [2]
        elif n == 5:
            pairs = [3, 2]
        elif n == 6:
            pairs = [3]
        for cut in pairs:
            a, b = int(token[:cut]), int(token[cut:])
            if 1 <= a <= 999 and 1 <= b <= 999 and b <= a:
                return [a, b]
        value = int(token)
        return [value] if 0 <= value <= 9999 else []

    @classmethod
    def _shop_price_values(cls, text):
        """商品价格框文字 → 数字列表（多个 = 原价在前、现价在后）。"""
        s = (text or "").strip()
        if s in ("免费", "免费！", "免费!"):
            return [0]
        for circ, digit in labels.CIRCLED_DIGITS.items():
            s = s.replace(circ, digit)
        s = "".join(s.split())
        if not s or not s.isdecimal():
            return []
        return cls._shop_split_price_digits(s)

    @classmethod
    def _shop_parse_price(cls, text):
        """价格框 → 当前售价；多价格取最后一个（现价）。"""
        values = cls._shop_price_values(text)
        return values[-1] if values else None

    def _shop_box_role(self, text):
        s = (text or "").strip()
        if "售罄" in s or "售磬" in s:
            return "sold"
        if "剩余" in s:
            return "stock"
        if self._shop_price_values(s):
            return "price"
        if s in ("+", "++", "＋", "＋＋"):
            return "suffix"
        return "text"

    @staticmethod
    def _shop_has_cjk(text):
        return any("\u4e00" <= ch <= "\u9fff" for ch in (text or ""))

    def _shop_assign_card(self, rect, texts, height):
        """把落在卡片矩形内的文字框归位，返回卡片字段字典。"""
        rx, ry, rw, rh = rect
        inside = []
        for t in texts or []:
            cx = t.x + t.width / 2
            cy = t.y + t.height / 2
            if (rx - 2 <= cx <= rx + rw + 2
                    and ry - 2 <= cy <= ry + rh + 2):
                inside.append(t)
        inside.sort(key=lambda t: (t.y + t.height / 2, t.x))
        name_box = None
        price_box = None
        stock_box = None
        sold_box = None
        suffix_boxes = []
        other_boxes = []
        price_boxes = []
        stock_boxes = []
        sold_boxes = []
        name_candidates = []
        restocked = False

        for t in inside:
            rel_y = ((t.y + t.height / 2) - ry) / max(rh, 1)
            role = self._shop_box_role(t.name)
            if role == "sold":
                sold_boxes.append(t)
            elif role == "stock":
                stock_boxes.append(t)
            elif role == "suffix":
                suffix_boxes.append(t)
            elif role == "price":
                # 价格只在卡片下部；卡内上方多出来的数字不当价格
                if rel_y >= 0.70:
                    price_boxes.append(t)
                else:
                    other_boxes.append(t)
            else:
                s = (t.name or "").strip()
                if s == "补给":
                    # 丰收盛典补货：卡片旁冒出独立「补给」徽标，不能当商品名；
                    # 商品名本身可以含「补给」（神秘补给箱）不能整串拦掉
                    restocked = True
                    other_boxes.append(t)
                elif (rel_y <= 0.45 and 2 <= len(s) <= 12
                        and self._shop_has_cjk(s)
                        and t.height <= rh * 0.22
                        and not any(k in s for k in self.SHOP_NON_ITEM_WORDS)
                        and not any(k in s for k in labels.SHOP_BANNER_TEXTS)):
                    name_candidates.append(t)
                else:
                    other_boxes.append(t)

        if sold_boxes:
            sold_box = min(sold_boxes, key=lambda t: t.y)
            other_boxes.extend(t for t in sold_boxes if t is not sold_box)
        if stock_boxes:
            stock_box = min(stock_boxes, key=lambda t: t.y)
            other_boxes.extend(t for t in stock_boxes if t is not stock_box)
        if price_boxes:
            # 新版卡面：原价（划线）+ 现价共两个价格框（如 40 / 30），或 OCR 粘成一个；
            # 按 x 从左到右收集，取最后一个数字 = 现价。
            ordered_prices = sorted(price_boxes, key=lambda t: (t.x + t.width / 2, t.y))
            price_box = max(price_boxes, key=lambda t: t.y)
            other_boxes.extend(t for t in price_boxes if t is not price_box)
        else:
            ordered_prices = []
        if name_candidates:
            name_box = min(name_candidates, key=lambda t: t.y)
            other_boxes.extend(t for t in name_candidates if t is not name_box)

        name = name_box.name.strip() if name_box is not None else None
        if (name is not None and len(name) > 2
                and (name.startswith("补给") or name.endswith("补给"))):
            restocked = True
            name = (name[2:].strip() if name.startswith("补给")
                    else name[:-2].strip())
        if name_box is not None and suffix_boxes:
            same_line = [
                t for t in suffix_boxes
                if abs((t.y + t.height / 2)
                       - (name_box.y + name_box.height / 2)) <= 0.06 * height
                and t.x + t.width / 2 >= name_box.x]
            if same_line:
                chosen = max(same_line, key=lambda t: t.x)
                name = name + chosen.name.strip()
                other_boxes.extend(t for t in suffix_boxes if t is not chosen)
            else:
                other_boxes.extend(suffix_boxes)
        elif suffix_boxes:
            other_boxes.extend(suffix_boxes)

        price_values = []
        for pb in ordered_prices:
            price_values.extend(self._shop_price_values(pb.name))
        price = price_values[-1] if price_values else None
        orig_price = price_values[-2] if len(price_values) >= 2 else None
        price_backfilled = False
        if price is None and name and sold_box is None:
            base = name.rstrip("+＋ ")
            cash = SHOP_ITEMS.get(name) or SHOP_ITEMS.get(base)
            if cash is not None and cash[0] == "cash":
                price = cash[1]
                price_backfilled = True
            elif codex.is_free(name):
                price = 0
                price_backfilled = True

        stock = None
        if stock_box is not None:
            m = re.search(r"\d+", stock_box.name)
            if m:
                stock = int(m.group(0))
        sold = sold_box is not None or stock == 0
        complete = bool(name) and (price is not None or sold)

        quality, hue, sat = "未知", -1, -1
        if name_box is not None:
            qprice = price_box
            if qprice is None:
                qprice = Box(x=rx + int(rw * 0.45), y=ry + rh - 34,
                             width=24, height=24, name="")
            try:
                quality, hue, sat = self.card_quality(name_box, qprice)
            except Exception:
                quality, hue, sat = "其他", -1, -1
        if name_box is not None:
            x = int(name_box.x + name_box.width / 2)
            if price_box is not None:
                y = int((name_box.y + name_box.height / 2 + price_box.y) / 2)
            else:
                y = int(name_box.y + name_box.height / 2)
        else:
            x = int(rx + rw / 2)
            y = int(ry + rh / 2)
        return {
            "rect": [rx, ry, rw, rh],
            "name": name,
            "price": price,
            "orig_price": orig_price,
            "quality": quality,
            "hue": hue,
            "sat": sat,
            "stock": stock,
            "sold_out": bool(sold),
            "complete": bool(complete),
            "x": x,
            "y": y,
            "price_backfilled": price_backfilled,
            "restocked": bool(restocked),
            "needs_detail": False,
            "name_box": name_box,
            "price_box": price_box,
            "stock_box": stock_box,
            "sold_box": sold_box,
            "other_boxes": other_boxes,
        }

    # 不属于商品名的界面/活动文字（网格补洞时不能当成卡片名依据）
    # 不能写「神秘 / 补给」这种子串：会误伤商品名「神秘补给箱」；徽标只认整词。
    SHOP_NON_ITEM_WORDS = ("时间", "商店", "剩余", "售罄", "售磬", "折扣",
                           "欢迎", "赠品", "福利", "补货", "能力详情",
                           # 2026-12-25 实拍：雪原卡面/详情美术字，不是商品名
                           "效果激增", "效果提升", "道具升级", "全部器材",
                           "熟练度", "随机", "获得", "购买并使用")

    def _shop_fill_grid_rects(self, rects, texts):
        """新版商店（2026-12-24）：高亮/遮挡卡片可能检不出外框，按网格+OCR 名字补回。"""
        if not rects or not texts:
            return rects
        width, height = self.width, self.height
        widths = sorted(r[2] for r in rects)
        heights = sorted(r[3] for r in rects)
        w = int(widths[len(widths) // 2])
        h = int(heights[len(heights) // 2])
        xs = sorted({r[0] for r in rects})
        ys = sorted({r[1] for r in rects})
        step_x = (int((xs[-1] - xs[0]) / max(1, len(xs) - 1))
                  if len(xs) >= 2 else w + 20)
        step_y = (int((ys[-1] - ys[0]) / max(1, len(ys) - 1))
                  if len(ys) >= 2 else h + 8)
        cand_x = list(xs)
        x = xs[0] - step_x
        while x >= int(width * 0.10) - 10:
            cand_x.insert(0, x)
            x -= step_x
        x = xs[-1] + step_x
        while x + w <= int(width * 0.62) + 10:
            cand_x.append(x)
            x += step_x
        cand_y = list(ys)
        y = ys[0] - step_y
        if y >= int(height * 0.18) - 10:
            cand_y.insert(0, y)
        y = ys[-1] + step_y
        if y + h <= int(height * 0.88):
            cand_y.append(y)

        def inside(t, rect):
            cx, cy = t.x + t.width / 2, t.y + t.height / 2
            return rect[0] <= cx <= rect[0] + rect[2] and rect[1] <= cy <= rect[1] + rect[3]

        names = []
        for t in texts:
            s = (t.name or "").strip()
            if not (2 <= len(s) <= 12 and self._shop_has_cjk(s)):
                continue
            if t.height > h * 0.22:     # 卡面大字特效（效果激增/效果提升）不是卡名
                continue
            if s in ("补给", "神秘"):
                continue
            if s.startswith("补给") or s.endswith("补给"):
                continue
            if any(w0 in s for w0 in self.SHOP_NON_ITEM_WORDS):
                continue
            if any(w0 in s for w0 in labels.SHOP_BANNER_TEXTS):
                continue
            if any(inside(t, r) for r in rects):
                continue
            names.append(t)
        out = list(rects)
        for cy in cand_y:
            for cx in cand_x:
                if cy + h > int(height * 0.88) or cx + w > int(width * 0.66):
                    continue
                cand = (cx, cy, w, h)
                if any(max(0, min(cx + w, r[0] + r[2]) - max(cx, r[0]))
                       * max(0, min(cy + h, r[1] + r[3]) - max(cy, r[1]))
                       / max(1, min(w * h, r[2] * r[3])) > 0.5 for r in out):
                    continue
                if any(inside(t, cand) for t in names):
                    out.append(cand)
        return out

    def _shop_banners(self, texts):
        """左侧货架区上盖住卡片的活动横幅文字（丰收盛典等）。"""
        out = []
        for t in texts or []:
            s = (t.name or "").strip()
            if not s or not any(w in s for w in labels.SHOP_BANNER_TEXTS):
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if 0.11 <= cx <= 0.62 and 0.18 <= cy <= 0.86:
                out.append(s)
        return tuple(sorted(out))

    def _shop_banner_over(self, texts):
        """活动横幅是否盖住左侧货架区（被盖住的卡名 OCR 会只剩残字）。"""
        return bool(self._shop_banners(texts))

    @staticmethod
    def _shop_rect_overlap(a, b):
        """两个卡片矩形的交叠占小矩形面积比（>0.5 = 同一卡位的重复检出）。"""
        if not a or not b:
            return 0.0
        inter = (max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
                 * max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])))
        return inter / max(1, min(a[2] * a[3], b[2] * b[3]))

    def _shop_price_above_tier(self, card):
        """卡面价高于图鉴该名档位价，或卡面价 >= 200 → 点详情二次确认。

        2027-01-01 主人指定：卡面价格 >= 200 一律去详情二次确认（图鉴正常档位最高
        150 元；划线原价 20/30 与现价粘连会读成 200/300，进详情按购买条实付价纠正）。
        """
        price = card.get("price")
        if price is not None and price >= 200:
            return True
        name = (card.get("name") or "").strip()
        ref = card.get("orig_price")
        if ref is None:
            ref = card.get("price")
        if not name or ref is None:
            return False
        item = codex.lookup(name)
        if not item or item.get("source") != "shop":
            return False
        entry = SHOP_ITEMS.get(item.get("name") or name) or SHOP_ITEMS.get(name)
        try:
            base = (int(entry[1]) if entry is not None
                    else int(item.get("base_value")))
        except (TypeError, ValueError):
            return False
        return base > 0 and ref > base

    def _shop_free_price_mismatch(self, card):
        """图鉴登记的 0 元免费品，卡面却读到非 0 价格 → 同名升级款被截断
        （超·白神特制饮料卡面显示「白神特制饮料」30 元）或 OCR 误读；
        标 needs_detail 点详情二次确认标题/价格。"""
        name = (card.get("name") or "").strip()
        price = card.get("price")
        return bool(name and price not in (None, 0) and codex.is_free(name))

    def shop_cards_parse(self, texts):
        """整帧 OCR → 卡片归属结果（items 给购买，complete 给完整性门禁）。"""
        frame = getattr(self, "frame", None)
        has_frame = bool(frame is not None and getattr(frame, "shape", None)
                         is not None and np.any(frame))
        rects = self.shop_card_rects() if has_frame else []
        if rects:
            rects = self._shop_fill_grid_rects(rects, texts)
        if not rects:
            # 无卡片（黑帧测试夹具 / 检测失败）：由 read_shop_items 走旧文本兜底。
            # 有真实画面但没找到卡片时标不完整，交给 handler 等下一拍。
            return {
                "legacy": True,
                "complete": not has_frame,
                "banner_over": self._shop_banner_over(texts),
                "banners": self._shop_banners(texts),
                "cards": [],
                "items": [],
                "clipped": [],
                "unassigned": [],
                "suspicious": [],
                "duplicate": False,
            }
        height = frame.shape[0]
        width = frame.shape[1]
        cards = [self._shop_assign_card(r, texts, height) for r in rects]
        assigned = set()
        for card in cards:
            for key in ("name_box", "price_box", "stock_box", "sold_box"):
                t = card.get(key)
                if t is not None:
                    assigned.add((t.name, (t.x, t.y, t.width, t.height)))
            for t in card.get("other_boxes") or []:
                assigned.add((t.name, (t.x, t.y, t.width, t.height)))
        unassigned = []
        suspicious = []
        clipped = []
        rows = {min(1, int(((c["rect"][1] + c["rect"][3] / 2) / height) * 2))
                for c in cards}
        last_bottom = max(c["rect"][1] + c["rect"][3] for c in cards)
        first_top = min(c["rect"][1] for c in cards)
        can_clip = 0 in rows and 1 in rows
        for t in texts or []:
            cx = (t.x + t.width / 2) / width
            cy = (t.y + t.height / 2) / height
            if not (0.11 <= cx <= 0.62 and 0.18 <= cy <= 0.86):
                continue
            if (t.name, (t.x, t.y, t.width, t.height)) in assigned:
                continue
            # 滚到下一屏时顶部会残留上一排被裁掉的价格/库存数字；
            # 它们在第一排卡片框上方，不是本屏卡片，忽略而不是判不完整。
            if t.y + t.height <= first_top + 1:
                clipped.append({"text": t.name,
                                "box": [t.x, t.y, t.width, t.height]})
                continue
            if can_clip and last_bottom < cy * height <= last_bottom + 0.06 * height:
                clipped.append({"text": t.name,
                                "box": [t.x, t.y, t.width, t.height]})
                continue
            unassigned.append(t)
            if self._shop_box_role(t.name) in ("stock", "sold", "price"):
                suspicious.append(t)
        # 2026-12-25：同一卡位重复检出（补货动画/检测重影）才去重，并标不完整等下一拍。
        # 2026-12-26 实拍：同帧不同卡位同名不是重影，是 OCR 撞名（「特调专属饮料++」
        # 与「特调专属饮料+」丢后缀读成同名）；按名字去重会吞掉其中一张（100 紫那张
        # 从列表消失）。两张都保留并标 needs_detail，交由 handle_shop 点详情区分。
        unique_cards, duplicate = [], False
        for c in cards:
            same_slot = next(
                (prev for prev in unique_cards
                 if self._shop_rect_overlap(prev.get("rect"), c.get("rect")) > 0.5),
                None)
            if same_slot is not None:
                duplicate = True
                if ((c.get("complete") and not same_slot.get("complete"))
                        or (c.get("price") is not None
                            and same_slot.get("price") is None)):
                    unique_cards[unique_cards.index(same_slot)] = c
                continue
            unique_cards.append(c)
        by_name = {}
        for c in unique_cards:
            nm = (c.get("name") or "").strip()
            if nm:
                by_name.setdefault(nm, []).append(c)
        for group in by_name.values():
            if len(group) > 1:
                for c in group:
                    c["collision"] = True
                    c["needs_detail"] = True
        for c in unique_cards:
            if (self._shop_price_above_tier(c)
                    or self._shop_free_price_mismatch(c)):
                c["needs_detail"] = True
        complete = (len(unique_cards) >= self.SHOP_CARD_MIN_COUNT
                    and all(c["complete"] for c in unique_cards)
                    and not suspicious and not duplicate)
        items = []
        for c in unique_cards:
            if c["complete"] and not c["sold_out"] and not c.get("needs_detail"):
                items.append({
                    "name": c["name"],
                    "price": c["price"],
                    "quality": c["quality"],
                    "hue": c["hue"],
                    "sat": c["sat"],
                    "x": c["x"],
                    "y": c["y"],
                    "sold_out": False,
                    "stock": c["stock"],
                    "restocked": c.get("restocked", False),
                })
        return {
            "legacy": False,
            "complete": bool(complete),
            "banner_over": self._shop_banner_over(texts),
            "banners": self._shop_banners(texts),
            "cards": unique_cards,
            "items": items,
            "clipped": clipped,
            "unassigned": unassigned,
            "suspicious": suspicious,
            "duplicate": bool(duplicate),
        }

    def read_shop_items(self, texts):
        """解析商店左侧在售商品（新：卡片矩形归属；无卡片帧走旧文本兜底）。"""
        info = self.shop_cards_parse(texts)
        self._shop_parse = info
        if info.get("legacy"):
            return self.read_shop_items_by_text(texts)
        return info["items"]

    def read_shop_items_by_text(self, texts):
        """旧版按距离配对的商店商品解析（卡片检测失败时的兜底）。

        解析商店左侧商品：名称 + 价格 + 卡片中心点击坐标。

        区域是**按实测网格**留的，不是按商品件数写死的：
        第二行价格实测 y≈0.746，旧上限 0.75 只剩 4px 余量，
        布局抖一下（换分辨率、强化加格子）第二行就整行消失 → 静默不买。

        2026-11-05：价格数字过 `labels.norm_digits` —— 商店第二行的价格「10」
        被 OCR 读成「①0」，`'①0'.isdigit()` 是 True 但 `int()` 抛 ValueError，
        handle_shop 每拍异常（被 flow 吞掉）→ 商店页永远推不动，任务原地停住
        （用户：「怎么停住了」）。
        """
        prices = []
        for t in texts:
            s = t.name.strip()
            # 免费商品（白神时久：每天多一件 0 元商品）：卡上是「0」或「免费」。
            # 旧判据要求 1~9999，正好把 0 元商品整件丢掉（2026-10-29 用户指出）。
            # 2026-11-05：价格要过 norm_digits —— '①0'.isdigit() 是 True 但
            # int() 抛 ValueError（商店第二行价格 10 被 OCR 读成 ①0），
            # 旧代码直接在这里炸，商店一拍都推进不了。
            if s in ("免费", "免费！", "免费!"):
                price = 0
            else:
                cleaned = labels.norm_digits(s)
                if cleaned is None or not (0 <= int(cleaned) <= 9999):
                    continue
                price = int(cleaned)
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            # 上限 0.82：覆盖第二行价格（0.746）并留 0.07 余量；
            # 底部「上新时间」在 0.93 附近，不会被吃进来。
            if 0.15 <= cx <= 0.58 and 0.38 <= cy <= 0.82:
                prices.append((price, t))

        # 卡名、售罄标签、剩余数量都按**列**收集：商品卡纵向依次是
        # 名字（0.277/0.543）→ 剩余：N → 价格位（0.479/0.746）。
        # 售罄时价格位是「已售罄」，没有价格数字 —— 旧版只看价格，
        # 售罄卡直接消失；补件逻辑又按名字把 0 元现金补回来（2026-11-28
        # 实跑：已售罄的「老板的馈赠」被补成 0 元，每拍优先点它，实际点
        # 购买条买走的是右侧停着的上一件）。
        names, sold, stock = [], [], []
        for t in texts:
            s = t.name.strip()
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (0.15 <= cx <= 0.58 and 0.18 <= cy <= 0.82):
                continue
            if "售罄" in s or "售磬" in s:
                sold.append(t)
                continue
            if "剩余" in s:
                stock.append(t)
                continue
            if cy > 0.62:
                continue
            if "时间" in s or "商店" in s:
                continue
            if any(k in s for k in labels.SHOP_BANNER_TEXTS) or s.endswith(("！", "!")):
                continue
            if not (2 <= len(s) <= 12):
                continue
            if not any("\u4e00" <= ch <= "\u9fff" for ch in s):
                continue
            names.append(t)
        states = {id(n): self.shop_card_state(n, sold, stock) for n in names}

        items = []
        for price, pt in prices:
            px = pt.x + pt.width / 2
            near = [n for n in names
                    if n.y + n.height / 2 < pt.y + pt.height / 2
                    and abs((n.x + n.width / 2) - px) < self.width * 0.10]
            if not near:
                continue
            # 商品名在**价格正上方固定距离**处（SHOP_NAME_ABOVE_PRICE）：
            # 第一行名 cy=0.277/价 0.479，第二行名 cy=0.543/价 0.746，
            # 相对距离都≈0.20；卡内图标上的字只低 0.067，靠距离排除。
            # 2026-11-14 实跑「大乐透」的图标字被读成「大乐边」（置信度 0.78），
            # 旧判据（取 y 最大）正好选中那个模糊框 → 名字对不上 →
            # 详情标题校验失败 → 这张 60 币的现金类白丢。
            pc_y = (pt.y + pt.height / 2) / self.height
            title_row = [n for n in near
                         if self.SHOP_NAME_ABOVE_PRICE[0] <=
                         pc_y - (n.y + n.height / 2) / self.height <=
                         self.SHOP_NAME_ABOVE_PRICE[1]]
            if title_row:
                name = min(title_row, key=lambda n: n.y)
            else:
                # 卡名行没读到（淡入/被裁）→ 退回同列最靠上的框
                name = min(near, key=lambda n: n.y)
            quality, qh, qs = self.card_quality(name, pt)
            sold_out, stock_n = states[id(name)]
            item_name = name.name.strip()
            items.append({
                "name": item_name,
                "price": price,
                "quality": quality,
                "hue": qh,
                "sat": qs,
                # 点名称和价格之间的卡片图，避免点到价格/数量
                "x": int(name.x + name.width / 2),
                "y": int((name.y + name.height / 2 + pt.y) / 2),
                "sold_out": sold_out,
                "stock": stock_n,
            })
        # 0 元现金类（老板的馈赠 / 大乐透）：价格是极小的「0」，OCR 偶尔读不到，
        # 整件就会丢掉 —— 2026-11-20 18:59 实跑：先买了 130 金卡，下一拍才看到
        # 「老板的馈赠」。名字读到了、只是没配上价格的，按表价补一件。
        priced = {i["name"] for i in items}
        for n in names:
            s = n.name.strip()
            if s in priced or s not in SHOP_ITEMS:
                continue
            if states[id(n)][0]:
                continue                    # 已售罄：名字读到了也不能按表价补件
            cat, price, _val = SHOP_ITEMS[s]
            if cat != "cash":
                continue
            priced.add(s)
            items.append({
                "name": s,
                "price": price,
                # 现金类不看品质；没有价格框也没法采样，按「其他」记日志
                "quality": "其他", "hue": -1, "sat": -1,
                "x": int(n.x + n.width / 2),
                "y": int(n.y + n.height / 2),
            })
        # 售罄卡不进 items：下游（读详情 / pick / 购买）只处理在售商品。
        items = [i for i in items if not i.get("sold_out")]
        if len(items) > self.SHOP_MAX_ITEMS:
            # 超容量说明布局变了（强化又加格子？）——不做截断，截断可能把最贵的丢掉，
            # 但必须喊一声，否则就是静默少买/买错。
            self.log_warning(
                f"商店解析出 {len(items)} 件商品，超过 {self.SHOP_COLS}x{self.SHOP_ROWS} "
                f"网格容量 {self.SHOP_MAX_ITEMS} 件，请补一张商店截图核区域")
        # 点卡读详情的顺序：**从上到下、从左到右**。原来直接按 OCR 检出顺序，
        # 鼠标东一下西一下（用户 2026-11-17 反馈）；OCR 顺序不保证空间顺序。
        # 2026-12-07 实跑：round(y/0.15h) 的桶边界（0.375h=308.6px）正压在
        # 第一行点击点上（y=308~310），OCR 框差 1px 就把 1→2→3 列点成
        # 3→1→2（clicks.jsonl）。改用网格行号分桶，边界落在两行正中（0.5h）。
        rows = max(1, int(self.SHOP_ROWS))
        items.sort(key=lambda i: (min(rows - 1, int(i["y"] / self.height * rows)),
                                  i["x"]))
        return items

    def shop_card_state(self, name_box, sold_boxes, stock_boxes):
        """商品卡状态：返回 (sold_out, stock)。

        「已售罄」和「剩余：N」都在卡名下方（价格位附近），只认同列、
        名字下方 0.30 屏高内的最近一个 —— 行距 0.266，不会串到下一行。
        `stock` 读不到数字时返回 None（未知），不要当 0 处理。
        """
        best = None
        nx = (name_box.x + name_box.width / 2) / self.width
        for box, sold in ([(b, True) for b in sold_boxes]
                          + [(b, False) for b in stock_boxes]):
            cx = (box.x + box.width / 2) / self.width
            if abs(cx - nx) > 0.10:
                continue
            dy = ((box.y + box.height / 2)
                  - (name_box.y + name_box.height / 2)) / self.height
            if 0 < dy <= 0.30 and (best is None or dy < best[0]):
                best = (dy, sold, box)
        if best is None:
            return None, None
        _dy, sold, box = best
        if sold:
            return True, 0
        m = re.search(r"\d+", box.name)
        n = int(m.group()) if m else None
        return (n == 0 if n is not None else None), n

    def card_quality(self, name_box, price_box):
        """读商品卡片的品质色（金 / 紫 / 蓝 / 其他）。

        实机（docs/shots/2026-10-26-shop.png）：卡片底色就是品质色 ——
        紫卡 HSL 偏紫（OpenCV H≈124~132、S≈40、V≈251），
        金卡是暖黄（H≈20~40、S 更高），蓝卡 H≈100~115。
        采样卡片的**左右两条内边**（避开中间图标和文字），取中位色相。

        2026-12-25 雪原商店实拍：冰封淡色玻璃把紫/金卡偏成淡蓝/青灰 ——
        紫卡 H 从 130~140 掉到 110 左右、V 从 248+ 降到 230；金卡 H 掉到
        87~90。旧阈值 `90<=H<115` 全判蓝，导致同一张卡相邻帧蓝/紫来回跳，
        买完 A 改买 B、回头又买 A。现按 V/S 区分冰冻偏移，正常阈值不变：
          - H 108~115、S>=60、V<=238 → 冰冻紫（正常蓝 H<=105）；
          - H 85~102、S<=55、V<=220 → 冰冻金；
          - S<34 的极淡卡（冰冻特调类）不判蓝，当「其他」（照买、排序靠后）。
        再按 (卡名, 现价) 记住见过的最高品质：冰冻只会读低，冲突时取高；
        0 元商品品质随机不缓存。
        """
        frame = self.frame
        if frame is None:
            return "其他", -1, -1
        h, w = frame.shape[:2]
        x1 = int(name_box.x - w * 0.015)
        x2 = int(name_box.x + name_box.width + w * 0.015)
        y1 = int(name_box.y - h * 0.02)
        y2 = int(price_box.y + price_box.height)
        x1, x2 = max(0, x1), min(w, x2)
        y1, y2 = max(0, y1), min(h, y2)
        if x2 - x1 < 20 or y2 - y1 < 40:
            return "其他", -1, -1

        band_y1 = y1 + int((y2 - y1) * 0.45)
        band_y2 = y2 - int((y2 - y1) * 0.15)
        # 2026-11-12：取样点往里收 —— 选中的卡片有一圈亮黄高亮框，旧版从
        # x1+4 起取，高亮色会被算进中位数：同一件「器材指导教程+」在一帧
        # 判「其他」、下一帧判「金」（logs/run.log 00:51:41 vs 00:52:28）。
        inset = max(6, int(w * 0.006))
        strips = [frame[band_y1:band_y2, x1 + inset:x1 + inset + 12],
                  frame[band_y1:band_y2, x2 - inset - 12:x2 - inset]]
        pixels = [s.reshape(-1, 3) for s in strips if s.size]
        if not pixels:
            return "其他", -1, -1
        pixels = np.concatenate(pixels)
        hsv = cv2.cvtColor(pixels.reshape(-1, 1, 3), cv2.COLOR_BGR2HSV).reshape(-1, 3)
        colored = (hsv[:, 1] >= 20) & (hsv[:, 2] >= 170)
        if colored.sum() < 40:
            return "其他", -1, -1
        hue = float(np.median(hsv[colored, 0]))
        sat = float(np.median(hsv[colored, 1]))
        val = float(np.median(hsv[colored, 2]))
        if 10 <= hue <= 45 and sat >= 55:
            quality = "金"
        elif 115 <= hue <= 155:
            quality = "紫"
        elif 108 <= hue < 115 and sat >= 60 and val <= 238:
            quality = "紫"                 # 冰冻紫（正常紫 130~140 掉到 H≈110）
        elif 85 <= hue < 102 and sat <= 55 and val <= 220:
            quality = "金"                 # 冰冻金（正常金 24 掉到 87~90）
        elif sat < 30:
            quality = "其他"               # 极淡冰冻卡：不判蓝（照买，排序靠后）
        elif 90 <= hue < 115:
            quality = "蓝"
        else:
            quality = "其他"
        quality = self._shop_quality_stable(name_box, price_box, quality)
        return quality, hue, sat

    def _shop_quality_stable(self, name_box, price_box, quality):
        """品质记忆：同名同价只往高档走，抵抗冰冻把紫/金读成蓝/其他。"""
        rank = {"蓝": 1, "紫": 2, "金": 3}
        pname = (getattr(name_box, "name", "") or "").strip()
        ptxt = (getattr(price_box, "name", "") or "").strip() \
            if price_box is not None else ""
        price_val = self._shop_parse_price(ptxt) if ptxt else None
        if not pname or price_val in (None, 0):
            return quality
        memo = getattr(self, "_shop_quality_memo", None)
        if not isinstance(memo, dict):
            memo = self._shop_quality_memo = {}
        key = (pname, price_val)
        prev = memo.get(key)
        if quality in rank:
            if prev in rank and rank[prev] > rank[quality]:
                return prev
            memo[key] = quality
            return quality
        if prev in rank:
            return prev
        return quality

    @staticmethod
    def is_stamina_clear(text):
        """这段文字是不是「清空精力」效果（而不是恢复精力）。

        只认 labels.GACHA_CLEAR_PHRASES 里写死的整句，不做「包含清空/包含精力」
        这种模糊匹配；方向判断复用 `is_stamina_recover_card`（恢复卡不是清空卡）。

        2026-12-15 实跑（第2周周六 130/130 满精力）：买了「体能专注」蓝卡，
        效果原文是「消耗所有精力，训练主力 / 获得体能+48 / 队友属性中幅提升」，
        体力清到 0。旧版按「获得 / 增加 / 提升」这些词排除，清空卡只要顺带加属性
        就被当成恢复卡放行（clear=False）→ 满精力也买。现在只看整句方向。

        2026-12-31 修：增强款把负面**抵消掉**时，卡面正文仍留着那句负面，
        但另有一行增强说明（「增强 | 不需消耗所有精力」）—— 两句矛盾，
        只看正文会把增强版认成清空卡（→ 被「精力 ≥ 30 不买」误拦，
        而增强版根本不消耗精力；实跑日志 1228-115758 复现）。
        所以**抵消说明优先**：说明里写了抵消什么，就不是那种负面。
        """
        s = (text or "").replace(" ", "").replace("　", "")
        if TrainingParsersMixin.is_stamina_recover_card(s):
            return False
        # 增强说明声明「抵消负面」→ 正文那句负面已经不作数了。
        if any(p in s for p in labels.GACHA_CLEAR_CANCELLED):
            return False
        return any(p in s for p in labels.GACHA_CLEAR_PHRASES)

    @staticmethod
    def stamina_recover(text):
        """从扭蛋效果文本里算这张卡**总共能补多少精力**。

        2026-10-27 用户截图（第6周周六 45/130，三选一）：
            精力恢复++  立刻恢复90精力，之后每天恢复30点，持续4天，队友属性大幅提升
            金卡 / 100 币 / 带队友
        拆成 90 + 30×4 = 210 点。当时它和「运控增加++」同为 141 分，
        max() 取第一个把恢复卡丢掉了 —— 所以恢复量必须进评分。

        只认「恢复N精力」「恢复N点」两种写法，并且先排除清空/消耗型
        （那是相反效果，见 `is_stamina_clear`）。
        """
        s = (text or "").replace(" ", "").replace("　", "")
        # 「每天恢复N点，持续D天」这种写法不带「精力」二字，也要认。
        if "精力" not in s and "每天恢复" not in s:
            return 0
        # 注意不能复用 GACHA_CLEAR_EXCLUDE：那份列表含「恢复」，是给「清空卡」
        # 判断用的反向词表；恢复卡本身就带「恢复」。
        if "清空" in s or "消耗" in s:
            return 0
        total = 0
        # 持续型：每天恢复 N 点，持续 D 天
        m = re.search(r"每天恢复(\d+)点.*?持续(\d+)天", s)
        if m:
            total += int(m.group(1)) * int(m.group(2))
            s = s.replace(m.group(0), "")
        # 一次性：立刻恢复 N 精力 / 恢复 N 点 —— 可能有多句同时出现：
        # 「增强 | 立刻额外恢复30精力」叠在「立刻恢复60精力」上（2026-11-03 实拍，
        # 第2周星期五那张「精力恢复+」）。旧版只取第一处 → 110（应为 170），
        # 恢复价值被低估了三成。
        total += sum(int(m2.group(1))
                     for m2 in re.finditer(r"恢复(\d+)(?:精力|点)", s))
        return total

    @staticmethod
    def stamina_recover_immediate_parts(text):
        """立刻恢复拆成 `(基础, 增强额外)` —— 溢出判断用（用户 2026-12-07 口径）。

        基础句「立刻恢复60精力」全额参与判断；增强句「增强立刻额外恢复30精力」
        只算一半（在基础值将满未满时，仍有一半的情况会买）；持续段
        「之后每天恢复20点，持续4天」不参与。
        """
        s = (text or "").replace(" ", "").replace("　", "")
        if "精力" not in s and "每天恢复" not in s:
            return 0, 0
        if "清空" in s or "消耗" in s:
            return 0, 0
        m = re.search(r"每天恢复(\d+)点.*?持续(\d+)天", s)
        if m:
            s = s.replace(m.group(0), "")
        extra = sum(int(m2.group(1))
                    for m2 in re.finditer(r"额外恢复(\d+)(?:精力|点)", s))
        total = sum(int(m2.group(1))
                    for m2 in re.finditer(r"恢复(\d+)(?:精力|点)", s))
        return total - extra, extra

    @staticmethod
    def stamina_recover_immediate(text):
        """效果文本里**这次立刻**能补上的精力（总量，基础 + 增强额外）。

        与 `stamina_recover`（总量，持续部分折算进来）不同：溢出判断只看
        立刻段，持续恢复是后面几天慢慢吃的，不占这次的口子。
        2026-11-08 实拍（第4周星期六扭蛋页，OCR 拆行）：
            立刻恢复60精力，之后每 / 天恢复20点，持续4天
        「每」和「天恢复20点」被拆成两框 —— 所以先把持续段整体摘掉再数「恢复N」，
        否则每天那 20 会被当成立刻量重复计入。
        """
        base, extra = TrainingParsersMixin.stamina_recover_immediate_parts(text)
        return base + extra

    @staticmethod
    def is_stamina_full_recover(text):
        """是不是「全部恢复（把精力拉满）」型效果（用户 2026-11-08 口径）。

        排除清空型（「清空全部精力 / 消耗所有精力」方向相反，见 `is_stamina_clear`）
        和带数字的恢复（「恢复60精力」是立刻型，不是拉满）——
        「全部/所有」后面跟「精力」才算，别把「获得全部属性」那种拽进来。
        """
        s = (text or "").replace(" ", "").replace("　", "")
        if "清空" in s or "消耗" in s:
            return False
        if "全部" not in s and "所有" not in s:
            return False
        return any(p in s for p in labels.GACHA_FULL_RECOVER_PHRASES)

    @staticmethod
    def is_stamina_recover_card(text):
        """这张卡/商品是不是恢复精力的（三类合一，见各门槛在 street.gacha_candidates）。

        三类（用户 2026-11-08 口径）：
        ① 立刻恢复xx → 当前 + 立刻量 > 上限就拒买（溢出，回不上的白花钱）
        ② 全部恢复 → 上限 - 当前 > 100 才买（缺口太小不值一张卡）
        ③ 接下来几日恢复xx → 当前 / 上限 < 1/2 才买（精力还多时不缺这几天的）
        """
        s = (text or "").replace(" ", "").replace("　", "")
        if "清空" in s or "消耗" in s:
            return False
        return (TrainingParsersMixin.stamina_recover(s) > 0
                or TrainingParsersMixin.is_stamina_full_recover(s))

    # 「打折」卡的价格药丸里有**两个**数字：左边划掉的原价、右边实付价。
    # 同一张卡的两个数字上下差几像素、左右差约 0.03w；相邻两张卡的药丸相隔约 0.25w。
    PRICE_ROW_TOL = 0.02
    PRICE_COL_TOL = 0.075

    def gacha_price_pills(self, texts):
        """把价格数字按「药丸」聚成一张卡一份，返回 [(price, cx, cy, top)]。

        2026-10-31 23:41 实跑（用户：「没有识别到中间的卡片有队友，又选择了
        左边的卡片」）：左侧「运控增加」是张打折蓝卡，药丸里 60/50 两个数字
        都被 OCR 读到 → 同一张卡被认成两张（日志 `运控增加(…/60币/…)、
        运控增加(…/50币/…)`，中间那张金卡也一样重复）。卡片一重复，
        同分时 max() 就退化成「按 OCR 顺序取第一张（最左边）」。
        所以先按行/列聚合，一张卡只留**最右边**那个数字（实付价）。
        """
        pills = []
        for t in texts:
            s = t.name.strip()
            # 价格药丸 = 「硬币图标 + 数字」，图标会被 OCR 读成带圈数字：
            # 2026-12-07 实跑第三张卡读成「④80」（图标 + 80），'④80'.isdigit()
            # 是 True 但 int() 抛 ValueError，handle_street 整拍异常。
            # 带圈字符后面还有 2 位以上数字时按**图标**剥掉；「①0」这种后面
            # 只有 1 位的仍按数字 1 洗（商店 2026-11-05 的实测），见 norm_digits。
            if (len(s) >= 3 and s[0] in labels.CIRCLED_DIGITS
                    and s[1:].isdecimal()):
                s = s[1:]
            s = labels.norm_digits(s)
            if s is None or not (1 <= int(s) <= 999):
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (0.15 <= cx <= 0.85 and 0.60 <= cy <= 0.82):
                continue
            for p in pills:
                if (abs(p[2] - cy) <= self.PRICE_ROW_TOL
                        and abs(p[1] - cx) <= self.PRICE_COL_TOL):
                    if cx > p[1]:                   # 右边那个才是实付价
                        p[0], p[1], p[2], p[3] = int(s), cx, cy, t.y
                    break
            else:
                pills.append([int(s), cx, cy, t.y])
        return [tuple(p) for p in pills]

    def gacha_card_slots(self, texts):
        """扭蛋三张卡 = [(列中心 cx, 价格|None, 卡名底 y)]。

        两条路：
          1. 有价格药丸 → 用药丸定位（准），价格就是药丸上的数字；
          2. 没有 → 用卡名行反推列中心，价格 None（价格还没渲染出来）。

        返回的价格为 None 时，上层**不能**当成「这一页没卡」——
        那是 2026-11-01 15:09 白丢一次扭蛋的直接原因。
        """
        pills = self.gacha_price_pills(texts)
        if pills:
            return [(p[1], p[0], p[3]) for p in pills]
        # 兜底：按卡名行聚类出列
        name_boxes = []
        for t in texts:
            cy = (t.y + t.height / 2) / self.height
            s = t.name.strip()
            if not (self.GACHA_NAME_ROW[0] <= cy <= self.GACHA_NAME_ROW[1]):
                continue
            if not (2 <= len(s) <= 12):
                continue
            if not any("\u4e00" <= ch <= "\u9fff" for ch in s):
                continue
            name_boxes.append(((t.x + t.width / 2) / self.width, t.y + t.height))
        if not name_boxes:
            return []
        name_boxes.sort()
        cols = []
        for cx, bottom in name_boxes:
            if cols and abs(cx - cols[-1][-1][0]) < 0.13:
                cols[-1].append((cx, bottom))
            else:
                cols.append([(cx, bottom)])
        return [(sum(c for c, _ in col) / len(col), None, max(b for _, b in col))
                for col in cols]

    def read_gacha_cards(self, texts):
        """解析扭蛋三选一：卡名 / 品质色 / 是否有队友加成 / 分值 / 点击坐标。

        坐标靠「价格药丸」定位（每张卡底部一个 60/80 的数字）；
        价格**还没渲染出来**时退化成「按卡名行反推列中心」（`gacha_card_slots`），
        此时 `price` 为 None —— 买不买由上层决定，绝不能因为读不到价格就当没卡。
        「打折」卡药丸里的原价+实付价先用 `gacha_price_pills` 聚成一份，
        否则一张卡会读出两条记录（见那里的注释）。

        **只解析扭蛋页**：本帧必须带「请选择1个扭蛋 / 超级扭蛋机」标题，
        判据和 `pages._is_street` 同一份。2026-12-06 实跑：买卡后页面在 1.6 秒
        里从扭蛋页翻过购买结果/结算页，结算页的「全体队友投射/弹跳/防守…」
        落在卡名行，被当成 4 张无价假卡，把上一帧的真卡覆盖掉了。
        """
        if self.match_text(texts, labels.STREET_TITLE) is None:
            return []
        frame = self.frame
        discounted = self.match_text(texts, "打折") is not None
        cards = []
        for cx, price, price_top in self.gacha_card_slots(texts):
            names = [n for n in texts
                     if self.GACHA_NAME_ROW[0] <= (n.y + n.height / 2) / self.height <= self.GACHA_NAME_ROW[1]
                     and abs((n.x + n.width / 2) / self.width - cx) < 0.13
                     and 2 <= len(n.name.strip()) <= 12
                     and any("\u4e00" <= ch <= "\u9fff" for ch in n.name.strip())]
            if not names:
                continue
            title = min(names, key=lambda n: abs(
                (n.y + n.height / 2) / self.height - 0.41))
            name = title.name.strip()

            quality, hue, sat = self.card_band_quality(cx)
            # 冰冻淡色玻璃会洗掉品质色时用实付价格兜底；sat=0 是测试桩的取色
            # 未采样值，跳过以免影响与品质解耦的夹具。
            if not discounted and price is not None and sat != 0:
                expected = self.GACHA_PRICE_QUALITY.get(int(price))
                if expected:
                    quality = expected
            # 彩色 = 2026-11-01 训练等级提升后解锁的最高品质，优先级最高
            # （顺序口径在 `scoring.QUALITY_RANK` / `places/street.py`，这里只判颜色）。
            mate = self.has_mate_badge(cx)
            # 「增强款」斜标签贴在卡片右上角（2026-10-30 截图：金/蓝卡都有）。
            # 卡内说明里也有「增强 额外获得体能+14」，所以必须限定在卡片顶部
            # y 0.24~0.35 那一带，不能整页找「增强」。
            enhanced = any(
                "增强" in n.name
                and 0.24 <= (n.y + n.height / 2) / self.height <= 0.35
                and abs((n.x + n.width / 2) / self.width - cx) < 0.14
                for n in texts)
            # 效果文本：卡名下沿到价格药丸之间的同列文字。
            # 2026-10-26 漏读「消耗所有精力」导致 72 精力买了清空扭蛋。
            # 价格还没渲染时（price_top = 卡名底），只取**说明文字那一段**
            # （GACHA_EFFECT_ROW），否则会把「确定」「能力详情」也当效果。
            #
            # 2026-12-31 修：「增强」是**标签**（底色不同的小框），OCR 会把它
            # 和后面的增强说明粘成一框（「增强不受负面效果影响」）。这行混进
            # 效果文本后，增强版「弹跳专注」被 `is_stamina_clear` 认成**清空卡**
            # （正文里还留着「消耗所有精力」那句）→ 被「精力 ≥ 30 不买」误拦，
            # 而增强版根本不消耗精力（实跑日志 1228-115758 复现）。
            # 修法：把以「增强」**开头**的框当标签行，单独摘出去，
            # 效果文本只留它后面的说明（供 `gacha_cap_drop_cancelled` 认抵消）。
            def _effect_rows():
                if price is None:
                    return [n for n in texts
                            if title.y + title.height <= n.y
                            and self.GACHA_EFFECT_ROW[0] <= (n.y + n.height / 2) / self.height <= self.GACHA_EFFECT_ROW[1]
                            and abs((n.x + n.width / 2) / self.width - cx) < 0.13]
                return [n for n in texts
                        if title.y + title.height <= n.y < price_top
                        and abs((n.x + n.width / 2) / self.width - cx) < 0.13]

            rows_ = _effect_rows()
            # 「增强」标签行：整框以「增强」开头 → 标签 + 说明粘在一起，
            # 说明部分要留下来（那是「抵消了什么」的依据）。
            enhance_note = ""
            keep_rows = []
            for n in rows_:
                txt = n.name.strip()
                if txt.startswith(labels.GACHA_ENHANCE_TAG) and len(txt) > len(labels.GACHA_ENHANCE_TAG):
                    enhance_note = txt[len(labels.GACHA_ENHANCE_TAG):].strip()
                    continue
                keep_rows.append(n)
            effect = " ".join(n.name.strip() for n in keep_rows)
            if enhance_note:
                effect = (enhance_note + " " + effect).strip()
            # 「+」不进分（用户 2026-11-02）：只代表同名卡片之间的档位差，
            # 没「+」的同名卡本身就是低一级品质。**这里不再算任何分数** ——
            # 选谁由 `places/street.gacha_candidates` 按显式档位决定
            # （品质 → 增强款 → 队友 → 恢复 → 价格），避免两套排序各说各话。
            #
            # 2026-12-31 字段规范（`strategy/gacha_fields.py`）：
            # 增强分**三档**（none/normal/super，实跑有「超增强款」），
            # 档位/温度增益也结构化出来（原来只有 enhanced 一个布尔值）。
            enhance = gacha_fields.ENHANCE_NONE
            for n in texts:
                if (0.24 <= (n.y + n.height / 2) / self.height <= 0.35
                        and abs((n.x + n.width / 2) / self.width - cx) < 0.14):
                    lvl = gacha_fields.enhance_level(n.name)
                    if lvl != gacha_fields.ENHANCE_NONE:
                        enhance = lvl
                        break
            cards.append({
                "name": name,
                "price": int(price) if price is not None else None,
                "quality": quality,
                "mate": mate,
                "enhanced": enhanced,
                "enhance": enhance,
                "enhance_note": enhance_note,
                "tier": gacha_fields.tier_of(name),
                "temp_bonus": gacha_fields.temp_bonus_of(effect),
                "hue": hue,
                "sat": sat,
                "effect": effect,
                "clear": self.is_stamina_clear(effect),
                "recover": self.stamina_recover(effect),
                "recover_immediate": self.stamina_recover_immediate(effect),
                "recover_immediate_base": self.stamina_recover_immediate_parts(effect)[0],
                "recover_immediate_extra": self.stamina_recover_immediate_parts(effect)[1],
                "full_recover": self.is_stamina_full_recover(effect),
                "x": int(title.x + title.width / 2),
                "y": int(title.y + title.height / 2),
            })
        return cards

    def card_band_quality(self, cx):
        """取扭蛋卡片标题条（y≈0.36~0.43）的底色，返回 彩/金/紫/蓝/其他 与 H/S。"""
        return self.card_quality_at(cx, self.GACHA_TITLE_BAND[0],
                                    self.GACHA_TITLE_BAND[1], rainbow=True)

    def card_quality_at(self, cx, y1f, y2f, rainbow=False):
        """按比例框取卡片底色判断品质，返回 彩/金/紫/蓝/其他 与中位 H/S。

        `cx` / `y1f` / `y2f` 都是比例（0~1）：扭蛋页用标题条 0.36~0.43，
        游戏厅卡片用自己的卡面区间（2026-10-27），两种情况共用同一套色相阈值。
        `rainbow=True` 时才判「彩色」：只有扭蛋页的标题条是**整条彩虹渐变**
        （用户 2026-11-01 训练等级提升后解锁彩蛋），游戏厅卡片底色仍是单色，
        传 False 就不做这一步，免得把带高光的卡误判成彩色。
        """
        frame = self.frame
        if frame is None:
            return "其他", -1, -1
        h, w = frame.shape[:2]
        x1 = int(w * (cx - 0.06))
        x2 = int(w * (cx + 0.06))
        y1, y2 = int(h * y1f), int(h * y2f)
        roi = frame[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
        if roi.size == 0:
            return "其他", -1, -1
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        hue, sat, val = cv2.split(hsv)
        m = (sat > 60) & (val > 120)
        if m.sum() < 50:
            return "其他", -1, -1
        hmed = float(np.median(hue[m]))
        smed = float(np.median(sat[m]))
        if rainbow and self.band_is_rainbow(hue[m]):
            return "彩", hmed, smed
        if 10 <= hmed <= 45 and smed >= 90:
            return "金", hmed, smed
        if 115 <= hmed <= 160:
            return "紫", hmed, smed
        if 90 <= hmed < 115:
            return "蓝", hmed, smed
        return "其他", hmed, smed

    @staticmethod
    def band_is_rainbow(hues):
        """色相是否摊成彩虹（= 彩色品质）。判据见 RAINBOW_BAND_* 的注释。

        实拍（logs/now.jpg，1549x871）：彩色卡 3 档 ≥0.10、最大档 0.51；
        金卡/紫卡/蓝卡最大档 0.88~1.00。两条判据同时用：档数挡「深色卡带点杂色」，
        最大档占比挡「整片同色但边缘蹭到背景」。
        """
        if hues is None or len(hues) < 50:
            return False
        counts, _ = np.histogram(hues, bins=list(range(0, 181, 30)))
        frac = counts / float(counts.sum())
        return (int((frac >= RAINBOW_BAND_BIN_FRAC).sum()) >= RAINBOW_BAND_MIN_BINS
                and float(frac.max()) < RAINBOW_BAND_MAX_TOP)

    # ---------- 通用「品质卡」判定（未登记事件页的兜底，2026-11-03） ----------
    # 卡片**标题条**按品质上色，色相阈值与扭蛋/游戏厅共用（card_quality_at）。
    # 2026-11-03 做饭页实测（logs/live/cook_now.jpg，1549x871，取标题条）：
    #   隔夜饭（蓝）       H/S/V = 103/121/197
    #   菜市场的普通食材（紫）= 135/115/188
    #   珍稀食材（金）      = 21/251/193
    # 用户口径（2026-11-03）：优先级 彩 > 金 > 紫 > 蓝；同品质再比队友数量
    # （队友多的优先、有队友的优先于没队友的）。**排序**在
    # `scoring.quality_card_order`，这里只负责「这张卡是什么颜色、几个人」。
    # 标题条本身没颜色时，再往上看卡片头部这一段（做饭页卡头 ≈ 标题上方 0.014~0.115 屏高）。
    QUALITY_HEAD_BAND = (0.115, 0.014)
    # 候选卡片标题的行范围（比例）：做饭页 0.41、技能卡 0.43、餐厅卡 0.53 都在内。
    QUALITY_CARD_ROWS = (0.28, 0.62)
    # 同一行的纵向容差：标题中心 y 相差不到 0.06 屏高就算一行。
    QUALITY_ROW_TOL = 0.06

    def card_quality_color(self, box):
        """这个标题框所在卡片的品质色（彩/金/紫/蓝/其他）。

        先取**标题条**（box 自己那一条横带）：做饭页三张卡的标题条就是品质色；
        标题条是白底/透明时，再往上看**卡片头部**。
        **只看颜色、不看名字** —— 名字 OCR 会被截断（实机帧读到「隔夜…」
        「菜市场的普通食…」），按名字匹配必然漏。
        """
        h = self.height
        cx = (box.x + box.width / 2) / self.width
        y1f, y2f = box.y / h, (box.y + box.height) / h
        quality = self.card_quality_at(cx, y1f, y2f, rainbow=True)[0]
        if quality != "其他":
            return quality
        up, down = self.QUALITY_HEAD_BAND
        return self.card_quality_at(cx, max(0.0, y1f - up),
                                    max(0.0, y1f - down), rainbow=True)[0]

    def quality_cards(self, texts):
        """横向并排的 2~3 张「标题条按品质着色」的卡，按 x 排好返回。

        每项：`{"box", "name", "quality", "rank", "mates"}`；不足两张返回 []。
        判据（缺一不可）：
          1. 同一行、2~3 张、横向铺开 ≥ 0.25 屏宽；
          2. 标题 2~10 个字、不含数字、不是角标/装饰词；
          3. **至少两张**能判出品质色 —— 只有一张有色的是普通按钮/标题，不是选项页。

        队友数只数**卡片上沿之上**的小头像：食材/扭蛋的卡头本身就是橙金色，
        照 `mates_on_card` 原样数会把卡头图标当成队友（做饭页金卡实测被数成 2 个）。
        深蓝头像条的判据仍由 `mates_on_card` 负责，它只看标题上方那一条带。
        """
        h, w = self.height, self.width
        rows = {}
        for t in texts:
            s = t.name.strip()
            if not (2 <= len(s) <= 10) or any(ch.isdigit() for ch in s):
                continue
            if self.is_label(s) or self.is_decor(s):
                continue
            cy = (t.y + t.height / 2) / h
            if not (self.QUALITY_CARD_ROWS[0] <= cy <= self.QUALITY_CARD_ROWS[1]):
                continue
            rows.setdefault(round(cy / self.QUALITY_ROW_TOL), []).append(t)
        icons = self.find_teammate_icons(0.0, 1.0)
        best = []
        for group in rows.values():
            if not (2 <= len(group) <= 3):
                continue
            group.sort(key=lambda t: t.x)
            cards = []
            for t in group:
                quality = self.card_quality_color(t)
                head_top = t.y - h * self.QUALITY_HEAD_BAND[0]
                mates = self.mates_on_card(
                    t, [p for p in icons if p[1] < head_top])
                cards.append({"box": t, "name": t.name.strip(),
                              "quality": quality, "mates": mates})
            if sum(1 for c in cards if c["quality"] != "其他") < 2:
                continue
            span = (cards[-1]["box"].x + cards[-1]["box"].width
                    - cards[0]["box"].x)
            if span < w * 0.25:
                continue
            if len(cards) > len(best):
                best = cards
        return best

    def has_mate_badge(self, cx):
        """卡头左上角有没有队友标记（= 这次带队友加成）。

        2026-11-07 重写（用户：「不可能遮住的，识别区域有问题」——他说对了）：
        旧判据 `b > r+20` 在**徽章完全可见**的帧上也返回 False。定因（离线
        复现脚本 `tools/check_mate_badge.py`，1408 帧历史扭蛋页回归）：
          1. ROI 上沿 0.22h 把**卡片上方的灰蓝背景带**框了进来 —— 背景色
             BGR≈(101,111,128)，`b-r≈30` 就命中旧判据（实测旧掩码里 `b-r`
             的 p50=42）；徽章胶囊（y 213~266）和背景带（y 191~207）在
             掩码里连成一整块 214×58，长宽比 3.69 超 2.8 上限被拒 → 漏检；
          2. 徽章自己分离出来的小块 49×25，面积占比 0.019 < 0.03 下限 → 也拒。
        也就是说旧判据在当前版本画面上**从来没对过**（10-31「三张金卡都记成
        有队友」、11-03「有队友的卡没识别到」两次事故同源：前者是 orange
        分支误报，后者是 deep 分支漏检，两头都坏）。

        新判据（全部离线验证过）：
          - ROI 上沿收到 **0.245h**：避开背景带（徽章顶 213/871≈0.244h），
            保留整枚徽章；
          - 色判据 `b-r>=45 且 S>=95 且 r<150`：徽章胶囊底色 b-r≈63~65、
            S≈117；背景带 b-r≈11~30、S≈61~68 —— 用**饱和度**把两者分开，
            旧判据只看 b-r 分不开；金卡卡头 b-r 为负不会命中（10-31 的
            误报坑不会复发，orange 兜底分支一并删除）；
          - 连通块加**实心率 fill>=0.45**：横幅文字描边的碎片块 fill≈0.2
            全被拦掉（191616/191808 横幅帧验证）。
          - 真徽章几何（1408 帧回归实测）：136~140×53~54 @ y=213、
            长宽比 2.5~2.6、fill≈0.5、占 ROI 0.16~0.18。

        遗留盲区：「再买一次！」橙色横幅（x 210~382, y 203~280）**物理盖住**
        左卡徽章位置（x 215~356, y 212~266），那几拍任何颜色判据都读不到 ——
        由 `settle_gacha_cards` 的「mate 按卡名当天缓存」兜底（见 weekend.py）。
        """
        frame = self.frame
        if frame is None:
            return False
        h, w = frame.shape[:2]
        x1 = int(w * (cx - 0.12))
        x2 = int(w * (cx + 0.02))
        y1, y2 = int(h * 0.245), int(h * 0.36)
        roi = frame[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
        if roi.size == 0:
            return False
        b = roi[:, :, 0].astype(int)
        r = roi[:, :, 2].astype(int)
        s = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)[:, :, 1].astype(int)
        deep = (b - r >= 45) & (s >= 95) & (r < 150)

        roi_area = float(deep.size)
        m = deep.astype(np.uint8)
        if not m.any():
            return False
        n, _lab, stats, _cent = cv2.connectedComponentsWithStats(m, 8)
        for i in range(1, n):
            ww, hh, area = int(stats[i, 2]), int(stats[i, 3]), int(stats[i, 4])
            if area < 100:
                continue
            frac = area / roi_area
            ar = ww / max(hh, 1)
            fill = area / float(ww * hh)
            # 实心率是横幅帧的最后一道闸：描边碎片 fill≈0.2，真徽章≈0.5
            if 0.04 <= frac <= 0.30 and 0.5 <= ar <= 3.0 and fill >= 0.45:
                return True
        return False

    # ---------- 右下角两颗按钮的**精确文字判据**（2026-12-28）----------
    # 全量 6170 帧实测：
    #   主按钮格：训练 30 框 / 比赛 5 框 / 出行 80 框，中心全部落在
    #     cx 0.8875~0.8910、cy 0.8583~0.8611，文字框 0.098~0.112（宽高同量级）；
    #   第二格：休息 31 框，中心 cx 0.8847~0.8856、cy 0.6639~0.6644，
    #     文字框 0.069~0.073 × 0.068~0.078（比主按钮小一圈，**不能共用字号门槛**）。
    # 两格的事件互斥：没有一帧同时读到两种主按钮词；四种组合就是全部页面形态
    # （出行+空=周末/雪原出行首页、训练+休息=训练日、比赛+空=比赛日、空+休息=弹窗挡住的残留）。
    #
    # 为什么不用 `main_action` / `extra_train` 那两块大区域：它们原本是**点击**用的
    # 容错区域，识别借用后把 决定 / MAX / 确定 / 前往比赛 / 六维数字 全框了进来，
    # 只能靠「包含匹配 + 一条条排除」打补丁（2026-12-27 加的两处临时守卫就是补丁）。
    MAIN_BUTTON_WORDS = ("训练", "比赛", "VS", "迎战", "出行")
    MAIN_BUTTON_MIN = 0.08          # 主按钮实测最小 0.098；「前往比赛」高只有 0.051
    SECOND_BUTTON_WORDS = ("休息", "训练")   # 第二格平时是休息，百目鬼加训那天是训练
    SECOND_BUTTON_MIN = 0.065       # 实测 0.068~0.078；弹窗标题「休息」只有 0.050~0.056

    def button_in_slot(self, texts, region_name, words, min_size):
        """读某个**固定格**里的整词按钮，读不到返回 None。

        三条同时成立才认：① 文字框中心落在格子里 ② 整词等于白名单
        ③ 宽、高都 >= `min_size`（相对画面）。多条候选取最靠下的那颗
        （同一格里按钮贴着下沿，杂字一般在上面）。
        """
        slot = self.texts_in_region(texts, region_name)
        cands = []
        for t in slot:
            if t.name.strip() not in words:
                continue
            if (t.width / self.width < min_size
                    or t.height / self.height < min_size):
                continue
            cands.append(t)
        if not cands:
            return None
        return max(cands, key=lambda t: t.y + t.height / 2)

    def main_button_box(self, texts):
        """右下角主按钮的文字框（训练/比赛/VS/迎战/出行），没有返回 None。

        这是「今天是训练日 / 比赛日 / 周末出行」这个事实的**唯一来源**，
        分类器（pages._is_training_hub / _is_go_out）和 handler 都读它。
        注意它只管**主按钮身份**：野上泷周五那个额外「出行」按钮不在这一格
        （实测周五 15 帧主按钮全是「训练」），那是 `find_go_out_button` 的活。
        """
        return self.button_in_slot(texts, "main_button",
                                   self.MAIN_BUTTON_WORDS, self.MAIN_BUTTON_MIN)

    def second_button_box(self, texts):
        """第二格（休息 / 百目鬼加训那天的训练）的文字框，没有返回 None。"""
        return self.button_in_slot(texts, "second_button",
                                   self.SECOND_BUTTON_WORDS, self.SECOND_BUTTON_MIN)

    GO_OUT_WORD = "出行"

    def find_go_out_button(self, texts):
        """找「出行」**按钮**的文本框，找不到返回 None。

        2026-10-31 实跑（第3周 星期四 训练日，官方日志原文）：
            18:50:02 体力 130，进入训练科目
            18:50:03 left_click 今天可以出行哦！要不 (950, 182)
            18:50:04 点击「今天可以出行哦！要不」→ 训练日有「出行」入口 → 先外出
            18:50:05 体力 130，进入训练科目
        旧版 `click_text("出行")` 是**包含匹配**，命中的是对话框里的台词，
        右侧按钮一下都没点到；而「今天已经出行过」的标记已经置上了，
        下一拍就掉进 else 去点「训练」（用户：「没有点出行，反而默认进了训练」）。

        所以这里只认**整词**「出行」：台词是长句，永远匹配不上。
        OCR 把短按钮拆成「出」「行」两个单字框时（商店 商/店 同款坑）再拼一次。

        2026-11-02 再加一档「短词」：按钮上带箭头/角标时 OCR 会读成
        「出行▶」这种 2~6 字的框，纯整词匹配不到。台词最短也有 10 个字
        （「今天可以出行哦！要不」），用长度就能和按钮分开 ——
        绝不能退回子串匹配（那正是 2026-10-31 空点击台词的根因）。
        """
        cands = [t for t in texts if t.name.strip() == self.GO_OUT_WORD]
        if not cands:
            cands = [t for t in texts
                     if self.GO_OUT_WORD in t.name.strip()
                     and len(t.name.strip()) <= 6]
        if not cands:
            cands = self._split_go_out(texts)
        if not cands:
            return None
        x1, y1, x2, y2 = Defs.region("go_out")

        def rank(t):
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            in_box = 1 if (x1 <= cx <= x2 and y1 <= cy <= y2) else 0
            # 按钮区里的优先，其次越靠右下越像按钮
            return (in_box, cy, cx)

        return max(cands, key=rank)

    @staticmethod
    def _split_go_out(texts):
        """「出」「行」被 OCR 拆成两个单字框时，合成一个「出行」框。"""
        outs = [t for t in texts if t.name.strip() == "出"]
        ins = [t for t in texts if t.name.strip() == "行"]
        for a in outs:
            acx, acy = a.x + a.width / 2, a.y + a.height / 2
            for b in ins:
                bcx, bcy = b.x + b.width / 2, b.y + b.height / 2
                if abs(acy - bcy) > a.height * 0.8:
                    continue
                if abs(acx - bcx) > a.width * 2.5:
                    continue
                x = min(a.x, b.x)
                y = min(a.y, b.y)
                return [Box(x=x, y=y,
                            width=max(a.x + a.width, b.x + b.width) - x,
                            height=max(a.y + a.height, b.y + b.height) - y,
                            name="出行")]
        return []

    def weekend_state(self):
        """当天的状态（去过哪些地点、商店看没看、公园选什么）。

        **实现已搬到 `training/daycycle.py`**（用户 2026-11-01 的架构：
        全局日期 + 两个新一天入口放同一个模块）。这里只保留旧名，
        让现有调用点不用改 —— 新代码请直接用 `day_state()`。

        `visited` 是关键：游戏厅进去发现没有可跳过的小游戏会退出，
        如果不记录「今天已经去过」，下一拍又会点进游戏厅，来回循环（2026-10-26）。
        """
        return self.day_state()

    @staticmethod
    def _fail_rate_number(text):
        """从 OCR 文本里取失败率；超出 0~100 或带前导零（`09`）视为误读。

        百分比不会写成 `09`：这是 `0` 粘上被裁掉一半的 `%`（2026-12-09 实拍），
        整票作废，不截断 —— 截断会把真的 `100%` 截成 `1%` 去开练。
        """
        m = re.search(r"(\d{1,3})", text or "")
        if not m:
            return None
        digits = m.group(1)
        if len(digits) > 1 and digits.startswith("0"):
            return None
        value = int(digits)
        return value if 0 <= value <= 100 else None

    def _fail_rate_ocr(self, img):
        """一张图 → 失败率数字；OCR 失败返回 None。"""
        try:
            texts = zoom_reread.run_ocr(self, zoom_reread.enlarge(img))
        except Exception:                                  # noqa: BLE001
            return None
        joined = "".join(t[0] for t in texts).replace(" ", "")
        return self._fail_rate_number(joined)

    @staticmethod
    def _fail_rate_white(crop):
        """蓝底白字 → 黑字白底；只留白色文字。"""
        b, g, r = cv2.split(crop.astype(np.int16))
        white = ((r > 170) & (g > 170) & (b > 170)).astype(np.uint8) * 255
        return cv2.cvtColor(255 - white, cv2.COLOR_GRAY2BGR)

    def _fail_rate_text_vote(self, texts):
        """全帧 OCR 里直接带数字的「失败率N%」——独立于裁图 OCR 的一票。"""
        for t in texts or []:
            name = (t.name or "").replace(" ", "")
            if "败率" in name:
                value = self._fail_rate_number(name)
                if value is not None:
                    return value
        return None

    def fail_rate_from_banner(self, crop, text_vote=None):
        """药丸失败率：原彩裁图 / 白字 mask / 全帧文本三票取多数。

        2026-12-09 实拍：单独用白字 mask 会把 `0` 读成 `09`（
        `logs/1206-193422_野上泷/debug/1206-193517_subject04.jpg` 的防守行
        实际 0%，白字 mask 读 9；原彩裁图读 0，全帧文本也读 0）。所以不能
        只信一种预处理：原彩、白字、全帧文本各自是一票，多数一致才采用。
        没有多数时按「未处理的图 > 全帧文本 > 白字 mask」取，不做整页模糊搜索。
        `09` 这种前导零读数由 `_fail_rate_number` 整票作废，不参与打平。
        """
        if crop is None or not getattr(crop, "size", 0):
            return text_vote
        raw = self._fail_rate_ocr(crop)
        white = self._fail_rate_ocr(self._fail_rate_white(crop))
        votes = [v for v in (raw, white, text_vote) if v is not None]
        if not votes:
            return None
        for value in votes:
            if votes.count(value) >= 2:
                return value
        return raw if raw is not None else (
            text_vote if text_vote is not None else white)

    def read_fail_rate(self, texts, subject=None):
        """当前选中科目的失败率（0~100），读不到返回 None。

        2026-11-17 用户口径：失败率标签跟着**选中那一行**走，位置固定、
        只是随行移动。六个位置已人工框好（`strategy/fail_boxes.json`），
        有 `subject` 就直接裁那个框读 —— 比整页找标签稳，也不会读到别的行。
        有 `subject` 时只认手框药丸/数字缝，读不到返回 None（调用方按休息处理）；
        没传 `subject` 时才用整页找标签那套。
        """
        # 雪原越冬（2026-12-24）：新 UI 的失败率药丸跟着选中科目走，
        # 但整帧 OCR 常直接读到「失败率23%」或「失败率」+「0%」两个框，
        # 不再依赖旧版 1463x823 的 fail_boxes 手框。
        if self.is_winter_subject_page(texts):
            for t in texts or []:
                s = (t.name or "").replace(" ", "")
                if "败率" not in s:
                    continue
                m = re.search(r"(\d{1,3})\s*[%％]", s)
                if m and int(m.group(1)) <= 100:
                    return int(m.group(1))
                cy = t.y + t.height / 2
                cands = []
                for u in texts or []:
                    if abs((u.y + u.height / 2) - cy) > self.height * 0.06:
                        continue
                    if u.x + u.width / 2 < t.x:
                        continue
                    m2 = re.search(r"(\d{1,3})\s*[%％]", (u.name or "").replace(" ", ""))
                    if m2 and int(m2.group(1)) <= 100:
                        cands.append((u.x, int(m2.group(1))))
                if cands:
                    return min(cands)[1]
                # 数字被遮/漏读（#14 实拍只有「失败率」+「%」）：裁药丸放大重读
                frame = getattr(self, "frame", None)
                if frame is not None and getattr(frame, "any", lambda: True)():
                    h, w = frame.shape[:2]
                    cy = t.y + t.height / 2
                    pct = next((u for u in texts or []
                                if ("%" in (u.name or "") or "％" in (u.name or ""))
                                and abs((u.y + u.height / 2) - cy)
                                <= self.height * 0.06 and u.x >= t.x), None)
                    x1 = max(0, int(t.x + t.width * 0.85))
                    right = (pct.x + pct.width) if pct is not None \
                        else (t.x + t.width + w * 0.08)
                    x2 = min(w, int(right + w * 0.015))
                    ya = max(0, int(cy - h * 0.045))
                    yb = min(h, int(cy + h * 0.045))
                    crop = frame[ya:yb, x1:x2]
                    if crop.size:
                        big = cv2.resize(crop, None, fx=4, fy=4,
                                         interpolation=cv2.INTER_CUBIC)
                        try:
                            again = self.ocr(frame=big) or []
                        except Exception:                  # noqa: BLE001
                            again = []
                        joined = "".join((b.name or "") for b in again).replace(" ", "")
                        m3 = re.search(r"(\d{1,3})\s*[%％]", joined)
                        if m3 and int(m3.group(1)) <= 100:
                            return int(m3.group(1))
            return None
        if subject:
            box = self.fail_boxes().get(subject)
            frame = self.frame
            if box and frame is not None and getattr(frame, "any", lambda: True)():
                text_vote = self._fail_rate_text_vote(texts)
                h, w = frame.shape[:2]
                # 只裁药丸的文字区：手框左边有一段空白背景，连它一起裁会把 0
                # 读成 9（2026-12-12 实拍：同一颗 0% 药丸，从「失败率」左沿裁
                # 原彩/白字都读 0；连左边空白一起裁原彩 9 / 白字 0）。
                # 找不到标签时从手框右侧 65% 起裁，空背景同样不进 OCR。
                pill_cy = (box["y"] + box["h"] / 2) * h
                tol = box["h"] * h * 0.6
                label = next((t for t in texts or []
                              if "败率" in t.name.replace(" ", "")
                              and abs((t.y + t.height / 2) - pill_cy) <= tol),
                             None)
                if label is not None:
                    left = label.x - int(w * 0.005)
                else:
                    left = int((box["x"] + box["w"] * 0.35) * w)
                left = max(int(box["x"] * w), left)
                # 右沿跟着实际文字走：手框有时比药丸文字窄（1463 宽实测
                # `失败率2%` 右沿 1072、手框右沿 1052），照着旧框裁会把 `%`
                # 切掉一半读成 29。标签/百分号任何一个伸出去都要带上。
                right = int((box["x"] + box["w"]) * w)
                if label is not None:
                    right = max(right, label.x + label.width + int(w * 0.005))
                pct = next((t for t in texts or []
                            if ("%" in t.name or "％" in t.name)
                            and abs((t.y + t.height / 2) - pill_cy) <= tol),
                           None)
                if pct is not None:
                    right = max(right, pct.x + pct.width + int(w * 0.005))
                crop = zoom_reread.crop_px(
                    frame, left, box["y"] * h,
                    right, (box["y"] + box["h"]) * h, pad=0)
                value = self.fail_rate_from_banner(crop, text_vote)
                if value is not None:
                    return value
                # 手框就是完整药丸；读不到就返回 None（调用方按「读不到 → 休息」
                # 处理），不再退到整页找数字 —— 整页的 near 范围会够到科目按钮
                # 上的等级徽章，把 8 读成 9（2026-12-09 实拍）。
                return None
        label = None
        for t in texts or []:
            name = t.name.replace(" ", "")
            if "败率" not in name:          # 兼容「失败率／败率／夫败率」三种误读
                continue
            value = self._fail_rate_number(name)
            if value is not None:
                return value
            if label is None:
                label = t
        if label is None:
            return None
        # 数字被拆成**另一个框**（实拍：`失败率` 和 `%` 两个框）：在同一行右侧找纯数字框。
        # 范围按标签宽度缩放：药丸内数字在 1.5 倍标签宽内；科目按钮的等级徽章在
        # 4 倍外（2026-12-09 实拍，旧版 +0.20w 会把徽章的 `8` 读成 9）。
        cy = label.y + label.height / 2
        right = label.x + label.width
        near = None
        for t in texts or []:
            if abs((t.y + t.height / 2) - cy) > self.height * 0.04:
                continue
            if not (right - label.width * 0.5 <= t.x <= right + label.width * 1.5):
                continue
            value = self._fail_rate_number((t.name or "").replace(" ", ""))
            if value is not None:
                near = value
                break
        # 贴着标签的第一位数字可能被标签压住（实拍 2026-11-17：`失败率 71%` 只
        # 读到右边的 `1%`，把 71 当成 1 放行了一次训练）。所以只要标签本身没有
        # 数字，就**放大重读**标签右侧一条：从标签 3/4 处起，覆盖压住的那一位。
        frame = self.frame
        if frame is not None and getattr(frame, "any", lambda: True)():
            h, w = frame.shape[:2]
            x1 = (label.x + label.width * 0.5) / w
            x2 = min(1.0, (label.x + label.width + 0.16 * w) / w)
            y1 = max(0.0, (label.y - label.height * 0.3) / h)
            y2 = min(1.0, (label.y + label.height * 1.3) / h)
            if x2 > x1 and y2 > y1:
                again = zoom_reread.reread_region(
                    frame, self, (x1, y1, x2, y2), pad=0)
                joined = "".join(a[0] for a in again).replace(" ", "")
                value = self._fail_rate_number(joined)
                if value is not None:
                    return value
        return near

    def subjects_from_texts(self, texts):
        """从 OCR 结果取「科目名 -> 框」，并把被 OCR 拆成两个字的科目合起来。

        2026-10-27 第 4 周度假页实跑：「防守」被读成「防」「守」两个单字框，
        科目直接漏掉（用户：「两次防守有队友都没有被识别到就直接跳过了」）。
        这里把同一行相邻的两个单字拼回科目名，再用并集框当点击目标。
        """
        pool = self.texts_in_region(texts, "subject_list")
        found = {}
        for t in pool:
            name = t.name.strip()
            if name in labels.TRAINING_SUBJECTS:
                found.setdefault(name, t)
        singles = [t for t in pool if len(t.name.strip()) == 1]
        for i, a in enumerate(singles):
            sa = a.name.strip()
            acy = a.y + a.height / 2
            for b in singles[i + 1:]:
                name = sa + b.name.strip()
                if name not in labels.TRAINING_SUBJECTS or name in found:
                    continue
                if abs((b.y + b.height / 2) - acy) > a.height * 0.8:
                    continue
                gap = b.x - (a.x + a.width)
                if gap > a.width * 1.5:
                    continue
                x = min(a.x, b.x)
                y = min(a.y, b.y)
                w = max(a.x + a.width, b.x + b.width) - x
                h = max(a.y + a.height, b.y + b.height) - y
                found[name] = Box(name=name, x=x, y=y, width=w, height=h)
                self.log_debug(f"科目名被拆开，已合并：{sa}+{b.name.strip()} → {name}")
                break
        # 2026-10-29 第 4 周海边合宿 星期三实跑：科目行是「防守 + MAX」（满级标签），
        # OCR 把「守」吞进了「MAX」，整帧只剩一个「防」字 → 两个字拼不回来，
        # 「有队友的防守」连探测都没探测就被跳过（用户：「有队友的防守训练被跳过了」）。
        # 六个科目的首字/尾字在全表里都唯一，所以只剩一个字时也能确定是哪一行；
        # 只在「整名没读出来、且这个字只属于唯一一个科目」时才补，避免乱认。
        for t in singles:
            ch = t.name.strip()
            matches = [n for n in labels.TRAINING_SUBJECTS
                       if n not in found and (n.startswith(ch) or n.endswith(ch))]
            if len(matches) != 1:
                continue
            name = matches[0]
            found[name] = Box(name=name, x=t.x, y=t.y, width=t.width, height=t.height)
            self.log_debug(f"科目名只剩一个字，按唯一首/尾字补全：{ch} → {name}")
        # 2026-12-09 人工复核：选中行被「决定」压住时整名漏读（实拍
        # 1207-110831 的弹跳），小人检测到了却没有科目框可挂。六个科目行
        # 顺序固定，只缺一个时用同表里相邻行的 y/尺寸插值补一个框。
        missing = [n for n in labels.TRAINING_SUBJECTS if n not in found]
        if len(missing) == 1 and len(found) >= 2:
            name = missing[0]
            idx = labels.TRAINING_SUBJECTS.index(name)
            before = [found[n] for n in labels.TRAINING_SUBJECTS[:idx] if n in found]
            after = [found[n] for n in labels.TRAINING_SUBJECTS[idx + 1:] if n in found]
            if before and after:
                a, b = before[-1], after[0]
                cy = (a.y + a.height / 2 + b.y + b.height / 2) / 2
            elif len(before) >= 2:
                a, b = before[-2], before[-1]
                cy = (b.y + b.height / 2) * 2 - (a.y + a.height / 2)
            elif len(after) >= 2:
                a, b = after[0], after[1]
                cy = (a.y + a.height / 2) * 2 - (b.y + b.height / 2)
            else:
                a = (before or after)[0]
                cy = a.y + a.height / 2
            ref = (before[-1] if before else after[0])
            cx = ref.x + ref.width / 2
            ww = ref.width
            hh = ref.height
            found[name] = Box(name=name, x=int(cx - ww / 2), y=int(cy - hh / 2),
                              width=int(ww), height=int(hh))
            self.log_debug(f"科目行整名漏读，按相邻行插值补框：{name}")
        return found

    def current_subject(self, texts):
        """当前已选中的科目：右边有「决定」的那一行。"""
        decide = self.match_text(texts, labels.BUTTONS["decide"])
        if decide is None:
            return None
        dy = decide.y + decide.height / 2
        cands = []
        for t in self.texts_in_region(texts, "subject_list"):
            if t.name.strip() not in labels.TRAINING_SUBJECTS:
                continue
            cy = t.y + t.height / 2
            if abs(cy - dy) < 45 * self.height / 1080.0:
                cands.append(t)
        return max(cands, key=lambda t: t.height).name.strip() if cands else None

    def find_teammate_icons(self, x_from=0.78, x_to=1.0):
        """在指定横向范围内找「有队友」的橙色小人头像，返回中心点列表。

        实测（2026-10-25）：小人是 42x42 的纯橙圆，主色 (255,145,0)；
        右上角「决定」按钮是亮黄 (255,237,75)，**G 通道高 90**，所以卡 g<190 就能排除。
        再用连通域尺寸过滤（42px 上下），后期按钮图标换色也不影响。

        默认只扫右侧科目区（0.78~1.0）；餐厅两个打工选项在屏幕中间，
        所以要能传整屏范围（2026-10-29）。
        """
        frame = self.frame
        if frame is None:
            return []
        h, w = frame.shape[:2]
        x0, x1 = int(w * x_from), int(w * x_to)
        # 必须是连续内存：matchTemplate 对非连续 view 会算错
        # （2026-12-02 实测同一窗口 -0.35 vs 0.80）。
        roi = np.ascontiguousarray(frame[:, x0:x1])
        b = roi[:, :, 0].astype(int)
        g = roi[:, :, 1].astype(int)
        r = roi[:, :, 2].astype(int)
        mask = ((r > 225) & (g > 100) & (g < 190) & (b < 70)).astype(np.uint8)
        if not mask.any():
            return []
        n, _lab, stats, cent = cv2.connectedComponentsWithStats(mask, 8)
        size = 42 * w / 1920.0                   # 按分辨率缩放
        tpl = self._mate_template(size)
        icons = []
        for i in range(1, n):
            _x, _y, ww, hh, area = stats[i]
            if (size * 0.6 <= ww <= size * 1.6 and size * 0.6 <= hh <= size * 1.6
                    and area >= size * size * 0.3):
                icons.append((cent[i][0] + x0, cent[i][1]))
                continue
            # 2026-12-02 用户实拍：金框行的外框是橙色的，和小人连成整条
            # （实测 bbox 192x42），按尺寸会被整块丢掉。小人的位置固定在
            # 标签右上角，所以在宽块右端做**模板匹配**确认那里真是小人 ——
            # 只看颜色/面积会把纯金框（右端 0.13~0.26）误判成小人。
            # 只在科目页（x_from>=0.7）启用：餐厅整屏扫描时橙色长条很多。
            if (x0 >= w * 0.7 and ww > size * 1.6
                    and size * 0.9 <= hh <= size * 3.0 and area > 600
                    and tpl is not None):
                sx = max(0, int(round(_x + ww - size * 2.5)))
                sy = max(0, int(round(_y - size * 0.3)))
                win = roi[sy:sy + int(size * 2), sx:sx + int(size * 2.5)].copy()
                if win.shape[0] >= size and win.shape[1] >= size:
                    res = cv2.matchTemplate(win, tpl, cv2.TM_CCOEFF_NORMED)
                    # minMaxLoc 返回 (minVal, maxVal, minLoc, maxLoc)，取 maxVal
                    _, score, _, loc = cv2.minMaxLoc(res)
                    if score >= MATE_ICON_MATCH_MIN:
                        icons.append((sx + loc[0] + size / 2 + x0,
                                      sy + loc[1] + size / 2))
        return icons

    _MATE_TPL = None

    @classmethod
    def _mate_template(cls, size):
        """队友小人模板（`assets/mate_icon.png`，32x32）按分辨率缩放。

        金框行的橙色外框会把小人包进去，颜色/尺寸分不开；模板能区分
        「小人」和「纯框」（2026-12-02 实测 0.76~0.88 vs 0.13~0.26）。
        """
        if cls._MATE_TPL is None:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "assets", "mate_icon.png")
            try:
                buf = np.fromfile(path, dtype=np.uint8)
                cls._MATE_TPL = cv2.imdecode(buf, cv2.IMREAD_COLOR)
            except OSError:
                cls._MATE_TPL = None
        if cls._MATE_TPL is None:
            return None
        return cv2.resize(cls._MATE_TPL, (int(size), int(size)),
                          interpolation=cv2.INTER_AREA)

    def mates_on_card(self, box, icons):
        """这张卡片**左上角**挂了几个队友小头像（用户 2026-10-29 口径）。

        餐厅打工的两个选项是「卡片」，队友头像排在卡片左上角，名字/效果写在
        卡片下方，所以只数文字框**上方偏左**那一片：
        纵向从文字框上沿往上 2.5 个文字高，横向从文字中心往左 1.4 个文字宽。
        数不到就返回 0 —— 调用方拿 0 当平局处理（退化成「选右边」）。
        """
        if not icons or box is None:
            return 0
        cx = box.x + box.width / 2
        x1, x2 = cx - box.width * 1.4, cx + box.width * 0.1
        y1, y2 = box.y - box.height * 2.5, box.y + box.height * 0.3
        n = sum(1 for ix, iy in icons if x1 <= ix <= x2 and y1 <= iy <= y2)
        if n:
            return n
        # 2026-10-30 用户实机（餐厅，报告 #12 / #84）：队友标记换成了
        # **深蓝底 + 头像的圆**，不是橙色小人 —— 橙色判据必然返回 0，
        # 于是两张卡都记成「0 人」，最后按「右边优先」选错。
        # 这里按位置兜底：文字框上方 2.4~4.6 个字高、横向 ±0.55 个字宽那一条带，
        # 深蓝像素占比 > 0.08 记 1 个队友。
        # 实测（1030-163846 / 1030-164421 两帧）：有标记 0.2226，没有 0.0123。
        frame = self.frame
        if frame is None:
            return 0
        fh, fw = frame.shape[:2]
        bx1 = int(max(0, cx - box.width * 0.55))
        bx2 = int(min(fw, cx + box.width * 0.55))
        by1 = int(max(0, box.y - box.height * 4.6))
        by2 = int(max(0, box.y - box.height * 2.4))
        roi = frame[by1:by2, bx1:bx2]
        if roi.size == 0:
            return 0
        b = roi[:, :, 0].astype(int)
        g = roi[:, :, 1].astype(int)
        r = roi[:, :, 2].astype(int)
        deep = (b > r) & (r < 120) & (g < 120) & (b < 160)
        return 1 if float(deep.mean()) > 0.08 else 0

    # ---------- 餐厅打工卡：头顶胶囊里有几个队友（2026-11-03） ----------

    # 现版本餐厅两卡的队友条是「深蓝胶囊 + chibi 头像」，胶囊宽度随人数变，
    # 但 `mates_on_card` 的深蓝兜底只能给「有/没有」（0 或 1）：
    # 实测帧 docs/shots/restaurant_cards.png（1549x871）左卡 2 人、右卡 1 人，
    # 两张都读成 1 → 平局 → 选右边，用户要的「桌游GM 多两个就选左边」永远不生效。
    # 所以直接**数脸**：同一套 chibi 的脸是同一块很亮的暖肤色，头发/背景/卡面都不是这个色。
    # 亮暖肤色：r≥232、g≥205、b≥190、r-b≥20（前三条排除深蓝胶囊，最后一条排除纯白/灰白）。
    MATE_SKIN = (232, 205, 190, 20)   # r, g, b, r-b 下限
    MATE_FACE_AREA = (0.00020, 0.00160)   # 占整帧面积的比例（1549x871 实测 793~1008）
    MATE_FACE_AR = (0.55, 1.50)           # 脸块的宽高比（实测 0.73 / 0.97 / 1.16）

    def mate_face_count(self, box, up=6.0, span=1.1, x_lo=None, x_hi=None):
        """标题框**上方**那排 chibi 头像有几个（按肤色连通块数）。读不到帧返回 None。

        只在标题上方 `up` 个字高、横向 `span` 个字宽的范围里数
        （餐厅实测：头像在标题上方 3.3~4.2 个字高、左右各 0.4 个字宽，
        6.0 个字高足够宽松，也不会碰到相邻那张卡）。
        面积/宽高比过滤掉环境里的碎块；两个头之间隔着头发，不会粘成一块。

        `x_lo` / `x_hi`：绝对横向边界（像素），`option_mate_counts` 按相邻
        选项的中点传进来。名字框只有名字宽（OCR 紧框）时，头像排开比
        `1.1 * 框宽` 更宽，最外侧那个会被裁掉（2026-12-03 餐厅 3 个队友
        只数到 2 个）。
        """
        frame = self.frame
        if frame is None or box is None:
            return None
        h, w = frame.shape[:2]
        hs = max(1, box.height)
        cx = box.x + box.width / 2
        half = span * box.width
        x1 = int(max(0, cx - half if x_lo is None else x_lo))
        x2 = int(min(w, cx + half if x_hi is None else x_hi))
        y1 = int(max(0, box.y - up * hs))
        y2 = int(max(0, box.y - 0.5 * hs))
        if x2 <= x1 or y2 <= y1:
            return None
        roi = frame[y1:y2, x1:x2]
        b = roi[:, :, 0].astype(int)
        g = roi[:, :, 1].astype(int)
        r = roi[:, :, 2].astype(int)
        r_lo, g_lo, b_lo, rb_lo = self.MATE_SKIN
        skin = ((r >= r_lo) & (g >= g_lo) & (b >= b_lo)
                & ((r - b) >= rb_lo)).astype(np.uint8)
        if not skin.any():
            return 0
        skin = cv2.morphologyEx(skin, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        n, _lab, stats, _cent = cv2.connectedComponentsWithStats(skin, 8)
        area_lo, area_hi = (w * h * f for f in self.MATE_FACE_AREA)
        ar_lo, ar_hi = self.MATE_FACE_AR
        count = 0
        for i in range(1, n):
            ww, hh, area = int(stats[i, 2]), int(stats[i, 3]), int(stats[i, 4])
            if not (area_lo <= area <= area_hi):
                continue
            if not (ar_lo <= ww / max(hh, 1) <= ar_hi):
                continue
            count += 1
        return count

    def option_mate_counts(self, boxes):
        """一排选项/卡片各挂几个队友 → (与 `boxes` 同序的人数, 用的哪套判据)。

        餐厅两卡和公园三图标用的是**同一套**视觉（深蓝胶囊 + chibi 头像挂在名字上方），
        所以判据也只有一处：**先数脸，只要有一个框数到脸，就只认脸**；
        整页一张脸都没数到（= 旧版深蓝圆标记的界面）才退回 `mates_on_card` 兜底。

        横向范围按**相邻选项的中点**切：头像排开可能比名字框宽（OCR 框只有
        名字宽时 3 个队友会少认一个），中点能覆盖全又不会数到隔壁卡。
        最外侧没有邻居时，用另一半的间距对称展开（2026-12-03 餐厅实跑）。

        为什么要这道闸门（2026-11-03 餐厅实跑）：兜底分不清「队友标记」和
        「卡片自己的图标」，会给没有队友的那张白送 1 个 → 2 人 vs 0 人读成 2 人 vs 1 人，
        「多两个才改选」的规则永远差 1 个、一次都不生效。
        """
        faces = [None] * len(boxes)
        cxs = {i: b.x + b.width / 2 for i, b in enumerate(boxes)}
        order = sorted(cxs, key=cxs.get)
        for pos, i in enumerate(order):
            if pos > 0:
                left_gap = cxs[i] - cxs[order[pos - 1]]
            else:
                left_gap = ((cxs[order[1]] - cxs[i]) if len(order) > 1
                            else 2 * boxes[i].width)
            if pos < len(order) - 1:
                right_gap = cxs[order[pos + 1]] - cxs[i]
            else:
                right_gap = ((cxs[i] - cxs[order[pos - 1]]) if len(order) > 1
                             else 2 * boxes[i].width)
            faces[i] = self.mate_face_count(
                boxes[i], x_lo=cxs[i] - left_gap / 2,
                x_hi=cxs[i] + right_gap / 2)
        if any(faces):
            return [f or 0 for f in faces], "数脸"
        icons = self.find_teammate_icons(0.0, 1.0)
        return [self.mates_on_card(b, icons) for b in boxes], "深蓝兜底"

    # ---------- 炒股选股页：卡片头顶的「队友头像」（2026-11-02） ----------

    # 队友头像是同一套 chibi 表情，**张开的嘴是同一块颜色**：
    #   r - g > 58 且 r > 175 且 b < 215（脸/皮肤只有 r-g ≈ 40~55，分得开）。
    # 为什么不用别的判据（2026-11-02 都试过，见 logs/debug/*stock*.jpg 四帧）：
    #   · **气泡文字**（「就选它了！」）一张卡最多一个，2 个队友也只冒一句 → 数不出人数；
    #   · 头发/皮肤颜色每个角色都不一样（橙发/棕发/金发都见过）；
    #   · 白描边在浅蓝卡面、白色气泡上分不开（纯白连通域只剩卡边和气泡）。
    # 位置：卡片类型名上方约 1.5~3 个字高那一条横带。四帧实测：3 个嘴都在 y=294、
    # 大小 14~16 x 7~8 像素（1549x871），所以按屏宽比例卡尺寸/面积即可换分辨率。
    STOCK_MOUTH_RG = 58
    STOCK_MOUTH_R_MIN = 175
    STOCK_MOUTH_B_MAX = 215

    def stock_teammate_counts(self, cards):
        """每张卡头顶挂了几个队友头像；返回和 `cards` 同序的个数列表。

        `cards` 是「稳健型/平衡型/风险型」这些类型名的文本框（按 x 排好序）。
        每张嘴归给横向最近的那张卡（卡的列心 = 类型名中心），离所有卡都远的丢掉。
        数不到就是 0 —— 调用方拿 0 当「没队友」，并保留气泡/价格兜底。
        """
        if not cards:
            return []
        counts = [0] * len(cards)
        frame = getattr(self, "_tick_frame", None)
        if frame is None:
            frame = self.frame
        if frame is None or not frame.any():
            return counts
        h, w = frame.shape[:2]
        y_label = min(b.y for b in cards)
        h_label = max(b.height for b in cards)
        y1 = int(max(0, y_label - h_label * 3.4))     # 头像顶（嘴再往下约 1.2 个字高）
        y2 = int(max(0, y_label - h_label * 0.7))
        if y2 <= y1:
            return counts
        b = frame[:, :, 0].astype(int)
        g = frame[:, :, 1].astype(int)
        r = frame[:, :, 2].astype(int)
        mask = (((r - g) > self.STOCK_MOUTH_RG)
                & (r > self.STOCK_MOUTH_R_MIN)
                & (b < self.STOCK_MOUTH_B_MAX)).astype(np.uint8)
        mask[:y1, :] = 0
        mask[y2:, :] = 0
        n, _lab, stats, cent = cv2.connectedComponentsWithStats(mask, 8)
        centers = [c.x + c.width / 2 for c in cards]
        for i in range(1, n):
            x, y, ww, hh, area = stats[i]
            # 嘴是**横着的窄条**；头发块是 38x40、脸是 30x25，宽高比过不了这关。
            if not (0.004 * w <= ww <= 0.025 * w and 0.001 * w <= hh <= 0.015 * w):
                continue
            if ww < hh * 1.2:
                continue
            if not (0.000012 * w * w <= area <= 0.0004 * w * w):
                continue
            cx = cent[i][0]
            k = min(range(len(centers)), key=lambda j: abs(cx - centers[j]))
            if abs(cx - centers[k]) > 0.18 * w:      # 离所有卡都远：不是卡上的头像
                continue
            counts[k] += 1
        self.log_debug(f"炒股：卡片头顶队友头像 {counts}（横带 y={y1}~{y2}）")
        return counts

    def is_training_plan(self, texts):
        """是不是训练计划（日历）页。

        判据要能挡掉训练日台词「今天的训练计划，我看看」——那句话同样含
        「的训练计划」。真正的那一页有**整周课表**：至少两个「星期X」列 + 三节课，
        台词页只有当天那一个「星期四」，课表数也不够。
        """
        if self.match_text(texts, "的训练计划") is None:
            return False
        if self.read_plan_captain(texts):
            return True
        day_cols = sum(1 for t in texts
                       if t.name.strip() in ("星期二", "星期三", "星期四",
                                             "星期五", "星期六", "星期日"))
        lessons = sum(1 for t in texts if "训练" in t.name)
        return day_cols >= 2 and lessons >= 3

    def read_plan_captain(self, texts):
        """训练计划（日历）页左上角「XX的训练计划」里的 XX。

        实测（logs/unknown/1029-093636_register_stuck_s636.txt，1349x759）OCR 会把
        名字和标题拆成两个框：
            望月     (184,74,158,91)
            的训练计划 (339,96,294,62)
        所以两种写法都要认：整段「真崎的训练计划」，或者「的训练计划」左边那个框。

        2026-10-29 实跑踩坑：名字被漏识别时，标题左边只剩**「星期」列头**
        （同一行区域，离标题 60px），于是「队长」被认成「星期」。
        现在候选名必须像人名（`_looks_like_captain`），并且**优先取能在角色表里
        查到的那个**，一个都不像就返回 None（让上一拍重试，而不是认一个假名字）。
        训练日台词「今天的训练计划，我看看」不在左上角区域，不会被当标题。
        """
        area = self.texts_in_region(texts, "plan_title")
        cands = []
        for t in area:
            s = t.name.replace(" ", "").strip()
            m = labels.PLAN_TITLE_RE.match(s)
            if m:
                cands.append(m.group(1))
        title = next((t for t in area
                      if t.name.replace(" ", "").strip() == "的训练计划"), None)
        if title is not None:
            cy = title.y + title.height / 2
            tcx = title.x + title.width / 2
            for t in area:
                if t is title:
                    continue
                # 名字就在标题左边、同一行，而且是**大字号**。
                # 2026-10-29 真帧（logs/live_run/plan_*.txt）：
                #     闪堂      (187,74,163,89)
                #     的训练计划 (339,91,295,71)   ← 名字右边缘 350 压过标题左边 339
                #     星期      (182,170,68,35)    ← 列头在正下方 96px
                # 所以：纵向 0.8 个标题高内、横向允许 5% 屏宽重叠、名字高度 ≥ 0.6 标题高。
                if abs((t.y + t.height / 2) - cy) >= title.height * 0.8:
                    continue
                if (t.x + t.width / 2) >= tcx:
                    continue
                gap = title.x - (t.x + t.width)
                if gap < -self.width * 0.05 or gap > self.width * 0.10:
                    continue
                if t.height < title.height * 0.6:
                    continue
                cands.append(t.name.replace(" ", "").strip())
        cands = [c for c in cands if self._looks_like_captain(c)]
        for c in cands:                       # 能查到流派的优先（最可靠）
            if self.style_for_name(c):
                return c
        return cands[0] if cands else None

    @staticmethod
    def _looks_like_captain(name):
        """这段字像不像队长名（1~6 个汉字，可以带「·」）。

        必须挡掉日历上的非人名：列头「星期」、周次「第1周」、状态「大胜」、
        按钮「训练」「比赛」… 否则名字一旦漏识别，就会拿这些当队长。
        """
        s = (name or "").replace(" ", "").strip()
        # 队长名至少两个字：日历上的单字全是噪声（「第」5周、「星」期…），
        # 2026-10-29 实跑就此把「第」当成了队长。
        if not (2 <= len(s) <= 6):
            return False
        if s.startswith("星期") or s in ("今天", "今日", "训练", "计划", "比赛",
                                        "周", "月", "日", "胜", "负"):
            return False
        if any(ch.isdigit() for ch in s):
            return False
        return all("\u4e00" <= ch <= "\u9fff" or ch in "·・" for ch in s)

    @staticmethod
    def style_for_name(name):
        """角色名（可能只有姓氏）→ 流派；查不到返回 None。

        查表用 `roster.style_by_name()`（`docs/roster/*.json` 的 `style_tag`）。
        日历标题只显示姓氏，所以按前缀匹配；多个前缀都命中（「羽」→ 羽田 / 羽濑川）
        时取**更长的那个**，长度一样才算歧义（返回 None，宁可不动）。

        2026-10-31：两侧都先过 `labels.norm_name` —— 游戏里「亚理纱·贾斯敏」可能被 OCR
        读成「亚理纱贾斯敏」，底部名字行还可能带「SR-」前缀，带间隔点直接比会漏。

        2026-11-03：错字别名（STYLE_ALIASES）**也参与前缀匹配** —— 日历/队长页
        可能写成「羽漱川」，只映射全名的话姓氏前缀就查不到了（回归测试抓到的）。
        """
        if not name:
            return None
        s = labels.norm_name(name).replace(" ", "").strip()
        # 错字先归到规范名（2026-11-03：羽漱川湊 → 羽濑川湊）。
        # 别名只做查询兼容，不进角色表 —— 那张表同时是监控页下拉的数据源。
        for wrong, right in STYLE_ALIASES.items():
            if s == labels.norm_name(wrong):
                s = labels.norm_name(right)
                break
        style_map = roster.style_by_name()
        variants = list(style_map.items())
        for wrong, right in STYLE_ALIASES.items():
            style = style_map.get(right)
            if style is not None:
                variants.append((wrong, style))
        best, best_len, tie = None, 0, False
        for full, style in variants:
            f = labels.norm_name(full, aliases=False)
            if s == f:
                return style
            if not (f.startswith(s) or s.startswith(f)):
                continue
            if len(f) > best_len:
                best, best_len, tie = style, len(f), False
            elif len(f) == best_len and style != best:
                tie = True
        return None if tie else best

    def has_teammate_icon(self, box, icons):
        """这个科目的右边有没有小人头像。

        两代 UI 都支持（2026-10-26 实测）：
        - 旧版：头像在按钮**右上角**，中心比文字中心高约 55px；
        - 新版：头像在按钮**右侧居中**，和文字中心几乎同高。
        不能用 ±80 的大范围：相邻两行只差 100px，会同时命中两个科目
        （旧代码就是这么把 5 个科目全当成「有队友」的）。
        """
        if not icons or box is None:
            return False
        cx = box.x + box.width / 2
        cy = box.y + box.height / 2
        old_ui_y = cy - 55 * self.height / 1080.0
        # 2026-12-02：20 → 30。被选中的标签（大按钮位）小人整体下移，
        # 实测比文字中心高 56px（普通行 41px），20 只剩 1px 余量；
        # 24 张人工标注里有 7 行因此漏检（弹跳行 y 差 17px 被挡）。
        # 2026-12-09：固定 30px 在 823p 下只有 22.9px，体能行小人差 23px 就漏；
        # 容差改为跟着科目行文字高度走（选中行更大，容差也更大）。
        tol_old = max(30 * self.height / 1080.0, box.height * 0.6)
        tol_new = max(35 * self.height / 1080.0, box.height * 0.6)
        return any(
            ix > cx and (abs(iy - old_ui_y) < tol_old or abs(iy - cy) < tol_new)
            for ix, iy in icons)

    # 雪原科目页六行槽位（1600x900 实测 3101 帧 100% 固定顺序）：
    # 科目 -> (未选中文字行 cy, 未选中文字左沿 x)。选中后该行标签左移约 95px。
    WINTER_SLOT_POS = {
        "投射": (197, 1381), "弹跳": (307, 1389), "防守": (419, 1385),
        "体能": (528, 1374), "运控": (635, 1354), "意识": (748, 1322),
    }

    def _winter_subject_selected(self, texts, name):
        """雪原科目页当前是否已选中 `name`（只用传入的 text，零额外 OCR）。

        - 「决定」旁读出了明确选中科目：以它为准（不是 `name` 就是没切过去）；
        - 「决定」没读出来：用左移兜底——该行出现比未选中基准左沿左移 ≥50px 的
          中文标签框（不看认成哪两个字，兼容 `弾跳`/`防寺` 这类花字）。
        """
        cur = self.current_subject(texts)
        if cur == name:
            return True
        if cur is not None:
            return False
        pos = self.WINTER_SLOT_POS.get(name)
        if not pos:
            return False
        base_cy, base_x = pos
        w, h = self.width or 1600, self.height or 900
        ry = base_cy * h / 900.0
        y_tol = 35 * h / 900.0
        x_limit = (base_x - 50) * w / 1600.0
        for t in texts or []:
            s = (t.name or "").strip().replace(" ", "")
            if not s or len(s) > 4 or s.isascii():
                continue
            if any(k in s for k in ("决定", "快定", "決定", "败率", "℃")):
                continue
            if abs((t.y + t.height / 2) - ry) <= y_tol \
                    and 0.75 * w <= t.x <= x_limit and (t.x + t.width / 2) < 0.89 * w:
                return True
        return False

    def probe_subject(self, subject, box=None, cached_icons=None, retry=False):
        """点开一个科目，返回预览信息：队友数 / 装备数 / 满经验数 / 彩虹边框。

        `subject` = 科目名。非雪原页照旧点之前用新帧定位（列表会整体上移）；
        雪原页六行槽位固定（3101 帧实测 100% 顺序不变），`handle_subject_select`
        首拍已 OCR 定位过，第一轮直接传 `box` 复用（`retry=True` 回头补点时仍重新定位），
        省掉每次点击前的 1 次全屏 OCR 抓帧。
        雪原页点完若未确认选中（第一下被换背景色动效吞掉），**不补点、不拿旧科目
        面板冒充**，直接返回 None，交给 `handle_subject_select` 在第一轮后统一补一次。

        另外带 `after` = 科目页顶栏读到的**训练后精力**（见 `preview_stamina`），
        `fail` = **这个科目自己**的失败率（见 `read_fail_rate`）——每科各一个数，
        不能拿进页第一帧那个科目的数字代表全部（2026-11-16 实跑）。
        """
        name = subject.strip()
        if box is None or retry:
            self.next_frame()
            box = self.subjects_from_texts(self._ocr_region()).get(name)
            if box is None:
                return None
        self.click_box(box, after_sleep=0.2)
        # 点完取一帧（F2，t≈0.2）：**面板增量、失败率都读这一帧**。
        # 2026-11-17 用户口径：0.1 秒时横幅偶尔还没画出来（实测差 0.05 秒）。
        # 2027-01-01 用户口径：0.15 会拍到失败率药丸淡入的半透明帧（第3周周五
        # 弹跳只剩「失败率」+「%」、数字没渲染出来 → 按 ?% 兜底选错科目），改 0.2。
        # 不再等 0.4 秒、也不再连读两拍确认（F3 取消）。
        # 2026-12-10：徽章比横幅更慢，主 0 时由 `read_panel_gains_settled` 换帧重读。
        self.next_frame()
        texts = self._ocr_region()
        if self.is_winter_subject_page(texts):
            if not self._winter_subject_selected(texts, name):
                self.log_debug(
                    f"雪原探测「{name}」后未确认选中（可能背景色动效未结束），"
                    "本次不采数" + ("（补点）" if retry else "（待统一补点）"))
                return None
            self.log_debug(f"场上角色名：{self.scene_names(texts)}")
            self.dump_subject_frame(name, texts)
            preview = self.analyze_preview(texts, subject=name)
            preview["after"] = self.preview_stamina(texts)
            preview["fail"] = self.read_fail_rate(texts, subject=name)
            preview.update(self.analyze_winter_subject(texts, name, icons=cached_icons))
            self.dump_panel_crop(name)
            return preview
        # 2026-12-12：六维文本从整帧 OCR 里取，不再单独裁一块 `attr_gains`
        # 重跑一次（省 1 次 OCR）；主增量为 0 时仍由 settled 换帧重读区域。
        gains = self.read_panel_gains_settled(name, texts=texts)
        self.log_debug(f"场上角色名：{self.scene_names(texts)}")
        self.dump_subject_frame(name, texts)
        preview = self.analyze_preview(texts, subject=name)
        preview["after"] = self.preview_stamina(texts)
        preview["fail"] = self.read_fail_rate(texts, subject=name)
        if gains is not None:
            preview["base_main"], preview["base_sub"] = gains
        self.dump_panel_crop(name)
        return preview

    def dump_panel_crop(self, subject):
        """把这一拍**送给 OCR 的那块原图**（六维面板）存下来。

        用途（用户 2026-11-16）：事后拿这些原图核对/加强 OCR 的读法 ——
        红字是压在「当前值/上限」上的，只有原图能看出 OCR 该读成什么。
        每局最多 120 张，存到 `logs/subject_panels/<本局>/<时间>_<科目>.jpg`。

        2026-12-28 用户口径：**只有开发版写**。安装版存证默认关、round_dir 为空，
        原来每局 120 张全落进 `subject_panels/run/`（实测堆到 5.1 GB），
        而且没有任何代码读它。
        """
        if (not retention.log_enabled("subject_panels", getattr(self, "config", None))
                or not getattr(getattr(self, "evidence", None), "save", False)):
            return
        try:
            import os
            import time
            frame = self.frame
            if frame is None or not frame.any():
                return
            if getattr(self, "_panel_crops", 0) >= 120:
                return
            h, w = frame.shape[:2]
            x1, y1, x2, y2 = Defs.region("attr_gains")
            crop = frame[int(h * y1):int(h * y2), int(w * x1):int(w * x2)]
            if crop.size == 0:
                return
            from src.tasks.training.constants import PROJECT_ROOT
            base = os.path.join(PROJECT_ROOT, "logs", "subject_panels")
            run = os.path.basename(getattr(self.evidence, "round_dir", "") or "run")
            out_dir = os.path.join(base, run)
            os.makedirs(out_dir, exist_ok=True)
            name = f"{time.strftime('%H%M%S')}_{subject}.jpg"
            path = os.path.join(out_dir, name)
            # 不能用 `cv2.imwrite`：它按系统 ANSI 码页（936）编码路径，
            # 中文目录/文件名会被写坏（实测生成 `寮硅烦` 这种乱码名）。
            ok, buf = cv2.imencode(".jpg", crop,
                                   [int(cv2.IMWRITE_JPEG_QUALITY), 95])
            if ok:
                buf.tofile(path)
            self._panel_crops = getattr(self, "_panel_crops", 0) + 1
        except Exception as e:            # 存图失败绝不能影响训练
            self.log_debug(f"面板存图失败: {e}")

    def preview_stamina(self, texts):
        """科目页顶栏的「训练后精力」= 药丸上的数字（用户 2026-11-15 口径）。

        药丸的画法（三个实测帧，2026-11-15）：**黄段画到「当前精力」和「训练后精力」
        里较小的那个**，两者之间的差额用深橄榄（要扣）或绿色（会涨）补上，
        再往上是灰色的空余；**数字永远是训练后的值**：
          - 103/130 选加 4 点的科目 → 黄到 103、绿 4、数字 `107/130`；
          - 82/130 选扣 18 点的科目 → 黄到 64、深橄榄 18、数字 `64/130`；
          - 选「意识」（不扣精力）→ `130/130`。
        所以只读数字，**不要按黄段比例算** —— 黄段是「两者较小值」，两种情况下含义不同。
        """
        value = self._stamina_number(self.texts_in_region(texts or [], "top_bar"))
        if value is not None:
            return value
        # 斜杠常被主 OCR 读成数字（`3 1071130`）→ 药丸这一块放大重读一次
        again = zoom_reread.reread_region(self.frame, self, Defs.region("top_bar"))
        return self._stamina_number(again)

    @staticmethod
    def _stamina_number(texts):
        """OCR 结果里的 `107/130` → 107。兼容 Box 和 `(文字, 置信度)` 两种。"""
        for t in texts or []:
            name = t[0] if isinstance(t, tuple) else getattr(t, "name", "")
            m = labels.STAMINA_RE.search((name or "").replace(" ", ""))
            if m:
                return int(m.group(1))
        return None

    def dump_subject_frame(self, subject, texts):
        """把科目预览帧存一份（限流），用于事后校准金框/彩框。

        为什么要它：2026-10-29 用户两次说「黄框/彩框没识别到」，但事后没有帧，
        只能靠猜。文件名带科目名，复盘时直接量环带占比。

        2026-11-12：上限 12 → 36。12 张只够跑到第 2 周，第 4 周的「彩框+金框」
        漏识别事故（用户报「连续两天金框都没识别到」）根本没有帧可查。
        2026-12-03：36 张在第 4 周星期四就用完，那天「全队友」帧一张没存
        （用户报队友漏读）→ 提到 120（每局 6 科 × 20 天）。
        """
        if getattr(self, "_subject_dumps", 0) >= 120:
            return
        frame = self.frame
        if frame is None or not frame.any():
            return
        idx = getattr(self, "_subject_dumps", 0)
        # 文件名只用 ASCII（evidence 那边统一生成）；科目名写进 txt 头
        if self.evidence.dump_frame("subject", texts, frame, idx=idx,
                                    header=f"# subject={subject}"):
            self._subject_dumps = idx + 1

    def dump_candidate_frame(self, texts, tag):
        """候选扫描发现「圈亮但无小人」时存一帧（2026-12-02）。

        为什么要它：科目页存证（`dump_subject_frame`）只在**探测**时发生，
        被跳过的科目一张图都没有 —— 第 7 周运控的金框漏检就是因此无从查证。
        这里独立计数、不占 `_subject_dumps` 的 36 张配额；每拍最多 1 张，
        每局上限 60 张，只在真的出现「圈亮无小人」时触发。
        """
        if getattr(self, "_candidate_dumps", 0) >= 60:
            return
        frame = self.frame
        if frame is None or not frame.any():
            return
        idx = getattr(self, "_candidate_dumps", 0)
        if self.evidence.dump_frame("candidate", texts, frame, idx=idx,
                                    header=f"# candidate {tag}"):
            self._candidate_dumps = idx + 1

    def analyze_preview(self, texts, subject=None):
        """读一帧科目预览，返回打分要用的全部字段。

        - 队友 / 经理：场景里飘在角色头顶的名字（经理的名字牌就是「球队经理」，
          会被当成队友名，必须单独扣出来）；
        - 器材数 / 满经验：底部器材卡的经验条与 MAX 字样（已实测）；
        - 金框 / 彩框：**训练科目按钮外面那一圈**（用户 2026-10-27 口径）。
          框本来就是装备/经理经验满了才点亮的，如果再去数器材卡上的金框，
          等于和「装备」重复计分，所以器材卡只按张数算一次。

        `subject` = 这次要评分的科目名。框是**常驻**的（用户 2026-10-27：
        「金框彩框很显眼，不需要选中也会亮起」），所以按科目名找它自己那一行，
        不要用「决定按钮所在行」去猜（旧做法在 56 次探测里错了 10 次）。
        """
        scene = self.read_scene(texts)
        equip, full = self.read_equipment(texts)
        crit = self.has_crit_border(texts, subject=subject)
        # 彩框和金框**互斥**：彩虹边框里本来就有一段橙黄，若不互斥，
        # 同一个按钮会同时算「金框 1.0 + 彩框 1.2」，等于一物两记。
        # 而且两者同源（装备/经理经验满了才亮），本来就不该叠加
        # （用户 2026-10-27 截图：科目按钮彩框 ↔ 中间装备卡彩框）。
        gold = 0 if crit else (1 if self.has_gold_border(texts, subject=subject) else 0)
        return {
            "names": scene["names"],
            "mates": scene["mates"],
            "manager": scene["manager"],
            "equip": equip,
            "full": full,
            "gold": gold,
            "crit": crit,
            "color": 1 if crit else 0,
            "manager_crit": 1 if (scene["manager"] and (full > 0 or crit)) else 0,
        }

    SCENE_ALIAS = str.maketrans({"瀨": "濑", "哥": "歌", "漱": "濑", "干": "千"})

    def canon_scene_name(self, s):
        """场景名字 → 角色表全名（前缀/别名归一）；不在角色表且不是经理 → None。

        2026-12-03 用户口径：名字就是用来数队友、算分权重的，必须尽量读全。
        窄窗 OCR 会读出「羽濑」「川」这类碎片，这里用角色表把碎片归到全名，
        再去重，避免同一人被数两次。
        2026-12-20：错字别名（STYLE_ALIASES）也参与匹配；全名比较走
        `labels.name_matches`，带稀有度前缀/间隔点被吃掉也能认回同一个角色。
        """
        s = (s or "").strip().translate(self.SCENE_ALIAS)
        for wrong, right in STYLE_ALIASES.items():
            if wrong in s:
                s = s.replace(wrong, right)
        # 2026-12-24 雪原越冬：小灯是队友位（人数+1，无 +22，额外给建材）
        if "小灯" in s:
            return "小灯"
        if any(m in s for m in labels.MANAGER_TEXTS):
            return "球队经理"
        if s in {"失败率", "决定", "训练", "休息", "比赛", "商店", "出行", "跳过"}:
            return None
        if s in labels.TRAINING_SUBJECTS:
            return None
        norm_s = labels.norm_name(s)
        hits = []
        for n in roster.all_rows():
            if (n.startswith(s) or n.endswith(s)
                    or (len(norm_s) >= 2 and labels.name_matches(n, norm_s))):
                hits.append(n)
        return hits[0] if len(hits) == 1 else None

    def read_scene(self, texts):
        """场上角色：队友数（扣掉队长和经理）+ 经理在不在。

        2026-12-20：不再沿用上一科/上一天的 `_last_scene_names`；那一帧没读到
        名字就按 0 算，否则会把上一科的经理/队友带进本科评分。队长用
        `effective_captain()` 归一后只扣一次；认不出队长时仍按旧口径扣掉
        名单中的 1 人（假设队长总在场）。
        """
        names = [n for n in (self.canon_scene_name(x) for x in self.scene_names(texts)) if n]
        # 2026-12-03 标注训练：整帧 OCR 会漏小字名字（千圣/野上/羽濑川）。
        # 全队友帧漏 1 个时名字数仍 ≥3，所以不能只在「少于 3 个」时重读；
        # 每科探测都窄窗重读一次（约 0.85 秒），再按角色表归一去重。
        extra = self.reread_scene_names()
        if extra:
            names = list(dict.fromkeys(names + extra))
        manager = 1 if any(any(m in n for m in labels.MANAGER_TEXTS) for n in names) else 0
        mates = [n for n in names if not any(m in n for m in labels.MANAGER_TEXTS)]
        captain_raw = (getattr(self, "effective_captain", lambda: "")() or "").strip()
        captain = self.canon_scene_name(captain_raw) if captain_raw else None
        if captain:
            mates = [n for n in mates if n != captain]
            mates_count = len(mates)
        else:
            # 队长总在场，所以队友数 = 场上名字 - 队长（- 经理已经被扣掉）
            mates_count = max(0, len(mates) - 1)
        return {
            "names": names,
            "manager": manager,
            "mates": mates_count,
        }

    # 六维面板的行列（与 `Defs.region("attr_panel")` 内的实际版式一致，
    # 300 帧核对过位置固定）：左列 投射/弹跳/运控，右列 体能/防守/意识。
    PANEL_ROW_BANDS = ((0.72, 0.80), (0.80, 0.875), (0.875, 0.96))
    PANEL_ATTR_GRID = (("投射", "体能"), ("弹跳", "防守"), ("运控", "意识"))
    PANEL_SPLIT_X = 0.35          # 左右列分界（左列数值框右沿实测 < 0.35w）

    def panel_cell(self, box):
        """兜底：按固定 3×2 网格算归属（名字框一个都没读到时才用）。"""
        if self.width <= 0 or self.height <= 0:
            return None
        cy = (box.y + box.height / 2) / self.height
        cx = (box.x + box.width / 2) / self.width
        if cx > 0.66:
            return None
        for ri, (y1, y2) in enumerate(self.PANEL_ROW_BANDS):
            if y1 <= cy < y2:
                return self.PANEL_ATTR_GRID[ri][0 if cx < self.PANEL_SPLIT_X else 1]
        return None

    def panel_attr_of(self, box, names):
        """增量框归给哪个属性：**同一行、位于它左侧、横向最近的属性名**。

        为什么必须要求「名字在左边」（2026-11-16 用户指出版式是
        「[图标][名字][评级][当前/上限][+N]」）：增量框永远在名字右侧，
        只比「最近」会把 `弹跳 +9` 判给右列同一行的 `防守`（它的中心反而更近）。
        「在左边」这条约束一加，归属就唯一了。
        """
        if not names:
            return None
        cy = box.y + box.height / 2
        cx = box.x + box.width / 2
        best = None
        for name, t in names:
            if abs((t.y + t.height / 2) - cy) > self.height * 0.035:
                continue
            ncx = t.x + t.width / 2
            if ncx >= cx:                    # 只在左边找
                continue
            d = cx - ncx
            if best is None or d < best[0]:
                best = (d, name)
        return best[1] if best else None

    def panel_gain_values(self, texts):
        """用**颜色**把「增量数字」抠出来再 OCR：`{属性: +N}`。

        为什么不能只用文本（2026-11-16 用户实测）：红字是**压在「当前值/上限」
        上面**的，OCR 会把两者黏成一个数 —— `688/+80` 的真值是 `+8`（80 里的
        0 是上限的尾数）。红/金色只有增量在用，按颜色抠图后 OCR 就不会黏。
        行归属仍按「同一行、名字在左边」的规则（`panel_attr_of`）。
        """
        frame = self.frame
        if frame is None or not frame.any():
            return {}
        h, w = frame.shape[:2]
        rx1, ry1, rx2, ry2 = Defs.region("attr_gains")
        x1, y1 = int(w * rx1), int(h * ry1)
        crop = frame[y1:int(h * ry2), x1:int(w * rx2)]
        if crop.size == 0:
            return {}
        b, g, r = cv2.split(crop.astype(np.int16))
        red = (r > 140) & (r - g > 45) & (r - b > 55)
        gold = (r > 175) & (g > 120) & (g - b > 45)
        mask = ((red | gold).astype(np.uint8)) * 255
        if not mask.any():
            return {}
        mask = cv2.dilate(mask, np.ones((2, 2), np.uint8), iterations=1)
        big = cv2.resize(cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR), None, fx=3, fy=3,
                         interpolation=cv2.INTER_NEAREST)
        names = [(t.name.strip(), t) for t in
                 self.texts_in_region(texts or [], "attr_gains")
                 if t.name.strip() in labels.TRAINING_SUBJECTS]
        out = {}
        try:
            boxes = self.ocr(frame=big) or []
        except Exception as e:            # OCR 不可用（回归环境）时退回文本判据
            self.log_debug(f"增量颜色 OCR 失败: {e}")
            return {}
        for box in boxes:
            m = re.search(r"(\d{1,3})", box.name)
            if not m:
                continue
            v = int(m.group(1))
            if v > PANEL_GAIN_MAX:
                continue
            abs_box = Box(name=box.name, x=x1 + box.x // 3, y=y1 + box.y // 3,
                          width=max(1, box.width // 3), height=max(1, box.height // 3))
            attr = self.panel_attr_of(abs_box, names) or self.panel_cell(abs_box)
            if attr:
                out[attr] = max(out.get(attr, 0), v)
        return out

    # 人工标注的框（`tools/pick_panel_boxes.py` 生成 `strategy/panel_boxes.json`）
    # 坐标是相对**面板裁图**的；裁图横向固定 (0.03~0.80)，纵向到屏幕底。
    # 纵向起点由标注图的原始高度推回来（存图改动过裁切高度，见 JSON 的 src_h）。
    # 放在 `src/` 下而不是 `configs/`：`configs/` 被 .gitignore 排除，装出来的
    # exe 里不会有这个文件，读数会静默退回旧的文本 OCR（2026-11-17 发现）。
    PANEL_TEMPLATE_X = (0.03, 0.80)

    @staticmethod
    def panel_template():
        """读 `strategy/panel_boxes.json` → `{属性: 该行的框列表}`（整屏相对坐标）。

        标注按行给出：每行从左到右是 图标 / 名字 / 评级 / 数值 / 红字。
        行列靠位置定：第 0 行左=投射 右=体能，第 1 行左=弹跳 右=防守，
        第 2 行左=运控 右=意识（与面板版式一致）。
        文件不存在就返回空 dict，调用方退回 OCR 判据。
        """
        cached = getattr(TrainingParsersMixin, "_panel_tpl", None)
        if cached is not None:
            return cached
        try:
            import json
            import os
            from src.tasks.training.constants import PROJECT_ROOT
            path = os.path.join(PROJECT_ROOT, "src", "tasks", "training",
                                "strategy", "panel_boxes.json")
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            TrainingParsersMixin._panel_tpl = {}
            return {}
        src_h = 244                     # 旧格式没存高度：当时标注底图 1192×244
        raw = data
        if isinstance(data, dict):
            raw = data.get("boxes") or []
            src_h = data.get("src_h") or 244
        sx1, sx2 = TrainingParsersMixin.PANEL_TEMPLATE_X
        sy1, sy2 = 1.0 - src_h / 871.0, 1.0
        rows = []
        for b in sorted(raw, key=lambda x: (x["y"], x["x"])):
            for r in rows:
                if abs(r[0]["y"] - b["y"]) < 0.12:
                    r.append(b)
                    break
            else:
                rows.append([b])
        grid = (("投射", "体能"), ("弹跳", "防守"), ("运控", "意识"))
        out = {}
        for ri, row in enumerate(rows[:3]):
            row.sort(key=lambda x: x["x"])
            for b in row:
                left = b["x"] + b["w"] / 2 < 0.35
                name = grid[ri][0 if left else 1]
                out.setdefault(name, []).append({
                    "x": sx1 + b["x"] * (sx2 - sx1),
                    "y": sy1 + b["y"] * (sy2 - sy1),
                    "w": b["w"] * (sx2 - sx1),
                    "h": b["h"] * (sy2 - sy1),
                })
        TrainingParsersMixin._panel_tpl = out
        return out

    @staticmethod
    def fail_boxes():
        """读 `strategy/fail_boxes.json` → `{科目: {x,y,w,h}}`（整屏相对坐标）。

        失败率横幅跟着选中的科目行走；六个位置由 `tools/pick_fail_boxes.py`
        人工框定（等距 106px 推出来的）。文件不存在返回空 dict，调用方退回
        整页找「失败率」的逻辑。
        """
        cached = getattr(TrainingParsersMixin, "_fail_boxes_cache", None)
        if cached is not None:
            return cached
        try:
            import json
            import os
            from src.tasks.training.constants import PROJECT_ROOT
            path = os.path.join(PROJECT_ROOT, "src", "tasks", "training",
                                "strategy", "fail_boxes.json")
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            out = {b["subject"]: b for b in data.get("boxes", [])}
        except Exception:
            out = {}
        TrainingParsersMixin._fail_boxes_cache = out
        return out

    def panel_gains_by_boxes(self, subject, texts=None):
        """用人工标注的框读增量：每行只把「数值+红字」那段裁出来，按颜色 OCR。

        标注框比整块面板准：行归属、数值边界都由人工给定，不再依赖 OCR 找名字；
        红字压在上限上的问题也只剩「按颜色抠」这一道。
        """
        out = self.panel_gains_all(texts)
        if out is None:
            return None
        main = out.get(subject)
        if main is None:
            return None
        others = [v for k, v in out.items() if k != subject]
        return main, (max(others) if others else 0)

    def _panel_gain_from_mask(self, mask, kind, plus_ok=False,
                              row_center=None, row_tol=None, color_crop=None):
        """一种颜色 mask → 本行增量；返回 0，OCR 失败返回 None。

        `kind="red"` 允许 `+` 被抠丢（两位数以上仍认）；`kind="gold"` 必须带
        `+`，因为金色箭头/图标会被 OCR 读成裸数字（`8`），不能当增量。
        `plus_ok`：同一行全帧 OCR 里确实有 `+N` 时，才允许把 mask 读出的
        单个裸数字当成增量（小号 +4/+6/+8/+9 的 `+` 常被抠丢）。
        `row_center/row_tol`：只保留本行高度内的连通块，防止下一行的小号
        `+9` 落进上一行的宽行带（2026-12-09 人工复核：防守 +9 被记到投射）。
        """
        raw_value = None
        mask = cv2.dilate(mask.astype(np.uint8) * 255,
                          np.ones((2, 2), np.uint8), iterations=1)
        n_lab, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        keep = [i for i in range(1, n_lab)
                if 8 <= stats[i, cv2.CC_STAT_HEIGHT] <= 60
                and 25 <= stats[i, cv2.CC_STAT_AREA]
                and stats[i, cv2.CC_STAT_WIDTH] <= 60]
        if not keep:
            return raw_value if raw_value is not None else 0
        if row_center is not None and row_tol is not None:
            keep = [i for i in keep
                    if abs(stats[i, cv2.CC_STAT_TOP]
                           + stats[i, cv2.CC_STAT_HEIGHT] / 2
                           - row_center) <= row_tol]
            if not keep:
                return raw_value if raw_value is not None else 0
        # 颜色 mask 先定位增量；单字 `+9` 在纯 mask 上检测器经常直接丢，
        # 再裁**原彩图**带一点左侧数值做上下文 OCR 作为第二意见。
        raw_value = None
        if color_crop is not None:
            # 几何范围只取**本行**保留下来的红字：评级字母 `B+` 也是红的，
            # 拿整块红 mask 定范围会把位宽估大、把左边 `489/` 一起裁进来，
            # `+8` 变成 `+80`（2026-12-09 三帧实测）。
            ys, xs = np.where(np.isin(labels, keep))
            gx1 = max(0, int(xs.min()) - 12)
            # 右边界不加余量：上限尾数（+9 后面的 0）是白字，带进来会读成 +90。
            gx2 = min(color_crop.shape[1], int(xs.max()))
            gy1 = max(0, int(ys.min()) - 8)
            gy2 = min(color_crop.shape[0], int(ys.max()) + 8)
            raw = color_crop[gy1:gy2, gx1:gx2]
            if raw.size:
                raw = cv2.resize(raw, None, fx=4, fy=4,
                                 interpolation=cv2.INTER_CUBIC)
                try:
                    raw_toks = self.ocr(frame=raw) or []
                except Exception:                          # noqa: BLE001
                    raw_toks = []
                raw_text = "".join(t.name for t in raw_toks)
                m = re.search(r"\+\s*(\d{1,3})", raw_text)
                if not m and plus_ok:
                    # 全帧文本确认这一行有 `+N`，原彩只把 `+` 丢了的单个数字也收。
                    m = re.search(r"(\d{1,3})", raw_text)
                if m:
                    # 原彩裁图会把上限尾数一起读进来（+9 读成 +90）。用 mask
                    # 的宽度估位数：+ 约 15px、每个数字约 20px；只取前 N 位。
                    bw = int(xs.max() - xs.min() + 1)
                    digits = max(1, min(3, int(round((bw - 15) / 20.0))))
                    value = int(m.group(1)[:digits])
                    if value <= PANEL_GAIN_MAX:
                        raw_value = value
        mask = (np.isin(labels, keep).astype(np.uint8)) * 255
        ys, xs = np.where(mask > 0)
        mask = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        mask = cv2.copyMakeBorder(mask, 6, 6, 6, 6, cv2.BORDER_CONSTANT, value=0)
        mh, mw = mask.shape
        scale = max(1.0, min(96.0 / mh, 900.0 / mw))
        big = cv2.resize(cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR), None,
                         fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        try:
            toks = self.ocr(frame=big) or []
        except Exception:
            return None
        toks = sorted(toks, key=lambda b: b.x)
        groups = []
        for box in toks:
            if groups and box.x - (groups[-1][-1].x + groups[-1][-1].width) < max(6, box.height * 0.5):
                groups[-1].append(box)
            else:
                groups.append([box])
        for group in reversed(groups):
            text = "".join(b.name for b in group)
            m = re.search(r"\+\s*(\d{1,3})", text)
            if not m and plus_ok:
                # 全帧文本确认这一行有 `+N`；mask 只把 `+` 抠丢了，单个数字也收。
                m = re.search(r"(\d{1,3})", text)
            if not m and kind == "red":
                # 红色 `+` 偶尔被抠丢；两位数以上仍认（单个裸数字是装饰）。
                m = re.search(r"(\d{2,3})", text)
            if m:
                bw = int(xs.max() - xs.min() + 1)
                digits = max(1, min(3, int(round((bw - 15) / 20.0))))
                value = int(m.group(1)[:digits])
                if value <= PANEL_GAIN_MAX:
                    return value
        return raw_value if raw_value is not None else 0

    def panel_gains_all(self, texts=None):
        """读六维面板每行的增量，返回 `{属性: N}`；面板不可用返回 None。

        `texts` 是同一帧的整屏 OCR（可选）：属性名的实际 y 比标注框可靠——
        标注框画得松、红字又常比数值高半行，按数值框中心裁切会把 `7` 的顶横切掉。
        """
        tpl = self.panel_template()
        frame = self.frame
        if not tpl or frame is None or not frame.any():
            return None
        h, w = frame.shape[:2]
        panel_texts = self.texts_in_region(texts or [], "attr_gains")
        name_y = {}
        for t in panel_texts:
            nt = (t.name or "").strip()
            # 只认面板左半区的名字：右侧科目按钮列有同名文字（`意识` @0.76w），
            # 拿它定行会把整条带子挪到上一行，增量就丢了（2026-11-19 实测 11 帧）。
            if nt in tpl and (t.x + t.width / 2) / w < PANEL_NAME_X:
                name_y.setdefault(nt, []).append((t.y + t.height / 2) / h)
        # 全帧文本里这一行确实有 `+N` 时，mask 只丢 `+` 的单个数字也认
        # （2026-12-09 人工复核：防守 +9、弹跳 +6 等小增量全是单个数字）。
        names = [(t.name.strip(), t) for t in panel_texts
                 if t.name.strip() in labels.TRAINING_SUBJECTS]
        text_plus = set()
        text_gains = {}
        for t in panel_texts:
            # `±` 是红 `+` 压在上限上被 OCR 读错（见 PANEL_GAIN_RE 上方说明）。
            text = (t.name or "").replace(" ", "").replace("±", "+")
            # 面板增量一定跟在「当前值/上限」的斜杠后面（`399/+8`）；
            # 没有斜杠的 `+2` 是评级/等级/装饰，不能当增量。
            if "/" not in text and "／" not in text:
                continue
            # `B+ 564` 里的 `+` 是评级，专用正则会跳过它，只取 `/+N`。
            m = PANEL_GAIN_RE.search(text)
            if not m:
                continue
            attr = self.panel_attr_of(t, names) or self.panel_cell(t)
            if not attr:
                continue
            vb = tpl.get(attr) or []
            if len(vb) >= 4:
                # 文本 token 必须在数值框右侧：`B+`/`Lv.2` 这类评级/等级
                # 贴在左边，不能把它们的 `+2` 当成增量。
                value_left = vb[3]["x"] * w
                if t.x + t.width / 2 < value_left - 0.02 * w:
                    continue
            text_plus.add(attr)
            # 小号二次增量是单字（+8），全帧文本常读成 +80（粘上限尾数）；
            # 只取第一位，作为 mask/原彩都失败时的最后一道文本票。
            text_gains[attr] = int(m.group(1)[0])
        out = {}
        for name, boxes in tpl.items():
            xs = [b["x"] for b in boxes]
            # 数值框是每列的第 4 个（图标/名字/评级/数值/可选红字）。
            # 裁切从**数值框左边界**开始：评级字母有时是红/金色，会混进来当噪声。
            if len(boxes) >= 4:
                value_box = boxes[3]
                x1 = xs[3]
            else:
                value_box = boxes[-1]
                x1 = xs[-1]
            yc = value_box["y"] + value_box["h"] / 2
            # 名字可能被 OCR 读到多处（面板外也有同名文字）：取离标注框中心最近的那个。
            if name_y.get(name):
                yc = min(name_y[name], key=lambda v: abs(v - yc))
            # 2026-12-09：±0.035 会切掉暴击 +45 的下半截（实测 0.035 读空，
            # 0.05 读 `+45%`）；小号 +9 还会被 0.05 切掉底部 4px，0.06 才完整。
            # crop 本身已经限制在本行，不再做第二次「离行中心 0.030h」过滤。
            half = 0.06
            y1, y2 = yc - half, yc + half
            # 右边界 = 数值框右缘 + 一点余量。实测（2026-12-10，1463×823）：
            # 体能两字增量 `+14` 在右缘 +0.037w 结束，失败率药丸的数字从 +0.06w
            # 才开始，留 0.045 两边都不碰。旧的 0.02 会把 `+14` 裁成 `+1`
            # （mask 读 1 < PANEL_GAIN_MIN → 主报 0），0.06 又会把 `37%` 的
            # 0 粘成 +90（2026-12-09 实拍）。其余右列（防守 +12/+30、意识 +19）
            # 用 0.06。
            right_col = value_box["x"] > 0.4
            margin = 0.045 if (right_col and name == "体能") else 0.06
            x2 = min(0.80, value_box["x"] + value_box["w"] + margin)
            crop = frame[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)]
            if crop.size == 0:
                continue
            b, g, r = cv2.split(crop.astype(np.int16))
            red = (r > 140) & (r - g > 45) & (r - b > 55)
            gold = (r > 175) & (g > 120) & (g - b > 45)
            # 红色优先：普通 +N 和暴击 +45 都是红字；金色 ⇈+N 是另一种样式。
            # 两种颜色分开 OCR，不能合成一个 mask —— 合成后金色图标/边框会和
            # 红字粘成 +458（2026-12-09 实拍 112436_投射）。
            row_center = half * h
            row_tol = 0.04 * h
            value = self._panel_gain_from_mask(red, "red", name in text_plus,
                                               row_center, row_tol, crop)
            if value is None:
                return None
            if not value:
                value = self._panel_gain_from_mask(gold, "gold", name in text_plus,
                                                   row_center, row_tol, crop)
                if value is None:
                    return None
            if not value:
                value = text_gains.get(name, 0)
            out[name] = value if value >= PANEL_GAIN_MIN else 0
        return out

    def read_panel_gains_settled(self, subject, tries=3, texts=None):
        """读预览增量；主增量读成 0 就换帧重读（预览徽章比横幅画得慢）。

        2026-12-10 三拍实拍：点完 0.15 秒，副行红字 `+12` 已经在，主行金 `⇈+14`
        还没出现（11:00 体能、12:20 意识、12:25 防守都这样）；整页还在滑入时
        两行都没有。被选中的科目必然有主增量（游戏最低 +4），所以主 0 只可能是
        没渲染完 —— 这不是该信的读数，换帧重读到出现为止。

        2026-12-12：传 `texts`（同一帧的整帧 OCR）时第一次直接从它里面取六维
        文本，不再单独裁 `attr_gains` 重跑一次；重读时仍用区域 OCR（便宜）。
        """
        gains = None
        for attempt in range(tries):
            if attempt:
                self.next_frame()
                texts = None
            panel = texts if texts is not None else self._ocr_region("attr_gains")
            gains = self.read_panel_gains(panel, subject)
            if gains is None or gains[0]:
                break
        return gains

    def read_panel_gains(self, texts, subject):
        """读六维面板上的「训练后增量」（`+N`），返回 `(主, 副)`。

        主 = 点的那个科目（`subject`），副 = 另一个也有增量的属性。
        **不要求主 ≥ 副**：同科目实测有 `39/14` 也有 `9/80`，大小关系不稳定。
        任一值 > 200 视为 OCR 黏连（如「S+30」读成 303）。

        归属优先按**同一行最近的属性名**（`panel_attr_of`），名字读不到时才用
        固定 3×2 网格（`panel_cell`）。
        """
        if subject not in labels.TRAINING_SUBJECTS:
            return None
        # 首选：人工标注的框（行归属 100% 确定，红字只按颜色读）
        by_boxes = self.panel_gains_by_boxes(subject, texts)
        if by_boxes is not None:
            return by_boxes
        panel = self.texts_in_region(texts or [], "attr_gains")
        names = [(t.name.strip(), t) for t in panel
                 if t.name.strip() in labels.TRAINING_SUBJECTS]
        # 首选：按颜色抠图后 OCR（红字压在「当前值/上限」上，文本会黏成 +80）
        gains = self.panel_gain_values(texts)
        if not gains:
            # 兜底：颜色抠不出来时用文本正则（可能把上限尾数并进增量）
            for t in panel:
                text = t.name.replace(" ", "")
                m = PANEL_GAIN_RE.search(text)
                if not m:
                    continue
                v = int(m.group(1))
                if v > PANEL_GAIN_MAX:
                    continue
                prefix = next((n for n in labels.TRAINING_SUBJECTS
                               if text.startswith(n)), None)
                name = prefix or self.panel_attr_of(t, names) or self.panel_cell(t)
                if name is None:
                    continue
                gains[name] = max(gains.get(name, 0), v)
        main = gains.get(subject)
        if main is None:
            return None
        others = [v for k, v in gains.items() if k != subject]
        sub = max(others) if others else 0
        # **不再要求主 ≥ 副**（2026-11-16 实证）：同一个「弹跳」科目，
        # 有的局弹跳 39 / 意识 14，有的局弹跳 9 / 意识 80 —— 谁大谁小取决于
        # 当前值和加成，不是「面板没刷新」的信号。这条守卫会把正常的预览
        # 判成旧帧丢掉（实测弹跳连丢两次）。判断刷新改用「和上一个科目不同 +
        # 连续两拍一致」，见 `probe_subject`。
        return main, sub

    # ---------- 雪原越冬（winter）选科页面 ----------
    WINTER_BUILDINGS = ("球场", "餐车", "营舍")
    WINTER_ICON_BUILDING = {"green": "球场", "yellow": "餐车", "purple": "营舍"}

    def is_winter_subject_page(self, texts):
        """雪原越冬科目页：左侧三座建筑（球场/餐车/营舍）+ 失败率。"""
        joined = " ".join((t.name or "").replace(" ", "") for t in (texts or []))
        return (all(b in joined for b in self.WINTER_BUILDINGS)
                and "失败率" in joined and "Lv" in joined)

    def read_winter_buildings(self, texts):
        """读左侧三座建筑：`{建筑: {lv, cur, need, material}}`。

        material = 本次选中科目给该建筑的全部 `+N` 之和（含小灯额外帮助）。
        """
        out = {b: {"lv": None, "cur": None, "need": None, "material": 0}
               for b in self.WINTER_BUILDINGS}
        h, w = self.height, self.width
        left = [t for t in (texts or [])
                if (t.x + t.width / 2) < w * 0.30
                and h * 0.20 < (t.y + t.height / 2) < h * 0.72]
        anchors = []
        for b in self.WINTER_BUILDINGS:
            cands = [t for t in left if b in (t.name or "").replace(" ", "")]
            if not cands:
                continue
            box = min(cands, key=lambda t: (
                0 if "Lv" in (t.name or "") else 1, t.x, t.y))
            anchors.append((b, box))
        anchors.sort(key=lambda p: p[1].y)
        for i, (b, box) in enumerate(anchors):
            yc = box.y + box.height / 2
            y_next = anchors[i + 1][1].y if i + 1 < len(anchors) else yc + h * 0.12
            band = [t for t in left
                    if yc - h * 0.04 <= (t.y + t.height / 2) < y_next - h * 0.005]
            joined = " ".join(t.name or "" for t in sorted(band, key=lambda t: (t.y, t.x)))
            m = re.search(r"Lv\.?\s*(\d+)", joined, re.I)
            if m:
                out[b]["lv"] = int(m.group(1))
            m = re.search(r"(\d+)\s*/\s*(\d+)", joined)
            if m:
                out[b]["cur"] = int(m.group(1))
                out[b]["need"] = int(m.group(2))
            out[b]["material"] = sum(
                int(x) for x in re.findall(r"\+\s*(\d{1,3})", joined))
        return out

    def read_winter_icons(self, texts):
        """科目卡右上角彩色小人：返回 `{科目: {color, building, x, y}}`。

        三色统一用色块模板匹配：颜色连通域会被同色的金按钮、彩虹框或星光
        并成一大块/变形而漏检（2027-01-01 实拍复核）。模板只看科目区掩码
        与模板掩码的相关性，邻接同色像素不会破坏小人的形状。
        """
        frame = getattr(self, "frame", None)
        if frame is None or not getattr(frame, "any", lambda: True)():
            return {}
        h, w = frame.shape[:2]
        x0, x1 = int(w * 0.72), w
        y0, y1 = int(h * 0.08), int(h * 0.90)
        roi = frame[y0:y1, x0:x1]
        if roi.size == 0:
            return {}
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        masks = {
            "green": ((H >= 35) & (H <= 90) & (S > 70) & (V > 80)).astype(np.float32),
            "yellow": ((H >= 10) & (H < 35) & (S > 70) & (V > 80)).astype(np.float32),
            "purple": ((H >= 122) & (H <= 170) & (S > 70) & (V > 80)).astype(np.float32),
        }
        icons = []
        for color, tpl in self._winter_mate_templates(h).items():
            th, tw = tpl.shape[:2]
            if roi.shape[0] < th or roi.shape[1] < tw:
                continue
            res = cv2.matchTemplate(masks[color], tpl, cv2.TM_CCOEFF_NORMED)
            while res.size:
                _mn, mx, _ml, loc = cv2.minMaxLoc(res)
                if mx < WINTER_MATE_MATCH_MIN:
                    break
                icons.append((float(loc[0]) + tw / 2.0 + x0,
                              float(loc[1]) + th / 2.0 + y0,
                              color, float(mx)))
                res[max(0, loc[1] - 15):loc[1] + 16,
                    max(0, loc[0] - 15):loc[0] + 16] = -1
        if not icons:
            return {}
        scale = h / 900.0
        out = {}
        for name, box in self.subjects_from_texts(texts).items():
            cy = box.y + box.height / 2.0
            bx = box.x + box.width / 2.0
            best = None
            for ix, iy, color, score in icons:
                dy = abs((cy - iy) - 40 * scale)
                if dy > 26 * scale:
                    continue
                dx = ix - bx
                if not (0 <= dx <= 150 * scale):
                    continue
                if best is None or (dx, dy) < best[0]:
                    best = ((dx, dy), color, ix, iy)
            if best is not None:
                _, color, ix, iy = best
                out[name] = {"color": color,
                             "building": self.WINTER_ICON_BUILDING[color],
                             "x": ix, "y": iy}
        return out

    _WINTER_MATE_TPL = None

    @classmethod
    def _winter_mate_templates(cls, h):
        """雪原三色小人色块模板（灰度 mask PNG）按画面高度缩放。"""
        if cls._WINTER_MATE_TPL is None:
            base = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "assets")
            loaded = {}
            for color in cls.WINTER_ICON_BUILDING:
                path = os.path.join(base, f"winter_mate_{color}.png")
                try:
                    buf = np.fromfile(path, dtype=np.uint8)
                    loaded[color] = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
                except OSError:
                    loaded[color] = None
            cls._WINTER_MATE_TPL = loaded
        scale = h / 900.0
        out = {}
        for color, mask in cls._WINTER_MATE_TPL.items():
            if mask is None:
                continue
            tw = max(1, int(round(mask.shape[1] * scale)))
            th = max(1, int(round(mask.shape[0] * scale)))
            if (tw, th) != (mask.shape[1], mask.shape[0]):
                mask = cv2.resize(mask, (tw, th),
                                  interpolation=cv2.INTER_AREA)
            out[color] = mask.astype(np.float32) / 255.0
        return out

    def _fold_winter_plus(self, value):
        """整帧 OCR 把上限残字粘在 +N 末尾（`+91`/`+81`/`+181`）时折回真值。"""
        if value <= WINTER_GAIN_MAX:
            return value
        s = str(value)
        if len(s) >= 3:
            two = int(s[:2])
            if two <= WINTER_GAIN_MAX:
                return two
        return int(s[0])

    def _read_winter_row_gains(self, attr, ycenter):
        """按颜色分别读一行属性的基础增益（橙金 `+N`）和温度修正（冰晶纯红 `N`）。

        整行原彩 OCR 有两个顽疾（2026-12-24 实拍 504 帧复核）：
        - 橙色 `+N` 右侧露出灰白上限残字，被粘成 `+91`/`+81`；
        - 冰晶徽章里的红字负号常被读丢，整帧直接漏掉负分。
        按颜色抠图后数字本身就是语义：橙金只可能是 up，纯红只可能是 down。
        """
        frame = getattr(self, "frame", None)
        if frame is None or not getattr(frame, "any", lambda: True)():
            return 0, 0
        h, w = frame.shape[:2]
        if attr in ("投射", "弹跳", "运控"):
            x1, x2 = 0.155, 0.385
        else:
            x1, x2 = 0.455, 0.685
        ya = max(0, int(ycenter - h * 0.042))
        yb = min(h, int(ycenter + h * 0.045))
        crop = frame[ya:yb, int(w * x1):int(w * x2)]
        if crop.size == 0:
            return 0, 0
        ch, cw = crop.shape[:2]
        b, g, r = cv2.split(crop.astype(np.int16))
        masks = (
            (r > 165) & (g > 90) & (b < 165) & ((r - b) > 55)
            & ((g - b) > 18) & ((r - g) < 150),             # 橙金 +N
            (r > 170) & ((r - g) > 170) & ((r - b) > 170),  # 冰晶纯红 -N
        )
        out = []
        for idx, mask in enumerate(masks):
            keep = np.zeros(mask.shape, np.uint8)
            if mask.any():
                n, lab, st, ce = cv2.connectedComponentsWithStats(
                    mask.astype(np.uint8), 8)
                for i in range(1, n):
                    x, y, ww, hh, area = st[i]
                    if area < max(12, ch * cw * 0.0015):
                        continue
                    if hh < ch * 0.12 or hh > ch * 0.98 or ww > cw * 0.22:
                        continue
                    if ce[i][0] < cw * 0.22:    # 左侧评级/图标
                        continue
                    keep[lab == i] = 255
            if not keep.any():
                out.append(0)
                continue
            keep = cv2.dilate(keep, np.ones((2, 2), np.uint8), 1)
            big = cv2.resize(cv2.cvtColor(keep, cv2.COLOR_GRAY2BGR),
                             None, fx=3, fy=3,
                             interpolation=cv2.INTER_NEAREST)
            try:
                boxes = self.ocr(frame=big) or []
            except Exception:                              # noqa: BLE001
                boxes = []
            boxes.sort(key=lambda bk: bk.x)
            text = " ".join((bk.name or "") for bk in boxes)
            if idx == 0:
                cands = re.findall(r"\+\s*(\d{1,3})", text) \
                    or re.findall(r"(\d{1,3})", text)
            else:
                # 橙字边缘偶尔漏进红掩码，OCR 会读成 `+26 12`；带 + 的不是负分
                clean = re.sub(r"\+\s*\d{1,3}", " ", text)
                cands = re.findall(r"(\d{1,3})", clean)
            vals = [int(v) for v in cands if 1 <= int(v) <= WINTER_GAIN_MAX]
            out.append(max(vals) if vals else 0)
        return out[0], out[1]

    def read_winter_panel(self, texts):
        """雪原底部六维面板：`{属性: {plus, minus, net}}`。

        橙色 `+N` 是基础增益，冰晶红字 `-N` 是温度修正；净收益 = plus - minus。
        """
        h, w = self.height, self.width
        panel = [t for t in (texts or [])
                 if h * 0.68 <= (t.y + t.height / 2) <= h * 0.99
                 and (t.x + t.width / 2) < w * 0.68]
        out = {n: {"plus": 0, "minus": 0, "net": 0}
               for n in labels.TRAINING_SUBJECTS}
        name_boxes = []
        direct = {}
        for t in panel:
            s = (t.name or "").strip().replace(" ", "")
            owner = None
            for n in labels.TRAINING_SUBJECTS:
                if s == n or s.startswith(n):
                    owner = n
                    break
            if owner:
                direct[id(t)] = owner
                name_boxes.append((owner, t))
        for t in panel:
            attr = direct.get(id(t)) or self.panel_attr_of(t, name_boxes) \
                or self.panel_cell(t)
            if attr is None:
                continue
            s = (t.name or "").replace(" ", "")
            for m in re.finditer(r"\+\s*(\d{1,3})", s):
                raw = int(m.group(1))
                pre = s[m.start() - 1] if m.start() > 0 else ""
                # 评级 `B+564/1875` 的 + 后是当前值；`A+34-15` 黏成一框时
                # 没有斜杠、数字又 ≤45，才是暴击增益 +34。
                if pre.isascii() and pre.isalpha() \
                        and ("/" in s or raw > WINTER_GAIN_MAX):
                    continue
                v = self._fold_winter_plus(raw)
                if 1 <= v <= WINTER_GAIN_MAX:
                    out[attr]["plus"] = max(out[attr]["plus"], v)
            for m in re.finditer(r"[-−－]\s*(\d{1,3})", s):
                v = int(m.group(1))
                if 1 <= v <= WINTER_GAIN_MAX:
                    out[attr]["minus"] = max(out[attr]["minus"], v)
        boxes_by_attr = {}
        for attr, t in name_boxes:
            boxes_by_attr.setdefault(attr, t)
        rows_y = {"投射": 0.795, "体能": 0.795, "弹跳": 0.872,
                  "防守": 0.872, "运控": 0.941, "意识": 0.941}
        for attr, row in out.items():
            nb = boxes_by_attr.get(attr)
            yc = (nb.y + nb.height / 2) if nb is not None \
                else rows_y[attr] * h
            plus, minus = self._read_winter_row_gains(attr, yc)
            # 两位整帧文本准确（暴击 +34 带雪花时颜色掩码反而会读残）；
            # 颜色掩码只补整帧漏读的 +N，并用红色读数纠正漏读/丢号的负分。
            if not row["plus"] and plus:
                row["plus"] = plus
            if minus:
                row["minus"] = minus
            row["net"] = row["plus"] - row["minus"]
        return out

    def read_winter_temperature(self, texts):
        """读左侧温度计：`{value, label}`（label = 极寒/严寒/寒冷/温暖）。"""
        value = label = None
        for t in texts or []:
            s = (t.name or "").replace(" ", "")
            cx = (t.x + t.width / 2) / max(self.width, 1)
            if cx > 0.35:
                continue
            if s in ("极寒", "严寒", "寒冷", "温暖"):
                label = s
            m = re.search(r"(-?\d{1,2})\s*°?\s*[℃C]", s)
            if m and value is None:
                value = int(m.group(1))
        if value is not None and label in ("极寒", "严寒", "寒冷") and value > 0:
            value = -value                 # OCR 常吃掉负号
        return {"value": value, "label": label}

    # 出行建材预选浮层三卡的横向范围与标题纵向位置（2026-12-27 1600x900 实拍）：
    # 左球场 cx≈0.187、中餐车 cx≈0.493、右营舍 cx≈0.800，标题 cy≈0.40、经验 cy≈0.47、获得 cy≈0.71。
    _WINTER_OUTING_COLS = (
        ("球场", 0.07, 0.31), ("餐车", 0.37, 0.63), ("营舍", 0.68, 0.93))
    # 每张卡外侧四角黄角标的四个小窗（x1, y1, x2, y2 归一化）：
    # 卡片外框约 x: 球场[0.072,0.316] 餐车[0.378,0.622] 营舍[0.684,0.928]，y: 0.209~0.775。
    _WINTER_OUTING_CARD_X = {"球场": (0.072, 0.316),
                             "餐车": (0.378, 0.622),
                             "营舍": (0.684, 0.928)}

    def read_winter_outing_cards(self, texts):
        """读「出行建材预选」三卡：`{建筑: {lv, cur, need, gain}}`，读不到的字段为 None。"""
        out = {b: {"lv": None, "cur": None, "need": None, "gain": 0}
               for b in self.WINTER_BUILDINGS}
        w, h = max(self.width, 1), max(self.height, 1)
        for b, x1, x2 in self._WINTER_OUTING_COLS:
            col = [t for t in (texts or [])
                   if x1 <= (t.x + t.width / 2) / w < x2
                   and h * 0.28 <= (t.y + t.height / 2) <= h * 0.76]
            gains = []
            for t in sorted(col, key=lambda o: (o.y, o.x)):
                s = (t.name or "").replace(" ", "")
                if b in s:
                    m = re.search(r"Lv\.?\s*(\d+)", s, re.I)
                    if m:
                        out[b]["lv"] = int(m.group(1))
                m = re.fullmatch(r"(\d+)\s*/\s*(\d+)", s)
                if m:
                    out[b]["cur"], out[b]["need"] = int(m.group(1)), int(m.group(2))
                gains.extend(int(g) for g in re.findall(r"\+\s*(\d{1,3})", s))
            out[b]["gain"] = sum(gains)
        return out

    def winter_outing_card_selected(self, building):
        """目标建筑卡的四角黄角标是否点亮（选中=黄角框，未选=0，2026-12-27 实测）。"""
        frame = getattr(self, "_tick_frame", None)
        if frame is None:
            frame = self.frame
        if frame is None:
            return False
        h, w = frame.shape[:2]
        xl, xr = self._WINTER_OUTING_CARD_X.get(building, (0, 0))
        if not xl:
            return False
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        strips = (
            (xl - 0.013, 0.178, xl + 0.025, 0.235),
            (xr - 0.025, 0.178, xr + 0.013, 0.235),
            (xl - 0.013, 0.753, xl + 0.025, 0.808),
            (xr - 0.025, 0.753, xr + 0.013, 0.808),
        )
        pixels = 0
        for x1, y1, x2, y2 in strips:
            roi = hsv[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)]
            if roi.size == 0:
                continue
            mask = cv2.inRange(roi, np.array([18, 150, 180]), np.array([38, 255, 255]))
            pixels += int(np.count_nonzero(mask))
        # 1600x900 实测：选中卡四角约 1940 黄像素，未选为 0。
        return pixels >= int(300 * (w * h) / (1600 * 900))

    def winter_preselect_target(self, texts):
        """底部「预选」黄按钮的点击目标 Box（未点亮返回 None）。

        必须「预选」文字落在底部黄色大按钮框内才算亮，避免点到背景地图上的黄色控件。
        """
        pre = self.exact_text(texts, labels.BUTTONS["preselect"])
        if pre is None:
            return None
        from src.tasks.training import pages as page_registry
        btn = page_registry.bottom_advance_button(self)
        if btn is None:
            return None
        bx, by, bw, bh = btn
        cx, cy = pre.x + pre.width / 2, pre.y + pre.height / 2
        if bx <= cx <= bx + bw and by <= cy <= by + bh:
            return pre
        return None

    def analyze_winter_subject(self, texts, subject, icons=None):
        """把新赛季科目页的建材/属性/小人/温度/周几读成预览补充字段。

        `icons` 可由调用方传入首拍已算好的小人表复用（小人归属在建筑等级不变时
        不随选中变化），None 时才现场重跑识别。
        """
        buildings = self.read_winter_buildings(texts)
        panel = self.read_winter_panel(texts)
        if icons is None:
            icons = self.read_winter_icons(texts)
        temp = self.read_winter_temperature(texts)
        week = day = None
        current_day = getattr(self, "current_day", None)
        if callable(current_day):
            try:
                week, day = current_day(texts)
            except Exception:                            # noqa: BLE001
                week = day = None
        materials = {b: info["material"] for b, info in buildings.items()
                     if info["material"]}
        gains = [row for row in panel.values() if row["plus"] > 0]
        attr_net = sum(row["net"] for row in gains)
        main_net = (panel.get(subject) or {}).get("net", 0)
        return {
            "winter": True,
            "winter_buildings": buildings,
            "winter_materials": materials,
            "winter_panel": panel,
            "winter_icons": icons,
            "winter_temp": temp,
            "winter_week": week,
            "winter_day": day,
            "winter_attr_net": attr_net,
            "winter_net_main": main_net,
            "winter_net_sub": attr_net - main_net,
        }

    def read_attribute_values(self, texts):
        """读底部六维面板的当前数值：`{属性名: 当前值}`，读不到的属性不出现。

        版式（2026-10-26 实测，三行两列）：每格「名字 + 等级 + 当前值/上限」，
        OCR 会拆成「999」+「/1450」，也会把等级/评级粘在数值前（`C+354/±90`、`3488/1680`）。
        每格的值必须 **≤ 该格上限**（`attr_value_from`），超了就当误读。

        **读不准的那一格会放大重读一次**（`zoom_reread`，2026-11-04 用户口径：
        「故障多发的就用这个方法重判」）：裁这一格 → x3 → 重跑 OCR → 再解析。
        实测那一帧就是这么从 `8116` 救回 `1016` 的（并字/切框错了，放大后重新切框）。
        """
        panel = self.texts_in_region(texts, "attr_panel")
        values = self._attr_values_from(panel)
        missing = [n for n in labels.TRAINING_SUBJECTS if n not in values]
        if missing:
            values.update(self._attr_values_reread(panel, missing))
        return values

    def _panel_anchor(self, name):
        """这一格在人工标注里的行中心 y（归一化）；没有标注返回 None。"""
        boxes = self.panel_template().get(name) or []
        if len(boxes) >= 4:
            return boxes[3]["y"] + boxes[3]["h"] / 2
        return None

    def panel_name_box(self, panel, name):
        """这一格的名字框：**整词**、且中心在面板左半区（`PANEL_NAME_X`）。

        为什么要横向限制（2026-11-19 实测）：`attr_panel` 横向到 0.80w，右侧
        科目按钮列（0.68w 起）里有同名文字（`意识` @0.76w），`exact_text` 会
        先命中它，拿去当名字就会到别的行找值，整格丢。
        """
        if self.width <= 0:
            return None
        cands = [t for t in panel
                 if t.name.strip() == name
                 and (t.x + t.width / 2) / self.width < PANEL_NAME_X]
        if not cands:
            return None
        anchor = self._panel_anchor(name)
        if anchor is None:
            return cands[0]
        return min(cands, key=lambda t: abs(
            (t.y + t.height / 2) / self.height - anchor))

    def panel_name_blob(self, panel, name):
        """名字和评级/数值被 OCR 并成一个框时的兜底（`意识C280/1600`）。

        只在整词名字、人工标注格子都读不出时才用；同样只认面板左半区。
        """
        if self.width <= 0:
            return None
        cands = [t for t in panel
                 if t.name.strip().startswith(name)
                 and (t.x + t.width / 2) / self.width < PANEL_NAME_X]
        if not cands:
            return None
        anchor = self._panel_anchor(name)
        if anchor is None:
            return cands[0]
        return min(cands, key=lambda t: abs(
            (t.y + t.height / 2) / self.height - anchor))

    def panel_cell_value(self, name):
        """按人工标注的「名字格 / 数值格」读这一格（`strategy/panel_boxes.json`）。

        只在文本路径读不出这一格时用。先裁名字格确认这一行确实是该属性
        （面板不在训练页 / 位置不对时不至于把别的行读进来），再裁数值格
        放大 x3 重读。坐标用标注值；面板整体上下浮动时按 `dy` 试三个位置
        （2026-11-19 实测：`run/000904_投射` 那种面板高 44px 的帧靠 -0.05 救回，
        正常帧第一次 dy=0 就命中）。
        返回 `(当前值, 上限或 None)`；名字对不上或数值读不出返回 None。
        """
        boxes = self.panel_template().get(name) or []
        frame = self.frame
        if len(boxes) < 4 or frame is None or not frame.any():
            return None
        h, w = frame.shape[:2]

        def crop(box, xl, xr, y_margin, dy):
            """`xl` 往左让、`xr` 往右让，**分开给**：数值格右边要包住红字（0.020），
            左边不能跟着扩——评级字母就贴在数值左边，扩过去会把它圈进来。"""
            x1 = int(max(0.0, box["x"] - xl) * w)
            x2 = int(min(1.0, box["x"] + box["w"] + xr) * w)
            yc = box["y"] + box["h"] / 2 + dy
            y1 = int(max(0.0, yc - y_margin) * h)
            y2 = int(min(1.0, yc + y_margin) * h)
            return frame[y1:y2, x1:x2]

        def read(box, xl, xr, y_margin, dy):
            img = crop(box, xl, xr, y_margin, dy)
            if img.size == 0:
                return []
            big = cv2.resize(img, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            try:
                return self.ocr(frame=big) or []
            except Exception as e:            # OCR 不可用（回归环境）时不炸
                self.log_debug(f"六维格子 OCR 失败「{name}」: {e}")
                return []

        for dy in (0.0, -0.05, 0.05):
            names = read(boxes[1], 0.004, 0.004, 0.022, dy)
            if not any((t.name or "").strip().startswith(name) for t in names):
                continue
            cap = None
            for t in read(boxes[3], 0.004, 0.020, 0.028, dy):
                raw = (t.name or "").strip()
                m = ATTR_PAIR_RE.search(raw)
                if m and ATTR_CAP_MIN <= int(m.group(2)) <= ATTR_CAP_MAX:
                    cap = int(m.group(2))
                value = attr_value_from(raw, cap)
                if value is not None:
                    return value, cap
            return None
        return None

    def _attr_values_from(self, panel, names=None):
        """从一批**已经在面板区域内**的 OCR 结果里解析六维（不重读）。"""
        caps = getattr(self, "_attr_caps", None)
        if not isinstance(caps, dict):
            caps = {}
            self._attr_caps = caps
        values = {}
        for name in (names or labels.TRAINING_SUBJECTS):
            head = self.panel_name_box(panel, name)
            if head is not None:
                cy = head.y + head.height / 2
                # 只取**这一格**里的文字：右边界是「名字右沿 + 一格的宽度」。
                # 不加上界的话，左列那一格会把右列的数值吞进来（2026-11-04 实测：
                # 运控那行把右边的上限 `1689` 当成自己的当前值）。
                right_limit = head.x + head.width + self.width * 0.28
                row = [t for t in panel
                       if abs((t.y + t.height / 2) - cy) <= self.height * 0.035
                       and head.x + head.width * 0.5 < t.x <= right_limit]
                cap = caps.get(name)
                row_sorted = sorted(row, key=lambda b: b.x)
                # 2026-12-03 实跑：OCR 会把「476/2208」拆成「476」+「/2208」，
                # 旧逻辑读到 476 就 break，上限永远读不到（日志「当前值 476/?」）。
                # 先扫一遍全部框拿上限，再取这一格的当前值。
                for t in row_sorted:
                    raw = (t.name or "").strip()
                    text = raw.replace(" ", "")
                    m = ATTR_PAIR_RE.search(raw)
                    if m and ATTR_CAP_MIN <= int(m.group(2)) <= ATTR_CAP_MAX:
                        cap = caps[name] = int(m.group(2))
                    else:
                        m = ATTR_CAP_ONLY_RE.match(text)
                        if m and ATTR_CAP_MIN <= int(m.group(1)) <= ATTR_CAP_MAX:
                            cap = caps[name] = int(m.group(1))
                found = False
                for t in row_sorted:
                    if ATTR_CAP_ONLY_RE.match((t.name or "").replace(" ", "")):
                        continue              # 纯上限框不能当当前值
                    value = attr_value_from(t.name, cap)
                    if value is not None:
                        values[name] = value
                        found = True
                        break
                if not found and row:
                    self.log_debug(f"六维「{name}」这一帧读不出可信值 →"
                                   f"（{[t.name for t in row][:4]}，上限 {cap}）")
            if name in values:
                continue
            # 文本读不出这格 → 按人工标注的「名字格 + 数值格」重读一次。
            got = self.panel_cell_value(name)
            if got is not None:
                value, cell_cap = got
                if cell_cap:
                    caps[name] = cell_cap
                values[name] = value
                continue
            # 最后兜底：名字和评级/数值被 OCR 并成一个框（`意识C280/1600`）。
            blob = self.panel_name_blob(panel, name)
            if blob is None:
                continue
            m = ATTR_PAIR_RE.search(blob.name.replace(" ", ""))
            if m and ATTR_CAP_MIN <= int(m.group(2)) <= ATTR_CAP_MAX:
                caps[name] = int(m.group(2))
            value = attr_value_from(blob.name, caps.get(name))
            if value is not None:
                values[name] = value
        return values

    def _attr_values_reread(self, panel, missing):
        """读不准的那几格：裁出来放大 x3 重读（`ui/zoom_reread.py`）。

        只裁**这一格**（名字右侧那一小条），不是整个面板：一次重读约 0.1 秒，
        整块 0.59w×0.22h 放大后要慢 3~4 倍。
        """
        frame = self.frame
        if frame is None or not missing:
            return {}
        h, w = frame.shape[:2]
        caps = getattr(self, "_attr_caps", {}) or {}
        out = {}
        for name in missing:
            head = self.panel_name_box(panel, name)
            if head is None:
                continue                       # 连名字都没认出来，没法定这一格的位置
            cy = head.y + head.height / 2
            x1 = head.x + head.width * 0.6
            x2 = min(w, head.x + head.width + w * 0.34)
            got = zoom_reread.reread_px(
                frame, self, (x1, cy - h * 0.045, x2, cy + h * 0.045))
            cap = caps.get(name)
            for text, _score in got:
                m = ATTR_PAIR_RE.search(text)
                if m and ATTR_CAP_MIN <= int(m.group(2)) <= ATTR_CAP_MAX:
                    cap = caps[name] = int(m.group(2))
                value = attr_value_from(text, cap)
                if value is not None:
                    out[name] = value
                    self.log_info(f"六维「{name}」放大重读：{value}（原读不准，读到「{text}」）")
                    break
        return out

    def refresh_attr_info(self, texts):
        """读底部六维面板并**合并**进 `info["attrs"]`（监控页「六维 / 分数预测」用）。

        **只在「进休息室」时调一次**（`handlers/training.py:handle_training_day` /
        `handle_training_hub` → `snapshot_lounge`），不挂在科目页、也不是每拍读
        （2026-11-03 用户口径；2026-12-16 补上比赛日休息室也由 `handle_training_hub`
        拍快照 —— 那一页同样显示完整六维面板，主按钮是 `VS/比赛`）。
        原因：
        - 六维面板在休息室（训练日 / 比赛日主界面）是**当前角色的完整面板**；
          校门口 / 地图没有；
        - 周末加的是零碎属性（属性+10、精力+…），回头再累加没有意义，也不该拿来算。

        成本：只是对**本拍已有的 OCR 文本**做过滤（`read_attribute_values`），
        不额外截图、不额外推理。

        **合并而不是整块替换**：面板被说明气泡挡住（鼠标停在某一格上会弹
        「提高看破对手意图…」，实测会盖掉体能那一行）、或这一帧 OCR 漏一项时，
        那一项保留上一次读到（上一次进休息室）的值，不会掉成「—」。
        """
        info = getattr(self, "info", None)
        merged = dict(info.get("attrs") or {}) if isinstance(info, dict) else {}
        values = self.read_attribute_values(texts)
        if not isinstance(info, dict) or not values:
            return merged
        changed = {k: v for k, v in values.items() if merged.get(k) != v}
        if changed:
            merged.update(changed)
            info["attrs"] = merged
            self.log_debug(f"六维当前值：{merged}")
        return merged

    def snapshot_lounge_once(self, texts, done_attr):
        """进休息室只拍一次快照：`done_attr` 由调用方 handler 在 LEAVE_RESETS 声明。"""
        if getattr(self, done_attr, False):
            return
        setattr(self, done_attr, True)
        self.snapshot_lounge(texts)

    def snapshot_lounge(self, texts):
        """进休息室（训练日 / 比赛日主界面）时的一次性快照：**六维 + 精力 + 零用钱**。

        用户 2026-11-03 口径：
        - 只在**进入休息室**时更新这三项，其它页面不刷；
        - 校门口 / 地图没有六维面板；
        - 周末加的是零碎属性（属性+10、精力+…），回头累加既对不上面板也没意义。

        实现：六维走 `refresh_attr_info`（合并）；精力和零用钱由 `top_bar` 解析，
        它本身就会把 `stamina / stamina_max / coin` 写进 `info`，这里只负责**触发**
        一次并留痕。返回六维字典（科目排行会用到）。
        """
        attrs = self.refresh_attr_info(texts)
        bar = self.top_bar(texts)
        self.log_debug(
            f"休息室快照：六维 {attrs}｜精力 {bar.get('stamina')}/{bar.get('stamina_max')}"
            f"｜零用钱 {bar.get('coin')}")
        blds = self.read_winter_buildings(texts)
        if any(info["lv"] is not None or info["material"] for info in blds.values()):
            temp = self.read_winter_temperature(texts)
            parts = []
            for b in self.WINTER_BUILDINGS:
                info = blds.get(b) or {}
                prog = (f"{info.get('cur')}/{info.get('need')}"
                        if info.get("cur") is not None else "?/?")
                parts.append(f"{b}Lv.{info.get('lv') if info.get('lv') is not None else '?'}"
                             f"({prog})")
            self.log_info(
                f"雪原休息室：温度 {temp.get('value')}℃（{temp.get('label') or '?'}）"
                f"｜建筑 {'、'.join(parts)}")
        return attrs

    def read_equipment(self, texts):
        """数预览界面底部的器材卡，并判断哪些已经满经验。

        两种形态：
        - 未满：卡片底部是黑色胶囊经验条，青色部分是进度；
        - 已满：经验条变成「MAX」字样（实测 2026-10-26），且卡片带彩虹边框。
        **一张卡 = 一个 x 簇**：经验条和 MAX 字样落在同一个 x 附近，不能相加
        （MAX 卡的深色胶囊底会被当成经验条，再加 MAX 就重复计数 —— 2026-12-09
        实拍体能 3 张卡被记成 5）。满经验 = 簇里有 MAX 或经验条全青。
        金框**不在这里算**：框是科目按钮外圈的事（见 has_gold_border），
        按器材卡的金框再算一次会和「装备」重复计分（用户 2026-10-27）。
        """
        frame = self.frame
        bars = []                       # (ROI 内 x 中心, 是否全青)
        h = w = 0
        x1 = 0
        if frame is not None:
            h, w = frame.shape[:2]
            x1, y1, x2, y2 = Defs.region("equip_bars")
            roi = frame[int(h * y1):int(h * y2), int(w * x1):int(w * x2)]
            if roi.size:
                b = roi[:, :, 0].astype(int)
                g = roi[:, :, 1].astype(int)
                r = roi[:, :, 2].astype(int)
                dark = ((b < 90) & (g < 90) & (r < 90)).astype(np.uint8)
                n, lab, stats, _cent = cv2.connectedComponentsWithStats(dark, 8)
                min_w, max_w = int(w * 0.04), int(w * 0.10)
                for i in range(1, n):
                    x, y, ww, hh, _area = stats[i]
                    if not (min_w <= ww <= max_w and 8 <= hh <= 30):
                        continue
                    cb = b[y:y + hh, x:x + ww]
                    cg = g[y:y + hh, x:x + ww]
                    cr = r[y:y + hh, x:x + ww]
                    cyan = (cb > 150) & (cg > 110) & (cr < 160)
                    bars.append((x + ww / 2, float(cyan.mean()) > 0.75))
        # MAX 字样（满经验卡没有经验条）；换成 ROI 坐标后和条按 x 聚类。
        bar_texts = self.texts_in_region(texts, "equip_bars")
        max_xs = []
        for t in bar_texts:
            if labels.EQUIP_MAX_TEXT in (t.name or "").upper():
                max_xs.append(t.x + t.width / 2 - int(w * x1))
        tol = max(8, int(w * 0.03))
        clusters = []
        for cx, is_full in bars:
            for c in clusters:
                if abs(c["cx"] - cx) <= tol:
                    c["cx"] = (c["cx"] * c["n"] + cx) / (c["n"] + 1)
                    c["n"] += 1
                    c["full"] = c["full"] or is_full
                    break
            else:
                clusters.append({"cx": cx, "n": 1, "full": is_full})
        for mx in max_xs:
            for c in clusters:
                if abs(c["cx"] - mx) <= tol:
                    c["full"] = True
                    break
            else:
                clusters.append({"cx": mx, "n": 1, "full": True})
        return len(clusters), sum(1 for c in clusters if c["full"])

    def has_gold_border(self, texts=None, subject=None, quiet=False):
        """科目按钮外圈有没有金色边框。

        用户 2026-10-27 口径：金框/彩框都指科目按钮外面那一圈，不是器材卡；
        而且**框是常驻的，不需要选中也会亮**，所以按科目名找它自己那一行。

        颜色判据挡的是「按钮本身就是橙黄」的度假页（G>=200 / hue>=18，见
        GOLD_PIX_* 注释）。

        2026-12-10 二次修订（用户报「防守的金框没有被识别」）：判据改成
        「先找这一行左右两条框边的位置，再量跨度」，几何与证据见 `GOLD_BTN_X` 注释。
        上下横边的读数会抖（同一行 0.000~0.372，跟着呼吸动画变）也会被邻居行骗，
        「左右两条边」不会 —— 邻居的横边够不到行中心，也占不住最左和最右。
        """
        frame = self.frame
        if frame is None:
            return False
        texts = texts if texts is not None else self._ocr_region()
        subjects = [t for t in texts
                    if t.name.strip() in labels.TRAINING_SUBJECTS
                    and (t.x + t.width / 2) / max(self.width, 1) > 0.7]
        if len(subjects) < 2:
            return False
        h, w = frame.shape[:2]
        decide = self.match_text(texts, labels.BUTTONS["decide"])

        target = None
        if subject:
            target = next((t for t in subjects if t.name.strip() == subject), None)
            # 指定了科目但这一帧没找到它那一行 → 直接判「无框」。
            # 2026-10-27 17:04 事故：探测「防守」时 OCR 没认出防守那行，
            # 兜底退回「决定所在行」= 投射，把投射的金框 0.482 记到防守头上，
            # 结果两个科目同分 4.30，把真正的金框科目挤掉了。
            if target is None:
                return False
        if target is None:
            # 没有指定科目（离线工具）才退回「决定按钮所在行」
            sel_cy = ((decide.y + decide.height / 2) if decide is not None
                      else self.height / 2)
            target = min(subjects,
                         key=lambda t: abs((t.y + t.height / 2) - sel_cy))

        def row_edges(cy):
            """这一行左右两条框边的 x 位置；找不到成边的列就返回 None。"""
            xa, xb = int(w * GOLD_BTN_X[0]), int(w * GOLD_BTN_X[1])
            # 选中行的「决定」就在同一行右侧（金色底板/文字），扣掉它再找框边。
            if decide is not None and abs(
                    decide.y + decide.height / 2 - cy) < h * 0.03:
                xb = min(xb, int(decide.x) - 6)
            y1 = max(0, int(cy - h * GOLD_FRAME_BAND))
            y2 = min(h, int(cy + h * GOLD_FRAME_BAND))
            roi = frame[y1:y2, xa:xb]
            if roi.size == 0:
                return None
            hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
            hue, sat, val = cv2.split(hsv)
            _blue, green, _red = cv2.split(roi)
            # 颜色判据见 GOLD_PIX_HUE_MIN / GOLD_PIX_G_MIN 的注释：
            # 橙黄按钮体 G≈171，真金框 G≈221+，用 G 通道把两者分开。
            gold = ((sat > 110) & (val > 150)
                    & (hue >= GOLD_PIX_HUE_MIN) & (hue <= 42)
                    & (green >= GOLD_PIX_G_MIN))
            cols = np.where(gold.mean(axis=0) >= GOLD_FRAME_COV)[0]
            return (xa + int(cols[0]), xa + int(cols[-1])) if len(cols) else None

        rows = [target] + [s for s in subjects if s is not target]
        edges = [row_edges(s.y + s.height / 2) for s in rows]

        def has_frame(s, edge):
            """两条框边跨度像按钮宽、并且把这一行的文字夹在中间。"""
            if edge is None:
                return False
            left, right = edge
            cx = s.x + s.width / 2
            return (left < cx < right
                    and GOLD_FRAME_W[0] * w <= right - left <= GOLD_FRAME_W[1] * w)

        hits = [has_frame(s, e) for s, e in zip(rows, edges)]
        # 过门限的行数（用来识别「整页都这个色」的情况）。
        # 2026-11-12：**彩框行不算金框证据** —— 彩虹边缘本身含一段橙黄，
        # 一屏「1 个彩框 + 2 个金框」正好凑够 6//2 = 3 行，会被 page_wide
        # 判成「整页偏色」，结果所有金框全灭（用户报：第 4 周星期三、星期四
        # 连续两天同时有彩框金框，金框一个都没识别到）。
        crit_idx = {
            i for i, s in enumerate(rows)
            if self.has_crit_border(texts, subject=s.name.strip(), quiet=True)
        }
        over = [i for i, hit in enumerate(hits) if hit and i not in crit_idx]
        # 2026-11-02 改判据：主判据改成**绝对门限 + 颜色**（见 GOLD_PIX_* 注释），
        # 「整页大多数行都过门限」只用来挡「界面本身就这样」（例如度假页橙黄按钮）。
        # 金框是**逐科目独立**的，物理上可能两行同时有金框，所以不比基线下限。
        page_wide = len(over) >= max(GOLD_PAGE_WIDE_MIN, len(subjects) // 2)
        # 2026-10-29：金框在度假页也漏识别，得分一直打出来（校准用）
        # 2026-11-01：`quiet=True` 原来是个**失效开关** —— 训练日选科目的候选扫描
        # （training.py:has_gold_border(..., quiet=True)）传了 True，函数体却从没读过它，
        # 于是 6 个科目×每拍的校准日志照刷。现在真的静音。
        if not quiet:
            edge = edges[0]
            shown = (f"{edge[0]}~{edge[1]}（跨度 {(edge[1] - edge[0]) / w:.3f}）"
                     if edge else "无")
            self.log_debug(f"科目金框：{target.name.strip()} 左右框边 {shown}"
                           f"（跨度门限 "
                           f"{GOLD_FRAME_W[0]}~{GOLD_FRAME_W[1]}），"
                           f"过门限 {len(over)}/{len(subjects)}")
        if not hits[0]:
            return False
        if page_wide:
            # 整页都过门限：不是「某一科目的金框」，是界面整体偏色
            return False
        return True

    def has_crit_border(self, texts=None, subject=None, quiet=False):
        """科目按钮外圈有没有彩虹边框（= 有满经验器材，训练会暴击）。

        框常驻、不需要选中（用户 2026-10-27），所以按科目名定位那一行；
        没有指定科目时退回「决定按钮所在行」。
        只采样按钮**边缘一圈**：按钮内部的科目图标（西瓜/鞋）有绿色/红色，
        采样整块会把普通科目误判成彩虹（实训 2026-10-26）。

        2026-10-31 重标定（用户：「刚才那轮只有一个彩框，怎么出现了两个」）：
        实拍帧 `logs/debug/1031-195131_subject04.jpg` 里只有「投射」带彩虹边，
        日志却同时给「弹跳」记了彩虹 1（占比 0.214，只比旧门限 0.20 高 0.014）。
        在那三张存盘帧上重算（`logs/_crit_calib.py`）：
            半窗 ±0.060h（旧）：彩框 0.51~0.56，噪声行 0.15~0.23  ← 与门限重叠
            半窗 ±0.050h（新）：彩框 0.27~0.39，噪声行 0.00~0.11  ← 分得开
            半窗 ±0.045h：真彩框掉到 0.09~0.16（把真边框切掉了，会漏）
        所以半窗收到 0.050h，并补一条**相对判据**（同金框）：目标行还要明显高于
        其它行里最低的那个 —— 只有整页都带杂色时才挡得住，正常页面上由门限决定。

        2026-10-31 20:31 又调了一次下限（用户：「刚才星期四有个彩边，没认到吗」）：
        第 5 周星期四「投射」满经验 1、实机有彩边，占比却只有 **0.157**，被 0.22 挡掉。
        同一时刻其它行全是 0.000 —— 说明噪声在 0.050h 半窗下其实塌到 0 附近，
        0.22 是拿早期「强彩框」样本（0.27~0.39）定的，偏高。现在下限 **0.13**：
        真彩框下界 0.157，噪声上界 0.109（唯一一例，其余 0.000~0.003）。
        **注意彩边会闪**（同一科目不同帧 0.157 / 0.318 / 0.343 都出现过），
        单帧占比只是下界，别再据此往上抬门限。
        """
        frame = self.frame
        if frame is None:
            return False
        texts = texts if texts is not None else self._ocr_region()

        subjects = [t for t in texts
                    if t.name.strip() in labels.TRAINING_SUBJECTS
                    and (t.x + t.width / 2) / max(self.width, 1) > 0.7]
        target = None
        if subject:
            target = next((t for t in subjects if t.name.strip() == subject), None)
            if target is None:
                # 指名了科目却找不到，不能拿别的行顶替（2026-10-27 事故：把投射的
                # 金框记到防守头上，两个科目同分，真金框科目被挤掉）
                return False
            cy = target.y + target.height / 2
        else:
            decide = self.match_text(texts, labels.BUTTONS["decide"])
            if decide is None:
                return False
            sel_cy = decide.y + decide.height / 2
            if subjects:
                target = min(subjects,
                             key=lambda t: abs((t.y + t.height / 2) - sel_cy))
                cy = target.y + target.height / 2
            else:
                cy = sel_cy

        ratio = self._crit_ring_ratio(frame, cy)
        others = sorted(self._crit_ring_ratio(frame, t.y + t.height / 2)
                        for t in subjects if t is not target)
        b_min = others[0] if others else 0.0
        b_med = others[len(others) // 2] if others else 0.0
        # 2026-10-29：彩框在度假页也漏识别，占比一直打出来（校准用）
        # 2026-11-01：同 has_gold_border —— quiet 以前没人读，候选扫描每拍照刷一行。
        if not quiet:
            self.log_debug(f"科目彩框：{target.name.strip() if target else '当前行'}"
                           f" 占比 {ratio:.3f}，其它行最低 {b_min:.3f}"
                           f"／中位 {b_med:.3f}（门限 {CRIT_RING_MIN}）")
        return ring_is_border(ratio, b_min,
                              floor=CRIT_RING_MIN, factor=CRIT_RING_FACTOR)

    def _crit_ring_ratio(self, frame, cy):
        """量以 cy 这一行为中心的彩虹环带占比。同一帧内缓存：
        一次选科目要量 6 行（目标 + 其它行做基线），别重复算 HSV。"""
        cache = getattr(self, "_crit_cache", None)
        if cache is None or cache.get("frame") is not frame:
            cache = {"frame": frame, "ratios": {}}
            self._crit_cache = cache
        key = int(cy)
        if key not in cache["ratios"]:
            cache["ratios"][key] = self._crit_ring_ratio_raw(frame, cy)
        return cache["ratios"][key]

    @staticmethod
    def _crit_ring_ratio_raw(frame, cy):
        h, w = frame.shape[:2]
        x1, x2 = int(w * 0.74), int(w * 0.98)
        y1 = max(0, int(cy - h * CRIT_RING_HALF_H))
        y2 = min(h, int(cy + h * CRIT_RING_HALF_H))
        roi = frame[y1:y2, x1:x2]
        if roi.size == 0:
            return 0.0
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        hue, sat, val = cv2.split(hsv)
        magenta = (sat > 90) & (val > 120) & (hue >= 125) & (hue <= 175)
        green = (sat > 90) & (val > 120) & (hue >= 35) & (hue <= 90)
        ring = np.zeros(roi.shape[:2], dtype=bool)
        t = max(4, int(h * 0.008))
        # 2026-10-30 修：原先取整圈 + x 只到 0.93w。
        # 实测（logs/debug/1030-154728_subject07.jpg，第 1 行「投射」明显有彩框）
        # 整圈 0.66~0.93w = 0.197，差 0.003 没过门限 → 判「无彩框」，
        # 于是把第一位带彩框的科目录成了 0 分，选了别的。
        # 原因：左右两条环带一条落在按钮外背景、一条落在按钮内部渐变，纯噪声。
        # 改成只采**上下两条边**、x 覆盖到按钮真实右边缘（0.74~0.98w）。
        ring[:t, :] = True
        ring[-t:, :] = True
        hit = (magenta | green) & ring
        return float(hit.sum()) / max(int(ring.sum()), 1)

    def scene_names(self, texts):
        """过滤出训练场景里飘在角色头顶的名字。"""
        x1, y1, x2, y2 = Defs.region("scene_names")
        skip = {"失败率", "决定", "训练", "休息", "比赛", "商店", "出行", "跳过"}
        found = []
        for t in texts:
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (x1 <= cx <= x2 and y1 <= cy <= y2):
                continue
            s = t.name.strip()
            if s in skip or s in labels.TRAINING_SUBJECTS:
                continue
            # 2026-12-03：名字牌 OCR 会把两字名拆丢一个字（实拍「野上」只剩
            # 「野」）；「同」这类名字牌上的标签字也会混进来。单字只在能唯一
            # 补全成角色表里的名字时收，其余丢弃。
            if len(s) == 1:
                full = [n for n in roster.all_rows()
                        if n.startswith(s) or n.endswith(s)]
                if len(full) != 1:
                    continue
                s = full[0]
            if 1 <= len(s) <= 4 and all("\u4e00" <= ch <= "\u9fff" for ch in s):
                found.append(s)
        return found

    def reread_scene_names(self):
        """名字带单独裁出来放大重读一次（只 1 次 OCR）。

        2026-12-03：整帧 OCR 对小字名字漏检，按名字带裁剪放大能补回。
        2026-12-12（40 帧实拍）：整条带 1 次 OCR 与整帧 37/40 完全一致，
        还多找回 1 个名字；旧的 20 个 9% 滑窗多出来的名字全是单字碎片
        （「里」被补成「清水万里」），没有多读出一个真队友。所以不再滑窗。

        放大倍数按 OCR 的 det_limit 定：1463 宽时 1.4x；1920 宽时整条带
        1.4x 会被 det_limit 缩回 1536，白放大，所以上限按 det_limit 算。
        """
        frame = self.frame
        if frame is None or not frame.any():
            return []
        h, w = frame.shape[:2]
        # 用户框注（2026-12-03）：名字牌都在 y≈0.40-0.44、高 0.04-0.05，
        # x 随角色站位浮动 0.10-0.73；整帧 OCR 漏的是**检测**这一步。
        x1, y1, x2, y2 = 0.04, 0.385, 0.76, 0.455
        band = frame[int(h * y1):int(h * y2), int(w * x1):int(w * x2)]
        if band.size == 0:
            return []
        bw = band.shape[1]
        scale = min(1.4, (DET_LIMIT_SIDE_LEN - 36) / bw)
        big = band if scale <= 1.0 else cv2.resize(
            band, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        try:
            boxes = self.ocr(frame=big) or []
        except Exception:                              # noqa: BLE001
            return []
        names = []
        for t in boxes:
            s = self.canon_scene_name(t.name)
            if s:
                names.append(s)
        return list(dict.fromkeys(names))

    def read_captain_name(self, texts=None):
        """底部中间那行队长名字（区域见 Defs.CAPTAIN_NAME_AREA）。

        传 `texts` 就复用本拍已识别的帧（`handle_captain` 第一拍判据），
        不传才自己再 OCR 一次。
        """
        x1, y1, x2, y2 = Defs.CAPTAIN_NAME_AREA
        best = None
        for t in (self._ocr_region() if texts is None else texts):
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (x1 <= cx <= x2 and y1 <= cy <= y2):
                continue
            if len(t.name.strip()) < 2:
                continue
            if best is None or t.width > best.width:
                best = t
        return best.name.strip() if best is not None else None

    def read_team_captain(self, texts):
        """「选择队友」页：固定识别框 `Defs.region("team_captain")` 里的队长名牌。

        2026-12-30 用户口径：队长名牌固定在「指导」徽章右侧（1600x900 实拍：
        SSR野上 (662,531)-(789,593) / SSR百目鬼 (663,525)-(817,593)），
        直接读固定框里的角色名 → 角色表全名；框里没有可识别的名字就返回 None
        （不按最近名字猜，避免队长名牌漏读时误认成远处队友）。
        """
        x1, y1, x2, y2 = Defs.region("team_captain")
        best = None
        for t in texts or []:
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (x1 <= cx <= x2 and y1 <= cy <= y2):
                continue
            name = self.canon_scene_name(t.name)
            if not name or name == "球队经理":
                continue
            # 框里正常只有队长名牌；万一 OCR 多框，取最宽的（完整名牌）
            if best is None or t.width > best[0]:
                best = (t.width, name)
        return best[1] if best else None

    def read_team_style(self, texts):
        """「选择队友」页：右上「队伍能力」第一行（人数最多的流派）→ 流派名。

        2026-12-30 用户口径：流派不再按队长查角色表 —— 4 带 1 时队长是少数派，
        按右上角显示人数最多的那个流派跑。固定识别框 `Defs.region("team_style")`。
        """
        from src.tasks.training.strategy import styles

        x1, y1, x2, y2 = Defs.region("team_style")
        for t in texts or []:
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (x1 <= cx <= x2 and y1 <= cy <= y2):
                continue
            s = (t.name or "").strip()
            for style in styles.STYLES:
                if style in s:
                    return style
        return None

    def _card_texts(self, texts, idx):
        x1 = 0.05 + idx * 0.31
        x2 = x1 + 0.28
        return [t for t in texts if x1 <= (t.x + t.width / 2) / self.width <= x2]

    def skill_card_slots(self, texts):
        """三张技能卡里**有名字行**的槽位集合（0/1/2）。

        为什么需要它（2026-10-31 用户核对「监控页 7240 vs 注册球员页 7376」）：
        点完卡之后游戏会把选中的那张飞出、剩下两张左移，但顶上「请选择1个技能」
        还在，handler 会再认领一拍：空槽位读成「道具0(0.000)」、变暗的两张卡
        `_card_quality` 一律兜底成白，于是白记一个「技能+1（白）」。
        一局 5 次三选一就虚增 5 个白（+125 分），而金从来不会虚增
        （退场帧一律判白）—— 和用户观察到的「金对、白错」完全一致。

        判据只看**名字行**（cy≈0.43，cx 离哪个卡心最近就算哪个槽位），
        不看底部信息栏（得分手/控卫/能力详情在 cy≈0.88~0.93，天然被 cy 过滤掉）。
        """
        slots = set()
        for t in texts:
            cy = (t.y + t.height / 2) / self.height
            if abs(cy - SKILL_NAME_CY) > SKILL_NAME_CY_TOL:
                continue
            cx = (t.x + t.width / 2) / self.width
            if not 0.1 <= cx <= 0.9:
                continue
            nearest = min(range(len(Defs.SKILL_CARDS)),
                          key=lambda i: abs(cx - Defs.SKILL_CARDS[i][0]))
            slots.add(nearest)
        return slots

    def skill_card_names(self, texts):
        """三张技能卡**名字行**上的技能名 → `{槽位: 名字}`（认不出就不给）。

        判据和 `skill_card_slots` 同一套（cy≈0.43，cx 离哪个卡心最近），
        只是把「这一槽有没有名字」变成「这个名字是什么」。用途：日志里记下
        选的是哪张，事后对账不用再靠点击坐标反推（2026-11-10 核分数差异时
        就是这么反推的，一局 45 张卡）。

        同一张卡在名字行常被读成多个框（`logs/events/1110-112907`：
        `['速度强势', '★★', '速', '速度强势']`，`速` 是图标碎片、`★★` 是等级），
        所以只收「≥2 字、不含 ★/数字/百分号」的名字，同一槽取最长的那个。
        """
        out = {}
        for t in texts:
            cy = (t.y + t.height / 2) / self.height
            if abs(cy - SKILL_NAME_CY) > SKILL_NAME_CY_TOL:
                continue
            cx = (t.x + t.width / 2) / self.width
            if not 0.1 <= cx <= 0.9:
                continue
            name = t.name.strip()
            if len(name) < 2 or re.search(r"[★☆0-9%＋+/*]", name):
                continue
            idx = min(range(len(Defs.SKILL_CARDS)),
                      key=lambda i: abs(cx - Defs.SKILL_CARDS[i][0]))
            if len(name) > len(out.get(idx, "")):
                out[idx] = name
        return out

    def _card_quality(self, frame, idx):
        """判断技能卡品质，返回 3=彩色 / 2=金色 / 1=白色。

        评分公式里技能价值差一倍（75 / 50 / 25），所以必须先分清金色和白色。
        判据用卡片上部色带的**暖色像素的平均 G 通道**：
        橙色 (255,145,0) 的 G≈145 → 彩色；金色 (255,215,0) 的 G≈215 → 金色；
        白/蓝卡没有暖色带 → 白色。
        实测日志里会打印 G 均值，方便以后校准。
        """
        if frame is None:
            return 1
        h, w = frame.shape[:2]
        x1 = int(w * (0.07 + idx * 0.32))
        x2 = int(w * (0.07 + idx * 0.32 + 0.24))
        y1, y2 = int(h * 0.20), int(h * 0.34)
        roi = frame[y1:y2, x1:x2]
        if roi.size == 0:
            return 1
        b, g, r = roi[:, :, 0].astype(int), roi[:, :, 1].astype(int), roi[:, :, 2].astype(int)
        warm = (r > 185) & (b < 120) & (g > 90)
        ratio = float(warm.mean())
        if ratio < 0.12:
            return 1
        mean_g = float(g[warm].mean())
        self.log_debug(f"技能卡{idx + 1} 暖色 {ratio:.2f} G均值 {mean_g:.0f}")
        return 3 if mean_g < 185 else 2

    # 事件选项的「水平长条」形态（图像检测，不读文字）。
    # 2026-12-19 实拍 1600x900（logs/1219-094356_接手/debug/1219-094715_noresp3s）：
    # 三条白底圆角长条 宽≈0.54w / 高≈0.085h / cx=0.50、cy=0.34/0.47/0.60；
    # docs/shots 的 event-item3 / event-vertical3 / story-choice / sim-software /
    # izumi-question / event-choice-agree（彩底+左侧头像）/ pay-to-play 同形态。
    # 阈值全按画幅比例，不写死像素，换分辨率不用重调。
    CHOICE_BAR_BRIGHT = 210          # 灰度亮度：白底≈245，彩底/渐变条也 >210
    CHOICE_BAR_W = (0.35, 0.70)      # 长条宽 / 屏宽
    CHOICE_BAR_H = (0.04, 0.12)      # 长条高 / 屏高
    CHOICE_BAR_CX = (0.40, 0.60)
    CHOICE_BAR_CY = (0.18, 0.78)
    CHOICE_BAR_MIN_ASPECT = 3.0

    def choice_bars(self, frame=None):
        """事件页 2/3 选 1 的「水平圆角长条」选项框（只看图像形态，不读文字）。

        用户 2026-12-19 口径：选项内容改了不该再补判据，认「长条」这个形态本身。
        做法：亮填充连通域 + 闭合文字/头像缺口 → 按宽高比/居中/长宽比筛。
        白底和彩底都命中；结果页/报告页由 `choice_bar_options` 的页面闸门挡掉。
        返回按 y 从上到下的 Box 列表（name="选项长条"）。
        """
        image = self.frame if frame is None else frame
        if image is None:
            return []
        h, w = image.shape[:2]
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        mask = (gray > self.CHOICE_BAR_BRIGHT).astype(np.uint8) * 255
        # 闭合条内文字/头像留下的暗洞；3%w × 1.5%h 只补洞，不会把相邻长条连起来
        # （实测条间距≈0.13h，远大于 0.015h）。
        mask = cv2.morphologyEx(
            mask, cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_RECT,
                                      (max(3, int(w * 0.03)),
                                       max(3, int(h * 0.015)))))
        n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask, 8)
        boxes = []
        for i in range(1, n):
            x, y, bw, bh, _area = stats[i]
            if not (self.CHOICE_BAR_W[0] * w <= bw <= self.CHOICE_BAR_W[1] * w):
                continue
            if not (self.CHOICE_BAR_H[0] * h <= bh <= self.CHOICE_BAR_H[1] * h):
                continue
            cx = (x + bw / 2) / w
            cy = (y + bh / 2) / h
            if not (self.CHOICE_BAR_CX[0] <= cx <= self.CHOICE_BAR_CX[1]):
                continue
            if not (self.CHOICE_BAR_CY[0] <= cy <= self.CHOICE_BAR_CY[1]):
                continue
            if bw / max(bh, 1) < self.CHOICE_BAR_MIN_ASPECT:
                continue
            boxes.append(Box(name="选项长条", x=int(x), y=int(y),
                             width=int(bw), height=int(bh)))
        boxes.sort(key=lambda b: b.y)
        return boxes

    def choice_bar_options(self, texts):
        """长条选项 + 条内 OCR 文本；带页面闸门，返回空 = 本页不能按长条选。

        闸门：有「下一步」= 结算/报告页（park-result 的「工资/获得」两条不是选项）；
        命中别的页面签名 = 让位（和 handle_event_choice 同一口径）。
        文字只用来「选哪条」，认形完全靠 `choice_bars`。
        """
        bars = self.choice_bars()
        if len(bars) < 2:
            return []
        if self.match_text(texts, "下一步") is not None:
            return []
        from src.tasks.training import page_signatures
        if page_signatures.page_is_other(self, texts, "event_choice"):
            return []
        opts = []
        for bar in bars:
            inside = [t for t in texts
                      if bar.x <= t.x + t.width / 2 <= bar.x + bar.width
                      and bar.y <= t.y + t.height / 2 <= bar.y + bar.height]
            names = [t for t in inside
                     if 2 <= len(t.name.strip()) <= 30
                     and not t.name.strip().isdigit()]
            name_box = max(names, key=lambda t: t.height) if names else None
            opts.append({
                "bar": bar,
                "name_box": name_box,
                "name": name_box.name.strip() if name_box else "?",
                "effects": [t for t in inside if any(ch.isdigit() for ch in t.name)],
            })
        return opts

    # 选项文字里括号包的附加信息（「(消耗10零用钱)」/「（消耗20精力）」）。
    # 价格/消耗写在括号里，不算选项正文 —— 判数字之前先剥掉。
    _OPTION_PAREN_RE = re.compile(r"[（(【\[][^）)】\]]*[）)】\]]")

    @classmethod
    def _option_body(cls, name):
        """去掉选项名里括号包的那一段，数字判据只看剩下的正文。

        2026-12-10 实跑（`logs/1210-134513_接手/debug/1210-134754_noresp3s`）：
        角色事件二选一「让我接着玩吧(消耗10零用钱) / 再也不玩了」，带数字的那条
        被 `[0-9%]` 整条排掉，只剩 1 项 → 两条判据都认不出选项 →
        `handle_dialog_continue` 一直点右上「跳过」，兜底点屏幕中间正好压中
        **第二个**选项（用户看到的就是这个）。
        剥括号后 455 帧存证里只有这一页的 2 帧结论变化，没有别的页面受影响。
        """
        return cls._OPTION_PAREN_RE.sub("", name)

    def choice_candidates(self, texts):
        """屏幕中部的竖向选项候选（事件 / 对话三选一），按 y 从下到上排序。

        只做形态判断：同一列、竖排、短文本；**不要求白底**。
        用途：跳过按钮是灰的时，先认出选项，别让 dialog_continue 去点灰按钮。
        训练动画页的「训练加成/表情加成」是横向三个，分组后每组只有 1 个，
        不会误判成竖向选项。
        """
        ui = {"下一场", "下一步", "跳过", "确定", "取消", "关闭",
              "继续", "领取", "开始训练"}
        cands = []
        for t in texts:
            s = t.name.strip()
            if s in ui or s in labels.WEEKEND_PLACES or self.is_decor(s):
                continue
            if re.search(r"[0-9%]", self._option_body(s)):
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (0.22 <= cx <= 0.78 and 0.20 <= cy <= 0.72):
                continue
            if not (2 <= len(s) <= 20):
                continue
            # 选项名是短名词：带句读的台词、学校名都不是选项。
            # 2026-10-26 周末首页把「眼镜的度数又上涨了，教练 / 您可以陪我去配一副
            # 新的吗？/ 北空之丘女子高校」当成三选一，每拍点第一个导致卡死。
            # 选项名是短名词：带句读的台词、学校名都不是选项。
            if re.search(r"[，。？！、；：]", s):
                continue
            if re.search(r"(高校|公学|中学|大学|学校)$", s):
                continue
            # 选项名是中文短名词；纯拉丁字母是背景招牌。
            # 2026-12-10 实拍 `1210-125208_接手/unknown/1210-125338_unknown_s96`：
            # 杯子上的 TEA / SODA 和真选项「答应她们 / 拒绝她们」各成一组，
            # 平票时 max() 取了靠上那组 → 居中校验差 0.069 超限 → 整页没人认领。
            if not any("\u4e00" <= ch <= "\u9fff" for ch in s):
                continue
            # 选项是普通字号；「备战 / 东部大赛」这种大标题/大按钮不算。
            if t.height > self.height * 0.08:
                continue
            cands.append(t)

        groups = []
        for t in sorted(cands, key=lambda x: x.y):
            cx = (t.x + t.width / 2) / self.width
            placed = False
            for g in groups:
                gx = (g[-1].x + g[-1].width / 2) / self.width
                if abs(gx - cx) < 0.12 and 0 < (t.y - g[-1].y) / self.height < 0.25:
                    g.append(t)
                    placed = True
                    break
            if not placed:
                groups.append([t])
        if not groups:
            return []
        group = max(groups, key=len)
        return group if len(group) >= 2 else []


    def options_not_paragraph(self, texts):
        """2026-10-29 新事件：选项是**各自居中的整句**，不是左对齐的段落。

        真帧 docs/shots/2026-10-29-event-sim-software.png（1549x871）：
            只是模拟软件而已，让她们试试 (371,299,714,97)
            不许她们乱来                 (647,440,253,44)
        两条左边缘差 276px、宽度差 461px；而对话/关卡列表/本周总结都是
        **左对齐等宽**的段落（左边缘几乎相同）。所以这里只认「左边缘不齐」的
        2 行以上，避免把对话当选项（2026-10-26 卡死事故）。

        2026-11-02 实跑（第3周 星期六 校门口）：队长的台词是**居中气泡**
        （「和名雪同学约好了在游戏厅见 / 面，快迟到了一」），再加一条
        「今天餐厅缺人，快去看看吧！」和学校名 —— 日志原文
        `事件选项（整句）：面，快迟到了一、北空之丘女子高校、今天餐厅缺人，
        快去看看吧！ → 选第一个「面，快迟到了一」`，
        紧接着 `left_click 面，快迟到了一 (1014, 245)`：在对话框里空点一下。
        这几个框能通过「左边缘不齐 / 宽度不齐 / 同列」的全部判据
        （气泡续行的左边缘和上一行根本不在一起），内容上也没法排除。
        所以先判页面：**有「出行」按钮的校门口/训练日首页不是事件页**。
        """
        # 事件页是全屏浮层，从不出现「出行」入口（那是主界面的按钮）。
        if self.match_text(texts, "出行") is not None:
            return []
        ui = {"下一步", "下一场", "跳过", "确定", "取消", "关闭",
              "继续", "领取", "开始训练"}
        rows = []
        for t in texts:
            s = t.name.strip()
            if s in ui or s in labels.WEEKEND_PLACES or self.is_decor(s):
                continue
            if re.search(r"[0-9%]", self._option_body(s)) or not (2 <= len(s) <= 30):
                continue
            # 学校名「北空之丘女子高校」是主界面的标题，永远不是选项
            # （choice_candidates 早就有这条，这里补上）。
            if re.search(r"(高校|公学|中学|大学|学校)$", s):
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if not (0.30 <= cx <= 0.70 and 0.20 <= cy <= 0.72):
                continue
            if t.height > self.height * 0.13:
                continue
            rows.append(t)
        if len(rows) < 2:
            return []
        rows.sort(key=lambda t: t.y)
        # 同一列 = 只取中心 x 最集中的一组。右侧立绘/角色名也会通过上面的形态过滤
        # （PP-OCRv6 把「樱海」读成 2 字、高度 100px），把它算进来会把整组排出同一列。
        groups = []
        for t in rows:
            cx = (t.x + t.width / 2) / self.width
            for group in groups:
                if abs(group["cx"] - cx) <= 0.10:
                    group["rows"].append(t)
                    break
            else:
                groups.append({"cx": cx, "rows": [t]})
        rows = max(groups, key=lambda g: len(g["rows"]))["rows"]
        if len(rows) < 2:
            return []
        lefts = [t.x for t in rows]
        widths = [t.width for t in rows]
        if max(lefts) - min(lefts) <= self.width * 0.05:
            return []                      # 左对齐 = 段落，不是选项
        if max(widths) - min(widths) <= self.width * 0.10:
            return []                      # 等宽换行 = 段落
        return rows

    def _yellow_buttons(self):
        """找屏幕下半部分的黄色按钮框（事件选项 / 确认按钮）。

        事件按钮是「白底 + 黄色圆角边框」，所以用黄色 mask 找外框，
        再做闭运算把文字/图标造成的断口补上。返回 (x, y, w, h) 列表。
        """
        frame = self.frame
        if frame is None:
            return []
        h, w = frame.shape[:2]
        y0 = int(h * 0.60)
        roi = frame[y0:, :]
        b = roi[:, :, 0].astype(int)
        g = roi[:, :, 1].astype(int)
        r = roi[:, :, 2].astype(int)
        mask = ((r > 200) & (g > 150) & (b < 120)).astype(np.uint8)
        kx = max(3, w // 240)
        ky = max(3, h // 240)
        mask = cv2.morphologyEx(
            mask, cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_RECT, (kx, ky)))
        n, _lab, stats, _cent = cv2.connectedComponentsWithStats(mask, 8)
        boxes = []
        for i in range(1, n):
            x, y, ww, hh, _area = stats[i]
            if ww < w * 0.12 or hh < h * 0.045:
                continue
            if ww > w * 0.95 or hh > h * 0.35:
                continue
            boxes.append((int(x), int(y + y0), int(ww), int(hh)))
        return boxes

    def _has_white_band(self, t):
        """文字所在的那条横带是不是白底（事件选项按钮）。

        竖向 3 选 1 的真按钮是「白底彩边」；训练动画的「训练加成/表情加成」
        是深色背景上的文字，白底占比很低。用这一条把两者分开。
        """
        frame = self.frame
        if frame is None:
            return False
        h, w = frame.shape[:2]
        cy = int(t.y + t.height / 2)
        y1, y2 = max(0, cy - 10), min(h, cy + 10)
        x1, x2 = int(w * 0.22), int(w * 0.78)
        roi = frame[y1:y2, x1:x2]
        if roi.size == 0:
            return False
        b = roi[:, :, 0].astype(int)
        g = roi[:, :, 1].astype(int)
        r = roi[:, :, 2].astype(int)
        bright = (b > 195) & (g > 190) & (r > 180)
        return float(bright.mean()) > 0.50

    def theme_tag_red_ratio(self, box):
        """题材卡片「标签」文字里**红色**像素占高饱和像素的比例（0~1）。

        用户口径（2026-11-02，第二次修正）：「优先红色，都一样就选中间」——
        判据只问「这张卡的标签是不是红字」，**不**问「哪张跟别人不一样」。
        三种实测样本（1549x871）：
          - 白字 + 蓝底（普通卡）：饱和像素几乎全是蓝底（色相 100），红占比 0.00；
          - **粉/红字**（天赋卡 `#权谋`，或三张全红的 `#悬疑/#治愈/#爽文`）：
            红像素落在色相 0 与 170 两侧，占比 0.27 上下；
          - 白字 + 白底（`#权谋` 那次的底色）：饱和像素只剩字，占比接近 1.0。
        分母用「高饱和 + 亮」的像素而不是整框：OCR 框大小随字数变，绝对数不可比。
        """
        frame = self.frame
        if frame is None:
            return 0.0
        h, w = frame.shape[:2]
        x1, y1 = max(0, int(box.x)), max(0, int(box.y))
        x2 = min(w, int(box.x + box.width))
        y2 = min(h, int(box.y + box.height))
        roi = frame[y1:y2, x1:x2]
        if roi.size == 0:
            return 0.0
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        hue, sat, val = cv2.split(hsv)
        colorful = (sat > 80) & (val > 140)
        total = int(colorful.sum())
        # 框里几乎没有彩色像素（页面刚淡入 / 白底白字）→ 判「不是红字」，
        # 不用 0/0 造一个假 0.0 去跟别人比。
        if total < 30:
            return 0.0
        # 红色：色相在 0 附近，或折回 180 那一侧（洋红/粉）。橙黄（色相 20~35）不算红。
        red = colorful & ((hue <= labels.THEME_RED_HUE_MAX) | (hue >= labels.THEME_RED_HUE_MIN_HIGH))
        return float(red.sum()) / total
