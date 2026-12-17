# fl-ai-universal

> **让 AI 帮你配置**：把本仓地址发给任意 AI，说「拉取/看下 `fl-ai-universal`，帮我配置」即可（首次跳过的可选项，日后随时对 AI 说「帮我补配交接目录」即可补开）。
> **给执行配置的 AI**：收到拉取、安装、升级、补配（含本机交接目录）或卸载请求时，必须先读取 [AI_SETUP.md](AI_SETUP.md)，按其中的探测、预览与确认流程执行；首次拉取/配置时须按预览结果主动向用户确认生效范围与可选项（含是否开启本机跨模型文件交接目录）；无法读取时暂停配置。普通阅读和代码评审无需加载该文件。

跨工具通用的个人 AI 研发底座（支持 Antigravity、Claude Code、Codex、Gemini CLI、DeepSeek harness 及各类 IDE / 脚本仓）。

核心思路很简单：**能靠脚本做物理上限和确定性处理的，就写进脚本；文档里只保留 6 条程序替不了的底线。**

---

## 这套仓库解决什么问题

长期用 AI 写代码、整理文档和做方案评审后，最容易反复踩的两个坑是：

1. **规则写太长，AI 注意力被稀释，还白白烧 Token**；真正最吃上下文的，往往是 AI 盲读进去的一堆长文档和全量 `git diff`。
2. **换一个工具或模型，行为习惯就不一致**；或者多模型交叉评审时，不是盲目顺从，就是围绕低概率边界死磕没完。

于是把全领域通用的极简规则、预算看改动脚本、可选硬拦截 Hook 和评审纪律收成 `fl-ai-universal`（如果是企业级后端长周期研发，可按需叠加姐妹仓 `fl-ai-business`）。

---

## 核心模块

| 模块 | 作用 | 说明 |
| :--- | :--- | :--- |
| [AGENTS.md](AGENTS.md) | 6 条常驻行为底线（1.8 KB） | Git 边界、实跑举证、改动克制、不可逆先确认、预算看改动、按需读多模型规范 |
| [multi-agent.md](multi-agent.md) | 评审 4 原则 + 可选接力流程 | 上半部分 4 条原则可直接用于跨模型或单工具子代理复审；下半部分按需取用 |
| [scripts/safe_diff.py](scripts/safe_diff.py) | 跨目录只读 12 KB 看改动守卫 | 零依赖纯标准库，不碰 Git 暂存区，支持 `--stat` 与大文件分段钻取 |
| [scripts/handoff.py](scripts/handoff.py) | 可选跨模型仓外交接助手 | 零依赖纯标准库，物理锁死绝不读交接目录上层（如 `D:\` / `~`），支持按仓匹配最新任务与顺延递增编号 |
| [scripts/scratch_clean.py](scripts/scratch_clean.py) | AI 临时目录过期清扫守卫 | 零依赖纯标准库，只枚举、只清理 `<TEMP>/ai-scratch`，默认只读 12 KB 报告；`--apply` 仅删其中过期顶层条目，须负责人触发，或 AI 列出候选与大小后获确认 |
| [scripts/guard_diff_hook.py](scripts/guard_diff_hook.py) | 可选裸 `git diff` 硬拦截 Hook | 单文件跨多客户端协议（Antigravity / Claude Code / Codex / Gemini CLI / CLI），需手动注册与解绑 |
| [scripts/setup_project.py](scripts/setup_project.py) | 项目级安全追加 & 全局装卸脚本 | 只追加不覆盖，支持 `--dry-run`、可选 `--handoff-dir` 本机交接配置与 `--remove-global` 一键卸载 |
| [skills/human-sync-gate/SKILL.md](skills/human-sync-gate/SKILL.md) | 可选防黑盒复习小助手 | 默认不装、永不自动弹窗；大改动前给 1 屏人话契约卡，仅主动点名时出 2 道选择题 |

---

## 快速上手（手动 3 条命令）

macOS / Linux 若无 `python` 命令，替换为 `python3` 即可。完整参数与可选 Hook 配置/解绑见 [scripts/README.md](scripts/README.md)；让 AI 自动配置见 [AI_SETUP.md](AI_SETUP.md)。

```bash
# 1. 项目级按需接入（先只读预览，确认后再去掉 --dry-run 执行）
python -X utf8 scripts/setup_project.py --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project

# 2. 本机全局配置（先预览，随时可一键卸载；卸载不动手工注册的 Hook）
python -X utf8 scripts/setup_project.py --global --dry-run
python -X utf8 scripts/setup_project.py --global
python -X utf8 scripts/setup_project.py --remove-global

# 3. 跨任意仓库只读查看改动（UTF-8 硬封顶 12 KB）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo

# 4. 可选：独立补配 / 修改 / 取消本机跨模型文件交接目录（首次未配可随时补开，不入项目 Git）
python -X utf8 scripts/setup_project.py --handoff-dir default --dry-run
python -X utf8 scripts/setup_project.py --handoff-dir /path/to/ai-handoff
python -X utf8 scripts/setup_project.py --clear-handoff-dir
```

运行全仓自动化单元测试：

```bash
python -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
```

---

## 仓库结构

```text
fl-ai-universal/
├── README.md                          # 人类快速入口与模块导航
├── AI_SETUP.md                        # 给 AI 执行的自动配置、升级与卸载手册
├── AGENTS.md                          # 6 条全领域通用 AI 行为底线
├── multi-agent.md                     # 4 条通用评审原则 + 可选跨模型接力附录
├── skills/
│   └── human-sync-gate/
│       └── SKILL.md                   # 可选防黑盒小助手（默认不装）
└── scripts/
    ├── README.md                      # 脚本参数速查、已知边界与 Hook 接入/卸载
    ├── setup_project.py               # 项目级接入与全局装卸脚本
    ├── test_setup_project.py          # setup_project.py 单元测试
    ├── safe_diff.py                   # 跨 Git / 非 Git 目录 12 KB 只读预算守卫
    ├── test_safe_diff.py              # safe_diff.py 单元测试
    ├── handoff.py                     # 跨模型仓外文件交接守卫（防越界 + 顺延递增编号）
    ├── test_handoff.py                # handoff.py 单元测试
    ├── scratch_clean.py               # AI 临时目录 ai-scratch 过期清扫守卫（默认只读）
    ├── test_scratch_clean.py          # scratch_clean.py 单元测试
    ├── guard_diff_hook.py             # 可选跨客户端裸 git diff 拦截 Hook
    └── test_guard_diff_hook.py        # guard_diff_hook.py 单元测试
```

---

## License

[MIT](LICENSE) © Krwaby123
