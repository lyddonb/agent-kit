---
name: local-ci
description: Run a repo's CI on this machine instead of GitHub-hosted runners and report the result on the PR as the `local-ci` commit status, and run a local fallback for a job GitHub didn't start. Use to move a private repo's CI off Actions minutes, to set up or check the launchd agent that runs it, when a PR's `local-ci` status is missing, pending or red, when an Actions job failed without starting (spending limit, outage), or for "run CI locally", "post local-ci", "why is local-ci red".
license: MIT
metadata:
  author: lyddonb
  version: "0.5.0"
short: "Run a repo's CI on this machine and post the local-ci commit status; when Actions can't start or minutes run out."
---

# Local CI

`scripts/local_ci.py` runs a repo's `scripts/ci` at a commit in a throwaway worktree and posts the result to GitHub as the commit status `local-ci`, which the PR's checks list shows. A red run on a PR also writes one PR comment with the end of the log, edited in place on later runs. A launchd agent ticks every two minutes and runs every open PR head and the default branch head that has no finished `local-ci` status yet, one at a time, in the order under **The queue**.

## Move a repo to local CI

1. Write `scripts/ci` in the repo: an executable `#!/usr/bin/env bash` with `set -euo pipefail` that runs every step the hosted workflow ran, in order, from a clean checkout (install with the lockfile, then lint, types, tests). It must pass on a fresh worktree, so it can't rely on anything outside the repo except tools on PATH. A step that compares against the base reads `$LOCAL_CI_BASE` (for example `origin/main`), which local_ci.py fetches first.
2. Run `./scripts/ci` once from a clean worktree and fix whatever fails. Then run `python3 <this skill's folder>/scripts/local_ci.py run --repo OWNER/NAME=CHECKOUT --branch main` and confirm a `success` status lands: `gh api repos/OWNER/NAME/commits/main/statuses -q '.[0]'`.
3. Change the hosted workflow's trigger to `workflow_dispatch:` only, so it stays as a manual fallback and stops spending minutes. Leave jobs that must not trust the branch they check (a `pull_request_target` check) and deploys on Actions, and say so in the PR.
4. Add the repo to the agent: rerun `install` with every watched repo (it replaces the agent).

## Test records for the quality books

A repo whose tests the Quality Director watches keeps its per-test record under local CI. Each run gets two variables:

- `$LOCAL_CI_RECORD`: a path in a scratch folder outside the worktree, emptied before and after the run.
- `$QUALITY_PY`: the qualitydirector's `quality.py` next to this skill, so the repo pins nothing.

`scripts/ci` writes the record when both are set and runs its tests plainly otherwise, so a run by hand is unchanged:

```bash
if [ -n "${LOCAL_CI_RECORD:-}" ] && [ -n "${QUALITY_PY:-}" ]; then
  junit="$(mktemp -d)/junit.xml"
  uv run python "$QUALITY_PY" record-junit --junit "$junit" --out "$LOCAL_CI_RECORD" --repo NAME --sha "$LOCAL_CI_SHA" -- pytest --junitxml="$junit"
else
  uv run pytest
fi
```

After the run, local_ci.py writes its own `manifest.json`: `github`, `sha`, `event` (`pull_request` or `push`), `pr`, `head_branch`, `base`, `started`, `completed`, `exit_code` and `host`. It adds the manifest and a copy of the record to the repo's ref `refs/local-ci/records`, as `runs/<sha>/<started>/`, in one commit per tick, and pushes that ref. A ref outside `refs/heads` starts no workflow and lists no branch. The quality books' `fetch` reads the records from there.

- A failed run keeps its record, and so does a run that timed out if it wrote one.
- A push that fails prints `test records not published, retried next tick` and is retried on every tick. The status never waits on it.
- The record is the repo's own code's output, so it is published only when it is a regular file (never a link), at most 8 MB, whose first line is a recorder header. Otherwise the run prints why and nothing is published. A repo that writes no record gets no ref and no extra output.
- local-ci keeps its copy apart from the scratch folder and checks it again before pushing: folder names that are a sha and a stamp, a manifest that matches them, no links. A folder that fails is skipped with a line and never blocks the others. A run is deleted once the ref holds it.
- Anything `scripts/ci` leaves running is killed when it exits, so nothing touches the record afterwards. The push skips the checkout's own hooks (`--no-verify`).
- A problem with the records folder never changes the status: the run goes on without `$LOCAL_CI_RECORD`.

## The agent

```bash
python3 <this skill's folder>/scripts/local_ci.py install --repo OWNER/NAME=CHECKOUT [--repo ...]
python3 <this skill's folder>/scripts/local_ci.py status       # loaded or not, and the last 10 results
python3 <this skill's folder>/scripts/local_ci.py uninstall
```

Install from a checkout that stays put (the plist records the script's path and the current PATH). Logs: `~/Library/Logs/local-ci.log`, and one log per run under `~/Library/Caches/local-ci/logs/`.

- `--interval SECONDS` (default 120) is how often the agent looks for work. A tick with nothing to run costs a few GitHub API calls per watched repo and one per open PR.
- `--priority standard` (the default) runs CI like any command you start yourself. `--priority background` makes it yield the CPU and disk to everything else on the machine: on a machine that is busy with other work, a run can then take several times as long, and every commit behind it waits. Choose it only when CI must never slow down what you are doing.
- An agent that is already installed keeps the interval and priority it was installed with. Rerun `install` to change them, and ask before you do: it replaces the running agent.

## The queue

One job runs at a time on the machine. A tick reads the queue from GitHub again before each job, so a head pushed while it works takes its place in the same tick:

1. Open PR heads, the oldest PR first (lowest number), repo by repo in `--repo` order. A PR keeps its place when it is rebased, and no PR waits behind every PR opened after it. To run one PR now, use `run --pr N`: it goes next, whatever its number.
2. The default branch head of every watched repo, in `--repo` order, once no PR head waits. Someone waits on a PR's verdict.

- **A default branch head that needs a run waits for every PR in line.** A merge with new files is checked later than it used to be, and a head that is replaced by the next merge before its turn gets no verdict of its own: the newer head's run covers its files. To give a branch head its verdict now, use `run --branch NAME`.
- **A default branch head whose files already passed does not wait for the PRs.** The tick tries each such head once, before its next job, and gives it its `success` (see below), since that takes no run. It still waits for the job in progress, because one tick does one thing at a time and launchd starts no second tick while one runs, and for the next tick when none is running. So the wait is the job in progress, up to the time limit, or one interval when no job is running, not the whole line. Nothing is tried while a `run` or `fallback` holds the slot. A head that cannot be checked when it is tried (the fetch failed, GitHub did not answer), or whose files pass only later in the same tick, is left for its turn after the PRs.
- **No run is stopped to let another in.** A PR that arrives while a default branch head runs goes next, after that run.

- **A PR head that conflicts with its base is not run.** After the fetch, local_ci.py tries the merge with `git merge-tree` (git 2.38 or newer), not GitHub's `mergeable`, which is unknown for minutes after a push. A conflicted head gets the `error` status `not run: conflicts with <base>; rebase and the new head runs` and no run. That head is not looked at again; the rebased head runs. If git cannot try the merge, the head runs and a line says why.
- **A default branch head whose files already passed is not run again.** When a PR that is up to date with its base merges, the merge commit has exactly the files of the PR head that just passed. local_ci.py remembers which commit passed for each tree. For a branch head it checks with git that the two commits have one tree, and with GitHub that the earlier commit's `local-ci` status is `success`. The earlier run must also have been a full one, or a partial one that `scripts/ci` called safe for the same files (see **A run that covers less than everything**). Then it posts `success` on the branch head with the description `same files as <sha>, which passed on <host>; not run again`, with no run and no test record. A merge whose base had moved has new files and runs. A PR head always runs, since a check can depend on the PR's commits. `run --branch NAME --force` runs the head whatever passed before.
- **The tick gives up the slot after each job.** A `run` or `fallback` that is waiting goes next, after the job in progress. The tick then stops and the next tick goes on with the queue, so the slot can sit idle until that tick starts (at most one interval).
- **A PR run whose PR gets a new head is stopped.** The remote is asked every 30 seconds. The old head's `pending` becomes the `error` status `stopped: the PR got a new head, which runs instead`, with no comment and no test record. In a tick, the new head runs in the same tick, after the PRs that tick has not run yet, so a PR that keeps moving cannot keep the slot from the others. A `run --pr N` that is stopped exits 1 and leaves the new head to the tick. A run on a branch (`run --branch`, the default branch head) always finishes: each of its verdicts says which commit broke the branch.

- **A run stopped at the time limit has no verdict.** A run that reaches `--timeout` (30 minutes unless the agent was installed with another) is killed, and its status stays `pending` with the description `stopped for time after 30m00s on <host> (load 85): runs again while the head at load 80 or less or after 2h (run 1 of 2)`. The first load is the machine's five-minute load average when the run was stopped, and the second is the limit for starting any run, 8 for each core: a load far above the core count means the machine was busy, not that the tests hang. A second stop in a row is the `failure` status `timed out after 30m00s on <host> in 2 runs in a row; not run again`, with the log in the PR comment, and that head is not run a third time. One retry is the limit because each stopped run holds the slot for the whole time limit while every other commit waits, and a test that really hangs has to turn red. The count starts again after any verdict, so `--force` on a head that went red this way gets two runs.
- **No run starts while the machine is too busy to finish one.** A tick starts a head's run only once the five-minute load average is at or under 8 for each core (80 on 10 cores), or once the head has waited two hours, whichever comes first. A run started on a busier machine uses the slot for the whole time limit and is stopped, and two stops turn a healthy commit red. The head's latest status is the clock. A head with no status, or with one left by a run that died, gets `waiting for load on <host> (load 95): runs while the head at load 80 or less or after 2h`, once, and waits from then. A stopped head waits from its stop and gets no second status, and a head whose run died after a wait goes on counting from that wait. A PR head that conflicts with its base is told so at once: that takes no run. Each tick prints `held ...` for a head it leaves waiting.
  - **What does not wait:** `run --pr N` or `run --branch NAME` runs a waiting head now, and a default branch head whose files already passed takes that pass at any load.
  - **What ends a wait early:** a load that cannot be read holds nothing, and neither does a status whose time cannot be read or a wait that cannot be posted.
  - **The longest wait:** on a machine that stays busy, a head waits two hours, runs and is stopped, waits two hours more, runs and is stopped, and is then red: five hours where it was three. A new push is a new head with a new wait. A head that is replaced while it waits is never run: its `pending` stays, and the new head runs.
  - **The limit is a guess.** Both numbers are constants in `local_ci.py` (`HOLD_LOAD_PER_CORE`, `HOLD_LIMIT`). The limit has to sit above the load at which runs on the machine usually pass, or every commit waits the full two hours. Each line of `results.jsonl` that a run wrote has `start_load_per_core`, the load the run started at (a verdict that took no run has none): set the limit from the loads of runs that passed and of runs that were stopped.

## A run that covers less than everything

A `scripts/ci` may run less than its whole suite for some changes (only the tests that read docs, for a change to docs alone). local-ci cannot tell that from the exit code, so `scripts/ci` has to say so. Each run gets `$LOCAL_CI_PARTIAL`, a path in the same scratch folder as `$LOCAL_CI_RECORD`, where no file exists when the run starts.

- **A full run writes nothing there.** That is every `scripts/ci` written before this variable existed.
- **A run that skips anything writes the file before it exits 0.** The first line says what it ran in a few words:

  ```bash
  if [ -n "${LOCAL_CI_PARTIAL:-}" ]; then echo "docs tests only" > "$LOCAL_CI_PARTIAL"; fi
  ```

  The status then reads `passed in 12s on <host>, partial run (docs tests only)`, and that pass is never reused for a default branch head with the same files: the merge commit runs, and on the default branch a `scripts/ci` that decides by the diff against its base finds none and runs everything.
- **`same-files: safe` on a line of its own, after the first, lets the pass be reused.** Write it only when the reason the partial run was enough holds for any commit with exactly these files, the merge commit on the default branch included. "This change touches only docs, and the commit under it passed in full" is such a reason only if you accept that the full suite then never runs on those files. When unsure, leave the line out: the cost is one run on the default branch.

  ```bash
  printf 'docs tests only\nsame-files: safe\n' > "$LOCAL_CI_PARTIAL"
  ```

- When `$LOCAL_CI_PARTIAL` is not set (a run by hand, or a run whose scratch folder could not be made), write nothing. A pass with no scratch folder is not reused either.
- The file is the checked commit's own output, so it can only make local-ci more careful, apart from that one line. A marker that is a link, not a regular file, or over 4096 bytes counts as a partial run with no `same-files: safe`, and the run prints why. Only a passing run's marker is read.
- A partial pass is still a green `local-ci` status on the PR. Whether a partial run is enough for a change is the repo's decision, made in its `scripts/ci`.

## When commits wait too long

Measure before changing anything. `replay.py`, next to `local_ci.py`, replays a day of this machine's runs through the queue and prints the time from commit to verdict under each scheduler, with the same arrivals and the same run times. It runs nothing and posts nothing.

```bash
python3 <this skill's folder>/scripts/replay.py collect --repo OWNER/NAME=CHECKOUT [--repo ...] --day YYYY-MM-DD > day.json
python3 <this skill's folder>/scripts/replay.py replay day.json
python3 <this skill's folder>/scripts/replay.py replay day.json --scheduler current --scheduler current+interval=60 --scheduler current+run_time_pct=50
```

- `v1` to `v4` are the queues of earlier versions (`v3` ran default branch heads before PR heads; `v4` ran PR heads first and gave a default branch head whose files had passed its verdict only at its turn) and `current` is this version, using `local_ci.py`'s own ordering function. `+key=value` changes one thing: `interval`, `reuse_trees`, `workers`, `per_repo`, `run_time_pct`.
- Read the run time first. If `scripts/ci` takes far longer under the agent than when you run it yourself, the agent's priority or other load on the machine is the limit, and no queue order fixes that.
- More than one run at once helps only when two runs together finish sooner than one after the other. A test suite that already uses every core does not. Time two at once on the machine and pass the result as `--pair-rate` before you believe a `workers=2` row.
- The replay leaves out commits that were replaced before they ran, and treats a `run` typed by hand as if the tick had found the commit, so its `v1` row comes out shorter than the day really was. Compare rows with each other, not with the clock.
- `replay.py sample` prints a made-up day to try it on.

## On a PR in a local-CI repo

- After pushing, run it now rather than waiting for the tick: `local_ci.py run --repo OWNER/NAME=CHECKOUT --pr N`. It exits 0 only when the head's verdict is `success`, whether it ran it or found it. A verdict that is already there is reported at once. Otherwise it waits for the job in progress on this machine and runs next, ahead of the rest of the tick's queue.
- A PR is green only when its head sha has a `success` `local-ci` status. No status means the machine was off or asleep: run it yourself. Never read a missing status as passing.
- It tests the PR head, not the merge with the base. Rebase a PR that sits behind a base change before trusting a green.
- `pending` with `stopped for time` means the run was killed at the time limit and the head runs again once the machine is less busy, or two hours after the stop. Wait for it, free the machine up, or run it now with `run --pr N`. It is not a pass and not a failure.
- `pending` with `waiting for load` means no run has started because the machine is busy. The head runs once the load is down, or two hours after the status was posted. Wait for it, free the machine up, or run it now with `run --pr N`.
- `error` means the commit has no verdict: the run never started (no `scripts/ci` at that commit, a failed checkout, a PR head that conflicts with its base) or was stopped because the PR got a new head. It stays until a new commit or `--force`.
- A conflicted PR: rebase it or merge the base in, and push. `run --pr N` refuses a conflicted head the same way the tick does and exits 1. `run --pr N --force` skips the conflict check and runs the head as it is; that is also how to rerun a head whose conflict went away because the base changed.
- A `success` whose description ends in `partial run (...)` passed only what `scripts/ci` chose to run for that change.
- Red: read the PR comment or the run's log, reproduce with `./scripts/ci`, and fix the cause. `timed out ... in 2 runs in a row` means the run was killed at the time limit twice: the log's last lines show where it was, and the status before it shows the machine's load. `--force` reruns a sha that already has a verdict; use it only after fixing something outside the repo (a tool, the machine) or to run a conflicted head on purpose, never to fish for green.

## When GitHub doesn't start a job that stays on Actions

Checks that must not trust the branch they check (a `pull_request_target` job) and deploys stay on Actions. When GitHub never starts one (a spending limit, a failed payment, an outage: the job finishes with no steps and no runner), run its local fallback instead of waiting:

```bash
python3 <this skill's folder>/scripts/local_ci.py fallback --repo OWNER/NAME=CHECKOUT --pr N        # every job GitHub refused on the PR head
python3 <this skill's folder>/scripts/local_ci.py fallback --repo OWNER/NAME=CHECKOUT --branch main --job deploy --dry-run
```

- It runs `scripts/fallback/<job name>` for each refused job and posts the status `<job name> (local fallback)`. A job that ran on GitHub, passed or failed, is never replaced: fix a real failure, don't route around it.
- The script comes from the base branch (or the branch itself with `--branch`), never from the PR. The change to check is a separate checkout in `$LOCAL_CI_TARGET`: GitHub's merge commit for a PR, so the base is its first parent as in the Action. `$LOCAL_CI_EVENT` is `pull_request` or `push`.
- A script with the line `# local-ci: explicit` runs only when named with `--job`. Mark every deploy that way. A deploy is a gated action: run it with `--dry-run` first and ask before the real one.
- `--checker-ref REF` takes the script from REF instead. Use it only to try a fallback script before it reaches the base branch, and say so where the result is reported.

## Trust

Any branch pushed to a watched repo runs on this machine as your user. Watch only private repos where everyone who can push is you or your own agents. A PR from a fork never runs. The status is posted with your `gh` login, so it proves what this machine ran, not what a protected runner ran.
