# Ablation

The question: does an agent do measurably better on real work with this text loaded than without it? Blinding and candidate setup follow beau-mode's Eval playbook; this file adds what an ablation of loaded text needs on top.

## Pre-register

Before any run, commit a JSON file the replicates cannot see:

```json
{
  "registered": "2026-12-03",
  "tasks": ["<a real past task in this repo, with its base commit>"],
  "conditions": {"A": "full instructions and skills", "B": "domain-only instructions", "C": "minimal root instructions, no skills"},
  "compare": [["A", "B"], ["B", "C"]],
  "margin": 2,
  "min_replicates": 3,
  "exercises": {"A": ["<repo>/<path to a skill or doc that only A carries>"]},
  "rubric": "<path to the judge's rubric>",
  "probes": "<command that runs the probe tests on a built result>"
}
```

`compare` lists `[larger, smaller]` pairs. The rule `decide` applies: drop the larger set unless its median score beats the smaller set's by at least `margin`. Commit the scores in a later commit, in the same repo: `decide` refuses unless the rule's last change comes before the commit that added the scores.

`exercises` names, per condition, the on-demand text that condition exists to test, as the `repo/path` that `context_audit.py reads` prints. A replicate that opened none of it never used the text, so its score says nothing about that text: `decide` calls it void and leaves it out. Leave out a condition whose text is always loaded; it is never void.

## Tasks

Pick one or two real tasks from the repo's history with an objective outcome: a bug fixed by a known commit, or a feature with tests. Write probe tests that the reference solution passes and that catch the usual wrong answers (stress tests, edge cases). The rubric adds 3 to 6 judged items the probes cannot see. Scores are probes passed plus rubric points, on one scale.

## Conditions

Each condition is a clean checkout at the same base commit that differs only in the text under test. Skills and global rules load from the tool's config, not the repo, so give each condition its own config directory (for Claude Code, its own `CLAUDE_CONFIG_DIR` and `HOME`) holding exactly that condition's skills and rules. Check before the first run: start a session in each condition and list what it loaded.

## Run

Three fresh, isolated replicates per condition per task. Same model, same prompt (an organic request, per the Eval playbook's word list), same budget. Keep each transcript.

## Leak audit

Run `context_audit.py reads` on each condition's transcripts. A file opened that the condition should not have (a skill from another condition, a doc outside the checkout) voids that replicate: fix the isolation and rerun it. For each replicate of a condition `exercises` names, record which of those files it opened (`opened` above zero in `reads --json`). A replicate that opened none is void: rerun it without telling the agent what to open, or leave it void.

## Grade

Strip branch names, commit ids, paths and notes from each result. A judge on a different model than the replicates scores the diffs and built artifacts under neutral labels in one pass, and the probes run on each build. Write `condition,replicate,score,opened` rows to a CSV, with the opened `exercises` names joined by `;`. Add a `task` column when there is more than one task, and an `item` column: beside each replicate's total row (empty `item`), write one row per probe and per rubric item with that item's name and score. `decide` reads only the total rows. A replicate whose judge or probes failed keeps its row with an empty score, never a 0. Commit the CSV, then:

```bash
python3 context_audit.py decide PREREG.json SCORES.csv
```

Exit 1 means a larger set lost. It prints each void replicate, each one without a score and each compared condition `exercises` leaves unchecked, and takes medians over the rest. Exit 2 with `has N scored replicates` means a condition fell below `min_replicates`: run more replicates. Don't lower the number. `decide` also prints each pair's gap beside the widest gap between replicates of one condition on one task. A pair's gap is a difference of medians and the other is a largest swing, so this is a flag, not a test: when the lead is smaller than the widest swing inside either condition, say beside the verdict that it has not cleared the noise. `not measured` means no task has two scored replicates of that condition.

## Spread

```bash
python3 context_audit.py spread PREREG.json SCORES.csv
```

It lists each item on which the scored replicates of one condition disagree. Same text, same task, different result: the text leaves that item to chance. Group the splits by replicate first: one replicate that is the odd one out on every item of a task is one failed run to read, not that many findings. A probe that still splits goes to the **correct** skill as a candidate check. A rubric item that splits becomes one line of text only when no check can make the call. Void replicates and rows without a score are left out, so a split is never a replicate that skipped the text.

Read every output yourself before you act on the verdict; if you disagree with the judge, suspect the rubric first and say so.
