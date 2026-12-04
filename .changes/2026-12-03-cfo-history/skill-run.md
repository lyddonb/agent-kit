# estimate-run, followed by a fresh session (2026-12-03)

A subagent with no other context read estimate-run's SKILL.md at 078392a and answered a request for a tier 2 run on a flat subscription, against the owner's private books. Figures are left out here because the books are private.

- First run, at c8a2437: the reply quoted the history line word for word but multiplied the typical figure by the highest ratio by hand. 078392a made `history` print `typical $T, high $H`.
- Second run, at 078392a: one command (`books.py history BOOKS --tier 2 --roles judgment,code,reviewers`, which fell back to the tier). The reply quoted `Past tier 2 runs cost X times their estimate, from A to B, over N runs` word for word and took typical and high from the command. The session reported doing no arithmetic. Cash was its own column.
- Still open: step 6 names no command for the project's ceiling, so the session did not check it. That gap predates this change.
