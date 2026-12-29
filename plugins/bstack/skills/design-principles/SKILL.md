---
name: design-principles
description: Write, apply and test this project's own decision principles, the durable rules that say which side of a trade-off its owner picks, so agents can make more calls without asking. Keeps them in the Principles section of docs/VISION.md. Use for /design-principles, "write our principles", "what would I choose here", "decide this from our principles", "which principle covers this", or "test the principles". For the kit's general engineering rules use principles; for visual design rules use a UI skill.
license: MIT
metadata:
  author: lyddonb
  version: "0.1.0"
short: "Write, apply and test a project's own decision principles, so agents ask you less."
---

# Design principles

A design principle settles a trade-off this project keeps meeting, the way its owner would. The **principles** skill holds general engineering rules. This one holds what is true only here.

They live in `## Principles` in `docs/VISION.md`, one bullet each, cited by name:

```markdown
- **Trusted over complete.** Report a link only when we're sure it is dead, even when that misses some. Stops at: links on the sign-up page, where any doubt is reported. (from D1, D3)
```

If the repo has no `docs/VISION.md`, create one with the Goals, Non-goals and Principles headings from **scaffold-product**'s template. Don't scaffold the rest unless asked.

Pick the mode from the request. If the owner is away, leave drafts marked and return the questions.

## Write

1. Collect calls the owner already made: accepted and rejected entries in `docs/DECISIONS.md`, review comments, reverts, corrections in past sessions (**recall**). Weigh a call where the owner overrode or corrected an agent above one where they accepted its recommendation: the second may only show what the agent thought. With fifteen or more, pick a third by id before reading any, and leave those unread for Test. With fewer, use them all and test on later calls.
2. Group the rest by the trade-off they settled. Two or more calls that went the same way make a candidate. One call is a decision, not a principle.
3. Write each candidate as the side taken, the side given up, what it costs, and where it stops. Look for a past call that went the other way: agents follow a principle past the point its owner would, so that exception is part of the rule. Drop it if nobody would argue the opposite ("write good code"), if **principles** already says it, or if a lint or test could enforce it (**correct**).
4. Mark each `(draft, from <source>)`. Ask the owner to confirm, reword or drop them, one round, each with the calls behind it. Remove the mark only on their word. With no past calls to draw on, ask about real trade-offs the project faces next. Never fill the gap with your own taste.

Stop near ten. When two overlap, merge them.

## Apply

1. State the call and its options. Read the goals, non-goals and confirmed principles. A draft principle informs a call but can't settle one.
2. Settle facts by running something (**empirical-research**), so only the trade-off is left.
3. Then:
   - **An accepted decision already covers it:** follow it and cite it. Reversing it is the owner's call.
   - **One confirmed principle settles it, the call is reversible, and the owner lets agents make this kind of call** (a decision in `docs/DECISIONS.md` says so, or they asked you to decide this one): decide, act, and name the principle and the option it ruled out.
   - **The same, without that permission:** ask, with the principle's answer as your recommendation.
   - **Two principles conflict, or no confirmed one applies:** ask, with your recommendation. The answer is a new principle or an edit to one: propose it.
   - **The call is hard to undo or hits a policy gate:** ask, whatever the principles say. They never open a gate.
4. Record a call that constrains later work in `docs/DECISIONS.md`, naming the principle. The owner reversing it is evidence against the principle's wording, so propose the fix.

## Test

Shows whether an agent holding these principles makes the owner's calls.

1. Take the calls set aside in Write, or later ones no principle cites. Under five is too few: say so and stop.
2. For each, write the situation and its options as they stood before the call, in a neutral order, with no hint of the outcome. Include calls where the owner overrode an agent. If agents without the principles get nearly all of them right, the set is too easy to show anything.
3. Before you run it, write down the margin that would count as help. Give the calls to fresh subagents in a scratch folder outside the repo, so none can read the answer. Half get the goals and principles, half get neither, at least two runs each. Follow the blinding rules in beau-mode's Eval playbook.
4. Count matches with the owner's real call in each half. The principles earn their place by the difference, not by the raw score, and only when it is wider than the gap between two runs of the same half.
5. Sort each miss: no principle covered it, a principle pointed the wrong way, or the owner would now choose differently. Only the owner can say the last.

A small sample shows where the gaps are. It doesn't prove agents can decide alone. The owner names which kinds of call agents may make without asking, as a decision in `docs/DECISIONS.md`.

**Reply:** Write: the drafts with their evidence, for confirmation. Apply: the call, the principle and what it ruled out, or the question. Test: matches with and without the principles, each miss and its cause, and the edits you propose.
