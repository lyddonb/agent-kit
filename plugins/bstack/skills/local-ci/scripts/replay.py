#!/usr/bin/env python3
"""Replay a day of local-ci arrivals against a scheduler and report how long each commit waited.

An arrival is one commit that local-ci ran: when it was committed, which repo and PR (or the
default branch), its tree, and how long its scripts/ci took. `collect` builds the arrivals of one
day from local-ci's results.jsonl and the watched checkouts. `replay` runs those arrivals through
each scheduler below with the same run times and prints, per scheduler, the time from commit to
verdict. Nothing is run and nothing is posted.

Usage:
  replay.py collect --repo OWNER/NAME=CHECKOUT [--repo ...] --day YYYY-MM-DD [--results FILE] > day.json
  replay.py replay day.json [--scheduler NAME ...] [--pair-rate R] [--json]
  replay.py sample > day.json     # a made-up busy day, the same every time, to try the replay on

Schedulers:
  v1       one lock; a tick every 300 s runs each repo's default branch head, then its PR heads
           newest first, from one reading of the queue
  v2       the queue read again before each job: default branch heads, then PRs oldest first; a
           PR run whose head was replaced is stopped
  v3       v2, a default branch head whose files already passed is not run again, and a tick
           every 120 s
  v4       v3 with PR heads before default branch heads
  current  local_ci.py as it is in this checkout: its `turn` order (PR heads before default
           branch heads), its default interval, and a default branch head whose files already
           passed gets its verdict before the next run starts

A scheduler can be changed with +key=value: `current+workers=2`, `v2+interval=60`,
`v2+reuse_trees=1`, `current+per_repo=1` (one run at a time per repo instead of per machine),
`current+run_time_pct=55` (every run takes 55% of its recorded time).

A commit that is replaced before its turn gets no verdict, and which commits those are depends on
the scheduler. The waits printed cover only the commits that got a verdict under every scheduler
shown, so every row is about the same commits; the last columns count the rest.

Limits. A commit that local-ci never ran (replaced before its turn) is not in results.jsonl, so it
is not replayed. A `run` typed by hand is replayed as if the tick had found the commit. Commit
time stands in for push time. With more than one run at once each run goes at --pair-rate of its
recorded speed (default 0.5: two at once finish no sooner than one after the other); measure the
rate on the machine before believing a `workers=2` row.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import re
import statistics
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_ci  # noqa: E402

STOP_AFTER = 30.0
REUSE_SECONDS = 5.0


@dataclass(frozen=True)
class Arrival:
    at: float
    repo: str
    pr: Optional[int]
    sha: str
    tree: str
    seconds: float
    state: str

    @property
    def line(self) -> tuple:
        return (self.repo, self.pr)


@dataclass(frozen=True)
class Scheduler:
    name: str
    order: Callable[[list, dict], list]
    interval: int = 300
    reread: bool = True
    stop_replaced: bool = True
    reuse_trees: bool = False
    reuse_first: bool = False
    workers: int = 1
    per_repo: bool = False
    run_time_pct: int = 100


@dataclass
class Head:
    arrival: Arrival
    repo: SimpleNamespace
    pr: Optional[int]
    sha: str


@dataclass
class Run:
    head: Head
    left: float
    kill_at: Optional[float] = None


def order_v1(heads: list, started: dict) -> list:
    return heads


def order_v2(heads: list, started: dict) -> list:
    return sorted(heads, key=lambda h: (h.pr is not None, started.get((h.repo.github, h.pr), 0)))


def schedulers() -> Dict[str, Scheduler]:
    return {
        "v1": Scheduler("v1", order_v1, reread=False, stop_replaced=False),
        "v2": Scheduler("v2", order_v2),
        "v3": Scheduler("v3", order_v2, interval=120, reuse_trees=True),
        "v4": Scheduler("v4", local_ci.turn, interval=120, reuse_trees=True),
        "current": Scheduler("current", local_ci.turn, interval=local_ci.DEFAULT_INTERVAL, reuse_trees=True,
                             reuse_first=True),
    }


def parse_scheduler(spec: str) -> Scheduler:
    name, *changes = spec.split("+")
    known = schedulers()
    if name not in known:
        raise argparse.ArgumentTypeError(f"no scheduler named {name!r}; one of {', '.join(known)}")
    chosen = replace(known[name], name=spec)
    for change in changes:
        key, _, value = change.partition("=")
        if key == "order" and value in known:
            chosen = replace(chosen, order=known[value].order)
        elif key in ("interval", "workers", "reuse_trees", "reuse_first", "stop_replaced", "per_repo", "run_time_pct") \
                and value.isdigit():
            chosen = replace(chosen, **{key: int(value)})
        else:
            raise argparse.ArgumentTypeError(f"{spec}: cannot apply {change!r}")
    return chosen


def simulate(arrivals: List[Arrival], s: Scheduler, repos: List[str], pair_rate: float = 0.5,
             phase: float = 0.0) -> dict:
    """Each arrival's outcome under `s`: sha -> ("verdict" | "reused" | "stopped", when)."""
    pending = sorted(arrivals, key=lambda a: a.at)
    now = pending[0].at
    next_tick = now + phase
    heads: Dict[tuple, Head] = {}
    outcome: Dict[str, tuple] = {}
    passed: set = set()
    running: List[Run] = []
    started: dict = {}
    batch: Optional[dict] = None

    def land() -> None:
        while pending and pending[0].at <= now:
            a = pending.pop(0)
            heads[a.line] = Head(a, SimpleNamespace(github=a.repo), a.pr, a.sha)
            if s.stop_replaced and a.pr is not None:
                for run in running:
                    if run.head.arrival.line == a.line and run.kill_at is None:
                        run.kill_at = a.at + STOP_AFTER

    def listed(repo: str) -> List[Head]:
        mine = [h for line, h in heads.items() if line[0] == repo]
        return ([h for h in mine if h.pr is None]
                + sorted((h for h in mine if h.pr is not None), key=lambda h: h.pr, reverse=not s.reread))

    def wants(head: Head) -> bool:
        return head.sha not in outcome and all(r.head is not head for r in running)

    def start(head: Head) -> None:
        a = head.arrival
        if s.reuse_trees and a.pr is None and (a.repo, a.tree) in passed:
            outcome[a.sha] = ("reused", now + REUSE_SECONDS)
            return
        running.append(Run(head, a.seconds * s.run_time_pct / 100))
        started[(a.repo, a.pr)] = started.get((a.repo, a.pr), 0) + 1

    def settle() -> None:
        """local_ci.py tries a head once a tick. This tries it whenever the slot is free, so a
        head whose files pass later in the same tick is settled a little sooner here."""
        for head in list(heads.values()):
            a = head.arrival
            if a.pr is None and wants(head) and (a.repo, a.tree) in passed:
                outcome[a.sha] = ("reused", now + REUSE_SECONDS)

    def fill() -> None:
        nonlocal batch
        while s.reread and len(running) < (len(repos) if s.per_repo else s.workers):
            if s.reuse_trees and s.reuse_first:
                settle()
            busy = {r.head.arrival.repo for r in running} if s.per_repo else set()
            turn = [h for h in s.order([h for r in repos if r not in busy for h in listed(r)], started)
                    if wants(h)]
            if not turn:
                return
            start(turn[0])
        while not s.reread and batch is not None and not running:
            if batch["jobs"]:
                head = batch["jobs"].pop(0)
                if wants(head) and heads[head.arrival.line] is head:
                    start(head)
            elif batch["repos"]:
                batch["jobs"] = listed(batch["repos"].pop(0))
            else:
                batch = None

    while pending or running or batch is not None or any(wants(h) for h in heads.values()):
        speed = 1.0 if len(running) <= 1 else pair_rate * 2 / len(running)
        events = [next_tick] + [a.at for a in pending[:1]]
        for run in running:
            events.append(now + run.left / speed)
            if run.kill_at is not None:
                events.append(run.kill_at)
        then = max(now, min(events))
        for run in running:
            run.left -= (then - now) * speed
        now = then
        land()
        finished = False
        for run in list(running):
            a = run.head.arrival
            if run.left <= 1e-6:
                outcome[a.sha] = ("verdict", now)
                if a.state == "success":
                    passed.add((a.repo, a.tree))
            elif run.kill_at is not None and now >= run.kill_at:
                outcome[a.sha] = ("stopped", now)
            else:
                continue
            running.remove(run)
            finished = True
        ticked = now >= next_tick
        if ticked:
            next_tick += s.interval * (int((now - next_tick) // s.interval) + 1)
        if s.reread and (finished or ticked):
            fill()
        elif not s.reread:
            if ticked and batch is None and not running:
                batch = {"repos": list(repos), "jobs": []}
            fill()
    return outcome


def spread(waits: List[float]) -> dict:
    waits = sorted(waits)
    if not waits:
        return {"n": 0}
    return {"n": len(waits), "median_min": round(statistics.median(waits) / 60, 1),
            "p90_min": round(waits[int(0.9 * (len(waits) - 1))] / 60, 1),
            "max_min": round(waits[-1] / 60, 1)}


def judged(outcome: dict) -> set:
    return {sha for sha, (kind, _) in outcome.items() if kind != "stopped"}


def summary(arrivals: List[Arrival], outcome: dict, only: set, run_time_pct: int = 100) -> dict:
    """Waits cover the commits in `only`; the counts cover every arrival."""
    by_sha = {a.sha: a for a in arrivals}
    waits = {sha: outcome[sha][1] - by_sha[sha].at for sha in judged(outcome) & only}
    return {
        "all": spread(list(waits.values())),
        "pr": spread([w for sha, w in waits.items() if by_sha[sha].pr is not None]),
        "default": spread([w for sha, w in waits.items() if by_sha[sha].pr is None]),
        "stopped": sum(kind == "stopped" for kind, _ in outcome.values()),
        "reused": sum(kind == "reused" for kind, _ in outcome.values()),
        "never_ran": len(arrivals) - len(outcome),
        "ran_min": round(sum(by_sha[sha].seconds for sha, (kind, _) in outcome.items()
                             if kind == "verdict") * run_time_pct / 6000),
    }


def replay(arrivals: List[Arrival], chosen: List[Scheduler], pair_rate: float = 0.5) -> "tuple[dict, int]":
    """Each scheduler's summary, and how many commits the waits cover: those that got a verdict
    under every scheduler, so the rows compare the same commits. The tick's phase against the day
    is unknown, so five are tried per scheduler and the one with the middle median is reported."""
    repos = list(dict.fromkeys(a.repo for a in sorted(arrivals, key=lambda a: a.at)))
    outcomes = {s.name: [simulate(arrivals, s, repos, pair_rate, phase)
                         for phase in range(0, s.interval, max(1, s.interval // 5))] for s in chosen}
    common = set.intersection(*(judged(o) for runs in outcomes.values() for o in runs))
    rows = {}
    for s in chosen:
        runs = [summary(arrivals, o, common, s.run_time_pct) for o in outcomes[s.name]]
        rows[s.name] = sorted(runs, key=lambda r: r["all"].get("median_min", 0))[len(runs) // 2]
    return rows, len(common)


_TOOK = re.compile(r"(?:passed|failed) in (?:(\d+)m)?(\d+)s|timed out after (?:(\d+)m)?(\d+)s")


def collect(repos: List[local_ci.Repo], day: str, results: Path) -> List[dict]:
    out = []
    checkouts = {r.github: r.checkout for r in repos}
    for line in results.read_text().splitlines():
        r = json.loads(line)
        took = _TOOK.search(r.get("description", ""))
        ended = dt.datetime.fromisoformat(r["at"])
        if r["repo"] not in checkouts or not took or ended.astimezone().strftime("%Y-%m-%d") != day:
            continue
        minutes, seconds = took.group(1, 2) if took.group(2) else took.group(3, 4)
        p = subprocess.run(["git", "-C", str(checkouts[r["repo"]]), "show", "-s", "--format=%ct %T", r["sha"]],
                           capture_output=True, text=True)
        if p.returncode != 0:
            print(f"{r['repo']}@{r['sha'][:7]}: not in the checkout, left out", file=sys.stderr)
            continue
        committed, tree = p.stdout.split()
        out.append({"at": int(committed), "repo": r["repo"], "pr": r["pr"], "sha": r["sha"], "tree": tree,
                    "seconds": int(minutes or 0) * 60 + int(seconds), "state": r["state"],
                    "measured_verdict_at": ended.timestamp()})
    return out


def sample(hours: int = 10, seed: int = 7) -> List[dict]:
    """A made-up day: two repos, a PR opened every half hour or so, some pushed to twice, each
    merged twenty minutes after its last push. A merge keeps the PR head's tree unless the default branch
    moved after that push, which is when a real merge commit has files no run has seen."""
    rng = random.Random(seed)
    out: List[dict] = []
    merges: List[tuple] = []
    number = 0
    for repo, every, took in (("owner/app", 26 * 60, 420), ("owner/lib", 40 * 60, 60)):
        at = rng.uniform(0, every)
        while at < hours * 3600:
            number += 1
            pushes = [at] + ([at + rng.uniform(300, 900)] if rng.random() < 0.4 else [])
            for i, pushed in enumerate(pushes):
                sha = f"{number:038d}{i:02d}"
                out.append({"at": round(pushed), "repo": repo, "pr": number, "sha": sha, "tree": "t" + sha,
                            "seconds": round(took * rng.uniform(0.8, 1.6)), "state": "success"})
            merges.append((pushes[-1] + 1200, repo, number, pushes[-1], "t" + sha))
            at += rng.expovariate(1 / every)
    last_merge: Dict[str, float] = {}
    for merged, repo, number, pushed, tree in sorted(merges):
        fresh = last_merge.get(repo, -1.0) > pushed
        sha = f"{number:038d}99"
        out.append({"at": round(merged), "repo": repo, "pr": None, "sha": sha,
                    "tree": "t" + sha if fresh else tree,
                    "seconds": round((420 if repo == "owner/app" else 60) * rng.uniform(0.8, 1.6)),
                    "state": "success"})
        last_merge[repo] = merged
    return sorted(out, key=lambda a: a["at"])


def load(path: Path) -> List[Arrival]:
    return [Arrival(a["at"], a["repo"], a["pr"], a["sha"], a["tree"], a["seconds"], a["state"])
            for a in json.loads(path.read_text())]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--repo", action="append", type=local_ci.Repo.parse, required=True)
    c.add_argument("--day", required=True)
    c.add_argument("--results", type=Path, default=local_ci.state_dir() / "results.jsonl")
    made_up = sub.add_parser("sample")
    made_up.set_defaults(command="sample")
    r = sub.add_parser("replay")
    r.add_argument("arrivals", type=Path)
    r.add_argument("--scheduler", action="append", type=parse_scheduler)
    r.add_argument("--pair-rate", type=float, default=0.5)
    r.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.command == "collect":
        json.dump(collect(a.repo, a.day, a.results), sys.stdout, indent=1)
        return 0
    if a.command == "sample":
        json.dump(sample(), sys.stdout, indent=1)
        return 0
    arrivals = load(a.arrivals)
    rows, compared = replay(arrivals, a.scheduler or list(schedulers().values()), a.pair_rate)
    if a.json:
        json.dump(rows, sys.stdout, indent=1)
        return 0
    print(f"{len(arrivals)} arrivals, {compared} with a verdict under every scheduler shown; "
          "commit to verdict for those, in minutes, median / p90 / max")
    print(f"{'scheduler':30} {'all':>17} {'PR heads':>17} {'default branch':>17}   ran stopped reused never ran")
    for name, row in rows.items():
        cells = ["{median_min:.1f} / {p90_min:.1f} / {max_min:.1f}".format(**row[k]) if row[k]["n"] else "-"
                 for k in ("all", "pr", "default")]
        print(f"{name:30} {cells[0]:>17} {cells[1]:>17} {cells[2]:>17} {row['ran_min']:4}m {row['stopped']:7} "
              f"{row['reused']:6} {row['never_ran']:9}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
