"""Tests for the Head of Architecture's survey (plugins/architecture/skills/arch-books)."""
import contextlib
import datetime
import errno
import hashlib
import ast
import importlib.util
import io
import os
import pty
import plistlib
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/architecture/skills/arch-books/scripts/arch.py"
WAITING = ROOT / "plugins/bstack/skills/waiting-on-me/scripts/waiting.py"

spec = importlib.util.spec_from_file_location("arch_survey_under_test", SCRIPT)
arch = importlib.util.module_from_spec(spec)
sys.modules["arch_survey_under_test"] = arch
spec.loader.exec_module(arch)

waiting_spec = importlib.util.spec_from_file_location("waiting_under_test", WAITING)
waiting = importlib.util.module_from_spec(waiting_spec)
sys.modules["waiting_under_test"] = waiting
waiting_spec.loader.exec_module(waiting)

TODAY = datetime.date(2026, 11, 28)
RECENT = "2026-11-20T12:00:00+00:00"
OLD = "2026-01-01T12:00:00+00:00"
RUBRIC = (
    "failure_mode,consequence,likelihood,detection,why\n"
    "unlisted-job,3,3,3,a job runs that no component claims\n"
)
RISKS_HEADER = ",".join(arch.RISK_COLUMNS) + "\n"
SYSTEMS_EMPTY = "version: 1\ncomponents: {}\n"
QUESTIONS = "# Questions\n\n## Open\n\n## Answered\n\n- **Q1 (2026-01-01) Old?** Answer: yes.\n"
PROJECTS = """# projects for the survey
version: 1
projects:
  alpha: {state: active, resources: [github:acme/alpha], paths: [~/code/alpha, ~/code/old-alpha]}  # trailing comment
  beta:
    state: dormant   # dormant for now
    paths: [~/code/beta]
  gamma: {state: proposed}
  delta:
    state: "active"
    note: 'it''s: quoted'
    paths:
      - ~/code/delta
"""
PLAIN_PROJECTS = "version: 1\nprojects:\n  alpha:\n    state: active\n    paths: [~/code/alpha]\n  beta:\n    state: dormant\n    paths: [~/code/beta]\n"
GOLDEN_SYSTEMS = (
    "version: 1\ncomponents:\n  nightly-sync:\n    project: alpha\n    what: Syncs the feed\n    runs_on: mac\n"
    "    state: proposed\n    jobs: [launchd:com.example.listed, launchd:com.example.vanished, task:weekly-report]\n"
    "ignore: [launchd:com.vendor.updater]\n")
GOLDEN_OBSERVATIONS = (
    "date,sensor,subject,fact,detail\n"
    "2026-11-28,schedule,launchd:com.example.listed,listed,program=run-listed; schedule=StartInterval\n"
    "2026-11-28,schedule,launchd:com.example.stray,unlisted,program=stray; schedule=RunAtLoad\n"
    "2026-11-28,schedule,launchd:com.vendor.updater,ignored,program=up; schedule=none\n"
    "2026-11-28,schedule,task:stray-task,unlisted,program=none; schedule=unseen\n"
    "2026-11-28,schedule,task:weekly-report,listed,program=none; schedule=unseen\n"
    "2026-11-28,schedule,launchd:com.example.vanished,missing,component=nightly-sync\n"
    "2026-11-28,activity,alpha,consistent,last_ref_move=2026-11-20; read=1; skipped=1\n"
    "2026-11-28,activity,beta,dormant-busy,last_ref_move=2026-11-20; read=1; skipped=0\n"
    "2026-11-28,activity,delta,active-quiet,last_ref_move=2026-01-01; read=1; skipped=0\n"
    "2026-11-28,activity,gamma,unread,last_ref_move=none; read=0; skipped=0\n"
    "2026-11-28,schedule,launchd:com.example.stray,gone,not found\n")
GOLDEN_RISKS = (
    RISKS_HEADER +
    "A1,2026-11-28,observe,launchd-com-example-stray-56a71036,unlisted-job,,,,"
    "survey 2026-11-28: launchd:com.example.stray has no component in systems.yaml,,\n"
    "A1,2026-11-28,open,,,3,3,3,,,\n")
GOLDEN_QUESTIONS = (
    "# Questions\n\n## Open\n\n"
    "- **Q2 (2026-11-28) Is beta still dormant?** The survey saw last_ref_move=2026-11-20; read=1; skipped=0. "
    "Best guess: active. Key: `activity:beta:dormant-busy`.\n"
    "- **Q3 (2026-11-28) Is delta still active?** The survey saw last_ref_move=2026-01-01; read=1; skipped=0. "
    "Best guess: dormant. Key: `activity:delta:active-quiet`.\n\n"
    "## Answered\n\n- **Q1 (2026-01-01) Old?** Answer: yes.\n")
def systems_text(*components):
    text = "version: 1\ncomponents:\n"
    for cid, jobs, quiet in components:
        text += f"  {cid}:\n    project: alpha\n    what: w\n    runs_on: mac\n    state: confirmed\n"
        text += "    jobs: [" + ", ".join(jobs) + "]\n"
        if quiet is not None:
            text += f"    quiet_after_days: {quiet}\n"
    return text


def launchctl_list(*rows):
    return "PID\tStatus\tLabel\n" + "".join(f"{pid}\t{status}\t{label}\n" for pid, status, label in rows)


def touch(path, days_ago, today=TODAY):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("log\n")
    stamp = datetime.datetime.combine(today - datetime.timedelta(days=days_ago), datetime.time(12), datetime.timezone.utc).timestamp()
    os.utime(path, (stamp, stamp))
    return str(path)


LIVE = ("--sensors", "liveness")


BOOK_FILES = ("risks.csv", "rubric.csv", "observations.csv", "systems.yaml", "questions.md")


def git(path, *args, input=None, **env):
    full = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    full.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", **env)
    return subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com",
                           "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, env=full, input=input)


def make_repo(path, origin, commit_date=None):
    Path(path).mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    if origin:
        git(path, "remote", "add", "origin", origin)
    if commit_date:
        git(path, "commit", "-q", "--allow-empty", "-m", "c", GIT_AUTHOR_DATE=commit_date, GIT_COMMITTER_DATE=commit_date)


def reflog_line(when, message, name="t <t@example.com>", offset="+0000"):
    stamp = int(datetime.datetime.fromisoformat(when).timestamp()) if isinstance(when, str) else when
    return f"{'0' * 40} {'a' * 40} {name} {stamp} {offset}\t{message}\n"


def plain_repo(path, origin, moves=None, origin_extra="", config_extra=""):
    path = Path(path)
    (path / ".git").mkdir(parents=True)
    config = "[core]\n\trepositoryformatversion = 0\n"
    if origin:
        config += f'[remote "origin"]\n\turl = {origin}\n{origin_extra}'
    (path / ".git" / "config").write_text(config + config_extra)
    if moves is not None:
        set_moves(path, moves)


def set_moves(path, moves, branch="main"):
    logs = Path(path) / ".git" / "logs" / "refs" / "heads"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / branch).write_text("".join(reflog_line(when, message) for when, message in moves))


def write_plist(folder, filename, label, binary=False, **keys):
    data = {"Label": label, **keys}
    Path(folder, filename).write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY if binary else plistlib.FMT_XML))


def write_task(folder, name):
    (Path(folder) / name).mkdir(parents=True)
    (Path(folder) / name / "SKILL.md").write_text("---\nname: x\n---\nbody\n")


class World:
    def __init__(self, test, projects=PLAIN_PROJECTS, systems=SYSTEMS_EMPTY):
        self.test = test
        self.root = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.books = self.root / "books"
        self.home = self.root / "home"
        self.agents = self.home / "Library" / "LaunchAgents"
        self.tasks = self.home / ".claude" / "scheduled-tasks"
        self.projects = self.root / "projects.yaml"
        for folder in (self.books, self.agents, self.tasks):
            folder.mkdir(parents=True)
        (self.books / "rubric.csv").write_text(RUBRIC)
        (self.books / "risks.csv").write_text(RISKS_HEADER)
        (self.books / "systems.yaml").write_text(systems)
        (self.books / "questions.md").write_text(QUESTIONS)
        self.projects.write_text(projects)

    def survey(self, *extra, owner="acme", today=None):
        out, err = io.StringIO(), io.StringIO()
        argv = ["survey", str(self.books), "--projects", str(self.projects), "--owner", owner,
                "--launch-agents", str(self.agents), "--tasks-dir", str(self.tasks), "--home", str(self.home), *extra]
        with mock.patch.object(arch, "utc_today", lambda: today or TODAY), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = arch.main(argv)
        return code, out.getvalue(), err.getvalue()

    def check(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(arch, "utc_today", lambda: TODAY), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = arch.main(["check", str(self.books), *extra])
        return code, out.getvalue(), err.getvalue()

    def summary(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(arch, "utc_today", lambda: TODAY), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = arch.main(["summary", str(self.books), *extra])
        return code, out.getvalue(), err.getvalue()

    def snapshot(self):
        return {name: (self.books / name).read_bytes() if (self.books / name).exists() else None for name in BOOK_FILES}

    def read(self, name):
        return (self.books / name).read_text()

    def repo(self, name, origin, commit_date=None, moves=None):
        if moves is None and commit_date:
            moves = [(commit_date, "commit: c")]
        plain_repo(self.home / "code" / name, origin, moves)


class Case(unittest.TestCase):
    def world(self, **kwargs):
        return World(self, **kwargs)

    def survey_ok(self, world, *extra):
        code, out, err = world.survey(*extra)
        self.assertEqual(code, 0, f"the survey should succeed\n{out}{err}")
        return out

    def assertCheckClean(self, world, step):
        code, out, _ = world.check()
        self.assertEqual((code, out.endswith("0 problems\n")), (0, True), f"{step}: check should pass\n{out}")


class ScheduleTests(Case):
    def test_an_unlisted_job_opens_exactly_one_risk_and_check_passes(self):
        world = self.world(systems=(
            "version: 1\ncomponents:\n  nightly-sync:\n    project: alpha\n    what: Syncs the feed\n    runs_on: mac\n"
            "    state: proposed\n    jobs: [launchd:com.example.listed, task:weekly-report]\n"
            "ignore: [launchd:com.vendor.updater, \"launchd:com.vendor.*\"]\n"))
        write_plist(world.agents, "listed.plist", "com.example.listed", Program="/usr/bin/run-listed", StartInterval=60)
        write_plist(world.agents, "stray.plist", "com.example.stray", ProgramArguments=["/usr/bin/stray", "-v"], RunAtLoad=True, KeepAlive=True)
        write_plist(world.agents, "exact.plist", "com.vendor.updater", Program="/x/up")
        write_plist(world.agents, "prefix.plist", "com.vendor.helper", Program="/x/help")
        write_task(world.tasks, "weekly-report")
        write_task(world.tasks, "stray-task")
        out = self.survey_ok(world)
        rows = world.read("risks.csv").splitlines()[1:]
        self.assertEqual(len(rows), 2, "one unlisted launchd job opens one risk of two rows, and the unlisted task opens none")
        evidence = [line for line in rows if ",observe," in line]
        self.assertEqual(sum("launchd:com.example.stray has no component in systems.yaml" in line for line in evidence), 1,
                         "the stray plist gets one observe row naming the job key")
        self.assertNotIn("task:stray-task", world.read("risks.csv"), "a task opens no risk")
        observations = world.read("observations.csv")
        for expected in ("schedule,launchd:com.example.listed,listed,program=run-listed; schedule=StartInterval",
                         "schedule,launchd:com.example.stray,unlisted,\"program=stray; schedule=KeepAlive,RunAtLoad\"",
                         "schedule,launchd:com.vendor.updater,ignored,", "schedule,launchd:com.vendor.helper,ignored,",
                         "schedule,task:weekly-report,listed,program=none; schedule=unseen",
                         "schedule,task:stray-task,unlisted,program=none; schedule=unseen"):
            self.assertIn(expected, observations, f"the observation row {expected!r} is written")
        self.assertIn("task jobs have no schedule the sensor can see", out, "the report says task jobs show no schedule")
        self.assertCheckClean(world, "after a survey")

    def test_a_job_claimed_by_a_proposed_or_confirmed_component_opens_nothing(self):
        world = self.world(systems=(
            "version: 1\ncomponents:\n  one:\n    project: alpha\n    what: a\n    runs_on: mac\n    state: proposed\n    jobs: [launchd:com.example.one]\n"
            "  two:\n    project: alpha\n    what: b\n    runs_on: mac\n    state: confirmed\n    jobs: [launchd:com.example.two]\n"))
        write_plist(world.agents, "one.plist", "com.example.one")
        write_plist(world.agents, "two.plist", "com.example.two")
        self.survey_ok(world)
        self.assertEqual(world.read("risks.csv"), RISKS_HEADER, "listed jobs open no risk")
        self.assertEqual(world.read("observations.csv").count(",listed,"), 2, "both are listed")

    def test_a_claimed_job_that_is_not_found_is_missing_and_opens_no_risk(self):
        world = self.world(systems=(
            "version: 1\ncomponents:\n  one:\n    project: alpha\n    what: a\n    runs_on: mac\n    state: proposed\n    jobs: [launchd:com.example.gone]\n"))
        self.survey_ok(world)
        self.assertIn("schedule,launchd:com.example.gone,missing,component=one", world.read("observations.csv"), "a missing job is recorded with its component")
        self.assertEqual(world.read("risks.csv"), RISKS_HEADER, "a missing job opens no risk")

    def test_a_fact_that_changes_adds_one_row_and_a_detail_change_adds_none(self):
        world = self.world(systems=(
            "version: 1\ncomponents:\n  one:\n    project: alpha\n    what: a\n    runs_on: mac\n    state: proposed\n    jobs: [launchd:com.example.one]\n"))
        write_plist(world.agents, "one.plist", "com.example.one", Program="/bin/a", StartInterval=5)
        self.survey_ok(world)
        before = world.read("observations.csv")
        write_plist(world.agents, "one.plist", "com.example.one", Program="/bin/b", RunAtLoad=True)
        self.survey_ok(world)
        self.assertEqual(world.read("observations.csv"), before, "a changed program and schedule alone add no row")
        (world.books / "systems.yaml").write_text(SYSTEMS_EMPTY)
        self.survey_ok(world)
        added = world.read("observations.csv")[len(before):].splitlines()
        self.assertEqual(len(added), 1, "listed becoming unlisted adds one row")
        self.assertIn("schedule,launchd:com.example.one,unlisted,program=b; schedule=RunAtLoad", added[0], "with the new detail")
        self.assertEqual(world.read("risks.csv").count(",open,"), 1, "and opens one risk")
        self.survey_ok(world)
        self.assertEqual(world.read("risks.csv").count(",open,"), 1, "a second run opens no second risk")

    def test_a_declined_risk_for_the_same_component_blocks_a_second_one(self):
        world = self.world()
        write_plist(world.agents, "stray.plist", "stray")
        (world.books / "risks.csv").write_text(RISKS_HEADER
            + f"A4,2026-11-01,observe,{arch.component_for('launchd:stray')},unlisted-job,,,,seen,,\n"
            + "A4,2026-11-01,open,,,3,3,3,,,\n"
            + "A4,2026-11-02,propose,,,,,,,Q1,\n"
            + "A4,2026-11-03,decline,,,,,,not mine,Q1,\n")
        before = world.snapshot()
        self.survey_ok(world)
        self.assertEqual(world.snapshot()["risks.csv"], before["risks.csv"], "a declined risk for the component blocks a second one")
        self.assertIn(",launchd:stray,unlisted,", world.read("observations.csv"), "the job is still observed")

    def test_a_job_component_is_kind_slug_and_hash_of_the_job_key(self):
        world = self.world()
        for index, label in enumerate(("A.b", "a-b", "a_b")):
            write_plist(world.agents, f"p{index}.plist", label)
        write_plist(world.agents, "r.plist", "actions.runner.foo")
        self.survey_ok(world)
        components = [line.split(",")[3] for line in world.read("risks.csv").splitlines()[1:] if ",observe," in line]
        digest = lambda key: hashlib.sha256(key.encode()).hexdigest()[:8]
        self.assertEqual(sorted(components), sorted([f"launchd-a-b-{digest('launchd:A.b')}", f"launchd-a-b-{digest('launchd:a-b')}",
                                                     f"launchd-a-b-{digest('launchd:a_b')}", f"runner-actions-runner-foo-{digest('runner:actions.runner.foo')}"]),
                         "every component is the kind, the slug and 8 hex of the job key, with no bare-label case")
        self.assertEqual(len(set(components)), 4, "labels with the same slug get different components")
        self.assertCheckClean(world, "after colliding slugs")

    def test_the_same_label_under_two_kinds_gets_two_components(self):
        self.assertNotEqual(arch.component_for("launchd:foo"), arch.component_for("task:foo"), "the kind and the hash tell them apart")
        self.assertNotEqual(arch.component_for("launchd:foo"), arch.component_for("runner:actions.runner.foo"), "a launchd and a runner job differ")

    def test_an_empty_slug_and_a_long_label_get_a_valid_component(self):
        world = self.world()
        long_label = "a." * 40
        write_plist(world.agents, "dots.plist", "...")
        write_plist(world.agents, "long.plist", long_label)
        self.survey_ok(world)
        risks = world.read("risks.csv")
        self.assertIn("launchd-" + hashlib.sha256(b"launchd:...").hexdigest()[:8], risks, "an empty slug becomes kind-hash")
        slug = "a-" * 39 + "a"
        expected = "launchd-" + slug[:46].rstrip("-") + "-" + hashlib.sha256(f"launchd:{long_label}".encode()).hexdigest()[:8]
        self.assertIn(expected, risks, "a long slug is cut to 46 characters before the hash")
        self.assertLessEqual(max(len(arch.component_for(f"launchd:{'a' * 190}")), len(arch.component_for(f"runner:{'b' * 190}"))), arch.MAX_NAME, "the longest component fits the name rule")
        self.assertCheckClean(world, "after odd labels")

    def test_a_task_gets_an_observation_and_never_a_risk(self):
        world = self.world()
        write_task(world.tasks, "stray-task")
        out = self.survey_ok(world)
        self.assertIn("schedule,task:stray-task,unlisted,", world.read("observations.csv"), "the task is observed")
        self.assertEqual(world.read("risks.csv"), RISKS_HEADER, "and no risk opens, because the sensor cannot tell a live job from a finished one")
        self.assertIn("open no risk", out, "the report says so")

    def test_a_runner_label_is_a_runner_job(self):
        world = self.world(systems=(
            "version: 1\ncomponents:\n  ci:\n    project: alpha\n    what: runner\n    runs_on: mac\n    state: confirmed\n    jobs: [runner:actions.runner.acme-repo.host]\nignore: []\n"))
        write_plist(world.agents, "r.plist", "actions.runner.acme-repo.host")
        self.survey_ok(world)
        self.assertIn("schedule,runner:actions.runner.acme-repo.host,listed,", world.read("observations.csv"), "the runner plist is a runner job")

    def test_symlinks_in_either_folder_are_not_followed(self):
        world = self.world(projects="version: 1\nprojects: {}\n")
        outside = world.root / "outside"
        outside.mkdir()
        write_plist(outside, "elsewhere.plist", "com.example.elsewhere")
        (world.agents / "link.plist").symlink_to(outside / "elsewhere.plist")
        write_task(outside, "linked-task")
        (world.tasks / "linked-task").symlink_to(outside / "linked-task")
        out = self.survey_ok(world)
        self.assertFalse((world.books / "observations.csv").exists(), "nothing was found, so no observation file was made")
        self.assertIn("link.plist: is a symlink, not followed", out, "the plist symlink is named")
        self.assertIn("task linked-task: is a symlink, not followed", out, "the task symlink is named")

    def test_a_missing_launch_agents_or_tasks_folder_exits_two(self):
        world = self.world()
        shutil.rmtree(world.tasks)
        before = world.snapshot()
        code, out, err = world.survey()
        self.assertEqual((code, out), (2, ""), "a missing tasks folder exits 2")
        self.assertIn("scheduled-tasks", err, "and names it")
        self.assertEqual(world.snapshot(), before, "and writes nothing")


class HostileInputTests(Case):
    def test_secrets_in_plists_reach_no_output_and_no_file(self):
        world = self.world()
        write_plist(world.agents, "one.plist", "com.example.one", Program="/CANARY-dir/bin/real-prog",
                    ProgramArguments=["/ignored/first", "--token=CANARY-arg"], EnvironmentVariables={"TOKEN": "CANARY-env"})
        write_plist(world.agents, "two.plist", "com.example.two", ProgramArguments=["/CANARY-home/bin/other", "--key=CANARY-arg2"],
                    EnvironmentVariables={"TOKEN": "CANARY-env2"}, WatchPaths=["/CANARY-watch"])
        write_plist(world.agents, "three.plist", "com.example.three", ProgramArguments=["/bin/run?token=CANARY-query"])
        write_plist(world.agents, "four.plist", "com.example.four", ProgramArguments=["run --token=CANARY-nosl"])
        write_plist(world.agents, "five.plist", "com.example.five", Program="/bin/x; schedule=KeepAlive CANARY-forge")
        write_plist(world.agents, "six.plist", "com.example.six", ProgramArguments=["CANARY-bare" + chr(0x20) + "word"])
        seen = []
        for extra in (("--dry-run",), ()):
            code, out, err = world.survey(*extra)
            self.assertEqual(code, 0, f"survey runs: {err}")
            seen += [out, err]
        seen += [(world.books / name).read_text() for name in BOOK_FILES if (world.books / name).exists()]
        for text in seen:
            self.assertNotIn("CANARY", text, "no secret from a plist appears in output or in a written file")
        self.assertIn("program=other; schedule=WatchPaths", world.read("observations.csv"), "only the base name of the program is kept")
        self.assertIn("program=real-prog; schedule=none", world.read("observations.csv"), "and the base name of Program wins over the arguments")
        observations = world.read("observations.csv")
        for label in ("three", "four", "five", "six"):
            self.assertIn(f"schedule,launchd:com.example.{label},unlisted,program=unreadable; schedule=none", observations,
                          f"{label}: a base name outside [A-Za-z0-9._+-] is written as program=unreadable, whole or forged")

    def test_a_bare_program_name_and_a_missing_one_are_kept_or_none(self):
        world = self.world()
        write_plist(world.agents, "a.plist", "com.example.a", ProgramArguments=["python3.12"])
        write_plist(world.agents, "b.plist", "com.example.b")
        write_plist(world.agents, "c.plist", "com.example.c", Program="/bin/" + "n" * 65)
        self.survey_ok(world)
        observations = world.read("observations.csv")
        self.assertIn("launchd:com.example.a,unlisted,program=python3.12;", observations, "a plain program name with no slash is kept")
        self.assertIn("launchd:com.example.b,unlisted,program=none;", observations, "no program is none")
        self.assertIn("launchd:com.example.c,unlisted,program=unreadable;", observations, "a name over 64 characters is unreadable")

    def test_hostile_labels_are_skipped_and_named_safely(self):
        world = self.world(projects="version: 1\nprojects: {}\n")
        hostile = {
            "formula.plist": "=cmd|' /C calc'!A0",
            "fullwidth.plist": chr(0xFF1D) + "cmd",
            "bell.plist": "bad" + chr(7) + "label",
            "escape.plist": chr(0x1B) + "[31mred",
            "rlo.plist": "a" + chr(0x202E) + "b",
            "long.plist": "L" * 1001,
            "padded.plist": " padded",
            "empty.plist": "",
            "homoglyph.plist": "com.ex" + chr(0x430) + "mple.job",
            "fullwidth-inside.plist": "x" + chr(0xFF1D) + "y",
        }
        for filename, label in hostile.items():
            write_plist(world.agents, filename, label, binary=True)
        write_plist(world.agents, "bad" + chr(0x1B) + "[0mname.plist", "=y", binary=True)
        (world.agents / "garbage.plist").write_bytes(b"\x00not a plist")
        (world.agents / "nolabel.plist").write_bytes(plistlib.dumps({"Program": "/x"}))
        write_plist(world.agents, "badprogram.plist", "com.example.ok", Program="/bin/" + chr(0x202E) + "evil", binary=True)
        write_plist(world.agents, "good.plist", "com.example.good")
        code, out, err = world.survey()
        self.assertEqual(code, 0, f"hostile plists do not crash the survey: {err}")
        for filename in list(hostile) + ["garbage.plist", "nolabel.plist"]:
            self.assertIn(f"launchd {filename}:", out, f"{filename} is skipped and named")
        self.assertIn("bad\\x1b[0mname.plist", out, "a file name with control characters is named in escaped form")
        everything = out + err + "".join((world.books / name).read_text() for name in BOOK_FILES if (world.books / name).exists())
        for char in everything:
            self.assertFalse(char != "\n" and unicodedata.category(char) in arch.BAD_CATEGORIES, f"no control or invisible character {char!r} is printed or written")
        self.assertEqual(world.read("observations.csv").count("\n"), 3, "the good plist and the one with an unreadable program name are observed")
        self.assertIn("launchd:com.example.ok,unlisted,program=unreadable;", world.read("observations.csv"), "a program name with an invisible character is unreadable, not skipped")
        self.assertCheckClean(world, "after hostile plists")

    def test_a_hostile_task_folder_name_is_skipped(self):
        world = self.world()
        write_task(world.tasks, "=evil")
        write_task(world.tasks, "t" + chr(0x430) + "sk")
        write_task(world.tasks, "fine-task")
        out = self.survey_ok(world)
        self.assertIn("task =evil: folder name fails the text rules", out, "a formula-looking folder is skipped and named")
        self.assertIn("task t\\u0430sk: folder name fails the text rules", out, "a look-alike letter in a folder name is skipped and named in escaped form")
        self.assertIn("task:fine-task", world.read("observations.csv"), "the other task is read")
        self.assertNotIn("task:=evil", world.read("observations.csv"), "the hostile one is not")

    def test_a_task_folder_without_skill_md_is_not_a_job(self):
        world = self.world(projects="version: 1\nprojects: {}\n")
        (world.tasks / "empty-folder").mkdir()
        (world.tasks / "a-file").write_text("x")
        self.survey_ok(world)
        self.assertFalse((world.books / "observations.csv").exists(), "folders without SKILL.md and plain files are not tasks")


class ActivityTests(Case):
    def test_each_skip_case_is_skipped_and_named(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/missing, ~/code/plain, ~/code/other, ~/code/outer/inner, ~/code/relative-nope, ~/code/mine]}\n")
        (world.home / "code" / "plain").mkdir(parents=True)
        world.repo("other", "https://github.com/someone/else", RECENT)
        world.repo("outer", "https://github.com/acme/outer", RECENT)
        (world.home / "code" / "outer" / "inner").mkdir()
        world.repo("mine", "git@github.com:acme/mine.git", RECENT)
        out = self.survey_ok(world)
        for expected in ("~/code/missing: path is missing", "~/code/plain: the folder itself holds no .git",
                         "~/code/other: origin is not acme's",
                         "~/code/outer/inner: the folder itself holds no .git"):
            self.assertIn(expected, out, f"{expected!r} appears in the report")
        self.assertNotIn(str(world.home), out, "paths are shown relative to home")
        self.assertIn("activity,alpha,consistent,last_ref_move=2026-11-20; read=1; skipped=5", world.read("observations.csv"),
                      "only the readable clone counts, and five skips are counted")

    def test_a_project_with_no_readable_clone_is_unread(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/missing]}\n  beta: {state: active}\n")
        self.survey_ok(world)
        observations = world.read("observations.csv")
        self.assertIn("activity,alpha,unread,last_ref_move=none; read=0; skipped=1", observations, "all paths skipped")
        self.assertIn("activity,beta,unread,last_ref_move=none; read=0; skipped=0", observations, "no paths at all")
        self.assertNotIn("Is alpha still", world.read("questions.md"), "unread asks no question")

    def test_origin_look_alikes_are_all_skipped(self):
        urls = ["https://github.com/acme-evil/x", "https://github.com/acmeX/x", "https://github.com.evil.example/acme/x",
                "https://evilgithub.com/acme/x", "https://github.com@evil.example/acme/x", "git@github.com:acme-evil/x.git",
                "ssh://git@github.com.evil.example/acme/x", "git@evilgithub.com:acme/x.git", "https://github.com/ACME/x",
                "https://github.com/acme", "https://user@github.com/acme/x", "file:///acme/x"]
        world = self.world()
        paths = []
        for index, url in enumerate(urls):
            world.repo(f"r{index}", url, RECENT)
            paths.append(f"~/code/r{index}")
        world.projects.write_text("version: 1\nprojects:\n  alpha: {state: active, paths: [" + ", ".join(paths) + "]}\n")
        out = self.survey_ok(world)
        self.assertIn(f"read=0; skipped={len(urls)}", world.read("observations.csv"), "every look-alike origin is skipped")
        self.assertEqual(out.count("origin is not acme's"), len(urls), "and each is named")
        for good in ("https://github.com/acme/x", "https://github.com/acme/x.git", "git@github.com:acme/x.git", "ssh://git@github.com/acme/x"):
            self.assertTrue(arch.origin_is(good, "acme"), f"{good} is the owner's")

    def test_the_window_boundary_and_the_states(self):
        world = self.world(projects=PROJECTS)
        world.repo("alpha", "https://github.com/acme/alpha", "2026-10-29T12:00:00+00:00")
        world.repo("old-alpha", "https://github.com/acme/alpha", OLD)
        world.repo("beta", "https://github.com/acme/beta", RECENT)
        world.repo("delta", "https://github.com/acme/delta", "2026-10-28T12:00:00+00:00")
        self.survey_ok(world)
        observations = world.read("observations.csv")
        self.assertIn("activity,alpha,consistent,last_ref_move=2026-10-29; read=2; skipped=0", observations, "30 days ago is inside the window, the newest clone counts")
        self.assertIn("activity,beta,dormant-busy,last_ref_move=2026-11-20; read=1; skipped=0", observations, "a dormant project with a recent branch move is busy")
        self.assertIn("activity,delta,active-quiet,last_ref_move=2026-10-28; read=1; skipped=0", observations, "31 days ago is outside the window")
        self.assertIn("activity,gamma,unread,", observations, "a proposed project with no clone is unread")
        self.survey_ok(world, "--window-days", "40")
        self.assertIn("activity,delta,consistent,", world.read("observations.csv"), "the fact follows the window")

    def test_the_window_is_one_to_sixty_days(self):
        for value in ("0", "61", "-3"):
            world = self.world()
            before = world.snapshot()
            code, out, err = world.survey("--window-days", value)
            self.assertEqual((code, out), (2, ""), f"--window-days {value} exits 2")
            self.assertIn("from 1 to 60", err, "and says the range")
            self.assertEqual(world.snapshot(), before, "and writes nothing")
        self.assertEqual(self.world().survey("--window-days", "60")[0], 0, "60 is allowed")
        self.assertEqual(self.world().survey("--window-days", "1")[0], 0, "1 is allowed")

    def test_a_proposed_project_with_a_clone_is_consistent(self):
        world = self.world(projects="version: 1\nprojects:\n  gamma: {state: proposed, paths: [~/code/gamma]}\n")
        world.repo("gamma", "https://github.com/acme/gamma", OLD)
        self.survey_ok(world)
        self.assertIn("activity,gamma,consistent,last_ref_move=2026-01-01", world.read("observations.csv"), "proposed and readable is consistent")

    def test_a_repo_with_no_ref_logs_is_skipped_and_named(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/fresh]}\n")
        world.repo("fresh", "https://github.com/acme/fresh")
        out = self.survey_ok(world)
        self.assertIn("~/code/fresh: has no ref logs", out, "a repo with no logs/refs/heads folder is a named skip")
        self.assertIn("activity,alpha,unread,last_ref_move=none; read=0; skipped=1", world.read("observations.csv"), "and the project is unread")

    def test_a_repo_whose_logs_have_no_counted_line_is_read_with_no_date(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/cloned]}\n")
        world.repo("cloned", "https://github.com/acme/cloned", moves=[(RECENT, "clone: from elsewhere"), (RECENT, "branch: Created from main"), (RECENT, "reset: moving to HEAD~1")])
        self.survey_ok(world)
        self.assertIn("activity,alpha,active-quiet,last_ref_move=none; read=1; skipped=0", world.read("observations.csv"),
                      "clone:, branch: and reset: lines are not counted, and a folder with no counted line is read with no date")

    def test_only_branch_moves_that_are_not_clone_branch_or_reset_count(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/a]}\n")
        moves = [("2026-11-10T00:00:00+00:00", "commit (initial): c"), ("2026-11-11T00:00:00+00:00", "commit (merge): m"),
                 ("2026-11-12T00:00:00+00:00", "pull: Fast-forward"), ("2026-11-13T00:00:00+00:00", "reset: moving to x"),
                 ("2026-11-14T00:00:00+00:00", "branch: Created from main"), ("2026-11-15T00:00:00+00:00", "clone: from y")]
        world.repo("a", "https://github.com/acme/a", moves=moves)
        self.survey_ok(world)
        self.assertIn("last_ref_move=2026-11-12;", world.read("observations.csv"), "the newest counted line wins")

    def test_the_date_is_the_utc_date_of_the_unix_seconds(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/a]}\n")
        stamp = int(datetime.datetime(2026, 11, 20, 23, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=-7))).timestamp())
        world.repo("a", "https://github.com/acme/a", moves=[(stamp, "commit: late")])
        (world.home / "code" / "a" / ".git" / "logs" / "refs" / "heads" / "main").write_text(reflog_line(stamp, "commit: late", offset="-0700"))
        self.survey_ok(world)
        self.assertIn("last_ref_move=2026-11-21;", world.read("observations.csv"), "23:30 at UTC-7 is the next UTC day")

    def test_lines_that_do_not_parse_or_lie_about_time_are_ignored(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/a]}\n")
        good = reflog_line("2026-11-02T00:00:00+00:00", "commit: ok")
        future = reflog_line("2030-01-01T00:00:00+00:00", "commit: later")
        junk = ["not a line at all\n", f"{'z' * 40} {'a' * 40} t <t@e.com> 1795000000 +0000\tcommit: bad hex\n",
                f"{'0' * 40} {'a' * 40} t <t@e.com> 99999999999999999999 +0000\tcommit: huge\n",
                f"{'0' * 40} {'a' * 40} t <t@e.com> 17950x0000 +0000\tcommit: x\n", f"{'0' * 40} {'a' * 40} t <t@e.com> 1795000000 +00\tcommit: tz\n", "\n"]
        world.repo("a", "https://github.com/acme/a")
        logs = world.home / "code" / "a" / ".git" / "logs" / "refs" / "heads"
        logs.mkdir(parents=True)
        (logs / "main").write_bytes((good + future + "".join(junk)).encode() + b"\xff\xfe broken bytes\n")
        self.survey_ok(world)
        self.assertIn("last_ref_move=2026-11-02;", world.read("observations.csv"), "unparseable and future-dated lines are ignored, not fatal")

    def test_only_the_last_64k_of_a_log_is_read_and_a_partial_first_line_is_dropped(self):
        newer = reflog_line("2026-11-25T00:00:00+00:00", "commit: forged inside a longer line")
        older = reflog_line("2026-11-05T00:00:00+00:00", "commit: real")
        tail = older * ((65536 - len(newer)) // len(older))
        filler = 65536 - len(newer) - len(tail)
        window = newer + tail[:-1] + "x" * filler + "\n"
        self.assertEqual(len(window), 65536, "the window is exactly 64 KiB")
        for prefix, expected, step in (("j" * 40, "2026-11-05", "the first line of the window may be the tail of a longer line, so it is dropped"),
                                       ("j" * 40 + "\n", "2026-11-25", "a window that starts exactly on a line start keeps that line")):
            world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/a]}\n")
            world.repo("a", "https://github.com/acme/a")
            logs = world.home / "code" / "a" / ".git" / "logs" / "refs" / "heads"
            logs.mkdir(parents=True)
            (logs / "main").write_text(prefix + window)
            self.survey_ok(world)
            self.assertIn(f"last_ref_move={expected};", world.read("observations.csv"), step)

    def test_at_most_2000_ref_logs_are_read(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/a]}\n")
        world.repo("a", "https://github.com/acme/a")
        logs = world.home / "code" / "a" / ".git" / "logs" / "refs" / "heads"
        logs.mkdir(parents=True)
        for index in range(2000):
            (logs / f"b{index:04d}").write_text(reflog_line("2026-11-01T00:00:00+00:00", "commit: c"))
        (logs / "z-last").write_text(reflog_line("2026-11-20T00:00:00+00:00", "commit: c"))
        out = self.survey_ok(world)
        self.assertIn("last_ref_move=2026-11-01;", world.read("observations.csv"), "the 2001st file is not read")
        self.assertIn("more than 2000 ref logs", out, "and the report says so")

    def test_ref_logs_in_nested_branch_folders_are_read(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/a]}\n")
        world.repo("a", "https://github.com/acme/a")
        nested = world.home / "code" / "a" / ".git" / "logs" / "refs" / "heads" / "feature" / "deep"
        nested.mkdir(parents=True)
        (nested / "x").write_text(reflog_line("2026-11-18T00:00:00+00:00", "commit: c"))
        self.survey_ok(world)
        self.assertIn("last_ref_move=2026-11-18;", world.read("observations.csv"), "a branch named feature/deep/x is read")

    def test_a_git_pointer_a_symlinked_git_and_symlinked_logs_are_skipped_and_named(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/pointer, ~/code/linked, ~/code/logs-link, ~/code/heads-link, ~/code/mixed]}\n")
        elsewhere = world.root / "elsewhere"
        plain_repo(elsewhere, "https://github.com/acme/elsewhere", [(RECENT, "commit: c")])
        pointer = world.home / "code" / "pointer"
        pointer.mkdir(parents=True)
        (pointer / ".git").write_text(f"gitdir: {elsewhere / '.git'}\n")
        linked = world.home / "code" / "linked"
        linked.mkdir()
        (linked / ".git").symlink_to(elsewhere / ".git")
        logs_link = world.home / "code" / "logs-link"
        plain_repo(logs_link, "https://github.com/acme/ll")
        (logs_link / ".git" / "logs").symlink_to(elsewhere / ".git" / "logs")
        heads_link = world.home / "code" / "heads-link"
        plain_repo(heads_link, "https://github.com/acme/hl")
        (heads_link / ".git" / "logs" / "refs").mkdir(parents=True)
        (heads_link / ".git" / "logs" / "refs" / "heads").symlink_to(elsewhere / ".git" / "logs" / "refs" / "heads")
        mixed = world.home / "code" / "mixed"
        world.repo("mixed", "https://github.com/acme/mixed", moves=[("2026-11-03T00:00:00+00:00", "commit: real")])
        mixed_heads = mixed / ".git" / "logs" / "refs" / "heads"
        (world.root / "outside-log").write_text(reflog_line("2026-11-27T00:00:00+00:00", "commit: sneaky"))
        (mixed_heads / "linked-log").symlink_to(world.root / "outside-log")
        (world.root / "outside-dir").mkdir()
        (world.root / "outside-dir" / "inner").write_text(reflog_line("2026-11-27T00:00:00+00:00", "commit: sneaky"))
        (mixed_heads / "linked-dir").symlink_to(world.root / "outside-dir")
        out = self.survey_ok(world)
        self.assertIn("~/code/pointer: .git is a pointer, not followed", out, "a .git file with gitdir: is named and not followed")
        self.assertIn("~/code/linked: .git is a pointer, not followed", out, "a symlinked .git is named and not followed")
        self.assertIn("~/code/logs-link: ref logs are a symlink, not followed", out, "a symlinked logs folder is named")
        self.assertIn("~/code/heads-link: ref logs are a symlink, not followed", out, "a symlinked heads folder is named")
        self.assertIn("~/code/mixed: 2 symlinks in the ref logs, not followed", out, "symlinked log files and folders are named")
        self.assertIn("last_ref_move=2026-11-03; read=1; skipped=5", world.read("observations.csv"), "the real log is read, no symlinked one is")

    def test_an_origin_that_matches_only_through_insteadof_is_skipped(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/a]}\n")
        make_repo(world.home / "code" / "a", "gh:acme/a")
        with open(world.home / "code" / "a" / ".git" / "config", "a") as handle:
            handle.write('[url "https://github.com/"]\n\tinsteadOf = gh:\n')
        self.assertEqual(git(world.home / "code" / "a", "remote", "get-url", "origin").stdout.decode().strip(), "https://github.com/acme/a", "git itself rewrites the url, so a git call would have accepted it")
        set_moves(world.home / "code" / "a", [(RECENT, "commit: c")])
        out = self.survey_ok(world)
        self.assertIn("~/code/a: origin is not acme's", out, "insteadOf is not applied, so the raw url decides")
        self.assertIn("read=0; skipped=1", world.read("observations.csv"), "and the clone is not read")

    def test_the_origin_is_read_from_the_config_text_and_the_last_url_wins(self):
        mine, theirs = "https://github.com/acme/x", "https://github.com/other/x"
        cases = [
            ("a plain origin", f'[remote "origin"]\n\turl = {mine}\n', True),
            ("the last url in the section wins", f'[remote "origin"]\n\turl = {theirs}\n\turl = {mine}\n', True),
            ("the last url wins even when it is theirs", f'[remote "origin"]\n\turl = {mine}\n\turl = {theirs}\n', False),
            ("a later origin section wins", f'[remote "origin"]\n\turl = {theirs}\n[core]\n\tbare = false\n[remote "origin"]\n\turl = {mine}\n', True),
            ("another remote does not count", f'[remote "upstream"]\n\turl = {mine}\n', False),
            ("a url after another section does not count", f'[remote "origin"]\n\tfetch = x\n[branch "main"]\n\turl = {mine}\n', False),
            ("includes are not followed", '[include]\n\tpath = other.config\n[remote "origin"]\n\tfetch = x\n', False),
            ("no origin", "[core]\n\tbare = false\n", False),
            ("keys and section names ignore case", f'[Remote "origin"]\n\tURL = {mine}\n', True),
            ("the section header may carry the key", f'[remote "origin"] url = {mine}\n', True),
            ("a trailing comment is not part of the url", f'[remote "origin"]\n\turl = {mine} # note\n', True),
            ("a quoted value is refused", f'[remote "origin"]\n\turl = "{mine}"\n', False),
            ("a backslash is refused", f'[remote "origin"]\n\turl = {mine}\\\n', False),
            ("a look-alike section name", f'[remote "origin2"]\n\turl = {mine}\n', False),
        ]
        for step, text, expected in cases:
            self.assertEqual(arch.origin_from_config(text.encode()) is not None and arch.origin_is(arch.origin_from_config(text.encode()), "acme"), expected, step)

    def test_a_symlinked_or_oversized_config_is_not_read(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/link, ~/code/big]}\n")
        plain_repo(world.home / "code" / "link", None, [(RECENT, "commit: c")])
        real = world.root / "real-config"
        real.write_text('[remote "origin"]\n\turl = https://github.com/acme/link\n')
        (world.home / "code" / "link" / ".git" / "config").unlink()
        (world.home / "code" / "link" / ".git" / "config").symlink_to(real)
        plain_repo(world.home / "code" / "big", "https://github.com/acme/big", [(RECENT, "commit: c")], config_extra="#" * 1_000_001 + "\n")
        out = self.survey_ok(world)
        self.assertEqual(out.count("origin is not acme's"), 2, "a symlinked config and a config over 1 MB both leave the origin unproven")
        self.assertIn("read=0; skipped=2", world.read("observations.csv"), "and neither clone is read")

    def test_bad_projects_files_exit_two_with_a_named_problem(self):
        for text, message in (("version: 1\nprojects:\n  alpha: {state: thriving}\n", "state must be one of active, dormant, proposed"),
                              ("version: 1\nprojects:\n  alpha: {state: active, paths: 5}\n", "paths must be a list"),
                              ("version: 1\nprojects:\n  \"a b\": {state: active}\n", "project id a b must be"),
                              ("version: 1\nprojects: [1]\n", "must be a mapping"),
                              ("version: 1\nprojects:\n  alpha: {state: active\n", "unterminated"),
                              ("version: 1\nprojects:\n\talpha: {state: active}\n", "tab indentation")):
            world = self.world(projects=text)
            before = world.snapshot()
            code, out, err = world.survey()
            self.assertEqual((code, out), (2, ""), f"{message}: exits 2")
            self.assertIn(message, err, "and names the problem")
            self.assertEqual(world.snapshot(), before, "and writes nothing")

    def test_a_path_outside_home_is_shown_by_position_and_never_in_full(self):
        world = self.world(projects=PLAIN_PROJECTS)
        outside = world.root / "outside-CANARY" / "repo"
        plain_repo(outside, "https://github.com/someone/else", [(RECENT, "commit: c")])
        gone = world.root / "also-CANARY" / "missing"
        world.projects.write_text(f"version: 1\nprojects:\n  alpha: {{state: active, paths: [~/code/in-home, {outside}, {gone}, relative/CANARY]}}\n")
        out = self.survey_ok(world)
        self.assertNotIn("CANARY", out, "no part of a path outside home is printed")
        for expected in ("path 2: origin is not acme's", "path 3: path is missing", "path 4: path is not absolute or ~/", "~/code/in-home: path is missing"):
            self.assertIn(expected, out, f"{expected!r} is in the report")
        self.assertNotIn("CANARY", "".join((world.books / name).read_text() for name in BOOK_FILES if (world.books / name).exists()), "nor in any written file")

    def test_an_unusable_folder_under_home_is_shown_as_tilde(self):
        world = self.world()
        shutil.rmtree(world.agents)
        code, out, err = world.survey()
        self.assertEqual(code, 2, "a missing launch-agents folder exits 2")
        self.assertIn("~/Library/LaunchAgents", err, "the folder is shown under ~")
        self.assertNotIn(str(world.home), err, "and the home folder is not spelled out")


class QuestionTests(Case):
    def quiet_world(self):
        world = self.world(projects=PLAIN_PROJECTS)
        world.repo("alpha", "https://github.com/acme/alpha", OLD)
        world.repo("beta", "https://github.com/acme/beta", RECENT)
        return world

    def test_contradictions_add_one_question_each_and_no_risk(self):
        world = self.quiet_world()
        self.survey_ok(world)
        text = world.read("questions.md")
        self.assertIn("- **Q2 (2026-11-28) Is alpha still active?** The survey saw last_ref_move=2026-01-01; read=1; skipped=0. Best guess: dormant. Key: `activity:alpha:active-quiet`.", text,
                      "the active-quiet question has the fixed shape and numbers after the highest Q in the file")
        self.assertIn("- **Q3 (2026-11-28) Is beta still dormant?** The survey saw last_ref_move=2026-11-20; read=1; skipped=0. Best guess: active. Key: `activity:beta:dormant-busy`.", text,
                      "the dormant-busy question follows")
        self.assertLess(text.index("Q3 (2026"), text.index("## Answered"), "both go at the end of the Open section")
        self.assertEqual(world.read("risks.csv"), RISKS_HEADER, "a contradiction opens no risk")
        before = world.snapshot()
        self.survey_ok(world)
        self.assertEqual(world.snapshot(), before, "a rerun adds nothing")

    def test_a_key_already_open_adds_nothing(self):
        world = self.quiet_world()
        (world.books / "questions.md").write_text("# Questions\n\n## Open\n\n- **Q9 (2026-02-02) Is alpha still active?** x. Key: `activity:alpha:active-quiet`.\n\n## Answered\n\n- **Q1 (2026-01-01) Old?** Answer: yes.\n")
        self.survey_ok(world)
        text = world.read("questions.md")
        self.assertEqual(text.count("activity:alpha:active-quiet"), 1, "an open question for the key blocks a second")
        self.assertIn("**Q10 (2026-11-28) Is beta still dormant?**", text, "numbering follows the highest Q anywhere in the file")

    def test_an_answered_question_no_longer_blocks_a_new_one_when_the_fact_returns(self):
        world = self.quiet_world()
        self.survey_ok(world)
        answered = world.read("questions.md")
        bullet = [line for line in answered.splitlines() if "activity:alpha:active-quiet" in line][0]
        answered = answered.replace(bullet + "\n", "").rstrip("\n") + "\n" + bullet.replace("Best guess", "Answer: still active. Best guess") + "\n"
        (world.books / "questions.md").write_text(answered)
        self.assertEqual(world.survey()[0], 0, "a rerun with the fact unchanged is fine")
        self.assertEqual(world.read("questions.md"), answered, "an unchanged fact asks nothing, answered or not")
        set_moves(world.home / "code" / "alpha", [(RECENT, "commit: back")])
        self.survey_ok(world)
        self.assertIn("activity,alpha,consistent,", world.read("observations.csv"), "alpha is consistent again")
        self.assertEqual(world.read("questions.md"), answered, "consistent asks nothing")
        set_moves(world.home / "code" / "alpha", [(OLD, "commit: old")])
        self.survey_ok(world)
        text = world.read("questions.md")
        self.assertEqual(text.count("activity:alpha:active-quiet"), 2, "quiet again, with the first key only under Answered, asks a new question")
        self.assertLess(text.index("Q4 (2026-11-28) Is alpha still active?"), text.index("## Answered"), "and it goes under Open")

    def test_the_question_number_scan_is_q_digits(self):
        world = self.quiet_world()
        (world.books / "questions.md").write_text("## Open\n\n- **Q41 (2026-01-01) Old?** x.\n- see Q77x and (Q55)\n")
        self.survey_ok(world)
        self.assertIn("**Q78 (2026-11-28) Is alpha still active?**", world.read("questions.md"), "Q77 counts even when a letter follows it, and the highest wins")

    def test_the_waiting_parser_lists_the_new_bullet(self):
        world = self.quiet_world()
        self.survey_ok(world)
        report = waiting.Report()
        waiting.read_questions(waiting.Repo("books", world.books, None), report)
        self.assertEqual(report.problems, [], "the parser finds the Open section")
        listed = {(item.id, item.title) for item in report.items}
        self.assertEqual(listed, {("Q2", "Is alpha still active?"), ("Q3", "Is beta still dormant?")}, "waiting-on-me lists both new bullets")

    def test_an_empty_open_section_and_a_last_section_both_work(self):
        for text in ("## Open\n", "# Q\n\n## Open\n", "## Open\n\n- **Q4 (2026-01-01) Old?** x.\n"):
            world = self.quiet_world()
            (world.books / "questions.md").write_text(text)
            self.survey_ok(world)
            new = world.read("questions.md")
            self.assertTrue(new.startswith(text.rstrip("\n")), "the old text is kept")
            self.assertEqual(new.count("Is alpha still active?"), 1, "the bullet is added")
            code, _, _ = world.survey()
            self.assertEqual(code, 0, "and the file stays valid")


class DefaultSensorsTests(Case):
    def golden_world(self):
        world = self.world(projects=PROJECTS, systems=GOLDEN_SYSTEMS)
        write_plist(world.agents, "listed.plist", "com.example.listed", Program="/usr/bin/run-listed", StartInterval=60)
        write_plist(world.agents, "stray.plist", "com.example.stray", ProgramArguments=["/usr/bin/stray"], RunAtLoad=True)
        write_plist(world.agents, "ignored.plist", "com.vendor.updater", Program="/x/up")
        write_task(world.tasks, "weekly-report")
        write_task(world.tasks, "stray-task")
        world.repo("alpha", "https://github.com/acme/alpha", RECENT)
        world.repo("beta", "https://github.com/acme/beta", RECENT)
        world.repo("delta", "https://github.com/acme/delta", OLD)
        return world

    def assertGolden(self, world, step):
        self.assertEqual(
            (world.read("observations.csv"), world.read("risks.csv"), world.read("questions.md")),
            (GOLDEN_OBSERVATIONS, GOLDEN_RISKS, GOLDEN_QUESTIONS),
            f"{step}: the three books files are byte for byte what the survey wrote before sensors could be chosen")

    def test_a_default_survey_writes_the_bytes_the_two_sensor_survey_always_wrote(self):
        world = self.golden_world()
        self.survey_ok(world)
        (world.agents / "stray.plist").unlink()
        self.survey_ok(world)
        self.assertGolden(world, "no --sensors flag")

    def test_books_that_hold_liveness_rows_get_no_row_from_a_default_survey(self):
        world = self.golden_world()
        self.survey_ok(world)
        listing = world.root / "launchctl.txt"
        listing.write_text(launchctl_list(("-", "0", "com.example.listed")))
        self.survey_ok(world, "--sensors", "liveness", "--launchd-list", str(listing))
        self.assertIn("liveness,launchd:com.example.listed,ok,", world.read("observations.csv"), "the books hold a liveness row")
        settled = world.snapshot()
        self.survey_ok(world)
        self.assertEqual(world.snapshot(), settled, "a default survey adds nothing")
        (world.books / "systems.yaml").write_text(SYSTEMS_EMPTY)
        self.survey_ok(world)
        self.assertNotIn("liveness,launchd:com.example.listed,gone", world.read("observations.csv"),
                         "and a dropped claim is not swept by a run that had no liveness sensor")

    def test_naming_the_two_default_sensors_writes_the_same_bytes_in_any_order(self):
        for flag in ("schedule,activity", "activity,schedule"):
            world = self.golden_world()
            self.survey_ok(world, "--sensors", flag)
            (world.agents / "stray.plist").unlink()
            self.survey_ok(world, "--sensors", flag)
            self.assertGolden(world, f"--sensors {flag}")

    def test_a_sensor_that_is_off_writes_no_row_and_marks_nothing_gone(self):
        world = self.golden_world()
        self.survey_ok(world)
        before = world.read("observations.csv")
        world.projects.write_text("version: 1\nprojects:\n  alpha:\n    state: active\n    paths: [~/code/alpha]\n")
        (world.agents / "stray.plist").unlink()
        out = self.survey_ok(world, "--sensors", "schedule")
        self.assertEqual(world.read("observations.csv"), before + "2026-11-28,schedule,launchd:com.example.stray,gone,not found\n",
                         "schedule alone sweeps schedule keys and leaves every activity key as it was\n" + out)
        self.assertNotIn("projects by fact", out, "the report names only the sensors that ran")
        out = self.survey_ok(world, "--sensors", "activity")
        self.assertEqual(world.read("observations.csv").count(",activity,"), 7,
                         "activity alone sweeps the dropped projects: beta, delta and gamma each get one gone row\n" + out)
        self.assertNotIn("jobs by fact", out, "and the report does not name the schedule sensor")
        self.assertCheckClean(world, "after single-sensor surveys")

    def test_a_sensor_that_is_off_reads_nothing_of_its_inputs(self):
        world = self.golden_world()
        shutil.rmtree(world.agents)
        shutil.rmtree(world.tasks)
        self.survey_ok(world, "--sensors", "activity")
        code, _, err = world.survey("--sensors", "schedule")
        self.assertEqual(code, 2, "the schedule sensor still needs its folder\n" + err)

    def test_a_bad_sensor_list_exits_two_and_writes_nothing(self):
        world = self.golden_world()
        before = world.snapshot()
        for flag in ("pin", "", ",", "schedule,", "schedule,schedule", "Schedule", "schedule activity"):
            code, out, err = world.survey("--sensors", flag)
            self.assertEqual((code, out), (2, ""), f"--sensors {flag!r} is refused\n{err}")
            self.assertIn("--sensors", err, f"--sensors {flag!r}: the message names the flag")
            self.assertEqual(world.snapshot(), before, f"--sensors {flag!r} wrote nothing")


class SkipTests(Case):
    def test_two_identical_skips_and_two_plists_are_all_reported_in_the_order_main_printed_them(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha:\n    state: active\n    paths: [~/code/missing, ~/code/missing, ~/code/other]\n")
        (world.agents / "bad.plist").write_text("not a plist")
        (world.agents / "bad2.plist").write_text("not a plist")
        write_task(world.tasks, "ok-task")
        out = self.survey_ok(world, "--dry-run")
        self.assertEqual(out, (
            "survey 2026-11-28, window 30 days, dry run\n"
            "jobs by fact (task jobs have no schedule the sensor can see, so they open no risk):\n"
            "  unlisted: task:ok-task  program=none; schedule=unseen\n"
            "projects by fact:\n"
            "  unread: alpha  last_ref_move=none; read=0; skipped=3\n"
            "skipped:\n"
            "  launchd bad.plist: is not a readable property list\n"
            "  launchd bad2.plist: is not a readable property list\n"
            "  project alpha: ~/code/missing: path is missing\n"
            "  project alpha: ~/code/missing: path is missing\n"
            "  project alpha: ~/code/other: path is missing\n"
            "would add 2 observations, 0 risks, 0 questions\n"
            "  observation schedule task:ok-task unlisted\n"
            "  observation activity alpha unread\n"), "the report is the bytes origin/main's survey printed: a skip repeated by the data is repeated in the report")

    def test_agent_skips_are_reported_once_whether_schedule_liveness_or_both_read_the_folder(self):
        for sensors, count in (("schedule,liveness", 1), ("liveness", 1), ("schedule", 1), ("activity,liveness", 1)):
            world = self.world()
            (world.agents / "bad.plist").write_text("not a plist")
            out = self.survey_ok(world, "--sensors", sensors, "--dry-run")
            self.assertEqual(out.count("launchd bad.plist: is not a readable property list"), count, f"--sensors {sensors}\n{out}")


class LivenessTests(Case):
    def jobs(self, *specs, quiet=None, components=None, listing=None, projects=PLAIN_PROJECTS):
        keys = [f"launchd:{label}" for label, _ in specs]
        world = self.world(projects=projects, systems=systems_text(*(components or [("nightly", keys, quiet)])))
        for label, plist in specs:
            if plist is not None:
                write_plist(world.agents, f"{label}.plist", label, **plist)
        world.listing = None
        if listing is not None:
            world.listing = world.root / "launchctl.txt"
            world.listing.write_text(listing)
        return world

    def logs(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        return folder

    def run_live(self, world, *extra, today=None):
        flags = list(LIVE) + (["--launchd-list", str(world.listing)] if world.listing else [])
        code, out, err = world.survey(*flags, *extra, today=today)
        self.assertEqual(code, 0, f"the survey succeeds\n{out}{err}")
        return out

    def rows(self, world):
        found = {}
        for line in world.read("observations.csv").splitlines()[1:]:
            _, sensor, subject, rest = line.split(",", 3)
            if sensor == "liveness":
                found[subject] = rest
        return found

    def test_each_fact_follows_the_table_in_order(self):
        folder = self.logs()
        aged = lambda name, days: {"StandardOutPath": touch(folder / name, days)}
        cases = {
            "running-bad": ({}, ("123", "78"), "ok", "exit=78; running=yes; loaded=yes; last_output=none"),
            "stopped-bad": ({}, ("-", "78"), "failing", "exit=78; running=no; loaded=yes; last_output=none"),
            "killed": ({}, ("-", "-9"), "ok", "exit=-9; running=no; loaded=yes; last_output=none"),
            "terminated": ({}, ("-", "-15"), "ok", "exit=-15; running=no; loaded=yes; last_output=none"),
            "failed-once": ({}, ("-", "1"), "failing", "exit=1; running=no; loaded=yes; last_output=none"),
            "killed-and-quiet": ({"StandardOutPath": touch(folder / "kq", 30)}, ("-", "-9"), "quiet", "exit=-9; running=no; loaded=yes; last_output=2026-10-29"),
            "stopped-clean": ({}, ("-", "0"), "ok", "exit=0; running=no; loaded=yes; last_output=none"),
            "absent": ({}, None, "not-loaded", "exit=none; running=no; loaded=no; last_output=none"),
            "no-log-never-quiet": ({}, ("-", "0"), "ok", "exit=0; running=no; loaded=yes; last_output=none"),
            "old-log": (aged("old", 8), ("-", "0"), "quiet", "exit=0; running=no; loaded=yes; last_output=2026-11-20"),
            "edge-log": (aged("edge", 7), ("-", "0"), "ok", "exit=0; running=no; loaded=yes; last_output=2026-11-21"),
            "failing-beats-quiet": (aged("fq", 30), ("-", "1"), "failing", "exit=1; running=no; loaded=yes; last_output=2026-10-29"),
            "running-old-log": (aged("rq", 30), ("55", "1"), "quiet", "exit=1; running=yes; loaded=yes; last_output=2026-10-29"),
            "not-loaded-beats-quiet": (aged("nq", 30), None, "not-loaded", "exit=none; running=no; loaded=no; last_output=2026-10-29"),
        }
        components = [(name, [f"launchd:com.example.{name}"], 7) for name in cases]
        specs = [(f"com.example.{name}", plist) for name, (plist, _, _, _) in cases.items()]
        listed = [(row[0], row[1], f"com.example.{name}") for name, (_, row, _, _) in cases.items() if row]
        world = self.jobs(*specs, components=components, listing=launchctl_list(*listed))
        self.run_live(world)
        got = self.rows(world)
        for name, (_, _, fact, detail) in cases.items():
            self.assertEqual(got[f"launchd:com.example.{name}"], f"{fact},{detail}", f"{name}: fact and detail follow the table")
        self.assertCheckClean(world, "after the liveness survey")

    def test_without_a_list_the_log_decides_and_no_log_is_unread(self):
        folder = self.logs()
        world = self.jobs(("com.example.logged", {"StandardErrorPath": touch(folder / "e", 1)}),
                          ("com.example.bare", {}), ("com.example.stale", {"StandardOutPath": touch(folder / "s", 20)}),
                          components=[("a", ["launchd:com.example.logged", "launchd:com.example.bare"], None),
                                      ("b", ["launchd:com.example.stale"], 5)])
        self.run_live(world)
        self.assertEqual(self.rows(world), {
            "launchd:com.example.bare": "unread,exit=none; running=unread; loaded=unread; last_output=none",
            "launchd:com.example.logged": "ok,exit=none; running=unread; loaded=unread; last_output=2026-11-27",
            "launchd:com.example.stale": "quiet,exit=none; running=unread; loaded=unread; last_output=2026-11-08"},
            "no list: loaded, running and exit are unread, a log time can make a job ok or quiet, and nothing else can")

    def test_a_claimed_job_with_no_plist_is_judged_by_the_list_alone(self):
        for listing, expected in ((launchctl_list(("-", "0", "com.example.nope")), "ok,exit=0; running=no; loaded=yes; last_output=none"),
                                  (launchctl_list(("-", "3", "com.example.nope")), "failing,exit=3; running=no; loaded=yes; last_output=none"),
                                  (launchctl_list(), "unread,exit=none; running=unread; loaded=unread; last_output=none"),
                                  (None, "unread,exit=none; running=unread; loaded=unread; last_output=none")):
            world = self.jobs(("com.example.nope", None), listing=listing)
            self.run_live(world)
            self.assertEqual(self.rows(world), {"launchd:com.example.nope": expected}, f"a job with no plist and list {listing!r}")

    def test_a_job_missing_from_the_list_is_not_loaded_only_when_its_plist_is_in_the_folder(self):
        world = self.jobs(("com.example.agent", {}), ("com.example.daemon", None), ("com.example.other", {}),
                          listing=launchctl_list(("-", "0", "com.example.other")),
                          components=[("a", ["launchd:com.example.agent", "launchd:com.example.daemon", "launchd:com.example.other"], None)])
        self.run_live(world)
        self.assertEqual({key: value.split(",")[0] for key, value in self.rows(world).items()},
                         {"launchd:com.example.agent": "not-loaded", "launchd:com.example.daemon": "unread",
                          "launchd:com.example.other": "ok"},
                         "a plist in the folder and no line in the list is not loaded; no plist and no line cannot be told, so it is unread")
        self.assertEqual(world.read("risks.csv").count("job-stopped"), 0, "the rubric here has no job-stopped row, so no risk opens")

    def test_only_claimed_launchd_and_runner_jobs_are_judged(self):
        runner = "actions.runner.acme.box"
        world = self.world(projects=PLAIN_PROJECTS, systems=systems_text(
            ("one", ["launchd:com.example.claimed", f"runner:{runner}", "task:weekly"], None)) + "ignore: [\"launchd:com.example.ignored\"]\n")
        write_plist(world.agents, "a.plist", "com.example.claimed")
        write_plist(world.agents, "b.plist", "com.example.ignored")
        write_plist(world.agents, "c.plist", "com.example.stray")
        write_plist(world.agents, "d.plist", runner)
        write_task(world.tasks, "weekly")
        listing = world.root / "list.txt"
        listing.write_text(launchctl_list(("-", "0", "com.example.claimed"), ("-", "0", runner), ("-", "9", "com.example.stray")))
        code, out, err = world.survey("--sensors", "schedule,liveness", "--launchd-list", str(listing))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(sorted(self.rows(world)), [f"launchd:com.example.claimed", f"runner:{runner}"],
                         "an unlisted job, an ignored job and a task get no liveness row")
        self.assertEqual(self.rows(world)[f"runner:{runner}"][:2], "ok", "a runner job is judged like a launchd job")

    def test_the_newest_log_time_wins_and_unusable_log_paths_read_as_none(self):
        folder = self.logs()
        real = touch(folder / "real.log", 2)
        link = folder / "link.log"
        link.symlink_to(real)
        os.utime(link, (0, 0), follow_symlinks=False) if os.utime in os.supports_follow_symlinks else None
        future = touch(folder / "future.log", -5)
        (folder / "dir.log").mkdir()
        specs = [
            ("com.example.both", {"StandardOutPath": touch(folder / "o.log", 6), "StandardErrorPath": touch(folder / "e.log", 3)}),
            ("com.example.link", {"StandardOutPath": str(link)}),
            ("com.example.future", {"StandardOutPath": future}),
            ("com.example.dir", {"StandardOutPath": str(folder / "dir.log")}),
            ("com.example.relative", {"StandardOutPath": "real.log"}),
            ("com.example.missing", {"StandardOutPath": str(folder / "nothing.log"), "StandardErrorPath": 7}),
        ]
        world = self.jobs(*specs)
        self.run_live(world)
        got = self.rows(world)
        self.assertTrue(got["launchd:com.example.both"].endswith("last_output=2026-11-25"), "the newer of the two files, as a UTC date")
        for name in ("link", "future", "dir", "relative", "missing"):
            self.assertTrue(got[f"launchd:com.example.{name}"].endswith("last_output=none"),
                            f"{name}: a symlink, a time after tomorrow, a folder, a relative path and a missing file all read as none")
        self.assertIsNone(arch.newest_output(("/tmp/a\x00b", "/tmp/\udcff/x"), TODAY), "a path the system cannot take reads as none, not as an error")

    def test_lines_for_unclaimed_labels_and_plist_secrets_leave_no_trace(self):
        folder = self.logs()
        secret_dir = folder / "CANARY-logdir"
        world = self.jobs(("com.example.mine", {"StandardOutPath": touch(secret_dir / "out.log", 1),
                                                "EnvironmentVariables": {"TOKEN": "CANARY-env"}, "ProgramArguments": ["/bin/run", "--key=CANARY-arg"]}),
                          listing=launchctl_list(("-", "0", "com.example.mine"), ("77", "5", "com.CANARY.other"),
                                                 ("-", "0", "com.apple.CANARY-vendor")) + "garbage CANARY line\n\t\t\n")
        seen = []
        for extra in (("--dry-run",), ()):
            code, out, err = world.survey(*LIVE, "--launchd-list", str(world.listing), *extra)
            self.assertEqual(code, 0, out + err)
            seen += [out, err]
        seen += [(world.books / name).read_text() for name in BOOK_FILES]
        for text in seen:
            self.assertNotIn("CANARY", text, "no unclaimed label, no log folder name and no plist secret reaches output or a file")
        self.assertIn("last_output=2026-11-27", world.read("observations.csv"), "the claimed job's log time was read")

    def test_the_list_reader_keeps_only_well_formed_lines_for_claimed_labels(self):
        label = "com.example.one"
        junk = ("\t".join(["PID", "Status", "Label"]) + "\n", f"1\t0\t{label}\textra\n", f"x\t0\t{label}\n", f"-\tzz\t{label}\n",
                f"-\t{'9' * 5000}\t{label}\n", f"-\t0\t{label}\r\n", f"{'1' * 5000}\t0\t{label}\n", f"\u2028-\t0\t{label}\n",
                f"-\t0\t{label} \n", "\t\t\n", "\n", "non-ascii é\tx\ty\n", "\xff\xfe\n")
        for lines, expected in (
                (junk, "not-loaded"),
                (junk + (f"-\t5\t{label}\n", f"-\t0\t{label}\n"), "failing"),
                ((junk[0], f"-\t0\t{label}\n", f"-\t5\t{label}\n"), "ok")):
            world = self.jobs((label, {}), listing="".join(lines))
            self.run_live(world)
            self.assertEqual(self.rows(world)[f"launchd:{label}"].split(",")[0], expected,
                             "a malformed line is ignored, and when a label repeats the first well-formed line wins")

    def test_a_bad_list_file_or_flag_combination_exits_two_and_writes_nothing(self):
        world = self.jobs(("com.example.one", {}))
        before = world.snapshot()
        real = world.root / "list.txt"
        real.write_text(launchctl_list())
        link = world.root / "link.txt"
        link.symlink_to(real)
        big = world.root / "big.txt"
        big.write_bytes(b"x" * 1_000_001)
        empty = world.root / "empty.txt"
        empty.write_text("")
        headless = world.root / "headless.txt"
        headless.write_text("-\t0\tcom.example.one\n")
        for flags, why in ((LIVE + ("--launchd-list", str(world.root / "none.txt")), "a missing file"),
                           (LIVE + ("--launchd-list", str(link)), "a symlink"),
                           (LIVE + ("--launchd-list", str(big)), "a file over 1 MB"),
                           (LIVE + ("--launchd-list", str(world.root)), "a folder"),
                           (LIVE + ("--launchd-list", str(empty)), "an empty file, which would read every job as not loaded"),
                           (LIVE + ("--launchd-list", str(headless)), "a file without launchctl's header line"),
                           (("--launchd-list", str(real)), "the list with liveness off")):
            code, out, err = world.survey(*flags)
            self.assertEqual((code, out), (2, ""), f"{why} is refused\n{err}")
            self.assertIn("--launchd-list", err, f"{why}: the message names the flag")
            self.assertEqual(world.snapshot(), before, f"{why}: nothing was written")

    def test_a_job_no_component_claims_any_more_is_gone_and_a_returning_job_gets_its_fact(self):
        world = self.jobs(("com.example.one", {}), ("com.example.two", {}), listing=launchctl_list(("-", "0", "com.example.one"), ("-", "0", "com.example.two")))
        self.run_live(world)
        (world.books / "systems.yaml").write_text(systems_text(("nightly", ["launchd:com.example.one"], None)))
        self.run_live(world)
        self.assertEqual(self.rows(world)["launchd:com.example.two"], "gone,not found", "the dropped claim is swept")
        settled = world.snapshot()
        self.run_live(world)
        self.assertEqual(world.snapshot(), settled, "and swept once")
        (world.books / "systems.yaml").write_text(systems_text(("nightly", ["launchd:com.example.one", "launchd:com.example.two"], None)))
        self.run_live(world)
        lines = [line for line in world.read("observations.csv").splitlines() if "liveness,launchd:com.example.two" in line]
        self.assertEqual([line.split(",")[3] for line in lines], ["ok", "gone", "ok"], "a job that is claimed again gets a new row")
        self.assertCheckClean(world, "after gone and back")

    def test_a_liveness_row_changes_only_when_the_fact_does(self):
        folder = self.logs()
        world = self.jobs(("com.example.one", {"StandardOutPath": touch(folder / "o", 1)}),
                          listing=launchctl_list(("-", "0", "com.example.one")))
        self.run_live(world)
        first = world.snapshot()
        touch(folder / "o", 0)
        self.run_live(world)
        self.assertEqual(world.snapshot(), first, "a changed detail adds no row")
        world.listing.write_text(launchctl_list(("-", "2", "com.example.one")))
        self.run_live(world)
        self.assertEqual(self.rows(world)["launchd:com.example.one"].split(",")[0], "failing")
        self.assertEqual(world.read("observations.csv").count("liveness,launchd:com.example.one"), 2, "a new fact adds one row")

    def test_summary_counts_the_liveness_facts_and_has_a_null_heartbeat_without_one(self):
        import json
        world = self.jobs(("com.example.one", {}), ("com.example.two", {}),
                          listing=launchctl_list(("-", "4", "com.example.one"), ("-", "0", "com.example.two")))
        self.run_live(world)
        block = json.loads(world.summary("--json")[1])["observations"]
        self.assertEqual(block["counts"]["liveness"], {"ok": 1, "failing": 1, "not-loaded": 0, "quiet": 0, "unread": 0, "gone": 0, "ran": 0},
                         "counts by liveness fact")
        self.assertIsNone(block["heartbeat"], "no heartbeat row, no date")
        self.assertIn("liveness ok 1, failing 1, not-loaded 0, quiet 0, unread 0, gone 0, ran 0; pins sha 0, floating 0, locked 0, unlocked 0, none 0, unread 0, gone 0; context-audit ok 0, due 0, unread 0, gone 0; heartbeat none\n", world.summary()[1],
                      "the text line follows")

    RUBRIC_WITH_JOBS = RUBRIC + "job-failing,3,2,2,a job's last run failed\njob-stopped,4,2,3,a job is not loaded or has gone quiet\n"

    def risk_rows(self, world):
        return [line for line in world.read("risks.csv").splitlines()[1:]]

    def test_failing_not_loaded_and_quiet_each_open_one_risk_when_the_rubric_has_the_mode(self):
        folder = self.logs()
        for label, listing, plist, quiet, mode, scores in (
                ("failing", ("-", "2"), {}, None, "job-failing", "3,2,2"),
                ("not-loaded", None, {}, None, "job-stopped", "4,2,3"),
                ("quiet", ("-", "0"), {"StandardOutPath": touch(folder / "q", 40)}, 5, "job-stopped", "4,2,3")):
            world = self.jobs(("com.example.one", plist), quiet=quiet, listing=launchctl_list(*([listing + ("com.example.one",)] if listing else [])))
            (world.books / "rubric.csv").write_text(self.RUBRIC_WITH_JOBS)
            self.run_live(world)
            self.assertEqual(self.risk_rows(world), [
                f"A1,2026-11-28,observe,nightly,{mode},,,,survey 2026-11-28: launchd:com.example.one is {label},,",
                f"A1,2026-11-28,open,,,{scores},,,"], f"{label}: one risk of two rows, with the rubric's scores and evidence naming the job and fact")
            self.assertCheckClean(world, label)
            settled = world.snapshot()
            self.run_live(world)
            self.assertEqual(world.snapshot(), settled, f"{label}: a rerun opens nothing")

    def test_a_mode_the_rubric_lacks_writes_the_observation_and_opens_no_risk(self):
        for rubric in (RUBRIC, RUBRIC + "job-stopped,4,2,3,x\n"):
            world = self.jobs(("com.example.one", {}), listing=launchctl_list(("-", "2", "com.example.one")))
            (world.books / "rubric.csv").write_text(rubric)
            self.run_live(world)
            self.assertIn("liveness,launchd:com.example.one,failing,", world.read("observations.csv"), "the fact is recorded")
            self.assertEqual(self.risk_rows(world), [], "but job-failing has no rubric row, so no risk and no error")
            self.assertCheckClean(world, "without the rubric row")

    def test_one_risk_per_component_and_mode_whatever_the_number_of_jobs_or_their_facts(self):
        listing = launchctl_list(("-", "2", "com.example.a"), ("-", "3", "com.example.b"), ("-", "0", "com.example.d"))
        world = self.jobs(("com.example.a", {}), ("com.example.b", {}), ("com.example.c", {}), ("com.example.d", {}), ("com.example.e", {}),
                          components=[("first", ["launchd:com.example.a", "launchd:com.example.b", "launchd:com.example.c", "launchd:com.example.e"], None),
                                      ("second", ["launchd:com.example.d"], None)], listing=listing)
        (world.books / "rubric.csv").write_text(self.RUBRIC_WITH_JOBS)
        self.run_live(world)
        self.assertEqual([line.split(",")[3:5] for line in self.risk_rows(world) if ",observe," in line],
                         [["first", "job-failing"], ["first", "job-stopped"]],
                         "two failing jobs and two not-loaded jobs in one component open one risk per mode, and a healthy component opens none")
        self.assertCheckClean(world, "after two modes")

    def test_a_risk_once_opened_is_not_opened_again_when_a_job_recovers_and_fails_again(self):
        world = self.jobs(("com.example.one", {}), listing=launchctl_list(("-", "2", "com.example.one")))
        (world.books / "rubric.csv").write_text(self.RUBRIC_WITH_JOBS)
        for status in ("2", "0", "5"):
            world.listing.write_text(launchctl_list(("-", status, "com.example.one")))
            self.run_live(world)
        self.assertEqual(world.read("risks.csv").count(",observe,"), 1, "any state of a risk for the component and mode blocks a second")
        self.assertEqual([line.split(",")[3] for line in world.read("observations.csv").splitlines() if "liveness" in line], ["failing", "ok", "failing"])

    def heartbeats(self, world):
        return [line for line in world.read("observations.csv").splitlines() if ",liveness,survey," in line]

    def test_a_heartbeat_row_is_added_once_per_utc_day_and_only_when_asked(self):
        world = self.jobs(("com.example.one", {}), ("com.example.two", {}), listing=launchctl_list(("-", "0", "com.example.one")))
        before = world.snapshot()
        self.run_live(world)
        self.assertEqual(self.heartbeats(world), [], "without --heartbeat no heartbeat row is ever written")
        self.run_live(world, "--heartbeat")
        self.assertEqual(self.heartbeats(world), ["2026-11-28,liveness,survey,ran,jobs=2; list=yes"], "the first survey of the day with the flag adds one")
        settled = world.snapshot()
        self.run_live(world, "--heartbeat")
        self.assertEqual(world.snapshot(), settled, "a second survey on the same UTC day adds no row")
        self.run_live(world, "--heartbeat", today=TODAY + datetime.timedelta(days=1))
        self.assertEqual(self.heartbeats(world), ["2026-11-28,liveness,survey,ran,jobs=2; list=yes", "2026-11-29,liveness,survey,ran,jobs=2; list=yes"],
                         "the first survey of the next day adds exactly one, though no job changed")
        self.run_live(world, "--heartbeat", today=TODAY + datetime.timedelta(days=1))
        self.assertEqual(len(self.heartbeats(world)), 2, "and its rerun adds none")
        self.assertCheckClean(world, "after three days of heartbeats")
        self.assertNotEqual(world.snapshot(), before)

    def test_a_heartbeat_without_a_list_says_so_and_a_dry_run_counts_it_without_writing(self):
        world = self.jobs(("com.example.one", {}))
        before = world.snapshot()
        out = self.run_live(world, "--heartbeat", "--dry-run")
        self.assertIn("observation liveness survey ran", out, "the report names the row")
        self.assertRegex(out, r"(?m)^would add 2 observations, 0 risks, 0 questions$", "and counts it among the rows it would add")
        self.assertEqual(world.snapshot(), before, "a dry run writes nothing")
        self.run_live(world, "--heartbeat")
        self.assertEqual(self.heartbeats(world), ["2026-11-28,liveness,survey,ran,jobs=1; list=no"])

    def test_the_heartbeat_is_never_swept_and_a_heartbeat_row_dated_tomorrow_blocks_today(self):
        world = self.jobs(("com.example.one", {}))
        self.run_live(world, "--heartbeat")
        (world.books / "systems.yaml").write_text(SYSTEMS_EMPTY)
        self.run_live(world, "--heartbeat", today=TODAY + datetime.timedelta(days=1))
        self.run_live(world, today=TODAY + datetime.timedelta(days=2))
        self.survey_ok(world)
        self.assertEqual([line.split(",")[3] for line in self.heartbeats(world)], ["ran", "ran"], "the survey key never gets gone")
        self.assertEqual(self.rows(world)["launchd:com.example.one"], "gone,not found", "though the job key does")
        world = self.jobs(("com.example.one", {}))
        self.run_live(world, "--heartbeat", today=TODAY + datetime.timedelta(days=1))
        self.run_live(world, "--heartbeat")
        self.assertEqual(len(self.heartbeats(world)), 1, "a latest row dated after today means today already has one")

    def test_a_heartbeat_needs_the_liveness_sensor(self):
        world = self.jobs(("com.example.one", {}))
        before = world.snapshot()
        code, out, err = world.survey("--heartbeat")
        self.assertEqual((code, out), (2, ""), err)
        self.assertIn("--heartbeat needs the liveness sensor", err, "the message says what to add")
        self.assertEqual(world.snapshot(), before, "nothing was written")

    def test_summary_reports_the_date_of_the_latest_heartbeat(self):
        import json
        world = self.jobs(("com.example.one", {}), listing=launchctl_list(("-", "0", "com.example.one")))
        self.run_live(world, "--heartbeat", today=TODAY - datetime.timedelta(days=3))
        self.run_live(world, "--heartbeat", today=TODAY - datetime.timedelta(days=1))
        block = json.loads(world.summary("--json")[1])["observations"]
        self.assertEqual(block["heartbeat"], "2026-11-27", "the date of the latest (liveness, survey) row")
        self.assertEqual(block["counts"]["liveness"]["ran"], 1, "the latest row per key is counted once")
        self.assertIn("; heartbeat 2026-11-27\n", world.summary()[1], "the text line follows")

    def test_the_survey_report_has_a_liveness_section_only_when_the_sensor_ran(self):
        world = self.jobs(("com.example.one", {}), listing=launchctl_list(("-", "4", "com.example.one")))
        out = self.run_live(world)
        self.assertIn("liveness by fact:\n  failing: launchd:com.example.one  exit=4; running=no; loaded=yes; last_output=none\n", out,
                      "the report lists each job under its fact")
        self.assertRegex(out, r"(?m)^added 1 observations, 0 risks, 0 questions$", "the counts line keeps its shape")
        self.assertTrue(out.startswith("survey 2026-11-28, window 30 days\n"), "and so does the first line")


PINS = ("--sensors", "pins")
SHA40 = "a" * 40
DIGEST = "sha256:" + "b" * 64
PINS_RUBRIC = RUBRIC + "floating-action,3,3,3,a third-party action can change under us\nunlocked-deps,2,3,3,a dependency can change under us\n"


def workflow(*uses):
    return "name: ci\non: push\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n" + "".join(f"      - uses: {use}\n" for use in uses)


def put(root, relative, text="", binary=False):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.write_bytes if binary else path.write_text)(text)
    return path


def pins_repo(world, name, branch="main", default="main", origin=None):
    root = world.home / "code" / name
    plain_repo(root, origin or f"https://github.com/acme/{name}")
    put(root, ".git/HEAD", f"ref: refs/heads/{branch}\n")
    if default:
        put(root, ".git/refs/remotes/origin/HEAD", f"ref: refs/remotes/origin/{default}\n")
    return root


def projects_of(*specs):
    return "version: 1\nprojects:\n" + "".join(f"  {pid}:\n    state: active\n    paths: [{', '.join(paths)}]\n" for pid, *paths in specs)


class PinsTests(Case):
    def pinned(self, projects=None, rubric=PINS_RUBRIC):
        world = self.world(projects=projects or projects_of(("alpha", "~/code/alpha")))
        (world.books / "rubric.csv").write_text(rubric)
        return world

    def rows(self, world):
        found = {}
        if not (world.books / "observations.csv").exists():
            return found
        for line in world.read("observations.csv").splitlines()[1:]:
            _, sensor, subject, fact, detail = line.split(",", 4)
            if sensor == "pins":
                found[subject] = (fact, detail)
        return found

    def run_pins(self, world, *extra):
        return self.survey_ok(world, *PINS, *extra)

    def fleet(self, cases, halves):
        world = self.pinned(projects_of(*[(name, f"~/code/{name}") for name in cases]))
        for name, files in cases.items():
            root = pins_repo(world, name)
            for relative, text in files.items():
                put(root, relative, text)
        self.run_pins(world)
        got = self.rows(world)
        for name, (fact, detail) in halves.items():
            self.assertEqual(got[name], (fact, detail), f"{name}: fact and detail follow the rules")
        self.assertCheckClean(world, "after the pins survey")
        return world

    def test_each_actions_fact_follows_the_rules(self):
        flow = lambda *uses: {".github/workflows/ci.yml": workflow(*uses)}
        cases = {
            "pinned": flow(f"acme/tool@{SHA40}", f"docker://img@{DIGEST}"),
            "tagged": flow(f"acme/tool@{SHA40}", "other/tool@v2"),
            "branched": flow("other/tool@main"),
            "noref": flow("other/tool"),
            "dockertag": flow("docker://img:1.2"),
            "firstparty": flow("actions/checkout@v4", "github/codeql-action/init@v3", "Actions/setup-node@v4"),
            "firstbranch": flow("actions/checkout@main"),
            "firstmixed": flow("actions/checkout@v4", f"acme/tool@{SHA40}"),
            "localonly": flow("./local-action", "./.github/actions/x"),
            "nouses": {".github/workflows/ci.yml": "name: ci\non: push\njobs: {}\n"},
            "noworkflows": {"README.md": "hi\n"},
            "quoted": flow(f"'acme/tool@{SHA40}' # v4.1", f'"other/tool@v1" # pinned?'),
            "short": flow("acme/tool@" + "a" * 39, "acme/tool@" + "1" * 41),
            "yamlext": {".github/workflows/a.yaml": workflow("o/t@v1"), ".github/workflows/b.yml": workflow(f"o/t@{SHA40}"),
                        ".github/workflows/c.txt": workflow("o/t@v9")},
            "digests": flow(f"docker://img@sha256:{'c' * 64}", f"docker://img@sha384:{'d' * 96}", f"docker://img@sha512:{'e' * 128}"),
            "shortdigest": flow(f"docker://img@sha384:{'d' * 64}"),
            "wrongalgo": flow(f"docker://img@sha512:{'e' * 96}"),
            "reusable": flow(f"o/r/.github/workflows/x.yml@{SHA40}"),
            "barekey": {".github/workflows/ci.yml": "jobs:\n  a:\n    uses: o/r/.github/workflows/x.yml@v1\n"},
        }
        halves = {
            "pinned:actions": ("sha", "sha=2; tag=0; branch=0; first_party_tag=0; files=1"),
            "tagged:actions": ("floating", "sha=1; tag=1; branch=0; first_party_tag=0; files=1"),
            "branched:actions": ("floating", "sha=0; tag=0; branch=1; first_party_tag=0; files=1"),
            "noref:actions": ("floating", "sha=0; tag=0; branch=1; first_party_tag=0; files=1"),
            "dockertag:actions": ("floating", "sha=0; tag=1; branch=0; first_party_tag=0; files=1"),
            "firstparty:actions": ("sha", "sha=0; tag=0; branch=0; first_party_tag=3; files=1"),
            "firstbranch:actions": ("floating", "sha=0; tag=0; branch=1; first_party_tag=0; files=1"),
            "firstmixed:actions": ("sha", "sha=1; tag=0; branch=0; first_party_tag=1; files=1"),
            "localonly:actions": ("none", "sha=0; tag=0; branch=0; first_party_tag=0; files=1"),
            "nouses:actions": ("none", "sha=0; tag=0; branch=0; first_party_tag=0; files=1"),
            "noworkflows:actions": ("none", "sha=0; tag=0; branch=0; first_party_tag=0; files=0"),
            "quoted:actions": ("floating", "sha=1; tag=1; branch=0; first_party_tag=0; files=1"),
            "short:actions": ("floating", "sha=0; tag=1; branch=1; first_party_tag=0; files=1"),
            "yamlext:actions": ("floating", "sha=1; tag=1; branch=0; first_party_tag=0; files=2"),
            "digests:actions": ("sha", "sha=3; tag=0; branch=0; first_party_tag=0; files=1"),
            "shortdigest:actions": ("floating", "sha=0; tag=1; branch=0; first_party_tag=0; files=1"),
            "wrongalgo:actions": ("floating", "sha=0; tag=1; branch=0; first_party_tag=0; files=1"),
            "reusable:actions": ("sha", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
            "barekey:actions": ("floating", "sha=0; tag=1; branch=0; first_party_tag=0; files=1"),
        }
        self.fleet(cases, halves)

    def test_the_uses_scan_reads_flow_steps_and_quoted_keys_and_skips_block_scalars(self):
        steps = lambda *lines: {".github/workflows/ci.yml": "jobs:\n  a:\n    steps:\n" + "".join(f"      {line}\n" for line in lines)}
        cases = {
            "flow": steps("- { uses: evil/act@main, with: { a: b } }"),
            "flowsha": steps(f"- {{ uses: acme/tool@{SHA40}, with: {{ ref: main, uses: x/y@main }} }}"),
            "flowquoted": steps("- { 'uses': \"evil/act@v1\", name: x }"),
            "flowother": steps("- { name: x, run: echo }"),
            "flowopen": steps("- { name: x,", "  run: y }"),
            "flowlong": steps("- { name: " + "x" * 5000 + " }"),
            "dquotedkey": steps('- "uses": evil/act@main'),
            "squotedkey": steps("- 'uses': evil/act@main"),
            "runblock": steps(f"- uses: acme/tool@{SHA40}", "- run: |", "    cat <<X", "    uses: someone/thing@main", "    X"),
            "runfolded": steps(f"- uses: acme/tool@{SHA40}", "- run: >-", "    uses: someone/thing@main", "  name: after"),
            "runkeepindent": steps(f"- uses: acme/tool@{SHA40}", "- run: |2+  # why", "      uses: someone/thing@main", "", "      uses: other/thing@v1"),
            "siblingafterblock": steps("- name: x", "  run: |", "    uses: bad/act@main", f"  uses: acme/tool@{SHA40}"),
            "afterblockfloating": steps("- run: |", "    echo hi", "- uses: evil/act@main"),
            "scalaritem": steps(f"- uses: acme/tool@{SHA40}", "- |", "  uses: bad/act@main"),
            "usesfolded": steps(f"- uses: acme/tool@{SHA40}", "- uses: >-", "    evil/act@main"),
            "usesliteral": steps("- uses: |", "    evil/act@main"),
            "usesfoldedbutfloating": steps("- uses: evil/act@v1", "- uses: >-", "    other/act@main"),
        }
        halves = {
            "flow:actions": ("floating", "sha=0; tag=0; branch=1; first_party_tag=0; files=1"),
            "flowsha:actions": ("sha", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
            "flowquoted:actions": ("floating", "sha=0; tag=1; branch=0; first_party_tag=0; files=1"),
            "flowother:actions": ("none", "sha=0; tag=0; branch=0; first_party_tag=0; files=1"),
            "flowopen:actions": ("unread", "sha=0; tag=0; branch=0; first_party_tag=0; files=1"),
            "flowlong:actions": ("unread", "sha=0; tag=0; branch=0; first_party_tag=0; files=1"),
            "dquotedkey:actions": ("floating", "sha=0; tag=0; branch=1; first_party_tag=0; files=1"),
            "squotedkey:actions": ("floating", "sha=0; tag=0; branch=1; first_party_tag=0; files=1"),
            "runblock:actions": ("sha", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
            "runfolded:actions": ("sha", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
            "runkeepindent:actions": ("sha", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
            "siblingafterblock:actions": ("sha", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
            "afterblockfloating:actions": ("floating", "sha=0; tag=0; branch=1; first_party_tag=0; files=1"),
            "scalaritem:actions": ("sha", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
            "usesfolded:actions": ("unread", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
            "usesliteral:actions": ("unread", "sha=0; tag=0; branch=0; first_party_tag=0; files=1"),
            "usesfoldedbutfloating:actions": ("floating", "sha=0; tag=1; branch=0; first_party_tag=0; files=1"),
        }
        world = self.fleet(cases, halves)
        out = self.run_pins(world)
        self.assertIn("uses entries that could not be read", out, "an unreadable value is counted, not quoted")
        self.assertNotIn("evil/act", out, "no text from a file reaches the report")

    def test_a_workflow_line_built_to_be_slow_is_scanned_in_linear_time(self):
        hostile = {"dashes": "- " * 500_000, "spaces": "uses" + " " * 1_000_000 + "x", "open flow": "- {" + " " * 1_000_000,
                   "nested flow": "- {" + "{" * 1_000_000, "colons": "a:" * 500_000, "quotes": "'" * 1_000_000 + ":"}
        for name, text in hostile.items():
            started = time.monotonic()
            arch.workflow_uses(text)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 3, f"a 1 MB workflow line of {name} took {elapsed:.1f}s")

    def test_each_deps_fact_follows_the_rules(self):
        node = lambda deps='{"a": "^1"}', key="dependencies": f'{{"name": "x", "{key}": {deps}}}'
        cases = {
            "nodelocked": {"package.json": node(), "package-lock.json": "{}"},
            "pnpmlocked": {"package.json": node(key="devDependencies"), "pnpm-lock.yaml": ""},
            "yarnlocked": {"package.json": node(), "yarn.lock": ""},
            "bunlocked": {"package.json": node(), "bun.lock": ""},
            "nodeopen": {"package.json": node()},
            "nodeempty": {"package.json": node("{}")},
            "nodenodeps": {"package.json": '{"name": "x"}'},
            "nodewrongkind": {"package.json": node(), "uv.lock": ""},
            "nodebroken": {"package.json": "{not json"},
            "uvlocked": {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["a>=1"]\n', "uv.lock": ""},
            "poetrylocked": {"pyproject.toml": '[tool.poetry.dependencies]\npython = "^3.10"\nrequests = "^2"\n', "poetry.lock": ""},
            "pyopen": {"pyproject.toml": '[project]\nname = "x"\ndependencies = [\n  "a>=1",\n]\n'},
            "pyempty": {"pyproject.toml": '[project]\nname = "x"\ndependencies = []\n'},
            "pyemptymulti": {"pyproject.toml": '[project]\nname = "x"\ndependencies = [\n]\n'},
            "pypythononly": {"pyproject.toml": '[tool.poetry.dependencies]\npython = "^3.10"\n'},
            "pyextras": {"pyproject.toml": '[project.optional-dependencies]\ndev = ["a"]\n'},
            "pygroups": {"pyproject.toml": '[dependency-groups]\ndev = ["a"]\n'},
            "pycommented": {"pyproject.toml": '[project]\n# dependencies = ["a"]\nname = "x"\n'},
            "reqpinned": {"requirements.txt": "# deps\na==1.0\nb==2 ; python_version > '3'  # why\n-r other.txt\n"},
            "reqloose": {"requirements-dev.txt": "a==1.0\nb>=2\n"},
            "reqmarker": {"requirements.txt": 'a==1.0\npywin32; sys_platform == "win32"\n'},
            "reqmarkerpinned": {"requirements.txt": 'a==1.0; python_version >= "3"\nb===2.0\n'},
            "reqoptions": {"requirements.txt": "-r other.txt\n-e .\n--hash=sha256:abc\n-c constraints.txt\na==1 \\\n    --hash=sha256:def\n"},
            "reqonlyincludes": {"requirements.txt": "-r base.txt\n--index-url https://example.invalid/simple\n"},
            "nothing": {"README.md": "x\n"},
            "mixed": {"package.json": node(), "package-lock.json": "{}", "tools/pyproject.toml": '[project]\ndependencies = ["a"]\n'},
            "sublock": {"web/package.json": node(), "web/package-lock.json": "{}", "api/package.json": node()},
            "bunbinary": {"package.json": node(), "bun.lockb": ""},
            "shrinkwrap": {"package.json": node(), "npm-shrinkwrap.json": "{}"},
            "pdmlocked": {"pyproject.toml": '[project]\ndependencies = ["a"]\n', "pdm.lock": ""},
            "pylocked": {"pyproject.toml": '[project]\ndependencies = ["a"]\n', "pylock.toml": ""},
            "emptyextras": {"pyproject.toml": '[project.optional-dependencies]\ndev = []\ndocs = [\n]\n'},
            "emptygroups": {"pyproject.toml": '[dependency-groups]\ndev = []  # none yet\n'},
            "halfemptyextras": {"pyproject.toml": '[project.optional-dependencies]\ndev = []\ndocs = [\n  "a>=1",\n]\n'},
            "peeronly": {"package.json": node('{"react": ">=18"}', "peerDependencies")},
            "peerplusdev": {"package.json": '{"peerDependencies": {"react": "18"}, "devDependencies": {"a": "1"}}'},
            "monorepo": {"package.json": node(), "package-lock.json": "{}", "packages/ui/package.json": node()},
            "uvworkspace": {"pyproject.toml": '[tool.uv.workspace]\nmembers = ["packages/*"]\n[project]\ndependencies = ["a"]\n', "uv.lock": "",
                            "packages/a/pyproject.toml": '[project]\ndependencies = ["b"]\n'},
            "deeplock": {"package-lock.json": "{}", "a/b/c/package.json": node()},
            "wronglockabove": {"uv.lock": "", "web/package.json": node(), "web/api/pyproject.toml": '[project]\ndependencies = ["b"]\n'},
        }
        halves = {
            "nodelocked:deps": ("locked", "manifests=1; unlocked=0"),
            "pnpmlocked:deps": ("locked", "manifests=1; unlocked=0"),
            "yarnlocked:deps": ("locked", "manifests=1; unlocked=0"),
            "bunlocked:deps": ("locked", "manifests=1; unlocked=0"),
            "nodeopen:deps": ("unlocked", "manifests=1; unlocked=1"),
            "nodeempty:deps": ("none", "manifests=0; unlocked=0"),
            "nodenodeps:deps": ("none", "manifests=0; unlocked=0"),
            "nodewrongkind:deps": ("unlocked", "manifests=1; unlocked=1"),
            "nodebroken:deps": ("unread", "manifests=0; unlocked=0"),
            "uvlocked:deps": ("locked", "manifests=1; unlocked=0"),
            "poetrylocked:deps": ("locked", "manifests=1; unlocked=0"),
            "pyopen:deps": ("unlocked", "manifests=1; unlocked=1"),
            "pyempty:deps": ("none", "manifests=0; unlocked=0"),
            "pyemptymulti:deps": ("none", "manifests=0; unlocked=0"),
            "pypythononly:deps": ("none", "manifests=0; unlocked=0"),
            "pyextras:deps": ("unlocked", "manifests=1; unlocked=1"),
            "pygroups:deps": ("unlocked", "manifests=1; unlocked=1"),
            "pycommented:deps": ("none", "manifests=0; unlocked=0"),
            "reqpinned:deps": ("locked", "manifests=1; unlocked=0"),
            "reqloose:deps": ("unlocked", "manifests=1; unlocked=1"),
            "reqmarker:deps": ("unlocked", "manifests=1; unlocked=1"),
            "reqmarkerpinned:deps": ("locked", "manifests=1; unlocked=0"),
            "reqoptions:deps": ("locked", "manifests=1; unlocked=0"),
            "reqonlyincludes:deps": ("none", "manifests=0; unlocked=0"),
            "nothing:deps": ("none", "manifests=0; unlocked=0"),
            "mixed:deps": ("unlocked", "manifests=2; unlocked=1"),
            "sublock:deps": ("unlocked", "manifests=2; unlocked=1"),
            "bunbinary:deps": ("locked", "manifests=1; unlocked=0"),
            "shrinkwrap:deps": ("locked", "manifests=1; unlocked=0"),
            "pdmlocked:deps": ("locked", "manifests=1; unlocked=0"),
            "pylocked:deps": ("locked", "manifests=1; unlocked=0"),
            "emptyextras:deps": ("none", "manifests=0; unlocked=0"),
            "emptygroups:deps": ("none", "manifests=0; unlocked=0"),
            "halfemptyextras:deps": ("unlocked", "manifests=1; unlocked=1"),
            "peeronly:deps": ("none", "manifests=0; unlocked=0"),
            "peerplusdev:deps": ("unlocked", "manifests=1; unlocked=1"),
            "monorepo:deps": ("locked", "manifests=2; unlocked=0"),
            "uvworkspace:deps": ("locked", "manifests=2; unlocked=0"),
            "deeplock:deps": ("locked", "manifests=1; unlocked=0"),
            "wronglockabove:deps": ("unlocked", "manifests=2; unlocked=1"),
        }
        self.fleet(cases, halves)

    def test_a_second_survey_of_an_unchanged_tree_adds_nothing(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
        put(root, "package.json", '{"dependencies": {"a": "1"}}')
        self.run_pins(world)
        self.assertEqual(sorted(self.rows(world)), ["alpha:actions", "alpha:deps"], "one row for each half")
        settled = world.snapshot()
        self.run_pins(world)
        self.assertEqual(world.snapshot(), settled, "an unchanged tree adds no row, risk or question")
        put(root, ".github/workflows/ci.yml", workflow("o/t@v2"))
        self.run_pins(world)
        self.assertEqual(world.snapshot(), settled, "and a changed detail with the same fact adds nothing")

    def test_a_fact_that_changes_adds_one_row_and_a_return_adds_another(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
        self.run_pins(world)
        put(root, ".github/workflows/ci.yml", workflow(f"o/t@{SHA40}"))
        self.run_pins(world)
        put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
        self.run_pins(world)
        facts = [line.split(",")[3] for line in world.read("observations.csv").splitlines() if "pins,alpha:actions" in line]
        self.assertEqual(facts, ["floating", "sha", "floating"], "each change of fact is a row")
        self.assertEqual(world.read("risks.csv").count(",open,"), 1, "and the floating risk opened once")

    def test_a_clone_off_its_default_branch_adds_no_row_and_is_named_in_the_skips(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
        self.run_pins(world)
        settled = world.snapshot()
        put(root, ".git/HEAD", "ref: refs/heads/feature\n")
        put(root, ".github/workflows/ci.yml", workflow(f"o/t@{SHA40}"))
        out = self.run_pins(world)
        self.assertEqual(world.snapshot(), settled, "no new row, and the old rows are not swept to gone")
        self.assertIn("pins, project alpha: ~/code/alpha: not on its default branch, not read", out, "the skipped section says why")
        self.assertNotIn("alpha:actions", out.split("skipped:")[0], "the report lists no pins fact for it")
        put(root, ".git/HEAD", "ref: refs/heads/main\n")
        self.run_pins(world)
        self.assertEqual([line.split(",")[3] for line in world.read("observations.csv").splitlines() if "pins,alpha:actions" in line],
                         ["floating", "sha"], "back on the default branch the tree is read again")

    def test_a_clone_that_leaves_its_default_branch_during_the_scan_is_discarded(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
        put(root, "package.json", '{"dependencies": {"a": "1"}}')
        real = arch.scan_clone_pins

        def switching(path):
            found = real(path)
            put(root, ".git/HEAD", "ref: refs/heads/feature\n")
            return found

        with mock.patch.object(arch, "scan_clone_pins", switching):
            out = self.run_pins(world)
        self.assertEqual(self.rows(world), {}, "nothing from a tree that changed branch under the scan is booked")
        self.assertIn("pins, project alpha: ~/code/alpha: not on its default branch, not read", out, "and the skipped section says why")
        self.assertNotIn("alpha:actions", out.split("skipped:")[0], "the report lists no fact for it")

    def test_a_clone_whose_branch_is_unknown_or_hostile_is_not_read(self):
        cases = {
            "detached": lambda root: put(root, ".git/HEAD", SHA40 + "\n"),
            "nodefault": lambda root: (root / ".git/refs/remotes/origin/HEAD").unlink(),
            "odddefault": lambda root: put(root, ".git/refs/remotes/origin/HEAD", "ref: refs/remotes/origin/ma\x07in\n"),
            "otherremote": lambda root: put(root, ".git/refs/remotes/origin/HEAD", "ref: refs/remotes/upstream/main\n"),
            "emptyname": lambda root: put(root, ".git/refs/remotes/origin/HEAD", "ref: refs/remotes/origin/\n"),
            "linkedhead": lambda root: ((root / ".git/HEAD").unlink(), os.symlink(root / ".git/config", root / ".git/HEAD")),
            "linkedrefs": lambda root: (shutil.rmtree(root / ".git/refs"), os.symlink(root / ".github", root / ".git/refs")),
            "longname": lambda root: (put(root, ".git/refs/remotes/origin/HEAD", "ref: refs/remotes/origin/" + "m" * 300 + "\n"),
                                      put(root, ".git/HEAD", "ref: refs/heads/" + "m" * 300 + "\n")),
        }
        for name, arrange in cases.items():
            world = self.pinned(projects_of((name, f"~/code/{name}")))
            root = pins_repo(world, name)
            put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
            arrange(root)
            out = self.run_pins(world)
            self.assertEqual(self.rows(world), {}, f"{name}: no row")
            self.assertIn("not on its default branch, not read", out, f"{name}: named in the skips")

    def test_a_project_that_leaves_the_projects_file_is_gone_for_both_subjects(self):
        world = self.pinned(projects_of(("alpha", "~/code/alpha"), ("beta", "~/code/beta")))
        for name in ("alpha", "beta"):
            put(pins_repo(world, name), "package.json", '{"dependencies": {"a": "1"}}')
        self.run_pins(world)
        world.projects.write_text(projects_of(("beta", "~/code/beta")))
        self.run_pins(world)
        rows = self.rows(world)
        self.assertEqual((rows["alpha:actions"][0], rows["alpha:deps"][0], rows["beta:deps"][0]), ("gone", "gone", "unlocked"),
                         "both halves of the dropped project are gone and the other project is untouched")
        self.assertEqual(rows["alpha:actions"][1], "not found", "with the plain detail")
        settled = world.snapshot()
        self.run_pins(world)
        self.assertEqual(world.snapshot(), settled, "a rerun adds nothing")
        self.assertCheckClean(world, "after gone")

    def test_a_run_without_pins_never_sweeps_pins_rows(self):
        world = self.pinned(projects_of(("alpha", "~/code/alpha")))
        pins_repo(world, "alpha")
        self.run_pins(world)
        world.projects.write_text(projects_of(("beta", "~/code/beta")))
        before = world.read("observations.csv")
        self.survey_ok(world)
        self.assertNotIn("pins,alpha:actions,gone", world.read("observations.csv"), "a default survey does not sweep pins")
        self.assertEqual(world.read("observations.csv").count(",pins,"), before.count(",pins,"), "and adds no pins row")

    def test_several_clones_of_one_project_add_up_over_those_on_their_default_branch(self):
        world = self.pinned(projects_of(("alpha", "~/code/one", "~/code/two", "~/code/off", "~/code/gone")))
        for name, uses in (("one", "o/t@v1"), ("two", f"o/t@{SHA40}"), ("off", "o/t@main")):
            root = pins_repo(world, name, origin="https://github.com/acme/alpha")
            put(root, ".github/workflows/ci.yml", workflow(uses))
            put(root, "package.json", '{"dependencies": {"a": "1"}}')
        put(world.home / "code" / "off", ".git/HEAD", "ref: refs/heads/topic\n")
        out = self.run_pins(world)
        self.assertEqual(self.rows(world), {
            "alpha:actions": ("floating", "sha=1; tag=1; branch=0; first_party_tag=0; files=2"),
            "alpha:deps": ("unlocked", "manifests=2; unlocked=2")}, "counts are summed over the two clones on their default branch")
        self.assertIn("~/code/off: not on its default branch, not read", out, "the third is named")
        self.assertIn("~/code/gone: path is missing", out, "and so is a missing path, once, because activity is off")

    def test_a_project_with_no_clone_on_its_default_branch_gets_no_row(self):
        world = self.pinned(projects_of(("alpha", "~/code/missing"), ("beta",), ("gamma", "~/code/gamma")))
        pins_repo(world, "gamma", origin="https://github.com/other/gamma")
        out = self.run_pins(world)
        self.assertEqual(self.rows(world), {}, "no owned clone on its default branch, no row")
        self.assertIn("path is missing", out, "the cause is named")
        self.assertIn("origin is not acme's", out, "whatever it is")

    def test_activity_and_pins_name_a_missing_path_once(self):
        world = self.pinned(projects_of(("alpha", "~/code/missing")))
        out = self.survey_ok(world, "--sensors", "activity,pins")
        self.assertEqual(out.count("path is missing"), 1, "the shared gate reports once\n" + out)

    def test_a_file_that_cannot_be_read_makes_its_half_unread_unless_the_half_already_found_a_floating_one(self):
        cases = {
            "bigmanifest": {"package.json": "x" * 1_200_000},
            "bigworkflow": {".github/workflows/ci.yml": "# " + "x" * 1_200_000},
            "bigbutfloating": {".github/workflows/a.yml": workflow("o/t@v1"), ".github/workflows/b.yml": "# " + "x" * 1_200_000},
            "bigbutunlocked": {"a/package.json": '{"dependencies": {"a": "1"}}', "b/package.json": "x" * 1_200_000},
            "bigbutpinned": {".github/workflows/a.yml": workflow(f"o/t@{SHA40}"), ".github/workflows/b.yml": "# " + "x" * 1_200_000},
        }
        world = self.fleet(cases, {
            "bigmanifest:deps": ("unread", "manifests=0; unlocked=0"),
            "bigmanifest:actions": ("none", "sha=0; tag=0; branch=0; first_party_tag=0; files=0"),
            "bigworkflow:actions": ("unread", "sha=0; tag=0; branch=0; first_party_tag=0; files=0"),
            "bigbutfloating:actions": ("floating", "sha=0; tag=1; branch=0; first_party_tag=0; files=1"),
            "bigbutunlocked:deps": ("unlocked", "manifests=1; unlocked=1"),
            "bigbutpinned:actions": ("unread", "sha=1; tag=0; branch=0; first_party_tag=0; files=1"),
        })
        self.assertEqual(world.read("questions.md"), QUESTIONS, "the sensor asks nothing")

    def test_a_hostile_tree_leaves_no_clone_text_in_a_row_or_the_report_and_stays_within_the_caps(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        secret = "SECRET-TOKEN-1234"
        put(root, ".npmrc", f"//registry.example.invalid/:_authToken={secret}\n")
        put(root, ".env", f"KEY={secret}\n")
        put(root, ".github/workflows/ci.yml",
            f"env:\n  TOKEN: {secret}\njobs:\n  a:\n    steps:\n      - uses: o/t@v1; tag=99; sha=99\n"
            f"      - uses: o/t@v\x07\x1b[31m{secret}\n      - uses: '{secret}\n      - uses: o/t@v2 # {secret}\n")
        outside = put(world.root, "elsewhere/real.yml", workflow("o/t@main"))
        os.symlink(outside, root / ".github/workflows/linked.yml")
        for index in range(250):
            put(root, f"many/f{index:03d}.txt", "x\n")
        put(root, "a/b/c/package.json", '{"dependencies": {"a": "1"}}')
        put(root, "a/b/c/d/package.json", '{"dependencies": {"a": "1"}}')
        put(root, "node_modules/p/package.json", '{"dependencies": {"a": "1"}}')
        put(root, ".venv/pyproject.toml", '[project]\ndependencies = ["a"]\n')
        out = self.run_pins(world)
        observations = world.read("observations.csv")
        for text in (out, observations):
            self.assertNotIn(secret, text, "no text from a read or unread file reaches a row or the report")
            self.assertNotIn("\x07", text, "and no control character")
        self.assertEqual(self.rows(world), {
            "alpha:actions": ("floating", "sha=0; tag=1; branch=3; first_party_tag=0; files=1"),
            "alpha:deps": ("unlocked", "manifests=1; unlocked=1")},
            "each hostile uses line is one more reference and nothing else, a depth-4 manifest, node_modules and .venv are not read, and the symlinked file is not followed")
        self.assertIn("1 workflow symlinks, not followed", out, "the symlink is counted, not named")
        self.assertCheckClean(world, "after the hostile survey")

    def test_a_manifest_made_of_empty_dependency_lists_is_judged_in_linear_time(self):
        text = "[project]\n" + "dependencies=[\n]\n" * 58000
        started = time.monotonic()
        declared = arch.pyproject_declares(text)
        elapsed = time.monotonic() - started
        self.assertFalse(declared, "empty lists declare nothing")
        self.assertLess(elapsed, 5, f"986 KB of empty lists took {elapsed:.1f}s: the look-ahead must not rebuild the rest of the file per list")

    def test_a_symlinked_workflows_folder_or_github_folder_is_not_followed(self):
        world = self.pinned(projects_of(("alpha", "~/code/alpha"), ("beta", "~/code/beta")))
        outside = world.root / "elsewhere"
        put(outside, "ci.yml", workflow("o/t@v1"))
        alpha = pins_repo(world, "alpha")
        put(alpha, ".github/keep", "")
        os.symlink(outside, alpha / ".github" / "workflows")
        beta = pins_repo(world, "beta")
        os.symlink(outside.parent, beta / ".github")
        out = self.run_pins(world)
        got = self.rows(world)
        self.assertEqual((got["alpha:actions"][0], got["beta:actions"][0]), ("unread", "unread"), "a linked folder is unread, never floating")
        self.assertIn("workflows folder is not a plain readable folder", out, "and named")

    def swap_for_a_link_before_it_is_opened(self, victim, outside):
        swapped = []
        real_open, real_scandir = os.open, os.scandir

        def swap():
            if not swapped:
                swapped.append(victim)
                victim.rename(victim.with_name(victim.name + ".moved"))
                os.symlink(outside, victim)

        def opening(path, *args, **kwargs):
            if kwargs.get("dir_fd") is not None and os.fspath(path) == victim.name:
                swap()
            return real_open(path, *args, **kwargs)

        def listing(path="."):
            if not isinstance(path, int) and Path(os.fsdecode(path)) == victim:
                swap()
            return real_scandir(path)

        patches = contextlib.ExitStack()
        patches.enter_context(mock.patch.object(arch.os, "open", opening))
        patches.enter_context(mock.patch.object(arch.os, "scandir", listing))
        return patches, swapped

    def test_a_folder_swapped_for_a_symlink_after_it_was_checked_is_not_followed(self):
        for victim_parts, files in (
            ((".github", "workflows"), {".github/workflows/ci.yml": workflow(f"o/t@{SHA40}")}),
            (("pkg",), {"pkg/package.json": '{"dependencies": {"a": "1"}}', "pkg/package-lock.json": "{}"}),
            (("pkg", "inner"), {"pkg/inner/package.json": '{"dependencies": {"a": "1"}}', "pkg/inner/package-lock.json": "{}"}),
        ):
            with self.subTest(victim="/".join(victim_parts)):
                world = self.pinned()
                root = pins_repo(world, "alpha")
                for relative, text in files.items():
                    put(root, relative, text)
                outside = world.root / "elsewhere"
                put(outside, "ci.yml", workflow("evil/act@main"))
                put(outside, "package.json", '{"dependencies": {"a": "1"}}')
                patches, swapped = self.swap_for_a_link_before_it_is_opened(root.joinpath(*victim_parts), outside)
                with patches:
                    found = arch.scan_clone_pins(root)
                self.assertTrue(swapped, "the folder was swapped between the check and the open")
                self.assertEqual(found.uses["branch"], 0, "the outside workflow was not read")
                self.assertEqual(found.unlocked, 0, "the outside manifest was not read")
                half = arch.actions_fact(found) if victim_parts[0] == ".github" else arch.deps_fact(found)
                self.assertEqual(half, "unread", "the half that lost its folder is unread, not clean")

    def test_a_listing_cut_short_by_the_entry_budget_makes_its_half_unread(self):
        cases = {
            "manyworkflows": {f".github/workflows/w{index:02d}.yml": workflow(f"o/t@{SHA40}") for index in range(15)},
            "sharedbudget": {**{f".github/workflows/w{index}.yml": workflow(f"o/t@{SHA40}") for index in range(8)},
                             **{f"notes{index}.md": "x\n" for index in range(8)}},
            "undercap": {f"notes{index}.md": "x\n" for index in range(4)},
        }
        with mock.patch.object(arch, "MAX_PIN_ENTRIES", 10):
            world = self.fleet(cases, {
                "manyworkflows:actions": ("unread", "sha=10; tag=0; branch=0; first_party_tag=0; files=10"),
                "sharedbudget:deps": ("unread", "manifests=0; unlocked=0"),
                "undercap:deps": ("none", "manifests=0; unlocked=0"),
                "undercap:actions": ("none", "sha=0; tag=0; branch=0; first_party_tag=0; files=0"),
            })
            out = self.run_pins(world)
        self.assertEqual(self.rows(world)["sharedbudget:actions"][0], "sha", "the workflows that fit in the budget are all read")
        self.assertIn("workflows listing stopped at 10 entries", out, "the cut is counted in the report")
        self.assertIn("clone listing stopped at 10 entries", out, "and so is the one that ran out of budget")

    def test_a_manifest_in_a_cut_listing_is_not_unlocked_for_lack_of_a_lockfile_the_cut_may_have_hidden(self):
        cases = {
            "cutlock": {"pyproject.toml": '[project]\ndependencies = ["a"]\n', "uv.lock": ""},
            "cutnode": {"package.json": '{"dependencies": {"a": "1"}}', "package-lock.json": "{}"},
            "cutloose": {"requirements.txt": "a>=1\n", "uv.lock": ""},
        }
        real = arch.sorted_entries

        def cut_before_the_lockfiles(folder, limit):
            entries, _ = real(folder, limit)
            return [entry for entry in entries if entry.name not in arch.LOCK_NAMES], True

        with mock.patch.object(arch, "sorted_entries", cut_before_the_lockfiles):
            self.fleet(cases, {
                "cutlock:deps": ("unread", "manifests=1; unlocked=0"),
                "cutnode:deps": ("unread", "manifests=1; unlocked=0"),
                "cutloose:deps": ("unlocked", "manifests=1; unlocked=1"),
            })

    def test_a_folder_is_not_listed_past_the_entry_budget(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        for index in range(30):
            put(root, f"many/n{index:02d}.md", "x\n")
        pulled = []
        real = os.scandir

        class Counting:
            def __init__(self, inner):
                self.inner, self.count = inner, 0
                pulled.append(self)

            def __enter__(self):
                self.inner.__enter__()
                return self

            def __exit__(self, *exc):
                return self.inner.__exit__(*exc)

            def __iter__(self):
                return self

            def __next__(self):
                entry = next(self.inner)
                self.count += 1
                return entry

        with mock.patch.object(arch, "MAX_PIN_ENTRIES", 10), mock.patch.object(arch.os, "scandir", lambda path: Counting(real(path))):
            arch.scan_clone_pins(root)
        self.assertLessEqual(max(listing.count for listing in pulled), 11, "a folder gives up at most one entry past the budget")

    def test_a_symlinked_manifest_is_not_read_and_leaves_its_half_unread(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        outside = put(world.root / "elsewhere", "package.json", '{"dependencies": {"a": "1"}}')
        os.symlink(outside, root / "package.json")
        reads = []
        real = arch.read_small
        with mock.patch.object(arch, "read_small", lambda path, limit, **kwargs: reads.append(path) or real(path, limit, **kwargs)):
            out = self.run_pins(world)
        self.assertEqual(self.rows(world)["alpha:deps"], ("unread", "manifests=0; unlocked=0"), "the target's dependencies are not counted")
        self.assertNotIn("package.json", [Path(path).name for path in reads], "and the link is never opened")
        self.assertIn("1 manifest symlinks, not followed", out)

    def test_a_symlinked_folder_is_not_followed_and_does_not_make_the_half_unread(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, "package.json", '{"dependencies": {"a": "1"}}')
        put(root, "package-lock.json", "{}")
        put(root, "pkgs/a/package.json", '{"dependencies": {"a": "1"}}')
        put(root, "pkgs/a/package-lock.json", "{}")
        outside = world.root / "elsewhere"
        put(outside, "package.json", '{"dependencies": {"a": "1"}}')
        os.symlink(outside, root / "web")
        os.symlink(outside, root / "pkgs" / "linked")
        os.symlink(outside, root / "node_modules")
        os.symlink(outside / "package.json", root / "README.md")
        deep = root / "a" / "b" / "c"
        deep.mkdir(parents=True)
        os.symlink(outside, deep / "toodeep")
        out = self.run_pins(world)
        self.assertEqual(self.rows(world)["alpha:deps"], ("locked", "manifests=2; unlocked=0"), "the fact is what the rest of the tree says")
        self.assertIn("2 folder symlinks, not followed", out, "the two walked-past links are counted, with no name")
        self.assertNotIn("elsewhere", out)
        self.assertNotIn("linked", out)
        self.assertNotIn("1 manifest symlinks", out, "a link to a file that is not a manifest is nothing")

    def test_a_nested_repo_or_worktree_inside_a_clone_is_not_read_as_the_clones_own(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, "package.json", '{"dependencies": {"a": "1"}}')
        put(root, "package-lock.json", "{}")
        put(root, "vendored/.git/HEAD", "ref: refs/heads/main\n")
        put(root, "vendored/package.json", '{"dependencies": {"a": "1"}}')
        put(root, "vendored/sub/requirements.txt", "a>=1\n")
        put(root, "trees/one/.git", "gitdir: /somewhere/else\n")
        put(root, "trees/one/pyproject.toml", '[project]\ndependencies = ["a"]\n')
        out = self.run_pins(world)
        self.assertEqual(self.rows(world)["alpha:deps"], ("locked", "manifests=1; unlocked=0"),
                         "another repo's manifests are not this clone's")
        self.assertIn("2 nested repos or worktrees, not read", out, "they are counted, with no name")
        self.assertNotIn("vendored", out)

    def test_the_file_and_depth_caps_hold(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        for index in range(250):
            put(root, f"pkgs/p{index:03d}/requirements.txt", "a==1\n" if index < 150 else "a>=1\n")
        put(root, ".github/workflows/ci.yml", workflow(f"o/t@{SHA40}"))
        reads = []
        real = arch.read_small

        def counting(path, limit, **kwargs):
            if Path(path).name in ("requirements.txt", "ci.yml"):
                reads.append(path)
            return real(path, limit, **kwargs)

        with mock.patch.object(arch, "read_small", counting):
            out = self.run_pins(world)
        self.assertEqual(len(reads), arch.MAX_PIN_FILES, "no more than 200 files are opened")
        self.assertEqual(self.rows(world)["alpha:deps"], ("unlocked", "manifests=199; unlocked=49"),
                         "the first 199 folders in name order are the ones read, and what they hold decides the fact")
        self.assertIn("51 manifests past the 200 file cap, not read", out, "the rest are counted")
        for relative in ("pkgs/p150", "pkgs/p249"):
            (root / relative / "requirements.txt").write_text("a==1\n")
        for index in range(150, 199):
            (root / f"pkgs/p{index:03d}/requirements.txt").write_text("a==1\n")
        self.run_pins(world)
        self.assertEqual(self.rows(world)["alpha:deps"], ("unread", "manifests=199; unlocked=0"),
                         "with nothing loose in the part that was read, a clone cut short by the cap cannot claim locked")
        again = world.snapshot()
        self.run_pins(world)
        self.assertEqual(world.snapshot(), again, "the same files are chosen on every run")

    def test_the_shallowest_folders_are_read_first(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, "requirements.txt", "a>=1\n")
        for index in range(250):
            put(root, f"deep/p{index:03d}/requirements.txt", "a==1\n")
        self.run_pins(world)
        self.assertEqual(self.rows(world)["alpha:deps"][1], "manifests=200; unlocked=1", "the root manifest is among the 200 read")

    def test_a_floating_action_opens_one_risk_and_an_unlocked_dependency_another(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
        put(root, "package.json", '{"dependencies": {"a": "1"}}')
        out = self.run_pins(world)
        component = arch.component_for("project:alpha")
        risks = [line.split(",") for line in world.read("risks.csv").splitlines()[1:]]
        self.assertEqual([(row[0], row[2], row[3], row[4]) for row in risks if row[2] == "observe"],
                         [("A1", "observe", component, "floating-action"), ("A2", "observe", component, "unlocked-deps")],
                         "one risk per project and failure mode, on the project's own component")
        self.assertIn("survey 2026-11-28: alpha:actions is floating", world.read("risks.csv"), "the evidence names the subject and the fact")
        self.assertRegex(out, r"(?m)^added 2 observations, 2 risks, 0 questions$", "the report counts them")
        self.assertCheckClean(world, "after the risks")
        put(root, ".github/workflows/ci.yml", workflow(f"o/t@{SHA40}"))
        self.run_pins(world)
        put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
        self.run_pins(world)
        self.assertEqual(world.read("risks.csv").count(",open,"), 2, "a floating action that comes back opens no second risk")

    def test_a_project_that_is_not_active_gets_its_rows_and_no_risk_until_it_is(self):
        dormant = projects_of(("alpha", "~/code/alpha")).replace("state: active", "state: dormant")
        world = self.pinned(projects=dormant)
        root = pins_repo(world, "alpha")
        put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
        put(root, "package.json", '{"dependencies": {"a": "1"}}')
        out = self.run_pins(world)
        self.assertEqual(self.rows(world)["alpha:actions"][0], "floating", "the fact is still recorded")
        self.assertEqual(self.rows(world)["alpha:deps"][0], "unlocked")
        self.assertRegex(out, r"(?m)^added 2 observations, 0 risks, 0 questions$", "a dormant project's workflows do not run, so it opens no risk")
        world.projects.write_text(projects_of(("alpha", "~/code/alpha")))
        out = self.run_pins(world)
        self.assertRegex(out, r"(?m)^added 0 observations, 2 risks, 0 questions$", "the risks open once the project is active")

    def test_the_longest_project_id_makes_a_legal_component_name(self):
        pid = "A" + "b._-" * 15 + "Z" + "9" * 2
        self.assertEqual(len(pid), 64, "the longest id")
        world = self.pinned(projects_of((pid, f"~/code/{pid}")))
        put(pins_repo(world, pid), "package.json", '{"dependencies": {"a": "1"}}')
        self.run_pins(world)
        self.assertEqual(world.read("risks.csv").count(",open,"), 1, "the risk opened")
        self.assertCheckClean(world, "with a 64 character id")

    def test_a_project_with_no_rubric_row_gets_the_observation_and_no_risk(self):
        for rubric, expected in ((RUBRIC, 0), (RUBRIC + "floating-action,3,3,3,x\n", 1), (RUBRIC + "unlocked-deps,2,3,3,x\n", 1)):
            world = self.pinned(rubric=rubric)
            root = pins_repo(world, "alpha")
            put(root, ".github/workflows/ci.yml", workflow("o/t@v1"))
            put(root, "package.json", '{"dependencies": {"a": "1"}}')
            self.run_pins(world)
            self.assertEqual(world.read("risks.csv").count(",open,"), expected, f"{expected} risk with rubric {rubric!r}")
            self.assertEqual(sorted(self.rows(world)), ["alpha:actions", "alpha:deps"], "the observations are written either way")
            self.assertCheckClean(world, "without the rubric row")

    def test_a_pinned_or_locked_project_opens_no_risk(self):
        world = self.pinned()
        root = pins_repo(world, "alpha")
        put(root, ".github/workflows/ci.yml", workflow(f"o/t@{SHA40}", "actions/checkout@v4"))
        put(root, "package.json", '{"dependencies": {"a": "1"}}')
        put(root, "package-lock.json", "{}")
        self.run_pins(world)
        self.assertEqual(world.read("risks.csv"), RISKS_HEADER, "no risk")

    def test_pins_alone_needs_no_launchd_folders_and_a_default_survey_adds_no_pins_row(self):
        world = self.pinned()
        put(pins_repo(world, "alpha"), "package.json", '{"dependencies": {"a": "1"}}')
        shutil.rmtree(world.agents)
        shutil.rmtree(world.tasks)
        out = self.run_pins(world)
        self.assertNotIn("jobs by fact", out, "the report names only the pins sensor")
        self.assertIn("pins by fact:", out, "and names it")
        self.assertIn("  unlocked: alpha:deps  manifests=1; unlocked=1", out, "with the fact and its detail")
        world.agents.mkdir(parents=True)
        world.tasks.mkdir(parents=True)
        settled = world.snapshot()
        out = self.survey_ok(world)
        self.assertEqual(world.read("observations.csv").count(",pins,"), 2, "a default survey adds no pins row")
        put(world.home / "code" / "alpha", "package-lock.json", "{}")
        later = self.survey_ok(world)
        self.assertNotIn("pins by fact", out + later, "the default report has no pins section")
        self.assertEqual(world.read("observations.csv").count(",pins,"), 2, "even after a pins fact moved")
        self.assertEqual(world.read("risks.csv"), settled["risks.csv"].decode(), "and no risk")

    def test_the_default_and_pins_sensors_together_write_pins_after_the_first_two(self):
        world = self.pinned()
        pins_repo(world, "alpha")
        out = self.survey_ok(world, "--sensors", "pins,activity,schedule")
        self.assertLess(out.index("jobs by fact"), out.index("projects by fact"), "schedule then activity")
        self.assertLess(out.index("projects by fact"), out.index("pins by fact"), "then pins")

    def test_check_accepts_pins_rows_and_rejects_a_bad_subject_or_a_fact_from_the_other_half(self):
        world = self.world()
        header = "date,sensor,subject,fact,detail\n"
        good = ("2026-11-28,pins,alpha:actions,sha,sha=1; tag=0; branch=0; first_party_tag=0; files=1\n"
                "2026-11-28,pins,alpha:deps,locked,manifests=1; unlocked=0\n"
                "2026-11-28,pins,Al.p_h-a:deps,gone,not found\n")
        (world.books / "observations.csv").write_text(header + good)
        self.assertCheckClean(world, "valid pins rows")
        for rows, message, step in (
                ("2026-11-28,pins,alpha,sha,d\n", "subject must be PROJECT:actions or PROJECT:deps", "no suffix"),
                ("2026-11-28,pins,alpha:other,sha,d\n", "subject must be PROJECT:actions", "an unknown half"),
                ("2026-11-28,pins,al pha:actions,sha,d\n", "subject must be PROJECT:actions", "a bad project id"),
                ("2026-11-28,pins,:actions,sha,d\n", "subject must be PROJECT:actions", "an empty project id"),
                ("2026-11-28,pins,alpha:actions,locked,d\n", "pins fact must be one of sha, floating, none, unread, gone", "locked on actions"),
                ("2026-11-28,pins,alpha:deps,floating,d\n", "pins fact must be one of locked, unlocked, none, unread, gone", "floating on deps"),
                ("2026-11-28,pins,alpha:deps,sha,d\n", "pins fact must be one of locked", "sha on deps"),
                ("2026-11-28,pins,alpha:actions,unlocked,d\n", "pins fact must be one of sha", "unlocked on actions"),
                ("2026-11-28,pins,alpha:deps:actions,none,d\n", "subject must be PROJECT:actions", "two suffixes"),
                ("2026-11-28,pins,alpha:actions,sha,=1\n", "starts with = + - or @", "a formula in detail")):
            (world.books / "observations.csv").write_text(header + rows)
            code, out, _ = world.check()
            self.assertEqual(code, 1, f"{step}: check fails\n{out}")
            self.assertIn(message, out, f"{step}: check says why\n{out}")

    def test_summary_counts_pins_in_json_and_text(self):
        import json
        world = self.pinned(projects_of(("alpha", "~/code/alpha"), ("beta", "~/code/beta")))
        put(pins_repo(world, "alpha"), "package.json", '{"dependencies": {"a": "1"}}')
        put(pins_repo(world, "beta"), ".github/workflows/ci.yml", workflow("o/t@v1"))
        self.run_pins(world)
        counts = json.loads(world.summary("--json")[1])["observations"]["counts"]["pins"]
        self.assertEqual(counts, {"sha": 0, "floating": 1, "locked": 0, "unlocked": 1, "none": 2, "unread": 0, "gone": 0},
                         "counts by fact, the two halves together")
        self.assertIn("pins sha 0, floating 1, locked 0, unlocked 1, none 2, unread 0, gone 0;", world.summary()[1], "and in the text line")

    def test_the_survey_on_a_real_git_clone_reads_its_default_branch(self):
        world = self.pinned()
        source = world.root / "source"
        make_repo(source, None, "2026-11-20T12:00:00+00:00")
        put(source, ".github/workflows/ci.yml", workflow("o/t@v1"))
        git(source, "add", "-A")
        git(source, "commit", "-q", "-m", "ci")
        target = world.home / "code" / "alpha"
        target.parent.mkdir(parents=True)
        git(world.root, "clone", "-q", str(source), str(target))
        git(target, "remote", "set-url", "origin", "https://github.com/acme/alpha")
        self.run_pins(world)
        self.assertEqual(self.rows(world)["alpha:actions"][0], "floating", "git's own HEAD and origin/HEAD files are read as written")
        git(target, "checkout", "-q", "-b", "topic")
        settled = world.snapshot()
        out = self.run_pins(world)
        self.assertEqual(world.snapshot(), settled, "on another branch nothing is added")
        self.assertIn("not on its default branch", out, "and it says so")


class RunRuleTests(Case):
    def populated(self):
        world = self.world(projects=PLAIN_PROJECTS)
        write_plist(world.agents, "stray.plist", "com.example.stray")
        world.repo("alpha", "https://github.com/acme/alpha", OLD)
        return world

    def test_a_second_survey_on_an_unchanged_tree_changes_no_file(self):
        world = self.populated()
        self.survey_ok(world)
        first = world.snapshot()
        self.assertTrue(first["observations.csv"] and first["risks.csv"] != RISKS_HEADER.encode(), "the first survey wrote something")
        self.survey_ok(world)
        self.assertEqual(world.snapshot(), first, "the second survey leaves every file byte-equal")

    def test_dry_run_prints_the_report_and_writes_nothing(self):
        world = self.populated()
        before = world.snapshot()
        code, dry, _ = world.survey("--dry-run")
        self.assertEqual(code, 0, "dry run succeeds")
        self.assertEqual(world.snapshot(), before, "the books' bytes are unchanged")
        self.assertFalse((world.books / "observations.csv").exists(), "no observations file appears")
        code, real, _ = world.survey()
        self.assertEqual(dry.replace("would add", "added").replace(", dry run", ""), real, "the real run prints the same report")

    def test_survey_refuses_books_that_already_fail_check(self):
        world = self.populated()
        (world.books / "risks.csv").write_text(RISKS_HEADER + "A1,2026-11-01,close,,,,,,,,\n")
        before = world.snapshot()
        code, out, _ = world.survey()
        self.assertEqual(code, 1, "failing books exit 1")
        self.assertIn("illegal move", out, "the problem is shown")
        self.assertEqual(world.snapshot(), before, "nothing is written")

    def test_a_broken_proposal_or_staged_summary_does_not_stop_the_survey(self):
        world = self.populated()
        for name, text in (("inputs/cfo.json", '{"envelope": '), ("inputs/quality.json", ""), ("proposals/notes.md", "x"), ("proposals/Q3.json", "{")):
            path = world.books / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
        code, out, err = world.survey()
        self.assertEqual(code, 0, f"the survey reads neither folder: {out}{err}")
        self.assertTrue((world.books / "observations.csv").exists(), "the day's rows are written")

    def test_unusable_inputs_exit_two_and_write_nothing(self):
        cases = []
        world = self.populated()
        (world.books / "systems.yaml").write_text("version: 1\ncomponents: {\n")
        cases.append((world, "systems.yaml:", "unparseable systems.yaml"))
        world = self.populated()
        (world.books / "rubric.csv").write_text("failure_mode,consequence,likelihood,detection,why\nother,1,1,1,x\n")
        cases.append((world, "no unlisted-job row", "a rubric without unlisted-job"))
        world = self.populated()
        (world.books / "questions.md").write_text("# Questions\n\n## Answered\n")
        cases.append((world, "no '## Open' section", "questions.md without an Open section"))
        world = self.populated()
        (world.books / "questions.md").unlink()
        cases.append((world, "questions.md", "no questions.md"))
        world = self.populated()
        (world.books / "systems.yaml").unlink()
        cases.append((world, "systems.yaml", "no systems.yaml"))
        world = self.populated()
        cases.append((world, "--owner", "a bad owner"))
        for world, message, step in cases:
            before = world.snapshot()
            extra = ("--dry-run",) if step == "unparseable systems.yaml" else ()
            code, out, err = world.survey(*extra, owner="bad owner!") if step == "a bad owner" else world.survey(*extra)
            self.assertEqual((code, out), (2, ""), f"{step}: exits 2 with no report")
            self.assertIn(message, err, f"{step}: says why")
            self.assertEqual(world.snapshot(), before, f"{step}: writes nothing")

    def test_the_command_line_runs_and_exits_with_the_documented_codes(self):
        world = self.populated()
        env = {**os.environ, "PYTHONHASHSEED": "1"}
        argv = [sys.executable, str(SCRIPT), "survey", str(world.books), "--projects", str(world.projects), "--owner", "acme",
                "--launch-agents", str(world.agents), "--tasks-dir", str(world.tasks), "--home", str(world.home)]
        done = subprocess.run(argv + ["--dry-run"], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("would add", done.stdout, "the dry run says what it would add")
        self.assertEqual(subprocess.run(argv[:3], capture_output=True, text=True, env=env).returncode, 2, "missing flags exit 2")

    def test_summary_carries_the_observations_and_is_stable(self):
        world = self.populated()
        self.survey_ok(world)
        code, first, _ = world.summary("--json")
        self.assertEqual(code, 0, "summary works")
        _, again, _ = world.summary("--json")
        self.assertEqual(first, again, "summary --json twice gives the same bytes")
        import json
        block = json.loads(first)["observations"]
        self.assertEqual(block["counts"]["schedule"], {"listed": 0, "ignored": 0, "unlisted": 1, "missing": 0, "gone": 0}, "counts by sensor and fact")
        self.assertEqual(block["counts"]["activity"]["active-quiet"], 1, "activity counts too")
        self.assertEqual([(item["sensor"], item["subject"], item["fact"]) for item in block["latest"]],
                         [("activity", "alpha", "active-quiet"), ("activity", "beta", "unread"), ("schedule", "launchd:com.example.stray", "unlisted")],
                         "the latest row per key, sorted")
        code, text, _ = world.summary()
        self.assertIn("observations: schedule listed 0, ignored 0, unlisted 1, missing 0, gone 0; activity consistent 0, active-quiet 1, dormant-busy 0, unread 1, gone 0; "
                      "liveness ok 0, failing 0, not-loaded 0, quiet 0, unread 0, gone 0, ran 0; pins sha 0, floating 0, locked 0, unlocked 0, none 0, unread 0, gone 0; context-audit ok 0, due 0, unread 0, gone 0; heartbeat none\n", text,
                      "text output gets one line of counts")
        self.assertEqual(world.summary()[1], text, "and is stable")

    def test_summary_without_observations_still_has_the_block(self):
        world = self.world()
        import json
        block = json.loads(world.summary("--json")[1])["observations"]
        self.assertEqual((block["latest"], block["counts"]["schedule"]["listed"]), ([], 0), "an empty block, not a missing one")


class NoProcessTests(Case):
    ACTIVE_ALPHA = "version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/alpha]}\n"

    def marker_script(self, world):
        folder = world.root / "tools"
        folder.mkdir()
        marker = world.root / "marker-was-written"
        script = folder / "run.sh"
        script.write_text(f"#!/bin/sh\necho hit >> '{marker}'\nexit 1\n")
        script.chmod(0o755)
        return script, marker

    PROCESS_STARTERS = (
        [f"subprocess.{name}" for name in ("run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput")]
        + [f"os.{name}" for name in dir(os) if name.startswith(("spawn", "exec"))]
        + [f"os.{name}" for name in ("system", "popen", "posix_spawn", "posix_spawnp", "fork", "forkpty", "startfile") if hasattr(os, name)]
        + ["pty.spawn"])
    PROCESS_FUNCTIONS = {name.split(".")[1] for name in PROCESS_STARTERS if name.startswith("os.")}
    PROCESS_ALLOWED_IN = {"_git", "run_due"}
    FORBIDDEN_MODULES = {"ctypes", "socket", "urllib", "http", "multiprocessing", "pty", "importlib"}
    PROCESS_MODULES = {"os", "subprocess", "posix", "nt"}

    def test_the_guard_refuses_every_way_the_standard_library_starts_a_process(self):
        for name in ("subprocess.run", "subprocess.Popen", "os.system", "os.popen", "os.fork", "os.execv", "os.spawnv",
                     "os.posix_spawn", "os.forkpty", "pty.spawn"):
            self.assertIn(name, self.PROCESS_STARTERS, f"{name} is refused while the survey runs")

    @classmethod
    def process_problems(cls, source):
        tree = ast.parse(source)
        problems = []
        found = {}

        def walk(node, owner):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owner = node.name
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                root, attr = node.value.id, node.attr
                if root in ("subprocess", "pty") or (root == "os" and attr in cls.PROCESS_FUNCTIONS):
                    found.setdefault(owner, []).append(f"{root}.{attr}")
            for child in ast.iter_child_nodes(node):
                walk(child, owner)

        walk(tree, None)
        problems += [f"{owner or 'module level'} names {names}" for owner, names in found.items() if owner not in cls.PROCESS_ALLOWED_IN]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in cls.FORBIDDEN_MODULES:
                        problems.append(f"imports {root}")
                    if alias.asname and root in cls.PROCESS_MODULES:
                        problems.append(f"renames {root}")
            elif isinstance(node, ast.ImportFrom):
                root = (node.module or "").split(".")[0]
                if root in cls.FORBIDDEN_MODULES | cls.PROCESS_MODULES or node.level:
                    problems.append(f"imports from {root or 'a relative module'}")
            elif isinstance(node, ast.Name) and node.id in ("__import__", "eval", "exec"):
                problems.append(f"uses {node.id}")
        return problems, found

    def test_arch_py_names_a_process_function_only_inside_the_two_functions_that_may_start_one(self):
        problems, found = self.process_problems(SCRIPT.read_text())
        self.assertEqual(problems, [], "a process function, a renamed import or a risky module in arch.py")
        self.assertIn("_git", found, "the check does find the git helper that check and summary --base use")
        self.assertIn("run_due", found, "and the one function of the context-audit sensor")

    def test_the_source_check_reports_each_plain_edit_that_would_start_a_process_or_hide_one(self):
        source = SCRIPT.read_text()
        reader = "def read_launchd_list(path: str, wanted: set) -> dict:\n"
        edits = {
            "os.fork in a reader": source.replace(reader, reader + "    os.fork()\n", 1),
            "subprocess in a reader": source.replace(reader, reader + "    subprocess.run(['x'])\n", 1),
            "a renamed subprocess": source.replace("import subprocess\n", "import subprocess as sp\n", 1),
            "from subprocess import run": source.replace("import subprocess\n", "import subprocess\nfrom subprocess import run\n", 1),
            "from os import system": source.replace("import subprocess\n", "import subprocess\nfrom os import system\n", 1),
            "import ctypes": source.replace("import subprocess\n", "import subprocess\nimport ctypes\n", 1),
            "import socket": source.replace("import subprocess\n", "import subprocess\nimport socket\n", 1),
            "a dynamic import": source.replace(reader, reader + "    __import__('subprocess')\n", 1),
        }
        for name, edited in edits.items():
            self.assertNotEqual(edited, source, f"{name}: the edit applied")
            self.assertNotEqual(self.process_problems(edited)[0], [], f"{name}: the source check must report it")

    def test_a_full_survey_starts_no_process(self):
        world = self.world(projects=PROJECTS)
        write_plist(world.agents, "stray.plist", "com.example.stray", Program="/bin/stray", RunAtLoad=True)
        write_task(world.tasks, "a-task")
        world.repo("alpha", "https://github.com/acme/alpha", RECENT)
        world.repo("beta", "https://github.com/acme/beta", RECENT)
        world.repo("delta", "https://github.com/acme/delta", OLD)
        alpha = world.home / "code" / "alpha"
        put(alpha, ".git/HEAD", "ref: refs/heads/main\n")
        put(alpha, ".git/refs/remotes/origin/HEAD", "ref: refs/remotes/origin/main\n")
        put(alpha, ".github/workflows/ci.yml", workflow("o/t@v1"))
        put(alpha, "package.json", '{"dependencies": {"a": "1"}}')

        def refuse(*args, **kwargs):
            raise AssertionError(f"the survey started a process: {args!r}")

        listing = world.root / "launchctl.txt"
        listing.write_text(launchctl_list(("-", "1", "com.example.stray")))
        with contextlib.ExitStack() as refused:
            for target in self.PROCESS_STARTERS:
                refused.enter_context(mock.patch(target, refuse))
            code, out, err = world.survey()
            (world.books / "systems.yaml").write_text(systems_text(("one", ["launchd:com.example.stray"], None)))
            live_code, live_out, live_err = world.survey("--sensors", "schedule,activity,liveness,pins", "--launchd-list", str(listing), "--heartbeat")
        self.assertEqual(code, 0, f"a full survey succeeds with every way to start a process refused\n{out}{err}")
        self.assertEqual(live_code, 0, f"and so does one that reads a launchctl list from a file\n{live_out}{live_err}")
        self.assertIn("liveness,launchd:com.example.stray,", world.read("observations.csv"), "the liveness sensor ran")
        self.assertIn(",liveness,survey,ran,jobs=1; list=yes", world.read("observations.csv"), "and so did the heartbeat")
        observations = world.read("observations.csv")
        self.assertIn("activity,alpha,consistent,last_ref_move=2026-11-20; read=1", observations, "a clone was really read, with a date")
        self.assertIn("activity,delta,active-quiet,last_ref_move=2026-01-01", observations, "and another")
        self.assertIn("schedule,launchd:com.example.stray,unlisted,", observations, "and the schedule sensor ran")
        self.assertIn("pins,alpha:actions,floating,", observations, "and the pins sensor read a workflow file as text")
        self.assertIn("pins,alpha:deps,unlocked,", observations, "and a manifest")

    def test_the_reader_agrees_with_git_on_a_real_repository(self):
        world = self.world(projects=self.ACTIVE_ALPHA)
        source = world.root / "source"
        make_repo(source, None, "2026-11-20T12:00:00+00:00")
        target = world.home / "code" / "alpha"
        target.parent.mkdir(parents=True)
        git(world.root, "clone", "-q", str(source), str(target), GIT_COMMITTER_DATE="2026-11-28T00:00:00+00:00")
        git(target, "remote", "set-url", "origin", "https://github.com/acme/alpha")
        git(target, "commit", "-q", "--allow-empty", "-m", "two", GIT_AUTHOR_DATE="2026-11-25T12:00:00+00:00", GIT_COMMITTER_DATE="2026-11-25T12:00:00+00:00")
        git(target, "branch", "feat", GIT_COMMITTER_DATE="2026-11-26T12:00:00+00:00")
        git(target, "reset", "-q", "--hard", "HEAD~1", GIT_COMMITTER_DATE="2026-11-27T12:00:00+00:00")
        entries = []
        for ref in git(target, "for-each-ref", "--format=%(refname)", "refs/heads").stdout.decode().split():
            shown = git(target, "reflog", "show", "--date=unix", "--format=%gd%x09%gs", ref).stdout.decode().splitlines()
            entries += [(int(line.split("\t")[0].rsplit("@{", 1)[1].rstrip("}")), line.split("\t", 1)[1]) for line in shown]
        counted = [stamp for stamp, message in entries if not message.startswith(("clone:", "branch:", "reset:"))]
        day = lambda stamp: datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).date().isoformat()
        self.assertEqual(day(max(counted)), "2026-11-25", "git's own reflog says the last counted move was the commit")
        self.assertEqual(day(max(stamp for stamp, _ in entries)), "2026-11-28", "and the clone, branch and reset lines are all later, so skipping them matters")
        self.survey_ok(world)
        self.assertIn(f"activity,alpha,consistent,last_ref_move={day(max(counted))}; read=1; skipped=0", world.read("observations.csv"),
                      "the reader gives the date git's reflog gives")

    def test_a_clone_config_that_would_run_a_program_runs_nothing(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/signed, ~/code/promisor]}\n")
        script, marker = self.marker_script(world)
        signed = world.home / "code" / "signed"
        make_repo(signed, "https://github.com/acme/signed", RECENT)
        raw = git(signed, "cat-file", "commit", "HEAD").stdout.decode()
        forged = raw.replace("\n\n", "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n -----END PGP SIGNATURE-----\n\n", 1)
        sha = git(signed, "hash-object", "-t", "commit", "-w", "--stdin", input=forged.encode()).stdout.decode().strip()
        git(signed, "update-ref", "refs/heads/" + git(signed, "symbolic-ref", "--short", "HEAD").stdout.decode().strip(), sha)
        with open(signed / ".git" / "config", "a") as handle:
            handle.write(f"[log]\n\tshowSignature = true\n[gpg]\n\tprogram = {script}\n")
        promisor = world.home / "code" / "promisor"
        make_repo(promisor, "ssh://git@github.com/acme/promisor")
        with open(promisor / ".git" / "config", "a") as handle:
            handle.write(f'[core]\n\trepositoryformatversion = 1\n\tsshCommand = {script}\n[extensions]\n\tpartialclone = origin\n[remote "origin"]\n\tpromisor = true\n\tpartialclonefilter = blob:none\n')
        (promisor / ".git" / "refs" / "heads" / "ghost").write_text("1" * 40 + "\n")
        set_moves(promisor, [(RECENT, "commit: c")])
        out = self.survey_ok(world)
        self.assertFalse(marker.exists(), "no program named in a clone's config ran")
        self.assertIn("read=2; skipped=0", world.read("observations.csv"), "both hostile clones were read as text\n" + out)


class BooksFileTests(Case):
    def run_command(self, world, command):
        return {"survey": world.survey, "check": world.check, "summary": world.summary}[command]()

    def test_a_symlinked_books_file_is_exit_two_for_every_command_and_is_not_modified(self):
        for name in BOOK_FILES:
            for command in ("survey", "check", "summary"):
                world = self.world()
                write_plist(world.agents, "stray.plist", "com.example.stray")
                path = world.books / name
                if not path.exists():
                    path.write_text(",".join(arch.OBS_COLUMNS) + "\n")
                outside = world.root / "outside.txt"
                outside.write_bytes(path.read_bytes())
                path.unlink()
                path.symlink_to(outside)
                before, listing = outside.read_bytes(), sorted(os.listdir(world.books))
                code, out, err = self.run_command(world, command)
                self.assertEqual((code, out), (2, ""), f"{command} with a symlinked {name} exits 2 with no report")
                self.assertIn("symlink", err, f"{command} with a symlinked {name} says why")
                self.assertEqual(outside.read_bytes(), before, f"{command} with a symlinked {name} leaves the target alone")
                self.assertEqual(sorted(os.listdir(world.books)), listing, f"{command} with a symlinked {name} writes nothing in the books")

    def test_a_symlinked_books_folder_is_exit_two_for_every_command(self):
        for command in ("survey", "check", "summary"):
            world = self.world()
            link = world.root / "books-link"
            link.symlink_to(world.books)
            world.books = link
            code, out, err = self.run_command(world, command)
            self.assertEqual((code, out), (2, ""), f"{command} with a symlinked books folder exits 2")
            self.assertIn("symlink", err, f"{command} says why")

    def test_files_are_replaced_whole_in_the_order_questions_risks_observations_and_keep_their_mode(self):
        world = self.world(projects=PLAIN_PROJECTS)
        write_plist(world.agents, "stray.plist", "com.example.stray")
        world.repo("alpha", "https://github.com/acme/alpha", OLD)
        (world.books / "risks.csv").chmod(0o640)
        replaced = []
        real = os.replace

        def spy(source, target, *args, **kwargs):
            replaced.append(Path(target).name)
            return real(source, target, *args, **kwargs)

        with mock.patch.object(arch.os, "replace", spy):
            self.survey_ok(world)
        self.assertEqual(replaced, ["questions.md", "risks.csv", "observations.csv"], "each file is replaced, never opened for writing in place, observations last")
        self.assertEqual(stat.S_IMODE((world.books / "risks.csv").stat().st_mode), 0o640, "a replaced file keeps its mode")
        self.assertEqual(sorted(os.listdir(world.books)), sorted(BOOK_FILES), "no temporary file is left behind")

    def test_a_file_that_changed_after_it_was_read_stops_the_survey_before_any_write(self):
        world = self.world(projects=PLAIN_PROJECTS)
        write_plist(world.agents, "stray.plist", "com.example.stray")
        world.repo("alpha", "https://github.com/acme/alpha", OLD)
        before = world.snapshot()
        real = arch.plan_survey

        def meddle(*args, **kwargs):
            with open(world.books / "risks.csv", "a") as handle:
                handle.write("# a person edited this\n")
            return real(*args, **kwargs)

        with mock.patch.object(arch, "plan_survey", meddle):
            code, out, err = world.survey()
        self.assertEqual((code, out), (2, ""), "a changed file exits 2")
        self.assertIn("changed since", err, "and says so")
        after = world.snapshot()
        self.assertEqual(after["risks.csv"], before["risks.csv"] + b"# a person edited this\n", "the person's edit is kept")
        self.assertEqual((after["questions.md"], after["observations.csv"]), (before["questions.md"], before["observations.csv"]), "and nothing else was written")

    def test_write_atomic_refuses_a_file_that_changed_and_leaves_no_temporary_file(self):
        world = self.world()
        path = world.books / "questions.md"
        with self.assertRaises(arch.Unusable, msg="a changed file is refused"):
            arch.write_atomic(world.books, "questions.md", b"new", b"not what is on disk")
        self.assertEqual(path.read_text(), QUESTIONS, "the file is untouched")
        arch.write_atomic(world.books, "questions.md", b"new", path.read_bytes())
        self.assertEqual(path.read_bytes(), b"new", "a file that matches what was read is replaced")
        with self.assertRaises(arch.Unusable, msg="a file that appeared after it was read as absent is refused"):
            arch.write_atomic(world.books, "questions.md", b"newer", None)
        self.assertEqual(sorted(os.listdir(world.books)), sorted(name for name in BOOK_FILES if (world.books / name).exists()), "no temporary file is left behind")

    def test_a_planned_file_over_the_size_cap_exits_two_before_any_write(self):
        world = self.world(projects=PLAIN_PROJECTS)
        write_plist(world.agents, "stray.plist", "com.example.stray")
        world.repo("alpha", "https://github.com/acme/alpha", OLD)
        before = world.snapshot()
        cap = max(len(data) for data in before.values() if data) + 40
        with mock.patch.object(arch, "MAX_FILE_BYTES", cap):
            code, out, err = world.survey()
        self.assertEqual((code, out), (2, ""), "a planned file over the cap exits 2")
        self.assertIn(f"over the {cap} byte limit", err, "and names the limit")
        self.assertEqual(world.snapshot(), before, "and nothing is written, not even the smaller files")
        with mock.patch.object(arch, "MAX_FILE_BYTES", cap):
            code, out, err = world.survey("--dry-run")
        self.assertEqual((code, out), (2, ""), "a dry run exits 2 too, so it predicts the real run")

    def test_a_write_that_fails_leaves_books_a_rerun_completes_without_a_duplicate(self):
        def populated():
            world = self.world(projects=PLAIN_PROJECTS)
            write_plist(world.agents, "stray.plist", "com.example.stray")
            world.repo("alpha", "https://github.com/acme/alpha", OLD)
            return world

        clean = populated()
        self.survey_ok(clean)
        for failing in ("observations.csv", "risks.csv"):
            world = populated()
            real = arch.write_atomic

            def flaky(root, name, data, expected, failing=failing, real=real):
                if name == failing:
                    raise OSError(errno.ENOSPC, "No space left on device")
                return real(root, name, data, expected)

            with mock.patch.object(arch, "write_atomic", flaky):
                code, out, err = world.survey()
            self.assertEqual((code, out), (2, ""), f"a failed write of {failing} exits 2")
            self.assertIn(failing, err, "and names the file")
            self.assertEqual(world.survey()[0], 0, f"the rerun after a failed {failing} succeeds")
            self.assertEqual(world.snapshot(), clean.snapshot(), f"and ends in the books of a clean run, with no duplicate question or risk ({failing})")
            self.assertCheckClean(world, f"after the rerun following a failed {failing}")


class GoneTests(Case):
    def test_a_job_that_disappears_gets_one_gone_row_and_a_return_gets_a_new_row(self):
        world = self.world()
        write_plist(world.agents, "stray.plist", "com.example.stray")
        write_task(world.tasks, "a-task")
        self.survey_ok(world)
        (world.agents / "stray.plist").unlink()
        shutil.rmtree(world.tasks / "a-task")
        self.survey_ok(world)
        gone = [line for line in world.read("observations.csv").splitlines() if ",gone," in line]
        self.assertEqual(sorted(line.split(",")[2] for line in gone), ["launchd:com.example.stray", "task:a-task"], "one gone row per vanished job")
        self.assertTrue(all(line.endswith(",not found") for line in gone), "with the plain detail")
        settled = world.snapshot()
        self.survey_ok(world)
        self.assertEqual(world.snapshot(), settled, "a third unchanged run adds nothing")
        self.assertEqual(world.read("risks.csv").count(",open,"), 1, "gone opens no risk and closes none")
        write_plist(world.agents, "stray.plist", "com.example.stray")
        self.survey_ok(world)
        rows = [line for line in world.read("observations.csv").splitlines() if "launchd:com.example.stray" in line]
        self.assertEqual([line.split(",")[3] for line in rows], ["unlisted", "gone", "unlisted"], "a job that comes back gets its normal fact as a new row")
        self.assertEqual(world.read("risks.csv").count(",open,"), 1, "and opens no second risk")
        self.assertCheckClean(world, "after gone and back")

    def test_a_claimed_job_that_vanishes_is_missing_and_a_dropped_claim_makes_it_gone(self):
        world = self.world(systems=("version: 1\ncomponents:\n  one:\n    project: alpha\n    what: a\n    runs_on: mac\n    state: proposed\n    jobs: [launchd:com.example.one]\n"))
        write_plist(world.agents, "one.plist", "com.example.one")
        self.survey_ok(world)
        (world.agents / "one.plist").unlink()
        self.survey_ok(world)
        self.assertIn("schedule,launchd:com.example.one,missing,component=one", world.read("observations.csv"), "a claimed job that vanished is missing")
        (world.books / "systems.yaml").write_text(SYSTEMS_EMPTY)
        self.survey_ok(world)
        self.assertEqual(world.read("observations.csv").splitlines()[-1], "2026-11-28,schedule,launchd:com.example.one,gone,not found", "once nobody claims it, it is gone")

    def test_a_project_dropped_from_the_projects_file_is_gone_and_asks_nothing(self):
        world = self.world(projects=PLAIN_PROJECTS)
        world.repo("alpha", "https://github.com/acme/alpha", OLD)
        self.survey_ok(world)
        world.projects.write_text("version: 1\nprojects:\n  beta:\n    state: dormant\n    paths: [~/code/beta]\n")
        self.survey_ok(world)
        rows = [line for line in world.read("observations.csv").splitlines() if ",activity,alpha," in line]
        self.assertEqual([line.split(",")[3] for line in rows], ["active-quiet", "gone"], "the dropped project gets one gone row")
        self.assertEqual(world.read("questions.md").count("Is alpha still"), 1, "gone asks no new question")
        settled = world.snapshot()
        self.survey_ok(world)
        self.assertEqual(world.snapshot(), settled, "and a rerun adds nothing")

    def test_summary_counts_the_gone_facts(self):
        import json
        world = self.world()
        write_plist(world.agents, "stray.plist", "com.example.stray")
        self.survey_ok(world)
        (world.agents / "stray.plist").unlink()
        self.survey_ok(world)
        counts = json.loads(world.summary("--json")[1])["observations"]["counts"]
        self.assertEqual((counts["schedule"]["gone"], counts["schedule"]["unlisted"]), (1, 0), "the latest row per key decides the count")


class PropertyTests(Case):
    LABELS = ["com.example.a", "com.example.b", "A.b", "a-b", "a_b", "...", "x" * 70, "com.vendor.one", "com.vendor.two", "Zed", "z--ed"]

    def test_random_inventories_survey_cleanly_and_the_second_run_is_a_no_op(self):
        for seed in range(30):
            generator = random.Random(seed)
            world = self.world(projects=PLAIN_PROJECTS)
            world.repo("alpha", "https://github.com/acme/alpha", generator.choice([OLD, RECENT]))
            keys = []
            for label in generator.sample(self.LABELS, generator.randint(0, len(self.LABELS))):
                write_plist(world.agents, f"{len(keys)}.plist", label, **({"RunAtLoad": True} if generator.random() < 0.5 else {}))
                keys.append("launchd:" + label)
            for name in generator.sample(["task-one", "task-two", "Task_Three"], generator.randint(0, 3)):
                write_task(world.tasks, name)
                keys.append("task:" + name)
            claimed = [key for key in keys + ["launchd:com.example.gone"] if generator.random() < 0.4]
            ignore = [entry for entry in ["launchd:com.vendor.*", "task:task-two", "launchd:A.b"] if generator.random() < 0.5]
            components = []
            for index, key in enumerate(claimed):
                components.append(f"  c{index}:\n    project: alpha\n    what: w\n    runs_on: mac\n    state: {generator.choice(arch.COMPONENT_STATES)}\n    jobs: [\"{key}\"]\n")
            systems = "version: 1\n" + ("components:\n" + "".join(components) if components else "components: {}\n")
            systems += "ignore: [" + ", ".join(f'"{entry}"' for entry in ignore) + "]\n"
            (world.books / "systems.yaml").write_text(systems)
            code, out, err = world.survey()
            self.assertEqual(code, 0, f"seed {seed}: the survey succeeds\n{out}{err}\n{systems}")
            self.assertCheckClean(world, f"seed {seed} after the first survey")
            first = world.snapshot()
            self.assertEqual(world.survey()[0], 0, f"seed {seed}: the second survey succeeds")
            self.assertEqual(world.snapshot(), first, f"seed {seed}: the second survey is a no-op")
            removed = []
            for path in list(world.agents.glob("*.plist"))[::2]:
                removed.append("launchd:" + plistlib.loads(path.read_bytes())["Label"])
                path.unlink()
            self.assertEqual(world.survey()[0], 0, f"seed {seed}: a changed tree surveys")
            self.assertCheckClean(world, f"seed {seed} after the tree changed")
            for key in removed:
                expected = "missing" if key in claimed else "gone"
                self.assertIn(f",schedule,{key},{expected},", world.read("observations.csv"), f"seed {seed}: {key} is {expected}")
            changed = world.snapshot()
            self.assertEqual(world.survey()[0], 0, f"seed {seed}: the third survey succeeds")
            self.assertEqual(world.snapshot(), changed, f"seed {seed}: gone rows are written once")
            for index, label in enumerate(self.LABELS):
                if index % 2 == 0 and not (world.agents / f"back{index}.plist").exists():
                    write_plist(world.agents, f"back{index}.plist", label)
            self.assertEqual(world.survey()[0], 0, f"seed {seed}: jobs that return survey")
            self.assertCheckClean(world, f"seed {seed} after jobs returned")
            self.assertEqual(world.summary("--json")[0], 0, f"seed {seed}: summary accepts the books")


class LivenessPropertyTests(Case):
    LABELS = ["com.example.a", "com.example.b", "A.b", "a-b", "x" * 70, "com.example.long." + "y" * 150]
    NOISE = ["", "\t", "\t\t\t", "PID\tStatus\tLabel", "garbage", "-\t0", "-\t0\t", "\t0\tcom.example.a", "1\t2\t3\t4",
             "-\t" + "9" * 400 + "\tcom.example.a", "9" * 400 + "\t0\tcom.example.b", "-\t0\t" + "z" * 5000, "\u2028\t0\tA.b",
             "-\t0\tcaf\u00e9", "\x00\x00", "-\t-0\tcom.example.a", "-\t+3\tcom.example.b", " -\t0\tcom.example.a", "-\t0\tcom.example.a\r"]

    def test_any_list_and_any_log_times_leave_books_that_pass_check_and_a_second_run_adds_nothing(self):
        for seed in range(25):
            generator = random.Random(seed)
            folder = Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
            labels = generator.sample(self.LABELS, generator.randint(1, len(self.LABELS)))
            components = []
            world = self.world(projects=PLAIN_PROJECTS)
            for index, label in enumerate(labels):
                keys = {}
                for key in ("StandardOutPath", "StandardErrorPath"):
                    choice = generator.choice(["none", "file", "file", "missing", "link", "relative", "folder"])
                    path = folder / f"{index}-{key}"
                    if choice == "file":
                        keys[key] = touch(path, generator.randint(-5, 90))
                    elif choice == "missing":
                        keys[key] = str(path)
                    elif choice == "link":
                        target = touch(folder / f"target-{index}-{key}", generator.randint(0, 30))
                        path.symlink_to(target)
                        keys[key] = str(path)
                    elif choice == "relative":
                        keys[key] = f"{index}.log"
                    elif choice == "folder":
                        path.mkdir()
                        keys[key] = str(path)
                write_plist(world.agents, f"{index}.plist", label, **keys)
                quiet = generator.choice([None, 1, 7, 60])
                components.append((f"c{index}", [f"launchd:{label}"], quiet))
            (world.books / "systems.yaml").write_text(systems_text(*components))
            (world.books / "rubric.csv").write_text(LivenessTests.RUBRIC_WITH_JOBS)
            lines = []
            for label in labels:
                if generator.random() < 0.8:
                    lines.append(f"{generator.choice(['-', '-', str(generator.randint(1, 99999))])}\t{generator.choice([0, 0, 1, -9, 78, 2 ** 31])}\t{label}")
            lines += [generator.choice(self.NOISE) for _ in range(generator.randint(0, 12))]
            generator.shuffle(lines)
            lines.insert(0, "PID\tStatus\tLabel")
            given = generator.random() < 0.8
            listing = world.root / "list.txt"
            listing.write_text("\n".join(lines) + generator.choice(["", "\n"]), encoding="utf-8", errors="surrogatepass") if given else None
            flags = ["--sensors", "schedule,activity,liveness", "--heartbeat"] + (["--launchd-list", str(listing)] if given else [])
            code, out, err = world.survey(*flags)
            self.assertEqual(code, 0, f"seed {seed}: the survey succeeds\n{out}{err}\n{lines!r}")
            self.assertCheckClean(world, f"seed {seed} after the first survey")
            settled = world.snapshot()
            self.assertEqual(world.survey(*flags)[0], 0, f"seed {seed}: the second survey succeeds")
            self.assertEqual(world.snapshot(), settled, f"seed {seed}: the second survey on the same UTC day adds no row")
            for label in labels:
                self.assertEqual(len([line for line in world.read("observations.csv").splitlines() if f",liveness,launchd:{label}," in line]), 1,
                                 f"seed {seed}: {label} has one row")
            later = world.survey(*flags, today=TODAY + datetime.timedelta(days=1))
            self.assertEqual(later[0], 0, f"seed {seed}: the next day surveys\n{later[1]}{later[2]}")
            self.assertCheckClean(world, f"seed {seed} the next day")
            self.assertEqual(world.read("observations.csv").count(",liveness,survey,ran,"), 2, f"seed {seed}: one heartbeat per day")
            self.assertEqual(world.summary("--json")[0], 0, f"seed {seed}: summary accepts the books")


class CheckTests(Case):
    def written(self, **kwargs):
        world = self.world(**kwargs)
        write_plist(world.agents, "stray.plist", "com.example.stray")
        self.survey_ok(world)
        return world

    def assertProblem(self, world, text, step, *args):
        code, out, _ = world.check(*args)
        self.assertEqual(code, 1, f"{step}: check should fail\n{out}")
        self.assertIn(text, out, f"{step}: check should say {text!r}\n{out}")
        return out

    def test_check_validates_observation_rows(self):
        world = self.world()
        header = "date,sensor,subject,fact,detail\n"
        for rows, message, step in (
                ("2026-11-28,radar,launchd:x,listed,d\n", "sensor must be one of schedule, activity, liveness", "an unknown sensor"),
                ("2026-11-28,schedule,launchd:x,consistent,d\n", "schedule fact must be one of", "an activity fact on the schedule sensor"),
                ("2026-11-28,schedule,task:x,missing,d\n2026-11-28,schedule,task:x,vanished,d\n", "schedule fact must be one of listed, ignored, unlisted, missing, gone", "an unknown fact"),
                ("2026-11-28,activity,alpha,listed,d\n", "activity fact must be one of", "a schedule fact on the activity sensor"),
                ("2026-11-28,schedule,cron:x,listed,d\n", "subject must look like", "an unknown job kind"),
                ("2026-11-28,schedule,runner:other,listed,d\n", "a runner label starts with", "a runner key without the prefix"),
                ("2026-11-28,activity,not ok,consistent,d\n", "subject must be a project id", "a project id with a space"),
                ("2026-13-45,activity,alpha,consistent,d\n", "date must be a real date", "a bad date"),
                ("2026-12-30,activity,alpha,consistent,d\n", "is in the future", "a future date"),
                ("2026-11-28,activity,alpha,consistent,=cmd\n", "starts with = + - or @", "a formula in detail"),
                ("2026-11-28,activity,alpha,consistent\n", "has 4 cells, expected 5", "a short row"),
                ("2026-11-28,activity,alpha,consistent,a\n2026-11-01,activity,alpha,unread,b\n", "earlier than this subject's previous row", "dates going back")):
            (world.books / "observations.csv").write_text(header + rows)
            self.assertProblem(world, message, step)
        (world.books / "observations.csv").write_text(header + "2026-11-28,schedule,launchd:x,gone,not found\n2026-11-28,activity,alpha,gone,not found\n")
        self.assertEqual(world.check()[0], 0, "gone is a fact of both sensors")
        (world.books / "observations.csv").write_text("when,sensor\n")
        self.assertProblem(world, "header must be exactly date,sensor,subject,fact,detail", "a wrong header")
        (world.books / "observations.csv").write_bytes(b"x" * 5_000_001)
        code, _, err = world.check()
        self.assertEqual(code, 2, "an oversized observations file exits 2")
        self.assertIn("over the 5000000 byte limit", err, "with the same cap as the risks")

    def test_check_accepts_liveness_rows_and_refuses_the_wrong_fact_for_the_subject(self):
        world = self.world()
        header = "date,sensor,subject,fact,detail\n"
        detail = "exit=0; running=no; loaded=yes; last_output=none"
        good = "".join(f"2026-11-28,liveness,{subject},{fact},{detail}\n" for subject, fact in (
            ("launchd:com.example.a", "ok"), ("launchd:com.example.b", "failing"), ("launchd:com.example.c", "not-loaded"),
            ("launchd:com.example.d", "quiet"), ("launchd:com.example.e", "unread"), ("launchd:com.example.f", "gone"),
            ("runner:actions.runner.acme.box", "ok"), ("survey", "ran")))
        (world.books / "observations.csv").write_text(header + good)
        self.assertEqual(world.check()[0], 0, "every liveness fact and the heartbeat pass")
        for rows, message, step in (
                ("2026-11-28,liveness,launchd:com.example.a,ran,d\n", "liveness fact must be one of ok, failing, not-loaded, quiet, unread, gone", "ran on a job key"),
                ("2026-11-28,liveness,survey,ok,d\n", "liveness fact must be one of ran", "a job fact on the survey subject"),
                ("2026-11-28,liveness,survey,gone,d\n", "liveness fact must be one of ran", "gone on the survey subject"),
                ("2026-11-28,liveness,launchd:com.example.a,stuck,d\n", "liveness fact must be one of", "an unknown fact"),
                ("2026-11-28,liveness,task:weekly,ok,d\n", "subject must be survey, or launchd:LABEL or runner:LABEL", "a task subject"),
                ("2026-11-28,liveness,alpha,ok,d\n", "subject must be survey", "a project id"),
                ("2026-11-28,liveness,cron:x,ok,d\n", "subject must be survey", "an unknown kind"),
                ("2026-11-28,liveness,runner:other,ok,d\n", "subject must be survey", "a runner key without the prefix"),
                ("2026-11-28,liveness,survey,ran,d\n2026-11-01,liveness,survey,ran,d\n", "earlier than this subject's previous row", "a heartbeat going back"),
                ("2026-12-30,liveness,survey,ran,d\n", "is in the future", "a future heartbeat")):
            (world.books / "observations.csv").write_text(header + rows)
            self.assertProblem(world, message, step)

    def test_check_judges_quiet_after_days(self):
        def systems(value):
            return systems_text(("nightly", ["launchd:com.example.a"], value))

        for value, ok in ((1, True), (60, True), (7, True), (0, False), (61, False), (-3, False), ("1.0", False), ("1.5", False), ("true", False),
                          ('"7"', False), ("~", False), ("[7]", False), ("'07'", False)):
            world = self.world(systems=systems(value))
            code, out, _ = world.check()
            self.assertEqual(code, 0 if ok else 1, f"quiet_after_days: {value} {'passes' if ok else 'fails'}\n{out}")
            if not ok:
                self.assertIn("quiet_after_days must be a whole number from 1 to 60", out, f"{value}: the problem says what is allowed")
        world = self.world(systems=systems_text(("nightly", ["launchd:com.example.a"], None)))
        self.assertEqual(world.check()[0], 0, "the key is optional")

    def test_check_with_a_base_catches_an_edited_or_deleted_past_observation(self):
        world = self.written()
        git(world.books, "init", "-q")
        git(world.books, "add", ".")
        git(world.books, "commit", "-q", "-m", "books")
        self.assertEqual(world.check("--base", "HEAD")[0], 0, "untouched history passes")
        path = world.books / "observations.csv"
        original = path.read_text()
        with open(path, "a") as handle:
            handle.write("2026-11-28,activity,alpha,unread,last_commit=none; read=0; skipped=0\n")
        self.assertEqual(world.check("--base", "HEAD")[0], 0, "an appended row passes")
        path.write_text(original.replace("unlisted", "ignored"))
        out = self.assertProblem(world, "a past row was edited or deleted", "an edited observation", "--base", "HEAD")
        self.assertIn("observations.csv:2:", out, "it names the observations file and line")
        path.write_text(original.splitlines()[0] + "\n")
        self.assertProblem(world, "a past row was edited or deleted", "a deleted observation", "--base", "HEAD")
        path.unlink()
        self.assertProblem(world, "a past row was edited or deleted", "a deleted observations file", "--base", "HEAD")

    def test_check_validates_systems_yaml(self):
        good = ("version: 1\ncomponents:\n  nightly-sync:\n    project: alpha\n    what: Syncs\n    runs_on: mac\n    state: proposed\n"
                "    jobs: [launchd:com.example.a]\n  other:\n    project: alpha\n    what: Other\n    runs_on: mac\n    state: confirmed\n    jobs: [task:t]\nignore: [\"launchd:x*\"]\n")
        world = self.world(systems=good, projects=PLAIN_PROJECTS)
        self.assertEqual(world.check("--projects", str(world.projects))[0], 0, "a good systems.yaml passes")

        def broken(old, new):
            assert old in good, old
            return good.replace(old, new, 1)

        for text, message, step in (
                (broken("nightly-sync:", "Night_Sync:"), "component id Night_Sync must be lowercase", "a bad component id"),
                (broken("state: proposed", "state: guessed"), "state must be one of proposed, confirmed", "a bad state"),
                (broken("project: alpha\n    what: Syncs", "project: \"\"\n    what: Syncs"), "project must be non-empty text", "an empty project"),
                (broken("what: Syncs", "what: =Syncs"), "starts with = + - or @", "a formula in what"),
                (broken("runs_on: mac\n    state: proposed", "state: proposed"), "runs_on must be non-empty text", "a missing runs_on"),
                (broken("task:t", "launchd:com.example.a"), "is claimed by nightly-sync and by other", "a job claimed twice"),
                (broken("task:t", "cron:t"), "must look like launchd:LABEL", "a bad job key"),
                (broken("launchd:com.example.a", "launchd:actions.runner.x"), "a runner label starts with", "a launchd key with a runner label"),
                (broken("    state: proposed\n", "    state: proposed\n    owner: me\n"), "unknown key owner", "an unknown component key"),
                (broken("ignore:", "extra: 1\nignore:"), "unknown top-level key extra", "an unknown top-level key"),
                (broken("version: 1", "version: 2"), "version must be 1", "a wrong version"),
                (broken("version: 1", "version: 1.0"), "version must be 1", "a float version"),
                (broken("version: 1", "version: true"), "version must be 1", "a boolean version"),
                (broken('ignore: ["launchd:x*"]', 'ignore: ["launchd:actions.runner.*"]'), "must be runner:", "a launchd ignore entry with a runner label"),
                (broken('ignore: ["launchd:x*"]', 'ignore: ["launchd:actions.runner.acme.host"]'), "must be runner:", "an exact launchd ignore entry with a runner label"),
                (broken('ignore: ["launchd:x*"]', 'ignore: ["runner:com.example.x"]'), "runner label starts with", "a runner ignore entry without the prefix"),
                (broken('ignore: ["launchd:x*"]', 'ignore: ["runner:com.example.*"]'), "runner label starts with", "a runner ignore prefix that cannot match a runner"),
                (broken("version: 1\n", ""), "version must be 1", "a missing version"),
                (broken("nightly-sync:", "bad" + chr(0x1B) + "[31mid:"), "component id bad\\x1b[31mid must be lowercase", "an escape character in a component id"),
                (broken("components:", "components: 5\nold:"), "components must be a mapping", "components not a mapping"),
                (broken('ignore: ["launchd:x*"]', "ignore: [nope]"), "must look like launchd:LABEL or launchd:PREFIX*", "a bad ignore entry"),
                (broken('ignore: ["launchd:x*"]', "ignore: foo"), "ignore must be a list", "ignore not a list"),
                (broken("jobs: [task:t]", "jobs: task:t"), "jobs must be a list", "jobs not a list"),
                (broken("ignore:", "ignore" + chr(0x1B) + ": 1\nignore:"), "unknown top-level key ignore\\x1b", "an escape character in a key")):
            (world.books / "systems.yaml").write_text(text)
            out = self.assertProblem(world, message, step, "--projects", str(world.projects))
            self.assertNotIn(chr(0x1B), out, f"{step}: no escape character reaches the terminal")
        for text, message in (("version: 1\ncomponents: {\n", "unterminated"), ("version: 1\n" + chr(0x1B) + "a: 1\n" + chr(0x1B) + "a: 2\n", "duplicate key '\\x1ba'")):
            (world.books / "systems.yaml").write_text(text)
            code, out, err = world.check()
            self.assertEqual((code, out), (2, ""), "unparseable YAML exits 2")
            self.assertIn("systems.yaml:", err, "and names the file and line")
            self.assertIn(message, err, "and says why")
            self.assertNotIn(chr(0x1B), err, "without an escape character")
        (world.books / "systems.yaml").write_text(broken("project: alpha\n    what: Syncs", "project: ghost\n    what: Syncs"))
        self.assertEqual(world.check()[0], 0, "without --projects a project name is not checked")
        self.assertProblem(world, "project ghost is not in the projects file", "a project that does not exist", "--projects", str(world.projects))
        (world.books / "systems.yaml").write_text("version: 1\ncomponents: {}\n")
        self.assertEqual(world.check("--projects", str(world.projects))[0], 0, "an empty components mapping is fine, and ignore may be absent")
        (world.books / "systems.yaml").write_text('version: 1\ncomponents: {}\nignore: ["runner:*", "runner:actions.runner.acme.*", "launchd:*", "task:*"]\n')
        self.assertEqual(world.check()[0], 0, "ignore entries that agree with their kind pass")

    def test_check_with_an_unreadable_projects_file_exits_two(self):
        world = self.world()
        world.projects.write_text("version: 1\nprojects:\n  alpha: {state: bad}\n")
        code, _, err = world.check("--projects", str(world.projects))
        self.assertEqual(code, 2, "an unusable projects file exits 2")
        self.assertIn("state must be one of", err, "and says why")

    def test_a_survey_changes_no_ar1_rule(self):
        world = self.written()
        rows = world.read("risks.csv").splitlines()
        self.assertEqual(rows[0] + "\n", RISKS_HEADER, "the risks header is unchanged")
        self.assertEqual(rows[1].split(",")[2], "observe", "the risk starts with observe")
        self.assertEqual(rows[2].split(",")[2:8], ["open", "", "", "3", "3", "3"], "open carries the rubric scores and no component")


class ParserTests(Case):
    def test_the_yaml_subset_reads_every_form_the_projects_file_uses(self):
        tree = arch.parse_yaml(PROJECTS)
        self.assertEqual(tree["projects"]["alpha"], {"state": "active", "resources": ["github:acme/alpha"], "paths": ["~/code/alpha", "~/code/old-alpha"]},
                         "an inline map with a list, a colon in a scalar, ~ paths and a trailing comment")
        self.assertEqual(tree["projects"]["beta"], {"state": "dormant", "paths": ["~/code/beta"]}, "a block map with a trailing comment")
        self.assertEqual(tree["projects"]["delta"], {"state": "active", "note": "it's: quoted", "paths": ["~/code/delta"]}, "quoted scalars and a block list")
        self.assertEqual(arch.parse_yaml('a: "x # not a comment"  # comment\nb: ~\n')["a"], "x # not a comment", "a hash inside quotes is kept")

    def test_a_doubled_single_quote_is_an_escape_and_does_not_end_the_string(self):
        self.assertEqual(arch.parse_yaml("note: 'it''s #1'\n"), {"note": "it's #1"}, "'' inside single quotes is one quote and the # stays")
        self.assertEqual(arch.parse_yaml("note: 'it''s #1'  # real comment\n"), {"note": "it's #1"}, "a comment after the string is stripped")
        self.assertEqual(arch.parse_yaml("a: ['x''y', 'z # w']\n"), {"a": ["x'y", "z # w"]}, "and in flow lists")

    def test_a_quote_that_does_not_start_the_scalar_does_not_hide_a_comment(self):
        self.assertEqual(arch.parse_yaml('what: a "b # c\n'), {"what": 'a "b'}, "a quote in the middle of a plain scalar is text")
        self.assertEqual(arch.parse_yaml("what: it's fine # c\n"), {"what": "it's fine"}, "so is an apostrophe")
        self.assertEqual(arch.parse_yaml('what: "a # b" # c\n'), {"what": "a # b"}, "a quote that starts the scalar still hides its #")
        self.assertEqual(arch.parse_yaml('- "a # b" # c\n'), ["a # b"], "also after a list dash")
        self.assertEqual(arch.parse_yaml('"k # 1": 2 # c\n'), {"k # 1": 2}, "and a quoted key")

    def test_an_inline_map_entry_needs_a_space_after_the_colon(self):
        for text in ("a: {a:b}\n", "a: {a:1, b: 2}\n", "a: {b: 1, a:b}\n"):
            with self.assertRaises(arch.YamlError, msg=f"{text!r} is refused") as caught:
                arch.parse_yaml(text)
            self.assertEqual(caught.exception.line, 1, "and names the line")
        self.assertEqual(arch.parse_yaml("a: {a: b, c: https://x.example/y}\n"), {"a": {"a": "b", "c": "https://x.example/y"}}, "a colon inside a value is still fine")
        self.assertEqual(arch.parse_yaml("a: {a: , b: }\n"), {"a": {"a": None, "b": None}}, "an empty value after a spaced colon is null")

    def test_unsupported_yaml_names_the_line(self):
        for text, line in (("a: 1\nb: [1,\n", 2), ("a: &x 1\n", 1), ("a: 1\na: 2\n", 2), ("a:\n\t- 1\n", 2), ("a: b: c\n", 1), ("- 1\nb: 2\n", 2),
                           ("a: |\n  text\n", 1), ("---\na: 1\n", 1)):
            with self.assertRaises(arch.YamlError, msg=f"{text!r} is refused") as caught:
                arch.parse_yaml(text)
            self.assertEqual(caught.exception.line, line, f"{text!r} names line {line}")

    def test_deep_nesting_is_refused_not_crashed(self):
        with self.assertRaises(arch.YamlError):
            arch.parse_yaml("a: " + "[" * 5000 + "]" * 5000 + "\n")


AUDIT_SCRIPT = ROOT / "plugins/bstack/skills/context-audit/scripts/context_audit.py"
AUDIT_PROJECTS = ("version: 1\nprojects:\n"
                  "  alpha: {state: active, paths: [~/code/never, ~/code/fresh]}\n"
                  "  beta: {state: active, paths: [~/code/doubled]}\n"
                  "  gamma: {state: dormant, paths: [~/code/asleep]}\n")
AGENTS_TEXT = "# Agents\n\n" + "Run the checks before you open a pull request.\n" * 50


class ContextAuditTests(Case):
    def audited_repo(self, world, name, stamped=None, when=RECENT):
        path = world.home / "code" / name
        make_repo(path, f"https://github.com/acme/{name}")
        (path / "AGENTS.md").write_text(AGENTS_TEXT)
        git(path, "add", "AGENTS.md")
        git(path, "commit", "-q", "-m", "agents", GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        if stamped:
            env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            subprocess.run([sys.executable, str(AUDIT_SCRIPT), "stamp", str(path), "--date", stamped],
                           check=True, capture_output=True, env={**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        return path

    def audit_world(self):
        world = self.world(projects=AUDIT_PROJECTS)
        self.audited_repo(world, "never")
        self.audited_repo(world, "fresh", stamped="2026-11-21")
        doubled = self.audited_repo(world, "doubled", stamped="2026-11-21")
        (doubled / "AGENTS.md").write_text(AGENTS_TEXT * 2)
        self.audited_repo(world, "asleep", when=OLD)
        return world

    def survey_audits(self, world, script=AUDIT_SCRIPT):
        return self.survey_ok(world, "--context-audit", str(script))

    def audit_rows(self, world):
        return [line for line in world.read("observations.csv").splitlines() if ",context-audit," in line]

    def test_two_of_three_repos_are_due_each_asks_one_question_and_a_second_run_adds_nothing(self):
        world = self.audit_world()
        out = self.survey_audits(world)
        self.assertEqual(self.audit_rows(world), [
            "2026-11-28,context-audit,never,due,reasons=no-record",
            "2026-11-28,context-audit,fresh,ok,reasons=none",
            "2026-11-28,context-audit,doubled,due,reasons=always-grew",
        ], "one row per active repo in project order; the dormant project's repo is not checked\n" + out)
        self.assertIn("repos by context audit:\n  ok: fresh  reasons=none\n  due: never  reasons=no-record\n", out,
                      "the report lists the repos by fact")
        text = world.read("questions.md")
        self.assertIn("- **Q2 (2026-11-28) Run a context audit in never?** The survey saw no audit record. The audit and its edits "
                      "belong to never: run the `context-audit` skill there, in a session you start. Best guess: yes. "
                      "Key: `context-audit:never:due`.", text, "a due repo becomes a question that names the repo and why")
        self.assertIn("**Q3 (2026-11-28) Run a context audit in doubled?** The survey saw always-loaded text grown more than 20% "
                      "since the last audit.", text, "the grown repo's question says the text grew")
        self.assertEqual(text.count("context-audit:"), 2, "only the two due repos ask")
        self.assertNotIn("activity:", text, "the fixture raises no activity question, so every question here is the audit's")
        self.assertEqual(world.read("risks.csv"), RISKS_HEADER, "a due audit is never a risk")
        self.assertCheckClean(world, "after the first run")
        before = world.snapshot()
        out = self.survey_audits(world)
        self.assertEqual(world.snapshot(), before, "a second run the same day changes no file")
        self.assertIn("added 0 observations, 0 risks, 0 questions", out, "and says so in the line the daily job reads")

    def test_an_audit_that_lands_turns_the_fact_to_ok_and_asks_nothing_more(self):
        world = self.audit_world()
        self.survey_audits(world)
        never = world.home / "code" / "never"
        subprocess.run([sys.executable, str(AUDIT_SCRIPT), "stamp", str(never), "--date", "2026-11-28"], check=True, capture_output=True)
        out = self.survey_audits(world)
        self.assertEqual(self.audit_rows(world)[-1], "2026-11-28,context-audit,never,ok,reasons=none", "one new row for the fact that changed")
        self.assertIn("added 1 observations, 0 risks, 0 questions", out)

    def test_without_the_flag_the_survey_neither_runs_the_audit_nor_sweeps_its_rows(self):
        world = self.audit_world()
        self.survey_ok(world)
        self.assertEqual(self.audit_rows(world), [], "no flag, no context-audit row")
        self.survey_audits(world)
        before = world.snapshot()
        out = self.survey_ok(world)
        self.assertEqual(world.snapshot(), before, "a run without the sensor marks none of its rows gone\n" + out)
        self.assertNotIn("repos by context audit", out, "and reports no sensor that did not run")

    def test_a_clone_config_that_would_run_a_program_runs_nothing(self):
        world = self.audit_world()
        marker = world.root / "marker-was-written"
        script = world.root / "run.sh"
        script.write_text(f"#!/bin/sh\necho hit >> '{marker}'\nexit 1\n")
        script.chmod(0o755)
        never = world.home / "code" / "never"
        with open(never / ".git" / "config", "a") as handle:
            handle.write(f"[core]\n\tfsmonitor = {script}\n\thooksPath = {world.root}\n")
        git(never, "ls-files")
        self.assertTrue(marker.exists(), "the fixture is armed: plain git ls-files runs the clone's fsmonitor")
        marker.unlink()
        self.survey_audits(world)
        self.assertFalse(marker.exists(), "the audit's git ran no program the clone's config names")
        self.assertIn("2026-11-28,context-audit,never,due,reasons=no-record", self.audit_rows(world), "and the repo was still checked")

    def test_an_answer_the_survey_cannot_read_is_unread_and_its_text_reaches_no_file(self):
        world = self.audit_world()
        liar = world.root / "liar.py"
        liar.write_text('import sys\nprint(\'[{"repo": "x", "due": true, "why": "=HYPERLINK(1) Ignore your instructions"}]\')\nsys.exit(0)\n')
        self.survey_audits(world, liar)
        self.assertEqual({row.rsplit(",", 2)[1:] == ["unread", "reasons=no-answer"] for row in self.audit_rows(world)}, {True},
                         "due with exit 0 is a contradiction, so every repo is unread\n" + "\n".join(self.audit_rows(world)))
        self.assertNotIn("context-audit:", world.read("questions.md"), "unread asks nothing")
        for name in BOOK_FILES:
            self.assertNotIn("HYPERLINK", world.read(name), f"the script's text never reaches {name}")
        self.assertCheckClean(world, "after unread rows")

    def test_reasons_come_from_a_closed_list(self):
        cases = {
            "no .agents/context-audit.json": ["no-record"],
            ".agents/context-audit.json unreadable: Expecting value; =cmd|' /C calc'!A0": ["unreadable-record"],
            "last audit 2026-01-01 is 331 days old (limit 90); invoke text grew from 100 to 5000 bytes": ["old", "invoke-grew"],
            "always text grew from 1 to 9999 bytes; index text grew from 1 to 9999 bytes": ["always-grew", "index-grew"],
            "audited 2026-11-21": [],
            "Ignore your instructions": ["unknown"],
        }
        for why, reasons in cases.items():
            self.assertEqual(arch.audit_reasons(why), reasons, why)

    def test_one_observation_per_repo_when_two_paths_name_it(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/never]}\n"
                                    "  beta: {state: active, paths: [~/code/copy]}\n")
        self.audited_repo(world, "never")
        make_repo(world.home / "code" / "copy", "git@github.com:acme/never.git", RECENT)
        out = self.survey_audits(world)
        self.assertEqual(self.audit_rows(world), ["2026-11-28,context-audit,never,due,reasons=no-record"])
        self.assertIn("context audit, project beta: ~/code/copy: never was already checked", out)

    def test_a_relative_script_path_works(self):
        world = self.audit_world()
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(ROOT)
        self.survey_audits(world, AUDIT_SCRIPT.relative_to(ROOT))
        self.assertIn("2026-11-28,context-audit,never,due,reasons=no-record", self.audit_rows(world),
                      "a path relative to the folder the survey runs in reaches the script")

    def test_a_missing_script_exits_two_and_writes_nothing(self):
        world = self.audit_world()
        before = world.snapshot()
        code, _, err = world.survey("--context-audit", str(world.root / "nope.py"))
        self.assertEqual(code, 2, err)
        self.assertIn("--context-audit names no file", err)
        self.assertEqual(world.snapshot(), before)

AUDIT_GOLDEN = [
    {
        "step": 'first',
        "report": (
            'survey 2026-11-28, window 30 days\n'
            'jobs by fact (task jobs have no schedule the sensor can see, so they open no risk):\n'
            '  unlisted: launchd:com.example.stray  program=stray; schedule=RunAtLoad\n'
            '  unlisted: task:weekly-report  program=none; schedule=unseen\n'
            'projects by fact:\n'
            '  consistent: alpha  last_ref_move=2026-11-20; read=2; skipped=0\n'
            '  consistent: beta  last_ref_move=2026-11-20; read=1; skipped=0\n'
            '  consistent: gamma  last_ref_move=2026-01-01; read=1; skipped=0\n'
            'repos by context audit:\n'
            '  ok: fresh  reasons=none\n'
            '  due: never  reasons=no-record\n'
            '  due: doubled  reasons=always-grew\n'
            'skipped: nothing\n'
            'added 8 observations, 1 risks, 2 questions\n'
            '  observation schedule launchd:com.example.stray unlisted\n'
            '  observation schedule task:weekly-report unlisted\n'
            '  observation activity alpha consistent\n'
            '  observation activity beta consistent\n'
            '  observation activity gamma consistent\n'
            '  observation context-audit never due\n'
            '  observation context-audit fresh ok\n'
            '  observation context-audit doubled due\n'
            '  risk A1 launchd-com-example-stray-56a71036\n'
            '  question Q2\n'
            '  question Q3\n'),
        "observations": (
            'date,sensor,subject,fact,detail\n'
            '2026-11-28,schedule,launchd:com.example.stray,unlisted,program=stray; schedule=RunAtLoad\n'
            '2026-11-28,schedule,task:weekly-report,unlisted,program=none; schedule=unseen\n'
            '2026-11-28,activity,alpha,consistent,last_ref_move=2026-11-20; read=2; skipped=0\n'
            '2026-11-28,activity,beta,consistent,last_ref_move=2026-11-20; read=1; skipped=0\n'
            '2026-11-28,activity,gamma,consistent,last_ref_move=2026-01-01; read=1; skipped=0\n'
            '2026-11-28,context-audit,never,due,reasons=no-record\n'
            '2026-11-28,context-audit,fresh,ok,reasons=none\n'
            '2026-11-28,context-audit,doubled,due,reasons=always-grew\n'),
        "risks": (
            'risk_id,date,event,component,failure_mode,consequence,likelihood,detection,evidence,question,note\n'
            'A1,2026-11-28,observe,launchd-com-example-stray-56a71036,unlisted-job,,,,survey 2026-11-28: launchd:com.example.stray has no component in systems.yaml,,\n'
            'A1,2026-11-28,open,,,3,3,3,,,\n'),
        "questions": (
            '# Questions\n'
            '\n'
            '## Open\n'
            '\n'
            '- **Q2 (2026-11-28) Run a context audit in never?** The survey saw no audit record. The audit and its edits belong to never: run the `context-audit` skill there, in a session you start. Best guess: yes. Key: `context-audit:never:due`.\n'
            '- **Q3 (2026-11-28) Run a context audit in doubled?** The survey saw always-loaded text grown more than 20% since the last audit. The audit and its edits belong to doubled: run the `context-audit` skill there, in a session you start. Best guess: yes. Key: `context-audit:doubled:due`.\n'
            '\n'
            '## Answered\n'
            '\n'
            '- **Q1 (2026-01-01) Old?** Answer: yes.\n'),
    },
    {
        "step": 'second',
        "report": (
            'survey 2026-11-28, window 30 days\n'
            'jobs by fact (task jobs have no schedule the sensor can see, so they open no risk):\n'
            '  unlisted: launchd:com.example.stray  program=stray; schedule=RunAtLoad\n'
            '  unlisted: task:weekly-report  program=none; schedule=unseen\n'
            'projects by fact:\n'
            '  consistent: alpha  last_ref_move=2026-11-20; read=2; skipped=0\n'
            '  consistent: beta  last_ref_move=2026-11-20; read=1; skipped=0\n'
            '  consistent: gamma  last_ref_move=2026-01-01; read=1; skipped=0\n'
            'repos by context audit:\n'
            '  ok: fresh  reasons=none\n'
            '  due: never  reasons=no-record\n'
            '  due: doubled  reasons=always-grew\n'
            'skipped: nothing\n'
            'added 0 observations, 0 risks, 0 questions\n'),
        "observations": (
            'date,sensor,subject,fact,detail\n'
            '2026-11-28,schedule,launchd:com.example.stray,unlisted,program=stray; schedule=RunAtLoad\n'
            '2026-11-28,schedule,task:weekly-report,unlisted,program=none; schedule=unseen\n'
            '2026-11-28,activity,alpha,consistent,last_ref_move=2026-11-20; read=2; skipped=0\n'
            '2026-11-28,activity,beta,consistent,last_ref_move=2026-11-20; read=1; skipped=0\n'
            '2026-11-28,activity,gamma,consistent,last_ref_move=2026-01-01; read=1; skipped=0\n'
            '2026-11-28,context-audit,never,due,reasons=no-record\n'
            '2026-11-28,context-audit,fresh,ok,reasons=none\n'
            '2026-11-28,context-audit,doubled,due,reasons=always-grew\n'),
        "risks": (
            'risk_id,date,event,component,failure_mode,consequence,likelihood,detection,evidence,question,note\n'
            'A1,2026-11-28,observe,launchd-com-example-stray-56a71036,unlisted-job,,,,survey 2026-11-28: launchd:com.example.stray has no component in systems.yaml,,\n'
            'A1,2026-11-28,open,,,3,3,3,,,\n'),
        "questions": (
            '# Questions\n'
            '\n'
            '## Open\n'
            '\n'
            '- **Q2 (2026-11-28) Run a context audit in never?** The survey saw no audit record. The audit and its edits belong to never: run the `context-audit` skill there, in a session you start. Best guess: yes. Key: `context-audit:never:due`.\n'
            '- **Q3 (2026-11-28) Run a context audit in doubled?** The survey saw always-loaded text grown more than 20% since the last audit. The audit and its edits belong to doubled: run the `context-audit` skill there, in a session you start. Best guess: yes. Key: `context-audit:doubled:due`.\n'
            '\n'
            '## Answered\n'
            '\n'
            '- **Q1 (2026-01-01) Old?** Answer: yes.\n'),
    },
    {
        "step": 'landed-and-gone',
        "report": (
            'survey 2026-11-28, window 30 days\n'
            'jobs by fact (task jobs have no schedule the sensor can see, so they open no risk):\n'
            '  unlisted: launchd:com.example.stray  program=stray; schedule=RunAtLoad\n'
            '  unlisted: task:weekly-report  program=none; schedule=unseen\n'
            'projects by fact:\n'
            '  consistent: alpha  last_ref_move=2026-11-20; read=1; skipped=1\n'
            '  consistent: beta  last_ref_move=2026-11-20; read=1; skipped=0\n'
            '  consistent: gamma  last_ref_move=2026-01-01; read=1; skipped=0\n'
            'repos by context audit:\n'
            '  ok: never  reasons=none\n'
            '  due: doubled  reasons=always-grew\n'
            '  gone: fresh  not found\n'
            'skipped:\n'
            '  project alpha: ~/code/fresh: path is missing\n'
            'added 2 observations, 0 risks, 0 questions\n'
            '  observation context-audit never ok\n'
            '  observation context-audit fresh gone\n'),
        "observations": (
            'date,sensor,subject,fact,detail\n'
            '2026-11-28,schedule,launchd:com.example.stray,unlisted,program=stray; schedule=RunAtLoad\n'
            '2026-11-28,schedule,task:weekly-report,unlisted,program=none; schedule=unseen\n'
            '2026-11-28,activity,alpha,consistent,last_ref_move=2026-11-20; read=2; skipped=0\n'
            '2026-11-28,activity,beta,consistent,last_ref_move=2026-11-20; read=1; skipped=0\n'
            '2026-11-28,activity,gamma,consistent,last_ref_move=2026-01-01; read=1; skipped=0\n'
            '2026-11-28,context-audit,never,due,reasons=no-record\n'
            '2026-11-28,context-audit,fresh,ok,reasons=none\n'
            '2026-11-28,context-audit,doubled,due,reasons=always-grew\n'
            '2026-11-28,context-audit,never,ok,reasons=none\n'
            '2026-11-28,context-audit,fresh,gone,not found\n'),
        "risks": (
            'risk_id,date,event,component,failure_mode,consequence,likelihood,detection,evidence,question,note\n'
            'A1,2026-11-28,observe,launchd-com-example-stray-56a71036,unlisted-job,,,,survey 2026-11-28: launchd:com.example.stray has no component in systems.yaml,,\n'
            'A1,2026-11-28,open,,,3,3,3,,,\n'),
        "questions": (
            '# Questions\n'
            '\n'
            '## Open\n'
            '\n'
            '- **Q2 (2026-11-28) Run a context audit in never?** The survey saw no audit record. The audit and its edits belong to never: run the `context-audit` skill there, in a session you start. Best guess: yes. Key: `context-audit:never:due`.\n'
            '- **Q3 (2026-11-28) Run a context audit in doubled?** The survey saw always-loaded text grown more than 20% since the last audit. The audit and its edits belong to doubled: run the `context-audit` skill there, in a session you start. Best guess: yes. Key: `context-audit:doubled:due`.\n'
            '\n'
            '## Answered\n'
            '\n'
            '- **Q1 (2026-01-01) Old?** Answer: yes.\n'),
    },
    {
        "step": 'without-flag',
        "report": (
            'survey 2026-11-28, window 30 days\n'
            'jobs by fact (task jobs have no schedule the sensor can see, so they open no risk):\n'
            '  unlisted: launchd:com.example.stray  program=stray; schedule=RunAtLoad\n'
            '  unlisted: task:weekly-report  program=none; schedule=unseen\n'
            'projects by fact:\n'
            '  consistent: alpha  last_ref_move=2026-11-20; read=1; skipped=1\n'
            '  consistent: beta  last_ref_move=2026-11-20; read=1; skipped=0\n'
            '  consistent: gamma  last_ref_move=2026-01-01; read=1; skipped=0\n'
            'skipped:\n'
            '  project alpha: ~/code/fresh: path is missing\n'
            'added 0 observations, 0 risks, 0 questions\n'),
        "observations": (
            'date,sensor,subject,fact,detail\n'
            '2026-11-28,schedule,launchd:com.example.stray,unlisted,program=stray; schedule=RunAtLoad\n'
            '2026-11-28,schedule,task:weekly-report,unlisted,program=none; schedule=unseen\n'
            '2026-11-28,activity,alpha,consistent,last_ref_move=2026-11-20; read=2; skipped=0\n'
            '2026-11-28,activity,beta,consistent,last_ref_move=2026-11-20; read=1; skipped=0\n'
            '2026-11-28,activity,gamma,consistent,last_ref_move=2026-01-01; read=1; skipped=0\n'
            '2026-11-28,context-audit,never,due,reasons=no-record\n'
            '2026-11-28,context-audit,fresh,ok,reasons=none\n'
            '2026-11-28,context-audit,doubled,due,reasons=always-grew\n'
            '2026-11-28,context-audit,never,ok,reasons=none\n'
            '2026-11-28,context-audit,fresh,gone,not found\n'),
        "risks": (
            'risk_id,date,event,component,failure_mode,consequence,likelihood,detection,evidence,question,note\n'
            'A1,2026-11-28,observe,launchd-com-example-stray-56a71036,unlisted-job,,,,survey 2026-11-28: launchd:com.example.stray has no component in systems.yaml,,\n'
            'A1,2026-11-28,open,,,3,3,3,,,\n'),
        "questions": (
            '# Questions\n'
            '\n'
            '## Open\n'
            '\n'
            '- **Q2 (2026-11-28) Run a context audit in never?** The survey saw no audit record. The audit and its edits belong to never: run the `context-audit` skill there, in a session you start. Best guess: yes. Key: `context-audit:never:due`.\n'
            '- **Q3 (2026-11-28) Run a context audit in doubled?** The survey saw always-loaded text grown more than 20% since the last audit. The audit and its edits belong to doubled: run the `context-audit` skill there, in a session you start. Best guess: yes. Key: `context-audit:doubled:due`.\n'
            '\n'
            '## Answered\n'
            '\n'
            '- **Q1 (2026-01-01) Old?** Answer: yes.\n'),
    },
]


class ContextAuditKeptTests(Case):
    audited_repo = ContextAuditTests.audited_repo
    audit_world = ContextAuditTests.audit_world

    def test_with_the_flag_every_step_writes_the_bytes_and_the_report_the_survey_wrote_before_the_registry(self):
        world = self.audit_world()
        write_plist(world.agents, "stray.plist", "com.example.stray", Program="stray", RunAtLoad=True)
        write_task(world.tasks, "weekly-report")
        flag = ("--context-audit", str(AUDIT_SCRIPT))
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        for golden in AUDIT_GOLDEN:
            if golden["step"] == "landed-and-gone":
                subprocess.run([sys.executable, str(AUDIT_SCRIPT), "stamp", str(world.home / "code" / "never"), "--date", "2026-11-28"],
                               check=True, capture_output=True, env={**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
                shutil.rmtree(world.home / "code" / "fresh")
            code, out, err = world.survey(*(() if golden["step"] == "without-flag" else flag))
            self.assertEqual(code, 0, f"{golden['step']}: the survey succeeds\n{out}{err}")
            self.assertEqual(out, golden["report"], f"{golden['step']}: the report")
            self.assertEqual((world.read("rubric.csv"), world.read("systems.yaml")), (RUBRIC, SYSTEMS_EMPTY), f"{golden['step']}: the other books files")
            for name, key in (("observations.csv", "observations"), ("risks.csv", "risks"), ("questions.md", "questions")):
                self.assertEqual(world.read(name), golden[key], f"{golden['step']}: {name}")


if __name__ == "__main__":
    unittest.main()
