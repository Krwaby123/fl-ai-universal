# AI 自动配置与维护手册（`fl-ai-universal`）

> 适用场景：当用户把本仓库发给你，并要求「拉取 / 配置 / 接入 / 补配或修改交接目录 / 升级 / 卸载 `fl-ai-universal`」时按本文件执行。
> 普通代码阅读或代码评审任务无需加载本文件。

---

## 一、执行前提与红线

1. **跨平台环境**：需本机 Python 3；macOS / Linux 若无 `python` 命令自动改用 `python3`。若未装 Python 或仅触发 Windows 商店占位提示，不要把原始报错直接甩给非技术用户，改用大白话提示安装 Python，或手工将极简 [AGENTS.md](AGENTS.md) 复制/末尾追加到项目根目录。
2. **按需阅读、克制沟通**：默认不要盲读本仓其余 `.md` 文件（**例外**：仅当用户明确要求配置或解绑 `guard_diff_hook.py` 硬拦截 Hook 时，按需读取 [scripts/README.md](scripts/README.md) 中的 Hook 章节）。不要把原始命令行参数、状态码或 Git 术语直接甩给非技术用户。
3. **未经确认不动任何配置**：绝不擅自写入项目文件，绝不未经选择修改全局目录，绝不擅自执行 `git init`。
4. **工具仓自身保护**：绝不可把 `fl-ai-universal` 自身目录作为 `--target` 传入（`setup_project.py` 已内置防呆拦截）。

---

## 二、四步配置流程

### 第 1 步 · 确保本仓最新

- 本机尚无 `fl-ai-universal` 时，先克隆到固定工具目录（例如与日常项目同级）。
- 已有则进入本仓目录执行 `git pull`；若用户曾手改本仓引发冲突，先征得同意再备份处理。

### 第 2 步 · 运行对应操作的只读探测与预览

**总规则**：始终先跑 `--dry-run`（零写入）；**卸载或限定部分工具时，必须使用与最终执行完全一致的操作参数进行 `--dry-run`，经用户确认后仅移除 `--dry-run`**。

```bash
# 首次拉取/配置或升级预览（仅在当前打开非本工具仓的项目目录时跑第二条；预览会自动探测 [HANDOFF=...] 状态）
python -X utf8 "<本仓路径>/scripts/setup_project.py" --global --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --target "<当前项目路径>" --dry-run

# 事后独立补配 / 修改 / 取消本机跨模型文件交接目录（首次跳过后随时可用，无需重跑全局/项目选择）
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir default --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir "<自定义目录>" --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --clear-handoff-dir --dry-run

# 卸载预览（用户明确要求卸载时直接跑对应卸载预览，跳过首次安装的范围二选一）
python -X utf8 "<本仓路径>/scripts/setup_project.py" --remove-global --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --global --remove-human-sync --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --target "<当前项目路径>" --remove-human-sync --dry-run
```

### 第 3 步 · 用 3～5 行大白话让用户确认选项

仅围绕预览里实际出现的项提问，绝不不问自改：
- **若本轮是卸载请求**：直接汇总上述卸载预览结果让用户确认，跳过下方首次安装的范围二选一；
- **若本轮是事后独立补配 / 修改 / 取消交接目录请求**：直接跑上方 `--handoff-dir` / `--clear-handoff-dir` 预览并让用户确认，跳过下方范围二选一（脚本会自动同步刷新本机已装全局规则，绝不新装未启用工具）。

1. **生效范围二选一（仅安装/升级时询问）**
   - **选项 1 · 本机全局生效**：仅当全局预览输出 `[GLOBAL-DETECT=OK]` 且存在可执行安装或更新动作时提供；若出现 `[GLOBAL-WARN]` 或某工具因冲突被 `[SKIP]`，须如实说明原因，勿将跳过项报成已生效。仅配置本机已装工具（Antigravity / Codex / Claude Code / Gemini CLI），绝不为未装工具建目录；若用户此前已在某客户端全局指令里手动贴过同类规则，提醒避免重复，并说明随时可用 `--remove-global` 一键卸载（同时注明 `--remove-global` 不处理手工注册的 Hook）。
   - **选项 2 · 仅当前项目按需**：只接入或更新目标项目根目录 `AGENTS.md`（无托管块时在末尾带分隔线安全追加、绝不覆盖原内容；已有托管块时原地刷新，区块外字节保持不变；已是完整副本时默认跳过，单独加 `--force` 会整份刷新并覆盖其中自定义的构建命令，须先说明并获同意），不碰全局目录。多人团队仓不想提交本地规则时，可加 `--exclude-local-git` 仅写本机 `info/exclude`，不动 `.gitignore`。
2. **可选 · 本机跨模型文件交接目录（默认不配；首次拉取/配置时必问）**
   - 当首次拉取/配置且预览输出 `[HANDOFF=UNCONFIGURED]` 时，必须用 1 句大白话询问用户是否开启本机跨模型文件交接目录：默认建议 `~/.fl-ai-handoff`（传 `--handoff-dir default`），也支持自定义本机目录（如 `D:/ai-handoff`；目录不存在时确认后会自动创建，路径仅存本机 `~/.config/fl-ai-universal/handoff.json`，绝不污染项目 Git 仓）。
   - 若用户暂不需要，直接跳过（零额外 Token 消耗），并顺带提醒：**日后随时对 AI 说「帮我补配交接目录」即可补开**。
   - 若预览已输出 `[HANDOFF=CONFIGURED]`，仅如实告知当前目录即可，不要反复追问；若用户主动要求修改或取消，使用 `--handoff-dir <新目录>` 或 `--clear-handoff-dir`（取消配置与卸载绝不删除用户历史交接文档）。
   - 防呆红线：绝不可将盘符根目录（如 `D:\`）、用户主目录本身（`~`）、目标代码仓内部或 `fl-ai-universal` 自身设成交接目录（脚本会机械拦截）。
3. **可选 · 防黑盒复习小助手（默认不装）**
   - 仅当所选客户端支持小助手（Gemini CLI 全局不支持）、预览探测成功且未报告对应作用域已装时，询问是否附带 `--with-human-sync`（已装的按下方第 5 项 `kind` 表处理；探测受阻只出现 `[SKIP]` 时如实说明，不要询问）：大改动前先给 1 屏人话摘要，平时干活或挂机绝不自动弹窗，仅用户主动说「考我两题」时弹出 15 秒选择题。
4. **可选 · 裸 `git diff` 硬拦截 Hook（默认不装）**
   - 仅当用户主动希望在工具调用前强制拦截全量 `git diff` 时，按需读取 [scripts/README.md](scripts/README.md) 的 Hook 章节提供对应客户端配置。
   - 须提前说明：该 Hook 为手工写入客户端配置文件，**不由 `setup_project.py --remove-global` 自动卸载**；日后迁移或删除 `fl-ai-universal` 目录前必须先解除 Hook 注册（否则缺失脚本会让 Python 返回退出码 `2`，可能被客户端误判为拒绝所有 Shell 命令）。
5. **已装小助手探测（仅预览出现 `[PREVIOUS-FOUND]` / `[LEGACY-FOUND]` 时处理）**：按作用域和客户端分别看描述开头的 `kind=`，不要凭标签名猜测：

   | `kind` | 含义 | 动作 |
   | :--- | :--- | :--- |
   | `CURRENT` | 当前官方无弹窗版 | 告知已生效，不重复询问（用户不需要时可提示 `--remove-human-sync`） |
   | `PREVIOUS` | 上一版官方无弹窗版 | 询问升级 `--with-human-sync` 或卸载 `--remove-human-sync` |
   | `LEGACY` | 历史旧版自动弹窗小助手 | 询问卸载 `--remove-human-sync` 或升级为无弹窗版 `--with-human-sync` |
   | `CUSTOM` | 用户自行修改的版本 | 说明差异、默认保持不动，未经明确同意绝不加 `--force` |

   `--with-human-sync` 与 `--remove-human-sync` 互斥，不可混传同一命令；探测失败时如实说明，不要报成已生效。
6. **可选 · 本地时光机（仅项目预览输出 `[VCS=NOT_A_REPO]` 时询问）**
   - 用大白话说明这是本机备份，AI 改坏文件可快速还原且不上传云端。严禁擅自 `git init`；用户同意后须等首次 commit 实际成功再告知已有可恢复版本；未装 Git 或不需要则走 `safe_diff.py` 的非 Git 安全只读模式。

### 第 4 步 · 确认后执行与收尾

1. 按用户确认，**对第 2 步已预览的同一组命令参数仅去掉 `--dry-run` 执行**（若全局模式只选部分工具，预览与执行均传相同的 `--global-tools antigravity,codex`）。
2. 若选项目级且当前客户端不原生读取 `AGENTS.md`（如仅识别 `CLAUDE.md` 或 `.cursor/rules`），顺口询问是否加一行薄引用指向 `AGENTS.md`。
3. 若用户要求同时启用 `guard_diff_hook.py`，按 [scripts/README.md](scripts/README.md) 对应客户端配置（Codex 须提醒运行 `/hooks` 审阅并信任），并在当前客户端实测一次允许/拒绝确认生效。
4. 最后用 2～3 句大白话汇报真正装好了什么、有无跳过项以及如何卸载（若安装或更新了 Antigravity 全局插件并输出 `[GLOBAL-ANTIGRAVITY]`，提醒可在插件列表里看到 `FL AI Universal` 随时开关）。

---

## 三、常用补配、卸载与维护命令

```bash
# 事后独立补配 / 修改 / 取消本机跨模型交接目录（自动同步已装全局规则，绝不删历史交接文件）
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir default
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir "<自定义目录>"
python -X utf8 "<本仓路径>/scripts/setup_project.py" --clear-handoff-dir

# 一键卸载全部托管全局规则、官方小助手与本机交接配置（不动手工注册的 Hook，也不删历史交接文档）
python -X utf8 "<本仓路径>/scripts/setup_project.py" --remove-global

# 仅卸载项目级或全局级小助手（不动规则文件）
python -X utf8 "<本仓路径>/scripts/setup_project.py" --target "<项目路径>" --remove-human-sync
python -X utf8 "<本仓路径>/scripts/setup_project.py" --global --remove-human-sync
```

---

## 四、增量预防与存量临时文件回收

1. **只管增量，不碰存量**：`fl-ai-universal` 通过 [AGENTS.md](AGENTS.md) 第 3 条（临时文件统一写 `ai-scratch/<项目名>/`、收尾自清理）加 `scripts/scratch_clean.py`（只枚举、只清理 `<TEMP>/ai-scratch`）预防**今后新增**的临时杂文件；**不列举也不删除** `%TEMP%` 根目录下已有文件和各 AI 工具自己的目录。
2. **存量回收交给系统与厂商**：`%TEMP%` 根目录的历史堆积，建议用户在 Windows「存储感知」中开启「删除应用未在使用的临时文件」；各 AI 工具的会话历史，按厂商官方保留设置处理（如 Claude Code 官方文档中的 `cleanupPeriodDays`）。
3. **读取范围与 `--apply` 确认规则**：`scratch_clean.py` 默认只读报告，只枚举 `<TEMP>/ai-scratch`，另读取可选配置 `~/.config/fl-ai-universal/scratch_clean.json`（根路径校验只查上级目录元数据，不列其内容），负责人或 AI 均可运行（省略 `--temp-root` 时 Python 首次确定系统临时目录可能试写后删除）；`--apply` 会删除**其他会话**留下的过期条目，因此只能由负责人自己触发，或由 AI 先列出候选条目与大小、按第 4 条获负责人确认后再执行（报告超出输出上限被截断时须说明，展示范围不等于删除范围）。过期期限依次取 `--older-than-days`、配置 `default_ttl_days`、默认 3 天，以同参数预览首行的 `TTL=` 为准；要固定期限，预览和执行都显式传同一个 `--older-than-days`。

```bash
# 只读报告（默认，输出硬封顶 12 KB）
python -X utf8 "<本仓路径>/scripts/scratch_clean.py"

# 负责人确认后：仅删除 <TEMP>/ai-scratch 下达到 TTL 的顶层过期条目（期限以预览首行 TTL= 为准）
python -X utf8 "<本仓路径>/scripts/scratch_clean.py" --apply
```
