"""Edit just our hook group in strict JSON. Never run commands from client settings."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

# Relative to the validated home directory. Antigravity uses named definitions.
HOOKS = {
    "codex": (".codex/hooks.json", "PreToolUse", "Bash"),
    "claude": (".claude/settings.json", "PreToolUse", "Bash|PowerShell"),
    "gemini": (".gemini/settings.json", "BeforeTool", "run_shell_command"),
    "antigravity": (".gemini/config/hooks.json", "PreToolUse", "run_command"),
}
AGY_KEY = "fl-ai-universal-guard"
SCRIPT = "guard_diff_hook.py"


def _paths(root: Path) -> tuple[str, str]:
    exe = Path(sys.executable).absolute().as_posix()
    script = (root / "scripts" / SCRIPT).as_posix()
    # These paths are embedded in a command shared by sh, cmd and other client shells.
    if any(re.search(r'["$%!`\x00-\x1f]', p) for p in (exe, script)):
        raise ValueError("Hook 路径含 Shell 特殊字符，请换用简单的永久目录，或明确跳过 Hook。")
    return exe, script


def supported(tool: str) -> bool:
    return not (os.name == "nt" and tool == "claude")


def _command(root: Path, tool: str, *, legacy: bool = False) -> str:
    exe, script = _paths(root)
    prefix = f'"{exe}" -I -B -X utf8'
    if not legacy:
        if os.name == "nt" and tool in ("codex", "gemini"):
            prefix = "& " + prefix
        # Python exits 2 for a missing script, which some clients treat as a veto.
        fallback = {"antigravity": "print(json.dumps(dict(decision='allow')))",
                    "gemini": "print('{}')"}.get(tool, "None")
        code = ("import json,os,sys,runpy;p=sys.argv.pop(1);"
                "runpy.run_path(p,run_name='__main__') if os.path.isfile(p) else " + fallback)
        prefix += f' -c "{code}"'
    return f'{prefix} "{script}" --protocol {tool}'


def definition(root: Path, tool: str, *, legacy: bool = False) -> dict:
    _, event, matcher = HOOKS[tool]
    command = _command(root, tool, legacy=legacy)
    group = {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}
    return {event: [group]} if tool == "antigravity" else group


def _run(root: Path, tool: str, payload: dict) -> subprocess.CompletedProcess:
    # Only generate from local paths. Never evaluate a command read from settings.
    command = _command(root, tool)
    if not supported(tool):
        raise ValueError("Windows Claude Code 外壳未确认，不自动注册 Hook。")
    if os.name == "nt" and tool in ("codex", "gemini"):
        program = "powershell.exe"
        if tool == "codex":
            # Codex rust-v0.180.0 passes the session PowerShell to command_runner.rs.
            program = shutil.which("pwsh.exe") or program
            command += "\nif ($?) { exit 0 }\nif ($LASTEXITCODE) { exit $LASTEXITCODE }\nexit 1"
        args = [program, "-NoProfile", "-NonInteractive", "-Command", command]
        shell = False
    else:
        args, shell = command, True  # Antigravity uses cmd on Windows. POSIX uses /bin/sh.
    return subprocess.run(args, shell=shell, input=json.dumps(payload), text=True, encoding="utf-8", errors="replace",
                          capture_output=True, timeout=10)


def probe(root: Path, tool: str) -> None:
    """Exercise the packaged Python guard only, through the target shell with synthetic input."""
    for deny, command in ((False, "git diff --stat"), (True, "git diff")):
        if tool == "antigravity":
            payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}
        else:
            name = "run_shell_command" if tool == "gemini" else "Bash"
            payload = {"tool_name": name, "tool_input": {"command": command}}
        p = _run(root, tool, payload)
        out = json.loads(p.stdout or "{}")
        if tool == "claude":
            ok = p.returncode == (2 if deny else 0) and bool(p.stderr.strip()) == deny
        elif tool == "codex":
            decision = out.get("hookSpecificOutput", {}).get("permissionDecision")
            ok = p.returncode == 0 and decision == ("deny" if deny else None)
        else:
            allowed = "allow" if tool == "antigravity" else None
            ok = p.returncode == 0 and out.get("decision") == ("deny" if deny else allowed)
        if not ok:
            raise ValueError(f"{tool} Hook 协议自检失败，已停止。")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("配置有重复 JSON 键，请先核对原文件。")
    return obj


def _invalid(_value):
    raise ValueError("配置中有非标准 JSON 数值。")


_DECODER = json.JSONDecoder(object_pairs_hook=_unique, parse_constant=_invalid)


def _object(text: str) -> dict:
    obj = _DECODER.decode(text)
    if not isinstance(obj, dict):
        raise ValueError("配置必须是 JSON 对象。")
    return obj


def _fingerprint(group: dict) -> str:
    return hashlib.sha256(json.dumps(group, sort_keys=True).encode()).hexdigest()


def _skip(text: str, pos: int) -> int:
    while text[pos] in " \r\n\t":
        pos += 1
    return pos


def _member(text: str, pos: int, key: str | int) -> tuple[int, int, int]:
    """Locate a member and its value in already parsed JSON, preserving unrelated bytes."""
    is_obj = text[pos] == "{"
    pos += 1
    index = 0
    while True:
        start = _skip(text, pos)
        if is_obj:
            name, colon = _DECODER.raw_decode(text, start)
            value = _skip(text, _skip(text, colon) + 1)
        else:
            name, value = index, start
        _, end = _DECODER.raw_decode(text, value)
        if name == key:
            return start, value, end
        pos = _skip(text, end) + 1
        index += 1


def _splice(text: str, parent: list, key: str | int, value: dict | list | None) -> str:
    # Prepend one complete member or remove precisely that member with one adjacent comma.
    pos = _skip(text, 0)
    for part in parent:
        _, pos, _ = _member(text, pos, part)
    if value is not None:
        entry = (json.dumps(key) + ":" if isinstance(key, str) else "") + json.dumps(value, ensure_ascii=False)
        comma = "" if text[_skip(text, pos + 1)] in "}]" else ","
        return text[:pos + 1] + entry + comma + text[pos + 1:]
    start, _, end = _member(text, pos, key)
    following = _skip(text, end)
    if text[following] == ",":
        end = following + 1
    elif text[:start].rstrip().endswith(","):
        start = len(text[:start].rstrip()) - 1
    return text[:start] + text[end:]


class AmbiguousHook(ValueError):
    """An unknown group could be a replacement or a customized guard."""


def edit(root: Path, tool: str, raw: bytes | None, record: bytes | None, *,
         remove: bool = False) -> tuple[bytes | None, bytes | None]:
    """Return new settings and ownership record. Never adopt even an identical manual hook."""
    if remove and record is None:
        return raw, None
    text = raw.decode("utf-8") if raw is not None else "{}\n"
    obj = _object(text)
    _, event, _ = HOOKS[tool]
    named = tool == "antigravity"
    groups = obj if named else obj.get("hooks", {})
    if not isinstance(groups, dict) or (not named and not isinstance(groups.get(event, []), list)):
        raise ValueError(f"{tool} Hook 结构不兼容，保留原配置。")
    if not remove and (obj.get("disableAllHooks") is True or groups.get("enabled") is False):
        raise ValueError(f"{tool} 已禁用 Hook，不自动开启。")
    # Remember other groups with the same matcher so a wholesale command rewrite
    # cannot be mistaken for deletion when the script name disappears.
    neighbors = [] if named else [
        _fingerprint(g) for g in groups.get(event, [])
        if isinstance(g, dict) and g.get("matcher") == HOOKS[tool][2]
    ]
    if record is None:
        if SCRIPT in json.dumps(obj).lower() or (named and AGY_KEY in obj):
            raise ValueError(f"{tool} 已有手工或同名 Hook，保留原配置，请核对后选择 --no-hook。")
        group = definition(root, tool)
        if named:
            parent, key, item = [], AGY_KEY, group
        elif "hooks" not in obj:
            parent, key, item = [], "hooks", {event: [group]}
        elif event not in groups:
            parent, key, item = ["hooks"], event, [group]
        else:
            parent, key, item = ["hooks", event], 0, group
        result = _splice(text, parent, key, item)
        _object(result)
        state = {"tool": tool, "group": _fingerprint(group), "depth": len(parent), "created": raw is None,
                 "neighbors": neighbors}
        return result.encode(), (json.dumps(state, sort_keys=True) + "\n").encode()

    state = _object(record.decode("utf-8"))
    if (set(state) - {"neighbors"} != {"tool", "group", "depth", "created"} or state["tool"] != tool
            or not isinstance(state.get("neighbors", []), list)
            or any(not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v) for v in state.get("neighbors", []))
            or not isinstance(state["group"], str) or not re.fullmatch("[0-9a-f]{64}", state["group"])
            or type(state["depth"]) is not int or state["depth"] not in (0, 1, 2)
            or type(state["created"]) is not bool):
        raise ValueError(f"{tool} Hook 安装记录异常，已保留。")
    candidates = {AGY_KEY: obj.get(AGY_KEY)} if named else dict(enumerate(groups.get(event, [])))
    matches = [k for k, v in candidates.items() if isinstance(v, dict) and SCRIPT in json.dumps(v)
               and _fingerprint(v) == state["group"]]
    serialized = json.dumps(obj).lower()
    if SCRIPT not in serialized and not (named and AGY_KEY in obj):
        if (any(g not in state.get("neighbors", []) for g in neighbors)
                or "--protocol " + tool in serialized or "runpy.run_path" in serialized):
            raise AmbiguousHook(f"{tool} Hook 疑似已修改，保留原配置和记录。")
        return (raw, None) if remove else edit(root, tool, raw, None)
    if len(matches) != 1 or serialized.count(SCRIPT) != 1:
        raise ValueError(f"{tool} Hook 已修改或重复，保留原配置和记录，不自动重装。")
    if not remove:
        if state["group"] != _fingerprint(definition(root, tool)):
            if state["group"] == _fingerprint(definition(root, tool, legacy=True)):
                _, pos, _ = _member(text, _skip(text, 0), AGY_KEY if named else "hooks")
                if not named:
                    _, pos, _ = _member(text, pos, event)
                    _, pos, _ = _member(text, pos, matches[0])
                _, end = _DECODER.raw_decode(text, pos)
                group = definition(root, tool)
                if not named:
                    neighbors.remove(state["group"])
                state["neighbors"] = neighbors
                state["group"] = _fingerprint(group)
                result = text[:pos] + json.dumps(group, ensure_ascii=False) + text[end:]
                return result.encode(), (json.dumps(state, sort_keys=True) + "\n").encode()
            raise ValueError(f"{tool} Hook 来源或解释器变化，请先从原目录预览 --remove-hooks。")
        return raw, record

    parent = [] if named else ["hooks", event]
    key = matches[0]
    if not named and len(candidates) == 1 and state["depth"] < 2:
        parent, key = ["hooks"], event
        if len(groups) == 1 and state["depth"] == 0:
            parent, key = [], "hooks"
    result = _splice(text, parent, key, None)
    if not _object(result) and state["created"]:
        return None, None
    return result.encode(), None
