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


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = ca.main(list(argv))
    return code, out.getvalue()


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
