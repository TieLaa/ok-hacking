# 监控页

一屏看完当前这一局的进度，并且只放**两颗按钮**：一颗管执行器（＝起始页的【开始(F9)】），
一颗管自动训练任务（＝任务页任务卡的【开始】）。其余都是只读展示和落盘设置。

| 文件 | 作用 |
| --- | --- |
| `src/ui/MonitorTab.py` | 基类：取数据（`_collect`）、动作、布局迁移、热重载 |
| `src/ui/MonitorKitTab.py` | 监控页（唯一）：继承 `MonitorTab`，装配 kit 渲染层 |
| `src/ui/monitor_kit_view.py` | 纯渲染层（ok kit 控件）：只认 layout 字典 + data 字典 |
| `configs/monitor_layout.json` | 布局（区块顺序、高度、文案、宽度比例）；改完存盘 0.5 秒内生效 |

> 2026-12-08：旧 `monitor_view.py`（qfluentwidgets 渲染）与 `assets/ui/monitor.*.qss`、
> `stop.svg` 已删除；kit 版是唯一监控页。

## 界面结构

```
┌ 队长栏（captain）      [▼ 指定流派] ☐ 指定队长 [▼ 角色] [开始/暂停] [■]  ☐ 刷到目标分 [目标分] ☐ 允许吃专注药
├ 左列（left）           准备与扭蛋（自动选择 · 半自动 · 购买球员位置开关）
│                        增强功能（自动存图·全国大赛·满星通关）
│                        当前进度 第N周 星期X · 流派/零用钱/精力/已运行 · 六维 · 分数预测
├ 右列（right）          最近训练（队长 | 分数 | 结束时间，最新在上，可滚 20 条，整列通栏）
└ 最近事件（timeline）  时间 | 事件 | 详情 | 结果
```

> 默认布局 v7 改为左右分栏：左列决定高度，右列「最近训练」跟左列上下边对齐。
> v8 给赛事卡补标题；v9 删「预配置」模式、准备卡改名「准备与扭蛋」并加
> 「购买球员位置」开关（与任务配置键 `扭蛋购买球员位置` 同源）。
> v6 及更早的布局会自动迁移。

> **半自动的确认期**（2026-12-27 用户口径）：槽位填满后不会立刻点「下一步」，
> 而是等 `prep.full_confirm_seconds` 秒（`strategy/params.json`，默认 1 秒）；
> 这段时间里改选（槽位又空了）就取消推进、重新计时。
> 监控页「准备与扭蛋」卡右上角会显示 `等待用户：选择笔记 · 已填满，1 秒后推进`。

> 「最近事件」只记**一次性节点**（2026-12-09 用户口径：每拍的都去掉）：
>
> - 评分 / 选科是唯一来源；event 列显示「评分」「选科」。
> - 每拍都命中的页面（比赛、入口、训练日、科目页、弹窗、周末、天赋小游戏…）
>   一律不写，只更新「当前动作」——那些页面的详情就是整屏 OCR，几秒就刷满 8 行。
> - **例外：步行街扭蛋的买/不买结论**写一条（2026-12-14 用户口径）。每次落定
>   （选中一张 / 刷新后仍不买 / 看不到卡）只写一次：event=「扭蛋」，
>   detail=每张卡的名字+不买理由（`买不起（90>50）` / `缺口不足` / `探卡池只买…`），
>   result=`购买` 或 `不买`。理由由 `places/street.py` 的 `reject` 提供。
>   **三张都不买时改成一张一行**（2026-12-15 用户口径：合并行第三张的理由会被
>   详情列截掉）：detail 以 `1/3`、`2/3`、`3/3` 开头，result=`不买`；
>   若先点了「转运刷新」，这三行 result=`刷新`、第一行带 `刷新前：`。
> - 选科时**每个识别到的科目各写一条**，格式：
>   `<总分> 科目 主M+副S=基数 ×2.47（训练流·人3） [+22 经理]`
>   （人数 = 队友 + 经理，队长不算；倍率查人数表：训练流 / 其它流派两张，
>   n≤6 查表、n>6 按斜率外推，希雅等超上限不封顶；
>   基数不归一化，保留点数，所以 22 点经理帮助和基数分差同量纲、不乘人数；
>   器材值和暴击都已经含在基数里，金/彩框只决定候选资格；
>   尖括号里是实际参与排序的总分，优先属性再 ×1.1；
>   行尾标记：`★` = 实际选中，「优先」= 位置优先属性（总分已 ×1.1），
>   「已减半」/「缺口不足，排除」= 兜底排序的附加规则；
>   一个基数都没读到的科目写 `兜底（没有基数）`；
>   没入候选 / 没探测到的科目写成 `<—> 科目 -> 未入候选（原因）`）。
>   顺序从低分到高分，最优的排在最上面；标记都在行尾，行首对齐。
> - 新增一次性节点：往 `flow.TIMELINE_EVENT_NAMES` 加一行，或让 handler 调
>   `_ui_event(..., event=..., detail=...)` 自己写。

## 改布局

只有一条路：**改 `configs/monitor_layout.json`**（2026-11-10 删掉了界面里的编辑模式）。

- 文件 `mtime` 一变 → 下次轮询（0.5 秒）重建整个页面；
- 默认布局变了（增删卡片、换区块）要把 `DEFAULT_LAYOUT["version"]` 加 1，并在
  `_migrate_layout` 补一段迁移；不写迁移的话，老用户手里的这份文件永远不会更新
  （v0.2.12 商店卡 → 赛事卡就是这么漏的）；
- 布局里的 `_hidden: true` 仍然被尊重（可以手工藏掉一个区块），但界面里没有对应开关；
- 区块顺序＝`sections` 数组顺序，`height` 是固定像素高；hero 里左状态/右属性按内容自适应
  （旧版的 `right_ratio` 拖动比例已随旧页删除）。

各区块支持的键：

| type | 键 |
| --- | --- |
| `connection` | `height` `title` `meta` `show_run` `run_text` `stop_text`（`starting_text` 已是遗留键，不再使用） |
| `captain` | `height` `label` `hint` `show_auto_training` `start_text` `pause_text` `show_stop` `stop_size` `show_score_stop` `show_stamina_toggle` `target_width` `combo_width` |
| `hero` | `height` `kicker` `title` `fallback` `left_min_width` `right_width`（左半边固定四行：当前进度 / 流派+零用钱 / 精力 / 已运行） |
| `cards` | `height`（省略时按分栏剩余高度撑满） `items[]`（`id`/`title`（可省略，省略则不占表头行）/`rows[]`，每行 `[标签, 模板]`/`controls[]`；`id: "recent"` 额外支持 `max_rows` `name_width` `score_width` `time_width`，数据取 `recent`） |
| `split` | `ratio`（如 `[2, 1]`） `left[]` `right[]`（左右列各是一串 section；左列决定行高，右侧撑满对齐） |
| `timeline` | `title` `max_rows` `time_width` `event_width` |

文案里的 `{key}` 是数据占位符（见下方「可用字段」）；`fallback` 是整句兜底，
数据不全时优先显示它。

## 第一栏【开始 / 暂停】＝ 起始页的【开始(F9)】（自定义布局的可选 `connection` 区块）

> 默认布局已不含这一栏（2026-12-08）；下面保留的是 `toggle_connection` 的语义，
> 只有手工在布局文件里加回 `connection` 区块时才会用到。

```python
def toggle_connection(self):
    if not og.executor.paused:
        og.executor.pause()                       # 在跑 → 暂停
    else:
        og.app.start_controller.start()           # 没跑 → 连接 + 启动执行器
```

与框架 `ok/ui/qt/start/StartCard.py:67` 的 `clicked()` **逐字一致**：

| 项 | 口径 |
| --- | --- |
| 判据 | 只有 `og.executor.paused`（`⇄ 开始 ▶ / 暂停 ‖`） |
| 任务 | **不 enable 任何任务** —— 执行器跑起来，任务由队长栏负责 |
| 连接/截图会话 | 归 `start_controller` 自己管，这里不判断、不抢前台 |
| 切页 | 不切。框架的「跳到任务页」只在 `stackedWidget.currentIndex()==0`（起始页）时触发，监控页索引必然 >0 |
| 防连点 | 无（与 F9 一致）。接入期间框架会弹 `StartLoadingDialog`：**铺满主窗口的 30% 灰遮罩 + 倒计时卡片**，按钮既看不到也点不到 |

> **接入那 5~30 秒监控页是被盖住的**，这是框架行为、属预期。想看数据要等接入结束。

2026-11-10 删掉了这条链路上所有自建逻辑：判据 `_connected()`（截图通道 + paused 混判）、
「停止＝断开游戏」（停任务 + 暂停执行器 + 关截图会话）、抢前台、`_connected()` 相关的
测试。现在第一栏只剩上面三行。

## 队长栏【开始 / 继续 / 暂停】＋【■】＝ 任务卡的【开始】与【停止】

```python
# 开始/继续/暂停（同一颗，两种文案）
if enabled and paused:   task.unpause()                        # 框架此时显示 Resume
elif running:            task.pause()
else:                    og.app.start_controller.start(task)   # 刷设备/拉游戏，连上后 enable 本任务

# 【■】停止（图标按钮，无文字）
task.disable()
task._paused = False     # 只清暂停标志：不能调 task.unpause()，它会 executor.start()
```

与框架 `ok/ui/qt/tasks/TaskCard.py:118`（`start_clicked`）+ `:144`（`pause_clicked`）同源；
**`stop_clicked`（`:140`）有意不同**：框架是 `disable()` + `unpause()`，我们只 `disable()`。
因为 `Task.unpause()` 的实体带 `executor.start()`，会把队列里已启用的
其它 onetime 任务唤醒、开始抢鼠标（2026-11-17 复现）。

| 项 | 口径 |
| --- | --- |
| 判据 | `task.enabled / paused / running` 三态（`training_active` 驱动按钮文案） |
| 【■】显隐 | 只看 `task.enabled`（`training_enabled`）—— 与 `TaskCard.update_buttons` 一致：disabled 时那颗 Stop 也是藏起来的 |
| 未连接 | **不判断**。`start_controller.start(task)` 自己刷设备、必要时拉起游戏 exe，连上后 enable |
| 防连点 | 无（与任务卡一致） |
| 抢前台 | 不做（删掉了；真抢前台在执行器线程里由 `GirlsInteraction` 每次点击前做） |
| 停止 | 【■】只停这一个任务：执行器/截图会话/快速比赛都不碰，**配置与注入的队列参数也不清**（任务卡的 Stop 同样不清） |

**副作用（框架设计，不是 bug）**：点队长栏【开始】→ `start_controller.start(task)`
→ `executor.start()` → `communicate.executor_paused.emit(False)` → **可选的连接区块跟着显示【暂停】**。
启动任何任务都必然启动执行器，所以它跟着变是事实。反方向不成立：连接区块【开始】
不 enable 任务，队长栏保持【开始】。

**已知边界**：接入游戏那 5~30 秒里点【■】不会拦住接入 —— 框架的 `start_controller`
没有取消接口，接入走完还会把任务重新 enable。这是框架 `TaskCard` 也有的行为，
不在监控页补丁（旧的自建【■ 完全停止】曾用定时补刀解决，2026-11-10 删掉了）。

## 与框架按钮的对应关系

| 监控页 | 框架里的原型 | 语义 |
| --- | --- | --- |
| 连接区块【开始/暂停】（可选） | 起始页【开始(F9)】`StartCard.clicked` | 执行器总开关 |
| 队长栏【开始/继续/暂停】 | 任务卡【开始】`TaskCard.start_clicked` | 这一个任务的开关 |
| 队长栏【■】 | 任务卡【停止】`TaskCard.stop_clicked` | 停这一个任务（只 disable，不唤醒执行器） |

## 队长 / 流派选择（2026-12-13：先流派、后队长）

- **先选「指定流派」**，再决定是否勾队长；流派下拉决定训练里实际怎么跑；
- 队长下拉**只列所选流派的角色**；没选流派时队长勾选框/下拉都禁用；
- 勾选队长只决定开局「选择队长」页自动选谁，**不改流派**；
- **取消队长只清 `指定队长`，流派保留**；不勾 = 不指定：
  开局沿用游戏恢复的队长（只识别、不回写配置）；
- **改流派会让已勾的队长失效**：清 `指定队长`、取消勾选，队长下拉回到「未选择」；
- **改流派立即生效**：运行中改也马上换，当天剩余行程按新流派重算
  （已经去过 / 买过的不回滚）；
- 队长下拉按流派分组；`队长下拉选择` 会落盘，只在它属于当前流派时才回填；
- **改队长不会丢掉「刷到目标分」的设置**：勾选和目标分都是配置键；
- 没指定队长时勾了「刷到目标分」：开局沿用游戏恢复的队长读位置/评分，
  局末未达标继续开新局（`最大局数` 兜底），**不回写 `指定队长`**；
- 流派未选择 + 没指定队长：开局会**提示并停止**，让用户先在流派下拉里选一个；
  不再回训练室点日历；
- 商店流分组已打开（2026-12-24）；小游戏流的分组继续隐藏：选小游戏流时队长下拉只有「未选择」，
  只能不指定队长开训。

## 满星通关（原试炼赛） / 自动存图 / 刷到目标分 / 允许吃专注药

| 控件 | 作用 |
| --- | --- |
| 自动存图 | 卡片区第一行（原「赛事」卡，默认勾选）。训练倍率 **>500% 且破上一次纪录**时，把数字追加到 `newrecord/boost_records.json`；勾选时同时存当时的画面 `newrecord/boost_<v>_<时间>.jpg`。关闭后只记数字、不存截图。状态落盘（配置键 `自动存图`） |
| 满星通关（原「试炼赛」） | 位置在卡片区最右那张（原「赛事」卡，2026-11-24 去掉表头后无标题）。按钮启动 `TrialTask`：先手动进一关再点，刷到满星退回活动地图页自动停；已经在地图页时点开始会立即停（不替你选关）。任务启用期间按钮显示【停止】，点击 = `task.disable()`（不动执行器）。一次性任务，启用状态不落盘 |
| 全国大赛 | 「赛事」卡里的【开始】：启动 `NationalCupTask`，自动进赛事 → 玩法目录 → 全国大赛，连续挑战到挑战券用完（能跳过就跳过，跳不了进比赛快进）。任务启用期间按钮显示【停止】，点击 = `task.disable()`；判据只看 `enabled`（排队也算），停止后按钮立即回【开始】。启动流程还在连游戏、或刚停止线程还没退出时再点，只提示、不重复排队 |
| 刷到目标分 | 勾上＝练到某局结束评分 ≥ 目标分。没选队长时也**允许勾**：开局沿用游戏恢复的队长读位置/评分，**不回写「指定队长」**。**一局结束**读一次勾选，中途取消＝这局跑完停；运行中才勾（本局开局时没有刷分目标）＝下次【开始】生效（界面提示，不改本局）。目标分输入停 0.5 秒自动保存，不用等失焦 |
| 允许吃专注药 | 映射到配置项 `自动恢复专注`：勾上＝专注低于开一局所需 30 时进恢复页喝 +30/+60 饮料（**绝不用钻石**）；取消＝不进恢复页，宁停不耗 |

`TrialTask` 是 `BaseTask`（一次性任务），不是常驻 `TriggerTask`：点【满星通关】
走 `start_controller.start(task)`，和任务卡【开始】同源；跑到地图页或用户
点停止就结束，不会在重启后自己恢复。

## 可用字段

`_collect()` 产出的 `data` 字典（layout 里的 `{key}` 直接取这些键）：

| 键 | 含义 |
| --- | --- |
| `state` | `idle` / `queued` / `paused` / `running` |
| `week` `day` `stamina` `stamina_max` `stamina_pct` `coin` | 顶栏读数 |
| `captain` `captain_memory` `style` | 勾选/下拉记忆/当前流派 |
| `paused` | **执行器**是否暂停（可选连接区块的判据） |
| `training_running` `training_active` `training_paused` `training_enabled` | 任务状态（队长栏判据；`training_enabled` 管【■】显隐） |
| `auto_save` | 卡片区「自动存图」开关的勾选状态（配置键 `自动存图`） |
| `national_cup_active` `trial_active` | 赛事卡动作按钮状态（只看 `enabled`，含排队）：决定显示【开始】还是【停止】；停止后立即回【开始】，任务线程随后退出 |
| `attrs` `score` | 六维 / 分数预测（六维不齐时 `score` 为 `None`） |
| `skill_color` `skill_gold` `skill_white` `skill_gained` `skill_last` | 技能数（配置里是开局自带，`gained` 是本局三选一累加） |
| `score_stop` `score_target` `stamina_allowed` | 队长栏设置的回填值 |
| `action` `uptime` `task_hint` `timeline` | 当前动作 / 运行时长 / 任务名 / 时间线 |
| `match_countdown` `weekend_plan` `picnic_threshold` `buy_strategy` `shop_today` `fail_rate` `stuck` | 卡片里的派生信息（默认布局已不用，自定义 `rows` 仍可引用） |
| `recent` | 最近几局的最终结果 `[{captain, score, at}]`，跨 run、最新在前（`training_results` 落盘文件的后 20 条） |
| `device_title` `device_meta` | 第一栏的窗口与分辨率 |

**分数预测**：`六维总和 + 75×彩 + 50×金 + 25×白`（每角色开局恒 1 彩 + 1 白，见
`docs/score-model`）。六维缺任何一项都不算分，显示 `—` —— 拿 4 项求和会给出偏低的假分。

## 防闪：`_sticky` 缓存

`info` 是任务每拍覆盖写的 UI 通道，OCR 漏读一拍就会短暂变 `None`，直接渲染就是
「好值 → — → 好值」。`_sticky(key, value)` 只对**展示**生效：这一拍为 `None` 就沿用上一拍。
新一局 `info` 被清空时，这份缓存也一起清掉，免得新角色先显示上一个人的数。
业务判据读的是 `top_bar()` 的返回值，`None` 语义不变。

## 热重载

轮询间隔 500ms（`QTimer`）：

| 变化 | 动作 |
| --- | --- |
| `configs/monitor_layout.json` 的 mtime 变了 | 重读布局 → 重建整页 |

轮询的每一拍同时刷新数据；按钮点完会**立刻**再刷一次（`_update_data()`）。
kit 版主题/强调色跟随框架 `ok.ui.qt.kit.theme`，不再加载 QSS。

## 已知边界

1. **窗口必须可见**：完全遮挡/最小化时 WGC 零帧，页面上什么都不会变。
2. **接入期间监控页被框架遮罩盖住**（见第一栏一节），这是预期行为。
3. 数据来自 `task.info` 与顶栏 OCR：漏读会靠 `_sticky` 顶住，连续漏读就可能停在旧值。
4. 改布局只影响监控页；业务判据全部在 `src/tasks/training/`，与这里无关。
