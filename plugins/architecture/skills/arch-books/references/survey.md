# Survey: formats and rules

`arch.py survey` reads a launchd folder, a scheduled-tasks folder, a projects file and the text files inside each project's `.git` folder. It needs no model and no network. Without `--context-audit` it starts no process at all: it never runs `git`, so a clone's own config cannot make it run a program. With it, one sensor runs a script that runs `git`; [The context-audit sensor](#the-context-audit-sensor) says how that is held in.

```sh
uv run --python 3.12 scripts/arch.py survey BOOKS --projects FILE --owner LOGIN \
  [--launch-agents DIR] [--tasks-dir DIR] [--home DIR] [--window-days 30] [--context-audit SCRIPT] [--dry-run]
```

`--launch-agents` defaults to `HOME/Library/LaunchAgents`, `--tasks-dir` to `HOME/.claude/scheduled-tasks` and `--home` to the current user's home. A missing folder exits 2. `--window-days` is 1 to 60. `--context-audit` is the path of the context-audit skill's `context_audit.py`; a path that is not a file exits 2. Without it the `context-audit` sensor does not run.

## systems.yaml

A person writes it in the books. The script only reads it.

```yaml
version: 1
components:
  nightly-sync:
    project: alpha
    what: Syncs the feed every night
    runs_on: mac
    state: proposed
    jobs: [launchd:com.example.nightly, task:weekly-report]
ignore: [launchd:com.vendor.updater, "launchd:com.vendor.*"]
```

- A job key is `<kind>:<label>`. Kinds are `launchd`, `runner` (a launchd plist whose label starts with `actions.runner.`) and `task` (a scheduled-task folder name that holds a `SKILL.md`).
- `state` is `proposed` or `confirmed`. Both count as listed.
- `ignore` marks jobs that are known and not yours. An entry matches exactly, or as a prefix when it ends in `*`.
- `components` may be `{}`. `ignore` may be absent. A job key belongs to one component. Unknown keys are problems.
- `version` must be the integer `1`; `1.0` and `true` are problems.
- An `ignore` entry or a job whose kind contradicts its label is a `check` problem: a label starting `actions.runner.` must be `runner:`, and a `runner:` label must start with that prefix.
- The YAML reader takes block maps, inline `{...}` maps (write a space after each colon), `[...]` lists, quoted scalars (`''` is an escaped single quote), scalars with colons, `~` paths and comments. A quote that does not start a scalar is plain text, so `a "b # c` keeps `a "b`. Anything else exits 2 with the line number.

## projects file

Read only, passed as `--projects`. The survey uses `state` (`active`, `dormant` or `proposed`) and `paths` (optional, a leading `~` means `--home`) and ignores other keys.

## observations.csv

Header `date,sensor,subject,fact,detail`. Only `survey` appends. The key is `(sensor, subject)`, and a run appends a row only when the key is new or its latest `fact` differs, so a changed `detail` adds nothing. `detail` is as of its row's date, not today: the facts are the state that matters, and a row is not rewritten when only its detail moves.

| sensor | subject | facts |
|---|---|---|
| `schedule` | a job key | `listed` (a component claims it), `ignored`, `unlisted`, `missing` (a component claims a job that was not found), `gone` |
| `activity` | a project id | `consistent`, `active-quiet` (active, no branch move in the window), `dormant-busy` (dormant, a branch move in the window), `unread` (no readable clone), `gone` |
| `context-audit` | a repo name | `ok`, `due` (no audit record, the last audit more than 90 days old, or agent text grown more than 20% since), `unread` (no answer the survey could read), `gone` |

`gone` is for a key whose latest fact is not `gone`, of a sensor that ran, and that this run did not produce: a job no longer found and not claimed, a project no longer in the projects file, or a repo no longer in an active project. A run without `--context-audit` marks no `context-audit` row `gone`. It gets one row with the detail `not found`. A key that comes back gets its normal fact as a new row. `gone` opens and closes nothing, and a third unchanged run adds nothing.

A `proposed` project is `consistent` when a clone is readable. A job's `detail` is `program=<base name>; schedule=<sorted schedule keys>`, from `Label`, the base name of `Program` or `ProgramArguments[0]`, and which of `StartInterval`, `StartCalendarInterval`, `RunAtLoad`, `KeepAlive` and `WatchPaths` are present. The base name is kept only when it fully matches `[A-Za-z0-9._+-]{1,64}`; otherwise the detail says `program=unreadable`, so a query string, a space or a pasted `; schedule=` never reaches a file. A bare token made only of those characters cannot be told from a program name and is kept. Nothing else in a plist is read, and a task's folder name is all that is read of a task. A project's `detail` is `last_ref_move=<date or none>; read=<n>; skipped=<n>`.

A plist that does not parse, or whose label fails the cell text rules, is over 200 characters or has a non-ASCII character, is skipped and named by its sanitized file name. Symlinks in either folder are not followed.

## Reading a project

The activity sensor reads plain text and runs nothing. A path is read only when `PATH/.git` is a real folder; a `.git` that is a file (a worktree or submodule pointer) or a symlink is skipped as "`.git` is a pointer, not followed".

- **Origin.** `PATH/.git/config` is read as text (a regular file, not a symlink, at most 1 MB). The `url` in the last `[remote "origin"]` section wins. No include is followed and no `insteadOf` is applied. The url must be `git@github.com:OWNER/...`, `ssh://git@github.com/OWNER/...` or `https://github.com/OWNER/...` with the owner matched exactly. This is a relevance filter, a way to tell the owner's projects from other clones, and not a safety control: a clone can name any origin it likes.
- **Activity.** The reader walks `PATH/.git/logs/refs/heads/` without following symlinks (a symlinked file or folder is counted and named, not read), up to 2,000 entries (files and folders together), reading the last 64 KiB of each file and dropping a partial first line. A line is `<old> <new> <name> <email> <unix seconds> <tz>`, a tab and a message. It counts unless the message starts with `clone:`, `branch:` or `reset:`; lines that do not parse, or whose time is later than the end of tomorrow (UTC), are ignored. The project's date is the newest counted time over its readable paths, as a UTC date. A folder with no counted line is read, with no date. A missing `logs/refs/heads` folder is skipped as "has no ref logs".
- **What it means.** `last_ref_move` is when a local branch last moved on this machine, not when a commit was written. A pull, a merge, a rebase or a commit counts; a fetch of someone else's work into a remote-tracking branch does not. Git drops these logs after 90 days by default (and a clone made recently has only its own moves), so a long-quiet project can read as having no date. That is why the window is capped at 60 days.
- A path is shown as `~/...` when it is under `--home` and as `path N` (its place in the project's list) when it is not. A path outside home is never printed in full.

## The context-audit sensor

Given `--context-audit SCRIPT`, the survey asks the context-audit skill's `due` whether each repo of an `active` project needs a new audit. It only observes: a due repo becomes a question, never a risk and never an action. The audit and its edits belong to the repo, in a session the user starts with the `context-audit` skill there.

- **Which clones.** A path passes the same gate the activity sensor uses (a real `.git` folder and an origin of `--owner`'s); a path that fails it is already named in the skips. The subject is the repo name from that origin, the last path part without `.git`, and it must be a valid project id. When two paths name one repo, the first in project order is checked and the other is skipped as "already checked". Dormant and proposed projects are not checked.
- **How it runs.** One process per clone: `PYTHON -I SCRIPT due CLONE --today DATE --json`, where `PYTHON` is the interpreter running `arch.py` and `DATE` is the survey's UTC date. It has a 300-second timeout. `due` runs `git ls-files` and `git remote get-url` in the clone. A clone's config can name a program that `git ls-files` runs (`core.fsmonitor` does), so the child gets `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1` and `core.fsmonitor=false` and `core.hooksPath=/dev/null` as command-scope config, which outranks the clone's own. Every other `GIT_` variable is dropped. A test arms a clone's `fsmonitor` and shows that it runs under plain `git ls-files` and not under the survey.
- **What it reads back.** A JSON list with one object whose `due` is a boolean that agrees with the exit code (1 for due, 0 for ok). Anything else, a timeout or a process that cannot start is `unread`, which asks nothing. The `why` text is never copied: it is mapped to reason codes from a closed list (`no-record`, `unreadable-record`, `old`, `always-grew`, `index-grew`, `invoke-grew`, `unknown`), so the `detail` is `reasons=<codes>` (`reasons=none` when ok). An `unread` detail is `reasons=timeout`, `reasons=not-started` or `reasons=no-answer`. The question's words come from the same codes. A question is asked on each change to `due`, so a repo that goes `due`, then `unread` (a timeout, say), then `due` again asks again, even when the first question was answered without an audit. Stamping the repo after its audit is what turns it `ok`.
- **The daily job.** `daily-survey.sh` always passes the `context_audit.py` that sits beside it in the kit (`../../../../bstack/skills/context-audit/scripts/context_audit.py` from its own folder). A missing script ends the run `failed`, so the sensor is never quietly off, and `--install` and `--print-plist` refuse with exit 2, so a copy without the kit beside it fails when it is installed rather than at its first run.

## What gets written

- `observations.csv`: one row per new or changed key.
- `risks.csv`: for each `unlisted` `launchd` or `runner` job with no risk for that component and failure mode in any state, an `observe` row and an `open` row with the rubric's `unlisted-job` scores. The component is `<kind>-<slug>-<hash>`: the kind, the label lowercased with runs of other characters turned into `-` and cut to 46 characters, and the first 8 hex of the sha256 of the job key (`<kind>-<hash>` when the slug is empty). A `task` job gets an observation and never a risk: the sensor sees a folder name and no schedule, so it cannot tell a live job from a finished one-off.
- `questions.md`: for each project whose fact changed to `active-quiet` or `dormant-busy`, and each repo whose `context-audit` fact changed to `due`, one bullet at the end of `## Open`, numbered one past the highest `Q` number in the file, keyed by `activity:PROJECT:FACT` or `context-audit:REPO:due`. A key already under `## Open` adds nothing. An answered key under `## Answered` no longer blocks: if the project becomes consistent and then quiet again, a new question is asked.

## How it writes

The survey builds all three files in memory, runs `check` on them and writes only if that passes. `--dry-run` prints the same report and writes nothing.

- `risks.csv`, `rubric.csv`, `observations.csv`, `systems.yaml`, `questions.md` and the books folder itself must not be symlinks, or the survey, `check` and `summary` exit 2.
- A planned file over 5,000,000 bytes exits 2 before anything is written. Before the first write, every file about to change is read again and compared with what was loaded; a file that changed exits 2 and nothing is written.
- Each file is written to a temporary file in the books folder and moved into place with a rename, in this order: `questions.md`, `risks.csv`, `observations.csv`. Observations go last, so a crash between files leaves a state the next run finishes: a question already under `## Open` is not asked twice, and a risk already opened is not opened twice.
- The survey (not with `--dry-run`) holds a lock for the whole read, plan and write; `arch.py risk` holds the same one. The lock is `BOOKS/.arch.lock`, created with `O_CREAT | O_EXCL | O_NOFOLLOW`, holding the pid and a UTC time as text, and removed when the writer exits normally or raises. A writer that is killed leaves it, and the message the next writer prints says how to remove it. A writer removes only the file it created: if the lock was replaced while it ran, it leaves that file alone and says so on stderr. It starts no process.
- A second writer exits 3 (not 1, so a caller can tell "retry later" from "row refused"), names the lock file, the pid and its age in seconds, and writes nothing. A lock left by a killed writer is never broken automatically: check that no `arch.py` is running, then remove the file by hand (`rm BOOKS/.arch.lock`). A symlink at that path exits 2.
- `check`, `summary` and any `--dry-run` never take the lock and work while it is held. The lock file does not make `check` fail. Add `.arch.lock` to the books repo's `.gitignore` so it is never committed.
- The lock stops two writers on one machine. Two branches surveyed from one base are a different case, below.

## The same observation twice

Two branches surveyed from one base both append the same new rows; when both merge, `observations.csv` holds a row twice in a row (same date, sensor, subject, fact and detail). `check` passes: a row is judged against the latest row for its key, and only an earlier date fails. `summary` counts the key once, because only the latest row per key counts. The duplicate is harmless, and it stays, since a past row is never edited. `tests/test_arch_risk.py` holds the test.
