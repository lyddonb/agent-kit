"""Tests for bstack's parallel-next roadmap reader (plugins/bstack/skills/parallel-next/scripts/roadmap.py)."""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/bstack/skills/parallel-next/scripts/roadmap.py"

spec = importlib.util.spec_from_file_location("roadmap", SCRIPT)
roadmap = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = roadmap
spec.loader.exec_module(roadmap)

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
slug = args[args.index("--repo") + 1]
data = json.load(open(os.environ["ROADMAP_FAKE_PULLS"]))
if slug not in data:
    sys.stderr.write("GraphQL: Could not resolve to a Repository\\n")
    sys.exit(1)
print(json.dumps(data[slug]))
"""

KIT = """# Roadmap

**Priority key:** **P0** first.

## P0

### R1. Install in every client
**What:** install it.
**Status (2026-11-02):** two clients done; the other three wait on
a human task.

# Widgets

## P1

### R5. Widget sizing
**What:** size widgets.
**Depends on:** R1.
**Done when:** a widget fits.
**Prioritize when:** a widget overflows twice, or before the
next widget release.

### R50. Widget colors
**Done when:** colors match.
**Done 2026-11-03** in widgets 1.2.0 (pull request 7).

### R51. Widget themes
**Status (2026-11-04):** built in widgets 1.3.0. Done when its pull request merges.

**Done when** is the predicate the checker reads.

| Item | Entry |
|---|---|
| Sizing | R5 |
"""

FILES = """# Roadmap

## P0

### R0. Verify the shared folder
**Progress:** one tool checked.
**Blocked by:** human task H4.

## P2

### R6. Per-item filters — Done
Shipped; see the docs.

### R7. Windows support
**Prioritize when:** someone asks.
"""

LEDGER = """# Roadmap

| Milestone | This repo's part | Starts when |
|---|---|---|
| **M0. Base** (done: v1.0.0) | The CLI | You approve the charter |
| **Receipts** (v1.1.0) | Receipts | Done |
| M1. Checks | Review entries | M0's gate passes (met 2026-11-02) |
| **Flags** | A flag convention | Rolling runs exist |

## M0 units

### M0 unit 4. The gate run
**Status:** Done, 2026-11-05, in a private project.

### Flags unit 1. The flag convention
**Status:** in progress. Pull request 3 is next.
"""

BOOKS = """# CFO roadmap

## Where code lives

| What | Repo | Status |
|---|---|---|

| What | Repo |
|---|---|
| Scripts | widgets |

## Phase 1. Prompted

| ID | Unit | Lands in | Depends on | Status |
|---|---|---|---|---|
| P1.1 | Books checker | widgets, books | H1 | Done: widgets #9 |
| P1.2 | Summary command | widgets | P1.1 | Not started |

### P1.1 Books checker

Details that a ranking does not need.

## Phase 4. Later

| ID | Unit | Lands in | Depends on | Status |
|---|---|---|---|---|
| P4.1 | Import spend | widgets | P1.1 | Not started |
"""

PHASES = """# Roadmap

| Phase | What it adds | Opens when | Dependencies to weigh |
|---|---|---|---|
| A0. Books | The books | Open | None |
| 1b. Catches | Catches per kind | Catches are in summary; escapes are not | R29 |
| 1d. CI time | Job rows | Done in run `2026-11-03-jobs` | None |
| 2. Coverage | Line coverage | Two phase 1 briefs merged | None |

**Status (2026-11-06):** A0 is done except its check
has not run on a hosted runner.
"""


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout


def items(text):
    return {i.id: i for i in roadmap.parse_roadmap("x", text)[0]}


def open_ids(text):
    return sorted(i for i, item in items(text).items() if not item.done)


def done_ids(text):
    return sorted(i for i, item in items(text).items() if item.done)


class ParseEntries(unittest.TestCase):
    def test_a_dated_done_line_closes_an_entry_and_done_when_does_not(self):
        self.assertEqual(done_ids(KIT), ["R50"], "only R50 has a **Done DATE** line")
        self.assertEqual(open_ids(KIT), ["R1", "R5", "R51"],
                         "a Done when line, or 'Done when' inside a status, leaves an entry open")

    def test_fields_run_across_wrapped_lines(self):
        r1, r5 = items(KIT)["R1"], items(KIT)["R5"]
        self.assertEqual(r1.status, "two clients done; the other three wait on a human task.")
        self.assertEqual(r5.trigger_label, "Prioritize when")
        self.assertEqual(r5.trigger, "a widget overflows twice, or before the next widget release.")
        self.assertEqual(r5.depends, "R1.")

    def test_priority_and_section_come_from_the_headings_above(self):
        r1, r5 = items(KIT)["R1"], items(KIT)["R5"]
        self.assertEqual((r1.priority, r1.section), ("P0", "P0"))
        self.assertEqual((r5.priority, r5.section), ("P1", "Widgets / P1"))
        self.assertEqual(r5.line, 16, "the line is the heading's line in the file")

    def test_a_table_without_a_status_or_trigger_column_is_not_items(self):
        self.assertNotIn("Sizing", items(KIT))

    def test_a_done_heading_closes_an_entry_and_blocked_by_is_a_dependency(self):
        self.assertEqual(done_ids(FILES), ["R6"])
        r0 = items(FILES)["R0"]
        self.assertEqual(r0.status, "one tool checked.", "Progress is read as the status")
        self.assertEqual(r0.depends, "human task H4.")

    def test_unit_headings_and_a_status_that_starts_with_done(self):
        found = items(LEDGER)
        self.assertTrue(found["M0 unit 4"].done, "a Status line that starts with Done closes it")
        self.assertFalse(found["Flags unit 1"].done)
        self.assertEqual(found["Flags unit 1"].title, "The flag convention")


class ParseTables(unittest.TestCase):
    def test_milestone_rows_close_on_a_done_name_or_a_done_trigger(self):
        self.assertEqual(done_ids(LEDGER), ["M0", "M0 unit 4", "Receipts"])
        self.assertEqual(open_ids(LEDGER), ["Flags", "Flags unit 1", "M1"])
        m1 = items(LEDGER)["M1"]
        self.assertEqual((m1.title, m1.trigger_label, m1.trigger),
                         ("Checks", "Starts when", "M0's gate passes (met 2026-11-02)"))

    def test_unit_tables_read_the_id_column_and_skip_other_tables(self):
        found = items(BOOKS)
        self.assertEqual(sorted(found), ["P1.1", "P1.2", "P4.1"],
                         "the detail heading and the code-placement table are not items")
        self.assertTrue(found["P1.1"].done)
        p12 = found["P1.2"]
        self.assertEqual((p12.title, p12.status, p12.depends, p12.lands_in),
                         ("Summary command", "Not started", "P1.1", ["widgets"]))
        self.assertEqual(p12.section, "Phase 1. Prompted")
        self.assertEqual(found["P1.1"].lands_in, ["widgets", "books"])

    def test_phase_tables_close_only_on_a_done_opens_when(self):
        self.assertEqual(done_ids(PHASES), ["1d"])
        self.assertEqual(open_ids(PHASES), ["1b", "2", "A0"])
        self.assertEqual(items(PHASES)["1b"].depends, "R29")

    def test_a_status_paragraph_outside_an_item_is_a_section_note(self):
        notes = roadmap.parse_roadmap("x", PHASES)[1]
        self.assertEqual([(n.label, n.text) for n in notes],
                         [("Status (2026-11-06)", "A0 is done except its check has not run on a hosted runner.")])


class MatchPulls(unittest.TestCase):
    def names(self, item_id, title="", branch=""):
        return roadmap.names_id(roadmap.id_pattern(item_id), {"title": title, "headRefName": branch})

    def test_an_id_matches_only_as_a_whole_token(self):
        self.assertTrue(self.names("R5", title="fix(widgets): sizing (R5)"))
        self.assertFalse(self.names("R5", title="fix(widgets): colors (R50)"))
        self.assertFalse(self.names("R5", title="docs: R54 to R57"))
        self.assertTrue(self.names("R51", branch="claude/r51-roadmap-reader"))
        self.assertFalse(self.names("R1", branch="claude/r10-tune"))
        self.assertFalse(self.names("A0", branch="claude/fix-a0f9ed"), "a hex suffix in a branch is not an id")
        self.assertFalse(self.names("1b", title="move 1bn rows"))

    def test_dotted_and_spaced_ids_match_their_branch_spellings(self):
        self.assertTrue(self.names("P4.1", branch="claude/p4-1-spend-import"))
        self.assertTrue(self.names("P4.1", title="feat(cfo): import spend (P4.1)"))
        self.assertFalse(self.names("P4.1", title="feat(cfo): forecast (P4.10)"))
        self.assertFalse(self.names("P4.1", branch="claude/p4-10-forecast"))
        self.assertTrue(self.names("M0 unit 4", title="feat: the gate run (M0 unit 4)"))
        self.assertTrue(self.names("1b", title="quality phase 1b catches"))

    def test_an_id_with_no_digit_is_not_searched(self):
        self.assertIsNone(roadmap.id_pattern("Flags"))
        self.assertIsNone(roadmap.id_pattern("2"))


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.pulls = {}
        bin_dir = self.root / ".bin"
        bin_dir.mkdir()
        fake = bin_dir / "gh"
        fake.write_text(FAKE_GH)
        fake.chmod(0o755)
        self.pulls_file = self.root / ".pulls.json"
        self.env = {k: os.environ.get(k) for k in ("ROADMAP_GH", "ROADMAP_FAKE_PULLS")}
        os.environ["ROADMAP_GH"] = str(fake)
        os.environ["ROADMAP_FAKE_PULLS"] = str(self.pulls_file)

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def repo(self, name, text=None, slug=None):
        path, bare = self.root / name, self.root / ".origins" / f"{name}.git"
        bare.parent.mkdir(exist_ok=True)
        git(self.root, "init", "-q", "--bare", "-b", "main", str(bare))
        git(self.root, "init", "-q", "-b", "main", str(path))
        git(path, "config", "user.email", "t@example.com")
        git(path, "config", "user.name", "t")
        (path / "README.md").write_text("x\n")
        if text is not None:
            (path / "ROADMAP.md").write_text(text)
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "c0")
        git(path, "remote", "add", "origin", str(bare))
        git(path, "push", "-q", "origin", "main")
        git(path, "fetch", "-q", "origin")
        if slug:
            git(path, "remote", "set-url", "origin", f"https://github.com/{slug}.git")
        return path

    def run_main(self, *args):
        self.pulls_file.write_text(json.dumps(self.pulls))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = roadmap.main([str(self.root), *args])
        return code, out.getvalue()

    def test_reads_the_default_branch_copy_and_lists_the_pulls_that_name_each_open_item(self):
        widgets = self.repo("widgets", KIT, slug="example/widgets")
        (widgets / "ROADMAP.md").write_text(KIT.replace("### R5. Widget sizing", "### R5. Widget sizing — Done"))
        self.repo("books", BOOKS, slug="example/books")
        self.pulls = {
            "example/widgets": [
                {"number": 7, "title": "feat(widgets): colors (R50)", "headRefName": "feat/colors"},
                {"number": 8, "title": "feat(widgets): sizing part 1", "headRefName": "claude/r5-sizing"},
                {"number": 9, "title": "feat(cfo): a books checker (P1.1)", "headRefName": "feat/books"},
                {"number": 11, "title": "feat(cfo): import spend", "headRefName": "claude/p4-1-spend"},
            ],
            "example/books": [{"number": 2, "title": "docs: P1.2 plan", "headRefName": "docs/plan"}],
        }
        code, out = self.run_main("--json")
        self.assertEqual(code, 0, out)
        data = json.loads(out)
        repos = {r["name"]: {i["id"]: i for i in r["items"]} for r in data["repos"]}
        r5 = repos["widgets"]["R5"]
        self.assertFalse(r5["done"], "the uncommitted working-tree edit is not read")
        self.assertEqual([p["number"] for p in r5["pulls"]], [8], "R50's pull request does not name R5")
        self.assertIsNone(repos["widgets"]["R50"]["pulls"], "done items are not searched")
        self.assertEqual([(p["repo"], p["number"]) for p in repos["books"]["P1.2"]["pulls"]], [("books", 2)])
        self.assertEqual([(p["repo"], p["number"]) for p in repos["books"]["P4.1"]["pulls"]], [("widgets", 11)],
                         "a Lands in repo is searched too")
        self.assertEqual(data["repos"][0]["source"], "origin/main")

    def test_markdown_lists_open_items_with_their_fields_and_the_done_ids(self):
        self.repo("widgets", KIT, slug="example/widgets")
        self.pulls = {"example/widgets": [{"number": 8, "title": "sizing (R5)", "headRefName": "x"}]}
        code, out = self.run_main()
        self.assertEqual(code, 0, out)
        self.assertIn("Read 1 roadmaps: widgets 3 open of 4.", out)
        self.assertIn("- **R5** (P1) Widget sizing (ROADMAP.md:16)\n"
                      "  - prioritize when: a widget overflows twice, or before the next widget release.\n"
                      "  - depends on: R1.\n"
                      "  - merged PRs: #8 sizing (R5)\n", out)
        self.assertIn("  - merged PRs: none name it\n", out)
        self.assertIn("Done: R50.", out)
        self.assertNotIn("**R50**", out)

    def test_a_repo_without_a_roadmap_is_named_and_skipped(self):
        self.repo("widgets", KIT)
        self.repo("plain")
        code, out = self.run_main("--no-pulls")
        self.assertEqual(code, 0, out)
        self.assertIn("No ROADMAP.md: plain.", out)
        self.assertIn("Merged pull requests were not searched (--no-pulls).", out)

    def test_a_roadmap_with_no_items_fails(self):
        self.repo("odd", "# Roadmap\n\nWe will do things.\n")
        code, out = self.run_main("--no-pulls")
        self.assertEqual(code, 1)
        self.assertIn("- odd: ROADMAP.md at origin/main: no items found", out)

    def test_an_unread_pull_list_is_never_reported_as_none(self):
        self.repo("widgets", KIT, slug="example/widgets")
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("merged PRs: not searched (not read: widgets)", out)
        self.assertNotIn("none name it", out)
        self.assertIn("- widgets: gh pr list --state merged: GraphQL: Could not resolve to a Repository", out)

    def test_a_pull_list_at_the_limit_is_unread(self):
        self.repo("widgets", KIT, slug="example/widgets")
        self.pulls = {"example/widgets": [{"number": n, "title": "x", "headRefName": "x"}
                                          for n in range(roadmap.PULL_LIMIT)]}
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("the limit, so older ones were not read", out)


if __name__ == "__main__":
    unittest.main()
