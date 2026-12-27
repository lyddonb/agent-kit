#!/usr/bin/env python3
"""Replay the merged commit lint over agent-kit's history and check every verdict a second way.

    python3 .changes/2026-12-26-r65-lint-replay/replay.py > .changes/2026-12-26-r65-lint-replay/replay.txt

Run it from the root of a full clone with `origin` set. It fetches the heads of the pull requests
in ASIDE and writes no ref. The lint is `commit_problems` from debrief.py at LINT. The reader below
shares no code with it: it takes the raw bytes from `git cat-file`, not git's trailer parser.
"""
import collections
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RULE = "985c70a"
END = "e7cc12f"
LINT = "a0d5ff8"
TODAY = "1062e4e"
SCRIPT = "plugins/bstack/skills/debrief/scripts/debrief.py"
ASIDE = {142: "squash-merged", 151: "squash-merged", 84: "merged into another pull request's branch",
         145: "merged into another pull request's branch"}
TYPES = {"feat", "fix", "docs", "refactor", "test", "chore", "perf", "ci", "build", "style", "revert"}
ROOT = Path(".")


def git(*args, cwd="."):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def allowed(value):
    words = value.split()
    return value in ("tests", "verify-work") or (len(words) == 2 and words[0] == "receipt") or (
        len(words) > 1 and words[0] == "none")


def subject_ok(subject):
    head, colon, rest = subject.partition(": ")
    kind = head.rstrip("!").split("(")[0]
    return bool(colon and rest.strip()) and kind in TYPES and not subject.endswith(".")


def read(sha):
    """(reasons, detail, age) for one commit, from its raw object."""
    head, _, message = git("cat-file", "commit", sha).partition("\n\n")
    times = {line.split()[0]: int(line.split()[-2]) for line in head.splitlines()
             if line.startswith(("author ", "committer "))}
    paragraphs = [p.splitlines() for p in message.strip("\n").split("\n\n") if p.strip()]
    subject = paragraphs[0][0]
    last = paragraphs[-1] if len(paragraphs) > 1 else []
    is_block = bool(last) and all(line[:1] == " " or ":" in line.split(" ")[0] for line in last)
    stamps = lambda lines: [l.split(":", 1)[1].strip() for l in lines if l.lower().startswith("verified:")]
    inside = stamps(last) if is_block else []
    outside = [v for p in paragraphs[1:] for v in stamps(p)] if not inside else []
    reasons, detail = [], ""
    if not subject_ok(subject):
        reasons.append("subject")
    if len(inside) > 1:
        reasons.append("two stamps")
    elif inside and not allowed(inside[0]):
        reasons.append("value not allowed")
        detail = inside[0]
    elif not inside and outside:
        reasons.append("outside block, value allowed" if allowed(outside[0]) else "outside block, value not allowed")
        detail = outside[0]
    elif not inside:
        reasons.append("no stamp")
    return reasons, detail, times, subject


def lint_reason(problem):
    for text, name in (("sits outside the trailer block", "outside block"), (": 0 `Verified:`", "no stamp"),
                       ("is not `type(scope)", "subject"), ("`Verified:` trailers, need", "two stamps"),
                       ("is not receipt", "value not allowed")):
        if text in problem:
            return name
    raise SystemExit(f"unknown lint message: {problem}")


def load_lint(folder):
    (Path(folder) / "debrief_at_merge.py").write_text(git("show", f"{LINT}:{SCRIPT}"))
    sys.path.insert(0, folder)
    import debrief_at_merge
    return debrief_at_merge.commit_problems


def main():
    with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(8) as pool:
        lint = load_lint(folder)
        landed = int(git("show", "-s", "--format=%ct", RULE))

        def judge(rng):
            found = collections.defaultdict(list)
            for problem in lint(ROOT, rng):
                found[problem.split(":")[0]].append(lint_reason(problem))
            shas = git("log", "--no-merges", "--format=%h", rng).split()
            return [(sha, found.get(sha, []), *read(sha)) for sha in shas]

        def merges(rng):
            shas = git("rev-list", "--first-parent", "--merges", "--reverse", rng).split()
            names = [git("show", "-s", "--format=%s", m).split()[3] for m in shas]
            return list(zip(names, pool.map(judge, [f"{m}^1..{m}^2" for m in shas])))

        def agrees(row):
            return sorted(row[1]) == sorted(r.split(",")[0] for r in row[2])

        def summary(title, prs):
            rows = [r for _, rs in prs for r in rs]
            failing = [(pr, r) for pr, rs in prs for r in rs if r[1]]
            print(f"\n== {title}")
            print(f"pull requests {len(prs)}, failing {len({pr for pr, _ in failing})}; "
                  f"commits {len(rows)}, failing {len(failing)}")
            print(f"lint and reader disagree on {sum(not agrees(r) for r in rows)} of {len(rows)} commits")
            print(f"failing commits the reader says obeyed the rule (false failures): "
                  f"{sum(not r[2] for _, r in failing)}")
            return failing

        prs = merges(f"{RULE}..{END}")
        failing = summary(f"the replay: merge commits on {RULE}..{END}, lint at {LINT}", prs)
        print(f"last 10 pull requests: {sum(any(r[1] for r in rs) for _, rs in prs[-10:])} failing")
        for who, column in (("lint's", 1), ("reader's", 2)):
            print(f"\n{f'reason ({who})':<34}commits  pull requests")
            for reason in sorted({x for _, r in failing for x in r[column]}):
                hit = [pr for pr, r in failing if reason in r[column]]
                print(f"{reason:<34}{len(hit):>6}{len(set(hit)):>12}")
        print("a commit or a pull request can be in more than one row")
        early = [r[0] for _, r in failing if r[4]["author"] < landed]
        print(f"failing commits authored before the rule landed: {', '.join(early) or 'none'}")
        early = [r[0] for _, r in failing if r[4]["committer"] < landed]
        print(f"failing commits committed before the rule landed: {', '.join(early) or 'none'}")

        print("\n== every failing commit: lint's reason | the reader's reason | subject | the stamp's first line")
        for pr, (sha, said, reasons, detail, _, subject) in failing:
            mark = "agree" if agrees((sha, said, reasons)) else "DISAGREE"
            print(f"{pr:<5}{sha} {mark} | {' + '.join(said)} | {' + '.join(reasons) or 'OBEYS'} | {subject}"
                  + (f" | {detail}" if detail else ""))

        print("\n== merged in the same window, not a merge commit on main, so not in the replay's count")
        replayed = {r[0] for _, rs in prs for r in rs}
        for number, how in sorted(ASIDE.items()):
            git("fetch", "-q", "origin", f"refs/pull/{number}/head")
            tip = git("rev-parse", "FETCH_HEAD").strip()
            base = git("merge-base", tip, f"{END}").strip()
            shas = git("log", "--no-merges", "--format=%h", f"{base}..{tip}").split() if base != tip else []
            if not shas:
                print(f"#{number} {how}: every commit is already in the history above")
                continue
            rows = judge(f"{base}..{tip}")
            bad = [(r[0], " + ".join(r[1]), " + ".join(r[2])) for r in rows if r[1]]
            print(f"#{number} {how}: {len(rows)} commits not on main, "
                  f"{sum(r[0] in replayed for r in rows)} already replayed, failing {len(bad)}, "
                  f"disagreements {sum(not agrees(r) for r in rows)}")
            for sha, said, reasons in bad:
                print(f"     {sha} | {said} | {reasons}")

        summary(f"between the replay and the lint's own merge: merge commits on {END}..{LINT}", merges(f"{END}..{LINT}"))
        summary(f"after the lint merged: merge commits on {LINT}..{TODAY}", merges(f"{LINT}..{TODAY}"))

        print("\n== a shape the history does not hold: `none <reason>` folded onto an indented second line")
        repo = Path(folder) / "probe"
        repo.mkdir()
        git("init", "-q", cwd=repo)
        for message in ("chore: base\n", "docs: folded reason\n\nVerified: none docs only, and the reason\n"
                                         " wraps onto a second line\nCo-Authored-By: A <a@example.com>\n"):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q",
                            "--allow-empty", "-F", "-"], cwd=repo, input=message, text=True, check=True)
        for problem in lint(repo, "HEAD^..HEAD"):
            print("lint fails it:", lint_reason(problem))
        unfolded = git("show", "-s", "--format=%(trailers:key=Verified,valueonly,unfold)", cwd=repo).strip()
        print("git reads one trailer:", unfolded)


if __name__ == "__main__":
    main()
