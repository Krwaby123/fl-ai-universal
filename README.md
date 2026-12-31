# fl-ai-universal

## 第一次使用

1. **把这句话发给能操作你电脑的 Codex。**

   > 帮我拉取 https://github.com/Krwaby123/fl-ai-universal

2. **看懂方案后同意。** AI 会说明要改哪些个人设置，帮你装好规则、拦截大段代码改动的 Hook 和多模型交接工具。默认不改你的项目。
3. **新开会话，亲自信任刚装的 Hook。** 按 AI 的提示确认，再发「检查 fl-ai-universal 是否生效」。

## 遇到问题

- **只下载了代码？** 告诉 AI「继续按 AI_SETUP.md 完成接入」。说「帮我下载」「帮我安装」加链接也可以。只想要源码就说「只下载，别配置」。
- **弹出授权请求？** 克隆到项目外、写个人目录或交接稿时，客户端可能单独请求权限。缺 Git 或 Python 时，AI 会先说明来源和影响，获准后再补齐。
- **不确定该信任哪条？** 先别选全部信任，让 AI 核对。命令行和桌面版分别见[信任 Hook](scripts/README.md#信任-hook)。不想装可提前说「不要 Hook」。
- **以后怎么用？** 保留工具目录。更新或卸载就说「帮我更新 fl-ai-universal」或「帮我卸载 fl-ai-universal」。
- **怎么请另一个 AI 复审？** 说「给这个改动写一份交接稿，我要拿去给另一个 AI 复审」。把转交卡发给能访问同一目录的第二个 AI。工具不会自动启动其他模型。

**给执行任务的 AI**　先读 [AI_SETUP.md](AI_SETUP.md)，按用户意图和实际安装状态分流。拉取后重读新版手册。手册不可读时停止配置。普通阅读、咨询或维护代码不触发安装。

## 支持级别

首发支持 Codex。Claude Code、Gemini CLI、Antigravity 为实验支持，部分功能可能不可用。

**先让 AI 在授权范围内把任务做对，再降低完成整件事的成本。** 成本包括读规则、执行、返工的时间和 Token，也包括你反复解释需求的精力。

例如，复审接力卡里写清「只读目标仓、只在本任务新建复审稿」，下一位就能判断哪些文件可以改。如果缩成「遵守边界」，而接棒方拿不到边界原文，省下的几行字就可能换来一次误操作。改动指引时，可以用同一个场景检验接棒方还能否做出正确判断。

---

## 为什么不把规则都写进文档

这个仓库是我自己用 AI 写代码时一个坑一个坑踩出来的。一开始我也是遇到问题就往文档里加规则，后来发现这条路走不通：

1. **费 Token。** AI 读文档、更新文档、维护文档，每一步都在花钱；每开一个新窗口，还得再读一遍。
2. **占上下文。** 文档一长，AI 光读完它上下文就用掉一半，留给真正干活的空间不够，反过来又更费 Token。最离谱的一次，项目还没开工，交接卡就让下一个 AI 先读六份交接稿。
3. **AI 不一定会读。** 我专门审计过：文档里明明写清楚了什么情况该读哪份文档，AI 有时候还是直接跳过。

所以，能稳定检验的条件交给脚本和测试。需要判断的地方，写清目标、权限和验证方法，给 AI 留出质疑方案和发现遗漏的空间。多模型规范在联调时读懂适用章节，历史稿按缺口补读。

`safe_diff.py` 默认每次输出最多 12 KB，证据不够可以按文件补看或调高预算。完整接入会为支持的客户端配置 Hook，在执行前拦下无范围限制的 Git 补丁命令。适用范围和限制见 [脚本手册](scripts/README.md)。

企业级后端长周期研发可叠加姐妹仓 `fl-ai-business`。

---

## 核心模块

| 模块 | 作用 | 说明 |
| :--- | :--- | :--- |
| [templates/AGENTS.md](templates/AGENTS.md) | 能力与成本权衡原则、6 条常驻规则 | Git 边界、实跑举证、改动克制、动手前复述与不可逆先确认、预算看改动、项目命令入口 |
| [multi-agent.md](multi-agent.md) | 评审 4 原则 + 可选接力流程 | 上半部分 4 条原则可直接用于跨模型或单工具子代理复审；下半部分按需取用 |
| [scripts/safe_diff.py](scripts/safe_diff.py) | 只读查看改动 | 报告正文覆盖范围，大改动给出抽样和补看入口 |
| [scripts/handoff.py](scripts/handoff.py) | 可选跨模型仓外交接助手 | 零依赖纯标准库，不读交接目录上层，支持按仓匹配最新任务与顺延递增编号 |
| [scripts/onboard.py](scripts/onboard.py) | 首次接入、核验和卸载 | 明确客户端，预览确认后按清单写入 |
| [scripts/guard_diff_hook.py](scripts/guard_diff_hook.py) | Git 大补丁拦截 Hook | 完整接入自动注册，保留已有手工配置 |
| [scripts/setup_project.py](scripts/setup_project.py) | 项目级接入、全局装卸与无损一键更新 | 指纹校验只动托管区、绝不覆盖自改与回填已删块，支持 `--update --expect-plan` 锁内整批验签与 `--remove-global` 卸载 |

---

## 手工维护

首次使用请走上面的一句话入口。下面是分项操作，按需选一项。仅全局规则不会自动添加 Hook 和交接目录。完整安装与卸载示例见 [脚本手册](scripts/README.md#首次接入)。

**经常修改本仓或启用了 Hook 时，建议固定运行版本。** 用[发布脚本](scripts/README.md#固定运行版本开发仓中的-stablepy)把验收过的提交导出到仓外。让全局规则和 Hook 指向同一版本，就能在开发仓切换分支、试改脚本而不影响日常项目。导出不会自动切换客户端。以下命令在选定的运行目录中执行。

先做[依赖预检](scripts/README.md#依赖预检)。如果检测到的是 `python3` 或 `py -3`，下文的 `python` 使用该命令。

| 想做什么 | 去哪里看 |
| --- | --- |
| 安装、核验或卸载个人规则、Hook 和交接工具 | [首次接入](scripts/README.md#首次接入) |
| 只给一个项目添加规则、更新已有规则或调整交接目录 | [分项维护](scripts/README.md#分项维护) |
| 查看改动、编写交接稿或管理手工 Hook | [工具使用手册](scripts/README.md) |
| 让 AI 代为操作 | [自动配置手册](AI_SETUP.md) |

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
├── CLAUDE.md / GEMINI.md              # 客户端薄入口
├── multi-agent.md                     # 4 条通用评审原则 + 可选跨模型接力附录
├── templates/
│   └── AGENTS.md                      # 分发模板：能力与成本权衡和 6 条通用规则
└── scripts/
    ├── README.md                      # 脚本参数速查、已知边界与 Hook 接入/卸载
    ├── preflight.sh / preflight.ps1   # 无需预装 Python 的依赖检查
    ├── onboard.py                     # 首次完整接入及卸载
    ├── managed_hooks.py               # 增量配置与本地协议自检
    ├── test_onboard.py                # 隔离接入流程测试
    ├── test_managed_hooks.py          # 合并、冲突及卸载测试
    ├── stable.py                      # 从本地提交发布或校验独立副本（仅开发仓）
    ├── test_stable.py                 # 发布、切换、回退测试（仅开发仓）
    ├── setup_project.py               # 项目级接入与全局装卸脚本
    ├── test_setup_project.py          # setup_project.py 单元测试
    ├── safe_diff.py                   # 跨 Git / 非 Git 目录 12 KB 只读预算守卫
    ├── test_safe_diff.py              # safe_diff.py 单元测试
    ├── handoff.py                     # 跨模型仓外文件交接守卫
    ├── test_handoff.py                # handoff.py 单元测试
    ├── guard_diff_hook.py             # 可选跨客户端 Git 补丁拦截 Hook
    └── test_guard_diff_hook.py        # guard_diff_hook.py 单元测试
```

---

## License

[MIT](LICENSE) © Krwaby123
