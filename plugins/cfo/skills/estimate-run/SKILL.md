---
name: estimate-run
description: Estimate what an agent run, a charter or a whole project will cost before it starts, in both cash and API-equivalent terms, with a typical and a high figure based on past runs where the books have them. Fills a run charter's estimate and budget. Use for "what will this cost", "estimate this run", "price this charter", "is this worth running", or when writing a run charter.
license: MIT
metadata:
  author: lyddonb
  version: "0.1.0"
---

# Estimate a run

Price the work before it starts, so the budget in its charter is a number with a basis, not a guess.

<!-- BEGIN GENERATED: snippet:books (tools/kitgen.py; edit plugins/cfo/snippets/books.md) -->
**The books.** The CFO keeps its data in a private git repo, "the books", never in this skill or any public repo. Find it in this order: the `CFO_BOOKS` environment variable, then a git repo named `finances` inside the current working directory or next to it (a sibling folder), then ask the user where it is. If there are no books yet, offer to create them with this layout:

| File | Holds |
|---|---|
| `ledger/charges.csv` | One row per charge: `charge_date, period_start, period_end, provider, service, charge_type, billed_cost, currency, api_equivalent_cost, project, status, source, evidence` (FOCUS-style) |
| `ledger/runs.csv` | One row per sealed agent-ledger run, written by `books.py runs`: the charter's estimate and budget beside the run's recorded spend. API-equivalent, never cash. Created on the first import |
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

## Steps

1. **Describe the run's shape**: its rigor tier, the staffing (roles, models, how many agents), the planned calls (implementation units, review panels, arenas, swarm lanes), expected wall-clock time, and any cloud resources it will create (deployments, databases, storage).
2. **Find comparable history.** Run `books.py history BOOKS_DIR --tier N --roles <the roles you staffed, like judgment,code,reviewers>`. It reads the books' sealed runs of that tier, applies their adjustments and prints each run's estimate, actual and ratio (actual divided by estimate), then the median ratio, the lowest and highest ratio and the median actual per run. It narrows to runs with the same role set when five or more match, and says so when it falls back to the tier. If it prints `history: N runs, too few to calibrate`, say so and go to step 3. Do not read the ledgers by hand.
3. **Price from first principles** when history is thin: tokens per call times the provider's current price per token for each model (look prices up; don't rely on memory), plus cloud resources at their list prices. State every assumption.
4. **Split the two numbers.**
   - **API-equivalent cost**: the token cost at metered prices, whatever plan the user is on.
   - **Cash cost**: what actually leaves the account. On a flat subscription it's usually zero extra, unless the run would push past the plan's limits or uses metered services (API keys, cloud usage).
5. **Give a range**: a typical figure and a high figure (the high one covers retries, a scrapped design, or a longer run). With history from `books.py history`, take both figures from its `typical $T, high $H` line. The typical figure is the median actual per run; when this run differs from the past ones, price it in step 3 and rerun with `--typical <that price>` so the command scales it. Never multiply by hand. When history is too thin, the high figure is typical plus 50%.
6. **Propose limits**: dollars, tokens and wall-clock time for the charter's budget, never above the project's ceiling in the books. Set `budget.usd` at the high figure, or at one run's P90 from `books.py forecast BOOKS_DIR --ranges` when all of these hold: it prints one for the tier, you did not pass `--typical` in step 5, history did not narrow to a role set in step 2, and the P90 is at or above the typical figure. Quote the P90 line word for word. The forecast's monthly P50 and P90 cover a month of runs, never one run.

## Reply

A short table (item, assumption, API-equivalent, cash) and the typical and high totals. Then copy the history command's `Past tier N runs cost X times their estimate, from A to B, over N runs` line word for word, or its `history: N runs, too few to calibrate` line when history is thin. Then the proposed budget in the charter's front-matter format. `estimate.usd` and `budget.usd` are API-equivalent, the unit `ledger spend` records and the `spend` gate compares. Cash stays its own line in the table.

```yaml
estimate: {usd: <typical API-equivalent>, tokens: <typical>, wall_clock: <typical>, calls: {...}}
budget: {usd: <high API-equivalent>, tokens: <high>, wall_clock: <high>, max_parallel_agents: <n>}
```

Finish with one sentence on what would change the estimate most.
