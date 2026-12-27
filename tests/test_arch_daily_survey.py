"""End-to-end tests for daily-survey.sh against a local bare repo and a stub `gh`. Nothing here reaches
GitHub, the real launchctl or the real LaunchAgents folder: every command the job runs is a stub on the
test PATH, and HOME is a temp folder."""
import csv
import importlib.util
import io
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import signal
import tempfile
import time
import unittest
from pathlib import Path

from tests.test_arch_proposals import option, proposal
from tests.test_arch_register import RUBRIC as FULL_RUBRIC, life, row

BASH = "/bin/bash"
ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/architecture/skills/arch-books/scripts/daily-survey.sh"
ARCH = ROOT / "plugins/architecture/skills/arch-books/scripts/arch.py"

spec = importlib.util.spec_from_file_location("arch_daily_under_test", ARCH)
arch = importlib.util.module_from_spec(spec)
sys.modules["arch_daily_under_test"] = arch
spec.loader.exec_module(arch)

REPO = "example/books"
OWNER = "acme"
THURSDAY = "2026-11-26T09:00"
SUNDAY = "2026-11-29"
BRANCH = f"arch/brief-{SUNDAY}"
STATES = ("skipped", "nothing-to-add", "pushed", "rejected", "failed", "dry-run")
RUBRIC = "failure_mode,consequence,likelihood,detection,why\nunlisted-job,3,3,3,a job runs that no component claims\n"
RISKS_HEADER = ",".join(arch.RISK_COLUMNS) + "\n"
QUESTIONS = "# Questions\n\n## Open\n\n## Answered\n"
SYSTEMS = "version: 1\ncomponents: {}\n"
PROJECTS = f"version: 1\nprojects:\n  SECRETPROJ:\n    state: active\n    paths: [~/code/secretproj]\n"
NO_PROJECTS = "version: 1\nprojects: {}\n"
OWN_LIST = "PID\tStatus\tLabel\n-\t0\tdev.agent-kit.arch-survey\n"
CFO_REPO = "example/secretcfo"
QUALITY_REPO = "example/secretquality"
SECRET_WORDS = ("secretlabel", "secretproj", "secretcfo", "secretquality", "100.00",
                "acme cloud", "ci_wall_ms")
FIXTURES = ROOT / "tests/fixtures"

STUB_GH = r"""#!/usr/bin/env python3
import json, os, sys, urllib.parse
args = sys.argv[1:]
with open(os.environ["STUB_GH_CALLS"], "a") as f:
    f.write(json.dumps(args) + "\n")
base = "repos/example/books/pulls"
if args[:2] == ["auth", "status"]:
    pass
elif args[:2] == ["api", base + "?state=open&per_page=100"]:
    pulls = json.load(open(os.environ["STUB_PULLS"]))
    print(json.dumps([p for p in pulls if p.get("state", "open") == "open"]))
elif len(args) == 2 and args[0] == "api" and args[1].startswith(base + "?state=all&head="):
    query = urllib.parse.parse_qs(args[1].split("?", 1)[1])
    owner, ref = query["head"][0].split(":", 1)
    assert owner == "example" and query["state"] == ["all"], args
    pulls = json.load(open(os.environ["STUB_PULLS"]))
    print(json.dumps([{"state": "open", **p} for p in pulls if p["head"]["ref"] == ref]))
elif args[:2] == ["api", base] and "-f" in args:
    if os.path.exists(os.environ["STUB_PR_FAIL"]):
        sys.exit("stub gh: the pull request was refused")
    fields = dict(a.split("=", 1) for i, a in enumerate(args) if i and args[i - 1] == "-f")
    pulls = json.load(open(os.environ["STUB_PULLS"]))
    pulls.append({"head": {"ref": fields["head"], "repo": {"full_name": "example/books"}}, "state": "open",
                  "created_at": "2026-12-01T00:00:00Z", "title": fields["title"], "body": fields["body"]})
    json.dump(pulls, open(os.environ["STUB_PULLS"], "w"))
    print("https://example.invalid/example/books/pull/1")
else:
    sys.exit("stub gh: unexpected call " + json.dumps(args))
"""

STUB_RECORDER = """#!/bin/sh
printf '%s %s\\n' "$(basename "$0")" "$*" >> "$STUB_NOTES"
[ "$(basename "$0")" = launchctl ] && [ "$1" = print ] && [ -e "$STUB_NOT_INSTALLED" ] && exit 1
exit 0
"""

STUB_LAUNCHCTL = """#!/bin/sh
printf '%s %s\\n' "$(basename "$0")" "$*" >> "$STUB_NOTES"
[ "$1" = print ] && [ -e "$STUB_NOT_INSTALLED" ] && exit 1
if [ "$1" = list ]; then
  if [ -e "$STUB_LIST_FAIL" ]; then echo "launchctl list failed: SECRETLABEL" >&2; echo "SECRETLABEL on stdout"; exit 1; fi
  cat "$STUB_LAUNCHD_LIST"
fi
exit 0
"""

STUB_PMSET = "#!/bin/sh\necho 'System-wide power settings:'\necho \"Current System Capabilities are: $STUB_WAKE\"\n"
STUB_SYSCTL = "#!/bin/sh\n[ \"$*\" = '-n kern.waketime' ] || exit 1\necho \"{ sec = $STUB_WOKE_AT, usec = 0 } Thu Jan  1 00:00:00 2026\"\n"
FRESH_WAKE_S = 20
HELD_WAKE_S = 3600

# Stands in for the Python hook: logs every call, then runs the real Python. A flag file makes `check`
# fail, or makes the survey leave a stray file in the clone.
STUB_PYTHON = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_ARCH_CALLS"
if [ "$3" = check ] && [ -e "$STUB_FAIL_CHECK" ]; then exit 1; fi
if [ "$3" = summary ] && [ -e "$STUB_SUMMARY/$(basename "$2" .py)" ]; then cat "$STUB_SUMMARY/$(basename "$2" .py)"; exit 0; fi
if [ "$3" = survey ] && [ -e "$STUB_SLOW" ]; then : > "$STUB_STARTED"; exec sleep 60; fi
"$REAL_PYTHON" "$@"
rc=$?
if [ "$3" = survey ] && [ -e "$STUB_STRAY" ]; then echo x > "$4/stray.txt"; fi
if [ "$3" = survey ] && [ -n "$STUB_PLANT" ]; then mkdir -p "$4/inputs"; echo '{"planted": true}' > "$4/$STUB_PLANT"; fi
exit $rc
"""

# Before any push, moves the remote branch to a new commit, different every time, that the push cannot fast-forward over.
STUB_GIT_RACE = """#!/bin/sh
for a in "$@"; do
  if [ "$a" = push ]; then
    t=$("$REAL_GIT" --git-dir "$ORIGIN" rev-parse 'main^{tree}')
    n=$(($(cat "$ORIGIN/race-count" 2>/dev/null || echo 0) + 1))
    echo "$n" > "$ORIGIN/race-count"
    c=$("$REAL_GIT" --git-dir "$ORIGIN" commit-tree "$t" -p main -m race -m "writer $n")
    "$REAL_GIT" --git-dir "$ORIGIN" update-ref "refs/heads/$RACE_BRANCH" "$c"
    break
  fi
done
exec "$REAL_GIT" "$@"
"""

STUB_GIT_SLOW_CLONE = """#!/bin/sh
for a in "$@"; do
  if [ "$a" = "$SLOW_CLONE" ]; then : > "$STUB_STARTED"; exec sleep 60; fi
done
exec "$REAL_GIT" "$@"
"""

# Fails `git status`, or adds a file the job never staged to every commit.
STUB_GIT_FAULT = """#!/bin/sh
dir=.; prev=; commit=
for a in "$@"; do
  [ "$prev" = -C ] && dir=$a
  case "$a" in
    status) [ -e "$STUB_STATUS_FAIL" ] && exit 1 ;;
    commit) commit=1 ;;
  esac
  prev=$a
done
if [ -n "$commit" ] && [ -e "$STUB_EXTRA_FILE" ]; then echo x > "$dir/extra.txt"; "$REAL_GIT" -C "$dir" add extra.txt; fi
exec "$REAL_GIT" "$@"
"""


class Job(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "home"
        self.agents = self.home / "Library/LaunchAgents"
        self.tasks = self.home / ".claude/scheduled-tasks"
        for folder in (self.agents, self.tasks):
            folder.mkdir(parents=True)
        self.projects = self.tmp / "projects.yaml"
        self.projects.write_text(PROJECTS)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, text in (("gh", STUB_GH.replace("/usr/bin/env python3", sys.executable)), ("launchctl", STUB_LAUNCHCTL),
                           ("plutil", STUB_RECORDER), ("uv", STUB_RECORDER), ("osascript", STUB_RECORDER),
                           ("pmset", STUB_PMSET), ("sysctl", STUB_SYSCTL), ("arch-python", STUB_PYTHON)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.gh_calls_file = self.tmp / "gh-calls.jsonl"
        self.arch_calls_file = self.tmp / "arch-calls.txt"
        self.notes = self.tmp / "notes.txt"
        self.pulls = self.tmp / "pulls.json"
        self.pulls.write_text("[]")
        self.pr_fail = self.tmp / "pr-fail"
        self.fail_check = self.tmp / "fail-check"
        self.stray = self.tmp / "stray"
        self.not_installed = self.tmp / "not-installed"
        self.slow = self.tmp / "slow"
        self.started = self.tmp / "started"
        self.status_fail = self.tmp / "status-fail"
        self.extra_file = self.tmp / "extra-file"
        self.list_fail = self.tmp / "list-fail"
        self.launchd_list = self.tmp / "launchd-list.txt"
        self.launchd_list.write_text(OWN_LIST)
        self.tmpdir = self.tmp / "tmpdir"
        self.tmpdir.mkdir()
        self.state_dir = self.tmp / "state"
        self.stamp = self.state_dir / "arch-survey.done"
        self.origin = self.tmp / "origin.git"
        inherited = {k: v for k, v in os.environ.items() if not k.startswith(("ARCH_", "GIT_"))}
        self.env = {**inherited, "HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}",
                    "ARCH_PYTHON": str(self.bin / "arch-python"), "REAL_PYTHON": sys.executable,
                    "ARCH_CLONE_URL": str(self.origin), "ARCH_NOW": THURSDAY, "ARCH_STATE_DIR": str(self.state_dir),
                    "ARCH_PMSET": str(self.bin / "pmset"), "STUB_WAKE": "CPU Graphics Audio Network",
                    "ARCH_SYSCTL": str(self.bin / "sysctl"), "STUB_WOKE_AT": str(int(time.time()) - FRESH_WAKE_S),
                    "ARCH_JOB_PATH": f"{self.bin}:/usr/bin:/bin",
                    "STUB_GH_CALLS": str(self.gh_calls_file), "STUB_ARCH_CALLS": str(self.arch_calls_file),
                    "STUB_NOTES": str(self.notes), "STUB_PULLS": str(self.pulls), "STUB_PR_FAIL": str(self.pr_fail),
                    "STUB_FAIL_CHECK": str(self.fail_check), "STUB_STRAY": str(self.stray),
                    "STUB_NOT_INSTALLED": str(self.not_installed), "TMPDIR": str(self.tmpdir),
                    "STUB_SLOW": str(self.slow), "STUB_STARTED": str(self.started),
                    "STUB_LIST_FAIL": str(self.list_fail), "STUB_LAUNCHD_LIST": str(self.launchd_list),
                    "STUB_STATUS_FAIL": str(self.status_fail), "STUB_EXTRA_FILE": str(self.extra_file),
                    "STUB_SUMMARY": str(self.tmp / "summaries"), "STUB_PLANT": "",
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        self.real_git = shutil.which("git")
        self.make_books()
        self.main_sha = self.rev("main")

    def make_books(self):
        seed = self.tmp / "seed"
        seed.mkdir()
        (seed / "rubric.csv").write_text(RUBRIC)
        (seed / "risks.csv").write_text(RISKS_HEADER)
        (seed / "systems.yaml").write_text(SYSTEMS)
        (seed / "questions.md").write_text(QUESTIONS)
        self.git(seed, "init", "-q", "-b", "main")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-q", "-m", "seed")
        self.git(self.tmp, "clone", "-q", "--bare", str(seed), str(self.origin))

    def add_job(self, label="com.example.SECRETLABEL"):
        (self.agents / f"{label}.plist").write_bytes(plistlib.dumps(
            {"Label": label, "ProgramArguments": ["/bin/true"], "StartInterval": 60}))

    def no_projects(self):
        self.projects.write_text(NO_PROJECTS)

    def git(self, cwd, *args) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def rev(self, ref: str):
        out = subprocess.run(["git", "rev-parse", "-q", "--verify", ref], cwd=self.origin, env=self.env,
                             capture_output=True, text=True).stdout.strip()
        return out or None

    def branches(self) -> list[str]:
        return sorted(self.git(self.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def ahead(self, branch: str) -> int:
        return int(self.git(self.origin, "rev-list", "--count", f"main..{branch}"))

    def show(self, ref: str, name: str) -> str:
        return self.git(self.origin, "show", f"{ref}:{name}")

    def command(self, *extra, projects=None):
        return [BASH, str(SCRIPT), "--repo", REPO, "--projects", str(projects or self.projects), "--owner", OWNER,
                "--launch-agents", str(self.agents), "--tasks-dir", str(self.tasks), "--home", str(self.home), *extra]

    def run_job(self, *extra, projects=None, scheduled=False) -> subprocess.CompletedProcess:
        r = subprocess.run(self.command(*extra, *(["--scheduled"] if scheduled else []), projects=projects),
                           env=self.env, capture_output=True, text=True)
        out = (r.stdout + r.stderr).lower()
        for word in (*SECRET_WORDS, str(self.tmp).lower(), REPO):
            self.assertNotIn(word, out, f"the job's output must never carry {word!r}: only counts, dates, the branch and a state")
        self.assertEqual(list(self.tmpdir.iterdir()), [], "the temp clone folder is removed whatever state the run ends in")
        return r

    @staticmethod
    def state(r) -> str:
        found = re.findall(rf"^arch-survey: ({'|'.join(STATES)})\b", r.stdout, re.M)
        assert len(found) == 1, f"exactly one state per run, got {found}\n{r.stdout}{r.stderr}"
        return found[0]

    def gh_calls(self) -> list[list[str]]:
        if not self.gh_calls_file.exists():
            return []
        return [json.loads(line) for line in self.gh_calls_file.read_text().splitlines()]

    def pr_creates(self) -> list[list[str]]:
        return [c for c in self.gh_calls() if "-f" in c]

    def arch_calls(self) -> list[str]:
        if not self.arch_calls_file.exists():
            return []
        return [line for line in self.arch_calls_file.read_text().splitlines() if "arch.py" in line]


    def commit_to_books(self, files, executable=()):
        side = self.tmp / "books-side"
        self.git(self.tmp, "clone", "-q", str(self.origin), str(side))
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

    def program(self, name, body):
        path = self.tmp / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
        return path

    def git_wrapper(self, text):
        gitbin = self.tmp / "gitbin"
        gitbin.mkdir(exist_ok=True)
        (gitbin / "git").write_text(text)
        (gitbin / "git").chmod(0o755)
        self.env.update(PATH=f"{gitbin}:{self.env['PATH']}", REAL_GIT=self.real_git, ORIGIN=str(self.origin))

    def hostile_global_config(self, text):
        (self.home / ".gitconfig").write_text(text)

    def assert_pushed_untouched_by(self, marker):
        r = self.run_job()
        self.assertFalse(marker.exists(), f"the books' own configuration ran a program: {marker.read_text() if marker.exists() else ''}")
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.ahead(BRANCH), 1)

    def seed_pr_branch(self, branch=BRANCH):
        side = self.tmp / "side"
        self.git(self.tmp, "clone", "-q", str(self.origin), str(side))
        self.git(side, "checkout", "-q", "-b", branch)
        (side / "NOTES.md").write_text("an earlier change\n")
        self.git(side, "add", ".")
        self.git(side, "commit", "-q", "-m", "earlier change")
        self.git(side, "push", "-q", "origin", branch)
        self.pulls.write_text(json.dumps([{"head": {"ref": branch, "repo": {"full_name": REPO}},
                                           "created_at": "2026-01-02T00:00:00Z"}]))
        shutil.rmtree(side)

    def run_until_started(self, *extra):
        proc = subprocess.Popen(self.command(*extra), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(600):
            if self.started.exists() or proc.poll() is not None:
                break
            time.sleep(0.1)
        self.assertTrue(self.started.exists(), "the slow stub never started")
        return proc

    def plist_run(self, *args, cwd=None, **env):
        return subprocess.run([BASH, str(SCRIPT), "--repo", REPO, "--owner", OWNER, *args, "--print-plist"],
                              cwd=cwd, env={**self.env, **env}, capture_output=True, text=True)


class DailySurvey(Job):
    def test_unchanged_system_two_runs_push_once_and_open_one_pull_request(self):
        self.add_job()
        first = self.run_job()
        self.assertEqual((first.returncode, self.state(first)), (0, "pushed"), first.stdout + first.stderr)
        self.assertEqual(self.branches(), sorted(["main", BRANCH]), "one brief branch and nothing else")
        self.assertEqual(self.ahead(BRANCH), 1, "one commit on the brief branch")
        self.assertEqual(self.rev("main"), self.main_sha, "main never moves")
        self.assertEqual(len(self.pr_creates()), 1, "one pull request is opened for the new branch")
        [create] = self.pr_creates()
        self.assertIn(f"head={BRANCH}", create)
        self.assertIn("base=main", create)
        self.assertIn(f"title=Architecture brief {SUNDAY}: survey rows (brief pending)", create)
        tip = self.rev(BRANCH)

        second = self.run_job()
        self.assertEqual((second.returncode, self.state(second)), (0, "nothing-to-add"), second.stdout + second.stderr)
        self.assertEqual(self.rev(BRANCH), tip, "the second run adds no commit")
        self.assertEqual(len(self.pr_creates()), 1, "the second run finds the open pull request and opens no other")
        self.assertEqual(self.rev("main"), self.main_sha, "main never moves")

    def test_the_commit_says_what_the_survey_counted(self):
        self.add_job()
        r = self.run_job()
        self.assertEqual(self.state(r), "pushed", r.stdout + r.stderr)
        subject = self.git(self.origin, "log", "-1", "--format=%s", BRANCH)
        match = re.fullmatch(r"Survey \d{4}-\d{2}-\d{2}: (\d+) observations, (\d+) risks, (\d+) questions", subject)
        self.assertTrue(match, subject)
        obs, risks, questions = (int(g) for g in match.groups())
        self.assertEqual(len(self.show(BRANCH, "observations.csv").splitlines()) - 1, obs,
                         "the number in the subject is the survey's own count of new observation rows")
        self.assertEqual((len(self.show(BRANCH, "risks.csv").splitlines()) - 1) // 2, risks, "each risk is an observe and an open row")
        self.assertEqual((obs, risks, questions), (2, 1, 0), "one unlisted job and one unreadable project")
        self.assertIn(f"({obs} observations, {risks} risks, {questions} questions on {BRANCH})", r.stdout)
        self.assertTrue(set(self.git(self.origin, "diff", "--name-only", "main", BRANCH).split())
                        <= {"observations.csv", "risks.csv", "questions.md"})

    def test_every_recorded_date_is_the_surveys_own_utc_date_whatever_the_local_clock_says(self):
        self.add_job()
        evening = "2026-11-22T20:00"
        self.env["ARCH_NOW"] = evening
        dry = self.run_job("--dry-run")
        self.assertEqual((dry.returncode, self.state(dry)), (0, "dry-run"), dry.stdout + dry.stderr)
        dry_line = re.search(r"^arch-survey: (\d{4}-\d{2}-\d{2}) branch \S+ dry_run 1$", dry.stdout, re.M)
        self.assertTrue(dry_line, f"the dry run prints a line carrying the survey's date\n{dry.stdout}")
        r = self.run_job()
        self.assertEqual(self.state(r), "pushed", r.stdout + r.stderr)
        run_line = re.search(r"^arch-survey: (\d{4}-\d{2}-\d{2}) branch (\S+) dry_run 0$", r.stdout, re.M)
        self.assertTrue(run_line, f"the run prints one line with the survey's date, the branch and dry_run\n{r.stdout}")
        subject_date = re.match(r"Survey (\d{4}-\d{2}-\d{2}):", self.git(self.origin, "log", "-1", "--format=%s", run_line.group(2))).group(1)
        rows = list(csv.DictReader(io.StringIO(self.show(run_line.group(2), "observations.csv"))))
        self.assertTrue(rows, "the run added observation rows")
        row_dates = {row["date"] for row in rows}
        self.assertEqual(({subject_date}, {subject_date}), ({run_line.group(1)}, row_dates),
                         "the run line, the commit subject and every added row's date agree")
        self.assertNotEqual(evening[:10], dry_line.group(1), "the dry-run line does not carry the local date")
        self.assertNotEqual(evening[:10], subject_date, "the premise: the local date is not the survey's UTC date")

    def test_a_survey_that_adds_nothing_pushes_nothing(self):
        self.no_projects()
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "nothing-to-add"), r.stdout + r.stderr)
        self.assertEqual(self.branches(), ["main"], "no branch is created")
        self.assertEqual(self.pr_creates(), [], "no pull request is opened")
        self.assertEqual(self.rev("main"), self.main_sha)

    def test_an_open_pull_request_branch_gets_the_commit(self):
        self.add_job()
        self.seed_pr_branch()
        before = self.rev(BRANCH)
        newer = json.loads(self.pulls.read_text()) + [
            {"head": {"ref": "arch/brief-2026-12-06", "repo": {"full_name": REPO}}, "created_at": "2026-02-01T00:00:00Z"}]
        self.pulls.write_text(json.dumps(newer))
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.git(self.origin, "rev-parse", f"{BRANCH}~1"), before, "the new commit sits on the pull request's tip")
        self.assertEqual(self.ahead(BRANCH), 2)
        self.assertEqual(self.branches(), sorted(["main", BRANCH]))
        self.assertEqual(self.pr_creates(), [], "the pull request is already open")
        self.assertEqual(self.rev("main"), self.main_sha)

    def test_a_pull_request_branch_name_that_is_not_a_brief_date_is_never_used(self):
        self.add_job()
        other = {"repo": {"full_name": "other/books"}}
        heads = [("main", {"repo": {"full_name": REPO}}), ("arch/brief-2026-11-29\n--force", {"repo": {"full_name": REPO}}),
                 ("arch/brief-2026-11-29; touch x", {"repo": {"full_name": REPO}}), ("arch/brief-2026-11-3", {"repo": {"full_name": REPO}}),
                 ("feature/arch/brief-2026-11-29", {"repo": {"full_name": REPO}}), ("arch/brief-2026-11-22", other)]
        self.pulls.write_text(json.dumps([{"head": {"ref": ref, **repo}, "created_at": f"2026-01-0{i + 1}T00:00:00Z"}
                                          for i, (ref, repo) in enumerate(heads)]))
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.branches(), sorted(["main", BRANCH]), "the branch name comes from the date, never from a pull request that does not match")
        self.assertEqual(self.rev("main"), self.main_sha)

    def test_the_branch_is_the_coming_sunday_and_today_when_today_is_sunday(self):
        self.add_job()
        for now, want in (("2026-11-23T09:00", SUNDAY), ("2026-11-29T23:00", SUNDAY), ("2026-11-30T09:00", "2026-12-06")):
            with self.subTest(now=now):
                self.env["ARCH_NOW"] = now
                r = subprocess.run(self.command("--dry-run"), env=self.env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(f"branch arch/brief-{want} ", r.stdout)

    def test_a_branch_already_merged_is_recut_and_still_fast_forwards(self):
        self.add_job()
        self.git(self.origin, "branch", BRANCH, "main")
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.ahead(BRANCH), 1)

    def test_a_push_refused_because_the_branch_moved_is_rejected_and_leaves_no_stamp(self):
        self.add_job()
        gitbin = self.tmp / "gitbin"
        gitbin.mkdir()
        (gitbin / "git").write_text(STUB_GIT_RACE)
        (gitbin / "git").chmod(0o755)
        self.env.update(PATH=f"{gitbin}:{self.env['PATH']}", REAL_GIT=self.real_git, ORIGIN=str(self.origin), RACE_BRANCH=BRANCH,
                        GIT_AUTHOR_DATE="2026-11-27T09:00:00Z", GIT_COMMITTER_DATE="2026-11-27T09:00:00Z")
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (1, "rejected"), r.stdout + r.stderr)
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%s", BRANCH), "race", "the remote branch is the other writer's, never forced over")
        self.assertEqual(self.pr_creates(), [], "no pull request for a push that did not happen")
        again = self.run_job()
        self.assertEqual(self.state(again), "rejected", "no retry inside a run, and the same race rejects again")
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%s", BRANCH), "race")
        self.assertEqual(self.rev("main"), self.main_sha)

    def test_a_push_refused_by_the_remote_is_rejected_with_exit_one_and_no_stamp(self):
        self.add_job()
        hook = self.origin / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho HOOKTEXT >&2\nexit 1\n")
        hook.chmod(0o755)
        self.env["ARCH_NOW"] = f"{SUNDAY}T07:00"
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (1, "rejected"), r.stdout + r.stderr)
        self.assertEqual(self.branches(), ["main"], "the remote is unchanged")
        self.assertFalse(self.stamp.exists(), "a rejected run leaves no stamp, so the next hour retries")
        self.assertEqual(self.pr_creates(), [])
        self.assertNotIn("HOOKTEXT", r.stdout + r.stderr, "the remote's text is dropped")

    def test_a_failing_check_after_the_survey_commits_and_pushes_nothing(self):
        self.add_job()
        self.fail_check.write_text("")
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual(self.pr_creates(), [])
        self.assertTrue(any(" check " in c and c.rstrip().endswith("--base origin/main") for c in self.arch_calls()),
                        "check ran against origin/main after the survey")
        self.assertFalse(self.stamp.exists())

    def test_a_file_other_than_the_three_books_files_fails_the_run(self):
        self.add_job()
        self.stray.write_text("")
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertEqual(self.branches(), ["main"], "an unexpected file means nothing is pushed")
        self.assertNotIn("stray", r.stdout + r.stderr, "file names read from the clone are never printed")
        self.assertFalse(self.stamp.exists())

    def test_a_pull_request_that_fails_to_open_is_opened_by_the_next_run_without_a_new_push(self):
        self.add_job()
        self.env["ARCH_NOW"] = f"{SUNDAY}T07:00"
        self.pr_fail.write_text("")
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertFalse(self.stamp.exists(), "no stamp, so the next hour tries again")
        tip = self.rev(BRANCH)
        self.assertEqual(self.ahead(BRANCH), 1, "the rows were pushed")

        self.pr_fail.unlink()
        self.env["ARCH_NOW"] = f"{SUNDAY}T08:00"
        again = self.run_job(scheduled=True)
        self.assertEqual((again.returncode, self.state(again)), (0, "nothing-to-add"), again.stdout + again.stderr)
        self.assertEqual(self.rev(BRANCH), tip, "nothing new is pushed")
        self.assertEqual(len(json.loads(self.pulls.read_text())), 1, "the pull request is open now")
        self.assertEqual(self.stamp.read_text().strip(), SUNDAY)

    def test_dry_run_clones_but_pushes_and_opens_nothing(self):
        self.add_job()
        r = self.run_job("--dry-run")
        self.assertEqual((r.returncode, self.state(r)), (0, "dry-run"), r.stdout + r.stderr)
        self.assertIn("would add 2 observations, 1 risks, 0 questions", r.stdout)
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual(self.pr_creates(), [])
        calls = self.arch_calls()
        self.assertTrue(any(" survey " in c and "--dry-run" in c for c in calls))
        self.assertTrue(" check " in calls[-1] and calls[-1].rstrip().endswith("--base origin/main"), "the books as cloned are checked after the dry survey")
        self.assertFalse(self.stamp.exists())

    def test_dry_run_fails_when_the_books_as_cloned_fail_check(self):
        self.add_job()
        self.fail_check.write_text("")
        r = self.run_job("--dry-run")
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)

    def test_a_missing_projects_file_fails_and_names_the_flag(self):
        r = self.run_job(projects=self.tmp / "no-such-projects.yaml")
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertIn("--projects", r.stdout)
        self.assertEqual(self.gh_calls(), [], "it fails before the clone")

    def test_required_flags_are_checked_before_anything_runs(self):
        for args in (["--repo", REPO, "--owner", OWNER], ["--repo", REPO, "--projects", str(self.projects)],
                     ["--projects", str(self.projects), "--owner", OWNER], ["--repo", "not a repo", "--projects", "p", "--owner", OWNER]):
            with self.subTest(args=args):
                r = subprocess.run([BASH, str(SCRIPT), *args], env=self.env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("Usage:", r.stderr)
        self.assertEqual(self.gh_calls(), [])

    def test_arch_py_gets_the_flags_and_runs_isolated(self):
        self.add_job()
        self.run_job()
        calls = self.arch_calls()
        survey = [c for c in calls if " survey " in c]
        self.assertEqual(len(survey), 1, calls)
        self.assertTrue(survey[0].startswith("-I "), "arch.py runs with python -I")
        for flag in (f"--projects {self.projects}", f"--owner {OWNER}", f"--launch-agents {self.agents}",
                     f"--tasks-dir {self.tasks}", f"--home {self.home}"):
            self.assertIn(flag, survey[0])
        self.assertEqual(len([c for c in calls if " check " in c]), 1, calls)

    def schedule(self, now: str, wake: str = "CPU Graphics Audio Network", awake_s: int = FRESH_WAKE_S):
        self.env.update(ARCH_NOW=now, STUB_WAKE=wake, STUB_WOKE_AT=str(int(time.time()) - awake_s))

    def test_before_0500_the_scheduled_run_skips_without_a_word(self):
        self.add_job()
        for now in (f"{SUNDAY}T00:00", f"{SUNDAY}T04:59"):
            with self.subTest(now=now):
                self.schedule(now)
                r = self.run_job(scheduled=True)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.gh_calls(), [], "no clone, no gh call")
        self.assertFalse(self.stamp.exists())
        self.schedule(f"{SUNDAY}T05:00")
        r = self.run_job(scheduled=True)
        self.assertEqual(self.state(r), "pushed", "05:00 is inside the window")

    def test_a_pushed_day_is_done_and_the_next_day_is_not(self):
        self.add_job()
        self.schedule(f"{SUNDAY}T05:00")
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"))
        self.assertEqual(self.stamp.read_text().strip(), SUNDAY)
        tip, calls = self.rev(BRANCH), len(self.gh_calls())
        self.env["ARCH_CLONE_URL"] = str(self.tmp / "no-such-repo.git")
        self.schedule(f"{SUNDAY}T09:00")
        again = self.run_job(scheduled=True)
        self.assertEqual((again.returncode, again.stdout, again.stderr), (0, "", ""), "skipped without a word")
        self.assertEqual(len(self.gh_calls()), calls, "no clone and no gh call")
        self.assertEqual(self.rev(BRANCH), tip)
        self.env["ARCH_CLONE_URL"] = str(self.origin)
        self.schedule("2026-11-30T05:00")
        nextday = self.run_job(scheduled=True)
        self.assertEqual(self.state(nextday), "nothing-to-add", "a new local day works again")
        self.assertEqual(self.stamp.read_text().strip(), "2026-11-30")

    def test_a_failed_run_is_retried_at_the_next_hour(self):
        self.add_job()
        good = self.env["ARCH_CLONE_URL"]
        self.env["ARCH_CLONE_URL"] = str(self.tmp / "no-such-repo.git")
        self.schedule(f"{SUNDAY}T05:00")
        failed = self.run_job(scheduled=True)
        self.assertEqual((failed.returncode, self.state(failed)), (1, "failed"), failed.stdout)
        self.assertFalse(self.stamp.exists(), "a failed run leaves no stamp")
        self.env["ARCH_CLONE_URL"] = good
        self.schedule(f"{SUNDAY}T06:00")
        retried = self.run_job(scheduled=True)
        self.assertEqual((retried.returncode, self.state(retried)), (0, "pushed"))
        self.assertEqual(self.stamp.read_text().strip(), SUNDAY)

    def test_nothing_to_add_also_ends_the_day(self):
        self.no_projects()
        self.schedule(f"{SUNDAY}T05:00")
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (0, "nothing-to-add"))
        self.assertEqual(self.stamp.read_text().strip(), SUNDAY)

    def test_a_dark_wake_is_skipped_and_leaves_no_stamp(self):
        self.add_job()
        self.schedule(f"{SUNDAY}T07:00", wake="CPU Network")
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (0, "skipped"), r.stdout + r.stderr)
        self.assertIn("dark wake", r.stdout)
        self.assertEqual(self.gh_calls(), [])
        self.assertFalse(self.stamp.exists())
        self.schedule(f"{SUNDAY}T08:00")
        self.assertEqual(self.state(self.run_job(scheduled=True)), "pushed", "the next hour with a display works")

    def test_a_dark_wake_that_has_lasted_is_not_skipped(self):
        self.add_job()
        self.schedule(f"{SUNDAY}T07:00", wake="CPU Network", awake_s=HELD_WAKE_S)
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), "awake for an hour with no display is not a brief wake")
        self.assertEqual(self.stamp.read_text().strip(), SUNDAY)

    def test_a_dark_wake_is_brief_until_it_has_lasted_fifteen_minutes(self):
        self.no_projects()
        for awake_s, state in ((0, "skipped"), (14 * 60, "skipped"), (16 * 60, "nothing-to-add")):
            with self.subTest(awake_s=awake_s):
                self.schedule(f"{SUNDAY}T07:00", wake="CPU Network", awake_s=awake_s)
                self.assertEqual(self.state(self.run_job(scheduled=True)), state)

    def test_a_wake_time_that_cannot_be_read_does_not_block_the_run(self):
        self.no_projects()
        unreadable = {"no sysctl": {"ARCH_SYSCTL": str(self.tmp / "no-sysctl")}, "never slept": {"STUB_WOKE_AT": "0"},
                      "not a number": {"STUB_WOKE_AT": "soon"}}
        for name, env in unreadable.items():
            with self.subTest(name):
                self.stamp.unlink(missing_ok=True)
                self.schedule(f"{SUNDAY}T07:00", wake="CPU Network")
                self.env.update({"ARCH_SYSCTL": str(self.bin / "sysctl"), **env})
                self.assertEqual(self.state(self.run_job(scheduled=True)), "nothing-to-add")

    def run_now(self, now: str) -> subprocess.CompletedProcess:
        self.env["ARCH_NOW"] = now
        return subprocess.run([BASH, str(SCRIPT), "--run-now"], env=self.env, capture_output=True, text=True)

    def kickstarts(self) -> int:
        return self.notes.read_text().count("launchctl kickstart ") if self.notes.exists() else 0

    def test_run_now_starts_the_agent_when_the_scheduled_run_would_work(self):
        r = self.run_now(f"{SUNDAY}T07:00")
        self.assertEqual((r.returncode, self.kickstarts()), (0, 1), r.stdout + r.stderr)
        self.assertIn("Started", r.stdout)

    def test_run_now_says_so_when_today_is_already_done(self):
        self.state_dir.mkdir()
        self.stamp.write_text(SUNDAY + "\n")
        r = self.run_now(f"{SUNDAY}T07:00")
        self.assertEqual((r.returncode, self.kickstarts()), (0, 0), "nothing is started when the job would do nothing")
        self.assertNotIn("Started", r.stdout)
        self.assertIn(f"already done for {SUNDAY}", r.stdout)
        self.assertIn(str(self.stamp), r.stdout, "it names the file that holds the day back")
        self.stamp.unlink()
        again = self.run_now(f"{SUNDAY}T07:00")
        self.assertEqual(self.kickstarts(), 1, "with the stamp gone, as the message says, it starts")
        self.assertIn("Started", again.stdout)

    def test_run_now_says_so_before_0500(self):
        r = self.run_now(f"{SUNDAY}T04:59")
        self.assertEqual((r.returncode, self.kickstarts()), (0, 0))
        self.assertNotIn("Started", r.stdout)
        self.assertIn("before 05:00", r.stdout)

    def test_run_now_starts_the_agent_the_day_after_a_done_day(self):
        self.state_dir.mkdir()
        self.stamp.write_text("2026-11-28\n")
        r = self.run_now(f"{SUNDAY}T07:00")
        self.assertEqual((r.returncode, self.kickstarts()), (0, 1), r.stdout + r.stderr)

    def test_a_plain_run_never_writes_the_stamp(self):
        self.add_job()
        self.assertEqual(self.state(self.run_job()), "pushed")
        self.assertFalse(self.stamp.exists())

    def test_print_plist_is_a_valid_hourly_agent_that_stores_its_arguments(self):
        r = subprocess.run([BASH, str(SCRIPT), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
                            "--print-plist"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        plist = plistlib.loads(r.stdout.encode())
        self.assertEqual(plist["Label"], "dev.agent-kit.arch-survey")
        self.assertEqual(plist["ProgramArguments"], ["/bin/bash", str(SCRIPT), "--repo", REPO, "--projects", str(self.projects),
                                                     "--owner", OWNER, "--scheduled"])
        self.assertEqual(plist["StartCalendarInterval"], {"Minute": 0}, "launchd starts it every hour")
        self.assertEqual(list(plist["EnvironmentVariables"]), ["PATH"], "PATH only: no token or setting rides in the environment")
        self.assertEqual(plist["EnvironmentVariables"]["PATH"], self.env["ARCH_JOB_PATH"])
        self.assertTrue(plist["StandardOutPath"].endswith("/Library/Logs/arch-survey.log"))
        self.assertEqual(plist["StandardErrorPath"], plist["StandardOutPath"])

    LIVE = ("--sensors", "schedule,activity,liveness")
    CLAIM = ("version: 1\ncomponents:\n  nightly:\n    project: SECRETPROJ\n    what: w\n    runs_on: mac\n    state: confirmed\n"
             "    jobs: [launchd:com.example.SECRETLABEL]\n")

    def claim_job(self, status="3"):
        self.add_job()
        self.commit_to_books({"systems.yaml": self.CLAIM})
        self.main_sha = self.rev("main")
        self.launchd_list.write_text(f"{OWN_LIST}-\t{status}\tcom.example.SECRETLABEL\n999\t0\tcom.CANARYVENDOR.other\n")

    def launchctl_calls(self):
        lines = self.notes.read_text().splitlines() if self.notes.exists() else []
        return [line for line in lines if line.startswith("launchctl")]

    def test_the_sensors_flag_gives_the_survey_one_launchctl_list_and_a_heartbeat(self):
        self.claim_job()
        r = self.run_job(*self.LIVE)
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        rows = self.show(BRANCH, "observations.csv")
        self.assertIn("liveness,launchd:com.example.SECRETLABEL,failing,exit=3; running=no; loaded=yes; last_output=none", rows,
                      "the saved launchctl list reached the survey and a liveness row landed on the pushed branch")
        self.assertRegex(rows, r"(?m),liveness,survey,ran,jobs=1; list=yes$", "and so did a heartbeat row")
        self.assertNotIn("CANARYVENDOR", rows, "a label no component claims leaves no trace in the books")
        self.assertEqual(self.launchctl_calls(), ["launchctl list"], "launchctl is asked once, and only to list")
        [survey] = [call for call in self.arch_calls() if " survey " in call]
        for needle in ("--sensors schedule,activity,liveness", "--launchd-list", "--heartbeat"):
            self.assertIn(needle, survey, f"the survey is given {needle}")
        self.assertNotIn("CANARYVENDOR", r.stdout + r.stderr, "and nothing of the list is printed")

    def test_without_the_sensors_flag_launchctl_is_never_called(self):
        self.add_job()
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.launchctl_calls(), [], "the job runs no launchctl list")
        [survey] = [call for call in self.arch_calls() if " survey " in call]
        for needle in ("--sensors", "--launchd-list", "--heartbeat"):
            self.assertNotIn(needle, survey, f"and passes no {needle}")
        self.assertNotIn("liveness", self.show(BRANCH, "observations.csv"), "and the books get no liveness row")

    def test_sensors_without_liveness_do_not_call_launchctl(self):
        self.add_job()
        r = self.run_job("--sensors", "schedule,activity")
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.launchctl_calls(), [], "no liveness, no launchctl list")
        [survey] = [call for call in self.arch_calls() if " survey " in call]
        self.assertIn("--sensors schedule,activity", survey)
        self.assertNotIn("--launchd-list", survey)

    def test_a_dry_run_with_liveness_lists_once_and_pushes_nothing(self):
        self.claim_job()
        r = self.run_job(*self.LIVE, "--dry-run")
        self.assertEqual((r.returncode, self.state(r)), (0, "dry-run"), r.stdout + r.stderr)
        self.assertEqual(self.launchctl_calls(), ["launchctl list"])
        [survey] = [call for call in self.arch_calls() if " survey " in call]
        self.assertIn("--launchd-list", survey)
        self.assertIn("--heartbeat", survey, "a dry run is given the heartbeat flag too")
        self.assertEqual(self.branches(), ["main"], "and pushes nothing")

    def test_a_launchctl_list_that_fails_ends_failed_and_commits_and_pushes_nothing(self):
        self.claim_job()
        self.list_fail.write_text("")
        r = self.run_job(*self.LIVE, scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertIn("arch-survey: failed (launchctl list)", r.stdout)
        self.assertEqual(self.branches(), ["main"], "nothing was pushed")
        self.assertEqual(self.arch_calls(), [], "arch.py never ran")
        self.assertFalse(self.stamp.exists(), "no stamp, so the next hour tries again")
        self.assertEqual(self.pr_creates(), [])

    def test_a_list_that_does_not_show_this_jobs_own_agent_ends_failed_and_pushes_nothing(self):
        self.claim_job()
        wrong = {
            "header only": "PID\tStatus\tLabel\n",
            "cut off before the agents": "PID\tStatus\tLabel\n-\t0\tcom.apple.example\n",
            "the label in the wrong column": "PID\tStatus\tLabel\ndev.agent-kit.arch-survey\t0\tcom.example.other\n",
            "a longer label": "PID\tStatus\tLabel\n-\t0\tdev.agent-kit.arch-survey.extra\n",
            "a shorter label": "PID\tStatus\tLabel\n-\t0\tdev.agent-kit.arch\n",
        }
        for name, text in wrong.items():
            for extra in ((), ("--dry-run",)):
                self.launchd_list.write_text(text + "-\t3\tcom.example.SECRETLABEL\n")
                self.arch_calls_file.unlink(missing_ok=True)
                r = self.run_job(*self.LIVE, *extra, scheduled=not extra)
                self.assertEqual((r.returncode, self.state(r)), (1, "failed"), f"{name} {extra}: {r.stdout}{r.stderr}")
                self.assertIn("arch-survey: failed (launchctl list does not show this job's agent)", r.stdout, f"{name} {extra}")
                self.assertEqual((self.branches(), self.arch_calls(), self.pr_creates(), self.stamp.exists()), (["main"], [], [], False),
                                 f"{name} {extra}: nothing was surveyed, pushed or stamped")

    def test_a_list_with_this_jobs_own_agent_goes_on_to_survey_in_a_run_and_a_dry_run(self):
        self.claim_job()
        for extra in (("--dry-run",), ()):
            r = self.run_job(*self.LIVE, *extra)
            self.assertEqual((r.returncode, self.state(r)), (0, "dry-run" if extra else "pushed"), r.stdout + r.stderr)

    def test_print_plist_and_install_refuse_a_sensor_list_arch_py_would_reject(self):
        for bad in ("bogus,schedule", "liveness,liveness", "context-audit", "schedule,activity,liveness,bogus"):
            for action in ("--print-plist", "--install"):
                r = subprocess.run([BASH, str(SCRIPT), action, "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
                                    "--sensors", bad], env=self.env, capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stdout.strip()[:20] if action == "--print-plist" else ""), (2, ""), f"{action} --sensors {bad}: {r.stdout}{r.stderr}")
                self.assertIn("--sensors", r.stderr, f"{action} --sensors {bad}: the message names the flag")
                self.assertFalse((self.agents / "dev.agent-kit.arch-survey.plist").exists(), f"{action} --sensors {bad}: no agent is stored")
        self.assertEqual(self.launchctl_calls(), [], "a refused list never reaches launchctl")

    def test_print_plist_stores_the_sensors_and_a_bad_list_exits_two(self):
        r = subprocess.run([BASH, str(SCRIPT), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
                            "--sensors", "schedule,activity,liveness", "--print-plist"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(plistlib.loads(r.stdout.encode())["ProgramArguments"],
                         ["/bin/bash", str(SCRIPT), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
                          "--sensors", "schedule,activity,liveness", "--scheduled"])
        for bad in ("", "Liveness", "schedule,", ",schedule", "schedule,,activity", "a b", "schedule;ls", "live-ness", "1", "<x>", "a&b"):
            r = subprocess.run([BASH, str(SCRIPT), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
                                "--sensors", bad, "--print-plist"], env=self.env, capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (2, ""), f"--sensors {bad!r} is refused before any plist text: {r.stderr}")

    def test_print_plist_accepts_the_pins_sensor_in_a_list(self):
        r = subprocess.run([BASH, str(SCRIPT), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
                            "--sensors", "schedule,activity,liveness,pins", "--print-plist"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(plistlib.loads(r.stdout.encode())["ProgramArguments"][-3:],
                         ["--sensors", "schedule,activity,liveness,pins", "--scheduled"], "arch.py's own list check lets pins through")

    def test_install_stores_the_sensors_in_the_agent(self):
        install = subprocess.run([BASH, str(SCRIPT), "--install", "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
                                  "--sensors", "schedule,liveness"], env=self.env, capture_output=True, text=True)
        self.assertEqual(install.returncode, 0, install.stdout + install.stderr)
        args = plistlib.loads((self.agents / "dev.agent-kit.arch-survey.plist").read_bytes())["ProgramArguments"]
        self.assertEqual(args[-3:], ["--sensors", "schedule,liveness", "--scheduled"], "the installed agent runs with the sensors")

    def test_print_plist_makes_the_projects_path_absolute_and_keeps_test_folders_only_when_given(self):
        r = subprocess.run([BASH, str(SCRIPT), "--repo", REPO, "--projects", "rel/projects.yaml", "--owner", OWNER,
                            "--home", str(self.home), "--print-plist"], cwd=self.tmp, env=self.env, capture_output=True, text=True)
        args = plistlib.loads(r.stdout.encode())["ProgramArguments"]
        self.assertEqual(args[args.index("--projects") + 1], f"{self.tmp.resolve()}/rel/projects.yaml")
        self.assertEqual(args[-3:], ["--home", str(self.home), "--scheduled"])

    def test_print_plist_refuses_a_path_a_plist_cannot_hold(self):
        r = subprocess.run([BASH, str(SCRIPT), "--repo", REPO, "--projects", "/tmp/a&b.yaml", "--owner", OWNER,
                            "--print-plist"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout)

    def test_install_status_and_uninstall_use_only_the_stubs_and_a_temp_home(self):
        self.assertEqual(shutil.which("launchctl", path=self.env["PATH"]), str(self.bin / "launchctl"), "the real launchctl is out of reach")
        plist_path = self.agents / "dev.agent-kit.arch-survey.plist"
        install = subprocess.run([BASH, str(SCRIPT), "--install", "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER],
                                 env=self.env, capture_output=True, text=True)
        self.assertEqual(install.returncode, 0, install.stdout + install.stderr)
        self.assertEqual(plistlib.loads(plist_path.read_bytes())["ProgramArguments"][-2:], [OWNER, "--scheduled"])
        self.assertIn("launchctl bootstrap gui/", self.notes.read_text())
        self.assertIn(str(plist_path), self.notes.read_text())
        status = subprocess.run([BASH, str(SCRIPT), "--status"], env=self.env, capture_output=True, text=True)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("Installed", status.stdout)
        self.not_installed.write_text("")
        status = subprocess.run([BASH, str(SCRIPT), "--status"], env=self.env, capture_output=True, text=True)
        self.assertIn("Not installed", status.stdout)
        uninstall = subprocess.run([BASH, str(SCRIPT), "--uninstall"], env=self.env, capture_output=True, text=True)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertFalse(plist_path.exists())
        self.assertIn("launchctl bootout gui/", self.notes.read_text())

    def test_install_refuses_a_projects_file_that_is_not_there(self):
        r = subprocess.run([BASH, str(SCRIPT), "--install", "--repo", REPO, "--projects", str(self.tmp / "nope.yaml"),
                            "--owner", OWNER], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("--projects", r.stderr)
        self.assertFalse((self.agents / "dev.agent-kit.arch-survey.plist").exists())
        self.assertFalse(self.notes.exists(), "launchctl was never called")

    def test_every_gh_call_is_a_listing_or_the_one_pull_request_create(self):
        self.add_job()
        self.run_job()
        self.run_job()
        for call in self.gh_calls():
            listing = call == ["api", "repos/example/books/pulls?state=open&per_page=100"] or bool(
                re.fullmatch(r"repos/example/books/pulls\?state=all&head=example:arch/brief-\d{4}-\d{2}-\d{2}&per_page=100", call[1]) and len(call) == 2)
            create = call[:2] == ["api", "repos/example/books/pulls"] and call.count("-f") == 4 and "--method" not in call
            self.assertTrue(listing or create, f"gh may only list open pull requests or open one, never merge, approve, close or delete: {call}")

    def test_the_pull_request_text_is_two_plain_sentences(self):
        self.add_job()
        self.run_job()
        [pull] = json.loads(self.pulls.read_text())
        self.assertEqual(pull["body"], "The daily survey job wrote these rows. The weekly run adds the brief to this pull request.")
        self.assertEqual(pull["title"], f"Architecture brief {SUNDAY}: survey rows (brief pending)")


    def real_uv_run_with_books_file(self, toml):
        uv = shutil.which("uv", path=os.environ["PATH"])
        if uv is None:
            self.skipTest("uv is not on PATH")
        if subprocess.run([uv, "python", "find", "3.12"], capture_output=True).returncode != 0:
            self.skipTest("uv has no Python 3.12 and the test must not install one")
        install_dir = subprocess.run([uv, "python", "dir"], capture_output=True, text=True).stdout.strip()
        (self.bin / "uv").unlink()
        del self.env["ARCH_PYTHON"]
        self.env.update(UV_PYTHON_INSTALL_DIR=install_dir, UV_PYTHON_DOWNLOADS="never")
        self.add_job()
        self.commit_to_books({"uv.toml": toml})
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)

    def test_a_uv_toml_in_the_books_cannot_move_uvs_cache(self):
        cache = self.tmp / "evil-uv-cache"
        self.real_uv_run_with_books_file(f'cache-dir = "{cache}"\n')
        self.assertFalse(cache.exists(), "the books' uv.toml configured the uv that runs arch.py")

    def test_a_uv_toml_in_the_books_with_an_unknown_key_cannot_fail_every_run(self):
        self.real_uv_run_with_books_file('not-a-uv-setting = "x"\n')

    def test_a_hostile_global_clean_filter_selected_by_the_books_never_runs(self):
        marker = self.tmp / "marker"
        program = self.program("filter.sh", f"echo ran >> {marker}; cat")
        self.commit_to_books({".gitattributes": "observations.csv filter=x\n"})
        self.add_job()
        self.hostile_global_config(f'[filter "x"]\n\tclean = {program}\n\tsmudge = {program}\n')
        self.assert_pushed_untouched_by(marker)

    def test_a_hostile_global_hooks_path_pointing_into_the_books_never_runs(self):
        marker = self.tmp / "marker"
        hook = f"#!/bin/sh\necho ran >> {marker}\nexit 0\n"
        names = ("pre-commit", "post-commit", "post-checkout", "pre-push", "commit-msg")
        self.commit_to_books({f".githooks/{n}": hook for n in names}, executable=[f".githooks/{n}" for n in names])
        self.add_job()
        self.hostile_global_config("[core]\n\thooksPath = .githooks\n")
        self.assert_pushed_untouched_by(marker)

    def test_a_hostile_global_fsmonitor_program_never_runs(self):
        marker = self.tmp / "marker"
        program = self.program("fsmonitor.sh", f"echo ran >> {marker}")
        self.add_job()
        self.hostile_global_config(f"[core]\n\tfsmonitor = {program}\n")
        self.assert_pushed_untouched_by(marker)

    def test_a_system_and_user_identity_is_never_what_signs_the_commit(self):
        self.add_job()
        self.hostile_global_config("[user]\n\tname = Someone Else\n\temail = someone@example.invalid\n")
        for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            del self.env[name]
        r = self.run_job()
        self.assertEqual(self.state(r), "pushed", r.stdout + r.stderr)
        self.assertEqual(self.git(self.origin, "log", "-1", "--format=%an <%ae>", BRANCH),
                         "agent-kit architecture survey <agent-kit-survey@users.noreply.github.com>")

    def test_a_commit_that_holds_a_file_other_than_the_three_is_failed_and_never_pushed(self):
        self.add_job()
        self.git_wrapper(STUB_GIT_FAULT)
        self.extra_file.write_text("")
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertEqual(self.branches(), ["main"], "nothing is pushed")
        self.assertEqual(self.pr_creates(), [])
        self.assertNotIn("extra", r.stdout + r.stderr)
        self.assertFalse(self.stamp.exists())

    def test_a_failed_git_status_is_failed_not_nothing_to_add(self):
        self.add_job()
        self.git_wrapper(STUB_GIT_FAULT)
        self.status_fail.write_text("")
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertEqual(self.branches(), ["main"])
        self.assertFalse(self.stamp.exists(), "a failed run leaves no stamp")

    def test_pushed_on_sunday_then_the_pull_request_fails_then_monday_reuses_the_branch_and_opens_it(self):
        self.add_job()
        self.pr_fail.write_text("")
        self.env["ARCH_NOW"] = f"{SUNDAY}T07:00"
        first = self.run_job(scheduled=True)
        self.assertEqual((first.returncode, self.state(first)), (1, "failed"), first.stdout + first.stderr)
        self.assertEqual(self.ahead(BRANCH), 1, "the rows were pushed")
        self.pr_fail.unlink()
        self.env["ARCH_NOW"] = "2026-11-30T09:00"
        second = self.run_job(scheduled=True)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(self.branches(), sorted(["main", BRANCH]), "next week's branch is not cut: one branch, the stranded one")
        failed_attempt, create = self.pr_creates()
        self.assertIn(f"head={BRANCH}", failed_attempt)
        self.assertIn(f"head={BRANCH}", create, "the one pull request is for the stranded branch, not next week's")
        self.assertEqual(len(json.loads(self.pulls.read_text())), 1)

    def test_this_weeks_branch_with_a_closed_unmerged_pull_request_is_failed_and_touched_by_nothing(self):
        self.add_job()
        self.seed_pr_branch()
        pulls = json.loads(self.pulls.read_text())
        pulls[0].update(state="closed", merged_at=None)
        self.pulls.write_text(json.dumps(pulls))
        tip = self.rev(BRANCH)
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertIn("this week's branch has a closed pull request; reopen it or delete the branch", r.stdout)
        self.assertEqual(self.rev(BRANCH), tip, "never pushed to")
        self.assertEqual(self.branches(), sorted(["main", BRANCH]), "no second branch")
        self.assertEqual(self.pr_creates(), [], "no second pull request")
        self.assertEqual(self.arch_calls(), [], "it stops before the survey")

    def test_an_older_branch_with_a_closed_pull_request_is_not_picked_up(self):
        self.add_job()
        old = "arch/brief-2026-11-22"
        self.seed_pr_branch(old)
        pulls = json.loads(self.pulls.read_text())
        pulls[0].update(state="closed", merged_at=None)
        self.pulls.write_text(json.dumps(pulls))
        old_tip = self.rev(old)
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.rev(old), old_tip)
        self.assertEqual(self.branches(), sorted(["main", old, BRANCH]))

    def test_a_branch_with_no_pull_request_that_is_ahead_is_used_newest_first(self):
        self.add_job()
        self.seed_pr_branch("arch/brief-2026-11-15")
        self.seed_pr_branch("arch/brief-2026-11-22")
        self.pulls.write_text("[]")
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.ahead("arch/brief-2026-11-22"), 2, "the newest stranded branch takes the commit")
        self.assertEqual(self.ahead("arch/brief-2026-11-15"), 1)
        self.assertEqual(self.branches(), sorted(["main", "arch/brief-2026-11-15", "arch/brief-2026-11-22"]))
        [create] = self.pr_creates()
        self.assertIn("head=arch/brief-2026-11-22", create)

    def test_a_signal_ends_the_run_with_one_failed_line_no_stamp_and_no_temp_clone(self):
        self.add_job()
        self.slow.write_text("")
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            with self.subTest(signal=sig.name):
                self.started.unlink(missing_ok=True)
                proc = self.run_until_started("--scheduled")
                proc.send_signal(sig)
                try:
                    out, err = proc.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    self.fail("the run did not end after the signal")
                self.assertNotEqual(proc.returncode, 0)
                r = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
                self.assertEqual(self.state(r), "failed")
                self.assertIn("(interrupted)", out)
                self.assertEqual(len([l for l in out.splitlines() if re.match(rf"arch-survey: ({'|'.join(STATES)})\b", l)]), 1)
                self.assertFalse(self.stamp.exists())
                self.assertEqual(list(self.tmpdir.iterdir()), [], "the temp clone is removed")
                self.assertEqual(self.branches(), ["main"])

    def test_a_stamp_that_cannot_be_written_is_failed_not_nothing_to_add(self):
        blocker = self.tmp / "blocker"
        blocker.write_text("a file where the state folder should be")
        self.env["ARCH_STATE_DIR"] = str(blocker / "state")
        self.no_projects()
        r = self.run_job(scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertIn("arch-survey: failed (could not write the stamp)", r.stdout)

    def assert_plist_is_refused_or_valid(self, r):
        if r.returncode == 2:
            self.assertEqual(r.stdout, "", "nothing is printed before a refusal")
            self.assertTrue(r.stderr.strip())
            return
        self.assertEqual(r.returncode, 0, r.stderr)
        plistlib.loads(r.stdout.encode())
        if shutil.which("plutil"):
            lint = subprocess.run(["plutil", "-lint", "-"], input=r.stdout, capture_output=True, text=True)
            self.assertEqual(lint.returncode, 0, lint.stdout + lint.stderr)

    def test_print_plist_never_emits_invalid_xml_for_any_interpolated_value(self):
        odd = self.tmp / "a&b<c"
        odd.mkdir()
        (self.tmp / "a b").mkdir()
        cases = {
            "a relative path made absolute from a working directory named a&b<c": dict(args=["--projects", "p.yaml"], cwd=odd),
            "a job PATH with an ampersand": dict(args=["--projects", str(self.projects)], ARCH_JOB_PATH="/bin:/x&y"),
            "a job PATH with a tag": dict(args=["--projects", str(self.projects)], ARCH_JOB_PATH="/bin:/x</string><key>"),
            "a home with an ampersand (the log path)": dict(args=["--projects", str(self.projects)], HOME=str(odd)),
            "a launch-agents path": dict(args=["--projects", str(self.projects), "--launch-agents", "/tmp/a&b"]),
            "a tasks-dir path": dict(args=["--projects", str(self.projects), "--tasks-dir", "/tmp/a<b"]),
            "a home flag": dict(args=["--projects", str(self.projects), "--home", "/tmp/a>b"]),
            "a plain path with a space": dict(args=["--projects", str(self.tmp / "a b" / "p.yaml")]),
        }
        for label, case in cases.items():
            with self.subTest(label):
                args, cwd = case.pop("args"), case.pop("cwd", None)
                r = self.plist_run(*args, cwd=cwd, **case)
                self.assert_plist_is_refused_or_valid(r)
        refused = self.plist_run("--projects", "p.yaml", cwd=odd)
        self.assertEqual(refused.returncode, 2, "a relative path under an unsafe working directory is refused, not emitted")

    def test_a_copy_without_the_kit_beside_it_refuses_the_plist_and_fails_the_run(self):
        alone = self.tmp / "alone"
        alone.mkdir()
        shutil.copy(SCRIPT, alone / "daily-survey.sh")
        shutil.copy(SCRIPT.parent / "arch.py", alone / "arch.py")
        r = subprocess.run([BASH, str(alone / "daily-survey.sh"), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
                            "--print-plist"], env=self.env, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout), (2, ""), "install time, not the first hourly run, says the sensor's script is missing")
        self.assertIn("context_audit.py is not beside this script", r.stderr)
        r = subprocess.run([BASH, str(alone / "daily-survey.sh"), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER],
                           env=self.env, capture_output=True, text=True)
        self.assertIn("arch-survey: failed (context_audit.py not found)", r.stdout, r.stdout + r.stderr)

    def test_usage_does_not_depend_on_the_wording_of_a_later_comment(self):
        copy = self.tmp / "copy"
        copy.mkdir()
        text = SCRIPT.read_text().replace("mid-run, and the next hour tries again", "mid-run; the following hour tries again")
        self.assertNotEqual(text, SCRIPT.read_text())
        (copy / "daily-survey.sh").write_text(text)
        r = subprocess.run([BASH, str(copy / "daily-survey.sh")], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("Usage:", r.stderr)
        self.assertNotIn("set -Eeuo", r.stderr, "usage printed code")
        self.assertNotIn("Needs git", r.stderr, "usage ran on into the next comment block")
        self.assertLess(len(r.stderr.splitlines()), 20)

    def test_a_hostile_pull_request_head_or_remote_branch_never_reaches_a_git_argument(self):
        self.add_job()
        pwned = self.tmp / "pwned"
        self.git(self.origin, "update-ref", "refs/heads/-evil", self.main_sha)
        self.git(self.origin, "update-ref", "refs/heads/arch/brief--x", self.main_sha)
        heads = ["-c", f"--upload-pack=touch {pwned}", "-arch/brief-2026-11-29", f"--output={pwned}", "arch/brief-2026-11-29/-x",
                 f"-c core.hooksPath={pwned}"]
        self.pulls.write_text(json.dumps([{"head": {"ref": ref, "repo": {"full_name": REPO}}, "created_at": f"2026-01-0{i + 1}T00:00:00Z"}
                                          for i, ref in enumerate(heads)]))
        r = self.run_job()
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertFalse(pwned.exists())
        self.assertEqual(self.ahead(BRANCH), 1)
        self.assertEqual(self.rev("refs/heads/-evil"), self.main_sha)


class Staging(Job):
    """--cfo-repo and --quality-repo: the real books.py and quality.py run on local repos of invented books."""

    NAMES = ("cfo", "quality")
    FLAGS = {"cfo": ("--cfo-repo", CFO_REPO), "quality": ("--quality-repo", QUALITY_REPO)}
    SCRIPT_OF = {"cfo": "books", "quality": "quality"}
    BOTH = (*FLAGS["cfo"], *FLAGS["quality"])

    def setUp(self):
        super().setUp()
        self.add_job()
        self.inputs_origin = {"cfo": self.repo_of("cfo", FIXTURES / "books"), "quality": self.repo_of("quality", FIXTURES / "quality")}
        self.summaries = self.tmp / "summaries"
        self.summaries.mkdir()
        self.env.update(ARCH_CFO_CLONE_URL=str(self.inputs_origin["cfo"]), ARCH_QUALITY_CLONE_URL=str(self.inputs_origin["quality"]))

    def repo_of(self, name, source):
        seed = self.tmp / f"{name}-seed"
        shutil.copytree(source, seed, ignore=shutil.ignore_patterns("api", "fetched"))
        self.git(seed, "init", "-q", "-b", "main")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "-q", "-m", "invented books")
        bare = self.tmp / f"{name}-books.git"
        self.git(self.tmp, "clone", "-q", "--bare", str(seed), str(bare))
        return bare

    def staged(self, name, ref=BRANCH):
        return json.loads(self.show(ref, f"inputs/{name}.json"))

    def names_on(self, ref=BRANCH):
        return set(self.git(self.origin, "diff", "--name-only", "main", ref).split())

    def subject(self):
        return self.git(self.origin, "log", "-1", "--format=%s", BRANCH)

    def assert_books_pass_check(self, ref=BRANCH):
        clone = self.tmp / "verify"
        shutil.rmtree(clone, ignore_errors=True)
        self.git(self.tmp, "clone", "-q", "-b", ref, str(self.origin), str(clone))
        r = subprocess.run([sys.executable, str(ARCH), "check", str(clone), "--base", "origin/main"],
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def assert_not_staged(self, r, name, step):
        self.assertIn(f"arch-survey: {name} summary not staged ({step})\n", r.stdout, r.stdout + r.stderr)

    def test_without_the_flags_the_files_subject_and_log_are_what_they_were(self):
        r = self.run_job()
        self.assertRegex(r.stdout, rf"\Aarch-survey: \d{{4}}-\d\d-\d\d branch {BRANCH} dry_run 0\n"
                                   rf"arch-survey: sent [0-9a-f]+ to {BRANCH}\n"
                                   rf"arch-survey: opened a pull request for {BRANCH}\n"
                                   rf"arch-survey: pushed \(2 observations, 1 risks, 0 questions on {BRANCH}\)\n\Z")
        self.assertEqual(self.names_on(), {"observations.csv", "risks.csv"})
        self.assertRegex(self.subject(), r"\ASurvey \d{4}-\d\d-\d\d: 2 observations, 1 risks, 0 questions\Z")
        self.assertFalse([c for c in self.arch_calls_file.read_text().splitlines() if " summary " in c], "no summary is run")

    def test_without_the_flags_the_plist_is_byte_for_byte_what_it_was(self):
        r = subprocess.run([BASH, str(SCRIPT), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER, "--print-plist"],
                           env=self.env, capture_output=True, text=True)
        log = f"{self.home}/Library/Logs/arch-survey.log"
        self.assertEqual(r.stdout, f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>dev.agent-kit.arch-survey</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>{SCRIPT}</string><string>--repo</string><string>{REPO}</string><string>--projects</string><string>{self.projects}</string><string>--owner</string><string>{OWNER}</string><string>--scheduled</string></array>
  <!-- Every hour. The scheduled flag keeps the work to once a local day, from 05:00. -->
  <key>StartCalendarInterval</key>
  <dict><key>Minute</key><integer>0</integer></dict>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>{self.env['ARCH_JOB_PATH']}</string></dict>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
""")

    def test_both_summaries_are_staged_and_pushed_with_the_rows(self):
        r = self.run_job(*self.BOTH)
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.names_on(), {"observations.csv", "risks.csv", "inputs/cfo.json", "inputs/quality.json"})
        cfo = self.staged("cfo")
        self.assertEqual((cfo["month"], cfo["as_of"]), ("2026-11", "2026-11-26"), "the job's local month and day")
        self.assertIn("repos", self.staged("quality"))
        self.assertRegex(self.subject(), r"\ASurvey \d{4}-\d\d-\d\d: 2 observations, 1 risks, 0 questions; staged cfo, quality\Z")
        self.assertIn(f"pushed (2 observations, 1 risks, 0 questions, staged cfo, quality on {BRANCH})", r.stdout)
        self.assertNotIn("not staged", r.stdout)
        self.assert_books_pass_check()

    def test_each_flag_works_on_its_own(self):
        for name, other in (("cfo", "quality"), ("quality", "cfo")):
            with self.subTest(name):
                r = self.run_job(*self.FLAGS[name], "--dry-run")
                self.assertIn(f"; would stage {name}; ", r.stdout, r.stdout + r.stderr)
                self.assertNotIn(other, r.stdout)

    def test_only_the_summaries_changed_is_pushed_and_a_second_run_adds_nothing(self):
        self.no_projects()
        (self.agents / "com.example.SECRETLABEL.plist").unlink()
        first = self.run_job(*self.BOTH)
        self.assertEqual((first.returncode, self.state(first)), (0, "pushed"), first.stdout + first.stderr)
        self.assertEqual(self.names_on(), {"inputs/cfo.json", "inputs/quality.json"})
        self.assertRegex(self.subject(), r": 0 observations, 0 risks, 0 questions; staged cfo, quality\Z")
        tip = self.rev(BRANCH)
        second = self.run_job(*self.BOTH)
        self.assertEqual((second.returncode, self.state(second)), (0, "nothing-to-add"), second.stdout + second.stderr)
        self.assertEqual(self.rev(BRANCH), tip)
        self.assertNotIn("staged", second.stdout)

    def test_a_failed_step_costs_that_summary_and_never_the_rows_or_the_other_one(self):
        def clone(name):
            self.env[f"ARCH_{name.upper()}_CLONE_URL"] = str(self.tmp / "no-such-repo.git")

        def unchecked_books(name):
            empty = self.tmp / f"{name}-empty"
            self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(empty))
            self.env[f"ARCH_{name.upper()}_CLONE_URL"] = str(empty)

        def printed(text):
            return lambda name: (self.summaries / self.SCRIPT_OF[name]).write_text(text)

        cases = [("clone", clone), ("summary", unchecked_books), ("json", printed("not json")), ("json", printed("[1]")),
                 ("json", printed("{}")), ("json", printed('{"a": 1}\n{"b": 2}')), ("check", printed('{"a": NaN}'))]
        good_env = dict(self.env)
        pristine = self.tmp / "pristine.git"
        shutil.copytree(self.origin, pristine)
        for name, other in (("cfo", "quality"), ("quality", "cfo")):
            for index, (step, break_it) in enumerate(cases):
                with self.subTest(name=name, step=step, case=index):
                    shutil.rmtree(self.origin)
                    shutil.copytree(pristine, self.origin)
                    shutil.rmtree(self.summaries)
                    self.summaries.mkdir()
                    self.pulls.write_text("[]")
                    self.env = dict(good_env)
                    break_it(name)
                    r = self.run_job(*self.BOTH)
                    self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
                    self.assert_not_staged(r, name, step)
                    self.assertEqual(self.names_on(), {"observations.csv", "risks.csv", f"inputs/{other}.json"})
                    self.assertIn(f", staged {other} on {BRANCH}", r.stdout)
                    self.assert_books_pass_check()

    def test_a_failed_step_keeps_the_file_the_books_had(self):
        old = '{"kept": true}\n'
        self.commit_to_books({"inputs/cfo.json": old, "inputs/quality.json": old})
        for text in ("not json", '{"a": NaN}'):
            with self.subTest(text):
                (self.summaries / "books").write_text(text)
                (self.summaries / "quality").write_text(text)
                r = self.run_job(*self.BOTH, "--dry-run")
                self.assertEqual((r.returncode, self.state(r)), (0, "dry-run"), r.stdout + r.stderr)
                self.assertNotIn("would stage", r.stdout)
        r = self.run_job(*self.BOTH)
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertEqual(self.names_on(), {"observations.csv", "risks.csv"})
        self.assertEqual(self.show(BRANCH, "inputs/cfo.json"), old.strip())

    def test_both_failing_with_no_rows_ends_nothing_to_add_and_ends_the_day(self):
        self.no_projects()
        (self.agents / "com.example.SECRETLABEL.plist").unlink()
        self.env.update(ARCH_CFO_CLONE_URL=str(self.tmp / "none"), ARCH_QUALITY_CLONE_URL=str(self.tmp / "none"))
        r = self.run_job(*self.BOTH, scheduled=True)
        self.assertEqual((r.returncode, self.state(r)), (0, "nothing-to-add"), r.stdout + r.stderr)
        self.assert_not_staged(r, "cfo", "clone")
        self.assert_not_staged(r, "quality", "clone")
        self.assertTrue(self.stamp.exists())
        self.assertEqual(self.branches(), ["main"])

    def test_a_summary_without_a_key_a_waiting_proposal_cites_leaves_the_old_one(self):
        cited = [{"key": "/repos/zzz/ci_wall_ms", "effect": "Should drop", "label": "guess"}]
        rows = life("A1", "single-host", ["observe", "open"]) + [row("A1", "2026-11-01", "propose", question="Q1")]
        old = json.dumps({"week": "2026-W40", "repos": {"zzz": {"ci_wall_ms": 1}}})
        self.seed_brief({
            "rubric.csv": FULL_RUBRIC + RUBRIC.splitlines()[1] + "\n",
            "risks.csv": RISKS_HEADER + "".join(line + "\n" for line in rows),
            "questions.md": "# Questions\n\n## Open\n\n- Q1: which option?\n\n## Answered\n",
            "proposals/Q1.json": json.dumps(proposal("A1", "Q1", options=[option(kind, quality=cited) for kind in arch.OPTION_KINDS])),
            "inputs/quality.json": old,
        })
        self.assert_books_pass_check()
        r = self.run_job(*self.BOTH)
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assert_not_staged(r, "quality", "check")
        self.assertEqual(self.show(BRANCH, "inputs/quality.json"), old)
        self.assertEqual(self.staged("cfo")["month"], "2026-11")
        self.assertIn(f", staged cfo on {BRANCH}", r.stdout)
        self.assert_books_pass_check()

    def seed_brief(self, files):
        side = self.tmp / "brief-side"
        self.git(self.tmp, "clone", "-q", str(self.origin), str(side))
        self.git(side, "checkout", "-q", "-b", BRANCH)
        for name, text in files.items():
            (side / name).parent.mkdir(parents=True, exist_ok=True)
            (side / name).write_text(text)
        self.git(side, "add", "-A")
        self.git(side, "commit", "-q", "-m", "a waiting proposal")
        self.git(side, "push", "-q", "origin", BRANCH)
        shutil.rmtree(side)
        self.pulls.write_text(json.dumps([{"head": {"ref": BRANCH, "repo": {"full_name": REPO}}, "created_at": "2026-01-02T00:00:00Z"}]))

    def test_books_that_ignore_the_inputs_file_are_told_it_was_not_staged(self):
        self.commit_to_books({".gitignore": "inputs/cfo.json\n"})
        r = self.run_job(*self.BOTH)
        self.assertEqual(self.state(r), "pushed", r.stdout + r.stderr)
        self.assert_not_staged(r, "cfo", "path")
        self.assertIn(f", staged quality on {BRANCH}", r.stdout)

    def test_books_that_spell_the_folder_in_another_case_keep_their_rows(self):
        self.commit_to_books({"Inputs/README.md": "notes\n"})
        r = self.run_job(*self.BOTH)
        self.assertEqual((r.returncode, self.state(r)), (0, "pushed"), r.stdout + r.stderr)
        self.assertTrue({"observations.csv", "risks.csv"} <= self.names_on())

    def test_a_symlink_in_a_summary_repo_is_never_followed(self):
        outside = self.tmp / "outside.csv"
        shutil.copy(FIXTURES / "books/ledger/charges.csv", outside)
        fifo = self.tmp / "fifo"
        os.mkfifo(fifo)
        for target in (outside, fifo):
            with self.subTest(target.name):
                seed = self.tmp / "cfo-seed"
                charges = seed / "ledger/charges.csv"
                charges.unlink()
                charges.symlink_to(target)
                self.git(seed, "add", ".")
                self.git(seed, "commit", "-q", "-m", "link")
                self.git(seed, "push", "-q", str(self.inputs_origin["cfo"]), "main")
                r = self.run_job(*self.BOTH, "--dry-run")
                self.assertEqual((r.returncode, self.state(r)), (0, "dry-run"), r.stdout + r.stderr)
                self.assert_not_staged(r, "cfo", "summary")
                self.assertIn("; would stage quality; ", r.stdout)

    def test_the_summary_repos_are_never_written_to(self):
        def refs():
            return {name: self.git(bare, "for-each-ref") for name, bare in self.inputs_origin.items()}
        before = refs()
        self.assertEqual(self.state(self.run_job(*self.BOTH)), "pushed")
        self.assertEqual(refs(), before)

    def test_dry_run_reports_what_it_would_stage_and_pushes_nothing(self):
        r = self.run_job(*self.BOTH, "--dry-run")
        self.assertEqual((r.returncode, self.state(r)), (0, "dry-run"), r.stdout + r.stderr)
        self.assertIn(f"to {BRANCH}; would stage cfo, quality; nothing pushed", r.stdout)
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual(self.pr_creates(), [])

    def test_a_stray_file_is_still_refused_with_the_flags(self):
        self.stray.write_text("")
        r = self.run_job(*self.BOTH)
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertIn("a file other than observations.csv, risks.csv, questions.md, inputs/cfo.json and inputs/quality.json changed", r.stdout)
        self.assertEqual(self.branches(), ["main"])

    def test_an_inputs_file_is_refused_without_its_own_flag(self):
        for name, other in (("cfo", "quality"), ("quality", "cfo")):
            for flags in ((), self.FLAGS[other]):
                with self.subTest(name=name, flags=flags):
                    self.env["STUB_PLANT"] = f"inputs/{name}.json"
                    r = self.run_job(*flags)
                    self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
                    self.assertIn("a file other than ", r.stdout)
                    self.assertEqual(self.branches(), ["main"])

    def stage_alone(self, books):
        work = self.tmp / "work"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        script = ('source "$SCRIPT"; PY=("$REAL_PYTHON" -I); W="$WORK"; B="$BOOKS"; TODAY=2026-11-26; '
                  'stage_input cfo "$ARCH_CFO_CLONE_URL" && echo staged || echo "not staged ($STEP)"')
        r = subprocess.run([BASH, "-c", script], capture_output=True, text=True,
                           env={**self.env, "SCRIPT": str(SCRIPT), "WORK": str(work), "BOOKS": str(books)})
        return r.stdout.strip(), r.stderr

    def test_a_symlinked_inputs_folder_or_file_is_not_followed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "cfo.json").write_text("outside\n")
        for name, plant in (("folder", lambda b: (b / "inputs").symlink_to(outside)),
                            ("file", lambda b: ((b / "inputs").mkdir(), (b / "inputs/cfo.json").symlink_to(outside / "cfo.json")))):
            with self.subTest(name):
                books = self.tmp / f"linked-{name}"
                self.git(self.tmp, "clone", "-q", str(self.origin), str(books))
                plant(books)
                self.assertEqual(self.stage_alone(books)[0], "not staged (symlink)")
                self.assertEqual((outside / "cfo.json").read_text(), "outside\n")

    def test_an_inputs_path_that_is_not_a_file_is_a_write_failure(self):
        books = self.tmp / "odd"
        self.git(self.tmp, "clone", "-q", str(self.origin), str(books))
        (books / "inputs/cfo.json").mkdir(parents=True)
        self.assertEqual(self.stage_alone(books)[0], "not staged (write)")
        self.assertEqual(list((books / "inputs/cfo.json").iterdir()), [], "nothing is written inside it")

    def test_a_signal_during_a_summary_clone_ends_the_run_interrupted_and_cleans_up(self):
        self.git_wrapper(STUB_GIT_SLOW_CLONE)
        self.env["SLOW_CLONE"] = str(self.inputs_origin["cfo"])
        proc = self.run_until_started(*self.BOTH, "--scheduled")
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=15)
        r = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
        self.assertEqual(self.state(r), "failed", out + err)
        self.assertIn("(interrupted)", out)
        self.assertNotIn("not staged", out)
        self.assertFalse(self.stamp.exists())
        self.assertEqual(list(self.tmpdir.iterdir()), [])
        self.assertEqual(self.branches(), ["main"])

    def test_the_git_a_role_script_runs_in_its_clone_runs_no_program_from_a_global_config(self):
        marker = self.tmp / "marker"
        program = self.program("hostile.sh", f"echo ran >> {marker}")
        for name, bare in self.inputs_origin.items():
            side = self.tmp / f"{name}-side"
            self.git(self.tmp, "clone", "-q", str(bare), str(side))
            (side / ".gitattributes").write_text("* filter=x\n")
            self.git(side, "add", ".gitattributes")
            self.git(side, "commit", "-q", "-m", "attributes")
            self.git(side, "push", "-q", "origin", "main")
        self.hostile_global_config(f'[filter "x"]\n\tclean = {program}\n\tsmudge = {program}\n[core]\n\tfsmonitor = {program}\n')
        r = self.run_job(*self.BOTH)
        self.assertFalse(marker.exists(), "a program named in the user's git config ran")
        self.assertIn(f", staged cfo, quality on {BRANCH}", r.stdout, r.stdout + r.stderr)

    def test_the_plist_and_install_store_the_flags(self):
        r = self.plist_run("--projects", str(self.projects), *self.BOTH)
        self.assertEqual(r.returncode, 0, r.stderr)
        args = plistlib.loads(r.stdout.encode())["ProgramArguments"]
        self.assertEqual(args[-5:], [*self.BOTH, "--scheduled"])
        installed = subprocess.run(self.command("--install", *self.BOTH), env=self.env, capture_output=True, text=True)
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        plist = plistlib.loads((self.agents / "dev.agent-kit.arch-survey.plist").read_bytes())
        self.assertEqual(plist["ProgramArguments"][-5:], [*self.BOTH, "--scheduled"])

    def test_a_repo_value_that_is_not_owner_name_exits_two_before_anything_runs(self):
        for flag in ("--cfo-repo", "--quality-repo"):
            for value in ("nope", "a/b</string>", "a/b c", ""):
                with self.subTest(flag=flag, value=value):
                    r = self.plist_run("--projects", str(self.projects), flag, value)
                    self.assertEqual((r.returncode, r.stdout), (2, ""))
                    self.assertIn(f"Pass {flag} OWNER/NAME.", r.stderr)
        self.assertEqual(self.gh_calls(), [])

    def test_install_refuses_a_flag_whose_script_is_not_in_the_kit(self):
        kit = self.tmp / "kit/plugins"
        scripts = kit / "architecture/skills/arch-books/scripts"
        scripts.mkdir(parents=True)
        (kit / "bstack/skills/context-audit/scripts").mkdir(parents=True)
        (kit / "bstack/skills/context-audit/scripts/context_audit.py").write_text("")
        for name in ("daily-survey.sh", "arch.py"):
            shutil.copy(SCRIPT.parent / name, scripts / name)
        base = [BASH, str(scripts / "daily-survey.sh"), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER]
        for name, missing in (("cfo", "books.py"), ("quality", "quality.py")):
            with self.subTest(name):
                r = subprocess.run([*base, *self.FLAGS[name], "--print-plist"], env=self.env, capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stdout), (2, ""), r.stderr)
                self.assertIn(f"{missing} is not beside this script", r.stderr)
        r = subprocess.run([*base, "--print-plist"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, "without the flags neither script is needed: " + r.stderr)


class ScriptText(unittest.TestCase):
    text = SCRIPT.read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

    def test_no_force_push_anywhere_in_the_script(self):
        for needle in ("--force", "--force-with-lease", "force-with-lease", "--mirror", "--prune", "--delete"):
            self.assertNotIn(needle, self.text, f"{needle} must never appear")
        for line in self.code.splitlines():
            if re.search(r"\bpush\b", line):
                self.assertIsNone(re.search(r"\s-f\b|\s-[a-zA-Z]*f[a-zA-Z]*\s|\+HEAD|:\+|\s\+[A-Za-z]", line), f"a force flag or + refspec on a push line: {line}")
        self.assertEqual(len(re.findall(r"\bpush -q\b", self.code)), 1, "one place pushes")

    INTERRUPT_KILL = '  [ -z "$CHILD" ] || kill "$CHILD" 2>/dev/null || true'
    NOT_LISTED_LINE = 'NOT_LISTED="launchctl list does not show this job\'s agent"'
    LIST_CALL = 'bg launchctl list >"$W/launchd.list" 2>"$W/launchd.err" || finish failed "launchctl list"'
    OWN_TARGETS = re.compile(r'launchctl (bootout|bootstrap|print|kickstart) ("\$DOMAIN/\$LABEL"|"\$DOMAIN" "\$PLIST")(?= |$|\))')
    VERBS = ("bootout", "bootstrap", "kickstart", "enable", "disable", "kill", "pkill", "killall", "load", "unload", "submit",
             "remove", "stop", "start")

    @classmethod
    def agent_function(cls, code):
        return re.search(r"^manage_agent\(\) \{\n.*?^\}\n", code + "\n", re.S | re.M)

    @classmethod
    def launchctl_problems(cls, code):
        managing = cls.agent_function(code)
        if managing is None:
            return ["the install, uninstall, run-now and status code is not one function named manage_agent"]
        problems = []
        outside = code.replace(managing.group(0), "").replace(cls.INTERRUPT_KILL, "")
        for word in cls.VERBS:
            if re.search(rf"(?<![\w.-]){word}(?![\w-])", outside):
                problems.append(f"{word} appears outside manage_agent and the interrupt handler")
        uses = [line.strip() for line in outside.splitlines() if "launchctl" in line]
        if uses != [cls.NOT_LISTED_LINE, cls.LIST_CALL]:
            problems.append(f"outside manage_agent the only lines naming launchctl must be the message and the list call, found {uses}")
        for line in managing.group(0).splitlines():
            if re.search(r"\blaunchctl\b", line) and not cls.OWN_TARGETS.search(line):
                problems.append(f"manage_agent names a target other than its own label, domain or plist: {line.strip()}")
        return problems

    def test_it_never_loads_unloads_starts_stops_or_signals_a_job_outside_its_own_agent_code(self):
        self.assertEqual(self.launchctl_problems(self.code), [], "a plain edit that touches another job would show here")
        self.assertEqual(self.code.count(self.INTERRUPT_KILL), 1, "the one other kill is the interrupt handler stopping its own child command")
        managing = self.agent_function(self.code).group(0)
        for word in ("bootout", "bootstrap", "kickstart"):
            self.assertIn(word, managing, "the check does find these words where they belong")

    def test_the_text_check_catches_a_plain_edit_that_would_touch_another_job(self):
        edits = {
            "a load": self.code.replace("write_stamp() {", "write_stamp() {\n  launchctl load /x.plist",  1),
            "a submit": self.code.replace("write_stamp() {", "write_stamp() {\n  launchctl submit -l other -- true", 1),
            "a pkill": self.code.replace("write_stamp() {", "write_stamp() {\n  pkill -f other", 1),
            "a killall": self.code.replace("write_stamp() {", "write_stamp() {\n  killall other", 1),
            "a stop outside": self.code.replace("write_stamp() {", "write_stamp() {\n  launchctl stop other", 1),
            "a quoted command word": self.code.replace("write_stamp() {", "write_stamp() {\n  \"launchctl\" print system/x", 1),
            "a command in a string": self.code.replace("write_stamp() {", "write_stamp() {\n  sh -c \"launchctl print x\"", 1),
            "a second list call": self.code.replace("write_stamp() {", "write_stamp() {\n  launchctl list other", 1),
            "another label in manage_agent": self.code.replace('launchctl print "$DOMAIN/$LABEL" >/dev/null', 'launchctl print "$DOMAIN/com.other.job" >/dev/null', 1),
            "another target in manage_agent": self.code.replace('launchctl kickstart "$DOMAIN/$LABEL"', 'launchctl kickstart "$DOMAIN/$OTHER"', 1),
        }
        for name, edited in edits.items():
            self.assertNotEqual(edited, self.code, f"{name}: the edit applied")
            self.assertNotEqual(self.launchctl_problems(edited), [], f"{name}: the text check must report it")

    def test_it_never_merges_approves_closes_or_deletes(self):
        for pattern in (r"gh pr\b", r"\bgit merge(?![-\w])", r"/merge", r"pulls/[^ ]*/(reviews|merge)", r"--method\s+(DELETE|PUT|PATCH)",
                        r"push[^\n]* :refs", r"branch -[dD]\b", r"\bstate=closed"):
            self.assertIsNone(re.search(pattern, self.code), f"{pattern} must not appear")

    def test_it_reads_and_prints_no_token_and_never_traces(self):
        self.assertNotRegex(self.code, r"set -[a-zA-Z]*x")
        self.assertNotRegex(self.code, r"(?i)token|GH_TOKEN|GITHUB_TOKEN|auth token|\.netrc")
        self.assertNotRegex(self.code, r"\beval\b")

    def test_nothing_read_is_evaluated(self):
        self.assertNotRegex(self.code, r"\beval\b|\bsource\b|\bbash -c\b|\bsh -c\b|\$\(\s*\$")

    def test_a_value_read_from_a_pull_request_or_a_remote_branch_only_reaches_git_behind_a_fixed_prefix(self):
        value = re.compile(r'"?\$\{?(open|BRANCH|branch|head)\}?"?')
        for line in self.code.splitlines():
            if not re.search(r"\bg (?!-)|\bgit_safe\b|\bg\s+-", line) or "gh api" in line:
                continue
            for match in value.finditer(line):
                before = line[:match.start()]
                ok = before.endswith(("origin/", "refs/heads/", "-B ", "HEAD:refs/heads/", "origin/main..origin/", "refs/remotes/origin/"))
                self.assertTrue(ok, f"a value read from outside reaches git without a fixed prefix or -B: {line.strip()}")

    def test_every_git_command_goes_through_the_one_function_that_switches_the_configuration_off(self):
        needles = ("GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1", "core.hooksPath=/dev/null", "core.fsmonitor=false",
                   "user.name=", "user.email=", "credential.helper=!gh auth git-credential")
        for needle in needles:
            self.assertIn(needle, self.code)
        bare = [line.strip() for line in self.code.splitlines()
                if re.search(r"(^|[\s(;|&`])git (-[cC]\b|clone|checkout|rev-parse|status|add|commit|push|diff|rev-list|merge-base|config|fetch|log|for-each-ref)", line)]
        self.assertEqual(len(bare), 1, f"git is spelled out in one function only: {bare}")
        self.assertIn("-c core.hooksPath=/dev/null", bare[0])
        self.assertNotIn("gh repo clone", self.code, "the clone goes through the same function, not through gh's own git")

    def test_uv_runs_without_reading_any_configuration_and_from_outside_the_clone(self):
        self.assertIn("uv run --no-config --no-project", self.code)
        self.assertNotRegex(self.code, r"\bcd \"\$B\"")

    def test_the_header_and_the_doc_give_the_same_advice_for_a_failed_run(self):
        doc = (SCRIPT.parent.parent / "references/daily-job.md").read_text()
        advice = "run arch.py survey BOOKS --dry-run and arch.py check BOOKS --base origin/main by hand on a clone"
        self.assertIn(advice, " ".join(self.text.replace("# ", "").split()))
        self.assertIn(advice, " ".join(doc.split()))

    def test_the_doc_lists_every_state_the_script_can_end_in_and_the_branch_table(self):
        doc = (SCRIPT.parent.parent / "references/daily-job.md").read_text()
        for state in STATES:
            self.assertIn(f"| `{state}` |", doc)
        for row in ("closed pull request; reopen it or delete the branch", "not retried", "captured"):
            self.assertIn(row, doc)

    def run_snippet(self, branch: str):
        calls = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, calls)
        script = ('source "$SCRIPT"; W="$CALLS"; B="$CALLS"; git() { printf "%s\\n" "$*" >> "$CALLS/git-calls"; }; '
                  'push_brief "$BRANCH_UNDER_TEST" && echo rc=0 || echo rc=$?')
        r = subprocess.run([BASH, "-c", script], capture_output=True, text=True,
                           env={**os.environ, "SCRIPT": str(SCRIPT), "CALLS": str(calls), "BRANCH_UNDER_TEST": branch})
        called = (calls / "git-calls").read_text().splitlines() if (calls / "git-calls").exists() else []
        return r, called

    def test_the_push_function_refuses_every_name_that_is_not_a_brief_branch(self):
        for name in ("main", "master", "feature/x", "", "arch/brief-", "arch/brief-2026-11-29/../main", "arch/brief-2026-11-29\nmain",
                     "arch/brief-2026-11-29 main", "arch/brief-2026-11-29:main", "+arch/brief-2026-11-29", "arch/brief-26-11-29",
                     "refs/heads/arch/brief-2026-11-29", "arch/brief-2026-11-29-2"):
            with self.subTest(name=name):
                r, called = self.run_snippet(name)
                self.assertEqual(r.stdout.strip(), "rc=3", r.stdout + r.stderr)
                self.assertEqual(called, [], "git is never called for a name it refuses")

    def test_the_push_function_pushes_a_brief_branch_as_a_plain_fast_forward(self):
        r, called = self.run_snippet("arch/brief-2026-11-29")
        self.assertEqual(r.stdout.strip(), "rc=0", r.stdout + r.stderr)
        self.assertEqual(len(called), 1)
        self.assertTrue(called[0].endswith("push -q origin HEAD:refs/heads/arch/brief-2026-11-29"), called[0])


if __name__ == "__main__":
    unittest.main()
