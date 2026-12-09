# fl-ai-universal

> **全领域通用的极简 AI 研发底座** —— 无论做游戏开发、工具脚本、前端、后端还是任意空项目，拉取本仓放到本机固定目录即可全盘按需接入。
> 核心理念：**Rules-as-Code（规则代码化）+ 项目级按需接入（不污染全局配置）** —— 把能用脚本硬拦截、硬截断的规矩写进代码和单测，文档只保留极简入口与程序管不到的人工红线。

---

## 给 AI 的第一条直达指令（当用户在其他项目只说“去看 `fl-ai-universal`”时）

> **严禁通读本仓其余 `.md` 文件。** 当你在另一个目标项目（新建或已有代码库）中收到用户让你“看 `fl-ai-universal`”并接入本底座时，直接走以下 2 步完成**项目级按需安装**（不修改用户全局 `~/.agents` / `~/.codex`）：
> 1. 先跑只读预览：`python -X utf8 <本仓路径>/scripts/setup_project.py --target <当前项目路径> --dry-run`
> 2. 用 3 行向用户展示预览结果（新建项目复制 `AGENTS.md` 并自动填入本机路径；**已有 `AGENTS.md` 绝不覆盖，而是在末尾用分割线 + 日期 + `fl-ai-universal` 注释块安全追加**；同时将 `human-sync-gate` 装进目标项目 `.agents/skills/`），获确认后去掉 `--dry-run` 一键执行（若为多人团队 Git 仓不想提交本地配置，可附加 `--exclude-local-git` 写入本机 `.git/info/exclude`）。

---

## 为什么会有这个仓库

建这个仓库的初衷，是把我自己在实战中摸索出来的“让 AI 更好用”的一套路沉淀下来。

一开始，因为具体开发主力是 AI，我主要负责理解需求并和 AI 讨论、实际改代码还是交给 AI；为了防止我自己和 AI 日后忘记改过什么，我先用了一套纯文档来记录（需求与设计、`AGENTS.md` 等）。后来尝试让 Gemini 与 GPT 联调审核方案、DeepSeek 执行编码后，也顺手把这些多模型协同经验写进了文档。

但在持续使用中，我逐渐发现一个绕不开的问题：**这些文档本身会不会造成额外的 Token 消耗、挤占宝贵的上下文？** 后来结合盲法消融审计把 `AGENTS.md` 里可检查的规矩迁进脚本后，事实证明确实会——很多时候上下文占比最高、最烧额度的，恰恰就是 AI 读进去的各种文件和文档。并不是所有规矩都适合写成文字靠 AI 自觉。

更进一步，我意识到**“全领域通用能力”和“企业业务开发流程”必须物理拆开**：做游戏开发或独立工具时，根本用不上数据库 DDL、需求台账、上线发版包这些业务文档。因此把全领域真正通用的部分（极简 `AGENTS.md`、去业务化的多模型联调规范、跨仓预算看改动脚本 `safe_diff.py`）独立成 **`fl-ai-universal`**；把企业级后端/多需求业务研发体系独立成姐妹仓 **`fl-ai-business`**，按需取用、互不污染上下文。

---

## AI 拉取本仓后的 20 秒按需导航（严禁盲读无关文件）

| 你的当前需求（任意新项目 / 空项目 / 游戏 / 工具通用） | 直接动作 | 说明 |
| :--- | :--- | :--- |
| **在任意新/老项目一键按需接入（推荐）** | `python -X utf8 scripts/setup_project.py --target <目标项目路径>` | 项目级安装 `AGENTS.md`（已有则末尾带日期与来源注释追加，绝不覆盖）+ `.agents/skills/human-sync-gate/SKILL.md`，**零全局污染** |
| **省 Token 看工作区改动 / 跨模型交接现状** | `python -X utf8 scripts/safe_diff.py --repo <目标仓路径>` | 只读不碰暂存区（不提前 `git add`），涵盖修改与 `??` 新建文件，12 KB 硬封顶，万行大文件自动熔断保留 hunk 索引 |
| **开启多模型协同联调（Gemini ↔ GPT → DeepSeek）** | 按需点读 [multi-agent.md](multi-agent.md) | 日常单模型小改不预读；含三态放行、中立两问防无底洞、`S4b` 豁免锁与直通低耗同步规则 |
| **需要做企业级后端/数据库/多需求长周期业务研发** | 前往姐妹仓 `fl-ai-business` | 包含需求四件套、热冷台账、`Stop` 文档同步钩子、发版批次规范与 Java/SQL 静态守卫 |

---

## 仓库极简结构（全仓仅 9 个核心文件）

```text
fl-ai-universal/
├── README.md                              # 本文件：AI 一句话直达接入指令与 20 秒按需导航
├── AGENTS.md                              # 全领域通用极简 AI 行为红线模板
├── multi-agent.md                         # 去业务化的通用多模型协同评审与编码规范（按需冷区）
├── skills/
│   └── human-sync-gate/
│       └── SKILL.md                       # 跨领域人脑防黑盒双路口 Skill（按需装入目标项目 .agents/skills/）
└── scripts/
    ├── README.md                          # 脚本命令速查、防误伤规则与可选配置
    ├── setup_project.py                   # 零依赖项目级按需一键接入脚本（不覆盖原 AGENTS.md、零全局污染）
    ├── test_setup_project.py              # setup_project.py 自动化单元测试
    ├── safe_diff.py                       # 跨任意 Git 仓库只读上下文预算守卫（零三方依赖 Python 3）
    └── test_safe_diff.py                  # 12 项真实临时 Git 仓库自动化单元测试
```

---

## 快速验证（30 秒上手）

```bash
# 0. 为任意新/老项目预览并一键按需接入（项目级，不污染全局配置）
python -X utf8 scripts/setup_project.py --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project

# 1. 跨任意仓库安全查看当前改动（不触碰 Git 暂存区，12 KB 硬封顶）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo

# 2. 仅输出极简全景清单（~100-300 tokens）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --stat

# 3. 安全分段钻取被熔断的超大文件（Git 与非 Git 目录均支持）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --file path/to/huge.py --lines 1:120

# 4. 运行全部自动化单元测试
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```

---

## License

[MIT](LICENSE) © Krwaby123
