"""Tests for the risk commands and the books lock (plugins/architecture/skills/arch-books)."""
import contextlib
import datetime
import errno
import importlib.util
import io
import json
import os
import plistlib
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/architecture/skills/arch-books/scripts/arch.py"

spec = importlib.util.spec_from_file_location("arch_risk_under_test", SCRIPT)
arch = importlib.util.module_from_spec(spec)
sys.modules["arch_risk_under_test"] = arch
spec.loader.exec_module(arch)

TODAY = datetime.date(2026, 11, 28)
RUBRIC = (
    "failure_mode,consequence,likelihood,detection,why\n"
    "single-host,4,2,2,one machine runs it\n"
    "unlisted-job,3,3,3,a job runs that no component claims\n"
    "stale-pin,2,2,2,an old pin\n"
)
RISKS_HEADER = ",".join(arch.RISK_COLUMNS) + "\n"
BOOK_FILES = ("risks.csv", "rubric.csv", "observations.csv", "systems.yaml", "questions.md")
QUESTIONS = "# Questions\n\n## Open\n\n## Answered\n"


class Books:
    def __init__(self, test):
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
        (self.books / "systems.yaml").write_text("version: 1\ncomponents: {}\n")
        (self.books / "questions.md").write_text(QUESTIONS)
        self.projects.write_text("version: 1\nprojects:\n  alpha:\n    state: active\n    paths: [~/code/alpha]\n")

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(arch, "utc_today", lambda: TODAY), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = arch.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def risk(self, event, *flags):
        return self.call("risk", event, str(self.books), *flags)

    def check(self):
        return self.call("check", str(self.books))

    def summary(self):
        return self.call("summary", str(self.books), "--json")

    def survey(self, *extra):
        return self.call("survey", str(self.books), "--projects", str(self.projects), "--owner", "acme",
                         "--launch-agents", str(self.agents), "--tasks-dir", str(self.tasks),
                         "--home", str(self.home), *extra)

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        return subprocess.run(["git", "-C", str(self.books), "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, env=env)

    def commit(self, message="books"):
        if not (self.books / ".git").exists():
            self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-q", "-m", message)

    def snapshot(self):
        names = sorted(path.name for path in self.books.iterdir())
        return {name: (self.books / name).read_bytes() for name in names if (self.books / name).is_file()}

    def propose_file(self, risk_id, question):
        from tests.test_arch_proposals import bare_proposal
        (self.books / "proposals").mkdir(exist_ok=True)
        (self.books / "proposals" / f"{question}.json").write_text(json.dumps(bare_proposal(risk_id, question)))

    def rows(self):
        return arch.read_table("risks.csv", (self.books / "risks.csv").read_bytes(), arch.RISK_COLUMNS)[0]

    def add_job(self, label="com.example.stray"):
        (self.agents / "stray.plist").write_bytes(plistlib.dumps({"Label": label, "Program": "/bin/stray"}))


LADDER = {
    "observed": [("observe", "--component", "nightly-sync", "--failure-mode", "single-host", "--evidence", "seen on one host")],
    "open": [("open", "--id", "A1")],
    "proposed": [("propose", "--id", "A1", "--question", "Q1")],
    "accepted": [("accept", "--id", "A1", "--question", "Q1", "--evidence", "the user said yes")],
    "declined": [("decline", "--id", "A1", "--question", "Q1", "--evidence", "the user said no")],
    "mitigating": [("mitigate", "--id", "A1", "--evidence", "R12")],
    "closed": [("close", "--id", "A1", "--evidence", "receipt: probe failed before and passes after")],
}
PATHS = {
    "observed": ("observed",),
    "open": ("observed", "open"),
    "proposed": ("observed", "open", "proposed"),
    "accepted": ("observed", "open", "proposed", "accepted"),
    "declined": ("observed", "open", "proposed", "declined"),
    "mitigating": ("observed", "open", "proposed", "accepted", "mitigating"),
    "closed": ("observed", "open", "proposed", "accepted", "mitigating", "closed"),
}
OBSERVE = LADDER["observed"][0]

LEGAL = {
    "observe": ("unseen", OBSERVE[1:]),
    "open": ("observed", ("--id", "A1")),
    "rescore": ("open", ("--id", "A1", "--consequence", "3", "--likelihood", "3", "--detection", "2",
                         "--evidence", "the user judged it worse", "--question", "Q2")),
    "propose": ("open", ("--id", "A1", "--question", "Q1")),
    "accept": ("proposed", ("--id", "A1", "--question", "Q1", "--evidence", "the user said yes")),
    "decline": ("proposed", ("--id", "A1", "--question", "Q1", "--evidence", "the user said no")),
    "mitigate": ("accepted", ("--id", "A1", "--evidence", "R12")),
    "close": ("mitigating", ("--id", "A1", "--evidence", "receipt: probe failed before and passes after")),
    "reopen": ("closed", ("--id", "A1", "--evidence", "it came back")),
}
ILLEGAL = {
    "observe": [("missing component", "unseen", ("--failure-mode", "single-host", "--evidence", "seen"), "observe needs component"),
                ("failure mode not in the rubric", "unseen", ("--component", "nightly-sync", "--failure-mode", "no-such-mode", "--evidence", "seen"), "failure_mode no-such-mode is not in rubric.csv"),
                ("no evidence", "unseen", ("--component", "nightly-sync", "--failure-mode", "single-host"), "observe needs evidence"),
                ("bad text in a cell", "unseen", ("--component", "nightly-sync", "--failure-mode", "single-host", "--evidence", "=1+1"), "starts with = + - or @")],
    "open": [("an unknown id", "observed", ("--id", "A9"), "illegal move: open from unseen"),
             ("already open", "open", ("--id", "A1"), "illegal move: open from open"),
             ("a failure mode with no rubric row would leave no scores", "observed-unscored", ("--id", "A1"), "open needs consequence, likelihood and detection")],
    "rescore": [("no question", "open", ("--id", "A1", "--consequence", "3", "--likelihood", "3", "--detection", "2", "--evidence", "the user said so"), "rescore needs question"),
                ("only two scores", "open", ("--id", "A1", "--consequence", "3", "--likelihood", "3", "--evidence", "the user said so", "--question", "Q2"), "the three scores come together"),
                ("a score out of range", "open", ("--id", "A1", "--consequence", "9", "--likelihood", "3", "--detection", "2", "--evidence", "e", "--question", "Q2"), "consequence must be an integer from 1 to 4"),
                ("an observed risk has nothing to rescore", "observed", ("--id", "A1", "--consequence", "3", "--likelihood", "3", "--detection", "2", "--evidence", "e", "--question", "Q2"), "illegal move: rescore from observed"),
                ("a closed risk keeps its scores", "closed", ("--id", "A1", "--consequence", "3", "--likelihood", "3", "--detection", "2", "--evidence", "e", "--question", "Q2"), "illegal move: rescore from closed")],
    "propose": [("no question", "open", ("--id", "A1",), "propose needs question"),
                ("an unknown id", "open", ("--id", "A7", "--question", "Q1"), "illegal move: propose from unseen"),
                ("not yet opened", "observed", ("--id", "A1", "--question", "Q1"), "illegal move: propose from observed"),
                ("a malformed question", "open", ("--id", "A1", "--question", "7"), "question must look like Q3")],
    "accept": [("a different question than the proposal's", "proposed", ("--id", "A1", "--question", "Q5", "--evidence", "yes"), "accept question must equal the propose question (Q1)"),
               ("no evidence", "proposed", ("--id", "A1", "--question", "Q1"), "accept needs evidence"),
               ("not proposed", "open", ("--id", "A1", "--question", "Q1", "--evidence", "yes"), "illegal move: accept from open")],
    "decline": [("no question", "proposed", ("--id", "A1", "--evidence", "no"), "decline needs question"),
                ("already accepted", "accepted", ("--id", "A1", "--question", "Q1", "--evidence", "no"), "illegal move: decline from accepted")],
    "mitigate": [("no evidence", "accepted", ("--id", "A1",), "mitigate needs evidence"),
                 ("not accepted", "proposed", ("--id", "A1", "--evidence", "R12"), "illegal move: mitigate from proposed"),
                 ("declined", "declined", ("--id", "A1", "--evidence", "R12"), "illegal move: mitigate from declined")],
    "close": [("evidence without a receipt", "mitigating", ("--id", "A1", "--evidence", "the fix merged"), "close evidence must start with receipt:"),
              ("an empty receipt", "mitigating", ("--id", "A1", "--evidence", "receipt:"), "close evidence must start with receipt:"),
              ("not mitigating", "accepted", ("--id", "A1", "--evidence", "receipt: probe passes"), "illegal move: close from accepted"),
              ("an unknown id", "mitigating", ("--id", "A4", "--evidence", "receipt: probe passes"), "illegal move: close from unseen")],
    "reopen": [("not declined or closed", "open", ("--id", "A1", "--evidence", "changed"), "illegal move: reopen from open"),
               ("no evidence", "closed", ("--id", "A1"), "reopen needs evidence")],
}


class Case(unittest.TestCase):
    def books_at(self, state):
        books = Books(self)
        unscored = state == "observed-unscored"
        for step in PATHS.get("observed" if unscored else state, ()):
            for event, *flags in LADDER[step]:
                code, out, err = books.risk(event, *flags)
                self.assertEqual(code, 0, f"setup: {event} on the way to {state} must succeed\n{out}{err}")
        if unscored:
            (books.books / "rubric.csv").write_text(RUBRIC.replace("single-host,4,2,2,one machine runs it\n", ""))
        return books


class EachEventTests(Case):
    def test_every_event_has_a_legal_and_an_illegal_case(self):
        self.assertEqual(set(LEGAL), set(arch.EVENTS), "each of the nine events has a legal case")
        self.assertEqual(set(ILLEGAL), set(arch.EVENTS), "and an illegal one")

    def test_the_legal_case_for_each_event_appends_one_row_and_check_passes(self):
        for event, (state, flags) in LEGAL.items():
            with self.subTest(event=event):
                books = self.books_at(state)
                before = len(books.rows())
                code, out, err = books.risk(event, *flags)
                self.assertEqual(code, 0, f"{event} from {state} is legal\n{out}{err}")
                self.assertEqual(len(books.rows()), before + 1, f"{event} appends exactly one row")
                last = books.rows()[-1].cells
                self.assertEqual((last["event"], last["date"]), (event, "2026-11-28"), "the row carries its event and today's date")
                self.assertIn(last["risk_id"], out, "the output names the id the row went to")
                code, out, _ = books.check()
                self.assertEqual(code, 0, f"check passes after {event}\n{out}")
                self.assertFalse((books.books / ".arch.lock").exists(), "the lock is gone")

    def test_each_illegal_case_exits_one_and_changes_no_byte(self):
        for event, cases in ILLEGAL.items():
            for why, state, flags, reason in cases:
                with self.subTest(event=event, why=why):
                    books = self.books_at(state)
                    before = books.snapshot()
                    code, out, err = books.risk(event, *flags)
                    self.assertEqual(code, 1, f"{event}: {why} exits 1\n{out}{err}")
                    self.assertIn("problems", out, "and prints the problems")
                    self.assertIn(reason, out, f"{event}: {why} is refused for the stated reason")
                    self.assertEqual(books.snapshot(), before, f"{event}: {why} leaves every file in the books folder byte-identical, with no lock left behind")

    def test_observe_takes_the_next_free_id_and_prints_it(self):
        books = Books(self)
        for expected in ("A1", "A2"):
            code, out, err = books.risk("observe", "--component", "nightly-sync", "--failure-mode", "stale-pin", "--evidence", "seen")
            self.assertEqual((code, out), (0, f"added {expected} observe\n"), f"the next free id is {expected}\n{err}")
        (books.books / "risks.csv").write_text((books.books / "risks.csv").read_text() + "A7,2026-11-01,observe,gap,stale-pin,,,,seen,,\n")
        code, out, _ = books.risk("observe", "--component", "nightly-sync", "--failure-mode", "stale-pin", "--evidence", "seen")
        self.assertEqual(out, "added A8 observe\n", "ids are never reused after a gap")
        code, out, err = books.risk("observe", "--id", "A3", "--component", "x", "--failure-mode", "stale-pin", "--evidence", "seen")
        self.assertEqual((code, out), (2, ""), "observe refuses a chosen id with exit 2")

    def test_open_takes_its_scores_from_the_rubric_and_never_from_flags(self):
        books = self.books_at("observed")
        code, out, _ = books.risk("open", "--id", "A1", "--consequence", "1", "--likelihood", "1", "--detection", "1")
        self.assertEqual(code, 2, "scores on open are bad arguments")
        self.assertEqual(len(books.rows()), 1, "and nothing was written")
        self.assertEqual(books.risk("open", "--id", "A1")[0], 0, "open succeeds with no scores")
        cells = books.rows()[-1].cells
        self.assertEqual((cells["consequence"], cells["likelihood"], cells["detection"]), ("4", "2", "2"), "the scores are the rubric row for single-host")

    def test_every_event_but_observe_needs_an_id(self):
        books = self.books_at("open")
        before = books.snapshot()
        for event in arch.EVENTS:
            if event == "observe":
                continue
            code, out, err = books.risk(event, "--evidence", "e", "--question", "Q1")
            self.assertEqual((code, out), (2, ""), f"{event} without --id exits 2")
            self.assertIn("--id", err, "and says why")
        self.assertEqual(books.snapshot(), before, "nothing was written")

    def test_dry_run_prints_the_row_and_writes_nothing(self):
        books = self.books_at("open")
        before = books.snapshot()
        code, out, _ = books.risk("propose", "--id", "A1", "--question", "Q1", "--dry-run")
        self.assertEqual(code, 0, "a legal row passes a dry run")
        self.assertIn("would add: A1,2026-11-28,propose", out, "and the row is printed")
        code, out, _ = books.risk("close", "--id", "A1", "--evidence", "x", "--dry-run")
        self.assertEqual(code, 1, "an illegal row fails a dry run too")
        self.assertEqual(books.snapshot(), before, "neither wrote anything")

    def test_books_that_already_fail_check_take_no_row(self):
        books = self.books_at("open")
        with open(books.books / "risks.csv", "a") as handle:
            handle.write("A1,2026-11-01,open,,,,,,,,\n")
        before = books.snapshot()
        code, out, _ = books.risk("propose", "--id", "A1", "--question", "Q1")
        self.assertEqual(code, 1, "the same judge that fails check refuses the append")
        self.assertEqual(books.snapshot(), before, "and no byte changed")

    def test_unusable_books_exit_two(self):
        books = Books(self)
        code, _, _ = books.call("risk", "observe", str(books.root / "missing"), "--component", "x", "--failure-mode", "stale-pin", "--evidence", "e")
        self.assertEqual(code, 2, "a missing folder exits 2")
        (books.books / "rubric.csv").unlink()
        self.assertEqual(books.risk("observe", "--component", "x", "--failure-mode", "stale-pin", "--evidence", "e")[0], 2, "a missing rubric exits 2")

    def test_a_file_that_changed_after_it_was_read_is_not_overwritten(self):
        books = self.books_at("open")
        real = arch.write_atomic

        def raced(root, name, data, expected):
            (root / name).write_text((root / name).read_text() + "A1,2026-11-28,propose,,,,,,,Q9,\n")
            return real(root, name, data, expected)

        with mock.patch.object(arch, "write_atomic", raced):
            code, _, err = books.risk("propose", "--id", "A1", "--question", "Q1")
        self.assertEqual(code, 2, "a changed file exits 2")
        self.assertEqual(books.rows()[-1].cells["question"], "Q9", "and the other writer's row is the one that stands")
        self.assertFalse((books.books / ".arch.lock").exists(), "the lock is gone")


class PropertyTests(Case):
    ARGUMENTS = {
        "observe": lambda r, ids: ["--component", r.choice(["nightly-sync", "feed", "feed", "Bad Name", ""]),
                                   "--failure-mode", r.choice(["single-host", "stale-pin", "stale-pin", "nope", ""]),
                                   "--evidence", r.choice(["seen", "seen", "seen", "", "=bad", " padded "])],
        "open": lambda r, ids: [],
        "rescore": lambda r, ids: ["--consequence", r.choice(["1", "3", "4", "9"]), "--likelihood", r.choice(["2", "4", ""]),
                                   "--detection", r.choice(["1", "3"]), "--evidence", r.choice(["answer", ""]), "--question", r.choice(["Q1", "Q2", ""])],
        "propose": lambda r, ids: ["--question", r.choice(["Q1", "Q2", "", "x"])],
        "accept": lambda r, ids: ["--question", r.choice(["Q1", "Q2", ""]), "--evidence", r.choice(["yes", ""])],
        "decline": lambda r, ids: ["--question", r.choice(["Q1", "Q2", ""]), "--evidence", r.choice(["no", ""])],
        "mitigate": lambda r, ids: ["--evidence", r.choice(["R12", ""])],
        "close": lambda r, ids: ["--evidence", r.choice(["receipt: probe passes", "receipt:", "merged", ""])],
        "reopen": lambda r, ids: ["--evidence", r.choice(["changed", ""])],
    }
    NEXT = {"observed": "open", "open": "propose", "proposed": "accept", "accepted": "mitigate",
            "mitigating": "close", "closed": "reopen", "declined": "reopen"}
    GOOD = {"open": [], "propose": ["--question", "Q1"], "accept": ["--question", "Q1", "--evidence", "yes"],
            "mitigate": ["--evidence", "R12"], "close": ["--evidence", "receipt: probe passes"], "reopen": ["--evidence", "changed"]}

    def assertNoUnreceiptedClose(self, books, step):
        for row in books.rows():
            if row.cells["event"] == "close":
                self.assertTrue(arch.receipt(row.cells["evidence"]), f"{step}: line {row.line} closes {row.cells['risk_id']} without a receipt")

    def test_the_close_check_looks_at_every_close_row(self):
        books = self.books_at("closed")
        self.assertNoUnreceiptedClose(books, "a receipted close")
        self.assertEqual(books.risk("reopen", "--id", "A1", "--evidence", "it came back")[0], 0)
        for path in ("propose", "accept", "mitigate"):
            flags = {"propose": ("--question", "Q3"), "accept": ("--question", "Q3", "--evidence", "yes"),
                     "mitigate": ("--evidence", "R13")}[path]
            self.assertEqual(books.risk(path, "--id", "A1", *flags)[0], 0, f"{path} on the second pass")
        before = books.snapshot()
        code, out, _ = books.risk("close", "--id", "A1", "--evidence", "the fix merged")
        self.assertEqual(code, 1, "a second close without a receipt is refused even though an earlier close had one")
        self.assertIn("close evidence must start with receipt:", out)
        self.assertEqual(books.snapshot(), before)
        with open(books.books / "risks.csv", "a") as handle:
            handle.write("A1,2026-11-28,close,,,,,,the fix merged,,\n")
        with self.assertRaises(AssertionError, msg="the helper catches a close row that has no receipt of its own"):
            self.assertNoUnreceiptedClose(books, "a hand-written bad close")

    def test_random_command_sequences_never_corrupt_the_books(self):
        for seed in (1, 2, 3):
            rng = random.Random(seed)
            books = Books(self)
            accepted = refused = 0
            reached = set()
            for number in range(100):
                folded = arch.fold(books.rows(), arch.read_rubric((books.books / "rubric.csv").read_bytes())[0])[0]
                ids = sorted(folded)
                if not ids or rng.random() < 0.1:
                    event, flags = "observe", ["--component", "feed", "--failure-mode", rng.choice(["stale-pin", "single-host"]), "--evidence", "seen"]
                elif rng.random() < 0.5:
                    risk_id = rng.choice(ids)
                    event = self.NEXT[folded[risk_id].state]
                    flags = ["--id", risk_id, *self.GOOD[event]]
                else:
                    event = rng.choice(arch.EVENTS)
                    flags = list(self.ARGUMENTS[event](rng, ids))
                    if event != "observe":
                        flags += ["--id", rng.choice(ids + ["A99", "x1"])] if ids or rng.random() < 0.5 else []
                before = books.snapshot()
                code, out, err = books.risk(event, *flags)
                step = f"seed {seed} step {number}: risk {event} {flags}"
                self.assertIn(code, (0, 1, 2), f"{step}: only the documented exit codes\n{out}{err}")
                if code == 0:
                    accepted += 1
                    self.assertEqual(books.check()[0], 0, f"{step}: after an accepted command check passes")
                    reached.add(event)
                else:
                    refused += 1
                    self.assertEqual(books.snapshot(), before, f"{step}: a refused command leaves every byte as it was")
                self.assertNoUnreceiptedClose(books, step)
            self.assertGreater(accepted, 20, f"seed {seed}: the run accepted enough commands to mean something")
            self.assertGreater(refused, 20, f"seed {seed}: and refused enough")
            self.assertIn("close", reached, f"seed {seed}: some risk was really closed, so the no-close-without-receipt check was not vacuous")


class LockTests(Case):
    def hold(self, books, text="4242 2026-11-28T00:00:00Z\n"):
        path = books.books / ".arch.lock"
        path.write_text(text)
        return path

    def test_a_held_lock_stops_survey_and_risk_without_a_write(self):
        books = self.books_at("open")
        books.add_job()
        path = self.hold(books)
        before = books.snapshot()
        for name, run in (("survey", lambda: books.survey()),
                          ("risk", lambda: books.risk("propose", "--id", "A1", "--question", "Q1"))):
            code, out, err = run()
            self.assertEqual((code, out), (3, ""), f"{name} exits 3 while the lock is held, so a caller can retry later")
            self.assertIn(".arch.lock", err, f"{name} names the lock file")
            self.assertIn("pid 4242", err, f"{name} names the holder's pid")
            self.assertRegex(err, r"for \d+ seconds", f"{name} says how old the lock is")
            self.assertIn("rm ", err, f"{name} says how to remove a stale lock by hand")
            self.assertEqual(books.snapshot(), before, f"{name} wrote nothing and left the lock as it found it")
        self.assertTrue(path.exists(), "a lock is never broken automatically")

    def test_an_unreadable_lock_is_still_named_and_still_holds(self):
        books = self.books_at("open")
        self.hold(books, "garbage")
        code, _, err = books.risk("propose", "--id", "A1", "--question", "Q1")
        self.assertEqual(code, 3, "a lock with no readable text still holds")
        self.assertIn(".arch.lock", err, "and is named")

    def test_a_symlink_at_the_lock_path_is_refused(self):
        books = self.books_at("open")
        target = books.root / "elsewhere"
        target.write_text("untouched")
        (books.books / ".arch.lock").symlink_to(target)
        before = books.snapshot()
        for run in (lambda: books.risk("propose", "--id", "A1", "--question", "Q1"), lambda: books.survey()):
            code, out, err = run()
            self.assertEqual((code, out), (2, ""), "a symlink lock is refused with exit 2")
            self.assertIn("symlink", err, "and says why")
        self.assertEqual(target.read_text(), "untouched", "the target was not written through the link")
        self.assertEqual(books.snapshot(), before, "no books file changed")

    def test_a_normal_run_leaves_no_lock_and_the_lock_holds_pid_and_time_while_it_runs(self):
        books = self.books_at("open")
        books.add_job()
        seen = []
        real = arch.write_atomic

        def peek(root, name, data, expected):
            seen.append((root / ".arch.lock").read_text())
            return real(root, name, data, expected)

        with mock.patch.object(arch, "write_atomic", peek):
            self.assertEqual(books.risk("propose", "--id", "A1", "--question", "Q1")[0], 0, "risk succeeds")
            self.assertEqual(books.survey()[0], 0, "survey succeeds")
        self.assertTrue(seen and all(text.startswith(f"{os.getpid()} 20") and text.endswith("Z\n") for text in seen),
                        f"while writing, the lock holds this pid and a UTC time: {seen}")
        self.assertFalse((books.books / ".arch.lock").exists(), "afterwards it is gone")

    def test_a_run_that_fails_mid_write_removes_its_lock(self):
        for name in ("risk", "survey"):
            for failure in (RuntimeError("boom"), OSError(errno.ENOSPC, "No space left on device")):
                books = self.books_at("open")
                books.add_job()
                run = (lambda: books.risk("propose", "--id", "A1", "--question", "Q1")) if name == "risk" else (lambda: books.survey())
                before = books.snapshot()
                with mock.patch.object(arch, "write_atomic", side_effect=failure):
                    if isinstance(failure, RuntimeError):
                        with self.assertRaises(RuntimeError):
                            run()
                    else:
                        self.assertEqual(run()[0], 2, f"{name}: a failed write exits 2")
                self.assertFalse((books.books / ".arch.lock").exists(), f"{name} with {failure!r}: the lock is gone")
                self.assertEqual(books.snapshot(), before, f"{name}: nothing was written")

    def test_dry_run_check_and_summary_work_while_the_lock_is_held(self):
        books = self.books_at("open")
        books.add_job()
        path = self.hold(books)
        before = books.snapshot()
        self.assertEqual(books.risk("propose", "--id", "A1", "--question", "Q1", "--dry-run")[0], 0, "risk --dry-run works")
        self.assertEqual(books.survey("--dry-run")[0], 0, "survey --dry-run works")
        self.assertEqual(books.check()[0], 0, "check passes with the lock file present")
        self.assertEqual(books.summary()[0], 0, "summary works")
        self.assertEqual(books.snapshot(), before, "none of them touched the lock or any file")
        self.assertTrue(path.exists(), "the lock is still there")

    def test_neither_writer_starts_a_process(self):
        books = self.books_at("open")
        books.add_job()

        def refuse(*args, **kwargs):
            raise AssertionError(f"a process was started: {args!r}")

        with mock.patch("subprocess.run", refuse), mock.patch("subprocess.Popen", refuse), \
                mock.patch("os.system", refuse), mock.patch("os.popen", refuse):
            self.assertEqual(books.risk("propose", "--id", "A1", "--question", "Q1")[0], 0, "risk starts no process")
            self.assertEqual(books.survey()[0], 0, "and neither does survey")


    def test_the_lock_is_never_unlinked_when_another_writer_replaced_it(self):
        books = Books(self)
        path = books.books / ".arch.lock"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with arch.books_lock(str(books.books)):
                path.unlink()
                path.write_text("someone else's lock\n")
        self.assertTrue(path.exists(), "the other writer's lock file is still there")
        self.assertEqual(path.read_text(), "someone else's lock\n", "with its content")
        self.assertIn("replaced", err.getvalue(), "and one line says so")
        self.assertEqual(len(err.getvalue().splitlines()), 1)

    def test_a_write_that_fails_inside_write_atomic_leaves_the_books_and_removes_the_lock(self):
        for name in ("risk", "survey"):
            books = self.books_at("open")
            books.add_job()
            run = (lambda: books.risk("propose", "--id", "A1", "--question", "Q1")) if name == "risk" else (lambda: books.survey())
            before = books.snapshot()
            with mock.patch.object(os, "replace", side_effect=OSError(errno.EIO, "Input/output error")):
                code, _, err = run()
            self.assertEqual(code, 2, f"{name}: a failed replace exits 2\n{err}")
            self.assertEqual(books.snapshot(), before, f"{name}: risks.csv is byte-identical and no .tmp file or lock is left")
            self.assertEqual([p.name for p in books.books.iterdir() if p.name.endswith(".tmp") or p.name == ".arch.lock"], [])


class BaseTests(Case):
    def setup_committed(self, rubric=RUBRIC):
        books = Books(self)
        (books.books / "rubric.csv").write_text(rubric)
        for event, *flags in (LADDER["observed"][0],):
            self.assertEqual(books.risk(event, *flags)[0], 0)
        books.commit()
        return books

    def assertAgrees(self, books, code, args, base="HEAD"):
        if code == 0:
            self.assertEqual(books.call("check", str(books.books), "--base", base)[0], 0, f"{args}: exit 0 means check --base passes")

    def test_a_rubric_row_edited_on_a_later_commit_does_not_stop_risk(self):
        books = self.setup_committed()
        self.assertEqual(books.risk("open", "--id", "A1")[0], 0)
        books.commit("open")
        (books.books / "rubric.csv").write_text(RUBRIC.replace("single-host,4,2,2", "single-host,3,2,2"))
        books.commit("rubric edit")
        self.assertEqual(books.call("check", str(books.books), "--base", "HEAD")[0], 0, "check --base passes")
        self.assertEqual(books.risk("propose", "--id", "A1", "--question", "Q1")[0], 1, "without --base the edited rubric refuses")
        books.propose_file("A1", "Q1")
        for event, flags in (("propose", ("--id", "A1", "--question", "Q1")),
                             ("observe", ("--component", "feed", "--failure-mode", "stale-pin", "--evidence", "seen"))):
            code, out, err = books.risk(event, *flags, "--base", "HEAD")
            self.assertEqual(code, 0, f"{event} --base succeeds\n{out}{err}")
            self.assertEqual(books.call("check", str(books.books), "--base", "HEAD")[0], 0, f"check --base still passes after {event}")

    def test_open_takes_its_scores_from_the_rubric_fold_will_judge_by(self):
        books = self.setup_committed()
        (books.books / "rubric.csv").write_text(RUBRIC.replace("single-host,4,2,2", "single-host,1,1,1"))
        self.assertEqual(books.call("check", str(books.books), "--base", "HEAD")[0], 0)
        code, out, err = books.risk("open", "--id", "A1", "--base", "HEAD")
        self.assertEqual(code, 0, f"open --base writes a row check --base accepts\n{out}{err}")
        cells = books.rows()[-1].cells
        self.assertEqual((cells["consequence"], cells["likelihood"], cells["detection"]), ("4", "2", "2"), "the scores are the base rubric's")
        self.assertEqual(books.call("check", str(books.books), "--base", "HEAD")[0], 0, "check --base passes")

    def test_a_removed_rubric_row_still_lets_open_use_the_base_row(self):
        books = self.setup_committed()
        (books.books / "rubric.csv").write_text(RUBRIC.replace("single-host,4,2,2,one machine runs it\n", ""))
        self.assertEqual(books.call("check", str(books.books), "--base", "HEAD")[0], 0)
        code, out, err = books.risk("open", "--id", "A1", "--base", "HEAD")
        self.assertEqual(code, 0, f"{out}{err}")
        self.assertEqual(books.call("check", str(books.books), "--base", "HEAD")[0], 0, "check --base passes")
        books.propose_file("A1", "Q1")
        self.assertEqual(books.risk("propose", "--id", "A1", "--question", "Q1", "--base", "HEAD")[0], 0)
        self.assertEqual(books.call("check", str(books.books), "--base", "HEAD")[0], 0)

    def test_without_base_risk_still_agrees_with_plain_check(self):
        books = self.books_at("open")
        code = books.risk("propose", "--id", "A1", "--question", "Q1")[0]
        self.assertEqual((code, books.check()[0]), (0, 0))

    def test_a_bad_base_refuses_the_row(self):
        books = self.setup_committed()
        before = books.snapshot()
        code, out, _ = books.risk("open", "--id", "A1", "--base", "no-such-ref")
        self.assertEqual(code, 1)
        self.assertIn("cannot check against no-such-ref", out)
        self.assertEqual(books.snapshot(), before)


class ExitCodeTests(Case):
    def test_a_write_that_succeeded_exits_zero_with_stdout_closed(self):
        books = Books(self)
        cmd = [sys.executable, str(SCRIPT), "risk", "observe", str(books.books), "--component", "feed",
               "--failure-mode", "stale-pin", "--evidence", "seen"]
        done = subprocess.run(cmd, preexec_fn=lambda: os.close(1), capture_output=False, stderr=subprocess.PIPE)
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        self.assertEqual(len(books.rows()), 1, "the row is there exactly once")
        self.assertFalse((books.books / ".arch.lock").exists())

    def test_survey_also_exits_zero_with_stdout_closed(self):
        books = Books(self)
        books.add_job()
        cmd = [sys.executable, str(SCRIPT), "survey", str(books.books), "--projects", str(books.projects), "--owner", "acme",
               "--launch-agents", str(books.agents), "--tasks-dir", str(books.tasks), "--home", str(books.home)]
        done = subprocess.run(cmd, preexec_fn=lambda: os.close(1), stderr=subprocess.PIPE)
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        self.assertEqual([r.cells["event"] for r in books.rows()], ["observe", "open"], "the unlisted job is observed and opened once")

    def test_flags_an_event_cannot_use_are_refused(self):
        books = self.books_at("observed")
        before = books.snapshot()
        for flag in ("--component", "--failure-mode"):
            code, out, err = books.risk("open", "--id", "A1", flag, "single-host" if flag == "--failure-mode" else "nightly-sync")
            self.assertEqual((code, out), (2, ""), f"{flag} on open exits 2")
            self.assertIn(flag, err)
        self.assertEqual(books.snapshot(), before)

    def test_the_write_size_message_names_no_command(self):
        books = Books(self)
        with self.assertRaises(arch.Unusable) as raised:
            arch.write_atomic(books.books, "risks.csv", b"x" * (arch.MAX_FILE_BYTES + 1), (books.books / "risks.csv").read_bytes())
        self.assertIn("arch.py would write", str(raised.exception))
        self.assertNotIn("survey", str(raised.exception))


class DuplicateObservationTests(Case):
    def test_the_same_observation_twice_passes_check_and_summary_counts_it_once(self):
        books = Books(self)
        row = "2026-11-20,schedule,launchd:com.example.stray,unlisted,program=stray; schedule=RunAtLoad\n"
        (books.books / "observations.csv").write_text("date,sensor,subject,fact,detail\n" + row)
        code, once, _ = books.summary()
        self.assertEqual(code, 0, "one row summarizes")
        (books.books / "observations.csv").write_text("date,sensor,subject,fact,detail\n" + row + row)
        code, out, _ = books.check()
        self.assertEqual(code, 0, f"check passes on a repeated row, so two branches surveyed from one base can both merge\n{out}")
        code, twice, _ = books.summary()
        self.assertEqual(code, 0, "summary works")
        self.assertEqual(twice, once, "and summarizes it exactly as the single row, because only the latest row per key counts")
