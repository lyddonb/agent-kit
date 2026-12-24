---
name: cfo-books
description: Check, append to and summarize the CFO's private books (ledger, projects, budgets, renewals, questions). Checks find schema errors, forbidden content such as card numbers, account IDs and API keys, and rewritten ledger history. Use before committing or opening a PR against the books, to add ledger rows, to book sealed agent-ledger runs (estimate beside actual), to book GitHub Actions minutes and see whether the month's included usage will last, to see how far past estimates were from actuals, to get a month's spend numbers, when a books CI check fails, or when asked to "check the books", "validate the ledger" or "summarize the month".
license: MIT
metadata:
  author: lyddonb
  version: "0.1.0"
---

# CFO books: check, append, summary, forecast, claude-code, vercel, actions, runs, history

Run the checker before you commit anything to the books. The other cfo skills do this before they commit.

<!-- BEGIN GENERATED: snippet:books (tools/kitgen.py; edit plugins/cfo/snippets/books.md) -->
**The books.** The CFO keeps its data in a private git repo, "the books", never in this skill or any public repo. Find it in this order: the `CFO_BOOKS` environment variable, then a git repo named `finances` inside the current working directory or next to it (a sibling folder), then ask the user where it is. If there are no books yet, offer to create them with this layout:

| File | Holds |
|---|---|
| `ledger/charges.csv` | One row per charge: `charge_date, period_start, period_end, provider, service, charge_type, billed_cost, currency, api_equivalent_cost, project, status, source, evidence` (FOCUS-style) |
| `ledger/runs.csv` | One row per sealed agent-ledger run, written by `books.py runs`: the charter's estimate and budget beside the run's recorded spend. API-equivalent, never cash. Created on the first import |
| `ledger/actions.csv` | One row per week, repo, workflow and runner of GitHub Actions usage, written by `books.py actions`: minutes and gross metered dollars, and whether the row draws on the plan's included usage. Gross is never cash. Created on the first import |
| `projects.yaml` | Which project each provider resource belongs to; new ones are `state: proposed` until confirmed |
| `budgets.yaml` | The monthly envelope and alert rules; `status: proposed` until the user confirms |
| `renewals.yaml` | Upcoming renewals and vendor changes to watch |
| `questions.md` | What the CFO needs from the user, each with a best guess |
| `briefs/` | One brief per weekly run |
| `inbox/` | Files the user drops in (invoice PDFs, statement CSVs); git-ignored |

Rules that always apply:
- Never write card numbers, bank account numbers, cloud account IDs or credentials into the books. Vendors, amounts, dates and receipt or invoice numbers are fine.
- Never pay, cancel, downgrade, delete or contact a vendor. Propose it; the user approves, and the approval goes on record.
- Never guess an amount. Leave `billed_cost` empty with `status: unknown` and add a question with your best guess.
- Append to the ledger; never rewrite a past row. A correction is a new row with `charge_type: adjustment`.
- Keep two numbers apart: **cash cost** (money that left the account) and **API-equivalent cost** (what the tokens would cost at metered API prices). On flat subscriptions they differ a lot; a product built on metered APIs turns the second into the first.
- Numbers come only from `books.py summary BOOKS_DIR --month YYYY-MM --json`, and ledger writes only from `books.py append BOOKS_DIR ROWS_CSV`. Never add, average, total or round amounts by hand or in prose, and never write the ledger CSV by hand. Quote each number exactly as summary prints it. Run the script with `uv run --python 3.12 <cfo-books skill dir>/scripts/books.py` (or with any Python 3.10 or later if uv is not installed); `cfo-books` is a sibling skill in this plugin, so look for its directory next to this skill's directory.
<!-- END GENERATED: snippet:books -->

## Run it

```sh
uv run --python 3.12 <skill dir>/scripts/books.py check BOOKS_DIR [--base REF]
```

It needs Python 3.10 or later and the standard library only. Run it through uv; any Python 3.10+ works if uv is not installed. Each problem prints as `path:line: message`, with the path relative to `BOOKS_DIR`. The last line is `ok, N rows, 0 problems` (exit 0) or `N problems` (exit 1). A missing directory or bad arguments exit 2.

Stale pricing prints `path:line: warning: ...` lines and a trailing `, 1 warning`; warnings never change the exit code.

Use `--base origin/main` (or any ref) on a branch or PR. Leave it off for a quick local check.

## What the problems mean

The forbidden-content scan skips the `evidence` column of `ledger/charges.csv` for 12-digit numbers, so a receipt number belongs there. Under `.audit/` (agent-ledger run records) it does not flag sha256 or git hashes, and it skips session archives (`.audit/runs/<run>/sessions/*.jsonl.gz`): agent-ledger's `ledger scan` checks those in its `ledger-verify` CI check.

| Problem | Meaning and fix |
|---|---|
| `header does not match the schema` | The first ledger line must be the 13 columns above, in order. |
| a row field message | `charge_date` and `period_start` need `YYYY-MM-DD`; `period_end` is empty or a date on or after `period_start`; `charge_type`, `status` and `currency` take known values; `billed_cost` is empty exactly when `status` is `unknown`; `evidence` is never empty; `project` is a key in `projects.yaml` or `unassigned`. |
| `questions.md` problem | Each question is `- **Q<n> (YYYY-MM-DD) <title>.** text`, under `## Open` or `## Answered`. Ids are unique across both sections. An answered one carries `**Answered YYYY-MM-DD:**`. An `Answer:` line under an Open question is fine; it means answered, not yet moved. |
| `missing top-level key` or `unsupported YAML` | The YAML files use a small subset (block maps, lists, flow maps, quoted strings, `>-`). Rewrite the named line in that style. |
| a `ledger/actions.csv` message | The header is the 12 columns under "Import GitHub Actions usage". Dates are `YYYY-MM-DD`, and one row sits inside one month and one ISO week. `visibility` is `public` or `private`, `included` is `yes` or `no`, `jobs` and `minutes` are whole numbers. `gross_usd` is a non-negative decimal, empty only for an `unpriced:` runner. `evidence` is `gh-actions:YYYY-Www:fetched-YYYY-MM-DD` and names the week of `period_start`. A period, repo, workflow and runner appear once. A booked row is never rewritten. |
| a `budgets.yaml` `actions_included` message | `usd` is a dollar amount above 0 and under 1,000,000,000, in whole cents, like `api_equivalent_cap.usd`. |
| a `ledger/runs.csv` message | The header is the 17 columns under "Book agent runs"; `sealed_date` is a date; `source` is a repo name; `run_id` is an agent-ledger run id; a `run` row has non-negative amounts and whole-number counts, and a source and run id appear in one `run` row only; an `adjustment` row follows its run's row, sets `actual_usd` (and optionally `actual_tokens`) and leaves the other run columns empty. |

## Append rows

```sh
uv run --python 3.12 <skill dir>/scripts/books.py append BOOKS_DIR ROWS_CSV
```

`ROWS_CSV` has a header with any of the 13 ledger columns in any order, and at least `evidence`. With `--book runs` it takes `ledger/runs.csv`'s columns instead and appends there, for an `adjustment` row (see "Book agent runs"). With `--book actions` it takes `ledger/actions.csv`'s columns, and a row repeats an earlier one when its `period_start`, `repo`, `workflow` and `runner` match (a week's rows share one `evidence`). A column you leave out stays empty; nothing is filled in for you. An unknown column is an error (exit 2).

A row whose `evidence` is already in the ledger, or repeats an earlier row in `ROWS_CSV`, is skipped. Before writing, the whole check runs on the ledger as it would be after the append. If the books already had a problem, or the new rows add one, it prints the problems and `refused, ledger unchanged` (exit 1) and the file is byte-identical. Otherwise it writes atomically and prints `added N, skipped M (evidence already in the ledger)`. With nothing to add it does not touch the file.

## Summarize a month

```sh
uv run --python 3.12 <skill dir>/scripts/books.py summary BOOKS_DIR --month YYYY-MM [--as-of YYYY-MM-DD] [--json]
```

It runs the checks first and prints the problems (exit 1) instead of numbers if the books are not clean. `--as-of` defaults to today and sets the renewals window, so briefs and tests are repeatable. Text output has sections in this order: Cash, Envelope, Monthly equivalent, Renewals, Unknown amounts, API-equivalent, Agent runs, GitHub Actions.

Rules behind the numbers:
- **Cash** is the `verified` rows with a `charge_date` in the month, adjustments included. `usage-equivalent` rows never count. A yearly charge is cash in its month only.
- **Monthly equivalent** is the run-rate: each subscription whose period covers the month, at `billed_cost` divided by `round(days / 30.4375)` months. The latest row per provider and service counts, so a plan renewed mid-month is not doubled. `lines` lists only the multi-month ones (a $100 yearly plan shows as $8.33).
- **Envelope** compares cash with `budgets.yaml`. `over_warning` means past `envelope_warning_pct`; exactly at it is not over. `null` when no envelope is set.
- **Renewals** are `renewals.yaml` entries due 0 to 30 days after `--as-of`. Entries without a date go to `renewals_undated`.
- **Unknown** lists every `unknown` row in the whole ledger, with its line number, until it is resolved.
- **API-equivalent** sums `api_equivalent_cost` for the month and is never added to cash. `claude_code_latest_week` is the newest week of `claude-code` rows anywhere in the ledger, so a brief can say how old the Claude Code numbers are.
- **Runs** lists the `ledger/runs.csv` runs whose `sealed_date` is in the month, each actual with every adjustment for that run applied. `actual_total` adds their actuals; `compared` adds estimate and actual over only the runs that have both. Runs are never added to cash or to API-equivalent: the weekly Claude Code rows already price the same sessions.
- **Actions** reports the `ledger/actions.csv` rows whose period starts in the month. Gross is what GitHub meters at list rates, never cash and never added to it. `included.used` adds only the rows that draw on the plan's included usage: hosted runners in private repos. Public repos and self-hosted runners stay out of the share. `included` needs `actions_included: {usd, basis}` in `budgets.yaml`. The daily rate is `used` over `covered_days`, the days the month's rows cover, and `projected` is `used` plus that rate for each day left after `through`. `runs_out_on` is `through` plus the whole days the rate needs to spend what is left, or `null` when that day falls after the month ends. `partial_month` is true when the rows do not run unbroken from the 1st to `through`, so a projection from a gap is read with care. `null` when the book has no rows.

`--json` money values are strings with two decimals (exact, no floats). Other skills read these keys:

```
month, as_of, currency
cash: total, by_provider{}, by_project{}, rows
envelope: usd, status, spent, pct, warning_pct, over_warning, over_envelope   (or null)
monthly_equivalent: total, lines[{provider, service, billed_cost, period_start, period_end, months, monthly}]
renewals[{vendor, plan, amount_usd, cadence, next, days}]
renewals_undated[{vendor, plan}]
unknown[{line, charge_date, provider, service, evidence}]
api_equivalent: total, by_project{}, claude_code_latest_week   (e.g. "2026-W43", or null)
runs: count, actual_total, compared{runs, estimate, actual},
      rows[{source, run_id, sealed_date, tier, estimate_usd, actual_usd, estimate_tokens, actual_tokens,
            spend_entries, estimated_entries, adjustments, line}]   (missing figures are null)
actions: latest_week, through, covered_days, partial_month,
         minutes{total, included, public, self_hosted}, gross{total, included}, unpriced_minutes,
         included{usd, used, pct, projected, projected_pct, used_up, on_course_to_run_out, runs_out_on},
         by_repo[{repo, visibility, minutes, gross}], by_workflow[{repo, workflow, runner, minutes, gross}]
         (the whole key is null with no rows; `included` is null with no actions_included or no rows in the month;
         latest_week and through are text like "2026-W51" and a date; by_workflow gross is null for an unpriced runner)
```

## Forecast from drivers

```sh
uv run --python 3.12 <skill dir>/scripts/books.py forecast BOOKS_DIR [--month YYYY-MM] [--as-of YYYY-MM-DD] [--runs TIER=PER_WEEK ...] [--ranges [--seed N]] [--json]
```

Answers "what does adding two tier 3 runs a week cost?" from drivers. It runs the same checks as `summary` first. `--as-of` defaults to today and `--month` to the month of `--as-of`. Output has two parts that are never summed, and no key or line adds them:
- **Cash** is stage 1: the month's `monthly_equivalent` and the renewals due, computed as `summary` does. Agent runs add cash only through billed spend entries (`spend_entries` minus `estimated_entries` over the runs sealed in the month); `billed_entries` says how many it found.
- **API-equivalent**, one line per tier 1 to 3: observed runs a week (runs of the tier whose `sealed_date` is in the 28 days ending at `--as-of`, divided by 4), the asked rate, the median adjusted actual per run over every run of the tier, and `monthly` = asked rate x median x 52 / 12. A tier with no priced runs prints `no runs to price tier N` and has `null` figures.
- `--runs TIER=PER_WEEK` adds that many runs a week to the tier's observed rate (`--runs 3=2` is two more tier 3 runs a week). The output shows the observed and asked rates side by side. One flag per tier.
- `--ranges` adds stage 3, still API-equivalent. A tier with 10 or more priced runs gets a P50 and a P90 per month from 10,000 draws. Each draw takes the asked rate times 52 / 12 as runs a month (the fraction is the chance of one more run), and picks that many actuals at random, with replacement, from the tier's priced runs. P50 and P90 are the 5,000th and 9,000th of the sorted draws. A sum of runs centres on the mean actual, so P50 sits above the point `monthly` figure when a few runs cost far more than the median. The tier also gets one run's P90: the nearest-rank 90th percentile of its priced actuals (the 9th of 10 runs), printed with its rank. A tier under 10 priced runs gets no range and keeps its point figure. `--seed N` fixes the draws (0 by default), so the same books and seed give the same figures. A tier asked for more than 1,000 runs a month exits 2 with `--ranges` and says so; without `--ranges` it still prints the point figure.
- With `--ranges` and an `api_equivalent_cap` in `budgets.yaml`, the output adds the chance a month's API-equivalent total passes the cap: the share of draws whose sum over the tiers with a range, plus the point figures of the tiers without one, is above `api_equivalent_cap.usd`. Tiers are drawn independently. Without the key, or when no tier has a range, it prints no chance figure and says why.

`--json` money values are strings with two decimals; rates are plain decimals. Keys:

```
month, as_of, currency, window_days
cash: monthly_equivalent, renewals[{vendor, plan, amount_usd, cadence, next, days}], runs_sealed_in_month, billed_entries
api_equivalent: tiers[{tier, runs_in_window, observed_per_week, extra_per_week, asked_per_week,
                       runs_priced, median_actual, monthly}]   (median_actual and monthly are null with no priced runs)
With --ranges, each tier also has
  range: {p50, p90, per_run_p90, per_run_p90_rank}   (null under 10 priced runs)
and api_equivalent has
  ranges: {draws, seed, min_runs, point_added_usd, cap: null | {usd, status, chance_over_pct}}
  (chance_over_pct is a percentage with one decimal, null when no tier has a range)
```

`api_equivalent_cap` in `budgets.yaml` is optional. When present, `check` wants `usd` above 0 and under 1,000,000,000 in whole cents, `status` `proposed` or `confirmed`, a `proposed_on` date, a non-empty `basis`, and `confirmed_on` as a date if it is there.

## Price Claude Code usage

```sh
uv run --python 3.12 <skill dir>/scripts/books.py claude-code BOOKS_DIR --since YYYY-MM-DD [--until YYYY-MM-DD] [--logs DIR] [--dry-run] [--json]
```

Runs only on the machine that holds the Claude Code session logs (`~/.claude/projects`, read recursively), so never in the scheduled cloud run. Python 3.10 or later, standard library only, run through uv. Run `--dry-run` first.

- It reads token counts, model, timestamp and working directory from assistant lines and nothing else. No prompt, message or tool text is read, printed or stored.
- Whole ISO weeks only (Monday to Sunday, UTC). `--since` rounds down to its Monday. A week is written only once its Sunday is before `--until` (today in UTC by default), so a week is never partial. Run on a Sunday, the newest week is the one that ended a week earlier.
- A week that already has any `claude-code` row is skipped, so a later `paths:` change never counts a week twice under new project names. To re-split a recorded week, add `adjustment` rows.
- One `usage-equivalent` row per project per week: `billed_cost` 0, `api_equivalent_cost` priced from `scripts/pricing.json`, evidence `claude-code:2026-W43:project`. Rows go through the same path as `append`, so a rerun adds nothing and the full check runs first.
- A session's working directory maps to the project whose `paths:` entry (in `projects.yaml`, `~` allowed) is its longest directory prefix; no match is `unassigned`. Add `paths: [~/code/x]` to a project to claim its sessions.
- A model missing from `pricing.json` is never guessed. The output lists its tokens as unpriced and leaves its cost out of every total. Add it to the table with the price from the source URL.
- The output states the weeks, messages counted after dedupe, duplicates dropped, unpriced models, message speeds and the pricing date. Fast-mode messages get a model's `fast_multiplier` when the table has one; otherwise they are priced at standard rates and counted.
- `pricing.json` carries its `source` and `as_of`. `check` warns when `as_of` is more than 90 days old. Refresh the table from the source, then update `as_of`.

## Read Vercel billing

```sh
vercel api /v1/billing/charges ... > focus.jsonl     # FOCUS v1.3, one JSON object per line
uv run --python 3.12 <skill dir>/scripts/books.py vercel BOOKS_DIR FOCUS_JSONL [--through YYYY-MM-DD] [--dry-run] [--json]
```

Run `--dry-run` first. Standard library only; Python 3.10 or later, through uv.

- Each FOCUS row is one Pacific day. Its day is the UTC date of the midpoint of `ChargePeriodStart` and `ChargePeriodEnd`. Weeks are ISO weeks (Monday to Sunday). `books.py vercel --week MONDAY [--json]` prints the week's UTC start and end and each end's offset; it reads no books and exits 2 for a date that is not a Monday.
- A week is written only when all three hold. The input covers it (its Monday is not before the input's first day, its Sunday not after the last). It is closed: its Sunday plus one day is before `--through` (today in UTC by default), because Sunday Pacific ends on the next Monday in UTC. And it is complete: Vercel sends one row per series per day, even at $0, where a series is a (`ServiceName`, `SkuId`, `RegionId`, `Tags`) combination (the real file has 815 of them over 75 services, and a missing field counts as empty). Every series seen anywhere in the input must have a row on each of the week's 7 days. A project that first appears mid-file therefore leaves the earlier weeks incomplete unless Vercel zero-fills it, which it does today. A closed week the input only partly covers (it starts or stops mid-week) is incomplete too, so fetch from a Monday. An input with no JSON rows, or only `Purchase` rows, is an error, since the fetch usually failed.
- An in-range, closed week that is not complete is not written. The report lists it as `incomplete_weeks`, and the command exits 1 after writing the complete weeks. This is how a truncated or failed fetch shows up, so the weekly run must check the exit status and refetch. The rule cannot see a file cut exactly at a service boundary: the lost services leave no row to miss, and the weeks look complete. Exit status 0 does not prove the fetch was whole.
- `Purchase` rows (the plan fee) are skipped and counted; the Pro fee comes from Gmail receipts.
- Cost is summed exactly per (week, project) from the raw JSON text (never as floats), then rounded half-up to the cent. The project is the one in `projects.yaml` whose `resources:` lists `vercel:<ProjectName>` (a name under two projects is an error). Rows with no `ProjectName` go to `shared`; a name that is not listed goes to `unassigned` and the report names it, so you can add it to `projects.yaml` as `proposed`.
- One row per project whose week rounds to $0.01 or more (service "Vercel usage"). If none does, one $0.00 row with service "usage read" and project `shared`, so the books show the week was read. A project whose week is not zero but rounds to under $0.01 is listed in the report (`below_one_cent`, with its exact cost), not booked. A week total of -$0.01 or less (a credit) is booked as `usage` with a negative `billed_cost`; the books check allows it.
- Rows are `usage`, `verified`, source `vercel-focus`, evidence `vercel-focus:2026-W44:project`. They go through the same path as `append`, so the full check runs first. A week that already has any `vercel-focus` row is skipped whole: a rerun adds nothing, and a late change never splits a recorded week. To correct one, add `adjustment` rows.
- Only dates, service, project key, cost and currency are kept. Team, project and account ids are never written or printed. Non-USD input is an error naming the line.

## Import GitHub Actions usage

GitHub's billing usage API answers 404 to the weekly job's access, and a run's timing endpoint reports zero billable time. So the source is the per-job timing of every run, read with the `gh` CLI. Two commands: one reads, one books. The weekly Mac job runs both (see its section below); run them by hand for a first import or a week it could not book.

```sh
uv run --python 3.12 <skill dir>/scripts/books.py actions-fetch --since MONDAY --out FILE [--until MONDAY] [--owner LOGIN] [--gh PATH]
uv run --python 3.12 <skill dir>/scripts/books.py actions BOOKS_DIR FILE [--through YYYY-MM-DD] [--dry-run] [--json]
```

Run `--dry-run` first. Standard library only; Python 3.10 or later, through uv.

`actions-fetch` reads no books and needs a `gh` that is logged in. It probes `users/OWNER/settings/billing/usage` and records only whether that worked (`ok` or its HTTP status). It then lists the repos `user/repos?affiliation=owner` returns and, for each, the runs created from seven days before `--since` to the day before `--until`, and every job of every attempt of each run. `--since` and `--until` are Mondays, and `--until` is the Monday of the current UTC week by default. The output is JSONL (a `fetch` line, then `repo`, `run` and `job` lines, then an `end` line with the counts), written whole to a temp file and renamed, so a failure leaves no file. Any `gh` call that fails fails the fetch (exit 2), because a repo that answers 404 cannot be told from a repo with Actions off. Pages are read 100 at a time. A runs search stops at 1,000 results: a repo that reports 1,000 or more is read one day at a time, and a single day of 1,000 fails the fetch. A run last updated before `--since` is not opened. The seven-day lead catches reruns of older runs; a rerun of a run more than seven days old is missed.

`actions` runs the books checks first, then validates the file. A file with no `fetch` line first or no `end` line last, or whose run, repo or end counts do not match its lines, exits 2 and books nothing. It writes only closed weeks and sorts each into one of three states:
- Recorded: the book already holds a `gh-actions:` row for the week. The week is skipped whole, so a rerun adds nothing and a late job never splits a week. This is tested first.
- Incomplete: a runner took a job in the week and the job's status is not `completed`. The week is not written and the command exits 1 after writing the others, so the weekly run notices and refetches.
- Closed and complete: written. Closed means `--through` (today in UTC by default) is the next Monday or later. Days are UTC days, so no extra day is needed.

A booked row is never changed, and the book has no adjustment row. `books.py append BOOKS_DIR ROWS_CSV --book actions` adds a row a recorded week is missing, such as a late rerun; a row whose period, repo, workflow and runner are already booked is skipped.

Rules behind the numbers:
- A job counts `ceil(seconds / 60)` whole minutes, as GitHub rounds. It counts 0 when it was skipped, has no start or end time, or no runner was assigned. It belongs to the UTC date of its start. Every attempt counts.
- Weeks are ISO weeks. A week that crosses the 1st is two segments, one per month, and each gets rows. A segment with no minutes gets one `usage read` row (repo `-`, public, 0 minutes), so the week reads as recorded.
- One row per segment, repo, workflow and runner. `workflow` is the run's workflow path. `runner` is a rate SKU when the job's labels name exactly one SKU in `scripts/actions-rates.json`; `self-hosted:<other labels>` when `self-hosted` is a label; otherwise `unpriced:<labels>`. A label is never guessed: an unpriced runner has minutes and an empty `gross_usd`, and the report lists it. Add the label to `actions-rates.json` to price it.
- `gross_usd` is minutes times the SKU rate as an exact decimal, never rounded per row (0 for self-hosted). It is what GitHub would meter at list rates. For a public repo that is not a charge: standard hosted runners are free there, so those rows are `included` `no` and are covered at 100%. `included` is `yes` only for hosted runners in private repos, the usage that draws on the plan's included amount. Self-hosted runners are free and use none.
- `actions-rates.json` carries `source` and `as_of`. Refresh the rates from the source when GitHub changes them. The report states the date.
- Rows are `source` `gh-actions-jobs`, evidence `gh-actions:2026-W51:fetched-2026-12-21`. They go through the same path as `append`, so the full check runs first. No run or job id is written to the book, and the fetch file that holds them stays outside it.
- The report names the source line (`per-job timing (billing usage API: HTTP 404)`, from the fetch's first line), the weeks covered, recorded and incomplete, the jobs counted, unpriced runners with their minutes, and the rows added and skipped. `--dry-run` also prints the rows.

Put the plan's included amount in `budgets.yaml` as `actions_included: {usd: 3, basis: "..."}` to get the share and the run-out date in `summary`.

## Check a brief

`books.py brief-check BRIEF [--books BOOKS_DIR]` fails on a number not in the brief's embedded summary (also any pasted `forecast --json` block, a fenced block with `month`, `as_of` and `api_equivalent`; with `--books`, also the ledger's cost columns and the latest earlier brief's summary) and on more than five decisions. A forecast block never stands in for the summary.

## Book agent runs

```sh
uv run --python 3.12 <skill dir>/scripts/books.py runs BOOKS_DIR REPO_DIR [--run RUN_ID ...] [--source NAME] [--ledger PATH] [--dry-run] [--json]
```

Reads the [agent-ledger](https://github.com/lyddonb/agent-ledger) runs in `REPO_DIR/.audit/` and books one row per sealed run in `ledger/runs.csv`: what the run's charter estimated beside what its `spend` entries recorded, linked by run id. Run `--dry-run` first. It needs the `ledger` CLI (`--ledger` names another path).

- Columns, in order: `sealed_date, source, run_id, row_type, tier, staffing, estimate_usd, estimate_tokens, estimate_wall_clock, budget_usd, budget_tokens, actual_usd, actual_tokens, actual_wall_s, spend_entries, estimated_entries, evidence`. `row_type` is `run` or `adjustment`.
- It runs `ledger verify --root REPO_DIR` first. If that fails, it prints the last lines of verify's output and `refused: ...`, books nothing and exits 1. A broken chain anywhere in the repo stops the whole import.
- A run is booked only when it is sealed: its last entry is a `seal` and `.audit/INDEX.jsonl` lists it. An open run is listed as `refused ... not sealed` and booked on a later import. Naming an unsealed run with `--run` exits 1.
- **Estimate** comes from the charter front matter (`charter.md`): `estimate.usd`, `estimate.tokens`, `estimate.wall_clock`, `budget.usd`, `budget.tokens`, `tier` and `staffing`. A run with no charter has empty estimate cells; nothing is guessed.
- **Actual** adds the run's `spend` entries the way `ledger spend` does: each entry is spend since the previous one, and an entry without a whole, non-negative `usd_micros` is left out and named by seq in the report. Micros become dollars rounded half up to the cent. `actual_tokens` and `actual_wall_s` add `tokens` and `wall_s` where present. `spend_entries` counts every spend entry and `estimated_entries` those with `estimate: true`, so a reader can see that the actual is itself an estimate.
- A sealed run with no spend entry and no charter estimate is counted under `no_spend` and not booked.
- Evidence is `ledger-run:<source>:<run id>`. `source` is the name of `REPO_DIR`'s `origin` remote (or its folder name); `--source` overrides it. A run already in the book is skipped, so a rerun adds nothing. Rows go through the same path as `append`, so the full check runs first.
- A sealed run takes no new entries, so a wrong figure is corrected in the books: append an `adjustment` row with `books.py append BOOKS_DIR ROWS_CSV --book runs`. It names the `source` and `run_id`, a `sealed_date` (the day of the correction), `actual_usd` as the change (negative lowers it), optionally `actual_tokens`, and evidence saying why. Summary applies it to the run's actual.

## How far past estimates were

```sh
uv run --python 3.12 <skill dir>/scripts/books.py history BOOKS_DIR --tier N [--roles ROLES] [--json]
```

Compares estimate with actual over the runs in `ledger/runs.csv` that have a tier, an estimate and an actual, each actual with its adjustments applied. Ratio is actual divided by estimate, and money is API-equivalent. `--tier` is 1, 2 or 3. It prints one line per run (oldest first), then `Past tier N runs cost X times their estimate, from A to B, over N runs` the median actual per run, and `typical $T, high $H`: the high figure is the typical figure times the highest ratio. The typical figure is the median actual unless `--typical USD` gives one.

- `--roles judgment,code,reviewers` narrows to runs whose staffing has exactly that role set (the first word of each `;`-separated part of `staffing`, ignoring order). It narrows only when five or more runs match. Otherwise it keeps the whole tier and the first line says it fell back and why.
- With fewer than five comparable runs it prints `history: N runs, too few to calibrate` and exits 0. Nothing is guessed.
- `--json` keys: `tier`, `roles`, `scope` (`tier` or `roles`), `fallback`, `count`, `enough`, `median_ratio`, `lowest_ratio`, `highest_ratio`, `median_actual_usd`, `typical_usd`, `high_usd`, `runs` (each with `run_id`, `sealed_date`, `estimate_usd`, `actual_usd`, `ratio`). Money and ratios are strings with two decimals.
- `estimate-run` calls it to calibrate the high figure.

## Weekly Mac job for Claude Code usage, Vercel billing and GitHub Actions usage

The scheduled cloud brief can't read the Mac's logs, the Vercel CLI is logged in only on the Mac, and only the Mac's `gh` login reads every repo's Actions runs. So `scripts/weekly-claude-code.sh` runs `claude-code`, `vercel`, `actions-fetch` and `actions` there and hands the rows to the weekly brief PR:

```sh
<skill dir>/scripts/weekly-claude-code.sh --repo OWNER/BOOKS [--quality-repo OWNER/QUALITY] [--agentfiles-lock FILE] [--dry-run]
```

1. It clones the books into a temp directory, so your working copy is never touched.
2. If a PR from a `cfo/brief-` or `claude/cfo-brief-` branch is open, it adds a commit to the oldest one's branch. Otherwise it uses `cfo/brief-<next Sunday>` (the Sunday after, if today's brief is already on `main`): it builds on that branch if it exists unmerged, else creates it from `main`, and opens the PR. The cloud run adds its commit to an open brief PR, so the week still ends in one PR. Dates are America/Denver (`CFO_TZ`).
3. It prices whole weeks from the first Monday at least two days inside Claude Code's log retention (`cleanupPeriodDays` in `~/.claude/settings.json`, default 30; it refuses a value under 9). Older logs may be partly deleted, and a partial week would be written as a verified total. A value set only in managed or local settings is not read.
4. It imports last week's Vercel billing. The week is the latest Monday-to-Monday week whose Sunday ended more than a day ago in UTC, so `vercel` books it as closed; the bounds are `vercel --week` of the week's Monday. It runs `vercel api '/v1/billing/charges?from=...&to=...&teamId=...' --method GET` into its temp directory, with the team from `vercel teams ls` (the only team, or the current one of several), then `vercel` on the books. A missing or logged-out `vercel` CLI skips this part and logs it. A failed fetch imports nothing, and an exit 1 from `vercel` (an incomplete week) books nothing; either fails the job after the Claude Code rows are pushed, so the week is refetched, never booked by hand. Team and project ids stay in the temp directory; failure output is shown with ids redacted. A missed week is not caught up: the cloud brief names it, and you import it by hand.
5. It imports GitHub Actions usage for every closed week the books lack. Once the branch is picked, it reads `actions.latest_week` from `summary --json` on that branch and runs `actions-fetch --since` the Monday after it (the last closed week when the book is empty) `--until` the Monday of the current UTC week, into its temp directory, then `actions` on the books. A missed week is caught up on the next run, and a book already through the last closed week is not fetched again. A failed fetch imports nothing. An exit 1 from `actions` (a job still running in a closed week) books nothing: the job takes the complete weeks `actions` wrote back out, so the next fetch starts at the same week and no week is skipped. Either fails the job after the other rows are pushed. The fetch file holds run ids and repo names and stays in the temp directory. The log gets counts, dates and week names, and failure output is shown with every path redacted. One `gh` call per run makes this the slow step: minutes for a week.
6. It commits only `ledger/charges.csv` and `ledger/actions.csv`, runs `check --base origin/main` first, and never pushes to `main`, merges or force-pushes. Nothing new means no commit and no PR. If the push is rejected because the cloud run pushed first, it refetches and retries once. Pushes authenticate through `gh`.
7. With `--quality-repo` (default: the GitHub remote of the checkout in `QUALITY_BOOKS`; with neither, this step is skipped and the job runs as before), a second pass runs after the cfo rows are pushed. It clones the quality books and picks a `quality/brief-` branch by the same rule as step 2 (an open PR's branch from this repo, else an unmerged `quality/brief-<Sunday>`, else a new one from `main`). It then runs bstack's `quality.py book-skills` (`QUALITY_PY` overrides the path; without bstack installed the pass is skipped) to book one row per skill invocation in the Claude Code and Cursor transcripts for each closed ISO week, from the same start date as step 3. The quality books must already hold `books/skill-uses.csv` (header only is fine); without it the pass logs that and stops. Skill versions come from `--agentfiles-lock FILE`, which defaults to `AGENTFILES_LOCK`, else `$AGENTFILES_HOME/agentfiles.lock`; with none, versions stay empty. `--install` writes the path into the launch agent, because the agent's environment has neither variable. It commits only that file as "Skill uses for <weeks>", runs the quality `check --base origin/main` first, pushes and opens a "Quality brief <date>: skill uses (brief pending)" PR when none was open, and a rerun books nothing new. Its log lines hold counts and week names, never a skill or project name. A failure in this pass never holds back the cfo rows: the job fails at the end, naming it alongside any Vercel or Actions problem. `--dry-run` runs `book-skills --dry-run` and pushes nothing.
8. A failure exits non-zero and shows one macOS notification.

Install it once; the agent starts the job every hour, and the job (`--scheduled`) does work only from Sunday 06:00 to Monday 23:59 local time, until one run of that window finishes without a failure:

```sh
<skill dir>/scripts/weekly-claude-code.sh --install     # carries --quality-repo and --agentfiles-lock when given or defaulted; also: --status, --run-now, --uninstall
```

`--install` checks that `git`, `gh` (logged in) and `uv` are reachable (`vercel` is optional; log it in with `vercel login`), writes the launch agent, loads it, and raises Claude Code's `cleanupPeriodDays` to 120 if it is lower (the old settings file is kept as `settings.json.bak`). Rerun it after moving agent-kit. The books repo comes from the GitHub remote of the checkout in `CFO_BOOKS`; pass `--repo OWNER/NAME` instead when `CFO_BOOKS` isn't set. A books repo can wrap these in a Makefile (`make install`, `make status`, `make run`, `make uninstall`).

The job trusts nothing a books repo holds. Its git runs with your own and the system's git configuration off (no hooks, no filters, no fsmonitor), and uv runs with `--no-config` from a folder outside the clones, so a file committed to the books cannot configure either tool. It clones and pushes over https with `gh`'s login, and its commits are authored by `agent-kit cfo weekly job`, not by you. A commit that holds any file but `ledger/charges.csv` and `ledger/actions.csv` (or `books/skill-uses.csv` in the skill-use pass) fails the run and is not pushed.

A Mac that is asleep on Sunday morning runs the job at its first full wake, or in a dark wake (no display) once it has lasted 15 minutes. A brief dark wake, one the Mac entered less than 15 minutes ago (`sysctl kern.waketime`) and may leave mid-run, is skipped with one log line, and the next hour tries again. A failed run is retried every hour until Monday night, then the window closes; a Mac that is off the whole window skips the week, and the Claude Code and skill-use passes pick it up on the next run while their logs are still kept, and so does the Actions import (the Vercel week is not caught up). The finished window's Sunday date is kept in `~/Library/Application Support/agent-kit/cfo-claude-code.done` (`CFO_STATE_DIR` moves it); delete the file to rerun a finished week. The log is `~/Library/Logs/cfo-claude-code.log` (a few lines a week, never rotated).
