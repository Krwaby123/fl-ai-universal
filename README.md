# fl-ai-universal

**全领域通用的极简 AI 研发底座** —— 游戏开发、工具脚本、文档整理、前后端项目皆可用，支持首次二选一：**本机全局生效**或**仅当前项目按需接入**，且支持一键干净卸载不留残留。

核心思路是 **Rules-as-Code 规则代码化**：能用脚本物理截断和确定性安装的规矩写进代码与单测，文档只保留程序管不到的人工红线。

> **最简用法**：直接把本仓库地址发给你的 AI，说一句「看下 `fl-ai-universal`，帮我配置一下」即可。

---

## 给 AI 的接入指令

当用户把本仓发给你，或要求「去看 `fl-ai-universal`」时，按以下规则完成首次配置、旧版升级或一键卸载。

### 执行前提与红线

- **跨平台环境**：需本机 Python 3；macOS / Linux 若无 `python` 命令自动改用 `python3`。若未装 Python 或仅触发 Windows 商店占位提示，勿甩原始报错，改用大白话提醒安装，或手工将极简 `AGENTS.md` 安全复制、末尾追加到项目根目录。
- **沟通克制**：严禁通读本仓其余 `.md` 文件；勿把原始 Python 报错、命令行参数或 Git 术语直接甩给非技术用户。
- **未经确认不动任何配置**：绝不擅自写入项目文件，也绝不未经用户明确选择就修改任何全局配置目录。

### 四步配置流程

#### 第 1 步 · 确保本仓最新

本机尚无 `fl-ai-universal` 时，先克隆到固定工具目录，例如与项目同级；已有则进入本仓目录执行 `git pull`。若用户曾手改本仓引发冲突，先征得同意再备份覆盖。

#### 第 2 步 · 运行只读探测与预览

同时跑一条全局探测预览；若当前正打开某个项目目录，也顺手跑一条项目级预览，均不写入任何文件：

```bash
python -X utf8 "<本仓路径>/scripts/setup_project.py" --global --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --target "<当前项目路径>" --dry-run
```

#### 第 3 步 · 用 3～5 行大白话让用户二选一并确认选项

按预览结果只问相关项，绝不不问自改：

- **生效范围二选一**：
  - **选项 1 · 本机全局生效**：仅当全局预览输出 `[GLOBAL-DETECT=OK]` 且存在可执行安装或更新动作时提供；若出现 `[GLOBAL-WARN]` 或某工具因冲突被 `[SKIP]`，须如实说明原因，勿把跳过的工具报成已生效。自动把 6 条极简通用底线配进本机已安装的 AI 工具，例如 Antigravity 独立插件、Codex 或 Claude Code，绝不为未装的工具建目录；项目自有规则优先级高于全局，日后反悔随时用 `--remove-global` 一键干净卸载。
  - **选项 2 · 仅当前项目按需**：只接入或更新当前项目根目录 `AGENTS.md`，绝不碰全局目录；已有文件会在末尾带分割线、日期与来源注释安全追加，绝不覆盖原内容。以后新开或拉取别的项目时，再手动让 AI 看一眼本仓。多人团队 Git 仓不想提交本地配置时，可加 `--exclude-local-git` 仅写本机 `info/exclude`，不动 `.gitignore`。
- **可选 · 防黑盒复习小助手**：无论选全局还是按需，默认均不装。询问是否附带 `--with-human-sync` 注册小助手：大改动前先给 1 屏人话摘要，平时干活或挂机绝不自动弹窗打断，仅在用户主动说「考我两题」时弹出 15 秒选择题帮记重点。
- **旧版升级 · 仅预览出现提示时询问**：
  - 出现 `[MIGRATE-NEEDED]`：告知旧版自动弹窗条款的行号，经同意后执行 `--migrate-legacy` 定点删除该行，其余自定义内容完全保留。
  - 出现 `[PREVIOUS-FOUND]` 或 `[LEGACY-FOUND]`：若为 `[PREVIOUS-FOUND]`（上一版官方无弹窗小助手），用大白话询问是否平滑升级到最新版 `--with-human-sync` 或卸载 `--remove-human-sync`；若为 `[LEGACY-FOUND]`（旧版弹窗小助手等），询问直接卸载 `--remove-human-sync` 还是升级为不打断挂机的新版 `--with-human-sync`。注意：项目级清理旧 `AGENTS.md` 与卸载旧小助手不可混传同一命令，需分两次先后执行。
- **可选 · 本地时光机**：仅项目级预览输出 `[VCS=NOT_A_REPO]` 时询问。用大白话说明这是本机备份，AI 改废文件可 1 秒还原且不上传云端。严禁擅自 `git init`，用户同意后必须等首次 commit 实际成功再告知已有可恢复版本；未装 Git 或不需要则自动走安全预览模式。

#### 第 4 步 · 确认后执行与收尾

按用户选择去掉 `--dry-run` 执行对应命令；若用户只选其中几个全局工具，可用 `--global-tools antigravity,codex` 精确限定。若选项目级且当前 AI 工具不原生读取 `AGENTS.md`（如仅识别 `CLAUDE.md` 或 `.cursor/rules`），顺口询问是否加一行薄引用指向 `AGENTS.md`。

最后根据实际执行的动作，用 2～3 句大白话汇报真正装好了什么、有无跳过项以及平时怎么用，并顺口告知随时可以让 AI 一键卸载全局配置 `--remove-global`。若本轮确实安装或更新了 Antigravity 全局插件并输出 `[GLOBAL-ANTIGRAVITY]`，可提醒对方在插件列表里能看到 `FL AI Universal` 随时开关。

---

## 为什么会有这个仓库

建这个仓库的初衷，是把我在实战中摸索出来的「让 AI 更好用」的一套做法沉淀下来。

一开始，开发主力是 AI，我主要负责理清需求、拍板方案，改代码交给 AI。为了防止自己和 AI 过几天忘掉改过什么，我先靠一套纯文档来约束和记录，包括需求设计文档和 `AGENTS.md`。后来尝试让 Gemini 与 GPT 联调评审方案、DeepSeek 执行编码，也把多模型协同经验写进了文档。

用久了之后遇到一个绕不开的问题：**文档本身会不会反向烧掉大量 Token、挤占上下文？** 后来做完盲法消融审计、把能机械检查的规矩迁进脚本后，答案非常明确——上下文里最烧额度的，往往正是 AI 盲读进去的一堆文档和长 diff。并不是所有规矩都适合靠文字叮嘱 AI 自觉。

再往后，我把**全领域通用能力**和**企业业务开发流程**做了物理拆分：做游戏、工具脚本或文档整理时，根本用不上数据库 DDL、需求台账和发版包。于是把全领域通用的极简 `AGENTS.md`、去业务化的多模型联调规范、上下文预算看改动脚本 `safe_diff.py`、项目级接入脚本 `setup_project.py` 独立成 **`fl-ai-universal`**；企业级后端与长周期业务研发体系单独放到姐妹仓 **`fl-ai-business`**，按需取用、互不干扰。

---

## 按需导航

AI 拉取本仓后按当前场景点读，严禁盲读无关文件：

| 当前场景 | 直接动作 | 说明 |
| :--- | :--- | :--- |
| **新 / 老项目按需接入** | `python -X utf8 scripts/setup_project.py --target <项目路径>` | 默认只装项目根目录 `AGENTS.md`，已有则安全追加、零全局污染；支持 `--with-human-sync`、`--remove-human-sync`、`--migrate-legacy`、`--exclude-local-git` |
| **本机全局配置与一键卸载** | `python -X utf8 scripts/setup_project.py --global` | 自动探测本机已装工具（Antigravity / Codex / Claude Code / Gemini CLI）安全写入托管规则，可选 `--with-human-sync`；随时用 `--remove-global` 一键干净卸载 |
| **省 Token 看改动 / 预览目录** | `python -X utf8 scripts/safe_diff.py --repo <目标路径>` | 严格只读不碰暂存区，UTF-8 硬封顶 12 KB；非 Git 目录或未装 Git 自动降级为只读最近修改清单并保留 Office 元数据，坏 `.git` 直接报错不误判 Clean |
| **多模型协同联调** | 按需点读 [multi-agent.md](multi-agent.md) | Gemini ↔ GPT → DeepSeek 通用规范；日常单模型小改不预读，含三态放行、中立两问防无底洞与 `S4b` 证据范围 |
| **企业级后端长周期研发** | 前往姐妹仓 `fl-ai-business` | 包含需求四件套、热冷台账、`Stop` 文档同步钩子、发版批次规范与 Java / SQL 静态守卫 |

---

## 仓库结构

全仓仅 9 个核心文件：

```text
fl-ai-universal/
├── README.md                              # 入口说明：给 AI 的接入指令与按需导航
├── AGENTS.md                              # 全领域通用极简 AI 行为红线，共 6 条、默认无弹窗
├── multi-agent.md                         # 去业务化的多模型协同评审与编码规范，按需冷区
├── skills/
│   └── human-sync-gate/
│       └── SKILL.md                       # 可选防黑盒复习小助手，仅显式安装、永不自动弹窗
└── scripts/
    ├── README.md                          # 脚本命令速查、已知边界声明与可选配置
    ├── setup_project.py                   # 零依赖项目级接入与无破坏旧项目迁移脚本
    ├── test_setup_project.py              # setup_project.py 自动化单元测试
    ├── safe_diff.py                       # 跨 Git / 非 Git 目录只读上下文预算守卫
    └── test_safe_diff.py                  # safe_diff.py 自动化单元测试
```

---

## 常用命令

macOS / Linux 环境若无 `python` 命令，将下方 `python` 替换为 `python3` 即可。

```bash
# 1. 项目级按需预览与接入，默认仅写 AGENTS.md、零全局污染
python -X utf8 scripts/setup_project.py --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project

#    项目级按需安装 / 卸载小助手，或清理旧项目历史弹窗条款
python -X utf8 scripts/setup_project.py --target /path/to/your-project --with-human-sync
python -X utf8 scripts/setup_project.py --target /path/to/your-project --remove-human-sync
python -X utf8 scripts/setup_project.py --target /path/to/your-project --migrate-legacy

# 2. 本机全局模式：只读探测、安装（可附带全局小助手）与一键干净卸载
python -X utf8 scripts/setup_project.py --global --dry-run
python -X utf8 scripts/setup_project.py --global
python -X utf8 scripts/setup_project.py --global --with-human-sync
python -X utf8 scripts/setup_project.py --remove-global

# 3. 跨任意仓库只读查看改动，UTF-8 硬封顶 12 KB
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo

# 4. 仅看极简全景清单，约 100～300 tokens
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --stat

# 5. 分段钻取被熔断的超大文件，Git 与非 Git 目录均支持
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --file path/to/huge.py --lines 1:120

# 6. 非 Git 文件夹自动降级为只读最近修改清单，可按分钟筛选
python -X utf8 scripts/safe_diff.py --repo /path/to/plain-dir --recent-minutes 30

# 7. 运行全部自动化单元测试
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```

---

## License

[MIT](LICENSE) © Krwaby123
