# Proposals

A proposal gives the owner three ways to handle one ranked risk and recommends one. It is a file the script checks, so every number the brief shows about it comes from `arch.py summary --json`. You write the file. The script works out the headroom, whether each option fits it, and the text the brief shows.

## Before you write one

- Propose only for a risk in state `open`, highest tier first. At most three risks are proposed in one ISO week.
- Stay in the lane the books' `AGENTS.md` gives this role. A fix that belongs to another role is handed over as a question that names the risk, not as a proposal.
- Price each option with the `estimate-run` skill. Cash is what leaves the account. API-equivalent dollars are the agent work at list prices, shown and not judged. Use `null` for a figure you cannot price, never a guess dressed as zero.
- Name a quality effect only by a key that exists in `inputs/quality.json`. With no staged file, or no key that fits, leave `quality` empty.
- Cite only what you read in this run: a file and line, a `summary` key, or a note by its path. With nothing to cite, the source says so.

## The file

`BOOKS/proposals/Q26.json`, named for the question in `questions.md` that asks the owner to choose:

```json
{
  "version": 1,
  "risk": "A7",
  "question": "Q26",
  "date": "2026-01-04",
  "options": [
    {
      "kind": "conservative",
      "what": "Restart the job and add a log line for each run.",
      "cost": {"cash_once_usd": "0.00", "cash_monthly_usd": "0.00", "api_equivalent_usd": "3.00", "label": "guess", "basis": "One small change, no past run to compare."},
      "quality": [{"key": "/repos/alpha/ci_wall_ms", "effect": "No change expected.", "label": "inferred"}],
      "undo": {"possible": true, "how": "Revert the pull request."},
      "blast_radius": {"text": "The one job.", "label": "measured"},
      "sources": ["observations.csv, liveness row for the job"],
      "entry": {
        "title": "The nightly job logs every run",
        "what": "...", "where": "...", "depends_on": "nothing", "playbook": "Bug fix",
        "done_when": "...", "prioritize_when": "now"
      }
    }
  ],
  "recommendation": {"option": "recommended", "reason": "It removes the cause.", "label": "inferred", "decision": null}
}
```

The example shows one option. A real file has exactly three, in the order `conservative`, `recommended`, `bold`.

| Field | Rule |
|---|---|
| `label` | `measured` (you ran something and read the value), `inferred` or `guess` |
| Money | A string like `"12.00"`, or `null` when it cannot be priced |
| `key` | A JSON pointer into `inputs/quality.json` that ends at a single value |
| `undo` | `possible` false means a one-way door. `how` then says what it would take to live with it |
| `recommendation.option` | One of the three kinds; it need not be `recommended` |
| `recommendation.decision` | Needed when the option you recommend cannot be undone: the question id of an existing `decisions/Q<n>.md` in which the owner allowed it, not this proposal's own question |
| `entry` | The roadmap entry this option becomes if the owner picks it, so each option has its own. The owning repo may be public, so write it with no private name, path or figure. A `title` may not end in a dash and `done`, which the roadmap reader takes as finished work, or start like `step 2.`, which it takes as part of the id |

A proposal on `main` is never edited. A changed mind is a new question and a new file.

## When the owner answers

The answer names one of the three options. If it names none, leave the question open and ask.

1. `arch.py risk accept BOOKS --id A7 --question Q26 --option bold --evidence "Q26 answered YYYY-MM-DD" --base origin/main`
   It writes `decisions/Q26.md` and then adds the row. The script writes that record, so do not write or edit it; `check --base` fails if a merged one changes. `--option` is required when `proposals/Q26.json` offers options for the risk, and refused when it does not; either mistake exits 2. A different `decisions/Q26.md` is never overwritten (exit 1). The record holds the date, the answer and the staged CFO figures. So if a run stopped before the row was added and any of those changed since, remove that uncommitted file by hand and run again.
2. Commit the decision record with the row. `check --base` fails an `accept` row added since the base whose question has a proposal, unless the record names the same risk and an option.
3. In a session the owner starts, in a new branch from the owning repo's up-to-date default branch, run `arch.py roadmap-entry BOOKS --id A7 --roadmap PATH/ROADMAP.md --base origin/main`. Add several accepted risks for one repo in the same branch: the next id is read from that file, so two branches would take the same one. An id written after another repo's name (`other-repo R45`) is not counted when `observations.csv` has a context-audit row for that repo; any other id is, so a number may be skipped but not reused. Add `--section TITLE` when more than one `#` heading has the risk's `## P0` to `## P3` section; the refusal lists them. `--dry-run` prints the entry and writes nothing. The command edits only that file and prints the new id. It exits 1 when the books or the roadmap's layout do not allow it, and 2 when a file cannot be used.
4. Read the entry for private names, paths and figures before a public push.
5. When the pull request is open, record it: `arch.py risk mitigate BOOKS --id A7 --evidence "R12"`, with the new roadmap id.

## What fits the headroom

The headroom is cash only and comes from the staged `inputs/cfo.json`:

- this month: the confirmed envelope minus this month's spend
- every month: the confirmed envelope minus the monthly run-rate

An option reads `yes` when its first-month cash (once plus monthly) is within the first and its monthly cash is within the second. An option that costs no cash always reads `yes`. It reads `unjudged` when a cash figure is `null` or the headroom is not known: no staged file, one whose date is outside its month, an envelope the owner has not confirmed, a missing figure, or a charge this month whose amount the CFO does not know. Spend so far leaves out renewals still due this month. Each block gives the month and date of the staged summary. When its month is not the current month, say so in the brief's **What was read** section.

## Write, check, show

Do steps 1 and 2 for one risk before you start the next: a file with no `propose` row fails `check`.

1. Add the question to `questions.md` with your recommendation as its best guess, and write the file.
2. `arch.py risk propose BOOKS --id A7 --question Q26 --base origin/main`
   If it is refused, fix the file you just wrote, or delete it when the week already has its three proposals, and take its question out again. That is the one books file you may edit or delete, and only until it is on `main`.
3. `arch.py check BOOKS --base origin/main`
4. `arch.py summary BOOKS --proposals --base origin/main` prints one block per proposal that waits for an answer. Paste each into the brief as printed. `brief-check` fails a brief that leaves one out or changes it.

Rules that compare with the staged summaries or with past files need `--base`: a new `propose` row needs its file, a new file's quality keys must be found, a file already at the base cannot change, a question is used for one proposal only, and a fourth risk proposed in one ISO week is refused. Without `--base` those are not checked, because a staged summary changes over time and an old proposal must not start to fail.
