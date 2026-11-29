# Survey: formats and rules

`arch.py survey` reads a launchd folder, a scheduled-tasks folder, a projects file and each project's git history. It needs no model and no network, and runs nothing it reads.

```sh
uv run --python 3.12 scripts/arch.py survey BOOKS --projects FILE --owner LOGIN \
  [--launch-agents DIR] [--tasks-dir DIR] [--home DIR] [--window-days 30] [--dry-run]
```

`--launch-agents` defaults to `HOME/Library/LaunchAgents`, `--tasks-dir` to `HOME/.claude/scheduled-tasks` and `--home` to the current user's home. A missing folder exits 2.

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
- The YAML reader takes block maps, inline `{...}` maps, `[...]` lists, quoted scalars, scalars with colons, `~` paths and comments. Anything else exits 2 with the line number.

## projects file

Read only, passed as `--projects`. The survey uses `state` (`active`, `dormant` or `proposed`) and `paths` (optional, a leading `~` means `--home`) and ignores other keys.

## observations.csv

Header `date,sensor,subject,fact,detail`. Only `survey` appends. The key is `(sensor, subject)`, and a run appends a row only when the key is new or its latest `fact` differs, so a changed `detail` adds nothing.

| sensor | subject | facts |
|---|---|---|
| `schedule` | a job key | `listed` (a component claims it), `ignored`, `unlisted`, `missing` (a component claims a job that was not found) |
| `activity` | a project id | `consistent`, `active-quiet` (active, no commit in the window), `dormant-busy` (dormant, a commit in the window), `unread` (no readable clone) |

A `proposed` project is `consistent` when a clone is readable. A job's `detail` is `program=<base name>; schedule=<sorted schedule keys>`, from `Label`, the base name of `Program` or `ProgramArguments[0]`, and which of `StartInterval`, `StartCalendarInterval`, `RunAtLoad`, `KeepAlive` and `WatchPaths` are present. Nothing else in a plist is read, and a task's folder name is all that is read of a task. A project's `detail` is `last_commit=<date or none>; read=<n>; skipped=<n>`.

A plist that does not parse, or whose label or program name fails the cell text rules, is over 200 characters or has a non-ASCII character, is skipped and named by its sanitized file name. Symlinks in either folder are not followed.

## Reading a project

A path is skipped, with its reason in the report, when it is missing, when the folder itself holds no `.git`, or when `git remote get-url origin` is not `git@github.com:OWNER/...`, `ssh://git@github.com/OWNER/...` or `https://github.com/OWNER/...` with the owner matched exactly. Only then does `git log --all -1 --format=%cI` run. Every git call uses `git -C PATH` with `core.fsmonitor=false`, no external diff, no global or system config, no terminal prompt, a ceiling directory at the path's parent and a timeout.

## What gets written

- `observations.csv`: one row per new or changed key.
- `risks.csv`: for each `unlisted` job with no risk for that component and failure mode in any state, an `observe` row and an `open` row with the rubric's `unlisted-job` scores. The component is the label lowercased with runs of other characters turned into `-`; when that differs from the label it is cut to 55 characters and ends in `-` and the first 8 hex of the sha256 of the job key.
- `questions.md`: for each `active-quiet` or `dormant-busy` project, one bullet at the end of `## Open`, numbered one past the highest `Q` in the file, keyed by `activity:PROJECT:FACT`. A key already anywhere in the file adds nothing.

The survey builds all three files in memory, runs `check` on them and writes only if that passes. `--dry-run` prints the same report and writes nothing.
