# fl-ai-universal

> **首次配置**：把本仓地址发给 AI，说「拉取 `fl-ai-universal`，帮我配置」。首次跳过的交接目录，日后说「帮我补配交接目录」即可。
>
> **以后更新**：说「拉取最新版 `fl-ai-universal`」即可。AI 会一起检查已安装的全局规则。发现旧配置时会主动告诉你，能安全更新的当次完成，保留你的自定义内容。需要切换固定版本或处理冲突时，AI 会在这次对话里说明并征求确认，不用再单独交代「升级全局」。
>
> **给执行配置或更新的 AI**：拉取最新版、升级、安装、补配或卸载前先读 [AI_SETUP.md](AI_SETUP.md)。拉取后按新版手册第二节检查实际配置，即使 Git 显示已是最新也要查。用户明确只拉代码时不改配置。无法读取手册时暂停操作。普通阅读和代码评审无需加载该文件。

跨工具通用的个人 AI 研发底座，支持 Antigravity、Claude Code、Codex、Gemini CLI 等客户端。

**先让 AI 在授权范围内把任务做对，再降低完成整件事的成本。** 成本包括读规则、执行、返工的时间和 Token，也包括你反复解释需求的精力。

例如，复审接力卡里写清「只读目标仓、只在本任务新建复审稿」，下一位就能判断哪些文件可以改。如果缩成「遵守边界」，而接棒方拿不到边界原文，省下的几行字就可能换来一次误操作。改动指引时，可以用同一个场景检验接棒方还能否做出正确判断。

---

## 为什么不把规则都写进文档

这个仓库是我自己用 AI 写代码时一个坑一个坑踩出来的。一开始我也是遇到问题就往文档里加规则，后来发现这条路走不通：

1. **费 Token。** AI 读文档、更新文档、维护文档，每一步都在花钱；每开一个新窗口，还得再读一遍。
2. **占上下文。** 文档一长，AI 光读完它上下文就用掉一半，留给真正干活的空间不够，反过来又更费 Token。最离谱的一次，项目还没开工，交接卡就让下一个 AI 先读六份交接稿。
3. **AI 不一定会读。** 我专门审计过：文档里明明写清楚了什么情况该读哪份文档，AI 有时候还是直接跳过。

所以，能稳定检验的条件交给脚本和测试。需要判断的地方，写清目标、权限和验证方法，给 AI 留出质疑方案和发现遗漏的空间。多模型规范在联调时读懂适用章节，历史稿按缺口补读。

`safe_diff.py` 默认每次输出最多 12 KB，证据不够可以按文件补看或调高预算。AI 如果直接跑全量 `git diff`，脚本就管不着了。想在执行前直接拦下来，可以在支持的客户端另外开启 Hook，配置见 [scripts/README.md](scripts/README.md)。

企业级后端长周期研发可叠加姐妹仓 `fl-ai-business`。

---

## 核心模块

| 模块 | 作用 | 说明 |
| :--- | :--- | :--- |
| [templates/AGENTS.md](templates/AGENTS.md) | 能力与成本权衡原则、6 条常驻规则 | Git 边界、实跑举证、改动克制、动手前复述与不可逆先确认、预算看改动、项目命令入口 |
| [multi-agent.md](multi-agent.md) | 评审 4 原则 + 可选接力流程 | 上半部分 4 条原则可直接用于跨模型或单工具子代理复审；下半部分按需取用 |
| [scripts/safe_diff.py](scripts/safe_diff.py) | 只读查看改动 | 报告正文覆盖范围，大改动给出抽样和补看入口 |
| [scripts/handoff.py](scripts/handoff.py) | 可选跨模型仓外交接助手 | 零依赖纯标准库，不读交接目录上层，支持按仓匹配最新任务与顺延递增编号 |
| [scripts/guard_diff_hook.py](scripts/guard_diff_hook.py) | 可选裸 `git diff` 硬拦截 Hook | 单文件适配多客户端，需手动注册与解绑 |
| [scripts/setup_project.py](scripts/setup_project.py) | 项目级接入、全局装卸与无损一键更新 | 指纹校验只动托管区、绝不覆盖自改与回填已删块，支持 `--update --expect-plan` 锁内整批验签与 `--remove-global` 卸载 |

---

## 快速上手

**经常修改本仓或启用了 Hook 时，建议固定运行版本。** 用[发布脚本](scripts/README.md#固定运行版本开发仓中的-stablepy)把验收过的提交导出到仓外。让全局规则和 Hook 指向同一版本，就能在开发仓切换分支、试改脚本而不影响日常项目。导出不会自动切换客户端。以下命令在选定的运行目录中执行。

macOS / Linux 若无 `python` 命令，替换为 `python3` 即可。完整参数与可选 Hook 配置/解绑见 [scripts/README.md](scripts/README.md)；让 AI 自动配置见 [AI_SETUP.md](AI_SETUP.md)。

```bash
# 1. 项目级接入。团队共享时以下两条都加 --portable，避免写入本机路径
python -X utf8 scripts/setup_project.py --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project

# 2. 本机全局配置：先预览，可一键卸载；已装全局的个人项目不必再做第 1 步
python -X utf8 scripts/setup_project.py --global --dry-run
python -X utf8 scripts/setup_project.py --global
python -X utf8 scripts/setup_project.py --remove-global

# 3. 已有用户更新，按范围选一组。仅在 CLEAN 时直接使用同组预览的 PLAN-DIGEST
# 仅全局
python -X utf8 scripts/setup_project.py --update --dry-run
python -X utf8 scripts/setup_project.py --update --expect-plan <PLAN-DIGEST>
# 全局和指定项目
python -X utf8 scripts/setup_project.py --update --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --update --target /path/to/your-project --expect-plan <PLAN-DIGEST>

# 4. 只读查看任意仓库改动，默认 12 KB
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo

# 5. 可选：补配 / 修改 / 取消本机交接目录
python -X utf8 scripts/setup_project.py --handoff-dir default --dry-run
python -X utf8 scripts/setup_project.py --handoff-dir /path/to/ai-handoff
python -X utf8 scripts/setup_project.py --clear-handoff-dir
```

运行全仓自动化单元测试：

```bash
python -B -X utf8 -m unittest discover -s scripts -p "test_*.py" -v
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
│   └── AGENTS.md                      # 分发模板：能力与成本权衡和 6 条通用规则
└── scripts/
    ├── README.md                      # 脚本参数速查、已知边界与 Hook 接入/卸载
    ├── stable.py                      # 从本地提交发布或校验独立副本（仅开发仓）
    ├── test_stable.py                 # 发布、切换、回退测试（仅开发仓）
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
