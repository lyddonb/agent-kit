# Vision

Beau confirmed the goals, subsystems, non-goals and principles below on 2026-12-28. `(from <source>)` says where each came from. A cell that says `Not known (draft)` is a blank he hasn't filled: don't guess it, and don't judge an idea against it.

## The problem

One person runs many coding agents at once and can't recheck all their work by hand. Each agent tool has its own format, and its agents start without knowing how he works (from beau-mode and README.md).

## Goals

| # | Goal | Good looks like | Measure | Lever | First move |
|---|---|---|---|---|---|
| G1 | Work done with the kit is right without Beau rechecking it (from beau-mode's opening) | Not known (draft) | Merged work he later rejects or that needs a fix: `not measured` | The checks a change must pass before it reaches him (from R23, R34) | Record each rejection with the check that was missing (from R23) |
| G2 | Rigor costs little time (from bstack 0.74.0 and 0.81.0) | M1's median stays at about 2 minutes, where it is today (Beau, 2026-12-28). Time from task to pull request: Not known (draft) | M1: pull request checks take a median of 121 s, 162 s at the 90th percentile, over the last 60 passing runs (2026-12-28). Time from task to pull request: `not measured` | Which tests run and how big a review is (from R73, bstack 0.81.0) | Measure time from task to pull request |
| G3 | A skill is written once and works in every tool Beau uses (from docs/ARCHITECTURE.md, Goals) | Not known (draft) | M2: 2 of the 7 tools listed have a working install on record, both from 2026-11-27: Codex CLI and Cursor CLI. Claude Code, the main one, has no row in the table | The portability checks in `tools/validate.py` (from D4) | Add Claude Code's row, then the Cursor and Codex apps (from H4) |
| G4 | The kit asks for little of Beau's attention (from R47) | Not known (draft) | M3: 2 open human tasks in this repo, H4 and H14 (2026-12-28). Questions asked in sessions: `not measured` | What agents may decide alone (from R78) | Done 2026-12-28: the principles below are confirmed. The next move: Not known (draft) |
| G5 | Every skill earns the context it takes (from R25, R41) | Not known (draft) | M4: 49 skills, 56,917 words of `SKILL.md`, 3,588 of them in beau-mode (2026-12-28). Size only: whether a skill helps is `not measured` for most | Cuts proposed from use and evals (from R25, R41) | R41's list of unused skills, once it has 60 days of rows (from R41) |

## Subsystems

| Subsystem | Serves | Measure | Good looks like | Must not get worse |
|---|---|---|---|---|
| beau-mode and its playbooks | G1, G2 | The hard-rule cases in `cases/`, run with harness_lab: `not measured` on today's text. The last recorded runs passed (2026-11-27, docs/phases/P1-harness-lab.md) | Not known (draft) | Time and cost per task (from bstack 0.74.0) |
| Packaging (`kit.yaml`, `tools/`) | G3 | `make check validate`: 0 errors (2026-12-28) | 0 errors on every commit (from D2, D4) | Installs in a real client: a clean lint doesn't prove one (from R1) |
| Quality Director, CFO, Head of Architecture | G1, G4 | Proposals Beau accepted, out of those made: `not measured` here. Their books are private | Not known (draft) | Reading and questions they add for Beau |

### Measures

```bash
# M1: seconds, median and 90th percentile
gh run list --repo lyddonb/agent-kit --workflow validate --event pull_request --status success --limit 60 --json startedAt,updatedAt --jq '[.[]|((.updatedAt|fromdate)-(.startedAt|fromdate))]|sort|{median:.[length/2|floor],p90:.[length*9/10|floor]}'
# M2: read the table
sed -n '/^## Tested installs/,/^## [^T]/p' docs/INSTALL.md
# M3
grep -E '^\| H[0-9]+ .*(To do|open)' HUMAN_TASKS.md
# M4
ls -d plugins/*/skills/* | wc -l; cat plugins/*/skills/*/SKILL.md | wc -w; wc -w < plugins/bstack/skills/beau-mode/SKILL.md
```

## Non-goals (for now)

- **Employer or private content.** It goes in a separate private repo (from H5).
- **Choosing other people's skills.** agentfiles does that (from D5).
- **Merging without Beau.** Maintenance jobs propose (from IDEAS.md, "Auto-merged maintenance PRs").

## Principles

- **Check in proportion to risk.** Spend test and review time where a break would hurt, even when a small change ships with no reviewer. Stops at: a red or flaky check, which is always fixed at its cause. (from bstack 0.74.0 and 0.81.0, `cases/flaky-not-rerun`)
- **Real use over invented evidence.** Wait for real cases before tuning a rule or adding a skill, even when a known gap stays open. Stops at: something Beau asks for by name. (from R10, R36, H7; the exceptions are R11 and R78)
- **Cut only on a fair test.** Keep text that might matter until a test that used it says otherwise, even when that leaves the kit larger. Stops at: a test that costs more than the answer is worth, which gets stopped. (from R25, R43, R72)
- **Observe, then enforce.** A new gate on what agents do logs before it blocks, even when real breaches get through meanwhile. Stops at: the failures it logged turn out to be real, or a replay of past work shows no false alarm. Then enforce at once. (from R32, H16, REVIEW.md)
- **Exit codes over a model's opinion.** A verdict comes from a rule or a command, even when that leaves some rows unjudged. Stops at: comparing judgment work, where Beau may name a judge from another model family. (from H17, R38)
- **Works everywhere over best in one tool.** Write to what every tool supports, even when one tool offers more. Stops at: a guard worth having that only one tool can run, such as a hook. (from D3, D6, D8, R32)
- **Directors propose, Beau decides.** The CFO, Quality Director and Head of Architecture never pay, delete or change code, even when the fix is obvious. Stops at: not known. (from the plugin descriptions in kit.yaml)
