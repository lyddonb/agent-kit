#!/usr/bin/env python3
"""Say how much review a change needs, and print the brief for the reviewer.

Usage:
    python3 review_size.py [--base REF] [--risk KIND] [--json]

Run it inside the change's worktree. It reads the diff from the merge base with REF (default: the
remote's default branch) through the working tree, and answers with one size:

    none    no reviewer: the tests and verify-work are the proof
    one     one reviewer, once, with the printed brief
    panel   the interrogate skill, once

Only source lines count (added plus deleted). Tests, docs, config, change records and generated
manifests don't, but agent instructions (skills, playbooks, AGENTS.md) are source. A path that
names a migration, a deploy, a workflow, a hook or access control is risky. --risk marks a change
as risky when its paths don't show it. Nothing lowers a size.

Exit code 0 with a size, 2 when git failed or there is nothing to size.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum

SMALL_LINES = 60
SMALL_RISKY_LINES = 10
PANEL_RISKY_LINES = 100
TEST_LINES_CUT = 40
CALLS = {"one": 20, "panel": 40}
RISKS = ("migration", "delete-data", "auth-permissions", "secrets", "public-api", "deploy", "guard", "concurrency")


class Kind(Enum):
    RECORD = "record"
    TEST = "test"
    CONFIG = "config"
    DOC = "doc"
    SOURCE = "source"
    RISKY = "risky"


RULES = (
    (Kind.RECORD, re.compile(r"(^|/)\.(changes|audit)/|(^|/)(CHANGELOG|CATALOG|catalog)\.md$|(^|/)changes\.(json|yaml)$"
                             r"|(^|/)(plugin|marketplace|package|package-lock)\.json$|\.lock$|(^|/)kit\.yaml$")),
    (Kind.TEST, re.compile(r"(^|/)(tests?|fixtures|cases|__tests__)/"
                           r"|(^|/)(test_[^/]*|conftest\.py|[^/]*[._]test\.[^/]*)$")),
    (Kind.CONFIG, re.compile(r"^config/")),
    (Kind.RISKY, re.compile(r"(^|/)(migrations?|terraform|infra|deploy|hooks)/|\.tf$|(^|/)\.github/workflows/"
                            r"|(^|/)[^/]*(auth|secret|permission|credential|iam)[^/]*\.(?!md$)\w+$", re.I)),
    (Kind.SOURCE, re.compile(r"(^|/)(AGENTS|CLAUDE|SKILL|REVIEW)\.md$"
                             r"|(^|/)(skills|playbooks|snippets|agents|commands|\.agents|\.claude)/.*\.md$")),
    (Kind.DOC, re.compile(r"\.(md|txt|rst)$")),
)


@dataclass(frozen=True)
class Change:
    path: str
    added: int
    deleted: int

    @property
    def kind(self) -> Kind:
        return next((kind for kind, rule in RULES if rule.search(self.path)), Kind.SOURCE)

    @property
    def lines(self) -> int:
        return self.added + self.deleted


def parse_numstat(raw: str) -> list[Change]:
    """`git diff --numstat -z`: a rename leaves its path empty and puts old and new in the next two fields."""
    fields, changes = iter(raw.split("\0")), []
    for field in fields:
        if not field:
            continue
        added, deleted, path = field.split("\t", 2)
        if not path:
            next(fields)
            path = next(fields)
        changes.append(Change(path, *(0 if n == "-" else int(n) for n in (added, deleted))))
    return changes


def size(changes: list[Change], risk: str | None = None) -> tuple[str, str]:
    risky = sum(c.lines for c in changes if c.kind is Kind.RISKY)
    source = risky + sum(c.lines for c in changes if c.kind is Kind.SOURCE)
    cut = sum(c.deleted for c in changes if c.kind is Kind.TEST)
    if risk:
        risky = source
    named = f" ({risk})" if risk else ""
    if risky > PANEL_RISKY_LINES:
        return "panel", f"{risky} risky source lines{named}, over {PANEL_RISKY_LINES}"
    if risky > SMALL_RISKY_LINES or (risk and source):
        return "one", f"{risky} risky source lines{named}"
    if source > SMALL_LINES:
        return "one", f"{source} source lines, over {SMALL_LINES}"
    if cut > TEST_LINES_CUT:
        return "one", f"{cut} test lines deleted, over {TEST_LINES_CUT}"
    return "none", f"{source} source lines, {risky} of them risky"


def brief(answer: str, base: str, risky: bool) -> str:
    met = "It happens with input and state the code meets today."
    if risky:
        met += " For a guard or a permission, input an attacker would send counts."
    return f"""\
Review `git diff {base}` in <worktree>. Goal of the change: <one or two sentences>.
Read the default branch's REVIEW.md if it has one. It says where to look, not what to report.

Report a defect only when all three hold:
1. This diff causes it. The base doesn't have it.
2. {met}
3. You ran it. Give the command, its output, and what the goal requires instead.

Leave out risks that need a future change, style, wording, and what you checked and found fine.
Report a weak test only when it still passes with the changed behavior broken.
Don't edit the worktree. Stop after {CALLS[answer]} tool calls and report what you have proven.
"No findings" is a common and good answer. Don't look for something to fill the report."""


def git(*args: str) -> str:
    run = subprocess.run(["git", *args], capture_output=True, text=True)
    if run.returncode != 0:
        raise RuntimeError(f"`git {' '.join(args)}` failed: {run.stderr.strip()}")
    return run.stdout


def default_base() -> str:
    try:
        return git("symbolic-ref", "--short", "refs/remotes/origin/HEAD").strip()
    except RuntimeError:
        return "origin/main"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Say how much review a change needs: none, one or panel.")
    parser.add_argument("--base", help="ref the change merges into (default: the remote's default branch)")
    parser.add_argument("--risk", choices=RISKS, help="the change is risky in this way and its paths don't show it")
    parser.add_argument("--json", action="store_true", help="print the answer as JSON")
    args = parser.parse_args(argv)
    try:
        fork = git("merge-base", args.base or default_base(), "HEAD").strip()
        changes = parse_numstat(git("diff", "--numstat", "-z", "-M", fork))
        untracked = git("ls-files", "--others", "--exclude-standard").splitlines()
    except (RuntimeError, OSError) as e:
        print(f"review_size: {e}", file=sys.stderr)
        return 2
    if untracked:
        print(f"review_size: untracked files are not counted ({len(untracked)}, first {untracked[0]}). "
              "Add or remove them.", file=sys.stderr)
    if not changes:
        print("review_size: no change to size", file=sys.stderr)
        return 2
    answer, why = size(changes, args.risk)
    risky = bool(args.risk) or any(c.kind is Kind.RISKY for c in changes)
    text = "" if answer == "none" else brief(answer, fork[:12], risky)
    if args.json:
        print(json.dumps({"review": answer, "why": why, "brief": text}))
    else:
        print(f"review: {answer} ({why})" + (f"\n\n{text}" if text else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
