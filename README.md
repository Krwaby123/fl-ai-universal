# fl-ai-universal

> **让 AI 帮你配置**：把本仓地址发给任意 AI，说「拉取/看下 `fl-ai-universal`，帮我配置」即可；首次跳过的可选项，日后对 AI 说「帮我补配交接目录」即可补开。
> **给执行配置的 AI**：收到拉取、安装、升级、补配交接目录或卸载请求时，必须先读取 [AI_SETUP.md](AI_SETUP.md)，按其中的探测、预览与确认流程执行；首次配置时须按预览结果主动向用户确认生效范围与可选项，包括是否开启本机交接目录；无法读取时暂停配置。普通阅读和代码评审无需加载该文件。

跨工具通用的个人 AI 研发底座，支持 Antigravity、Claude Code、Codex、Gemini CLI 等客户端。

**能让脚本稳定执行的约束，就交给脚本。需要判断的地方，让 AI 说明依据，关键取舍由人拍板。**

---

## 为什么我把规则越写越短

这套工具源于我长期用 AI 写代码、做评审时踩过的坑。如果每遇到一个问题就往文档里加一条规则，又会带来三个问题。

1. **维护规则也消耗 Token。** 让 AI 整理和更新文档有成本，每次换窗口重新加载这套规则，成本还会累加。
2. **长文档会挤占上下文。** 有一次项目还没开工，接力卡就要求下一个 AI 先读六份交接稿。旧方案读得越多，留给当前需求、代码和测试结果的空间就越少。
3. **写清楚了，AI 也可能漏读。** 即使明确写了什么时候该查哪份文档，AI 仍可能跳过。换个工具或模型，执行起来也会有差异。

所以我只保留 6 条常驻规则。需要多模型协作时，再读评审和接力规范，让不同模型围绕证据讨论，避免在同一个争议上反复打转。

比如看代码改动时，AI 调用 `safe_diff.py`，脚本就会把默认输出限制在 12 KB 以内。要追查某个问题，再按文件和行号看细节。脚本能限制自己的输出，却不能让 AI 每次都主动调用它。要在执行前拦截全量 `git diff`，可以在支持的客户端另行启用 Hook。

企业级后端长周期研发可叠加姐妹仓 `fl-ai-business`。

---

## 核心模块

| 模块 | 作用 | 说明 |
| :--- | :--- | :--- |
| [templates/AGENTS.md](templates/AGENTS.md) | 分发给项目的 6 条常驻底线 | Git 边界、实跑举证、改动克制、动手前复述与不可逆先确认、预算看改动、项目命令入口 |
| [multi-agent.md](multi-agent.md) | 评审 4 原则 + 可选接力流程 | 上半部分 4 条原则可直接用于跨模型或单工具子代理复审；下半部分按需取用 |
| [scripts/safe_diff.py](scripts/safe_diff.py) | 跨目录只读 12 KB 看改动守卫 | 零依赖纯标准库，不碰 Git 暂存区，支持 `--stat` 与大文件分段钻取 |
| [scripts/handoff.py](scripts/handoff.py) | 可选跨模型仓外交接助手 | 零依赖纯标准库，不读交接目录上层，支持按仓匹配最新任务与顺延递增编号 |
| [scripts/guard_diff_hook.py](scripts/guard_diff_hook.py) | 可选裸 `git diff` 硬拦截 Hook | 单文件适配多客户端，需手动注册与解绑 |
| [scripts/setup_project.py](scripts/setup_project.py) | 项目级安全追加 & 全局装卸脚本 | 只追加不覆盖，支持 `--dry-run`、可选 `--handoff-dir` 本机交接配置与 `--remove-global` 一键卸载 |

---

## 快速上手

macOS / Linux 若无 `python` 命令，替换为 `python3` 即可。完整参数与可选 Hook 配置/解绑见 [scripts/README.md](scripts/README.md)；让 AI 自动配置见 [AI_SETUP.md](AI_SETUP.md)。

```bash
# 1. 项目级接入：先预览，确认后去掉 --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project

# 2. 本机全局配置：先预览，可一键卸载；已装全局的个人项目不必再做第 1 步
python -X utf8 scripts/setup_project.py --global --dry-run
python -X utf8 scripts/setup_project.py --global
python -X utf8 scripts/setup_project.py --remove-global

# 3. 只读查看任意仓库改动，封顶 12 KB
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo

# 4. 可选：补配 / 修改 / 取消本机交接目录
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
├── AGENTS.md                          # 本仓自用维护规则，不分发
├── multi-agent.md                     # 4 条通用评审原则 + 可选跨模型接力附录
├── templates/
│   └── AGENTS.md                      # 分发模板：6 条通用 AI 行为底线
└── scripts/
    ├── README.md                      # 脚本参数速查、已知边界与 Hook 接入/卸载
    ├── setup_project.py               # 项目级接入与全局装卸脚本
    ├── test_setup_project.py          # setup_project.py 单元测试
    ├── safe_diff.py                   # 跨 Git / 非 Git 目录 12 KB 只读预算守卫
    ├── test_safe_diff.py              # safe_diff.py 单元测试
    ├── handoff.py                     # 跨模型仓外文件交接守卫
    ├── test_handoff.py                # handoff.py 单元测试
    ├── guard_diff_hook.py             # 可选跨客户端裸 git diff 拦截 Hook
    └── test_guard_diff_hook.py        # guard_diff_hook.py 单元测试
```

---

## License

[MIT](LICENSE) © Krwaby123
