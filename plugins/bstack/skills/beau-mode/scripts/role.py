#!/usr/bin/env python3
"""Print the model entry for a subagent role in one tool.

Usage:
    python3 role.py ROLE --tool TOOL --project PROJECT_ROOT/.agents/roles.yaml [--user FILE]

Reads the project's roles file, then the user's ~/.agents/roles.yaml. The first file
with an entry for ROLE under TOOL wins. Prints one entry per line (a list prints one line per
item). Prints `inherit` when no file has an entry. Exit 2 on a bad tool, role or file.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional

TOOLS = ("claude-code", "cursor", "codex", "pi", "opencode")
ROLES = ("code", "judgment", "explorer", "reviewers")
EMPTY = ("{}", "[]")
INHERIT = "inherit"
KEY = re.compile(r"^(\s*)([A-Za-z0-9_.-]+):\s*(.*)$")
ITEM = re.compile(r"^(\s*)-\s+(.*)$")


class RolesError(ValueError):
    pass


def scalar(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def strip_comment(line: str) -> str:
    quote: Optional[str] = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def flow_list(text: str) -> List[str]:
    parts, current, quote = [], "", None
    for ch in text.strip()[1:-1]:
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == ",":
            parts.append(current)
            current = ""
            continue
        current += ch
    parts.append(current)
    return [scalar(part) for part in parts if part.strip()]


def parse_roles(text: str) -> Dict[str, Dict[str, List[str]]]:
    """Parse the `roles:` map: role -> tool -> list of entries. A scalar is a one-entry list."""
    roles: Dict[str, Dict[str, List[str]]] = {}
    in_roles = False
    role: Optional[str] = None
    tool: Optional[str] = None
    role_indent: Optional[int] = None
    tool_indent: Optional[int] = None
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = strip_comment(raw).rstrip()
        if not line.strip() or line.strip() in ("---", "..."):
            continue
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise RolesError(f"line {number}: a tab in the indentation; YAML indents with spaces")
        item = ITEM.match(line)
        if item:
            if role is None or tool is None:
                raise RolesError(f"line {number}: a list item outside a tool entry")
            roles[role][tool].append(scalar(item.group(2)))
            continue
        key = KEY.match(line)
        if not key:
            raise RolesError(f"line {number}: not a key or a list item: {raw.strip()}")
        indent, name, value = len(key.group(1)), key.group(2), key.group(3)
        if indent == 0:
            in_roles = name == "roles"
            role = tool = None
            if in_roles and value:
                raise RolesError(f"line {number}: `roles:` must hold a map")
        elif not in_roles:
            continue
        elif indent == (role_indent := role_indent or indent):
            if value and value not in EMPTY:
                raise RolesError(f"line {number}: role `{name}` must hold a map of tools")
            role, tool = name, None
            roles.setdefault(role, {})
        elif role is not None and indent > role_indent and indent == (tool_indent := tool_indent or indent):
            tool = name
            if value in EMPTY:
                roles[role][tool] = []
            elif value.startswith("["):
                roles[role][tool] = flow_list(value)
            elif value:
                roles[role][tool] = [scalar(value)]
            else:
                roles[role][tool] = []
        else:
            raise RolesError(f"line {number}: unexpected nesting: {raw.strip()}")
    return roles


def load(path: Optional[Path]) -> Dict[str, Dict[str, List[str]]]:
    if path is None or not path.is_file():
        return {}
    try:
        return parse_roles(path.read_text())
    except RolesError as err:
        raise RolesError(f"{path}: {err}") from None


def lookup(role: str, tool: str, files: List[Optional[Path]]) -> List[str]:
    for path in files:
        entries = load(path).get(role, {}).get(tool, [])
        entries = [e for e in entries if e and e.lower() not in ("null", "~")]
        if entries:
            return entries
    return [INHERIT]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("role")
    parser.add_argument("--tool", required=True, help="one of: " + ", ".join(TOOLS))
    parser.add_argument("--project", type=Path, required=True,
                        help="the project's roles file, PROJECT_ROOT/.agents/roles.yaml (it may not exist)")
    parser.add_argument("--user", type=Path, default=Path.home() / ".agents/roles.yaml")
    args = parser.parse_args(argv)
    if args.tool not in TOOLS:
        print(f"role.py: unknown tool `{args.tool}`; use one of {', '.join(TOOLS)}", file=sys.stderr)
        return 2
    if args.role not in ROLES:
        print(f"role.py: unknown role `{args.role}`; use one of {', '.join(ROLES)}", file=sys.stderr)
        return 2
    try:
        entries = lookup(args.role, args.tool, [args.project, args.user])
    except RolesError as err:
        print(f"role.py: {err}", file=sys.stderr)
        return 2
    print("\n".join(entries))
    return 0


if __name__ == "__main__":
    sys.exit(main())
