"""纯打分函数，输入结构化数据，不碰 self 之外的副作用。

从 TrainingTask 拆出；方法仍通过 self 访问任务状态。
禁止在这里 import TrainingTask（循环依赖），需要类时用 handler.__name__ 判断。
"""

import re

from src.tasks.training import params
from src.tasks.ui import labels


class TrainingScoringMixin:

    # 选科评分（2026-12-11 用户口径）：
    #   score = 基数(点) × people_mult(人数, 流派) + manager_help（经理在场时）
    #   - 基数 = 预览主+副（已含器材、暴击，不再单列）；
    #   - 人数 = 队友 + 经理（队长不算）；表情随机，不读具体表情，只用人数；
    #   - people_mult 查表：训练流 / 其它流派两张表（1:1:1 与 60% 同表情率枚举），
    #     n>6 按各自斜率外推；不封顶，希雅等超人数上限直接算；
    #   - 经理帮助 22 点是属性点，直接加、不乘人数，和基数分差同一量纲。
    # 金框/彩框不进评分、也不单独构成候选资格（只进日志/漏检存证）；
    # 旧的 five-weight 只给兜底用。
    @classmethod
    def _weights(cls):
        return params.scoring

    @classmethod
    def empty_preview(cls):
        return {"names": [], "mates": 0, "manager": 0, "equip": 0, "full": 0,
                "gold": 0, "crit": False, "color": 0, "manager_crit": 0}

    @classmethod
    def subject_people(cls, r):
        """参与表情加成的人数：队友 + 经理（队长不算，`read_scene` 已扣掉）。"""
        return (r.get("mates") or 0) + (r.get("manager") or 0)

    @classmethod
    def people_mult(cls, n, style):
        """人数倍率（2026-12-11 用户口径）：n≤6 查流派表，n>6 按斜率外推。"""
        w = cls._weights()
        if style == "训练流":
            table = w["people_mult_training"]
            slope = w["people_mult_slope_training"]
        else:
            table = w["people_mult_other"]
            slope = w["people_mult_slope_other"]
        if n < len(table):
            return table[n]
        return table[-1] + (n - len(table) + 1) * slope

    # 雪原目标：第 1~5 周把营地温度保持在 -20℃以上（渡过暴风雪、进第 6 周雪灯祭）。
    # 第 6 周起进入雪灯祭，不再按温度调权，一律本流派建筑优先（吃雪灯祭增益）。
    WINTER_TEMP_GOAL_LAST_WEEK = 5
    # 暴风雪（第2周周一 / 第3周周日 / 第6周周一）前最后升温机会：
    # 这三天优先选能升级建筑的项目（2026-12-26 用户口径）。
    WINTER_UPGRADE_DAYS = frozenset({(1, "五"), (3, "五"), (5, "五")})
    # need → 建筑当前等级（三座建筑同一张表，2026-12-26 用 1370 张存图反推）。
    WINTER_NEED_LEVEL = {10: 0, 15: 1, 20: 2, 25: 3, 30: 4,
                         38: 5, 48: 6, 58: 7, 70: 8, 85: 9, 95: 10}

    @classmethod
    def winter_style_building(cls, style):
        """雪原越冬：流派对应的主建筑材料。"""
        return {"训练流": "球场", "商店流": "餐车",
                "扭蛋流": "营舍", "小游戏流": "营舍"}.get(style, "球场")

    @classmethod
    def winter_temp_low(cls, temp=None):
        """温度是否低于 -20℃：True=极寒/严寒，False=寒冷/温暖以上，None=读不到。

        与 `winter_material_mode` 同一口径：温度文字优先，数值回退。
        商店冻结卡解锁门槛就是 -20℃（「提升温度至 -20°以上以解锁」）。
        """
        temp = temp or {}
        label = (temp.get("label") or "").strip()
        value = temp.get("value")
        if label in ("极寒", "严寒"):
            return True
        if label in ("寒冷", "温暖"):
            return False
        if value is not None:
            return value < -20
        return None

    @classmethod
    def winter_upgrade_day(cls, week, day):
        """是否暴风雪前最后升温日（第 1/3/5 周周五）。"""
        return (week, day) in cls.WINTER_UPGRADE_DAYS

    @classmethod
    def _winter_need_level(cls, need):
        """need → `(修正后的 need, 当前等级)`；粘连的 151/251/301 回退成 15/25/30。"""
        try:
            n = int(need)
        except (TypeError, ValueError):
            return None, None
        if n in cls.WINTER_NEED_LEVEL:
            return n, cls.WINTER_NEED_LEVEL[n]
        if n >= 100 and n % 10 == 1:
            cand = n // 10
            if cand in cls.WINTER_NEED_LEVEL:
                return cand, cls.WINTER_NEED_LEVEL[cand]
        return n, None

    @classmethod
    def winter_upgrade_buildings(cls, buildings):
        """科目预览里练完能升级的建筑名元组。

        2026-12-26 用户口径：`当前经验 + 获得经验 >= 需要经验`。
        预览 Lv 已把本科目升级算进去（会升时显示当前等级 +1）：公式说升但
        预览 Lv 仍停在当前等级，多半是多个 `+N` 被 OCR 粘成一个数（如 `+141`），
        这时不判升级。
        """
        out = []
        for b, info in (buildings or {}).items():
            if not isinstance(info, dict):
                continue
            cur, mat, lv = info.get("cur"), info.get("material") or 0, info.get("lv")
            need_now, base_lv = cls._winter_need_level(info.get("need"))
            if cur is None or need_now is None or not mat:
                continue
            if cur + mat < need_now:
                continue
            if base_lv is not None and lv is not None and lv == base_lv:
                continue
            out.append(b)
        return tuple(out)

    @classmethod
    def winter_outing_card_pick(cls, cards, temp=None, style=""):
        """雪原「出行建材预选」选卡 → `(建筑名, 理由)`。

        2026-12-27 用户口径：
        - 温度够（寒冷/温暖，即 ≥ -20℃）→ 选本流派建筑；
        - 温度不够（极寒/严寒，即 < -20℃）→ 优先选能升级的卡（当前经验 + 获得 >= 需要），
          多张能升时本流派能升选本流派、否则取左起第一张能升的，没有能升的回退本流派；
        - 温度读不到 → 回退本流派。
        这页卡片上的 Lv 就是当前等级（不像科目预览会预加一级），直接按数值判升级。
        """
        cards = cards or {}
        order = ("球场", "餐车", "营舍")
        current = cls.winter_style_building(style)

        def upgradable(b):
            info = cards.get(b) or {}
            cur, gain, need = info.get("cur"), info.get("gain"), info.get("need")
            need_now, _base_lv = cls._winter_need_level(need)
            return (cur is not None and need_now is not None
                    and bool(gain) and cur + gain >= need_now)

        low = cls.winter_temp_low(temp)
        if low is not True:
            why = "温度够→本流派" if low is False else "温度读不到→本流派"
            return current, why
        ups = [b for b in order if b in cards and upgradable(b)]
        if not ups:
            return current, "温度不够、没有能升级的建筑→本流派"
        if current in ups:
            return current, "温度不够→能升级的含本流派→本流派"
        return ups[0], "温度不够→本流派不能升→左起第一个能升级的建筑"

    @classmethod
    def winter_material_mode(cls, temp=None, buildings=None, week=None):
        """雪原建材权重模式 → `(低温均衡, 最高等级建筑元组)`。

        2026-12-25 用户口径（直接看温度计下方文字；2027-01-01 降权 50%→80%）：
        - 第 1~5 周（week<=5，读不到周数按前 5 周）极寒/严寒（低于 -20℃）：
          等级最高的建筑 `+N` 建材权重 80%，其余建筑 100%，优先把温度抬回 -20℃；
        - 寒冷（-20℃以上）：本流派建筑 100%，其它建筑 80%；
        - 第 6 周起（雪灯祭）：不再看温度，一律本流派建筑 100%、其它 80%。
        温度文字缺失时才用数值（< -20）；都读不到按本流派口径。
        建筑等级读不全时也按本流派口径。
        """
        if week is not None and week > cls.WINTER_TEMP_GOAL_LAST_WEEK:
            return False, ()
        if cls.winter_temp_low(temp) is not True:
            return False, ()
        lvs = {}
        for b, info in (buildings or {}).items():
            lv = info.get("lv") if isinstance(info, dict) else None
            if lv is not None:
                lvs[b] = lv
        if not lvs or len(lvs) < len(buildings or {}):
            return False, ()
        top_lv = max(lvs.values())
        return True, tuple(sorted(b for b, lv in lvs.items() if lv == top_lv))

    @classmethod
    def winter_material_score(cls, materials, style, temp=None,
                              buildings=None, week=None):
        """建筑材料加权分。

        - 第 1~5 周低温（极寒/严寒）：最高等级建筑 ×0.8，其余 ×1.0（均衡升级升温）；
        - 其它情况（寒冷/温暖 / 第 6 周起 / 缺数据）：本流派建筑 ×1.0，其它 ×0.8。
        """
        materials = materials or {}
        low, top = cls.winter_material_mode(temp, buildings, week)
        if low:
            return sum(float(v) * (0.8 if b in top else 1.0)
                       for b, v in materials.items())
        current = cls.winter_style_building(style)
        return sum(float(v) * (1.0 if b == current else 0.8)
                   for b, v in materials.items())

    @classmethod
    def winter_subject_value(cls, r, style):
        """雪原越冬选科（2026-12-25 口径；2027-01-01 补加训页无建材分支）：

        流派/温度加权建材 × 属性净收益（绿 +N 与红 -N 之和）× 人数倍率。
        小灯占 +1 人数，不再有 +22 经理加成。
        加训页无建筑加成（加权建材 = 0）时不乘建材项，按 属性净 × 人数倍率 排序。
        """
        mat = cls.winter_material_score(
            r.get("winter_materials") or {}, style,
            temp=r.get("winter_temp"), buildings=r.get("winter_buildings"),
            week=r.get("winter_week"))
        attr = r.get("winter_attr_net") or 0
        if mat == 0:
            return attr * cls.people_mult(cls.subject_people(r), style)
        return mat * attr * cls.people_mult(cls.subject_people(r), style)

    @classmethod
    def subject_value(cls, r, base, style):
        """选科主评分（2026-12-11 用户口径；2026-12-24 加雪原越冬分支）。

        `base` = 预览主+副（已含器材、暴击）；`style` = 当前流派（训练流单独一张表）。
        人数倍率见 `people_mult`；经理 22 点直接加、不乘人数；人数不封顶。
        不乘优先属性的 1.1（那一步由调用方 `priority_tilt` 做）。
        """
        if r.get("winter"):
            return cls.winter_subject_value(r, style)
        value = base * cls.people_mult(cls.subject_people(r), style)
        if r.get("manager"):
            value += cls._weights()["manager_help"]
        return value

    @classmethod
    def subject_value_text(cls, r, base, style):
        """监控页「选科」行：旧版基数公式 / 雪原建材×属性净收益×人数。"""
        mult = cls.people_mult(cls.subject_people(r), style)
        if r.get("winter"):
            mat = cls.winter_material_score(
                r.get("winter_materials") or {}, style,
                temp=r.get("winter_temp"),
                buildings=r.get("winter_buildings"),
                week=r.get("winter_week"))
            attr = r.get("winter_attr_net") or 0
            parts = "/".join(f"{b}+{v}" for b, v in
                             (r.get("winter_materials") or {}).items()) or "无建材"
            low, top = cls.winter_material_mode(
                r.get("winter_temp"), r.get("winter_buildings"),
                r.get("winter_week"))
            mode = ("低温降权" + "/".join(top)) if low else (
                "本流派" + cls.winter_style_building(style))
            if mat == 0:
                # 加训页无建筑加成：不乘建材项，和 winter_subject_value 保持一致
                return (f"无建材加成 → 属性净{attr}"
                        f" ×{mult:.2f}（{style}·人{cls.subject_people(r)}）")
            return (f"建材{parts}→加权{mat:.1f}（{mode}）"
                    f" ×属性净{attr}"
                    f" ×{mult:.2f}（{style}·人{cls.subject_people(r)}）")
        main, sub = r.get("base_main"), r.get("base_sub")
        text = (f"主{main if main is not None else '?'}"
                f"+副{sub if sub is not None else '?'}={base}"
                f" ×{mult:.2f}（{style}·人{cls.subject_people(r)}）")
        if r.get("manager"):
            text += f" +{cls._weights()['manager_help']:.0f}经理"
        return text

    @classmethod
    def subject_score(cls, r):
        """**兜底**：一个基数都没读到时用的旧五项权重（不参与正常选科）。

        2026-12-10 起主路径改用 `subject_value`（基数保留点数、人数倍率查表；
        金/彩不参与评分/候选）；这里保留给 `attributes.subject_priority` 的兜底排序。
        """
        if not r:
            return 0.0
        w = cls._weights()
        score = (r["mates"] * w["mate"]
                 + r["equip"] * w["equip"]
                 + r["manager"] * w["manager"]
                 + r["gold"] * w["gold_ring"]
                 + r["color"] * w["color_ring"])
        return score

    # 科目排序已迁到 `training/attributes.py: subject_priority`（2026-11-13）：
    # 缺口排除、1200 减半都在那边，避免两份判断。

    # ---------- 品质卡排序（2026-11-03） ----------
    # 用户口径：**彩 > 金 > 紫 > 蓝**；同品质比**队友头像数量**（多的优先、
    # 有队友优先于没队友）；都一样取**靠右**那张（做饭页右边就是更贵的食材，
    # 餐厅/技能这类页面也是「右边优先」的旧兜底口径，不引入第二种习惯）。
    # 判据（哪张卡是什么颜色）在 `parsers.quality_cards` —— 这里只做排序，
    # 不碰帧、不点击，可以脱离游戏跑（见 tests/test_training_rules.py）。
    QUALITY_RANK = {"彩": 4, "金": 3, "紫": 2, "蓝": 1, "其他": 0}

    @classmethod
    def subjects_within_fail(cls, fails, limit):
        """失败率 ≤ limit 的科目；**一个都读不到**时才不拦。

        2026-11-16 用户口径：失败率是**每个科目各一个数**（实跑：投射 8% /
        弹跳 15% / 防守 20% / 运控 5% / 意识 0%）。旧版只拿进页第一帧、
        也就是当前选中科目的数字判「练还是休息」，首帧 96% 就直接退出，
        意识（0%、还能回精力）连探测都没探。

        2026-11-16 收紧（用户：「选了还失败，说明不够严格」）：实测 13 次
        `训练失败` **全部**发生在失败率读成 `?` 的那次训练上 —— 读不到的数
        不是「安全」，而是「没看到风险」。所以只要**有任何一个科目读到了数字**，
        读不到的就一律排除；全都没读到才退回「不拦」，免得整页读不出时停摆。
        """
        known = {n: v for n, v in fails.items() if v is not None}
        if not known:
            return list(fails)
        return [n for n, v in known.items() if v <= limit]

    @classmethod
    def pick_by_stamina(cls, ranked, after, limit):
        """按权重顺序挑第一个「训练后精力 ≥ limit」的科目；没有返回 None。

        `after` = 科目页顶栏读到的**训练后**精力。读不到（`None`）视为**不合格**
        （2026-11-17 用户口径：第4周周三的目的就是保住周四那一练，读不到的数
        不能当合格用）。
        """
        for name in sorted(ranked, key=ranked.get, reverse=True):
            value = after.get(name)
            if value is not None and value >= limit:
                return name
        return None

    @classmethod
    def quality_card_order(cls, cards):
        """按 品质 → 队友数 → 价格 → 靠右 排序，返回 (选中项, 全表)。

        `cards` 是 `parsers.quality_cards` 的输出（每项含 box/quality/mates）；
        `price` 由调用方补（卡片标题下方那个数字），没补的按 -1 处理 ——
        做饭/兜底不读价格，排序行为与旧版一致。
        """
        ordered = sorted(cards, key=lambda c: (-cls.QUALITY_RANK.get(c["quality"], 0),
                                               -c["mates"],
                                               -c.get("price", -1),
                                               -c["box"].x))
        return ordered[0], ordered

    # 六维属性名：用来把「全属性+5」换算成真实的属性总量。
    # 与训练科目按钮同一批名字；这里只做集合运算，顺序无意义。
    ATTR_NAMES = labels.TRAINING_SUBJECTS

    # 精力**不参与属性分**（2026-11-03 口径修正）。
    # 之前 `STAMINA_WEIGHT = 0.2` 把精力折算成属性点加进同一个 ev：
    #   「属性+3，精力+30」= 3 + 6 = 9 分，会压过「属性+8」= 8 分 ——
    #   满精力时也一样，等于「回精力不如一点属性」这条用户口径没生效。
    # 扭蛋那边同源的毛病（恢复量 38 分压掉「有队友的卡」）已经证明：
    # **两个不同量纲的东西不能加进同一个分数**，只能在属性打平后按档位比。
    # 现在精力由 `stamina_gain` 单独算，作为 `_pick_choice` 的次级比较。

    @classmethod
    def stamina_gain(cls, items):
        """这组效果文本一共给多少点精力（原样点数，不折算、不封顶）。

        只认「精力+N / 体力+N」（「精力提升+30」也命中）；「消耗/清空精力」的
        选项返回 0 —— 那是花钱换属性，不是收益。
        能不能真用上（当前精力离上限还有多少）由调用方封顶，
        见 `_pick_choice` 里的 `sta`（调用方已经按余量算好）。
        """
        joined = "".join(t.name for t in items).replace(" ", "")
        if "消耗" in joined or "清空" in joined:
            return 0
        total = 0
        for m in re.finditer(r"(?:精力|体力)([^+\d]{0,6})\+(\d{1,3})", joined):
            if "上限" in m.group(1):
                # 「精力上限+10」是永久上限，不是这次能用的精力
                continue
            total += int(m.group(2))
        return total

    @classmethod
    def effect_value(cls, items):
        """一组「效果文本」→ (ev, flat)。**事件选项和加强训练共用这一份口径**。

        - `flat=True`：纯回精力（出现「精力」（或别名「体力」），但没有属性名、也没有「等级/属性」）
          —— 调用方一律不选它（用户口径：回精力不如一点属性）；
        - `ev`：**只算六维属性**的总量（`_effect_ev`：全属性×6、概率相乘），
          精力不进这个数（见 `stamina_gain`）；
          读不到数字但写着「等级/属性」时按 100 计（训练等级提升这类文字效果）。
        """
        joined = "".join(t.name for t in items)
        if not joined:
            return None, False
        attrs = any(a in joined for a in cls.ATTR_NAMES)
        # 只认「等级提升」这类；「属性+10」是普通属性收益，交给 _effect_ev
        level = "等级" in joined
        # 「体力」是游戏旧文案的别名，和「精力」同等看待（不是我们的术语）
        flat = (("精力" in joined or "体力" in joined) and not attrs and not level)
        ev = cls._effect_ev(items)
        if level:
            # 「等级/属性提升」按 100 计（比任何单条属性都值钱）；
            # 同一张卡还写着精力+30 时也取 100，不取 0。
            ev = 100.0 if ev is None else max(ev, 100.0)
        if ev is None and flat:
            ev = 0.0
        return ev, flat

    @classmethod
    def _effect_ev(cls, effect_texts):
        """从效果文本里算**真实属性总量**（用户 2026-10-27 口径）。

        关键：数字后面跟的说明决定倍率——「全属性+5」是六项各 +5 = **30 点**，
        「投射+3」才是 3 点。旧实现只看数字大小，会出现
        「全属性+5(30)」输给「精力+10(实际不值)」这种明显错误。

        规则：
        - 前缀含「全属性 / 所有属性 / 全体」→ ×6；
        - 前缀里有 n 个属性名（「投射+2，弹跳+3」）→ 分别按 1 倍累加；
        - **精力/体力不进这个数**（2026-11-03）：它和属性不是同一量纲，
          单独由 `stamina_gain` 算，只在属性打平后当次级比较；
        - 带概率的（「50%概率 +5」）按 收益×概率 计，并与确定收益取较大值。
        """
        joined = "".join(t.name for t in effect_texts).replace(" ", "")
        certain = 0.0
        best_prob = 0.0
        for m in re.finditer(r"(?:(\d{1,3})%概率)?[^+\d]{0,8}\+(\d{1,3})", joined):
            p = int(m.group(1)) if m.group(1) else 100
            v = int(m.group(2))
            # 说明文字在「+N」前面，就在这次匹配里（不能看 m.start() 之前，
            # 那个位置是空字符串，「全属性+5」会算成 5 而不是 30）
            prefix = m.group(0).split("+")[0]
            if ("全属性" in prefix or "所有属性" in prefix or "全体" in prefix
                    or "六维" in prefix):
                mult = len(cls.ATTR_NAMES)
            else:
                hits = sum(1 for a in cls.ATTR_NAMES if a in prefix)
                if hits:
                    mult = hits
                elif "精力" in prefix or "体力" in prefix:
                    continue          # 精力不算属性分（见 stamina_gain）
                else:
                    mult = 1
            ev = v * mult
            if p >= 100:
                certain += ev
            else:
                best_prob = max(best_prob, ev * p / 100.0)
        if certain == 0.0 and best_prob == 0.0:
            return None
        return max(certain, best_prob)
