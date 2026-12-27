"""Tests for risk proposals in arch.py: check, summary, rendering and brief-check (invented data only)."""
import contextlib
import copy
import io
import json
import os
import random
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.test_arch_register import DAY, Books, Case, arch, life, row

PROPOSED = ["observe", "open", "propose"]
STAGED_DAY = "2026-12-21"
KEY = "/repos/alpha/ci_wall_ms"


def option(kind, once="100.00", monthly="10.00", **changes):
    value = {
        "kind": kind,
        "what": f"Do the {kind} thing",
        "cost": {"cash_once_usd": once, "cash_monthly_usd": monthly, "api_equivalent_usd": None,
                 "label": "inferred", "basis": "A price page"},
        "quality": [{"key": KEY, "effect": "Should drop", "label": "guess"}],
        "undo": {"possible": True, "how": "Revert the change"},
        "blast_radius": {"text": "One service", "label": "measured"},
        "sources": ["The vendor's docs"],
        "entry": {key: f"The {kind} {key}" for key in arch.ENTRY_KEYS},
    }
    value.update(changes)
    return value


def proposal(risk="A1", question="Q3", **changes):
    value = {
        "version": 1, "risk": risk, "question": question, "date": "2026-01-04",
        "options": [option("conservative"), option("recommended"), option("bold")],
        "recommendation": {"option": "recommended", "reason": "It is enough", "label": "inferred", "decision": None},
    }
    value.update(changes)
    return value


def bare_proposal(risk, question):
    return proposal(risk, question, options=[option(kind, quality=[]) for kind in arch.OPTION_KINDS])


def cfo(usd="500.00", spent="100.00", total="50.00", status="confirmed"):
    return {"month": "2026-12", "as_of": STAGED_DAY, "envelope": {"usd": usd, "spent": spent, "status": status},
            "monthly_equivalent": {"total": total}}


QUALITY = {"week": "2026-W51", "repos": {"alpha": {"ci_wall_ms": 412000, "flaky": None, "a/b": 7}}}


def put(books, name, value):
    path = books.dir / name
    path.parent.mkdir(exist_ok=True)
    if isinstance(value, bytes):
        path.write_bytes(value)
    else:
        path.write_text(value if isinstance(value, str) else json.dumps(value))


def proposed_life(risk="A1", question="Q3", failure_mode="single-host", date=DAY):
    return life(risk, failure_mode, ["observe", "open"], date) + [row(risk, date, "propose", question=question)]


def git(books, *args):
    subprocess.run(["git", "-C", str(books.dir), "-c", "user.name=t", "-c", "user.email=t@example.test",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True,
                   env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})


def commit(books):
    if not (books.dir / ".git").exists():
        git(books, "init", "-q")
    git(books, "add", "-A")
    git(books, "commit", "-qm", "base", "--allow-empty")


class ProposalCase(Case):
    def staged(self, value=None, rows=None, figures=None, quality=QUALITY):
        books = self.books(proposed_life() if rows is None else rows)
        put(books, "proposals/Q3.json", proposal() if value is None else value)
        put(books, "inputs/cfo.json", cfo() if figures is None else figures)
        put(books, "inputs/quality.json", quality)
        return books

    def record(self, books):
        code, summary, err = books.summary()
        self.assertEqual(code, 0, err)
        self.assertEqual([r["risk"] for r in summary["proposals"]], ["A1"], "the proposed risk has one record")
        return summary["proposals"][0]

    def assertPasses(self, books, step, *args):
        code, out, err = books.run("check", *args)
        self.assertEqual(code, 0, f"{step}: check should pass\n{out}{err}")


class CheckTests(ProposalCase):
    def test_a_valid_proposal_passes_and_is_summarized(self):
        books = self.staged()
        put(books, "proposals/README.md", "What goes here.\n")
        self.assertPasses(books, "a valid proposal beside a README")
        record = self.record(books)
        self.assertTrue(all("entry" not in one for one in record["options"]), "the roadmap entries stay in the file")
        self.assertEqual((record["tier"], record["score"], record["component"], record["failure_mode"]),
                         ("P0", 16, "web-app", "single-host"))

    def test_the_shape_is_exact(self):
        breaks = {
            "lacks the key date": lambda p: p.pop("date"),
            "unknown key extra": lambda p: p.update(extra=1),
            "proposal.version must be 1": lambda p: p.update(version=1.0),
            "proposal.risk must be": lambda p: p.update(risk="A01"),
            "proposal.date must be": lambda p: p.update(date="2026-13-01"),
            "exactly three": lambda p: p["options"].pop(),
            "in this order of kind": lambda p: p["options"].reverse(),
            "cash_once_usd must be null or a money": lambda p: p["options"][0]["cost"].update(cash_once_usd="1.5"),
            "cash_monthly_usd must be null or a money": lambda p: p["options"][0]["cost"].update(cash_monthly_usd=1.50),
            "label must be one of": lambda p: p["options"][1]["cost"].update(label="sure"),
            "what must be non-empty": lambda p: p["options"][2].update(what=""),
            "starts with = + - or @": lambda p: p["options"][2].update(what="=1+1"),
            "control or invisible": lambda p: p["options"][0]["entry"].update(title="a\nb"),
            "HTML comment opener": lambda p: p["recommendation"].update(reason="see <!-- this"),
            "backtick fence": lambda p: p["options"][0]["undo"].update(how="run ``` it"),
            "a JSON pointer": lambda p: p["options"][0]["quality"][0].update(key="repos/alpha"),
            "true or false": lambda p: p["options"][0]["undo"].update(possible="yes"),
            "sources must be a list of at least 1": lambda p: p["options"][0].update(sources=[]),
            "decision must be null or a question id": lambda p: p["recommendation"].update(decision="nine"),
            "entry lacks the key playbook": lambda p: p["options"][2]["entry"].pop("playbook"),
            "options[0] must be an object": lambda p: p.update(options=["a", "b", "c"]),
        }
        for message, damage in breaks.items():
            value = proposal()
            damage(value)
            with self.subTest(message):
                out = self.assertProblem(self.staged(value), message, message)
                self.assertIn("proposals/Q3.json:1:", out)

    def test_hostile_json_is_a_problem_line(self):
        good = json.dumps(proposal())
        hostile = {
            "duplicate key": good.replace('"version": 1', '"version": 1, "version": 1'),
            "NaN is not JSON": good.replace('"version": 1', '"version": NaN'),
            "Infinity is not JSON": good.replace('"version": 1', '"version": -Infinity'),
            "too large": good.replace('"version": 1', '"version": 1e999'),
            "nested too deeply": "[" * 200000,
            "is not usable JSON": b"\xff\xfe",
            "proposal must be an object": "[1]",
        }
        for message, text in hostile.items():
            with self.subTest(message):
                self.assertProblem(self.staged(text), message, message)

    def test_an_input_must_be_a_json_object_but_may_lack_fields(self):
        for name in ("inputs/cfo.json", "inputs/quality.json"):
            for text in ("[]", "{", '{"a":1,"a":2}', '{"a":1e999}', "[" * 200000):
                books = self.books()
                put(books, name, text)
                with self.subTest(name=name, text=text[:12]):
                    self.assertProblem(books, f"{name}:1: is not a JSON object", "a broken input")
        books = self.staged(figures={})
        self.assertPasses(books, "a CFO file without the expected fields")
        _, summary, _ = books.summary()
        self.assertEqual((summary["headroom"], summary["inputs"]["cfo"]), (None, None))

    def test_only_proposal_files_and_a_readme_belong_in_the_folder(self):
        for name in ("Q03.json", "q4.json", "notes.txt", "Q3.json.bak"):
            books = self.staged()
            put(books, f"proposals/{name}", "{}")
            with self.subTest(name):
                self.assertProblem(books, f"proposals/{name}:1: only Q<n>.json and README.md", name)
        books = self.staged()
        put(books, "proposals/.DS_Store", "x")
        self.assertPasses(books, "a hidden file the desktop leaves is ignored")

    def test_symlinks_non_files_and_too_many_files_are_unusable(self):
        def linked_file(books):
            os.symlink(books.dir / "risks.csv", books.dir / "proposals/Q4.json")

        def linked_folder(name):
            def make(books):
                (books.dir / name).rename(books.dir / "moved")
                os.symlink(books.dir / "moved", books.dir / name)
            return make

        def folder_as_file(books):
            (books.dir / "proposals/Q4.json").mkdir()

        def crowd(books):
            for n in range(100, 100 + arch.MAX_PROPOSALS):
                put(books, f"proposals/Q{n}.json", "{}")

        cases = {"is a symlink": (linked_file, linked_folder("proposals"), linked_folder("inputs")),
                 "not a regular file": (folder_as_file,), "over the limit of 500": (crowd,)}
        for message, makers in cases.items():
            for make in makers:
                books = self.staged()
                make(books)
                with self.subTest(message):
                    code, _, err = books.run("check")
                    self.assertEqual(code, 2, err)
                    self.assertIn(message, err)

    def test_the_proposal_must_match_the_register(self):
        cases = {
            "risk A9 is not in the register": (proposal(risk="A9"), "Q3"),
            "risk A1 has no propose row with question Q4": (proposal(question="Q4"), "Q4"),
            "the file name must be Q3.json": (proposal(), "Q4"),
        }
        for message, (value, stem) in cases.items():
            books = self.books(proposed_life())
            put(books, f"proposals/{stem}.json", value)
            with self.subTest(message):
                self.assertProblem(books, message, message)

    def test_a_one_way_recommendation_needs_a_decision_record(self):
        one_way = {"possible": False, "how": "The data is rewritten"}
        value = proposal()
        value["options"][1]["undo"] = one_way
        self.assertProblem(self.staged(value), "cannot be undone", "no decision named")
        value["recommendation"]["decision"] = "Q9"
        books = self.staged(value)
        self.assertProblem(books, "cannot be undone", "the decision named does not exist")
        put(books, "decisions/Q9.md", "Accepted.\n")
        self.assertPasses(books, "the decision exists")
        block = books.run("summary", "--proposals")[1]
        self.assertIn("- One-way door: The data is rewritten\n", block)
        self.assertIn("- Decision: Q9\n", block)
        other = proposal()
        other["options"][2]["undo"] = one_way
        self.assertPasses(self.staged(other), "a one-way option that is not recommended")

    def proposed_on(self, days, extra=()):
        lives = [life(f"A{n}", "stale-pin", ["observe", "open"], "2026-11-02") for n in range(1, len(days) + 1)]
        books = self.books([line for each in lives for line in each])
        commit(books)
        rows = [line for each in lives for line in each]
        for n, day in enumerate(days, 1):
            rows.append(row(f"A{n}", day, "propose", question=f"Q{n}"))
            put(books, f"proposals/Q{n}.json", bare_proposal(f"A{n}", f"Q{n}"))
        books.write_rows([*rows, *extra])
        return books

    def test_at_most_three_risks_are_proposed_in_one_iso_week(self):
        books = self.proposed_on(["2026-11-02", "2026-11-04", "2026-11-08", "2026-11-08"])
        out = self.assertProblem(books, "at most 3 risks may be proposed in one ISO week; A4 is one more in 2026-W45", "a fourth risk", "--base", "HEAD")
        self.assertIn("risks.csv:13:", out, "reported on the fourth risk's propose row")
        self.assertIn("1 problems", out)
        self.assertPasses(books, "the daily survey judges with no base, so the cap never stops it")
        self.assertPasses(self.proposed_on(["2026-11-02", "2026-11-04", "2026-11-08", "2026-11-09"]), "the fourth is in the next week", "--base", "HEAD")
        again = self.proposed_on(["2026-11-02"] * 3, [
            row("A1", "2026-11-03", "decline", evidence="no", question="Q1"),
            row("A1", "2026-11-03", "reopen", evidence="again"),
            row("A1", "2026-11-03", "propose", question="Q7")])
        put(again, "proposals/Q7.json", bare_proposal("A1", "Q7"))
        self.assertPasses(again, "the same risk proposed twice counts once", "--base", "HEAD")
        commit(books)
        self.assertPasses(books, "rows already at the base are not judged again", "--base", "HEAD")


class BaseTests(ProposalCase):
    def before_proposing(self):
        books = self.books(life(events=["observe", "open"]))
        put(books, "inputs/quality.json", QUALITY)
        commit(books)
        return books

    def test_a_propose_row_added_since_the_base_needs_its_file(self):
        books = self.before_proposing()
        books.write_rows(proposed_life())
        self.assertPasses(books, "without a base no file is required")
        self.assertProblem(books, "risks.csv:4: propose needs proposals/Q3.json for A1", "no file", "--base", "HEAD")
        put(books, "proposals/Q3.json", proposal())
        self.assertPasses(books, "the file is there", "--base", "HEAD")

    def test_a_new_proposal_needs_every_quality_key_staged(self):
        books = self.before_proposing()
        books.write_rows(proposed_life())
        value = proposal()
        value["options"][0]["quality"] = [{"key": "/repos/alpha/gone", "effect": "x", "label": "guess"}]
        value["options"][1]["quality"] = [{"key": "/repos/alpha", "effect": "x", "label": "guess"}]
        value["options"][2]["quality"] = [{"key": "/repos/alpha/a~1b", "effect": "x", "label": "guess"},
                                          {"key": "/repos/alpha/flaky", "effect": "x", "label": "guess"}]
        put(books, "proposals/Q3.json", value)
        self.assertPasses(books, "without a base a missing key is allowed")
        out = self.assertProblem(books, "quality key /repos/alpha/gone is not found", "a missing key", "--base", "HEAD")
        self.assertIn("quality key /repos/alpha is not found", out, "an object is not a scalar")
        self.assertIn("2 problems", out, "an escaped key and a null value are found")

    def test_an_old_proposal_outlives_its_quality_key(self):
        books = self.staged()
        commit(books)
        put(books, "inputs/quality.json", {"week": "2026-W52", "repos": {}})
        self.assertPasses(books, "without a base")
        self.assertPasses(books, "with a base that already holds the proposal", "--base", "HEAD")
        item = self.record(books)["options"][0]["quality"][0]
        self.assertEqual((item["found"], item["value"]), (False, None))
        self.assertIn("now not in the staged summary (guess)", books.run("summary", "--proposals")[1])

    def test_a_proposal_at_the_base_is_frozen(self):
        books = self.staged()
        commit(books)
        put(books, "proposals/Q3.json", json.dumps(proposal()) + "\n")
        self.assertPasses(books, "without a base an edit is not seen")
        self.assertProblem(books, "proposals/Q3.json:1: was edited", "one byte more", "--base", "HEAD")
        (books.dir / "proposals/Q3.json").unlink()
        self.assertProblem(books, "proposals/Q3.json:1: was deleted", "the file is gone", "--base", "HEAD")

    def test_a_row_cannot_borrow_another_risks_file(self):
        books = self.staged()
        commit(books)
        books.write_rows(proposed_life() + proposed_life("A2", "Q3", "stale-pin"))
        self.assertProblem(books, "propose needs proposals/Q3.json for A2", "Q3 is A1's", "--base", "HEAD")

    def test_a_question_is_used_for_one_proposal(self):
        books = self.staged()
        commit(books)
        books.write_rows(proposed_life() + [row("A1", DAY, "decline", evidence="no", question="Q3"),
                                            row("A1", DAY, "reopen", evidence="again"), row("A1", DAY, "propose", question="Q3")])
        self.assertProblem(books, "Q3 already asked about a proposal", "the declined file is put again", "--base", "HEAD")

    def test_risk_propose_takes_the_file_first_and_refuses_without_it_under_a_base(self):
        books = self.before_proposing()
        before = (books.dir / "risks.csv").read_bytes()
        propose = ["risk", "propose", str(books.dir), "--id", "A1", "--question", "Q3", "--base", "HEAD"]

        def run():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                return arch.main(propose), out.getvalue()

        code, out = run()
        self.assertEqual(code, 1, out)
        self.assertIn("propose needs proposals/Q3.json", out)
        put(books, "proposals/Q3.json", proposal(extra=1))
        code, out = run()
        self.assertEqual(code, 1, "a bad file refuses the row")
        self.assertIn("unknown key extra", out)
        self.assertEqual((books.dir / "risks.csv").read_bytes(), before)
        put(books, "proposals/Q3.json", proposal())
        self.assertProblem(books, "has no propose row", "the file alone is not yet valid")
        code, out = run()
        self.assertEqual(code, 0, out)
        self.assertPasses(books, "both are in", "--base", "HEAD")


class SummaryTests(ProposalCase):
    def test_headroom_comes_from_a_confirmed_envelope(self):
        _, summary, _ = self.staged().summary()
        self.assertEqual(summary["headroom"], {"envelope_usd": "500.00", "spent_usd": "100.00", "run_rate_usd": "50.00",
                                               "month_usd": "400.00", "monthly_usd": "450.00"})
        self.assertEqual(summary["inputs"], {"cfo": {"month": "2026-12", "as_of": STAGED_DAY}, "quality": {"week": "2026-W51"}})
        unusable = [cfo(status="proposed"), cfo(usd="NaN"), cfo(usd="1E+999999"), cfo(spent=True), cfo(total=None),
                    {**cfo(), "envelope": None}, {**cfo(), "monthly_equivalent": []},
                    {**cfo(), "as_of": None}, {**cfo(), "month": "2026-07"}, {**cfo(), "unknown": 3},
                    {**cfo(), "unknown": [{"charge_date": "2026-12-03"}]}, {**cfo(), "unknown": [{"charge_date": ""}]}]
        for figures in unusable:
            with self.subTest(figures=figures):
                self.assertIsNone(self.staged(figures=figures).summary()[1]["headroom"])

    def test_a_charge_of_unknown_amount_in_another_month_does_not_hide_the_headroom(self):
        figures = {**cfo(), "unknown": [{"charge_date": "2026-11-03"}]}
        self.assertEqual(self.staged(figures=figures).summary()[1]["headroom"]["month_usd"], "400.00")

    def test_fits(self):
        cases = [
            ("yes", "350.00", "50.00", cfo()),
            ("no", "350.01", "50.00", cfo()),
            ("no", "0.00", "450.01", cfo(spent="-900.00")),
            ("yes", "0.00", "0.00", cfo(spent="900.00", total="900.00")),
            ("yes", "0.00", "0.00", {}),
            ("no", "1.01", "0.00", cfo(usd="1.009", spent="0", total="0")),
            ("yes", "1.00", "0.00", cfo(usd="1.009", spent="0", total="0")),
            ("unjudged", None, "0.00", cfo()),
            ("unjudged", "1.00", None, cfo()),
            ("unjudged", "1.00", "1.00", {}),
        ]
        for expected, once, monthly, figures in cases:
            value = proposal()
            value["options"][0] = option("conservative", once, monthly)
            with self.subTest(expected=expected, once=once, monthly=monthly):
                books = self.staged(value, figures=figures)
                self.assertEqual(self.record(books)["options"][0]["fits"], expected)
                words = {"unjudged": "not judged"}.get(expected, expected)
                first = books.run("summary", "--proposals")[1].split("**Recommended**")[0]
                self.assertIn(f"- Fits the CFO's headroom: {words} (", first)

    def test_records_follow_the_risk_rank_and_only_proposed_risks(self):
        rows = (proposed_life("A1", "Q1", "tiny") + proposed_life("A2", "Q2", "single-host")
                + proposed_life("A3", "Q3", "stale-pin") + [row("A3", DAY, "accept", evidence="yes", question="Q3")])
        books = self.books(rows)
        for n in (1, 2, 3):
            put(books, f"proposals/Q{n}.json", proposal(f"A{n}", f"Q{n}"))
        _, summary, _ = books.summary()
        self.assertEqual([r["risk"] for r in summary["proposals"]], ["A2", "A1"], "rank order, without the accepted risk")
        out = books.run("summary", "--proposals")[1]
        self.assertLess(out.index("### A2 (P0"), out.index("### A1 (P3"))
        self.assertIn("\n\n### A1 (P3, score 6): `web-app`, `tiny`\n", out, "blocks are joined by a blank line")

    def test_a_block_prints_what_the_proposal_holds(self):
        code, out, _ = self.staged().run("summary", "--proposals")
        self.assertEqual(code, 0)
        for line in ("### A1 (P0, score 16): `web-app`, `single-host`", "**Conservative**", "- What: Do the bold thing",
                     "- Cost (inferred): cash once $100.00, cash monthly $10.00, API-equivalent not stated. Basis: A price page",
                     f"- Quality effect on `{KEY}`, now `412000` (guess): Should drop",
                     "- Can be undone: yes. Revert the change", "- Blast radius (measured): One service",
                     "- Source: The vendor's docs", f"- Fits the CFO's headroom: yes (CFO figures for 2026-12, as of {STAGED_DAY})",
                     "- Recommendation: recommended", "- Reason: It is enough", "- Label: inferred"):
            self.assertIn(line + "\n", out)

    def test_without_proposals_there_is_nothing_to_print(self):
        books = self.books(proposed_life())
        self.assertEqual(books.run("summary", "--proposals")[:2], (0, ""))
        _, summary, _ = books.summary()
        self.assertEqual((summary["proposals"], summary["headroom"], summary["inputs"]), ([], None, {"cfo": None, "quality": None}))
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            books.run("summary", "--json", "--proposals")


class BriefTests(ProposalCase):
    def brief(self, text):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "brief.md"
        path.write_text(text, encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = arch.main(["brief-check", str(path)])
        return code, out.getvalue() + err.getvalue()

    def parts(self, books):
        code, raw, err = books.run("summary", "--json")
        self.assertEqual(code, 0, err)
        return books.run("summary", "--proposals")[1], f"```json\n{raw}```\n"

    def test_a_brief_carries_each_block_verbatim(self):
        value = proposal()
        value["options"][2] = option("bold", "900.00", "10.00")
        block, summary = self.parts(self.staged(value))
        good = f"# Brief\n\n{block}\n{summary}"
        code, out = self.brief(good)
        self.assertEqual(code, 0, out)
        changed = {
            "a number": good.replace("cash once $900.00", "cash once $10.00"),
            "no to yes": good.replace("headroom: no (", "headroom: yes ("),
            "left out": f"# Brief\n\n{summary}",
            "fenced": f"# Brief\n\n~~~\n{block}~~~\n\n{summary}",
            "commented": f"# Brief\n\n<!--\n{block}-->\n\n{summary}",
            "after an unclosed comment": f"# Brief\n\n{summary}\n<!--\n{block}",
            "after an unclosed fence": f"# Brief\n\n{summary}\n```\n{block}",
            "words added": good.replace("- Label: inferred\n", "- Label: inferred, probably\n"),
        }
        for step, text in changed.items():
            with self.subTest(step):
                self.assertNotEqual(text, good)
                code, out = self.brief(text)
                self.assertEqual(code, 1, out)
                self.assertIn("the proposal for A1 is not in the brief", out)

    def test_digits_and_direction_words_in_texts_survive_the_number_check(self):
        value = proposal()
        for one in value["options"]:
            one["what"] = "Cut 40 ms, 3 lower than 7"
            one["quality"] = [{"key": KEY, "effect": "lower by 12%, fewer than 5 runs", "label": "guess"},
                              {"key": "/name", "effect": "faster", "label": "guess"}]
            one["sources"] = ["1. Page 9 of the guide", "lower bound 2e5"]
        block, summary = self.parts(self.staged(value, quality={**QUALITY, "name": "`<!-- 99 lower\n```"}))
        self.assertIn("\\u003c!-- 99 lower\\n\\u0060", block, "a staged string cannot open a comment or a fence")
        code, out = self.brief(f"# Brief\n\n{block}\n{summary}")
        self.assertEqual(code, 0, out)

    def test_a_number_before_backticked_code_and_a_direction_word_passes(self):
        value = proposal()
        value["options"][0]["what"] = "Cut 40 `ubuntu` fewer jobs"
        block, summary = self.parts(self.staged(value))
        code, out = self.brief(f"# Brief\n\n{block}\n{summary}")
        self.assertEqual(code, 0, out)

    def test_a_verdict_outside_the_printed_blocks_is_refused(self):
        value = proposal()
        value["options"][0]["what"] = "Check that it fits the CFO's headroom: then do it"
        block, summary = self.parts(self.staged(value))
        for step, text in (("a text quotes the line", f"{block}\n{summary}"), ("one summary pasted twice", f"{block}\n{summary}\n{summary}")):
            code, out = self.brief(f"# Brief\n\n{text}")
            self.assertEqual(code, 0, f"{step}: {out}")
        code, out = self.brief(f"# Brief\n\n{block}\n{block.replace('headroom: yes', 'headroom: no')}\n{summary}")
        self.assertEqual(code, 1, "an altered copy sits beside the printed block")
        self.assertIn("outside the blocks", out)
        code, out = self.brief(f"# Brief\n\n{block}\n- **Fits the CFO's headroom**: no\n\n{summary}")
        self.assertEqual(code, 1, "bold text does not hide the line")
        self.assertIn("outside the blocks", out)

    def test_a_pasted_summary_cannot_drop_a_proposal(self):
        _, summary = self.parts(self.staged())
        good = json.loads(summary.split("\n", 1)[1].rsplit("```", 1)[0])
        for step, changed in (("emptied", {**good, "proposals": []}), ("removed", {k: v for k, v in good.items() if k != "proposals"})):
            with self.subTest(step):
                code, out = self.brief(f"# Brief\n\n```json\n{json.dumps(changed)}\n```\n")
                self.assertEqual(code, 1, out)
                self.assertIn("A1 is proposed and the pasted summary has no proposal for it", out)

    def test_a_malformed_embedded_proposal_is_a_problem_line(self):
        block, summary = self.parts(self.staged())
        good = json.loads(summary.split("\n", 1)[1].rsplit("```", 1)[0])

        def damaged(damage):
            value = copy.deepcopy(good)
            damage(value)
            return f"# Brief\n\n```json\n{json.dumps(value)}\n```\n"

        deep = "# Brief\n\n```json\n" + json.dumps({**good, "proposals": "NEST"}).replace('"NEST"', "[" * 3000 + "]" * 3000) + "\n```\n"

        breaks = [lambda v: v.update(proposals=5), lambda v: v.update(proposals=[5]), lambda v: v.update(proposals=[{}]),
                  lambda v: v.pop("inputs"), lambda v: v["proposals"][0].update(risk=4),
                  lambda v: v["proposals"][0].update(options="abc"), lambda v: v["proposals"][0].update(options=[{"kind": 1}]),
                  lambda v: v["proposals"][0].update(recommendation=None),
                  lambda v: v["proposals"][0]["options"][0].update(fits=[]),
                  lambda v: v["proposals"][0].update(risk="\ud800")]
        for number, text in enumerate([damaged(damage) for damage in breaks] + [deep]):
            with self.subTest(number):
                code, out = self.brief(text)
                self.assertEqual(code, 1, out)
                self.assertTrue(out.strip(), "a line says why")

    def test_a_summary_without_proposals_is_checked_as_before(self):
        code, out = self.brief('# Brief\n\n```json\n{"risks": [], "counts": {}}\n```\n')
        self.assertEqual(code, 0, out)
        code, out = self.brief('# Brief\n\n```json\n{"risks": [], "counts": {}, "proposals": [{}]}\n```\n')
        self.assertEqual(code, 1, "the same brief with a proposal is refused")


WORDS = ("cut", "the", "job", "lower", "faster", "fewer", "3", "12%", "40", "ms", "1.", "#4", "May", "2026-01-04",
         "v1.2", "3-4", "$5.00", "a`b", "`p95`", "Python 3.12", "https://example.test/9", "0.5x", "(7)", "-->", "~~~", "é")


def phrase(chance):
    words = [chance.choice(WORDS) for _ in range(chance.randint(1, 8))]
    if words[0][0] in "-~":
        words.insert(0, "Run")
    return " ".join(words)


def random_option(chance, kind):
    money = lambda: chance.choice([None, "0.00", f"{chance.randint(0, 999)}.{chance.randint(0, 99):02d}"])
    label = lambda: chance.choice(arch.LABELS)
    return {
        "kind": kind, "what": phrase(chance),
        "cost": {"cash_once_usd": money(), "cash_monthly_usd": money(), "api_equivalent_usd": money(),
                 "label": label(), "basis": phrase(chance)},
        "quality": [{"key": chance.choice([KEY, "/repos/alpha/a~1b", "/repos/alpha/flaky", "/s", "/n", "/b", "/gone"]),
                     "effect": phrase(chance), "label": label()} for _ in range(chance.randint(0, 3))],
        "undo": {"possible": True, "how": phrase(chance)},
        "blast_radius": {"text": phrase(chance), "label": label()},
        "sources": [phrase(chance) for _ in range(chance.randint(1, 3))],
        "entry": {key: phrase(chance) for key in arch.ENTRY_KEYS},
    }


class PropertyTests(BriefTests):
    test_a_brief_carries_each_block_verbatim = None
    test_digits_and_direction_words_in_texts_survive_the_number_check = None
    test_a_number_before_backticked_code_and_a_direction_word_passes = None
    test_a_verdict_outside_the_printed_blocks_is_refused = None
    test_a_pasted_summary_cannot_drop_a_proposal = None
    test_a_malformed_embedded_proposal_is_a_problem_line = None
    test_a_summary_without_proposals_is_checked_as_before = None

    def test_random_valid_proposals_pass_and_repeat_byte_for_byte(self):
        chance = random.Random(2026)
        modes = ("single-host", "stale-pin", "quiet-job", "slow-restore", "tiny")
        for trial in range(60):
            count = chance.randint(1, 3)
            rows = []
            for n in range(1, count + 1):
                rows += proposed_life(f"A{n}", f"Q{n}", chance.choice(modes))
            books = self.books(rows)
            for n in range(1, count + 1):
                put(books, f"proposals/Q{n}.json", proposal(
                    f"A{n}", f"Q{n}", options=[random_option(chance, kind) for kind in arch.OPTION_KINDS],
                    recommendation={"option": chance.choice(arch.OPTION_KINDS), "reason": phrase(chance),
                                    "label": chance.choice(arch.LABELS), "decision": None}))
            put(books, "inputs/cfo.json", chance.choice([cfo(), cfo(spent="900.00"), {}]))
            put(books, "inputs/quality.json", {**QUALITY, "s": phrase(chance), "n": chance.choice([1e-07, -5, 2.5e20]), "b": False})
            with self.subTest(trial=trial):
                self.assertPasses(books, "a generated proposal")
                first = books.run("summary", "--json")
                self.assertEqual(len(json.loads(first[1])["proposals"]), count)
                self.assertEqual(first, books.run("summary", "--json"), "same books, same bytes")
                block, summary = self.parts(books)
                code, out = self.brief(f"# Brief\n\n{block}\n{summary}")
                self.assertEqual(code, 0, f"{out}\n{block}")


if __name__ == "__main__":
    unittest.main()
