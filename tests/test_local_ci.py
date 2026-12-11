"""End-to-end tests for local_ci.py against a local bare repo and a stub `gh` that keeps GitHub's state in a JSON file."""
import fcntl
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/bstack/skills/local-ci/scripts/local_ci.py"
REPO = "owner/app"

# GET answers from the state file; POST/PATCH with --input - change it. Unknown calls fail loudly.
STUB_GH = r'''#!/usr/bin/env python3
import datetime, fcntl, json, os, re, sys
args = sys.argv[1:]
path = os.environ["STUB_STATE"]
lock = open(path + ".lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)
root = json.load(open(path))
assert args[0] == "api", args
url, _, query = args[1].partition("?")
q = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
method = args[args.index("-X") + 1] if "-X" in args else "GET"
body = json.load(sys.stdin) if "--input" in args else None
root.setdefault("calls", []).append([method, url, body])
out = None
name = re.match(r"repos/owner/(\w+)", url).group(1)
R = "repos/owner/" + name
st = root if name == "app" else root["repos"][name]
if method == "GET" and url == R:
    out = {"default_branch": "main"}
elif method == "GET" and url.startswith(R + "/commits/") and url.endswith("/statuses"):
    sha = url.split("/")[-2]
    out = list(reversed(st["statuses"].get(sha, [])))
elif method == "GET" and url.startswith(R + "/commits/"):
    out = {"sha": st["branches"][url.split("/")[-1]]}
elif method == "GET" and url == R + "/pulls":
    out = [[p for p in st["pulls"]]]
elif method == "GET" and re.fullmatch(R + r"/pulls/\d+", url):
    out = next(p for p in st["pulls"] if p["number"] == int(url.split("/")[-1]))
elif method == "GET" and url == R + "/actions/runs":
    out = {"workflow_runs": st.get("runs", {}).get(q["head_sha"], [])}
elif method == "GET" and re.fullmatch(R + r"/actions/runs/\d+/jobs", url):
    out = {"jobs": st["jobs"][url.split("/")[-2]]}
elif method == "POST" and url.startswith(R + "/statuses/"):
    if body["description"].startswith(root.get("refuse_status", "\0")):
        sys.exit("stub gh: status refused")
    body["updated_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    st["statuses"].setdefault(url.split("/")[-1], []).append(body)
elif method == "GET" and re.fullmatch(R + r"/issues/\d+/comments", url):
    out = [[c for c in st["comments"] if c["pr"] == int(url.split("/")[-2])]]
elif method == "POST" and re.fullmatch(R + r"/issues/\d+/comments", url):
    st["comments"].append({"id": len(st["comments"]) + 1, "pr": int(url.split("/")[-2]), "body": body["body"]})
elif method == "PATCH" and url.startswith(R + "/issues/comments/"):
    c = next(c for c in st["comments"] if c["id"] == int(url.split("/")[-1]))
    c["body"] = body["body"]
else:
    sys.exit(f"stub gh: unexpected call {args}")
with open(path + ".tmp", "w") as f:
    json.dump(root, f)
os.replace(path + ".tmp", path)
if out is not None:
    print(json.dumps(out))
'''


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class StubStateTest(unittest.TestCase):
    def test_concurrent_stub_calls_lose_no_update_and_a_reader_never_sees_a_torn_file(self):
        tmp = Path(tempfile.mkdtemp())
        gh = tmp / "gh"
        gh.write_text(STUB_GH)
        gh.chmod(0o755)
        state = tmp / "state.json"
        state.write_text(json.dumps({"statuses": {}}))
        env = dict(os.environ, STUB_STATE=str(state))
        workers, calls = 8, 15
        script = f"for i in $(seq {calls}); do {gh} api repos/owner/app >/dev/null || exit 1; done"
        procs = [subprocess.Popen(["sh", "-c", script], env=env) for _ in range(workers)]
        torn = 0
        while any(p.poll() is None for p in procs):
            try:
                json.loads(state.read_text())
            except ValueError:
                torn += 1
        self.assertEqual([p.returncode for p in procs], [0] * workers)
        self.assertEqual(torn, 0, "a reader saw a half-written state file")
        self.assertEqual(len(json.loads(state.read_text())["calls"]), workers * calls, "a stub call's update was lost")


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.origin = self.tmp / "origin.git"
        self.checkout = self.tmp / "checkout"
        self.dev = self.tmp / "dev"
        sh("git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        sh("git", "clone", "-q", str(self.origin), str(self.dev))
        for k, v in (("user.email", "t@example.invalid"), ("user.name", "t")):
            sh("git", "-C", str(self.dev), "config", k, v)
        self.main_sha = self.commit("echo main ok", "main")
        sh("git", "clone", "-q", str(self.origin), str(self.checkout))
        gh = self.tmp / "gh"
        gh.write_text(STUB_GH)
        gh.chmod(0o755)
        self.state = self.tmp / "state.json"
        self.write_state({"branches": {"main": self.main_sha}, "pulls": [], "statuses": {},
                          "comments": []})
        self.env = dict(os.environ, LOCAL_CI_GH=str(gh), STUB_STATE=str(self.state),
                        LOCAL_CI_STATE=str(self.tmp / "ci-state"), LOCAL_CI_HOST="testhost",
                        LOCAL_CI_LOAD_PER_CORE="0")

    def commit(self, ci_body, branch, ref=None):
        """Commit a scripts/ci whose body is ci_body on `branch` and push it (to `ref` if given)."""
        d = str(self.dev)
        if branch != "main":
            sh("git", "-C", d, "checkout", "-q", "-B", branch, "origin/main" if self.has_main() else "HEAD")
        ci = self.dev / "scripts" / "ci"
        ci.parent.mkdir(exist_ok=True)
        if ci_body is None:
            ci.unlink(missing_ok=True)
            (self.dev / "README").write_text(branch)
        else:
            ci.write_text("#!/bin/sh\n" + textwrap.dedent(ci_body) + "\n")
            ci.chmod(0o755)
        sh("git", "-C", d, "add", "-A")
        sh("git", "-C", d, "commit", "-q", "-m", branch)
        sha = sh("git", "-C", d, "rev-parse", "HEAD")
        sh("git", "-C", d, "push", "-q", "-f", "origin", f"HEAD:{ref or 'refs/heads/' + branch}")
        sh("git", "-C", d, "fetch", "-q", "origin")
        return sha

    def has_main(self):
        return subprocess.run(["git", "-C", str(self.dev), "rev-parse", "-q", "--verify", "origin/main"],
                              capture_output=True).returncode == 0

    def add_pr(self, number, ci_body):
        sha = self.commit(ci_body, f"pr{number}", ref=f"refs/pull/{number}/head")
        st = self.read_state()
        st["pulls"].append({"number": number, "head": {"sha": sha, "repo": {"full_name": REPO}},
                            "base": {"ref": "main"}})
        self.write_state(st)
        return sha

    def read_state(self):
        return json.loads(self.state.read_text())

    def write_state(self, st):
        self.state.write_text(json.dumps(st))

    def run_ci(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args, "--repo", f"{REPO}={self.checkout}"],
                              env=self.env, capture_output=True, text=True)

    def final(self, sha):
        return [s for s in self.read_state()["statuses"].get(sha, []) if s["state"] != "pending"]

    def move_main(self, ci_body):
        sh("git", "-C", str(self.dev), "checkout", "-q", "-B", "main", "origin/main")
        sha = self.commit(ci_body, "main")
        st = self.read_state()
        st["branches"]["main"] = sha
        self.write_state(st)
        return sha

    def repush(self, number, ci_body, onto=None):
        """Give PR `number` a new head: a fresh commit on main, or on `onto`."""
        if onto:
            sh("git", "-C", str(self.dev), "checkout", "-q", "-B", f"pr{number}", onto)
            (self.dev / "scripts" / "ci").write_text("#!/bin/sh\n" + textwrap.dedent(ci_body) + "\n")
            sh("git", "-C", str(self.dev), "commit", "-q", "-am", f"pr{number} again")
            sha = sh("git", "-C", str(self.dev), "rev-parse", "HEAD")
            sh("git", "-C", str(self.dev), "push", "-q", "-f", "origin", f"HEAD:refs/pull/{number}/head")
        else:
            sha = self.commit(ci_body, f"pr{number}", ref=f"refs/pull/{number}/head")
        st = self.read_state()
        next(p for p in st["pulls"] if p["number"] == number)["head"]["sha"] = sha
        self.write_state(st)
        return sha

    def gated(self, gate):
        """A scripts/ci body that waits (at most 30 s) for the test to create `gate`."""
        return f'i=0; while [ ! -e "{gate}" ] && [ $i -lt 600 ]; do sleep 0.05; i=$((i+1)); done; echo ok'

    def background(self, *args):
        return subprocess.Popen([sys.executable, str(SCRIPT), *args, "--repo", f"{REPO}={self.checkout}"],
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def wait_for(self, what, cond, proc):
        """Return once `cond` holds, however long `proc` takes to get there; fail once `proc` exits without it."""
        while not cond():
            if proc.poll() is not None:
                if cond():
                    return
                out, err = proc.communicate()
                self.fail(f"{what}: the process exited {proc.returncode} first\n{out}{err}")
            time.sleep(0.05)

    def has_status(self, sha):
        return bool(self.read_state()["statuses"].get(sha))

    def started(self):
        """The shas whose runs started, in order."""
        return [url.rsplit("/", 1)[-1] for method, url, body in self.read_state().get("calls", [])
                if method == "POST" and "/statuses/" in url and body["state"] == "pending"
                and body["description"].startswith("running on")]

    def land(self, sha):
        """Move main to a new commit with exactly `sha`'s files, as a merge of an up-to-date PR does."""
        d = str(self.dev)
        merged = sh("git", "-C", d, "commit-tree", f"{sha}^{{tree}}", "-p", "origin/main", "-p", sha, "-m", "merge")
        sh("git", "-C", d, "push", "-q", "origin", f"{merged}:refs/heads/main")
        sh("git", "-C", d, "fetch", "-q", "origin")
        st = self.read_state()
        st["branches"]["main"] = merged
        st["pulls"] = [p for p in st["pulls"] if p["head"]["sha"] != sha]
        self.write_state(st)
        return merged

    def posted(self):
        """Every status posted, in order, as (sha, state, description)."""
        return [(url.rsplit("/", 1)[-1], body["state"], body["description"])
                for method, url, body in self.read_state().get("calls", [])
                if method == "POST" and "/statuses/" in url]

    def conflicts_with_main(self, sha):
        p = subprocess.run(["git", "-C", str(self.origin), "merge-tree", "--write-tree", "refs/heads/main", sha],
                           capture_output=True, text=True)
        return p.returncode == 1 and bool(p.stdout.strip())


class LocalCITest(Harness):
    def test_passing_pr_gets_success_and_no_comment(self):
        sha = self.add_pr(1, 'test "$LOCAL_CI_BASE" = origin/main && git rev-parse origin/main >/dev/null && echo fine')
        p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        statuses = self.read_state()["statuses"][sha]
        self.assertEqual([s["state"] for s in statuses], ["pending", "success"], statuses)
        self.assertEqual(statuses[-1]["context"], "local-ci")
        self.assertIn("passed in", statuses[-1]["description"])
        self.assertEqual(self.read_state()["comments"], [], "a passing PR with no earlier failure gets no comment")
        self.assertEqual([s["state"] for s in self.final(self.main_sha)], ["success"], "the default branch head runs too")

    def test_failing_pr_gets_failure_and_one_comment_then_edited_on_pass(self):
        sha = self.add_pr(2, "echo step one\necho the real error >&2\nexit 3")
        self.run_ci("tick")
        self.assertEqual(self.final(sha)[-1]["state"], "failure")
        self.assertIn("the real error", self.final(sha)[-1]["description"])
        comments = self.read_state()["comments"]
        self.assertEqual(len(comments), 1)
        self.assertIn("the real error", comments[0]["body"])
        self.assertIn("<!-- local-ci -->", comments[0]["body"])

        fixed = self.add_pr(2, "echo fixed")
        st = self.read_state()
        st["pulls"] = [p for p in st["pulls"] if p["head"]["sha"] == fixed]
        self.write_state(st)
        self.run_ci("tick")
        self.assertEqual(self.final(fixed)[-1]["state"], "success")
        comments = self.read_state()["comments"]
        self.assertEqual(len(comments), 1, "the existing comment is edited, not a new one added")
        self.assertIn("passed", comments[0]["body"])

    def test_tick_output_names_each_job(self):
        self.add_pr(12, "echo ok")
        p = self.run_ci("tick")
        self.assertIn(f"{REPO}:main@{self.main_sha[:7]}: success", p.stdout)
        self.assertIn(f"{REPO}#12@", p.stdout)

    def test_finished_sha_is_not_rerun(self):
        sha = self.add_pr(3, "echo ok")
        self.run_ci("tick")
        self.run_ci("tick")
        self.assertEqual(len(self.read_state()["statuses"][sha]), 2, "the second tick posts nothing")

    def test_old_finished_status_is_not_rerun(self):
        sha = self.add_pr(11, "echo ok")
        st = self.read_state()
        st["statuses"][sha] = [{"state": "failure", "context": "local-ci", "updated_at": "2000-01-01T00:00:00Z"}]
        self.write_state(st)
        self.run_ci("tick")
        self.assertEqual(len(self.read_state()["statuses"][sha]), 1, "only a pending can go stale")

    def test_stale_pending_is_rerun_and_fresh_pending_is_not(self):
        sha = self.add_pr(4, "echo ok")
        st = self.read_state()
        st["statuses"][sha] = [{"state": "pending", "context": "local-ci", "updated_at": "2000-01-01T00:00:00Z"}]
        st["statuses"][self.main_sha] = [{"state": "pending", "context": "local-ci", "updated_at": "2099-01-01T00:00:00Z"}]
        self.write_state(st)
        self.run_ci("tick")
        self.assertEqual(self.final(sha)[-1]["state"], "success", "a pending left by a dead run is rerun")
        self.assertEqual(self.final(self.main_sha), [], "a pending from a run still in progress is left alone")

    def test_missing_scripts_ci_is_error(self):
        sha = self.add_pr(5, None)
        self.run_ci("tick")
        self.assertEqual(self.final(sha)[-1]["state"], "error")
        self.assertIn("scripts/ci", self.final(sha)[-1]["description"])

    def test_moved_head_posts_nothing_for_the_old_sha(self):
        old = self.add_pr(7, "echo ok")
        self.commit("echo newer", "pr7", ref="refs/pull/7/head")
        self.run_ci("tick")
        self.assertNotIn(old, self.read_state()["statuses"], "a sha that is no longer the head gets no status")

    def test_fork_pr_never_runs(self):
        sha = self.add_pr(8, "echo ok")
        st = self.read_state()
        st["pulls"][0]["head"]["repo"] = {"full_name": "someone/app"}
        self.write_state(st)
        self.run_ci("tick")
        self.assertNotIn(sha, self.read_state()["statuses"])

    def test_run_exit_code_follows_an_existing_verdict(self):
        sha = self.add_pr(13, "exit 1")
        self.run_ci("tick")
        p = self.run_ci("run", "--pr", "13")
        self.assertEqual(p.returncode, 1, "an existing failure is not reported as success")
        self.assertIn("failure (existing", p.stdout)
        self.assertEqual(len(self.final(sha)), 1, "nothing reruns without --force")

    def test_run_reruns_a_fresh_pending_once_it_holds_the_lock(self):
        sha = self.add_pr(14, "echo ok")
        st = self.read_state()
        st["statuses"][sha] = [{"state": "pending", "context": "local-ci", "updated_at": "2099-01-01T00:00:00Z"}]
        self.write_state(st)
        p = self.run_ci("run", "--pr", "14")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.final(sha)[-1]["state"], "success")

    def test_run_waits_for_a_tick_holding_the_lock(self):
        sha = self.add_pr(15, "sleep 2; exit 1")
        tick = subprocess.Popen([sys.executable, str(SCRIPT), "tick", "--repo", f"{REPO}={self.checkout}"],
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        lock = self.tmp / "ci-state" / "lock"
        for _ in range(100):
            if self.read_state().get("statuses", {}).get(sha):
                break
            subprocess.run(["sleep", "0.1"])
        p = self.run_ci("run", "--pr", "15")
        tick.wait()
        self.assertTrue(lock.exists())
        self.assertEqual(p.returncode, 1, "run waited and reported the tick's failure, not 0 for 'skipping'")
        self.assertNotIn("skipping", p.stdout)

    def test_run_force_reruns_a_finished_sha(self):
        sha = self.add_pr(9, "echo ok")
        self.run_ci("tick")
        p = self.run_ci("run", "--pr", "9")
        self.assertIn("success (existing", p.stdout)
        self.run_ci("run", "--pr", "9", "--force")
        self.assertEqual(len(self.final(sha)), 2)

    def test_checkout_working_tree_is_untouched(self):
        (self.checkout / "scratch.txt").write_text("mine")
        self.add_pr(10, "echo ok")
        self.run_ci("tick")
        self.assertEqual(sh("git", "-C", str(self.checkout), "status", "--porcelain"), "?? scratch.txt")
        self.assertEqual(sh("git", "-C", str(self.checkout), "worktree", "list").count("\n"), 0,
                         "the throwaway worktree is removed")


class ConflictTest(Harness):
    """A PR head that cannot merge into its base is not run, and its status says why."""

    def conflicted_pr(self, number):
        ran = self.tmp / f"ran-{number}"
        sha = self.add_pr(number, f'touch "{ran}"; echo ok')
        self.move_main("echo main moved")
        self.assertTrue(self.conflicts_with_main(sha), "the fixture must really conflict")
        return sha, ran

    def test_tick_does_not_run_a_conflicted_pr_and_says_why_once(self):
        sha, ran = self.conflicted_pr(20)
        clean = self.add_pr(21, "echo ok")
        p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        statuses = self.read_state()["statuses"].get(sha, [])
        self.assertEqual([s["state"] for s in statuses], ["error"], "no pending: the run never started")
        self.assertIn("conflicts with main", statuses[0]["description"])
        self.assertIn("new head", statuses[0]["description"])
        self.assertFalse(ran.exists(), "scripts/ci of a conflicted head never runs")
        self.assertEqual(self.read_state()["comments"], [], "a conflict opens no comment")
        self.assertEqual(self.final(clean)[-1]["state"], "success", "a PR that merges cleanly still runs")
        self.assertIn("conflicts with main", p.stdout)
        self.run_ci("tick")
        self.assertEqual(len(self.read_state()["statuses"][sha]), 1, "the same head is not examined again")

    def test_a_rebased_head_runs(self):
        old, _ = self.conflicted_pr(22)
        self.run_ci("tick")
        new = self.repush(22, "echo rebased")
        self.assertFalse(self.conflicts_with_main(new))
        self.run_ci("tick")
        self.assertEqual(self.final(new)[-1]["state"], "success")

    def test_a_conflict_edits_the_comment_an_earlier_failure_left(self):
        self.add_pr(23, "echo broken >&2; exit 1")
        self.run_ci("tick")
        self.assertIn("failure", self.read_state()["comments"][0]["body"])
        old_main = self.read_state()["branches"]["main"]
        self.move_main("echo main moved")
        new = self.repush(23, "echo fixed", onto=old_main)
        self.assertTrue(self.conflicts_with_main(new), "the fixture must really conflict")
        self.run_ci("tick")
        comments = self.read_state()["comments"]
        self.assertEqual(len(comments), 1)
        self.assertIn("no verdict", comments[0]["body"])
        self.assertIn("conflicts with main", comments[0]["body"])
        self.assertIn(new[:7], comments[0]["body"])
        self.assertNotIn("Last 80 lines", comments[0]["body"])

    def test_run_refuses_a_conflicted_pr_and_force_runs_the_head_as_it_is(self):
        sha, ran = self.conflicted_pr(24)
        p = self.run_ci("run", "--pr", "24")
        self.assertEqual(p.returncode, 1)
        self.assertIn("conflicts with main", p.stdout)
        self.assertEqual([s["state"] for s in self.read_state()["statuses"][sha]], ["error"])
        self.assertFalse(ran.exists())
        p = self.run_ci("run", "--pr", "24", "--force")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(ran.exists(), "--force runs the head without the conflict check")
        self.assertEqual(self.final(sha)[-1]["state"], "success")

    def test_a_branch_job_is_never_checked_for_conflicts(self):
        self.conflicted_pr(25)
        p = self.run_ci("run", "--branch", "main")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


class QueueTest(Harness):
    """The tick's order, and how an explicit run gets the slot between two of its jobs."""

    def second_repo(self):
        origin, dev, checkout = self.tmp / "lib.git", self.tmp / "lib-dev", self.tmp / "lib"
        sh("git", "init", "-q", "--bare", "-b", "main", str(origin))
        sh("git", "clone", "-q", str(origin), str(dev))
        for k, v in (("user.email", "t@example.invalid"), ("user.name", "t")):
            sh("git", "-C", str(dev), "config", k, v)
        (dev / "scripts").mkdir()
        (dev / "scripts" / "ci").write_text("#!/bin/sh\necho lib ok\n")
        (dev / "scripts" / "ci").chmod(0o755)
        sh("git", "-C", str(dev), "add", "-A")
        sh("git", "-C", str(dev), "commit", "-q", "-m", "lib")
        sh("git", "-C", str(dev), "push", "-q", "origin", "HEAD:refs/heads/main")
        sh("git", "clone", "-q", str(origin), str(checkout))
        sha = sh("git", "-C", str(dev), "rev-parse", "HEAD")
        st = self.read_state()
        st["repos"] = {"lib": {"branches": {"main": sha}, "pulls": [], "statuses": {}, "comments": []}}
        self.write_state(st)
        return sha, checkout

    def lib_pr(self, number):
        dev = str(self.tmp / "lib-dev")
        (self.tmp / "lib-dev" / "change").write_text(f"pr{number}")
        sh("git", "-C", dev, "add", "-A")
        sh("git", "-C", dev, "commit", "-q", "-m", f"pr{number}")
        sha = sh("git", "-C", dev, "rev-parse", "HEAD")
        sh("git", "-C", dev, "push", "-q", "origin", f"HEAD:refs/pull/{number}/head")
        sh("git", "-C", dev, "reset", "-q", "--hard", "HEAD~1")
        st = self.read_state()
        st["repos"]["lib"]["pulls"].append({"number": number, "head": {"sha": sha, "repo": {"full_name": "owner/lib"}},
                                            "base": {"ref": "main"}})
        self.write_state(st)
        return sha

    def test_tick_runs_prs_oldest_first_then_the_default_branch(self):
        first, second, third = self.add_pr(41, "echo ok"), self.add_pr(42, "echo ok"), self.add_pr(43, "echo ok")
        st = self.read_state()
        st["pulls"].reverse()
        self.write_state(st)
        p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.started(), [first, second, third, self.main_sha],
                         "GitHub listed the newest PR first; the tick runs the oldest first, "
                         "and the default branch head after every PR that waits")

    def test_every_pr_runs_before_any_default_branch(self):
        lib_main, lib_checkout = self.second_repo()
        app_pr = self.add_pr(44, "echo ok")
        lib_pr = self.lib_pr(7)
        p = subprocess.run([sys.executable, str(SCRIPT), "tick", "--repo", f"{REPO}={self.checkout}",
                            "--repo", f"owner/lib={lib_checkout}"], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.started(), [app_pr, lib_pr, self.main_sha, lib_main],
                         "PR heads in --repo order, then default branch heads in --repo order")

    def test_a_default_branch_head_whose_files_passed_is_settled_before_another_repos_pr_runs(self):
        _, lib_checkout = self.second_repo()
        both = ["tick", "--repo", f"{REPO}={self.checkout}", "--repo", f"owner/lib={lib_checkout}"]
        pr = self.add_pr(45, "echo ok")
        first = subprocess.run([sys.executable, str(SCRIPT), *both], env=self.env, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stderr)
        merged = self.land(pr)
        lib_pr = self.lib_pr(8)
        p = subprocess.run([sys.executable, str(SCRIPT), *both], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        order = [(sha, state) for sha, state, _ in self.posted() if sha in (merged, lib_pr)]
        self.assertEqual(order[:2], [(merged, "success"), (lib_pr, "pending")],
                         "a verdict that needs no run does not wait behind a run in another repo")
        self.assertNotIn(merged, self.started())

    def test_a_default_branch_that_cannot_be_fetched_does_not_keep_a_pr_from_running(self):
        _, lib_checkout = self.second_repo()
        sh("git", "-C", str(lib_checkout), "remote", "set-url", "origin", str(self.tmp / "gone.git"))
        pr = self.add_pr(46, "echo ok")
        p = subprocess.run([sys.executable, str(SCRIPT), "tick", "--repo", f"owner/lib={lib_checkout}",
                            "--repo", f"{REPO}={self.checkout}"], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, "the repo that could not be fetched still makes the tick exit 1")
        self.assertEqual(self.final(pr)[-1]["state"], "success", p.stderr)
        self.assertEqual(self.final(self.main_sha)[-1]["state"], "success", p.stderr)

    def test_default_branches_run_in_repo_order_when_no_pr_waits(self):
        lib_main, lib_checkout = self.second_repo()
        pr = self.add_pr(44, "echo ok")
        p = subprocess.run([sys.executable, str(SCRIPT), "tick", "--repo", f"{REPO}={self.checkout}",
                            "--repo", f"owner/lib={lib_checkout}"], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.final(pr)[-1]["state"], "success")
        self.assertEqual(self.started(), [pr, self.main_sha, lib_main])

    def wait_until_waiting(self, seconds=5):
        """Return once an explicit command holds its place in line (best effort: a script without
        the line never does, and the order assertion then fails on its own)."""
        waiting = self.tmp / "ci-state" / "waiting"
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if waiting.exists():
                with waiting.open("r") as fh:
                    try:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return
            time.sleep(0.05)

    def test_a_waiting_run_goes_next_and_the_tick_leaves_the_rest_to_the_next_tick(self):
        go = self.tmp / "go"
        slow = self.add_pr(51, self.gated(go))
        later = self.add_pr(52, "echo ok")
        wanted = self.add_pr(53, "echo ok")
        tick = self.background("tick")
        self.wait_for("the tick to start #51", lambda: self.has_status(slow), tick)
        run = self.background("run", "--pr", "53")
        self.wait_until_waiting()
        go.touch()
        run_out, run_err = run.communicate(timeout=60)
        tick_out, tick_err = tick.communicate(timeout=60)
        self.assertEqual(run.returncode, 0, run_out + run_err)
        self.assertEqual(self.started(), [slow, wanted],
                         "the run went right after the job in progress, ahead of the tick's next job")
        self.assertEqual([s["state"] for s in self.read_state()["statuses"][wanted]], ["pending", "success"],
                         "one run of the sha, by the explicit run")
        self.assertIn("waiting", tick_out)
        self.assertEqual(tick.returncode, 0, tick_err)
        self.run_ci("tick")
        self.assertEqual(self.final(later)[-1]["state"], "success", "the next tick goes on with the queue")

    def test_a_tick_takes_no_job_while_a_command_is_in_line(self):
        pr = self.add_pr(54, "echo ok")
        state = self.tmp / "ci-state"
        state.mkdir()
        with (state / "waiting").open("w") as in_line:
            fcntl.flock(in_line, fcntl.LOCK_SH)
            p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("skipping", p.stdout)
        self.assertEqual(self.started(), [], "the slot was free, and the tick left it to the command holding a place in line as `run` does")
        self.run_ci("tick")
        self.assertEqual(self.started(), [pr, self.main_sha])

    def test_run_reports_a_finished_verdict_without_waiting_for_the_slot(self):
        done = self.add_pr(60, "echo ok")
        self.run_ci("tick")
        self.assertEqual(self.final(done)[-1]["state"], "success")
        go = self.tmp / "go"
        slow = self.add_pr(61, self.gated(go))
        tick = self.background("tick")
        try:
            self.wait_for("the tick to start #61", lambda: self.has_status(slow), tick)
            try:
                p = subprocess.run([sys.executable, str(SCRIPT), "run", "--pr", "60", "--repo", f"{REPO}={self.checkout}"],
                                   env=self.env, capture_output=True, text=True, timeout=10)
            except subprocess.TimeoutExpired:
                self.fail("run waited for the slot to report a verdict that was already there")
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("success (existing", p.stdout)
            self.assertEqual(self.final(slow), [], "the tick's job was still running when run answered")
        finally:
            go.touch()
            tick.communicate(timeout=60)
        self.assertEqual(self.final(slow)[-1]["state"], "success", "a run that only read a verdict does not stop the tick")

    def test_a_pr_pushed_while_the_tick_works_runs_before_the_default_branch_head(self):
        go = self.tmp / "go"
        slow = self.add_pr(73, self.gated(go))
        tick = self.background("tick")
        self.wait_for("the tick to start #73", lambda: self.has_status(slow), tick)
        late = self.add_pr(74, "echo ok")
        go.touch()
        out, err = tick.communicate(timeout=60)
        self.assertEqual(tick.returncode, 0, err)
        self.assertEqual(self.started(), [slow, late, self.main_sha],
                         "a PR someone waits on goes ahead of the default branch head, which was there first")

    def test_a_default_branch_run_that_started_finishes_before_a_pr_that_arrives(self):
        go = self.tmp / "go"
        main = self.move_main(self.gated(go))
        tick = self.background("tick")
        self.wait_for("the tick to start main", lambda: self.has_status(main), tick)
        late = self.add_pr(75, "echo ok")
        self.assertEqual(self.final(main), [], "the branch run is still going")
        go.touch()
        out, err = tick.communicate(timeout=60)
        self.assertEqual(tick.returncode, 0, err)
        self.assertEqual([s["state"] for s in self.read_state()["statuses"][main]], ["pending", "success"],
                         "a run that started is never stopped to let a PR in")
        self.assertEqual(self.started(), [main, late], "the PR ran once the branch run was over")

    def test_a_head_pushed_during_a_tick_runs_in_that_tick(self):
        go = self.tmp / "go"
        slow = self.add_pr(71, self.gated(go))
        old = self.add_pr(72, "echo old")
        tick = self.background("tick")
        self.wait_for("the tick to start #71", lambda: self.has_status(slow), tick)
        new = self.repush(72, "echo new")
        go.touch()
        out, err = tick.communicate(timeout=60)
        self.assertEqual(tick.returncode, 0, err)
        self.assertNotIn(old, self.read_state()["statuses"], "the replaced head never ran")
        self.assertEqual(self.final(new)[-1:] and self.final(new)[-1]["state"], "success",
                         "the tick reads the queue again before each job")


class SupersededTest(Harness):
    """A PR run whose head is replaced mid-run is stopped; a branch run is not."""

    def setUp(self):
        super().setUp()
        self.env["LOCAL_CI_WATCH"] = "0.2"

    def test_a_pr_run_is_stopped_when_the_pr_gets_a_new_head(self):
        finished = self.tmp / "finished"
        old = self.add_pr(81, f'echo "$LOCAL_CI_RECORD" > /dev/null; sleep 30; touch "{finished}"')
        tick = self.background("tick")
        self.wait_for("the tick to start #81", lambda: self.has_status(old), tick)
        new = self.repush(81, "echo new")
        try:
            out, err = tick.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            tick.kill()
            self.fail("the run on the replaced head went on")
        self.assertEqual(tick.returncode, 0, err)
        statuses = self.read_state()["statuses"][old]
        self.assertEqual([s["state"] for s in statuses], ["pending", "error"], "the pending is closed, with no verdict")
        self.assertIn("new head", statuses[-1]["description"])
        self.assertEqual(self.read_state()["comments"], [], "a stopped run opens no comment")
        self.assertFalse(finished.exists())
        self.assertEqual(self.final(new)[-1:] and self.final(new)[-1]["state"], "success",
                         "the new head runs in the same tick")

    def test_a_pr_that_keeps_moving_goes_behind_the_prs_this_tick_has_not_run(self):
        busy = self.add_pr(91, "sleep 30")
        other = self.add_pr(92, "echo ok")
        tick = self.background("tick")
        self.wait_for("the tick to start #91", lambda: self.has_status(busy), tick)
        again = self.repush(91, "echo new")
        out, err = tick.communicate(timeout=60)
        self.assertEqual(tick.returncode, 0, err)
        self.assertEqual(self.started(), [busy, other, again, self.main_sha],
                         "the new head of a PR this tick already started waits for the PRs it has not")

    def test_a_branch_run_goes_on_when_the_branch_moves(self):
        go = self.tmp / "go"
        old = self.move_main(self.gated(go))
        run = self.background("run", "--branch", "main")
        self.wait_for("the run to start", lambda: self.has_status(old), run)
        self.move_main("echo newer")
        time.sleep(1)
        go.touch()
        out, err = run.communicate(timeout=60)
        self.assertEqual(run.returncode, 0, out + err)
        self.assertEqual(self.final(old)[-1]["state"], "success", "each default branch verdict is kept")


class TimeLimitTest(Harness):
    """A run stopped at the time limit has no verdict: the head runs again, and only a second stop in a row is red."""

    def setUp(self):
        super().setUp()
        st = self.read_state()
        st["statuses"][self.main_sha] = [{"state": "success", "context": "local-ci", "updated_at": "2000-01-01T00:00:00Z"}]
        self.write_state(st)
        self.fast = self.tmp / "fast"
        self.slow_unless_fast = f'[ -e "{self.fast}" ] || sleep 30; echo ok'

    def states(self, sha):
        return [s["state"] for s in self.read_state()["statuses"][sha]]

    def test_a_run_stopped_for_time_is_not_a_failure_and_a_later_tick_runs_the_head_again(self):
        sha = self.add_pr(1, self.slow_unless_fast)
        p = self.run_ci("tick", "--timeout", "1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.states(sha), ["pending", "pending"], "no red status: the run gave no verdict")
        said = self.read_state()["statuses"][sha][-1]["description"]
        self.assertIn("stopped for time after 1s on testhost", said)
        self.assertRegex(said, r"\(load \d+\): runs again while the head at load \d+ or less or after 2h",
                         "the status says how busy the machine was and when the head runs again")
        self.assertIn("run 1 of 2", said)
        self.assertLessEqual(len(said), 140, "GitHub cuts a description at 140 characters")
        self.assertEqual(self.read_state()["comments"], [], "a stop for time opens no comment")
        self.assertEqual(self.started(), [sha], "the tick that stopped it does not run it again")
        self.fast.touch()
        p = self.run_ci("tick", "--timeout", "120")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.started(), [sha, sha], "the next tick runs the head again, with no wait for the pending to go stale")
        self.assertEqual(self.states(sha)[-1], "success")

    def test_a_second_stop_in_a_row_is_a_failure_with_the_log(self):
        sha = self.add_pr(2, "echo slow step; " + self.slow_unless_fast)
        self.run_ci("tick", "--timeout", "1")
        self.run_ci("tick", "--timeout", "1")
        self.assertEqual(self.states(sha), ["pending", "pending", "pending", "failure"])
        said = self.final(sha)[-1]["description"]
        self.assertIn("timed out after 1s", said)
        self.assertIn("2 runs in a row", said)
        comments = self.read_state()["comments"]
        self.assertEqual(len(comments), 1, "a head that is red gets the log")
        self.assertIn("slow step", comments[0]["body"])
        self.run_ci("tick", "--timeout", "1")
        self.assertEqual(len(self.states(sha)), 4, "a head that stays red is not run a third time")

    def test_the_count_starts_again_after_a_verdict(self):
        sha = self.add_pr(3, self.slow_unless_fast)
        self.run_ci("tick", "--timeout", "1")
        self.fast.touch()
        self.run_ci("tick", "--timeout", "120")
        self.assertEqual(self.states(sha)[-1], "success")
        self.fast.unlink()
        p = self.run_ci("run", "--pr", "3", "--force", "--timeout", "1")
        self.assertEqual(p.returncode, 1, "a run with no verdict is not a pass")
        self.assertIn("stopped for time", p.stdout)
        last = self.read_state()["statuses"][sha][-1]
        self.assertEqual(last["state"], "pending", "one stop after a verdict is the first of a new series")
        self.assertIn("run 1 of 2", last["description"])

    def stop_once(self, number):
        sha = self.add_pr(number, self.slow_unless_fast)
        self.run_ci("tick", "--timeout", "1")
        self.assertEqual(self.states(sha), ["pending", "pending"])
        self.fast.touch()
        return sha

    def test_a_stopped_head_is_not_run_again_while_the_machine_is_still_busy(self):
        sha = self.stop_once(4)
        self.env["LOCAL_CI_LOAD_PER_CORE"] = "20"
        p = self.run_ci("tick", "--timeout", "120")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.started(), [sha], "the retry waits: the run would be stopped again")
        self.assertEqual(self.states(sha), ["pending", "pending"], "a held head gets no new status")
        self.assertIn("held", p.stdout)
        self.env["LOCAL_CI_LOAD_PER_CORE"] = "1"
        p = self.run_ci("tick", "--timeout", "120")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.states(sha)[-1], "success", "once the load is down the head runs again")

    def test_a_held_head_runs_again_after_the_hold_limit_whatever_the_load(self):
        sha = self.stop_once(5)
        st = self.read_state()
        st["statuses"][sha][-1]["updated_at"] = "2000-01-01T00:00:00Z"
        self.write_state(st)
        self.env["LOCAL_CI_LOAD_PER_CORE"] = "20"
        self.run_ci("tick", "--timeout", "120")
        self.assertEqual(self.states(sha)[-1], "success", "a machine that never calms down still gets a verdict")

    def test_a_run_typed_by_hand_is_never_held(self):
        sha = self.stop_once(6)
        self.env["LOCAL_CI_LOAD_PER_CORE"] = "20"
        p = self.run_ci("run", "--pr", "6", "--timeout", "120")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.states(sha)[-1], "success")

    def test_a_stopped_head_and_a_new_head_both_wait_while_the_machine_is_busy(self):
        held = self.stop_once(7)
        other = self.add_pr(8, "echo ok")
        self.env["LOCAL_CI_LOAD_PER_CORE"] = "20"
        p = self.run_ci("tick", "--timeout", "120")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.started(), [held], "no run starts at this load")
        self.assertEqual(self.states(held), ["pending", "pending"], "the stop is its own clock: no second status")
        waits = [d for d in (x.get("description", "") for x in self.read_state()["statuses"][other])
                 if d.startswith("waiting for load")]
        self.assertEqual(len(waits), 1, "the new head is told it waits")
        self.assertEqual(self.final(other), [])

    def test_a_load_that_cannot_be_read_holds_nothing(self):
        for number, load in ((9, "not a number"), (10, "nan"), (11, "inf"), (12, "-3")):
            with self.subTest(load=load):
                self.fast.unlink(missing_ok=True)
                self.env["LOCAL_CI_LOAD_PER_CORE"] = "0"
                sha = self.stop_once(number)
                self.env["LOCAL_CI_LOAD_PER_CORE"] = load
                self.run_ci("tick", "--timeout", "120")
                self.assertEqual(self.states(sha)[-1], "success")

    def test_a_stop_whose_time_cannot_be_trusted_is_not_held(self):
        for number, when in ((13, "2999-01-01T00:00:00Z"), (14, "yesterday")):
            with self.subTest(updated_at=when):
                self.fast.unlink(missing_ok=True)
                self.env["LOCAL_CI_LOAD_PER_CORE"] = "0"
                sha = self.stop_once(number)
                st = self.read_state()
                st["statuses"][sha][-1]["updated_at"] = when
                self.write_state(st)
                self.env["LOCAL_CI_LOAD_PER_CORE"] = "20"
                p = self.run_ci("tick", "--timeout", "120")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(self.states(sha)[-1], "success", "a hold with no end is worse than a retry")

    def test_a_held_default_branch_head_still_takes_a_pass_of_the_same_files(self):
        pr = self.add_pr(16, "echo ok")
        self.run_ci("tick", "--timeout", "120")
        merged = self.land(pr)
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        st = self.read_state()
        st["statuses"][merged] = [{"state": "pending", "context": "local-ci", "updated_at": now,
                                   "description": "stopped for time after 30m00s on testhost"}]
        self.write_state(st)
        self.env["LOCAL_CI_LOAD_PER_CORE"] = "20"
        p = self.run_ci("tick", "--timeout", "120")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.states(merged)[-1], "success", "a verdict that takes no run does not wait for the load")
        self.assertNotIn(merged, self.started())

    def test_the_hold_starts_just_over_the_load_limit(self):
        sha = self.stop_once(17)
        self.env["LOCAL_CI_LOAD_PER_CORE"] = "8.1"
        self.run_ci("tick", "--timeout", "120")
        self.assertEqual(self.states(sha), ["pending", "pending"], "8.1 a core is over the limit of 8")
        self.env["LOCAL_CI_LOAD_PER_CORE"] = "8"
        self.run_ci("tick", "--timeout", "120")
        self.assertEqual(self.states(sha)[-1], "success", "at the limit the head runs")

    def test_a_default_branch_head_stopped_for_time_runs_again_too(self):
        sha = self.move_main(self.slow_unless_fast)
        self.run_ci("tick", "--timeout", "1")
        self.assertEqual(self.states(sha), ["pending", "pending"])
        self.assertIn("stopped for time", self.read_state()["statuses"][sha][-1]["description"])
        self.fast.touch()
        self.run_ci("tick", "--timeout", "120")
        self.assertEqual(self.states(sha)[-1], "success")


class LoadHoldTest(Harness):
    """A tick starts no run while the machine is too busy to finish one. A head waits at most the hold limit."""

    BUSY = "20"

    def setUp(self):
        super().setUp()
        st = self.read_state()
        st["statuses"][self.main_sha] = [{"state": "success", "context": "local-ci", "updated_at": "2000-01-01T00:00:00Z"}]
        self.write_state(st)

    def said(self, sha):
        return [s.get("description", "") for s in self.read_state()["statuses"].get(sha, [])]

    def ago(self, seconds):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds))

    def tick(self, load, timeout="120"):
        self.env["LOCAL_CI_LOAD_PER_CORE"] = load
        p = self.run_ci("tick", "--timeout", timeout)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def wait_since(self, sha, seconds):
        st = self.read_state()
        st["statuses"][sha][-1]["updated_at"] = self.ago(seconds)
        self.write_state(st)

    def test_a_first_run_waits_while_the_machine_is_busy_and_says_so_once(self):
        sha = self.add_pr(1, "echo ok")
        p = self.tick(self.BUSY)
        self.assertEqual(self.started(), [], "no run starts at this load")
        self.assertEqual(len(self.said(sha)), 1)
        said = self.said(sha)[0]
        self.assertRegex(said, r"^waiting for load on testhost \(load \d+\): runs while the head at load \d+ or less or after 2h$")
        self.assertLessEqual(len(said.replace("testhost", "x" * 40).replace("load 200)", "load 99999)")), 140,
                             "GitHub cuts a description at 140 characters")
        self.assertIn("held", p.stdout)
        self.assertEqual(self.read_state()["comments"], [], "a wait opens no comment")
        self.tick(self.BUSY)
        self.assertEqual(len(self.said(sha)), 1, "a second status would start the wait again, with no end")
        self.tick("1")
        self.assertEqual(self.started(), [sha], "once the load is down the head runs")
        self.assertEqual(self.final(sha)[-1]["state"], "success")

    def test_a_wait_ends_at_the_hold_limit_whatever_the_load(self):
        sha = self.add_pr(2, "echo ok")
        self.tick(self.BUSY)
        self.wait_since(sha, 1800)
        self.tick(self.BUSY)
        self.assertEqual(self.started(), [], "half an hour is inside the limit")
        self.wait_since(sha, 2 * 3600 + 60)
        self.tick(self.BUSY)
        self.assertEqual(self.final(sha)[-1]["state"], "success", "a machine that never calms down still gives a verdict")

    def test_a_run_typed_by_hand_runs_a_waiting_head(self):
        sha = self.add_pr(3, "echo ok")
        self.tick(self.BUSY)
        p = self.run_ci("run", "--pr", "3", "--timeout", "120")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.final(sha)[-1]["state"], "success")

    def test_a_run_that_died_waits_too(self):
        sha = self.add_pr(4, "echo ok")
        st = self.read_state()
        st["statuses"][sha] = [{"state": "pending", "context": "local-ci", "description": "running on testhost",
                                "updated_at": self.ago(1800)}]
        self.write_state(st)
        self.tick(self.BUSY)
        self.assertEqual(self.started(), [])
        self.assertTrue(self.said(sha)[-1].startswith("waiting for load"), "the status no longer says a run is going")
        self.tick("1")
        self.assertEqual(self.final(sha)[-1]["state"], "success")

    def test_a_wait_does_not_start_again_after_a_run_that_died(self):
        sha = self.add_pr(9, "echo ok")
        self.tick(self.BUSY)
        self.wait_since(sha, 3600)
        st = self.read_state()
        st["statuses"][sha].append({"state": "pending", "context": "local-ci", "description": "running on testhost",
                                    "updated_at": self.ago(1800)})
        self.write_state(st)
        self.tick(self.BUSY)
        self.assertEqual([d[:16] for d in self.said(sha)], ["waiting for load", "running on testh"],
                         "the head has waited an hour already: a second wait would give it two more")
        st = self.read_state()
        st["statuses"][sha][0]["updated_at"] = self.ago(2 * 3600 + 60)
        self.write_state(st)
        self.tick(self.BUSY)
        self.assertEqual(self.final(sha)[-1]["state"], "success", "two hours after its wait began the head runs")

    def test_a_conflicted_pr_is_told_to_rebase_whatever_the_load(self):
        old_main = self.read_state()["branches"]["main"]
        self.add_pr(10, "echo first")
        self.move_main("echo main moved")
        st = self.read_state()
        st["statuses"][st["branches"]["main"]] = [{"state": "success", "context": "local-ci",
                                                   "updated_at": "2000-01-01T00:00:00Z"}]
        self.write_state(st)
        new = self.repush(10, "echo fixed", onto=old_main)
        self.assertTrue(self.conflicts_with_main(new), "the fixture must really conflict")
        self.tick(self.BUSY)
        self.assertEqual([s["state"] for s in self.read_state()["statuses"][new]], ["error"],
                         "an answer that takes no run does not wait for a quiet machine")

    def test_a_default_branch_head_that_needs_a_run_waits_too(self):
        sha = self.move_main("echo ok")
        self.tick(self.BUSY)
        self.assertEqual(self.started(), [])
        self.assertTrue(self.said(sha)[-1].startswith("waiting for load"))

    def test_a_pass_of_the_same_files_does_not_wait_for_the_load(self):
        pr = self.add_pr(5, "echo ok")
        self.tick("0")
        merged = self.land(pr)
        self.tick(self.BUSY)
        self.assertEqual(len(self.said(merged)), 1, "no wait is posted for a head that needs no run")
        self.assertEqual(self.final(merged)[-1]["state"], "success")
        self.assertNotIn(merged, self.started())

    def test_a_wait_is_not_a_stop_and_two_stops_after_it_are_still_a_failure(self):
        fast = self.tmp / "fast"
        sha = self.add_pr(6, f'[ -e "{fast}" ] || sleep 30; echo ok')
        self.tick(self.BUSY, timeout="1")
        self.tick("0", timeout="1")
        self.assertIn("run 1 of 2", self.said(sha)[-1])
        self.tick("0", timeout="1")
        self.assertEqual(self.final(sha)[-1]["state"], "failure")
        self.assertIn("2 runs in a row", self.said(sha)[-1])

    def test_a_head_whose_wait_cannot_be_posted_runs(self):
        sha = self.add_pr(7, "echo ok")
        st = self.read_state()
        st["refuse_status"] = "waiting for load"
        self.write_state(st)
        self.env["LOCAL_CI_LOAD_PER_CORE"] = self.BUSY
        self.run_ci("tick", "--timeout", "120")
        self.assertEqual(self.final(sha)[-1]["state"], "success", "a wait with no start could never end")

    def test_each_run_records_the_load_it_started_at(self):
        self.add_pr(8, "echo ok")
        self.tick("0.5")
        rows = [json.loads(line) for line in (self.tmp / "ci-state" / "results.jsonl").read_text().splitlines()]
        self.assertEqual(rows[-1]["state"], "success")
        self.assertEqual(rows[-1]["start_load_per_core"], 0.5, "the limit can only be set from loads seen at a start")


REFUSED = {"status": "completed", "conclusion": "failure", "steps": [], "runner_name": None}
RAN_RED = {"status": "completed", "conclusion": "failure", "steps": [{"name": "x"}], "runner_name": "r1"}


class SameFilesTest(Harness):
    """A default branch head whose files already passed as another commit takes that verdict."""

    def note(self, tree_of, names):
        tree = sh("git", "-C", str(self.dev), "rev-parse", f"{tree_of}^{{tree}}")
        note = self.tmp / "ci-state" / "passed" / "owner__app" / tree
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(names + "\n")

    def test_a_merged_pr_that_passed_is_not_run_again_on_the_default_branch(self):
        pr = self.add_pr(1, "echo ok")
        self.run_ci("tick")
        self.assertEqual(self.final(pr)[-1]["state"], "success")
        merged = self.land(pr)
        p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([s["state"] for s in self.read_state()["statuses"][merged]], ["success"],
                         "the verdict is posted with no pending, since nothing ran")
        self.assertIn(f"same files as {pr[:7]}", self.final(merged)[-1]["description"])
        self.assertNotIn(merged, self.started(), "scripts/ci did not run on the merge commit")
        self.assertIn("not run again", p.stdout)

    def test_the_reused_verdict_is_posted_before_a_waiting_pr_runs(self):
        pr = self.add_pr(1, "echo ok")
        self.run_ci("tick")
        merged = self.land(pr)
        waiting = self.add_pr(2, "echo another change")
        p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        order = [(sha, state) for sha, state, _ in self.posted() if sha in (merged, waiting)]
        self.assertEqual(order, [(merged, "success"), (waiting, "pending"), (waiting, "success")],
                         "the merge commit needs no run, so its verdict does not wait for the PR's run")
        self.assertNotIn(merged, self.started())

    def test_a_default_branch_head_that_has_its_own_verdict_keeps_it(self):
        pr = self.add_pr(3, "echo ok")
        self.run_ci("tick")
        merged = self.land(pr)
        st = self.read_state()
        st["statuses"][merged] = [{"state": "failure", "context": "local-ci", "description": "exit 1",
                                   "updated_at": "2000-01-01T00:00:00Z"}]
        self.write_state(st)
        p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([s["state"] for s in self.read_state()["statuses"][merged]], ["failure"],
                         "a pass of the same files elsewhere does not replace this commit's own verdict")

    def test_a_default_branch_head_that_needs_a_run_still_waits_for_the_pr(self):
        pr = self.add_pr(5, 'echo "docs tests only" > "$LOCAL_CI_PARTIAL"; echo ok')
        self.run_ci("tick")
        merged = self.land(pr)
        waiting = self.add_pr(6, "echo ok")
        p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.started()[-2:], [waiting, merged],
                         "a partial pass is not reused, and the run it needs comes after the PR's")
        self.assertEqual(self.final(merged)[-1]["state"], "success")

    def test_files_that_failed_are_run_again(self):
        pr = self.add_pr(2, "echo broken; exit 1")
        self.run_ci("tick")
        self.assertEqual(self.final(pr)[-1]["state"], "failure")
        merged = self.land(pr)
        self.run_ci("tick")
        self.assertIn(merged, self.started(), "a red verdict is never carried over")
        self.assertEqual(self.final(merged)[-1]["state"], "failure")

    def test_a_note_proves_nothing_without_a_success_status_on_github(self):
        unrun = self.commit("echo ok", "side", ref="refs/heads/side")
        merged = self.land(unrun)
        self.note(merged, names=unrun)
        self.run_ci("tick")
        self.assertIn(merged, self.started(), "the commit the note names has no verdict, so the head runs")

    def test_a_note_that_names_a_commit_with_other_files_proves_nothing(self):
        self.run_ci("tick")
        self.assertEqual(self.final(self.main_sha)[-1]["state"], "success")
        moved = self.move_main("echo other files")
        self.note(moved, names=self.main_sha)
        self.run_ci("tick")
        self.assertIn(moved, self.started(), "git says the two commits differ, so the head runs")

    def test_a_partial_pass_is_marked_and_never_stands_in_for_the_same_files(self):
        pr = self.add_pr(5, 'echo "docs tests only" > "$LOCAL_CI_PARTIAL"; echo ok')
        self.run_ci("tick")
        verdict = self.final(pr)[-1]
        self.assertEqual(verdict["state"], "success")
        self.assertRegex(verdict["description"], r"^passed in \d+s on testhost, partial run \(docs tests only\)$")
        merged = self.land(pr)
        self.run_ci("tick")
        self.assertIn(merged, self.started(), "the full suite never ran on these files, so the branch head runs")

    def test_a_partial_pass_that_scripts_ci_calls_safe_for_the_same_files_is_reused(self):
        pr = self.add_pr(6, 'printf "docs tests only\\nsame-files: safe\\n" > "$LOCAL_CI_PARTIAL"; echo ok')
        self.run_ci("tick")
        self.assertIn("partial run (docs tests only)", self.final(pr)[-1]["description"])
        merged = self.land(pr)
        self.run_ci("tick")
        self.assertNotIn(merged, self.started())
        said = self.final(merged)[-1]["description"]
        self.assertIn(f"same files as {pr[:7]}", said)
        self.assertIn("partial run", said, "the reused verdict still says the run was partial")

    def test_a_marker_that_is_not_a_small_plain_file_makes_the_pass_partial_and_is_not_believed(self):
        hostile = {
            "a link": 'echo "same-files: safe" > "$LOCAL_CI_PARTIAL.real"; ln -s "$LOCAL_CI_PARTIAL.real" "$LOCAL_CI_PARTIAL"',
            "a folder": 'mkdir "$LOCAL_CI_PARTIAL"',
            "too big": '{ echo "same-files: safe"; head -c 100000 /dev/zero | tr "\\0" x; } > "$LOCAL_CI_PARTIAL"',
        }
        for number, (what, body) in enumerate(hostile.items(), start=10):
            with self.subTest(what):
                pr = self.add_pr(number, body + "; echo ok")
                p = self.run_ci("tick")
                self.assertEqual(self.final(pr)[-1]["state"], "success", "the marker never changes the verdict")
                self.assertIn("partial run", self.final(pr)[-1]["description"])
                self.assertIn("partial marker", p.stderr)
                merged = self.land(pr)
                self.run_ci("tick")
                self.assertIn(merged, self.started(), "a marker that cannot be read safely is never a reason to skip a run")

    def test_what_a_partial_run_says_it_ran_reaches_the_status_as_one_short_plain_line(self):
        pr = self.add_pr(7, 'printf "\\033[31mdocs\\033[0m   tests only %0300d\\nsecond line\\n" 0 > "$LOCAL_CI_PARTIAL"; echo ok')
        self.run_ci("tick")
        said = self.final(pr)[-1]["description"]
        self.assertIn("partial run (docs tests only 000", said)
        self.assertNotIn("\x1b", said)
        self.assertNotIn("second line", said)
        self.assertLess(len(said), 140)

    def test_a_note_written_before_passes_said_what_they_covered_is_not_reused(self):
        pr = self.add_pr(8, "echo ok")
        self.run_ci("tick")
        self.assertEqual(self.final(pr)[-1]["state"], "success")
        self.note(pr, names=pr)
        merged = self.land(pr)
        self.run_ci("tick")
        self.assertIn(merged, self.started(), "a note that does not say the run was full proves nothing")

    def test_a_pass_with_no_scratch_folder_to_put_a_marker_in_is_not_reused(self):
        scratch = self.tmp / "ci-state" / "scratch"
        scratch.parent.mkdir(parents=True)
        scratch.write_text("in the way")
        pr = self.add_pr(9, "echo ok")
        self.run_ci("tick")
        self.assertEqual(self.final(pr)[-1]["state"], "success")
        merged = self.land(pr)
        self.run_ci("tick")
        self.assertIn(merged, self.started(), "scripts/ci could not have said the run was partial, so nothing is assumed")

    def test_force_runs_the_head_whatever_passed_before(self):
        pr = self.add_pr(3, "echo ok")
        self.run_ci("tick")
        merged = self.land(pr)
        p = self.run_ci("run", "--branch", "main", "--force")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(merged, self.started())
        self.assertIn("passed in", self.final(merged)[-1]["description"])

    def test_a_pr_head_always_runs(self):
        first = self.add_pr(4, "echo ok")
        self.run_ci("tick")
        d = str(self.dev)
        again = sh("git", "-C", d, "commit-tree", f"{first}^{{tree}}", "-p", "origin/main", "-m", "reworded")
        sh("git", "-C", d, "push", "-q", "-f", "origin", f"{again}:refs/pull/4/head")
        st = self.read_state()
        st["pulls"][0]["head"]["sha"] = again
        self.write_state(st)
        self.run_ci("tick")
        self.assertIn(again, self.started(), "what a PR run checks can depend on its commits, so it runs")

    def test_the_order_function_the_replay_uses_is_the_ticks(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import local_ci
        from types import SimpleNamespace as N
        app, lib = N(github="owner/app"), N(github="owner/lib")
        jobs = [N(repo=app, pr=None), N(repo=app, pr=1), N(repo=app, pr=2), N(repo=lib, pr=None), N(repo=lib, pr=7)]
        order = [(j.repo.github, j.pr) for j in local_ci.turn(jobs, {("owner/app", 1): 1})]
        self.assertEqual(order, [("owner/app", 2), ("owner/lib", 7), ("owner/app", 1), ("owner/app", None),
                                 ("owner/lib", None)])


class AgentPlistTest(Harness):
    def plist(self, *args):
        p = self.run_ci("print-plist", *args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return plistlib.loads(p.stdout.encode())

    def test_the_agent_ticks_every_two_minutes_at_standard_priority(self):
        agent = self.plist()
        self.assertEqual(agent["StartInterval"], 120)
        self.assertEqual(agent["ProcessType"], "Standard", "a run someone waits on does not yield the CPU to everything else")
        self.assertNotIn("LowPriorityIO", agent)

    def test_background_priority_and_the_interval_can_be_asked_for(self):
        agent = self.plist("--priority", "background", "--interval", "300")
        self.assertEqual((agent["ProcessType"], agent["LowPriorityIO"], agent["StartInterval"]), ("Background", True, 300))


class FallbackTest(Harness):
    """`fallback` runs scripts/fallback/<job> from the base branch for jobs GitHub never started."""

    def setUp(self):
        super().setUp()
        self.seen = self.tmp / "seen.txt"
        # The base branch's checker: records what it was given and passes.
        self.fallback_on_main("ledger-verify", f'echo "target=$(git -C "$LOCAL_CI_TARGET" rev-parse HEAD) '
                              f'event=$LOCAL_CI_EVENT dry=$LOCAL_CI_DRY_RUN" > {self.seen}')

    def fallback_on_main(self, job, body, explicit=False):
        d = str(self.dev)
        sh("git", "-C", d, "checkout", "-q", "-B", "main", "origin/main")
        f = self.dev / "scripts" / "fallback" / job
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("#!/bin/sh\n" + ("# local-ci: explicit\n" if explicit else "") + body + "\n")
        f.chmod(0o755)
        sh("git", "-C", d, "add", "-A")
        sh("git", "-C", d, "commit", "-q", "-m", f"fallback {job}")
        sh("git", "-C", d, "push", "-q", "origin", "HEAD:refs/heads/main")
        sh("git", "-C", d, "fetch", "-q", "origin")
        self.main_sha = sh("git", "-C", d, "rev-parse", "HEAD")
        st = self.read_state()
        st["branches"]["main"] = self.main_sha
        self.write_state(st)

    def pr_with_merge(self, number, pr_fallback_body=None):
        """A PR whose own copy of the ledger fallback fails, plus GitHub's merge commit for it."""
        d = str(self.dev)
        sh("git", "-C", d, "checkout", "-q", "-B", f"pr{number}", "origin/main")
        (self.dev / "change.txt").write_text(str(number))
        if pr_fallback_body is not None:
            (self.dev / "scripts/fallback/ledger-verify").write_text("#!/bin/sh\n" + pr_fallback_body + "\n")
        sh("git", "-C", d, "add", "-A")
        sh("git", "-C", d, "commit", "-q", "-m", f"pr {number}")
        head = sh("git", "-C", d, "rev-parse", "HEAD")
        sh("git", "-C", d, "push", "-q", "-f", "origin", f"HEAD:refs/pull/{number}/head")
        sh("git", "-C", d, "checkout", "-q", "--detach", "origin/main")
        sh("git", "-C", d, "merge", "-q", "--no-ff", "--no-edit", head)
        merge = sh("git", "-C", d, "rev-parse", "HEAD")
        sh("git", "-C", d, "push", "-q", "-f", "origin", f"HEAD:refs/pull/{number}/merge")
        st = self.read_state()
        st["pulls"].append({"number": number, "head": {"sha": head, "repo": {"full_name": REPO}},
                            "base": {"ref": "main"}})
        self.write_state(st)
        return head, merge

    def hosted(self, sha, **jobs):
        st = self.read_state()
        st.setdefault("runs", {})[sha] = [{"id": 900 + i, "name": n, "event": "pull_request_target",
                                           "created_at": f"2026-01-01T00:00:0{i}Z"} for i, n in enumerate(jobs)]
        st.setdefault("jobs", {}).update({str(900 + i): [dict(j, name=n)] for i, (n, j) in enumerate(jobs.items())})
        self.write_state(st)

    def fb(self, *args):
        return self.run_ci("fallback", *args)

    def test_refused_job_runs_the_base_branch_checker_on_the_merge_commit(self):
        head, merge = self.pr_with_merge(20, pr_fallback_body="exit 1")
        self.hosted(head, **{"ledger-verify": REFUSED})
        p = self.fb("--pr", "20")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"target={merge} event=pull_request dry=0", self.seen.read_text(),
                      "the checker sees the merge commit, and the PR's failing copy of the script never ran")
        st = [s for s in self.read_state()["statuses"][head] if s["context"] == "ledger-verify (local fallback)"]
        self.assertEqual([s["state"] for s in st], ["pending", "success"])
        self.assertIn("GitHub didn't start it", st[-1]["description"])

    def test_job_that_ran_on_github_is_never_replaced(self):
        head, _ = self.pr_with_merge(21)
        self.hosted(head, **{"ledger-verify": RAN_RED})
        p = self.fb("--pr", "21")
        self.assertIn("ran on GitHub (failure); no fallback", p.stdout)
        self.assertNotIn(head, self.read_state()["statuses"])
        self.assertFalse(self.seen.exists())

    def test_explicit_fallback_runs_only_when_named(self):
        self.fallback_on_main("deploy", f"echo deployed > {self.tmp / 'deployed'}", explicit=True)
        self.hosted(self.main_sha, deploy=REFUSED)
        p = self.fb("--branch", "main")
        self.assertIn("runs only when named", p.stdout)
        self.assertFalse((self.tmp / "deployed").exists())
        p = self.fb("--branch", "main", "--job", "deploy")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.tmp / "deployed").exists())

    def test_no_fallback_script_fails_without_a_status(self):
        head, _ = self.pr_with_merge(22)
        self.hosted(head, **{"other-job": REFUSED})
        p = self.fb("--pr", "22")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no scripts/fallback/other-job", p.stdout)
        self.assertNotIn(head, self.read_state()["statuses"])

    def test_stale_merge_commit_is_refused(self):
        head, _ = self.pr_with_merge(23)
        newer = self.commit("echo x", "pr23", ref="refs/pull/23/head")
        st = self.read_state()
        st["pulls"][-1]["head"]["sha"] = newer
        self.write_state(st)
        self.hosted(newer, **{"ledger-verify": REFUSED})
        p = self.fb("--pr", "23")
        self.assertEqual(p.returncode, 1)
        self.assertIn("merge commit still holds", p.stderr)
        self.assertFalse(self.seen.exists())

    def test_dry_run_posts_nothing(self):
        head, _ = self.pr_with_merge(24)
        self.hosted(head, **{"ledger-verify": REFUSED})
        p = self.fb("--pr", "24", "--dry-run")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("dry=1", self.seen.read_text())
        self.assertNotIn(head, self.read_state()["statuses"])

    def test_failing_checker_posts_failure(self):
        self.fallback_on_main("ledger-verify", "echo chain broken >&2; exit 2")
        head, _ = self.pr_with_merge(25)
        self.hosted(head, **{"ledger-verify": REFUSED})
        p = self.fb("--pr", "25")
        self.assertEqual(p.returncode, 1)
        st = self.read_state()["statuses"][head]
        self.assertEqual(st[-1]["state"], "failure")
        self.assertIn("chain broken", st[-1]["description"])


HEADER = '{"v":1,"repo":"app","tests":1}'
WRITES_RECORD = f"""test -f "$QUALITY_PY" || exit 9
printf '%s\\n{{"id":"t.a","ms":3,"outcome":"pass"}}\\n' '{HEADER}' > "$LOCAL_CI_RECORD"
echo tested"""


class RecordsTest(Harness):
    """A scripts/ci that writes $LOCAL_CI_RECORD has it published to refs/local-ci/records of origin."""

    def ref(self):
        p = subprocess.run(["git", "-C", str(self.origin), "rev-parse", "-q", "--verify", "refs/local-ci/records"],
                           capture_output=True, text=True)
        return p.stdout.strip() or None

    def files(self):
        out = sh("git", "-C", str(self.origin), "ls-tree", "-r", "--name-only", "refs/local-ci/records")
        return out.splitlines()

    def show(self, path):
        return sh("git", "-C", str(self.origin), "show", f"refs/local-ci/records:{path}")

    def pr(self, number, body):
        sha = self.add_pr(number, body)
        st = self.read_state()
        st["pulls"][-1]["head"]["ref"] = f"feat/{number}"
        self.write_state(st)
        return sha

    def test_a_record_is_published_with_a_manifest_local_ci_wrote(self):
        sha = self.pr(30, WRITES_RECORD)
        p = self.run_ci("tick")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"{REPO}: published 1 test record to refs/local-ci/records", p.stdout)
        self.assertEqual([s["state"] for s in self.final(sha)], ["success"])
        files = self.files()
        self.assertEqual(len(files), 2, files)
        prefix = files[0].rsplit("/", 1)[0]
        self.assertRegex(prefix, rf"^runs/{sha}/\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        manifest = json.loads(self.show(f"{prefix}/manifest.json"))
        started = prefix.rsplit("/", 1)[1]
        self.assertEqual({k: v for k, v in manifest.items() if k != "completed"},
                         {"v": 1, "github": REPO, "sha": sha, "event": "pull_request", "pr": 30, "head_branch": "feat/30",
                          "base": "main", "started": started, "exit_code": 0, "host": "testhost"})
        self.assertGreaterEqual(manifest["completed"], started)
        self.assertEqual(self.show(f"{prefix}/test-results.jsonl").splitlines()[0], HEADER)
        log = sh("git", "-C", str(self.origin), "log", "--format=%an %s", "refs/local-ci/records")
        self.assertEqual(log, "local-ci local-ci: 1 test record from testhost")

    def test_each_run_adds_a_commit_on_top_and_a_failed_run_keeps_its_record(self):
        self.pr(31, WRITES_RECORD)
        self.run_ci("tick")
        first = self.ref()
        red = self.pr(32, WRITES_RECORD + "\nexit 4")
        self.run_ci("tick")
        self.assertEqual(sh("git", "-C", str(self.origin), "rev-parse", "refs/local-ci/records^"), first)
        self.assertEqual(len(self.files()), 4)
        prefix = next(f for f in self.files() if f.startswith(f"runs/{red}/")).rsplit("/", 1)[0]
        self.assertEqual(json.loads(self.show(f"{prefix}/manifest.json"))["exit_code"], 4)
        self.assertEqual(self.final(red)[-1]["state"], "failure")

    def test_the_default_branch_head_is_a_push(self):
        main = self.commit(WRITES_RECORD, "main")
        st = self.read_state()
        st["branches"]["main"] = main
        self.write_state(st)
        self.run_ci("run", "--branch", "main")
        manifest = json.loads(self.show(next(f for f in self.files() if f.endswith("manifest.json"))))
        self.assertEqual((manifest["event"], manifest["pr"], manifest["head_branch"]), ("push", None, "main"))

    def test_a_repo_that_records_nothing_gets_no_ref_and_no_output(self):
        self.pr(33, "echo plain")
        p = self.run_ci("tick")
        self.assertIsNone(self.ref())
        self.assertNotIn("record", p.stdout + p.stderr)

    def test_a_link_or_a_file_that_is_not_a_record_is_not_published(self):
        secret = self.tmp / "secret"
        secret.write_text('{"v":1,"key":"do not publish"}\n')
        self.pr(34, f'ln -s "{secret}" "$LOCAL_CI_RECORD"')
        self.pr(35, 'echo "not a record" > "$LOCAL_CI_RECORD"')
        self.pr(36, 'mkdir "$LOCAL_CI_RECORD"')
        self.pr(39, 'mkfifo "$LOCAL_CI_RECORD"')
        p = self.run_ci("tick")
        self.assertIsNone(self.ref())
        self.assertIn("cannot open the record", p.stderr)
        self.assertIn("first line is not JSON", p.stderr)
        self.assertIn("not a regular file", p.stderr)

    def test_a_failed_push_is_retried_next_tick_and_never_changes_the_status(self):
        sha = self.pr(37, WRITES_RECORD)
        sh("git", "-C", str(self.checkout), "remote", "set-url", "--push", "origin", str(self.tmp / "nowhere.git"))
        p = self.run_ci("tick")
        self.assertEqual(self.final(sha)[-1]["state"], "success")
        self.assertIn("test records not published, retried next tick", p.stderr)
        self.assertIsNone(self.ref())
        sh("git", "-C", str(self.checkout), "remote", "set-url", "--push", "origin", str(self.origin))
        p = self.run_ci("tick")
        self.assertIn("published 1 test record", p.stdout)
        self.assertEqual(len(self.files()), 2)

    def records(self):
        return self.tmp / "ci-state" / "records" / REPO.replace("/", "__")

    def plant(self, sha, started, manifest=None, record=None, link_to=None, fifo=False):
        d = self.records() / sha / started
        d.mkdir(parents=True)
        body = manifest if manifest is not None else {"v": 1, "github": REPO, "sha": sha, "started": started}
        (d / "manifest.json").write_text(json.dumps(body))
        target = d / "test-results.jsonl"
        if link_to:
            target.symlink_to(link_to)
        elif fifo:
            os.mkfifo(target)
        else:
            target.write_text(record or HEADER + "\n")
        return d

    def test_a_published_run_is_deleted_and_a_run_already_on_the_ref_is_not_pushed_twice(self):
        self.pr(38, WRITES_RECORD)
        self.run_ci("tick")
        tip = self.ref()
        self.assertEqual(list(self.records().rglob("*")), [], "published runs are deleted")
        prefix = self.files()[0].rsplit("/", 1)[0]
        _, sha, started = prefix.split("/")
        d = self.records() / sha / started
        d.mkdir(parents=True)
        for name in ("manifest.json", "test-results.jsonl"):
            (d / name).write_text(self.show(f"{prefix}/{name}") + "\n")
        p = self.run_ci("tick")
        self.assertEqual(self.ref(), tip, "a run the ref holds already is not pushed again")
        self.assertNotIn("published", p.stdout)
        self.assertFalse(d.exists())

    def test_a_planted_folder_is_never_published_and_never_blocks_a_good_run(self):
        secret = self.tmp / "secret"
        secret.write_text('{"v":1,"key":"do not publish"}\n')
        good = self.pr(40, WRITES_RECORD)
        self.plant("e" * 40, "2026-11-23T01:00:00Z", link_to=secret)
        self.plant("d" * 40, "2026-11-23T01:00:00Z", fifo=True)
        self.plant("c" * 40, "2026-11-23T01:00:00Z", manifest={"v": 1, "github": REPO, "sha": "f" * 40, "started": "x"})
        self.plant("not-a-sha", "2026-11-23T01:00:00Z")
        (self.records() / ("b" * 40) / "2026-11-23T01:00:00Z").mkdir(parents=True)
        p = subprocess.run([sys.executable, str(SCRIPT), "tick", "--repo", f"{REPO}={self.checkout}"],
                           env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(self.final(good)[-1]["state"], "success")
        files = self.files()
        self.assertEqual(sorted({f.split("/")[1] for f in files}), [good], files)
        self.assertNotIn("do not publish", sh("git", "-C", str(self.origin), "log", "-p", "refs/local-ci/records"))
        for why in ("cannot open the record", "not a regular file", "does not match its folder", "not a run folder", "no record"):
            self.assertIn(why, p.stderr)

    def test_a_broken_records_folder_never_changes_the_status(self):
        (self.tmp / "ci-state").mkdir(exist_ok=True)
        (self.tmp / "ci-state" / "scratch").write_text("a file where a folder goes")
        sha = self.pr(41, WRITES_RECORD.replace('test -f "$QUALITY_PY" || exit 9', 'test -z "${LOCAL_CI_RECORD:-}" || exit 9'))
        p = self.run_ci("tick")
        self.assertEqual(self.final(sha)[-1]["state"], "success", p.stderr)
        self.assertIn("no record this run", p.stderr)

    def test_the_push_skips_the_checkouts_hooks(self):
        hook = self.checkout / ".git" / "hooks" / "pre-push"
        hook.write_text(f"#!/bin/sh\ntouch {self.tmp / 'hook-ran'}\nexit 1\n")
        hook.chmod(0o755)
        self.pr(42, WRITES_RECORD)
        p = self.run_ci("tick")
        self.assertIn("published 1 test record", p.stdout, p.stderr)
        self.assertFalse((self.tmp / "hook-ran").exists())

    def test_nothing_scripts_ci_leaves_running_outlives_the_run(self):
        pid_file = self.tmp / "background.pid"
        sha = self.pr(43, f'sleep 30 &\necho $! > "{pid_file}"\necho done')
        self.run_ci("tick")
        self.assertEqual(self.final(sha)[-1]["state"], "success")
        pid = int(pid_file.read_text())
        self.addCleanup(subprocess.run, ["kill", "-9", str(pid)], capture_output=True)

        def running() -> bool:
            stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            return bool(stat) and not stat.startswith("Z")

        for _ in range(100):
            if not running():
                break
            subprocess.run(["sleep", "0.1"])
        self.assertFalse(running(), "the background process was killed with its group")


if __name__ == "__main__":
    unittest.main()
