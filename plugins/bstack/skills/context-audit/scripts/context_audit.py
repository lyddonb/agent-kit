#!/usr/bin/env python3
"""Measure the agent-facing text in a set of repos, find what agents actually open, apply a
pre-registered prune rule to ablation scores, and say when a repo is due for another audit.

Usage:
    python3 context_audit.py inventory REPO [REPO ...] [--json]
    python3 context_audit.py claims FILE [FILE ...]
    python3 context_audit.py reads REPO [REPO ...] [--claude-logs DIR] [--since YYYY-MM-DD] [--json]
    python3 context_audit.py decide PREREG_JSON SCORES_CSV [--json]
    python3 context_audit.py spread PREREG_JSON SCORES_CSV [--json]
    python3 context_audit.py stamp REPO [--report PATH] [--date YYYY-MM-DD]
    python3 context_audit.py due REPO [REPO ...] [--max-age-days N] [--growth F] [--json]

`inventory` lists every tracked file an agent is loaded with or told to read, how it loads
(`always`, `invoke`, `read`, `plan`), its bytes, an estimated token count and its claim count.
`claims` splits files into claim units (a list item, table row, sentence or code block, with its
line) as JSON Lines. `reads` counts, from Claude Code transcripts, how often each inventoried file
was opened (a Read call, a Skill call, or a cat/head/tail/sed -n/awk segment of a shell command)
and lists the ones never opened. `decide` applies the rule in a committed pre-registration file
to `condition,replicate,score` rows. A row with an empty score has no score (its judge or probes
failed) and stays out of the median. When the rule's `exercises` names the text a condition
exists to test, the rows need an `opened` column (names joined by `;`), and a replicate that
opened none of that text is void and stays out too. It names each compared condition the rule
leaves unchecked, and prints each pair's gap beside the widest gap between replicates of one
condition on one task. A row with an `item` (one probe or rubric item) is that replicate's score
on that item and takes no part in `decide`. `spread` reads the same two files and lists each item
on which the scored replicates of one condition disagree. `stamp` records an audit in the repo's
`.agents/context-audit.json`; `due` compares that record with today.

Exit 0 on success; 1 when `decide` drops a text set or `due` finds a repo due; 2 on bad usage, an
unreadable input, or a condition left with too few scored replicates.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import statistics
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator

ALWAYS_NAMES = {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "copilot-instructions.md"}
PLAN_NAMES = {"ROADMAP.md", "HUMAN_TASKS.md", "IDEAS.md", "questions.md"}
SKIP_PARTS = {"fixtures", "fixture", "node_modules", ".generated", "worktrees", ".worktrees"}
BYTES_PER_TOKEN = 4


@dataclass(frozen=True)
class Entry:
    repo: str
    path: str
    load: str
    bytes: int
    tokens: int
    claims: int
    index_bytes: int


def tracked(repo: Path) -> list[str]:
    done = subprocess.run(["git", "-C", str(repo), "ls-files"], capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit(f"error: {repo} is not a git work tree")
    return done.stdout.splitlines()


def repo_name(repo: Path) -> str:
    done = subprocess.run(["git", "-C", str(repo), "remote", "get-url", "origin"], capture_output=True, text=True)
    url = done.stdout.strip().rstrip("/")
    if done.returncode == 0 and url:
        name = re.split(r"[/:]", url)[-1]
        return name[:-4] if name.endswith(".git") else name
    return repo.name


def load_class(path: str) -> str | None:
    parts = path.split("/")
    name = parts[-1]
    if SKIP_PARTS.intersection(parts[:-1]):
        return None
    if "templates" in parts:
        return "read" if name.endswith(".md") else None
    if name in ALWAYS_NAMES:
        return "always"
    if path.endswith(".mdc") and ".cursor" in parts:
        return "always"
    if ".claude" in parts and "rules" in parts and name.endswith(".md"):
        return "always"
    if name == "SKILL.md":
        return "invoke"
    if not name.endswith(".md"):
        return None
    if name in PLAN_NAMES:
        return "plan"
    if "playbooks" in parts:
        return "invoke"
    if {"references", "snippets", "docs", "specs"}.intersection(parts):
        return "read"
    if "skills" in parts or ".agents" in parts:
        return "read"
    return None


def frontmatter_description(text: str) -> str:
    if not text.startswith("---\n"):
        return ""
    end = text.find("\n---", 4)
    if end < 0:
        return ""
    match = re.search(r"^description:\s*(.*)$", text[4:end], re.M)
    return match.group(1).strip().strip("\"'") if match else ""


FENCE = re.compile(r"^\s*(```|~~~)")
ITEM = re.compile(r"^\s*([-*+]|\d+[.)])\s+")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`*(\"])")


def claim_units(text: str) -> Iterator[tuple[int, str, str]]:
    in_front = text.startswith("---\n")
    fence: list[str] = []
    fence_line = 0
    para: list[str] = []
    para_line = 0

    def flush() -> Iterator[tuple[int, str, str]]:
        nonlocal para
        if para:
            joined = " ".join(s.strip() for s in para)
            for sentence in SENTENCE_END.split(joined):
                if sentence.strip():
                    yield para_line, "sentence", sentence.strip()
        para = []

    for n, line in enumerate(text.splitlines(), 1):
        if in_front:
            if n > 1 and line.strip() == "---":
                in_front = False
            continue
        if fence:
            fence.append(line)
            if FENCE.match(line):
                yield fence_line, "code", "\n".join(fence)
                fence = []
            continue
        if FENCE.match(line):
            yield from flush()
            fence, fence_line = [line], n
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("<!--") or stripped.startswith("#"):
            yield from flush()
            continue
        if stripped.startswith("|"):
            yield from flush()
            if not re.fullmatch(r"\|[\s:|-]+\|?", stripped):
                yield n, "row", stripped
            continue
        if ITEM.match(line):
            yield from flush()
            para, para_line = [ITEM.sub("", line, count=1)], n
            continue
        if not para:
            para_line = n
        para.append(line)
    yield from flush()
    if fence:
        yield fence_line, "code", "\n".join(fence)


def inventory(repos: list[Path]) -> list[Entry]:
    entries = []
    for repo in repos:
        name = repo_name(repo)
        for path in tracked(repo):
            load = load_class(path)
            if load is None:
                continue
            full = repo / path
            if not full.is_file() or full.is_symlink():
                continue
            text = full.read_text(encoding="utf-8", errors="replace")
            size = len(text.encode())
            entries.append(Entry(
                repo=name,
                path=path,
                load=load,
                bytes=size,
                tokens=size // BYTES_PER_TOKEN,
                claims=sum(1 for _ in claim_units(text)),
                index_bytes=len(frontmatter_description(text).encode()) if path.endswith("SKILL.md") else 0,
            ))
    return entries


def cmd_inventory(args: argparse.Namespace) -> int:
    entries = inventory([Path(r).resolve() for r in args.repos])
    if args.json:
        print(json.dumps([asdict(e) for e in entries], indent=1))
        return 0
    totals: dict[tuple[str, str], list[int]] = {}
    for e in entries:
        t = totals.setdefault((e.repo, e.load), [0, 0, 0])
        t[0] += 1
        t[1] += e.bytes
        t[2] += e.claims
    print("repo\tload\tfiles\tbytes\ttokens\tclaims")
    for (repo, load), (files, size, claims) in sorted(totals.items()):
        print(f"{repo}\t{load}\t{files}\t{size}\t{size // BYTES_PER_TOKEN}\t{claims}")
    index = sum(e.index_bytes for e in entries)
    print(f"skill descriptions (always loaded once installed): {index} bytes, {index // BYTES_PER_TOKEN} tokens")
    return 0


def cmd_claims(args: argparse.Namespace) -> int:
    for name in args.files:
        path = Path(name)
        if not path.is_file():
            print(f"error: {name} is not a file", file=sys.stderr)
            return 2
        for line, kind, text in claim_units(path.read_text(encoding="utf-8", errors="replace")):
            print(json.dumps({"file": name, "line": line, "kind": kind, "text": text}))
    return 0


def suffix_index(entries: list[Entry]) -> dict[str, list[Entry]]:
    index: dict[str, list[Entry]] = {}
    for e in entries:
        parts = f"{e.repo}/{e.path}".split("/")
        for k in range(2, len(parts) + 1):
            index.setdefault("/".join(parts[-k:]), []).append(e)
    return index


WORKTREE = re.compile(r"/\.worktrees/([\w.-]+)/|/\.claude/worktrees/[\w.-]+/")


def unworktree(raw: str, repos: list[str]) -> str:
    def repo_of(m: re.Match) -> str:
        folder = m.group(1)
        if folder is None:
            return "/"
        owners = [r for r in repos if folder == r or folder.startswith(r + "-")]
        return f"/{max(owners, key=len)}/" if owners else m.group(0)
    return WORKTREE.sub(repo_of, raw)


def match_path(raw: str, index: dict[str, list[Entry]], repos: list[str]) -> Entry | None:
    raw = unworktree(raw.replace("\\", "/"), repos)
    parts = [p for p in raw.split("/") if p]
    for k in range(len(parts), 1, -1):
        suffix = "/".join(parts[-k:])
        hits = [e for e in index.get(suffix, [])
                if suffix == f"{e.repo}/{e.path}" or suffix.startswith("skills/")]
        if len(hits) == 1:
            return hits[0]
    return None


PATHISH = re.compile(r"[\w./~${}-]*[\w.-]+\.md\b")
SEGMENT = re.compile(r"\s*(?:;|&&|\|\||\||\n)\s*")
ASSIGN = re.compile(r"^([A-Za-z_]\w*)=(\"[^\"]*\"|'[^']*'|\S*)$")
SLASH = re.compile(r"<command-name>/([\w:.-]+)</command-name>")
READERS = {"cat", "head", "tail", "less", "more", "bat", "nl", "awk", "sed"}


def shell_reads(command: str, cwd: str) -> Iterator[str]:
    names: dict[str, str] = {}
    here = cwd
    for segment in SEGMENT.split(command):
        segment = segment.strip()
        assign = ASSIGN.match(segment)
        if assign:
            names[assign.group(1)] = assign.group(2).strip("\"'")
            continue
        for name, value in names.items():
            segment = segment.replace("${" + name + "}", value).replace("$" + name, value)
        words = segment.split()
        if not words:
            continue
        if words[0] == "cd" and len(words) > 1:
            target = words[1].strip("\"'")
            here = target if target.startswith("/") else f"{here}/{target}"
            continue
        if words[0] not in READERS or (words[0] == "sed" and "-n" not in words):
            continue
        for hit in PATHISH.findall(segment):
            if "$" in hit:
                continue
            yield hit if hit.startswith(("/", "~")) else f"{here}/{hit}"


def transcript_events(path: Path, since: date | None) -> Iterator[tuple[str, str]]:
    try:
        handle = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for raw in handle:
            if '"tool_use"' not in raw and "<command-name>" not in raw:
                continue
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if since and str(record.get("timestamp", ""))[:10] < since.isoformat():
                continue
            content = (record.get("message") or {}).get("content")
            if record.get("type") == "user":
                texts = [content] if isinstance(content, str) else [
                    p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text"]
                for text in texts:
                    command = SLASH.search(text)
                    if command:
                        yield "skill", command.group(1).split(":")[-1]
                continue
            if not isinstance(content, list):
                continue
            cwd = str(record.get("cwd") or "")
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "tool_use":
                    continue
                given = part.get("input") or {}
                name = part.get("name")
                if name == "Read" and isinstance(given.get("file_path"), str):
                    target = given["file_path"]
                    yield "read", target if target.startswith("/") else f"{cwd}/{target}"
                elif name == "Skill" and isinstance(given.get("skill"), str):
                    yield "skill", given["skill"].split(":")[-1]
                elif name == "Bash" and isinstance(given.get("command"), str):
                    for hit in shell_reads(given["command"], cwd):
                        yield "shell", hit


def cmd_reads(args: argparse.Namespace) -> int:
    entries = inventory([Path(r).resolve() for r in args.repos])
    index = suffix_index(entries)
    repo_names = sorted({e.repo for e in entries})
    skills = {}
    for e in entries:
        if e.path.endswith("/SKILL.md"):
            skills.setdefault(e.path.split("/")[-2], []).append(e)
    logs = Path(os.path.expanduser(args.claude_logs))
    if not logs.is_dir():
        print(f"error: {logs} is not a directory", file=sys.stderr)
        return 2
    since = date.fromisoformat(args.since) if args.since else None
    counts: dict[tuple[str, str], dict[str, int]] = {}
    sessions = 0
    for transcript in logs.rglob("*.jsonl"):
        if since and datetime.fromtimestamp(transcript.stat().st_mtime, timezone.utc).date() < since:
            continue
        sessions += 1
        for how, target in transcript_events(transcript, since):
            hits = skills.get(target, []) if how == "skill" else [e] if (e := match_path(target, index, repo_names)) else []
            for hit in hits:
                c = counts.setdefault((hit.repo, hit.path), {"read": 0, "skill": 0, "shell": 0})
                c[how] += 1
    rows = []
    for e in entries:
        c = counts.get((e.repo, e.path), {"read": 0, "skill": 0, "shell": 0})
        rows.append({"repo": e.repo, "path": e.path, "load": e.load, "bytes": e.bytes, **c,
                     "opened": sum(c.values())})
    if args.json:
        print(json.dumps({"sessions": sessions, "since": args.since, "files": rows}, indent=1))
        return 0
    print(f"{sessions} transcripts read")
    print("opened\tread\tskill\tshell\tload\tbytes\trepo/path")
    for r in sorted(rows, key=lambda r: (r["opened"], -r["bytes"])):
        print(f"{r['opened']}\t{r['read']}\t{r['skill']}\t{r['shell']}\t{r['load']}\t{r['bytes']}\t{r['repo']}/{r['path']}")
    never = [r for r in rows if r["opened"] == 0 and r["load"] != "always"]
    print(f"never opened: {len(never)} files, {sum(r['bytes'] for r in never)} bytes")
    return 0


def git_out(folder: Path, *args: str) -> tuple[int, str]:
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True)
    return done.returncode, done.stdout.strip()


def rule_came_first(prereg: Path, scores: Path) -> str | None:
    for path in (prereg, scores):
        code, _ = git_out(path.resolve().parent, "diff", "--quiet", "HEAD", "--", path.name)
        last = git_out(path.resolve().parent, "log", "-1", "--format=%H", "--", path.name)[1]
        if code != 0 or not last:
            return f"{path} is not committed as it stands"
    rule = git_out(prereg.resolve().parent, "log", "-1", "--format=%H", "--", prereg.name)[1]
    added = git_out(scores.resolve().parent, "log", "--diff-filter=A", "--format=%H", "--", scores.name)[1].split()
    first = added[-1] if added else ""
    if not first or rule == first:
        return "the scores must be added in a later commit than the rule's last change"
    code, _ = git_out(prereg.resolve().parent, "merge-base", "--is-ancestor", rule, first)
    if code != 0:
        return "the rule's last change does not come before the commit that added the scores"
    return None


@dataclass(frozen=True)
class Replicate:
    condition: str
    name: str
    score: float | None
    opened: frozenset[str]
    task: str = ""
    item: str = ""


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    margin: float
    minimum: int
    pairs: tuple[tuple[str, str], ...]
    exercises: dict[str, frozenset[str]]

    def standing(self, rep: Replicate) -> str:
        wanted = self.exercises.get(rep.condition)
        if wanted and not rep.opened & wanted:
            return "void"
        return "unscored" if rep.score is None else "scored"


def parse_rule(prereg: dict) -> Rule:
    try:
        margin = float(prereg["margin"])
        minimum = int(prereg.get("min_replicates", 3))
        pairs = tuple((str(a), str(b)) for a, b in prereg["compare"])
    except (ValueError, KeyError, TypeError) as err:
        raise RuleError(f"needs margin and compare [[larger, smaller], ...]: {err}") from err
    raw = prereg.get("exercises", {})
    if not isinstance(raw, dict) or not all(
            isinstance(names, list) and names and all(isinstance(n, str) and n for n in names)
            for names in raw.values()):
        raise RuleError("exercises maps a condition to a non-empty list of the names it exists to test")
    unknown = sorted(set(map(str, raw)) - {cond for pair in pairs for cond in pair})
    if unknown:
        raise RuleError(f"exercises names {', '.join(unknown)}, which compare does not")
    return Rule(margin, minimum, pairs, {str(cond): frozenset(names) for cond, names in raw.items()})


def parse_replicates(rows: list[dict], rule: Rule) -> list[Replicate]:
    replicates = []
    for n, row in enumerate(rows, 2):
        condition, raw = row.get("condition"), (row.get("score") or "").strip()
        try:
            score = float(raw) if raw else None
        except ValueError:
            raise RuleError(f"line {n}: score {raw!r} is neither a number nor empty") from None
        if not condition:
            raise RuleError(f"line {n}: needs a condition")
        task, item = (row.get("task") or "").strip(), (row.get("item") or "").strip()
        if not item and condition in rule.exercises and row.get("opened") is None:
            raise RuleError(f"line {n}: the rule's exercises names condition {condition}, "
                            "so its rows need an opened column")
        opened = frozenset(name.strip() for name in (row.get("opened") or "").split(";") if name.strip())
        name = "/".join(part for part in (task, row.get("replicate") or str(n - 1)) if part)
        replicates.append(Replicate(condition, name, score, opened, task, item))
    return replicates


def read_ablation(prereg: str, scores: str) -> tuple[Rule, list[Replicate]]:
    try:
        rule = parse_rule(json.loads(Path(prereg).read_text(encoding="utf-8")))
    except (OSError, ValueError) as err:
        raise RuleError(f"{prereg}: {err}") from err
    try:
        with open(scores, newline="", encoding="utf-8") as handle:
            return rule, parse_replicates(list(csv.DictReader(handle)), rule)
    except (OSError, RuleError) as err:
        raise RuleError(f"{scores}: {err}") from err


def totals_by_standing(rule: Rule, replicates: list[Replicate]) -> dict[tuple[str, str], list[Replicate]]:
    by_standing: dict[tuple[str, str], list[Replicate]] = {}
    for rep in replicates:
        if not rep.item:
            by_standing.setdefault((rep.condition, rule.standing(rep)), []).append(rep)
    return by_standing


def widest_gap(scored: list[Replicate]) -> tuple[float, str] | None:
    by_task: dict[str, list[float]] = {}
    for rep in scored:
        by_task.setdefault(rep.task, []).append(rep.score)
    return max(((max(scores) - min(scores), task) for task, scores in by_task.items() if len(scores) > 1),
               default=None)


def gap_text(gap: float | None) -> str:
    return "not measured" if gap is None else f"{gap:g}"


def cmd_spread(args: argparse.Namespace) -> int:
    try:
        rule, replicates = read_ablation(args.prereg, args.scores)
    except RuleError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    by_standing = totals_by_standing(rule, replicates)
    scored = {cond: reps for (cond, standing), reps in by_standing.items() if standing == "scored"}
    counted = {(cond, rep.name) for cond, reps in scored.items() for rep in reps}
    known = {(rep.condition, rep.name) for rep in replicates if not rep.item}
    items: dict[tuple[str, str, str], dict[str, float]] = {}
    for rep in replicates:
        if rep.item and (rep.condition, rep.name) not in known:
            print(f"error: {args.scores}: item {rep.item} of {rep.condition} {rep.name} has no row "
                  "without an item, so nothing says whether that replicate counts", file=sys.stderr)
            return 2
        if rep.item and rep.score is not None and (rep.condition, rep.name) in counted:
            items.setdefault((rep.condition, rep.task, rep.item), {})[rep.name] = rep.score
    alone = sum(1 for scores in items.values() if len(scores) < 2)
    compared = len(items) - alone
    splits = [{"condition": cond, "task": task, "item": item, "scores": dict(sorted(scores.items()))}
              for (cond, task, item), scores in sorted(items.items()) if len(set(scores.values())) > 1]
    within = {cond: dict(zip(("gap", "task"), widest_gap(reps) or (None, None)))
              for cond, reps in sorted(scored.items())}
    if args.json:
        print(json.dumps({"items": compared, "items_with_one_replicate": alone, "splits": splits,
                          "within": within}))
        return 0
    if not items:
        print("no item rows among scored replicates: add one row per replicate per probe and rubric item, "
              "with the item's name in an item column")
    if alone:
        print(f"not compared: {alone} items have one scored replicate")
    for s in splits:
        where = "/".join(part for part in (s["task"], s["item"]) if part)
        print(f"split {s['condition']} {where}: " + ", ".join(f"{name} {score:g}" for name, score in s["scores"].items()))
    if compared and not splits:
        print(f"no item splits inside a condition ({compared} items compared)")
    for cond, w in within.items():
        if w["gap"] is None:
            print(f"widest total gap inside {cond}: not measured, no task has two scored replicates")
        else:
            print(f"widest total gap inside {cond}: {w['gap']:g}" + (f" (task {w['task']})" if w["task"] else ""))
    return 0


def cmd_decide(args: argparse.Namespace) -> int:
    try:
        rule, replicates = read_ablation(args.prereg, args.scores)
    except RuleError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    problem = rule_came_first(Path(args.prereg), Path(args.scores))
    if problem:
        print(f"error: {problem}; commit the rule before the runs and the scores after them", file=sys.stderr)
        return 2
    by_standing = totals_by_standing(rule, replicates)
    compared = list(dict.fromkeys(cond for pair in rule.pairs for cond in pair))
    unchecked = [cond for cond in compared if cond not in rule.exercises]
    left_out = [f"exposure not checked: {', '.join(unchecked)}"] if unchecked else []
    for cond in compared:
        void, unscored = by_standing.get((cond, "void"), []), by_standing.get((cond, "unscored"), [])
        if void:
            left_out.append(f"void {cond}: {', '.join(r.name for r in void)} opened none of "
                            f"{', '.join(sorted(rule.exercises[cond]))}")
        if unscored:
            left_out.append(f"no score {cond}: {', '.join(r.name for r in unscored)}")
    for cond in compared:
        scored = len(by_standing.get((cond, "scored"), []))
        if scored < rule.minimum:
            print(f"error: condition {cond} has {scored} scored replicates, needs {rule.minimum}",
                  file=sys.stderr)
            for line in left_out:
                print(line, file=sys.stderr)
            return 2
    verdicts = []
    for larger, smaller in rule.pairs:
        big, small = (statistics.median(r.score for r in by_standing[(cond, "scored")])
                      for cond in (larger, smaller))
        verdicts.append({"larger": larger, "smaller": smaller, "median_larger": big,
                         "median_smaller": small, "margin": rule.margin,
                         "keep_larger": big - small >= rule.margin,
                         "gap": big - small,
                         "within_larger": (widest_gap(by_standing[(larger, "scored")]) or (None,))[0],
                         "within_smaller": (widest_gap(by_standing[(smaller, "scored")]) or (None,))[0],
                         "exposure_unchecked": [c for c in (larger, smaller) if c in unchecked],
                         **{f"{standing}_{side}": len(by_standing.get((cond, standing), []))
                            for side, cond in (("larger", larger), ("smaller", smaller))
                            for standing in ("void", "unscored")}})
    if args.json:
        print(json.dumps(verdicts))
    else:
        for line in left_out:
            print(line)
        for v in verdicts:
            word = "keep" if v["keep_larger"] else "drop"
            print(f"{word} {v['larger']}: median {v['median_larger']:g} vs {v['smaller']} "
                  f"{v['median_smaller']:g}, needs a lead of {v['margin']:g}; gap {v['gap']:g}, "
                  f"widest gap inside {v['larger']} {gap_text(v['within_larger'])}, "
                  f"inside {v['smaller']} {gap_text(v['within_smaller'])}")
    return 0 if all(v["keep_larger"] for v in verdicts) else 1


STAMP = ".agents/context-audit.json"


def totals_by_load(repo: Path) -> dict[str, int]:
    totals: dict[str, int] = {}
    for e in inventory([repo]):
        totals[e.load] = totals.get(e.load, 0) + e.bytes
        if e.index_bytes:
            totals["index"] = totals.get("index", 0) + e.index_bytes
    return totals


def cmd_stamp(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    record = {"date": args.date or date.today().isoformat(), "report": args.report,
              "bytes": totals_by_load(repo)}
    target = repo / STAMP
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {target}")
    return 0


def cmd_due(args: argparse.Namespace) -> int:
    today = date.fromisoformat(args.today) if args.today else date.today()
    results = []
    for name in args.repos:
        repo = Path(name).resolve()
        label = repo_name(repo)
        stamp = repo / STAMP
        now = totals_by_load(repo)
        if not stamp.is_file():
            results.append({"repo": label, "due": True, "why": f"no {STAMP}"})
            continue
        try:
            record = json.loads(stamp.read_text(encoding="utf-8"))
            last = date.fromisoformat(record["date"])
            then = record["bytes"]
        except (ValueError, KeyError, TypeError) as err:
            results.append({"repo": label, "due": True, "why": f"{STAMP} unreadable: {err}"})
            continue
        why = []
        age = (today - last).days
        if age > args.max_age_days:
            why.append(f"last audit {last} is {age} days old (limit {args.max_age_days})")
        for load in ("always", "index", "invoke"):
            before, after = int(then.get(load, 0)), now.get(load, 0)
            if after > before * (1 + args.growth) and after - before > 1024:
                why.append(f"{load} text grew from {before} to {after} bytes")
        results.append({"repo": label, "due": bool(why), "why": "; ".join(why) or f"audited {last}"})
    if args.json:
        print(json.dumps(results))
    else:
        for r in results:
            print(f"{'due' if r['due'] else 'ok'}\t{r['repo']}\t{r['why']}")
    return 1 if any(r["due"] for r in results) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("inventory", help="list agent-facing files by how they load, with bytes, tokens and claims")
    p.add_argument("repos", nargs="+")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_inventory)
    p = sub.add_parser("claims", help="split files into claim units (JSON Lines with file, line, kind, text)")
    p.add_argument("files", nargs="+")
    p.set_defaults(func=cmd_claims)
    p = sub.add_parser("reads", help="count opens of each inventoried file in Claude Code transcripts")
    p.add_argument("repos", nargs="+")
    p.add_argument("--claude-logs", default="~/.claude/projects", help="folder searched recursively for *.jsonl (subagent transcripts included)")
    p.add_argument("--since")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reads)
    p = sub.add_parser("decide", help="apply a committed pre-registered prune rule to committed ablation scores")
    p.add_argument("prereg")
    p.add_argument("scores")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_decide)
    p = sub.add_parser("spread", help="list the items on which scored replicates of one condition disagree")
    p.add_argument("prereg")
    p.add_argument("scores")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_spread)
    p = sub.add_parser("stamp", help="record an audit in REPO/.agents/context-audit.json")
    p.add_argument("repo")
    p.add_argument("--report", default="")
    p.add_argument("--date")
    p.set_defaults(func=cmd_stamp)
    p = sub.add_parser("due", help="exit 1 when a repo has no audit, an old one, or grown agent text")
    p.add_argument("repos", nargs="+")
    p.add_argument("--max-age-days", type=int, default=90, help="due once the last audit is older (default 90)")
    p.add_argument("--growth", type=float, default=0.2, help="due once always, index or invoke bytes grow by this fraction and 1 KB (default 0.2)")
    p.add_argument("--today")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_due)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
