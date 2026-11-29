"""Tests for the Head of Architecture's survey (plugins/architecture/skills/arch-books)."""
import contextlib
import datetime
import hashlib
import importlib.util
import io
import os
import plistlib
import random
import shutil
import subprocess
import sys
import tempfile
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
BOOK_FILES = ("risks.csv", "rubric.csv", "observations.csv", "systems.yaml", "questions.md")


def git(path, *args, **env):
    full = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    full.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", **env)
    return subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com",
                           "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, env=full)


def make_repo(path, origin, commit_date=None):
    Path(path).mkdir(parents=True, exist_ok=True)
    git(path, "init", "-q")
    if origin:
        git(path, "remote", "add", "origin", origin)
    if commit_date:
        git(path, "commit", "-q", "--allow-empty", "-m", "c", GIT_AUTHOR_DATE=commit_date, GIT_COMMITTER_DATE=commit_date)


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

    def survey(self, *extra, owner="acme"):
        out, err = io.StringIO(), io.StringIO()
        argv = ["survey", str(self.books), "--projects", str(self.projects), "--owner", owner,
                "--launch-agents", str(self.agents), "--tasks-dir", str(self.tasks), "--home", str(self.home), *extra]
        with mock.patch.object(arch, "utc_today", lambda: TODAY), \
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

    def repo(self, name, origin, commit_date=None):
        make_repo(self.home / "code" / name, origin, commit_date)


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
        self.assertEqual(len(rows), 4, "two unlisted jobs open two risks of two rows each")
        evidence = [line for line in rows if ",observe," in line]
        self.assertEqual(sum("launchd:com.example.stray has no component in systems.yaml" in line for line in evidence), 1,
                         "the stray plist gets one observe row naming the job key")
        self.assertEqual(sum("task:stray-task has no component" in line for line in evidence), 1, "the stray task gets one")
        observations = world.read("observations.csv")
        for expected in ("schedule,launchd:com.example.listed,listed,program=run-listed; schedule=StartInterval",
                         "schedule,launchd:com.example.stray,unlisted,\"program=stray; schedule=KeepAlive,RunAtLoad\"",
                         "schedule,launchd:com.vendor.updater,ignored,", "schedule,launchd:com.vendor.helper,ignored,",
                         "schedule,task:weekly-report,listed,program=none; schedule=unseen"):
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
            + "A4,2026-11-01,observe,stray,unlisted-job,,,,seen,,\n"
            + "A4,2026-11-01,open,,,3,3,3,,,\n"
            + "A4,2026-11-02,propose,,,,,,,Q1,\n"
            + "A4,2026-11-03,decline,,,,,,not mine,Q1,\n")
        before = world.snapshot()
        self.survey_ok(world)
        self.assertEqual(world.snapshot()["risks.csv"], before["risks.csv"], "a declined risk for the component blocks a second one")
        self.assertIn(",launchd:stray,unlisted,", world.read("observations.csv"), "the job is still observed")

    def test_two_labels_with_the_same_slug_get_different_components(self):
        world = self.world()
        for index, label in enumerate(("A.b", "a-b", "a_b")):
            write_plist(world.agents, f"p{index}.plist", label)
        self.survey_ok(world)
        components = {line.split(",")[3] for line in world.read("risks.csv").splitlines()[1:] if ",observe," in line}
        digest = lambda label: hashlib.sha256(f"launchd:{label}".encode()).hexdigest()[:8]
        self.assertEqual(components, {"a-b", f"a-b-{digest('A.b')}", f"a-b-{digest('a_b')}"}, "the plain label keeps its name; the others get a hash")
        self.assertCheckClean(world, "after colliding slugs")

    def test_an_empty_slug_and_a_long_label_get_a_valid_component(self):
        world = self.world()
        long_label = "a." * 40
        write_plist(world.agents, "dots.plist", "...")
        write_plist(world.agents, "long.plist", long_label)
        self.survey_ok(world)
        risks = world.read("risks.csv")
        self.assertIn("job-" + hashlib.sha256(b"launchd:...").hexdigest()[:8], risks, "an empty slug becomes job-<hash>")
        slug = "a-" * 39 + "a"
        expected = slug[:55].rstrip("-") + "-" + hashlib.sha256(f"launchd:{long_label}".encode()).hexdigest()[:8]
        self.assertIn(expected, risks, "a long slug is cut to 55 characters before the hash")
        self.assertCheckClean(world, "after odd labels")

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
        for filename in list(hostile) + ["garbage.plist", "nolabel.plist", "badprogram.plist"]:
            self.assertIn(f"launchd {filename}:", out, f"{filename} is skipped and named")
        self.assertIn("bad\\x1b[0mname.plist", out, "a file name with control characters is named in escaped form")
        everything = out + err + "".join((world.books / name).read_text() for name in BOOK_FILES if (world.books / name).exists())
        for char in everything:
            self.assertFalse(char != "\n" and unicodedata.category(char) in arch.BAD_CATEGORIES, f"no control or invisible character {char!r} is printed or written")
        self.assertEqual(world.read("observations.csv").count("\n"), 2, "only the good plist is observed")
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
        self.assertIn("activity,alpha,consistent,last_commit=2026-11-20; read=1; skipped=5", world.read("observations.csv"),
                      "only the readable clone counts, and five skips are counted")

    def test_a_project_with_no_readable_clone_is_unread(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/missing]}\n  beta: {state: active}\n")
        self.survey_ok(world)
        observations = world.read("observations.csv")
        self.assertIn("activity,alpha,unread,last_commit=none; read=0; skipped=1", observations, "all paths skipped")
        self.assertIn("activity,beta,unread,last_commit=none; read=0; skipped=0", observations, "no paths at all")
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
        self.assertIn("activity,alpha,consistent,last_commit=2026-10-29; read=2; skipped=0", observations, "30 days ago is inside the window, the newest clone counts")
        self.assertIn("activity,beta,dormant-busy,last_commit=2026-11-20; read=1; skipped=0", observations, "a dormant project with a recent commit is busy")
        self.assertIn("activity,delta,active-quiet,last_commit=2026-10-28; read=1; skipped=0", observations, "31 days ago is outside the window")
        self.assertIn("activity,gamma,unread,", observations, "a proposed project with no clone is unread")
        self.survey_ok(world, "--window-days", "40")
        self.assertIn("activity,delta,consistent,", world.read("observations.csv"), "the fact follows the window")

    def test_a_proposed_project_with_a_clone_is_consistent(self):
        world = self.world(projects="version: 1\nprojects:\n  gamma: {state: proposed, paths: [~/code/gamma]}\n")
        world.repo("gamma", "https://github.com/acme/gamma", OLD)
        self.survey_ok(world)
        self.assertIn("activity,gamma,consistent,last_commit=2026-01-01", world.read("observations.csv"), "proposed and readable is consistent")

    def test_a_repo_with_no_commit_is_read_with_no_last_commit(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/fresh]}\n")
        world.repo("fresh", "https://github.com/acme/fresh")
        self.survey_ok(world)
        self.assertIn("activity,alpha,active-quiet,last_commit=none; read=1; skipped=0", world.read("observations.csv"), "no commit is quiet")

    def test_git_is_run_with_the_safe_environment_and_arguments(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/alpha]}\n")
        world.repo("alpha", "https://github.com/acme/alpha", RECENT)
        calls = []
        real = subprocess.run

        def spy(command, **kwargs):
            calls.append((command, kwargs))
            return real(command, **kwargs)

        with mock.patch.object(arch.subprocess, "run", spy), mock.patch.dict(os.environ, {"GIT_DIR": "/elsewhere", "GIT_SSH_COMMAND": "evil"}):
            self.survey_ok(world)
        self.assertEqual(len(calls), 2, "one remote lookup and one log, nothing else")
        for command, kwargs in calls:
            self.assertIsInstance(command, list, "no shell")
            self.assertEqual(command[:2], ["git", "-C"], "git runs in the project folder")
            self.assertIn("core.fsmonitor=false", command, "fsmonitor is off")
            self.assertIn("diff.external=", command, "external diff is off")
            env = kwargs["env"]
            self.assertEqual((env["GIT_CONFIG_GLOBAL"], env["GIT_CONFIG_NOSYSTEM"], env["GIT_TERMINAL_PROMPT"]), (os.devnull, "1", "0"), "config and prompts are off")
            self.assertEqual(env["GIT_CEILING_DIRECTORIES"], str(world.home / "code"), "discovery stops at the parent")
            self.assertNotIn("GIT_DIR", env, "inherited GIT_ variables are dropped")
            self.assertNotIn("GIT_SSH_COMMAND", env, "all inherited GIT_ variables are dropped")
            self.assertTrue(kwargs["timeout"] > 0, "git has a timeout")
        self.assertEqual(calls[1][0][-4:], ["log", "--all", "-1", "--format=%cI"], "the log is read only after the origin passed")

    def test_the_log_is_not_read_when_the_origin_fails(self):
        world = self.world(projects="version: 1\nprojects:\n  alpha: {state: active, paths: [~/code/alpha]}\n")
        world.repo("alpha", "https://github.com/other/alpha", RECENT)
        calls = []
        real = subprocess.run
        with mock.patch.object(arch.subprocess, "run", lambda command, **kw: (calls.append(command), real(command, **kw))[1]):
            self.survey_ok(world)
        self.assertEqual(len(calls), 1, "only the origin lookup runs")
        self.assertIn("remote", calls[0], "and it is the remote lookup")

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
        self.assertIn("- **Q2 (2026-11-28) Is alpha still active?** The survey saw last_commit=2026-01-01; read=1; skipped=0. Best guess: dormant. Key: `activity:alpha:active-quiet`.", text,
                      "the active-quiet question has the fixed shape and numbers after the highest Q in the file")
        self.assertIn("- **Q3 (2026-11-28) Is beta still dormant?** The survey saw last_commit=2026-11-20; read=1; skipped=0. Best guess: active. Key: `activity:beta:dormant-busy`.", text,
                      "the dormant-busy question follows")
        self.assertLess(text.index("Q3 (2026"), text.index("## Answered"), "both go at the end of the Open section")
        self.assertEqual(world.read("risks.csv"), RISKS_HEADER, "a contradiction opens no risk")
        before = world.snapshot()
        self.survey_ok(world)
        self.assertEqual(world.snapshot(), before, "a rerun adds nothing")

    def test_a_key_already_in_the_file_adds_nothing_even_when_answered(self):
        world = self.quiet_world()
        (world.books / "questions.md").write_text(QUESTIONS + "\n- **Q9 (2026-02-02) Is alpha still active?** Answer: yes. Key: `activity:alpha:active-quiet`.\n")
        self.survey_ok(world)
        text = world.read("questions.md")
        self.assertEqual(text.count("activity:alpha:active-quiet"), 1, "one question per key string, ever")
        self.assertIn("**Q10 (2026-11-28) Is beta still dormant?**", text, "numbering follows the highest Q anywhere in the file")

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
        self.assertEqual(block["counts"]["schedule"], {"listed": 0, "ignored": 0, "unlisted": 1, "missing": 0}, "counts by sensor and fact")
        self.assertEqual(block["counts"]["activity"]["active-quiet"], 1, "activity counts too")
        self.assertEqual([(item["sensor"], item["subject"], item["fact"]) for item in block["latest"]],
                         [("activity", "alpha", "active-quiet"), ("activity", "beta", "unread"), ("schedule", "launchd:com.example.stray", "unlisted")],
                         "the latest row per key, sorted")
        code, text, _ = world.summary()
        self.assertIn("observations: schedule listed 0, ignored 0, unlisted 1, missing 0; activity consistent 0, active-quiet 1, dormant-busy 0, unread 1\n", text,
                      "text output gets one line of counts")
        self.assertEqual(world.summary()[1], text, "and is stable")

    def test_summary_without_observations_still_has_the_block(self):
        world = self.world()
        import json
        block = json.loads(world.summary("--json")[1])["observations"]
        self.assertEqual((block["latest"], block["counts"]["schedule"]["listed"]), ([], 0), "an empty block, not a missing one")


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
            for path in list(world.agents.glob("*.plist"))[::2]:
                path.unlink()
            self.assertEqual(world.survey()[0], 0, f"seed {seed}: a changed tree surveys")
            self.assertCheckClean(world, f"seed {seed} after the tree changed")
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
                ("2026-11-28,radar,launchd:x,listed,d\n", "sensor must be one of schedule, activity", "an unknown sensor"),
                ("2026-11-28,schedule,launchd:x,consistent,d\n", "schedule fact must be one of", "an activity fact on the schedule sensor"),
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
        (world.books / "observations.csv").write_text("when,sensor\n")
        self.assertProblem(world, "header must be exactly date,sensor,subject,fact,detail", "a wrong header")
        (world.books / "observations.csv").write_bytes(b"x" * 5_000_001)
        code, _, err = world.check()
        self.assertEqual(code, 2, "an oversized observations file exits 2")
        self.assertIn("over the 5000000 byte limit", err, "with the same cap as the risks")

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

    def test_unsupported_yaml_names_the_line(self):
        for text, line in (("a: 1\nb: [1,\n", 2), ("a: &x 1\n", 1), ("a: 1\na: 2\n", 2), ("a:\n\t- 1\n", 2), ("a: b: c\n", 1), ("- 1\nb: 2\n", 2),
                           ("a: |\n  text\n", 1), ("---\na: 1\n", 1)):
            with self.assertRaises(arch.YamlError, msg=f"{text!r} is refused") as caught:
                arch.parse_yaml(text)
            self.assertEqual(caught.exception.line, line, f"{text!r} names line {line}")

    def test_deep_nesting_is_refused_not_crashed(self):
        with self.assertRaises(arch.YamlError):
            arch.parse_yaml("a: " + "[" * 5000 + "]" * 5000 + "\n")


if __name__ == "__main__":
    unittest.main()
