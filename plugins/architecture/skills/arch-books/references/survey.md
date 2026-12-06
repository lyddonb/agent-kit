# Survey: formats and rules

`arch.py survey` reads a launchd folder, a scheduled-tasks folder, a projects file, the text files inside each project's `.git` folder and, with the `pins` sensor, a few named files in each clone's working tree. It needs no model and no network. Without `--context-audit` it starts no process at all, whatever `--sensors` names: it never runs `git` or `launchctl`, so a clone's own config cannot make it run a program. With it, one sensor runs a script that runs `git`; [The context-audit sensor](#the-context-audit-sensor) says how that is held in.

```sh
uv run --python 3.12 scripts/arch.py survey BOOKS --projects FILE --owner LOGIN \
  [--launch-agents DIR] [--tasks-dir DIR] [--home DIR] [--window-days 30] [--sensors LIST] [--launchd-list FILE] [--heartbeat] [--context-audit SCRIPT] [--dry-run]
```

`--launch-agents` defaults to `HOME/Library/LaunchAgents`, `--tasks-dir` to `HOME/.claude/scheduled-tasks` and `--home` to the current user's home. A missing folder exits 2. `--window-days` is 1 to 60. `--context-audit` is the path of the context-audit skill's `context_audit.py`; a path that is not a file exits 2. Without it the `context-audit` sensor does not run.

`--sensors` is a comma-separated list of the sensors to run. The names are `schedule`, `activity`, `liveness` and `pins`, and the default is `schedule,activity`, which is what the survey always did: `liveness` and `pins` run only when you name them. `--launchd-list` and `--heartbeat` need `liveness` and exit 2 without it. `context-audit` is not a name here: it runs when and only when `--context-audit SCRIPT` is given, with or without `--sensors`, and `--sensors context-audit` exits 2. An unknown name, an empty list, an empty item or a name given twice exits 2. A sensor that is off reads none of its inputs: `--sensors activity` needs no launchd folder. Each sensor is one entry in a registry in `arch.py`: its name, report heading, facts, the function that produces its observations and its skips, the risk it can open and the question it can ask. The report, the sweep, the counts in `summary`, `check` and the questions all read that registry. A sensor that needs an input of its own (the launchd list, the heartbeat, the audit script) also adds that input to the command line.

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
    quiet_after_days: 3
ignore: [launchd:com.vendor.updater, "launchd:com.vendor.*"]
```

- A job key is `<kind>:<label>`. Kinds are `launchd`, `runner` (a launchd plist whose label starts with `actions.runner.`) and `task` (a scheduled-task folder name that holds a `SKILL.md`).
- `state` is `proposed` or `confirmed`. Both count as listed.
- `quiet_after_days` is optional: a whole number from 1 to 60 (not `1.0`, not `true`, not text). One value covers every job the component claims. The liveness sensor calls a job `quiet` when its newest log is older than that many days. The log time is the newest write to the job's stdout or stderr file, so a job that logs only when something goes wrong can read `quiet` while it is healthy: set the value with that in mind. A component without it never has a `quiet` job.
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
| `liveness` | a `launchd:` or `runner:` job key that a component claims | `ok`, `failing`, `not-loaded`, `quiet`, `unread`, `gone` |
| `liveness` | the reserved subject `survey` | `ran` (the heartbeat, below) |
| `activity` | a project id | `consistent`, `active-quiet` (active, no branch move in the window), `dormant-busy` (dormant, a branch move in the window), `unread` (no readable clone), `gone` |
| `pins` | `PROJECT:actions` | `sha`, `floating`, `none`, `unread`, `gone` (see [Pins](#pins)) |
| `pins` | `PROJECT:deps` | `locked`, `unlocked`, `none`, `unread`, `gone` |
| `context-audit` | a repo name | `ok`, `due` (no audit record, the last audit more than 90 days old, or agent text grown more than 20% since), `unread` (no answer the survey could read), `gone` |

`gone` is for a key of a sensor that ran, whose latest fact is not `gone` and that this run did not produce: a job no longer found and not claimed, a project no longer in the projects file, or a repo no longer in an active project. A sensor that is off sweeps nothing, so a run without the `activity` sensor never marks a project `gone`, and a run without `--context-audit` marks no `context-audit` row `gone`. It gets one row with the detail `not found`. A key that comes back gets its normal fact as a new row. `gone` opens and closes nothing, and a third unchanged run adds nothing.

A `proposed` project is `consistent` when a clone is readable. A job's `detail` is `program=<base name>; schedule=<sorted schedule keys>`, from `Label`, the base name of `Program` or `ProgramArguments[0]`, and which of `StartInterval`, `StartCalendarInterval`, `RunAtLoad`, `KeepAlive` and `WatchPaths` are present. The base name is kept only when it fully matches `[A-Za-z0-9._+-]{1,64}`; otherwise the detail says `program=unreadable`, so a query string, a space or a pasted `; schedule=` never reaches a file. A bare token made only of those characters cannot be told from a program name and is kept. Nothing else in a plist is read, and a task's folder name is all that is read of a task. A project's `detail` is `last_ref_move=<date or none>; read=<n>; skipped=<n>`.

A plist that does not parse, or whose label fails the cell text rules, is over 200 characters or has a non-ASCII character, is skipped and named by its sanitized file name. Symlinks in either folder are not followed.

## Liveness

The `liveness` sensor judges each job a component claims: a `launchd:` or `runner:` key, never a `task:` key, and never an unlisted or ignored job. It judges this user's launch agents on this machine. A claimed job that is a system daemon, or that runs on another machine, has no plist in the launch-agents folder and no line in the list, and reads `unread`. Its detail is `exit=<integer or none>; running=<yes, no or unread>; loaded=<yes, no or unread>; last_output=<UTC date or none>`.

It reads two things, both as files, and starts no process.

- **`--launchd-list FILE`**: the text of `launchctl list`, saved by the caller. `arch.py` never runs `launchctl`. Three tab-separated columns: pid (`-` when the job is not running), the last exit status (an integer, which may be negative) and the label, after a header line. The file must be a regular file of at most 1 MB, not a symlink, and start with the header line `launchctl list` prints (`PID`, `Status`, `Label`, tab-separated), or the survey exits 2. So an empty file, or one with no header, is refused. A file cut off after the header, or a list that does not show this user's agents, is not detected here and would read every launch agent as not loaded; the daily job guards against it by requiring the list to hold its own agent (see [daily-job.md](daily-job.md)). A line counts only when its label equals a claimed job's label exactly and it has exactly those three well-formed columns. Every other line is dropped at once and never reaches a row, the report or an error. When a label repeats, the first good line wins. Without the flag, `loaded` and `running` are `unread` and `exit` is `none`.
- **The job's log files**: the plist's `StandardOutPath` and `StandardErrorPath`. The sensor takes the newest modification time of the two with one `lstat` each, on the final path component, so a symlinked parent folder is followed. It never opens the file, never follows a symlink as the file itself (a symlink, a folder, a relative path or a missing file counts as no file) and never writes a path anywhere. A time later than the end of tomorrow (UTC) is ignored, as in the activity sensor. `last_output=none` means the sensor cannot tell. It never means quiet. Nothing else new is read from a plist, and nothing under `EnvironmentVariables` reaches a row, the report or an error.

The fact is the first rule that applies:

| # | Fact | When |
|---|---|---|
| 1 | `not-loaded` | A list was given, the job's plist is in the launch-agents folder and the label is not in the list |
| 2 | `failing` | A list was given, the job is not running (pid `-`) and its last exit status is greater than 0 |
| 3 | `quiet` | The component sets `quiet_after_days`, the job has a log time and that date is more than that many days before today (UTC) |
| 4 | `ok` | A list was given and the job is loaded, or a log time exists |
| 5 | `unread` | No list and no log time |

A running job is never `failing`: its status belongs to an earlier run. A negative status means a signal ended the last run, and launchd routinely sends SIGKILL to idle jobs, so a negative status is not `failing`; the number stays in `exit=`. A claimed job whose plist was not found (the schedule sensor says `missing`) is judged by the list alone when the list has its label, because a job can stay loaded after its plist is gone. When the list lacks its label too, the sensor cannot tell a stopped job from a system daemon or a job on another machine, so it is `unread`, not `not-loaded`. With no list it is `unread`.

Run liveness by hand only with `--dry-run` or with `--launchd-list`. A manual survey with liveness and no list judges each job from its log alone, so a job that was `failing` or `not-loaded` gets a new `ok` or `unread` row and the book loses what the list showed.

A books repo whose CI pins an older `arch.py check` rejects `liveness` rows and the `quiet_after_days` key. Move that pin to a release that has them before you install the daily job with `--sensors ...liveness` or add the key.

A job key gets a row when it is new or its fact changes, like every other key. A job key that no component claims any more gets `gone` from a run that has the sensor on.

**The heartbeat.** A job row is written only when a fact changes, so a quiet week and a dead daily job look the same in `observations.csv`. With `--heartbeat` (and the `liveness` sensor on), the first survey of each UTC day adds one row: sensor `liveness`, subject `survey`, fact `ran`, detail `jobs=<number of claimed jobs judged>; list=<yes or no>`. It is added when the key's latest row is dated before today or absent, so a second survey the same day adds nothing, and without `--heartbeat` no heartbeat row is ever written. A `--dry-run` with `--heartbeat` counts the row among those it would add and writes nothing. The `survey` key is never swept and never gets `gone`. `summary --json` reports the date of the latest heartbeat row as `observations.heartbeat`, or `null` when there is none.

**What it misses.** It does not see a job that runs, logs and does nothing useful, or a job that hangs: a running job reads `ok`. A job that only ever dies by a signal is not flagged, because a negative status is not `failing`. With no list, a job with no log path reads `unread`. `launchctl list` reports the last exit status and no last-run time, so a loaded job that never fires reads `ok` unless its component sets `quiet_after_days`, and then only if its log has a time.

## Pins

The `pins` sensor records, per project, whether its GitHub workflows use third-party actions at a fixed commit and whether its dependency manifests have lockfiles. It reads each project in the projects file, whatever its state, as the activity sensor does, and it starts no process. A floating action or an unlocked dependency can become a risk; it never asks a question.

A project has two subjects, `PROJECT:actions` and `PROJECT:deps`. The detail of `PROJECT:actions` is `sha=<n>; tag=<n>; branch=<n>; first_party_tag=<n>; files=<n>` and the detail of `PROJECT:deps` is `manifests=<n>; unlocked=<n>`. Only counts and a fact are written: no text from any file read reaches a row, the report or a question.

**Which clones.** A path passes the same gate as the activity sensor (`owned_clone`: a real `.git` folder and an origin of `--owner`'s). It is then read only when its `HEAD` names the default branch: `.git/HEAD` is `ref: refs/heads/NAME` and `.git/refs/remotes/origin/HEAD` is `ref: refs/remotes/origin/NAME` with the same NAME, both read as text, with no symlink in `.git/refs`, `.git/refs/remotes` or `.git/refs/remotes/origin`. The check runs again after the clone is read, and a clone that has left its default branch by then is dropped with its findings as "not on its default branch, not read". A clone on another branch, detached, with no `origin/HEAD` or with a name that is not plain printable text of at most 200 characters is skipped as "not on its default branch, not read". A project with no clone that is read gets no row at all, not even `unread` or `gone`, so a clone that stays on a feature branch keeps its last row and sweeps nothing. `gone` is only for a project that left the projects file. When a project has several clones, the counts are summed over those on their default branch. The skips of a path that fails the gate are named once: by the activity sensor when it runs, by `pins` when it does not.

**What is read.** By name only, at most three folders below the clone root, never following a symlink (file or folder). Every folder is opened by name from the descriptor of the one above it with `O_NOFOLLOW`, starting at the clone root (a clone path that is itself a symlink is followed, as in the activity sensor), and every file is opened the same way and checked with `fstat`, so a folder or file swapped for a symlink while the survey runs is refused, not followed. The `.git` folders of the default-branch check are opened the same way. The walk skips `node_modules`, `.venv` and `.git`. At most 200 files are opened per clone (workflow files first, then manifests, shallowest folders first, names in order, so every run picks the same files). At most 5,000 directory entries are listed per clone, the workflows folder and the manifest walk sharing that budget. A folder is read from its listing only up to what is left of the budget, so the entries kept when a listing is cut are the first ones the filesystem returns, not the first by name. A symlinked folder that the walk would otherwise enter is not followed and does not make the half `unread`, the same as a folder deeper than three levels: not reading it is the stated policy. It is counted in a counts-only note (`N folder symlinks, not followed`). Telling a folder link from a file link takes one `stat` through the link, which reads metadata only. A symlinked manifest does make the half `unread`. A folder below the clone root that holds its own `.git` (another repo, a submodule or a worktree checked out inside the clone) is not read and does not make the half `unread`: its manifests belong to that repo, which is surveyed under its own project path if it has one. It is counted in a counts-only note (`N nested repos or worktrees, not read`). The walk cannot see what git ignores or does not track, so an untracked manifest in a plain folder still counts. A manifest in a folder whose listing was cut short is never judged unlocked for lack of a lockfile, because the lockfile may be in the part that was not listed; a requirements line without `==` still counts. A listing cut short makes its half `unread` unless that half already found a floating use or an unlocked manifest. A file over 1 MB is not read. Nothing else is opened: not `.npmrc`, `.pypirc` or any `.env`, and no `env:` value of a workflow is looked at.

- Workflows: `.github/workflows/*.yml` and `*.yaml` directly under the clone root, only the `uses` keys, read as text line by line with no YAML parser. A `uses` key is a plain or quoted key at the start of a line or after `- `, or a key of a one-line flow mapping step such as `- { uses: owner/action@ref, with: {...} }`. Its value is the text after the colon with a quote pair or a trailing ` # comment` removed. The body of a block scalar (`run: |`, `run: >-` and the like) is skipped: every following line indented deeper than the key is ignored, so a `uses:` inside a script is not counted. A `uses` whose own value is a block scalar, a flow mapping that is not closed on its line or one longer than 4,096 characters cannot be read: each is counted, the half is `unread` unless a floating use was found, and the note is counts only (`N uses entries that could not be read`).
- Manifests: `package.json` (read as JSON: a non-empty `dependencies`, `devDependencies`, or `optionalDependencies`; `peerDependencies` alone installs nothing, so it does not count), `pyproject.toml` (read as text, so it works on Python 3.10: `[project] dependencies`, `[project.optional-dependencies]` or `[dependency-groups]` with at least one non-empty list, `[tool.uv] dev-dependencies` or `[tool.poetry...dependencies]` with a key other than `python`) and `requirements*.txt` (a line that starts with a letter or digit, comments dropped; option lines such as `-r` are not requirements).
- Lockfiles are looked for in the manifest's own folder and in every folder above it up to the clone root, so a workspace member under a locked root counts as locked. They are never opened: `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock` or `bun.lockb` for `package.json`, and `uv.lock`, `poetry.lock`, `pdm.lock` or `pylock.toml` for `pyproject.toml`. A symlinked lockfile does not count.

**`PROJECT:actions`.** A reference ending in `@` and 40 hex characters, or a `docker://` image with `@sha256:` and 64 hex characters, `@sha384:` and 96 or `@sha512:` and 128, is `sha`. A `./` local action is not counted. Any other reference is `tag` when its ref looks like a version (`v` optional, then a digit) and `branch` otherwise, including a reference with no `@`. An action owned by `actions` or `github` (any case) at a tag is `first_party_tag` and never makes the fact `floating`; at a branch it is a `branch`. The fact is the first rule that applies:

| # | Fact | When |
|---|---|---|
| 1 | `floating` | `tag` or `branch` is above 0 |
| 2 | `unread` | A workflow file or the workflows folder could not be read, or a file was past the cap, and rule 1 did not apply |
| 3 | `sha` | At least one reference was counted (`first_party_tag` counts) |
| 4 | `none` | Nothing was counted: no workflows, or only local actions |

So a project that uses only `actions/checkout@v4` reads `sha` with `sha=0`: the name says "no third-party action floats", not "every action is pinned".

**`PROJECT:deps`.** A manifest counts when it declares dependencies. It is unlocked when no lockfile of its kind sits beside it or in a folder above it, or, for a `requirements` file, when a requirement line has no `==` (or `===`) before its first `;`, so an environment marker such as `; sys_platform == "win32"` does not pin it. Lines that start with `-` (`-r`, `-c`, `-e`, `--hash` and other options) are not requirements, and a `-r` include is not followed. The fact is `unlocked` when `unlocked` is above 0, else `unread` when a manifest could not be read (too big, not JSON, a symlink, a folder or a cap), else `locked` when `manifests` is above 0, else `none`. A finding stands even when another file was unreadable; a clean verdict never does.

**What it misses.** The `uses` scan is line text. It does not see a flow mapping spread over several lines (its opening line is counted as unreadable), a flow sequence such as `steps: [{ uses: ... }]`, a `uses:` whose value starts on the next line, or a value behind a YAML anchor, alias or tag. A plain multi-line scalar is not followed. The tag and branch split is a guess from the ref's shape. A lockfile above a manifest locks it even when the project has no workspace file, so a nested package with its own unlocked dependencies under a locked root reads `locked`. Requirements files with `==` but no hashes read `locked`. The reader sees the working tree, not the commit: a dirty tree on the default branch can move a fact, and the fact is only as current as the last survey. A manifest deeper than three folders, a `requirements/` folder and a lockfile of a tool not listed are not seen.

A books repo whose CI pins an older `arch.py check` rejects `pins` rows. Move that pin to a release that has them before you install the daily job with `--sensors ...pins`.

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
- `risks.csv`, from the `liveness` sensor: a job that is `failing` maps to the failure mode `job-failing`, and a job that is `not-loaded` or `quiet` maps to `job-stopped`. The component is the `systems.yaml` component that claims the job (not the hashed name above). There is one risk per component and failure mode in any state, so a second failing job in the same component opens nothing, and a risk that is declined or closed still blocks a new one. A risk opens only when `rubric.csv` has a row for that failure mode. Without the row the observation is written and no risk opens, and there is no error. The `observe` row's evidence is `survey DATE: JOBKEY is FACT`, and the `open` row carries the rubric's scores. `unlisted-job` still needs its rubric row, as before.
- `risks.csv`, from the `pins` sensor: a `floating` actions fact maps to the failure mode `floating-action` and an `unlocked` deps fact to `unlocked-deps`. Only a project whose state is `active` opens one: a dormant or proposed project still gets its rows, and its risk opens on the first survey after it becomes active. The component is the project's own, `project-<slug>-<hash>`, built like the hashed names above from the key `project:ID` (a project is not a job, and a `systems.yaml` component can hold jobs of several projects, so the sensor does not guess one). There is one risk per project and failure mode in any state, a risk opens only when `rubric.csv` has a row for that failure mode, and the evidence is `survey DATE: PROJECT:actions is floating` or `... PROJECT:deps is unlocked`.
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
