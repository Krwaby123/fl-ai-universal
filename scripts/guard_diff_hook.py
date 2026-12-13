#!/usr/bin/env python3
"""Optional cross-client PreToolUse/BeforeTool hook guarding raw unbounded `git diff`.

Lightweight habit guardrail (<=250 lines, stdlib-only, read-only, no Git/disk/config I/O).
Fail-open after startup (bad args/JSON/quotes exit 0, never exit 2); unregister hooks before
moving or deleting this repo (missing script makes Python exit 2).
Known boundaries: combined short flags (`-wp`, `-wU3`), nested wrappers (`bash -c`, `$()`).
"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
import posixpath
import re
from pathlib import Path
from typing import Any

if sys.platform.startswith("win"):
    for _name in ("stdin", "stdout", "stderr"):
        _s = getattr(sys, _name, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            try:
                _s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

VALID_PROTOCOLS = ("antigravity", "claude", "codex", "gemini", "cli")
ENV_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)

# Pure summary / non-patch flags (excludes `--exit-code`, which still outputs full patches).
SAFE_SUMMARY_FLAGS = frozenset(
    "--quiet --stat --numstat --shortstat --name-only --name-status --summary --check --dirstat --raw".split()
)

# Explicit patch-enabling / non-quiet flags (checked ONLY after `diff` and before `--`).
PATCH_VETO_FLAGS = frozenset(
    "-p --patch -u -U --unified --binary --text -a --no-quiet --word-diff --color-words "
    "--full-index --ext-diff --cc -c --patch-with-stat --patch-with-raw --patch-with-summary".split()
)
GIT_GLOBAL_OPTS_WITH_ARG = frozenset("-C -c --git-dir --work-tree --namespace --super-prefix --config-env".split())
SHELL_TOOLS = {
    "antigravity": frozenset({"run_command"}),
    "claude": frozenset({"Bash", "PowerShell"}),
    "codex": frozenset({"Bash", "PowerShell"}),
    "gemini": frozenset({"run_shell_command"}),
}


class _FailOpenParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def _is_broad_pathspec(pathspec: str) -> bool:
    raw = pathspec.strip()
    if not raw or raw.startswith(":") or any(c in raw for c in "*?["):
        return True
    norm = posixpath.normpath(raw.replace("\\", "/"))
    return norm in (".", "..") or norm.startswith("../") or norm.lstrip("/") == ""


def _split_command_segments(command: str) -> list[list[str]]:
    """Split top-level shell segments without eating Windows backslashes; skip `#` comments."""
    segments: list[list[str]] = []
    tokens: list[str] = []
    buf: list[str] = []
    in_tok, quote = False, None
    i, n = 0, len(command)

    while i < n:
        ch = command[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n and command[i + 1] in ('"', "\\"):
                buf.append(command[i + 1])
                i += 2
            elif ch == quote:
                quote = None
                i += 1
            else:
                buf.append(ch)
                i += 1
        elif ch in ("'", '"'):
            quote, in_tok = ch, True
            i += 1
        elif ch == "#" and not in_tok:
            while i < n and command[i] not in ("\n", "\r"):
                i += 1
        elif ch.isspace() or ch in (";", "\n", "\r", "|") or (ch == "&" and i + 1 < n and command[i + 1] == "&"):
            if in_tok:
                tokens.append("".join(buf))
                buf.clear()
                in_tok = False
            if ch in (";", "\n", "\r", "|", "&") and tokens:
                segments.append(tokens)
                tokens = []
            i += 2 if ch in ("|", "&") and i + 1 < n and command[i + 1] == ch else 1
        else:
            buf.append(ch)
            in_tok = True
            i += 1

    if quote is not None:
        raise ValueError("unclosed quote")
    if in_tok:
        tokens.append("".join(buf))
    if tokens:
        segments.append(tokens)
    return segments


def _quote_arg(val: str) -> str:
    return f'"{val}"' if any(c.isspace() for c in val) else val


def _build_deny_reason(repo_dir: str | None, opts: list[str], pos: list[str]) -> str:
    safe_diff = Path(__file__).resolve().parent / "safe_diff.py"
    safe_cmd = f'python -X utf8 "{safe_diff}" --repo {_quote_arg(repo_dir) if repo_dir else "."}'

    if any(t in ("--cached", "--staged") for t in opts):
        git_cmd = f"git -C {_quote_arg(repo_dir)}" if repo_dir else "git"
        ref_part = (" " + " ".join(_quote_arg(p) for p in pos)) if pos else ""
        return (
            f"Blocked raw staged git diff. Use `{git_cmd} diff --cached --stat{ref_part}` "
            f"(or `{git_cmd} diff --cached{ref_part} -- <file>`); `safe_diff.py` compares HEAD vs working tree."
        )
    if len(pos) == 1 and ".." in pos[0]:
        spec = _quote_arg(pos[0])
        return f"Blocked raw range git diff. Use `{safe_cmd} --base {spec}` or `git diff --stat {spec}`."
    if len(pos) == 2:
        a, b = _quote_arg(pos[0]), _quote_arg(pos[1])
        return f"Blocked raw range git diff. Use `{safe_cmd} --base {a}..{b}` or `git diff --stat {a} {b}`."
    if len(pos) == 1:
        return f"Blocked raw git diff. Use `{safe_cmd}` (add `--base <ref>` for commits), `git diff --stat`, or `-- <file>`."
    return f"Blocked raw git diff. Use `{safe_cmd}` (or `--stat` / `--file <path> --lines A:B`), or `git diff --stat`."


def _check_git_segment(tokens: list[str]) -> str | None:
    idx = 0
    while idx < len(tokens) and ENV_ASSIGN_RE.fullmatch(tokens[idx]):
        idx += 1
    if idx < len(tokens) and tokens[idx] == "&":
        idx += 1  # PowerShell `& git ...`
    if idx >= len(tokens):
        return None
    exe = tokens[idx][1:] if tokens[idx].startswith("&") and len(tokens[idx]) > 1 else tokens[idx]
    if os.path.basename(exe.replace("\\", "/")).lower() not in ("git", "git.exe"):
        return None
    idx += 1

    # Skip Git global options before finding `diff` (prevents global `-c k=v` confusion).
    repo_dir: str | None = None
    while idx < len(tokens) and tokens[idx].startswith("-") and tokens[idx] != "--":
        tok = tokens[idx]
        if tok == "-C" and idx + 1 < len(tokens):
            repo_dir = os.path.join(repo_dir, tokens[idx + 1]) if repo_dir else tokens[idx + 1]
            idx += 2
        elif tok.startswith("-C") and len(tok) > 2:
            repo_dir = os.path.join(repo_dir, tok[2:]) if repo_dir else tok[2:]
            idx += 1
        else:
            idx += 2 if tok in GIT_GLOBAL_OPTS_WITH_ARG else 1

    if idx >= len(tokens) or tokens[idx] != "diff":
        return None

    diff_args = tokens[idx + 1 :]
    dd_pos = diff_args.index("--") if "--" in diff_args else len(diff_args)
    before_dd, paths_after_dd = diff_args[:dd_pos], diff_args[dd_pos + 1 :]
    opts = [t for t in before_dd if t.startswith("-")]
    pos = [t for t in before_dd if not t.startswith("-")]

    # Accepted exception: explicit non-broad, non-glob pathspecs after `--`.
    if paths_after_dd and not any(_is_broad_pathspec(p) for p in paths_after_dd):
        return None
    has_summary = any(t.split("=", 1)[0] in SAFE_SUMMARY_FLAGS for t in opts)
    has_patch = any(
        t.split("=", 1)[0] in PATCH_VETO_FLAGS or (t.startswith("-U") and len(t) > 2 and t[2:].isdigit())
        for t in opts
    )
    return None if (has_summary and not has_patch) else _build_deny_reason(repo_dir, opts, pos)


def inspect_command(command: str) -> str | None:
    """Return a deny reason if `command` runs a raw unbounded `git diff`, else None."""
    if not isinstance(command, str) or not command.strip():
        return None
    return next((r for seg in _split_command_segments(command) if (r := _check_git_segment(seg))), None)


def _extract_command(protocol: str, payload: dict[str, Any]) -> str | None:
    if protocol == "antigravity":
        tc = payload.get("toolCall")
        args = tc.get("args") if isinstance(tc, dict) and tc.get("name") in (None, "run_command") else None
        return args.get("CommandLine") if isinstance(args, dict) and isinstance(args.get("CommandLine"), str) else None
    if protocol == "cli" and isinstance(payload.get("command"), str):
        return payload["command"]
    allowed = SHELL_TOOLS.get(protocol)
    if allowed is not None and payload.get("tool_name") not in (None, *allowed):
        return None
    ti = payload.get("tool_input")
    return ti.get("command") if isinstance(ti, dict) and isinstance(ti.get("command"), str) else None


def _emit_decision(protocol: str, reason: str | None) -> int:
    if protocol in ("antigravity", "gemini"):
        out = {"decision": "deny", "reason": reason} if reason else ({"decision": "allow"} if protocol == "antigravity" else {})
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        return 0
    if protocol == "codex":
        if reason:
            sys.stdout.write(json.dumps({
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason,
                }
            }, ensure_ascii=False) + "\n")
        return 0
    if reason:
        sys.stderr.write(reason + "\n")
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    protocol: str | None = None
    try:
        parser = _FailOpenParser(description="Guard raw unbounded `git diff` commands.")
        parser.add_argument("--protocol", choices=VALID_PROTOCOLS)
        parser.add_argument("--check", metavar="CMD")
        args = parser.parse_args(argv)
        protocol = args.protocol or ("cli" if args.check is not None else None)
        if protocol is None:
            return 0
        if args.check is not None:
            return _emit_decision(protocol, inspect_command(args.check))
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        cmd = _extract_command(protocol, payload) if isinstance(payload, dict) else None
        return _emit_decision(protocol, inspect_command(cmd or ""))
    except (SystemExit, Exception):
        return _emit_decision(protocol, None) if protocol in ("antigravity", "gemini") else 0


if __name__ == "__main__":
    raise SystemExit(main())
