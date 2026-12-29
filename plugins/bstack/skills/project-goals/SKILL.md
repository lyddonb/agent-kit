---
name: project-goals
description: Define and read how a project and each of its subsystems measure success, so an agent can tell whether a change helped without asking. Keeps goals and subsystem measures in docs/VISION.md, each with a reading anyone can repeat. Use for /project-goals, "what are our goals", "how do we measure success", "what should this subsystem optimize for", "are we meeting our goals", or before judging whether an idea is worth doing.
license: MIT
metadata:
  author: lyddonb
  version: "0.1.0"
short: "Define and read how a project and its subsystems measure success."
---

# Project goals

A goal an agent can work toward has a measure it can read by itself. Goals live in the `## Goals` table of `docs/VISION.md`. **scaffold-product**'s `references/layout.md` has the columns. If the repo has no `docs/VISION.md`, create one with the Goals, Non-goals and Principles headings from that skill's template. Don't scaffold the rest unless asked.

Pick the mode from the request. A request for both runs Set, then Read.

## Set

1. **Read what exists**: the vision, roadmap, README, and the numbers the repo already records.
2. **Ask the owner** what the project is for and what good looks like, one round at a time. Offer goals the evidence points to as drafts, marked `(draft, from <source>)`. If the owner is away, leave the drafts marked and return the questions. Never state a goal without its source, and never invent a target or a reading. A blank they can't fill says `Not known (draft)`.
3. **Fill the goals table.** The Measure cell gives the command, query or file that produces the number, then the reading and its date. If nothing produces it yet, describe the measure, write `not measured`, and make building it that goal's First move.
4. **Add subsystems** only where one can succeed while the project fails, or the other way round. Put them under `## Subsystems`, after the goals table:

   ```markdown
   | Subsystem | Serves | Measure | Good looks like | Must not get worse |
   |---|---|---|---|---|
   | Search | G2 | `make bench-search`: p95 480 ms (2026-05-02) | p95 under 200 ms | Recall on the fixed query set |
   ```

   `Serves` names one or more goal ids. A subsystem that serves none is a finding: report it. `Must not get worse` is what someone would sacrifice to hit the measure.
5. **Try each measure.** Run it and record what it prints. One you couldn't run is `not measured`. Then ask what would move the number without helping anyone. If that is easy, fix the measure or add the counterweight.

## Read

1. Run every measure. Report each goal and subsystem as now, last reading, and target. Say which could not be read and why.
2. Name the goal furthest from good whose lever nobody is pulling, or say that the readings are too thin to tell. Check the roadmap and open PRs before saying nobody is.
3. Update the readings and dates. Leave goals and targets alone: propose those changes to the owner.

When the repo has scaffold-product's layout, run its `check-product.py` after an edit.

**Reply:** the table with real readings, what is still `not measured`, subsystems that serve no goal, and the questions only the owner can answer.
