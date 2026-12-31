#!/usr/bin/env python3
"""Preview, confirm and check a personal installation. Never start a client or trust a hook."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field

sys.dont_write_bytecode = True
if sys.version_info < (3, 9):
    raise SystemExit("[PYTHON=MISSING] Python 3.9+ required. No settings changed.")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import handoff
import managed_hooks as hooks
import setup_project as sp


@dataclass
class Plan:
    tools: list[str]
    mode: str
    actions: list[sp.Action] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    writes: dict[Path, bytes | None] = field(default_factory=dict, repr=False)
    hook_backups: dict[Path, tuple[Path, bytes | None]] = field(default_factory=dict, repr=False)
    watched: set[Path] = field(default_factory=set)
    handoff_dir: Path | None = None
    create_config: bool = False
    guard: bool = False

    def digest(self) -> str:
        paths = self.watched | self.writes.keys() | {Path(a.path) for a in self.actions}
        paths.update(ROOT / "scripts" / script for script in
                     ("onboard.py", "setup_project.py", "safe_diff.py", "handoff.py",
                      "managed_hooks.py", "guard_diff_hook.py"))
        paths.update((ROOT / "README.md", ROOT / sp.TEMPLATE_REL_PATH, ROOT / "multi-agent.md"))
        snapshots = []
        for path in sorted(paths, key=str):
            before = "dir" if path.is_dir() else sp._raw_file_sha256(path)[1]
            content = self.writes.get(path)
            after = hashlib.sha256(content).hexdigest() if content is not None else None
            snapshots.append([str(path), before, path in self.writes, after])
        params = [self.tools, self.mode, str(self.handoff_dir), self.create_config, self.guard,
                  [(a.op, a.path, a.detail) for a in self.actions], snapshots]
        return hashlib.sha256(json.dumps(params).encode()).hexdigest()

    def change(self, path: Path, old: bytes | None, new: bytes | None, label: str) -> None:
        self.watched.add(path)
        if old == new:
            return
        op = "REMOVE" if new is None else ("CREATE" if old is None else "UPDATE")
        self.actions.append(sp.Action(op, str(path), label))
        self.writes[path] = new

    def pending(self) -> bool:
        return any(a.op not in ("SKIP", "RETIRED-FOUND") for a in self.actions)


def _file(home: Path, rel: str | Path) -> Path:
    return sp._validate_rel_path(home, Path(rel), boundary_label="home")


def _profile(home: Path, tool: str, plan: Plan) -> None:
    spec = sp.GLOBAL_TOOL_SPECS[tool]
    env = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR"}.get(tool)
    if env and os.environ.get(env):
        configured = Path(os.environ[env]).expanduser()
        if not configured.is_absolute() or configured.resolve() != home / spec.detect_rel_dir:
            raise ValueError(f"{env} 指向其他配置目录，未操作默认目录。请核对当前客户端的实际配置。")
    if tool in ("gemini", "antigravity") and os.environ.get("GEMINI_CLI_HOME"):
        if Path(os.environ["GEMINI_CLI_HOME"]).expanduser().resolve() != home:
            raise ValueError("GEMINI_CLI_HOME 自定义目录需核实，未操作默认目录。")
    if tool == "codex" and plan.mode == "install":
        override = _file(home, ".codex/AGENTS.override.md")
        plan.watched.add(override)
        if override.is_file() and override.read_bytes().strip():
            raise ValueError("Codex 优先读取 AGENTS.override.md，普通规则将被遮蔽。已保留两个文件，未写入。")
        if plan.guard:
            toml = _file(home, ".codex/config.toml")
            plan.watched.add(toml)
            if toml.is_file():
                text = toml.read_text(encoding="utf-8")
                if hooks.SCRIPT in text.lower():
                    raise ValueError("Codex config.toml 已引用该脚本，先核对已有 Hook，勿重复注册。")
                if re.search(r"(?m)^\s*(?:features\.)?(?:codex_)?hooks\s*=\s*false\b", text):
                    raise ValueError("Codex 配置已关闭 Hook，保留设置。可确认后选 --no-hook。")


def _hook(home: Path, tool: str, plan: Plan) -> None:
    config = _file(home, hooks.HOOKS[tool][0])
    record = _file(home, sp.hook_record(tool))
    old = sp._raw_file_sha256(config)[2]
    state = sp._raw_file_sha256(record)[2]
    removing = plan.mode != "install"
    if removing and state is None:
        plan.notes.append(f"[HOOK=UNMANAGED] {tool} 没有托管记录，手工 Hook 保持原样。")
        return
    if not removing and not hooks.supported(tool):
        if state is not None or (old and hooks.SCRIPT.encode() in old.lower()):
            raise ValueError("Windows Claude Code 旧 Hook 可能误拦，请先预览 --remove-hooks，手工项需单独核对。")
        plan.notes.append("[HOOK=SKIPPED] Windows Claude Code 无法确定 Git Bash 或 PowerShell，仅装规则和所选交接功能。")
        return
    try:
        new, updated = hooks.edit(ROOT, tool, old, state, remove=removing)
    except hooks.AmbiguousHook as exc:
        if plan.mode != "remove":
            hint = ("若同意跳过 Hook，可加 --no-hook 重新预览规则和交接选项。" if not removing
                    else "若仅需移除规则，可用 --remove 预览并保留存疑项。")
            raise hooks.AmbiguousHook(
                f"{exc} 请核对 {config} 与归属记录 {record}，不要覆盖或删除存疑项。{hint}"
            ) from exc
        plan.watched.update((config, record))
        plan.actions.append(sp.Action("SKIP", str(config), f"{exc} 仅卸载已核验规则，保留 {record}，Hook 可能仍生效。"))
        return
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{tool} {config} 无法安全合并或解绑 Hook，保留原文件。{exc}") from exc
    plan.change(config, old, new, f"{tool} Git 补丁拦截 Hook")
    plan.change(record, state, updated, f"{tool} Hook 归属记录")
    if state is not None and old == new and updated is None:
        plan.notes.append(f"[HOOK=ABSENT] {tool} 条目已不存在，仅清理归属记录。")
    if not removing and state is not None and old != new:
        change = "升级原命令" if old and hooks.SCRIPT.encode() in old else "补回缺失条目"
        plan.notes.append(f"[HOOK=CHANGE] {tool} 将{change}，须确认。")
    if record in plan.writes and config in plan.writes:
        plan.hook_backups[record] = config, old
    if not removing:
        plan.notes.append(f"[HOOK={'REGISTERED' if old == new else 'PLANNED'}] {tool} {config}")
        if tool == "codex":
            plan.notes.append("[TRUST=CHECK] Codex 本人审阅。命令行 Hooks need review 仅在显示 1 hook 且确认是本次新增或变更的这一条时选 Trust all and continue 并确认。数量不符或来源不明先停下，用 /hooks → PreToolUse 核对。桌面版 Review hooks 或 Settings > Hooks（未实测）。")
            plan.notes.append("[HOOK-COMMAND] " + hooks.definition(ROOT, tool)["hooks"][0]["command"])


def _rules(home: Path, plan: Plan, enable_handoff: bool) -> None:
    config = handoff.get_handoff_config_path(home)
    plan.watched.add(config)
    existing = handoff.load_handoff_config(home)
    if enable_handoff or existing is not None:
        resolved = handoff.resolve_handoff_root(home_dir=home, tool_repo_root=ROOT)
        if resolved.source == "env" and resolved.path != existing:
            raise ValueError("FL_AI_HANDOFF_DIR 与持久配置不一致，先核对实际目录，不自动覆盖。")
        plan.handoff_dir = resolved.path
        plan.watched.add(resolved.path)
        plan.create_config = existing is None
        if existing is not None and not resolved.path.exists() and enable_handoff:
            plan.actions.append(sp.Action("CREATE", str(resolved.path), "恢复已配置的交接目录"))
        if not enable_handoff and not resolved.path.exists():
            raise ValueError("原有交接目录缺失，已按要求跳过创建。请先核对原配置。")
        plan.notes.append(f"[HANDOFF={'EXISTING' if existing else 'PLANNED'}] {resolved.path}")
    else:
        plan.notes.append("[HANDOFF=SKIPPED] 不新增交接配置。")
    actions, selected = sp._setup_global_locked(
        ROOT, home, tools=plan.tools, dry_run=True, planned_writes=plan.writes,
        handoff_dir="default" if plan.create_config else None,
    )
    for action in actions:
        if action.op == "SKIP" and "already up-to-date" not in action.detail and "already exists" not in action.detail:
            raise ValueError(f"保留原配置，未执行安装。{action.path} {action.detail}")
    for spec in selected:
        path = _file(home, spec.rules_rel_path)
        content = plan.writes[path] if path in plan.writes else path.read_bytes()
        text = content.decode("utf-8")
        spans, err = sp._parse_managed_blocks(text)
        matched = [s for s in spans if s.is_global]
        if err or len(matched) != 1 or matched[0].header.mode != "local":
            raise ValueError(f"{path} 无法确认唯一的本机托管块，未写入。")
        body = text[matched[0].body_start:matched[0].body_end]
        if not all(name in body for name in ("safe_diff.py", "multi-agent.md")) or (
                plan.handoff_dir and "handoff.py" not in body):
            raise ValueError(f"{path} 缺少工具或交接指引。")
    plan.actions.extend(actions)


def _validate_location(root: Path) -> None:
    root = root.resolve()
    if any((parent / ".git").exists() for parent in root.parents):
        raise ValueError("工具目录位于其他 Git 仓内，请放在仓外长期目录。若用户目录本身是 Git 仓，请选其外可写的独立工具目录。")
    temps = [Path(tempfile.gettempdir())]
    temps.extend(Path(os.environ[k]) for k in ("TEMP", "TMP", "TMPDIR") if os.environ.get(k))
    if os.name == "nt":
        temps.extend([Path(os.environ["SystemRoot"]) / "Temp", Path.home() / "AppData/Local/Temp"])
        if os.environ.get("LOCALAPPDATA"):
            temps.append(Path(os.environ["LOCALAPPDATA"]) / "Temp")
    else:
        temps.extend([Path("/tmp"), Path("/var/tmp")])
    if any(root.is_relative_to(t.resolve()) for t in temps):
        raise ValueError("工具目录位于临时目录，请放在独立的长期目录。")


def preview(home: Path, tools: list[str], mode: str, *, guard: bool = True,
            enable_handoff: bool = True) -> Plan:
    plan = Plan(tools, mode, guard=guard)
    for tool in tools:
        _profile(home, tool, plan)
    selected, missing = sp._detect_global_tools(home, tools, for_remove=mode != "install")
    if mode == "install" and (missing or len(selected) != len(tools)):
        raise ValueError("未找到指定客户端配置目录，请核对实际安装环境。不会为未装工具建目录。")
    if mode == "install":
        _validate_location(ROOT)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        support = next((line for line in readme.splitlines() if line.startswith("首发支持")), None)
        if not support:
            raise ValueError("README.md 缺少支持级别，请核对运行版本。")
        plan.notes.append("[SUPPORT] " + support)
        if guard:
            plan.notes.append(f"[PYTHON] {sys.executable} 请长期保留解释器，不要用临时虚拟环境注册 Hook。")
        for path in ("scripts/safe_diff.py", "multi-agent.md", "scripts/handoff.py", "scripts/guard_diff_hook.py"):
            if not (ROOT / path).is_file() or not (ROOT / path).stat().st_size:
                raise ValueError(f"缺少运行文件 {path}")
        if any(t in tools for t in ("antigravity", "gemini")):
            plan.notes.append("[SHARED] Antigravity 也可能读取 Gemini 全局规则，注意两端重复加载。")
        _rules(home, plan, enable_handoff)
    if guard:
        for tool in tools:
            _hook(home, tool, plan)
    if mode == "remove":
        actions, _ = sp._remove_global_locked(home, tools=tools, dry_run=True, with_managed_hooks=True)
        plan.actions.extend(actions)
        plan.notes.append("[KEEP] 保留本机共享交接目录配置及历史文档。")
    return plan


def _write(path: Path, contents: bytes | None) -> None:
    if contents is None:
        path.unlink()
    else:
        sp._atomic_write_bytes(path, contents)


def _apply(home: Path, plan: Plan) -> None:
    if plan.handoff_dir:
        if plan.create_config:
            sp._apply_handoff_config(home, validated_handoff=plan.handoff_dir, set_handoff=True,
                                     clear_handoff_dir=False, dry_run=False)
        else:
            plan.handoff_dir.mkdir(parents=True, exist_ok=True)
    for path, contents in plan.writes.items():
        try:
            _write(path, contents)
        except OSError:
            # Don't leave a new active entry without ownership if the second write fails.
            if path in plan.hook_backups:
                config, previous = plan.hook_backups[path]
                _file(home, config.relative_to(home))
                if sp._raw_file_sha256(config)[2] == plan.writes[config]:
                    _write(config, previous)
                    print(f"[RESTORED] {config}")
            raise
        print(f"[APPLIED] {path}")
    if plan.mode == "remove":
        actions, _ = sp._remove_global_locked(home, tools=plan.tools, with_managed_hooks=True)
        for a in actions:
            print(f"[{a.op}] {a.path} — {a.detail}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tools", required=True, help="Explicit client IDs, comma separated. No auto/all.")
    parser.add_argument("--home", help=argparse.SUPPRESS)
    parser.add_argument("--no-hook", action="store_true")
    parser.add_argument("--no-handoff", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--remove", action="store_true")
    modes.add_argument("--remove-hooks", action="store_true")
    run = parser.add_mutually_exclusive_group(required=True)
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--check", action="store_true")
    run.add_argument("--expect-plan", metavar="SHA256")
    args = parser.parse_args(argv)
    mode = "remove" if args.remove else "remove-hooks" if args.remove_hooks else "install"
    if mode != "install" and (args.no_hook or args.no_handoff):
        parser.error("卸载不能组合安装选项。")
    started = False
    try:
        tools = sp._parse_global_tools_arg(args.tools)
        if not tools:
            raise ValueError("请明确当前客户端，不自动扩展到所有工具。")
        home = (Path(args.home) if args.home else Path.home()).resolve()
        if not home.is_dir():
            raise ValueError("本机用户目录不存在。")

        def collect() -> Plan:
            return preview(home, tools, mode, guard=not args.no_hook, enable_handoff=not args.no_handoff)

        if args.expect_plan is not None:
            if len(args.expect_plan) != 64:
                raise ValueError("需要同一组参数的完整预览指纹。")
            with sp._acquire_target_locks(home, [home / sp.LOCK_REL_DIR / "config-writer"]):
                plan = collect()
                if plan.digest() != args.expect_plan:
                    raise ValueError("[PLAN-STALE] 配置或范围发生变化，未改目标文件，请重新预览。")
                if mode == "install" and plan.guard:
                    for tool in tools:
                        if not hooks.supported(tool):
                            continue
                        hooks.probe(ROOT, tool)
                        print(f"[PROBE=OK] {tool} 放行摘要、拦截整份补丁。外壳与模拟协议已测，未启动客户端。")
                    if collect().digest() != args.expect_plan:
                        raise ValueError("[PLAN-STALE] 协议自检期间配置有变化，未改目标文件，请重新预览。")
                started = True
                _apply(home, plan)
                plan = collect()
        else:
            plan = collect()
        for note in plan.notes:
            print(note)
        for a in plan.actions:
            print(f"[{a.op}] {a.path} — {a.detail}")
        if args.dry_run:
            print(f"[PLAN-DIGEST={plan.digest()}]")
            return 0
        if plan.pending():
            print("[CHECK=PENDING] 仍有待处理项，请重新预览。")
            return 1
        if mode == "install":
            if args.check and plan.guard:
                for tool in tools:
                    if not hooks.supported(tool):
                        continue
                    hooks.probe(ROOT, tool)
                    print(f"[PROBE=OK] {tool} 外壳与模拟协议已测，未启动客户端。")
            print("[CHECK=FILES-OK] 配置文件与运行目录一致。客户端加载、信任与实际触发需另验。")
        else:
            print("[CHECK=NO-PENDING] 已无待执行操作，受保护的跳过项与手工配置仍可能生效。")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        if started:
            print("[PARTIAL] 写入或复验中断，已完成的操作不会自动回滚，请核对原清单并重新预览。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
