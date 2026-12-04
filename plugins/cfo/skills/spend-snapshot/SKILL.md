---
name: spend-snapshot
description: Answer "what am I spending" on AI, cloud and developer tools, by provider and by project, with month-to-date spend against the budget, renewals coming up, and anything unknown. Reads the private books plus receipts and billing data from connected tools. Use for "what am I spending", "how much do my AI tools cost", "am I over budget", "spend snapshot", or before deciding on a new tool or plan.
license: MIT
metadata:
  author: lyddonb
  version: "0.1.0"
---

# Spend snapshot

Give the user an accurate picture of their spending in under a minute of reading, with every number traced to its evidence.

<!-- BEGIN GENERATED: snippet:books-pointer (tools/kitgen.py; edit plugins/cfo/snippets/books-pointer.md) -->
**The books.** Before anything else, read the `cfo-books` skill's `SKILL.md` (the sibling `cfo-books` folder in this plugin). It says where the books are, what each file holds, how to run `books.py`, and the rules that always apply. Two of those rules matter most here: never pay, cancel, downgrade, delete or contact a vendor, only propose it; and take every number from `books.py summary`, never from your own arithmetic.
<!-- END GENERATED: snippet:books-pointer -->

## Steps

1. **Read the books.** Load the ledger, budgets, renewals and open questions.
2. **Top up from live sources** for anything newer than the last ledger row, using what this session can reach:
   - Email receipts and invoices (search by vendor billing senders; read the amount from the body).
   - Provider tools that are connected or installed: the Vercel connector or CLI (projects, billing charges), `gcloud` and `bq` (billing export), the AWS CLI (Cost Explorer), and an Anthropic Admin API key if the user has a Console organization.
   - Files in `inbox/`.
   Put new rows, each with its evidence, in a scratch CSV and add them with `books.py append BOOKS_DIR scratch.csv`. If you can't write to the books in this session, list the rows you would add and say the numbers below exclude them.
3. **Get the numbers** from `books.py summary BOOKS_DIR --month <current month> --json`: this month's cash to date, the run-rate (`monthly_equivalent`), spend per project (`cash.by_project`), the share of the envelope used, and renewals in the next 30 days. Do no arithmetic of your own. If summary prints problems instead of numbers, fix them or report them.
4. **Flag**: unknown amounts, unassigned charges, metered lines seen for the first time, and vendor notices about price or terms changes.
5. **Price a change** when the user asks "what would X cost" (for example "two more tier 3 runs a week"): run `books.py forecast BOOKS_DIR --runs TIER=PER_WEEK --json` with the matching `--runs` flags (one per tier, runs per week added to the observed rate) and quote its lines. Give the cash line and each tier's API-equivalent line separately and never add them. Quote `no runs to price tier N` as it prints instead of guessing a figure.

## Reply

- One headline sentence: month-to-date against the envelope, and the run-rate.
- A table by provider (plan, cadence, monthly equivalent, evidence), then a short table by project.
- Renewals in the next 30 days.
- Unknowns and flags, each with a best guess and the question that would settle it.

Every number in the reply is quoted exactly from summary output. Label every number `verified` (from a receipt or API), `estimated` (with how), or `unknown`. Never present a guess as a total.
