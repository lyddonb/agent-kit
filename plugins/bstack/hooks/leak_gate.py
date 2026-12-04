"""Leak gate: what a `git commit` or `git push` in a public repo is about to publish, held against the
private repos in the user's own quality books (quality.py leak-check). Observe only: it logs a match
to the weekly flags run and never blocks. It is called by commit_gate.py and push_gate.py.

The books path is the user's own: BSTACK_LEAK_BOOKS, else `books:` in ~/.agents/leak.yaml
(BSTACK_LEAK_CONFIG moves that file). With neither, the gate does nothing and says so once.
What it reads (a diff, a commit message) is data from the repo: it is only ever fed to leak-check."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks  # noqa: E402

CHECK = "leak-gate"
QUALITY = Path(__file__).resolve().parent.parent / "skills" / "qualitydirector" / "scripts" / "quality.py"
MAX_TEXT = 900_000
VISIBILITY_TTL = 24 * 3600
GITHUB_ORIGIN = re.compile(r"(?:https://github\.com/|git@github\.com:/?|ssh://git@github\.com/)"
                           r"([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_][A-Za-z0-9._-]{0,99}?)(?:\.git)?/?$")
HIT = re.compile(r"^-:\d+: (\w+): ", re.M)
_BOOKS_LINE = re.compile(r"^books:\s*'(.*)'\s*$")
SAFE_GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]


def books_dir() -> Path | None:
    env = os.environ.get("BSTACK_LEAK_BOOKS")
    if env:
        return Path(env)
    path = Path(os.environ.get("BSTACK_LEAK_CONFIG") or Path.home() / ".agents" / "leak.yaml")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        m = _BOOKS_LINE.match(line)
        if m and m.group(1):
            return Path(m.group(1))
    return None


def _git(cwd: str, *args: str) -> str | None:
    try:
        out = subprocess.run([*SAFE_GIT, "-C", cwd, *args], capture_output=True, text=True,
                             errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def added_lines(diff: str) -> str:
    return "\n".join(l for l in diff.splitlines() if l.startswith("+"))


def commit_text(cwd: str, command: str) -> str:
    diff = _git(cwd, "diff", "HEAD", "--no-ext-diff", "--no-textconv", "-U0") or ""
    return f"{command}\n{added_lines(diff)}"[:MAX_TEXT]


def push_text(cwd: str, remote: str) -> str | None:
    head = (_git(cwd, "symbolic-ref", "--quiet", f"refs/remotes/{remote}/HEAD") or "").strip()
    base = head[len("refs/remotes/"):] if head.startswith("refs/remotes/") else f"{remote}/main"
    if _git(cwd, "rev-parse", "--verify", "--quiet", base) is None:
        return None
    messages = _git(cwd, "log", "--format=%B", f"{base}..HEAD") or ""
    diff = _git(cwd, "diff", f"{base}...HEAD", "--no-ext-diff", "--no-textconv", "-U0") or ""
    return f"{messages}\n{added_lines(diff)}"[:MAX_TEXT]


def github_slug(cwd: str) -> str | None:
    url = (_git(cwd, "remote", "get-url", "origin") or "").strip()
    m = GITHUB_ORIGIN.fullmatch(url)
    return f"{m[1]}/{m[2]}" if m else None


def is_public(slug: str) -> bool:
    """GitHub's own answer, kept a day. A failed lookup is not public: the gate stays quiet."""
    cache = checks.load_state(CHECK, "visibility")
    seen = cache.get(slug)
    if seen and time.time() - seen[1] < VISIBILITY_TTL:
        return bool(seen[0])
    gh = shutil.which("gh")
    if not gh:
        return False
    try:
        out = subprocess.run([gh, "api", f"repos/{slug}", "--jq", ".private"], capture_output=True,
                             text=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return False
    answer = out.stdout.strip()
    if out.returncode != 0 or answer not in ("true", "false"):
        return False
    cache[slug] = [answer == "false", time.time()]
    checks.save_state(CHECK, "visibility", cache)
    return answer == "false"


def leak_kinds(text: str, books: Path) -> list[str] | None:
    """The kinds of private-repo string leak-check finds in the text, or None when it could not run."""
    uv = shutil.which("uv")
    runner = ([uv, "run", "--no-project", "--quiet", "--python", "3.12", "python"] if uv
              else [sys.executable] if sys.version_info >= (3, 12) else None)
    if runner is None:
        checks.warn(CHECK, "skipped: leak-check needs Python 3.12 (install uv)")
        return None
    try:
        out = subprocess.run([*runner, str(QUALITY), "leak-check", str(books), "-"], input=text,
                             capture_output=True, text=True, errors="replace", timeout=25)
    except (OSError, subprocess.SubprocessError) as e:
        checks.warn(CHECK, f"skipped: leak-check did not finish: {type(e).__name__}")
        return None
    if out.returncode not in (0, 1):
        why = (out.stderr or out.stdout).strip().splitlines()
        checks.warn(CHECK, f"skipped: leak-check could not run: {why[0][:160] if why else out.returncode}")
        return None
    return HIT.findall(out.stdout)


def tell_once_no_books() -> None:
    if not checks.load_state(CHECK, "no-books").get("told"):
        checks.save_state(CHECK, "no-books", {"told": True})
        checks.warn(CHECK, "off: no books configured (set BSTACK_LEAK_BOOKS, or `books: '/path'` in "
                           "~/.agents/leak.yaml), so nothing is checked for private-repo strings before a "
                           "public commit or push")


def scan(kind: str, cwd: str, command: str, text_for, event: dict) -> None:
    """Observe one commit or push. `text_for(cwd)` makes the text to check; None means nothing to check."""
    if checks.mode(CHECK, cwd) == "off":
        return
    books = books_dir()
    if books is None:
        tell_once_no_books()
        return
    slug = github_slug(cwd)
    if not slug or not is_public(slug):
        return
    text = text_for(cwd)
    if not text or not text.strip():
        return
    kinds = leak_kinds(text, books)
    if not kinds:
        return
    found = ", ".join(sorted(set(kinds)))
    session = str(event.get("session_id") or "unknown")
    entries = checks.transcript_entries(event.get("transcript_path") or "")
    checks.log(CHECK, CHECK, "observe",
               f"{len(kinds)} private-repo strings ({found}) in what this {kind} publishes",
               command, session, cwd, checks.session_model(entries))


def commit(event: dict) -> None:
    command = str((event.get("tool_input") or {}).get("command", ""))
    cwd = event.get("cwd") or "."
    scan("commit", cwd, command, lambda c: commit_text(c, command), event)


def push(event: dict, targets: list[tuple[str, str]]) -> None:
    command = str((event.get("tool_input") or {}).get("command", ""))
    for cwd, remote in targets:
        scan("push", cwd, command, lambda c, r=remote: push_text(c, r), event)


def guarded(fn, *args) -> None:
    try:
        fn(*args)
    except Exception as e:  # noqa: BLE001
        checks.warn(CHECK, f"skipped: {e}")
