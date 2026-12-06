"""Leak gate: what a `git commit` or `git push` in a public repo is about to publish, held against the
private repos in the user's own quality books (quality.py leak-check). Observe only: it logs a match
to the weekly flags run and never blocks. commit_gate.py and push_gate.py call it after their own
answer is printed, and it has BUDGET seconds in all.

The books path is the user's own: BSTACK_LEAK_BOOKS, else `books:` in ~/.agents/leak.yaml
(BSTACK_LEAK_CONFIG moves that file), whose `public_names:` list names private repos that may be named
in public. With no books, the gate does nothing and says so once. The repo is untrusted: what it reads
from it (a diff, a commit message, new files) is only ever fed to leak-check, its git config runs
nothing (no fsmonitor, hooks or filters), and its Python and uv config are never used."""
from __future__ import annotations

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checks  # noqa: E402

CHECK = "leak-gate"
QUALITY = Path(__file__).resolve().parent.parent / "skills" / "qualitydirector" / "scripts" / "quality.py"
BUDGET = 5.0
STARTED = time.monotonic()
HOOK_LIMIT = 30.0
LOG_RESERVE = 17.0
MAX_TEXT = 900_000
MAX_BYTES = 900_000
MAX_NEW_FILE = 256_000
VISIBILITY_TTL = 24 * 3600
FAILED_LOOKUP_TTL = 600
GITHUB_ORIGIN = re.compile(r"(?:https://github\.com/|git@github\.com:/?|ssh://git@github\.com/)"
                           r"([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_][A-Za-z0-9._-]{0,99}?)(?:\.git)?/?$")
HIT = re.compile(r"^-:\d+: (\w+): ", re.M)
PUBLIC_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")
_BOOKS_LINE = re.compile(r"^books:\s*'(.*)'\s*$")
_LIST_KEY = re.compile(r"^public_names:\s*(.*)$")
_ITEM = re.compile(r"""^\s+-\s+(['"]?)(.*?)\1\s*$""")
SAFE_GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "log.showSignature=false"]


class OutOfTime(Exception):
    pass


class Budget:
    def __init__(self, seconds: float = BUDGET):
        self.end = time.monotonic() + seconds

    def left(self) -> float:
        return self.end - time.monotonic()


def run(cmd: list[str], budget: Budget, cwd: str | None = None, text_in: str | None = None,
        env: dict | None = None) -> subprocess.CompletedProcess:
    """The command, given what is left of the budget. Its whole process group is killed when time runs out."""
    left = budget.left()
    if left <= 0.05:
        raise OutOfTime
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, text=True, errors="replace", start_new_session=True,
                            stdin=subprocess.PIPE if text_in is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(text_in, timeout=left)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        raise OutOfTime from None
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _config(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []


def config_lines() -> list[str]:
    return _config(Path(os.environ.get("BSTACK_LEAK_CONFIG") or Path.home() / ".agents" / "leak.yaml"))


def books_dir() -> Path | None:
    env = os.environ.get("BSTACK_LEAK_BOOKS")
    if env:
        return Path(env).expanduser().resolve()
    for line in config_lines():
        m = _BOOKS_LINE.match(line)
        if m and m.group(1):
            return Path(m.group(1)).expanduser().resolve()
    return None


def public_names() -> list[str]:
    """`public_names:` as an inline list (`['a', 'b']`) or as `- a` lines under it. Odd names are dropped."""
    lines, names = config_lines(), []
    for i, line in enumerate(lines):
        m = _LIST_KEY.match(line)
        if not m:
            continue
        inline = m.group(1).strip()
        if inline.startswith("[") and inline.endswith("]"):
            names = [part.strip().strip("'\"") for part in inline[1:-1].split(",")]
        else:
            for item in lines[i + 1:]:
                found = _ITEM.match(item)
                if not found:
                    break
                names.append(found.group(2))
        break
    return [n for n in names if PUBLIC_NAME.fullmatch(n)]


class Git:
    """git in the repo with its own config made inert: no fsmonitor, hooks or signature checks, and every filter it names emptied."""

    def __init__(self, cwd: str, budget: Budget):
        self.cwd, self.budget = cwd, budget
        self.prefix = list(SAFE_GIT)
        listed = self("config", "-z", "--get-regexp", r"^filter\.") or ""
        names = {key[len("filter."):key.rfind(".")] for key in (e.split("\n", 1)[0] for e in listed.split("\0"))
                 if key.count(".") >= 2}
        for name in sorted(names):
            for var, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false")):
                self.prefix += ["-c", f"filter.{name}.{var}={value}"]

    def __call__(self, *args: str) -> str | None:
        out = run([*self.prefix, "-C", self.cwd, *args], self.budget)
        return out.stdout if out.returncode == 0 else None


def added_lines(diff: str) -> str:
    return "\n".join(line for line in diff.splitlines() if line.startswith("+"))


def new_files(git: Git) -> str:
    """The content of untracked files that are not ignored: `git add .` in the same command would commit them."""
    top = (git("rev-parse", "--show-toplevel") or "").strip()
    listed = git("-C", top, "ls-files", "--others", "--exclude-standard", "-z") if top else None
    parts, size = [], 0
    for rel in (listed or "").split("\0"):
        if not rel or size >= MAX_TEXT:
            continue
        path = Path(top) / rel
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_NEW_FILE:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if "\0" in text:
            continue
        parts.append(text)
        size += len(text)
    return "\n".join(parts)


def commit_text(git: Git, command: str) -> str:
    diff = git("diff", "HEAD", "--no-ext-diff", "--no-textconv", "-U0") or ""
    return f"{command}\n{added_lines(diff)}\n{new_files(git)}"[:MAX_TEXT]


def push_sources(push) -> tuple[list[str], list[str]]:
    """The local refs a push sends, and the flags whose refs are not scanned (every branch, every tag)."""
    sources, specs = [], list(push.refspecs)
    while specs:
        spec = specs.pop(0).lstrip("+")
        if spec == "tag" and specs:
            sources.append(f"refs/tags/{specs.pop(0)}")
        elif ":" in spec:
            src = spec.split(":", 1)[0]
            if src:
                sources.append(src)
        elif spec:
            sources.append(spec)
    if not push.refspecs and not push.wide:
        sources.append("HEAD")
    return sources, list(push.wide)


def push_text(git: Git, remote: str, sources: list[str]) -> str | None:
    head = (git("symbolic-ref", "--quiet", f"refs/remotes/{remote}/HEAD") or "").strip()
    base = head[len("refs/remotes/"):] if head.startswith("refs/remotes/") else f"{remote}/main"
    if git("rev-parse", "--verify", "--quiet", base) is None:
        return None
    parts, seen = [], set()
    for src in sources:
        sha = (git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{src}^{{commit}}") or "").strip()
        if not sha or sha in seen:
            continue
        seen.add(sha)
        parts.append(git("log", "--no-show-signature", "--format=%B", f"{base}..{sha}") or "")
        parts.append(added_lines(git("diff", f"{base}...{sha}", "--no-ext-diff", "--no-textconv", "-U0") or ""))
    return "\n".join(parts)[:MAX_TEXT]


def github_slug(git: Git) -> str | None:
    url = (git("remote", "get-url", "origin") or "").strip()
    m = GITHUB_ORIGIN.fullmatch(url)
    return f"{m[1]}/{m[2]}" if m else None


def is_public(slug: str, budget: Budget) -> bool:
    """GitHub's own answer, kept a day; a failed lookup is kept ten minutes. Not known means not public."""
    cache = checks.load_state(CHECK, "visibility")
    seen = cache.get(slug)
    if seen and time.time() - seen[1] < (VISIBILITY_TTL if seen[0] is not None else FAILED_LOOKUP_TTL):
        if seen[0] is None:
            checks.warn(CHECK, "skipped: GitHub did not say whether this repo is public (asked again within 10 minutes)")
        return bool(seen[0])
    answer = None
    gh = shutil.which("gh")
    if gh:
        try:
            out = run([gh, "api", f"repos/{slug}", "--jq", ".private"], budget)
            if out.returncode == 0 and out.stdout.strip() in ("true", "false"):
                answer = out.stdout.strip() == "false"
        except OSError:
            pass
        except OutOfTime:
            cache[slug] = [None, time.time()]
            checks.save_state(CHECK, "visibility", cache)
            raise
    cache[slug] = [answer, time.time()]
    checks.save_state(CHECK, "visibility", cache)
    if answer is None:
        checks.warn(CHECK, "skipped: GitHub did not say whether this repo is public")
    return bool(answer)


def interpreter(budget: Budget) -> str | None:
    """A Python 3.12 chosen without the repo: this one, or the one uv finds from the skill's own folder."""
    if sys.version_info >= (3, 12):
        return sys.executable
    uv = shutil.which("uv")
    if not uv:
        return None
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    out = run([uv, "python", "find", "--no-config", "--no-project", "--system", "3.12"], budget,
              cwd=str(QUALITY.parent), env=env)
    found = out.stdout.strip()
    return found if out.returncode == 0 and found and os.path.isabs(found) else None


def leak_kinds(text: str, books: Path, budget: Budget) -> list[str] | None:
    """The kinds of private-repo string leak-check finds in the text, or None when it could not run.
    Nothing leak-check prints about itself is passed on: it can carry the books path."""
    if not books.is_dir():
        checks.warn(CHECK, "skipped: the books folder set for the leak gate is not a folder")
        return None
    python = interpreter(budget)
    if python is None:
        checks.warn(CHECK, "skipped: leak-check needs Python 3.12 (install uv)")
        return None
    names = [f"--public-name={n}" for n in public_names()]
    text = text.replace("\ufffd", "?").encode("utf-8", "replace")[:MAX_BYTES].decode("utf-8", "ignore")
    out = run([python, "-I", str(QUALITY), "leak-check", str(books), "-", *names], budget,
              cwd=str(QUALITY.parent), text_in=text)
    if out.returncode not in (0, 1):
        checks.warn(CHECK, f"skipped: leak-check could not run (exit {out.returncode}); run it by hand on the books")
        return None
    if re.search(r"^-: unreadable: ", out.stdout, re.M):
        checks.warn(CHECK, "skipped: leak-check could not read what this would publish")
        return None
    return HIT.findall(out.stdout)


def tell_once_no_books() -> None:
    if not checks.load_state(CHECK, "no-books").get("told"):
        checks.save_state(CHECK, "no-books", {"told": True})
        checks.warn(CHECK, "off: no books configured (set BSTACK_LEAK_BOOKS, or `books: '/path'` in "
                           "~/.agents/leak.yaml), so nothing is checked for private-repo strings before a "
                           "public commit or push")


def scan(kind: str, cwd: str, command: str, text_for, event: dict, budget: Budget,
         unscanned: list[str] = ()) -> None:
    """Observe one commit or push. `text_for(git)` makes the text to check; None means nothing to check."""
    if checks.mode(CHECK, cwd) == "off":
        return
    books = books_dir()
    if books is None:
        tell_once_no_books()
        return
    git = Git(cwd, budget)
    slug = github_slug(git)
    if not slug or not is_public(slug, budget):
        return
    for flag in unscanned:
        checks.warn(CHECK, f"{flag} not scanned: the gate checks the refs a push names, not every branch or tag")
    text = text_for(git)
    if not text or not text.strip():
        return
    kinds = leak_kinds(text, books, budget)
    if not kinds:
        return
    if time.monotonic() - STARTED > HOOK_LIMIT - LOG_RESERVE:
        checks.warn(CHECK, f"found {len(kinds)} private-repo strings but not logged: out of time")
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
    scan("commit", cwd, command, lambda git: commit_text(git, command), event, Budget())


def push(event: dict, targets: list) -> None:
    """`targets`: (push, remote) for each push in the command, as push_gate parsed it."""
    command = str((event.get("tool_input") or {}).get("command", ""))
    budget = Budget()
    for target, remote in targets:
        sources, unscanned = push_sources(target)
        scan("push", target.cwd, command, lambda git, r=remote, s=sources: push_text(git, r, s), event, budget,
             unscanned)


def guarded(fn, *args) -> None:
    """Runs after the gate has printed its answer. The hook as a whole stays inside Claude Code's 30 s limit:
    the scan starts only while its budget and the ledger's two 8 s calls still fit."""
    if time.monotonic() - STARTED > HOOK_LIMIT - LOG_RESERVE - BUDGET:
        checks.warn(CHECK, "skipped: out of time")
        return
    try:
        fn(*args)
    except OutOfTime:
        checks.warn(CHECK, f"skipped: out of time ({BUDGET:g} s)")
    except Exception as e:  # noqa: BLE001
        checks.warn(CHECK, f"skipped: {type(e).__name__}")
