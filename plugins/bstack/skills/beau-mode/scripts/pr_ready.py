#!/usr/bin/env python3
"""Say whether a pull request is ready to merge, from its live state on GitHub.

Usage:
    python3 pr_ready.py PR [--repo OWNER/NAME]

PR is a number, URL or branch, as `gh pr view` takes it. The script runs
`gh pr view PR --json ...` and calls the pull request ready only when it is open, not a draft,
its merge state is CLEAN, and every check has finished green. It prints one verdict line, then
one line per blocker and one line naming the checks that passed.

Exit code 0 when ready, 1 when not ready, 2 when gh failed or returned something unreadable.
Anything it doesn't recognize (a check type, a status, a conclusion) counts as not ready.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

FIELDS = "number,url,state,isDraft,mergeable,mergeStateStatus,statusCheckRollup"


class Outcome(Enum):
    PASSED = "passed"
    PENDING = "pending"
    FAILED = "failed"


@dataclass(frozen=True)
class Check:
    name: str
    outcome: Outcome
    detail: str


CHECK_RUN_GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
STATUS_CONTEXT = {
    "SUCCESS": Outcome.PASSED,
    "PENDING": Outcome.PENDING,
    "EXPECTED": Outcome.PENDING,
    "FAILURE": Outcome.FAILED,
    "ERROR": Outcome.FAILED,
}
MERGE_STATE_HINT = {
    "DIRTY": "conflicts with the base branch",
    "BEHIND": "the branch is behind the base branch",
    "BLOCKED": "a required check or review is missing",
    "UNSTABLE": "a check that isn't required is failing",
    "HAS_HOOKS": "pre-receive hooks still have to pass",
    "DRAFT": "the pull request is a draft",
    "UNKNOWN": "GitHub hasn't computed it yet; run this again",
}


def classify(entry: dict) -> Check:
    kind = entry.get("__typename")
    if kind == "CheckRun":
        name, status, conclusion = entry.get("name") or "?", entry.get("status"), entry.get("conclusion")
        if status != "COMPLETED":
            return Check(name, Outcome.PENDING, status or "no status")
        if conclusion in CHECK_RUN_GREEN:
            return Check(name, Outcome.PASSED, conclusion)
        return Check(name, Outcome.FAILED, conclusion or "no conclusion")
    if kind == "StatusContext":
        name, state = entry.get("context") or "?", entry.get("state")
        return Check(name, STATUS_CONTEXT.get(state, Outcome.FAILED), state or "no state")
    return Check(entry.get("name") or entry.get("context") or "?", Outcome.FAILED, f"unrecognized check type {kind!r}")


def blockers(pr: dict, checks: list[Check]) -> list[str]:
    is_open = pr.get("state") == "OPEN"
    found = [] if is_open else [f"state: {pr.get('state')} (not open)"]
    if pr.get("isDraft") is not False:
        found.append("draft: yes")
    merge_state = pr.get("mergeStateStatus")
    if is_open and merge_state != "CLEAN":
        hint = MERGE_STATE_HINT.get(merge_state, "not CLEAN")
        found.append(f"merge state: {merge_state} ({hint}; mergeable: {pr.get('mergeable')})")
    if not checks:
        found.append("checks: none reported (they may not have registered yet; "
                     "if this repo runs no CI, say so instead of calling it ready)")
    for outcome in (Outcome.PENDING, Outcome.FAILED):
        found += [f"{outcome.value}: {c.name} ({c.detail})" for c in checks if c.outcome is outcome]
    return found


def report(pr: dict, now: datetime) -> tuple[bool, str]:
    checks = [classify(e) for e in pr.get("statusCheckRollup") or []]
    found = blockers(pr, checks)
    passed = [c for c in checks if c.outcome is Outcome.PASSED]
    head = f"PR {pr.get('number')} {pr.get('url')}"
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if not found:
        names = ", ".join(f"{c.name} ({c.detail})" for c in passed)
        return True, (f"{head} is ready to merge: open, not a draft, merge state CLEAN, "
                      f"{len(passed)} checks green: {names}. Read from GitHub at {stamp}.")
    lines = [f"{head} is NOT ready to merge. Read from GitHub at {stamp}."]
    lines += [f"  {b}" for b in found]
    if passed:
        lines.append("  passed: " + ", ".join(c.name for c in passed))
    return False, "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Say whether a pull request is ready to merge, from live state.")
    parser.add_argument("pr", help="pull request number, URL or branch")
    parser.add_argument("--repo", help="OWNER/NAME, when not run inside the repo's checkout")
    args = parser.parse_args(argv)
    cmd = ["gh", "pr", "view", args.pr, "--json", FIELDS] + (["--repo", args.repo] if args.repo else [])
    try:
        run = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as e:
        print(f"pr_ready: could not run gh: {e}", file=sys.stderr)
        return 2
    if run.returncode != 0:
        print(f"pr_ready: `{' '.join(cmd)}` failed (exit {run.returncode}): {run.stderr.strip()}", file=sys.stderr)
        return 2
    try:
        pr = json.loads(run.stdout)
    except json.JSONDecodeError as e:
        print(f"pr_ready: gh returned output that is not JSON ({e})", file=sys.stderr)
        return 2
    if not isinstance(pr, dict):
        print("pr_ready: gh returned JSON that is not an object", file=sys.stderr)
        return 2
    ready, text = report(pr, datetime.now(timezone.utc))
    print(text)
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
