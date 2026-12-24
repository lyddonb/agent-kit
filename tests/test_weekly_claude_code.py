"""End-to-end tests for weekly-claude-code.sh against a local bare repo and stub `gh` and `vercel`.
The repos and figures are invented."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/cfo/skills/cfo-books/scripts/weekly-claude-code.sh"
BOOKS = ROOT / "tests/fixtures/books"
REPO = "owner/books"
QREPO = "owner/quality"
QUALITY_BOOKS_FIXTURE = ROOT / "tests/fixtures/quality/books"
SKILL_HEADER = "week,skill,source,version,tool,how,calls,searches,errors,verdict,use\n"

STUB_GH = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["STUB_CALLS"], "a") as f:
    f.write(json.dumps(args) + "\n")
if args[:2] == ["auth", "status"]:
    pass
elif args[:2] == ["api", "repos/owner/books/pulls?state=open&per_page=100"]:
    print(open(os.environ["STUB_PULLS"]).read())
elif args[:2] == ["api", "repos/owner/books/pulls"] and "-f" in args:
    print("https://example.invalid/owner/books/pull/9")
elif args[:2] == ["api", "repos/owner/quality/pulls?state=open&per_page=100"]:
    print(open(os.environ["STUB_QUALITY_PULLS"]).read())
elif args[:2] == ["api", "repos/owner/quality/pulls"] and "-f" in args:
    print("https://example.invalid/owner/quality/pull/4")
else:
    sys.exit(f"stub gh: unexpected call {args}")
"""

# Adds a file the job never staged to every commit.
STUB_GIT_STRAY = """#!/bin/sh
dir=.; prev=; commit=
for a in "$@"; do
  [ "$prev" = -C ] && dir=$a
  [ "$a" = commit ] && commit=1
  prev=$a
done
if [ -n "$commit" ]; then echo x > "$dir/extra.txt"; "$REAL_GIT" -C "$dir" add extra.txt; fi
exec "$REAL_GIT" "$@"
"""

JOB_AUTHOR = "agent-kit cfo weekly job <agent-kit-cfo@users.noreply.github.com>"

TEAM_ID = "team_FAKEID123"  # invented; the tests check it never leaves the request

# A fake Vercel CLI. STUB_VERCEL_MODE: ok, logged-out, two-teams, api-fail or truncated (the last day
# missing). `api` returns one FOCUS row per Pacific day between `from` and `to`, $1.25 on the first.
STUB_VERCEL = r"""#!/usr/bin/env python3
import datetime, json, os, sys, urllib.parse
from zoneinfo import ZoneInfo
args = sys.argv[1:]
mode = os.environ.get("STUB_VERCEL_MODE", "ok")
with open(os.environ["STUB_VERCEL_CALLS"], "a") as f:
    f.write(json.dumps(args) + "\n")
team = {"id": "team_FAKEID123", "slug": "s", "name": "S", "plan": "pro", "current": False}
if args == ["whoami"]:
    sys.exit(1 if mode == "logged-out" else 0)
elif args == ["teams", "ls", "--json"]:
    teams = [team, {**team, "id": "team_OTHER456"}] if mode == "two-teams" else [team]
    print(json.dumps({"teams": teams, "pagination": {"count": len(teams), "next": None, "prev": 0}}))
elif args[:1] == ["api"] and args[2:] == ["--method", "GET"]:
    url = urllib.parse.urlsplit(args[1])
    q = dict(urllib.parse.parse_qsl(url.query))
    if url.path != "/v1/billing/charges" or q.get("teamId") != team["id"]:
        sys.exit(f"stub vercel: unexpected request {args[1]}")
    if mode == "api-fail":
        sys.exit(f"Error: 500 Internal Server Error for {args[1]}")
    pacific = ZoneInfo("America/Los_Angeles")
    edge = lambda v: datetime.datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(pacific).date()
    first, end = edge(q["from"]), edge(q["to"])
    n = (end - first).days - (1 if mode == "truncated" else 0)
    print("> Fetching billing charges")
    for i in range(n):
        d = first + datetime.timedelta(days=i)
        start = datetime.datetime(d.year, d.month, d.day, tzinfo=pacific)
        stop = start + datetime.timedelta(days=1)
        stop = datetime.datetime(stop.year, stop.month, stop.day, tzinfo=pacific)
        cost = "1.25" if i == 0 else "0"
        print('{"BilledCost": %s, "ChargePeriodStart": "%s", "ChargePeriodEnd": "%s", "BillingCurrency": "USD",'
              ' "ChargeCategory": "Usage", "ServiceName": "Fast Data Transfer", "SkuId": "fdt", "RegionId": "iad1",'
              ' "BillingAccountId": "%s", "Tags": {}}' % (cost, start.isoformat(), stop.isoformat(), team["id"]))
else:
    sys.exit(f"stub vercel: unexpected call {args}")
"""

ACTIONS_REPO = "octo/marker-repo-777"  # invented; the tests check it reaches the book and nothing else

# A fake gh for `books.py actions-fetch` (CFO_GH). STUB_ACTIONS_MODE: empty (no repos), ok (one private
# repo with one 90-second job on the Friday of the newest week asked for), running (that job has not
# completed) or fail (the runs call fails). A run's id is its day, so the jobs call can date its job.
STUB_GH_ACTIONS = r"""#!/usr/bin/env python3
import datetime, json, os, re, sys
endpoint = sys.argv[2]
mode = os.environ.get("STUB_ACTIONS_MODE", "empty")
repo = "octo/marker-repo-777"
with open(os.environ["STUB_ACTIONS_CALLS"], "a") as f:
    f.write(endpoint + "\n")
runs = re.match(r"repos/%s/actions/runs\?created=\d{4}-\d\d-\d\d\.\.(\d{4}-\d\d-\d\d)&" % repo, endpoint)
jobs = re.match(r"repos/%s/actions/runs/(\d{8})/jobs\?" % repo, endpoint)
if endpoint == "user":
    out = {"login": "octo"}
elif endpoint == "users/octo/settings/billing/usage":
    sys.exit("gh: Not Found (HTTP 404)")
elif endpoint.startswith("user/repos?"):
    out = [] if mode == "empty" else [{"full_name": repo, "private": True}]
elif runs and mode == "fail":
    sys.exit("gh: Server Error (HTTP 502)")
elif runs:
    day = datetime.date.fromisoformat(runs.group(1)) - datetime.timedelta(days=2)
    out = {"total_count": 1, "workflow_runs": [{"id": int(day.strftime("%Y%m%d")), "path": ".github/workflows/ci.yml",
                                                "updated_at": f"{day}T10:05:00Z", "name": "CI"}]}
elif jobs:
    day = datetime.datetime.strptime(jobs.group(1), "%Y%m%d").date()
    done = mode != "running"
    out = {"total_count": 1, "jobs": [{
        "started_at": f"{day}T10:00:00Z", "completed_at": f"{day}T10:01:30Z" if done else None,
        "status": "completed" if done else "in_progress", "conclusion": "success" if done else None,
        "labels": ["ubuntu-latest"], "runner_name": "GitHub Actions 1"}]}
else:
    sys.exit(f"stub gh for actions: unexpected call {sys.argv[1:]}")
print(json.dumps(out))
"""

TZ = "America/Denver"

STUB_RECORDER = """#!/bin/sh
printf '%s %s\\n' "$(basename "$0")" "$*" >> "$STUB_NOTES"
"""

STUB_OSASCRIPT = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_NOTES"
"""


def denver_today() -> date:
    return datetime.now(ZoneInfo(TZ)).date()


def this_sunday() -> date:
    today = denver_today()
    return today + timedelta(days=(6 - today.weekday()) % 7)


def log_line(day: date, msg_id: str) -> str:
    usage = {"input_tokens": 1_000_000, "output_tokens": 0, "cache_creation_input_tokens": 0,
             "cache_read_input_tokens": 0, "speed": "standard", "service_tier": "standard"}
    return json.dumps({"type": "assistant", "timestamp": f"{day.isoformat()}T12:00:00.000Z", "cwd": "/work/x",
                       "requestId": msg_id, "message": {"id": msg_id, "model": "claude-sonnet-5-5",
                                                        "role": "assistant", "usage": usage}})


def vercel_week() -> str:
    """The week the job fetches: Monday to Monday, ending on the last Monday before yesterday (UTC)."""
    end = datetime.now(timezone.utc).date() - timedelta(days=1)
    return week(end - timedelta(days=end.weekday() + 7))


def week(d: date) -> str:
    iso = d.isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


class WeeklyJob(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        self.logs = self.tmp / "logs/proj"
        self.logs.mkdir(parents=True)
        utc_today = datetime.now(timezone.utc).date()
        monday = utc_today - timedelta(days=utc_today.weekday())
        self.utc_today = utc_today
        self.last_week = monday - timedelta(days=5)   # a Wednesday in the last complete week
        self.old_week = monday - timedelta(days=47)   # a Wednesday about seven weeks back
        lines = [log_line(self.last_week, "m1"), log_line(self.old_week, "m2")]
        # one message a day near the default retention edge (30 days), to catch a partial first week
        lines += [log_line(utc_today - timedelta(days=d), f"edge{d}") for d in range(26, 36)]
        (self.logs / "s.jsonl").write_text("\n".join(lines) + "\n")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(STUB_GH)
        (bin_dir / "gh").chmod(0o755)
        (bin_dir / "osascript").write_text(STUB_OSASCRIPT)
        (bin_dir / "osascript").chmod(0o755)
        (bin_dir / "vercel").write_text(STUB_VERCEL.replace("/usr/bin/env python3", sys.executable))
        (bin_dir / "vercel").chmod(0o755)
        (bin_dir / "gh-actions").write_text(STUB_GH_ACTIONS.replace("/usr/bin/env python3", sys.executable))
        (bin_dir / "gh-actions").chmod(0o755)
        self.actions_calls = self.tmp / "actions-calls.log"
        self.vercel_calls = self.tmp / "vercel-calls.jsonl"
        self.notes = self.tmp / "notes.txt"
        self.calls = self.tmp / "calls.jsonl"
        self.pulls = self.tmp / "pulls.json"
        self.pulls.write_text("[]")
        self.quality_pulls = self.tmp / "quality-pulls.json"
        self.quality_pulls.write_text("[]")
        inherited = {k: v for k, v in os.environ.items() if not k.startswith(("QUALITY_", "AGENTFILES_", "CFO_"))}
        self.env = {**inherited, "HOME": str(self.home), "STUB_QUALITY_PULLS": str(self.quality_pulls), "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "STUB_CALLS": str(self.calls), "STUB_PULLS": str(self.pulls),
                    "CFO_CLONE_URL": str(self.tmp / "origin.git"), "CFO_LOGS": str(self.tmp / "logs"),
                    "CFO_PYTHON": sys.executable, "CFO_TZ": TZ, "STUB_NOTES": str(self.notes),
                    "STUB_VERCEL_CALLS": str(self.vercel_calls), "STUB_VERCEL_MODE": "ok",
                    "CFO_GH": str(bin_dir / "gh-actions"), "STUB_ACTIONS_CALLS": str(self.actions_calls),
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        seed = self.tmp / "seed"
        shutil.copytree(BOOKS, seed)
        self.git(seed, "init", "-q", "-b", "main")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-q", "-m", "seed")
        self.git(self.tmp, "clone", "-q", "--bare", str(seed), str(self.tmp / "origin.git"))
        self.main_sha = self.rev("main")

    def make_quality(self, skills_csv: bool = True) -> Path:
        """A bare quality books repo from the small fixture; the skill-use book holds only its header."""
        seed = self.tmp / "qseed"
        shutil.copytree(QUALITY_BOOKS_FIXTURE, seed / "books")
        if skills_csv:
            (seed / "books/skill-uses.csv").write_text(SKILL_HEADER)
        self.git(seed, "init", "-q", "-b", "main")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-q", "-m", "seed")
        bare = self.tmp / "quality.git"
        self.git(self.tmp, "clone", "-q", "--bare", str(seed), str(bare))
        self.env["QUALITY_CLONE_URL"] = str(bare)
        return bare

    def write_skill_transcript(self):
        """One use of demo:alpha last week: a Skill call, then a tool result. Invented names only."""
        stamp = f"{self.last_week.isoformat()}T10:00:00.000Z"
        records = [
            {"type": "assistant", "timestamp": stamp, "isSidechain": False, "uuid": "u1",
             "message": {"role": "assistant", "content": [
                 {"type": "tool_use", "id": "toolu_01", "name": "Skill", "input": {"skill": "demo:alpha"}}]}},
            {"type": "user", "timestamp": stamp, "isSidechain": False, "uuid": "u2",
             "message": {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": "toolu_02", "is_error": False, "content": "x"}]}},
        ]
        (self.logs / "skills.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))

    def quality_git(self, *args) -> str:
        return self.git(self.tmp / "quality.git", *args)

    def quality_branches(self) -> list[str]:
        return sorted(self.quality_git("for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def quality_rows(self, ref: str) -> list[str]:
        return self.quality_git("show", f"{ref}:books/skill-uses.csv").splitlines()[1:]

    def quality_run(self, *extra) -> subprocess.CompletedProcess:
        return self.run_job("--quality-repo", QREPO, *extra)

    def git(self, cwd, *args) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def rev(self, ref: str) -> str:
        return self.git(self.tmp / "origin.git", "rev-parse", ref)

    def branches(self) -> list[str]:
        out = self.git(self.tmp / "origin.git", "for-each-ref", "--format=%(refname:short)", "refs/heads")
        return sorted(out.split())

    def ledger(self, ref: str) -> str:
        return self.git(self.tmp / "origin.git", "show", f"{ref}:ledger/charges.csv")

    def run_job(self, *extra) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SCRIPT), "--repo", REPO, *extra], env=self.env, capture_output=True,
                              text=True)

    def gh_calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def open_pr(self, branch: str):
        seed = self.tmp / "pr"
        self.git(self.tmp, "clone", "-q", str(self.tmp / "origin.git"), str(seed))
        self.git(seed, "checkout", "-q", "-b", branch)
        (seed / "briefs").mkdir(exist_ok=True)
        (seed / "briefs/old.md").write_text("an earlier brief\n")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-q", "-m", "earlier brief")
        self.git(seed, "push", "-q", "origin", branch)
        self.pulls.write_text(json.dumps([{"head": {"ref": "feature/other", "repo": {"full_name": REPO}},
                                           "created_at": "2026-01-01T00:00:00Z"},
                                          {"head": {"ref": branch, "repo": {"full_name": REPO}},
                                           "created_at": "2026-01-02T00:00:00Z"}]))

    def test_no_open_pr_opens_one_on_a_new_brief_branch(self):
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        self.assertEqual(self.branches(), sorted(["main", branch]))
        self.assertEqual(self.rev("main"), self.main_sha, "main must never move")
        self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger(branch))
        create = [c for c in self.gh_calls() if "-f" in c]
        self.assertEqual(len(create), 1, self.gh_calls())
        self.assertIn(f"head={branch}", create[0])
        self.assertIn("base=main", create[0])

    def test_after_this_sundays_brief_merged_the_branch_is_for_next_sunday(self):
        sunday = this_sunday()
        seed = self.tmp / "merged"
        self.git(self.tmp, "clone", "-q", str(self.tmp / "origin.git"), str(seed))
        (seed / "briefs").mkdir(exist_ok=True)
        (seed / f"briefs/{sunday.isoformat()}.md").write_text("this Sunday's brief, merged\n")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-q", "-m", "merged brief")
        self.git(seed, "push", "-q", "origin", "main")
        self.main_sha = self.rev("main")
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.branches(), sorted(["main", f"cfo/brief-{(sunday + timedelta(days=7)).isoformat()}"]))

    def test_open_brief_pr_gets_the_rows_and_no_new_pr(self):
        self.open_pr("cfo/brief-2026-01-04")
        before = self.rev("cfo/brief-2026-01-04")
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.branches(), ["cfo/brief-2026-01-04", "main"])
        self.assertEqual(self.git(self.tmp / "origin.git", "rev-parse", "cfo/brief-2026-01-04~1"), before,
                         "one fast-forward commit on top of the PR branch")
        self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger("cfo/brief-2026-01-04"))
        self.assertEqual(self.rev("main"), self.main_sha)
        self.assertEqual([c for c in self.gh_calls() if "-f" in c], [])

    def test_second_run_pushes_nothing(self):
        self.open_pr("cfo/brief-2026-01-04")
        self.assertEqual(self.run_job().returncode, 0)
        after_first = self.rev("cfo/brief-2026-01-04")
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing to push", r.stdout)
        self.assertEqual(self.rev("cfo/brief-2026-01-04"), after_first)

    def test_weeks_outside_log_retention_are_not_written(self):
        self.open_pr("cfo/brief-2026-01-04")
        self.assertEqual(self.run_job().returncode, 0)
        ledger = self.ledger("cfo/brief-2026-01-04")
        self.assertNotIn(f"claude-code:{week(self.old_week)}:", ledger, "default 30-day retention")

    def test_longer_retention_widens_the_window(self):
        (self.home / ".claude/settings.json").write_text('{"cleanupPeriodDays": 120}')
        self.open_pr("cfo/brief-2026-01-04")
        self.assertEqual(self.run_job().returncode, 0)
        self.assertIn(f"claude-code:{week(self.old_week)}:unassigned", self.ledger("cfo/brief-2026-01-04"))

    def test_dry_run_pushes_nothing(self):
        r = self.run_job("--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("dry run", r.stdout)
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual([c for c in self.gh_calls() if "-f" in c], [])

    def test_books_failing_against_main_push_nothing(self):
        self.open_pr("cfo/brief-2026-01-04")
        before = self.rev("cfo/brief-2026-01-04")
        bad = self.tmp / "bad"
        self.git(self.tmp, "clone", "-q", "-b", "cfo/brief-2026-01-04", str(self.tmp / "origin.git"), str(bad))
        ledger = bad / "ledger/charges.csv"
        ledger.write_text(ledger.read_text().replace(",20.00,USD,,shared,", ",25.00,USD,,shared,", 1))
        self.git(bad, "commit", "-q", "-am", "rewrite a past amount (passes alone, fails against main)")
        self.git(bad, "push", "-q", "origin", "cfo/brief-2026-01-04")
        broken = self.rev("cfo/brief-2026-01-04")
        r = self.run_job()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("books check failed", r.stderr)
        self.assertEqual(self.rev("cfo/brief-2026-01-04"), broken)
        self.assertNotEqual(broken, before)

    def test_no_week_starts_before_the_retention_window(self):
        self.assertEqual(self.run_job().returncode, 0)
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        earliest = self.utc_today - timedelta(days=28)
        for line in self.ledger(branch).splitlines()[1:]:
            cells = line.split(",")
            if cells[11] == "claude-code-logs":
                self.assertGreaterEqual(date.fromisoformat(cells[1]), earliest, line)

    def test_failure_notifies_once(self):
        self.env["CFO_LOGS"] = str(self.tmp / "missing")
        r = self.run_job()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("claude-code failed", r.stderr)
        self.assertEqual(len(self.notes.read_text().splitlines()), 1, self.notes.read_text())

    def test_failure_inside_a_function_notifies_once(self):
        self.env["STUB_PULLS"] = str(self.tmp / "no-such-file")  # the stub gh exits non-zero
        r = self.run_job()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("FAILED", r.stderr)
        self.assertEqual(len(self.notes.read_text().splitlines()), 1, r.stderr)

    def test_without_repo_or_books_it_names_both_fixes(self):
        env = {k: v for k, v in self.env.items() if k != "CFO_BOOKS"}
        r = subprocess.run(["bash", str(SCRIPT), "--print-plist"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("CFO_BOOKS isn't set", r.stderr, "no home-folder guess: the books location must be explicit")
        self.assertIn("--repo", r.stderr)

    def test_unmerged_branch_without_a_pr_is_reused_and_gets_its_pr(self):
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        seed = self.tmp / "orphan"
        self.git(self.tmp, "clone", "-q", str(self.tmp / "origin.git"), str(seed))
        self.git(seed, "checkout", "-q", "-b", branch)
        (seed / "briefs").mkdir(exist_ok=True)
        (seed / "briefs/wip.md").write_text("pushed before its PR was opened\n")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-q", "-m", "wip")
        self.git(seed, "push", "-q", "origin", branch)
        before = self.rev(branch)
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.branches(), sorted(["main", branch]), "no -2 branch")
        self.assertEqual(self.git(self.tmp / "origin.git", "rev-parse", f"{branch}~1"), before)
        self.assertEqual(len([c for c in self.gh_calls() if "-f" in c]), 1)

    def test_rejected_push_is_retried_once_from_the_new_tip(self):
        self.open_pr("cfo/brief-2026-01-04")
        hook = self.tmp / "origin.git/hooks/pre-receive"
        flag = self.tmp / "rejected-once"
        hook.write_text(f"#!/bin/sh\n[ -e {flag} ] && exit 0\ntouch {flag}\necho simulated race >&2\nexit 1\n")
        hook.chmod(0o755)
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("retrying once", r.stdout)
        self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger("cfo/brief-2026-01-04"))

    def vercel_api_calls(self) -> list[list[str]]:
        if not self.vercel_calls.exists():
            return []
        return [c for c in map(json.loads, self.vercel_calls.read_text().splitlines()) if c[:1] == ["api"]]

    def all_history(self) -> str:
        """Every commit message and diff on every branch of origin."""
        return self.git(self.tmp / "origin.git", "log", "-p", "--all")

    def test_last_weeks_vercel_billing_is_booked_and_ids_stay_out(self):
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        ledger = self.ledger(branch)
        vrows = [line for line in ledger.splitlines() if ",vercel-focus," in line]
        self.assertEqual(len(vrows), 1, ledger)
        self.assertIn(",1.25,USD,,shared,", vrows[0])
        self.assertIn(f"vercel-focus:{vercel_week()}:shared", vrows[0])
        self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", ledger, "Claude Code rows still land")
        self.assertIn(f"Vercel usage for {vercel_week()}", self.all_history())
        self.assertEqual(len(self.vercel_api_calls()), 1)
        for where, text in (("stdout", r.stdout), ("stderr", r.stderr), ("history", self.all_history()),
                            ("gh calls", json.dumps(self.gh_calls()))):
            self.assertNotIn("FAKEID123", text, f"team id leaked into {where}")

    def test_vercel_week_runs_monday_to_monday_at_midnight_pacific(self):
        cases = [  # UTC run date -> from, to
            ("2026-07-12", "2026-06-29T07:00:00.000Z", "2026-07-06T07:00:00.000Z"),  # summer time
            ("2026-01-11", "2025-12-29T08:00:00.000Z", "2026-01-05T08:00:00.000Z"),  # winter time
            ("2026-11-08", "2026-10-26T07:00:00.000Z", "2026-11-02T08:00:00.000Z"),  # ends Sunday Nov 1
            ("2026-03-15", "2026-03-02T08:00:00.000Z", "2026-03-09T07:00:00.000Z"),  # starts Sunday Mar 8
            ("2026-11-09", "2026-10-26T07:00:00.000Z", "2026-11-02T08:00:00.000Z"),  # Monday: last week isn't closed
        ]
        for today, frm, to in cases:
            with self.subTest(today=today):
                self.vercel_calls.unlink(missing_ok=True)
                self.env["CFO_UTC_TODAY"] = today
                r = self.run_job("--dry-run")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                [call] = self.vercel_api_calls()
                q = dict(p.split("=", 1) for p in call[1].split("?", 1)[1].split("&"))
                self.assertEqual((q["from"], q["to"]), (frm, to))
                monday = date.fromisoformat(frm[:10]) + timedelta(days=1 if frm[11:13] == "07" else 0)
                self.assertIn(f"Vercel weeks: {week(monday)} | incomplete: none", r.stdout,
                              "the stub's 23- or 25-hour day still makes a whole week")
        self.assertEqual(self.branches(), ["main"])

    def test_vercel_missing_or_logged_out_skips_only_vercel(self):
        for case in ("logged-out", "missing"):
            with self.subTest(case=case):
                if case == "missing":
                    (self.tmp / "bin/vercel").unlink()
                    self.env["PATH"] = f"{self.tmp / 'bin'}:/usr/bin:/bin"
                else:
                    self.env["STUB_VERCEL_MODE"] = case
                r = self.run_job()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("skipping Vercel billing", r.stdout)
                ledger = self.ledger(f"cfo/brief-{this_sunday().isoformat()}")
                self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", ledger)
                self.assertNotIn(",vercel-focus,", ledger)
                self.assertFalse(self.notes.exists(), "a skip is logged, not notified")
                self.assertEqual(self.vercel_api_calls(), [])

    def test_vercel_problems_book_nothing_and_fail_after_claude_code(self):
        cases = [("api-fail", "vercel api exited 1"), ("truncated", "books.py vercel exited 1"),
                 ("two-teams", "couldn't pick the Vercel team")]
        for mode, message in cases:
            with self.subTest(mode=mode):
                self.notes.unlink(missing_ok=True)
                self.env["STUB_VERCEL_MODE"] = mode
                r = self.run_job()
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(message, r.stderr)
                if mode == "truncated":
                    self.assertIn(f"incomplete weeks: {vercel_week()}", r.stderr)
                ledger = self.ledger(f"cfo/brief-{this_sunday().isoformat()}")
                self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", ledger, "Claude Code rows pushed first")
                self.assertNotIn(",vercel-focus,", ledger)
                self.assertEqual(len(self.notes.read_text().splitlines()), 1, self.notes.read_text())
                self.assertNotIn("FAKEID123", r.stdout + r.stderr, "the failed request's URL is redacted")
                self.assertEqual(r.stderr.count("FAILED"), 1, r.stderr)

    def actions_book(self, ref: str) -> str:
        listed = self.git(self.tmp / "origin.git", "ls-tree", "--name-only", ref, "--", "ledger/actions.csv")
        return self.git(self.tmp / "origin.git", "show", f"{ref}:ledger/actions.csv") if listed else ""

    def actions_weeks(self, ref: str) -> list[str]:
        return sorted({line.rsplit(",", 1)[1].split(":")[1] for line in self.actions_book(ref).splitlines()[1:]})

    def actions_endpoints(self) -> list[str]:
        return self.actions_calls.read_text().splitlines() if self.actions_calls.exists() else []

    def book_actions_week_on_main(self, monday: date):
        """Main's Actions book holds the week of `monday`, written by books.py from a fetch with no repos."""
        scratch = self.tmp / "actions-seed"
        shutil.copytree(BOOKS, scratch)
        end = monday + timedelta(days=7)
        fetch = self.tmp / "seed-fetch.jsonl"
        fetch.write_text(json.dumps({"kind": "fetch", "owner": "octo", "since": monday.isoformat(), "until": end.isoformat(),
                                     "fetched": end.isoformat(), "billing_usage_api": 404}) + "\n"
                         + json.dumps({"kind": "end", "repos": 0, "runs": 0, "jobs": 0}) + "\n")
        subprocess.run([sys.executable, str(SCRIPT.parent / "books.py"), "actions", str(scratch), str(fetch),
                        "--through", end.isoformat()], check=True, capture_output=True)
        self.commit_to(self.tmp / "origin.git", {"ledger/actions.csv": (scratch / "ledger/actions.csv").read_text()})
        shutil.rmtree(scratch)

    def closed_monday(self) -> date:
        """The Monday of the newest closed week (UTC)."""
        return self.utc_today - timedelta(days=self.utc_today.weekday() + 7)

    def test_last_weeks_actions_usage_is_booked_and_repo_names_stay_in_the_book(self):
        self.env["STUB_ACTIONS_MODE"] = "ok"
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        last = week(self.closed_monday())
        [row] = [line for line in self.actions_book(branch).splitlines() if "marker-repo-777" in line]
        self.assertIn(f",{ACTIONS_REPO},private,.github/workflows/ci.yml,", row)
        self.assertIn(",1,2,", row, "one job of 90 seconds is two minutes")
        self.assertIn(f"gh-actions:{last}:fetched-", row)
        self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger(branch), "Claude Code rows still land")
        self.assertNotIn("gh-actions", self.ledger(branch), "Actions rows never go to the charges ledger")
        files = self.git(self.tmp / "origin.git", "diff", "--name-only", "main", branch).split()
        self.assertEqual(files, ["ledger/actions.csv", "ledger/charges.csv"], "one commit, the two books and nothing else")
        self.assertIn(f"GitHub Actions usage for {last}", self.git(self.tmp / "origin.git", "log", "-1", "--format=%B", branch))
        self.assertEqual(self.rev("main"), self.main_sha)
        for where, text in (("stdout", r.stdout), ("stderr", r.stderr), ("gh calls", json.dumps(self.gh_calls())),
                            ("commit messages", self.git(self.tmp / "origin.git", "log", "--all", "--format=%B"))):
            self.assertNotIn("marker-repo-777", text, f"a repo name leaked into {where}")

    def test_a_week_that_crosses_a_month_is_booked_as_two_segments(self):
        self.env.update(STUB_ACTIONS_MODE="ok", STUB_VERCEL_MODE="logged-out", CFO_UTC_TODAY="2027-01-05")
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = self.actions_book(f"cfo/brief-{this_sunday().isoformat()}").splitlines()[1:]
        self.assertEqual([line.split(",")[:3] for line in rows],
                         [["2026-12-28", "2026-12-31", "-"], ["2027-01-01", "2027-01-03", ACTIONS_REPO]],
                         "December's part had no job and is booked as read; the job ran on January 1")

    def test_actions_fetch_starts_the_week_after_the_books_latest(self):
        newest = self.closed_monday()
        self.book_actions_week_on_main(newest - timedelta(days=21))
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        want = [week(newest - timedelta(days=7 * n)) for n in (3, 2, 1, 0)]
        self.assertEqual(self.actions_weeks(branch), sorted(want), "the three missed weeks are caught up")
        self.assertIn(f"Monday {newest - timedelta(days=14)} up to Monday {newest + timedelta(days=7)}", r.stdout)

    def test_no_actions_fetch_when_the_book_is_through_the_last_closed_week(self):
        self.book_actions_week_on_main(self.closed_monday())
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("nothing to fetch", r.stdout)
        self.assertEqual(self.actions_endpoints(), [], "gh is not asked about a week the book holds")
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        self.assertEqual(self.git(self.tmp / "origin.git", "diff", "--name-only", "main", branch).split(), ["ledger/charges.csv"])

    def test_actions_problems_book_nothing_and_fail_after_the_other_rows(self):
        cases = [("fail", "books.py actions-fetch exited 2"), ("running", "books.py actions exited 1")]
        for mode, message in cases:
            with self.subTest(mode=mode):
                self.notes.unlink(missing_ok=True)
                self.env["STUB_ACTIONS_MODE"] = mode
                r = self.run_job()
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(f"GitHub Actions: {message}", r.stderr)
                if mode == "running":
                    self.assertIn(f"incomplete weeks: {week(self.closed_monday())}", r.stderr)
                else:
                    self.assertIn("(HTTP 502)", r.stderr, "the reason survives the redaction")
                branch = f"cfo/brief-{this_sunday().isoformat()}"
                self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger(branch), "the other rows are pushed first")
                self.assertIn(",vercel-focus,", self.ledger(branch))
                self.assertEqual(self.actions_book(branch), "")
                self.assertEqual(len(self.notes.read_text().splitlines()), 1, self.notes.read_text())
                self.assertNotIn("marker-repo-777", r.stdout + r.stderr + self.notes.read_text(), "the failed call's repo is redacted")
                self.assertEqual(r.stderr.count("FAILED"), 1, r.stderr)

    def test_a_running_job_holds_back_the_complete_weeks_fetched_with_it(self):
        self.book_actions_week_on_main(self.closed_monday() - timedelta(days=14))
        before = self.actions_book("main")
        self.env["STUB_ACTIONS_MODE"] = "running"
        r = self.run_job()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        self.assertEqual(self.actions_book(branch), before,
                         "booking the complete week would move the next fetch past the incomplete one")

    def test_an_actions_problem_is_reported_beside_a_vercel_problem(self):
        self.env.update(STUB_ACTIONS_MODE="fail", STUB_VERCEL_MODE="api-fail")
        r = self.run_job()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stderr, r"FAILED: Vercel: vercel api exited 1.*; GitHub Actions: books.py actions-fetch exited 2")

    def test_dry_run_shows_the_actions_rows_and_pushes_nothing(self):
        self.env["STUB_ACTIONS_MODE"] = "ok"
        r = self.run_job("--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"GitHub Actions weeks: {week(self.closed_monday())} | already booked: none", r.stdout)
        self.assertRegex(r.stdout, rf"{ACTIONS_REPO} \.github/workflows/ci\.yml \S+ 2 min 0\.\d+")
        self.assertEqual(self.branches(), ["main"])

    def test_install_status_uninstall(self):
        import plistlib
        bin_dir = self.tmp / "bin"
        for tool in ("launchctl", "plutil", "uv"):
            (bin_dir / tool).write_text(STUB_RECORDER)
            (bin_dir / tool).chmod(0o755)
        books_dir = self.tmp / "books-checkout"
        self.git(self.tmp, "clone", "-q", str(self.tmp / "origin.git"), str(books_dir))
        self.git(books_dir, "remote", "set-url", "origin", "git@github.com:owner/books.git")
        settings = self.home / ".claude/settings.json"
        settings.write_text('{"model": "opus", "cleanupPeriodDays": 30}')
        self.env.update(CFO_BOOKS=str(books_dir), CFO_JOB_PATH=f"{bin_dir}:/usr/bin:/bin")
        r = subprocess.run(["bash", str(SCRIPT), "--install"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("every hour from Sunday 06:00 to Monday 23:59", r.stdout, "the install message states the schedule the plist has")
        self.assertNotIn("every Sunday at 06:00", r.stdout, "the old once-a-week schedule is gone")
        plist = plistlib.loads((self.home / "Library/LaunchAgents/dev.agent-kit.cfo-claude-code.plist").read_bytes())
        self.assertEqual(plist["ProgramArguments"], ["/bin/bash", str(SCRIPT), "--repo", REPO, "--scheduled"],
                         "repo from the books' remote")
        self.assertEqual(json.loads(settings.read_text()), {"model": "opus", "cleanupPeriodDays": 120})
        self.assertEqual(json.loads(Path(str(settings) + ".bak").read_text())["cleanupPeriodDays"], 30)
        self.assertIn("launchctl bootstrap gui/", self.notes.read_text())
        r = subprocess.run(["bash", str(SCRIPT), "--install"], env=self.env, capture_output=True, text=True)
        self.assertIn("left as is", r.stdout)
        r = subprocess.run(["bash", str(SCRIPT), "--uninstall"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.home / "Library/LaunchAgents/dev.agent-kit.cfo-claude-code.plist").exists())
        self.assertIn("launchctl bootout gui/", self.notes.read_text())

    def test_plist_is_valid_and_points_at_this_script(self):
        r = self.run_job("--print-plist")
        self.assertEqual(r.returncode, 0, r.stderr)
        import plistlib
        plist = plistlib.loads(r.stdout.encode())
        self.assertEqual(plist["ProgramArguments"], ["/bin/bash", str(SCRIPT), "--repo", REPO, "--scheduled"])
        self.assertEqual(plist["StartCalendarInterval"], {"Minute": 0})

    def test_skill_uses_are_pushed_to_a_quality_brief_branch_with_a_pr(self):
        self.make_quality()
        self.write_skill_transcript()
        main_before = self.quality_git("rev-parse", "main")
        r = self.quality_run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        branch = f"quality/brief-{this_sunday().isoformat()}"
        self.assertEqual(self.quality_branches(), sorted(["main", branch]))
        self.assertEqual(self.quality_git("rev-parse", "main"), main_before, "main must never move")
        [row] = self.quality_rows(branch)
        self.assertTrue(row.startswith(f"{week(self.last_week)},alpha,"), row)
        self.assertEqual(self.quality_git("log", "-1", "--format=%s", branch), f"Skill uses for {week(self.last_week)}")
        self.assertEqual(self.quality_git("diff", "--name-only", "main", branch), "books/skill-uses.csv")
        creates = [c for c in self.gh_calls() if "-f" in c and c[1] == f"repos/{QREPO}/pulls"]
        self.assertEqual(len(creates), 1, self.gh_calls())
        self.assertIn(f"head={branch}", creates[0])
        self.assertIn(f"title=Quality brief {this_sunday().isoformat()}: skill uses (brief pending)", creates[0])
        self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger(f"cfo/brief-{this_sunday().isoformat()}"),
                      "the cfo rows land as before")
        for where, text in (("stdout", r.stdout), ("stderr", r.stderr), ("gh calls", json.dumps(self.gh_calls()))):
            self.assertNotIn("alpha", text, f"a skill name leaked into {where}")
            self.assertNotIn("demo", text, f"a plugin name leaked into {where}")

    def test_second_run_books_no_skill_uses_again(self):
        self.make_quality()
        self.write_skill_transcript()
        self.assertEqual(self.quality_run().returncode, 0)
        branch = f"quality/brief-{this_sunday().isoformat()}"
        after_first = self.quality_git("rev-parse", branch)
        r = self.quality_run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no new skill uses", r.stdout)
        self.assertEqual(self.quality_git("rev-parse", branch), after_first)
        self.assertEqual(len([c for c in self.gh_calls() if "-f" in c and c[1] == f"repos/{QREPO}/pulls"]), 1)

    def test_open_quality_pr_takes_the_rows_and_no_new_pr_is_opened(self):
        bare = self.make_quality()
        self.write_skill_transcript()
        seed = self.tmp / "qpr"
        self.git(self.tmp, "clone", "-q", str(bare), str(seed))
        self.git(seed, "checkout", "-q", "-b", "quality/brief-2026-01-04")
        (seed / "note.md").write_text("an earlier brief\n")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-q", "-m", "earlier brief")
        self.git(seed, "push", "-q", "origin", "quality/brief-2026-01-04")
        self.quality_pulls.write_text(json.dumps([
            {"head": {"ref": "quality/brief-2026-01-04", "repo": {"full_name": QREPO}}, "created_at": "2026-01-02T00:00:00Z"},
            {"head": {"ref": "quality/brief-2026-01-11", "repo": {"full_name": "fork/quality"}}, "created_at": "2026-01-01T00:00:00Z"}]))
        r = self.quality_run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.quality_branches(), ["main", "quality/brief-2026-01-04"])
        self.assertEqual(len(self.quality_rows("quality/brief-2026-01-04")), 1)
        self.assertEqual([c for c in self.gh_calls() if "-f" in c and c[1] == f"repos/{QREPO}/pulls"], [])

    def test_rejected_quality_push_is_retried_once(self):
        bare = self.make_quality()
        self.write_skill_transcript()
        hook = bare / "hooks/pre-receive"
        flag = self.tmp / "q-rejected-once"
        hook.write_text(f"#!/bin/sh\n[ -e {flag} ] && exit 0\ntouch {flag}\necho simulated race >&2\nexit 1\n")
        hook.chmod(0o755)
        r = self.quality_run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("retrying once", r.stdout)
        self.assertEqual(len(self.quality_rows(f"quality/brief-{this_sunday().isoformat()}")), 1)

    def test_without_a_quality_repo_the_quality_books_are_never_touched(self):
        bare = self.make_quality()
        self.write_skill_transcript()
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("skipping skill uses", r.stdout)
        self.assertEqual(self.quality_branches(), ["main"])
        self.assertFalse([c for c in self.gh_calls() if "quality" in json.dumps(c)], self.gh_calls())
        self.assertEqual(self.branches(), sorted(["main", f"cfo/brief-{this_sunday().isoformat()}"]))
        self.assertEqual(r.stderr, "")

    def test_quality_repo_defaults_from_the_quality_books_remote(self):
        checkout = self.tmp / "quality-checkout"
        self.git(self.tmp, "init", "-q", str(checkout))
        self.git(checkout, "remote", "add", "origin", "git@github.com:owner/quality.git")
        self.env["QUALITY_BOOKS"] = str(checkout)
        import plistlib
        plist = plistlib.loads(self.run_job("--print-plist").stdout.encode())
        self.assertEqual(plist["ProgramArguments"], ["/bin/bash", str(SCRIPT), "--repo", REPO, "--quality-repo", QREPO, "--scheduled"])

    def test_plist_carries_the_quality_repo_only_when_set(self):
        import plistlib
        with_flag = plistlib.loads(self.quality_run("--print-plist").stdout.encode())
        self.assertEqual(with_flag["ProgramArguments"],
                         ["/bin/bash", str(SCRIPT), "--repo", REPO, "--quality-repo", QREPO, "--scheduled"])
        without = plistlib.loads(self.run_job("--print-plist").stdout.encode())
        self.assertEqual(without["ProgramArguments"], ["/bin/bash", str(SCRIPT), "--repo", REPO, "--scheduled"])
        self.assertEqual([k for k in without.get("EnvironmentVariables", {}) if "QUALITY" in k], [],
                         "no quality setting reaches the job's environment either")

    def make_lock(self) -> Path:
        lock = self.tmp / "profiles" / "agentfiles.lock"
        lock.parent.mkdir(exist_ok=True)
        lock.write_text(json.dumps({"version": 1, "sources": {}, "items": {
            "plugin:mine:@demo": {"commit": "c" * 40, "hash": "sha256:0"}}}))
        return lock

    def test_the_installed_job_carries_the_lock_because_its_environment_has_none(self):
        import plistlib
        lock = self.make_lock().resolve()
        want = ["/bin/bash", str(SCRIPT), "--repo", REPO, "--quality-repo", QREPO, "--agentfiles-lock", str(lock), "--scheduled"]
        cases = {"the flag": (["--agentfiles-lock", str(lock)], {}),
                 "AGENTFILES_LOCK": ([], {"AGENTFILES_LOCK": str(lock)}),
                 "AGENTFILES_HOME": ([], {"AGENTFILES_HOME": str(lock.parent)})}
        for case, (flags, env) in cases.items():
            with self.subTest(case=case), unittest.mock.patch.dict(self.env, env):
                plist = plistlib.loads(self.quality_run(*flags, "--print-plist").stdout.encode())
                self.assertEqual(plist["ProgramArguments"], want)
        with unittest.mock.patch.dict(self.env, {"AGENTFILES_LOCK": str(lock)}):
            no_pass = plistlib.loads(self.run_job("--print-plist").stdout.encode())
        self.assertEqual(no_pass["ProgramArguments"], ["/bin/bash", str(SCRIPT), "--repo", REPO, "--scheduled"],
                         "no pass, no lock")

    def test_a_lock_that_is_not_a_file_is_refused(self):
        r = self.quality_run("--agentfiles-lock", str(self.tmp / "nope.lock"), "--print-plist")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("Not a file", r.stderr)

    def test_rows_take_their_version_from_the_lock_the_job_was_given(self):
        self.make_quality()
        self.write_skill_transcript()
        r = self.quality_run("--agentfiles-lock", str(self.make_lock()))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        [row] = self.quality_rows(f"quality/brief-{this_sunday().isoformat()}")
        self.assertEqual(row.split(",")[1:4], ["alpha", "mine:@demo", "c" * 40])
        self.assertNotIn("skill versions will be empty", r.stdout)

    def test_a_malformed_quality_repo_is_refused(self):
        r = self.run_job("--quality-repo", "not a repo")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("Not a GitHub OWNER/NAME", r.stderr)
        self.assertIn("--agentfiles-lock FILE", r.stderr)
        self.assertNotIn("set -Eeuo", r.stderr, "usage prints the usage lines, not the script")

    def test_books_without_skill_uses_csv_skip_the_pass(self):
        self.make_quality(skills_csv=False)
        self.write_skill_transcript()
        r = self.quality_run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("skill-uses.csv is not in the quality books yet; skipping", r.stdout)
        self.assertEqual(self.quality_branches(), ["main"])
        self.assertEqual([c for c in self.gh_calls() if "-f" in c and c[1] == f"repos/{QREPO}/pulls"], [])
        self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger(f"cfo/brief-{this_sunday().isoformat()}"))

    def test_missing_quality_py_skips_the_pass(self):
        self.make_quality()
        self.env["QUALITY_PY"] = str(self.tmp / "no-such-quality.py")
        r = self.quality_run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("skipping skill uses", r.stdout)
        self.assertEqual(self.quality_branches(), ["main"])

    def test_a_failing_pass_still_pushes_the_cfo_rows_then_fails(self):
        self.make_quality()
        failing = self.tmp / "failing_quality.py"
        failing.write_text("import sys\nprint('1 problems; refusing')\nsys.exit(1)\n")
        broken_clone = self.tmp / "no-such-quality.git"
        for case in ("quality.py exits 1", "clone fails"):
            with self.subTest(case=case):
                self.notes.unlink(missing_ok=True)
                if case == "clone fails":
                    self.env["QUALITY_CLONE_URL"] = str(broken_clone)
                else:
                    self.env["QUALITY_PY"] = str(failing)
                r = self.quality_run()
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("skill uses", r.stderr.split("FAILED")[-1])
                self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger(f"cfo/brief-{this_sunday().isoformat()}"),
                              "the cfo rows are pushed first")
                self.assertEqual(self.quality_branches(), ["main"])
                self.assertEqual(len(self.notes.read_text().splitlines()), 1, self.notes.read_text())

    def test_a_vercel_problem_and_a_skills_problem_are_both_reported(self):
        self.make_quality()
        failing = self.tmp / "failing_quality.py"
        failing.write_text("import sys\nsys.exit(1)\n")
        self.env.update(QUALITY_PY=str(failing), STUB_VERCEL_MODE="api-fail")
        r = self.quality_run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        final = r.stderr.split("FAILED:")[-1]
        self.assertIn("Vercel: vercel api exited 1", final)
        self.assertIn("skill uses", final)
        self.assertEqual(len(self.notes.read_text().splitlines()), 1)

    def test_dry_run_pushes_nothing_to_the_quality_repo(self):
        self.make_quality()
        self.write_skill_transcript()
        r = self.quality_run("--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("would book 1 skill uses", r.stdout)
        self.assertIn(f"would push skill uses to quality/brief-{this_sunday().isoformat()}", r.stdout)
        self.assertEqual(self.quality_branches(), ["main"])
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual([c for c in self.gh_calls() if "-f" in c], [])


    SUNDAY = "2026-11-22"
    FULL_WAKE = "CPU Graphics Audio Network"
    DARK_WAKE = "CPU Network"
    NO_REPO = "no-such-repo.git"
    FRESH_WAKE_S = 20
    HELD_WAKE_S = 3600

    def schedule(self, wake: str = FULL_WAKE, awake_s: int = FRESH_WAKE_S):
        self.stamp = self.tmp / "state/cfo-claude-code.done"
        pmset = self.tmp / "pmset"
        pmset.write_text(f"#!/bin/sh\necho 'System-wide power settings:'\n"
                         f"echo 'Current System Capabilities are: {wake}'\n")
        pmset.chmod(0o755)
        sysctl = self.tmp / "sysctl"
        sysctl.write_text("#!/bin/sh\n[ \"$*\" = '-n kern.waketime' ] || exit 1\n"
                          "echo \"{ sec = $STUB_WOKE_AT, usec = 0 } Thu Jan  1 00:00:00 2026\"\n")
        sysctl.chmod(0o755)
        self.env.update(CFO_STATE_DIR=str(self.stamp.parent), CFO_PMSET=str(pmset), CFO_SYSCTL=str(sysctl),
                        STUB_WOKE_AT=str(int(time.time()) - awake_s), CFO_NOW=f"{self.SUNDAY}T07:00")

    def scheduled(self, now: str | None = None) -> subprocess.CompletedProcess:
        if now:
            self.env["CFO_NOW"] = now
        return self.run_job("--scheduled")

    def write_stamp(self, key: str):
        self.stamp.parent.mkdir(parents=True)
        self.stamp.write_text(key + "\n")

    def test_a_dark_wake_books_nothing_and_tries_again_next_hour(self):
        self.schedule(self.DARK_WAKE)
        self.env["CFO_CLONE_URL"] = str(self.tmp / self.NO_REPO)
        r = self.scheduled()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "cfo-claude-code: brief dark wake (CPU Network); trying again next hour\n")
        self.assertEqual(r.stderr, "")
        self.assertEqual(self.gh_calls(), [])
        self.assertFalse(self.vercel_calls.exists())
        self.assertFalse(self.stamp.exists())

    def test_a_dark_wake_that_has_lasted_books_the_week(self):
        self.schedule(self.DARK_WAKE, awake_s=self.HELD_WAKE_S)
        r = self.scheduled()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("dark wake", r.stdout, "awake for an hour with no display is not a brief wake")
        self.assertIn(f"cfo/brief-{this_sunday().isoformat()}", self.branches())
        self.assertEqual(self.stamp.read_text().strip(), self.SUNDAY)

    def test_a_dark_wake_is_brief_until_it_has_lasted_fifteen_minutes(self):
        for awake_s, brief in ((0, True), (14 * 60, True), (16 * 60, False)):
            with self.subTest(awake_s=awake_s):
                self.schedule(self.DARK_WAKE, awake_s=awake_s)
                self.env["CFO_CLONE_URL"] = str(self.tmp / self.NO_REPO)
                r = self.scheduled()
                self.assertEqual("brief dark wake" in r.stdout, brief, r.stdout)
                self.assertEqual(r.returncode == 0, brief, "past fifteen minutes the run starts, and fails on the missing repo")

    def test_a_wake_time_that_cannot_be_read_does_not_block_the_run(self):
        unreadable = {"no sysctl": {"CFO_SYSCTL": str(self.tmp / "no-sysctl")}, "not a number": {"STUB_WOKE_AT": "soon"},
                      "never slept": {"STUB_WOKE_AT": "0"}}
        for name, env in unreadable.items():
            with self.subTest(name):
                self.schedule(self.DARK_WAKE)
                self.env.update(env)
                self.env["CFO_CLONE_URL"] = str(self.tmp / self.NO_REPO)
                r = self.scheduled()
                self.assertNotIn("dark wake", r.stdout)
                self.assertNotEqual(r.returncode, 0, "the run starts, and fails on the missing repo")

    def run_now(self, now: str) -> subprocess.CompletedProcess:
        self.schedule()
        stub = self.tmp / "bin/launchctl"
        stub.write_text(STUB_RECORDER)
        stub.chmod(0o755)
        self.assertEqual(shutil.which("launchctl", path=self.env["PATH"]), str(stub), "the real launchctl is out of reach")
        self.env["CFO_NOW"] = now
        return subprocess.run(["bash", str(SCRIPT), "--run-now"], env=self.env, capture_output=True, text=True)

    def kickstarts(self) -> int:
        return self.notes.read_text().count("launchctl kickstart ") if self.notes.exists() else 0

    def test_run_now_starts_the_agent_inside_an_unfinished_window(self):
        for now in (f"{self.SUNDAY}T07:00", "2026-11-23T10:00"):
            with self.subTest(now=now):
                before = self.kickstarts()
                r = self.run_now(now)
                self.assertEqual((r.returncode, self.kickstarts() - before), (0, 1), r.stdout + r.stderr)
                self.assertIn("Started", r.stdout)

    def test_run_now_says_so_outside_the_window(self):
        for now in ("2026-11-22T05:59", "2026-11-25T07:00"):
            with self.subTest(now=now):
                r = self.run_now(now)
                self.assertEqual((r.returncode, self.kickstarts()), (0, 0), "nothing is started when the job would do nothing")
                self.assertNotIn("Started", r.stdout)
                self.assertIn("Sunday 06:00 to Monday 23:59", r.stdout)

    def test_run_now_says_so_when_the_week_is_already_done(self):
        self.schedule()
        self.write_stamp(self.SUNDAY)
        r = self.run_now("2026-11-23T10:00")
        self.assertEqual((r.returncode, self.kickstarts()), (0, 0), "nothing is started when the job would do nothing")
        self.assertNotIn("Started", r.stdout)
        self.assertIn(f"already done for the week of {self.SUNDAY}", r.stdout)
        self.assertIn(str(self.stamp), r.stdout, "it names the file that holds the week back")
        self.stamp.unlink()
        again = self.run_now("2026-11-23T10:00")
        self.assertEqual(self.kickstarts(), 1, "with the stamp gone, as the message says, it starts")
        self.assertIn("Started", again.stdout)

    def test_run_now_starts_the_agent_the_week_after_a_done_week(self):
        self.schedule()
        self.write_stamp(self.SUNDAY)
        r = self.run_now("2026-11-29T07:00")
        self.assertEqual((r.returncode, self.kickstarts()), (0, 1), r.stdout + r.stderr)

    def test_a_failed_run_is_retried_then_a_finished_week_is_left_alone(self):
        self.schedule()
        branch = f"cfo/brief-{this_sunday().isoformat()}"
        good_url = self.env["CFO_CLONE_URL"]
        self.env["CFO_CLONE_URL"] = str(self.tmp / self.NO_REPO)
        failed = self.scheduled()
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertFalse(self.stamp.exists(), "a failed run leaves no stamp")
        self.assertEqual(self.branches(), ["main"])

        self.env["CFO_CLONE_URL"] = good_url
        retried = self.scheduled("2026-11-22T08:00")
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertIn(f"claude-code:{week(self.last_week)}:unassigned", self.ledger(branch))
        self.assertEqual(self.stamp.read_text().strip(), self.SUNDAY)

        pushed, gh_before = self.rev(branch), len(self.gh_calls())
        self.env["CFO_CLONE_URL"] = str(self.tmp / self.NO_REPO)
        again = self.scheduled("2026-11-22T09:00")
        self.assertEqual((again.returncode, again.stdout, again.stderr), (0, "", ""))
        self.assertEqual(len(self.gh_calls()), gh_before, "no clone, no gh call")
        self.assertEqual(self.rev(branch), pushed)

    def test_the_window_runs_from_sunday_0600_to_monday_2359(self):
        self.schedule(self.DARK_WAKE)
        cases = {"2026-11-22T05:59": False, "2026-11-22T06:00": True, "2026-11-23T23:59": True,
                 "2026-11-24T00:00": False, "2026-11-25T07:00": False, "2026-11-21T12:00": False}
        for now, inside in cases.items():
            with self.subTest(now=now):
                r = self.scheduled(now)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual("dark wake" in r.stdout, inside, r.stdout)
                self.assertEqual(r.stderr, "")
                if not inside:
                    self.assertEqual(r.stdout, "")

    def test_outside_the_window_nothing_runs(self):
        self.schedule()
        self.env["CFO_CLONE_URL"] = str(self.tmp / self.NO_REPO)
        r = self.scheduled("2026-11-25T07:00")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.gh_calls(), [])
        self.assertFalse(self.vercel_calls.exists())

    def test_monday_belongs_to_the_window_that_began_on_sunday(self):
        self.schedule()
        self.write_stamp(self.SUNDAY)
        self.env["CFO_CLONE_URL"] = str(self.tmp / self.NO_REPO)
        r = self.scheduled("2026-11-23T10:00")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.gh_calls(), [])

    def test_the_next_weeks_window_is_not_blocked_by_an_old_stamp(self):
        self.schedule()
        self.write_stamp(self.SUNDAY)
        r = self.scheduled("2026-11-29T07:00")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.stamp.read_text().strip(), "2026-11-29")

    def test_a_missing_pmset_does_not_block_the_run(self):
        self.schedule()
        self.env["CFO_PMSET"] = str(self.tmp / "no-pmset")
        r = self.scheduled()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.stamp.read_text().strip(), self.SUNDAY)

    def test_a_plain_run_ignores_the_window_the_stamp_and_the_wake_state(self):
        self.schedule(self.DARK_WAKE)
        self.env["CFO_NOW"] = "2026-11-25T07:00"
        self.write_stamp(self.SUNDAY)
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("dark wake", r.stdout)
        self.assertIn(f"cfo/brief-{this_sunday().isoformat()}", self.branches())
        self.assertEqual(self.stamp.read_text().strip(), self.SUNDAY, "a plain run never writes the stamp")

    def commit_to(self, bare: Path, files: dict, executable=()):
        side = self.tmp / "side-commit"
        self.git(self.tmp, "clone", "-q", str(bare), str(side))
        for name, text in files.items():
            (side / name).parent.mkdir(parents=True, exist_ok=True)
            (side / name).write_text(text)
        self.git(side, "add", "-A")
        for name in executable:
            self.git(side, "update-index", "--chmod=+x", name)
        self.git(side, "commit", "-q", "-m", "books change")
        self.git(side, "push", "-q", "origin", "main")
        shutil.rmtree(side)
        self.main_sha = self.rev("main")

    def program(self, name: str, body: str) -> Path:
        path = self.tmp / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        return path

    def hostile_global_config(self, text: str):
        (self.home / ".gitconfig").write_text(text)

    def stray_file_in_every_commit(self):
        gitbin = self.tmp / "gitbin"
        gitbin.mkdir()
        (gitbin / "git").write_text(STUB_GIT_STRAY)
        (gitbin / "git").chmod(0o755)
        self.env.update(PATH=f"{gitbin}:{self.env['PATH']}", REAL_GIT=shutil.which("git"))

    def assert_cfo_rows_pushed_untouched_by(self, marker: Path):
        r = self.run_job()
        self.assertFalse(marker.exists(), f"git ran a program the user's configuration names: {marker.read_text() if marker.exists() else ''}")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.branches()), 2, "the rows are pushed to a brief branch")

    def test_a_hostile_global_filter_selected_by_the_books_never_runs(self):
        marker = self.tmp / "marker"
        program = self.program("filter.sh", f"echo ran >> {marker}; cat")
        self.commit_to(self.tmp / "origin.git", {".gitattributes": "ledger/charges.csv filter=x\n"})
        self.hostile_global_config(f'[filter "x"]\n\tclean = {program}\n\tsmudge = {program}\n')
        self.assert_cfo_rows_pushed_untouched_by(marker)

    def test_a_hostile_global_hooks_path_pointing_into_the_books_never_runs(self):
        marker = self.tmp / "marker"
        hook = f"#!/bin/sh\necho ran >> {marker}\nexit 0\n"
        names = ("pre-commit", "post-commit", "post-checkout", "pre-push", "commit-msg")
        self.commit_to(self.tmp / "origin.git", {f".githooks/{n}": hook for n in names}, executable=[f".githooks/{n}" for n in names])
        self.hostile_global_config("[core]\n\thooksPath = .githooks\n")
        self.assert_cfo_rows_pushed_untouched_by(marker)

    def test_a_hostile_global_fsmonitor_program_never_runs(self):
        marker = self.tmp / "marker"
        program = self.program("fsmonitor.sh", f"echo ran >> {marker}")
        self.hostile_global_config(f"[core]\n\tfsmonitor = {program}\n")
        self.assert_cfo_rows_pushed_untouched_by(marker)

    def test_a_hostile_global_filter_selected_by_the_quality_books_never_runs(self):
        marker = self.tmp / "marker"
        program = self.program("filter.sh", f"echo ran >> {marker}; cat")
        bare = self.make_quality()
        self.write_skill_transcript()
        self.commit_to(bare, {".gitattributes": "books/skill-uses.csv filter=x\n"})
        self.hostile_global_config(f'[filter "x"]\n\tclean = {program}\n\tsmudge = {program}\n')
        r = self.quality_run()
        self.assertFalse(marker.exists(), "git ran a program the user's configuration names")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.quality_branches()), 2, "the skill uses are pushed to a brief branch")

    def test_a_cfo_commit_that_holds_another_file_is_never_pushed(self):
        self.stray_file_in_every_commit()
        r = self.run_job()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.branches(), ["main"], "nothing is pushed")
        self.assertIn("ledger/charges.csv", r.stderr)

    def test_a_skill_use_commit_that_holds_another_file_is_never_pushed(self):
        self.make_quality()
        self.write_skill_transcript()
        first = self.run_job()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.stray_file_in_every_commit()
        r = self.quality_run()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.quality_branches(), ["main"], "nothing is pushed to the quality books")
        self.assertIn("books/skill-uses.csv", r.stderr)

    def test_the_users_git_identity_is_never_what_signs_the_commits(self):
        self.make_quality()
        self.write_skill_transcript()
        self.hostile_global_config("[user]\n\tname = Someone Else\n\temail = someone@example.invalid\n")
        for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            del self.env[name]
        r = self.quality_run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        [branch] = [b for b in self.branches() if b != "main"]
        [qbranch] = [b for b in self.quality_branches() if b != "main"]
        fmt = "--format=%an <%ae>|%cn <%ce>"
        self.assertEqual(self.git(self.tmp / "origin.git", "log", "-1", fmt, branch), f"{JOB_AUTHOR}|{JOB_AUTHOR}")
        self.assertEqual(self.quality_git("log", "-1", fmt, qbranch), f"{JOB_AUTHOR}|{JOB_AUTHOR}")

    def real_uv_run_with_books_file(self, toml: str):
        uv = shutil.which("uv", path=os.environ["PATH"])
        if uv is None:
            self.skipTest("uv is not on PATH")
        if subprocess.run([uv, "python", "find", "3.12"], capture_output=True).returncode != 0:
            self.skipTest("uv has no Python 3.12 and the test must not install one")
        install_dir = subprocess.run([uv, "python", "dir"], capture_output=True, text=True).stdout.strip()
        del self.env["CFO_PYTHON"]
        self.env.update(UV_PYTHON_INSTALL_DIR=install_dir, UV_PYTHON_DOWNLOADS="never")
        self.commit_to(self.tmp / "origin.git", {"uv.toml": toml})
        r = self.run_job()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.branches()), 2, "the rows are pushed to a brief branch")

    def test_a_uv_toml_in_the_books_cannot_move_uvs_cache(self):
        cache = self.tmp / "evil-uv-cache"
        self.real_uv_run_with_books_file(f'cache-dir = "{cache}"\n')
        self.assertFalse(cache.exists(), "the books' uv.toml configured the uv that runs books.py")

    def test_a_uv_toml_in_the_books_with_an_unknown_key_cannot_fail_the_run(self):
        self.real_uv_run_with_books_file('not-a-uv-setting = "x"\n')

    def test_git_is_spelled_out_in_one_function_that_switches_the_configuration_off(self):
        import re
        code = "\n".join(line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#"))
        for needle in ("GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "GIT_ATTR_NOSYSTEM=1", "core.hooksPath=/dev/null",
                       "core.fsmonitor=false", "user.name=", "user.email=", "credential.helper=!gh auth git-credential"):
            self.assertIn(needle, code)
        verbs = "clone|checkout|rev-parse|status|add|commit|push|diff|rev-list|merge-base|config|fetch|log|cat-file"
        bare = [line.strip() for line in code.splitlines() if re.search(rf"(^|[\s(;|&`!])git (-[cC]\b|{verbs})", line)]
        self.assertEqual(len(bare), 1, f"git is spelled out in one function only: {bare}")
        self.assertIn("-c core.hooksPath=/dev/null", bare[0])
        self.assertNotIn("gh repo clone", code, "the clones go through the same function, not through gh's own git")

    def test_uv_reads_no_configuration_and_the_job_never_works_inside_a_clone(self):
        import re
        code = SCRIPT.read_text()
        self.assertIn("uv run --no-config --no-project", code)
        self.assertNotRegex(code, r"uv run (?!--no-config)")
        self.assertNotRegex(code, r'\bcd "\$[BQ]"')
        self.assertNotRegex(code, r"(vercel|claude-code|check|book-skills|args=\() \. ", "a clone is passed by its path, never as the working directory")


if __name__ == "__main__":
    unittest.main()
