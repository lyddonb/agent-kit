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

<!-- BEGIN GENERATED: snippet:books-pointer (tools/kitgen.py; edit plugins/cfo/snippets/books-pointer.md) -->
**The books.** Before anything else, read the `cfo-books` skill's `SKILL.md` (the sibling `cfo-books` folder in this plugin). It says where the books are, what each file holds, how to run `books.py`, and the rules that always apply. Two of those rules matter most here: never pay, cancel, downgrade, delete or contact a vendor, only propose it; and take every number from `books.py summary`, never from your own arithmetic.
<!-- END GENERATED: snippet:books-pointer -->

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
