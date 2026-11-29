"""End-to-end tests for daily-survey.sh against a local bare repo and a stub `gh`. Nothing here reaches
GitHub, the real launchctl or the real LaunchAgents folder: every command the job runs is a stub on the
test PATH, and HOME is a temp folder."""
import importlib.util
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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
STATES = ("skipped", "nothing-to-add", "pushed", "rejected", "failed")
RUBRIC = "failure_mode,consequence,likelihood,detection,why\nunlisted-job,3,3,3,a job runs that no component claims\n"
RISKS_HEADER = ",".join(arch.RISK_COLUMNS) + "\n"
QUESTIONS = "# Questions\n\n## Open\n\n## Answered\n"
SYSTEMS = "version: 1\ncomponents: {}\n"
PROJECTS = f"version: 1\nprojects:\n  SECRETPROJ:\n    state: active\n    paths: [~/code/secretproj]\n"
NO_PROJECTS = "version: 1\nprojects: {}\n"
SECRET_WORDS = ("secretlabel", "secretproj")

STUB_GH = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["STUB_GH_CALLS"], "a") as f:
    f.write(json.dumps(args) + "\n")
if args[:2] == ["auth", "status"]:
    pass
elif args[:2] == ["api", "repos/example/books/pulls?state=open&per_page=100"]:
    print(open(os.environ["STUB_PULLS"]).read())
elif args[:2] == ["api", "repos/example/books/pulls"] and "-f" in args:
    if os.path.exists(os.environ["STUB_PR_FAIL"]):
        sys.exit("stub gh: the pull request was refused")
    fields = dict(a.split("=", 1) for i, a in enumerate(args) if i and args[i - 1] == "-f")
    pulls = json.load(open(os.environ["STUB_PULLS"]))
    pulls.append({"head": {"ref": fields["head"], "repo": {"full_name": "example/books"}},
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

STUB_PMSET = "#!/bin/sh\necho 'System-wide power settings:'\necho \"Current System Capabilities are: $STUB_WAKE\"\n"

# Stands in for the Python hook: logs every call, then runs the real Python. A flag file makes `check`
# fail, or makes the survey leave a stray file in the clone.
STUB_PYTHON = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_ARCH_CALLS"
if [ "$3" = check ] && [ -e "$STUB_FAIL_CHECK" ]; then exit 1; fi
"$REAL_PYTHON" "$@"
rc=$?
if [ "$3" = survey ] && [ -e "$STUB_STRAY" ]; then echo x > "$4/stray.txt"; fi
exit $rc
"""

# Before any push, moves the remote branch to a commit the push cannot fast-forward over.
STUB_GIT_RACE = """#!/bin/sh
for a in "$@"; do
  if [ "$a" = push ]; then
    t=$("$REAL_GIT" --git-dir "$ORIGIN" rev-parse 'main^{tree}')
    c=$("$REAL_GIT" --git-dir "$ORIGIN" commit-tree "$t" -p main -m race)
    "$REAL_GIT" --git-dir "$ORIGIN" update-ref "refs/heads/$RACE_BRANCH" "$c"
    break
  fi
done
exec "$REAL_GIT" "$@"
"""


class DailySurvey(unittest.TestCase):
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
        for name, text in (("gh", STUB_GH.replace("/usr/bin/env python3", sys.executable)), ("launchctl", STUB_RECORDER),
                           ("plutil", STUB_RECORDER), ("uv", STUB_RECORDER), ("osascript", STUB_RECORDER),
                           ("pmset", STUB_PMSET), ("arch-python", STUB_PYTHON)):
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
        self.state_dir = self.tmp / "state"
        self.stamp = self.state_dir / "arch-survey.done"
        self.origin = self.tmp / "origin.git"
        inherited = {k: v for k, v in os.environ.items() if not k.startswith(("ARCH_", "GIT_"))}
        self.env = {**inherited, "HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}",
                    "ARCH_PYTHON": str(self.bin / "arch-python"), "REAL_PYTHON": sys.executable,
                    "ARCH_CLONE_URL": str(self.origin), "ARCH_NOW": THURSDAY, "ARCH_STATE_DIR": str(self.state_dir),
                    "ARCH_PMSET": str(self.bin / "pmset"), "STUB_WAKE": "CPU Graphics Audio Network",
                    "ARCH_JOB_PATH": f"{self.bin}:/usr/bin:/bin",
                    "STUB_GH_CALLS": str(self.gh_calls_file), "STUB_ARCH_CALLS": str(self.arch_calls_file),
                    "STUB_NOTES": str(self.notes), "STUB_PULLS": str(self.pulls), "STUB_PR_FAIL": str(self.pr_fail),
                    "STUB_FAIL_CHECK": str(self.fail_check), "STUB_STRAY": str(self.stray),
                    "STUB_NOT_INSTALLED": str(self.not_installed),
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
        return ["bash", str(SCRIPT), "--repo", REPO, "--projects", str(projects or self.projects), "--owner", OWNER,
                "--launch-agents", str(self.agents), "--tasks-dir", str(self.tasks), "--home", str(self.home), *extra]

    def run_job(self, *extra, projects=None, scheduled=False) -> subprocess.CompletedProcess:
        r = subprocess.run(self.command(*extra, *(["--scheduled"] if scheduled else []), projects=projects),
                           env=self.env, capture_output=True, text=True)
        out = (r.stdout + r.stderr).lower()
        for word in (*SECRET_WORDS, str(self.tmp).lower(), REPO):
            self.assertNotIn(word, out, f"the job's output must never carry {word!r}: only counts, dates, the branch and a state")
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
        match = re.fullmatch(r"Survey 2026-11-26: (\d+) observations, (\d+) risks, (\d+) questions", subject)
        self.assertTrue(match, subject)
        obs, risks, questions = (int(g) for g in match.groups())
        self.assertEqual(len(self.show(BRANCH, "observations.csv").splitlines()) - 1, obs,
                         "the number in the subject is the survey's own count of new observation rows")
        self.assertEqual((len(self.show(BRANCH, "risks.csv").splitlines()) - 1) // 2, risks, "each risk is an observe and an open row")
        self.assertEqual((obs, risks, questions), (2, 1, 0), "one unlisted job and one unreadable project")
        self.assertIn(f"({obs} observations, {risks} risks, {questions} questions on {BRANCH})", r.stdout)
        self.assertTrue(set(self.git(self.origin, "diff", "--name-only", "main", BRANCH).split())
                        <= {"observations.csv", "risks.csv", "questions.md"})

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
        self.env.update(PATH=f"{gitbin}:{self.env['PATH']}", REAL_GIT=self.real_git, ORIGIN=str(self.origin), RACE_BRANCH=BRANCH)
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
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("would add 2 observations, 1 risks, 0 questions", r.stdout)
        self.assertEqual(self.branches(), ["main"])
        self.assertEqual(self.pr_creates(), [])
        self.assertTrue(any(" survey " in c and "--dry-run" in c for c in self.arch_calls()))
        self.assertFalse(self.stamp.exists())

    def test_a_missing_projects_file_fails_and_names_the_flag(self):
        r = self.run_job(projects=self.tmp / "no-such-projects.yaml")
        self.assertEqual((r.returncode, self.state(r)), (1, "failed"), r.stdout + r.stderr)
        self.assertIn("--projects", r.stdout)
        self.assertEqual(self.gh_calls(), [], "it fails before the clone")

    def test_required_flags_are_checked_before_anything_runs(self):
        for args in (["--repo", REPO, "--owner", OWNER], ["--repo", REPO, "--projects", str(self.projects)],
                     ["--projects", str(self.projects), "--owner", OWNER], ["--repo", "not a repo", "--projects", "p", "--owner", OWNER]):
            with self.subTest(args=args):
                r = subprocess.run(["bash", str(SCRIPT), *args], env=self.env, capture_output=True, text=True)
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

    def schedule(self, now: str, wake: str = "CPU Graphics Audio Network"):
        self.env.update(ARCH_NOW=now, STUB_WAKE=wake)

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

    def test_a_plain_run_never_writes_the_stamp(self):
        self.add_job()
        self.assertEqual(self.state(self.run_job()), "pushed")
        self.assertFalse(self.stamp.exists())

    def test_print_plist_is_a_valid_hourly_agent_that_stores_its_arguments(self):
        r = subprocess.run(["bash", str(SCRIPT), "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER,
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

    def test_print_plist_makes_the_projects_path_absolute_and_keeps_test_folders_only_when_given(self):
        r = subprocess.run(["bash", str(SCRIPT), "--repo", REPO, "--projects", "rel/projects.yaml", "--owner", OWNER,
                            "--home", str(self.home), "--print-plist"], cwd=self.tmp, env=self.env, capture_output=True, text=True)
        args = plistlib.loads(r.stdout.encode())["ProgramArguments"]
        self.assertEqual(args[args.index("--projects") + 1], f"{self.tmp.resolve()}/rel/projects.yaml")
        self.assertEqual(args[-3:], ["--home", str(self.home), "--scheduled"])

    def test_print_plist_refuses_a_path_a_plist_cannot_hold(self):
        r = subprocess.run(["bash", str(SCRIPT), "--repo", REPO, "--projects", "/tmp/a&b.yaml", "--owner", OWNER,
                            "--print-plist"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout)

    def test_install_status_and_uninstall_use_only_the_stubs_and_a_temp_home(self):
        self.assertEqual(shutil.which("launchctl", path=self.env["PATH"]), str(self.bin / "launchctl"), "the real launchctl is out of reach")
        plist_path = self.agents / "dev.agent-kit.arch-survey.plist"
        install = subprocess.run(["bash", str(SCRIPT), "--install", "--repo", REPO, "--projects", str(self.projects), "--owner", OWNER],
                                 env=self.env, capture_output=True, text=True)
        self.assertEqual(install.returncode, 0, install.stdout + install.stderr)
        self.assertEqual(plistlib.loads(plist_path.read_bytes())["ProgramArguments"][-2:], [OWNER, "--scheduled"])
        self.assertIn("launchctl bootstrap gui/", self.notes.read_text())
        self.assertIn(str(plist_path), self.notes.read_text())
        status = subprocess.run(["bash", str(SCRIPT), "--status"], env=self.env, capture_output=True, text=True)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("Installed", status.stdout)
        self.not_installed.write_text("")
        status = subprocess.run(["bash", str(SCRIPT), "--status"], env=self.env, capture_output=True, text=True)
        self.assertIn("Not installed", status.stdout)
        uninstall = subprocess.run(["bash", str(SCRIPT), "--uninstall"], env=self.env, capture_output=True, text=True)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertFalse(plist_path.exists())
        self.assertIn("launchctl bootout gui/", self.notes.read_text())

    def test_install_refuses_a_projects_file_that_is_not_there(self):
        r = subprocess.run(["bash", str(SCRIPT), "--install", "--repo", REPO, "--projects", str(self.tmp / "nope.yaml"),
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
            listing = call == ["api", "repos/example/books/pulls?state=open&per_page=100"]
            create = call[:2] == ["api", "repos/example/books/pulls"] and call.count("-f") == 4 and "--method" not in call
            self.assertTrue(listing or create, f"gh may only list open pull requests or open one, never merge, approve, close or delete: {call}")

    def test_the_pull_request_text_is_two_plain_sentences(self):
        self.add_job()
        self.run_job()
        [pull] = json.loads(self.pulls.read_text())
        self.assertEqual(pull["body"], "The daily survey job wrote these rows. The weekly run adds the brief to this pull request.")
        self.assertEqual(pull["title"], f"Architecture brief {SUNDAY}: survey rows (brief pending)")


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

    def run_snippet(self, branch: str):
        calls = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, calls)
        script = ('source "$SCRIPT"; W="$CALLS"; git() { printf "%s\\n" "$*" >> "$CALLS/git-calls"; }; '
                  'push_brief "$BRANCH_UNDER_TEST" && echo rc=0 || echo rc=$?')
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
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
