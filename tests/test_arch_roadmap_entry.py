"""Tests for accepting a risk proposal's option (invented data only)."""
import contextlib
import io
import os
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from tests.test_arch_proposals import ProposalCase, commit, option, proposal, proposed_life, put
from tests.test_arch_register import DAY, arch, row

TODAY = date(2026, 12, 26)

class EntryCase(ProposalCase):
    def setUp(self):
        frozen = mock.patch.object(arch, "utc_today", return_value=TODAY)
        frozen.start()
        self.addCleanup(frozen.stop)
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo, True)

    def risk(self, books, event, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = arch.main(["risk", event, str(books.dir), *extra])
        return code, out.getvalue(), err.getvalue()

    def accept(self, books, *extra):
        return self.risk(books, "accept", "--id", "A1", "--question", "Q3", "--evidence", "Q3 answered 2026-12-26",
                         *extra)

    def accepted(self, chosen="recommended", value=None):
        books = self.staged(value)
        code, out, err = self.accept(books, "--option", chosen)
        self.assertEqual(code, 0, out + err)
        return books

    def tree(self, *roots):
        found = {}
        for root in roots:
            for path in sorted(root.rglob("*")):
                if ".git" in path.parts:
                    continue
                found[str(path)] = (os.readlink(path) if path.is_symlink()
                                    else path.read_bytes() if path.is_file() else None)
        return found

    def assertRefused(self, books, code, text, run):
        before = self.tree(books.dir, self.repo)
        got, out, err = run()
        self.assertEqual(got, code, out + err)
        self.assertIn(text, out + err)
        self.assertEqual(self.tree(books.dir, self.repo), before, "a refusal changes no byte")
        return out + err


class AcceptTests(EntryCase):
    def test_accept_writes_the_decision_and_then_the_row(self):
        books = self.staged()
        code, out, err = self.accept(books, "--option", "bold")
        self.assertEqual(code, 0, out + err)
        text = (books.dir / "decisions/Q3.md").read_text()
        for line in ("- Risk: A1", "- Question: Q3", "- Date: 2026-12-26", "- Option: bold",
                     "- Owner's answer: Q3 answered 2026-12-26", "- What: Do the bold thing",
                     "- Cost (inferred): cash once $100.00", "- Can be undone: yes. Revert the change",
                     "- Differs from the recommendation: yes, which was recommended",
                     "- Fits the CFO's headroom: yes (CFO figures for 2026-12, as of 2026-12-21)"):
            self.assertIn(line, text)
        self.assertIn(",accept,", (books.dir / "risks.csv").read_text())
        self.assertEqual(arch.parse_decision(text.encode()), ("A1", "bold"))
        self.assertPasses(books, "with the record beside the row")

    def test_the_recommended_option_does_not_differ(self):
        books = self.accepted("recommended")
        self.assertIn("- Differs from the recommendation: no\n", (books.dir / "decisions/Q3.md").read_text())

    def test_dry_run_prints_both_and_writes_nothing(self):
        books = self.staged()
        before = self.tree(books.dir)
        code, out, err = self.accept(books, "--option", "bold", "--dry-run")
        self.assertEqual(code, 0, out + err)
        self.assertIn("would add: A1,2026-12-26,accept", out)
        self.assertIn("would write decisions/Q3.md:", out)
        self.assertIn("- Option: bold", out)
        self.assertEqual(self.tree(books.dir), before)

    def test_option_is_required_with_a_proposal(self):
        books = self.staged()
        self.assertRefused(books, 2, "accept needs --option", lambda: self.accept(books))

    def test_option_is_refused_without_a_proposal(self):
        books = self.books(proposed_life())
        self.assertRefused(books, 2, "no proposals/Q3.json", lambda: self.accept(books, "--option", "bold"))
        code, out, err = self.accept(books)
        self.assertEqual(code, 0, "accept without a proposal works as before\n" + out + err)
        self.assertFalse((books.dir / "decisions").exists())

    def test_option_belongs_to_accept(self):
        books = self.staged()
        self.assertRefused(books, 2, "--option belongs to accept", lambda: self.risk(
            books, "decline", "--id", "A1", "--question", "Q3", "--evidence", "no", "--option", "bold"))

    def test_a_row_the_register_refuses_writes_no_record(self):
        books = self.staged()
        self.assertRefused(books, 1, "no file changed", lambda: self.risk(
            books, "accept", "--id", "A1", "--question", "Q3", "--option", "bold"))

    def test_a_different_record_is_never_overwritten(self):
        books = self.staged()
        put(books, "decisions/Q3.md", "The owner wrote this.\n")
        self.assertRefused(books, 1, "decisions/Q3.md", lambda: self.accept(books, "--option", "bold"))

    def test_a_crash_between_the_writes_finishes_on_rerun(self):
        books = self.staged()
        real = arch.write_atomic

        def crash(root, name, data, expected):
            if name == arch.RISKS:
                raise KeyboardInterrupt
            real(root, name, data, expected)

        with mock.patch.object(arch, "write_atomic", crash), self.assertRaises(KeyboardInterrupt):
            self.accept(books, "--option", "bold")
        record = (books.dir / "decisions/Q3.md").read_bytes()
        self.assertNotIn(",accept,", (books.dir / "risks.csv").read_text())
        self.assertRefused(books, 1, "differs", lambda: self.accept(books, "--option", "conservative"))
        code, out, err = self.accept(books, "--option", "bold")
        self.assertEqual(code, 0, out + err)
        self.assertEqual((books.dir / "decisions/Q3.md").read_bytes(), record)
        self.assertIn(",accept,", (books.dir / "risks.csv").read_text())

    def test_a_symlinked_decisions_folder_or_file_is_refused(self):
        for name in ("decisions", "decisions/Q3.md"):
            books = self.staged()
            other = self.repo / name.replace("/", "-")
            link = books.dir / name
            if name.endswith(".md"):
                other.write_text("x")
                link.parent.mkdir()
            else:
                other.mkdir()
            os.symlink(other, link)
            with self.subTest(name):
                self.assertRefused(books, 2, "is a symlink", lambda: self.accept(books, "--option", "bold"))


class BaseRuleTests(EntryCase):
    def proposed(self):
        books = self.staged()
        commit(books)
        return books

    def add_accept(self, books):
        books.write_rows(proposed_life() + [row("A1", DAY, "accept", evidence="yes", question="Q3")])

    def test_an_accept_added_since_the_base_needs_its_record(self):
        books = self.proposed()
        self.add_accept(books)
        self.assertPasses(books, "without a base the daily survey is not stopped")
        for text in (None, "Accepted.\n", "- Risk: A2\n- Option: bold\n", "- Risk: A1\n- Option: daring\n",
                     "- Risk: A1\n- Option: bold\n- Option: bold\n"):
            if text:
                put(books, "decisions/Q3.md", text)
            with self.subTest(text):
                self.assertProblem(books, "accept needs decisions/Q3.md", str(text), "--base", "HEAD")
        put(books, "decisions/Q3.md", "- Risk: A1\r\n- Option: bold\r\n")
        self.assertPasses(books, "a checkout with CRLF endings", "--base", "HEAD")

    def test_the_command_passes_the_base_rule_it_is_judged_by(self):
        books = self.proposed()
        code, out, err = self.accept(books, "--option", "bold", "--base", "HEAD")
        self.assertEqual(code, 0, out + err)
        self.assertPasses(books, "the written books", "--base", "HEAD")

    def test_survey_passes_on_an_accepted_risk_with_no_record(self):
        books = self.proposed()
        self.add_accept(books)
        put(books, "questions.md", "## Open\n")
        books.write_rubric((books.dir / "rubric.csv").read_text() + "unlisted-job,3,3,4,a job nobody listed\n")
        put(books, "systems.yaml", "version: 1\ncomponents: {}\n")
        projects = self.repo / "projects.yaml"
        projects.write_text("version: 1\nprojects: {}\n")
        code, out, err = books.run("survey", "--projects", str(projects), "--owner", "acme", "--home",
                                   str(self.repo), "--launch-agents", str(self.repo), "--tasks-dir", str(self.repo), "--dry-run")
        self.assertEqual(code, 0, out + err)


class TitleTests(EntryCase):
    def test_a_title_the_reader_would_take_as_done_is_a_problem(self):
        for title in ("Ship it - Done", "Ship it — done.", "Ship it –DONE", "—done"):
            value = proposal()
            value["options"][2] = option("bold")
            value["options"][2]["entry"]["title"] = title
            with self.subTest(title):
                self.assertProblem(self.staged(value), "options[2].entry.title ends in", title)
        for title in ("Get it done", "Done with the old way", "Re-done"):
            value = proposal()
            value["options"][2]["entry"]["title"] = title
            with self.subTest(title):
                self.assertPasses(self.staged(value), title)


if __name__ == "__main__":
    unittest.main()
