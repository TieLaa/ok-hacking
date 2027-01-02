# 工程规则（ok-hacking）

> 目的：让「加一个界面」变成可复现的固定流程，而不是每次临场发挥。
> 本文件是规则，`AGENTS.md` 是硬约束（每次会话必加载）。两者冲突时以 `AGENTS.md` 为准。
>
> **模块边界的唯一事实来源是 `docs/ARCHITECTURE.md`**（2026-11-01 定稿）：
> 分层、模块归属、状态归属、门禁都在那里。

## 1. 目录职责

| 路径 | 放什么 | 不放什么 |
|---|---|---|
| `src/tasks/TrainingTask.py` | 任务壳：元数据、`default_config`、`__init__` 状态 | 任何 handler / 解析 / 打分逻辑 |
| `src/tasks/training/flow.py` | 单拍状态机、卡死检测、存证 | 业务判据 |
| `src/tasks/training/parsers.py` | 只读解析：OCR 文本 → 结构化数据、帧取色 | 点击、等待 |
| `src/tasks/training/scoring.py` | 纯打分（输入 dict / 文本，输出数字） | 任何 `self.click` |
| `src/tasks/training/records.py` | **跨局长期纪录**：倍率 best + 每次破纪录的图/条目，写 `newrecord/` | 局内调试存证（那走 `evidence`） |
| `src/tasks/training/daycycle.py` | **全局日期 + 两个新一天入口 + 当天状态**（唯一读顶栏日期的地方） | 具体业务的判据 |
| `src/tasks/training/systemui.py` | **系统级固定控件**（返回 / 倍速 / 历史记录 / 菜单 / 快进） | 任何业务判断 |
| `src/tasks/training/interactions.py` | **通用交互层**：选选项 / 按确定 / 按坐标退出 / 购买成交判定（**零地点知识**） | 地点知识、业务判断 |
| `src/tasks/training/config_spec.py` | **配置项的唯一声明**（键/默认值/类型/说明）；`default_config` 从这里生成 | 业务逻辑 |
| `src/tasks/training/places/<地点>.py` | **地点模块**：内页判据 + 买什么/做什么 + 自己的状态（只给判断，不点击） | 别的地点的知识、点击 |
| `src/tasks/training/handlers/<域>.py` | 按界面域分的 handler：popup / training / weekend / match / entry | 跨域判据、通用工具 |
| `src/tasks/training/handlers/__init__.py` | **唯一**的 `HANDLERS` 优先级表 | 方法实现 |
| `src/tasks/training/constants.py` | 流派地图、JPEG 参数等模块级常量 | 运行期可变状态 |
| `src/tasks/BaseGirlsTask.py` | 通用文字匹配 / 点击 / 截图 / 区域工具 | 养成业务 |
| `src/tasks/ui/labels.py` | **界面上的文字**：按钮表 `BUTTONS`、页面/选项文案、文本正则、角色名归一化（零依赖） | 坐标、区域、业务分支 |
| `src/tasks/ui/Defs.py` | **几何**：区域表 `REGIONS`、坐标、ROI、图标噪声带（不含文案） | 文案、业务分支 |
| `tools/` | 运维脚本：抓图、OCR 转储、回归、日志、日志保留 | 任何游戏业务逻辑 |
| `docs/shots/` | 回归截图（PNG）+ `expected.json` + `.ocr_cache/` | 人工截图素材 |
| `docs/` | 手册、运行报告、已知问题 | 临时草稿 |

## 2. 新增一个界面：固定七步

1. **取证**：把界面截图存 `docs/shots/<日期>-<界面>.png`（必须是 PNG，回归脚本按 `*.png` 扫）。
2. **看文字**：先跑 `python tools/check_handlers.py 这张图.png --cache --verbose`，确认没被现有 handler 认走。
3. **写 handler**：放进对应的域文件，判据写在 docstring 里（为什么用这个词，不用那个词）。
4. **定位置**：在 `training/handlers/__init__.py` 插进元组。判据越独特越靠前；共用「下一步 / 确定」的必须排专属 handler 之后。
5. **登记期望**：`python tools/check_handlers.py 这张图.png --update-expected`，然后**人工确认**命中结果和点击位置合理。
6. **全量回归**：`python tools/check_handlers.py --cache` 必须 exit 0。
7. **提交**：一个界面一个 commit，提交信息写「界面 + 判据关键点」。

## 3. handler 写作规则

- 一个 handler 只处理**一个界面状态**，返回 `True` = 消费本拍。
- 判据优先用**独有文案**；只能用通用词（下一步 / 确定 / 关闭）时，必须显式排除已知的邻居界面。
- 不要按卡片数量拆 handler：同一界面的多张卡在 handler 内部循环（见 `handle_skill_select` / `handle_event_choice`）。
- 点击只出现在 handler / flow；parsers 和 scoring 必须能脱离游戏跑。
- 配置读取一律 `self.config.get("键", 默认值)`，默认值写代码；`configs/*.json` 是用户覆盖，不要当默认值改。

### 3.1 文案：按钮必须是「全等 + 单一来源」

（2026-11-01 落地，动机与量化见 `docs/PROMPT_PLAYBOOK.md`「常量池 vs 入口」那一节）

| 要干的事 | 用什么 | 匹配语义 |
|---|---|---|
| **点一个按钮** | `self.click_button("confirm")` / `self.click_button_and_expect("next", ("选择队友",))` | **全等**（`exact_text`） |
| 判断「在不在这一页」 | `self.match_text(texts, labels.XXX)` | 包含（含整段拼接兜底） |
| 需要拿按钮文本框算位置、或后面还有坐标兜底 | `self.exact_text(texts, labels.BUTTONS["键名"])` 保留原逻辑 | 全等 |

- 按钮文案只写在 `labels.BUTTONS`，键名按**动作**取（`confirm` / `next` / `decide` / `close` / `give_up` / `exit_hatch`），不要按词面取。
- `「下一步」会被 OCR 读成「下一」`（掉字）——这类键在 `labels.OCR_LOSSY` 里声明前缀兜底，**不要**在每个调用处各写一份。
- 新增按钮：先在 `BUTTONS` 里加一项并写清「谁用、为什么是这个组合」，再用 `click_button` 调它。
- 门禁：`check_handlers.py` 的 `check_labels()` 会扫 `src/`，按钮词写在调用处直接 exit 1；
  `tools/labels_allowlist.txt` 是棘轮白名单，**只许缩短**（2026-11-01 已清到 0 行）。

## 4. tools/ 脚本规则

- 一个用途一个文件；文件名动词开头：`check_`（只读校验）、`dump_`（导出）、`capture` / `shot`（抓图）、`start_`（启动）。
- 脚本不写业务判据。需要「怎么点」的逻辑，说明它该进 handler。
- 每个脚本必须有一段 docstring：为什么存在、怎么用、依赖哪些环境（管理员 / 游戏进程 / 缓存）。
- 回归类脚本必须有退出码语义：通过 `0`，失败 `1`。
- **中文输出不要依赖控制台编码**（2026-11-03）：
  - stdout 只保证「不崩」——`tools/_console.utf8_stdout()`（UTF-8 + `errors="replace"`；
    本机默认 cp936，`✓/✗` 会直接 UnicodeEncodeError，看起来像判据失败）；
  - 需要**被读**的中文（OCR 结果、回归报告）写 UTF-8 文件：
    `tools/_console.write_report()` → `logs/reports/`，或同目录的 `ocr.txt`；
    非交互（`stdout.isatty()` 为假）时只打 ASCII 的件数/路径；
  - 原因写在 `tools/_console.py` 顶部：本机码页 936，PowerShell 的 cmdlet 会把
    UTF-8 中文解坏（反过来写 GBK 字节，终端和 cmdlet 两条路都坏）。
    不要靠在调用处记「别用 cmdlet」，靠工具自己把内容落盘。
- 源码里不许出现 U+FFFD（被 GBK 吃掉的字符）：`check_handlers.py: check_mojibake()` 是门禁。

## 5. 回归门禁

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe tools/check_handlers.py --cache            # 必须 exit 0（含结构断言 + 文案门禁）
PYTHONUTF8=1 .venv/Scripts/python.exe tools/check_handlers.py --cache --all-hits # 查抢占（诊断，不强制）
PYTHONUTF8=1 .venv/Scripts/python.exe -m unittest discover -s tests -p "test_training_rules.py"  # 决策逻辑
```

- `docs/shots/expected.json` 是断言表：截图 → 应该命中的 handler。
- `tests/test_training_rules.py` 是决策断言：选哪张卡、点哪个位置、专注怎么解析。回归图只能验证「命中谁」，验证不了「决策对不对」。
- 改 handler 顺序 = 改行为。顺序调整后必须重跑全量。
- `--all-hits` 列出「同一张图有多个 handler 返回 True」。这些不一定是 bug（顺序正确就安全），但**新增**的多命中要确认不是新 handler 判据过宽。
- `check_architecture()`：禁止在判断分支里写 handler 名字（依赖要进 `handlers/__init__.py` 的声明表）。
- `check_labels()`：禁止在调用处写按钮文案（要走 `labels.BUTTONS` + `click_button`）。

## 6. 截图与日志

规则见 `AGENTS.md`（q95 + 4:4:4、先读 `ocr.txt`、单会话最多 5 张图）。

### 6.1 落盘只有一处：`src/tasks/evidence.py`（2026-11-10）

**存证按「局」分目录，落盘策略单点归口。** 调用方只说要存什么，不碰路径：

```
MCP 运行：logs/mcp/<run_id>/<局ID>/{events,unknown,unmark,debug}/ + meta.json
GUI 运行：logs/<局ID>/{events,unknown,unmark,debug}/ + meta.json
局还没开始（MCP reset 阶段就出错）：logs/pre/ 或 <run_id>/pre/

局ID = <mmdd-HHMMSS>[_接手][_第N局][_队长]
```

- **局** = 脚本视角的一局（开始跑流程 → 收工回大厅）。暂停/继续是原地挂起，
  **不换目录**；停止再开始才换。
- `接手` 标记「没指定队长、接手别人开好的局」——那种局的开局时刻脚本不知道，
  时间戳只能表示「开始管它的时刻」。
- 时间戳在 `recover_to_lobby()` **之后**取（回大厅可能几十秒，不算这一局）。
- `meta.json` 记入口 / 队长 / 流派 / 起止时间 / 步数 / 结束原因
  （旧 `run.log` 字节偏移已于 2026-12-29 移除：`logs/run.log` 早已停用，
  现役框架日志是 `logs/ok-script.log`）。
- 四个子目录的文件名规则与老结构**逐字节一致**，老工具只需改成递归扫描
  （`tools/_logdirs.py` 提供了 `evidence_dirs` / `evidence_files`）。
- 图片走 `evidence.write_jpg`（`imencode` + 字节写），**不要**用 `cv2.imwrite`：
  目录名带中文（队长名）时它在 Windows 上静默失败。

### 6.2 保留策略（唯一实现：`src/tasks/retention.py`）

**所有「什么算过期、怎么删」都只在 `src/tasks/retention.py`**，两个调用方只选类别：

| 调用方 | 管的类别 | 时机 |
| --- | --- | --- |
| `EvidenceSink.prune()` | `retention.RUNTIME`：局目录 / clicks 裁行 / 按天日志 / 失效连接记录 | 每局开头 |
| `tools/prune_logs.py` | `retention.ALL`：再加平铺老目录 / mcp 旧 run / 总量兜底 | 手动，默认 dry-run |

- 保留期：配置项 `日志保留天数`（默认 3，`0` = 不清理）。
- 局目录安全阀：名字像局ID + 目录里必须有 `events|unknown|unmark|debug` 之一。
- `clicks.jsonl` **裁行不删文件**（第一行没超期就整份跳过，不做无谓重写）。
- `ok-script.log` 是活跃文件（名字带日期才是按天日志），永不删。
- 连接记录只在**进程已不在**时才删（`retention.pid_alive`，pid + 创建时刻一起比）。
- 平铺老目录只删图片，OCR 文本保留；`logs/mcp` 留最近 10 次 run。
- 永不删：`docs/shots/`（回归语料）、`logs/reports/`（会被覆盖）、局目录的 `meta.json`。
- 总量兜底（`cap`）只删**存证截图**（局目录 / `pre/` / `subject_panels/` 里的图片），
  预算也只算这部分图片；`logs/reports/`（冬季/OCR 审查包）与 `ocr_review`、
  `manual_review`、`mate_ocr` 里的图与标注 json/jsonl 配对，永不进 `cap`
  （2026-12-29 修复：旧 `cap` 扫全 `logs/` 图片，会把 950 MB 冬季审查图删掉，
  违背「永不删 `logs/reports/`」）。
- 有 run 在跑时 `prune_logs.py --apply` 拒绝执行。
- **落盘登记表与开关**（2026-12-29）：`logs/` 顶层名字、`<局ID>/...` 局内子目录以及
  `newrecord`、`screenshots` 全部登记在 `retention.LOG_NAMES`，每项含
  `writer`（谁写）/ `build`（`all` 两版或 `dev` 仅开发版）/ `default`（开发版默认开关）/
  `install_default`（安装版默认开关）/ `config`（覆盖开关的 GUI 配置键，无则 `None`）/
  `cleanup`（清理归属）。
  - 运行时唯一查询口是 `retention.log_enabled(name, config)`：安装版对 `build="dev"`
    一律返回 `False`（配置也打不开）；`config` 里显式存在 `entry["config"]` 键时以它为准；
    否则按版本取 `default` / `install_default`。
  - 已接线的运行时写盘点：`EvidenceSink`（`begin_round` 总开关 + `events` / `unknown` /
    `unmark` / `debug` / `clicks.jsonl` 各自开关，任务 config 由 `AttemptSupport.evidence`
    注入；不走 `begin_round` 的任务如 `TrialTask` 在 `AttemptSupport.evidence` 里按
    登记表默认值初始化 `save`）、`winter_review`（`screenshots/winter_*` 截图对、
    `winter_pending.json`；审查包 `items.json`/`index.html` 归 `reports` 照常写）、
    `parsers.dump_panel_crop`（`subject_panels`）、倍率破纪录存图（`newrecord` 键绑
    「自动存图」，数字始终写 `boost_records.json`）。
  - 新增落盘点**先登记再写代码**。`check_handlers.py` 的 `check_log_names()` 用 **AST**
    扫 `src/` + `tools/` 的 `logs/<名字>`、`newrecord/...`、`screenshots/...`（含变量赋值
    与多行/嵌套 `os.path.join`，跳过注释与 docstring），没登记就让回归失败。
  - 回归替身 `_NullEvidence` 带 `save = False`，跑回归一个字节都不落盘。
- 为什么有这条：`logs/subject_panels/run/` 文档没登记、保留策略不认、也没有门禁，
  一路堆到 5.5 GB / 47,995 张才被发现（2026-12-29）。
### 6.3 选项页卡片实例化（2026-12-29/30）

**选项页 = 固定位置的两个黄色卡片**（左右并排，各自带一条效果条）。
用户 2026-12-29 跑几轮实跑后拍板：判据不能用「任何两个成行/成列的黄框」——
那会把状态播报页、科目页属性面板、面板数字碎片全当选项（采集 33 组里 28 组误抓）。

- **几何闸**：`src/tasks/training/choices.py: is_choice_page()`。位置由实拍反推
  （主人在 1600×900 的参照帧 + 4 张回归图，跨 1307~1920 五种分辨率一致）：
  左卡中心 cx≈0.347、右卡 cx≈0.652、cy≈0.871、宽≈0.27w、高≈0.148h。
  容差在 `strategy/params.json` 的 `choice.geometry`。
- **卡片实例**：`choices.build_cards()` —— 标题在框内相对 y≈0.29、效果在 ≈0.71
  （按框内上下半部分开，**不按「含数字」筛**：「获得防守」就没有数字）。
- **效果分类**：`choices.classify_effect()` → 技能 / 精力 / 属性 / 状态 / 数值。
  「上限」并入属性（用户口径）。
- **优先级选卡**：配置项 `选项卡优先级`（默认 `技能 > 精力 > 属性`）+
  `选项卡精力门槛`（默认 10）。精力+10 只有缺口（上限−当前）> 门槛才选，
  否则顺延；同类里属性按**数学期望**取高（「50%概率体能+40」= 20 > 「体能+10」= 10）。
  这一套**替换**掉了旧的「排除纯回精力 → 按属性期望最高」。
- **未识别复检**：几何达标但卡名/效果读不出来 → 可能是动画没出来，
  `handle_event_choice` 置 `_choice_retry`，主循环**这一拍什么都不点**、等一拍再看
  （等待期挂起看门狗，否则会被当成「点了没反应」而接管 → 点错卡）。
  几何**不**达标 = 不是选项页，不复检。
- **素材采集**：开发版把这类页面的整帧 + 卡片裁图 + OCR + 几何存
  `logs/choice_samples/<日期>/`，json 里带 `recognition`（几何结果、缺哪张卡），
  跑完扫一遍就知道有没有漏识别。

- 2026-11-10 一次性清理：老平铺结构（`logs/events|unknown|unmark|debug/`，10.7 GB）
  与开发期残留（`run_session*`、`live*`、`state_check*`、`topbar/`、`history/`、
  mcp 顶层的一次性脚本日志）已全部删除；旧 OCR 文本也一并清掉（10.7 GB → 34 MB）。
  文档里引用的「logs/unknown/1108-…」这类历史证据帧**已不存在**，只能看文档摘录。

## 7. 重构规则

- 重构前先 commit，并保存一份回归基线（`check_handlers.py --cache` 的输出）。
- 重构后逐张比对基线；命中 handler 有任何差异都必须解释清楚。
- 只搬代码不改行为。要改行为就单独一个 commit。
