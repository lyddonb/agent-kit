---
name: context-audit
description: Audit the agent-facing text in a set of repos (AGENTS.md, skills, playbooks, rules, spec docs), turn every mechanical rule into a check, delete prose that restates code, and keep the rest only if a blinded ablation shows it earns its context. Use for /context-audit, "audit our agent docs", "what text earns its context", "shrink AGENTS.md", or when `context_audit.py due` says a repo is due.
license: MIT
metadata:
  author: lyddonb
  version: "0.1.0"
short: "Audit agent docs (AGENTS.md, skills, rules): turn rules into checks, cut prose that doesn't earn its context."
---

# Context audit

Every byte an agent loads is paid for on every turn and competes with the task. Text earns its place only when no check can do its job and an experiment shows agents do better with it.

`SCRIPT` is `scripts/context_audit.py` in this skill's folder. Run `python3 SCRIPT --help` for the commands.

## 1. Measure

1. `python3 SCRIPT inventory REPO...` lists every agent-facing file, how it loads (`always`, `invoke`, `read`, `plan`) and its bytes and claims. `always` and the skill descriptions cost the most: they load every session.
2. `python3 SCRIPT reads REPO... --since YYYY-MM-DD` counts how often each file was opened in Claude Code transcripts on this machine, subagents and typed slash commands included. Its blind spots: other tools' transcripts, Grep hits, and paths built in shell variables it cannot resolve. A file with zero opens and no `always` load is a deletion candidate; check by hand that nothing names it before you cut it.

## 2. Classify

Split files into claims with `python3 SCRIPT claims FILE...` and put each group of claims in one class. Fan out by slice to subagents (always-loaded files, the most-invoked skills, on-demand docs); each must cite the source it opened for every `restates` or `enforced` call, or mark it unverified.

| Class | Meaning | Action |
|---|---|---|
| restates | Code, a type, `--help`, a schema or another file already says it | Delete |
| enforced | A CI job, test, lint, hook or exit code already enforces it | Delete, or cut to a pointer |
| enforceable | Mechanical, and nothing enforces it yet | Build the check, then delete |
| dup | The same rule loads from another file | Keep one |
| judgment | A call no check can make | Keep if concise; candidate for the ablation |

## 3. Convert, then prune

Run the **correct** skill on the enforceable classes: it picks the level (architecture, types, a lint whose error names the fix, a test) and proves each check fails on a real past mistake. A check that can block work replays over real history with a fire rate written down before the replay. Delete the prose in the same PR as its check. One PR per repo.

## 4. Ablate what is left

Follow [references/ablation.md](references/ablation.md). Commit the pre-registration file before any run and the scores after them, then let `python3 SCRIPT decide PREREG.json SCORES.csv` apply it. Delete every text set it drops. A failure mode the transcripts show more than once becomes a test or a lint, never a new paragraph.

## 5. Record

Write the scorecard (bytes by class, files never opened, the ablation verdicts, the PRs) where the owner keeps reports; a private repo's numbers stay out of public repos. Then run `python3 SCRIPT stamp REPO --report PATH` in each audited repo and commit `.agents/context-audit.json`. `python3 SCRIPT due REPO...` exits 1 once a repo's last audit is older than 90 days or its always-loaded, description or invoked text has grown more than 20%.

Work that spans several repos or spends on the ablation is a Large work item: the charter, with the pre-registered rule in it, is approved before any deletion or run.

**Reply:** bytes by class per repo, the files never opened, the checks built (with the past mistake each one catches), the ablation scorecard and verdicts, what was deleted, and what stayed and why.
