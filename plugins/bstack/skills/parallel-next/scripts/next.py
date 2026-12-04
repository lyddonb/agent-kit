#!/usr/bin/env python3
"""next.py - what to work on next, in one report. Read-only.

  python3 next.py PATH [PATH ...] [--github OWNER/NAME ...] [--sessions FILE] [--no-pulls]

Runs, in this order, over the same PATHs:

  waiting   waiting-on-me's waiting.py        (--github is passed to it)
  inflight  parallel-next's inflight.py       (--sessions is passed to it)
  roadmap   parallel-next's roadmap.py        (--no-pulls is passed to it)

and prints each one's output unchanged under a `== name ==` line. The exit code is the
highest of the three, so 1 means one of them could not read something: read its section.
A command killed by a signal counts as 128 plus the signal's number.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WAITING = HERE.parent.parent / "waiting-on-me" / "scripts" / "waiting.py"
INFLIGHT = HERE / "inflight.py"
ROADMAP = HERE / "roadmap.py"


def commands(paths: list[str], github: list[str], sessions: str | None, no_pulls: bool) -> list[tuple[str, list[str]]]:
    py = sys.executable
    return [
        ("waiting", [py, str(WAITING), *paths, *[a for g in github for a in ("--github", g)]]),
        ("inflight", [py, str(INFLIGHT), *paths, *(["--sessions", sessions] if sessions else [])]),
        ("roadmap", [py, str(ROADMAP), *paths, *(["--no-pulls"] if no_pulls else [])]),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run waiting, inflight and roadmap in order and print one report.")
    parser.add_argument("paths", nargs="+", metavar="PATH", help="a git repo, or a folder of git repos")
    parser.add_argument("--github", action="append", default=[], metavar="OWNER/NAME",
                        help="also list this GitHub repo's pull requests (repeatable)")
    parser.add_argument("--sessions", metavar="FILE", help="your tool's session list, as inflight.py reads it")
    parser.add_argument("--no-pulls", action="store_true", help="don't search merged pull requests")
    args = parser.parse_args(argv)
    code = 0
    for name, cmd in commands(args.paths, args.github, args.sessions, args.no_pulls):
        done = subprocess.run(cmd, capture_output=True, text=True)
        print(f"== {name} ==")
        sys.stdout.write(done.stdout)
        sys.stdout.flush()
        if done.stderr:
            sys.stderr.write(done.stderr)
            sys.stderr.flush()
        if done.returncode < 0:
            print(f"next.py: {name} was killed by signal {-done.returncode}", file=sys.stderr, flush=True)
        code = max(code, 128 - done.returncode if done.returncode < 0 else done.returncode)
    return code


if __name__ == "__main__":
    sys.exit(main())
