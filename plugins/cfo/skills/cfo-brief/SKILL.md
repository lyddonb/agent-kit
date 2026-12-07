---
name: cfo-brief
description: The CFO's weekly routine. Collects new receipts, invoices, vendor notices and billing data into the private books, checks spend against the budget, finds waste and renewals, writes a brief, and sends it with decisions and questions for the user to approve. Proposes; never acts. Use for "CFO brief", "weekly finance review", "check my spending this week", or from a weekly scheduled task.
license: MIT
metadata:
  author: lyddonb
  version: "0.1.0"
short: "Weekly CFO routine: collect receipts, check spend against budget, find waste and renewals, write a brief."
---

# CFO brief

Do the bookkeeping so the user only makes decisions. Be proactive: anything you can't find or confirm becomes a question with your best guess, not a silent gap.

<!-- BEGIN GENERATED: snippet:books-pointer (tools/kitgen.py; edit plugins/cfo/snippets/books-pointer.md) -->
**The books.** Before anything else, read the `cfo-books` skill's `SKILL.md` (the sibling `cfo-books` folder in this plugin). It says where the books are, what each file holds, how to run `books.py`, and the rules that always apply. Two of those rules matter most here: never pay, cancel, downgrade, delete or contact a vendor, only propose it; and take every number from `books.py summary`, never from your own arithmetic.
<!-- END GENERATED: snippet:books-pointer -->

## Weekly run

1. **Collect** everything since the last brief:
   - Email: receipts, invoices, payment notices and vendor notices (pricing, terms, billing changes) from every vendor in the books, and any new vendor that looks like a software or cloud charge. Read amounts from the email body. If only an attached PDF has it, record the row as `unknown` and say so.
   - Connected providers: projects, deployments and billing charges from whatever is reachable (Vercel, Google Cloud, AWS, Anthropic, Cursor).
   - The `inbox/` folder.
2. **Record**:
   - Collect the new charges as rows in a scratch CSV outside the books (or in a git-ignored path), with the ledger columns that apply and an `evidence` on every row. Then run `books.py append BOOKS_DIR scratch.csv`. It skips rows whose evidence is already in the ledger and refuses the whole append if any check fails. If it refuses, fix the new rows, or turn the problem into a question. Never edit past rows, and never write the ledger CSV by hand.
   - Add newly discovered resources to `projects.yaml` as `proposed`, and update `renewals.yaml`.
3. **Check**, taking every number from `books.py summary BOOKS_DIR --month <current month> --json` (and the previous month's when comparing):
   - Month-to-date cash against the envelope (`envelope`); flag `over_warning`.
   - Metered lines seen for the first time, and price or terms notices.
   - Renewals in the next 30 days (`renewals`), yearly ones especially.
   - Waste: projects or resources with cost but no deploys, commits or traffic in 60 days; overlapping tools; usage growing faster than the project's activity. Each with a recommendation (keep, shrink, pause, retire), the monthly saving, and what retiring would break. Cost figures come from summary's `by_project` and `monthly_equivalent` lines.
   - Agent runs: summary's `runs` lists the governed runs sealed this month, each with its charter estimate beside its recorded spend. They are API-equivalent and never add to cash. Name a run whose actual is more than its estimate, as summary prints both.
   - Whether the envelope still fits: if summary shows `over_envelope`, or its run-rate (`monthly_equivalent.total`) is above the envelope, say so in the brief and ask whether to change the envelope. Don't propose a new figure from your own arithmetic.
4. **Write** `briefs/YYYY-MM-DD.md` from `briefs/TEMPLATE.md` in the books. If the template is missing, use these sections in this order:
   - **Headline**: one line, month-to-date cash against the envelope with its percentage, as summary prints them.
   - **Decisions**: at most five, each a yes or no with its monthly effect.
   - **Changes since last week**: compare with the figures stated in the previous brief, and list the ledger rows added this run. Don't compute new differences.
   - **Renewals**: the next 30 days.
   - **Waste**.
   - **Questions**: the open ones, each with a best guess.

   Paste the summary JSON in a fenced block at the foot. When the template has an agent-runs ranges line, fill it from `books.py forecast BOOKS_DIR --ranges --json` and paste that JSON in its own fenced block too. Then run `books.py brief-check BRIEF --books BOOKS_DIR`; it must print `ok`.
5. **Update `questions.md`.** Ids are stable: `Q7` is always Q7, and a new question takes the next unused number across Open and Answered. A question is `- **Q<n> (YYYY-MM-DD) Title.** question text with a best guess`. When the user has answered (an `Answer:` line under it, or a reply in chat), move it from `## Open` to `## Answered` in this form: `- **Q6 (2026-10-31) Title.** question text **Answered 2026-11-02:** the answer.` Never renumber and never delete a question.
6. **Check and commit.** Run `books.py check BOOKS_DIR --base origin/main` and fix every problem it prints. Then commit the books on a branch or directly, as the books' README says, with the brief's headline as the message.
7. **Send** the user a short message: the headline, up to five decisions (each a yes or no with the saving or cost), and the open questions with best guesses. Link the brief.

If the books aren't reachable in this run, still collect and check, and put the rows you would have added at the end of the message so nothing is lost.

## What needs approval

Everything that changes money or services: confirming the envelope or a project budget, retiring or downsizing anything, cancelling or changing a plan, and contacting a vendor. Ask; don't do. Record the user's answers in the books when they reply.
