# AI 自动配置与维护手册

> 用户把本仓库发给你，要求拉取、配置、接入、补配或修改交接目录、升级、卸载 `fl-ai-universal` 时按本文件执行。普通代码阅读或评审无需加载。

---

## 一、执行前提与红线

1. **跨平台**：需本机 Python 3；macOS / Linux 无 `python` 时改用 `python3`。未装 Python 或只弹出 Windows 商店占位时，别把原始报错甩给非技术用户，用大白话提示安装，或手工把 [templates/AGENTS.md](templates/AGENTS.md) 复制或追加到项目根目录；不要复制本仓根目录的 `AGENTS.md`，那是本仓自用版。
2. **按需阅读、克制沟通**：默认不盲读本仓其余 `.md`；用户明确要配置或解绑 `guard_diff_hook.py` 时例外，读 [scripts/README.md](scripts/README.md) 的 Hook 章节。不把原始参数、状态码或 Git 术语直接甩给非技术用户。
3. **未经确认不动任何配置**：不擅自写项目文件、不擅自改全局目录、不擅自 `git init`。
4. **工具仓自保**：不把 `fl-ai-universal` 自身作为 `--target`，脚本已拦截。

---

## 二、四步配置流程

### 第 1 步 · 确保本仓最新

本机没有就克隆到固定工具目录，如与日常项目同级；已有则在本仓执行 `git pull`，遇到用户手改引发的冲突先征得同意再备份处理。

### 第 2 步 · 只读预览

**总规则**：始终先跑 `--dry-run`，零写入；卸载或只选部分工具时，预览参数必须与最终执行完全一致，确认后只去掉 `--dry-run`。

```bash
# 首次配置或升级；第二条仅在当前打开的是非本工具仓的项目时跑，预览会报告 [HANDOFF=...] 状态
python -X utf8 "<本仓路径>/scripts/setup_project.py" --global --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --target "<当前项目路径>" --dry-run

# 事后独立补配 / 修改 / 取消本机交接目录，无需重跑全局或项目选择
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir default --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir "<自定义目录>" --dry-run
python -X utf8 "<本仓路径>/scripts/setup_project.py" --clear-handoff-dir --dry-run

# 卸载：用户明确要求时直接跑，跳过安装范围二选一
python -X utf8 "<本仓路径>/scripts/setup_project.py" --remove-global --dry-run
```

### 第 3 步 · 用 3～5 行大白话确认

只围绕预览里实际出现的项提问。卸载请求直接汇总卸载预览让用户确认；独立补配、修改或取消交接目录请求直接确认对应预览，脚本会同步刷新本机已装的全局规则，不新装未启用的工具。两者都跳过下方第 1 项。

1. **生效范围二选一，仅安装或升级时问**
   - **本机全局**：仅当预览输出 `[GLOBAL-DETECT=OK]` 且有可执行的安装或更新动作时提供。出现 `[GLOBAL-WARN]` 或某工具因冲突 `[SKIP]` 时如实说明，不把跳过项报成已生效。只配置本机已装的 Antigravity / Codex / Claude Code / Gemini CLI，不为未装工具建目录；全局规则文件出现 `APPEND` 时，提醒用户删掉原有手写内容里与托管块重复的部分。说明随时可用 `--remove-global` 一键卸载，但它不处理手工注册的 Hook。
   - **仅当前项目**：只接入或更新项目根目录 `AGENTS.md`。无托管块时在末尾带分隔线追加，不覆盖原内容；已有托管块时原地刷新，块外字节不变；已是完整副本时默认跳过，加 `--force` 会整份刷新并覆盖其中自定义的构建命令，须先说明并获同意。团队仓不想提交本地规则时可加 `--exclude-local-git`，只写本机 `info/exclude`，不动 `.gitignore`。
   - **两者不必都装**：项目预览出现 `[GLOBAL-OVERLAP]` 说明本机已有全局规则，再装项目级会让同一工具重复加载。个人项目建议只保留全局；多人协作仓需要项目内规则给别人看时才装项目级。
2. **可选 · 本机跨模型交接目录，默认不配，首次配置必问**
   - 首次配置且预览输出 `[HANDOFF=UNCONFIGURED]` 时，用 1 句话问是否开启：默认建议 `~/.fl-ai-handoff`，即 `--handoff-dir default`；也可自定义本机目录如 `D:/ai-handoff`，不存在时确认后自动创建。路径只存本机 `~/.config/fl-ai-universal/handoff.json`，不进项目 Git。
   - 用户暂不需要就跳过，并提醒日后对 AI 说「帮我补配交接目录」即可补开。
   - 预览已是 `[HANDOFF=CONFIGURED]` 时只告知当前目录，不反复追问；用户要改或取消时用 `--handoff-dir <新目录>` / `--clear-handoff-dir`。取消和卸载都不删历史交接文档。
   - 盘符根如 `D:\`、用户主目录 `~` 本身、目标代码仓内部和 `fl-ai-universal` 自身不能做交接目录，脚本会拦截。
3. **可选 · 裸 `git diff` 硬拦截 Hook，默认不装**：仅当用户主动想在工具调用前强制拦截全量 `git diff` 时，按 [scripts/README.md](scripts/README.md) 的 Hook 章节给出对应客户端配置。须事先说明：Hook 是手工写进客户端配置的，`--remove-global` 不会卸载它；迁移或删除本仓前必须先解除注册，否则脚本缺失会让 Python 返回退出码 `2`，客户端可能因此拒绝所有 Shell 命令。
4. **旧版小助手，仅预览出现 `[RETIRED-FOUND]` 时处理**：本工具已停止分发防黑盒复习小助手，但已装副本仍可能被客户端加载。新模板第 4 条已含复述要求，存量项目的规则不会被自动改写：完整副本默认跳过，自定义规则只追加两条，请核对实际生效的规则。仅移除小助手时，先核对并保留自改内容，再手动移除列出的 `SKILL.md`；不要为此跑 `--remove-global`，它会卸载整套全局配置。
5. **可选 · 本地时光机，仅项目预览输出 `[VCS=NOT_A_REPO]` 时问**：用大白话说明这是本机备份，AI 改坏文件可快速还原且不上传云端。不擅自 `git init`；用户同意后，等首次 commit 实际成功再说已有可恢复版本；未装 Git 或不需要时走 `safe_diff.py` 的非 Git 只读模式。

### 第 4 步 · 执行与收尾

1. 按确认结果，对第 2 步预览过的同一组参数只去掉 `--dry-run` 执行；全局只选部分工具时，预览与执行都传同一个 `--global-tools`，如 `antigravity,codex`。
2. 选了项目级且当前客户端不原生读 `AGENTS.md`，如只认 `CLAUDE.md` 或 `.cursor/rules` 时，顺口问是否加一行薄引用指向 `AGENTS.md`。
3. 用户要求同时启用 `guard_diff_hook.py` 时，按 [scripts/README.md](scripts/README.md) 配置对应客户端，Codex 须提醒运行 `/hooks` 审阅并信任，并在当前客户端实测一次允许与拒绝。
4. 用 2～3 句大白话汇报实际装好了什么、有无跳过项、如何卸载。若输出了 `[GLOBAL-ANTIGRAVITY]`，提醒可在插件列表里看到 `FL AI Universal` 并随时开关。

---

## 三、常用维护命令

```bash
# 独立补配 / 修改 / 取消本机交接目录，同步已装全局规则，不删历史交接文件
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir default
python -X utf8 "<本仓路径>/scripts/setup_project.py" --handoff-dir "<自定义目录>"
python -X utf8 "<本仓路径>/scripts/setup_project.py" --clear-handoff-dir

# 一键卸载全部托管全局规则、Antigravity 插件、未改动的官方旧小助手与本机交接配置；不动手工 Hook 与历史交接文档
python -X utf8 "<本仓路径>/scripts/setup_project.py" --remove-global
```

项目级旧小助手 `.agents/skills/human-sync-gate/SKILL.md` 不会被脚本删除，需要时先核对自改内容，再手动移除该文件。

---

## 四、临时文件回收

[templates/AGENTS.md](templates/AGENTS.md) 第 3 条要求 AI 把临时文件写进 `ai-scratch/<项目名>/` 并在收尾自清理。会话异常中断的残留与 `%TEMP%` 根目录的历史堆积交给系统：建议在 Windows「存储感知」中开启「删除应用未在使用的临时文件」；各 AI 工具的会话历史按厂商官方保留设置处理，如 Claude Code 的 `cleanupPeriodDays`。
