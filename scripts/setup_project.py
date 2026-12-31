#!/usr/bin/env python3
"""Zero-dependency project-local & optional user-global bootstrapper for fl-ai-universal.

A. Project-local mode (--target <dir>; never touches global configs):
   - AGENTS.md: copies the template with local paths filled in when missing; otherwise
     appends or refreshes one delimited managed block, preserving bytes outside it.
   - --exclude-local-git writes only the repo's own info/exclude (via safe_diff.probe_git_repo);
     never runs `git init` and never mutates a parent repo.
B. Opt-in global mode (--global / --remove-global):
   - Touches only already-installed tools under $HOME (Antigravity plugin, Codex ~/.codex/AGENTS.md,
     Claude Code ~/.claude/CLAUDE.md, Gemini CLI ~/.gemini/GEMINI.md); appends a managed block and
     supports byte-preserving uninstall.
   - Official copies of the retired human-sync-gate skill (matched by frozen hashes) are removed;
     customized copies are always kept.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from functools import wraps
from inspect import signature
from typing import Iterator

if sys.platform.startswith("win"):
    import msvcrt
else:
    import fcntl

# Never emit .pyc/__pycache__ side effects while importing the shared probe helper.
sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from handoff import (  # noqa: E402
    DEFAULT_HANDOFF_DIR_NAME,
    clear_handoff_config,
    get_handoff_config_path,
    load_handoff_config,
    save_handoff_config,
    validate_handoff_root,
)
from safe_diff import FILE_ATTRIBUTE_REPARSE_POINT, GitCommandError, GitProbeResult, probe_git_repo, python_command, run_git  # noqa: E402

IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
IO_REPARSE_TAG_SYMLINK = 0xA000000C

if sys.platform.startswith("win"):
    for _stream_name in ("stdin", "stdout", "stderr"):
        _stream = getattr(sys, _stream_name, None)
        if _stream is not None and hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

REPO_NAME = "fl-ai-universal"
UTF8_BOM = "\ufeff"
FULL_MARKER_PREFIX = "<!-- fl-ai-universal:full"
FULL_MARKER_LINE_RE = re.compile(r"^<!--\s*fl-ai-universal:full\b[^\r\n]*-->[ \t]*$")
FULL_MARKER_STRICT_RE = re.compile(
    r"^<!--\s*fl-ai-universal:full\s*\|\s*(?:scope:\s*(global)\s*\|\s*)?"
    r"source:\s*fl-ai-universal\s*\|\s*date:\s*(\d{4}-\d{2}-\d{2})\s*-->[ \t]*$"
)
MANAGED_START_LINE_RE = re.compile(r"^<!--\s*fl-ai-universal:start\b[^\r\n]*-->[ \t]*$")
MANAGED_START_INNER_RE = re.compile(r"^<!--\s*fl-ai-universal:start\s*\|([^\r\n]+?)-->[ \t]*$")
MANAGED_END_LINE_RE = re.compile(r"^<!--\s*fl-ai-universal:end\s*-->[ \t]*$")
MANAGED_END_LOOSE_RE = re.compile(r"^<!--\s*fl-ai-universal:end\b[^\r\n]*-->[ \t]*$")
GLOBAL_SCOPE_RE = re.compile(r"(?:^|[|\s])scope\s*:\s*global(?=$|[|\s]|-->)")
FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
DATE_VALUE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
HEADER_KEY_RE = re.compile(r"^[a-z0-9_]+$")
KNOWN_MANAGED_SCOPES = frozenset({"global", "project", "project-full", "skill"})
VALID_MODES = frozenset({"local", "portable"})
PRINCIPLE_PREFIX = "**能力与成本权衡**"
RULE6_PREFIX = "6. **本项目构建与测试命令**"
TEMPLATE_REL_PATH = Path("templates") / "AGENTS.md"
LOCK_REL_DIR = Path(".config") / REPO_NAME / "locks"

# Exact historical templates ever released (LF-normalized) for strict single-tuple forward-replay verification.
# Tuple entries: (version_id, supports_global, has_rule6_split, uses_format_cmd_path, template_lf)
HISTORICAL_TEMPLATES: tuple[tuple[str, bool, bool, bool, str], ...] = (
    (
        "4570308",
        False,
        True,
        False,
        "# AGENTS.md（全领域通用极简模板）\n\n"
        "> 将本文件复制到任意新项目、空项目、游戏项目或工具仓根目录即可使用。\n"
        "> 设计原则：**能由脚本/测试/linter 机械强制的规矩，不要写进文档靠 AI 自觉；本文件只保留程序无法替代的通用红线与关键命令入口。**\n\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与存量区分**：严控改动范围，不做当前目标之外的重构；调整存量他人旧逻辑时审慎保留回退线索，自写新代码直接保持干净不留废弃注释。\n"
        "4. **不可逆与外部副作用先确认**：涉及不可逆删除、改动共享/线上环境配置、或执行会产生外部业务副作用的脚本/任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动（跨仓通用）**：查看当前工作区变动或跨模型交接复审时，统一执行 `python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`（只读不碰暂存区、12 KB 硬封顶、自动过滤噪声并在大文件处熔断保留 hunk 索引），不要裸跑全量 `git diff` 或盲读超大文件。\n"
        "6. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n",
    ),
    (
        "c79a146",
        False,
        False,
        False,
        "# AGENTS.md（全领域通用极简模板）\n\n"
        "> 将本文件复制到任意新项目、空项目、游戏项目或工具仓根目录即可使用。\n"
        "> 设计原则：**能由脚本/测试/linter 机械强制的规矩，不要写进文档靠 AI 自觉；本文件只保留程序无法替代的通用红线与关键命令入口。**\n\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与存量区分**：严控改动范围，不做当前目标之外的重构；调整存量他人旧逻辑时审慎保留回退线索，自写新代码直接保持干净不留废弃注释。\n"
        "4. **不可逆与外部副作用先确认**：涉及不可逆删除、改动共享/线上环境配置、或执行会产生外部业务副作用的脚本/任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动（跨仓通用）**：查看当前工作区变动或跨模型交接复审时，统一执行 `python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`（只读不碰暂存区、12 KB 硬封顶、自动过滤噪声并在大文件处熔断保留 hunk 索引），不要裸跑全量 `git diff` 或盲读超大文件。\n"
        "6. **人脑防黑盒双路口（零额外复盘）**：非微小改动开工前，先用 ≤30 行纯人话给负责人拍板「核心数据结构/状态流转/3 条底线」（零代码类名）并用选择题确认 1～2 个契约点；任务收尾交测/封单前，严禁写长篇总结，直接弹出 1～2 道一键点选防盲区场景题（答错 2 句纠偏）并自动刷新项目速记卡。\n"
        "7. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n",
    ),
    (
        "3eea59b",
        False,
        False,
        False,
        "# AGENTS.md（全领域通用极简模板）\n\n"
        "> 将本文件复制到任意新项目、空项目、游戏项目或工具仓根目录即可使用。\n"
        "> 设计原则：**能由脚本/测试/linter 机械强制的规矩，不要写进文档靠 AI 自觉；本文件只保留程序无法替代的通用红线与关键命令入口。**\n\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与存量区分**：严控改动范围，不做当前目标之外的重构；调整存量他人旧逻辑时审慎保留回退线索，自写新代码直接保持干净不留废弃注释。\n"
        "4. **不可逆与外部副作用先确认**：涉及不可逆删除、改动共享/线上环境配置、或执行会产生外部业务副作用的脚本/任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动与按需多模型联调（跨仓通用）**：查看当前工作区变动或跨模型复审统一执行 `python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`（只读不碰暂存区、12 KB 硬封顶，禁裸跑全量 `git diff` 或盲读超大文件）；仅在进入多模型协同评审/编码接力时按需读取 `<fl-ai-universal>/multi-agent.md`（日常单模型小改不预读）。\n"
        "6. **人脑防黑盒双路口（零额外复盘）**：非微小改动开工前，先用 ≤30 行纯人话给负责人拍板「核心数据结构/状态流转/3 条底线」（零代码类名）并用选择题确认 1～2 个契约点；任务收尾交测/封单前，严禁写长篇总结，直接弹出 1～2 道一键点选防盲区场景题（答错 2 句纠偏）并自动刷新项目速记卡。\n"
        "7. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n",
    ),
    (
        "34c3f92",
        True,
        True,
        True,
        "# AGENTS.md（全领域通用极简模板）\n\n"
        "> 将本文件复制到任意新项目、空项目、游戏项目或工具仓根目录即可使用。\n"
        "> 设计原则：**能由脚本/测试/linter 机械强制的规矩，不要写进文档靠 AI 自觉；本文件只保留程序无法替代的通用红线与关键命令入口。**\n\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与存量区分**：严控改动范围，不做当前目标之外的重构；调整存量他人旧逻辑时审慎保留回退线索，自写新代码直接保持干净不留废弃注释。\n"
        "4. **不可逆与外部副作用先确认**：涉及不可逆删除、改动共享/线上环境配置、或执行会产生外部业务副作用的脚本/任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动与按需多模型联调（跨仓通用）**：查看当前工作区变动或跨模型复审统一执行 `python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`（严格只读不碰暂存区、12 KB 字节硬封顶；非 Git 文件夹自动降级为只读最近修改清单，坏仓报错不误判 Clean，禁裸跑全量 `git diff` 或盲读超大文件）；仅在进入多模型协同评审/编码接力时按需读取 `<fl-ai-universal>/multi-agent.md`（日常单模型小改不预读）。\n"
        "6. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n",
    ),
    (
        "5c4ea2f",
        True,
        True,
        True,
        "# AGENTS.md（全领域通用极简模板）\n\n"
        "> 复制到任意项目根目录即可使用。能由脚本/测试/linter 机械强制的规矩不写进文档，这里只留程序替代不了的红线与关键命令入口。\n\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与临时文件**：只改当前目标范围，不做目标外重构；调整他人存量旧逻辑留回退线索，自写新代码保持干净不留废弃注释。临时文件依次放宿主指定的会话临时目录、`%TEMP%/ai-scratch/<项目名>/`（POSIX `/tmp/ai-scratch/<项目名>/`），仅沙箱禁止仓外写入时用仓内 `.ai-scratch/`（不为此改 `.gitignore`）；收尾只删本会话自建的临时项（不算第 4 条的不可逆删除，严禁整根或通配删除 `ai-scratch` 与 `%TEMP%`），并用 `git status --short` 确认无杂文件。\n"
        "4. **不可逆与外部副作用先确认**：涉及不可逆删除、改动共享/线上环境配置、或执行会产生外部业务副作用的脚本/任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动**：看工作区改动或跨模型复审统一用 `python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`（只读、12 KB 封顶，只确认范围时加 `--stat`），禁裸跑全量 `git diff` 或盲读超大文件；仅在多模型评审/接力时按需读 `<fl-ai-universal>/multi-agent.md`。\n"
        "6. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n",
    ),
    (
        "501c7f0",
        True,
        True,
        True,
        "# AGENTS.md（全领域通用极简模板）\n\n"
        "> 复制到任意项目根目录即可使用。能由脚本/测试/linter 机械强制的规矩不写进文档，这里只留程序替代不了的红线与关键命令入口。\n\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与临时文件**：只改当前目标范围，不做目标外重构；调整他人存量旧逻辑留回退线索，自写新代码保持干净不留废弃注释。临时文件依次放宿主指定的会话临时目录、`%TEMP%/ai-scratch/<项目名>/`（POSIX `/tmp/ai-scratch/<项目名>/`），仅沙箱禁止仓外写入时用仓内 `.ai-scratch/`（不为此改 `.gitignore`）；收尾只删本会话自建的临时项（不算第 4 条的不可逆删除，严禁整根或通配删除 `ai-scratch` 与 `%TEMP%`），并用 `git status --short` 确认无杂文件。\n"
        "4. **动手前复述与先确认**：中大型改动先用自己的话复述（≤5 行）问题、目标、前提与不做范围，涉及数据/状态再列状态流转与 3 条底线，已获批准不再追问；涉及不可逆删除、改动共享/线上环境配置、或执行会产生外部业务副作用的脚本/任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动**：看工作区改动或跨模型复审统一用 `python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`（只读、12 KB 封顶，只确认范围时加 `--stat`），禁裸跑全量 `git diff` 或盲读超大文件；仅在多模型评审/接力时按需读 `<fl-ai-universal>/multi-agent.md`。\n"
        "6. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n",
    ),
    (
        "aad18f0",
        True,
        True,
        True,
        "# AGENTS.md\n\n"
        "> 能由脚本、测试、linter 强制的规矩不写进来，这里只留程序替代不了的红线与命令入口。\n\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与临时文件**：只改当前目标范围，不做目标外重构；调整他人存量旧逻辑留回退线索，自写新代码保持干净不留废弃注释。临时文件依次放宿主指定的会话临时目录、系统临时目录下的 `ai-scratch/<项目名>/`，仅沙箱禁止仓外写入时用仓内 `.ai-scratch/`，不为此改 `.gitignore`；收尾只删本会话自建的临时项，无需按第 4 条确认，严禁整根或通配删除 `ai-scratch` 与系统临时目录，并用 `git status --short` 确认无杂文件。\n"
        "4. **动手前复述与先确认**：中大型改动先用自己的话在 5 行内复述问题、目标、前提与不做范围，涉及数据/状态再列状态流转与 3 条底线，已获批准不再追问；不可逆删除、改共享或线上环境配置、执行有外部业务副作用的脚本或任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动**：看工作区改动或跨模型复审统一用 `python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`，只确认范围时加 `--stat`；禁裸跑全量 `git diff` 或盲读超大文件；仅在多模型评审或接力时按需读 `<fl-ai-universal>/multi-agent.md`。\n"
        "6. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n",
    ),
    (
        "13f494b", True, True, True,
        "# AGENTS.md\n"
        "\n"
        "> 能由脚本、测试、linter 强制的规矩不写进来，这里保留判断原则、行为底线和命令入口。\n"
        "\n"
        "**能力与成本权衡**：先在授权范围内把任务做对，再降低完成整件事的成本。证据不够就继续读和验。发现问题或有更好方案时，开工前会影响做法的先列出供评估，开工后先做完能做的，再随汇报说明理由。编写或维护文档、规则、提示词、Skill 和自动化流程时，先保证目标读者能正确理解、独立判断、执行和验证，再减少冗余。改动关键指引时，用实际场景或典型反例核对，不为篇幅或格式省掉必要的条件、例外或证据。\n"
        "\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与临时文件**：只改当前目标范围，不做目标外重构；调整他人存量旧逻辑留回退线索，自写新代码保持干净不留废弃注释。临时文件依次放宿主指定的会话临时目录、系统临时目录下的 `ai-scratch/<项目名>/`，仅沙箱禁止仓外写入时用仓内 `.ai-scratch/`，不为此改 `.gitignore`；收尾只删本会话自建的临时项，无需按第 4 条确认，严禁整根或通配删除 `ai-scratch` 与系统临时目录，并用 `git status --short` 确认无杂文件。\n"
        "4. **动手前复述与先确认**：中大型改动先用自己的话在 5 行内复述问题、目标、前提与不做范围，涉及数据/状态再列状态流转与 3 条底线，已获批准不再追问；不可逆删除、改共享或线上环境配置、执行有外部业务副作用的脚本或任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动**：看工作区改动或跨模型复审统一用 `python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`，只确认范围时加 `--stat`；禁裸跑全量 `git diff` 或盲读超大文件；仅在多模型评审或接力时按需读 `<fl-ai-universal>/multi-agent.md`。\n"
        "6. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n"
    ),
    (
        "b5833ae", True, True, True,
        "# AGENTS.md\n"
        "\n"
        "> 能由脚本、测试、linter 强制的规矩不写进来，这里保留判断原则、行为底线和命令入口。\n"
        "\n"
        "**能力与成本权衡**：先在授权范围内把任务做对，再降低完成整件事的成本。证据不够就继续读和验。发现问题或有更好方案时，开工前会影响做法的先列出供评估，开工后先做完能做的，再随汇报说明理由。编写或维护文档、规则、提示词、Skill 和自动化流程时，先保证目标读者能正确理解、独立判断、执行和验证，再减少冗余。改动关键指引时，用实际场景或典型反例核对，不为篇幅或格式省掉必要的条件、例外或证据。\n"
        "\n"
        "1. **Git 边界**：默认不执行 `git commit`、`git push`、切分支或 `git add .`，仅汇报改动文件清单，由负责人验收后自行暂存与提交。\n"
        "2. **实跑举证**：未真实执行构建、校验或测试不得宣称“已完成/已通过”，结论须附具体命令与真实输出。\n"
        "3. **改动克制与临时文件**：只改当前目标范围，不做目标外重构；调整他人存量旧逻辑留回退线索，自写新代码保持干净不留废弃注释。临时文件依次放宿主指定的会话临时目录、系统临时目录下的 `ai-scratch/<项目名>/`，仅沙箱禁止仓外写入时用仓内 `.ai-scratch/`，不为此改 `.gitignore`；收尾只删本会话自建的临时项，无需按第 4 条确认，严禁整根或通配删除 `ai-scratch` 与系统临时目录，并用 `git status --short` 确认无杂文件。\n"
        "4. **动手前复述与先确认**：中大型改动先用自己的话在 5 行内复述问题、目标、前提与不做范围，涉及数据/状态再列状态流转与 3 条底线，已获批准不再追问；不可逆删除、改共享或线上环境配置、执行有外部业务副作用的脚本或任务前，先列出影响范围并获确认。\n"
        "5. **省上下文看改动**：查看改动用`python -X utf8 <fl-ai-universal>/scripts/safe_diff.py --repo .`（占位符换成本机仓路径），看范围加 `--stat`。缺脚本先看 `git status --short`，逐文件核对工作区和暂存区。禁裸跑全量 `git diff` 或盲读大文件。仅多模型联调按需读 `<fl-ai-universal>/multi-agent.md`。\n"
        "6. **本项目构建与测试命令**：`<按当前项目替换为真实构建 / 单测 / lint 命令>`\n"
    ),
)

HISTORICAL_HANDOFF_SUFFIX_STYLES = ("da287a5", "aad18f0")

# Retired human-sync-gate skill (folded into AGENTS.md): LF-normalized SHA-256 of every official
# release, frozen so upgrades and uninstalls can still clean up official copies without the source file.
RETIRED_SKILL_LF_SHA256 = frozenset(
    {
        "1320f315ab7a27729cc304e61cfadf13f6223408586f3f1c624de0eec7b8fa9e",  # legacy auto-popup
        "e07fe2484ed683c87531baac138c33e10c71c73a97d5f5da379750d225992510",  # non-blocking, pre Gate 1 recap
        "8a74507a377741d109210a2229977b4d33fc650edc7db1685f54c88badb1d5f3",  # final release
    }
)
RETIRED_SKILL_PROJECT_REL = Path(".agents") / "skills" / "human-sync-gate" / "SKILL.md"

GLOBAL_TOOL_ORDER = ("antigravity", "codex", "claude", "gemini")
ANTIGRAVITY_PLUGIN_REL_DIR = Path(".gemini") / "config" / "plugins" / REPO_NAME
ANTIGRAVITY_NESTED_MANIFEST_RELS = (
    Path(".antigravity-plugin") / "plugin.json",
    Path(".gemini-plugin") / "plugin.json",
)
# Frozen: installed manifests are matched by exact dict equality, so changing any field
# would turn every existing install into an unmanaged conflict.
ANTIGRAVITY_PLUGIN_DISPLAY_NAME = "FL AI Universal"
ANTIGRAVITY_PLUGIN_DESCRIPTION = (
    "Minimal universal AI guardrails: 6 core behavior rules, context-safe diff workflow, "
    "and optional non-blocking human-sync-gate skill."
)
ANTIGRAVITY_PLUGIN_VERSION = "1.0.0"


@dataclass
class Action:
    op: str  # CREATE | APPEND | UPDATE | SKIP | REMOVE | RETIRED-FOUND
    path: str
    detail: str


@dataclass(frozen=True)
class GlobalToolSpec:
    tool_id: str
    display_name: str
    detect_rel_dir: Path
    mode: str  # "antigravity_plugin" | "managed_file"
    rules_rel_path: Path
    skill_rel_path: Path | None  # retired human-sync-gate skill location (cleanup only)
    plugin_rel_dir: Path | None = None


GLOBAL_TOOL_SPECS: dict[str, GlobalToolSpec] = {
    "antigravity": GlobalToolSpec(
        tool_id="antigravity",
        display_name="Antigravity",
        detect_rel_dir=Path(".gemini") / "config",
        mode="antigravity_plugin",
        rules_rel_path=ANTIGRAVITY_PLUGIN_REL_DIR / "rules" / "AGENTS.md",
        skill_rel_path=ANTIGRAVITY_PLUGIN_REL_DIR / "skills" / "human-sync-gate" / "SKILL.md",
        plugin_rel_dir=ANTIGRAVITY_PLUGIN_REL_DIR,
    ),
    "codex": GlobalToolSpec(
        tool_id="codex",
        display_name="Codex",
        detect_rel_dir=Path(".codex"),
        mode="managed_file",
        rules_rel_path=Path(".codex") / "AGENTS.md",
        skill_rel_path=Path(".codex") / "skills" / "human-sync-gate" / "SKILL.md",
    ),
    "claude": GlobalToolSpec(
        tool_id="claude",
        display_name="Claude Code",
        detect_rel_dir=Path(".claude"),
        mode="managed_file",
        rules_rel_path=Path(".claude") / "CLAUDE.md",
        skill_rel_path=Path(".claude") / "skills" / "human-sync-gate" / "SKILL.md",
    ),
    "gemini": GlobalToolSpec(
        tool_id="gemini",
        display_name="Gemini CLI",
        detect_rel_dir=Path(".gemini"),
        mode="managed_file",
        rules_rel_path=Path(".gemini") / "GEMINI.md",
        skill_rel_path=None,
    ),
}


def _format_cmd_path(path_str: str) -> str:
    """Wrap path in double quotes when it contains whitespace or quotes."""
    if any(ch in path_str for ch in (" ", "\t", '"')):
        escaped = path_str.replace('"', '\\"')
        return f'"{escaped}"'
    return path_str


def _lf_sha256(raw: bytes) -> str:
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _norm_path(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _is_within_dir(base: Path, candidate: Path) -> bool:
    base_norm = _norm_path(base)
    cand_norm = _norm_path(candidate)
    try:
        return os.path.commonpath([base_norm, cand_norm]) == base_norm
    except ValueError:
        return False


def _validate_rel_path(
    base_root: Path,
    rel_path: Path,
    *,
    boundary_label: str = "project",
    expect_file: bool = True,
) -> Path:
    """Validate every prefix component stays inside base_root without traversing symlinks/junctions."""
    root_resolved = base_root.resolve()
    parts = rel_path.parts
    for idx in range(len(parts)):
        cur = root_resolved.joinpath(*parts[: idx + 1])
        is_leaf = idx == len(parts) - 1
        try:
            st = os.stat(cur, follow_symlinks=False)
        except FileNotFoundError:
            break
        except OSError as exc:
            raise ValueError(f"Cannot inspect {boundary_label} path {cur}: {exc}") from exc

        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"Refusing to access symlink inside {boundary_label} boundary: {cur}")
        attrs = getattr(st, "st_file_attributes", 0) or 0
        reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
        if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) or reparse_tag in (
            IO_REPARSE_TAG_MOUNT_POINT,
            IO_REPARSE_TAG_SYMLINK,
        ):
            raise ValueError(f"Refusing to access link/junction inside {boundary_label} boundary: {cur}")

        try:
            resolved = cur.resolve()
        except OSError as exc:
            raise ValueError(f"Cannot resolve {boundary_label} path {cur}: {exc}") from exc
        if not _is_within_dir(root_resolved, resolved):
            raise ValueError(
                f"Refusing path escaping {boundary_label} boundary ({root_resolved}): {cur} -> {resolved}"
            )

        if not is_leaf:
            if not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"Expected directory along {boundary_label} path, found non-directory: {cur}")
        elif expect_file:
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Expected regular file at {boundary_label} path, found non-file: {cur}")
        elif not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"Expected directory at {boundary_label} path, found non-directory: {cur}")

    return root_resolved / rel_path


def _validate_project_rel_path(project_root: Path, rel_path: Path, *, expect_file: bool = True) -> Path:
    return _validate_rel_path(project_root, rel_path, boundary_label="project", expect_file=expect_file)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _mode_from_source_ref(source_ref: str) -> str:
    return "portable" if source_ref == f"<{REPO_NAME}>" else "local"


def _split_bom(text: str) -> tuple[str, str]:
    if text.startswith(UTF8_BOM):
        return UTF8_BOM, text[1:]
    return "", text


def _detect_span_eol(span_text: str, fallback_text: str = "") -> str:
    if "\r\n" in span_text:
        return "\r\n"
    if "\n" in span_text:
        return "\n"
    if "\r\n" in fallback_text and "\n" not in fallback_text.replace("\r\n", ""):
        return "\r\n"
    return "\n"


def _apply_eol(lf_text: str, eol: str) -> str:
    return lf_text.replace("\n", "\r\n") if eol == "\r\n" else lf_text


def _compute_block_sha256(scope: str, mode: str, body_lf: str) -> str:
    """128-bit truncated SHA-256 change-detector binding scope, mode, and exact LF body."""
    payload = f"{scope}|{mode}\n{body_lf}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _compute_skill_fm_sha256(frontmatter_lf: str) -> str:
    """128-bit truncated SHA-256 change-detector for a SKILL.md YAML frontmatter block."""
    payload = f"skill-fm\n{frontmatter_lf}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _wrap_managed_block(
    scope: str,
    mode: str,
    stamp: str,
    body_lf: str,
    *,
    fm_sha256: str | None = None,
) -> str:
    if not body_lf.endswith("\n"):
        body_lf = body_lf + "\n"
    digest = _compute_block_sha256(scope, mode, body_lf)
    header = (
        f"<!-- fl-ai-universal:start | scope: {scope} | source: {REPO_NAME} | "
        f"mode: {mode} | date: {stamp} | sha256: {digest}"
    )
    if fm_sha256 is not None:
        header += f" | fm_sha256: {fm_sha256}"
    header += " -->"
    return f"{header}\n{body_lf}<!-- fl-ai-universal:end -->"


def _render_template_paths(template_lf: str, source_ref: str, *, format_cmd: bool = True) -> str:
    if format_cmd:
        safe_diff_ref = _format_cmd_path(f"{source_ref}/scripts/safe_diff.py")
        multi_agent_ref = _format_cmd_path(f"{source_ref}/multi-agent.md")
        rendered = template_lf.replace("<fl-ai-universal>/scripts/safe_diff.py", safe_diff_ref)
        rendered = rendered.replace("<fl-ai-universal>/multi-agent.md", multi_agent_ref)
        return rendered.replace("<fl-ai-universal>", source_ref)
    return template_lf.replace("<fl-ai-universal>", source_ref)


def _split_template_at_rule6(template_text: str) -> tuple[str, str]:
    lf = template_text.replace("\r\n", "\n")
    marker = f"\n{RULE6_PREFIX}"
    idx = lf.find(marker)
    if idx == -1:
        raise ValueError(f"Template missing '{RULE6_PREFIX}' boundary.")
    return lf[: idx + 1], lf[idx + 1 :].rstrip("\n")


def build_project_full_managed_block(template_text: str, source_ref: str, stamp: str) -> str:
    prefix_lf, _ = _split_template_at_rule6(template_text)
    rendered_prefix = _render_template_paths(prefix_lf, source_ref, format_cmd=True)
    rendered_prefix = _local_commands(rendered_prefix, source_ref)
    return _wrap_managed_block("project-full", _mode_from_source_ref(source_ref), stamp, rendered_prefix)


def build_full_agents_content(template_text: str, source_ref: str, stamp: str) -> str:
    _, rest_lf = _split_template_at_rule6(template_text)
    managed_prefix = build_project_full_managed_block(template_text, source_ref, stamp)
    return (
        f"{managed_prefix}\n"
        f"{rest_lf}\n\n"
        f"<!-- fl-ai-universal:full | source: {REPO_NAME} | date: {stamp} -->\n"
    )


def _local_commands(text: str, source_ref: str) -> str:
    # A portable project's interpreter can differ between team members.
    if source_ref == f"<{REPO_NAME}>":
        return text.replace("（占位符换成本机仓路径）", "（替换占位符，缺 python 用 python3）")
    return text.replace("`python -X utf8 ", f"`{python_command()} -X utf8 ")


def build_append_agents_block(source_ref: str, stamp: str, *, template_text: str) -> str:
    # Use the caller's template snapshot, including for portable installs and updates.
    managed, _ = _split_template_at_rule6(template_text)
    intro, _, _ = managed.partition("\n1. ")
    paragraphs = [p.strip() for p in intro.split("\n\n") if p.startswith(PRINCIPLE_PREFIX)]
    if len(paragraphs) != 1 or managed.count(PRINCIPLE_PREFIX) != 1 or paragraphs[0] == PRINCIPLE_PREFIX:
        raise ValueError(f"Expected one '{PRINCIPLE_PREFIX}' paragraph before rule 1")
    principle = paragraphs[0]
    safe_diff_ref = _format_cmd_path(f"{source_ref}/scripts/safe_diff.py")
    multi_agent_ref = _format_cmd_path(f"{source_ref}/multi-agent.md")
    body_lf = (
        "---\n\n"
        f"## {REPO_NAME} 接入补充（{stamp} · 来自 {REPO_NAME}）\n\n"
        f"{principle}\n\n"
        f"1. **省上下文看改动**：查看改动用`python -X utf8 {safe_diff_ref} --repo .`（占位符换成本机仓路径），看范围加 `--stat`。"
        "缺脚本且 Git 可用时先看 `git status --short`，逐文件核对工作区和暂存区。无 Git 时按清单和可用基线核对。禁裸跑全量 `git diff` 或盲读大文件。\n"
        f"2. **多模型协同联调**：仅联调时按需读 `{multi_agent_ref}`。\n"
    )
    return _wrap_managed_block("project", _mode_from_source_ref(source_ref), stamp, _local_commands(body_lf, source_ref))


def build_global_rules_body(
    template_text: str,
    source_ref: str,
    *,
    handoff_dir: str | None = None,
    handoff_style: str | None = None,
) -> str:
    """Derive global user-level rules from AGENTS.md with project-overrides-global precedence."""
    safe_diff_ref = _format_cmd_path(f"{source_ref}/scripts/safe_diff.py")
    multi_agent_ref = _format_cmd_path(f"{source_ref}/multi-agent.md")
    handoff_script_ref = _format_cmd_path(f"{source_ref}/scripts/handoff.py")
    lines: list[str] = []
    for raw_line in template_text.splitlines():
        if raw_line.startswith("# ") or raw_line.startswith("> "):
            continue
        if raw_line.startswith(RULE6_PREFIX):
            # Legacy renderers pass an explicit style for byte-exact recognition.
            if handoff_style is None:
                lines.append(
                    "6. **项目规则优先**：遵循项目 `AGENTS.md` 或 `README.md`。"
                    "获取、装卸或更新 `fl-ai-universal`，核对 origin，仓址不明先问。在开发仓拉取后重读并遵循其 `AI_SETUP.md`。检查生效按工具仓该手册特例。"
                )
                continue
            lines.append(
                "6. **项目规则优先**：具体项目的构建/测试命令及特殊协作流程以项目内 `AGENTS.md` 或 `README.md` 为准；"
                "若项目明确约定与本全局底线冲突，以项目规则为准。"
            )
            continue
        line = raw_line.replace("<fl-ai-universal>/scripts/safe_diff.py", safe_diff_ref)
        if handoff_style is None and source_ref != f"<{REPO_NAME}>":
            line = line.replace("（占位符换成本机仓路径）", "")
        line = line.replace("<fl-ai-universal>/multi-agent.md", multi_agent_ref)
        line = line.replace("<fl-ai-universal>", source_ref)
        if handoff_dir and raw_line.startswith("5. "):
            handoff_dir_ref = _format_cmd_path(handoff_dir)
            if handoff_style == "da287a5":
                suffix = (
                    f"；本机仓外交接目录：`{handoff_dir_ref}`"
                    f"（仅明确交接/评审时通过 `python -X utf8 {handoff_script_ref}` 读写，日常不碰）。"
                )
            else:
                suffix = (
                    f"；本机仓外交接目录 `{handoff_dir_ref}`，"
                    f"仅明确交接或评审时用 `python -X utf8 {handoff_script_ref}` 读写，日常不碰。"
                )
            line = (line[:-1] + suffix) if line.endswith("。") else (line + suffix)
        lines.append(line)
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    body = "\n".join(lines)
    return _local_commands(body, source_ref) if handoff_style is None else body


def build_global_plugin_managed_block(
    template_text: str,
    source_ref: str,
    stamp: str,
    *,
    handoff_dir: str | None = None,
) -> str:
    body = build_global_rules_body(template_text, source_ref, handoff_dir=handoff_dir)
    inner_lf = f"# {REPO_NAME} 全局通用底线\n\n{body}\n"
    return _wrap_managed_block("global", _mode_from_source_ref(source_ref), stamp, inner_lf)


def build_global_plugin_agents_content(
    template_text: str,
    source_ref: str,
    stamp: str,
    *,
    handoff_dir: str | None = None,
) -> str:
    return build_global_plugin_managed_block(template_text, source_ref, stamp, handoff_dir=handoff_dir) + "\n"


def build_global_managed_block(
    template_text: str,
    source_ref: str,
    stamp: str,
    *,
    handoff_dir: str | None = None,
) -> str:
    body = build_global_rules_body(template_text, source_ref, handoff_dir=handoff_dir)
    inner_lf = f"## {REPO_NAME} 全局通用底线（{stamp} · 来自 {REPO_NAME}）\n\n{body}\n"
    return _wrap_managed_block("global", _mode_from_source_ref(source_ref), stamp, inner_lf)


def build_managed_skill_content(
    frontmatter_lf: str,
    body_lf: str,
    *,
    mode: str = "local",
    stamp: str,
    fm_sha256_override: str | None = None,
) -> str:
    """Build a managed SKILL.md with YAML frontmatter on line 1 and dual-fingerprint managed body."""
    fm_clean = frontmatter_lf.replace("\r\n", "\n").rstrip("\n")
    fm_digest = fm_sha256_override if fm_sha256_override is not None else _compute_skill_fm_sha256(fm_clean)
    body_block = _wrap_managed_block("skill", mode, stamp, body_lf.replace("\r\n", "\n"), fm_sha256=fm_digest)
    return f"{fm_clean}\n\n{body_block}\n"


def _official_antigravity_manifest_dict() -> dict[str, str]:
    return {
        "name": REPO_NAME,
        "displayName": ANTIGRAVITY_PLUGIN_DISPLAY_NAME,
        "description": ANTIGRAVITY_PLUGIN_DESCRIPTION,
        "version": ANTIGRAVITY_PLUGIN_VERSION,
    }


def build_antigravity_plugin_json() -> str:
    return json.dumps(_official_antigravity_manifest_dict(), ensure_ascii=False, indent=2) + "\n"


@dataclass(frozen=True)
class ParsedStartHeader:
    scope: str
    source: str | None
    mode: str | None
    date_str: str | None
    sha256: str | None
    fm_sha256: str | None
    is_legacy: bool
    error: str | None


@dataclass(frozen=True)
class ManagedBlockSpan:
    start: int
    body_start: int
    body_end: int
    end_no_eol: int
    end_with_eol: int
    start_line: int
    end_line: int
    is_global: bool
    header: ParsedStartHeader


@dataclass(frozen=True)
class BlockVerification:
    ok: bool
    mode: str | None
    is_legacy: bool
    detail: str


@dataclass(frozen=True)
class LegacyFullMatch:
    kind: str  # "whole" | "prefix"
    mode: str
    prefix_end_offset: int
    date_str: str | None


class StalePlanError(RuntimeError):
    """Raised when live target bytes or existence changed between preview and in-lock execution."""


def _parse_start_header(line_no_eol: str) -> ParsedStartHeader:
    """Strictly parse a managed block start header; unknown fields or notes on known scopes become errors."""
    m = MANAGED_START_INNER_RE.match(line_no_eol)
    if m is None:
        return ParsedStartHeader("__invalid__", None, None, None, None, None, False, "Malformed fl-ai-universal start marker")

    raw_segments = m.group(1).split("|")
    fields: dict[str, str] = {}
    parse_error: str | None = None
    for seg in raw_segments:
        token = seg.strip()
        if not token or ":" not in token:
            parse_error = f"Malformed header segment '{token}'"
            break
        key_raw, val_raw = token.split(":", 1)
        key = key_raw.strip()
        val = val_raw.strip()
        if not HEADER_KEY_RE.match(key) or not val:
            parse_error = f"Invalid header field '{token}'"
            break
        if key in fields:
            parse_error = f"Duplicate header field '{key}'"
            break
        fields[key] = val

    raw_scope = fields.get("scope")
    if raw_scope is None and parse_error is not None and GLOBAL_SCOPE_RE.search(line_no_eol):
        raw_scope = "global"
    inferred_scope = raw_scope if raw_scope is not None else "project"

    # Foreign/custom scopes (e.g. scope: global-example) are not managed by fl-ai-universal.
    if raw_scope is not None and raw_scope not in KNOWN_MANAGED_SCOPES:
        return ParsedStartHeader(raw_scope, fields.get("source"), fields.get("mode"), fields.get("date"), fields.get("sha256"), fields.get("fm_sha256"), False, None)

    if parse_error is not None:
        return ParsedStartHeader(inferred_scope, fields.get("source"), fields.get("mode"), fields.get("date"), fields.get("sha256"), fields.get("fm_sha256"), False, parse_error)

    source = fields.get("source")
    mode = fields.get("mode")
    date_str = fields.get("date")
    sha256_val = fields.get("sha256")
    fm_sha256_val = fields.get("fm_sha256")

    if sha256_val is not None:
        allowed_keys = {"scope", "source", "mode", "date", "sha256"}
        if inferred_scope == "skill":
            allowed_keys.add("fm_sha256")
        unknown = set(fields.keys()) - allowed_keys
        if unknown:
            err = f"Unknown header field(s): {', '.join(sorted(unknown))}"
        elif raw_scope is None:
            err = "Missing required 'scope' field in fingerprinted managed block"
        elif source != REPO_NAME:
            err = f"Unexpected source '{source}'"
        elif mode not in VALID_MODES:
            err = f"Invalid mode '{mode}'"
        elif not date_str or not DATE_VALUE_RE.match(date_str):
            err = f"Invalid date '{date_str}'"
        elif not HEX32_RE.match(sha256_val):
            err = "Invalid sha256 fingerprint format"
        elif fm_sha256_val is not None and not HEX32_RE.match(fm_sha256_val):
            err = "Invalid fm_sha256 fingerprint format"
        else:
            err = None
        return ParsedStartHeader(inferred_scope, source, mode, date_str, sha256_val, fm_sha256_val, False, err)

    # Legacy header without sha256: allow ONLY the exact historical shapes.
    key_set = set(fields.keys())
    if inferred_scope == "global" and key_set == {"scope", "source", "date"} and source == REPO_NAME and date_str and DATE_VALUE_RE.match(date_str):
        return ParsedStartHeader("global", source, None, date_str, None, None, True, None)
    if inferred_scope == "project" and raw_scope is None and key_set == {"source", "date"} and source == REPO_NAME and date_str and DATE_VALUE_RE.match(date_str):
        return ParsedStartHeader("project", source, None, date_str, None, None, True, None)
    return ParsedStartHeader(inferred_scope, source, mode, date_str, None, None, True, "Invalid or modified managed block header")


def _read_utf8_strict(path: Path, label: str) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{label} is not valid UTF-8 ({path}): {exc}. Aborted before any writes to prevent partial changes."
        ) from exc


def _iter_lines_outside_fences(raw_text: str) -> tuple[list[tuple[int, int, str, str]], str | None]:
    """Yield (lineno, offset_in_raw_text, chunk, line_no_eol) for every line outside fenced code blocks."""
    bom, body = _split_bom(raw_text)
    pos = len(bom)
    fence_char: str | None = None
    fence_len = 0
    fence_open_line = 0
    out: list[tuple[int, int, str, str]] = []

    for lineno, chunk in enumerate(body.splitlines(keepends=True), start=1):
        line_no_eol = chunk.rstrip("\r\n")
        if fence_char is not None:
            stripped = line_no_eol.lstrip(" ")
            leading_spaces = len(line_no_eol) - len(stripped)
            if (
                leading_spaces <= 3
                and stripped.startswith(fence_char * fence_len)
                and stripped.strip(fence_char).strip(" \t") == ""
            ):
                fence_char = None
                fence_len = 0
                fence_open_line = 0
            pos += len(chunk)
            continue

        m_fence = FENCE_OPEN_RE.match(line_no_eol)
        if m_fence is not None:
            marker, info = m_fence.group(1), m_fence.group(2)
            if marker[0] == "~" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                fence_open_line = lineno
                pos += len(chunk)
                continue

        out.append((lineno, pos, chunk, line_no_eol))
        pos += len(chunk)

    if fence_char is not None:
        return [], f"Unclosed fenced code block starting at line {fence_open_line}"
    return out, None


def _parse_managed_blocks(raw_text: str) -> tuple[list[ManagedBlockSpan], str | None]:
    """Parse standalone, properly paired, non-nested managed blocks outside fenced code blocks."""
    lines, fence_err = _iter_lines_outside_fences(raw_text)
    if fence_err is not None:
        return [], fence_err

    spans: list[ManagedBlockSpan] = []
    open_start: int | None = None
    open_body_start = 0
    open_line = 0
    open_header: ParsedStartHeader | None = None

    for lineno, pos, chunk, line_no_eol in lines:
        if MANAGED_START_LINE_RE.match(line_no_eol):
            if open_start is not None:
                return [], f"Nested fl-ai-universal start marker at line {lineno} (unclosed start at line {open_line})"
            open_start = pos
            open_body_start = pos + len(chunk)
            open_line = lineno
            open_header = _parse_start_header(line_no_eol)
        elif MANAGED_END_LINE_RE.match(line_no_eol):
            if open_start is None or open_header is None:
                return [], f"Unmatched fl-ai-universal end marker at line {lineno}"
            spans.append(
                ManagedBlockSpan(
                    start=open_start,
                    body_start=open_body_start,
                    body_end=pos,
                    end_no_eol=pos + len(line_no_eol),
                    end_with_eol=pos + len(chunk),
                    start_line=open_line,
                    end_line=lineno,
                    is_global=(open_header.scope == "global"),
                    header=open_header,
                )
            )
            open_start = None
            open_body_start = 0
            open_line = 0
            open_header = None
        elif MANAGED_END_LOOSE_RE.match(line_no_eol):
            return [], f"Invalid fl-ai-universal end marker at line {lineno}"

    if open_start is not None:
        return [], f"Unclosed fl-ai-universal start marker at line {open_line}"
    return spans, None


def _find_standalone_full_markers(raw_text: str) -> tuple[list[tuple[int, str | None, str | None, bool]], str | None]:
    """Return list of (offset, scope_or_None, date_or_None, is_strict_valid) for standalone full markers outside fences."""
    lines, err = _iter_lines_outside_fences(raw_text)
    if err is not None:
        return [], err
    markers: list[tuple[int, str | None, str | None, bool]] = []
    for _, pos, _, line_no_eol in lines:
        if FULL_MARKER_LINE_RE.match(line_no_eol):
            m = FULL_MARKER_STRICT_RE.match(line_no_eol)
            if m is not None:
                markers.append((pos, m.group(1), m.group(2), True))
            else:
                markers.append((pos, None, None, False))
    return markers, None


def _check_mode_coherence(scope: str, mode: str, body_lf: str) -> bool:
    """Verify header mode agrees with path placeholders in body."""
    if scope not in ("global", "project", "project-full"):
        return True
    has_portable_safe = "<fl-ai-universal>/scripts/safe_diff.py" in body_lf
    has_portable_ma = "<fl-ai-universal>/multi-agent.md" in body_lf
    if mode == "portable":
        return has_portable_safe and has_portable_ma
    return (not has_portable_safe) and (not has_portable_ma)


def _render_legacy_append_v1(source_ref: str, stamp: str) -> str:
    return (
        f"<!-- fl-ai-universal:start | source: {REPO_NAME} | date: {stamp} -->\n"
        "---\n\n"
        f"## {REPO_NAME} 接入补充（{stamp} · 来自 {REPO_NAME}）\n\n"
        f"1. **省上下文看改动**：查看当前工作区改动或跨模型复审统一执行 "
        f"`python -X utf8 {source_ref}/scripts/safe_diff.py --repo .`"
        "（只读不碰暂存区、12 KB 硬封顶，防超大文件与噪声爆上下文）。\n"
        f"2. **多模型协同联调（按需读取）**：仅进入多模型评审/编码接力时按需读取 "
        f"`{source_ref}/multi-agent.md`（日常单模型小改不预读）。\n"
        "3. **人脑防黑盒双路口**：非微小改动开工前先给 ≤30 行纯人话契约卡并点选拍板，"
        "封单前弹 1～2 道一键防盲区场景题（详见本项目 `.agents/skills/human-sync-gate/SKILL.md`）。\n"
        "<!-- fl-ai-universal:end -->"
    )


def _render_legacy_append_v2(source_ref: str, stamp: str) -> str:
    safe_diff_ref = _format_cmd_path(f"{source_ref}/scripts/safe_diff.py")
    multi_agent_ref = _format_cmd_path(f"{source_ref}/multi-agent.md")
    return (
        f"<!-- fl-ai-universal:start | source: {REPO_NAME} | date: {stamp} -->\n"
        "---\n\n"
        f"## {REPO_NAME} 接入补充（{stamp} · 来自 {REPO_NAME}）\n\n"
        f"1. **省上下文看改动**：查看当前工作区改动或跨模型复审统一执行 "
        f"`python -X utf8 {safe_diff_ref} --repo .`"
        "（严格只读不碰暂存区、12 KB 字节硬封顶；非 Git 目录自动降级为只读最近修改清单，坏仓报错不误判 Clean）。\n"
        f"2. **多模型协同联调（按需读取）**：仅进入多模型评审/编码接力时按需读取 "
        f"`{multi_agent_ref}`（日常单模型小改不预读）。\n"
        "<!-- fl-ai-universal:end -->"
    )


def _render_legacy_global_block(
    template_lf: str,
    source_ref: str,
    stamp: str,
    *,
    handoff_dir: str | None,
    handoff_style: str,
) -> str:
    body = build_global_rules_body(template_lf, source_ref, handoff_dir=handoff_dir, handoff_style=handoff_style)
    return (
        f"<!-- fl-ai-universal:start | scope: global | source: {REPO_NAME} | date: {stamp} -->\n"
        f"## {REPO_NAME} 全局通用底线（{stamp} · 来自 {REPO_NAME}）\n\n"
        f"{body}\n"
        "<!-- fl-ai-universal:end -->"
    )


def _render_legacy_global_plugin_full(
    template_lf: str,
    source_ref: str,
    stamp: str,
    *,
    handoff_dir: str | None,
    handoff_style: str,
) -> str:
    body = build_global_rules_body(template_lf, source_ref, handoff_dir=handoff_dir, handoff_style=handoff_style)
    return (
        f"# {REPO_NAME} 全局通用底线\n\n"
        f"{body}\n\n"
        f"<!-- fl-ai-universal:full | scope: global | source: {REPO_NAME} | date: {stamp} -->\n"
    )


def _render_legacy_project_full(
    template_lf: str,
    source_ref: str,
    stamp: str,
    *,
    format_cmd: bool,
) -> str:
    body = _render_template_paths(template_lf, source_ref, format_cmd=format_cmd).rstrip("\r\n")
    return f"{body}\n\n<!-- fl-ai-universal:full | source: {REPO_NAME} | date: {stamp} -->\n"


def _candidate_template_entries(current_template_text: str) -> list[tuple[bool, bool, bool, str]]:
    """Return (supports_global, has_rule6_split, uses_format_cmd_path, template_lf) including current template."""
    cur_lf = current_template_text.replace("\r\n", "\n")
    entries: list[tuple[bool, bool, bool, str]] = [
        (sup_g, has_r6, fmt_cmd, tmpl) for _, sup_g, has_r6, fmt_cmd, tmpl in HISTORICAL_TEMPLATES
    ]
    if not any(tmpl == cur_lf for _, _, _, tmpl in entries):
        entries.append((True, f"\n{RULE6_PREFIX}" in cur_lf, True, cur_lf))
    return entries


def _verify_legacy_project_append_block(
    span: ManagedBlockSpan,
    raw_text: str,
    current_repo_posix: str,
) -> BlockVerification:
    if not span.header.is_legacy or span.header.error is not None or span.header.scope != "project" or not span.header.date_str:
        return BlockVerification(False, None, True, span.header.error or "Invalid legacy project managed block header")
    actual_lf = raw_text[span.start : span.end_no_eol].replace("\r\n", "\n")
    date_str = span.header.date_str
    matched_modes: set[str] = set()
    for mode, source_ref in (("local", current_repo_posix), ("portable", f"<{REPO_NAME}>")):
        if actual_lf == _render_legacy_append_v1(source_ref, date_str) or actual_lf == _render_legacy_append_v2(source_ref, date_str):
            matched_modes.add(mode)
    if len(matched_modes) == 1:
        return BlockVerification(True, next(iter(matched_modes)), True, "Matched historical official project block")
    return BlockVerification(
        False,
        None,
        True,
        "Managed block content does not match any official release (user-modified or mixed paths; skipped to prevent data loss)",
    )


def _verify_legacy_global_block(
    span: ManagedBlockSpan,
    raw_text: str,
    current_repo_posix: str,
    current_template_text: str,
    handoff_candidates: list[str],
) -> BlockVerification:
    if not span.header.is_legacy or span.header.error is not None or span.header.scope != "global" or not span.header.date_str:
        return BlockVerification(False, None, True, span.header.error or "Invalid legacy global managed block header")
    actual_lf = raw_text[span.start : span.end_no_eol].replace("\r\n", "\n")
    date_str = span.header.date_str
    matched_modes: set[str] = set()
    templates = _candidate_template_entries(current_template_text)

    # Portable mode NEVER embeds a local handoff_dir.
    for sup_g, _, _, tmpl in templates:
        if not sup_g:
            continue
        if actual_lf == _render_legacy_global_block(tmpl, f"<{REPO_NAME}>", date_str, handoff_dir=None, handoff_style="aad18f0"):
            matched_modes.add("portable")

    # Local mode checks coherent tuples: None or each known configured handoff dir.
    local_handoffs: list[str | None] = [None]
    for h in handoff_candidates:
        if h and h not in local_handoffs:
            local_handoffs.append(h)
    for sup_g, _, _, tmpl in templates:
        if not sup_g:
            continue
        for h_dir in local_handoffs:
            styles = ("aad18f0",) if h_dir is None else HISTORICAL_HANDOFF_SUFFIX_STYLES
            for style in styles:
                if actual_lf == _render_legacy_global_block(tmpl, current_repo_posix, date_str, handoff_dir=h_dir, handoff_style=style):
                    matched_modes.add("local")

    if len(matched_modes) == 1:
        return BlockVerification(True, next(iter(matched_modes)), True, "Matched historical official global block")
    return BlockVerification(
        False,
        None,
        True,
        "Managed global block does not match any official release (user-modified or mixed paths; skipped to prevent data loss)",
    )


def _verify_managed_span(
    span: ManagedBlockSpan,
    raw_text: str,
    *,
    expected_scopes: set[str],
    current_repo_posix: str,
    current_template_text: str,
    handoff_candidates: list[str] | None = None,
) -> BlockVerification:
    """Verify a managed block span against either strict sha256 or coherent legacy forward-replay."""
    hdr = span.header
    if hdr.scope not in expected_scopes:
        return BlockVerification(False, None, hdr.is_legacy, f"Unexpected managed block scope '{hdr.scope}'")
    if hdr.error is not None:
        return BlockVerification(False, None, hdr.is_legacy, f"Managed block header invalid ({hdr.error})")
    if not hdr.is_legacy:
        assert hdr.mode is not None and hdr.sha256 is not None
        body_lf = raw_text[span.body_start : span.body_end].replace("\r\n", "\n")
        expected_digest = _compute_block_sha256(hdr.scope, hdr.mode, body_lf)
        if expected_digest != hdr.sha256:
            return BlockVerification(
                False,
                None,
                False,
                "Managed block fingerprint mismatch (user-modified inside block or header mode altered; skipped to prevent data loss)",
            )
        if not _check_mode_coherence(hdr.scope, hdr.mode, body_lf):
            return BlockVerification(
                False,
                None,
                False,
                f"Managed block header mode '{hdr.mode}' disagrees with body paths (skipped to prevent data loss)",
            )
        return BlockVerification(True, hdr.mode, False, "Verified fingerprinted managed block")

    if hdr.scope == "project":
        return _verify_legacy_project_append_block(span, raw_text, current_repo_posix)
    if hdr.scope == "global":
        return _verify_legacy_global_block(
            span, raw_text, current_repo_posix, current_template_text, handoff_candidates or []
        )
    return BlockVerification(False, None, True, f"Legacy block without fingerprint unsupported for scope '{hdr.scope}'")


def _verify_legacy_global_plugin_full(
    raw_text: str,
    current_repo_posix: str,
    current_template_text: str,
    handoff_candidates: list[str],
) -> tuple[str, str] | None:
    """Verify an unmarked legacy Antigravity rules/AGENTS.md via exact single-tuple forward-replay."""
    markers, err = _find_standalone_full_markers(raw_text)
    if err is not None or len(markers) != 1:
        return None
    _, scope, date_str, is_strict = markers[0]
    if not is_strict or scope != "global" or not date_str:
        return None
    _, body_no_bom = _split_bom(raw_text)
    actual_lf = body_no_bom.replace("\r\n", "\n")
    matched_modes: set[str] = set()
    templates = _candidate_template_entries(current_template_text)

    for sup_g, _, _, tmpl in templates:
        if not sup_g:
            continue
        if actual_lf == _render_legacy_global_plugin_full(tmpl, f"<{REPO_NAME}>", date_str, handoff_dir=None, handoff_style="aad18f0"):
            matched_modes.add("portable")

    local_handoffs: list[str | None] = [None]
    for h in handoff_candidates:
        if h and h not in local_handoffs:
            local_handoffs.append(h)
    for sup_g, _, _, tmpl in templates:
        if not sup_g:
            continue
        for h_dir in local_handoffs:
            styles = ("aad18f0",) if h_dir is None else HISTORICAL_HANDOFF_SUFFIX_STYLES
            for style in styles:
                if actual_lf == _render_legacy_global_plugin_full(tmpl, current_repo_posix, date_str, handoff_dir=h_dir, handoff_style=style):
                    matched_modes.add("local")

    if len(matched_modes) == 1:
        return next(iter(matched_modes)), date_str
    return None


def _verify_legacy_project_full(
    raw_text: str,
    current_repo_posix: str,
    current_template_text: str,
) -> LegacyFullMatch | None:
    """Verify legacy fl-ai-universal:full project AGENTS.md (Fork 2A strict guards, else fallback to 2B skip)."""
    markers, err = _find_standalone_full_markers(raw_text)
    if err is not None or len(markers) != 1:
        return None
    marker_pos, scope, date_str, is_strict = markers[0]
    if not is_strict or scope is not None or not date_str:
        return None

    bom, body_no_bom = _split_bom(raw_text)
    actual_lf = body_no_bom.replace("\r\n", "\n")
    templates = _candidate_template_entries(current_template_text)

    # Case 2A-1: Entire file is an untouched historical full copy.
    whole_modes: set[str] = set()
    for _, _, fmt_cmd, tmpl in templates:
        for mode, source_ref in (("local", current_repo_posix), ("portable", f"<{REPO_NAME}>")):
            if actual_lf == _render_legacy_project_full(tmpl, source_ref, date_str, format_cmd=fmt_cmd):
                whole_modes.add(mode)
    if len(whole_modes) == 1:
        return LegacyFullMatch("whole", next(iter(whole_modes)), len(raw_text), date_str)

    # Case 2A-2: Rules 1..5 strictly match a historical 6-rule official prefix up to exact rule-6 line start.
    lines, line_err = _iter_lines_outside_fences(raw_text)
    if line_err is not None:
        return None
    rule6_offsets = [pos for _, pos, _, line_no_eol in lines if line_no_eol.startswith(RULE6_PREFIX)]
    if len(rule6_offsets) != 1:
        return None
    rule6_pos = rule6_offsets[0]
    if marker_pos < rule6_pos:
        return None

    prefix_lf = raw_text[len(bom) : rule6_pos].replace("\r\n", "\n")
    prefix_modes: set[str] = set()
    for _, has_r6, fmt_cmd, tmpl in templates:
        if not has_r6:
            continue
        expected_prefix_raw, _ = _split_template_at_rule6(tmpl)
        for mode, source_ref in (("local", current_repo_posix), ("portable", f"<{REPO_NAME}>")):
            rendered_prefix = _render_template_paths(expected_prefix_raw, source_ref, format_cmd=fmt_cmd)
            if prefix_lf == rendered_prefix:
                prefix_modes.add(mode)
    if len(prefix_modes) == 1:
        return LegacyFullMatch("prefix", next(iter(prefix_modes)), rule6_pos, date_str)
    return None


def _verify_markerless_official_project_template(
    raw_text: str,
    current_repo_posix: str,
    current_template_text: str,
) -> str | None:
    """Match ONLY a 100% untouched markerless raw copy of an official AGENTS.md template (never partial prefix)."""
    _, body_no_bom = _split_bom(raw_text)
    actual_lf = body_no_bom.replace("\r\n", "\n")
    matched_modes: set[str] = set()
    for _, _, fmt_cmd, tmpl in _candidate_template_entries(current_template_text):
        for mode, source_ref in (("local", current_repo_posix), ("portable", f"<{REPO_NAME}>")):
            rendered = _render_template_paths(tmpl, source_ref, format_cmd=fmt_cmd)
            if actual_lf == rendered or actual_lf == rendered.rstrip("\n"):
                matched_modes.add(mode)
    if len(matched_modes) == 1:
        return next(iter(matched_modes))
    return None


def _split_yaml_frontmatter(raw_text: str) -> tuple[str, int, int] | None:
    """Return (frontmatter_lf_no_trailing_eol, fm_start_offset, fm_end_with_eol) if YAML frontmatter starts at line 1."""
    bom, body = _split_bom(raw_text)
    lines = body.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return None
    pos = len(bom) + len(lines[0])
    fm_chunks = [lines[0]]
    for chunk in lines[1:]:
        fm_chunks.append(chunk)
        pos += len(chunk)
        if chunk.rstrip("\r\n") == "---":
            fm_raw = "".join(fm_chunks)
            fm_lf = fm_raw.replace("\r\n", "\n").rstrip("\n")
            return fm_lf, len(bom), pos
    return None


def evaluate_skill_update(
    raw_text: str,
    *,
    new_frontmatter_lf: str,
    new_body_lf: str,
    stamp: str,
    official_legacy_lf_sha256: frozenset[str] = frozenset(),
) -> tuple[str, str | None, str]:
    """Evaluate a SKILL.md for lossless dual-fingerprint update. Returns (op, new_text_or_None, detail)."""
    bom, body_no_bom = _split_bom(raw_text)
    spans, parse_err = _parse_managed_blocks(raw_text)
    if parse_err is not None:
        return "SKIP", None, f"Skipped SKILL.md to protect user content: {parse_err}"
    if any(s.header.scope == "__invalid__" for s in spans):
        return "SKIP", None, "Skipped SKILL.md to protect user content: invalid managed block start marker"

    skill_spans = [s for s in spans if s.header.scope == "skill"]
    if len(skill_spans) > 1:
        return "SKIP", None, "Skipped SKILL.md to protect user content: multiple skill managed blocks found"

    if len(skill_spans) == 1:
        span = skill_spans[0]
        ver = _verify_managed_span(
            span, raw_text, expected_scopes={"skill"}, current_repo_posix="", current_template_text=""
        )
        if not ver.ok or ver.mode is None:
            return "SKIP", None, f"USER-MODIFIED: {ver.detail}"

        fm_info = _split_yaml_frontmatter(raw_text)
        fm_untouched = (
            fm_info is not None
            and span.header.fm_sha256 is not None
            and _compute_skill_fm_sha256(fm_info[0]) == span.header.fm_sha256
        )
        clean_new_fm = new_frontmatter_lf.replace("\r\n", "\n").rstrip("\n")
        clean_new_body = new_body_lf.replace("\r\n", "\n")
        if not clean_new_body.endswith("\n"):
            clean_new_body += "\n"

        # Check idempotency using existing date_str.
        existing_date = span.header.date_str or stamp
        target_fm_sha = _compute_skill_fm_sha256(clean_new_fm) if fm_untouched else span.header.fm_sha256
        same_date_block = _wrap_managed_block("skill", ver.mode, existing_date, clean_new_body, fm_sha256=target_fm_sha)
        actual_block_lf = raw_text[span.start : span.end_no_eol].replace("\r\n", "\n")
        fm_changed = fm_untouched and fm_info is not None and fm_info[0] != clean_new_fm
        block_changed = actual_block_lf != same_date_block
        if not fm_changed and not block_changed:
            return "SKIP", None, "Managed SKILL.md already up-to-date"

        eol = _detect_span_eol(raw_text[span.start : span.end_no_eol], raw_text)
        new_block_lf = _wrap_managed_block("skill", ver.mode, stamp, clean_new_body, fm_sha256=target_fm_sha)
        new_block = _apply_eol(new_block_lf, eol)

        if fm_changed and fm_info is not None:
            _, fm_start, fm_end = fm_info
            fm_eol = "\r\n" if "\r\n" in raw_text[fm_start:fm_end] else "\n"
            trailing_fm_eol = raw_text[fm_end - len(fm_eol) : fm_end] if raw_text[fm_start:fm_end].endswith(fm_eol) else fm_eol
            new_fm_raw = _apply_eol(clean_new_fm, fm_eol) + trailing_fm_eol
            updated = raw_text[:fm_start] + new_fm_raw + raw_text[fm_end : span.start] + new_block + raw_text[span.end_no_eol :]
            return "UPDATE", updated, "Updated SKILL.md frontmatter and managed body in place (preserved outer bytes)"

        updated = raw_text[: span.start] + new_block + raw_text[span.end_no_eol :]
        detail = (
            "Updated SKILL.md managed body in place (preserved user-modified frontmatter and outer bytes)"
            if not fm_untouched
            else "Updated SKILL.md managed body in place (preserved outer bytes)"
        )
        return "UPDATE", updated, detail

    # No skill managed block: only upgrade if whole file matches an official legacy hash verbatim.
    if official_legacy_lf_sha256 and _lf_sha256(body_no_bom.encode("utf-8")) in official_legacy_lf_sha256:
        eol = "\r\n" if ("\r\n" in raw_text and "\n" not in raw_text.replace("\r\n", "")) else "\n"
        upgraded = bom + _apply_eol(
            build_managed_skill_content(new_frontmatter_lf, new_body_lf, mode="local", stamp=stamp), eol
        )
        return "UPDATE", upgraded, "Upgraded untouched legacy official SKILL.md with dual-fingerprint managed block"
    return "SKIP", None, "Unmarked custom SKILL.md kept untouched (no managed block and not an official legacy copy)"


def evaluate_skill_retire(
    raw_text: str,
    *,
    retired_legacy_lf_sha256: frozenset[str],
) -> tuple[str, str]:
    """Evaluate a retired SKILL.md (Fork 1B: any user customization keeps the whole file; pure official -> DELETE-PENDING)."""
    _, body_no_bom = _split_bom(raw_text)
    spans, parse_err = _parse_managed_blocks(raw_text)
    if parse_err is not None:
        return "SKIP", f"USER-MODIFIED: retired SKILL.md kept ({parse_err})"
    if any(s.header.scope == "__invalid__" for s in spans):
        return "SKIP", "USER-MODIFIED: retired SKILL.md kept (invalid managed block header)"

    skill_spans = [s for s in spans if s.header.scope == "skill"]
    if len(skill_spans) > 1:
        return "SKIP", "USER-MODIFIED: retired SKILL.md kept (multiple skill managed blocks)"

    if len(skill_spans) == 1:
        span = skill_spans[0]
        ver = _verify_managed_span(
            span, raw_text, expected_scopes={"skill"}, current_repo_posix="", current_template_text=""
        )
        if not ver.ok:
            return "SKIP", f"USER-MODIFIED: retired SKILL.md kept ({ver.detail})"
        fm_info = _split_yaml_frontmatter(raw_text)
        if fm_info is None or span.header.fm_sha256 is None or _compute_skill_fm_sha256(fm_info[0]) != span.header.fm_sha256:
            return "SKIP", "USER-MODIFIED: retired SKILL.md frontmatter customized (kept whole file)"
        _, _, fm_end = fm_info
        between = raw_text[fm_end : span.start]
        after = raw_text[span.end_with_eol :]
        if between not in ("", "\n", "\r\n") or after != "":
            return "SKIP", "USER-MODIFIED: retired SKILL.md has user content outside managed block (kept whole file)"
        return "DELETE-PENDING", "Untouched official retired SKILL.md eligible for confirmed deletion"

    if _lf_sha256(body_no_bom.encode("utf-8")) in retired_legacy_lf_sha256:
        return "DELETE-PENDING", "Untouched legacy official retired SKILL.md eligible for confirmed deletion"
    return "SKIP", "USER-MODIFIED: Customized or user-owned retired SKILL.md kept untouched"


def _trim_one_trailing_blank_eol(before: str) -> str:
    """Strip the single matching separator EOL added before a managed block without altering earlier bytes."""
    if before.endswith("\r\n\r\n"):
        return before[:-2]
    if before.endswith("\n\n"):
        return before[:-1]
    return before


def _remove_block_span(raw_text: str, span: ManagedBlockSpan, *, trim_leading_blank: bool = True) -> str:
    before = raw_text[: span.start]
    after = raw_text[span.end_with_eol :]
    if before == "" and after == "":
        return ""
    if before == "":
        return after
    trimmed_before = _trim_one_trailing_blank_eol(before) if trim_leading_blank else before
    return trimmed_before + after


def _strip_verified_global_rules(
    raw_text: str, home_dir: Path, *, is_plugin: bool
) -> tuple[str | None, str | None]:
    """Return the remaining text (empty means delete), or None to preserve the file and an optional warning."""
    spans, err = _parse_managed_blocks(raw_text)
    if err is not None:
        return None, err
    if any(s.header.scope == "__invalid__" for s in spans):
        return None, "USER-MODIFIED: invalid managed block header"
    targets = [s for s in spans if s.is_global]
    if len(targets) > 1:
        return None, f"MULTI-BLOCK: found {len(targets)} global blocks; review them before uninstalling"
    if is_plugin and targets:
        markers, _ = _find_standalone_full_markers(raw_text)
        if markers:
            return None, "MULTI-BLOCK: both a global block and legacy full marker are present"
    if not targets and not is_plugin:
        return None, None

    # Fingerprinted blocks are self-contained. Only legacy installs need the original rendering inputs.
    repo = _SCRIPTS_DIR.parent
    template = ""
    handoff_candidates: list[str] = []
    if not targets or targets[0].header.is_legacy:
        try:
            template = (repo / TEMPLATE_REL_PATH).read_text(encoding="utf-8")
            configured = load_handoff_config(home_dir)
        except (ValueError, OSError) as exc:
            return None, f"Cannot verify legacy global rules: {exc}"
        if configured is not None:
            handoff_candidates.append(configured.as_posix())

    if not targets:
        if _verify_legacy_global_plugin_full(raw_text, repo.as_posix(), template, handoff_candidates) is None:
            return None, "USER-MODIFIED: Antigravity rules do not match an official legacy file"
        return "", None

    target = targets[0]
    verification = _verify_managed_span(
        target,
        raw_text,
        expected_scopes={"global"},
        current_repo_posix=repo.as_posix(),
        current_template_text=template,
        handoff_candidates=handoff_candidates,
    )
    if not verification.ok:
        return None, f"USER-MODIFIED: {verification.detail}"
    return _remove_block_span(raw_text, target), None


def _prune_empty_dirs(start_dir: Path, stop_at: Path) -> None:
    """Safely rmdir empty directories upward from start_dir up to (not including) stop_at."""
    cur = start_dir
    stop_norm = _norm_path(stop_at)
    while _norm_path(cur) != stop_norm and _is_within_dir(stop_at, cur):
        try:
            cur.rmdir()
        except OSError:
            break
        cur = cur.parent


def _parse_global_tools_arg(raw: str | None, *, allow_none: bool = False) -> list[str] | None:
    """Return None for auto-detection, [] for 'none' (when allow_none), or an ordered deduplicated tool ID list."""
    if raw is None or raw.strip() == "" or raw.strip().lower() == "auto":
        return None
    if allow_none and raw.strip().lower() == "none":
        return []
    seen: list[str] = []
    for part in raw.split(","):
        tok = part.strip().lower()
        if not tok:
            continue
        if tok == "auto":
            raise ValueError("--global-tools cannot combine 'auto' with explicit tool names.")
        if tok == "none":
            if allow_none:
                raise ValueError("--global-tools cannot combine 'none' with explicit tool names.")
            valid = ", ".join(GLOBAL_TOOL_ORDER)
            raise ValueError(f"Unknown global tool '{tok}'. Supported values: auto, {valid}.")
        if tok not in GLOBAL_TOOL_SPECS:
            valid = ", ".join(GLOBAL_TOOL_ORDER)
            extra = ", none" if allow_none else ""
            raise ValueError(f"Unknown global tool '{tok}'. Supported values: auto{extra}, {valid}.")
        if tok not in seen:
            seen.append(tok)
    if not seen:
        return None
    return seen


def _is_official_antigravity_manifest(manifest_text: str) -> bool:
    try:
        data = json.loads(manifest_text)
    except Exception:
        return False
    return isinstance(data, dict) and data == _official_antigravity_manifest_dict()


def _inspect_antigravity_plugin(
    plugin_dir: Path,
    rules_text: str | None,
    manifest_text: str | None,
    *,
    nested_manifest_exists: bool = False,
) -> str:
    """Classify Antigravity plugin directory ownership.

    Returns:
      - 'ABSENT': plugin_dir does not exist.
      - 'HOST_DIR_ONLY': plugin_dir exists without any manifest or rules/AGENTS.md (e.g. extra user files kept after uninstall).
      - 'MANAGED': clearly managed by fl-ai-universal.
      - 'UNMANAGED_CONFLICT': contains nested .antigravity-plugin/plugin.json or non-managed manifest/rules; must be protected.
    """
    if not plugin_dir.exists():
        return "ABSENT"
    if nested_manifest_exists:
        return "UNMANAGED_CONFLICT"
    if rules_text is None and manifest_text is None:
        return "HOST_DIR_ONLY"

    if rules_text is not None:
        spans, err = _parse_managed_blocks(rules_text)
        if err is not None:
            return "UNMANAGED_CONFLICT"
        if not any(s.is_global for s in spans):
            markers, _ = _find_standalone_full_markers(rules_text)
            if len(markers) != 1 or markers[0][1] != "global" or not markers[0][3]:
                return "UNMANAGED_CONFLICT"
        if manifest_text is not None and not _is_official_antigravity_manifest(manifest_text):
            return "UNMANAGED_CONFLICT"
        return "MANAGED"

    # rules/AGENTS.md absent, root plugin.json present: require exact official manifest match.
    assert manifest_text is not None
    if _is_official_antigravity_manifest(manifest_text):
        return "MANAGED"
    return "UNMANAGED_CONFLICT"


def _plugin_has_extra_entries_no_follow(plugin_dir: Path, removed_paths: set[str], removed_raw_paths: list[Path]) -> bool:
    """Return True if plugin_dir contains any file, link, or dir that will not be pruned by this removal."""
    plugin_resolved = plugin_dir.resolve()
    plugin_norm = _norm_path(plugin_resolved)
    prunable_dirs: set[str] = set()
    for p in removed_raw_paths:
        cur = p.parent.resolve()
        while _norm_path(cur) != plugin_norm and _is_within_dir(plugin_resolved, cur):
            prunable_dirs.add(_norm_path(cur))
            cur = cur.parent

    for dirpath, dirnames, filenames in os.walk(plugin_dir, followlinks=False):
        dp = Path(dirpath)
        for fname in filenames:
            if _norm_path(dp / fname) not in removed_paths:
                return True
        for dname in list(dirnames):
            sub = dp / dname
            try:
                st = os.stat(sub, follow_symlinks=False)
            except OSError:
                return True
            attrs = getattr(st, "st_file_attributes", 0) or 0
            reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
            if (
                stat.S_ISLNK(st.st_mode)
                or (attrs & FILE_ATTRIBUTE_REPARSE_POINT)
                or reparse_tag in (IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK)
            ):
                dirnames.remove(dname)
                return True
            if _norm_path(sub) not in prunable_dirs:
                return True
    return False


def _rel_path_exists_no_follow(base_root: Path, rel_path: Path) -> bool:
    """Return True if rel_path exists (or any prefix is a symlink/reparse point) without following links."""
    cur = base_root
    for part in rel_path.parts:
        cur = cur / part
        try:
            st = os.stat(cur, follow_symlinks=False)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        attrs = getattr(st, "st_file_attributes", 0) or 0
        reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
        if (
            stat.S_ISLNK(st.st_mode)
            or (attrs & FILE_ATTRIBUTE_REPARSE_POINT)
            or reparse_tag in (IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK)
        ):
            return True
    return True


def _detect_global_tools(
    home_dir: Path,
    requested_tools: list[str] | None,
    *,
    for_remove: bool = False,
) -> tuple[list[GlobalToolSpec], list[Action]]:
    """Return (selected_specs, skip_actions_for_missing_explicit_tools)."""
    home_resolved = home_dir.resolve()
    selected: list[GlobalToolSpec] = []
    skips: list[Action] = []

    if requested_tools is not None:
        for tool_id in requested_tools:
            spec = GLOBAL_TOOL_SPECS[tool_id]
            detect_path = _validate_rel_path(
                home_resolved, spec.detect_rel_dir, boundary_label="home", expect_file=False
            )
            if not detect_path.is_dir():
                skips.append(
                    Action(
                        "SKIP",
                        str(detect_path),
                        f"{spec.display_name} config directory not found (skipped to avoid creating folders for uninstalled tools)",
                    )
                )
                continue
            selected.append(spec)
        return selected, skips

    # Auto-detect installed tools without creating directories for absent ones.
    antigravity_present = False
    for tool_id in GLOBAL_TOOL_ORDER:
        spec = GLOBAL_TOOL_SPECS[tool_id]
        if not _rel_path_exists_no_follow(home_resolved, spec.detect_rel_dir):
            continue
        detect_path = _validate_rel_path(
            home_resolved, spec.detect_rel_dir, boundary_label="home", expect_file=False
        )
        if not detect_path.is_dir():
            continue

        if tool_id == "antigravity":
            antigravity_present = True
            selected.append(spec)
        elif tool_id == "gemini":
            # Avoid injecting a duplicate rule into ~/.gemini/GEMINI.md when only Antigravity is installed.
            settings_path = _validate_rel_path(
                home_resolved, Path(".gemini") / "settings.json", boundary_label="home", expect_file=True
            )
            gemini_md_path = _validate_rel_path(
                home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True
            )
            if for_remove:
                if gemini_md_path.is_file():
                    raw_md = _read_utf8_strict(gemini_md_path, "Gemini CLI global rule file")
                    spans, err = _parse_managed_blocks(raw_md)
                    has_global_or_corrupt = (err is not None) or any(s.is_global for s in spans)
                    if has_global_or_corrupt or not antigravity_present:
                        selected.append(spec)
                elif settings_path.is_file():
                    selected.append(spec)
            else:
                if settings_path.is_file() or (not antigravity_present and gemini_md_path.is_file()):
                    selected.append(spec)
        else:
            selected.append(spec)

    return selected, skips


def _remove_retired_skill(
    skill_dst: Path, *, scope_label: str, dry_run: bool, prune_stop_dir: Path
) -> tuple[list[Action], bool]:
    """Remove an official copy of the retired human-sync-gate skill; customized copies are always kept."""
    if not skill_dst.is_file():
        return [], False
    if _lf_sha256(skill_dst.read_bytes()) not in RETIRED_SKILL_LF_SHA256:
        detail = f"Customized {scope_label} human-sync-gate skill kept (feature retired; delete manually if unwanted)"
        return [Action("SKIP", str(skill_dst), detail)], False
    if not dry_run:
        skill_dst.unlink()
        _prune_empty_dirs(skill_dst.parent, prune_stop_dir)
    return [Action("REMOVE", str(skill_dst), f"Removed retired official {scope_label} human-sync-gate skill")], True


@dataclass(frozen=True)
class PlannedTarget:
    op: str  # UPDATE | SWITCH-PENDING | DELETE | DELETE-PENDING | SKIP
    canonical_intent: str  # UPDATE | DELETE_ELIGIBLE | DELETE_DIR_ELIGIBLE | SKIP
    path: Path
    detail: str
    reason_code: str  # OK | UP-TO-DATE | UNMANAGED | USER-MODIFIED | MULTI-BLOCK | CORRUPT-MARKER | CONFLICT | DELETE-CONFIRM-REQUIRED
    existed_before: bool
    raw_sha256: str | None
    new_bytes: bytes | None = None
    is_dir: bool = False

    def to_action(self) -> Action:
        return Action(self.op, str(self.path), self.detail)


@dataclass(frozen=True)
class UpdatePlan:
    targets: tuple[PlannedTarget, ...]
    digest: str
    status: str  # CLEAN | UP-TO-DATE | NEEDS-CONFIRM


@dataclass(frozen=True)
class UpdateResult:
    actions: list[Action]
    plan_digest: str
    status: str  # CLEAN | UP-TO-DATE | NEEDS-CONFIRM
    targets: tuple[PlannedTarget, ...]


@contextlib.contextmanager
def _acquire_target_locks(home_resolved: Path, paths: list[Path]) -> Iterator[None]:
    """Acquire exclusive per-target OS advisory locks in deterministic canonical order; never called in --dry-run."""
    norm_keys = sorted({_norm_path(p) for p in paths})
    if not norm_keys:
        yield
        return
    lock_dir = _validate_rel_path(home_resolved, LOCK_REL_DIR, boundary_label="home", expect_file=False)
    lock_dir.mkdir(parents=True, exist_ok=True)
    handles: list[int] = []
    try:
        for key in norm_keys:
            lock_name = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".lock"
            lock_path = _validate_rel_path(home_resolved, LOCK_REL_DIR / lock_name, boundary_label="home", expect_file=True)
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                if sys.platform.startswith("win"):
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX)
            except Exception:
                os.close(fd)
                raise
            handles.append(fd)
        yield
    finally:
        for fd in reversed(handles):
            try:
                if sys.platform.startswith("win"):
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


def _compute_plan_digest(targets: list[PlannedTarget]) -> str:
    """Deterministic SHA-256 over all candidate targets (including absent/skipped targets, dirs, and full raw bytes)."""
    rows = []
    for t in sorted(targets, key=lambda item: (_norm_path(item.path), item.is_dir)):
        new_sha = hashlib.sha256(t.new_bytes).hexdigest() if t.new_bytes is not None else ""
        rows.append([_norm_path(t.path), t.canonical_intent, t.is_dir, t.existed_before, t.raw_sha256 or "", new_sha])
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _classify_plan_status(targets: list[PlannedTarget]) -> str:
    warning_codes = {"USER-MODIFIED", "MULTI-BLOCK", "CORRUPT-MARKER", "CONFLICT", "DELETE-CONFIRM-REQUIRED"}
    if any(t.reason_code in warning_codes or t.op in ("DELETE-PENDING", "SWITCH-PENDING") for t in targets):
        return "NEEDS-CONFIRM"
    if any(t.op in ("UPDATE", "DELETE") for t in targets):
        return "CLEAN"
    return "UP-TO-DATE"


def _refresh_verified_managed_spans(
    raw_text: str,
    all_spans: list[ManagedBlockSpan],
    matching_spans: list[ManagedBlockSpan],
    *,
    expected_scopes: set[str],
    current_repo_posix: str,
    current_template_text: str,
    handoff_candidates: list[str] | None,
    render_block: object,
    stamp: str,
    label: str,
    allow_multi_consolidate: bool,
    explicit_portable: bool | None = None,
) -> tuple[str, str | None, str, str]:
    """Verify every matching span before refreshing in place.

    Returns (op, updated_text_or_None, detail, reason_code).
    """
    if any(s.header.scope == "__invalid__" for s in all_spans):
        return (
            "SKIP",
            None,
            f"USER-MODIFIED: Skipped {label} to protect user content (invalid managed block header)",
            "USER-MODIFIED",
        )
    if len(matching_spans) > 1 and not allow_multi_consolidate:
        return (
            "SKIP",
            None,
            f"MULTI-BLOCK: Skipped {label} because {len(matching_spans)} managed blocks exist; deduplicate manually to avoid data loss",
            "MULTI-BLOCK",
        )

    scopes_found = {s.header.scope for s in matching_spans}
    if len(scopes_found) > 1:
        return (
            "SKIP",
            None,
            f"USER-MODIFIED: Skipped {label} because managed blocks have mixed scopes ({', '.join(sorted(scopes_found))})",
            "USER-MODIFIED",
        )

    verifications: list[BlockVerification] = []
    for span in matching_spans:
        ver = _verify_managed_span(
            span,
            raw_text,
            expected_scopes=expected_scopes,
            current_repo_posix=current_repo_posix,
            current_template_text=current_template_text,
            handoff_candidates=handoff_candidates,
        )
        if not ver.ok or ver.mode is None:
            return ("SKIP", None, f"USER-MODIFIED: Skipped {label}: {ver.detail}", "USER-MODIFIED")
        verifications.append(ver)

    modes_found = {v.mode for v in verifications if v.mode is not None}
    if len(modes_found) != 1:
        return (
            "SKIP",
            None,
            f"USER-MODIFIED: Skipped {label} because managed blocks mix local and portable modes",
            "USER-MODIFIED",
        )

    detected_mode = next(iter(modes_found))
    effective_mode = "portable" if explicit_portable is True else detected_mode
    first = matching_spans[0]
    first_ver = verifications[0]

    # Exact idempotency check for already-fingerprinted single blocks (no date-stripping regex, no .strip()).
    if len(matching_spans) == 1 and not first_ver.is_legacy and first.header.date_str is not None:
        same_date_lf = render_block(first.header.scope, effective_mode, first.header.date_str)
        actual_lf = raw_text[first.start : first.end_no_eol].replace("\r\n", "\n")
        if actual_lf == same_date_lf:
            return ("SKIP", None, f"{label} already up-to-date", "UP-TO-DATE")

    eol = _detect_span_eol(raw_text[first.start : first.end_no_eol], raw_text)
    new_block_lf = render_block(first.header.scope, effective_mode, stamp)
    new_block = _apply_eol(new_block_lf, eol)

    updated = raw_text
    for extra_span in reversed(matching_spans[1:]):
        updated = _remove_block_span(updated, extra_span, trim_leading_blank=False)
    updated = updated[: first.start] + new_block + updated[first.end_no_eol :]

    # Inspect only verified local blocks, never user text outside them. Older
    # markerless formats are already matched against the current root exactly.
    if detected_mode == effective_mode == "local":
        for span in matching_spans:
            previous = raw_text[span.start : span.end_no_eol]
            match = re.search(r'`(?:python3?|py -3) -X utf8 (.+?)/scripts/safe_diff\.py"? --repo ', previous)
            old = match[1].removeprefix('"').replace('\\"', '"') if match else None
            if old != current_repo_posix:
                detail = f"SOURCE-CHANGE: {old or '(unknown)'} -> {current_repo_posix}"
                return ("SWITCH-PENDING", updated, detail, "SOURCE-CHANGE")

    detail = (
        f"Consolidated {len(matching_spans)} verified {label} blocks into one up-to-date block"
        if len(matching_spans) > 1
        else f"Updated {label} in place (preserved all surrounding bytes)"
    )
    return ("UPDATE", updated, detail, "OK")


def _evaluate_antigravity_rules_update(
    rules_text: str,
    *,
    current_repo_posix: str,
    template_text: str,
    handoff_rule_ref: str | None,
    handoff_candidates: list[str],
    stamp: str,
    allow_multi_consolidate: bool,
    explicit_portable: bool | None = None,
) -> tuple[str, str | None, str, str]:
    """Evaluate Antigravity plugin rules/AGENTS.md via managed block or strict legacy full replay."""
    spans, parse_err = _parse_managed_blocks(rules_text)
    if parse_err is not None:
        return (
            "SKIP",
            None,
            f"Skipped Antigravity global universal rules to protect user content: {parse_err}",
            "CORRUPT-MARKER",
        )
    if any(s.header.scope == "__invalid__" for s in spans):
        return (
            "SKIP",
            None,
            "USER-MODIFIED: Skipped Antigravity global universal rules (invalid managed block header)",
            "USER-MODIFIED",
        )
    global_spans = [s for s in spans if s.header.scope == "global"]

    def _render_ag(_scope: str, mode: str, dt: str) -> str:
        s_ref = f"<{REPO_NAME}>" if mode == "portable" else current_repo_posix
        h_ref = None if mode == "portable" else handoff_rule_ref
        return build_global_plugin_managed_block(template_text, s_ref, dt, handoff_dir=h_ref)

    if global_spans:
        return _refresh_verified_managed_spans(
            rules_text,
            spans,
            global_spans,
            expected_scopes={"global"},
            current_repo_posix=current_repo_posix,
            current_template_text=template_text,
            handoff_candidates=handoff_candidates,
            render_block=_render_ag,
            stamp=stamp,
            label="Antigravity global universal rules",
            allow_multi_consolidate=allow_multi_consolidate,
            explicit_portable=explicit_portable,
        )

    legacy_match = _verify_legacy_global_plugin_full(
        rules_text, current_repo_posix, template_text, handoff_candidates
    )
    if legacy_match is not None:
        detected_mode, _ = legacy_match
        effective_mode = "portable" if explicit_portable is True else detected_mode
        bom, body_no_bom = _split_bom(rules_text)
        eol = "\r\n" if ("\r\n" in body_no_bom and "\n" not in body_no_bom.replace("\r\n", "")) else "\n"
        new_lf = _render_ag("global", effective_mode, stamp) + "\n"
        return (
            "UPDATE",
            bom + _apply_eol(new_lf, eol),
            "Migrated untouched legacy Antigravity global universal rules to fingerprinted managed block",
            "OK",
        )

    return (
        "SKIP",
        None,
        "USER-MODIFIED: Antigravity global universal rules were customized outside official templates (skipped to prevent data loss)",
        "USER-MODIFIED",
    )


def _evaluate_project_agents_update(
    existing: str,
    *,
    current_repo_posix: str,
    template_text: str,
    stamp: str,
    allow_multi_consolidate: bool,
    allow_markerless_official: bool,
    explicit_portable: bool | None = None,
) -> tuple[str, str | None, str, str]:
    """Evaluate existing project AGENTS.md strictly: managed block first, then Fork 2A legacy full, else skip."""
    spans, parse_err = _parse_managed_blocks(existing)
    if parse_err is not None:
        return ("SKIP", None, f"Skipped AGENTS.md to protect user content: {parse_err}", "CORRUPT-MARKER")
    if any(s.header.scope == "__invalid__" for s in spans):
        return (
            "SKIP",
            None,
            "USER-MODIFIED: Skipped AGENTS.md to protect user content (invalid managed block header)",
            "USER-MODIFIED",
        )

    proj_spans = [s for s in spans if s.header.scope in ("project", "project-full")]
    if proj_spans:
        def _render_proj(scope: str, mode: str, dt: str) -> str:
            s_ref = f"<{REPO_NAME}>" if mode == "portable" else current_repo_posix
            if scope == "project-full":
                return build_project_full_managed_block(template_text, s_ref, dt)
            return build_append_agents_block(s_ref, dt, template_text=template_text)

        return _refresh_verified_managed_spans(
            existing,
            spans,
            proj_spans,
            expected_scopes={"project", "project-full"},
            current_repo_posix=current_repo_posix,
            current_template_text=template_text,
            handoff_candidates=None,
            render_block=_render_proj,
            stamp=stamp,
            label="managed fl-ai-universal block",
            allow_multi_consolidate=allow_multi_consolidate,
            explicit_portable=explicit_portable,
        )

    full_markers, marker_err = _find_standalone_full_markers(existing)
    if marker_err is not None:
        return ("SKIP", None, f"Skipped AGENTS.md to protect user content: {marker_err}", "CORRUPT-MARKER")

    if full_markers:
        legacy_full = _verify_legacy_project_full(existing, current_repo_posix, template_text)
        if legacy_full is not None:
            bom, body_no_bom = _split_bom(existing)
            effective_mode = "portable" if explicit_portable is True else legacy_full.mode
            s_ref = f"<{REPO_NAME}>" if effective_mode == "portable" else current_repo_posix
            if legacy_full.kind == "whole":
                eol = "\r\n" if ("\r\n" in body_no_bom and "\n" not in body_no_bom.replace("\r\n", "")) else "\n"
                new_lf = build_full_agents_content(template_text, s_ref, stamp)
                return (
                    "UPDATE",
                    bom + _apply_eol(new_lf, eol),
                    "Migrated untouched legacy full AGENTS.md to fingerprinted managed block",
                    "OK",
                )
            prefix_raw = existing[len(bom) : legacy_full.prefix_end_offset]
            eol = _detect_span_eol(prefix_raw, existing)
            new_prefix_lf = build_project_full_managed_block(template_text, s_ref, stamp) + "\n"
            updated = bom + _apply_eol(new_prefix_lf, eol) + existing[legacy_full.prefix_end_offset :]
            return (
                "UPDATE",
                updated,
                "Migrated rules 1-5 of legacy full AGENTS.md to fingerprinted managed block (preserved rule 6 and trailing bytes)",
                "OK",
            )
        return (
            "SKIP",
            None,
            "USER-MODIFIED: Legacy full AGENTS.md was modified or ambiguous (fallback 2B: skipped to prevent data loss)",
            "USER-MODIFIED",
        )

    if allow_markerless_official:
        markerless_mode = _verify_markerless_official_project_template(existing, current_repo_posix, template_text)
        if markerless_mode is not None:
            bom, body_no_bom = _split_bom(existing)
            effective_mode = "portable" if explicit_portable is True else markerless_mode
            s_ref = f"<{REPO_NAME}>" if effective_mode == "portable" else current_repo_posix
            eol = "\r\n" if ("\r\n" in body_no_bom and "\n" not in body_no_bom.replace("\r\n", "")) else "\n"
            new_lf = build_full_agents_content(template_text, s_ref, stamp)
            return (
                "UPDATE",
                bom + _apply_eol(new_lf, eol),
                "Upgraded untouched markerless official AGENTS.md copy to fingerprinted managed block",
                "OK",
            )

    return ("SKIP", None, "Unmarked user AGENTS.md kept untouched (no managed block found)", "UNMANAGED")


def _preflight_global_specs(
    home_resolved: Path, specs: list[GlobalToolSpec]
) -> list[tuple[GlobalToolSpec, Path, Path | None, Path | None, str | None, str | None, list[str]]]:
    """Validate every target path and strictly decode every file for ALL tools before any write."""
    validated: list[tuple[GlobalToolSpec, Path, Path | None, Path | None, str | None, str | None, list[str]]] = []
    for spec in specs:
        plugin_json_dst: Path | None = None
        manifest_text: str | None = None
        nested_manifests_found: list[str] = []
        if spec.plugin_rel_dir is not None:
            _validate_rel_path(home_resolved, spec.plugin_rel_dir, boundary_label="home", expect_file=False)
            plugin_json_dst = _validate_rel_path(
                home_resolved, spec.plugin_rel_dir / "plugin.json", boundary_label="home", expect_file=True
            )
            for rel_nested in ANTIGRAVITY_NESTED_MANIFEST_RELS:
                nested_manifest_dst = _validate_rel_path(
                    home_resolved, spec.plugin_rel_dir / rel_nested, boundary_label="home", expect_file=True
                )
                if nested_manifest_dst.is_file():
                    nested_manifests_found.append(rel_nested.as_posix())
            if plugin_json_dst.is_file():
                manifest_text = _read_utf8_strict(plugin_json_dst, "Antigravity plugin manifest")
        rules_dst = _validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True)
        rules_text = (
            _read_utf8_strict(rules_dst, f"{spec.display_name} global rule file") if rules_dst.is_file() else None
        )
        skill_dst = (
            _validate_rel_path(home_resolved, spec.skill_rel_path, boundary_label="home", expect_file=True)
            if spec.skill_rel_path is not None
            else None
        )
        validated.append((spec, rules_dst, plugin_json_dst, skill_dst, rules_text, manifest_text, nested_manifests_found))
    return validated


def _resolve_handoff_preflight(
    source_root: Path,
    home_resolved: Path,
    *,
    handoff_dir: str | None = None,
    clear_handoff_dir: bool = False,
    target_repo_root: Path | None = None,
) -> Path | None:
    """Pre-flight validate handoff_dir or read existing config without writing anything."""
    if handoff_dir is not None and clear_handoff_dir:
        raise ValueError("--handoff-dir and --clear-handoff-dir are mutually exclusive.")
    if clear_handoff_dir:
        # Validate config path boundary before any mutation.
        get_handoff_config_path(home_resolved)
        return None
    if handoff_dir is not None:
        validated = validate_handoff_root(
            handoff_dir,
            home_resolved,
            tool_repo_root=source_root,
            target_repo_root=target_repo_root,
        )
        get_handoff_config_path(home_resolved)
        return validated
    return load_handoff_config(home_resolved)


def _apply_handoff_config(
    home_resolved: Path,
    *,
    validated_handoff: Path | None,
    set_handoff: bool,
    clear_handoff_dir: bool,
    dry_run: bool,
) -> list[Action]:
    """Create/update or clear machine-local handoff config (never deletes user handoff files)."""
    actions: list[Action] = []
    if clear_handoff_dir:
        cfg_path, op = clear_handoff_config(home_resolved, dry_run=dry_run)
        if op == "REMOVE":
            actions.append(
                Action(
                    "REMOVE",
                    str(cfg_path),
                    "Cleared machine-local handoff directory config (preserved any existing handoff files)",
                )
            )
        else:
            actions.append(Action("SKIP", str(cfg_path), "No machine-local handoff directory config present"))
        return actions

    if set_handoff and validated_handoff is not None:
        if validated_handoff.exists():
            actions.append(
                Action("SKIP", str(validated_handoff), "Out-of-repo handoff root directory already exists")
            )
        else:
            if not dry_run:
                validated_handoff.mkdir(parents=True, exist_ok=True)
            actions.append(
                Action("CREATE", str(validated_handoff), "Created out-of-repo handoff root directory")
            )
        cfg_path, cfg_op = save_handoff_config(home_resolved, validated_handoff, dry_run=dry_run)
        if cfg_op == "CREATE":
            detail = f"Saved machine-local handoff directory config ({validated_handoff.as_posix()})"
        elif cfg_op == "UPDATE":
            detail = f"Updated machine-local handoff directory config ({validated_handoff.as_posix()})"
        else:
            detail = f"Machine-local handoff directory config already up-to-date ({validated_handoff.as_posix()})"
        actions.append(Action(cfg_op, str(cfg_path), detail))
    return actions


def _detect_installed_global_tools(home_resolved: Path) -> list[str]:
    """Return global tool IDs that already have an active, managed fl-ai-universal global installation."""
    installed: list[str] = []
    for tool_id in GLOBAL_TOOL_ORDER:
        spec = GLOBAL_TOOL_SPECS[tool_id]
        if not _rel_path_exists_no_follow(home_resolved, spec.detect_rel_dir):
            continue
        detect_dir = home_resolved / spec.detect_rel_dir
        try:
            st = os.stat(detect_dir, follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue
        if spec.mode == "antigravity_plugin":
            assert spec.plugin_rel_dir is not None
            try:
                _validate_rel_path(home_resolved, spec.plugin_rel_dir, boundary_label="home", expect_file=False)
                plugin_dir = home_resolved / spec.plugin_rel_dir
                if not plugin_dir.is_dir():
                    continue
                plugin_json_dst = _validate_rel_path(
                    home_resolved, spec.plugin_rel_dir / "plugin.json", boundary_label="home", expect_file=True
                )
                rules_dst = _validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True)
                nested_found = any(
                    _validate_rel_path(
                        home_resolved, spec.plugin_rel_dir / rel_nested, boundary_label="home", expect_file=True
                    ).is_file()
                    for rel_nested in ANTIGRAVITY_NESTED_MANIFEST_RELS
                )
                manifest_text = _read_utf8_strict(plugin_json_dst, "Antigravity plugin manifest") if plugin_json_dst.is_file() else None
                rules_text = _read_utf8_strict(rules_dst, "Antigravity global rules file") if rules_dst.is_file() else None
            except (ValueError, OSError):
                continue
            if rules_text is not None and _inspect_antigravity_plugin(
                plugin_dir, rules_text, manifest_text, nested_manifest_exists=nested_found
            ) == "MANAGED":
                installed.append(tool_id)
        else:
            try:
                rules_dst = _validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True)
                if not rules_dst.is_file():
                    continue
                rules_text = _read_utf8_strict(rules_dst, f"{spec.display_name} global rule file")
            except (ValueError, OSError):
                continue
            spans, parse_err = _parse_managed_blocks(rules_text)
            if parse_err is None and any(s.is_global for s in spans):
                installed.append(tool_id)
    return installed


def _serialize_config_write(operation):
    """Serialize cooperating writers for one home before discovery, preflight and mutation."""
    params = signature(operation)

    @wraps(operation)
    def run(*args, **kwargs):
        bound = params.bind(*args, **kwargs).arguments
        if bound.get("dry_run"):
            return operation(*args, **kwargs)
        home = (bound.get("home_dir") or Path.home()).resolve()
        if not home.is_dir():
            raise FileNotFoundError(f"Home directory does not exist: {home}")
        # Do not create bookkeeping in an empty home for a no-op install.
        if operation is _setup_global_locked and not (bound.get("handoff_dir") or bound.get("clear_handoff_dir")):
            selected, skips = _detect_global_tools(home, bound.get("tools"), for_remove=False)
            if not selected:
                actions = bound.get("actions_out")
                if actions is None:
                    return skips, []
                actions.extend(skips)
                return actions, []
        with _acquire_target_locks(home, [home / LOCK_REL_DIR / "config-writer"]):
            return operation(*args, **kwargs)

    return run


@_serialize_config_write
def configure_handoff_standalone(
    source_root: Path,
    home_dir: Path,
    *,
    handoff_dir: str | None = None,
    clear_handoff_dir: bool = False,
    dry_run: bool = False,
    portable: bool = False,
    stamp: str | None = None,
) -> tuple[list[Action], Path | None, list[GlobalToolSpec]]:
    """Standalone opt-in, update, or clear for machine-local handoff dir (syncs any already-installed global rules)."""
    if handoff_dir is None and not clear_handoff_dir:
        raise ValueError("Either --handoff-dir or --clear-handoff-dir must be specified.")
    src = source_root.resolve()
    home_resolved = home_dir.resolve()
    if not home_resolved.is_dir():
        raise FileNotFoundError(f"Home directory does not exist: {home_resolved}")

    validated_handoff = _resolve_handoff_preflight(
        src,
        home_resolved,
        handoff_dir=handoff_dir,
        clear_handoff_dir=clear_handoff_dir,
    )
    installed_tools = _detect_installed_global_tools(home_resolved)
    if not installed_tools:
        actions = _apply_handoff_config(
            home_resolved, validated_handoff=validated_handoff, set_handoff=handoff_dir is not None,
            clear_handoff_dir=clear_handoff_dir, dry_run=dry_run,
        )
        return actions, validated_handoff, []

    actions, selected = _setup_global_locked(
        src, home_resolved, tools=installed_tools, dry_run=dry_run, portable=portable, stamp=stamp,
        handoff_dir=handoff_dir, clear_handoff_dir=clear_handoff_dir, _update_only=True,
    )
    updated = {Path(a.path) for a in actions if a.op == "UPDATE"}
    synced = [spec for spec in selected if home_resolved / spec.rules_rel_path in updated]
    return actions, validated_handoff, synced


def _setup_global_locked(
    source_root: Path,
    home_dir: Path,
    *,
    tools: list[str] | None = None,
    dry_run: bool = False,
    portable: bool = False,
    force: bool = False,
    stamp: str | None = None,
    handoff_dir: str | None = None,
    clear_handoff_dir: bool = False,
    actions_out: list[Action] | None = None,
    _update_only: bool = False,
    planned_writes: dict[Path, bytes] | None = None,
) -> tuple[list[Action], list[GlobalToolSpec]]:
    """Install or update fl-ai-universal globally in detected AI tool directories."""
    if handoff_dir is not None and clear_handoff_dir:
        raise ValueError("--handoff-dir and --clear-handoff-dir are mutually exclusive.")

    src = source_root.resolve()
    home_resolved = home_dir.resolve()
    if not home_resolved.is_dir():
        raise FileNotFoundError(f"Home directory does not exist: {home_resolved}")

    agents_src = src / TEMPLATE_REL_PATH
    if not agents_src.is_file():
        raise FileNotFoundError(f"Source AGENTS.md template not found: {agents_src}")

    template_text = agents_src.read_text(encoding="utf-8")
    date_str = stamp or date.today().isoformat()
    current_repo_posix = src.as_posix()
    source_ref = f"<{REPO_NAME}>" if portable else current_repo_posix

    try:
        existing_handoff = load_handoff_config(home_resolved)
    except (ValueError, OSError):
        existing_handoff = None

    has_handoff_mutation = handoff_dir is not None or clear_handoff_dir
    resolved_handoff = _resolve_handoff_preflight(
        src, home_resolved, handoff_dir=handoff_dir, clear_handoff_dir=clear_handoff_dir
    )
    selected_specs, skip_actions = _detect_global_tools(home_resolved, tools, for_remove=False)
    validated = _preflight_global_specs(home_resolved, selected_specs)
    # Evaluate all clients from the same snapshots before touching the directory,
    # handoff.json, manifests or rules. Only report writes after they succeed.
    actions: list[Action] = []
    writes: dict[Path, bytes] = {}

    handoff_rule_ref = None if (portable or resolved_handoff is None) else resolved_handoff.as_posix()
    handoff_candidates: list[str] = []
    for cand in (
        resolved_handoff.as_posix() if resolved_handoff is not None else None,
        existing_handoff.as_posix() if existing_handoff is not None else None,
    ):
        if cand and cand not in handoff_candidates:
            handoff_candidates.append(cand)

    plugin_json_content = build_antigravity_plugin_json()
    plugin_rules_content = build_global_plugin_agents_content(
        template_text, source_ref, date_str, handoff_dir=handoff_rule_ref
    )
    managed_block = build_global_managed_block(
        template_text, source_ref, date_str, handoff_dir=handoff_rule_ref
    )
    explicit_portable = True if portable else None

    for spec, rules_dst, plugin_json_dst, skill_dst, rules_text, manifest_text, nested_manifests_found in validated:
        if spec.mode == "antigravity_plugin":
            assert spec.plugin_rel_dir is not None and plugin_json_dst is not None
            plugin_dir = home_resolved / spec.plugin_rel_dir
            ownership = _inspect_antigravity_plugin(
                plugin_dir, rules_text, manifest_text, nested_manifest_exists=bool(nested_manifests_found)
            )
            if ownership == "UNMANAGED_CONFLICT" and (nested_manifests_found or not force or _update_only):
                conflict_files = list(nested_manifests_found) + [
                    name
                    for name, present in (
                        ("plugin.json", manifest_text is not None),
                        ("rules/AGENTS.md", rules_text is not None),
                    )
                    if present
                ]
                reason = (
                    "uses nested manifest (protected even under --force"
                    if nested_manifests_found
                    else "is unmanaged (pass --force to overwrite"
                )
                actions.append(
                    Action(
                        "SKIP",
                        str(plugin_dir),
                        f"Existing Antigravity plugin 'fl-ai-universal' {reason}; preserved {', '.join(conflict_files)})",
                    )
                )
                continue

            if manifest_text is None:
                if _update_only:
                    actions.append(Action("SKIP", str(plugin_json_dst), "Antigravity plugin manifest absent (update-only does not recreate)"))
                else:
                    writes[plugin_json_dst] = plugin_json_content.encode("utf-8")
                    actions.append(Action("CREATE", str(plugin_json_dst), "Created Antigravity global plugin manifest"))
            elif _is_official_antigravity_manifest(manifest_text):
                actions.append(Action("SKIP", str(plugin_json_dst), "Antigravity plugin manifest already up-to-date"))
            elif force and not _update_only:
                writes[plugin_json_dst] = plugin_json_content.encode("utf-8")
                actions.append(Action("UPDATE", str(plugin_json_dst), "Updated Antigravity global plugin manifest"))
            else:
                actions.append(Action("SKIP", str(plugin_json_dst), "Antigravity plugin manifest is customized (skipped)"))

            if rules_text is None:
                if _update_only:
                    actions.append(Action("SKIP", str(rules_dst), "Antigravity global universal rules absent (update-only does not recreate)"))
                else:
                    writes[rules_dst] = plugin_rules_content.encode("utf-8")
                    actions.append(
                        Action("CREATE", str(rules_dst), f"Installed Antigravity global universal rules (source ref: {source_ref})")
                    )
            else:
                op, updated_text, detail, _ = _evaluate_antigravity_rules_update(
                    rules_text,
                    current_repo_posix=current_repo_posix,
                    template_text=template_text,
                    handoff_rule_ref=handoff_rule_ref,
                    handoff_candidates=handoff_candidates,
                    stamp=date_str,
                    allow_multi_consolidate=(not _update_only and planned_writes is None),
                    explicit_portable=explicit_portable,
                )
                if has_handoff_mutation and op == "SWITCH-PENDING":
                    raise ValueError(f"{spec.display_name}: {detail}. Run handoff configuration from the installed source.")
                if op == "UPDATE" and updated_text is not None:
                    writes[rules_dst] = updated_text.encode("utf-8")
                    actions.append(Action("UPDATE", str(rules_dst), detail))
                elif force and not _update_only and ownership == "UNMANAGED_CONFLICT":
                    writes[rules_dst] = plugin_rules_content.encode("utf-8")
                    actions.append(Action("UPDATE", str(rules_dst), "Updated Antigravity global universal rules (--force)"))
                else:
                    actions.append(Action("SKIP", str(rules_dst), detail))
        else:
            # Shared user-level rule file (~/.codex/AGENTS.md, ~/.claude/CLAUDE.md, ~/.gemini/GEMINI.md)
            if rules_text is None:
                if _update_only:
                    actions.append(Action("SKIP", str(rules_dst), f"{spec.display_name} global rule file absent (update-only does not create)"))
                else:
                    writes[rules_dst] = (managed_block + "\n").encode("utf-8")
                    actions.append(
                        Action("CREATE", str(rules_dst), f"Created {spec.display_name} global rule file with managed {REPO_NAME} block")
                    )
            else:
                spans, parse_err = _parse_managed_blocks(rules_text)
                global_spans = [s for s in spans if s.is_global]
                if parse_err is not None:
                    actions.append(
                        Action("SKIP", str(rules_dst), f"Skipped {spec.display_name} global rules to protect user content: {parse_err}")
                    )
                elif any(s.header.scope == "__invalid__" for s in spans):
                    actions.append(
                        Action("SKIP", str(rules_dst), f"USER-MODIFIED: Skipped {spec.display_name} global rules to protect user content (invalid start marker)")
                    )
                elif global_spans:
                    def _render_shared(_scope: str, mode: str, dt: str) -> str:
                        s_ref = f"<{REPO_NAME}>" if mode == "portable" else current_repo_posix
                        h_ref = None if mode == "portable" else handoff_rule_ref
                        return build_global_managed_block(template_text, s_ref, dt, handoff_dir=h_ref)

                    op, updated, detail, _ = _refresh_verified_managed_spans(
                        rules_text,
                        spans,
                        global_spans,
                        expected_scopes={"global"},
                        current_repo_posix=current_repo_posix,
                        current_template_text=template_text,
                        handoff_candidates=handoff_candidates,
                        render_block=_render_shared,
                        stamp=date_str,
                        label=f"{spec.display_name} global {REPO_NAME} block",
                        allow_multi_consolidate=(not _update_only and planned_writes is None),
                        explicit_portable=explicit_portable,
                    )
                    if has_handoff_mutation and op == "SWITCH-PENDING":
                        raise ValueError(f"{spec.display_name}: {detail}. Run handoff configuration from the installed source.")
                    if op == "UPDATE" and updated is not None:
                        writes[rules_dst] = updated.encode("utf-8")
                        actions.append(Action("UPDATE", str(rules_dst), detail))
                    else:
                        actions.append(Action("SKIP", str(rules_dst), detail))
                elif _update_only:
                    actions.append(
                        Action("SKIP", str(rules_dst), f"No managed global {REPO_NAME} block in {spec.display_name} rules (update-only does not append)")
                    )
                elif rules_text.strip() == "":
                    writes[rules_dst] = (managed_block + "\n").encode("utf-8")
                    actions.append(
                        Action("APPEND", str(rules_dst), f"Added managed {REPO_NAME} global block to empty {spec.display_name} rule file")
                    )
                else:
                    # Always append one matching separator EOL when the file already ends with EOL,
                    # so uninstall can strip that exact separator without deleting user trailing blank lines.
                    if rules_text.endswith("\r\n"):
                        sep = "\r\n"
                    elif rules_text.endswith("\n"):
                        sep = "\n"
                    else:
                        sep = "\r\n\r\n" if "\r\n" in rules_text else "\n\n"
                    writes[rules_dst] = f"{rules_text}{sep}{managed_block}\n".encode("utf-8")
                    actions.append(
                        Action(
                            "APPEND",
                            str(rules_dst),
                            f"Appended managed {REPO_NAME} block ({date_str}) after existing {spec.display_name} rules; "
                            "check them for duplicates of this block",
                        )
                    )

        # Retired skill: report only. Deletion is reserved for --remove-global or --update --confirm-delete.
        if skill_dst is not None and skill_dst.is_file():
            actions.append(
                Action(
                    "RETIRED-FOUND",
                    str(skill_dst),
                    "human-sync-gate skill is retired and kept; to drop only the skill, review and delete the listed file manually "
                    "(--remove-global uninstalls the whole global setup, not just the skill)",
                )
            )

    if planned_writes is not None:
        if not dry_run:
            raise ValueError("Collecting a global plan requires a read-only preview.")
        planned_writes.update(writes)
    completed = actions_out if actions_out is not None else []
    completed.extend(skip_actions)
    if has_handoff_mutation:
        completed.extend(_apply_handoff_config(
            home_resolved, validated_handoff=resolved_handoff, set_handoff=handoff_dir is not None,
            clear_handoff_dir=clear_handoff_dir, dry_run=dry_run,
        ))
    for action in actions:
        path = Path(action.path)
        if not dry_run and path in writes:
            _atomic_write_bytes(path, writes[path])
        completed.append(action)
    return completed, selected_specs


setup_global = _serialize_config_write(_setup_global_locked)


def hook_record(tool: str) -> Path:
    return Path(".config") / REPO_NAME / "hooks" / f"{tool}.json"


def _remove_global_locked(
    home_dir: Path,
    *,
    tools: list[str] | None = None,
    dry_run: bool = False,
    actions_out: list[Action] | None = None,
    with_managed_hooks: bool = False,
) -> tuple[list[Action], list[GlobalToolSpec]]:
    """Cleanly remove global fl-ai-universal rules, the Antigravity plugin, and retired official skills."""
    home_resolved = home_dir.resolve()
    if not home_resolved.is_dir():
        raise FileNotFoundError(f"Home directory does not exist: {home_resolved}")

    selected_specs, skip_actions = _detect_global_tools(home_resolved, tools, for_remove=True)
    orphan_records = []
    if not with_managed_hooks:
        import managed_hooks
        for tool in tools or GLOBAL_TOOL_ORDER:
            record = _validate_rel_path(home_resolved, hook_record(tool), boundary_label="home")
            if not record.is_file():
                continue
            rel = Path(managed_hooks.HOOKS[tool][0])
            config = _validate_rel_path(home_resolved, rel, boundary_label="home")
            raw = _raw_file_sha256(config)[2]
            try:
                remaining, _ = managed_hooks.edit(_SCRIPTS_DIR.parent, tool, raw, record.read_bytes(), remove=True)
            except managed_hooks.AmbiguousHook as exc:
                skip_actions.append(Action("SKIP", str(config), f"{exc} 保留 {record}，Hook 可能仍生效。"))
                continue
            if remaining == raw:
                orphan_records.append(record)
            else:
                raise ValueError(f"{tool} 有托管 Hook，请先用 scripts/onboard.py --tools {tool} --remove --dry-run 预览完整卸载。")
    actions = actions_out if actions_out is not None else []
    actions.extend(skip_actions)
    handoff_cfg_path = get_handoff_config_path(home_resolved) if tools is None else None
    validated = _preflight_global_specs(home_resolved, selected_specs)

    for record in orphan_records:
        if not dry_run:
            record.unlink()
        actions.append(Action("REMOVE", str(record), "Hook 已不存在，清理归属记录"))

    for spec, rules_dst, plugin_json_dst, skill_dst, rules_text, manifest_text, nested_manifests_found in validated:
        if spec.mode == "antigravity_plugin":
            assert spec.plugin_rel_dir is not None and plugin_json_dst is not None
            plugin_dir = home_resolved / spec.plugin_rel_dir
            ownership = _inspect_antigravity_plugin(
                plugin_dir, rules_text, manifest_text, nested_manifest_exists=bool(nested_manifests_found)
            )

            if ownership == "ABSENT":
                actions.append(Action("SKIP", str(plugin_dir), "No Antigravity global fl-ai-universal plugin installed"))
                continue

            if ownership == "UNMANAGED_CONFLICT":
                conflict_files = list(nested_manifests_found) + [
                    name
                    for name, present in (
                        ("plugin.json", manifest_text is not None),
                        ("rules/AGENTS.md", rules_text is not None),
                        ("skills/human-sync-gate/SKILL.md", skill_dst is not None and skill_dst.is_file()),
                    )
                    if present
                ]
                actions.append(
                    Action(
                        "SKIP",
                        str(plugin_dir),
                        f"Antigravity plugin 'fl-ai-universal' is unmanaged (protected; preserved {', '.join(conflict_files)})",
                    )
                )
                continue

            # Verify before removing any part of the plugin, including its manifest and retired skill.
            cleaned = None
            if rules_text is not None:
                cleaned, warning = _strip_verified_global_rules(rules_text, home_resolved, is_plugin=True)
                if cleaned is None:
                    actions.append(
                        Action("SKIP", str(rules_dst), f"Skipped Antigravity plugin to protect user content: {warning}")
                    )
                    continue

            removed_paths: set[str] = set()
            removed_raw_paths: list[Path] = []
            if skill_dst is not None:
                skill_actions, skill_was_removed = _remove_retired_skill(
                    skill_dst, scope_label="global (Antigravity)", dry_run=dry_run, prune_stop_dir=plugin_dir
                )
                actions.extend(skill_actions)
                if skill_was_removed:
                    removed_paths.add(_norm_path(skill_dst))
                    removed_raw_paths.append(skill_dst)

            if ownership == "MANAGED":
                if cleaned is not None:
                    if cleaned != "":
                        if not dry_run:
                            _atomic_write_bytes(rules_dst, cleaned.encode("utf-8"))
                        actions.append(
                            Action(
                                "UPDATE",
                                str(rules_dst),
                                "Removed managed fl-ai-universal block from Antigravity global rules (preserved all user content)",
                            )
                        )
                    else:
                        if not dry_run:
                            rules_dst.unlink()
                            _prune_empty_dirs(rules_dst.parent, plugin_dir)
                        removed_paths.add(_norm_path(rules_dst))
                        removed_raw_paths.append(rules_dst)
                        actions.append(Action("REMOVE", str(rules_dst), "Removed Antigravity global universal rules"))

                if manifest_text is not None:
                    if not dry_run:
                        plugin_json_dst.unlink()
                    removed_paths.add(_norm_path(plugin_json_dst))
                    removed_raw_paths.append(plugin_json_dst)
                    actions.append(Action("REMOVE", str(plugin_json_dst), "Removed Antigravity global plugin manifest"))
            elif not removed_paths:
                actions.append(
                    Action(
                        "SKIP",
                        str(plugin_dir),
                        "No managed Antigravity fl-ai-universal files found inside directory (kept user files untouched)",
                    )
                )
                continue

            if dry_run:
                if _plugin_has_extra_entries_no_follow(plugin_dir, removed_paths, removed_raw_paths):
                    actions.append(
                        Action(
                            "SKIP",
                            str(plugin_dir),
                            "Will keep plugin directory because extra user files or directories remain inside it",
                        )
                    )
            else:
                _prune_empty_dirs(plugin_dir, home_resolved / ".gemini" / "config")
                if plugin_dir.exists():
                    actions.append(
                        Action(
                            "SKIP",
                            str(plugin_dir),
                            "Kept plugin directory because extra user files or directories remain inside it",
                        )
                    )
            continue

        if rules_text is None:
            actions.append(Action("SKIP", str(rules_dst), f"No {spec.display_name} global rule file present"))
        else:
            cleaned, warning = _strip_verified_global_rules(rules_text, home_resolved, is_plugin=False)
            if warning is not None:
                actions.append(
                    Action("SKIP", str(rules_dst), f"Skipped {spec.display_name} global rules to protect user content: {warning}")
                )
            elif cleaned is None:
                actions.append(
                    Action(
                        "SKIP",
                        str(rules_dst),
                        f"No managed global {REPO_NAME} block found in {spec.display_name} global rules (untouched)",
                    )
                )
            elif cleaned == "":
                if not dry_run:
                    rules_dst.unlink()
                actions.append(
                    Action(
                        "REMOVE",
                        str(rules_dst),
                        f"Removed {spec.display_name} global rule file (contained only managed {REPO_NAME} block)",
                    )
                )
            else:
                if not dry_run:
                    _atomic_write_bytes(rules_dst, cleaned.encode("utf-8"))
                actions.append(
                    Action(
                        "UPDATE",
                        str(rules_dst),
                        f"Removed managed {REPO_NAME} block from {spec.display_name} global rules (preserved all user content)",
                    )
                )

        if skill_dst is not None:
            skill_actions, _ = _remove_retired_skill(
                skill_dst,
                scope_label=f"global ({spec.display_name})",
                dry_run=dry_run,
                prune_stop_dir=home_resolved / spec.detect_rel_dir,
            )
            actions.extend(skill_actions)

    if handoff_cfg_path is not None and handoff_cfg_path.is_file():
        cfg_path, op = clear_handoff_config(home_resolved, dry_run=dry_run)
        if op == "REMOVE":
            actions.append(
                Action(
                    "REMOVE",
                    str(cfg_path),
                    "Removed machine-local handoff directory config (preserved any existing handoff files)",
                )
            )

    return actions, selected_specs


remove_global = _serialize_config_write(_remove_global_locked)


def format_global_hints(
    selected_specs: list[GlobalToolSpec],
    *,
    is_remove: bool,
    dry_run: bool,
    actions: list[Action] | None = None,
) -> list[str]:
    hints: list[str] = []
    if not selected_specs:
        if is_remove:
            hints.append(
                "[GLOBAL-DETECT=NONE] 未在本机检测到已安装的全局配置目录（Antigravity / Codex / Claude Code / Gemini CLI），无需卸载。"
            )
        else:
            hints.append(
                "[GLOBAL-DETECT=NONE] 未在本机检测到支持自动全局配置的目录（Antigravity / Codex / Claude Code / Gemini CLI）。"
                "请用大白话告知用户：当前工具建议直接走「仅当前项目按需接入」（--target），或手工将模板中的「能力与成本权衡」和通用规则粘贴到当前 AI 工具的全局规则设置中。"
            )
        return hints

    names = ", ".join(f"{s.display_name} ({s.tool_id})" for s in selected_specs)
    hints.append(f"[GLOBAL-DETECT=OK] 已探测到本机 AI 工具：{names}")
    action_list = actions or []
    conflict_skips = [
        a
        for a in action_list
        if a.op == "SKIP"
        and any(
            kw in a.detail.lower()
            for kw in ("unmanaged", "protect user content", "unclosed", "nested", "unmatched", "user-modified", "multi-block")
        )
    ]
    if conflict_skips:
        hints.append(
            f"[GLOBAL-WARN] 有 {len(conflict_skips)} 处自改、冲突或标记异常，已保留原文件。请向用户说明以上 [SKIP] 原因。"
        )
        if is_remove:
            return hints

    if is_remove:
        if dry_run:
            hints.append("[GLOBAL-TIP] 确认后去掉 --dry-run 执行，即可干净卸载全局规则（含已停用小助手的官方副本，不会伤及用户原有规则）。")
        else:
            hints.append("[GLOBAL-TIP] 已完成全局卸载；如需改回按需模式，仅在需要的项目里执行 --target 即可。")
    else:
        antigravity_active = any(s.tool_id == "antigravity" for s in selected_specs) and any(
            (
                a.op in ("CREATE", "UPDATE")
                or (a.op == "SKIP" and "already up-to-date" in a.detail)
            )
            and "fl-ai-universal" in a.path.replace("\\", "/")
            and ".gemini/config/plugins" in a.path.replace("\\", "/")
            for a in action_list
        )
        if antigravity_active:
            hints.append(
                "[GLOBAL-ANTIGRAVITY] Antigravity 全局配置以独立插件安装（~/.gemini/config/plugins/fl-ai-universal），"
                "请在插件列表核对启用状态，新会话复验加载。"
            )
        if dry_run:
            hints.append("[GLOBAL-TIP] 确认后去掉 --dry-run 执行；日后随时可用 --remove-global 一键干净卸载。")
    return hints


def format_handoff_hints(
    home_dir: Path,
    *,
    handoff_dir_arg: str | None = None,
    clear_handoff_dir: bool = False,
    is_remove_global: bool = False,
    dry_run: bool = False,
    actions: list[Action] | None = None,
    synced_specs: list[GlobalToolSpec] | None = None,
) -> list[str]:
    hints: list[str] = []
    action_list = actions or []
    if is_remove_global:
        removed_cfg = any(
            a.op == "REMOVE" and "handoff.json" in a.path.replace("\\", "/")
            for a in action_list
        )
        if removed_cfg:
            verb = "将一并清除" if dry_run else "已一并清除"
            hints.append(
                f"[HANDOFF=REMOVE] 本机跨模型交接目录配置{verb}（绝不删除你原有的交接文件夹与历史文档）。"
            )
        return hints

    if synced_specs:
        names = ", ".join(f"{s.display_name} ({s.tool_id})" for s in synced_specs)
        verb = "将同步刷新" if dry_run else "已同步刷新"
        hints.append(f"[HANDOFF-SYNC] {verb}以下客户端的全局规则：{names}")

    if clear_handoff_dir:
        if dry_run:
            hints.append(
                "[HANDOFF=PREVIEW-CLEAR] 确认去掉 --dry-run 后，将清除本机交接目录配置（绝不删除你的历史交接文件夹与文档）。"
            )
        else:
            hints.append(
                "[HANDOFF=CLEARED] 已清除本机交接目录配置（历史交接文件夹与文档完整保留；日后随时可用 --handoff-dir <目录或default> 重新开启）。"
            )
        return hints

    if handoff_dir_arg is not None:
        resolved_label = handoff_dir_arg
        for a in action_list:
            if "handoff.json" in a.path.replace("\\", "/") and "(" in a.detail and ")" in a.detail:
                resolved_label = a.detail.rsplit("(", 1)[-1].rstrip(")")
                break
        if dry_run:
            hints.append(
                f"[HANDOFF=PREVIEW] 确认去掉 --dry-run 后，将启用本机跨模型文件交接目录：{resolved_label}"
                "（仅保存于 ~/.config/fl-ai-universal/handoff.json，绝不写入项目仓 Git；日后随时可用 --handoff-dir 修改或 --clear-handoff-dir 取消）。"
            )
        else:
            hints.append(
                f"[HANDOFF=CONFIGURED] 本机跨模型文件交接目录已生效：{resolved_label}"
                "（日后随时可用 --handoff-dir <新路径> 修改，或 --clear-handoff-dir 取消，绝不删历史交接文档）。"
            )
        return hints

    try:
        configured = load_handoff_config(home_dir)
    except (ValueError, OSError) as exc:
        hints.append(
            f"[HANDOFF=ERROR] 检测到本机交接配置文件异常（{exc}）；可用 --handoff-dir <目录> 重建或 --clear-handoff-dir 清除。"
        )
        return hints

    if configured is not None:
        hints.append(
            f"[HANDOFF=CONFIGURED] 本机跨模型文件交接目录已配置：{configured.as_posix()}"
            "（日后随时可用 --handoff-dir <新路径> 修改，或 --clear-handoff-dir 取消）。"
        )
    else:
        hints.append(
            f"[HANDOFF=UNCONFIGURED] 可选功能未开启：本机尚未配置跨模型文件交接目录。"
            f"首次拉取/配置时请用 1 句大白话询问用户是否开启（默认建议 ~/{DEFAULT_HANDOFF_DIR_NAME}，也可自定义如 D:/ai-handoff；"
            "不需要可直接跳过、零额外开销，日后随时对 AI 说「帮我补配交接目录」或执行 --handoff-dir <目录或default> 即可补开）。"
        )
    return hints


def format_global_overlap_hints(home_dir: Path) -> list[str]:
    """Warn when a project install would duplicate rules already loaded from a managed global install."""
    try:
        home_resolved = home_dir.resolve()
        if not home_resolved.is_dir():
            return []
        installed = _detect_installed_global_tools(home_resolved)
    except (ValueError, OSError):
        return []
    if not installed:
        return []
    names = "、".join(GLOBAL_TOOL_SPECS[t].display_name for t in installed)
    return [
        f"[GLOBAL-OVERLAP] 本机已为 {names} 装了全局 {REPO_NAME} 底线；这些工具若同时读取项目 AGENTS.md，"
        "托管规则会重复加载、白占上下文。个人项目只靠全局即可，可放弃本次项目接入；"
        "多人协作仓需要共享项目规则时再保留项目接入。"
    ]


def _raw_file_sha256(path: Path) -> tuple[bool, str | None, bytes | None]:
    if not path.is_file():
        return False, None, None
    raw = path.read_bytes()
    return True, hashlib.sha256(raw).hexdigest(), raw


def _collect_ancestor_dirs(file_path: Path, stop_dir: Path) -> list[Path]:
    """Return ancestor directories strictly between file_path and stop_dir (deepest-first)."""
    ancestors: list[Path] = []
    stop_norm = _norm_path(stop_dir)
    cur = file_path.parent
    while _norm_path(cur) != stop_norm and _is_within_dir(stop_dir, cur):
        ancestors.append(cur)
        cur = cur.parent
    return ancestors


def _compute_prunable_dirs_for_deletions(delete_entries: list[tuple[Path, Path]]) -> list[Path]:
    """Return deterministic deepest-first directories that become empty strictly after removing delete_entries."""
    planned_removed: set[str] = {_norm_path(p) for p, _ in delete_entries}
    candidates: dict[str, Path] = {}
    for file_path, stop_dir in delete_entries:
        for anc in _collect_ancestor_dirs(file_path, stop_dir):
            key = _norm_path(anc)
            if key not in candidates:
                candidates[key] = anc

    prunable: list[Path] = []
    for key, dir_path in sorted(candidates.items(), key=lambda kv: (-len(kv[1].parts), kv[0])):
        try:
            st = os.stat(dir_path, follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
            continue
        attrs = getattr(st, "st_file_attributes", 0) or 0
        reparse_tag = getattr(st, "st_reparse_tag", 0) or 0
        if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) or reparse_tag in (
            IO_REPARSE_TAG_MOUNT_POINT,
            IO_REPARSE_TAG_SYMLINK,
        ):
            continue
        try:
            with os.scandir(dir_path) as it:
                entries = list(it)
        except OSError:
            continue
        all_planned = bool(entries)
        for entry in entries:
            try:
                est = entry.stat(follow_symlinks=False)
            except OSError:
                all_planned = False
                break
            e_attrs = getattr(est, "st_file_attributes", 0) or 0
            e_tag = getattr(est, "st_reparse_tag", 0) or 0
            if (
                stat.S_ISLNK(est.st_mode)
                or (e_attrs & FILE_ATTRIBUTE_REPARSE_POINT)
                or e_tag in (IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK)
            ):
                all_planned = False
                break
            if os.path.normcase(os.path.abspath(entry.path)) not in planned_removed:
                all_planned = False
                break
        if all_planned:
            planned_removed.add(key)
            prunable.append(dir_path)
    return prunable


def _discover_update_lock_paths(
    source_root: Path,
    home_resolved: Path,
    *,
    target_root: Path | None,
    tools: list[str] | None,
    include_global: bool,
) -> list[Path]:
    """Collect all candidate target paths (files and ancestor dirs) to lock before reading/verifying the live batch."""
    paths: list[Path] = []
    if include_global:
        selected_specs, _ = _detect_global_tools(home_resolved, tools, for_remove=True)
        for spec in selected_specs:
            if spec.plugin_rel_dir is not None:
                if _rel_path_exists_no_follow(home_resolved, spec.plugin_rel_dir):
                    _validate_rel_path(home_resolved, spec.plugin_rel_dir, boundary_label="home", expect_file=False)
                paths.append(_validate_rel_path(home_resolved, spec.plugin_rel_dir / "plugin.json", boundary_label="home", expect_file=True))
            paths.append(_validate_rel_path(home_resolved, spec.rules_rel_path, boundary_label="home", expect_file=True))
            if spec.skill_rel_path is not None:
                sk_path = _validate_rel_path(home_resolved, spec.skill_rel_path, boundary_label="home", expect_file=True)
                paths.append(sk_path)
                stop_dir = (home_resolved / spec.plugin_rel_dir) if spec.plugin_rel_dir is not None else (home_resolved / spec.detect_rel_dir)
                paths.extend(_collect_ancestor_dirs(sk_path, stop_dir))
    if target_root is not None:
        dst = target_root.resolve()
        if _norm_path(dst) == _norm_path(source_root.resolve()):
            raise ValueError(
                f"Refusing to update {REPO_NAME} itself ({source_root.resolve()}); pass another project directory via --target."
            )
        if not dst.is_dir():
            raise FileNotFoundError(f"Target project directory does not exist: {dst}")
        paths.append(_validate_project_rel_path(dst, Path("AGENTS.md"), expect_file=True))
        try:
            proj_sk = _validate_project_rel_path(dst, RETIRED_SKILL_PROJECT_REL, expect_file=True)
            paths.append(proj_sk)
            paths.extend(_collect_ancestor_dirs(proj_sk, dst))
        except ValueError:
            pass
    return paths


def _build_update_plan(
    source_root: Path,
    home_resolved: Path,
    *,
    target_root: Path | None,
    tools: list[str] | None,
    include_global: bool,
    confirm_delete: bool,
    confirm_source_change: bool = False,
    stamp: str,
) -> tuple[UpdatePlan, list[Action]]:
    """Build a complete, read-only update plan from live disk bytes (never creates or re-appends)."""
    src = source_root.resolve()
    agents_src = src / TEMPLATE_REL_PATH
    if not agents_src.is_file():
        raise FileNotFoundError(f"Source AGENTS.md template not found: {agents_src}")
    template_text = agents_src.read_text(encoding="utf-8")
    current_repo_posix = src.as_posix()

    configured_handoff = load_handoff_config(home_resolved)
    handoff_rule_ref = configured_handoff.as_posix() if configured_handoff is not None else None
    handoff_candidates = [handoff_rule_ref] if handoff_rule_ref is not None else []

    targets: list[PlannedTarget] = []
    visible_actions: list[Action] = []
    delete_file_entries: list[tuple[Path, Path]] = []

    def _add_target(item: PlannedTarget, *, visible: bool = True) -> None:
        if item.op == "SWITCH-PENDING":
            item = replace(item, canonical_intent="SWITCH")
            if confirm_source_change:
                item = replace(item, op="UPDATE", reason_code="OK", detail="Confirmed " + item.detail)
        targets.append(item)
        if visible:
            visible_actions.append(item.to_action())

    if include_global:
        selected_specs, skip_actions = _detect_global_tools(home_resolved, tools, for_remove=True)
        visible_actions.extend(skip_actions)
        validated = _preflight_global_specs(home_resolved, selected_specs)

        for spec, rules_dst, plugin_json_dst, skill_dst, rules_text, manifest_text, nested_manifests_found in validated:
            if spec.mode == "antigravity_plugin":
                assert spec.plugin_rel_dir is not None and plugin_json_dst is not None
                plugin_dir = home_resolved / spec.plugin_rel_dir
                ownership = _inspect_antigravity_plugin(
                    plugin_dir, rules_text, manifest_text, nested_manifest_exists=bool(nested_manifests_found)
                )
                pj_exists, pj_sha, _ = _raw_file_sha256(plugin_json_dst)
                rr_exists, rr_sha, _ = _raw_file_sha256(rules_dst)

                if ownership == "ABSENT":
                    _add_target(
                        PlannedTarget("SKIP", "SKIP", rules_dst, "Antigravity plugin not installed (untouched)", "UNMANAGED", False, None),
                        visible=False,
                    )
                    _add_target(
                        PlannedTarget("SKIP", "SKIP", plugin_json_dst, "Antigravity plugin manifest absent (untouched)", "UNMANAGED", False, None),
                        visible=False,
                    )
                elif ownership == "UNMANAGED_CONFLICT":
                    conflict_files = list(nested_manifests_found) + [
                        name
                        for name, present in (("plugin.json", manifest_text is not None), ("rules/AGENTS.md", rules_text is not None))
                        if present
                    ]
                    detail = f"Existing Antigravity plugin 'fl-ai-universal' is unmanaged (protected; preserved {', '.join(conflict_files)})"
                    _add_target(PlannedTarget("SKIP", "SKIP", plugin_dir, detail, "CONFLICT", True, None), visible=True)
                    _add_target(PlannedTarget("SKIP", "SKIP", plugin_json_dst, detail, "CONFLICT", pj_exists, pj_sha), visible=False)
                    _add_target(PlannedTarget("SKIP", "SKIP", rules_dst, detail, "CONFLICT", rr_exists, rr_sha), visible=False)
                elif ownership == "HOST_DIR_ONLY":
                    _add_target(
                        PlannedTarget("SKIP", "SKIP", rules_dst, "Antigravity plugin dir has no managed rules (untouched)", "UNMANAGED", False, None),
                        visible=False,
                    )
                    _add_target(
                        PlannedTarget("SKIP", "SKIP", plugin_json_dst, "Antigravity plugin dir has no manifest (untouched)", "UNMANAGED", False, None),
                        visible=False,
                    )
                else:
                    # MANAGED: per-file authority — never recreate absent files, never reformat equal JSON.
                    if not pj_exists:
                        _add_target(
                            PlannedTarget("SKIP", "SKIP", plugin_json_dst, "Antigravity plugin manifest absent (update does not recreate)", "UNMANAGED", False, None),
                            visible=False,
                        )
                    else:
                        _add_target(
                            PlannedTarget("SKIP", "SKIP", plugin_json_dst, "Antigravity plugin manifest already up-to-date", "UP-TO-DATE", True, pj_sha),
                            visible=True,
                        )

                    if rules_text is None:
                        _add_target(
                            PlannedTarget("SKIP", "SKIP", rules_dst, "Antigravity global rules absent (update does not recreate)", "UNMANAGED", False, None),
                            visible=True,
                        )
                    else:
                        op, updated_text, detail, code = _evaluate_antigravity_rules_update(
                            rules_text,
                            current_repo_posix=current_repo_posix,
                            template_text=template_text,
                            handoff_rule_ref=handoff_rule_ref,
                            handoff_candidates=handoff_candidates,
                            stamp=stamp,
                            allow_multi_consolidate=False,
                            explicit_portable=None,
                        )
                        new_b = updated_text.encode("utf-8") if updated_text is not None else None
                        _add_target(
                            PlannedTarget(op, "UPDATE" if op == "UPDATE" else "SKIP", rules_dst, detail, code, True, rr_sha, new_bytes=new_b),
                            visible=True,
                        )

                if skill_dst is not None:
                    sk_exists, sk_sha, sk_raw = _raw_file_sha256(skill_dst)
                    if not sk_exists or sk_raw is None:
                        _add_target(
                            PlannedTarget("SKIP", "SKIP", skill_dst, "Retired skill absent", "UNMANAGED", False, None),
                            visible=False,
                        )
                    elif ownership == "UNMANAGED_CONFLICT":
                        _add_target(
                            PlannedTarget("SKIP", "SKIP", skill_dst, "Skill inside unmanaged Antigravity plugin preserved", "CONFLICT", True, sk_sha),
                            visible=False,
                        )
                    else:
                        sk_text = _read_utf8_strict(skill_dst, "Antigravity retired skill file")
                        sk_op, sk_detail = evaluate_skill_retire(sk_text, retired_legacy_lf_sha256=RETIRED_SKILL_LF_SHA256)
                        if sk_op == "DELETE-PENDING":
                            eff_op = "DELETE" if confirm_delete else "DELETE-PENDING"
                            eff_code = "OK" if confirm_delete else "DELETE-CONFIRM-REQUIRED"
                            delete_file_entries.append((skill_dst, plugin_dir))
                            _add_target(
                                PlannedTarget(eff_op, "DELETE_ELIGIBLE", skill_dst, sk_detail, eff_code, True, sk_sha),
                                visible=True,
                            )
                        else:
                            code = "USER-MODIFIED" if sk_detail.startswith("USER-MODIFIED") else "UNMANAGED"
                            _add_target(
                                PlannedTarget("SKIP", "SKIP", skill_dst, sk_detail, code, True, sk_sha),
                                visible=True,
                            )
                continue

            # Shared user-level global rule file (~/.codex/AGENTS.md, ~/.claude/CLAUDE.md, ~/.gemini/GEMINI.md)
            rr_exists, rr_sha, _ = _raw_file_sha256(rules_dst)
            if rules_text is None:
                _add_target(
                    PlannedTarget("SKIP", "SKIP", rules_dst, f"{spec.display_name} global rule file absent (update does not create)", "UNMANAGED", False, None),
                    visible=False,
                )
            else:
                spans, parse_err = _parse_managed_blocks(rules_text)
                if parse_err is not None:
                    _add_target(
                        PlannedTarget(
                            "SKIP", "SKIP", rules_dst, f"Skipped {spec.display_name} global rules to protect user content: {parse_err}", "CORRUPT-MARKER", True, rr_sha
                        ),
                        visible=True,
                    )
                elif any(s.header.scope == "__invalid__" for s in spans):
                    _add_target(
                        PlannedTarget(
                            "SKIP", "SKIP", rules_dst, f"USER-MODIFIED: Skipped {spec.display_name} global rules (invalid start marker)", "USER-MODIFIED", True, rr_sha
                        ),
                        visible=True,
                    )
                else:
                    global_spans = [s for s in spans if s.is_global]
                    if not global_spans:
                        _add_target(
                            PlannedTarget(
                                "SKIP", "SKIP", rules_dst, f"No managed global {REPO_NAME} block in {spec.display_name} rules (kept untouched; update never re-appends)", "UNMANAGED", True, rr_sha
                            ),
                            visible=True,
                        )
                    else:
                        def _render_shared(_scope: str, mode: str, dt: str) -> str:
                            s_ref = f"<{REPO_NAME}>" if mode == "portable" else current_repo_posix
                            h_ref = None if mode == "portable" else handoff_rule_ref
                            return build_global_managed_block(template_text, s_ref, dt, handoff_dir=h_ref)

                        op, updated, detail, code = _refresh_verified_managed_spans(
                            rules_text,
                            spans,
                            global_spans,
                            expected_scopes={"global"},
                            current_repo_posix=current_repo_posix,
                            current_template_text=template_text,
                            handoff_candidates=handoff_candidates,
                            render_block=_render_shared,
                            stamp=stamp,
                            label=f"{spec.display_name} global {REPO_NAME} block",
                            allow_multi_consolidate=False,
                            explicit_portable=None,
                        )
                        new_b = updated.encode("utf-8") if updated is not None else None
                        _add_target(
                            PlannedTarget(op, "UPDATE" if op == "UPDATE" else "SKIP", rules_dst, detail, code, True, rr_sha, new_bytes=new_b),
                            visible=True,
                        )

            if skill_dst is not None:
                sk_exists, sk_sha, sk_raw = _raw_file_sha256(skill_dst)
                if not sk_exists or sk_raw is None:
                    _add_target(
                        PlannedTarget("SKIP", "SKIP", skill_dst, "Retired skill absent", "UNMANAGED", False, None),
                        visible=False,
                    )
                else:
                    sk_text = _read_utf8_strict(skill_dst, f"{spec.display_name} retired skill file")
                    sk_op, sk_detail = evaluate_skill_retire(sk_text, retired_legacy_lf_sha256=RETIRED_SKILL_LF_SHA256)
                    if sk_op == "DELETE-PENDING":
                        eff_op = "DELETE" if confirm_delete else "DELETE-PENDING"
                        eff_code = "OK" if confirm_delete else "DELETE-CONFIRM-REQUIRED"
                        delete_file_entries.append((skill_dst, home_resolved / spec.detect_rel_dir))
                        _add_target(
                            PlannedTarget(eff_op, "DELETE_ELIGIBLE", skill_dst, sk_detail, eff_code, True, sk_sha),
                            visible=True,
                        )
                    else:
                        code = "USER-MODIFIED" if sk_detail.startswith("USER-MODIFIED") else "UNMANAGED"
                        _add_target(
                            PlannedTarget("SKIP", "SKIP", skill_dst, sk_detail, code, True, sk_sha),
                            visible=True,
                        )

    if target_root is not None:
        dst = target_root.resolve()
        if _norm_path(dst) == _norm_path(src):
            raise ValueError(
                f"Refusing to update {REPO_NAME} itself ({src}); pass another project directory via --target."
            )
        if not dst.is_dir():
            raise FileNotFoundError(f"Target project directory does not exist: {dst}")

        agents_dst = _validate_project_rel_path(dst, Path("AGENTS.md"), expect_file=True)
        ag_exists, ag_sha, _ = _raw_file_sha256(agents_dst)
        if not ag_exists:
            _add_target(
                PlannedTarget("SKIP", "SKIP", agents_dst, "Project AGENTS.md absent (update does not create)", "UNMANAGED", False, None),
                visible=True,
            )
        else:
            existing = _read_utf8_strict(agents_dst, "Project AGENTS.md")
            op, updated_text, detail, code = _evaluate_project_agents_update(
                existing,
                current_repo_posix=current_repo_posix,
                template_text=template_text,
                stamp=stamp,
                allow_multi_consolidate=False,
                allow_markerless_official=True,
                explicit_portable=None,
            )
            new_b = updated_text.encode("utf-8") if updated_text is not None else None
            _add_target(
                PlannedTarget(op, "UPDATE" if op == "UPDATE" else "SKIP", agents_dst, detail, code, True, ag_sha, new_bytes=new_b),
                visible=True,
            )

        try:
            proj_skill = _validate_project_rel_path(dst, RETIRED_SKILL_PROJECT_REL, expect_file=True)
        except ValueError as exc:
            _add_target(
                PlannedTarget("SKIP", "SKIP", dst / RETIRED_SKILL_PROJECT_REL, f"Skipped project retired skill path: {exc}", "CONFLICT", False, None),
                visible=True,
            )
            proj_skill = None

        if proj_skill is not None:
            ps_exists, ps_sha, ps_raw = _raw_file_sha256(proj_skill)
            if not ps_exists or ps_raw is None:
                _add_target(
                    PlannedTarget("SKIP", "SKIP", proj_skill, "Project retired skill absent", "UNMANAGED", False, None),
                    visible=False,
                )
            else:
                ps_text = _read_utf8_strict(proj_skill, "Project retired skill file")
                ps_op, ps_detail = evaluate_skill_retire(ps_text, retired_legacy_lf_sha256=RETIRED_SKILL_LF_SHA256)
                if ps_op == "DELETE-PENDING":
                    eff_op = "DELETE" if confirm_delete else "DELETE-PENDING"
                    eff_code = "OK" if confirm_delete else "DELETE-CONFIRM-REQUIRED"
                    delete_file_entries.append((proj_skill, dst))
                    _add_target(
                        PlannedTarget(eff_op, "DELETE_ELIGIBLE", proj_skill, ps_detail, eff_code, True, ps_sha),
                        visible=True,
                    )
                else:
                    code = "USER-MODIFIED" if ps_detail.startswith("USER-MODIFIED") else "UNMANAGED"
                    _add_target(
                        PlannedTarget("SKIP", "SKIP", proj_skill, ps_detail, code, True, ps_sha),
                        visible=True,
                    )

    # Explicitly enumerate and digest every parent directory that will become empty after confirmed file deletions (Fork 1B).
    for dir_path in _compute_prunable_dirs_for_deletions(delete_file_entries):
        eff_op = "DELETE" if confirm_delete else "DELETE-PENDING"
        eff_code = "OK" if confirm_delete else "DELETE-CONFIRM-REQUIRED"
        _add_target(
            PlannedTarget(
                eff_op,
                "DELETE_DIR_ELIGIBLE",
                dir_path,
                "Empty directory to remove after confirmed file deletion",
                eff_code,
                True,
                None,
                is_dir=True,
            ),
            visible=True,
        )

    digest = _compute_plan_digest(targets)
    status = _classify_plan_status(targets)
    return UpdatePlan(tuple(targets), digest, status), visible_actions


@_serialize_config_write
def update_managed(
    source_root: Path,
    home_dir: Path,
    *,
    target_root: Path | None = None,
    tools: list[str] | None = None,
    include_global: bool = True,
    dry_run: bool = False,
    expect_plan: str | None = None,
    confirm_delete: bool = False,
    confirm_source_change: bool = False,
    stamp: str | None = None,
) -> UpdateResult:
    """Lossless update-only entry point: updates ONLY verified managed regions, never re-appends, locks full batch."""
    if confirm_source_change and (dry_run or not expect_plan):
        raise ValueError("--confirm-source-change requires --expect-plan from a prior preview and cannot be used with --dry-run.")
    if confirm_delete and not expect_plan:
        raise ValueError("--confirm-delete requires --expect-plan <digest> from a prior --dry-run preview.")
    if expect_plan is not None and not HEX64_RE.match(expect_plan):
        raise ValueError("--expect-plan must be a 64-character lowercase hex digest from --update --dry-run.")

    src = source_root.resolve()
    home_resolved = home_dir.resolve()
    if not home_resolved.is_dir():
        raise FileNotFoundError(f"Home directory does not exist: {home_resolved}")
    date_str = stamp or date.today().isoformat()

    if dry_run:
        plan, actions = _build_update_plan(
            src,
            home_resolved,
            target_root=target_root,
            tools=tools,
            include_global=include_global,
            confirm_delete=False,
            stamp=date_str,
        )
        return UpdateResult(actions=actions, plan_digest=plan.digest, status=plan.status, targets=plan.targets)

    # Non-dry-run: acquire ALL target locks first -> re-read & verify entire plan -> commit writes/deletes -> release locks.
    lock_paths = _discover_update_lock_paths(
        src,
        home_resolved,
        target_root=target_root,
        tools=tools,
        include_global=include_global,
    )
    with _acquire_target_locks(home_resolved, lock_paths):
        live_plan, actions = _build_update_plan(
            src,
            home_resolved,
            target_root=target_root,
            tools=tools,
            include_global=include_global,
            confirm_delete=confirm_delete,
            confirm_source_change=confirm_source_change,
            stamp=date_str,
        )
        if expect_plan is not None and live_plan.digest != expect_plan:
            raise StalePlanError(
                f"Target files changed since preview (expected plan {expect_plan[:12]}..., live plan {live_plan.digest[:12]}...); "
                "aborted entire batch with zero writes and zero deletes. Re-run --update --dry-run to inspect the latest state."
            )

        if any(t.op == "SWITCH-PENDING" for t in live_plan.targets):
            raise ValueError("SOURCE-CHANGE: entire batch stopped. Review --update --dry-run and explicitly authorize --confirm-source-change with --expect-plan.")

        # All targets verified in-lock; now execute verified updates, then confirmed file deletes, then confirmed empty dir removals only.
        for item in live_plan.targets:
            if item.op == "UPDATE" and item.new_bytes is not None:
                _atomic_write_bytes(item.path, item.new_bytes)
        if confirm_delete and expect_plan is not None:
            for item in live_plan.targets:
                if item.op == "DELETE" and not item.is_dir:
                    item.path.unlink()
            dir_deletes = [item for item in live_plan.targets if item.op == "DELETE" and item.is_dir]
            for item in sorted(dir_deletes, key=lambda t: (-len(t.path.parts), _norm_path(t.path))):
                item.path.rmdir()

    return UpdateResult(actions=actions, plan_digest=live_plan.digest, status=live_plan.status, targets=live_plan.targets)


def format_update_hints(result: UpdateResult, *, dry_run: bool, confirm_delete: bool) -> list[str]:
    hints = [f"[PLAN-DIGEST={result.plan_digest}]"]
    if result.status == "UP-TO-DATE":
        hints.append("[UPDATE-STATUS=UP-TO-DATE] 所有托管项均已是最新（未安装或用户已删掉托管块的文件保持原样，未新建也未回填）。")
    elif result.status == "CLEAN":
        if dry_run:
            hints.append(
                f"[UPDATE-STATUS=CLEAN] 全量计划仅含已验证的无损原位更新（零冲突、零自改覆盖、零删除）；"
                f"可直接附加 --expect-plan {result.plan_digest} 落盘。"
            )
        else:
            hints.append("[UPDATE-STATUS=CLEAN] 已完成全部已验证托管项的无损更新（块外用户内容完整保留）。")
    else:
        pending_del_files = sum(1 for t in result.targets if t.op == "DELETE-PENDING" and not t.is_dir)
        pending_del_dirs = sum(1 for t in result.targets if t.op == "DELETE-PENDING" and t.is_dir)
        warn_count = sum(
            1 for t in result.targets if t.reason_code in ("USER-MODIFIED", "MULTI-BLOCK", "CORRUPT-MARKER", "CONFLICT")
        )
        parts: list[str] = []
        if any(t.op == "SWITCH-PENDING" for t in result.targets):
            parts.append("运行目录将变更，可能解除版本固定。仅经用户明确同意后附加 --confirm-source-change 和 --expect-plan，否则整批不写入")
        if warn_count:
            parts.append(f"{warn_count} 处检测到用户自改/多块/冲突（已跳过保护，AI 严禁擅自手改覆盖）")
        if pending_del_files or pending_del_dirs:
            dir_note = f"及 {pending_del_dirs} 个空目录" if pending_del_dirs else ""
            parts.append(
                f"{pending_del_files} 处未改动官方已停用旧文件{dir_note}待确认删除（经用户明确同意后才可附加 --confirm-delete --expect-plan {result.plan_digest} 清理）"
            )
        summary = "；".join(parts) if parts else "存在需用户确认项"
        hints.append(f"[UPDATE-STATUS=NEEDS-CONFIRM] {summary}。")
    return hints


def _local_exclude_status(repo_root: Path) -> str:
    """Check the index and effective ignore rules before writing the project's AGENTS.md."""
    tracked = run_git(repo_root, ["ls-files", "--cached", "-z", "--", ":(icase)AGENTS.md"], text=False)
    if tracked.returncode != 0 or tracked.stderr:
        raise GitCommandError("Could not verify whether Git tracks AGENTS.md")
    # Git pathspecs are case-sensitive even on filesystems where agents.md is the same file.
    rules = repo_root / "AGENTS.md"
    for name in tracked.stdout.split(b"\0"):
        if name:
            indexed = repo_root / os.fsdecode(name)
            if indexed == rules or (indexed.is_file() and rules.is_file() and indexed.samefile(rules)):
                return "TRACKED"

    match = run_git(repo_root, ["check-ignore", "-v", "-z", "--stdin"], text=False, input_bytes=b"AGENTS.md\0")
    if match.returncode == 1 and not match.stdout and not match.stderr:
        return "NEEDS-ENTRY"
    # Verbose output also lists negated patterns. A root .gitignore outranks info/exclude.
    fields = match.stdout.split(b"\0")
    if match.returncode != 0 or match.stderr or len(fields) != 5 or fields[3:] != [b"AGENTS.md", b""]:
        raise GitCommandError("Could not verify Git ignore rules for AGENTS.md")
    if not fields[2].startswith(b"!"):
        return "IGNORED"
    return "REINCLUDED" if fields[0] == b".gitignore" else "NEEDS-ENTRY"


@_serialize_config_write
def setup_project(
    source_root: Path,
    target_root: Path,
    *,
    dry_run: bool = False,
    portable: bool = False,
    exclude_local_git: bool = False,
    force: bool = False,
    stamp: str | None = None,
    probe: GitProbeResult | None = None,
    handoff_dir: str | None = None,
    clear_handoff_dir: bool = False,
    home_dir: Path | None = None,
) -> tuple[list[Action], GitProbeResult]:
    if handoff_dir is not None and clear_handoff_dir:
        raise ValueError("--handoff-dir and --clear-handoff-dir are mutually exclusive.")

    src = source_root.resolve()
    dst = target_root.resolve()

    if _norm_path(dst) == _norm_path(src):
        raise ValueError(
            f"Refusing to install into {REPO_NAME} itself ({src}); pass another project directory via --target."
        )
    if not dst.is_dir():
        raise FileNotFoundError(f"Target project directory does not exist: {dst}")

    date_str = stamp or date.today().isoformat()
    current_repo_posix = src.as_posix()
    source_ref = f"<{REPO_NAME}>" if portable else current_repo_posix
    actions: list[Action] = []

    has_handoff_mutation = handoff_dir is not None or clear_handoff_dir
    effective_home: Path | None = None
    validated_handoff: Path | None = None
    if has_handoff_mutation:
        effective_home = (home_dir if home_dir is not None else Path.home()).resolve()
        if not effective_home.is_dir():
            raise FileNotFoundError(f"Home directory does not exist: {effective_home}")
        validated_handoff = _resolve_handoff_preflight(
            src,
            effective_home,
            handoff_dir=handoff_dir,
            clear_handoff_dir=clear_handoff_dir,
            target_repo_root=dst,
        )

    # Pre-flight project-boundary validation before any read/write side effects.
    agents_dst = _validate_project_rel_path(dst, Path("AGENTS.md"), expect_file=True)

    git_probe = probe if probe is not None else probe_git_repo(dst)
    is_repo_root = (
        git_probe.status == "OK"
        and git_probe.repo_root is not None
        and _norm_path(git_probe.repo_root) == _norm_path(dst)
    )

    agents_existed_before = agents_dst.is_file()
    exclude_status = None
    if exclude_local_git and is_repo_root and git_probe.info_exclude is not None:
        _validate_rel_path(git_probe.info_exclude.parent.parent, Path("info/exclude"), boundary_label="Git")
        exclude_status = _local_exclude_status(dst)

    # 1. AGENTS.md (create if missing; update verified managed block / legacy full; append when unmarked)
    agents_src = src / TEMPLATE_REL_PATH
    if not agents_src.is_file():
        raise FileNotFoundError(f"Source AGENTS.md template not found: {agents_src}")
    template_text = agents_src.read_text(encoding="utf-8")

    if exclude_status in ("TRACKED", "REINCLUDED"):
        reason = "already tracked by Git" if exclude_status == "TRACKED" else "explicitly included by .gitignore"
        actions.append(Action(
            "SKIP", str(agents_dst),
            f"AGENTS.md is {reason}. Local info/exclude cannot hide it. Left AGENTS.md and info/exclude unchanged.",
        ))
    elif not agents_existed_before:
        new_content = build_full_agents_content(template_text, source_ref, date_str)
        if not dry_run:
            _atomic_write_bytes(agents_dst, new_content.encode("utf-8"))
        actions.append(
            Action("CREATE", str(agents_dst), f"Copied universal AGENTS.md (source ref: {source_ref})")
        )
    else:
        # Read raw bytes / UTF-8 without newline translation so mixed LF/CRLF outside managed edits stay exact.
        existing = _read_utf8_strict(agents_dst, "Project AGENTS.md")
        full_markers, _ = _find_standalone_full_markers(existing)
        if force and full_markers:
            _, body_no_bom = _split_bom(existing)
            marker_date = full_markers[0][2] if (len(full_markers) == 1 and full_markers[0][3] and full_markers[0][2]) else None
            same_date_full = (
                build_full_agents_content(template_text, source_ref, marker_date)
                if marker_date is not None
                else None
            )
            if same_date_full is not None and body_no_bom.replace("\r\n", "\n") == same_date_full:
                actions.append(Action("SKIP", str(agents_dst), "Already initialized from fl-ai-universal"))
            else:
                new_content = build_full_agents_content(template_text, source_ref, date_str)
                if not dry_run:
                    _atomic_write_bytes(agents_dst, new_content.encode("utf-8"))
                actions.append(Action("UPDATE", str(agents_dst), "Refreshed full fl-ai-universal AGENTS.md (--force)"))
        else:
            op, updated_text, detail, code = _evaluate_project_agents_update(
                existing,
                current_repo_posix=current_repo_posix,
                template_text=template_text,
                stamp=date_str,
                allow_multi_consolidate=True,
                allow_markerless_official=False,
                explicit_portable=(True if portable else None),
            )
            if has_handoff_mutation and op == "SWITCH-PENDING":
                raise ValueError(f"{detail}. Run handoff configuration from the installed source.")
            if op == "UPDATE" and updated_text is not None:
                if not dry_run:
                    _atomic_write_bytes(agents_dst, updated_text.encode("utf-8"))
                actions.append(Action("UPDATE", str(agents_dst), detail))
            elif code == "UNMANAGED":
                block = build_append_agents_block(source_ref, date_str, template_text=template_text)
                if existing == "" or existing.endswith("\n\n") or existing.endswith("\r\n\r\n"):
                    sep = ""
                elif existing.endswith("\r\n"):
                    sep = "\r\n"
                elif existing.endswith("\n"):
                    sep = "\n"
                else:
                    sep = "\r\n\r\n" if "\r\n" in existing else "\n\n"
                updated = f"{existing}{sep}{block}\n"
                if not dry_run:
                    _atomic_write_bytes(agents_dst, updated.encode("utf-8"))
                actions.append(
                    Action(
                        "APPEND",
                        str(agents_dst),
                        f"Preserved existing AGENTS.md and appended dated {REPO_NAME} section ({date_str})",
                    )
                )
            else:
                actions.append(Action("SKIP", str(agents_dst), detail))
                if code != "UP-TO-DATE" and exclude_status == "NEEDS-ENTRY":
                    exclude_status = "PROTECTED"

    # 2. Retired human-sync-gate skill: report only; project copies are removed manually.
    try:
        retired_skill = _validate_project_rel_path(dst, RETIRED_SKILL_PROJECT_REL)
    except ValueError:
        retired_skill = None
    if retired_skill is not None and retired_skill.is_file():
        actions.append(
            Action(
                "RETIRED-FOUND",
                str(retired_skill),
                "human-sync-gate is no longer distributed, but this copy may still be loaded by your client; "
                "the new AGENTS.md rule 4 covers the plan recap, so check the rules this project actually uses. "
                "To drop only the skill, keep any custom edits, then remove the listed SKILL.md manually",
            )
        )

    # 3. Optional local-only git exclude (via shared probe; ONLY when target == repo_root)
    if exclude_local_git:
        if git_probe.status == "UNREADABLE":
            actions.append(
                Action(
                    "SKIP",
                    str(dst / ".git/info/exclude"),
                    f"Skipped writing exclude: Git repository is unreadable ({git_probe.reason})",
                )
            )
        elif git_probe.status != "OK" or git_probe.info_exclude is None:
            actions.append(
                Action("SKIP", str(dst / ".git/info/exclude"), f"Target is not a usable Git repository ({git_probe.status})")
            )
        elif not is_repo_root:
            actions.append(
                Action(
                    "SKIP",
                    str(git_probe.info_exclude),
                    f"Target is a subdirectory of parent Git repo ({git_probe.repo_root}); skipped modifying parent repo info/exclude",
                )
            )
        elif exclude_status == "IGNORED":
            actions.append(Action("SKIP", str(git_probe.info_exclude), "Git already ignores the root AGENTS.md"))
        elif exclude_status == "NEEDS-ENTRY":
            exclude_file = git_probe.info_exclude
            existing_bytes = exclude_file.read_bytes() if exclude_file.is_file() else b""
            sep = b"\n" if existing_bytes and not existing_bytes.endswith(b"\n") else b""
            addition = f"# {REPO_NAME} local setup ({date_str})\n/AGENTS.md\n".encode("ascii")
            if not dry_run:
                _atomic_write_bytes(exclude_file, existing_bytes + sep + addition)
            actions.append(Action("APPEND", str(exclude_file), "Locally exclude the entire untracked /AGENTS.md"))

    if has_handoff_mutation and effective_home is not None:
        actions.extend(
            _apply_handoff_config(
                effective_home,
                validated_handoff=validated_handoff,
                set_handoff=handoff_dir is not None,
                clear_handoff_dir=clear_handoff_dir,
                dry_run=dry_run,
            )
        )

    return actions, git_probe


def format_env_hints(dst: Path, git_probe: GitProbeResult, exclude_local_git: bool) -> list[str]:
    hints: list[str] = []
    if git_probe.status == "OK" and git_probe.repo_root is not None:
        if _norm_path(git_probe.repo_root) != _norm_path(dst):
            hints.append(
                f"[VCS=OK-SUBDIR] 当前目录位于父级 Git 仓库 ({git_probe.repo_root}) 内；已自动跳过修改父仓 info/exclude。"
            )
        elif not exclude_local_git:
            hints.append(
                "[VCS=OK] 根目录 AGENTS.md 未被 Git 跟踪时，可用 --exclude-local-git 在本机忽略整个文件。"
                "已跟踪的团队文件无法本机排除，仅个人使用建议选全局配置。"
            )
    elif git_probe.status == "NOT_A_REPO":
        hints.append(
            "[VCS=NOT_A_REPO] 给 AI 的白话提示（勿直接甩 Git 命令给小白用户）：当前文件夹尚未开启本地版本备份（时光机）。"
            "请用大白话询问用户是否需要开启本地备份（开了后 AI 改废文件可 1 秒还原，也能精确看到改了哪几行，仅存本机不上传网络）；"
            "绝不擅自 git init，且若用户同意开启，必须等首次 commit 实际保存成功后，才告知用户“已有可恢复版本”。"
            "若用户不需要，safe_diff.py 会自动按只读目录清单安全运行。"
        )
    elif git_probe.status == "NO_GIT_CLI":
        hints.append(
            "[VCS=NO_GIT_CLI] 给 AI 的白话提示：本机未安装 Git，请勿用 Git 术语吓唬用户；"
            "直接告知已启用纯文件夹安全预览模式（12 KB 预算防爆上下文，仅不含逐行 diff 与一键回退）。"
        )
    elif git_probe.status == "UNREADABLE":
        hints.append(
            f"[VCS=UNREADABLE] 检测到版本库状态异常或损坏（{git_probe.reason}），已跳过写入 info/exclude。"
            "请提醒用户先核查目录中的 .git 标记，不要误当成普通未建仓目录直接 git init。"
        )
    return hints


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Install fl-ai-universal AGENTS.md (project-local by default, or opt-in user-global with clean uninstall).",
        allow_abbrev=False,
    )
    parser.add_argument("--target", default=None, help="Target project directory path (project-local mode)")
    scope_group = parser.add_mutually_exclusive_group()
    scope_group.add_argument(
        "--global",
        dest="global_install",
        action="store_true",
        help="Opt-in: install or update universal rules globally into detected AI tool configs (never creates dirs for uninstalled tools)",
    )
    scope_group.add_argument(
        "--remove-global",
        action="store_true",
        help="Cleanly remove global fl-ai-universal rules, Antigravity plugin, and retired official skills without harming user rules",
    )
    scope_group.add_argument(
        "--update",
        action="store_true",
        help="Lossless update-only mode: refresh ONLY verified managed global rules (and optional --target project) without creating, re-appending, or overwriting user edits",
    )
    parser.add_argument(
        "--global-tools",
        default=None,
        help="Comma-separated global tools (auto, antigravity, codex, claude, gemini; plus 'none' with --update); valid only with --global/--remove-global/--update",
    )
    parser.add_argument(
        "--expect-plan",
        default=None,
        help="Required to apply --update: 64-hex [PLAN-DIGEST] from --update --dry-run; aborts whole batch with zero writes if any target changed",
    )
    parser.add_argument(
        "--confirm-delete",
        action="store_true",
        help="With --update --expect-plan <digest>: authorize removing verified untouched official retired files listed in the preview",
    )
    parser.add_argument("--confirm-source-change", action="store_true", help="Authorize the previewed runtime directory changes with --update --expect-plan")
    parser.add_argument("--home", default=None, help=argparse.SUPPRESS)  # test isolation only
    parser.add_argument("--dry-run", action="store_true", help="Preview planned actions without writing files")
    parser.add_argument(
        "--portable",
        action="store_true",
        help="Keep '<fl-ai-universal>' placeholder instead of filling in this machine's local repo path",
    )
    parser.add_argument(
        "--exclude-local-git",
        action="store_true",
        help="Locally ignore the entire untracked /AGENTS.md via info/exclude. Skip project rules if already tracked or explicitly included by .gitignore",
    )
    handoff_group = parser.add_mutually_exclusive_group()
    handoff_group.add_argument(
        "--handoff-dir",
        default=None,
        help="Opt-in: configure machine-local out-of-repo multi-agent handoff directory (path or 'default' for ~/.fl-ai-handoff); can run standalone, with --global, or with --target",
    )
    handoff_group.add_argument(
        "--clear-handoff-dir",
        action="store_true",
        help="Clear machine-local handoff directory config and strip handoff note from managed global rules (never deletes your handoff files)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Refresh a full AGENTS.md copy (--target) or overwrite an unmanaged Antigravity plugin (--global); forbidden with --update",
    )
    args = parser.parse_args(argv)

    source_root = Path(__file__).resolve().parent.parent
    is_global_mode = bool(args.global_install or args.remove_global)
    has_handoff_action = args.handoff_dir is not None or args.clear_handoff_dir
    home_dir = Path(args.home) if args.home is not None else Path.home()
    prefix = "[DRY-RUN] " if args.dry_run else ""

    if not args.update and (args.expect_plan is not None or args.confirm_delete or args.confirm_source_change):
        print("[ERROR] --expect-plan, --confirm-delete and --confirm-source-change require --update.", file=sys.stderr)
        return 2

    if args.update:
        if args.force:
            print("[ERROR] --update forbids --force (update mode never force-overwrites user content).", file=sys.stderr)
            return 2
        if args.portable:
            print("[ERROR] --update forbids --portable (update mode preserves each managed block's existing mode).", file=sys.stderr)
            return 2
        if args.exclude_local_git or has_handoff_action:
            print("[ERROR] --update cannot be combined with --exclude-local-git, --handoff-dir, or --clear-handoff-dir.", file=sys.stderr)
            return 2
        if not args.dry_run and not args.expect_plan:
            print("[ERROR] --update requires --expect-plan <digest> from a prior --update --dry-run.", file=sys.stderr)
            return 2
        if args.dry_run and (args.expect_plan is not None or args.confirm_delete):
            print("[ERROR] --dry-run cannot be combined with --expect-plan or --confirm-delete.", file=sys.stderr)
            return 2
        try:
            requested_tools = _parse_global_tools_arg(args.global_tools, allow_none=True)
            include_global = requested_tools != []
            if not include_global and not args.target:
                print("[ERROR] --update --global-tools none requires --target <project>.", file=sys.stderr)
                return 2
            result = update_managed(
                source_root,
                home_dir,
                target_root=Path(args.target) if args.target else None,
                tools=requested_tools if include_global else None,
                include_global=include_global,
                dry_run=args.dry_run,
                expect_plan=args.expect_plan,
                confirm_delete=args.confirm_delete,
                confirm_source_change=args.confirm_source_change,
            )
        except StalePlanError as exc:
            print(f"[PLAN-STALE] {exc}", file=sys.stderr)
            return 2
        except (ValueError, FileNotFoundError, OSError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2

        for act in result.actions:
            print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
        if include_global:
            print("[HOOK] 规则更新不改 Hook。已启用托管 Hook 时，按原选项用 onboard.py --check 单独核验并预览升级。")
        for hint in format_update_hints(result, dry_run=args.dry_run, confirm_delete=args.confirm_delete):
            print(hint)
        return 0

    if is_global_mode:
        if args.target is not None:
            print("[ERROR] --target cannot be combined with --global or --remove-global; run project and global operations separately.", file=sys.stderr)
            return 2
        if args.exclude_local_git:
            print("[ERROR] --exclude-local-git is a project-local option and cannot be used with --global/--remove-global.", file=sys.stderr)
            return 2
        if args.remove_global and (args.force or args.portable or has_handoff_action):
            print("[ERROR] --remove-global cannot be combined with --force, --portable, --handoff-dir, or --clear-handoff-dir.", file=sys.stderr)
            return 2

        partial_actions: list[Action] = []
        try:
            requested_tools = _parse_global_tools_arg(args.global_tools)
            if args.remove_global:
                actions, selected_specs = remove_global(
                    home_dir, tools=requested_tools, dry_run=args.dry_run, actions_out=partial_actions
                )
            else:
                actions, selected_specs = setup_global(
                    source_root,
                    home_dir,
                    tools=requested_tools,
                    dry_run=args.dry_run,
                    portable=args.portable,
                    force=args.force,
                    handoff_dir=args.handoff_dir,
                    clear_handoff_dir=args.clear_handoff_dir,
                    actions_out=partial_actions,
                )
        except (ValueError, FileNotFoundError, OSError) as exc:
            for act in partial_actions:
                print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2

        for act in actions:
            print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
        for hint in format_global_hints(selected_specs, is_remove=args.remove_global, dry_run=args.dry_run, actions=actions):
            print(hint)
        for hint in format_handoff_hints(
            home_dir,
            handoff_dir_arg=args.handoff_dir,
            clear_handoff_dir=args.clear_handoff_dir,
            is_remove_global=args.remove_global,
            dry_run=args.dry_run,
            actions=actions,
        ):
            print(hint)
        return 0

    # Standalone handoff config mode (late opt-in, path update, or clear without re-running global/project wizard)
    if not args.target and has_handoff_action:
        if args.global_tools is not None:
            print("[ERROR] --global-tools requires --global or --remove-global.", file=sys.stderr)
            return 2
        if args.exclude_local_git or args.force:
            print("[ERROR] Standalone --handoff-dir/--clear-handoff-dir only accepts --dry-run and --portable.", file=sys.stderr)
            return 2

        try:
            actions, _, synced_specs = configure_handoff_standalone(
                source_root,
                home_dir,
                handoff_dir=args.handoff_dir,
                clear_handoff_dir=args.clear_handoff_dir,
                dry_run=args.dry_run,
                portable=args.portable,
            )
        except (ValueError, FileNotFoundError, OSError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2

        for act in actions:
            print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
        for hint in format_handoff_hints(
            home_dir,
            handoff_dir_arg=args.handoff_dir,
            clear_handoff_dir=args.clear_handoff_dir,
            dry_run=args.dry_run,
            actions=actions,
            synced_specs=synced_specs,
        ):
            print(hint)
        return 0

    # Project-local mode
    if args.global_tools is not None:
        print("[ERROR] --global-tools requires --global or --remove-global.", file=sys.stderr)
        return 2
    if not args.target:
        print("[ERROR] --target is required unless --global, --remove-global, --handoff-dir, or --clear-handoff-dir is specified.", file=sys.stderr)
        return 2

    target_root = Path(args.target)
    try:
        actions, git_probe = setup_project(
            source_root,
            target_root,
            dry_run=args.dry_run,
            portable=args.portable,
            exclude_local_git=args.exclude_local_git,
            force=args.force,
            handoff_dir=args.handoff_dir,
            clear_handoff_dir=args.clear_handoff_dir,
            home_dir=home_dir,
        )
    except (ValueError, FileNotFoundError, OSError, GitCommandError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    for act in actions:
        print(f"{prefix}[{act.op}] {act.path} — {act.detail}")
    if not args.portable and not args.exclude_local_git and any(a.op in ("CREATE", "APPEND", "UPDATE") for a in actions):
        print("[PROJECT-LOCAL] 共享前请核对本机路径。团队分发用 --portable 预览，保留占位符。")
    for hint in format_env_hints(target_root.resolve(), git_probe, args.exclude_local_git):
        print(hint)
    for hint in format_global_overlap_hints(home_dir):
        print(hint)
    for hint in format_handoff_hints(
        home_dir,
        handoff_dir_arg=args.handoff_dir,
        clear_handoff_dir=args.clear_handoff_dir,
        dry_run=args.dry_run,
        actions=actions,
    ):
        print(hint)
    return 0


if __name__ == "__main__":
    sys.exit(main())
