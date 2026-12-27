"""Tests for bstack's context-audit script (plugins/bstack/skills/context-audit/scripts/context_audit.py)."""
import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/bstack/skills/context-audit/scripts/context_audit.py"

spec = importlib.util.spec_from_file_location("context_audit", SCRIPT)
ca = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ca
spec.loader.exec_module(ca)


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def make_repo(root: Path, name: str, files: dict) -> Path:
    repo = root / name
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    repo.mkdir(exist_ok=True)
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    return repo


def run_both(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ca.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run(*argv: str) -> tuple[int, str]:
    return run_both(*argv)[:2]


SKILL = "---\nname: demo\ndescription: Demo skill for tests.\n---\n\n# Demo\n\nDo one thing. Then another.\n"


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = make_repo(self.tmp, "kit", {
            "AGENTS.md": "# Rules\n\n- Run make check.\n- Never push to main.\n",
            "plugins/p/skills/demo/SKILL.md": SKILL,
            "plugins/p/skills/demo/references/more.md": "Read this when stuck.\n",
            "plugins/p/skills/demo/references/templates/AGENTS.md": "template\n",
            "tests/fixtures/AGENTS.md": "fixture\n",
            "ROADMAP.md": "# Roadmap\n",
            "src/main.py": "print(1)\n",
        })

    def test_loads_are_classified_and_fixtures_skipped(self):
        loads = {e.path: e.load for e in ca.inventory([self.repo])}
        self.assertEqual(loads, {
            "AGENTS.md": "always",
            "plugins/p/skills/demo/SKILL.md": "invoke",
            "plugins/p/skills/demo/references/more.md": "read",
            "plugins/p/skills/demo/references/templates/AGENTS.md": "read",
            "ROADMAP.md": "plan",
        }, "fixtures and code are not agent text; a template AGENTS.md is not always loaded")

    def test_skill_description_counted_as_index_bytes(self):
        skill = next(e for e in ca.inventory([self.repo]) if e.path.endswith("SKILL.md"))
        self.assertEqual(skill.index_bytes, len("Demo skill for tests."))


class ClaimsTest(unittest.TestCase):
    def test_units(self):
        text = SKILL + "\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```bash\nmake check\n```\n- item one\n  continues\n"
        units = [(kind, body) for _, kind, body in ca.claim_units(text)]
        self.assertEqual(units, [
            ("sentence", "Do one thing."), ("sentence", "Then another."),
            ("row", "| a | b |"), ("row", "| 1 | 2 |"),
            ("code", "```bash\nmake check\n```"),
            ("sentence", "item one continues"),
        ], "frontmatter and headings are skipped, separator rows dropped, list items joined")


class ReadsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = make_repo(self.tmp, "kit", {
            "ROADMAP.md": "# Roadmap\n",
            "docs/GUIDE.md": "guide\n",
            "docs/UNUSED.md": "unused\n",
            "plugins/p/skills/demo/SKILL.md": SKILL,
            "plugins/p/skills/demo/references/more.md": "more\n",
        })
        self.logs = self.tmp / "logs"
        self.logs.mkdir()

    def transcript(self, *tool_uses: dict, cwd: str = "/work") -> None:
        lines = [json.dumps({"timestamp": "2026-12-01T00:00:00Z", "cwd": cwd,
                             "message": {"content": [{"type": "tool_use", **t}]}}) for t in tool_uses]
        (self.logs / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def opened(self) -> dict:
        code, out = run("reads", str(self.repo), "--claude-logs", str(self.logs), "--json")
        self.assertEqual(code, 0)
        return {f["path"]: f["opened"] for f in json.loads(out)["files"]}

    def test_counts_reads_skills_and_shell_reads_only(self):
        self.transcript(
            {"name": "Read", "input": {"file_path": f"{self.tmp}/kit/ROADMAP.md"}},
            {"name": "Skill", "input": {"skill": "p:demo"}},
            {"name": "Read", "input": {"file_path": "/home/x/.claude/plugins/cache/p/1.0/skills/demo/references/more.md"}},
            {"name": "Bash", "input": {"command": 'D=/x/kit/docs; cat "$D/GUIDE.md"; git add docs/UNUSED.md'}},
        )
        self.assertEqual(self.opened(), {
            "ROADMAP.md": 1, "docs/GUIDE.md": 1, "docs/UNUSED.md": 0,
            "plugins/p/skills/demo/SKILL.md": 1, "plugins/p/skills/demo/references/more.md": 1,
        }, "git add is not a read; a variable set in the same command resolves; an installed skill path maps back")

    def test_an_invoked_skill_recorded_from_reads_passes_decide_and_an_unused_one_is_void(self):
        text = "kit/plugins/p/skills/demo/SKILL.md"
        exp = make_repo(self.tmp, "exp", {"prereg.json": json.dumps({
            "compare": [["A", "B"]], "margin": 2, "min_replicates": 1, "exercises": {"A": [text]}})})
        rows = ["condition,replicate,score,opened"]
        for name, tool_use in (("used", {"name": "Skill", "input": {"skill": "p:demo"}}),
                               ("unused", {"name": "Bash", "input": {"command": "ls"}})):
            self.transcript(tool_use)
            code, out = run("reads", str(self.repo), "--claude-logs", str(self.logs), "--json")
            opened = [f"{f['repo']}/{f['path']}" for f in json.loads(out)["files"] if f["opened"]]
            rows.append(f"A,{name},10,{';'.join(opened)}")
        (exp / "scores.csv").write_text("\n".join([*rows, "B,b,7,"]) + "\n", encoding="utf-8")
        commit_all(exp, "scores")
        code, out = run("decide", str(exp / "prereg.json"), str(exp / "scores.csv"))
        self.assertEqual(code, 0, out)
        self.assertIn(f"void A: unused opened none of {text}", out)

    def test_slash_command_counts_as_a_skill_load(self):
        lines = [
            {"type": "user", "timestamp": "2026-12-01T00:00:00Z",
             "message": {"content": "<command-name>/p:demo</command-name>\n<command-args>fix it</command-args>"}},
            {"type": "user", "timestamp": "2026-12-01T00:00:01Z",
             "message": {"content": [{"type": "tool_result", "content": "<command-name>/p:demo</command-name>"}]}},
        ]
        (self.logs / "s.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        self.assertEqual(self.opened()["plugins/p/skills/demo/SKILL.md"], 1,
                         "a typed slash command loads the skill; the same text inside a tool result does not")

    def test_worktree_and_relative_paths_map_to_the_repo(self):
        self.transcript(
            {"name": "Read", "input": {"file_path": "/a/.worktrees/kit-feature/docs/GUIDE.md"}},
            {"name": "Bash", "input": {"command": "head -5 ROADMAP.md"}},
            cwd="/a/kit",
        )
        opened = self.opened()
        self.assertEqual((opened["docs/GUIDE.md"], opened["ROADMAP.md"]), (1, 1))

    def test_same_name_in_another_repo_is_not_a_read(self):
        self.transcript({"name": "Read", "input": {"file_path": "/elsewhere/other/docs/GUIDE.md"}})
        self.assertEqual(self.opened()["docs/GUIDE.md"], 0)


def commit_all(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", message)


class DecideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = make_repo(self.tmp, "exp", {
            "prereg.json": json.dumps({"compare": [["A", "C"]], "margin": 2, "min_replicates": 3}),
        })
        self.prereg = self.repo / "prereg.json"
        self.scores = self.repo / "scores.csv"

    def write_scores(self, a: list, c: list, commit: bool = True) -> None:
        rows = ["condition,replicate,score"] + [f"A,{i},{s}" for i, s in enumerate(a)] + \
               [f"C,{i},{s}" for i, s in enumerate(c)]
        self.scores.write_text("\n".join(rows) + "\n", encoding="utf-8")
        if commit:
            commit_all(self.repo, "scores")

    def decide(self) -> tuple[int, str]:
        return run("decide", str(self.prereg), str(self.scores))

    def test_drops_larger_set_that_does_not_lead_by_margin(self):
        self.write_scores([8, 9, 7], [7, 7, 6])
        code, out = self.decide()
        self.assertEqual(code, 1, out)
        self.assertIn("drop A", out)

    def test_keeps_larger_set_that_leads_by_margin(self):
        self.write_scores([9, 9, 10], [7, 6, 7])
        code, out = self.decide()
        self.assertEqual(code, 0, out)

    def test_refuses_uncommitted_rule(self):
        self.write_scores([8, 9, 7], [7, 7, 6])
        self.prereg.write_text(json.dumps({"compare": [["A", "C"]], "margin": 0}))
        self.assertEqual(self.decide()[0], 2, "a rule edited after the runs must not decide anything")

    def test_refuses_rule_recommitted_after_the_scores(self):
        self.write_scores([8, 9, 7], [7, 7, 6])
        self.prereg.write_text(json.dumps({"compare": [["A", "C"]], "margin": 0}))
        commit_all(self.repo, "loosen the rule")
        self.assertEqual(self.decide()[0], 2, "a rule moved after the scores landed must not decide anything")

    def test_refuses_scores_committed_with_the_rule(self):
        self.prereg.write_text(json.dumps({"compare": [["A", "C"]], "margin": 2}))
        self.write_scores([9, 9, 10], [7, 6, 7])
        self.assertEqual(self.decide()[0], 2, "rule and scores in one commit prove no order")

    def test_refuses_uncommitted_scores(self):
        self.write_scores([9, 9, 10], [7, 6, 7], commit=False)
        self.assertEqual(self.decide()[0], 2)

    def test_refuses_too_few_replicates(self):
        self.write_scores([9, 9], [1, 1, 1])
        self.assertEqual(self.decide()[0], 2)

    def test_empty_score_is_no_score_not_a_zero(self):
        self.write_scores([9, 9, 10, ""], [7, 6, 7])
        code, out = self.decide()
        self.assertEqual(code, 0, "a failed judge scored 0 would pull A's median to 9 and drop A: " + out)
        self.assertIn("no score A: 3", out)

    def test_says_when_no_condition_had_its_exposure_checked(self):
        self.write_scores([9, 9, 10], [7, 6, 7])
        self.assertIn("exposure not checked: A, C", self.decide()[1],
                      "a rule without exercises must not look like one that passed the check")

    def test_refuses_when_unscored_replicates_leave_too_few(self):
        self.write_scores([9, 9, ""], [7, 6, 7])
        code, _, err = run_both("decide", str(self.prereg), str(self.scores))
        self.assertEqual(code, 2, err)
        self.assertIn("condition A has 2 scored replicates, needs 3", err)

    def test_refuses_a_score_that_is_not_a_number(self):
        self.write_scores([9, 9, "n/a"], [7, 6, 7])
        self.assertEqual(self.decide()[0], 2, "only an empty score means no score")


class DecideExposureTest(unittest.TestCase):
    TEXT = ["kit/skills/mode/SKILL.md", "kit/skills/proof/SKILL.md"]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = make_repo(self.tmp, "exp", {"prereg.json": json.dumps({
            "compare": [["A", "B"]], "margin": 2, "min_replicates": 3, "exercises": {"A": self.TEXT}})})
        self.prereg = self.repo / "prereg.json"
        self.scores = self.repo / "scores.csv"

    def write_scores(self, rows: list, header: str = "condition,replicate,score,opened") -> None:
        self.scores.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
        commit_all(self.repo, "scores")

    def decide(self, *flags: str) -> tuple[int, str, str]:
        return run_both("decide", str(self.prereg), str(self.scores), *flags)

    def test_refuses_a_condition_whose_replicates_never_opened_the_text_under_test(self):
        self.write_scores(["A,a1,10,kit/AGENTS.md", "A,a2,10,", "A,a3,8,", "B,b1,10,", "B,b2,10,", "B,b3,9,"])
        code, out, err = self.decide()
        self.assertEqual(code, 2, "replicates that never used the text must not produce a verdict: " + out)
        self.assertIn("condition A has 0 scored replicates, needs 3", err)
        self.assertIn("void A: a1, a2, a3 opened none of kit/skills/mode/SKILL.md, kit/skills/proof/SKILL.md", err)
        self.assertNotIn("drop A", out + err)

    def test_void_replicate_stays_out_of_the_median(self):
        self.write_scores(["A,a1,10,kit/skills/mode/SKILL.md", "A,a2,10,kit/skills/proof/SKILL.md;kit/AGENTS.md",
                           "A,a3,9,kit/skills/mode/SKILL.md", "A,a4,0,kit/AGENTS.md",
                           "A,a5,0,", "B,b1,7,", "B,b2,6,", "B,b3,7,"])
        code, out, _ = self.decide()
        self.assertEqual(code, 0, "with a4 and a5 counted, A's median is 9 and A is dropped: " + out)
        self.assertIn("void A: a4, a5 opened none of", out)
        self.assertIn("keep A: median 10 vs B 7", out)

    def test_json_counts_what_was_left_out(self):
        self.write_scores(["A,a1,10,kit/skills/mode/SKILL.md", "A,a2,10,kit/skills/mode/SKILL.md",
                           "A,a3,9,kit/skills/mode/SKILL.md", "A,a4,3,", "B,b1,7,", "B,b2,6,", "B,b3,7,", "B,b4,,"])
        code, out, _ = self.decide("--json")
        verdict = json.loads(out)[0]
        self.assertEqual((code, verdict["void_larger"], verdict["unscored_larger"],
                          verdict["void_smaller"], verdict["unscored_smaller"]), (0, 1, 0, 0, 1))

    def test_condition_the_rule_does_not_name_is_never_void(self):
        self.write_scores(["A,a1,10,kit/skills/mode/SKILL.md", "A,a2,10,kit/skills/mode/SKILL.md",
                           "A,a3,9,kit/skills/mode/SKILL.md", "B,b1,7,", "B,b2,6,", "B,b3,7,"])
        code, out, _ = self.decide()
        self.assertEqual(code, 0, out)
        self.assertNotIn("void", out)

    def test_refuses_scores_without_an_opened_column(self):
        self.write_scores(["A,a1,10", "A,a2,10", "A,a3,9", "B,b1,7", "B,b2,6", "B,b3,7"],
                          header="condition,replicate,score")
        code, _, err = self.decide()
        self.assertEqual(code, 2, "exposure that was never recorded must not pass as exposure")
        self.assertIn("opened column", err)

    def test_names_replicates_by_task_when_scores_span_tasks(self):
        self.write_scores(["t1,A,1,10,", "t8,A,1,10,", "t8,A,2,8,", "t1,B,1,10,", "t1,B,2,10,", "t8,B,1,9,"],
                          header="task,condition,replicate,score,opened")
        self.assertIn("void A: t1/1, t8/1, t8/2 opened none of", self.decide()[2])

    def test_says_which_compared_condition_was_not_checked(self):
        self.write_scores(["A,a1,10,kit/skills/mode/SKILL.md", "A,a2,10,kit/skills/mode/SKILL.md",
                           "A,a3,9,kit/skills/mode/SKILL.md", "B,b1,7,", "B,b2,6,", "B,b3,7,"])
        code, out, _ = self.decide()
        self.assertIn("exposure not checked: B\n", out)
        self.assertEqual(json.loads(self.decide("--json")[1])[0]["exposure_unchecked"], ["B"])

    def test_refuses_exercises_for_a_condition_compare_does_not_name(self):
        self.prereg.write_text(json.dumps({"compare": [["A", "B"]], "margin": 2, "exercises": {"a": self.TEXT}}))
        commit_all(self.repo, "rule")
        self.write_scores(["A,a1,10,", "A,a2,10,", "A,a3,9,", "B,b1,7,", "B,b2,6,", "B,b3,7,"])
        code, _, err = self.decide()
        self.assertEqual(code, 2, "a mistyped condition would switch the check off without a word")
        self.assertIn("exercises names a, which compare does not", err)

    def test_refuses_an_empty_exercises_list(self):
        self.prereg.write_text(json.dumps({"compare": [["A", "B"]], "margin": 2, "exercises": {"A": []}}))
        commit_all(self.repo, "rule")
        self.write_scores(["A,a1,10,", "A,a2,10,", "A,a3,9,", "B,b1,7,", "B,b2,6,", "B,b3,7,"])
        self.assertEqual(self.decide()[0], 2, "an empty list would make the check pass on nothing")


class SpreadTest(unittest.TestCase):
    HEADER = "task,condition,replicate,item,score,opened"
    TOTALS = ["t1,A,1,,10,kit/s/SKILL.md", "t1,A,2,,8,kit/s/SKILL.md", "t1,A,3,,10,kit/s/SKILL.md",
              "t1,B,1,,7,", "t1,B,2,,7,", "t1,B,3,,7,"]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = make_repo(self.tmp, "exp", {"prereg.json": json.dumps({
            "compare": [["A", "B"]], "margin": 2, "min_replicates": 3, "exercises": {"A": ["kit/s/SKILL.md"]}})})
        self.prereg = self.repo / "prereg.json"
        self.scores = self.repo / "scores.csv"

    def write_scores(self, rows: list) -> None:
        self.scores.write_text("\n".join([self.HEADER, *rows]) + "\n", encoding="utf-8")
        commit_all(self.repo, "scores")

    def spread(self, *flags: str) -> tuple[int, str, str]:
        return run_both("spread", str(self.prereg), str(self.scores), *flags)

    def test_names_the_probe_that_splits_and_its_condition(self):
        self.write_scores(self.TOTALS + [
            "t1,A,1,probe_retry,1,", "t1,A,2,probe_retry,0,", "t1,A,3,probe_retry,1,",
            "t1,A,1,probe_empty,1,", "t1,A,2,probe_empty,1,", "t1,A,3,probe_empty,1,",
            "t1,B,1,probe_retry,0,", "t1,B,2,probe_retry,0,", "t1,B,3,probe_retry,0,"])
        code, out, err = self.spread()
        self.assertEqual(code, 0, err)
        self.assertIn("split A t1/probe_retry: t1/1 1, t1/2 0, t1/3 1", out)
        self.assertNotIn("probe_empty", out, "an item every replicate agrees on is not a split")
        self.assertNotIn("split B", out, "B's replicates agree with each other; differing from A is not a split")
        self.assertIn("widest total gap inside A: 2 (task t1)", out)
        self.assertIn("widest total gap inside B: 0 (task t1)", out)

    def test_void_and_unscored_replicates_are_not_read_as_disagreement(self):
        self.write_scores(self.TOTALS + ["t1,A,4,,0,", "t1,A,5,,,kit/s/SKILL.md",
            "t1,A,1,probe_retry,1,", "t1,A,2,probe_retry,1,", "t1,A,3,probe_retry,1,",
            "t1,A,4,probe_retry,0,", "t1,A,5,probe_retry,0,", "t1,A,1,rubric_clear,,"])
        code, out, err = self.spread()
        self.assertEqual(code, 0, err)
        self.assertNotIn("split", out.replace("no item splits", ""),
                         "replicate 4 never opened the text and 5 has no score, so their 0s are not disagreement")
        self.assertIn("widest total gap inside A: 2", out, "the void replicate's 0 must not widen A's gap to 10")

    def test_same_item_name_on_two_tasks_is_two_items(self):
        self.write_scores(self.TOTALS + ["t2,B,1,,5,", "t2,B,2,,5,",
            "t1,B,1,probe_a,1,", "t1,B,2,probe_a,1,", "t2,B,1,probe_a,0,", "t2,B,2,probe_a,0,"])
        code, out, _ = self.spread()
        self.assertNotIn("split", out.replace("no item splits", ""))
        self.assertIn("widest total gap inside B: 0 (task t", out, "totals are compared inside one task, never across tasks")

    def test_one_replicate_per_task_is_not_measured_not_a_gap_of_zero(self):
        self.write_scores(["t1,A,1,,10,kit/s/SKILL.md", "t2,A,1,,4,kit/s/SKILL.md", "t3,A,1,,9,kit/s/SKILL.md",
                           "t1,B,1,,7,", "t1,B,2,,6,", "t2,B,1,,7,",
                           "t1,A,1,probe_retry,1,", "t1,B,1,probe_retry,1,", "t1,B,2,probe_retry,1,"])
        code, out, err = self.spread()
        self.assertEqual(code, 0, err)
        self.assertIn("widest total gap inside A: not measured", out,
                      "three tasks with one replicate each say nothing about A's noise")
        self.assertIn("widest total gap inside B: 1 (task t1)", out)
        self.assertIn("not compared: 1 items have one scored replicate", out)
        self.assertIn("no item splits inside a condition (1 items compared)", out)
        report = json.loads(self.spread("--json")[1])
        self.assertEqual((report["within"]["A"]["gap"], report["items"], report["items_with_one_replicate"]),
                         (None, 1, 1))
        code, out, _ = run_both("decide", str(self.prereg), str(self.scores))
        self.assertIn("widest gap inside A not measured, inside B 1", out)
        self.assertIsNone(json.loads(run("decide", str(self.prereg), str(self.scores), "--json")[1])[0]["within_larger"])

    def test_refuses_an_item_whose_replicate_has_no_total_row(self):
        self.write_scores(self.TOTALS + ["t1,A,9,probe_retry,1,"])
        code, _, err = self.spread()
        self.assertEqual(code, 2)
        self.assertIn("item probe_retry of A t1/9 has no row without an item", err)

    def test_says_when_there_are_no_item_rows(self):
        self.write_scores(self.TOTALS)
        code, out, _ = self.spread()
        self.assertEqual(code, 0)
        self.assertIn("no item rows among scored replicates", out)

    def test_json_lists_splits_and_gaps(self):
        self.write_scores(self.TOTALS + ["t1,A,1,probe_retry,1,", "t1,A,2,probe_retry,0,"])
        report = json.loads(self.spread("--json")[1])
        self.assertEqual(report["splits"], [{"condition": "A", "task": "t1", "item": "probe_retry",
                                             "scores": {"t1/1": 1.0, "t1/2": 0.0}}])
        self.assertEqual(report["within"]["A"], {"gap": 2.0, "task": "t1"})

    def test_decide_ignores_item_rows_and_prints_each_gap(self):
        self.write_scores(self.TOTALS + ["t1,A,1,probe_retry,0,", "t1,A,2,probe_retry,0,", "t1,A,3,probe_retry,0,"])
        code, out, err = run_both("decide", str(self.prereg), str(self.scores))
        self.assertEqual(code, 0, "item scores of 0 counted as totals would pull A's median to 4: " + out + err)
        self.assertIn("keep A: median 10 vs B 7, needs a lead of 2; gap 3, widest gap inside A 2, inside B 0", out)
        verdict = json.loads(run("decide", str(self.prereg), str(self.scores), "--json")[1])[0]
        self.assertEqual((verdict["gap"], verdict["within_larger"], verdict["within_smaller"]), (3.0, 2.0, 0.0))


class DueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = make_repo(self.tmp, "kit", {"AGENTS.md": "- Rule.\n"})

    def due(self, today: str) -> tuple[int, str]:
        return run("due", str(self.repo), "--today", today)

    def test_repo_is_named_by_its_origin_not_its_folder(self):
        git(self.repo, "remote", "add", "origin", "git@github.com:someone/kit.git")
        worktree = self.tmp / "kit-feature-branch"
        git(self.repo, "worktree", "add", "-q", str(worktree))
        self.assertEqual({e.repo for e in ca.inventory([worktree])}, {"kit"})
        self.assertIn("\tkit\t", run("due", str(worktree), "--today", "2026-12-03")[1])

    def test_never_audited_is_due(self):
        code, out = self.due("2026-12-03")
        self.assertEqual(code, 1)
        self.assertIn("no .agents/context-audit.json", out)

    def test_fresh_stamp_is_not_due_and_old_one_is(self):
        run("stamp", str(self.repo), "--date", "2026-12-01")
        self.assertEqual(self.due("2026-12-03")[0], 0)
        code, out = self.due("2027-04-01")
        self.assertEqual(code, 1)
        self.assertIn("days old", out)

    def test_growth_of_always_loaded_text_makes_it_due(self):
        run("stamp", str(self.repo), "--date", "2026-12-01")
        (self.repo / "AGENTS.md").write_text("- Rule.\n" + "- Another rule that nobody enforces.\n" * 60)
        code, out = self.due("2026-12-03")
        self.assertEqual(code, 1)
        self.assertIn("always text grew", out)


if __name__ == "__main__":
    unittest.main()
