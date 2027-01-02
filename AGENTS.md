# ok-hacking 项目规则

## 读图（硬规则）

- **先读文本，再考虑看图。** 存证按局分目录（2026-11-10 起）：`logs/<局ID>/debug/<时间>_<tag>/`、`logs/<局ID>/unknown/`（MCP 运行时在 `logs/mcp/<run_id>/<局ID>/` 下）里的调试包都带 `ocr.txt`（文字+坐标）和 `actions.txt`，判断卡在哪一步够用。只有 OCR 漏判（按钮没识别出来）时才读图。
<!-- 变更 2026-11-10 · opencode · 存证改为按局分目录，同步本条路径 · 按局清理才能控住体积；规则细节见 docs/ENGINEERING.md 6.1 -->
- **一个会话最多读 5 张图。** 历史里的图每轮都会重新发给模型：1080p PNG 每张约 3 MB，读图首 token 等待 ≈ 3.5 秒/MB（实测 19 张图让每轮从 5 秒涨到 90 秒）。超过 5 张就开新会话。

## 截图格式

- 调试/存证帧一律存 **JPEG q95 + 4:4:4**：`TrainingTask.dump_debug`（`frame.jpg`，用 `src/tasks/training/constants.py` 的 `JPEG_PARAMS`）、`dump_unknown`（`<name>.jpg`）、`tools/wgc_capture.py`、`tools/win_shot.py` 都已改。
- 为什么不用 PNG：同一帧 PNG 约 2.4 MB、q95 约 0.48 MB，读图耗时与体积成正比（每 MB 约 3.5 秒）。
- 为什么是 4:4:4：项目有按像素/区域取色复核品质、互动的需求，色度抽样会把颜色糊到相邻像素。实测单像素最大色差 4:2:0 是 94、4:4:4 是 20；区域平均色差都在 1 以内。旧版 OpenCV 没有 `IMWRITE_JPEG_SAMPLING_FACTOR_444` 时会自动降级。
- 运行时取色读的是内存帧 `self.frame`，与存盘格式无关。
- 调用截图工具时直接给 `.jpg` 路径：

  ```bash
  PYTHONUTF8=1 .venv/Scripts/python.exe tools/wgc_capture.py out.jpg
  PYTHONUTF8=1 .venv/Scripts/python.exe tools/win_shot.py <pid> out.jpg
  ```
  <!-- 变更 2027-01-02 · opencode · 截图工具示例改为 Git Bash 写法（正斜杠路径 + PYTHONUTF8=1） · OpenCode shell 切为 Git Bash -->

- `docs/shots/` 保持 PNG：`tools/check_handlers.py`、`check_shop_quality.py` 等按 `*.png` 扫描，改成 JPEG 会漏测。

## 工程（硬规则）

- 业务代码只放 `src/tasks/training/`（flow / parsers / scoring / handlers），`tools/` 只放运维脚本，禁止写游戏业务判据。细则见 `docs/ENGINEERING.md`。
- 改 handler 判据或顺序后必须跑 `PYTHONUTF8=1 .venv/Scripts/python.exe tools/check_handlers.py --cache`，exit 0 才能提交；新截图先 `--update-expected` 再人工确认。
  <!-- 变更 2027-01-02 · opencode · 回归命令改为 Git Bash + 局部 venv 写法 · OpenCode shell 切为 Git Bash -->
- **测试不依赖 `logs/`、`configs/`（CI 干净检出没有）**：需要的数据样本放 `tests/fixtures/` 随仓库提交；缺数据用 mock 或明确 skip，不能在 CI 报 `FileNotFoundError`。
  <!-- 变更 2026-12-17 · opencode · 新增测试夹具规则 · v0.3.6 Build 因 test_codex_catalog 读 logs/captures 下未入库 TSV 失败 -->
- **判断安装版只看 `pyappify.pyappify_version`（启动器注入），不能看 `pyappify.app_version`**：源码检出在 tag 上时 app_version 也会被 git 推断，会把开发版误判成安装版；统一走 `training/config_spec.py` 的 `_packaged()` / `is_dev_build()`。
  <!-- 变更 2026-12-17 · opencode · 新增安装版判定口径 · v0.3.9 Build 因 tag 检出时 app_version 非空、is_dev_build 变 False 失败 -->
- **跨边界不猜编码。** 字节在进程 / 管道 / 文件 / 终端之间流动时，要么原样传字节，要么在那一处显式写明 encoding；任何一层替你「字节↔文本」的隐式转换，都会拿本机默认（CP936）去猜，`✓`、假名、带音符字母被改写成 `�`/`?`，且不可逆。判断只有一个问句：**这一步谁在解码、用什么码？** 答不上来，就只传字节。

  当前实例（供对照，不是判据）：2027-01-02 起 AI 的 shell 是 Git Bash（bash 5.3.15；PowerShell 7 已卸载，系统自带 PowerShell 5.1 仍在）。Python 侧用 `PYTHONUTF8=1`（或 `python -X utf8`，不继承子进程）固定自己的 stdio；bash 的 `|`、`>`、`2>` 都是字节透传不转码，但 Windows 原生命令（`cmd` / `powershell.exe` / `chcp` 等）自己吐的仍是 GBK 字节，被 OpenCode 按 UTF-8 解码会坏。踩坑细节见 `docs/PROMPT_PLAYBOOK.md`「跨边界不猜编码」。
  <!-- 变更 2027-01-02 · opencode · 更新「当前实例」为 Git Bash 环境（PowerShell 7 卸载、5.1 仍在） · OpenCode shell 切为 Git Bash -->
  <!-- 变更 2026-11-10 · opencode · 用通用规则替换「跑 Python 前固定 UTF-8」特例 · 特例越加越满、换个语法就失效；通用规则给判断问句，pipe/重定向/subprocess/文件/终端由同一句覆盖 -->
- **MCP 开发循环**（ok-script 2.0.16+）：改已注册任务用 `list_tasks` → 原地改源码 → `reload_tasks(task_ids)` → 用 `tools/mcp/probe.py` / `training.py` 验证，不要重启 GUI。任务类必须保持 `reset_to_start` / `verify_start_state` 可用（`src/tasks/attempt.py`），业务逻辑不复制进 harness。流程见 `docs/MCP_DEV.md`。
- **提交信息写给用户看。** subject 是一句话的「用户能感知的变化」——发版时 pyappify 直接拿两个 tag 之间的提交生成更新提示，`handler`、`TaskExecutor`、`ci/test/chore` 这些内部词会原样出现在用户面前。技术细节放正文；纯内部改动（测试 / CI / 死代码）发版前用 `git rebase -i` 合并或压掉。
  <!-- 变更 2026-11-10 · opencode · 新增提交信息口径 · 安装器更新提示由 tag 之间的 commit 生成，内部词会直接暴露给用户；v0.1.9 前已按此口径重写过一批提交 -->
- 踩到新坑时，把「下次该怎么说」补进 `docs/PROMPT_PLAYBOOK.md`，不要只改代码。
- **同一件事实第二次写进代码时，先找它的家**：数值→`training/strategy/params.json`、文案→`src/tasks/ui/labels.py`、角色→`docs/roster`、页面判据→`training/pages.py`、日志目录→`retention.py`；找不到再新建，并在同一次提交里补来源检查。**只用一次的事实不建家**，写注释说明即可。
  <!-- 变更 2026-11-15 · opencode · 新增「事实先找家」 · 3 周内重复出现角色表 x3、属性名 x4、状态字典 x3；单靠重构会话收敛不住，必须在写入时归位 -->
- **准备页决策只在 `training/prep.py` / `places/street.py`**：2026-12-30 起自动选择/半自动模式删除，改为「懒鬼模式」开关（配置键 `懒鬼模式`，默认关；开 = 笔记/器材自动选择，关 = 等用户手动选并走确认期）；**选择队友页一律直接点「下一步」**（游戏自动沿用上一把队友，不再自动选择/等待）。槽位空/满判据在 `training/prep_slots.py`（只看 `+` 形状，颜色不作判据）；三个 handler 只调 `prep_action()`，不许各写一套。「购买球员位置」关掉后步行街不买球员位置、不为它探卡池、不占 120。
  <!-- 变更 2026-12-27 · opencode · 准备页半自动加「填满确认期」 · 用户反馈填满就点下一步太快、来不及反悔 -->
  <!-- 变更 2026-12-30 · opencode · 自动选择/半自动改为懒鬼开关（默认关）+ 队友页直接下一步 · 用户要求退化旧模式 -->
- **懒鬼关（手动）下槽位填满后不立刻点「下一步」**：先等 `prep.full_confirm_seconds` 秒（`training/strategy/params.json`，默认 2），期间用户改选（槽位又空了）就作废重来；状态机在 `prep.py`（`wait`→`confirm`→`next`），三个 handler 只多一个 `confirm` 分支不点击。懒鬼开与 MCP 不受影响。
  <!-- 变更 2026-12-27 · opencode · 新增准备页填满确认期口径 · 主人选甲方案（固定确认期），时长进 params.json -->
  <!-- 变更 2026-12-28 · opencode · 确认期默认值 3 秒改 1 秒 · 主人要求缩短等待 -->
  <!-- 变更 2026-12-29 · opencode · 确认期默认值 1 秒改 2 秒 · 主人要求 -->
  <!-- 变更 2026-12-30 · opencode · 确认期口径从「半自动」改为「懒鬼关（手动）」 · 模式已删除 -->
- **训练剧本下拉（2026-12-30 用户口径）**：监控页「准备与扭蛋」卡选择要装载的训练剧本——`雪原越冬`（冬季新代码，默认，排在上面）/ `东部大师`（冬季前老代码），配置键 `训练代码`；**运行时锁定不允许更改**（停止后才能切换，下次开始生效）。东部大师只用旧图鉴清单、关闭冬季专属页面/规则（迎战、冬季展示页、出行建材预选、商店补货/冻结/翻页、冬季未知拦截）；雪原越冬走冬季逻辑；选东部大师却进雪原科目页 → 提示并停止。逻辑归口 `training/season.py`。
  <!-- 变更 2026-12-30 · opencode · 文案改名「训练剧本」+ 雪原越冬排上面 + 懒鬼模式移到最后 · 用户口径 -->
  <!-- 变更 2026-12-30 · opencode · 新增训练代码下拉与两套逻辑边界 · 主人确认 1-4 边界 + 运行中锁定 -->
<!-- 变更 2026-12-14 · opencode · 准备页三模式改两模式 + 球员位置开关 · 用户要求取消预配置占位，用球员位置扭蛋开关替代 -->
  <!-- 变更 2026-11-22 · opencode · 新增准备页三模式归口 · 防止队友/笔记/器材三页各写一套判断 -->
- **新开局读画面、中途接手点日历（2026-12-30 用户口径）**：监控页第一栏去掉「指定流派 / 指定队长」文字标签（两个下拉保留，流派下拉隐藏「小游戏流」）；点【开始】弹引导弹窗（文案一句话，初始图是第一周星期一「休息室」+「选择队友」页斜切拼图），用户在「选择队友」页配好队伍后点弹窗【开始】→ 队长读「指导」徽章右侧固定识别框（`Defs.region("team_captain")`）、流派读右上角「队伍能力」固定识别框里人数最多的那行（4 带 1 时流派可与队长角色表流派不同，不清队长），两者写回两个下拉 → 第一局点「下一步」、笔记/器材按懒鬼开关（关时遇空等用户）；弹窗点【开始】后只显示「正在识别队长和流派…」，等任务从「选择队友」页写回下拉/进入流程后自动关闭（2026-12-31 起不再显示笔记/器材引导页）。中途接手（开局不在「选择队友」页）走日历识别（返回带日期页 → 点日历 → 读「XX的训练计划」→ 写回下拉），之后改流派立即生效。文案「刷到目标分」改名「连续刷至」，配置键 `刷到目标分` / `目标分` 不变。
  <!-- 变更 2026-12-30 · opencode · 引导弹窗先识别写回再切笔记/器材，笔记/器材页可点击跳过 · 用户口径 -->
  <!-- 变更 2026-12-30 · opencode · 笔记/器材引导页提示改「点击跳过」，3 秒倒计时自动跳过 · 用户口径 -->
  <!-- 变更 2026-12-30 · opencode · 去掉跳过按钮，改为点击画面任意处跳过（面板鼠标透明） · 用户口径 -->
  <!-- 变更 2026-12-30 · opencode · 引导文案改为「进入「选择笔记/选择器材」页选… ………… (3/2/1)」倒计时 · 用户口径 -->
  <!-- 变更 2026-12-31 · opencode · 引导初始图换成第一周星期一休息室+选择队友斜切拼图，文案同步 · 用户口径 -->
  <!-- 变更 2026-12-31 · opencode · 去掉选择笔记/选择器材引导页，写回下拉/进入流程后直接关弹窗 · 用户口径 -->
  <!-- 变更 2026-12-30 · opencode · 新增新开局读画面/中途接手点日历/引导弹窗口径 · 用户要求去文字标签、加引导弹窗并写回下拉 -->
  <!-- 变更 2026-12-30 · opencode · 流派改为读右上「队伍能力」人数最多的固定识别框（4 带 1），弹窗文案压成一句话 · 用户新口径 -->
  <!-- 变更 2026-12-30 · opencode · 准备页改懒鬼开关 + 训练代码下拉 · 用户要求删除自动选择/半自动、新增赛季代码选择 -->
  <!-- 变更 2026-12-30 · opencode · 队长也改固定识别框 `team_captain`（指导徽章右侧名牌），不再按最近名字猜 · 用户截图指定位置 -->
  <!-- 变更 2026-12-13 · opencode · 新增流派-队长解耦口径 · 用户要求先选流派再勾队长、不勾队长直接按流派连续训练 -->
- **识别方案先画框给主人确认**：新增/修改任何识别（页面判据、元素定位、文字或数值读取、换识别方案）时，先在真实截图上画出代码实际使用的识别区域框并标出 OCR 读出值，发完整路径给主人确认；确认前不改代码、不提交。判据优先固定位置 + 排他性关键词，不按置信度/最近/最像猜。
  <!-- 变更 2026-12-31 · opencode · 新增识别方案先画框确认硬规则 · 多轮历史对话里识别区域没固定/划错/方案不对导致反复返工 -->
- **科目页 OCR 的回归与修复由 agent 自主完成**：用户只做抽查并导出 `ocr_review_marks*.json`；agent 自己跑全量三票分歧扫描（原彩裁图 / 纯色 mask / 全帧文本）、定位、修机制、加 fixture、跑全量回归，不再逐项向用户确认。仓库只有现成 PP-OCRv6 ONNX 模型，没有微调流水线，「训练 OCR」指规则/后处理修复，不是重训模型。
  <!-- 变更 2026-12-09 · opencode · 新增 OCR 自主回归口径 · 用户 2026-12-09 明确「以后直接让你处理 OCR」，避免新会话逐项确认 -->
- **选科评分只在 `training/scoring.py: subject_value` 一处**（2026-12-11 用户口径）：`基数(预览主+副，已含器材和暴击，保留点数) × 人数倍率表(人数, 流派) + 22（经理在场时）`；人数 = 队友 + 经理（队长不算；表情随机，不读具体表情）；人数倍率两张表：训练流 `people_mult_training`（1.00/1.10/1.64/2.47/3.06/3.67/4.34，n>6 每人 +0.60）/ 其它流派 `people_mult_other`（1.00/1.10/1.40/1.85/2.25/2.58/2.94，n>6 每人 +0.35）；表值由 哭0/平10/笑20 × 同表情系数枚举并用攻略三例校验；人数不封顶（希雅等超上限直接外推）；22 点与基数分差同量纲、不乘人数；金框/彩框不进评分、也不单独构成候选（只进日志/漏检存证）；候选 = **有队友小人标识**（老版橙色小人 / 雪原彩色小人），只有框没有小人一律不进备选；旧的五项权重只给「一个基数都没读到」的兜底。监控页「选科」行按同一公式输出。
  <!-- 变更 2026-12-10 · opencode · 新增选科评分口径 · 用户用六张实拍确认器材值已在预览主+副、金/彩只差暴击率；旧的分维归一化 + 加性权重会重复计分；候选池同日改为队友/框满足其一，固化为一条规则 -->
  <!-- 变更 2026-12-11 · opencode · 改为「基数(点) × 人数归一化 + 22 经理」 · 用户三张实拍确认暴击已在预览面板；22/max_base 混量纲不合理，去掉基数归一化，只保留人数归一化 -->
  <!-- 变更 2026-12-11 · opencode · 人数归一化改为「固定表情系数两档」 · 观测最大分母会随每天配对漂移，希雅又能超人数上限；训练流 e=0.20、其它 e=0.12，不封顶，22 权重跨天稳定 -->
  <!-- 变更 2026-12-11 · opencode · 人数系数改为「查表 + 外推斜率」 · 表情倍率非线性，训练流/其它流派前段也不同；表值按社区公式枚举并用攻略三例校验，n>6 按 0.60/0.35 外推 -->
  <!-- 变更 2027-01-01 · opencode · 候选恢复为只认队友小人（老版/雪原一致） · 用户新口径：只有金框/彩框没有小人标识不进备选；暴击已在预览基数里，框不再是候选资格 -->

- **每局训练结果只在 `training/results.py` 记录**：每局即时落盘到 `logs/reports/training_results_*`，停止时汇总；不要在 handler 里各自写 JSON/弹窗。
  <!-- 变更 2026-11-22 · opencode · 新增每局结果归口 · 2026-11-22 实跑发现关窗口会丢当前 run 的内存结果 -->
- 被否决过的方案写进 `docs/decisions.md`（方案 / 原因 / 重提条件），不要再提第二遍。
  <!-- 变更 2026-11-15 · opencode · 新增 decisions.md 约定 · P1~P6 大重构被回滚但原因没记，下一轮 agent 会重提 -->


## 发版（双重发布，顺序有依赖）

**用户说发版 / 打 tag 时，先补 CHANGELOG 再 tag**：给 `CHANGELOG.md` 和 `CHANGELOG.zh-CN.md` 写当前版本的 `## vX.Y.Z` 段落并提交，然后才创建 tag。启动器只读目标 tag 里的这两个文件；缺段会退回显示 `sync vX`（v0.2.5 / v0.2.6 两次实况）。Build 的 `Check changelog for tag` 只是兜底，不要等它报错——那时 tag 已经推出去了。
<!-- 变更 2026-11-22 · opencode · 新增 CHANGELOG 硬规则 · 更新弹窗连续两版只有 sync 提交；此前只写在 docs/release.md，会话不主动读 -->
<!-- 变更 2026-11-22 · opencode · 改为「说发版先补 CHANGELOG 再 tag」 · 用户纠正：CI 在 tag 后才报错等于浪费时间，不能当主方案 -->

**顺序：先推源仓库 tag → 立刻同步更新仓库 → Build 的 setup 才能检出 tag。**

```
① 源仓库推 v* tag
② 立刻触发更新仓库 sync：gh workflow run sync.yml --repo TieLaa/ok-hacking-update -f tag=vX.Y.Z
③ 等 sync success（GitHub / cnb 更新仓库都有这个 tag）
④ Build 的 setup 检出 tag；sync 慢于 setup 会报 Setup failed: Tag 'vX.Y.Z' not found locally after fetch
```

- 更新仓库是 `TieLaa/ok-hacking-update`（`pyappify.yml` 的 `git_url` 指向它，不是源仓库）。
- pyappify 的 setup 在**更新仓库的 clone** 里找 `refs/tags/<tag>`；更新仓库没这个 tag →
  `Setup failed: Tag 'vX.Y.Z' not found locally after fetch`。
- `sync.yml` 从 **GitHub 源仓库**读 tag；源 tag 没推上去，sync 看不到 → **不能「先 sync 再推 tag」**。
- 如果 Build 已经因缺 tag 失败：等 sync 成功后 `gh run rerun <run-id> --failed`，不要重打/移动 tag。
- **发版前在要打 tag 的提交上跑全量测试**：CI 的 `Run tests` 是最后门禁；v0.2.7 就是 `check_duplicates` 拦了 `NationalCupTask` / `QuickMatchTask` 重复的 `HANDLERS` 表（v0.2.8 改为复用同一张表）。新任务复用现有 handler 顺序表时直接引用 `MATCH_HANDLERS`，不要复制。
<!-- 变更 2026-12-03 · opencode · 例子改为共用 MATCH_HANDLERS · 快速比赛已改名 TrialTask，旧句会让人去不存在的类里找 -->
- 只推源仓库 tag 不动更新仓库 → 已安装的用户更新时会停在旧版本。
- 国内安装包只放 cnb **Release 附件**（`TieLaa/ok-hacking-dist`），不要放 `dist` 分支：
  cnb raw 接口限制单文件 100 MiB，202 MiB 的包网页下载会 413。`Export release to cnb`
  在 Build 成功后自动跑；失败再手动填 tag 补跑，跑完确认附件存在。
- 细节见 `docs/release.md`「更新仓库」「安装包镜像」两节。
<!-- 变更 2026-11-23 · opencode · 修正发版顺序：先推源 tag 再 sync，删掉「推 tag 前确认更新仓库」旧说法 · sync.yml 从 GitHub 读 tag，旧顺序对新 tag 不成立；v0.2.8 按新顺序实测成功 -->
<!-- 变更 2026-11-23 · opencode · 新增发版全量测试门禁 · v0.2.7 因 NationalCupTask/QuickMatchTask 重复 HANDLERS 卡在 check_duplicates；改成复用 QuickMatchTask.HANDLERS -->
<!-- 变更 2026-11-14 · opencode · 新增「发版」一节 · v0.1.18 的 Build 就是因为更新仓库没有 v0.1.18 tag 而失败；原文只在 docs/release.md 里，会话不主动读 -->
<!-- 变更 2026-11-18 · opencode · 新增国内安装包发布口径 · v0.2.4 实测 cnb raw 100 MiB 上限，分支里的安装包网页无法下载，改走 Release 附件 -->

## 开跑指令（用户 2026-11-07 口径）
<!-- 变更 2026-11-07 · opencode · 新增「开跑指令」一节 · 用户不再口头复述队长/目标分/吃药条件，改由会话读 configs/TrainingTask.json 自取 -->
<!-- 变更 2026-11-07 · opencode · 「队长队列」配置键已废弃（队列降级为 MCP 注入参数），改口径描述 · 防止会话按已删键找配置 -->

用户说「开始跑了 / 持续跟踪一下」时，**不再复述业务条件**（队长、目标分、吃不吃药）——这些以 `configs/TrainingTask.json` 为唯一真相（GUI 改的就是它），会话里先读它确认当前配置，再动手：

1. 读 `configs/TrainingTask.json`：确认「指定队长」「指定流派」（新开局/接手时脚本会从画面识别并写回）、「自动恢复专注」（吃药；低于开一局所需 30 时自动补）。<!-- 变更 2026-12-30 · opencode · 补「指定流派」与脚本写回口径 · 新开局读选择队友页队长/流派 -->
2. 启动或接上任务，用 `tools/watch_run.py` 跟踪推进，结束时用 `tools/mcp/summarize_run.py` 收账。
3. 卡住/异常时先读 `logs/<局ID>/debug/` 里的 `ocr.txt`（先文本后图，遵守「读图」硬规则），再修复。
4. 连续刷分只走监控页的「连续刷至 + 目标分」（配置键仍为 `刷到目标分` / `目标分`；同一队长练到分停，`最大局数` 兜底）；**多角色队列已于 2026-12-12 删除**，MCP 不再接受 `{"queue": ...}`。`logs/mcp/next_captain.json` 只剩 `{"captain": "..."}` 单队长一次性注入；**用户在 GUI 指定队长会覆盖它**。<!-- 变更 2026-12-30 · opencode · 文案改名「连续刷至」 · 配置键不变 -->
<!-- 变更 2026-12-12 · opencode · 删除开跑指令里的多角色队列/queue 注入 · 多角色队列功能已删除，旧指令会让会话去找不存在的通道 -->
<!-- 变更 2026-11-10 · opencode · 开跑指令第 3 条的调试包路径改到 logs/<局ID>/debug/ · 与按局分目录同步，避免新会话按老路径找不到存证 -->

