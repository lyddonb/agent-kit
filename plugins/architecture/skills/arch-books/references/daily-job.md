# Daily survey job

`scripts/daily-survey.sh` runs `arch.py survey` once a day on the Mac with no model and pushes the new rows to the week's brief branch of the books repo as a pull request you merge. It exists so the register keeps looking at your systems without you starting a session. The books repo is private; the script is not, and holds no repo name.

## Install

```sh
bash scripts/daily-survey.sh --install --repo OWNER/NAME --projects FILE --owner LOGIN
```

`--repo` is the books repo, `--projects` the projects file the survey reads, `--owner` the GitHub login whose clones the activity sensor may read. All three are stored in the launch agent `dev.agent-kit.arch-survey`, which runs every hour, so install needs `git`, `gh` (logged in) and `uv`. `--status`, `--run-now`, `--uninstall` and `--print-plist` work as in the cfo job. The log is `~/Library/Logs/arch-survey.log`.

`--sensors LIST` (lowercase names separated by commas, like `schedule,activity,liveness`) is stored in the launch agent and passed to `arch.py survey`; see [survey.md](survey.md) for the sensors. Without it the job passes no `--sensors`, runs no `launchctl list` and behaves as it always did. A value that is not lowercase names separated by commas exits 2, and so does a list `arch.py` would reject (an unknown name, a name given twice, or `context-audit`, which `--context-audit` turns on): `--install` and `--print-plist` ask `arch.py`'s own `parse_sensors`, so the shell keeps no copy of the names and nothing is stored in the agent.

A books repo whose CI pins an older `arch.py check` rejects `liveness` rows and the `quiet_after_days` key. Move that pin before you install the job with `--sensors ...liveness` or add the key.

With `liveness` in the list, each run (a `--dry-run` too) does two more things. It runs `launchctl list` once, before the clone, and saves the output to a file in the temp folder with its stderr beside it. It then passes `--launchd-list` with that file and `--heartbeat` to the survey. If `launchctl list` fails, the run ends `failed (launchctl list)`, nothing is committed or pushed and no stamp is written. The installed job runs under launchd, so a true list always holds its own agent. The job requires a line whose third tab-separated column is exactly the job's own label, `dev.agent-kit.arch-survey`, and otherwise ends `failed (launchctl list does not show this job's agent)`, with nothing committed or pushed. That covers a header-only or cut-off list and one from another launchd domain, which would read every claimed job as not loaded. A `--dry-run` has the same rule, so a hand run with liveness, `--dry-run` included, fails until the agent is installed and loaded. The heartbeat adds one row the first time the job runs each UTC day, so with liveness on `nothing-to-add` becomes rare: it happens whenever a heartbeat for the survey's UTC date already exists, from a manual run earlier that UTC day or from a run in the late local evening, when the UTC date is already tomorrow's and the next morning's run meets that row. That is intended, because the row is what lets the weekly brief tell a quiet week from a dead job.

Every value that goes into the launch agent (the script path, the three flags, the optional folders, the job's `PATH` and the log path) must be plain letters, digits, spaces and `. _ / ~ + @ : -`. A relative `--projects` is made absolute from the folder you run in, and that folder is checked too. Anything else exits 2 with a message before any plist text is printed, so the plist is never invalid XML.

Two clocks, each with its own job. Local time (default America/Denver, `ARCH_TZ` overrides) decides only when the job wakes (once per local day, from 05:00, the stamp) and the name of the week's branch (`arch/brief-<coming Sunday>`), which the pull request's title repeats. Every other date the job records is UTC, the survey's own: the dates in the rows, in the commit subject and in the log's run line. The job never computes a UTC date itself. It reads it from the `survey DATE` line the survey printed in that run, and a run that cannot read it ends `failed` with nothing committed or pushed. On a local evening the stamp and the branch can name one day while the rows, the subject and the run line name the next.

`--scheduled` is what launchd runs. It works at most once per local day, from 05:00, until one run ends `nothing-to-add` or `pushed`. Its stamp is `arch-survey.done` in `~/Library/Application Support/agent-kit` and holds that date. It skips a brief dark wake and tries again next hour: the Mac reports no `Graphics` capability (`pmset -g systemstate`) and last woke less than 15 minutes ago (`sysctl kern.waketime`), so it may sleep again mid-run. A dark wake that has lasted 15 minutes is being held awake, and the job runs with the display off. If either answer cannot be read, the job runs. Before 05:00 or once done it prints nothing, and `--run-now` then says so and starts nothing. A stamp that cannot be written turns the run into `failed`, so the next hour tries again.

## Staged summaries

The weekly brief is written in a cloud session that sees only the books repo, and [proposals.md](proposals.md) judges each option against the CFO's cash headroom and names quality figures. With these two optional flags, each on its own, the job puts those numbers in the books:

| Flag | Clones | Runs, from this kit | Writes |
|---|---|---|---|
| `--cfo-repo OWNER/NAME` | the CFO's books, default branch | `books.py summary DIR --month YYYY-MM --as-of DATE --json`, with the job's local month and day | `inputs/cfo.json` |
| `--quality-repo OWNER/NAME` | the Quality Director's books, default branch | `quality.py summary DIR --json`, the latest week booked | `inputs/quality.json` |

**The whole summary is copied.** `inputs/cfo.json` holds everything the CFO's summary prints, such as spend by provider and project, the envelope and renewals with their vendors. `inputs/quality.json` holds repo and test names. Both stay in the books' history, so the books repo must be private and everyone who can read it can read them. `gh` must be able to read both repos as well as the books.

To turn it on, run `--install` again with every flag you want, the old ones too, because the launch agent stores only what the last install passed. To turn one off, run `--install` again without its flag. The file it staged stays in the books until you delete it, and `proposals.md` reads it until then.

The survey and its check run first, exactly as without the flags, so a summary can never cost the day's rows. Then each summary is taken in turn: clone, run the summary, require one JSON object that is not empty, put the file in place and run `arch.py check --base origin/main` again. If a step fails, the file is left as the branch had it (or absent), the run goes on to the other summary and the final state is what it would have been. The log gets one line naming the summary and the step:

`arch-survey: cfo summary not staged (STEP)`

| Step | What failed |
|---|---|
| `clone` | The repo could not be cloned, or the download stalled for a minute |
| `summary` | The summary exited non-zero, as for books that fail their own check or a quality repo with no runs booked |
| `json` | The output was not one JSON object with something in it |
| `symlink` | `inputs` or the file in the books is a symlink. It is never followed, and `arch.py check` already fails such books |
| `write` | The file could not be put in place |
| `path` | Git does not list the file under that exact name: the books' `.gitignore` covers it, or they spell the path in another case, like `Inputs/` |
| `check` | The books fail `check` with the new file, for instance a quality summary that no longer has a key a waiting proposal cites |

A run that could not stage still counts as the day's run, so the next try is tomorrow's. To see why, run the summary by hand on a clone of that repo. The CFO's summary carries its `as_of` date, so with `--cfo-repo` each new local day changes the file and the run ends `pushed` where it would have ended `nothing-to-add`. Nothing in the cloned repos is executed: the scripts come from this kit and read the clone's files. A symlink in those repos is checked out as a plain text file, so it is never followed.

## One run

The job clones the books fresh into a temp folder and ends in exactly one state. A signal (INT, TERM or HUP) stops the child command, removes the temp folder, prints `failed (interrupted)`, writes no stamp and exits 1.

| State | Meaning | Exit | Stamp |
|---|---|---|---|
| `skipped` | A dark wake less than 15 minutes old. (Before 05:00 and after a done day print nothing.) | 0 | none |
| `nothing-to-add` | The survey added no row | 0 | written |
| `pushed` | The rows are on the brief branch | 0 | written |
| `dry-run` | `--dry-run`: the survey and the check ran and nothing was pushed or opened | 0 | none |
| `rejected` | `git push` refused the fast-forward | 1 | none |
| `failed` | Anything else, including a stamp that cannot be written and an interrupt | 1 | none |

Steps:

1. Pick the branch. The first row of this table that matches wins. "From this repo" means the pull request's head repo is the books repo, and every name must match `arch/brief-YYYY-MM-DD`; the coming Sunday, by local time, is today when today is Sunday.

   | If | Then |
   |---|---|
   | A pull request from this repo is open on a valid `arch/brief-DATE` branch | Use the oldest such branch |
   | A remote `arch/brief-DATE` branch is ahead of `origin/main` and has no pull request in any state | Use the newest such branch, and open its pull request. This is the case where a push worked, opening the pull request failed, and the week then rolled over |
   | A remote `arch/brief-<coming Sunday>` branch's most recent pull request is closed and not merged | `failed`: "this week's branch has a closed pull request; reopen it or delete the branch". The job never reuses it and never opens a second pull request |
   | Otherwise | A new `arch/brief-<coming Sunday>` from `origin/main`. A same-named remote branch already merged into `main` is recut from `main` |

2. Run `arch.py survey` with `--projects`, `--owner`, `--context-audit` and, when set, `--sensors` (with liveness, also `--launchd-list` and `--heartbeat`). `--context-audit` names the `context_audit.py` beside this script in the kit. A missing `context_audit.py` is `failed` before the clone, so the context-audit sensor is never quietly off. Read the survey's date and its counts from its report, then print the run line `arch-survey: DATE branch BRANCH dry_run N` with the survey's date. A report without the date line or the counts line is `failed`. Then run `arch.py check CLONE --base origin/main`, and then stage any [summaries](#staged-summaries). A survey that exits non-zero is `failed (survey exited N on BRANCH)`, with no run line. A check that exits non-zero is `failed`. Either way nothing is committed.
3. Read `git status` into a file. A failed `git status` is `failed`. No change is `nothing-to-add`. A change to any path other than `observations.csv`, `risks.csv`, `questions.md` and the `inputs/` file of each summary flag that is set is `failed`. Otherwise the job adds those paths by name and commits `Survey DATE: N observations, M risks, K questions`, with the date from the survey's own `survey DATE` line and the counts from its `added N observations, M risks, K questions` line. A summary file that changed adds `; staged cfo, quality` (the ones that did) to the subject, and `, staged ...` to the final log line.
4. Check the commit: `git diff --name-only HEAD~1 HEAD` must list at least one file and only those names, else `failed` and nothing is pushed.
5. Push `HEAD:refs/heads/BRANCH` as a plain fast-forward, once. A refusal is `rejected` and is not retried inside the run, which costs up to an hour: a second try would meet the same refusal, and the next hourly run starts from the new tip. If another writer moved the branch, the next run picks it up as it is; a survey of an unchanged system adds nothing, so waiting loses no row.
6. When the branch has commits ahead of `origin/main` and a new pull request is due (the branch came from rows 2 or 4 of the table), open one titled `Architecture brief SUNDAY: survey rows (brief pending)`, where `SUNDAY` is the date in the branch's name. This runs on the `nothing-to-add` path too, so a pull request that failed to open after a push is opened by the next run. A failure to open it is `failed` with no stamp.

`--dry-run` clones, picks the branch, runs `survey --dry-run`, prints the run line with the survey's date, runs `check` on the books as cloned, stages any summaries in the temp clone and reports `would stage`, prints the counts it would add and the branch, and ends `dry-run`. It pushes and opens nothing, and writes no stamp. A books repo that fails `check` as cloned ends `failed`.

## What it can reach

- One function pushes, and only to a name matching `^arch/brief-[0-9]{4}-[0-9]{2}-[0-9]{2}$`. The script has no force flag, no `+` refspec and no `--force-with-lease`. It never pushes to `main`, never merges, approves or closes a pull request and never deletes a branch.
- `gh` is called to list open pull requests, to list the pull requests of one `arch/brief-DATE` head in any state, and to open one. `git` and `gh` talk only to the books repo and, with the summary flags, clone those two repos; nothing is pushed or opened there.
- The books repo cannot configure the tools the job runs. Every git command the script runs goes through one function that sets `GIT_CONFIG_GLOBAL=/dev/null` and `GIT_CONFIG_NOSYSTEM=1`, and passes `core.hooksPath=/dev/null`, `core.fsmonitor=false`, the `gh` credential helper and the commit identity as `-c` options, always. So a filter, hook or fsmonitor program named in your own git config cannot be selected by a `.gitattributes` or a hooks folder in the books. The clone, including the one `gh` makes, runs the same way. `arch.py` runs through `uv run --no-config --no-project --quiet --python 3.12 python -I`, never the system Python, from an empty folder next to the clone, so a `uv.toml` in the books is never read.
- The job is written never to load, unload, start, stop or signal a launchd job, other than the agent it installs itself in `--install`, `--uninstall`, `--run-now` and `--status`, which name only its own label, domain and plist. The one other `launchctl` call is `launchctl list`, which only reads. `tests/test_arch_daily_survey.py` holds this with a text check of the script: it fails on a launchctl verb, `pkill` or `killall` outside that code, and on any line that names `launchctl` other than the list call and the message that names it. It catches a plain edit and is not a proof: a command built from split quotes or a variable would evade it.
- Everything read from the clone, from `gh` or from the survey is data. It is quoted and never evaluated, and no branch name comes from it: a pull request head or a remote branch that does not match the date pattern is ignored, and a name that does match is only ever passed behind `origin/`, `refs/heads/` or `-B`.
- The job reads and prints no token. Git uses the `gh` credential helper.

## What is logged

Output holds a state name, counts, dates, the branch name and, after a push, the short sha of the commit it sent. For a summary that was not staged it also holds `cfo` or `quality` and the step. Nothing else reaches the log. The output of `arch.py`, `git`, `gh` and `launchctl list` is captured to files in the temp folder, which is deleted on exit, so no job label, project name, path or remote text is printed. To see why a run failed, run arch.py survey BOOKS --dry-run and arch.py check BOOKS --base origin/main by hand on a clone of the books.

## Test hooks

`ARCH_CLONE_URL` (clone from here instead of GitHub), `ARCH_CFO_CLONE_URL` and `ARCH_QUALITY_CLONE_URL` (the same for the summary repos), `ARCH_PYTHON`, `ARCH_JOB_PATH`, `ARCH_TZ`, `ARCH_NOW` (the local date-time to use as now; it moves the wake time and the branch name, never a recorded date), `ARCH_STATE_DIR`, `ARCH_PMSET`, `ARCH_SYSCTL`, and the flags `--launch-agents`, `--tasks-dir` and `--home`, which go to `arch.py`. `tests/test_arch_daily_survey.py` drives the script under `/bin/bash` (macOS's own bash 3.2) against a local bare repo with a stub `gh`, a fake `launchctl` and a temp home.
