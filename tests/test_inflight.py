"""Tests for bstack's parallel-next in-flight check (plugins/bstack/skills/parallel-next/scripts/inflight.py)."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/bstack/skills/parallel-next/scripts/inflight.py"

spec = importlib.util.spec_from_file_location("inflight", SCRIPT)
inflight = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = inflight
spec.loader.exec_module(inflight)

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
slug = args[args.index("--repo") + 1]
print(json.dumps(json.load(open(os.environ["INFLIGHT_FAKE_PULLS"])).get(slug, [])))
"""

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


def row(title, cwd, running, last_active, pr_state=None):
    return {"title": title, "cwd": str(cwd), "running": running, "last_active": last_active, "pr_state": pr_state}


def raw_row(n, title, cwd, running, last_active, pr_state=None):
    out = {"sessionId": f"local_{n:08d}", "title": title, "cwd": str(cwd), "branch": f"claude/x-{n}",
           "isArchived": False, "isRunning": running, "lastActivityAt": last_active, "group": None,
           "link": f"claude://example/{n}", "remoteControlActive": False}
    if pr_state:
        out.update(prNumber=n, prState=pr_state)
    return out


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout


def write(path, text="x\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Workspace:
    """A folder of repos, each with a bare origin so origin/main exists."""

    def __init__(self, root: Path):
        self.root = root

    def repo(self, name, commits=1, every=(), slug=None):
        path = self.root / name
        bare = self.root / ".origins" / f"{name}.git"
        bare.parent.mkdir(parents=True, exist_ok=True)
        git(self.root, "init", "-q", "--bare", "-b", "main", str(bare))
        git(self.root, "init", "-q", "-b", "main", str(path))
        git(path, "config", "user.email", "t@example.com")
        git(path, "config", "user.name", "t")
        write(path / "src/app.py")
        write(path / "docs/guide.md")
        for n in range(commits):
            for f in every:
                write(path / f, f"{n}\n")
            write(path / f"notes/{n}.md")
            git(path, "add", "-A")
            git(path, "commit", "-q", "-m", f"c{n}")
        git(path, "remote", "add", "origin", slug and f"https://github.com/{slug}.git" or str(bare))
        if slug:
            git(path, "remote", "set-url", "--push", "origin", str(bare))
            git(path, "config", "remote.origin.pushurl", str(bare))
        git(path, "push", "-q", str(bare), "main")
        git(path, "fetch", "-q", str(bare), "+refs/heads/*:refs/remotes/origin/*")
        git(path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        return path

    def worktree(self, repo, branch, home=".worktrees", files=(), dirty=()):
        tree = repo / home / branch.replace("/", "-")
        git(repo, "worktree", "add", "-q", "-b", branch, str(tree), "origin/main")
        git(tree, "config", "user.email", "t@example.com")
        git(tree, "config", "user.name", "t")
        for f in files:
            write(tree / f, "changed\n")
        if files:
            git(tree, "add", "-A")
            git(tree, "commit", "-q", "-m", "work")
        for f in dirty:
            write(tree / f, "dirty\n")
        return tree

    def publish(self, repo):
        bare = self.root / ".origins" / f"{repo.name}.git"
        git(repo, "push", "-q", str(bare), "main")
        git(repo, "fetch", "-q", str(bare), "+refs/heads/*:refs/remotes/origin/*")

    def land(self, repo, branch, how):
        if how == "merge":
            git(repo, "merge", "-q", "--no-ff", "-m", f"Merge {branch}", branch)
        else:
            git(repo, "merge", "-q", "--squash", branch)
            git(repo, "commit", "-q", "-m", f"{branch} (squashed)")
        self.publish(repo)

    def main_commit(self, repo, files, text):
        for f in files:
            write(repo / f, text)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"main: {text.strip()}")
        self.publish(repo)


class InflightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ws = Workspace(self.tmp)
        mock_env = dict(os.environ)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(mock_env)))
        os.environ["INFLIGHT_GH"] = "no-such-gh-binary-for-tests"

    def collect(self, candidates=None, sessions=None):
        parsed = inflight.read_session_list(sessions) if sessions is not None else None
        return inflight.collect([str(self.tmp)], candidates, parsed, now=NOW)

    def run_cli(self, sessions, candidates):
        files = {}
        for name, data in (("s.json", sessions), ("c.json", candidates)):
            files[name] = self.tmp / name
            files[name].write_text(json.dumps(data))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = inflight.main([str(self.tmp / "alpha"), "--sessions", str(files["s.json"]),
                                  "--candidates", str(files["c.json"]), "--json"])
        return code, out.getvalue(), err.getvalue()

    def row_errors(self, err):
        lines = [line.strip() for line in err.splitlines() if line.startswith("  row ")]
        return {int(line.split()[1].rstrip(":")): line for line in lines}

    def claims(self, report, repo):
        return [c for c in report.claims if c.repo == repo]

    def verdicts(self, report):
        return {v.id: v for v in report.verdicts}

    def test_worktree_claims_committed_and_uncommitted_files(self):
        repo = self.ws.repo("alpha")
        self.ws.worktree(repo, "feat/r12-export", files=["src/app.py"], dirty=["src/new.py"])
        [claim] = self.claims(self.collect(), "alpha")
        self.assertEqual(claim.kind, "worktree", "a linked worktree is a claim")
        self.assertEqual(claim.paths, ["src/app.py", "src/new.py"], "committed and untracked files both count")
        self.assertEqual(claim.ids, ["R12"], "the roadmap id comes from the branch name")

    def test_a_repos_own_fsmonitor_and_hooks_never_run(self):
        repo = self.ws.repo("alpha")
        tree = self.ws.worktree(repo, "feat/r12-export", files=["src/app.py"], dirty=["src/new.py"])
        marker = self.tmp / "ran"
        hook = self.tmp / "fsmonitor.sh"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        for where in (repo, tree):
            git(where, "config", "core.fsmonitor", str(hook))
        [claim] = self.claims(self.collect(), "alpha")
        self.assertFalse(marker.exists(), "a repo's core.fsmonitor must not run when inflight reads it")
        self.assertEqual(claim.paths, ["src/app.py", "src/new.py"])

    def test_worktree_with_no_changes_has_unknown_footprint(self):
        repo = self.ws.repo("alpha")
        self.ws.worktree(repo, "worktree-r7-try", home=".claude/worktrees")
        report = self.collect([{"id": "R8", "repo": "alpha", "paths": ["docs/guide.md"]}])
        [claim] = self.claims(report, "alpha")
        self.assertIsNone(claim.paths, "no changes means an unknown footprint, never an empty one")
        self.assertEqual(claim.ids, ["R7"], "claude -w names the branch worktree-NAME; the id is still read")
        self.assertIsNotNone(claim.idle_hours, "an unknown footprint says how long it has been idle")
        self.assertEqual(self.verdicts(report)["R8"].state, "unknown")

    def test_clean_worktree_merged_into_main_is_idle_not_unknown(self):
        repo = self.ws.repo("alpha")
        self.ws.worktree(repo, "feat/r20-done", files=["src/app.py"])
        self.ws.land(repo, "feat/r20-done", "merge")
        wip = self.ws.worktree(repo, "feat/r21-wip")
        git(wip, "commit", "-q", "--allow-empty", "-m", "start")
        report = self.collect([{"id": "R22", "repo": "alpha", "paths": ["docs/guide.md"]},
                               {"id": "R20", "repo": "alpha", "paths": ["docs/other.md"]}])
        self.assertEqual([c.ref for c in self.claims(report, "alpha")], ["feat/r21-wip"],
                         "a worktree whose branch was merged into main claims nothing, not even its ids")
        [idle] = report.idle
        self.assertEqual((idle.repo, idle.ref), ("alpha", "feat/r20-done"))
        self.assertIsNotNone(idle.idle_hours, "an idle worktree says how long it has been idle")
        v = self.verdicts(report)
        self.assertEqual(v["R22"].state, "unknown")
        self.assertEqual(len(v["R22"].reasons), 1, "only the unmerged worktree makes the footprint unknown")
        self.assertIn("feat/r21-wip", v["R22"].reasons[0])
        self.assertNotIn("taken", " ".join(v["R20"].reasons), "a merged worktree's branch id is not taken")
        self.assertIn("## Idle worktrees (1)", inflight.render(report))

    def test_fresh_worktree_on_main_stays_unknown_after_main_moves(self):
        repo = self.ws.repo("alpha")
        self.ws.worktree(repo, "claude/r23-fresh", home=".claude/worktrees")
        self.ws.main_commit(repo, ["notes/later.md"], "later\n")
        report = self.collect()
        [claim] = self.claims(report, "alpha")
        self.assertIsNone(claim.paths, "a just-made worktree behind main may be about to write anywhere")
        self.assertEqual(report.idle, [])

    def test_squash_merged_worktree_is_idle_after_main_moves_on(self):
        repo = self.ws.repo("alpha")
        self.ws.worktree(repo, "cursor/reflect-playbooks", files=["docs/guide.md", "src/app.py"])
        self.ws.land(repo, "cursor/reflect-playbooks", "squash")
        partial = self.ws.worktree(repo, "feat/r31-part", files=["src/part.py"])
        self.ws.land(repo, "feat/r31-part", "squash")
        write(partial / "src/extra.py", "not on main\n")
        git(partial, "add", "-A")
        git(partial, "commit", "-q", "-m", "more")
        self.ws.main_commit(repo, ["docs/guide.md", "src/part.py"], "main moved on\n")
        report = self.collect([{"id": "R30", "repo": "alpha", "paths": ["docs/guide.md"]},
                               {"id": "R32", "repo": "alpha", "paths": ["src/extra.py"]}])
        [claim] = self.claims(report, "alpha")
        self.assertEqual((claim.ref, claim.paths), ("feat/r31-part", ["src/extra.py"]),
                         "only the file whose content main never held is still claimed")
        self.assertEqual([i.ref for i in report.idle], ["cursor/reflect-playbooks"],
                         "a squash-merged worktree is idle even after main edits its files again")
        v = self.verdicts(report)
        self.assertEqual(v["R30"].state, "clear", "a file main already holds the branch's version of is free")
        self.assertEqual(v["R32"].state, "conflict")

    def test_worktree_stopped_mid_merge_claims_only_what_differs_from_main(self):
        repo = self.ws.repo("alpha")
        tree = self.ws.worktree(repo, "feat/r40-x", files=["src/app.py"])
        self.ws.main_commit(repo, ["src/app.py", "docs/guide.md"], "theirs\n")
        merge = subprocess.run(["git", "-C", str(tree), "merge", "-q", "origin/main"], capture_output=True, text=True)
        self.assertNotEqual(merge.returncode, 0, "the fixture needs a merge stopped on a conflict")
        git(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD")
        self.ws.main_commit(repo, ["docs/guide.md"], "main moved on\n")
        report = self.collect([{"id": "R41", "repo": "alpha", "paths": ["docs/guide.md"]},
                               {"id": "R42", "repo": "alpha", "paths": ["src/app.py"]}])
        [claim] = self.claims(report, "alpha")
        self.assertEqual(claim.paths, ["src/app.py"], "a staged file equal to main's content is not claimed")
        v = self.verdicts(report)
        self.assertEqual(v["R41"].state, "clear")
        self.assertEqual(v["R42"].state, "conflict", "the worktree still claims its real, conflicted change")

    def test_a_deleted_file_main_still_has_is_claimed(self):
        repo = self.ws.repo("alpha")
        committed = self.ws.worktree(repo, "feat/r50-drop")
        git(committed, "rm", "-q", "src/app.py")
        git(committed, "commit", "-q", "-m", "drop app")
        uncommitted = self.ws.worktree(repo, "feat/r51-drop")
        (uncommitted / "docs/guide.md").unlink()
        report = self.collect([{"id": "R52", "repo": "alpha", "paths": ["src/app.py"]},
                               {"id": "R53", "repo": "alpha", "paths": ["docs/guide.md"]}])
        self.assertEqual({c.ref: c.paths for c in self.claims(report, "alpha")},
                         {"feat/r50-drop": ["src/app.py"], "feat/r51-drop": ["docs/guide.md"]},
                         "deleting a file main still has is a change, committed or not")
        self.assertEqual(report.idle, [])
        v = self.verdicts(report)
        self.assertEqual((v["R52"].state, v["R53"].state), ("conflict", "conflict"))

    def test_header_counts_session_rows_read_and_live(self):
        self.ws.repo("alpha")
        alpha = self.tmp / "alpha"
        sessions = [row("R1 running", alpha, True, NOW.isoformat()),
                    row("R2 merged", alpha, False, NOW.isoformat(), "MERGED"),
                    row("R3 long ago", "/nowhere", False, (NOW - timedelta(hours=100)).isoformat())]
        text = inflight.render(self.collect(sessions=sessions))
        self.assertIn("3 session rows read, 1 live.", text.split("## Claims")[0])
        self.assertIn("No session list was given", inflight.render(self.collect()))
        _, out, _ = self.run_cli(sessions, [])
        self.assertEqual(json.loads(out)["sessions"], {"rows": 3, "live": 1})

    def test_idle_counts_from_when_head_moved_not_from_the_commit(self):
        repo = self.ws.repo("alpha")
        old = {**os.environ, "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z", "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z"}
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "old"], check=True, env=old)
        git(repo, "worktree", "add", "-q", "-b", "fresh", str(repo / ".worktrees/fresh"), "HEAD")
        [claim] = self.claims(self.collect(), "alpha")
        self.assertLess(claim.idle_hours, 2, "a worktree made just now is not idle, however old its commit")

    def test_dotted_ids_are_kept_whole(self):
        repo = self.ws.repo("alpha")
        self.ws.worktree(repo, "claude/p2.3-export", files=["notes/x.md"])
        report = self.collect([{"id": "P2.3", "repo": "alpha", "paths": ["src/app.py"]},
                               {"id": "P2", "repo": "alpha", "paths": ["docs/guide.md"]}])
        self.assertEqual(inflight.ids_in_title("alpha P2.3: export"), ["P2.3"])
        v = self.verdicts(report)
        self.assertEqual(v["P2.3"].state, "taken")
        self.assertEqual(v["P2"].state, "clear", "P2.3 in flight does not take all of P2")

    def test_main_checkout_claims_only_when_dirty(self):
        repo = self.ws.repo("alpha")
        write(repo / ".worktrees/someone/file.txt")
        self.assertEqual(self.claims(self.collect(), "alpha"), [],
                         "a clean main checkout with an untracked worktree folder claims nothing")
        write(repo / "docs/guide.md", "edited\n")
        [claim] = self.claims(self.collect(), "alpha")
        self.assertEqual((claim.kind, claim.paths), ("checkout", ["docs/guide.md"]))

    def test_overlap_on_a_working_file_is_a_conflict(self):
        repo = self.ws.repo("alpha")
        self.ws.worktree(repo, "feat/r1-a", files=["src/app.py"])
        report = self.collect([
            {"id": "R2", "repo": "alpha", "paths": ["src/*.py"]},
            {"id": "R3", "repo": "alpha", "paths": ["docs/"]},
        ])
        v = self.verdicts(report)
        self.assertEqual(v["R2"].state, "conflict", "a glob that matches a claimed file conflicts")
        self.assertIn("src/app.py", v["R2"].reasons[0])
        self.assertEqual(v["R3"].state, "clear", "a disjoint folder is clear")

    def test_overlap_only_on_hot_files_is_a_rebase(self):
        repo = self.ws.repo("alpha", commits=12, every=["CHANGELOG.md"])
        self.ws.worktree(repo, "feat/r1-a", files=["CHANGELOG.md", "src/app.py"])
        report = self.collect([
            {"id": "R2", "repo": "alpha", "paths": ["CHANGELOG.md", "docs/guide.md"]},
            {"id": "R3", "repo": "alpha", "paths": ["CHANGELOG.md", "src/app.py"]},
        ])
        self.assertIn("CHANGELOG.md", report.repos[0].hot)
        v = self.verdicts(report)
        self.assertEqual(v["R2"].state, "rebase", "sharing only a hot file means a rebase")
        self.assertEqual(v["R3"].state, "conflict", "a hot file does not excuse a shared working file")

    def test_short_history_has_no_hot_files(self):
        repo = self.ws.repo("alpha", commits=5, every=["CHANGELOG.md"])
        self.ws.worktree(repo, "feat/r1-a", files=["CHANGELOG.md"])
        report = self.collect([{"id": "R2", "repo": "alpha", "paths": ["CHANGELOG.md"]}])
        self.assertEqual(report.repos[0].hot, set(), "five commits are too few to call any file hot")
        self.assertEqual(self.verdicts(report)["R2"].state, "conflict")

    def test_candidates_conflict_with_better_kept_candidates_only(self):
        self.ws.repo("alpha")
        self.ws.worktree(self.tmp / "alpha", "feat/r1-a", files=["src/app.py"])
        report = self.collect([
            {"id": "R2", "repo": "alpha", "paths": ["src/app.py", "docs/new.md"]},
            {"id": "R3", "repo": "alpha", "paths": ["docs/new.md"]},
            {"id": "R4", "repo": "alpha", "paths": ["docs/guide.md"]},
            {"id": "R5", "repo": "alpha", "paths": ["docs/guide.md"]},
        ])
        v = self.verdicts(report)
        self.assertEqual(v["R2"].state, "conflict")
        self.assertEqual(v["R3"].state, "clear", "a dropped candidate does not block the ones below it")
        self.assertEqual(v["R4"].state, "clear")
        self.assertEqual(v["R5"].state, "conflict", "two kept candidates may not share a file")
        self.assertIn("candidate R4", v["R5"].reasons[0])

    def test_taken_by_id_even_without_overlap(self):
        repo = self.ws.repo("alpha")
        self.ws.worktree(repo, "docs/m3-unit1-notes", files=["notes/x.md"])
        report = self.collect([{"id": "M3", "repo": "alpha", "paths": ["src/app.py"]}])
        self.assertEqual(self.verdicts(report)["M3"].state, "taken")

    def test_ids_are_scoped_to_their_repo(self):
        self.ws.repo("alpha")
        beta = self.ws.repo("beta")
        self.ws.worktree(beta, "feat/r9-b", files=["src/app.py"])
        report = self.collect([{"id": "R9", "repo": "alpha", "paths": ["src/app.py"]}])
        self.assertEqual(self.verdicts(report)["R9"].state, "clear", "R9 in beta says nothing about alpha")

    def test_pull_requests_join_their_worktree_and_include_drafts(self):
        repo = self.ws.repo("alpha", slug="example/alpha")
        self.ws.worktree(repo, "feat/r1-a", files=["src/app.py"])
        pulls = [
            {"number": 4, "title": "Export rows (R1)", "url": "https://github.com/example/alpha/pull/4",
             "headRefName": "feat/r1-a", "isDraft": False, "files": [{"path": "docs/guide.md"}]},
            {"number": 5, "title": "Sketch R6", "url": "https://github.com/example/alpha/pull/5",
             "headRefName": "sketch", "isDraft": True, "files": [{"path": "notes/0.md"}]},
        ]
        fake = self.tmp / "gh"
        fake.write_text(FAKE_GH)
        fake.chmod(0o755)
        (self.tmp / "pulls.json").write_text(json.dumps({"example/alpha": pulls}))
        os.environ["INFLIGHT_GH"] = str(fake)
        os.environ["INFLIGHT_FAKE_PULLS"] = str(self.tmp / "pulls.json")
        report = self.collect([{"id": "R6", "repo": "alpha", "paths": ["src/other.py"]},
                               {"id": "R7", "repo": "alpha", "paths": ["notes/0.md"]}])
        worktree, draft = self.claims(report, "alpha")
        self.assertEqual(worktree.paths, ["docs/guide.md", "src/app.py"], "a PR's files join its worktree claim")
        self.assertEqual(draft.kind, "pull")
        self.assertIn("(draft)", draft.links[0], "drafts are work in flight")
        v = self.verdicts(report)
        self.assertEqual(v["R6"].state, "taken", "an id in a PR title claims it")
        self.assertEqual(v["R7"].state, "conflict")

    def test_sessions_claim_ids_while_live(self):
        self.ws.repo("alpha")
        self.ws.repo("beta")
        recent = (NOW - timedelta(hours=2)).isoformat()
        old = (NOW - timedelta(hours=100)).isoformat()
        sessions = [
            row("R1 in alpha", self.tmp / "alpha", False, recent),
            row("R2 done", self.tmp / "alpha", False, recent, "MERGED"),
            row("R3 long ago", self.tmp / "alpha", False, old),
            row("R4 running", self.tmp / "alpha", True, old),
            row("R5 elsewhere", "/nowhere", True, recent),
        ]
        report = self.collect([{"id": f"R{n}", "repo": "alpha", "paths": [f"docs/{n}.md"]} for n in range(1, 6)]
                              + [{"id": "R1", "repo": "beta", "paths": ["docs/x.md"]}], sessions)
        states = [(v.repo, v.id, v.state) for v in report.verdicts]
        self.assertEqual(states, [
            ("alpha", "R1", "taken"), ("alpha", "R2", "clear"), ("alpha", "R3", "clear"),
            ("alpha", "R4", "taken"), ("alpha", "R5", "clear"), ("beta", "R1", "clear"),
        ], "running or recent unmerged sessions claim; a session in alpha claims nothing in beta")
        self.assertNotIn("footprint", " ".join(r for v in report.verdicts for r in v.reasons),
                         "a session claims ids only, never an unknown footprint")

    def test_session_in_a_folder_of_repos_claims_ids_everywhere(self):
        git(self.tmp, "init", "-q", "-b", "main")
        git(self.tmp, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "w")
        self.ws.repo("alpha")
        sessions = [row("Work on M3", self.tmp, True, NOW.isoformat())]
        report = self.collect([{"id": "M3", "repo": "alpha", "paths": ["docs/x.md"]}], sessions)
        self.assertEqual(self.verdicts(report)["M3"].state, "taken")

    def test_workspace_worktree_claims_its_ids_in_every_repo(self):
        workspace = self.ws.repo(".", commits=1)
        self.ws.repo("alpha")
        self.ws.worktree(workspace, "claude/r9-x", home=".claude/worktrees")
        report = self.collect([{"id": "R9", "repo": "alpha", "paths": ["docs/guide.md"]},
                               {"id": "R10", "repo": "alpha", "paths": ["docs/guide.md"]}])
        v = self.verdicts(report)
        self.assertEqual(v["R9"].state, "taken", "a session's workspace worktree branch takes its id in child repos")
        self.assertEqual(v["R10"].state, "clear", "a workspace worktree's unknown footprint is not booked to children")

    def test_broken_worktree_link_is_stale(self):
        self.ws.repo("alpha")
        orphan = self.tmp / ".worktrees/alpha-old"
        write(orphan / ".git", "gitdir: /no/such/place/.git/worktrees/alpha-old\n")
        report = self.collect()
        self.assertEqual(len(report.stale), 1)
        self.assertIn("alpha-old", report.stale[0])

    def test_cli_exit_codes(self):
        self.ws.repo("alpha")
        cands = self.tmp / "c.json"
        cands.write_text(json.dumps([{"id": "R1", "repo": "nope", "paths": ["x"]}]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = inflight.main([str(self.tmp), "--candidates", str(cands), "--json"])
        self.assertEqual(code, 1, "a candidate in a repo that was not read is a problem")
        self.assertEqual(json.loads(out.getvalue())["problems"][0]["repo"], "nope")
        cands.write_text("{}")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(inflight.main([str(self.tmp), "--candidates", str(cands)]), 2,
                             "a candidates file that is not a list is a usage error")


    def test_session_rows_with_keys_it_does_not_read_are_refused(self):
        self.ws.repo("alpha")
        rows = [row("R1 fine", self.tmp / "alpha", True, NOW.isoformat()),
                {"title": "R2 busy", "cwd": str(self.tmp / "alpha"), "isRunning": True, "prState": "OPEN"},
                row("R3 extra", self.tmp / "alpha", True, NOW.isoformat()) | {"branch": "x"}]
        code, out, err = self.run_cli(rows, [{"id": "R2", "repo": "alpha", "paths": ["docs/x.md"]}])
        self.assertEqual(code, 1, "a session list with rows it cannot read must not exit 0")
        errors = self.row_errors(err)
        self.assertEqual(sorted(errors), [2, 3], "only the bad rows are reported")
        self.assertEqual(errors[2], 'row 2 ("R2 busy"): missing running, last_active, pr_state; '
                                    "unknown isRunning, prState", "the row, its title, and both kinds of key")
        self.assertEqual(errors[3], 'row 3 ("R3 extra"): unknown branch', "a key it does not read is refused")
        for key in ("title", "cwd", "running", "last_active", "pr_state"):
            self.assertIn(f'"{key}"', err.splitlines()[-2], "the error prints the key list")
        self.assertEqual(out, "", "no report is printed from a list it could not read")

    def test_session_rows_with_unreadable_values_are_refused(self):
        self.ws.repo("alpha")
        rows = [row("R1 when", self.tmp / "alpha", False, "yesterday"),
                row("R2 how", self.tmp / "alpha", "yes", NOW.isoformat()),
                raw_row(3, "R3 raw", self.tmp / "alpha", True, NOW.isoformat())]
        del rows[2]["lastActivityAt"]
        code, out, err = self.run_cli(rows, [{"id": "R1", "repo": "alpha", "paths": ["docs/x.md"]}])
        self.assertEqual(code, 1)
        errors = self.row_errors(err)
        self.assertEqual(errors[1], 'row 1 ("R1 when"): last_active is "yesterday"',
                         "an unparseable last_active reads as idle, so it is refused")
        self.assertEqual(errors[2], 'row 2 ("R2 how"): running is "yes"', "running must be true or false")
        self.assertEqual(errors[3], 'row 3 ("R3 raw"): missing lastActivityAt',
                         "a raw row is named by its own keys")
        self.assertEqual(out, "")

    def test_raw_list_sessions_reads_the_same_as_a_hand_mapped_list(self):
        self.ws.repo("alpha")
        today = datetime.now(timezone.utc)  # the command reads the real clock, so a fixed date goes stale
        recent = (today - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        old = (today - timedelta(hours=100)).isoformat().replace("+00:00", "Z")
        alpha = self.tmp / "alpha"
        cases = [("R1 recent, no pull", False, recent, None), ("R2 merged", False, recent, "MERGED"),
                 ("R3 long ago", False, old, "OPEN"), ("R4 running", True, old, "MERGED"),
                 ("R5 open pull", False, recent, "OPEN")]
        raw = [raw_row(n, t, alpha, r, a, p) for n, (t, r, a, p) in enumerate(cases, 1)]
        hand = [row(t, alpha, r, a, p) for t, r, a, p in cases]
        cands = [{"id": f"R{n}", "repo": "alpha", "paths": [f"docs/{n}.md"]} for n in range(1, 6)]
        raw_code, raw_out, raw_err = self.run_cli(raw, cands)
        hand_code, hand_out, _ = self.run_cli(hand, cands)
        self.assertEqual((raw_code, raw_err), (0, ""), "a raw list_sessions dump is read without complaint")
        self.assertEqual(json.loads(raw_out)["claims"], json.loads(hand_out)["claims"])
        self.assertEqual(json.loads(raw_out)["verdicts"], json.loads(hand_out)["verdicts"])
        states = {v["id"]: v["state"] for v in json.loads(raw_out)["verdicts"]}
        self.assertEqual(states, {"R1": "taken", "R2": "clear", "R3": "clear", "R4": "taken", "R5": "taken"})


if __name__ == "__main__":
    unittest.main()
