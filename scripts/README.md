# `fl-ai-universal` 脚本速查与 Hook 配置手册

> 脚本参数、已知边界与可选 Hook 接入/卸载的唯一维护点。macOS / Linux 无 `python` 时改用 `python3`。

## 一、`setup_project.py` — 项目级接入与可选全局装卸

- **项目级只追加不覆盖**：无 `AGENTS.md` 时复制 `templates/AGENTS.md` 并填本机仓路径，`--portable` 保留占位符；已有时无托管块就末尾追加、有托管块就原地刷新，块外字节不变，混合 LF/CRLF 也不变；完整副本默认跳过，`--force` 才整份刷新，会覆盖自定义构建命令。
- **全局重叠提示**：本机已装托管全局规则时，项目级预览与执行都会输出 `[GLOBAL-OVERLAP]`，提醒同一工具会重复加载规则；只提示，不改变写入行为。
- **防误用**：拒绝把本仓作为 `--target`；`--dry-run` 零落盘；拒绝经链接或 junction 越界；不擅自 `git init`；已删参数与缩写直接报错、零写入。
- **全局装卸**：`--global` 只写本机已装客户端：Antigravity 独立插件、Codex、Claude Code、Gemini CLI，可用 `--global-tools antigravity,codex` 限定；`--remove-global` 卸载全部托管全局规则、插件与本机交接配置，不删历史交接文档，**不动手工注册的 Hook**。
- **已停用的小助手**：旧版 `human-sync-gate` 只报 `[RETIRED-FOUND]`；仅 `--remove-global` 按冻结哈希删除未改动的官方全局副本，自改副本保留；项目级副本只报告，核对后手动移除。
- **本机交接目录，可选**：`--handoff-dir <目录|default>` 写入 `~/.config/fl-ai-universal/handoff.json` 并安全建目录，`default` 即 `~/.fl-ai-handoff`；项目级永不把个人路径写进项目 `AGENTS.md`；独立执行 `--handoff-dir` / `--clear-handoff-dir` 会同步刷新已装全局规则，不新装未启用工具。
- **本机排除**：`--exclude-local-git` 只写当前仓 `info/exclude`，linked worktree 同样适用，不改 `.gitignore`；父仓子目录与坏 `.git` 自动跳过。

```bash
python -X utf8 scripts/setup_project.py --target /path/to/project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/project --exclude-local-git
python -X utf8 scripts/setup_project.py --global --global-tools antigravity,codex --dry-run
python -X utf8 scripts/setup_project.py --global --handoff-dir default
python -X utf8 scripts/setup_project.py --remove-global
python -X utf8 scripts/setup_project.py --handoff-dir /path/to/ai-handoff   # 或 --clear-handoff-dir
```

## 二、`safe_diff.py` — 跨目录 12 KB 只读预算守卫

- **硬封顶与状态首行**：首行恒为 `[safe_diff] Mode=GIT|NON-GIT Scan=COMPLETE|PARTIAL Diff=AVAILABLE|UNAVAILABLE Budget=<bytes>`，输出不超过 `--max-bytes`。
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
- **读写分离**：`status` / `latest` / `read` 只读、不建目录；`next` 校验后才建目录，`O_EXCL` 独占写入、编号递增不覆盖；读输出封顶 12 KB，写入超 8 KB 提示 `[SIZE-WARN]`，并输出 `[RELAY-CMD]` 接力口令。
- **多仓隔离**：`.handoff-meta.json` 记录所属仓，`latest --repo .` 只命中当前仓，否则报 `[REPO-MATCH=NONE]`。
- **定位范围**：传完整 `--task YYYY-MM-DD-<slug>` 直接打开该目录，不扫同级；`status` 与不带 `--task` 的 `latest` / `next` 会扫描交接根。

```bash
python -X utf8 scripts/handoff.py status --repo .
python -X utf8 scripts/handoff.py latest --repo . --read
python -X utf8 scripts/handoff.py next --repo . --task my-task --stage impl --model gemini --write-stdin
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
