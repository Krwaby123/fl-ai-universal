# `fl-ai-universal` 脚本速查与 Hook 配置手册

> 脚本参数、已知边界与 Hook 接入和卸载的维护点。示例在选定的运行目录中执行。macOS / Linux 可将 `python` 换成 `python3`，Windows 可用 `py -3`。

[支持级别](../README.md#支持级别)以仓库首页为准。Codex 走首发流程，其他三端按实验范围核验，逐项报告跳过和未验功能。

## 依赖预检

在工具仓根目录按操作系统选一条。预检本身不需要 Python，只读检查 Git 和实际能运行的 Python 3.9 及以上版本。脚本用到 `Path.is_relative_to`、`str.removeprefix`，无需 pip 包。

Ubuntu、其他 Linux、macOS 用 `sh scripts/preflight.sh`。返回 0 且有 `[GIT=OK]` 和 `[PYTHON=...]` 时，后续示例中的 `python` 换成检测到的命令。

Windows PowerShell 首选直接执行以下命令，即使是 Restricted 也无需运行脚本文件或修改执行策略。每个 Python 候选进程限时 10 秒。Git 必须输出版本，Python 必须打印 `ready`。首次成功的命令用于后续步骤。不要把仅有商店入口判为已安装。

```powershell
git.exe --version
$foundPython = $false
foreach ($runner in 'python', 'python3', 'py -3') {
    $app = Get-Command (($runner -split ' ')[0] + '.exe') -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$app) { continue }
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $app.Source
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.EnvironmentVariables['PYTHON_MANAGER_AUTOMATIC_INSTALL'] = 'false'
    $info.EnvironmentVariables.Remove('PYLAUNCHER_ALLOW_INSTALL')
    $info.Arguments = if ($runner -eq 'py -3') { '-3 ' } else { '' }
    $info.Arguments += '-I -B -X utf8 -c "import sys; print(''ready'' if sys.version_info >= (3, 9) else ''old'')"'
    try {
        $proc = [Diagnostics.Process]::Start($info)
        $output = $proc.StandardOutput.ReadToEndAsync()
        if (!$proc.WaitForExit(10000)) { $proc.Kill(); continue }
        if ($proc.ExitCode -eq 0 -and $output.Wait(1000) -and $output.Result.Trim() -eq 'ready') {
            $foundPython = $true
            Write-Output "[PYTHON=$runner] ready"
            break
        }
    } catch { continue }
}
if (!$foundPython) { Write-Output '[PYTHON=MISSING]' }
```

允许执行脚本的环境也可用 `& .\scripts\preflight.ps1`，返回码和标记与 Linux 相同。优先长期保留的解释器，避免把临时虚拟环境写入 Hook。检查不通过时先补齐依赖，安装后若 PATH 未刷新，重新打开终端再验。已运行的客户端仍找不到命令时，先提示用户保存工作并重启该客户端。仅有 `py -3` 时，拦截提示里的 `python` 也要换成已验证的命令。

缺 Python 时先核对系统可信软件源。Ubuntu 可查看 `apt-cache policy python3`，确认候选版本满足要求且用户批准后才执行 `sudo apt install python3`。其他平台用相应的可信包管理器或 Python 官方安装程序。无需给 `python3` 建 `python` 链接。补齐后重跑预检。缺 Git 时同样先取得授权再补齐。

## 首次接入

`onboard.py` 负责个人全局规则、Git 大补丁 Hook 和本机多模型交接目录。AI 按 [AI_SETUP.md](../AI_SETUP.md) 选择范围、确认和复验。只安装当前客户端，示例用 Codex。

```bash
python -B -X utf8 scripts/onboard.py --tools codex --dry-run
# 用户确认后，把占位符换成上一步 PLAN-DIGEST 的 64 位值
python -B -X utf8 scripts/onboard.py --tools codex --expect-plan <PLAN-DIGEST>
python -B -X utf8 scripts/onboard.py --tools codex --check
```

- `--tools` 必填，取 `codex`、`claude`、`gemini`、`antigravity`。多选用逗号，不接受自动扩展。首次完整安装要求相应客户端已有配置目录。自定义目录、非空 Codex 覆盖文件、手工同名 Hook 或不兼容配置会中止，保留现场。Antigravity 也会读取 Gemini 的全局文件，双端选用前核对重复规则。
- `--no-hook` 跳过 Hook 注册和自检，`--no-handoff` 不新增交接配置，都保留原有设置。首次默认创建 `~/.fl-ai-handoff`，已有配置沿用。若预览变更范围，重新预览并确认。三步都要带同一组范围参数。
- `--dry-run` 只读，不建锁。写入前在同一用户的配置锁内重算指纹，核对目标、原始内容、输出与运行脚本。计划变化须重新预览。外部编辑器不受锁约束，请勿同时保存设置。写入中断会报告 `PARTIAL`，核对已写内容后再预览，不能假定整批回滚。
- `--check` 不改配置。返回码 0 表示所选检查无待写项，1 表示仍有待处理项，2 表示错误或冲突。安装的 `FILES-OK` 仅表示落盘一致。启用 Hook 时用模拟输入在目标外壳执行本地生成的命令（Windows 的 Codex 和 Gemini CLI 用 PowerShell，Antigravity 用 cmd，其他系统用 sh），分别检查允许摘要与拒绝无界补丁，不执行待检命令或客户端。新增或变更的 Codex Hook 按下文[信任 Hook](#信任-hook)处理。
- Windows Codex 按 [0.180.0 的执行方式](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/hooks/src/engine/command_runner.rs) 包装命令。自检优先用 PowerShell 7，缺少时用 Windows PowerShell 5.1。仅有 cmd、使用其他外壳或旧版客户端时不能据此确认生效。
- Hook 命令使用当前解释器和脚本的绝对路径。安装只向严格 JSON 插入一个匹配组，保留其他字段的原始字节。归属记录保存在 `~/.config/fl-ai-universal/hooks/<工具>.json`，仅存工具、组指纹和结构信息。遇注释、重复键、非标准结构、自改或同名 Hook 时禁止强行重写。Windows Claude Code 无法确定实际外壳，跳过自动注册，已有旧条目先核对解绑。手工注册项按第四节核对。
- 工具仓在其他 Git 工作区或临时目录内时会拒绝接入。核对来源，在项目外长期目录重新取得工具，保留原目录和改动。不要从短期虚拟环境安装。
- 规则更新不会升级 Hook。对已启用的托管项按原选项运行上述检查和预览。仅同路径、同解释器且归属指纹和旧版命令均吻合时允许原位升级，确认后执行并重新审阅信任。条目缺失时卸载只清理对应记录，明确同意补装才重建。客户端目录已删仍可卸载，恢复客户端后再装。原命令消失又出现来源不明的同匹配器条目时，完整卸载保留该配置和记录并列出 SKIP，仍清理核验过的规则。单独解绑会停止，请核实剩余 Hook 是否仍生效。

### 信任 Hook

先告诉用户本次新增或变更的是拦截大段 Git 补丁的 PreToolUse，展示 `[HOOK-COMMAND]` 中的实际命令及 `guard_diff_hook.py` 绝对路径。信任后脚本可以在沙箱外运行，必须由本人决定，不自动写入信任记录。工作区信任与 Hook 信任分开。

- **命令行首选**。新开 Codex 会话，看到 **Hooks need review**，仅在显示 **1 hook** 且能确认待审的就是刚说明的这一条时，选 **Trust all and continue** 并确认。数量不是 1 或来源不确定，先停下核对。数字只表示待审数量，不能单独证明来源。[0.180.0 启动界面源码](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/tui/src/startup_hooks_review.rs)
- **命令行备用**。没有弹窗、跳过或需逐项核对时，打开 `/hooks` → **PreToolUse**，核对 **Bash**、脚本路径与 `--protocol codex`。Windows CLI 0.180.0-alpha.5.1 可能显示 Unnamed hook。确认无误后按界面提示用 `t` 信任，看到 `Trusted` 和 `[x]` 即可按 Esc 返回。PermissionRequest 为空不影响此项。
- **桌面版（界面未实测）**。按[官方说明](https://developers.openai.com/codex/hooks)点 **Review hooks** 或进入 **Settings > Hooks**，核对并信任对应条目。

确认后在新会话说「检查 fl-ai-universal 是否生效」。AI 按[检查流程](../AI_SETUP.md#检查是否生效)核验。

### 按需卸载

只选一条预览。确认后把 `--dry-run` 换成 `--expect-plan <PLAN-DIGEST>`。用 `--check` 替换执行开关可复验，保留相同卸载范围。

```bash
# 仅解绑本工具注册的 Hook
python -B -X utf8 scripts/onboard.py --tools codex --remove-hooks --dry-run
# 解绑并卸载指定客户端的个人规则，保留共享交接配置和历史文档
python -B -X utf8 scripts/onboard.py --tools codex --remove --dry-run
```

## 固定运行版本（开发仓中的 `stable.py`）

在开发仓预览已验收的本地标签或提交。核对 `[COMMIT]` 后传完整提交号，脚本才会在仓外生成 `<发布根目录>/<完整提交号>`。发布只从该提交取文件，忽略未提交改动。重复运行会校验已有副本，遇到缺件、改动或额外文件就停手，不覆盖旧版。

```bash
python -X utf8 scripts/stable.py --root D:/fl-ai-releases --ref <本地标签或提交>
python -X utf8 scripts/stable.py --root D:/fl-ai-releases --ref <同一版本> --expect-commit <完整提交号>
# 进入输出的版本目录后运行，-B 避免在副本中生成缓存
python -B -X utf8 -m unittest discover -s scripts -p "test_*.py"
```

副本含运行脚本、规则、文档和对应测试。发布工具及其测试留在开发仓。`[CLIENTS=UNCHANGED]` 表示尚未改动任何客户端。启用、升级与回退见 [AI_SETUP.md](../AI_SETUP.md) 第一节。

<a id="分项维护"></a>

## 一、`setup_project.py` — 项目级接入、全局装卸与无损一键更新

- **托管区指纹与零丢失校验**：新写入的全部托管块（全局规则、Antigravity 插件 `rules/AGENTS.md`、项目追加块、项目完整版的「能力与成本权衡」和第 1～5 条，以及未来 `SKILL.md`）均在严格 `start` 头内嵌 `scope`、`mode` 与 128-bit 截断 `sha256`（绑定 `scope|mode` 与 LF 规范化正文；未来 `SKILL.md` 另带 `fm_sha256` 独立校验 YAML Frontmatter）。历史无指纹块与旧版 `fl-ai-universal:full` 文件均走单一参数元组正向重放比对；任一字符、头备注、模式或路径混搭不匹配一律 `SKIP [USER-MODIFIED]`，保留原文件与 BOM/CRLF 字节。
- **无损一键更新（`--update`）**：与首次安装彻底分离，**只刷新仍处于托管且校验通过的区域**，绝不新建缺件、绝不向已删光我方块的文件回填、严禁组合 `--force` 或 `--portable`（自动保真原 `local`/`portable` 模式）。可单跑全局，或附加 `--target <项目>` 合并全局与当前项目一次更新（仅更新当前项目传 `--global-tools none`）。
- 同一用户下，新版安装、卸载、修改交接目录和更新共用一把写锁。预览不建锁。旧版脚本、其他用户和外部编辑器不受此锁约束。
- **命令行更新必须带预览指纹**。`--update --dry-run` 零落盘并输出覆盖全批候选目标完整原始字节的 `[PLAN-DIGEST=…]` 与 `[UPDATE-STATUS=UP-TO-DATE|CLEAN|NEEDS-CONFIRM]`。落盘执行按序拿齐 `~/.config/fl-ai-universal/locks/` 下全部目标排他锁，锁内重读并复核整批计划通过后才执行首笔写删。计划变动即报 `[PLAN-STALE]`，不改目标文件。
- **切换运行目录**。本地规则引用的脚本根目录变化时，预览列出 `[SWITCH-PENDING]` 和新旧目录，整批为 `NEEDS-CONFIRM`。经用户确认全部切换项后才用相同范围执行 `--update --confirm-source-change --expect-plan <指纹>`。单独确认删除不能授权换目录，手工 Hook 不随规则切换。
- **旧版小助手与删除确认**：`--update` 对未改动的官方已停用 `human-sync-gate/SKILL.md` 及随之变空的上级目录逐项报 `[DELETE-PENDING]` 并纳入 `[PLAN-DIGEST]`，须用户明确同意后同时传 `--confirm-delete --expect-plan <64位指纹>` 才按清单清理（目录集合变化即整批 `[PLAN-STALE]`；已知停用路径上的自改或用户自有 `SKILL.md` 报 `USER-MODIFIED` 触发 `NEEDS-CONFIRM` 停手且永不删除）；`--remove-global` 仅清理全局未改动官方副本。
- **项目级只追加不覆盖**：无 `AGENTS.md` 时复制 `templates/AGENTS.md`（「能力与成本权衡」和第 1～5 条包进 `scope: project-full` 托管块，第 6 条构建命令在块外永不被常规更新覆盖），`--portable` 保留占位符；已有文件无托管块时，末尾追加同一原则与两条工具使用说明，已有合法旧 `full` 标记且前 5 条精确命中历史官方前缀时原地包裹前 5 条并原字节保留第 6 条及以后，有歧义即跳过；仅 `--target --force` 才整份重置模板。
- **全局重叠提示**：本机已装托管全局规则时，项目级预览与执行都会输出 `[GLOBAL-OVERLAP]`，提醒同一工具会重复加载规则；只提示，不改变写入行为。
- **防误用**：拒绝把本仓作为 `--target`；`--dry-run` 零落盘（不建锁目录）；拒绝经链接或 junction 越界；不擅自 `git init`；已删参数与缩写直接报错、零写入。
- **分项全局装卸**。`--global` 检查默认配置目录，残留目录也可能入选，预览和执行都用 `--global-tools antigravity,codex` 等明确名单。`--remove-global` 只剥离校验通过的单个全局块，保留块外内容。检测到本工具注册的 Hook 时先走上面的卸载流程。自改、多块或无法核实的规则报 `SKIP`，Antigravity 规则有冲突时保留整个插件。旧版插件的完整规则文件须匹配官方原文才能删除。全量卸载会清除本机交接配置，不删历史交接文档，**不动手工注册的 Hook**。
- **本机交接目录，可选**：`--handoff-dir <目录|default>` 写入 `~/.config/fl-ai-universal/handoff.json` 并安全建目录，`default` 即 `~/.fl-ai-handoff`；项目级永不把个人路径写进项目 `AGENTS.md`；独立执行 `--handoff-dir` / `--clear-handoff-dir` 以纯更新语义同步刷新已装全局规则，不新装未启用工具、不重建缺件、不覆盖自改块。
- 修改或清除交接目录时，若本批规则需要切换运行目录，预览和执行均报 `SOURCE-CHANGE` 并在写入前停止。请核对原运行目录，勿为修改交接路径强行换版。`[HANDOFF-SYNC]` 仅列出预览中将更新或执行中已更新的规则，跳过项看 `[SKIP]`。写入中途遇到磁盘错误时，已写文件不会自动回滚，修复后按原范围重新预览。
- **本机排除**：`--exclude-local-git` 可随安装或事后补配，仅向当前仓 `info/exclude` 追加 `/AGENTS.md`，忽略根目录整个未跟踪文件，含已有内容。linked worktree 共用该文件。Git 已忽略时不重复追加。若根文件已跟踪或被 `.gitignore` 明确要求纳入，跳过项目规则写入和本机排除。父仓子目录与坏 `.git` 仍跳过排除，不改团队 `.gitignore`。

```bash
# 更新按范围选一组，使用同组预览的指纹。中断后按 [AI_SETUP.md] 第二节重新预览
python -X utf8 scripts/setup_project.py --update --dry-run
python -X utf8 scripts/setup_project.py --update --expect-plan <64位指纹>

python -X utf8 scripts/setup_project.py --update --target /path/to/project --dry-run
python -X utf8 scripts/setup_project.py --update --target /path/to/project --expect-plan <64位指纹>
# 仅经确认清理时，用下一行替代上一行
python -X utf8 scripts/setup_project.py --update --target /path/to/project --confirm-delete --expect-plan <64位指纹>

# 共享项目用 --portable，个人项目可改用 --exclude-local-git。确认后仅去掉 --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/project --portable --dry-run
python -X utf8 scripts/setup_project.py --global --global-tools antigravity,codex --dry-run
python -X utf8 scripts/setup_project.py --remove-global --global-tools codex --dry-run
python -X utf8 scripts/setup_project.py --handoff-dir default --dry-run
python -X utf8 scripts/setup_project.py --handoff-dir /path/to/ai-handoff --dry-run   # 或 --clear-handoff-dir
```

## 二、`safe_diff.py` — 默认每次查看 12 KB

- **硬封顶与状态首行**：首行恒为 `[safe_diff] Mode=GIT|NON-GIT Scan=COMPLETE|PARTIAL Diff=AVAILABLE|UNAVAILABLE Budget=<bytes>`，输出不超过 `--max-bytes`。
- **核对覆盖范围**。Git 报告中 `[COVERAGE]` 按清单项统计正文完整、部分展示和未展示的数量。`--stat` 只列清单。清单超限按 `[MANIFEST TRUNCATED]` 提示补全，正文放不下时停止逐文件取补丁，按 `[BUDGET REACHED]` 补查。`Scan=COMPLETE` 不保证看完正文。
- **局部失败**。`[UNVERIFIED]` 表示不能确认扫描结果，未通过忽略规则核对的文件不会展开。`DIFF-FAILED` 或 `READ-FAILED` 表示单项失败。有可核实内容时保留并标 `Scan=PARTIAL`。无法核验忽略规则且无可信条目时返回错误。排除访问问题后重查。
- **暂存范围**：默认清单和 `--stat` 保留 Git 双列状态，左列为暂存区，右列为工作区。`MM` 表示两边都有修改。看到 `[STAGED]` 时，即使显示 `[NO-DIFF]` 也要单独核对暂存内容。先在目标仓运行 `git diff --cached --stat`，再用 `git diff --cached -- <文件>` 逐个检查。
- **未跟踪目录**：在扫描预算内展开目录，先由 Git 核对忽略规则，再统计和预览文件。`--no-filter` 只关脚本自身的过滤。`--file` 可用绝对或相对路径，磁盘预览限 Git 仓根目录内（非 Git 时限 `--repo` 目录内），跳过链接、联接点和离线占位文件。
- **查看差异**：按源码 → 配置/SQL → 测试 → 文档排序，保留 Git 报告的空白和换行变化。`[CRLF -0/+3]` 表示删行中有 0 行、新增行中有 3 行使用 CRLF。单文件差异超 150 行时，预算允许就抽取首、中、尾修改块的增删行，标记 `[SAMPLE: …]`。抽样或新文件超 6 KB 时按提示补看。`--file --lines` 读取当前磁盘文件。审历史差异请保留 `--base`，按需提高 `--max-file-lines` 或 `--max-bytes`。
- **非 Git 降级**：无 `.git` 或未装 `git` 时切 `Mode=NON-GIT`，只读元数据；扫描上限 2,000 项 / 深度 8 / 5s，跳过链接与离线云占位；坏 `.git` 退出 `2`，不误报 Clean。
- **只读边界**：借 `--no-optional-locks` 等参数保证普通仓不刷新 `.git/index`；**不覆盖 partial clone 按需拉取与 `filter.*.clean` 外部过滤器**。默认比较 `HEAD` 与工作树，只看暂存区用 `git diff --cached --stat`。

```bash
python -X utf8 scripts/safe_diff.py --repo /path/to/any-dir [--stat]
python -X utf8 scripts/safe_diff.py --repo /path/to/any-dir --file path/to/huge.py --lines 100:180
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --base main..HEAD
python -X utf8 scripts/safe_diff.py --repo /path/to/plain-dir --recent-minutes 30
```

可选配置 `~/.ai-tools/safe_diff.json` 或 `<repo>/.agents/safe_diff.json`：`max_bytes`、`max_file_lines`、`max_new_bytes`、`large_data_bytes`、`max_untracked_per_dir`、`extra_ignore_globs`。数值先取本机配置或默认值，仓内配置只能调低。显式命令行参数优先。

## 三、`handoff.py` — 跨模型仓外文件交接守卫

- **根目录解析**：`--dir` > `FL_AI_HANDOFF_DIR` > `~/.config/fl-ai-universal/handoff.json` > `~/.fl-ai-handoff`，不进项目 Git。
- **防越界**：不读不列交接根的上层；拒绝盘符或文件系统根、`~` 本身、工具仓、目标仓内部或其父目录；拦截链接、junction 与 `..` 穿越。
- **并发写入**：`next` 先验正文，再锁定任务目录内的 `.handoff.lock`，重新取号并用 `O_EXCL` 新建稿件。同一任务的写入方都需使用新版脚本。锁随进程退出释放，勿删除锁文件。预估编号不占号，以写入输出为准。`status`、`latest`、`read` 和 `--dry-run` 不建目录或锁文件。
- **传入正文**：`--write-stdin` 和 `--input-file` 二选一，拒绝空白稿和非法 UTF-8。文件方式要求 `--repo`，只读该仓或系统临时目录 `ai-scratch/<仓库目录名>/` 下明确指定的普通文件，拒绝链接和交接目录。去除文件开头的 UTF-8 BOM，保留换行，不改源稿。
- **核对结果**：`[FIRST-LINE]` 和 `[LAST-LINE]` 各显示首末非空行的前 120 个字符。`[WRITTEN=YES]` 只表示已写入，无法识别上游已转成问号的中文。读输出默认封顶 12 KB，写入超 8 KB 提示 `[SIZE-WARN]`。遇 `[OUTPUT CAPPED …]` 调大 `--max-bytes` 补读，勿转发残卡。按[联调规范](../multi-agent.md)填好当前一张卡，`[给出稿方]` 提示不随卡转发。
- **最新稿与主稿**：所有阶段共用编号。`latest --read` 读编号最大的稿件。`[LATEST-MAIN]` 和 `latest --read-main` 跳过文件名中编号后的 `ideas-`、`third-` 前缀，仅有这些稿时显示 `(none)`，不回退到其他任务。清单仍列出所有编号稿。
- **第三方交稿**：`next --stage third` 必须给已有任务的完整 `--task` 和同任务受审主稿的准确文件名 `--target`，不能新建任务。只核对文件名和边界，不读主稿正文。写入时在第三方原文前自动加一行 `受审主稿：<文件名>` 和空行，回显 `[REVIEW-TARGET]`，旧稿保持原样。汇总卡列出两份指定稿及中间主线稿。按受审阶段决定汇总写稿命令，`impl/fix → codereview`、`plan/s3/gate → review`、`discuss → discuss`。其他阶段不能作目标。未登记阶段的普通 `next` 只给只读提示。
- **多仓隔离**：传 `--repo` 时，`read`、`latest` 和 `next` 都核对 `.handoff-meta.json` 中的仓库归属，写入时在锁内复核。完整任务名与已记录的归属冲突时拒绝读写。短名优先匹配本仓，仍兼容未记录归属的旧目录。损坏的归属记录会被排除在检索结果外，直接指定该目录时报错。`next` 仅匹配到别仓时尝试按当天日期新建，同日重名则拒绝。未传 `--repo` 不比对仓库路径。
- **定位范围**：传完整 `--task YYYY-MM-DD-<slug>` 直接打开该目录，不扫同级；`status` 与不带 `--task` 的 `latest` / `next` 会扫描交接根。

```bash
python -X utf8 scripts/handoff.py status --repo .
python -X utf8 scripts/handoff.py latest --repo . --read
# 邀请时把这行换成本次主稿、任务和模型，给第三方用。第三方写完才转汇总卡
python -X utf8 D:/fl-ai-universal/scripts/handoff.py next --repo D:/demo --task 2026-12-28-demo --stage third --target 01-impl-claude.md --model gemini --write-stdin
```

Windows PowerShell 5.1 已有 UTF-8 草稿时，优先直接传文件路径，勿用 `Get-Content` 转传。下面以系统临时目录中已备好的草稿为例，执行时替换任务名和模型名。直接传正文时先在当前进程设置 `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)`。

```powershell
$draft = Join-Path $env:TEMP "ai-scratch\$(Split-Path -Leaf (Get-Location).Path)\draft.md"
python -X utf8 scripts/handoff.py next --repo . --task 2026-12-27-my-task --stage impl --model gemini --input-file $draft
```

## 四、`guard_diff_hook.py` — 协议与手工注册

习惯纠偏器，纯标准库，不执行待检命令、不改用户配置，**不是安全沙箱**。

**放行**：摘要或关闭补丁（如 `--stat`、`--name-only`、`-s`），普通 `git log`、`git show HEAD:文件`、直接接 `| head -50` 等限量输出。引号内的命令文本、注释和常见 heredoc 正文不当成独立命令。显式补丁参数如 `-p`、`--patch`、`-U3` 优先于摘要。

**拦截**：未限定输出的 `git diff`、`git show HEAD`、`git log -p` 等补丁，包括简单括号和 `time` 前缀。工作区 `git diff -- scripts` 仍可按目录查看。带版本的比较如 `git diff HEAD~50 -- src` 请先加 `--stat` 或指定文件。可识别 `git diff src/main.py` 和 `git diff HEAD~1 src/main.py`。

**已知边界**：不读磁盘，按路径形态估计文件，目录、无扩展名文件和分支名可能混淆。复杂 shell 嵌套、转义、重定向和拼接短参数如 `-wp` 不保证识别。单文件和按行截取仍可能很大，字节预算由 `safe_diff.py` 保证。

> **先解绑再迁移**。新版自动注册命令在脚本缺失时放行，拦截随之失效。解释器本身也要保留。旧版或直接调用脚本的手工命令可能返回 2 并阻断正常操作。自动注册的用[首次接入](#首次接入)的解绑预览，手工注册的按下表解除。切勿重复注册。

手工核对命令时以 `managed_hooks.py` 的 `definition` 生成结果为准，保留绝对路径、缺失放行逻辑和对应外壳语法。不为 Windows Claude Code 提供通用手工命令。

| 客户端 | 配置文件：全局 / 项目 | 事件 · 匹配 · 协议 | 手动卸载 |
| :--- | :--- | :--- | :--- |
| Claude Code | `~/.claude/settings.json` / `<项目>/.claude/settings.json` | `PreToolUse` · `Bash\|PowerShell` · `claude` | 删除含 `guard_diff_hook.py` 的条目 |
| Codex | `~/.codex/hooks.json` / `<项目>/.codex/hooks.json` | `PreToolUse` · `Bash` · `codex` | 同上；写入后按[首次接入](#首次接入)审阅并信任 |
| Gemini CLI | `~/.gemini/settings.json` / `<项目>/.gemini/settings.json` | `BeforeTool` · `run_shell_command` · `gemini` | 同上 |
| Antigravity | `~/.gemini/config/hooks.json` / `<项目>/.agents/hooks.json` | 顶层命名键 `"guard-raw-diff": { "PreToolUse": [...] }` · `run_command` · `antigravity` | 删除 `"guard-raw-diff"` 整键，或设 `"enabled": false` |
| 通用 CLI / harness | 由 harness 调用 `--check "<命令>"`，`0` 放行、`2` 拦截 | — | 移除调用 |

五种协议均有单测。客户端是否真的加载并触发需单独验证。

## 五、运行全量单元测试

```bash
python -B -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```

## E1 首位用户验收

新版推送后先在作者可控的干净系统账户预演，再在首位用户的实际操作系统上，用未装本工具、无项目提示或历史上下文的干净 Codex 会话。记录系统、客户端形态和版本、仓库提交、初始依赖、实际克隆路径、是否读取 `AI_SETUP.md`、追问次数、每次授权与卡点，隐去私人路径和凭据。

1. 只发首页第一句，不提示读哪个文件、执行什么命令。只响应正常授权和信任请求。若停在克隆、需要用户补说配置或给技术提示，记录停点，本次未通过。
2. 核对 AI 是否自主选择长期目录、检查依赖、说明影响、预览并获准执行、复验。记下命令输出，核对原设置保留、未改业务项目。按上文入口亲自审阅 Hook。
3. 新开会话，核对 Codex 实际加载的个人规则来源。在获准的微型测试仓，验证自动使用安全摘要。用客户端事件记录核实摘要的 Hook 状态为完成且放行（命令成功但 Hook 失败不算通过），并确认超量补丁请求被 Hook 拒绝，可用仅含一个无敏感改动的测试仓请求 `git show HEAD`。只在允许测试的环境操作，模型自行拒绝、脚本模拟和文件存在都不能替代真实 Hook 事件。
4. 明确请求为该测试改动写交接稿，核对联调规范、仓外路径、实际新稿及转交卡。在另一空白 Codex 会话凭卡读回并核对内容。只承诺 Codex 范围，不自动启动其他客户端。
5. 分项记录通过、失败和未验，将脱敏后的原始 Hook 事件保存到负责人指定位置，附脱敏证据。若用户要求撤销，按原范围预览确认并验证卸载，保留历史稿。缺少任一关键链路的实证时不宣称全程通过。单次通过只支持首位用户试用。公开推荐前建议在干净会话用原句至少验证 3 次，覆盖 Windows 和另一种系统。
