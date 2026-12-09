# `fl-ai-universal` 脚本速查（`setup_project.py` & `safe_diff.py`）

> 核心原则：**凡是能用脚本确定性安装或物理截断的事项，就不要靠大段文档叮嘱 AI 自觉。**

---

## 一、`setup_project.py` — 任意项目按需一键接入（项目级，零全局污染）

| 场景 | 自动动作 |
|---|---|
| 目标项目无 `AGENTS.md` | 复制 `AGENTS.md` 并自动填入本机 `fl-ai-universal` 路径（`--portable` 可保留占位符） |
| 目标项目**已有 `AGENTS.md`** | **绝不覆盖原内容**，在末尾用分割线 `---` + 日期 + `fl-ai-universal` 注释起止块安全追加（重复运行幂等） |
| 项目级 Skill | 自动写入 `<target>/.agents/skills/human-sync-gate/SKILL.md`，**不修改全局 `~/.agents` / `~/.codex`** |
| 多人团队 Git 仓不想提交本地配置 | 附加 `--exclude-local-git` 仅写入本机 `.git/info/exclude`，不动共享 `.gitignore` |

```bash
python -X utf8 scripts/setup_project.py --target /path/to/your-project --dry-run
python -X utf8 scripts/setup_project.py --target /path/to/your-project
python -X utf8 -m unittest scripts/test_setup_project.py -v
```

---

## 二、`safe_diff.py` — 跨任意仓库只读上下文预算守卫

> **零三方依赖（纯 Python 3 标准库）、支持 `--repo <目标目录>` 跨任意 Git 仓库调用、全程严格只读绝不触碰暂存区（不提前 `git add`）。**

---

## 核心防误伤与物理熔断机制

| 机制 | 默认行为 | 解决什么问题 |
|---|---|---|
| **总输出硬封顶** | `--max-bytes 12288`（12 KB / ~3k tokens） | 物理封顶，绝不因一次看改动把上下文和额度烧干 |
| **优先级保核心** | 核心源码 → 配置/SQL → 测试 → 文档 | 预算紧张时优先保核心代码改动，顶部清单仍 100% 透明列全 |
| **缩进敏感语言禁 `-w`** | `.py`/`.yml`/`.yaml`/`Makefile` 等仅消 `CRLF/LF`，**永不忽略缩进** | 防止 Python/YAML 缩进逻辑 Bug 被 `-w` 掩盖；花括号语言纯空白改动自动标 `[WHITESPACE-ONLY]` 跳过 |
| **大改动保留 hunk 索引** | 单文件 diff 超 `150` 行或新建文件超 `150` 行 / `6 KB` 自动熔断 | 保留全部 `@@ ... @@` 行号区间与函数上下文 + 精准 `--file --lines` 钻取命令，防止 AI 失明瞎猜 |
| **噪声与删除文件保护** | 自动跳过 lock 文件、构建/缓存目录、二进制（扩展名 + `\x00` 检测）、>20 KB 大数据文件及删除文件大段旧正文；单目录 >30 个未跟踪文件折叠 | 剔除噪声并在顶部清单如实标注跳过原因，随时可用 `--file` 或 `--include-deleted` 按需调出 |
| **兼容空仓与中文路径** | 支持 0 commit 初始空仓、Windows 统一 `-c core.quotepath=false`、非 Git 目录 `--file --lines` 安全分段读 | 任意新项目与 Windows 中文目录开箱即用 |

---

## 常用命令

```bash
# 1. 查看任意仓库全部未提交改动（含未 git add 修改与 ?? 新建文件，不碰暂存区）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo

# 2. 仅输出极简全景清单（零正文，~100-300 tokens）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --stat

# 3. 精准分段钻取某个大文件或被熔断文件（自带行数与字节钳位，支持非 Git 目录）
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --file path/to/huge.py --lines 100:180

# 4. 对比已提交基线或区间
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --base HEAD~1
python -X utf8 scripts/safe_diff.py --repo /path/to/any-repo --base main..HEAD

# 5. 运行自动化单元测试（12 项真实临时 Git 仓库用例）
python -X utf8 -m unittest scripts/test_safe_diff.py -v
```

## 可选配置文件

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
