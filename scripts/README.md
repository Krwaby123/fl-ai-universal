# `fl-ai-universal` 脚本速查与 Hook 配置手册

> 本文件是全部脚本参数、已知边界以及可选 `guard_diff_hook.py` 接入/卸载片段的唯一维护点。macOS / Linux 无 `python` 命令时替换为 `python3`。

---

## 一、`setup_project.py` — 项目级接入与可选全局装卸

核心行为与边界：
- **项目级默认安全追加与原地刷新**：无 `AGENTS.md` 时复制并填入本机仓路径（`--portable` 保留占位符）；已有 `AGENTS.md` 时绝不覆盖——无托管块则在末尾追加托管注释块，已有托管块则原地刷新，区块外字节（含混合 LF/CRLF）保持不变。
- **防误用与零副作用**：禁止将 `fl-ai-universal` 自身目录作为 `--target`；`--dry-run` 严格零落盘（含零 `__pycache__`）；拒绝经符号链接/Windows junction 越界；绝不擅自 `git init`。
- **可选小助手（默认不装）**：显式传 `--with-human-sync` 安装或升级，`--remove-human-sync` 仅卸载小助手不动规则文件；自定义修改过的小助手默认受保护（需 `--force`）。项目级 `--remove-human-sync` 与 `--with-human-sync`、`--migrate-legacy` 互斥（`--migrate-legacy` 与 `--with-human-sync` 可合用）。
- **全局装卸与卸载范围**：`--global` 仅向本机已安装的客户端（Antigravity 独立插件 / Codex / Claude Code / Gemini CLI）写入托管规则，可用 `--global-tools antigravity,codex` 限定；`--remove-global` 一次性卸载全部托管全局规则、插件、官方小助手与本机交接路径配置（绝不删用户历史交接文档），但**不会动手工注册的 `guard_diff_hook.py` Hook**。
- **可选本机交接目录（默认不配，随时可补配）**：`--handoff-dir <目录或default>` 将交接根目录写入本机 `~/.config/fl-ai-universal/handoff.json`（`default` 等价于 `~/.fl-ai-handoff`）并安全自动建目录；项目级 `--target` 永不把个人路径写进项目 `AGENTS.md`；独立执行 `--handoff-dir` 或 `--clear-handoff-dir` 会自动同步刷新本机已装全局规则，绝不新装未启用工具，也绝不删历史交接文件。
- **版本库本机排除**：`--exclude-local-git` 仅写当前仓库的 `info/exclude`（含 linked worktree），绝不改 `.gitignore`；父仓子目录与坏 `.git` 自动跳过。

```bash
# 项目级：预览 / 接入 / 装卸小助手 / 清理旧版弹窗条款 / 写本机排除
python -X utf8 scripts/setup_project.py --target /path/to/project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/project
python -X utf8 scripts/setup_project.py --target /path/to/project --with-human-sync --exclude-local-git
python -X utf8 scripts/setup_project.py --target /path/to/project --remove-human-sync
python -X utf8 scripts/setup_project.py --target /path/to/project --migrate-legacy

# 全局级：预览 / 安装（可选附带交接目录）/ 装卸小助手 / 一键卸载托管全局项
python -X utf8 scripts/setup_project.py --global --dry-run
python -X utf8 scripts/setup_project.py --global --global-tools antigravity,codex
python -X utf8 scripts/setup_project.py --global --handoff-dir default
python -X utf8 scripts/setup_project.py --global --with-human-sync
python -X utf8 scripts/setup_project.py --global --remove-human-sync
python -X utf8 scripts/setup_project.py --remove-global

# 事后独立补配 / 修改 / 取消本机交接目录（无需重选全局/项目，自动同步已装全局规则）
python -X utf8 scripts/setup_project.py --handoff-dir /path/to/ai-handoff --dry-run
python -X utf8 scripts/setup_project.py --handoff-dir /path/to/ai-handoff
python -X utf8 scripts/setup_project.py --clear-handoff-dir
```

---

## 二、`safe_diff.py` — 跨目录 12 KB 只读预算守卫

核心行为与已知边界：
- **12 KB 硬封顶 + 固定状态首行**：首行恒为 `[safe_diff] Mode=GIT|NON-GIT Scan=COMPLETE|PARTIAL Diff=AVAILABLE|UNAVAILABLE Budget=<bytes>`，二进制直写 UTF-8 LF，绝不超过 `--max-bytes`。
- **保核心与缩进保护**：按核心源码 → 配置/SQL → 测试 → 文档排序；`.py`/`.yml`/`Makefile` 等缩进敏感文件永不用 `-w`；单文件超 `150` 行或新建文件超 `6 KB` 自动熔断，保留 `@@` hunk 头与 `--file --lines` 钻取命令。
- **非 Git 只读降级与安全扫描**：无 `.git` 或未装 `git` 自动切 `Mode=NON-GIT`（只读元数据，不读文件正文，保留 Office/PDF 元数据行）；共享 `2,000` 目录项 / 深度 `8` 层 / `5s` 预算，跳过符号链接、Windows junction 与离线云占位文件；坏 `.git` 明确报错退出码 `2`，不误报 Clean。
- **只读已知边界**：通过 `--no-optional-locks -c diff.autoRefreshIndex=false -c core.fsmonitor=false --no-ext-diff --no-textconv` 保证普通本地仓不刷新 `.git/index`；**该只读保证不覆盖 partial clone（按需远端拉取对象）与 `.gitattributes` `filter.*.clean` 外部过滤器**。此外默认比较 `HEAD` 与工作树，若只想看暂存区请用 `git diff --cached --stat`。

```bash
python -X utf8 scripts/safe_diff.py --repo /path/to/any-dir
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --stat
python -X utf8 scripts/safe_diff.py --repo /path/to/any-dir --file path/to/huge.py --lines 100:180
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --base main..HEAD
python -X utf8 scripts/safe_diff.py --repo /path/to/plain-dir --recent-minutes 30
```

可选配置文件（免配即用，按需放 `~/.ai-tools/safe_diff.json` 或 `<repo>/.agents/safe_diff.json`）：

```json
{
  "max_bytes": 12288,
  "max_file_lines": 150,
  "max_new_bytes": 6144,
  "large_data_bytes": 20480,
  "max_untracked_per_dir": 30,
  "extra_ignore_globs": ["*.generated.cs", "Assets/Art/*"]
}
```

---

## 三、`handoff.py` — 跨模型仓外文件交接守卫

核心行为与物理边界：
- **4 级跨机自动解析（绝不污染项目 Git）**：`--dir` > 环境变量 `FL_AI_HANDOFF_DIR` > 本机 `~/.config/fl-ai-universal/handoff.json` > 默认 `~/.fl-ai-handoff`。
- **物理防越界与防呆拦截**：绝不读取或列举 `<handoff-dir>` 的上层目录；拒绝把盘符/文件系统根（`D:\`、`/`）、用户主目录本身（`~`）、工具仓自身、目标仓库内部或包含目标仓库的父目录设成交接根目录；跳过并拦截符号链接、Windows junction 与 `..` 路径穿越。
- **只读与写时自动建目录**：`status` / `latest` / `read` 严格只读（目录不存在时不建目录，输出 `[HANDOFF=EMPTY]`）；`next` 在通过安全校验后自动创建缺失的交接根目录与任务子目录，并通过 `O_EXCL` 独占写入防止覆写前序文件，按全局递增序号（`01`、`02`、`03`…）顺延，所有读输出硬封顶 12 KB UTF-8。
- **多仓库精准隔离**：任务目录写入 `.handoff-meta.json` 记录对应仓库，`latest --repo .` 优先命中当前仓库最新任务；若仅存在其他仓库任务则返回 `[REPO-MATCH=NONE]` 列清单，绝不串仓误读。

```bash
# 只读查看当前本机交接根目录与任务清单
python -X utf8 scripts/handoff.py status --repo .

# 只读定位当前仓库最新任务与最新交接稿（附 --read 同时输出正文，硬封顶 12 KB）
python -X utf8 scripts/handoff.py latest --repo . --read

# 只读查看指定历史文件
python -X utf8 scripts/handoff.py read --task 2026-12-14-my-task --file 01-plan-gemini.md

# 分配并独占写入下一个递增编号文件（首轮传 --task，续轮凭 --repo . 自动复用同仓任务）
python -X utf8 scripts/handoff.py next --repo . --task my-task --stage plan --model gemini --write-stdin
python -X utf8 scripts/handoff.py next --repo . --stage review --model claude --dry-run
```

---

## 四、`guard_diff_hook.py` — 可选跨客户端裸 `git diff` 拦截 Hook

定位：轻量级习惯纠偏器（单文件纯标准库、≤250 行、不执行待检命令、不调用 Git、不改任何用户配置），**不是安全沙箱**。

### 1. 判定规则与已知边界

- **放行**：
  - 所有非 `git diff` 命令、引号内字面量以及引号外词边界 `#` 注释之后的文本（如 `echo "git diff"`、`git commit -m "fix git diff"`、`echo ok # foo; git diff`）；
  - 纯摘要参数：`--quiet`、`--stat`、`--numstat`、`--shortstat`、`--name-only`、`--name-status`、`--summary`、`--check`、`--dirstat`、`--raw`（**仅在 `diff` 之后、`--` 之前识别**；若同时带 `-p`/`--patch`/`-U`/`--binary`/`--no-quiet`/`--patch-with-stat`/`--patch-with-raw` 等显式补丁或取消静默参数则仍拦截）；
  - 定向路径例外：`git diff -- <具体非通配路径>`（如 `git diff -- src/main.py`；纯字符串规范化后若等价于全仓/父目录如 `./.`、`scripts/..` 或含 `*`/`?`/`[`/`:` 通配/魔术前缀则仍拦截）。注意：若 `<路径>` 是目录或超大文件仍可能吐出较大补丁，**12 KB 物理上限仅由 `safe_diff.py` 保证**。
- **保守拦截**（自动跳过 `NAME=value` 环境变量前缀、`&` 调用符与 `#` 行尾注释，提示改用语义匹配的 `safe_diff.py` / `git diff --cached --stat` / `--stat` / `-- <文件>`）：
  - 裸全量 `git diff`、`git diff --cached`、`git diff --exit-code`、`git diff HEAD`、`git diff A..B`、`git diff -- .`；
  - 省略 `--` 的 `git diff src/main.py`（静态词法无法与分支/引用区分，补 `--` 即可放行）以及管道 `git diff | head` / `git diff | wc -l`（存在有限误杀，避免解析跨 Shell 管道）。
- **已知边界**：不解析短参数拼接（如 `-wp`、`-wU3`）、嵌套解释器/别名（`bash -c`、`$()`）或复杂 PowerShell 反引号转义；各客户端对复杂包装命令的 Hook 覆盖范围以其宿主实现为准（例如 Codex 目前对非简单 Shell 调用仅为部分覆盖）。

### 2. 异常放行范围与卸载红线（必读）

> **重要提醒**：
> 1. 本脚本的异常放行（fail-open 返回 `exit 0`）**仅覆盖脚本成功启动后的运行期异常**（非法参数、损坏 JSON、未闭合引号等）。
> 2. **不覆盖脚本文件丢失或路径失效**：一旦 `guard_diff_hook.py` 路径不存在，Python 解释器会在脚本启动前直接返回退出码 `2`；Claude Code、Codex、Gemini CLI 均可能将退出码 `2` 解释为“主动拒绝执行命令”，导致普通 Shell 命令持续被拦截。
> 3. **`setup_project.py --remove-global` 不会卸载手工注册的 Hook**。日后迁移、重命名或删除 `fl-ai-universal` 目录前，**务必先按下方对应客户端的“手动卸载”步骤解除 Hook 注册**。

### 3. 各客户端配置与成对卸载片段

将下方 `<REPO>` 替换为本机 `fl-ai-universal` 绝对路径（Windows 路径在 JSON 中请使用正斜杠 `/` 或双反斜杠 `\\`；macOS / Linux 无 `python` 改用 `python3`）。全部强制显式传 `--protocol`，不提供 `auto` 推断。

#### Claude Code（`~/.claude/settings.json` 或 `<项目>/.claude/settings.json`）

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|PowerShell",
        "hooks": [
          {
            "type": "command",
            "command": "python -B -X utf8 \"<REPO>/scripts/guard_diff_hook.py\" --protocol claude"
          }
        ]
      }
    ]
  }
}
```
- **手动卸载**：打开上述 `settings.json`，删除 `hooks.PreToolUse` 中包含 `guard_diff_hook.py` 的对应条目并保存。

#### OpenAI Codex CLI（`~/.codex/hooks.json` 或 `<项目>/.codex/hooks.json`）

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "python -B -X utf8 \"<REPO>/scripts/guard_diff_hook.py\" --protocol codex"
          }
        ]
      }
    ]
  }
}
```
- **激活与范围说明**：写入后在 Codex CLI 内运行 `/hooks` 审阅并信任该 Hook 才会生效；Codex 对部分非简单 Shell 调用仅部分覆盖。
- **手动卸载**：删除上述 `hooks.json` 中包含 `guard_diff_hook.py` 的对应条目（若文件只剩空结构可直接删除）。

#### Antigravity（全局 `~/.gemini/config/hooks.json` 或项目 `<项目>/.agents/hooks.json`）

```json
{
  "guard-raw-diff": {
    "PreToolUse": [
      {
        "matcher": "run_command",
        "hooks": [
          {
            "type": "command",
            "command": "python -B -X utf8 \"<REPO>/scripts/guard_diff_hook.py\" --protocol antigravity"
          }
        ]
      }
    ]
  }
}
```
- **手动卸载**：打开上述 `hooks.json`，删除 `"guard-raw-diff"` 整个命名键并保存（或临时设 `"enabled": false` 停用）。

#### Gemini CLI（`~/.gemini/settings.json` 或 `<项目>/.gemini/settings.json`）

```json
{
  "hooks": {
    "BeforeTool": [
      {
        "matcher": "run_shell_command",
        "hooks": [
          {
            "type": "command",
            "command": "python -B -X utf8 \"<REPO>/scripts/guard_diff_hook.py\" --protocol gemini"
          }
        ]
      }
    ]
  }
}
```
- **手动卸载**：打开上述 `settings.json`，删除 `hooks.BeforeTool` 中包含 `guard_diff_hook.py` 的对应条目并保存。

#### 通用 CLI / DeepSeek harness（需由 harness 主动调用）

```bash
python -B -X utf8 "<REPO>/scripts/guard_diff_hook.py" --check "<待执行的命令>"
# 退出码 0 = 放行；退出码 2 = 拦截（原因输出到 stderr）
```
- **手动卸载**：从对应 harness 或封装脚本中移除对 `guard_diff_hook.py` 的调用即可。

### 4. 协议与端到端验证范围

| 客户端 | 协议单测覆盖 | 真机宿主端到端状态 |
| :--- | :--- | :--- |
| Antigravity | 已覆盖（`test_guard_diff_hook.py`） | 未修改本机宿主配置；待按需挂载后实测（CLI 与 IDE 建议分别核验） |
| Claude Code（`Bash\|PowerShell`） | 已覆盖（`test_guard_diff_hook.py`） | 已在 Windows 本机实测 Bash / PowerShell 允许 / 拒绝（即时生效，移除配置后恢复放行） |
| OpenAI Codex CLI（严锁 3 字段） | 已覆盖（`test_guard_diff_hook.py`） | 未修改本机宿主配置；待按需挂载后实测（须 `/hooks` 信任） |
| Gemini CLI（`BeforeTool`） | 已覆盖（`test_guard_diff_hook.py`） | 未修改本机宿主配置；待按需挂载后实测 |
| 通用 CLI / `--check` | 已覆盖（`test_guard_diff_hook.py`） | 已在本机实测允许 / 拒绝（`exit 0` / `exit 2`） |

---

## 五、运行全量单元测试

```bash
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```
