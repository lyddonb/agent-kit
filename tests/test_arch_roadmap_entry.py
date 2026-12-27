"""Tests for accepting a risk proposal's option and writing its roadmap entry (invented data only)."""
import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from tests.test_arch_proposals import ProposalCase, commit, option, proposal, proposed_life, put
from tests.test_arch_register import DAY, arch, row

SCRIPT = Path(__file__).resolve().parent.parent / "plugins/bstack/skills/parallel-next/scripts/roadmap.py"
spec = importlib.util.spec_from_file_location("roadmap_for_arch", SCRIPT)
roadmap = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = roadmap
spec.loader.exec_module(roadmap)

TODAY = date(2026, 12, 26)

ROADMAP = """# Roadmap

A made-up roadmap. R90 is reserved for later.

## P0

### R1. Keep the lights on
**What:** Something.

## P1

```
## P0
# gadgets
### R3. Not a real entry
```

# widgets

## P0

### R2. Sharpen the widgets
**What:** Something.

## P1

## P2

### R4. Paint them - Done
**What:** Something.
"""

SIMPLE = """# Roadmap

## P0

### R7. Keep the lights on
**What:** Something.

## P1

### R8. Later
**What:** Something.
"""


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

    def target(self, text=SIMPLE):
        path = self.repo / "ROADMAP.md"
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    def entry(self, books, path, *extra, risk="A1"):
        return books.run("roadmap-entry", "--id", risk, "--roadmap", str(path), *extra)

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

    def test_a_merged_record_is_frozen(self):
        books = self.accepted("conservative")
        commit(books)
        path = books.dir / "decisions/Q3.md"
        path.write_text(path.read_text().replace("- Option: conservative", "- Option: bold"))
        self.assertPasses(books, "without a base the edit is not seen")
        self.assertProblem(books, "decisions/Q3.md:1: was edited or deleted", "another option", "--base", "HEAD")
        path.unlink()
        self.assertProblem(books, "decisions/Q3.md:1: was edited or deleted", "the record is gone", "--base", "HEAD")

    def test_a_proposal_cannot_rest_on_its_own_decision(self):
        value = proposal()
        value["recommendation"]["decision"] = "Q3"
        self.assertProblem(self.staged(value), "must be an earlier decision, not Q3", "its own question")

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


class RoadmapEntryTests(EntryCase):
    def items(self, path):
        return roadmap.parse_roadmap("demo", path.read_text())[0]

    def test_end_to_end_the_reader_sees_an_open_ranked_item(self):
        books = self.accepted("bold")
        path = self.target()
        books_before = self.tree(books.dir)
        code, out, err = self.entry(books, path)
        self.assertEqual(code, 0, out + err)
        self.assertIn("R9", out)
        self.assertIn("### R9. The bold title", out)
        new = [item for item in self.items(path) if item.id == "R9"]
        self.assertEqual(len(new), 1, path.read_text())
        item = new[0]
        self.assertEqual((item.done, item.priority, item.title), (False, "P0", "The bold title"))
        self.assertEqual((item.trigger_label, item.trigger, item.depends),
                         ("Prioritize when", "The bold prioritize_when", "The bold depends_on"))
        block = ("\n### R9. The bold title\n**What:** The bold what\n**Where:** The bold where\n"
                 "**Depends on:** The bold depends_on\n**Playbook:** The bold playbook\n"
                 "**Done when:** The bold done_when\n**Prioritize when:** The bold prioritize_when\n"
                 "**Risk:** A1 (question Q3)\n")
        self.assertEqual(path.read_text(), SIMPLE.replace("Something.\n\n## P1", f"Something.\n{block}\n## P1"))
        self.assertEqual(self.tree(books.dir), books_before, "BOOKS is not touched")

    def test_each_option_gives_its_own_entry(self):
        for chosen in arch.OPTION_KINDS:
            books = self.accepted(chosen)
            path = self.target()
            with self.subTest(chosen):
                self.assertEqual(self.entry(books, path)[0], 0)
                self.assertIn(f"### R9. The {chosen} title\n", path.read_text())

    def test_dry_run_prints_and_writes_nothing(self):
        books = self.accepted()
        path = self.target()
        before = self.tree(books.dir, self.repo)
        code, out, err = self.entry(books, path, "--dry-run")
        self.assertEqual(code, 0, out + err)
        self.assertIn("would add R9", out)
        self.assertIn("**Risk:** A1 (question Q3)", out)
        self.assertEqual(self.tree(books.dir, self.repo), before)

    def test_tracks_need_a_section_and_fences_are_not_headings(self):
        books = self.accepted()
        path = self.target(ROADMAP)
        choices = "Roadmap, widgets"
        for extra in ((), ("--section", "gadgets")):
            with self.subTest(extra):
                self.assertRefused(books, 1, choices, lambda: self.entry(books, path, *extra))
        code, out, err = self.entry(books, path, "--section", "widgets")
        self.assertEqual(code, 0, out + err)
        item = next(i for i in self.items(path) if i.id == "R91")
        self.assertEqual((item.priority, item.section), ("P0", "widgets / P0"),
                         "the reserved id in prose is not reused")

    def next_id(self, prose, repos=("gear-box", "widgets"), origin=None):
        books = self.accepted()
        rows = "".join(f"{DAY},context-audit,{repo},ok,reasons=none\n" for repo in repos)
        put(books, "observations.csv", ",".join(arch.OBS_COLUMNS) + "\n" + rows)
        path = self.target(f"# Roadmap\n\n{prose}\n\n## P0\n\n### R20. a\n**What:** x\n")
        if origin:
            subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
            subprocess.run(["git", "-C", str(self.repo), "config", "remote.origin.url", origin], check=True)
        code, out, err = self.entry(books, path, "--dry-run")
        self.assertEqual(code, 0, out + err)
        return out.split()[2]

    def test_an_id_that_names_another_repo_is_not_counted(self):
        for prose in ("**Depends on:** gear-box R45", "see gear-box's R45.", "(widgets R45)", "gear-box\nR45",
                      "Gear-Box R45 and R46", "gear-box R45 to R47 and R49", "gear-box R45; widgets R46"):
            with self.subTest(prose):
                self.assertEqual(self.next_id(prose), "R21")

    def test_an_id_no_other_repo_clearly_owns_still_counts(self):
        for prose in ("R45 is reserved", "wait on R45", "gear-box R30. R45 is reserved", "gear-box R30, R45",
                      "gear-box needs R45", "new-gear-box R45", "unknown-repo R45", "gear-box R45, then R45"):
            with self.subTest(prose):
                self.assertEqual(self.next_id(prose), "R46")

    def test_an_id_that_names_its_own_repo_counts(self):
        self.assertEqual(self.next_id(f"{self.repo.name} R45", repos=(self.repo.name,)), "R46")
        self.assertEqual(self.next_id("gear-box R45", origin="git@github.com:acme/gear-box.git"), "R46")
        self.assertEqual(self.next_id("widgets R45", origin="git@github.com:acme/gear-box.git"), "R21")

    def test_an_empty_tier_takes_the_prefix_of_its_track(self):
        books = self.accepted()
        path = self.target("# Roadmap\n\n## P0\n\n## P1\n\n### M3. Other\n**What:** x\n")
        code, out, err = self.entry(books, path)
        self.assertEqual(code, 0, out + err)
        self.assertIn("## P0\n\n### M4. The recommended title\n", path.read_text())
        self.assertIn("**Risk:** A1 (question Q3)\n\n## P1\n", path.read_text())

    def test_every_other_byte_is_kept(self):
        books = self.accepted()
        cases = {
            "crlf": b"# Roadmap\r\n\r\n## P0\r\n\r\n### R7. a\r\n**What:** x\r\n\r\n## P1\r\n\r\ntail\r\n",
            "no final newline at the end of the tier": b"# Roadmap\n\n## P0\n\n### R7. a\n**What:** x",
            "heading straight after": b"## P0\n### R7. a\n**What:** x\n## P1\ntail",
            "trailing blank lines": b"## P0\n\n### R7. a\n\n\n\n",
        }
        for name, before in cases.items():
            path = self.target(before)
            with self.subTest(name):
                code, out, err = self.entry(books, path)
                self.assertEqual(code, 0, out + err)
                after = path.read_bytes()
                eol = b"\r\n" if b"\r\n" in before else b"\n"
                start = after.index(b"### R8.")
                end = after.index(b"(question Q3)") + len(b"(question Q3)")
                gaps = {"crlf": (eol, eol), "no final newline at the end of the tier": (eol + eol, b""),
                        "heading straight after": (eol, eol + eol), "trailing blank lines": (eol, eol)}
                lead, trail = gaps[name]
                self.assertEqual(after[start - len(lead):start], lead)
                self.assertEqual(after[end:end + len(trail)], trail)
                self.assertEqual(after[:start - len(lead)] + after[end + len(trail):], before)
                self.assertEqual(after.endswith(b"\n"), before.endswith(b"\n"))
                self.assertEqual(after.count(b"\n"), after.count(eol))
                self.assertIn(eol + eol + b"### R8.", after)

    def test_a_roadmap_it_cannot_append_to_is_refused(self):
        books = self.accepted()
        cases = {
            "no entry headings": "# Roadmap\n\n## P0\n\n| ID | Item | Status |\n|---|---|---|\n| R1 | a | open |\n",
            "no ## P0 heading": "# Roadmap\n\n## P1\n\n### R1. a\n",
            "more than one id prefix": "## P0\n\n### R1. a\n\n### M2. b\n",
            "has no id prefix": "# one\n\n## P0\n\n# two\n\n## P1\n\n### R1. a\n",
            "already has an entry for A1 and Q3: R5": "## P0\n\n### R5. a\n**Risk:** A1 (question Q3)\n",
            "code block that is not closed": "## P0\n\n### R1. a\n\n```\ntext\n",
            "would not place it under P0": "## P0\n\n### R1. a\n\n```\n## P2\n```\n",
            "reader would not place it": "# Roadmap\n\n## P0\n\n### R1. a\n\n```\n# gadgets\n## P0\n```\n",
            "ends inside an HTML comment": "## P0\n\n### R1. a\n\n<!--\n## P1\n\nold\n-->\n",
            "like P2.9": "## P0\n\n### P2.9. a\n",
            "no id like T1": "## P0\n\n### T20261226101500. a\n",
        }
        for message, text in cases.items():
            path = self.target(text)
            extra = ("--section", "one") if text.startswith("# one") else ()
            with self.subTest(message):
                self.assertRefused(books, 1, message, lambda: self.entry(books, path, *extra))

    def test_a_line_of_inline_code_does_not_open_a_code_block(self):
        books = self.accepted()
        path = self.target("# Roadmap\n\n## P0\n\n### R1. a\n```make check``` must pass.\n\n## P1\n\n"
                           "# widgets\n\n## P0\n\n### R2. b\n\n```sh\nls\n```\n")
        code, out, err = self.entry(books, path, "--section", "Roadmap")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(next(i for i in self.items(path) if i.id == "R3").section, "P0")

    def test_a_comment_opener_in_an_example_does_not_refuse(self):
        books = self.accepted()
        path = self.target("## P0\n\n### R1. a\n\n```html\n<!--\n```\n")
        code, out, err = self.entry(books, path)
        self.assertEqual(code, 0, out + err)

    def test_an_id_that_differs_only_in_case_is_taken(self):
        books = self.accepted()
        path = self.target("# one\n\n## P0\n\n### R1. a\n\n# two\n\n## P1\n\n### r2. b\n")
        self.assertIn("added R3 ", self.entry(books, path)[1])

    def test_a_second_run_names_the_entry_it_already_wrote(self):
        books = self.accepted()
        path = self.target()
        self.assertEqual(self.entry(books, path)[0], 0)
        self.assertRefused(books, 1, "R9", lambda: self.entry(books, path))

    def test_an_unusable_roadmap_exits_2(self):
        books = self.accepted()
        real = self.target()
        link = self.repo / "linked.md"
        os.symlink(real, link)
        bad = self.repo / "bad.md"
        bad.write_bytes(b"## P0\n\n### R1. \xff\n")
        folder = self.repo / "folder.md"
        folder.mkdir()
        for message, path in (("is a symlink", link), ("not UTF-8", bad), ("not a regular file", folder),
                              ("cannot read", self.repo / "absent.md")):
            with self.subTest(message):
                self.assertRefused(books, 2, message, lambda: self.entry(books, path))

    def test_the_books_must_hold_an_accepted_decided_risk(self):
        path = self.target()
        books = self.staged()
        self.assertRefused(books, 1, "A1 is proposed, not accepted", lambda: self.entry(books, path))
        self.assertRefused(books, 1, "A9 is not in the register", lambda: self.entry(books, path, risk="A9"))
        bare = self.books(proposed_life())
        self.assertEqual(self.accept(bare)[0], 0)
        self.assertRefused(bare, 1, "no proposals/Q3.json", lambda: self.entry(bare, path))
        undecided = self.accepted()
        (undecided.dir / "decisions/Q3.md").unlink()
        self.assertRefused(undecided, 1, "decisions/Q3.md", lambda: self.entry(undecided, path))
        broken = self.accepted()
        put(broken, "proposals/Q3.json", "{")
        self.assertRefused(broken, 1, "problems", lambda: self.entry(broken, path))


class HostileTextTests(EntryCase):
    HOSTILE = ("x - Done", "**Status:** Done", "**Done 2026-01-01", "| a | b |", "step 2. x", "### R99. y",
               "**Prioritize when:** never", "a **Risk:** A1 Q3")

    def test_no_entry_text_changes_how_the_reader_takes_the_entry(self):
        for key in arch.ENTRY_KEYS:
            for text in self.HOSTILE:
                value = proposal()
                value["options"][2]["entry"][key] = text
                books = self.staged(value)
                if books.run("check")[0]:
                    continue
                with self.subTest(key=key, text=text):
                    self.assertEqual(self.accept(books, "--option", "bold")[0], 0)
                    path = self.target()
                    code, out, err = self.entry(books, path)
                    self.assertEqual(code, 0, out + err)
                    items = roadmap.parse_roadmap("demo", path.read_text())[0]
                    self.assertEqual([i.id for i in items], ["R7", "R9", "R8"])
                    new = items[1]
                    self.assertEqual((new.done, new.priority, new.status), (False, "P0", None))
                    self.assertEqual(new.trigger, roadmap.clean(value["options"][2]["entry"]["prioritize_when"]))


class TitleTests(EntryCase):
    def test_a_title_the_reader_would_take_as_done_is_a_problem(self):
        for title in ("Ship it - Done", "Ship it — done.", "Ship it –DONE", "—done"):
            value = proposal()
            value["options"][2] = option("bold")
            value["options"][2]["entry"]["title"] = title
            with self.subTest(title):
                self.assertProblem(self.staged(value), "options[2].entry.title ends in", title)
        for title in ("step 2. Ship it", "unit 10. x"):
            value = proposal()
            value["options"][2]["entry"]["title"] = title
            with self.subTest(title):
                self.assertProblem(self.staged(value), "options[2].entry.title starts like", title)
        for title in ("Get it done", "Done with the old way", "Re-done", "step 2.x", "Step 2. x"):
            value = proposal()
            value["options"][2]["entry"]["title"] = title
            with self.subTest(title):
                self.assertPasses(self.staged(value), title)


if __name__ == "__main__":
    unittest.main()
