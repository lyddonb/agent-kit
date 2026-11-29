#!/usr/bin/env python3
"""roadmap.py - print every open item in your repos' ROADMAP.md files, with the merged pull
requests that name each one. Read-only: it sends nothing and edits nothing.

  python3 roadmap.py PATH [PATH ...] [--no-pulls] [--json]

Each PATH is a git repo, or a folder whose direct subfolders are git repos, read the same way as
inflight.py. Each repo's ROADMAP.md is read as its remote default branch has it (origin/HEAD,
else origin/main or origin/master), so run git fetch first. With no remote default branch it
reads the working tree's copy and says so.

An item is one of:

  entry  a ### heading that starts with an id and a full stop ("### R51. Title", "### M0 unit 9.
         Title"). Its fields are the **Label:** lines under it, each running to the next field or
         blank line: Status (or Progress), the trigger (Prioritize when, Opens when, Starts when)
         and Depends on (or Blocked by).
  row    a row of a table whose header has a Status, Opens when or Starts when column. The id is
         the ID column, else the first cell's leading id ("1b.", "A0.", "M1."), else its name.

An item is done only on an explicit marker: a heading that ends in "- Done", a line that starts
**Done YYYY-MM-DD, a Status line or Status cell that starts with "Done", an Opens when or Starts
when cell that starts with "Done" in a table with no Status column, or "(done" in a row's name.
Everything else is open, and its status and trigger are printed as written so the reader judges
them. A **Status:** paragraph outside any item is printed with its section.

For each open item whose id has a digit, it lists the merged pull requests whose title or branch
names that id as a whole token, from one gh pr list per repo. A row with a "Lands in" column also
searches the repos it names. Ids repeat across repos (R1), so no other repo is searched.

A repo with no ROADMAP.md is named and skipped. A roadmap it cannot read, one with no items, or a pull request list it cannot read is listed
under "Could not read" and the exit code is 1.

Test hook: ROADMAP_GH names the gh binary (default: gh on PATH).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inflight import default_ref, find_repos, git, github_slug  # noqa: E402

ROADMAP = "ROADMAP.md"
PULL_LIMIT = 1000
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
ENTRY_HEADING = re.compile(
    r"^(?P<id>[A-Za-z][A-Za-z0-9.]*\d[A-Za-z0-9.]*(?: [a-z]+ \d+)?|[A-Z][a-z]+ unit \d+)\.\s+(?P<title>.+)$")
DONE_HEADING = re.compile(r"\s+[—–-]+\s*done\.?$", re.IGNORECASE)
DONE_LINE = re.compile(r"^\*\*Done\s+\d{4}-\d{2}-\d{2}")
FIELD = re.compile(r"^\*\*(?P<label>[A-Z][A-Za-z ]*?)(?:\s*\((?P<note>[^)]*)\))?:\*\*\s*(?P<text>.*)$")
STARTS_DONE = re.compile(r"^done\b", re.IGNORECASE)
NAME_DONE = re.compile(r"\(done\b", re.IGNORECASE)
ROW_ID = re.compile(r"^(?P<id>[A-Z]?\d+[a-z]?(?:\.\d+)*|[A-Z]\d+(?:\.\d+)*)\.\s+(?P<title>.*)$")
PRIORITY = re.compile(r"^(P[0-9])\b")
STATUS_LABELS = {"status", "progress"}
TRIGGER_LABELS = {"prioritize when", "opens when", "starts when"}
DEPENDS_LABELS = {"depends on", "blocked by"}
DEPENDS_COLUMNS = {"depends on", "dependencies to weigh"}


@dataclass
class Item:
    repo: str
    id: str
    title: str
    kind: str
    line: int
    section: str
    priority: str | None = None
    done: bool = False
    status: str | None = None
    trigger_label: str | None = None
    trigger: str | None = None
    depends: str | None = None
    lands_in: list[str] = field(default_factory=list)
    pulls: list[dict] | None = None
    pulls_note: str | None = None


@dataclass
class Note:
    repo: str
    section: str
    line: int
    label: str
    text: str


@dataclass
class Problem:
    repo: str
    source: str
    message: str


@dataclass
class RepoRoadmap:
    name: str
    path: Path
    source: str
    items: list[Item] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)


@dataclass
class Report:
    repos: list[RepoRoadmap] = field(default_factory=list)
    without: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("**", "")).strip()


def split_row(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def label_of(match: re.Match) -> str:
    label = match.group("label").strip()
    return f"{label} ({match.group('note')})" if match.group("note") else label


class Parser:
    def __init__(self, repo: str, text: str):
        self.repo = repo
        self.lines = text.splitlines()
        self.items: list[Item] = []
        self.notes: list[Note] = []
        self.h1: str | None = None
        self.h2: str | None = None
        self.seen_h1 = False
        self.entry: Item | None = None
        self.open_field: tuple[object, str] | None = None

    def section(self) -> str:
        return " / ".join(p for p in (self.h1, self.h2) if p) or "(top)"

    def priority(self) -> str | None:
        match = PRIORITY.match(self.h2 or "")
        return match.group(1) if match else None

    def parse(self) -> tuple[list[Item], list[Note]]:
        i = 0
        while i < len(self.lines):
            line = self.lines[i]
            if line.lstrip().startswith("|"):
                end = i
                while end < len(self.lines) and self.lines[end].lstrip().startswith("|"):
                    end += 1
                self.table(i, end)
                self.open_field = None
                i = end
                continue
            self.text_line(i, line)
            i += 1
        return self.items, self.notes

    def text_line(self, i: int, line: str) -> None:
        heading = HEADING.match(line)
        if heading:
            self.heading(i, len(heading.group(1)), heading.group(2))
            return
        stripped = line.strip()
        if not stripped:
            self.open_field = None
            return
        if self.entry and DONE_LINE.match(stripped):
            self.entry.done = True
            self.open_field = None
            return
        match = FIELD.match(stripped)
        if match:
            self.field(i, match)
            return
        if self.open_field:
            target, attr = self.open_field
            setattr(target, attr, clean(f"{getattr(target, attr)} {stripped}"))

    def heading(self, i: int, level: int, text: str) -> None:
        self.entry = None
        self.open_field = None
        if level == 1:
            if self.seen_h1:
                self.h1 = clean(text)
            self.seen_h1 = True
            self.h2 = None
        elif level == 2:
            self.h2 = clean(text)
        elif level == 3:
            done = bool(DONE_HEADING.search(text))
            match = ENTRY_HEADING.match(DONE_HEADING.sub("", text))
            if match:
                self.entry = Item(self.repo, match.group("id"), clean(match.group("title")), "entry", i + 1,
                                  self.section(), self.priority(), done)
                self.items.append(self.entry)

    def field(self, i: int, match: re.Match) -> None:
        name = match.group("label").strip().lower()
        text = clean(match.group("text"))
        self.open_field = None
        if self.entry is None:
            if name in STATUS_LABELS:
                note = Note(self.repo, self.section(), i + 1, label_of(match), text)
                self.notes.append(note)
                self.open_field = (note, "text")
            return
        entry = self.entry
        if name in STATUS_LABELS:
            entry.status = f"{entry.status} / {text}" if entry.status else text
            if STARTS_DONE.match(text):
                entry.done = True
            self.open_field = (entry, "status")
        elif name in TRIGGER_LABELS:
            entry.trigger_label = match.group("label").strip()
            entry.trigger = text
            self.open_field = (entry, "trigger")
        elif name in DEPENDS_LABELS:
            entry.depends = f"{entry.depends}; {text}" if entry.depends else text
            self.open_field = (entry, "depends")

    def table(self, start: int, end: int) -> None:
        if end - start < 3 or not re.fullmatch(r"[\s|:-]+", self.lines[start + 1]):
            return
        header = [clean(c).lower() for c in split_row(self.lines[start])]
        col = {name: n for n, name in enumerate(header)}
        status = col.get("status")
        trigger_name = next((h for h in header if h in TRIGGER_LABELS), None)
        if status is None and trigger_name is None:
            return
        trigger = col.get(trigger_name) if trigger_name else None
        depends = next((col[h] for h in header if h in DEPENDS_COLUMNS), None)
        lands = col.get("lands in")
        id_col = col.get("id")
        for n in range(start + 2, end):
            cells = split_row(self.lines[n])
            cells += [""] * (len(header) - len(cells))
            if id_col is not None:
                item_id = clean(cells[id_col])
                title = clean(cells[id_col + 1]) if id_col + 1 < len(cells) else ""
            else:
                name = clean(cells[0])
                match = ROW_ID.match(name)
                if match:
                    item_id, title = match.group("id"), match.group("title")
                else:
                    item_id = re.split(r"\s+\(", name, maxsplit=1)[0]
                    title = name
            if not item_id:
                continue
            item = Item(self.repo, item_id, title, "row", n + 1, self.section())
            item.status = clean(cells[status]) if status is not None else None
            if trigger is not None:
                item.trigger_label = trigger_name.capitalize()
                item.trigger = clean(cells[trigger])
            if depends is not None:
                item.depends = clean(cells[depends])
            if lands is not None:
                item.lands_in = [r.strip() for r in re.split(r",|\band\b", clean(cells[lands])) if r.strip()]
            item.done = bool(
                (item.status is not None and STARTS_DONE.match(item.status))
                or (status is None and item.trigger is not None and STARTS_DONE.match(item.trigger))
                or NAME_DONE.search(clean(cells[0])))
            self.items.append(item)


def parse_roadmap(repo: str, text: str) -> tuple[list[Item], list[Note]]:
    return Parser(repo, text).parse()


def id_pattern(item_id: str) -> re.Pattern | None:
    if not re.search(r"\d", item_id) or not re.search(r"[A-Za-z]", item_id):
        return None
    tokens = re.findall(r"[A-Za-z0-9]+", item_id)
    body = r"[\s._/-]+".join(re.escape(t) for t in tokens)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9]|[._-][0-9])", re.IGNORECASE)


def names_id(pattern: re.Pattern, pull: dict) -> bool:
    return bool(pattern.search(pull.get("title") or "") or pattern.search(pull.get("headRefName") or ""))


def read_merged(path: Path, gh: str | None) -> tuple[list[dict] | None, str | None]:
    slug = github_slug(path)
    if not slug:
        return None, "no GitHub remote, so no pull requests were read"
    if not gh:
        return None, "cannot find the gh CLI, so no pull requests were read"
    proc = subprocess.run([gh, "pr", "list", "--repo", slug, "--state", "merged", "--limit", str(PULL_LIMIT),
                           "--json", "number,title,headRefName,mergedAt"], capture_output=True, text=True)
    if proc.returncode != 0:
        return None, (proc.stderr.strip().splitlines() or [f"gh exited {proc.returncode}"])[-1]
    try:
        pulls = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return None, "gh output is not JSON"
    if len(pulls) >= PULL_LIMIT:
        return None, f"gh returned {PULL_LIMIT} merged pull requests, the limit, so older ones were not read"
    return pulls, None


def read_roadmap(path: Path) -> tuple[str | None, str]:
    ref = default_ref(path)
    if ref is None:
        file = path / ROADMAP
        return (file.read_text() if file.is_file() else None), "working tree (no origin default branch)"
    if git(path, "cat-file", "-e", f"{ref}:{ROADMAP}") is None:
        return None, ref
    text = git(path, "show", f"{ref}:{ROADMAP}")
    if text is None:
        raise OSError(f"git show {ref}:{ROADMAP} failed")
    return text, ref


def attach_pulls(report: Report) -> None:
    gh = shutil.which(os.environ.get("ROADMAP_GH") or "gh")
    cache: dict[str, tuple[list[dict] | None, str | None]] = {}
    by_name = {r.name: r for r in report.repos}

    def merged(name: str) -> tuple[list[dict] | None, str | None]:
        if name not in cache:
            cache[name] = read_merged(by_name[name].path, gh)
            if cache[name][0] is None:
                report.problems.append(Problem(name, "gh pr list --state merged", cache[name][1]))
        return cache[name]

    for repo in report.repos:
        for item in repo.items:
            if item.done:
                continue
            pattern = id_pattern(item.id)
            if pattern is None:
                item.pulls_note = "no id to search for"
                continue
            found, unread = [], []
            for name in [repo.name] + [r for r in item.lands_in if r in by_name and r != repo.name]:
                pulls, why = merged(name)
                if pulls is None:
                    unread.append(name)
                    continue
                for p in sorted(pulls, key=lambda p: p.get("number", 0)):
                    if names_id(pattern, p):
                        found.append({"repo": name, "number": p.get("number"), "title": p.get("title", ""),
                                      "branch": p.get("headRefName", ""), "merged_at": p.get("mergedAt")})
            item.pulls = None if repo.name in unread else found
            if unread:
                item.pulls_note = f"not read: {', '.join(unread)}"


def collect(paths: list[str], pulls: bool = True) -> Report:
    report = Report()
    for path in find_repos(paths):
        try:
            text, source = read_roadmap(path)
        except OSError as exc:
            report.problems.append(Problem(path.name, ROADMAP, str(exc)))
            continue
        if text is None:
            report.without.append(path.name)
            continue
        items, notes = parse_roadmap(path.name, text)
        if not items:
            report.problems.append(Problem(path.name, f"{ROADMAP} at {source}",
                                           "no items found, so its format is not one this script reads"))
        report.repos.append(RepoRoadmap(path.name, path, source, items, notes))
    if pulls:
        attach_pulls(report)
    return report


def pull_text(item: Item, home: str) -> str:
    if item.pulls is None:
        return f"merged PRs: not searched ({item.pulls_note})" if item.pulls_note else ""
    names = [f"{'' if p['repo'] == home else p['repo']}#{p['number']} {p['title']}" for p in item.pulls]
    text = "merged PRs: " + ("; ".join(names) if names else "none name it")
    return f"{text} ({item.pulls_note})" if item.pulls_note else text


def render(report: Report, pulls: bool = True) -> str:
    out = ["# Open roadmap items", ""]
    summary = ", ".join(f"{r.name} {sum(not i.done for i in r.items)} open of {len(r.items)}" for r in report.repos)
    out.append(f"Read {len(report.repos)} roadmaps: {summary or 'none'}.")
    if report.without:
        out.append(f"No {ROADMAP}: {', '.join(report.without)}.")
    if not pulls:
        out.append("Merged pull requests were not searched (--no-pulls).")
    out.append("")
    for repo in report.repos:
        open_items = [i for i in repo.items if not i.done]
        out += [f"## {repo.name} ({ROADMAP} at {repo.source}): {len(open_items)} open, "
                f"{len(repo.items) - len(open_items)} done", ""]
        sections = list(dict.fromkeys([i.section for i in open_items] + [n.section for n in repo.notes]))
        for section in sections:
            out += [f"### {section}", ""]
            for note in (n for n in repo.notes if n.section == section):
                out.append(f"- Section {note.label.lower()}: {note.text} ({ROADMAP}:{note.line})")
            for item in (i for i in open_items if i.section == section):
                priority = f" ({item.priority})" if item.priority else ""
                out.append(f"- **{item.id}**{priority} {item.title} ({ROADMAP}:{item.line})")
                if item.status is not None:
                    out.append(f"  - status: {item.status or '(empty)'}")
                if item.trigger is not None:
                    out.append(f"  - {item.trigger_label.lower()}: {item.trigger or '(empty)'}")
                if item.depends is not None:
                    out.append(f"  - depends on: {item.depends or '(empty)'}")
                line = pull_text(item, repo.name)
                if line:
                    out.append(f"  - {line}")
            out.append("")
        done = [i.id for i in repo.items if i.done]
        out += [f"Done: {', '.join(done) if done else 'none'}.", ""]
    if report.problems:
        out += [f"## Could not read ({len(report.problems)})", ""]
        out += [f"- {p.repo}: {p.source}: {p.message}" for p in report.problems]
        out.append("")
    return "\n".join(out)


def as_json(report: Report) -> str:
    return json.dumps({
        "repos": [{"name": r.name, "path": str(r.path), "source": r.source,
                   "items": [asdict(i) for i in r.items], "notes": [asdict(n) for n in r.notes]}
                  for r in report.repos],
        "without_roadmap": report.without,
        "problems": [asdict(p) for p in report.problems],
    }, indent=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print every open roadmap item and the merged PRs that name it.")
    parser.add_argument("paths", nargs="+", metavar="PATH", help="a git repo, or a folder of git repos")
    parser.add_argument("--no-pulls", action="store_true", help="don't search merged pull requests")
    parser.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = parser.parse_args(argv)
    report = collect(args.paths, pulls=not args.no_pulls)
    print(as_json(report) if args.json else render(report, pulls=not args.no_pulls))
    return 1 if report.problems else 0


if __name__ == "__main__":
    sys.exit(main())
