# AI 自动配置与维护手册

> 用户把本仓库发给你，要求拉取、配置、接入、补配或修改交接目录、升级、卸载 `fl-ai-universal` 时按本文件执行。普通代码阅读或评审无需加载。

---

## 一、执行前提与红线

1. **跨平台**：需本机 Python 3；macOS / Linux 无 `python` 时改用 `python3`。未装 Python 或只弹出 Windows 商店占位时，别把原始报错甩给非技术用户，用大白话提示安装，或手工把 [templates/AGENTS.md](templates/AGENTS.md) 复制或追加到项目根目录；不要复制本仓根目录的 `AGENTS.md`，那是本仓自用版。
2. **按需阅读、克制沟通**：默认不盲读本仓其余 `.md`；用户明确要配置或解绑 `guard_diff_hook.py` 时例外，读 [scripts/README.md](scripts/README.md) 的 Hook 章节。不把原始参数、状态码或 Git 术语直接甩给非技术用户。
3. **保护用户自定义内容与确认红线**：不擅自 `git init`；首次配置、卸载、删除文件或遇任何冲突/自改前须获用户确认。**凡脚本输出 `USER-MODIFIED`、`MULTI-BLOCK`、标记损坏或插件冲突，AI 严禁“热心”用编辑工具替用户覆写、合并或删改，也严禁用 `--force` 强覆**，必须原样保留并向用户汇报。
4. **工具仓自保**。开发仓和运行副本都不能作为 `--target`。

### 固定运行版本

先看现有规则和 Hook 指向哪里。已固定版本的用户，安装、补配和维护都从该版本运行，下文 `<本仓路径>` 指该版本目录。只在开发仓拉取代码，不在副本内拉取或用开发仓脚本把配置改回开发路径。

- **定位开发仓**。优先检查用户指定的克隆或当前工作区，固定副本没有记录原克隆路径。用 `git rev-parse --show-toplevel` 和 `git remote get-url origin` 核对仓根及来源（官方仓 `github.com/Krwaby123/fl-ai-universal` 或用户指定的可信来源），确认当前在跟踪对应远端的 `main`。找不到、存在多个候选或来源不符时先问用户，不从副本路径猜测、不自动切分支。
- **最新稳定版**取该来源已发布的正式标签 `v主.次` 或 `v主.次.补丁` 中版本号最高者，按数字比较，缺补丁号视为 0。用 `git ls-remote --tags origin` 核对标签及其指向的提交（附注标签看 `^{}`），排除预发布标签。不能核实时报告未核实，不能把 `main` 最新提交当作稳定版。仅有未发版改动时保留固定版本，若旧版预览会撤掉已装的新指引，先报告差异，不自动回写。

- 首次固定或换版时，在开发仓按[脚本手册](scripts/README.md)发布并验证选定提交。保留旧目录，列出拟切换的规则文件和手工 Hook，获确认后从候选副本按第二或三节操作。只拉取代码的请求不授权切换版本。
- 规则更新成功后，将已启用的 Hook 指向同一副本，逐项核对规则、交接命令和 Hook 的实际路径，实测允许与拦截。未核对的客户端明确列为未验。途中失败停止切换，报告已改和未改的项。
- 回退时从保留的旧版重新预览同一范围，按确认结果恢复规则与 Hook，再复验。遇到旧版无法识别的新规则，保留现场并报告冲突，不强行覆盖。

---

## 二、一键无损更新流程（用户说「拉取最新版 / 升级 / 同步 `fl-ai-universal`」时执行）

**「拉取最新版」默认包含检查并更新已安装的全局规则。** 在同一次任务里完成，用户指定了范围就只查该范围。发现旧配置，先用一句话说明哪些客户端还在用旧规则，再按下方预览结果处理。能无损更新的直接完成，需确认的事项合并提出，不等用户另说「更新全局」。明确要求「只拉代码」时仅执行第 1 步。

仅刷新当前仍处于我们托管且指纹校验通过的区域；**绝不覆盖用户自改、绝不把用户删掉的托管块重新塞回、绝不趁机给未装工具新装**。操作前提：锁内复核至整批写删结束期间，不与外部编辑器同时保存同一目标文件。

1. **需要获取新版时只在开发仓执行**。先运行 `git status --porcelain`。
   - 工作区有未提交改动时**立即停手**，告知用户本仓有本地改动，严禁强拉、覆盖或自动 `stash`。
   - 工作区干净时仅执行 `git pull --ff-only`；若分支分叉无法快进，同样停手交用户处理。
2. **核对实际配置，再只读预览**。拉取后按开发仓新版手册执行。即使 Git 没有新提交，也要检查现有规则和已启用的 Hook 指向哪里。
   - 直接使用开发仓的，从开发仓预览。不同客户端用不同版本时，按运行目录分组，用 `--global-tools` 限定各组，避免把固定版本改回开发路径。
   - 已固定的，比较实际运行的提交与最新稳定版。若有新版，主动说清当前版本、新版和涉及的客户端，按第一节征求换版确认，获准后从验收通过的新副本继续。未获准时保留原指向。旧副本预览无变化也可能有新版可用。

   ```bash
   # 更新本机已装全局项；若当前打开的是非本工具仓项目，加上 --target 一起更新
   python -X utf8 "<本仓路径>/scripts/setup_project.py" --update --dry-run
   python -X utf8 "<本仓路径>/scripts/setup_project.py" --update --target "<当前项目路径>" --dry-run
   ```
3. **按 `[UPDATE-STATUS=...]` 门禁执行**：
   - **`UP-TO-DATE`**：无需写入，仅表示相对所选运行目录没有待更新的托管内容。未装或用户已删光托管块的文件保持原样。
   - **`CLEAN`**（全量仅含已验证无损原位更新，零冲突、零自改、零删除）：使用同组预览输出 `[PLAN-DIGEST=…]` 中的指纹执行落盘（去掉 `--dry-run`，加上 `--expect-plan <64位指纹>`）。
   - **`NEEDS-CONFIRM`**：立即停手，向用户列出具体清单。
     - `[SWITCH-PENDING]` 会改变运行目录，列出新旧路径和涉及的客户端、项目与 Hook。仅在明确同意本批路径切换后加 `--confirm-source-change --expect-plan <指纹>`。未同意则排除相关目标重新预览，不能沿用原批次。旧版安装器可能没有此检查，即使显示 `CLEAN` 也须先核对路径。
     - 自改或冲突项已原样保护，AI 不会擅自修改；
     - 若用户只更新安全项，确认后去掉 `--dry-run` 仅附 `--expect-plan <指纹>` 执行；
     - 若用户明确同意清理列出的未改动官方旧文件及列出的空目录（如已停用的 `human-sync-gate/SKILL.md`），才附 `--confirm-delete --expect-plan <指纹>` 执行。
   - 若落盘时返回 **`[PLAN-STALE]`**（目标文件在预览后被改动）：脚本已自动整批零写入中止，须重新执行第 2 步预览并向用户汇报。
   - 若写入或删除途中报错或被中断，已完成的操作不会自动回滚。保留原预览清单和报错，排除故障后用原范围重新预览（保留 `--target`、`--global-tools` 等参数）。核对并汇报已完成、待处理和无法确认的项，再按新预览走第 3 步。不得沿用旧指纹或自动重放删除命令。
4. **核对结果**：更新后按原范围再次预览。分别说明代码是否更新、哪些客户端的规则已同步、哪些仍在用旧版或未核实。发现已启用的 Hook 仍指向旧目录时一并提醒，按第一节处理，不自动新增 Hook。

---

## 三、首次配置与补装流程（新用户、新项目或新工具接入）

### 第 1 步 · 选择运行目录

本机没有就克隆到工具目录。需要更新开发仓时按第二节第 1 步操作。已固定运行版本时按第一节选定副本。

### 第 2 步 · 只读预览

**总规则**：始终先跑 `--dry-run`，零写入；卸载或只选部分工具时，预览参数必须与最终执行完全一致，确认后只去掉 `--dry-run`。

```bash
# 首次配置或新工具/新项目接入；第二条仅在当前打开的是非本工具仓的项目时跑，预览会报告 [HANDOFF=...] 状态
python -X utf8 "<本仓路径>/scripts/setup_project.py" --global --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --target "<当前项目路径>" --dry-run

# 事后独立补配 / 修改 / 取消本机交接目录，无需重跑全局或项目选择
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir default --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir "<自定义目录>" --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --clear-handoff-dir --dry-run

# 卸载：用户明确要求时直接跑，跳过安装范围二选一
python -X utf8 "<本仓路径>/scripts/setup_project.py" --remove-global --dry-run
```

**团队共享项目**。若 `AGENTS.md` 会提交给团队，项目预览和执行都加 `--portable`，每位成员仅在执行命令时把 `<fl-ai-universal>` 换成本机工具路径，保留仓内占位符。现有本机模式需要转换时也走这条项目接入流程。常规 `--update` 保持原模式。核对生成结果中没有新增个人路径，不改项目自有内容。

只有脚本缺失时，先看 `git status --short`、`git diff --stat` 和 `git diff --cached --stat`，再按具体文件用 `git --literal-pathspecs diff -- <文件>` 及 `git --literal-pathspecs diff --cached -- <文件>` 补看。新文件在授权范围内分段读。遇到忽略规则核验失败或权限错误，保留未验说明，不绕过检查。

### 第 3 步 · 用 3～5 行大白话确认

只围绕预览里实际出现的项提问。卸载时分开列出将移除的内容和受保护的跳过项，让用户确认。保留的自改规则或插件可能仍会生效，不得报成全部卸载。独立补配、修改或取消交接目录请求直接确认对应预览，脚本会同步刷新本机已装的全局规则，不新装未启用的工具。两者都跳过下方第 1 项。

1. **生效范围二选一，仅首次安装或补装时问**
   - **本机全局**：仅当预览输出 `[GLOBAL-DETECT=OK]` 且有可执行的安装或更新动作时提供。出现 `[GLOBAL-WARN]` 或某工具因冲突 `[SKIP]` 时如实说明，不把跳过项报成已生效。只配置本机已装的 Antigravity / Codex / Claude Code / Gemini CLI，不为未装工具建目录；全局规则文件出现 `APPEND` 时，提醒用户删掉原有手写内容里与托管块重复的部分。说明随时可用 `--remove-global` 一键卸载，但它不处理手工注册的 Hook。
   - **仅当前项目**：只接入或更新项目根目录 `AGENTS.md`。无 `AGENTS.md` 时复制完整模板（能力与成本权衡原则和第 1～5 条在托管块内，第 6 条构建命令在块外）；已有时无托管块就末尾追加同一原则和两条工具使用说明，有托管块或合规旧 `full` 前缀时仅原地刷新官方部分、不覆盖用户自改与第 6 条；仅加 `--force` 会整份重置并覆盖自定义构建命令，须先说明并获同意。仅供本机使用时，可用 `--exclude-local-git` 预览，说明会忽略整个未跟踪文件。若团队文件已跟踪或无法排除，告知用户并建议本机全局配置，不擅自去掉选项重试。
   - **两者不必都装**：项目预览出现 `[GLOBAL-OVERLAP]` 说明本机已有全局规则，再装项目级会让同一工具重复加载。个人项目建议只保留全局；多人协作仓需要项目内规则给别人看时才装项目级。
2. **可选 · 本机跨模型交接目录，默认不配，首次配置必问**
   - 首次配置且预览输出 `[HANDOFF=UNCONFIGURED]` 时，用 1 句话问是否开启：默认建议 `~/.fl-ai-handoff`，即 `--handoff-dir default`；也可自定义本机目录如 `D:/ai-handoff`，不存在时确认后自动创建。路径只存本机 `~/.config/fl-ai-universal/handoff.json`，不进项目 Git。
   - 用户暂不需要就跳过，并提醒日后对 AI 说「帮我补配交接目录」即可补开。
   - 预览已是 `[HANDOFF=CONFIGURED]` 时只告知当前目录，不反复追问；用户要改或取消时用 `--handoff-dir <新目录>` / `--clear-handoff-dir`。取消和卸载都不删历史交接文档。
   - 盘符根如 `D:\`、用户主目录 `~` 本身、目标代码仓内部和 `fl-ai-universal` 自身不能做交接目录，脚本会拦截。
3. **可选 · 裸 `git diff` 硬拦截 Hook，默认不装**：仅当用户主动想在工具调用前强制拦截全量 `git diff` 时，按 [scripts/README.md](scripts/README.md) 的 Hook 章节给出对应客户端配置。须事先说明：Hook 是手工写进客户端配置的，`--remove-global` 不会卸载它；迁移或删除本仓前必须先解除注册，否则脚本缺失会让 Python 返回退出码 `2`，客户端可能因此拒绝所有 Shell 命令。
4. **旧版小助手，仅预览出现 `[RETIRED-FOUND]` 或 `[DELETE-PENDING]` 时处理**：本工具已停止分发防黑盒复习小助手，但已装副本仍可能被客户端加载。未改动的官方副本可在 `--update` 预览确认后用 `--confirm-delete --expect-plan <指纹>` 安全移除；自改副本脚本永不删除。不要为此跑 `--remove-global`，它会卸载整套全局配置。
5. **可选 · 本地时光机，仅项目预览输出 `[VCS=NOT_A_REPO]` 时问**：用大白话说明这是本机备份，AI 改坏文件可快速还原且不上传云端。不擅自 `git init`；用户同意后，等首次 commit 实际成功再说已有可恢复版本；未装 Git 或不需要时走 `safe_diff.py` 的非 Git 只读模式。

### 第 4 步 · 执行与收尾

1. 按确认结果，对第 2 步预览过的同一组参数只去掉 `--dry-run` 执行；全局只选部分工具时，预览与执行都传同一个 `--global-tools`，如 `antigravity,codex`。
2. 选了项目级且当前客户端不原生读 `AGENTS.md`，如只认 `CLAUDE.md` 或 `.cursor/rules` 时，顺口问是否加一行薄引用指向 `AGENTS.md`。
3. 用户要求同时启用 `guard_diff_hook.py` 时，按 [scripts/README.md](scripts/README.md) 配置对应客户端，Codex 须提醒运行 `/hooks` 审阅并信任，并在当前客户端实测一次允许与拒绝。
4. 用 2～3 句大白话汇报实际装好了什么、有无跳过项、如何卸载。若输出了 `[GLOBAL-ANTIGRAVITY]`，提醒可在插件列表里看到 `FL AI Universal` 并随时开关。

---

## 四、常用维护命令

```bash
# 按范围选一组，按第二节门禁使用同组预览指纹。仅全局示例
python -X utf8 "<本仓路径>/scripts/setup_project.py" --update --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --update --expect-plan <64位指纹>
# 全局和指定项目
python -X utf8 "<本仓路径>/scripts/setup_project.py" --update --target "<项目路径>" --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --update --target "<项目路径>" --expect-plan <64位指纹>

# 独立补配 / 修改 / 取消本机交接目录，同步已装全局规则，不删历史交接文件
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir default
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir "<自定义目录>"
python -X utf8 "<本仓路径>/scripts/setup_project.py" --clear-handoff-dir

# 按已确认的预览卸载，保留冲突项、手工 Hook 与历史交接文档
python -X utf8 "<本仓路径>/scripts/setup_project.py" --remove-global
```

---

## 五、临时文件回收

[templates/AGENTS.md](templates/AGENTS.md) 第 3 条要求 AI 把临时文件写进 `ai-scratch/<项目名>/` 并在收尾自清理。会话异常中断的残留与 `%TEMP%` 根目录的历史堆积交给系统：建议在 Windows「存储感知」中开启「删除应用未在使用的临时文件」；各 AI 工具的会话历史按厂商官方保留设置处理，如 Claude Code 的 `cleanupPeriodDays`。
