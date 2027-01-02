# 打包与发布

## 相关文件

| 文件 | 作用 |
| --- | --- |
| `.github/workflows/build.yml` | 监听 `v*` tag：跑测试 → （同步更新仓库）→ 用 PyAppify 打包 → 建 GitHub Release |
| `pyappify.yml` | 安装器配置：应用名、图标、`uac`、每个 profile 的 `git_url` / `main_script` / `requirements` |
| `deploy.txt` | 同步到「更新仓库」的文件清单（玩家实际会下到的内容） |
| `requirements.txt` / `requirements-docs.txt` | pip-compile 生成的锁定文件（运行时 / 文档） |
| `pyproject.toml` | 定义 `qt` / `docs` 两个依赖 profile，是锁定文件的来源 |

## 应用图标（`icons/`）

`pyappify.yml` 的 `icon:` 指向 `icons/icon.png`，安装包、快捷方式、窗口图标都吃这一个源；
`icons/icon.ico` 是同一张图的多尺寸版（16/32/48/64/128/256），给 Windows 壳用。

**换图流程**（不要在画图软件里手工裁，圆形遮罩和 ico 尺寸会不一致）：

```bash
# 1) 抓帧：游戏停在有立绘的页面（时装选择 / 卡面 / 图鉴），存成 jpg
PYTHONUTF8=1 .venv/Scripts/python.exe tools/wgc_capture.py "$LOCALAPPDATA/Temp/opencode/icon_shots/icon_src_06.jpg"

# 2) 拖框：左边整帧、右边实时预览 256/64/32px 成品
PYTHONUTF8=1 .venv/Scripts/python.exe tools/pick_icon_box.py
#    默认读 %TEMP%\opencode\icon_shots\*.jpg|png，也可以把文件夹路径当第一个参数传进去
#    左键拖动圆心 / 滚轮或 +/- 改大小 / WASD 大调 / 方向键微调 / n·p 换帧 / Enter 保存 / Esc 放弃
#    无头自检：加 --check，只验证「读帧 → 裁剪 → 遮罩 → 预览」链路，不写文件

# 3) 存盘后 tools/pick_icon_box.py 会打印取景参数，抄进提交信息
#    BOX frame=icon_src_01.jpg x=388 y=23 side=320
```

存盘规则：框内裁正方形 → 缩到 320px → 圆形遮罩（外圈透明）→ 落 256px PNG + 六尺寸 ICO。
之所以是 256 而不是更大：launcher 和资源管理器最大只用到 256，再大只是白占体积。

要点：

- **右侧 32px 预览必须能认出是谁**。换成半身/全身构图时尤其要看这一格——细节在 32px 会糊成一团。
- **改完必须重新打包才生效**（`deploy` 出安装包）；已经装好的 `ok-hacking` 进程还是旧图标。
- 取景参数只是**记录**用的，不参与生成：下次想复现同一版，照着 `frame / x / y / side` 重新拖即可。
- 拖不动、鼠标没反应，先怀疑窗口工具链而不是坐标：v1（拖边）和 v2（HighGUI 整块跟鼠标）都栽在
  OpenCV 的鼠标回调收不到事件上，v3 换成 PySide6 才稳。

## 当前发布链路（2026-11-22 状态）

```
推 tag v*  ──► GitHub Actions (windows-latest)
                 ├─ Configure git / checkout / Python 3.12
                 ├─ pip install --no-deps -r requirements.txt
                 ├─ 跑 tests/*.py（任一文件失败即 fail）
                 ├─ Stamp version from tag   （把 tag 写进 src/config.py 的 version）
                 ├─ Check changelog for tag  （CHANGELOG 缺当前版本段落就 fail）
                 ├─ pyappify-action（钉 commit + v1.2.7）→ 产出 pyappify_dist/*-setup.exe
                 └─ softprops/action-gh-release 把这些 exe 挂到 Release

更新仓库（ok-hacking-update）由它自己的 workflow 反向拉取，不在本链路里 —— 见下一节。
```

玩家只下 Release 里的 `*-setup.exe`；装好之后的更新由 launcher 去 `pyappify.yml` 的 `git_url` 拉增量。
`pyappify.yml` 两个 profile 已按 region 分开指向（2026-11-10）：China → cnb.cool，Global → GitHub，见「国内更新源」一节。

## 更新日志（CHANGELOG）

安装版的「关于 / 更新成功」弹窗优先读**目标 tag 里**的 `CHANGELOG.zh-CN.md`（中文）和
`CHANGELOG.md`（英文），不是 Release 正文，也不是源仓库的提交信息。

- **发版前先在两个文件里加 `## vX.Y.Z` 段落**，再打 tag。目标版本没有这一段时，启动器会退回
  显示更新仓库的提交信息，也就是 `sync vX.Y.Z`（2026-11-21 v0.2.6 实况：升级弹窗只有
  `sync v0.2.6 / sync v0.2.5`）。
- Build 的 `Check changelog for tag` 会检查两个文件都有当前 tag 的段落，缺了直接失败。
- 更新仓库同步时只带 `deploy.txt` 里的文件；两个 CHANGELOG 已在清单里。
- 旧版启动器（pyappify < v1.2.7）不读 CHANGELOG，升级后仍显示 sync 提交；这类用户
  需要重新跑一次新版安装包换启动器。

## 发版前测试（CI 等价）

- **测试输入必须在仓库里**：需要的样本放 `tests/fixtures/`，不能读 `logs/` / `configs/`
  （两者都不入库，CI 干净检出没有）。v0.3.6 的 `test_codex_catalog` 就因读
  `logs/captures/codex/*.tsv` 在 Build 失败。
- **涉及安装版/版本判定的测试要在打 tag 后的 HEAD 上再跑一次**：pyappify 在源码 tag 检出上
  也会推断出 `app_version`，判断安装版只能看 `pyappify.pyappify_version`。v0.3.9 的
  `test_unknown_shop_detail_saved_once_in_dev` 因此失败。
- **tag 后 Build 在 `Run tests` 失败时不要移动 tag**：修好测试/代码后发下一个 patch
  （v0.3.6→v0.3.7、v0.3.9→v0.3.10），失败 tag 保留但无 Release。

## 本地先打一次包（不用等 CI）

`pyappify` 的 pip 包只是运行时更新器，**打包要用 GitHub Releases 里的那个 Rust 启动器**（最新 v1.2.4）：

```bash
# 1) 下载 pyappify.exe（https://github.com/ok-oldking/pyappify/releases/latest）
# 2) 把 pyappify.yml 的 git_url 临时指向本地仓库，先验证链路
#      git_url: "D:/workspace/ok-hacking"
# 3) 无头构建指定 tag 的完整离线包
./pyappify.exe -c setup -p China --setup-version v0.1.1
```

产物：`pyappify.exe` + `pyappify.yml` + `data/`（Python / venv / 依赖 / 该 tag 的代码）+ `logs/` + `cache/`。
也可以直接双击 `pyappify.exe` 走 GUI 装一遍 —— 这是**唯一**能验证提权弹窗、安装路径中文检测、
Defender 提示的地方，CI 无桌面会话，验不了这些。

发布前最低限度要过一遍：本地 `-c setup` 能出包 → 装上 → 起 GUI → 跑一轮训练。

## 更新仓库（`ok-hacking-update`，由它自己拉源仓库）

`pyappify.yml` 的 `git_url` 指向**只含运行时文件**的 `ok-hacking-update`（内容由 `deploy.txt` 决定），
而不是源仓库。参考项目（ok-ww / ok-ef / ok-nte / ok-duet）都是这个结构。

**同步方向是反的**（2026-11-10 改）：不是源仓库 CI 往外推，而是更新仓库自己的
`workflow_dispatch` / 每日定时任务去拉公开的源仓库。这样**不需要 PAT、不需要 GitHub App**——
`GITHUB_TOKEN` 推自己所在的仓库是合法的，跨仓库推才需要令牌。

```
源仓库推 v* tag
   └─► 更新仓库的 .github/workflows/sync.yml（手动 Run workflow 或每天 03:17 UTC）
          ├─ 按 tag clone 源仓库（公开，匿名可读）
          ├─ 逐行读 deploy.txt 拷文件；源仓库不存在的条目（如 ok/）跳过
          └─ commit + 打同名 tag + push 到 main
```

前提与状态（2026-11-10）：

| 前提 | 状态 |
|---|---|
| `TieLaa/ok-hacking-update` 建为 public | 已完成 |
| `sync.yml` 与 README 入库 | 已完成 |
| `pyappify.yml` 的 `git_url` 指向该仓库 | 已完成 |
| **源仓库 `TieLaa/ok-hacking` 改为 public** | **待做**（否则更新仓库读不到源；玩家也下不了 Release 附件） |
| 源仓库的 `build.yml` 不再需要 Sync 步骤 | 已删除（避免依赖 PAT） |

发版顺序（**2026-11-14 实测修正**，原来写的顺序漏了第 0 步）：

```
0. 源仓库推 v* tag
1. 更新仓库 Actions 跑一次 "Sync from source"（填同一个 tag）→ 等它 success
2. 源仓库 CI 重跑 Build → 出包 + 建 Release
3. 玩家 launcher 才能按新 tag 拉到增量
```

- **第 1 步必须在第 2 步之前**：pyappify 的 setup 步骤在**更新仓库的 clone** 里
  `revparse_single("refs/tags/<tag>")`，更新仓库没这个 tag 就报
  `Setup failed: Tag 'vX.Y.Z' not found locally after fetch`（v0.1.18 实测）。
- 第 1 步手动触发：
  ```bash
  gh workflow run sync.yml --repo TieLaa/ok-hacking-update -f tag=v0.1.18
  gh run watch --repo TieLaa/ok-hacking-update   # 等它 success
  ```
- 第 3 步漏了，已安装的用户更新时会停在旧版本。
- 更新仓库的 sync.yml 同时会推 GitHub 更新仓库和 cnb 镜像（China profile 用后者）。

第三方 Action 一律钉 commit SHA（`pyappify-action` 已钉），不要用 `@master`。

## 国内更新源（cnb.cool，2026-11-10 建）

China profile 的 `git_url` 不指向 GitHub，而是 cnb.cool 上的同名镜像仓库：

| 项 | 值 |
|---|---|
| 仓库 | https://cnb.cool/TieLaa/ok-hacking-update （公开，匿名可 clone） |
| 组织 | `TieLaa`（腾讯 CNB，注册需实名认证） |
| 同步方向 | **GitHub Actions 事件驱动推送**，没有定时抓取 |
| 凭据 | GitHub 更新仓库的 Actions secret `CNB_TOKEN`（cnb 访问令牌，用户名固定 `cnb`） |

推送逻辑在**更新仓库**的 `sync.yml` 末尾：commit + 打 tag + push 到 GitHub 之后，顺手把
`main` 和所有 tag 强推到 cnb。发版那一刻两边就一致，不存在「等下一次抓取」的空窗。

```
源仓库推 tag → sync.yml（手动 Run 或 03:17 定时）→ push GitHub 更新仓库 → push cnb 镜像
```

cnb 仓库里的 `.cnb.yml` 已清空（2026-11-10）：早先那版是 cnb 定时 pull，已废弃 ——
不要在那里再放 crontab，两套机制同时写同一个 main 会互相覆盖。

免费额度（`https://docs.cnb.cool/zh/pricing.md`）：仓库存储 100 GiB、构建 160 核时/月。
只当镜像仓库基本用不到。更新仓库里只放 `deploy.txt` 列的运行时文件，**不要放安装包**。

### 安装包镜像（`TieLaa/ok-hacking-dist`，2026-11-10 建）

安装包不放更新仓库，单独放 cnb 仓库 `https://cnb.cool/TieLaa/ok-hacking-dist` 的
**Release 附件**，由 `export-to-cnb.yml` 上传。

为什么是 Release 不是分支（v0.2.4 实测）：cnb 的 `/-/git/raw/...` 下载接口对单文件限制
**100 MiB**，211 MB 的安装包会返回 413「raw 文件大小 201 MiB 超过限制 100 MiB，请通过
git 客户端拉取」；网页上的「点击下载」也走这个接口。Release 附件（`cnbcool/attachments`
插件，上限 64 GiB）才能给出浏览器直链：

```
https://cnb.cool/TieLaa/ok-hacking-dist/-/releases/download/<tag>/ok-hacking-win32-China-setup.exe
```

公开仓库的附件匿名可下载，链接可以直接贴给用户。`dist` 分支保留为历史快照，不再更新；
以后要 clone 整包仍然可以，但普通用户应走 Release 附件。

导出工作流用源仓库 secret `CNB_RELEASE_TOKEN`（CNB 访问令牌，授权范围勾
`repo-release:rw`）。它和同步更新仓库用的 `CNB_TOKEN`（`repo-contents:rw`）分开，
避免为了传附件去扩大 git 令牌的权限。

为什么必须和更新仓库分开（v0.1.10 事故）：pyappify 打包时会**整仓克隆更新仓库**，
安装包会被一起塞进下一版安装器 —— v0.1.9 的 211 MB 让 v0.1.10 的 setup.exe 涨到 425 MB，
超过 cnb 单文件 256 MiB 的 blob 上限，`export-to-cnb.yml` 直接被 pre-receive hook 拒掉。
搬走后安装包回到 ~211 MB。更新仓库里遗留的 dist 分支用 `Cleanup cnb update-repo dist`
工作流删除。

::: tip 同步链路的前提
`sync.yml` 靠匿名 `curl` 读源仓库的 tag 列表，所以**源仓库必须是 public**（2026-11-10 已转）。
另外 `Check out this repo` 那步必须 `fetch-depth: 0` —— 浅克隆推 cnb 会被
`shallow update not allowed` 拒掉。
:::


## 发版

顺序不能反（v0.1.10 第一次就是这么挂的）：**pyappify 打包时要从更新仓库 checkout 同一个
tag，更新仓库里没有这个 tag，构建就失败**。

```bash
git tag -a v0.1.11 -m "v0.1.11"
git push origin v0.1.11     # 触发 Build
```

推完 tag **立刻**去 https://github.com/TieLaa/ok-hacking-update/actions 跑
**Sync from source**（填同一个 tag）。它 20 秒就完事，而 Build 走到打包步骤要 10 分钟，
赶得上。

如果 Build 已经失败（日志里是 `Tag 'vX.Y.Z' not found locally after fetch`），
**不用重新打 tag**：`gh run rerun <run-id> --failed` 重跑失败的 job 就行。

出包成功后不用手动跑 `Export release to cnb`：Build 成功出 tag 后它会自动触发
（`workflow_run`），把 China 安装包上传成 cnb Release 附件（`TieLaa/ok-hacking-dist`），
国内用户用上面的 Release 直链下载。失败或补历史版本时，才去 Actions 页面手动填 tag 补跑。
`Sync from source` 同一次 Run 里已经把 main + tags 推给 cnb 镜像，国内更新源不会停在旧版本。

`v0.1.0` / `v0.1.1` 是发布链路修好之前的旧 tag，**不要推它们** —— 那时的 `build.yml` 还指向模板作者的仓库。

## 依赖变更后重编锁定文件

```bash
PYTHONUTF8=1 .venv/Scripts/python.exe -m piptools compile --extra qt --strip-extras --no-header --output-file requirements.txt pyproject.toml
PYTHONUTF8=1 .venv/Scripts/python.exe -m piptools compile --extra docs --strip-extras --no-header --output-file requirements-docs.txt pyproject.toml
```

Qt 锁定文件用 `--no-deps` 安装。`pyproject.toml` 直接声明 `pyside6-essentials`，
锁文件里不会出现完整的 `pyside6` metapackage（2026-12-08 删掉 qfluentwidgets 后无需再手工删条目）。
