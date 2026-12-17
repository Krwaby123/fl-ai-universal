# `fl-ai-universal` 脚本速查与 Hook 配置手册

> 本文件是全部脚本参数、已知边界以及可选 `guard_diff_hook.py` 接入/卸载片段的唯一维护点。macOS / Linux 无 `python` 命令时替换为 `python3`。

---

## 一、`setup_project.py` — 项目级接入与可选全局装卸

核心行为与边界：
- **项目级默认安全追加与原地刷新**：无 `AGENTS.md` 时复制并填入本机仓路径（`--portable` 保留占位符）；已有 `AGENTS.md` 时绝不覆盖——无托管块则在末尾追加托管注释块，已有托管块则原地刷新，区块外字节（含混合 LF/CRLF）保持不变；已是完整副本时默认跳过，单独 `--force` 才整份刷新（会覆盖其中自定义的构建命令，不是定点修改）。
- **防误用与零副作用**：禁止将 `fl-ai-universal` 自身目录作为 `--target`；`--dry-run` 严格零落盘（含零 `__pycache__`）；拒绝经符号链接/Windows junction 越界；绝不擅自 `git init`。
- **可选小助手（默认不装）**：显式传 `--with-human-sync` 安装或升级，`--remove-human-sync` 仅卸载小助手不动规则文件；自定义修改过的小助手默认受保护（需 `--force`）。`--with-human-sync` 与 `--remove-human-sync` 互斥。默认运行会以 `[PREVIOUS-FOUND]` / `[LEGACY-FOUND]` 报告已装小助手，描述开头带机器可读的 `kind=CURRENT|PREVIOUS|LEGACY|CUSTOM; `。
- **全局装卸与卸载范围**：`--global` 仅向本机已安装的客户端（Antigravity 独立插件 / Codex / Claude Code / Gemini CLI）写入托管规则，可用 `--global-tools antigravity,codex` 限定；`--remove-global` 一次性卸载全部托管全局规则、插件、官方小助手与本机交接路径配置（绝不删用户历史交接文档），但**不会动手工注册的 `guard_diff_hook.py` Hook**。
- **可选本机交接目录（默认不配，随时可补配）**：`--handoff-dir <目录或default>` 将交接根目录写入本机 `~/.config/fl-ai-universal/handoff.json`（`default` 等价于 `~/.fl-ai-handoff`）并安全自动建目录；项目级 `--target` 永不把个人路径写进项目 `AGENTS.md`；独立执行 `--handoff-dir` 或 `--clear-handoff-dir` 会自动同步刷新本机已装全局规则，绝不新装未启用工具，也绝不删历史交接文件。
- **版本库本机排除**：`--exclude-local-git` 仅写当前仓库的 `info/exclude`（含 linked worktree），绝不改 `.gitignore`；父仓子目录与坏 `.git` 自动跳过。

```bash
# 项目级：预览 / 接入 / 装卸小助手 / 写本机排除
python -X utf8 scripts/setup_project.py --target /path/to/project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/project
python -X utf8 scripts/setup_project.py --target /path/to/project --with-human-sync --exclude-local-git
python -X utf8 scripts/setup_project.py --target /path/to/project --remove-human-sync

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
- **只读与写时自动建目录**：`status` / `latest` / `read` 严格只读（目录不存在时不建目录，输出 `[HANDOFF=EMPTY]`）；`next` 在通过安全校验后自动创建缺失的交接根目录与任务子目录，并通过 `O_EXCL` 独占写入防止覆写前序文件，按全局递增序号（`01`、`02`、`03`…）顺延，所有读输出硬封顶 12 KB UTF-8；`next --write-stdin` 写入超过 `8 KB` 时在 `stderr` 输出非阻断 `[SIZE-WARN]` 提醒，`[RELAY-CMD]` 按阶段生成聚焦复审口令（不扫全仓）。
- **多仓库精准隔离**：任务目录写入 `.handoff-meta.json` 记录对应仓库，`latest --repo .` 优先命中当前仓库最新任务；若仅存在其他仓库任务则返回 `[REPO-MATCH=NONE]` 列清单，绝不串仓误读。
- **精确定位不扫同级**：`read` / `latest` / `next` 传完整目录名 `--task YYYY-MM-DD-<slug>` 时直接打开该目录，不列举交接根；只传短名时仅列目录名，并只读取名称匹配的候选任务。`status` 以及不带 `--task` 的 `latest` / `next` 需要找最新任务，仍会扫描交接根下的任务。

```bash
# 只读查看当前本机交接根目录与任务清单
python -X utf8 scripts/handoff.py status --repo .

# 只读定位当前仓库最新任务与最新交接稿（附 --read 同时输出正文，硬封顶 12 KB）
python -X utf8 scripts/handoff.py latest --repo . --read

# 只读查看指定历史文件
python -X utf8 scripts/handoff.py read --task 2026-12-14-my-task --file 01-plan-gemini.md

# 分配并独占写入下一个递增编号文件（首轮传 --task，续轮凭 --repo . 自动复用同仓任务）
python -X utf8 scripts/handoff.py next --repo . --task my-task --stage impl --model gemini --write-stdin
python -X utf8 scripts/handoff.py next --repo . --stage codereview --model claude --dry-run
```

---

## 四、`scratch_clean.py` — AI 临时目录过期清扫守卫

定位：配合 [AGENTS.md](../AGENTS.md) 第 3 条做**增量预防**，只枚举、只清理 `<TEMP>/ai-scratch`；`%TEMP%` 根目录与各 AI 工具目录的存量回收交给系统「存储感知」与厂商保留设置（见 [AI_SETUP.md](../AI_SETUP.md) 第四节）。

核心行为与已知边界：
- **默认严格只读 + 12 KB 硬封顶**：首行恒为 `[scratch_clean] Mode=DRY-RUN|APPLY Scratch=PRESENT|ABSENT Scan=COMPLETE|PARTIAL TTL=<N>d Budget=<bytes>`；默认不创建 `ai-scratch`、锁文件或配置目录（省略 `--temp-root` 时 Python 首次确定系统临时目录可能试写后删除）。报告只有一段：`<TEMP>/ai-scratch` 顶层条目（状态 `EXPIRED` / `ACTIVE` / `SKIP-REPARSE` / `SKIP-OFFLINE` / `SKIP-SCAN-CAP` / `SKIP-UNREADABLE`）。
- **读取范围**：只枚举 `<TEMP>/ai-scratch` 子树，不枚举其上级目录、`<TEMP>` 根或任何工具目录（根路径校验只查上级目录元数据）；另外只读取可选配置 `~/.config/fl-ai-universal/scratch_clean.json`，从不读取条目内容。
- **`--apply` 只删 `ai-scratch` 下过期顶层条目**：有效年龄取全部后代 `max(mtime, birthtime, ctime)`（不用 atime），默认 TTL `3` 天（`--older-than-days` 覆盖，须 `>= 1`）；删除前重新 `lstat` + 递归复核（TOCTOU），`O_EXCL` 单实例锁 `.scratch_clean.lock`（遇锁拒删、退出码 `1`，不自动抢锁）；自写自底向上删除（不用 `shutil.rmtree`），只读文件清只读位后重试一次，被占用/出错条目跳过不中断，末尾输出 `[APPLY-SUMMARY]`。绝不删除 `ai-scratch` 根本身或其外的任何路径。
- **运行与 `--apply` 确认规则**：默认只读报告可由负责人或 AI 运行；`--apply` 会删其他会话留下的过期条目，只能由负责人触发，或由 AI 先列出候选条目与大小、按第 4 条获负责人确认后执行；报告超出输出上限被截断时须说明，展示范围不等于删除范围。
- **根目录校验**：拒绝盘符/UNC 根、用户主目录本身、`fl-ai-universal` 仓内或其祖先、离根不足两级、末段不是 `ai-scratch`、`ai-scratch` 本身为符号链接/junction；Windows 下 `--temp-root` 本身不得是重解析点；POSIX 下容忍系统级符号链接祖先（如 macOS `/tmp -> /private/tmp`），但拒绝位于 `~` 内的符号链接。
- **扫描上限（fail-safe）**：单个顶层目录 `200,000` 项 / 深度 `32` / `15s`，触顶标 `SKIP-SCAN-CAP`、读不了标 `SKIP-UNREADABLE`，一律按 `ACTIVE` 处理不删，并提示手动检查。只有触顶会让首行标 `Scan=PARTIAL`；单项不可读或整个 `ai-scratch` 列举失败时首行仍可能是 `Scan=COMPLETE`，须同时看正文的 `SKIP-UNREADABLE` / `[AI-SCRATCH=UNREADABLE]`。
- **链接与云占位**：符号链接 / junction / 重解析点永不跟随；顶层链接标 `SKIP-REPARSE` 不删，嵌套链接只删链接本身不碰目标；离线云占位文件不水合、不删除。
- **隐私脱敏**：路径一律占位为 `<TEMP>/...`、`~/...`，不输出真实用户名或盘符前缀（锁冲突提示同样脱敏）；文件名仅凭 basename 判定敏感（`.env*`、`*.pem/.pfx/.p12/.key`、`id_rsa*`/`id_ed25519*`、含 `token/secret/credential/cookie/password/auth`），`ai-scratch` 顶层显示为 `<sensitive-name #N>`；从不读取文件内容、不写日志。
- **已知边界（Phase 2 再议）**：不做删除前原子改名 `.trash-*`，也不自动判定陈旧锁的 PID；遇残留锁请确认无其他运行后手动删除。

```bash
# 只读报告（默认）
python -X utf8 scripts/scratch_clean.py
python -X utf8 scripts/scratch_clean.py --older-than-days 7 --max-bytes 8192

# 负责人确认后执行过期清扫（仅 <TEMP>/ai-scratch 顶层过期条目）
python -X utf8 scripts/scratch_clean.py --apply

# 测试或排障时指定隔离目录
python -X utf8 scripts/scratch_clean.py --temp-root /path/to/fake-temp --home /path/to/fake-home
```

可选只读配置（免配即用，缺失不告警、不创建；放 `~/.config/fl-ai-universal/scratch_clean.json`）：

```json
{
  "default_ttl_days": 3
}
```

- `default_ttl_days`：整数且 `>= 1`，命令行 `--older-than-days` 优先。
- 旧版配置键 `extra_report_dirs` 已移除：仍写着时按未知键输出 `[CONFIG-WARN]` 后忽略（不校验其值、不读取其目录），手动删掉即可。
- JSON 格式错误或已知键类型非法：输出 `[CONFIG-ERROR]`，退出码 `2`，不执行任何删除；未知键仅输出一行 `[CONFIG-WARN]` 并忽略，绝不因此获得删除权。

---

## 五、`guard_diff_hook.py` — 可选跨客户端裸 `git diff` 拦截 Hook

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

## 六、运行全量单元测试

```bash
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```
