# Daily survey job

`scripts/daily-survey.sh` runs `arch.py survey` once a day on the Mac with no model and pushes the new rows to the week's brief branch of the books repo as a pull request you merge. It exists so the register keeps looking at your systems without you starting a session. The books repo is private; the script is not, and holds no repo name.

## Install

```sh
bash scripts/daily-survey.sh --install --repo OWNER/NAME --projects FILE --owner LOGIN
```

`--repo` is the books repo, `--projects` the projects file the survey reads, `--owner` the GitHub login whose clones the activity sensor may read. All three are stored in the launch agent `dev.agent-kit.arch-survey`, which runs every hour, so install needs `git`, `gh` (logged in) and `uv`. `--status`, `--run-now`, `--uninstall` and `--print-plist` work as in the cfo job. The log is `~/Library/Logs/arch-survey.log`.

`--scheduled` is what launchd runs. It works at most once per local day (default America/Denver, `ARCH_TZ` overrides), from 05:00, until one run ends `nothing-to-add` or `pushed`. Its stamp is `arch-survey.done` in `~/Library/Application Support/agent-kit` and holds that date. It skips a dark wake and tries again next hour. Before 05:00 or once done it prints nothing.

## One run

The job clones the books fresh into a temp folder, removed on exit, and ends in exactly one state.

| State | Meaning | Exit | Stamp |
|---|---|---|---|
| `skipped` | A dark wake. (Before 05:00 and after a done day print nothing.) | 0 | none |
| `nothing-to-add` | The survey added no row | 0 | written |
| `pushed` | The rows are on the brief branch | 0 | written |
| `rejected` | `git push` refused the fast-forward | 1 | none |
| `failed` | Anything else | 1 | none |

Steps:

1. Pick the branch. It is the head of the oldest open pull request from this repo named `arch/brief-YYYY-MM-DD`; else an unmerged remote `arch/brief-<coming Sunday>`; else a new one from `origin/main`. The coming Sunday is today when today is Sunday. The name is built from that date only, and a pull request head that does not match the date pattern is ignored.
2. Run `arch.py survey` with `--projects` and `--owner`, then `arch.py check CLONE --base origin/main`. A non-zero exit is `failed`, and nothing is committed.
3. Look at `git status`. No change is `nothing-to-add`. A change to any path other than `observations.csv`, `risks.csv` and `questions.md` is `failed`. Otherwise the job adds those paths by name and commits `Survey DATE: N observations, M risks, K questions`, with the counts read from the survey's own `added N observations, M risks, K questions` line.
4. Push `HEAD:refs/heads/BRANCH` as a plain fast-forward, once. A refusal is `rejected`: there is no retry, because tomorrow's run starts from the new tip and a survey of an unchanged system adds nothing.
5. When the branch has commits ahead of `origin/main` and no pull request is open, open one titled `Architecture brief SUNDAY: survey rows (brief pending)`. This runs on the `nothing-to-add` path too, so a pull request that failed to open after a push is opened by the next run. A failure to open it is `failed` with no stamp.

`--dry-run` clones, runs `survey --dry-run`, prints the counts it would add and the branch, and pushes and opens nothing.

## What it can reach

- One function pushes, and only to a name matching `^arch/brief-[0-9]{4}-[0-9]{2}-[0-9]{2}$`. The script has no force flag, no `+` refspec and no `--force-with-lease`. It never pushes to `main`, never merges, approves or closes a pull request and never deletes a branch.
- `gh` is called only to list open pull requests and to open one. `git` and `gh` talk only to the books repo.
- Everything read from the clone, from `gh` or from the survey is data. It is quoted and never evaluated, and no branch name comes from it.
- The job reads and prints no token. Git uses the `gh` credential helper.
- Output holds a state name, counts, dates and the branch name. The reports of `arch.py`, `git` and `gh` go to files that are deleted on exit, so no job label, project name or path reaches the log. To see why a run failed, run `arch.py survey BOOKS --dry-run` and `arch.py check BOOKS --base origin/main` by hand on a clone.
- `arch.py` runs as `uv run --no-project --quiet --python 3.12 python -I`, never the system Python.

## Test hooks

`ARCH_CLONE_URL` (clone from here instead of GitHub), `ARCH_PYTHON`, `ARCH_JOB_PATH`, `ARCH_TZ`, `ARCH_NOW` (the local date-time to use as now), `ARCH_STATE_DIR`, `ARCH_PMSET`, and the flags `--launch-agents`, `--tasks-dir` and `--home`, which go to `arch.py`. `tests/test_arch_daily_survey.py` drives the script against a local bare repo with a stub `gh`, a fake `launchctl` and a temp home.
