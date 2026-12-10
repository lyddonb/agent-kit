"""replay.py: the simulated queue against cases worked out by hand, and the scheduler in local_ci.py against the two before it."""
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "plugins/bstack/skills/local-ci/scripts"
sys.path.insert(0, str(SCRIPTS))
import local_ci  # noqa: E402
import replay  # noqa: E402

APP = "owner/app"


def arrival(at, pr, sha, seconds=100, tree=None, state="success", repo=APP):
    return replay.Arrival(at, repo, pr, sha, tree or "tree-" + sha, seconds, state)


class SimulateTest(unittest.TestCase):
    def outcome(self, arrivals, spec, pair_rate=0.5):
        s = replay.parse_scheduler(spec)
        repos = list(dict.fromkeys(a.repo for a in arrivals))
        return replay.simulate(arrivals, s, repos, pair_rate)

    def test_a_commit_waits_for_the_next_tick_then_for_its_run(self):
        got = self.outcome([arrival(0, 1, "a"), arrival(10, 2, "b")], "v2+interval=300")
        self.assertEqual(got, {"a": ("verdict", 100), "b": ("verdict", 200)},
                         "a runs at the tick at 0; b is read when a ends and runs straight after")
        late = self.outcome([arrival(0, 1, "a"), arrival(150, 2, "b")], "v2+interval=300")
        self.assertEqual(late["b"], ("verdict", 400), "the queue was empty at 100, so b waits for the tick at 300")

    def test_v1_reads_the_queue_once_per_tick_and_takes_prs_newest_first(self):
        got = self.outcome([arrival(0, None, "m"), arrival(10, 1, "a"), arrival(20, 2, "b")], "v1")
        self.assertEqual(got, {"m": ("verdict", 100), "b": ("verdict", 400), "a": ("verdict", 500)},
                         "a and b arrive after the first tick read the queue, so they wait for the tick at 300")

    def test_v2_runs_the_default_branch_before_prs_and_prs_oldest_first(self):
        got = self.outcome([arrival(0, 2, "b"), arrival(10, 1, "a"), arrival(20, None, "m")], "v2")
        self.assertEqual([sha for sha, _ in sorted(got.items(), key=lambda kv: kv[1][1])], ["b", "m", "a"])

    def test_a_replaced_pr_head_is_stopped_only_where_the_scheduler_stops_them(self):
        pushes = [arrival(0, 1, "old", seconds=600), arrival(100, 1, "new", seconds=600)]
        self.assertEqual(self.outcome(pushes, "v2"), {"old": ("stopped", 130), "new": ("verdict", 730)})
        self.assertEqual(self.outcome(pushes, "v2+stop_replaced=0"), {"old": ("verdict", 600), "new": ("verdict", 1200)})

    def test_a_default_branch_head_with_files_that_passed_is_not_run_again(self):
        merged = [arrival(0, 1, "pr", tree="T"), arrival(200, None, "merge", tree="T")]
        self.assertEqual(self.outcome(merged, "v2")["merge"], ("verdict", 400))
        self.assertEqual(self.outcome(merged, "v2+reuse_trees=1")["merge"], ("reused", 300 + replay.REUSE_SECONDS))
        red = [arrival(0, 1, "pr", tree="T", state="failure"), arrival(200, None, "merge", tree="T")]
        self.assertEqual(self.outcome(red, "v2+reuse_trees=1")["merge"], ("verdict", 400), "a red tree runs again")

    def test_two_runs_at_once_go_at_the_pair_rate(self):
        both = [arrival(0, 1, "a"), arrival(0, 2, "b")]
        self.assertEqual(self.outcome(both, "v2+workers=2", pair_rate=0.5),
                         {"a": ("verdict", 200), "b": ("verdict", 200)}, "at 0.5, two at once gain nothing")
        self.assertEqual(self.outcome(both, "v2+workers=2", pair_rate=1.0), {"a": ("verdict", 100), "b": ("verdict", 100)})

    def test_one_slot_per_repo_runs_two_repos_at_once_and_one_repo_in_turn(self):
        jobs = [arrival(0, 1, "a"), arrival(0, 2, "b"), arrival(0, 3, "c", repo="owner/lib")]
        got = self.outcome(jobs, "v2+per_repo=1", pair_rate=1.0)
        self.assertEqual(got, {"a": ("verdict", 100), "c": ("verdict", 100), "b": ("verdict", 200)})


class SchedulerTest(unittest.TestCase):
    """The before and after a PR quotes: the sample day through each scheduler."""

    @classmethod
    def setUpClass(cls):
        cls.day = [replay.Arrival(a["at"], a["repo"], a["pr"], a["sha"], a["tree"], a["seconds"], a["state"])
                   for a in replay.sample()]
        v2 = replay.schedulers()["v2"]
        cls.rows, cls.compared = replay.replay(cls.day, [
            *replay.schedulers().values(), replace(v2, name="v2 and reuse", reuse_trees=True),
            replace(v2, name="v2 and interval", interval=local_ci.DEFAULT_INTERVAL)])

    def test_a_pr_waits_less_now_that_prs_go_before_the_default_branch(self):
        v3, now = self.rows["v3"], self.rows["current"]
        report = "\n".join(f"{k}: {json.dumps(r)}" for k, r in self.rows.items())
        self.assertIs(replay.schedulers()["v3"].order, replay.order_v2, "v3 keeps the order current had before")
        self.assertLess(now["pr"]["p90_min"], 0.7 * v3["pr"]["p90_min"], report)
        self.assertLess(now["pr"]["max_min"], 0.7 * v3["pr"]["max_min"], report)
        self.assertLess(now["pr"]["median_min"], 1.1 * v3["pr"]["median_min"], report)

    def test_a_pr_that_arrives_with_the_default_branch_head_goes_first(self):
        both = [arrival(0, None, "m"), arrival(0, 1, "a")]
        self.assertEqual(replay.simulate(both, replay.parse_scheduler("v3"), [APP]),
                         {"m": ("verdict", 100), "a": ("verdict", 200)})
        self.assertEqual(replay.simulate(both, replay.parse_scheduler("current"), [APP]),
                         {"a": ("verdict", 100), "m": ("verdict", 200)})

    def test_a_default_branch_head_whose_files_passed_does_not_wait_for_a_pr_run(self):
        day = [arrival(0, 1, "pr", tree="T"), arrival(150, None, "merge", tree="T"), arrival(150, 2, "next")]
        before = replay.simulate(day, replay.parse_scheduler("v4"), [APP])
        now = replay.simulate(day, replay.parse_scheduler("current"), [APP])
        self.assertEqual(before, {"pr": ("verdict", 100), "next": ("verdict", 340),
                                  "merge": ("reused", 340 + replay.REUSE_SECONDS)})
        self.assertEqual(now, {"pr": ("verdict", 100), "next": ("verdict", 340),
                               "merge": ("reused", 240 + replay.REUSE_SECONDS)})

    def test_settling_same_files_first_moves_no_pr_and_no_run_on_the_sample_day(self):
        repos = list(dict.fromkeys(a.repo for a in sorted(self.day, key=lambda a: a.at)))
        v4, current = replay.schedulers()["v4"], replay.schedulers()["current"]
        self.assertIs(v4.order, local_ci.turn, "v4 keeps the order current has")
        sooner = 0
        for phase in range(0, v4.interval, v4.interval // 5):
            before = replay.simulate(self.day, v4, repos, phase=phase)
            now = replay.simulate(self.day, current, repos, phase=phase)
            ran = lambda outcome: {sha: o for sha, o in outcome.items() if o[0] != "reused"}
            self.assertEqual(ran(now), ran(before), "a verdict that takes no run changes no run")
            for sha, (kind, when) in before.items():
                if kind == "reused":
                    self.assertLessEqual(now[sha][1], when, sha)
                    sooner += now[sha][1] < when
            self.assertGreaterEqual(len(now), len(before), "no head that had a verdict loses it")
        self.assertGreater(sooner, 0, "some reused verdict on the sample day comes sooner")

    def test_current_is_local_ci_itself(self):
        current = replay.schedulers()["current"]
        self.assertIs(current.order, local_ci.turn)
        self.assertEqual(current.interval, local_ci.DEFAULT_INTERVAL)

    def test_the_sample_day_is_the_same_every_time(self):
        self.assertEqual(replay.sample(), replay.sample())
        self.assertGreater(sum(a.pr is None for a in self.day), 20)

    def test_current_beats_the_schedulers_before_it_on_the_sample_day(self):
        v1, v2, now = (self.rows[k] for k in ("v1", "v2", "current"))
        report = "\n".join(f"{k}: {json.dumps(r)}" for k, r in self.rows.items())
        self.assertLess(now["all"]["median_min"], 0.7 * v2["all"]["median_min"], report)
        self.assertLess(now["all"]["p90_min"], v2["all"]["p90_min"], report)
        self.assertLess(now["pr"]["median_min"], v2["pr"]["median_min"], report)
        self.assertLess(now["all"]["median_min"], v1["all"]["median_min"], report)
        self.assertLess(now["ran_min"], v2["ran_min"], report)
        self.assertGreater(now["reused"], 10, report)
        self.assertLessEqual(self.rows["v3"]["never_ran"], v2["never_ran"], report)

    def test_every_row_covers_the_same_commits(self):
        self.assertGreater(self.compared, 0.6 * len(self.day))
        for name, row in self.rows.items():
            self.assertEqual(row["all"]["n"], self.compared, name)

    def test_what_each_change_is_worth_on_the_sample_day(self):
        self.assertLess(self.rows["v2 and reuse"]["all"]["median_min"], self.rows["v2"]["all"]["median_min"])
        self.assertLessEqual(self.rows["v2 and interval"]["all"]["median_min"], self.rows["v2"]["all"]["median_min"])


class CommandTest(unittest.TestCase):
    def test_collect_reads_a_day_of_results_and_replay_prints_every_scheduler(self):
        tmp = Path(tempfile.mkdtemp())
        repo = tmp / "checkout"
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one"], check=True)
        sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        when = subprocess.run([*git, "show", "-s", "--format=%cI", sha], check=True, capture_output=True, text=True).stdout.strip()
        results = tmp / "results.jsonl"
        lines = [{"at": when, "repo": APP, "sha": sha, "pr": 4, "state": "success", "description": "passed in 2m05s on host"},
                 {"at": when, "repo": APP, "sha": sha, "pr": None, "state": "success", "description": "same files as abc1234"},
                 {"at": when, "repo": "owner/other", "sha": sha, "pr": 1, "state": "success", "description": "passed in 9s on host"}]
        results.write_text("".join(json.dumps(line) + "\n" for line in lines))
        run = [sys.executable, str(SCRIPTS / "replay.py")]
        day = subprocess.run([sys.executable, "-c", f"import datetime as d; print(d.datetime.fromisoformat({when!r}).astimezone().strftime('%Y-%m-%d'))"],
                             check=True, capture_output=True, text=True).stdout.strip()
        p = subprocess.run([*run, "collect", "--repo", f"{APP}={repo}", "--day", day, "--results", str(results)],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        got = json.loads(p.stdout)
        self.assertEqual([(a["pr"], a["seconds"], a["sha"]) for a in got], [(4, 125, sha)],
                         "a line with no run time, and a repo that was not asked for, are left out")
        (tmp / "day.json").write_text(p.stdout)
        p = subprocess.run([*run, "replay", str(tmp / "day.json")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        for name in ("v1", "v2", "current"):
            self.assertIn(name, p.stdout)


if __name__ == "__main__":
    unittest.main()
