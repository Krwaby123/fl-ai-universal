# `fl-ai-universal` 脚本速查（`setup_project.py` & `safe_diff.py`）

> 核心原则：**凡是能用脚本确定性安装或物理截断的事项，就不要靠大段文档叮嘱 AI 自觉。**

---

## 一、`setup_project.py` — 项目级按需接入与可选本机全局配置

| 场景 | 自动动作 |
|---|---|
| 目标项目无 `AGENTS.md` | 复制极简 6 条 `AGENTS.md` 并自动填入本机 `fl-ai-universal` 路径（含空格自动加双引号，`--portable` 可保留占位符） |
| 目标项目**已有 `AGENTS.md`** | **绝不覆盖原内容**：无托管标记则在末尾用分割线 `---` + 日期 + `fl-ai-universal` 起止注释块追加；已有追加块则原地刷新，**区块外全部字节（含混合 LF/CRLF）逐字节不变** |
| 旧版全量 `AGENTS.md` 迁移 | 检测到旧版强制弹窗关键词时打印 `[MIGRATE-NEEDED]` 并列出具体行号；用户确认后附加 `--migrate-legacy` **仅精确移除完整旧弹窗行**，用户自定义的构建命令及其他行逐字节不变 |
| 可选 Skill（默认**不装**） | 仅显式 `--with-human-sync` 才安装非阻断版 `human-sync-gate/SKILL.md`（项目级或 `--global` 均适用）；支持 LF/CRLF 双哈希识别历史官方 Skill——默认运行按版本提示 `[PREVIOUS-FOUND]`（上一版官方无弹窗版）或 `[LEGACY-FOUND]`（旧弹窗版），`--with-human-sync` 自动平滑升级，`--remove-human-sync` 仅安全卸载 Skill、绝不触碰规则文件（与 `--with-human-sync`、`--migrate-legacy` 互斥；自定义修改的 Skill 无 `--force` 时受保护；`--force` 严格限定在当前显式选定的操作上） |
| **可选全局模式（`--global` / `--remove-global`）** | 仅在用户显式传 `--global` 时生效（与 `--target` / `--exclude-local-git` / `--migrate-legacy` 互斥）。写入前统一预检全部选中工具的路径边界与 UTF-8 解码（任一非 UTF-8 文件即零落盘退出 `2`）；仅识别独立成行、带 `scope: global` 且成对无嵌套的托管块，损坏标记跳过保护；Antigravity 以独立插件 `~/.gemini/config/plugins/fl-ai-universal` 安装（严格校验托管归属，即使 `--remove-global --force` 也不删未托管自定义插件；`--skip-agents --with-human-sync` 自动补齐必需 `plugin.json`）；`--remove-global` 一次性清理全部历史全局块与官方 Skill，保留用户额外文件/子目录及前后原始换行字节 |
| 版本库探测与 `--exclude-local-git` | 复用 `safe_diff.probe_git_repo()`：普通仓与 linked worktree 均通过 `--git-path info/exclude` 写入本机排除（绝不动 `.gitignore`）；父仓子目录与坏 `.git`（`UNREADABLE`）自动跳过写排除文件；未建仓/无 Git 输出面向 AI 的白话提示且**绝不擅自 `git init`** |
| 边界与零副作用防护 | 项目级与全局级安装、升级、迁移、卸载及 `--dry-run` 均前置校验目标路径及全部父目录，拒绝经符号链接或 Windows junction 越界；首行设 `sys.dont_write_bytecode = True`，`--dry-run` 零落盘（含零 `__pycache__`） |

```bash
# 项目级按需接入（默认仅写 AGENTS.md，零全局污染）
python -X utf8 scripts/setup_project.py --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project
# 按需开启/卸载项目级小助手（卸载仅动 Skill）；旧版全量 AGENTS.md 定点迁移：
python -X utf8 scripts/setup_project.py --target /path/to/your-project --with-human-sync --exclude-local-git
python -X utf8 scripts/setup_project.py --target /path/to/your-project --remove-human-sync
python -X utf8 scripts/setup_project.py --target /path/to/your-project --migrate-legacy

# 可选本机全局配置与一键干净卸载（可附带 --global-tools antigravity,codex）
python -X utf8 scripts/setup_project.py --global --dry-run
python -X utf8 scripts/setup_project.py --global
python -X utf8 scripts/setup_project.py --global --with-human-sync
python -X utf8 scripts/setup_project.py --global --remove-human-sync
python -X utf8 scripts/setup_project.py --remove-global
```

---

## 二、`safe_diff.py` — 跨任意 Git / 非 Git 目录只读上下文预算守卫

> **零三方依赖（纯 Python 3 标准库）、支持 `--repo <目标目录>` 跨任意目录调用。**
> **已知边界声明**：普通本地 Git 仓下通过 `--no-optional-locks -c diff.autoRefreshIndex=false -c core.fsmonitor=false` 与 `--no-ext-diff --no-textconv` 保证严格只读、不刷新 `.git/index`；**该只读保证不覆盖 partial clone（按需远端取回对象）与自定义 `.gitattributes` `filter.*.clean` 外部工作区过滤器场景**（此类配置下 Git 查询可能触发额外外部操作）。

### 核心防误伤与物理熔断机制

| 机制 | 默认行为 | 解决什么问题 |
|---|---|---|
| **固定 ASCII 短首行 + 严格 UTF-8 字节封顶** | 首行恒为 `[safe_diff] Mode=GIT\|NON-GIT Scan=COMPLETE\|PARTIAL Diff=AVAILABLE\|UNAVAILABLE Budget=<bytes>`，二进制直写 UTF-8 LF，严格 `<= --max-bytes`（默认 12 KB） | 极小预算或超长中文目录名下状态头不被截断；彻底消除 Windows `\r\n` 换行导致的字节超限 |
| **优先级保核心 & 缩进保护** | 核心源码 → 配置/SQL → 测试 → 文档；`.py`/`.yml`/`Makefile` 等缩进敏感语言**永不用 `-w`**，花括号语言纯空白自动标 `[WHITESPACE-ONLY]` | 预算紧张时优先保核心代码，绝不掩盖 Python/YAML 缩进 Bug |
| **大改动保留 hunk 索引** | 单文件 diff 超 `150` 行或新建文件超 `150` 行 / `6 KB` 自动熔断，保留 `@@ ... @@` 与 `--file --lines` 钻取命令 | 防止万行大文件烧干上下文，同时保持行号导航清晰 |
| **统一 `os.scandir` 安全扫描预算** | 单次运行共享 `2,000` 目录项 / 深度 `8` 层 / 尽力 `5s` 预算；解析路径前即拒绝直接作为 `--repo` 传入的符号链接、Windows junction 与离线占位项，拒绝盘符根与 UNC 共享根；遍历中跳过链接与离线占位项；触限时保留已收集文件元数据并标 `Scan=PARTIAL` | 防止误扫整盘或穿透 junction 越界；触限不丢弃已扫描文件，未跟踪目录不可读/展开为空绝不伪装成 `Clean` |
| **非 Git / 未装 Git 自动只读降级** | 无 `.git` 或未装 `git` 命令时零 Traceback，自动切换 `Mode=NON-GIT`（退出码 `0`），严格仅元数据扫描（不打开/不读目标目录内任何文件正文，含 `.gitignore`），按 `mtime` 倒序列出文件并保留 `.docx`/`.xlsx`/`.pdf` 等 `[OFFICE/DOC]` 行，支持 `--recent-minutes N` | 非技术用户与普通文件夹开箱可用；根目录不可读、坏 `.git` 标记（含嵌套及坏仓子目录）一律明确报错退出码 `2` |
| **严格参数与错误透明** | `--base` 校验前置到 `--file` 分流前（支持 `A..B`/`A...B` 逐端校验；拒绝与 `--lines` 混用；显式 `--base` 空差异返 `[NO-CHANGES]` 不回退读盘）；必要 Git 查询非 0 显式报错不吞成 `Clean`；读文件 `PermissionError` 返可读错误退出 `2` | 杜绝静默吞错、坏仓误报干净或读错当前磁盘文件 |

### 常用命令

```bash
# 1. 查看任意 Git 仓全部未提交改动（或非 Git 文件夹最近修改元数据清单）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-dir

# 2. 仅输出极简全景清单（~100-300 tokens）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --stat

# 3. 精准分段钻取超大文件（Git、非 Git 与坏仓目录均支持）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-dir --file path/to/huge.py --lines 100:180

# 4. 对比已提交基线或区间
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --base HEAD~1
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --base main..HEAD

# 5. 非 Git 目录过滤最近 N 分钟修改的文件
python -X utf8 scripts/safe_diff.py --repo /path/to/plain-dir --recent-minutes 30

# 6. 运行全部自动化单元测试
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```

### 可选配置文件

无需任何配置即可使用。如需自定义阈值或额外忽略规则，可放置全局配置 `~/.ai-tools/safe_diff.json` 或目标仓库配置 `.agents/safe_diff.json`：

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
