"""Claude Code PreToolUse hook: a `git push` whose destination is the remote's default branch.
The destination comes from git's own rules, so a branch that tracks origin/main under
push.default=tracking is caught even when the command names only the branch.
Observe logs it; enforce asks the human, who sees where the push lands."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks  # noqa: E402
import leak_gate  # noqa: E402

CHECK = "push-gate"
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", "|&"}
PREFIXES = {"sudo", "env", "command", "exec", "time", "nohup"}
VALUE_OPTS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][\w-]*)\1")
_ASSIGN = re.compile(r"^[A-Za-z_]\w*=")


@dataclass
class Push:
    cwd: str
    command: str
    remote: str | None = None
    refspecs: list[str] = field(default_factory=list)
    config: dict[str, str] = field(default_factory=dict)
    every_branch: bool = False
    wide: list[str] = field(default_factory=list)


def _strip_heredocs(command: str) -> str:
    out, end = [], None
    for line in command.splitlines():
        if end is not None:
            if line.strip() == end:
                end = None
            continue
        out.append(line)
        m = _HEREDOC.search(line)
        if m:
            end = m.group(2)
    return "\n".join(out)


def _segments(command: str) -> list[list[str]]:
    lexer = shlex.shlex(_strip_heredocs(command).replace("\n", " ; "), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    segs, cur = [], []
    try:
        for tok in lexer:
            if tok in SEPARATORS:
                segs.append(cur)
                cur = []
            else:
                cur.append(tok)
    except ValueError:
        pass
    segs.append(cur)
    return [s for s in segs if s]


def _resolve(base: str, path: str) -> str:
    p = Path(os.path.expanduser(path))
    return str(p if p.is_absolute() else Path(base) / p)


def _parse_push(args: list[str], cwd: str, config: dict, command: str) -> Push | None:
    push = Push(cwd=cwd, command=command, config=dict(config))
    positional, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("-n", "--dry-run"):
            return None
        if a in ("--all", "--mirror", "--branches"):
            push.every_branch = True
            push.wide.append(a)
        elif a == "--tags":
            push.wide.append(a)
        elif a in VALUE_OPTS:
            if a == "--repo" and i + 1 < len(args):
                push.remote = args[i + 1]
            i += 1
        elif a.startswith("--repo="):
            push.remote = a.split("=", 1)[1]
        elif a == "--":
            positional += args[i + 1:]
            break
        elif not a.startswith("-"):
            positional.append(a)
        i += 1
    if positional:
        push.remote = positional[0]
        push.refspecs = positional[1:]
    return push


def find_pushes(command: str, cwd: str) -> list[Push]:
    """Every git push the command runs, with the folder it runs in: `cd` and `-C` are followed."""
    pushes = []
    for seg in _segments(command):
        while seg and (_ASSIGN.match(seg[0]) or seg[0] in PREFIXES):
            seg = seg[1:]
        if not seg:
            continue
        if seg[0] in ("cd", "pushd") and len(seg) > 1:
            cwd = _resolve(cwd, seg[1])
            continue
        if os.path.basename(seg[0]) != "git":
            continue
        here, config, i = cwd, {}, 1
        while i < len(seg) and seg[i].startswith("-"):
            if seg[i] == "-C" and i + 1 < len(seg):
                here, i = _resolve(here, seg[i + 1]), i + 1
            elif seg[i] == "-c" and i + 1 < len(seg):
                key, _, value = seg[i + 1].partition("=")
                config[key.lower()], i = value, i + 1
            elif seg[i] in ("--git-dir", "--work-tree", "--namespace") and i + 1 < len(seg):
                i += 1
            i += 1
        if i < len(seg) and seg[i] == "push":
            push = _parse_push(seg[i + 1:], here, config, command)
            if push:
                pushes.append(push)
    return pushes


class Repo:
    def __init__(self, cwd: str, overrides: dict):
        self.cwd, self.overrides = cwd, overrides

    def git(self, *args: str) -> str | None:
        try:
            out = subprocess.run(["git", "-C", self.cwd, *args], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() if out.returncode == 0 else None

    def config(self, key: str) -> str | None:
        if key.lower() in self.overrides:
            return self.overrides[key.lower()]
        return self.git("config", "--get", key)

    def current(self) -> str | None:
        return self.git("symbolic-ref", "--quiet", "--short", "HEAD")

    def is_branch(self, name: str) -> bool:
        return self.git("rev-parse", "--verify", "--quiet", f"refs/heads/{name}") is not None

    def branches(self) -> list[str]:
        return (self.git("for-each-ref", "--format=%(refname:short)", "refs/heads") or "").splitlines()

    def upstream(self, branch: str) -> tuple[str | None, str | None]:
        merge = self.config(f"branch.{branch}.merge")
        return self.config(f"branch.{branch}.remote"), _short(merge) if merge else None

    def push_remote(self, branch: str | None) -> str:
        return ((branch and self.config(f"branch.{branch}.pushRemote")) or self.config("remote.pushDefault")
                or (branch and self.config(f"branch.{branch}.remote")) or "origin")

    def default_branches(self, remote: str) -> set[str]:
        head = self.git("symbolic-ref", "--quiet", f"refs/remotes/{remote}/HEAD")
        prefix = f"refs/remotes/{remote}/"
        if head and head.startswith(prefix):
            return {head[len(prefix):]}
        return {"main", "master"}


def _short(ref: str) -> str:
    return ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref


def destinations(push: Push) -> tuple[str, set[str], set[str]]:
    """The remote, the branches this push would update there, and that remote's default branches."""
    repo = Repo(push.cwd, push.config)
    current = repo.current()
    remote = push.remote or repo.push_remote(current)
    mode = (repo.config("push.default") or "simple").lower()
    dests: set[str] = set()
    if push.every_branch:
        dests.update(repo.branches())
    for spec in push.refspecs:
        spec = spec.lstrip("+")
        if ":" in spec:
            src, dst = spec.split(":", 1)
            dests.add(_short(dst) if dst else _short(src))
            continue
        if spec == "HEAD":
            if current:
                dests.add(current)
            continue
        name = _short(spec)
        if not repo.is_branch(name):
            continue
        up_remote, up_branch = repo.upstream(name)
        if mode in ("upstream", "tracking") and up_branch and up_remote == remote:
            dests.add(up_branch)
        else:
            dests.add(name)
    if not push.refspecs and not push.every_branch and not repo.config(f"remote.{remote}.push") and current:
        up_remote, up_branch = repo.upstream(current)
        if mode in ("upstream", "tracking"):
            if up_branch:
                dests.add(up_branch)
        elif mode == "current":
            dests.add(current)
        elif mode == "simple":
            if up_remote != remote or up_branch == current:
                dests.add(current)
        elif mode == "matching":
            dests.update(repo.branches())
    return remote, dests, repo.default_branches(remote)


def decide(event: dict) -> dict | None:
    command = str((event.get("tool_input") or {}).get("command", ""))
    if event.get("tool_name") != "Bash" or "push" not in command:
        return None
    cwd = event.get("cwd") or "."
    hits = []
    for push in find_pushes(command, cwd):
        remote, dests, defaults = destinations(push)
        hits += [(push, remote, d) for d in sorted(dests & defaults)]
    if not hits:
        return None
    push, remote, branch = hits[0]
    mode = checks.mode(CHECK, push.cwd)
    if mode == "off":
        return None
    reason = f"this git push updates {branch} on {remote}, its default branch, from {push.cwd}"
    session = str(event.get("session_id") or "unknown")
    if mode == "observe":
        entries = checks.transcript_entries(event.get("transcript_path") or "")
        checks.log(CHECK, CHECK, "observe", reason, command, session, push.cwd, checks.session_model(entries))
        return None
    current = Repo(push.cwd, push.config).current()
    current = current if current and current != branch else "<branch>"
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": (
            f"bstack push gate: {reason}. Work reaches {branch} through a pull request. If this "
            f"branch tracks {remote}/{branch}, `git push {remote} <branch>` follows that upstream; push "
            f"to a branch of its own with `git push -u {remote} HEAD:refs/heads/{current}`. Approve only "
            f"if you asked for this push to {branch}."),
    }}


def leak_targets(event: dict) -> list[tuple[Push, str]]:
    command = str((event.get("tool_input") or {}).get("command", ""))
    if event.get("tool_name") != "Bash" or "push" not in command:
        return []
    targets = []
    for push in find_pushes(command, event.get("cwd") or "."):
        repo = Repo(push.cwd, push.config)
        targets.append((push, push.remote or repo.push_remote(repo.current())))
    return targets


def main() -> int:
    try:
        event = json.load(sys.stdin)
        out = decide(event)
    except Exception as e:  # noqa: BLE001
        checks.warn(CHECK, f"skipped: {e}")
        return 0
    if out:
        print(json.dumps(out), flush=True)
    leak_gate.guarded(lambda: leak_gate.push(event, leak_targets(event)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
