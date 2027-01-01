"""商店（买器材/手册）：**地点模块**。

用户 2026-11-01 的架构（见 `docs/ARCHITECTURE.md`）：
每个地点有自己的模块，只管自己的判断。

界面（实机 2026-10-26）：
- 左侧商品卡：名称 + 剩余数量 + 价格（100 / 60 / 45），**卡片底色 = 品质色**；
- 右侧是选中商品的详情和**黄色购买条**（价格就在条上）；
- 右上角 X 关闭；顶栏金币是专注条右边那个独立数字。

用户口径（2026-10-26）：
- 平时只买金卡和紫卡（蓝/白不买）；
- **不清空**（2026-11-05 用户口径：比赛日也不清空，不再有「赛前把钱花光」这条）。

所以这里一拍只买**一件**：买完不关店，下一拍重新 OCR 再决定；
按策略买不动了 / 钱花光了才关店。

2026-11-05 用户口径：进了店就按「商店购买策略」正常顺序买，**不清空**。

2026-12-17 用户口径（**取代** 11-11/11-13 的「全流派同一顺序」）+ 2026-12-19 商店流：
- 现金类（老板的馈赠 / 大乐透）永远最先；
- 通用：**神之庇佑永不买**（`SHOP_NEVER_BUY`）；训练专属商品（牛奶/同心护符/
  教程·指导书·手册/教科书）只有训练流买（catalog exclusive 过滤）；
- **秘籍/属性饮料（attribute 类）最后一天（第 7 周周日）之前只有商店流能买**
  （`Style.early_attribute`），且只买已确认属性的（详情读出 attribute 或图鉴已登记）；
  其余流派禁到第 7 周周日，日期读不到按保守；
- 第 1–6 周（及日期读不到）：
  - **训练流**：精力 → 训练专属档（**牛奶 → 同心护符 → 器材指导教程/指导书
    （同级）→ 各科教科书**，均为 catalog 训练流 exclusive）；
  - **扭蛋流 / 小游戏流 / 未知**：只买 精力；
  - **商店流**：现金 → 精力 → 已确认属性（沿用现有排序），仍受专属/永不买过滤；
- 第 7 周：原 `final_week` 过滤保留（牛奶/精力/训练/器材/教科书已无价值）；
  非商店流周一到周六属性仍禁 → 实际只剩现金；商店流可买属性（周一到周五留 120，
  周六起不留）；周日 `final_match` 所有流派只买 0 元 + 属性（蓝也买、白不买）清余额；
- 牛奶/精力不按颜色筛；其余（含属性）蓝/白不买，最后一天蓝买白不买；
- 精力恢复类（`stamina`）过缺口门槛（`shop_stamina_gate`）；精力增益类
  （`stamina_enhance`：特训牛奶 / 烤甘薯）流派通用、不判缺口、优先级仅次于恢复类；
  买完仍须遵守 120 预留（目标卡未齐时）；雪原第一周只买这两类精力商品。
"""

from src.tasks.ui import labels
from src.tasks.training import attributes
from src.tasks.training import codex
from src.tasks.training import params
from src.tasks.training import roster
from src.tasks.training import season
from src.tasks.training.constants import (LATE_SHOP_FROM_WEEK,
                                          SHOP_BASE_CATEGORY, SHOP_BLUE_OK_FROM_WEEK,
                                          SHOP_ITEMS, SHOP_ITEM_PREFIX,
                                          SHOP_NEVER_BUY,
                                          SHOP_SEASON_WEEKS,
                                          SHOP_STAMINA_ITEMS,
                                          SHOP_TRADE_ATTRIBUTE,
                                          SHOP_TRADE_STAMINA_MAX_FLOOR,
                                          STAMINA_RECOVER_GAP_MIN)
from src.tasks.training.strategy import styles
from typing import NamedTuple


class ShopRank(NamedTuple):
    """商店排序键：**字段顺序就是优先级**，改顺序等于改行为（19 条基线用例兜底）。

    2026-11-15 从匿名 10 元组提出来：原来全靠数位置，加一维就得改下标。
    """

    group: int
    quality: int
    paid: int
    slot: int
    attr_sub: int
    unknown: int
    target_penalty: int
    neg_value: float
    price: int
    y: int
    item: dict

# 星期 → 数字（用来算剩余训练日）
WEEKDAY_INDEX = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                 "六": 6, "日": 7, "天": 7}

# 时限商品至少还要有这么多训练日才值得买（兑现不了就不买）
SHOP_MIN_DAYS_LEFT = {"stamina_enhance": 3, "textbook": 2,
                      "equipment_boost": 2}

# 2026-12-20 用户口径：比赛日/周末不买「当天训练才能兑现」的限时增益
# （特训牛奶归 stamina_enhance，但它是限时训练增益，按名字单独列）
SHOP_TRAINING_TIMED_CATS = ("equipment_boost", "textbook", "training")
SHOP_TIMED_ENHANCE = ("特训牛奶",)

# 地点名（地图上的按钮文字 / 状态里的键）
PLACE = "商店"

# 关店的兜底坐标（右上角 X）。X 中心在三档分辨率的实测帧里都是 (0.929, 0.162)：
# 1463x823 框 (1344,120,26,27)、1920x1080 (1749,143,72,67)、1548x871 (1412,115,54,51)。
# 旧值 (0.94, 0.11) 是 y=0.11 的错位值（2026-12-10 用户反馈「点高了」）：
# 823 高时点 (1375,90)，真 X 在 (1357,133)，高了 43px。
# 实测新版雪原商店 X 墨迹中心 (1489,146)/1600x900（2026-12-24）
EXIT_COORDS = (0.931, 0.162)


class ShopPlace:
    """商店的判断与状态。**不点击**，只给判断。"""

    # 2026-12-17 用户口径（合并 11-12 的类别优先 + 12-17 训练流专属档）：
    # 顺序 = 现金 → 精力 → 训练流专属档（牛奶 → 同心护符 → 教程/指导书 →
    # 同品质优先科目的教科书）→ 其余按 彩/金/紫；蓝/白不买。
    # 牛奶/精力是功能性商品，不按颜色筛。
    SHOP_BUY_QUALITIES = ("彩", "金", "紫")
    SHOP_QUALITY_RANK = {"彩": 0, "金": 1, "紫": 2}

    # 2026-11-13 用户口径：**同品质内**的先后（教程/指导书与教科书现为训练流专属）
    #   器材指导教程 / 器材指导书（同级，按数值分先后） → 器材手册 → 教科书 → 属性
    # 名字认不出时退回类别档，OCR 错字只会掉档、不会让商品消失。
    SHOP_SLOT_RULES = (
        ("器材指导教程", 0),
        ("器材指导书", 0),
        ("器材手册", 1),
        ("教科书", 2),
    )
    SHOP_SLOT_BY_CATEGORY = {"training": 0, "textbook": 2,
                             "equipment_boost": 1, "attribute": 3,
                             "stamina_enhance": 0}

    # ---------- 详情面板效果文本（2026-11-12） ----------
    # 商品卡只显示「名字 + 价格 + 品质底色」，**效果要选中卡片后看右侧详情**。
    # 靠 `SHOP_ITEMS` 推类别必须图鉴点亮，而每个账号点亮进度不同 → 不成立。
    # 所以改成「点卡选中（不花钱）→ OCR 右侧 → 按游戏给的效果文案判类别」，
    # 商品表降级成缓存/兜底。效果文案来自 `logs/captures/codex/codex_items.tsv`。
    #
    # 顺序有意义：先否后肯、先具体后宽泛。
    #   - 「随机属性-10」（苦味）必须排在「随机属性」（属性）之前；
    #   - 「训练等级」（教科书）必须排在「投射」之前；
    #   - 「训练消耗精力-40%」（牛奶）不能命中「训练精力消耗+10%」（器材教程）。
    SHOP_EFFECT_RULES = (
        ("商店道具效果", "shop_effect"),   # 鹿神护符：商店流专属，道具效果+10%
        ("零用钱", "cash"),
        ("必定成功", "training"),          # 神之庇佑：训练流专属
        ("队友训练", "training"),          # 同心护符：训练流专属
        ("随机属性-", "stamina"),          # 苦味饮料：回精力，随机属性-10
        ("什么都没发生", "stamina"),       # 怪味饮料：回精力，可能白花钱
        ("训练消耗精力-", "stamina_enhance"),  # 特训牛奶：精力增益类
        ("训练等级", "textbook"),         # 投射训练等级+1
        ("器材熟练度", "equipment_boost"),  # 全部器材熟练度+10
        ("器材暴击训练收益", "equipment_boost"),
        # 2026-12-28：苦荞茶「本局精力上限-10，随机一个属性+100」是换上限的
        # 负收益商品，必须排在「精力上限」之前归属性，不能当 stamina_max。
        ("精力上限-", "attribute"),
        ("精力上限－", "attribute"),
        ("精力上限", "stamina_enhance"),
        ("精力+", "stamina"),
        ("全属性", "attribute"),
        ("推荐属性", "attribute"),
        ("随机一个属性", "attribute"),
        ("随机属性", "attribute"),
        ("随机获得", "attribute"),
        ("投射", "attribute"),
        ("弹跳", "attribute"),
        ("防守", "attribute"),
        ("运控", "attribute"),
        ("体能", "attribute"),
        ("意识", "attribute"),
    )

    def parse_shop_detail(self, text):
        """详情面板的效果文本 → 类别；认不出返回 None（调用方退回名字表）。"""
        clean = (text or "").replace(" ", "").replace("\n", "")
        if not clean:
            return None
        for word, category in self.SHOP_EFFECT_RULES:
            if word in clean:
                return category
        return None

    def parse_shop_stamina(self, text):
        """详情文本里的精力恢复量：`精力+60，随机属性+10` → 60；读不到 None。"""
        clean = (text or "").replace(" ", "")
        start = clean.find("精力+")
        if start < 0:
            return None
        digits = ""
        for ch in clean[start + 3:]:
            if ch.isdigit():
                digits += ch
            else:
                break
        return int(digits) if digits else None

    # ---------- 页面判据 ----------

    def shop_page(self, texts):
        """这是不是商店内页？

        周末首页也有「商店」两个字，但同时有「出行」—— 那是按钮不是商店页。
        还要有「上新时间/剩余/能力详情」之一才认（别把别的页面的「商店」当商店）。
        冬季湖边步道（=旧公园）页也有「商店」按钮 + 「能力详情」，靠标题
        「干点什么好呢」和公园三选项排除，否则会被当成商店页 → 关店兜底坐标
        反而点到公园页的「商店」按钮，来回循环。

        商店内页以「商店」为关键（必须有）；「上新时间/剩余/能力详情」是辅助。
        内页有独有的「上新时间」时直接认，不再被遮罩背景里的「出行」误杀；
        没有「上新时间」时才用整框短词「出行」排除周末首页（不用全页子串/拼接）。
        """
        if self.match_text(texts, "干点什么好呢") is not None:
            return False
        park_names = labels.PARK_OPTIONS
        if season.is_winter(self):
            park_names = park_names + tuple(labels.PARK_OPTION_ALIASES)
        if self.exact_text(texts, park_names) is not None:
            return False
        if self.match_text(texts, "商店") is None:
            return False
        if self.match_text(texts, "上新时间") is not None:
            return True
        if any("出行" in (t.name or "").strip()
               and len((t.name or "").strip()) <= 6 for t in texts):
            return False
        return self.match_text(texts, ("剩余", "能力详情")) is not None

    # ---------- 「新品上市」提示：第 7 周以后要不要进店 ----------

    def _has_fresh_mark(self, name):
        """这段文字是不是商店入口上方的「上新」标签？"""
        name = (name or "").strip()
        if not name or any(x in name for x in labels.SHOP_FRESH_EXCLUDE):
            return False
        return any(x in name for x in labels.SHOP_FRESH_MARKS)

    def shop_fresh_badge(self, texts, shop_box):
        """商店按钮**头顶**有没有「新品上市」提示？返回 (提示框, 原因)。

        实测（用户 2026-11-05 截图，第 3 周 星期一 比赛日主界面，1552×871）：
        橙色标签「新品上市」中心 ≈(0.920, 0.156)，「商店」按钮中心 ≈(0.920, 0.230)
        —— 同一列、按钮上方约 0.07 屏高。

        判据**连位置一起判**（沿用「扭蛋增强！」的教训：全屏出现同样字眼就生效，
        别处台词一提「上新」就会误进店）：
        - 提示中心必须落在按钮**正上方**：横向对齐（|Δcx| ≤ 0.15）、纵向在按钮上方
          一小段（Δcy ∈ [0.01, 0.15]，Δcy 为负 = 在下面）；
        - 提示和按钮被 OCR 读成一整块（框名里就带「新品上市」）也算 —— 那种情况
          中心会和按钮重合，位置判据判不了，按文字认；
        - 长度限制在 2~8 字，别把正文当标签。
        """
        if not texts:
            return None, "没读到文字"
        # 提示和按钮被 OCR 读成一整块（比如整个框叫「新品上市 商店」）
        if self._has_fresh_mark(getattr(shop_box, "name", "")):
            return shop_box, "按钮框本身就是「%s」" % shop_box.name.strip()
        bx = (shop_box.x + shop_box.width / 2) / self.width
        by = (shop_box.y + shop_box.height / 2) / self.height
        best, best_dy, best_dx = None, None, None
        for t in texts:
            name = t.name.strip()
            if not self._has_fresh_mark(name):
                continue
            if not (2 <= len(name) <= 8):
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            dx = abs(cx - bx)
            dy = by - cy                    # > 0 = 在按钮上方
            if dx > 0.15:
                continue                    # 不在按钮这一列（左边/右边/正文）
            if dy < 0.01 or dy > 0.15:
                continue                    # 同一行（dy≈0）或离太远都算「没贴在头上」
            if best is None or (dy, dx) < (best_dy, best_dx):
                best, best_dy, best_dx = t, dy, dx
        if best is None:
            return None, "商店按钮上方没有「新品上市」提示"
        return best, "「%s」在商店按钮上方" % best.name.strip()

    # 全店售罄提示（2027-01-01 用户截图）：画面中间固定区域的蓝底白字「商品已售罄」。
    # 卡片自带的「已售罄」小标签中心分别落在区域外（x≈0.22/0.49 或 y≈0.50/0.78），不误命中。
    SHOP_SOLD_OUT_REGION = (0.25, 0.52, 0.47, 0.68)

    def shop_sold_out(self, texts):
        """中间固定区域出现「已售罄」大字 → 全部商品售罄（直接关店）。"""
        x1, y1, x2, y2 = self.SHOP_SOLD_OUT_REGION
        for t in texts or []:
            s = (t.name or "").strip()
            if "售罄" not in s and "售磬" not in s:
                continue
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if x1 <= cx <= x2 and y1 <= cy <= y2:
                return True
        return False

    # ---------- 买哪件（纯判断） ----------

    def shop_items(self, texts):
        """读出商品列表（`read_shop_items` 的封装）。"""
        return self.read_shop_items(texts)

    # 2026-12-24 用户口径（2026-12-25 澄清）：购买恢复精力商品要有门槛——
    # 精力缺口必须 >60 才买；没有「当前精力 <60」这条绝对值条件。
    SHOP_STAMINA_GAP_MIN = STAMINA_RECOVER_GAP_MIN

    def stamina_effect(self, item):
        """恢复精力商品的 `(类型, 恢复量)`；不是恢复精力商品返回 None。

        详情面板读到的恢复量优先（2026-11-12）：它是游戏当前版本的真值，
        不受「图鉴没点亮 / 名字是 OCR 错字」影响；读不到才查登记表。
        """
        name = item.get("name") or ""
        # 先按图鉴 OCR 纠错取规范名（2027-01-01：精力料 → 精力饮料），再查恢复量表。
        name = (codex.lookup(name) or {}).get("name") or name
        if item.get("detail_category") == "stamina" and item.get("stamina_amount"):
            return "immediate", item["stamina_amount"]
        hit = None
        for word, effect in SHOP_STAMINA_ITEMS.items():
            if word in name and (hit is None or len(word) > len(hit[0])):
                hit = (word, effect)
        if hit is not None:
            return hit[1]
        # 表外非精力商品不拦；已确认 stamina 类却没登记恢复量 → 返回未知量
        # （2026-12-20 怪味饮料基础款漏登就导致 120/130 又买一瓶），门槛只走缺口。
        if (item.get("detail_category") == "stamina"
                or self.shop_category(name) == "stamina"):
            return "immediate", None
        return None

    def shop_stamina_gate(self, item, stamina, stamina_max):
        """这件恢复精力商品过不过三类门槛？返回拒因字符串，None = 能买。

        2026-11-08 用户口径（商店版，数据来自登记表；扭蛋侧同一套口径在
        `places/street.py: recover_rejected`，只是数据来源是卡面效果文本）：
          ① 立刻恢复 N：当前 + N > 上限 → 溢出，拒买
          ② 全部恢复：上限 − 当前 ≤ 100 → 缺口太小，拒买
          ③ 接下来几日恢复：当前 / 上限 ≥ 1/2 → 精力还够，拒买
        2026-12-24 用户口径（2026-12-25 澄清）：以上恢复精力商品还要过缺口
        门槛——精力缺口 ≤60 一律拒买（缺口 >60 才买）；不设当前精力绝对值门槛。
        登记表里恢复量是 None（还没采集到）→ 不按估值拦溢出，只走缺口门槛
        （2027-01-01 用户口径：缺口 >60 本身就是余量）；
        读不到精力/上限 → 不拦（同「周数读不到不过滤」口径，OCR 抖一帧不罢工）。
        """
        effect = self.stamina_effect(item)
        if effect is None:
            return None
        kind, amount = effect
        if stamina is None or stamina_max is None or stamina_max <= 0:
            return None
        room = max(stamina_max - stamina, 0)
        if kind == "full":
            if room <= 100:
                return f"缺口 {room} ≤ 100"
            return None
        if kind == "immediate":
            if amount is not None and stamina + amount > stamina_max:
                return f"立刻 {amount} 会溢出（{stamina}+{amount}>{stamina_max}）"
            if room <= self.SHOP_STAMINA_GAP_MIN:
                return (f"精力缺口 {room} ≤ {self.SHOP_STAMINA_GAP_MIN}"
                        f"（{stamina}/{stamina_max}）")
            return None
        if kind == "daily":
            if stamina / stamina_max >= 0.5:
                return f"精力 {stamina}/{stamina_max} ≥ 一半"
            if room <= self.SHOP_STAMINA_GAP_MIN:
                return (f"精力缺口 {room} ≤ {self.SHOP_STAMINA_GAP_MIN}"
                        f"（{stamina}/{stamina_max}）")
            return None
        return None

    # ---------- 换精力上限的商品（苦荞茶，2026-12-28） ----------

    @staticmethod
    def is_trade_item(name):
        """名字命中「换精力上限」名单（`constants.SHOP_TRADE_ATTRIBUTE`）。"""
        return any(w in (name or "") for w in SHOP_TRADE_ATTRIBUTE)

    def shop_trade_gate(self, name, stamina_max, week):
        """换精力上限的属性商品：上限 >130 或第 7 周起才买，否则负收益。

        2026-12-28 用户口径：苦荞茶「本局精力上限-10」负收益明显，必须特别限制。
        上限/周数读不到都按保守拒；买后上限降 10，同一局自然不会再买。
        """
        if not self.is_trade_item(name):
            return None
        if stamina_max is not None and stamina_max > SHOP_TRADE_STAMINA_MAX_FLOOR:
            return None
        if week is not None and week >= LATE_SHOP_FROM_WEEK:
            return None
        return (f"换精力上限（上限 {stamina_max if stamina_max is not None else '?'}"
                f" 需 >{SHOP_TRADE_STAMINA_MAX_FLOOR} 或第 {LATE_SHOP_FROM_WEEK} 周起）")

    # ---------- 商品表 / 流派优先级 ----------

    def shop_base_name(self, name):
        """商品基础名：去掉尾部 `+ / ++ / ＋` 和空白（2026-11-12 用户口径）。

        「老板的馈赠++」「大乐透+」这类后缀只影响售价/数值，类别不变；
        识别只认基础名，图鉴没点亮变体也能归类。
        """
        base = (name or "").strip()
        while base and base[-1] in "+＋":
            base = base[:-1].strip()
        return base

    def shop_category(self, name):
        """商品类别：精确表 → **基础名** → 名字前缀 → 默认属性。

        2026-11-12 用户口径：名字只认基础名 ——
          老板的馈赠 / + / ++  → 一个基础名全覆盖；
          六个属性 × 教科书（18 种）→ 6 个基础名；
          器材指导书 / 器材指导教程 / 器材手册（9 种）→ 3 个基础名。
        精确表 `SHOP_ITEMS` 仍保留（带售价/数值，做排序缓存），但**不再是前提**。

        归「属性」是保守兜底：它仍然受周数、余额、上限余量约束，
        不会像 `never` 那样被无条件丢掉，也不会像 `cash` 那样无条件优先。
        """
        name = (name or "").strip()
        item = codex.lookup(name)
        if item is not None and item.get("source") == "shop":
            return item.get("category") or "attribute"
        hit = SHOP_ITEMS.get(name)
        if hit is not None:
            return hit[0]
        base = self.shop_base_name(name)
        cat = SHOP_BASE_CATEGORY.get(base)
        if cat is not None:
            return cat
        for prefix, cat in SHOP_ITEM_PREFIX:
            if prefix in name:
                return cat
        return "attribute"

    def item_category(self, item):
        """商品类别：**详情面板读到的优先**，读不到才退回名字表/前缀。

        2026-11-12：名字表要求图鉴点亮，各账号进度不同；详情面板是游戏自己
        给的效果文案，选中即可读，才是权威来源。
        """
        return item.get("detail_category") or self.shop_category(item["name"])

    def shop_slot(self, name, category):
        """同品质内的档位（2026-11-13 用户口径）。

        0 器材指导教程 / 器材指导书（同档，数值再分先后）
        1 器材手册
        2 教科书
        3 属性（再按 `attr_sub`：优先属性 → 专属饮料 → 奇妙秘籍 → 其他
          → 全属性 → 随机效果，2026-12-09）
        名字认不出时退回类别档：教科书 2、其余器材 1、属性 3。
        所有流派共用同一条顺序，商店里不按流派筛选。
        """
        item = codex.lookup(name)
        if item is not None and item.get("slot") is not None:
            return int(item["slot"])
        for word, slot in self.SHOP_SLOT_RULES:
            if word in (name or ""):
                return slot
        return self.SHOP_SLOT_BY_CATEGORY.get(category, 3)

    def _is_style_exclusive(self, name):
        """catalog 里是不是当前流派的专属商品（exclusive + styles 命中）。"""
        item = codex.lookup(name)
        return bool(item and item.get("source") == "shop"
                    and item.get("exclusive")
                    and self.style in (item.get("styles") or []))

    def shop_known(self, name):
        """这个名字认得出来吗？catalog → 精确表 → 基础名 → 前缀，任一层命中就算。"""
        item = codex.lookup(name)
        if item is not None and item.get("source") == "shop":
            return True
        return (name in SHOP_ITEMS
                or self.shop_base_name(name) in SHOP_BASE_CATEGORY
                or any(p in (name or "") for p, _c in SHOP_ITEM_PREFIX))

    def shop_attr_target(self, name):
        """属性商品加哪一项：`ALL` / 属性名 / None（判据在 `attributes` 一份）。"""
        return attributes.item_attr_target(name)

    def shop_value(self, item):
        """同档内比大小用的数值。

        未登记商品按品质色给个估值（彩75/金50/紫25），但它带 `unknown=1`
        子键，排在所有已登记商品之后，不会用估值压过真实的点数。
        """
        hit = SHOP_ITEMS.get(item["name"])
        if hit is None:
            # 变体（+ / ++）没单独登记时，用基础款的数值当参考
            hit = SHOP_ITEMS.get(self.shop_base_name(item["name"]))
        if hit is None:
            return {"彩": 75, "金": 50, "紫": 25}.get(
                item.get("quality"), 0)
        cat, _price, val = hit
        if val is None:
            return 0
        if cat == "stamina_enhance" and isinstance(val, tuple):
            return val[0] * 10 + val[1]
        if cat == "textbook":
            return val[1]
        if cat == "equipment_boost":
            if isinstance(val, tuple):
                return val[1]
            return val if isinstance(val, (int, float)) else 0
        return val if isinstance(val, (int, float)) else 0

    def shop_targets(self):
        """本局要重点买的科目/属性集合；None = 不筛选（目前默认）。

        将来按队长定位算：
          队长名 → `roster.lookup` → 位置/推荐属性 → 科目集合
        返回集合后，非目标科目的教科书/属性商品会降一个子档（不剔除，
        避免刷不出目标时什么都不买）。
        """
        return None

    def _target_penalty(self, item):
        """非目标科目的教科书/属性商品 → 1；其余或未指定目标 → 0。"""
        targets = self.shop_targets()
        if not targets:
            return 0
        if self.shop_category(item["name"]) not in ("textbook", "attribute"):
            return 0
        return 0 if any(t in item["name"] for t in targets) else 1

    def shop_date(self):
        """商店页的「第N周 星期X」：顶栏读不到时沿用当天状态。

        商店内页顶栏不显示日期（只有专注/零花钱），`current_day()` 会读成
        (None, None)。「周日前留钱 / 第 7 周规则 / 最后一场比赛」都靠日期判，
        读不到就整条跳过（2026-11-27 实跑第 1 周扭蛋流买了 120 元器材）。

        回退顺序：**流程层每拍维护的 `_day_key` 优先，`_day.date` 垫底**。
        `_day.date` 只在 `day_state()` 被调用时更新，内页连翻几页（步行街 →
        结算 → 商店）时可能停在昨天；`_day_key` 每拍都读顶栏，才是当天。
        2026-12-06 实跑：第 7 周周日进商店时 `_day.date` 还是「六」，
        「蓝色也买」整条没生效，只剩蓝卡就关店了。
        第一天进店时 `_day` 可能还没建过（`day_state()` 只在周末/地图/卡住
        接管里调，开局准备页不碰），`_day_key` 同样能兜住（2026-12-03 实跑
        第 1 周扭蛋流买了 50 元饮料）。
        """
        week, day = self.current_day()
        if week is None or day is None:
            week, day = getattr(self, "_day_key", None) or (None, None)
        if week is None or day is None:
            week, day = getattr(getattr(self, "_day", None), "date", None) or (None, None)
        return week, day

    SHOP_DAY_MATCH = "match"
    SHOP_DAY_TRAINING = "training"
    SHOP_DAY_WEEKEND = "weekend"

    def shop_day_kind(self, texts=None):
        """今天是比赛日 / 训练日 / 周末出行页？现场读主界面按钮，不按星期几。

        2026-12-20 用户口径：周六是否训练日看百目鬼天赋、周五额外出行看野上泷，
        不能按「星期X」硬算：
          - main_action 读到「比赛 / VS」→ 比赛日；
          - main_action 或 extra_train 读到「训练 / 休息」→ 训练日
            （百目鬼周六的「训练」在上一格 extra_train，main_action 被「出行」占了）；
          - 两者都没有、但有「出行」→ 周末出行页（非训练日）。
        读不到返回 None（调用方按训练日放行，不因 OCR 抖动拦购买）。
        按当天日期键缓存，商店内页没有大按钮也能沿用。
        """
        key = self.current_day(texts) if texts is not None else self.shop_date()
        if texts is not None and not self.shop_page(texts):
            action = self.texts_in_region(texts, "main_action")
            extra = self.texts_in_region(texts, "extra_train")
            kind = None
            if self.match_text(action, ("比赛", "VS")) is not None:
                kind = self.SHOP_DAY_MATCH
            elif (self.match_text(action, ("训练", "休息")) is not None
                    or self.match_text(extra, ("训练", "休息")) is not None):
                kind = self.SHOP_DAY_TRAINING
            elif self.match_text(texts, "出行") is not None:
                kind = self.SHOP_DAY_WEEKEND
            if kind is not None and key != (None, None):
                self._shop_day_kind = {"date": key, "kind": kind}
                return kind
        saved = getattr(self, "_shop_day_kind", None)
        if not saved:
            return None
        today = self.shop_date()
        if today != (None, None) and saved.get("date") != today:
            return None
        return saved.get("kind")

    def shop_pick_kwargs(self):
        """pick_shop_item 的流派/属性参数：进店判断和店内购买共用这一份。"""
        info = roster.lookup(self.effective_captain()) or {}
        return {
            "priority": attributes.priority_attrs(info.get("position")),
            "attrs": dict((getattr(self, "info", None) or {}).get("attrs") or {}),
            "caps": getattr(self, "_attr_caps", None) or {},
            "soft_cap": int(params.attributes.soft_cap),
            "gap_limit": int(params.attributes.gap_limit),
        }

    # ---------- 待买清单（货架快照，2026-12-20） ----------
    # 每次在店里读到有效商品列表就整批覆盖；空列表不覆盖（防页面没渲染完）。
    # 只决定「非新品日今天要不要进店」；真买时仍以进店后的实时 OCR 为准。

    @staticmethod
    def _shop_stock_item(i):
        out = {}
        for field in ("name", "price", "quality", "stock", "y",
                      "detail_category", "stamina_amount"):
            if field in i:
                out[field] = i[field]
        out.setdefault("y", 0)
        return out

    def shop_visit_merge(self, items, page, replace=True):
        """本次到店的货架记忆：把当前页商品合并进来（同名更新、记页码）。

        2027-01-01 用户口径：识别 = 刷新货架记忆，购买 = 从当前页挑并扣减，
        离店时整份写进跨天库存表（`shop_stock_save`）。
        `replace=True`（整页无未确认卡）时先清掉该页旧条目，防止已下架商品残留；
        页里有放弃确认的卡时只增改不删，避免漏记其它好卡。
        """
        visit = getattr(self, "_shop_visit", None)
        if not isinstance(visit, dict):
            visit = self._shop_visit = {}
        if replace:
            visit = {n: e for n, e in visit.items() if e.get("page") != page}
            self._shop_visit = visit
        for it in items or []:
            name = it.get("name")
            if not name:
                continue
            entry = dict(visit.get(name) or {})
            entry.update({k: v for k, v in it.items() if v is not None})
            entry["name"] = name
            entry["page"] = page
            visit[name] = entry
        return visit

    def shop_stock_save(self, items):
        """写跨天库存表：离店时整份覆盖（本次到店两页合并）；空列表不覆盖。"""
        items = [i for i in (items or []) if not i.get("sold_out")]
        if not items:
            return
        self._shop_stock = {
            "items": [self._shop_stock_item(i) for i in items],
        }

    def shop_stock_bought(self, name):
        """成交后扣本次到店的货架记忆：库存减 1，买光（≤1/未知）则移除。

        2027-01-01 用户口径：购买 = 扣减库存表的内容；跨天库存表在离店时
        用这份记忆整份写入（`shop_stock_save`）。
        """
        if not name:
            return
        visit = getattr(self, "_shop_visit", None)
        if isinstance(visit, dict) and name in visit:
            left = visit[name].get("stock")
            if isinstance(left, int) and left > 1:
                visit[name]["stock"] = left - 1
            else:
                visit.pop(name, None)
        acc = getattr(self, "_winter_shelf_acc", None)
        if isinstance(acc, dict):
            c = acc.get(name)
            if c is not None:
                left = c.get("stock")
                if isinstance(left, int) and left > 1:
                    c["stock"] = left - 1
                else:
                    acc.pop(name, None)

    def shop_stock_items(self):
        """当前待买清单（拷贝）；空返回 []。"""
        stock = getattr(self, "_shop_stock", None) or {}
        items = stock.get("items") or []
        return [dict(i) for i in items]

    def shop_stock_pick(self, money, stamina, stamina_max, policy):
        """按今天的钱/精力/日期，从待买清单里走同一套 pick_shop_item。"""
        items = self.shop_stock_items()
        if not items:
            return None, "没有新品上市，待买清单为空"
        # 冻结名单进了店里也买不了（2026-12-26 实拍：防守秘籍++冻结后在清单里
        # 连进 4 天店都空手出来）；和 handle_shop 同一开关：低温照名单过滤，
        # 寒冷（≥ -20℃）忽略名单；「东部大师」训练代码不启用冻结过滤。
        from src.tasks.training import season
        frozen = getattr(self, "_shop_frozen_names", None)
        if (season.is_winter(self) and frozen and self.winter_temp_low(
                getattr(self, "_shop_temp", None)) is not False):
            kept = [i for i in items if i.get("name") not in frozen]
            if not kept:
                return None, "待买清单里的商品都冻结了（温度需回到 -20℃ 以上）"
            items = kept
        pick, reason = self.pick_shop_item(
            [dict(i) for i in items], money, policy,
            stamina=stamina, stamina_max=stamina_max,
            **self.shop_pick_kwargs())
        return pick, reason

    def training_days_left(self):
        """赛季剩余自然日（含今天），用于限时商品能否完整兑现。

        2026-12-20 用户口径：不再按「周一~周五」硬算——周六是否训练看百目鬼
        天赋、周五额外出行看野上泷，星期几不等于训练日。今天是不是训练日由
        shop_day_kind() 现场读；之后的日子猜不了，按剩余赛季天数上界算。
        读不到日期返回 None（不拦）。
        """
        week, day = self.shop_date()
        idx = WEEKDAY_INDEX.get(day or "")
        if week is None or idx is None:
            return None
        return max(0, (SHOP_SEASON_WEEKS - week) * 7 + (7 - idx) + 1)

    def pick_shop_item(self, items, money, policy, stamina=None, stamina_max=None,
                       priority=None, attrs=None, caps=None,
                       soft_cap=1300, gap_limit=100):
        """选哪件商品？返回 (商品, 原因) 或 (None, 原因)。

        2026-11-11 重构（用户口径）：**一条管道** admit → tier → rank，
        2026-12-17 起按流派/日期口径重排，2026-12-19 商店流开放属性：
        2027-01-01 用户口径（精力拆分 + 雪原第一周）：
          0. 雪原第一周（week == 1）：只留精力恢复（stamina）+ 精力增益
             （stamina_enhance：特训牛奶 / 烤甘薯），现金 / 0 元 / 护符都等第二周；
        1. `SHOP_NEVER_BUY`（神之庇佑）永不买；策略「不买」总否决；
        2. 商店流专属效果（鹿神护符：1周内商店道具效果+X%，提升后续
           任意商品收益）：买得起且不破 120 预留时最先返回；
          3. 现金类（老板的馈赠 / 乐透）其次返回；
          4. 最后一天前非商店流全局禁 attribute（日期读不到同样禁）；商店流
             （`Style.early_attribute`）只认已确认属性（详情读出 attribute 或
             图鉴已登记），未登记的兜底属性继续禁；
          5. 第 7 周整周过滤（牛奶/精力/训练/器材/教科书已无价值）；
          6. 第 7 周周日只买 0 元 + 属性（蓝也买、白不买）；
          7. 最后一天前白名单（非商店流且非最后一天）：
             训练流 = 精力 + 器材增益 + 训练专属（catalog exclusive 命中）；
             扭蛋 / 小游戏 / 未知 = 只精力；商店流不套白名单（现金→精力→属性）；
          8. 精力门槛；120 预留（目标卡未齐）；时限商品训练日要求；
          9. 颜色：精力恢复/增益不筛；其余蓝/白不买（final_match 蓝买、白不买）；
          10. 排序档位：精力恢复 0 → 精力增益 1（流派通用、不判缺口）→
              同心护符 2 → 教程/指导书 3 →
              教科书 4（同品质：优先属性科目 > 其他，再等级/数值）→
              器材手册 5（训练流专属档最后）→ 其他 6
              （彩→金→紫 → slot → 数值/价格）。档位 0~3 不看品质。
        """
        week, day = self.shop_date()
        items = [i for i in items
                 if self.shop_category(i["name"]) != "never"
                 and not any(w in i["name"] for w in SHOP_NEVER_BUY)]
        if policy == "不买":
            return None, "策略是只逛不买"

        # 2027-01-01 用户口径：雪原第一周（周一~周日）只买精力恢复（stamina）+
        # 精力增益（stamina_enhance），现金/0 元/护符等一律等到第二周。
        if season.is_winter(self) and week == 1:
            items = [i for i in items
                     if self.item_category(i) in ("stamina", "stamina_enhance")]
            if not items:
                return None, "雪原第一周只买精力恢复/精力增益，关店"

        final_week = week is not None and week >= LATE_SHOP_FROM_WEEK
        final_match = week == SHOP_SEASON_WEEKS and day == "日"
        late_no_reserve = week == SHOP_SEASON_WEEKS and day in ("六", "日")
        floor = 0 if (final_match or late_no_reserve
                      or set(self.gacha_targets()) <= self.top_gacha_got()) else int(
            params.shop.keep_money_before_last_day)

        # 2027-01-01 用户口径：商店流专属的鹿神护符（1周内商店道具效果+X%）
        # 会提升后续任意商品（含金额类）的收益 → 买得起且不破 120 预留时
        # 排在所有商品之前。
        boost_budget = None if money is None else money - floor
        if boost_budget is not None:
            boost = [i for i in items
                     if self.item_category(i) == "shop_effect"
                     and self._is_style_exclusive(i["name"])
                     and i.get("price") is not None
                     and i["price"] <= boost_budget]
            if boost:
                pick = max(boost, key=lambda i: -i["y"])
                return pick, "商店流专属效果优先（%s）" % pick["name"]

        # 2026-12-28 用户口径：换精力上限的商品（苦荞茶）负收益明显，
        # 只有精力上限 >130（有余量）或第 7 周起才买；读不到按保守拒。
        trade_rejected, trade_kept = [], []
        for i in items:
            why = self.shop_trade_gate(i["name"], stamina_max, week)
            if why:
                i["reject"] = why
                trade_rejected.append("%s（%s）" % (i["name"], why))
            else:
                trade_kept.append(i)
        if trade_rejected and not trade_kept:
            return None, "换精力上限商品现在不划算，关店：" + "、".join(trade_rejected)
        items = trade_kept

        # 现金类：必拿。价格以**表里登记的售价**为准（OCR 把 0 元读成 200
        # 也照拿）；表里没有的才看 OCR 价格。
        cash = [i for i in items if self.item_category(i) == "cash"]
        for i in cash:
            hit = SHOP_ITEMS.get(i["name"])
            if hit is not None:
                i["table_price"] = hit[1]
        free_cash = [i for i in cash
                     if i.get("table_price", i["price"]) == 0]
        paid_cash = [i for i in cash
                     if i.get("table_price", i["price"]) > 0
                     and money is not None
                     and i.get("table_price", i["price"]) <= money]
        if free_cash or paid_cash:
            pick = max(free_cash or paid_cash, key=lambda i: -i["y"])
            return pick, "必定优先拿（%s）" % pick["name"]

        # 2026-11-14 用户口径（最后一周策略，**两层**）：
        #   - **第 7 周整周**：不买器材、教科书、牛奶、精力（训练类兑现不了）；
        #   - **第 7 周周日**（最后一场比赛）：同上，且属性商品**蓝色也买**。
        # 所以周日 = 第 7 周规则 + 放开蓝色；不用去算「训练一天比赛一天」。
        # 属性缺口、soft_cap 减半、余额、0 元商品规则照旧。
        # （final_week / final_match 已在函数开头算好）

        # 通用（2026-12-19 用户口径）：秘籍/属性饮料（attribute 类）最后一天
        # （第 7 周周日）之前只有商店流能买（`Style.early_attribute`），且只认
        # 已确认属性（详情读出 attribute 或图鉴已登记）；其余流派全禁（日期读不到
        # 同样禁）。认不出、按 `shop_category` 兜底成 attribute 的未登记新商品
        # 不跟着提前买（详情也没认出 attribute、图鉴也没登记 → 留到最后一天）。
        early_attr = styles.style_spec(self.style).early_attribute
        if not final_match:
            if early_attr:
                items = [
                    i for i in items
                    if i["price"] == 0
                    or self.item_category(i) != "attribute"
                    or i.get("detail_category") == "attribute"
                    or self.shop_known(i["name"])]
            else:
                # 换精力上限的商品（苦荞茶）第 7 周起全流派可买，
                # 是否真买由 `shop_trade_gate` 再判（2026-12-28 用户口径）。
                items = [i for i in items
                         if i["price"] == 0
                         or self.item_category(i) != "attribute"
                         or self.is_trade_item(i["name"])]
        # 2026-11-17 用户口径：第 7 周**周六起**不再留 120 —— 最后一次出行就在周六，
        # 留着也买不到下一张「笔记继承/球员位置」，反而挡住当天的金/彩卡。
        # （late_no_reserve 已在函数开头算好）
        if final_week:
            items = [i for i in items
                     if i["price"] == 0
                     or self.item_category(i) not in ("equipment_boost",
                                                      "textbook",
                                                      "stamina", "stamina_enhance",
                                                      "training")]
            if not items:
                return None, "最后一周：店里只剩器材/教科书/牛奶/精力，关店"
        if final_match:
            # 0 元（红包）白送，不算购买，照拿（和「0 元照拿」的既有口径一致）
            items = [i for i in items
                     if i["price"] == 0
                     or self.item_category(i) == "attribute"]
            if not items:
                return None, "最后一场比赛：店里没有属性商品，关店"

        # 2026-12-20 用户口径：比赛日 / 周末不出训练 → 限时训练增益
        # （牛奶 / 同心护符 / 教程·指导书·手册 / 教科书）当天兑现不了，不买。
        # 精力、现金、属性仍按各自规则走。
        if not final_match and self.shop_day_kind() in (
                self.SHOP_DAY_MATCH, self.SHOP_DAY_WEEKEND):
            items = [i for i in items
                     if i["price"] == 0
                     or (self.item_category(i) not in SHOP_TRAINING_TIMED_CATS
                         and not any(w in i["name"] for w in SHOP_TIMED_ENHANCE))]
            if not items:
                return None, "今天不是训练日：不买训练限时增益，关店"

        # 2026-12-17 用户口径：最后一天（第 7 周周日）之前——
        #   训练流：只买 精力 + 器材增益（教程/指导书/器材手册）+ 训练流专属
        #           （牛奶/同心护符/教科书）；
        #   扭蛋流 / 小游戏流 / 未知流派：只买 精力（现金类已在上面返回）；
        #   商店流：不套白名单（现金 → 精力 → 已确认属性，仍受通用/专属过滤）。
        # 日期读不到按保守处理（走白名单、不买属性）。
        if not early_attr and not final_match:
            if self.style == "训练流":
                items = [i for i in items
                         if i["price"] == 0
                         or self.item_category(i) in ("stamina",
                                                      "stamina_enhance",
                                                      "equipment_boost")
                         or self._is_style_exclusive(i["name"])
                         or self.is_trade_item(i["name"])]
            else:
                items = [i for i in items
                         if i["price"] == 0
                         or self.item_category(i) in ("stamina",
                                                      "stamina_enhance")
                         or self.is_trade_item(i["name"])]
            if not items:
                return None, "最后一天前只买现金/精力/训练专属，关店"

        # 精力门槛：按 `SHOP_STAMINA_ITEMS` 登记表判（不是按类别）；
        # 0 元免费商品也照过（2026-12-25 用户口径：白神特制饮料是精力商品也要判缺口）；
        # 非精力商品 `shop_stamina_gate` 直接返回 None。
        kept, rejected = [], []
        for i in items:
            why = self.shop_stamina_gate(i, stamina, stamina_max)
            if why:
                i["reject"] = why
                rejected.append("%s（%s）" % (i["name"], why))
            else:
                kept.append(i)
        if not kept:
            return None, "恢复精力商品不满足门槛，关店：" + "、".join(rejected)

        # 余额（2026-11-15 用户口径）：**最后一天之前**买完要剩 120，
        # 保证出行日还买得起步行街的目标卡（笔记继承 / 球员位置）。
        # 2026-12-14：只看**启用中**的目标卡是否都到手 —— 关掉球员位置后，
        # 笔记继承到手就不再挡商店消费；两张都开时仍要两张齐。
        # （floor 已在函数开头算好）
        budget = None if money is None else money - floor
        affordable = [i for i in kept
                      if i["price"] == 0
                      or (budget is not None and i["price"] <= budget)]
        if not affordable:
            if money is None:
                return None, "没有买得起的商品了；零用钱读不到，不盲买"
            if floor:
                return None, (f"没有买得起的商品了（零用钱 {money}，"
                              f"要留 {floor} 给扭蛋）")
            return None, "没有买得起的商品了"

        # 时限商品：剩余训练日不够就不买（0 元免费商品除外）
        days_left = self.training_days_left()
        if days_left is not None:
            affordable = [
                i for i in affordable
                if i["price"] == 0
                or days_left >= SHOP_MIN_DAYS_LEFT.get(
                    self.item_category(i), 0)]

        # 颜色：牛奶/精力/本流派专属商品不筛；其余（含属性、教程/指导书/教科书）
        # 蓝/白不买；第 6 周起蓝也买（所有流派），白仍不买；取色失败（其他）照买
        # —— **不要求名字已登记**。
        #
        # 2026-11-12 用户口径（品质没认出来时）：**只挡明确的蓝/白**。
        #   - 牛奶/精力/本流派专属不按颜色筛（2026-12-24：流派专属不限颜色）；
        #   - 其余只要不是明确读到「蓝/白」就参与购买 —— **不再要求名字已登记**。
        #     未登记的新商品、彩卡本来就可能取色失败（实跑「器材指导教程+」
        #     一帧判其他、一帧判金；选中的黄框会污染采样，见
        #     `parsers.card_quality`）。拿「有没有登记」当购买前提，等于要求
        #     把整个图鉴人工补一遍 —— 用户 2026-11-12 明确否掉。
        blue_ok = (final_match or
                   (week is not None and week >= SHOP_BLUE_OK_FROM_WEEK))
        premium = []
        for i in affordable:
            cat = self.item_category(i)
            quality = i.get("quality")
            if (i["price"] == 0 or cat in ("stamina", "stamina_enhance")
                    or self._is_style_exclusive(i["name"])):
                premium.append(i)
            elif blue_ok and quality != "白":
                premium.append(i)
            elif quality not in ("蓝", "白"):
                premium.append(i)
        if not premium:
            return None, "只剩蓝/白商品了（默认不买蓝色）"
        affordable = premium

        # 流派独占商品：价格 > 0 才看 catalog exclusive（非本流派跳过）；
        # 0 元商品不是负收益，其他流派的专属免费商品也照买。
        eligible = []
        for i in affordable:
            if i["price"] != 0:
                cat = self.item_category(i)
                item = codex.lookup(i["name"])
                if item is not None and item.get("source") == "shop":
                    if (item.get("exclusive")
                            and self.style not in (item.get("styles") or [])):
                        continue
                elif cat == "training" and self.style != "训练流":
                    continue
            eligible.append(i)
        affordable = eligible
        if not affordable:
            return None, "当前流派不买这些商品"
        # 0 元免费商品（非现金）不花零用钱，优先于付费商品拿；
        # 常客福利的「神秘补给箱」靠这里排到最前。
        free_items = [i for i in affordable if i["price"] == 0]
        if free_items:
            affordable = free_items

        # 2026-12-17 排序档位：
        #   精力 0 → 牛奶 1 → 同心护符 2 → 教程/指导书 3 → 教科书 4 →
        #   器材手册 5（训练流专属档最后）→ 其他 6
        #   档位 0~3 不看品质；4 起按品质 彩→金→紫，同品质教科书再按
        #   优先属性科目 > 其他科目（attr_sub）→ 等级 → 数值/价格。
        ranked = []
        priority = set(priority or ())
        attrs = attrs or {}
        caps = caps or {}
        for i in affordable:
            cat = self.item_category(i)
            slot = self.shop_slot(i["name"], cat)
            exclusive = self._is_style_exclusive(i["name"])
            if cat == "stamina":
                tier = 0
            elif cat == "stamina_enhance":
                tier = 1
            elif exclusive and "同心护符" in i["name"]:
                tier = 2
            elif exclusive and "器材手册" in i["name"]:
                tier = 5
            elif exclusive and cat == "equipment_boost":
                tier = 3
            elif cat == "textbook":
                tier = 4
            elif cat == "equipment_boost":
                tier = 5
            else:
                tier = 6
            quality = (self.SHOP_QUALITY_RANK.get(i.get("quality"), 9)
                       if tier >= 4 else 0)
            # 2026-11-13：属性类内部 优先属性 > 专属饮料 > 奇妙秘籍 > 其他；
            # 2026-12-09 用户口径：全属性排到其他专项之后、随机效果之前。
            # 缺口不足 `gap_limit` 的不买，过 `soft_cap` 的数值减半。
            # 2026-11-14：**随机效果商品降到最后**（偶然饮料 = 随机一个属性+N，
            # 期望值只有 N/6，还可能加到不需要的属性上）。
            # 「专属饮料」（两个推荐属性+N）是**确定的**，保持原档。
            attr_sub = 0
            if cat == "stamina":
                # 2027-01-01 用户口径：恢复精力商品从低级的开始买，高级的最后买。
                # 主判据是恢复量升序（排序键用 -value）；恢复量读不到时用售价兜底
                # （便宜的先买、贵的最后；门槛由 60 缺口余量兜住）。
                effect = self.stamina_effect(i)
                amount = effect[1] if effect and effect[0] == "immediate" else None
                value = -(amount if amount is not None else i["price"])
            else:
                value = self.shop_value(i)
            if cat == "attribute":
                target = self.shop_attr_target(i["name"])
                if attributes.is_random_effect(i["name"]):
                    attr_sub = 5
                elif target == "ALL":
                    attr_sub = 4
                elif target in priority:
                    attr_sub = 0
                elif target == "PREFERRED" or "专属" in i["name"]:
                    attr_sub = 1
                elif "奇妙" in i["name"]:
                    attr_sub = 2
                else:
                    attr_sub = 3
                cur, cap = attrs.get(target), caps.get(target)
                if (i["price"] != 0
                        and target and target not in ("ALL", "PREFERRED")
                        and cur is not None and cap is not None):
                    if cap - cur < gap_limit:
                        continue
                    if cur >= soft_cap:
                        value *= 0.5
            elif cat == "textbook":
                # 2026-12-17：同品质内优先属性科目 > 其他科目。
                target = self.shop_attr_target(i["name"])
                attr_sub = 0 if target in priority else 1
            ranked.append(ShopRank(
                tier, quality, 0 if i["price"] == 0 else 1, slot,
                attr_sub,
                # 2027-01-01：恢复精力商品一律按恢复量/售价排序，
                # 「名字未登记」不把它整体压到已登记商品后面。
                0 if cat == "stamina" or self.shop_known(i["name"]) else 1,
                self._target_penalty(i),
                -value, i["price"], i["y"], i))
        if not ranked:
            return None, "当前流派不买这些商品"
        ranked.sort(key=lambda r: r[:10])
        pick = ranked[0].item
        return pick, "按顺序购买（%s/%s）" % (
            pick.get("quality"), self.item_category(pick))
