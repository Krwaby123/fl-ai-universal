# fl-ai-universal

> **全领域通用的极简 AI 研发底座** —— 无论做游戏开发、工具脚本、文档整理、前端还是后端，拉取本仓放到本机固定目录即可全盘按需接入。
> 核心理念：**Rules-as-Code（规则代码化）+ 项目级按需接入（不污染全局配置）** —— 能用脚本硬截断和确定性安装的规矩写进代码与单测，文档只留极简入口与程序管不到的人工红线。

---

## 给 AI 的第一条直达指令（当用户在其他项目只说“去看 `fl-ai-universal`”时）

> **运行前提**：需本机 Python 3；**严禁通读本仓其余 `.md` 文件，也严禁把原始 Python 报错或 Git 术语直接甩给非技术用户**。当用户在另一个目标项目（新建或已有代码/文档文件夹）里让你“看 `fl-ai-universal`”时，按以下 2 步完成**项目级按需接入**（绝不修改全局 `~/.agents` / `~/.codex`）：
> 1. 先跑只读预览：`python -X utf8 "<本仓路径>/scripts/setup_project.py" --target "<当前项目路径>" --dry-run`
> 2. 用 3～4 行**纯大白话**向用户汇报预览并确认选项（若预览出现 `[MIGRATE-NEEDED]` 或 `[LEGACY-FOUND]`，先展示旧规则位置与迁移范围等用户拍板）：
>    - **必选核心底座**：默认只接入极简 `AGENTS.md`（原本已有则末尾带分割线 + 日期 + `fl-ai-universal` 注释安全追加，绝不覆盖原内容；多人团队 Git 仓不想提交本地配置可加 `--exclude-local-git` 仅写本机 `info/exclude`，不动团队 `.gitignore`）；
>    - **可选开关 A（仅当输出 `[VCS=NOT_A_REPO]` 时询问）**：用白话问用户要不要开启“本地时光机备份”（开启后 AI 改废文件可 1 秒还原、也能精确看到改了哪几行，仅存本机不传网上；**绝不擅自 `git init`，且若用户同意开启，必须等首次 commit 成功后再告知“已有可恢复版本”**；未装 Git 或不需要则自动按安全预览清单运行）；
>    - **可选开关 B（默认完全不装）**：用白话介绍并询问要不要顺手装「防黑盒复习小助手（`--with-human-sync`）」——讨论大改动时先给 1 屏人话摘要，**平时干活或挂机绝不自动弹窗打断**，仅在你主动叫它“考我两题”时才弹 15 秒选择题帮你记重点。
> 3. 获用户确认后，按其选择去掉 `--dry-run` 执行一次即可。

---

## 为什么会有这个仓库

建这个仓库的初衷，是把我自己在实战中摸索出来的“让 AI 更好用”的一套路沉淀下来。

一开始，因为具体开发主力是 AI，我主要负责理解需求并和 AI 讨论、实际改代码还是交给 AI；为了防止我自己和 AI 日后忘记改过什么，我先用了一套纯文档来记录（需求与设计、`AGENTS.md` 等）。后来尝试让 Gemini 与 GPT 联调审核方案、DeepSeek 执行编码后，也顺手把这些多模型协同经验写进了文档。

但在持续使用中，我逐渐发现一个绕不开的问题：**这些文档本身会不会造成额外的 Token 消耗、挤占宝贵的上下文？** 后来结合盲法消融审计把 `AGENTS.md` 里可检查的规矩迁进脚本后，事实证明确实会——很多时候上下文占比最高、最烧额度的，恰恰就是 AI 读进去的各种文件和文档。并不是所有规矩都适合写成文字靠 AI 自觉。

更进一步，我意识到**“全领域通用能力”和“企业业务开发流程”必须物理拆开**：做游戏开发、工具脚本或非技术文档整理时，根本用不上数据库 DDL、需求台账和发版包。因此把全领域真正通用的部分（极简 `AGENTS.md`、去业务化的多模型联调规范、跨仓预算看改动脚本 `safe_diff.py`、项目级一键接入脚本 `setup_project.py`）独立成 **`fl-ai-universal`**；把企业级后端/多需求业务研发体系独立成姐妹仓 **`fl-ai-business`**，按需取用、互不污染上下文。

---

## AI 拉取本仓后的 20 秒按需导航（严禁盲读无关文件）

| 你的当前需求（任意新/老项目、游戏、脚本、文档通用） | 直接动作 | 说明 |
| :--- | :--- | :--- |
| **在任意新/老项目一键按需接入（推荐）** | `python -X utf8 scripts/setup_project.py --target <目标项目路径>` | 默认只装 `AGENTS.md`（已有则末尾带日期与来源注释安全追加，绝不覆盖）、零全局污染；可选 `--with-human-sync` / `--remove-human-sync` / `--migrate-legacy` / `--exclude-local-git` |
| **省 Token 看改动 / 非 Git 目录安全预览** | `python -X utf8 scripts/safe_diff.py --repo <目标路径>` | 严格只读不碰暂存区、UTF-8 字节硬封顶 12 KB；**非 Git 目录或未装 Git 自动降级为只读最近修改清单（保留 Office 文档元数据）**，坏 `.git` 只报错不误判 Clean |
| **开启多模型协同联调（Gemini ↔ GPT → DeepSeek）** | 按需点读 [multi-agent.md](multi-agent.md) | 日常单模型小改不预读；含三态放行、中立两问防无底洞、`S4b` 证据范围与直通低耗同步规则 |
| **需要做企业级后端/数据库/多需求长周期业务研发** | 前往姐妹仓 `fl-ai-business` | 包含需求四件套、热冷台账、`Stop` 文档同步钩子、发版批次规范与 Java/SQL 静态守卫 |

---

## 仓库极简结构（全仓仅 9 个核心文件）

```text
fl-ai-universal/
├── README.md                              # 本文件：AI 一句话直达接入指令与 20 秒按需导航
├── AGENTS.md                              # 全领域通用极简 AI 行为红线模板（6 条，默认无弹窗）
├── multi-agent.md                         # 去业务化的通用多模型协同评审与编码规范（按需冷区）
├── skills/
│   └── human-sync-gate/
│       └── SKILL.md                       # 可选 · 防黑盒复习小助手（仅显式 --with-human-sync 安装，永不自动弹窗）
└── scripts/
    ├── README.md                          # 脚本命令速查、已知边界声明与可选配置
    ├── setup_project.py                   # 零依赖项目级按需接入与无破坏旧项目迁移脚本
    ├── test_setup_project.py              # setup_project.py 自动化单元测试
    ├── safe_diff.py                       # 跨任意 Git/非 Git 目录只读上下文预算守卫（纯 Python 3 标准库）
    └── test_safe_diff.py                  # safe_diff.py 自动化单元测试
```

---

## 快速验证（30 秒上手）

```bash
# 0. 为任意新/老项目预览并一键按需接入（默认仅写 AGENTS.md，零全局污染）
python -X utf8 scripts/setup_project.py --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project
#    按需启用/卸载防黑盒复习小助手；旧项目清理历史弹窗条款：
python -X utf8 scripts/setup_project.py --target /path/to/your-project --with-human-sync
python -X utf8 scripts/setup_project.py --target /path/to/your-project --remove-human-sync
python -X utf8 scripts/setup_project.py --target /path/to/your-project --migrate-legacy

# 1. 跨任意仓库安全查看当前改动（严格只读不碰暂存区，UTF-8 字节硬封顶 12 KB）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo

# 2. 仅输出极简全景清单（~100-300 tokens）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --stat

# 3. 安全分段钻取被熔断的超大文件（Git 与非 Git 目录均支持）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --file path/to/huge.py --lines 1:120

# 4. 非 Git 文件夹自动降级为只读最近修改清单（支持过滤近 N 分钟）
python -X utf8 scripts/safe_diff.py --repo /path/to/plain-dir --recent-minutes 30

# 5. 运行全部自动化单元测试
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```

---

## License

[MIT](LICENSE) © Krwaby123
