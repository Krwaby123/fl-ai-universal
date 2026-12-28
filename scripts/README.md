# `fl-ai-universal` 脚本速查与 Hook 配置手册

> 脚本参数、已知边界与可选 Hook 接入/卸载的唯一维护点。macOS / Linux 无 `python` 时改用 `python3`。

## 一、`setup_project.py` — 项目级接入、全局装卸与无损一键更新

- **托管区指纹与零丢失校验**：新写入的全部托管块（全局规则、Antigravity 插件 `rules/AGENTS.md`、项目追加块、项目完整版的「能力与成本权衡」和第 1～5 条，以及未来 `SKILL.md`）均在严格 `start` 头内嵌 `scope`、`mode` 与 128-bit 截断 `sha256`（绑定 `scope|mode` 与 LF 规范化正文；未来 `SKILL.md` 另带 `fm_sha256` 独立校验 YAML Frontmatter）。历史无指纹块与旧版 `fl-ai-universal:full` 文件均走单一参数元组正向重放比对；任一字符、头备注、模式或路径混搭不匹配一律 `SKIP [USER-MODIFIED]`，保留原文件与 BOM/CRLF 字节。
- **无损一键更新（`--update`）**：与首次安装彻底分离，**只刷新仍处于托管且校验通过的区域**，绝不新建缺件、绝不向已删光我方块的文件回填、严禁组合 `--force` 或 `--portable`（自动保真原 `local`/`portable` 模式）。可单跑全局，或附加 `--target <项目>` 合并全局与当前项目一次更新（仅更新当前项目传 `--global-tools none`）。
- **整批排他锁与快照门禁（`--expect-plan` / `--confirm-delete`）**：`--update --dry-run` 零落盘并输出覆盖全批候选目标完整原始字节的 `[PLAN-DIGEST]` 与 `[UPDATE-STATUS=UP-TO-DATE|CLEAN|NEEDS-CONFIRM]`。落盘执行按序拿齐 `~/.config/fl-ai-universal/locks/` 下全部目标排他锁，锁内重读并复核整批计划通过后才执行首笔写删；任一目标变动即报 `[PLAN-STALE]` 整批零写入退出。**操作前提**：从锁内最终复核至整批写删结束期间，其他外部写入者（如外部编辑器手动保存或不同用户目录实例）不同时修改该批目标。
- **旧版小助手与删除确认**：`--update` 对未改动的官方已停用 `human-sync-gate/SKILL.md` 及随之变空的上级目录逐项报 `[DELETE-PENDING]` 并纳入 `[PLAN-DIGEST]`，须用户明确同意后同时传 `--confirm-delete --expect-plan <64位指纹>` 才按清单清理（目录集合变化即整批 `[PLAN-STALE]`；已知停用路径上的自改或用户自有 `SKILL.md` 报 `USER-MODIFIED` 触发 `NEEDS-CONFIRM` 停手且永不删除）；`--remove-global` 仅清理全局未改动官方副本。
- **项目级只追加不覆盖**：无 `AGENTS.md` 时复制 `templates/AGENTS.md`（「能力与成本权衡」和第 1～5 条包进 `scope: project-full` 托管块，第 6 条构建命令在块外永不被常规更新覆盖），`--portable` 保留占位符；已有文件无托管块时，末尾追加同一原则与两条工具使用说明，已有合法旧 `full` 标记且前 5 条精确命中历史官方前缀时原地包裹前 5 条并原字节保留第 6 条及以后，有歧义即跳过；仅 `--target --force` 才整份重置模板。
- **全局重叠提示**：本机已装托管全局规则时，项目级预览与执行都会输出 `[GLOBAL-OVERLAP]`，提醒同一工具会重复加载规则；只提示，不改变写入行为。
- **防误用**：拒绝把本仓作为 `--target`；`--dry-run` 零落盘（不建锁目录）；拒绝经链接或 junction 越界；不擅自 `git init`；已删参数与缩写直接报错、零写入。
- **全局装卸**：`--global` 只写本机已装客户端：Antigravity 独立插件、Codex、Claude Code、Gemini CLI，可用 `--global-tools antigravity,codex` 限定；`--remove-global` 卸载全部托管全局规则（Antigravity `rules/AGENTS.md` 若块外有自加规则仅剥托管块并保留文件）、插件与本机交接配置，不删历史交接文档，**不动手工注册的 Hook**。
- **本机交接目录，可选**：`--handoff-dir <目录|default>` 写入 `~/.config/fl-ai-universal/handoff.json` 并安全建目录，`default` 即 `~/.fl-ai-handoff`；项目级永不把个人路径写进项目 `AGENTS.md`；独立执行 `--handoff-dir` / `--clear-handoff-dir` 以纯更新语义同步刷新已装全局规则，不新装未启用工具、不重建缺件、不覆盖自改块。
- **本机排除**：`--exclude-local-git` 只写当前仓 `info/exclude`，linked worktree 同样适用，不改 `.gitignore`；父仓子目录与坏 `.git` 自动跳过。

```bash
# 更新按范围选一组，使用同组预览的指纹。中断后按 [AI_SETUP.md] 第二节重新预览
python -X utf8 scripts/setup_project.py --update --dry-run
python -X utf8 scripts/setup_project.py --update --expect-plan <64位指纹>

python -X utf8 scripts/setup_project.py --update --target /path/to/project --dry-run
python -X utf8 scripts/setup_project.py --update --target /path/to/project --expect-plan <64位指纹>
# 仅经确认清理时，用下一行替代上一行
python -X utf8 scripts/setup_project.py --update --target /path/to/project --confirm-delete --expect-plan <64位指纹>

python -X utf8 scripts/setup_project.py --target /path/to/project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/project --exclude-local-git
python -X utf8 scripts/setup_project.py --global --global-tools antigravity,codex --dry-run
python -X utf8 scripts/setup_project.py --global --handoff-dir default
python -X utf8 scripts/setup_project.py --remove-global
python -X utf8 scripts/setup_project.py --handoff-dir /path/to/ai-handoff   # 或 --clear-handoff-dir
```

## 二、`safe_diff.py` — 跨目录 12 KB 只读预算守卫

- **硬封顶与状态首行**：首行恒为 `[safe_diff] Mode=GIT|NON-GIT Scan=COMPLETE|PARTIAL Diff=AVAILABLE|UNAVAILABLE Budget=<bytes>`，输出不超过 `--max-bytes`。
- **暂存范围**：默认清单和 `--stat` 保留 Git 双列状态，左列为暂存区，右列为工作区。`MM` 表示两边都有修改。看到 `[STAGED]` 时，即使显示 `[NO-DIFF]` 也要单独核对暂存内容。先在目标仓运行 `git diff --cached --stat`，再用 `git diff --cached -- <文件>` 逐个检查。
- **保核心、不藏空白**：按源码 → 配置/SQL → 测试 → 文档排序；空白变化照常显示原始 diff，不用 `-w`，防字符串、缩进等语义变化被藏；单文件超 150 行或新文件超 6 KB 熔断，保留 `@@` 头与 `--file --lines` 钻取命令。
- **非 Git 降级**：无 `.git` 或未装 `git` 时切 `Mode=NON-GIT`，只读元数据；扫描上限 2,000 项 / 深度 8 / 5s，跳过链接与离线云占位；坏 `.git` 退出 `2`，不误报 Clean。
- **只读边界**：借 `--no-optional-locks` 等参数保证普通仓不刷新 `.git/index`；**不覆盖 partial clone 按需拉取与 `filter.*.clean` 外部过滤器**。默认比较 `HEAD` 与工作树，只看暂存区用 `git diff --cached --stat`。

```bash
python -X utf8 scripts/safe_diff.py --repo /path/to/any-dir [--stat]
python -X utf8 scripts/safe_diff.py --repo /path/to/any-dir --file path/to/huge.py --lines 100:180
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --base main..HEAD
python -X utf8 scripts/safe_diff.py --repo /path/to/plain-dir --recent-minutes 30
```

可选配置 `~/.ai-tools/safe_diff.json` 或 `<repo>/.agents/safe_diff.json`：`max_bytes`、`max_file_lines`、`max_new_bytes`、`large_data_bytes`、`max_untracked_per_dir`、`extra_ignore_globs`。

## 三、`handoff.py` — 跨模型仓外文件交接守卫

- **根目录解析**：`--dir` > `FL_AI_HANDOFF_DIR` > `~/.config/fl-ai-universal/handoff.json` > `~/.fl-ai-handoff`，不进项目 Git。
- **防越界**：不读不列交接根的上层；拒绝盘符或文件系统根、`~` 本身、工具仓、目标仓内部或其父目录；拦截链接、junction 与 `..` 穿越。
- **并发写入**：`next` 先验正文，再锁定任务目录内的 `.handoff.lock`，重新取号并用 `O_EXCL` 新建稿件。同一任务的写入方都需使用新版脚本。锁随进程退出释放，勿删除锁文件。预估编号不占号，以写入输出为准。`status`、`latest`、`read` 和 `--dry-run` 不建目录或锁文件。
- **传入正文**：`--write-stdin` 和 `--input-file` 二选一，拒绝空白稿和非法 UTF-8。文件方式要求 `--repo`，只读该仓或系统临时目录 `ai-scratch/<仓库目录名>/` 下明确指定的普通文件，拒绝链接和交接目录。去除文件开头的 UTF-8 BOM，保留换行，不改源稿。
- **核对结果**：`[FIRST-LINE]` 和 `[LAST-LINE]` 各显示首末非空行的前 120 个字符。`[WRITTEN=YES]` 只表示已写入，无法识别上游已转成问号的中文。读输出默认封顶 12 KB，写入超 8 KB 提示 `[SIZE-WARN]`。遇 `[OUTPUT CAPPED …]` 调大 `--max-bytes` 补读，勿转发残卡。按[联调规范](../multi-agent.md)填好当前一张卡，`[给出稿方]` 提示不随卡转发。
- **最新稿与主稿**：所有阶段共用编号。`latest --read` 读编号最大的稿件。`[LATEST-MAIN]` 和 `latest --read-main` 跳过文件名中编号后的 `ideas-`、`third-` 前缀，仅有这些稿时显示 `(none)`，不回退到其他任务。清单仍列出所有编号稿。
- **第三方交稿**：`next --stage third` 必须给已有任务的完整 `--task` 和同任务受审主稿的准确文件名 `--target`，不能新建任务。只核对文件名和边界，不读主稿正文。汇总卡列出两份指定稿及中间主线稿。按受审阶段决定汇总写稿命令，`impl/fix → codereview`、`plan/s3/gate → review`、`discuss → discuss`。其他阶段不能作目标。未登记阶段的普通 `next` 只给只读提示。
- **多仓隔离**：`.handoff-meta.json` 记录所属仓，`latest --repo .` 只命中当前仓，否则报 `[REPO-MATCH=NONE]`。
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

## 四、`guard_diff_hook.py` — 可选跨客户端裸 `git diff` 拦截 Hook

习惯纠偏器，纯标准库，不执行待检命令、不改用户配置，**不是安全沙箱**。

**放行**：非 `git diff` 命令、引号内字面量、引号外 `#` 注释之后的文本；`diff` 之后、`--` 之前的纯摘要参数 `--quiet` `--stat` `--numstat` `--shortstat` `--name-only` `--name-status` `--summary` `--check` `--dirstat` `--raw`，但同时带 `-p` / `--patch` / `-U` / `--binary` / `--no-quiet` / `--patch-with-*` 仍拦截；`git diff -- <具体非通配路径>`，等价全仓、父目录或含通配仍拦截，目录或大文件仍可能输出大补丁，12 KB 上限只由 `safe_diff.py` 保证。

**拦截**，判断前跳过 `NAME=value` 前缀、`&` 调用符与行尾注释：裸 `git diff`、`--cached`、`--exit-code`、`HEAD`、`A..B`、`-- .`；省略 `--` 的 `git diff src/main.py`，补 `--` 即放行；`git diff | head` 等管道，属有限误杀。

**已知边界**：不解析短参数拼接如 `-wp`、`bash -c` / `$()` 嵌套与复杂 PowerShell 转义；不拦 `git show`、`git log -p` 等同样输出大补丁的命令；包装命令覆盖以宿主为准。

> **卸载红线，必读**：异常放行 `exit 0` 只覆盖脚本启动后的运行期异常。脚本文件丢失时 Python 在启动前就返回 `2`，Claude Code、Codex、Gemini CLI 都可能据此拒绝所有 Shell 命令。`--remove-global` 不卸载手工 Hook；迁移、重命名或删除本仓前，务必先按下表解除注册。

`<REPO>` 换成本仓绝对路径，JSON 里用 `/` 或 `\\`；必须显式传 `--protocol`。Claude Code / Codex / Gemini CLI 用同一结构：

```json
{ "hooks": { "<事件>": [ { "matcher": "<匹配>", "hooks": [ { "type": "command",
  "command": "python -B -X utf8 \"<REPO>/scripts/guard_diff_hook.py\" --protocol <协议>" } ] } ] } }
```

| 客户端 | 配置文件：全局 / 项目 | 事件 · 匹配 · 协议 | 手动卸载 |
| :--- | :--- | :--- | :--- |
| Claude Code | `~/.claude/settings.json` / `<项目>/.claude/settings.json` | `PreToolUse` · `Bash\|PowerShell` · `claude` | 删除含 `guard_diff_hook.py` 的条目 |
| Codex CLI | `~/.codex/hooks.json` / `<项目>/.codex/hooks.json` | `PreToolUse` · `Bash` · `codex` | 同上；写入后须在 Codex 内运行 `/hooks` 审阅并信任 |
| Gemini CLI | `~/.gemini/settings.json` / `<项目>/.gemini/settings.json` | `BeforeTool` · `run_shell_command` · `gemini` | 同上 |
| Antigravity | `~/.gemini/config/hooks.json` / `<项目>/.agents/hooks.json` | 顶层命名键 `"guard-raw-diff": { "PreToolUse": [...] }` · `run_command` · `antigravity` | 删除 `"guard-raw-diff"` 整键，或设 `"enabled": false` |
| 通用 CLI / harness | 由 harness 调用 `--check "<命令>"`，`0` 放行、`2` 拦截 | — | 移除调用 |

验证范围：五种协议均有单测；真机只在 Windows 实测过 Claude Code 与 `--check`，其余待挂载后实测。

## 五、运行全量单元测试

```bash
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```
