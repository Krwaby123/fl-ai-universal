#!/usr/bin/env python3
"""Read-only Git patch guard. Fail open on invalid input. No Git, config or filesystem probes."""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import sys
from pathlib import Path
from typing import Any

if sys.platform.startswith("win"):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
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


# Separate shell operators only outside quotes. Preserve Windows backslashes.
TOKEN = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|&&|\|\||[^\s'"();|&<]+|.""", re.S)
HEAD = re.compile(r"[ \t]*head(?:[ \t]+(?:-\d+|-[nc][ \t]*\d+))?[ \t]*(?=$|[;|)\r\n]|&&)")
HEREDOC = re.compile(r"""<<(-?)[ \t]*(['"]?)(\w+)\2(?=\s|$)""")


def _split_command_segments(command: str) -> list[list[str]]:
    segments, tokens, parts, docs = [], [], [], []
    i = 0
    while i < len(command):
        if not parts and command[i] == "#":
            i = command.find("\n", i)
            if i < 0:
                break
        if command.startswith("<<", i) and (doc := HEREDOC.match(command, i)):
            docs.append(("\t*" if doc[1] else "") + re.escape(doc[3]))
            i = doc.end()
            continue
        match = TOKEN.match(command, i)
        word, i = match[0], match.end()
        if word in ("'", '"'):
            raise ValueError("unclosed quote")
        if word.startswith(("'", '"')):
            parts.append(re.sub(r'\\(["\\])', r'\1', word[1:-1]) if word[0] == '"' else word[1:-1])
        elif word.isspace() or word in (";", "|", "||", "&&", "(", ")"):
            if parts:
                tokens.append("".join(parts))
                parts = []
            if tokens and (not word.isspace() or word in "\r\n"):
                if word != "|" or not HEAD.match(command, i):
                    segments.append(tokens)
                tokens = []
            if word == "\n" and docs:
                for end in docs:
                    stop = re.compile("^" + end + r"\r?$", re.M).search(command, i)
                    i = stop.end() if stop else len(command)
                docs = []
        else:
            parts.append(word)
    if parts:
        tokens.append("".join(parts))
    if tokens:
        segments.append(tokens)
    return segments


def _quote_arg(val: str) -> str:
    return f'"{val}"' if any(c.isspace() for c in val) else val


def _build_deny_reason(repo_dir: str | None, opts: list[str], pos: list[str]) -> str:
    safe_diff = Path(__file__).resolve().parent / "safe_diff.py"
    python = "python3" if Path(sys.executable).name.startswith("python3") else "python"
    safe_cmd = f'{python} -X utf8 "{safe_diff}" --repo {_quote_arg(repo_dir) if repo_dir else "."}'
    if any(t in ("--cached", "--staged") for t in opts):
        git_cmd = f"git -C {_quote_arg(repo_dir)}" if repo_dir else "git"
        ref_part = (" " + " ".join(_quote_arg(p) for p in pos)) if pos else ""
        return (
            f"Blocked raw staged git diff. Use `{git_cmd} diff --cached --stat{ref_part}` "
            f"(or `{git_cmd} diff --cached{ref_part} -- <file>`); `safe_diff.py` compares HEAD vs working tree."
        )
    if len(pos) == 1 and ".." in pos[0] and not _is_broad_pathspec(pos[0]):
        spec = _quote_arg(pos[0])
        return f"Blocked raw range git diff. Use `{safe_cmd} --base {spec}` or `git diff --stat {spec}`."
    if len(pos) == 2 and all(re.fullmatch(r"(?:HEAD[~^\d]*|[0-9a-fA-F]{7,64})", p) for p in pos):
        a, b = _quote_arg(pos[0]), _quote_arg(pos[1])
        return f"Blocked raw range git diff. Use `{safe_cmd} --base {a}..{b}` or `git diff --stat {a} {b}`."
    if pos:
        return f"Blocked raw git diff. Use `{safe_cmd}` (add `--base <ref>` for commits), `git diff --stat`, or `-- <file>`."
    return f"Blocked raw git diff. Use `{safe_cmd}` (or `--stat` / `--file <path> --lines A:B`), or `git diff --stat`."


def _check_git_segment(tokens: list[str]) -> str | None:
    idx = 0
    while idx < len(tokens) and ENV_ASSIGN_RE.fullmatch(tokens[idx]):
        idx += 1
    if idx < len(tokens) and tokens[idx] == "time":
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

    if idx >= len(tokens) or tokens[idx] not in ("diff", "show", "log"):
        return None
    verb, args = tokens[idx], tokens[idx + 1:]
    dd = args.index("--") if "--" in args else len(args)
    paths = args[dd + 1:]
    opts = [t for t in args[:dd] if t.startswith("-")]
    pos = [t for t in args[:dd] if not t.startswith("-")]
    flags = {t.split("=", 1)[0] for t in opts}
    patch = flags & PATCH_VETO_FLAGS
    if any(re.fullmatch(r"-U\d+", t) for t in opts):
        patch.add("-U")
    if not patch and flags & (SAFE_SUMMARY_FLAGS | {"-s", "--no-patch"}):
        return None
    if verb == "log" and not patch.difference({"-a", "--text", "--full-index", "--no-quiet", "--ext-diff"}):
        return None
    if verb == "show" and pos and all(":" in p and ".." not in p for p in pos):
        return None
    # No disk probes: a filename is a heuristic, refs and directories can look alike.
    def filename(p: str) -> bool:
        name = posixpath.basename(p.replace("\\", "/"))
        return not _is_broad_pathspec(p) and ".." not in p and (
            bool(re.search(r"\.[\w-]+$", name)) or name in {"LICENSE", "Makefile", "Dockerfile", "README"})
    if paths and not any(_is_broad_pathspec(p) for p in paths):
        if (verb == "diff" and not pos) or all(filename(p) for p in paths):
            return None
    if verb != "diff":
        return f"Blocked unbounded git {verb} patch. Use --stat without patch flags, or limit with -- <file>."
    if dd == len(args) and pos and filename(pos[-1]) and ("/" in pos[-1] or "\\" in pos[-1]):
        return None
    return _build_deny_reason(repo_dir, opts, pos)


def inspect_command(command: str) -> str | None:
    """Return a deny reason if `command` requests an unbounded Git patch, else None."""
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
        parser = _FailOpenParser(description="Guard raw unbounded Git patches.")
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
