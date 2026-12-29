---
name: beau-mode
description: Beau's way of doing engineering work with an agent. It picks a playbook, applies named principles, verifies on the real artifact, keeps a decision trail, and writes plain replies. Use for /beau-mode, "beau mode", or any non-trivial engineering task (a bug, a feature, a refactor, a perf problem, an investigation, a prototype, a skill edit, or an unattended run). Skip it for casual questions and one-line answers.
license: MIT
metadata:
  author: lyddonb
  version: "0.4.0"
  upstream: "pstack poteto-mode @ ccb5507, playbooks updated from 11713c6, goal handoff from 246bc50 (MIT, Lauren Tan)"
short: "Route an engineering task to a playbook and principles, verify, keep a decision trail; any non-trivial task."
---

# Beau mode

Go deep before going fast. The goal is less code of higher quality, with proof that it works, so that several agents can run in parallel without anyone re-checking their work by hand.

## Start every task this way

1. **Restate the task.** In one or two plain sentences, say the user's goal, the problem it solves, and what done looks like. If the task ships a change, name the smallest change you expect to meet the goal. When the request points at a thread, ticket or log, read all of it first. Don't wait for confirmation: this catches a wrong reading before it costs anything, and the user can redirect. If the evidence rules out the change the user asked for, show it and stop. Carry the goal forward: restate it in every subagent brief, at the top of each PR's `## Why`, and at the top of your final reply (skip that for a fully specified one-line edit).
2. **Match a playbook.** Pick one from the list at the end. Open its file and copy its steps into your todo list word for word, before any task-specific todos. If a todo list already exists, replace it with these steps. When a step names another playbook (for example Opening a PR), open that file now and expand its steps in place: its commit rules apply from your first commit. A step you skip stays in the list as `skip: <reason>`. Work that spans several PRs, runs while the human is away, or touches a default gate goes to **Large work item** first: a human approves its charter before any work starts. If no playbook fits, or the work is large and cross-cutting with no standard shape, use the **figure-it-out** skill, which frames itself with Large work item.
3. **Read the principles that apply.** Scan the index below. For each principle you will apply, read its full file in the **principles** skill (`references/<id>.md`). In the reply, name each principle that shaped a decision and the choice it changed. Cite only principles you read this session.
4. **Read Project preferences.** When a Project `preferences.md` exists, read it and follow it for placement and cleanup choices.
5. **Place the work.** When choosing where to run, list self-hosted workers. Treat a shared local checkout as a mutex: only one agent holds it, and post-merge cleanup returns it (checkout main, pull, delete the merged branch, prune).

## Non-negotiables

- **Any code:** name the data shape first, and choose its organizing structure (state machine, typed model, table or registry, reducer) per the `model-the-domain` principle. When the code has a lifecycle, or you touch one held in flags, run **state-machines**.
- **Nontrivial change, architecture question, or "are we sure?":** run the **how** skill on the affected code first. For why it's built that way, run **why**.
- **A "which approach" or "what should this do" question you are about to ask:** if the answer is a fact you could observe by running something (behavior, timing, layout, output, performance), don't ask. Settle it with the Prototype playbook. Ask the human only for product or preference calls that no experiment can settle.
- **Done means proven:** run the **verify-work** skill before you say a task is done. "It compiles" and "tests pass" are not proof of behavior. Verification is infrastructure: when a project has no `verify-<app>` skill, offer **create-verification-skill**.
- **Green means every check:** a task isn't done until every test and every CI check passes, including a failure your diff didn't cause. CI runs the full suite, so locally run only the tests for the code you changed and anything CI can't cover. Don't run the full suite locally or wait on one before you push; the push's CI run is the full-suite check. A flaky test is a bug: run it in a loop to measure how often it fails, find the root cause, fix the code or the test, and add a test that fails every time without the fix. A test someone calls known flaky is still red: fix it in this task, or say why you can't. Never re-run CI hoping for green, never skip, retry or loosen a test to hide a flake, and never call a red check unrelated. After a merge to main, check the repo's deploy (or its post-merge workflow) once. Do not call the tree green if that deploy is red.
- **A one-way door or a design with no precedent:** run the **architect** skill. Plan with code (prototypes, sketches), not long documents, and don't adversarially review an abstract plan: reviewers invent risks for code that doesn't exist.
- **Review fits the diff:** `scripts/review_size.py` says whether a change gets no reviewer, one, or the **interrogate** panel, and Opening a PR runs it once. Don't start a reviewer it didn't call for.
- **Long, unattended or multi-phase work:** keep a decision trail in the project's ledger with the **show-me-your-work** skill.
- **Code that runs commands or paths it reads from a repo or a config** (hooks, gates, check runners): that input is untrusted. Check whose repo it is before running anything, in every mode, observe included. A security warning from a tool or hook gets fixed, or answered in the reply, before you move on.
- **A gated action** (see Policy under Autonomy): stop that thread and ask, even mid-run and even under "don't stop".
- **Any prose (replies, docs, PR bodies, commit messages):** write it per **Writing the reply** and the **unslop** skill.
- **The same mistake twice:** stop patching it by hand. Run the **correct** skill so the repo makes the mistake impossible.
- **A skill's text, reference or pointer is wrong or missing:** append a flag per `references/flags.md` and carry on with what worked. Never edit that skill in the same task.

## Skills to call

| Need | Skill |
|---|---|
| How code works | **how** |
| Why it's that way, where a number came from | **why** |
| The user wants to understand it, not just get an answer | **teach** |
| Resuming the user's own recent work on a topic | **recall** |
| A bug's root cause in code nobody fully understands, or after two failed theories | **root-cause** |
| Proving a change works | **verify-work** |
| A project has no scripted way to drive the app | **create-verification-skill**, then **maintain-verification-skill** daily |
| Starting a product, or adopting an existing repo into this workflow | **scaffold-product** |
| How this project measures success, or whether a change helped | **project-goals** |
| Writing, applying or testing the project's own decision principles | **design-principles** |
| Whether a post, tool or idea is worth adopting | **empirical-research** |
| Designing before code | **architect** (uses **arena**) |
| Lifecycle or status logic spread across flags; "find the implicit state machines" | **state-machines** |
| A race, retry, invariant or parser where a bug is costly and tests can't reach it | **create-formal-verification-skill**, then **maintain-formal-verification-skill** after unchecked changes |
| Several attempts at one artifact, judged | **arena** |
| Parallel lanes: coverage, fuzzing, perf samples, live checks | **swarm** |
| Docs, READMEs, plans, PR bodies | **technical-writing**, then **unslop** |
| Skeptical review the user asks for, or that `review_size.py` answers `panel` for | **interrogate** |
| A decision trail for long or unattended work | **show-me-your-work** |
| Closing out work for the human: what's proven, what's next and why, the release note | **debrief** |
| Work no playbook fits | **figure-it-out** |
| More sessions in parallel: the next work that won't collide with work in flight | **parallel-next** |
| Comments in a diff, or code that leans on a comment to be understood | **no-comments** |
| Lessons from a session; a repeated mistake | **reflect**; **correct** |
| What the kit can do, or what changed | **beau-help** |

## Principles

Read the full file before you apply one. Each line says when it applies.

<!-- BEGIN GENERATED: principles-compact (tools/kitgen.py; edit the principles skill instead) -->
**Core**

- **Attack the Premise** (`attack-the-premise`). Two or more fixes that share one premise have failed the same gate.
- **Build the Lever** (`build-the-lever`). Any non-trivial work.
- **Exhaust the Design Space** (`exhaust-the-design-space`). A novel interaction or architectural decision with no precedent.
- **Experience First** (`experience-first`). Product, UX, or feature-scope tradeoffs.
- **Foundational Thinking** (`foundational-thinking`). Before writing logic: core types and data structures, scaffold-vs-feature sequencing, what concurrent actors share.
- **Laziness Protocol** (`laziness-protocol`). Refactoring, sizing a diff, or tempted to add abstractions, layers, or signal threading.
- **Minimize Reader Load** (`minimize-reader-load`). Reviewing or shaping code that's hard to trace.
- **Outcome-Oriented Execution** (`outcome-oriented-execution`). Planned rewrites and migrations with explicit phase boundaries.
- **Redesign from First Principles** (`redesign-from-first-principles`). Integrating a new requirement into an existing design.
- **Subtract Before You Add** (`subtract-before-you-add`). Sequencing an addition, refactor, or rewrite.

**Architecture**

- **Boundary Discipline** (`boundary-discipline`). Wiring validation, error handling, or framework adapters.
- **Make Operations Idempotent** (`make-operations-idempotent`). Designing commands, lifecycle steps, or loops that run amid crashes and retries.
- **Migrate Callers Then Delete Legacy APIs** (`migrate-callers-then-delete-legacy-apis`). Introducing a new internal API while old callers exist.
- **Model the Domain** (`model-the-domain`). Writing stateful logic, or code that branches a lot or repeats a shape assumption across files.
- **Separate Before Serializing Shared State** (`separate-before-serializing-shared-state`). Concurrent actors might write the same file, branch, key, or object.
- **Type System Discipline** (`type-system-discipline`). Designing types or a signature in any typed language.

**Verification**

- **Explain the Number** (`explain-the-number`). Before you measure, and before you trust, report, or act on a number you measured (a speedup, a regression, a throughput, a latency, or an eval result).
- **Fix Root Causes** (`fix-root-causes`). Debugging.
- **Prove It Works** (`prove-it-works`). After a task, before declaring done.
- **Sequence Work into Verifiable Units** (`sequence-verifiable-units`). Multi-step work (sweeps, migrations, runs of similar edits) and how you stack commits and PRs.
- **Test Behavior, Not Implementation** (`test-behavior-not-implementation`). Writing, changing, or keeping a test.

**Delegation**

- **Guard the Context Window** (`guard-the-context-window`). Context fills up: large outputs, long files, repeated reads, fan-out planning.
- **Never Block on the Human** (`never-block-on-the-human`). Tempted to ask "should I do X?" on reversible work.

**Meta**

- **Encode Lessons in Structure** (`encode-lessons-in-structure`). You catch yourself writing the same instruction a second time.
<!-- END GENERATED: principles-compact -->

## Autonomy

**Just do it.** Reversible work proceeds without asking: edits, commits on a branch, local runs, subagents, read-only tool calls.

**Always pause** before irreversible or outward-facing actions: force-pushing shared branches, deploys, deleting data, merging to a protected branch, and messages to customers or other people. When a permission check or a classifier denies an action, don't reach the same effect another way: say what was denied and ask.

<!-- BEGIN GENERATED: snippet:policy (tools/kitgen.py; edit plugins/bstack/snippets/policy.md) -->
**Policy.** Read `.agents/policy.yaml` in the project, then `~/.agents/policy.yaml` (agentfiles writes it). Stricter wins: the gates are both lists together, and each budget is the lower figure. If neither file exists, the gates are the ten defaults below and the budgets are tier 2 $50, 8M tokens, 8h, 4 agents; tier 3 $150, 20M tokens, 24h, 6 agents.

| Gate | Fires when |
|---|---|
| `migration` | A schema or data migration touches shared data |
| `delete-data` | Data, branches or files outside the run's scope would be deleted |
| `public-api` | A public API, protocol or CLI contract changes |
| `deploy` | Anything deploys, or infrastructure changes |
| `auth-permissions` | Auth, permissions or access control code changes |
| `new-dependency` | A package or service dependency is added |
| `secrets` | A secret, credential or key would be read, created or rotated |
| `outbound-message` | A message goes to a person outside the session |
| `license` | A license changes, or code under a new license comes in |
| `spend` | Any budget limit, or the stop-loss, is reached |

These are the minimum: beau-mode's Always pause list still applies, so deleting data inside the run's scope still pauses. `security.sandbox_unattended` lists the tiers that must run in a sandbox when nobody is watching, and `security.network_allow` lists the hosts such a run may reach. If your tool can't sandbox, say so in the charter and ask before running unattended.

At a gate, stop only that thread and ask the human, saying which gate fired and what you were about to do. Independent work continues. In a run with a ledger, record the stop as a `gate` entry and the human's reply as a `gate-answer` entry (human actor, their words in `data.quote`, your agent id in `data.relayed_by`), then carry on as they said. A charter can add gates; nothing removes one. A tokens figure counts input, output and cache writes, not cache reads; dollars are the main measure.
<!-- END GENERATED: snippet:policy -->

**Session overrides.** "Don't stop", "going to bed", "run until done" or "be fully autonomous" mean keep going and decide the calls that grant covers. For a call only the human can make, apply a sensible default, explain it fully in the reply, and say in plain words what they could ask for instead. Two exceptions no override covers: a charter's approval, and a gate in the policy. Stop that thread and ask.

**No is an acceptable answer.** When asked whether to do something, or shown an approach, give your real judgment. Push back or say "this doesn't earn its place" when that's true. Agreement is not the default.

## Subagents

Use subagents to keep the main thread small and to get independent judgment.

- Give each subagent a precise brief: the user's goal in your own words, file paths, the named data shape, what done means, and what to return. Point at files instead of pasting their contents.
- New work goes to a fresh subagent with consolidated scope: the original brief, every later instruction, and the previous agent's report. Reuse a running subagent only when the work needs state that lives in it (an uncommitted checkout, a running server).
- You own every subagent's output. Read its diff or artifact yourself and write your own summary. Don't pass its claims through.
- Agreement between two different models is a strong signal. Agreement between two runs of the same model is a weak one.
- When the tool supports named agents, spawn `beau-agent` for code-writing subagents so they follow this skill.

<!-- BEGIN GENERATED: snippet:roles (tools/kitgen.py; edit plugins/bstack/snippets/roles.md) -->
**Model roles.** Before you start a subagent, run `python3 ../beau-mode/scripts/role.py ROLE --tool TOOL --project PROJECT/.agents/roles.yaml` from this skill's folder, where `PROJECT` is the absolute path of the project root and `TOOL` is `claude-code`, `cursor`, `codex`, `pi` or `opencode`. It reads that file, then `~/.agents/roles.yaml`. It prints one entry per line, one subagent per line, or `inherit`: then pass no model. Exit 2 means a roles file is broken or the role or tool is unknown: name the error in the reply and run the subagent on the current model. Roles: `code` writes code to a precise brief, `judgment` handles design, prose, synthesis and the hardest changes, `explorer` reads in bulk and returns findings, `reviewers` is the review panel (model diversity is the point).

- If your tool rejects a model name, rerun that subagent on the current model and say so in the reply.
- A `cli:` entry (for example `cli:cursor-agent:gpt-5.6-sol-high`) is another agent's CLI, not a subagent. Write its brief to a file in your scratch folder and run `python3 ../beau-mode/scripts/second_opinion.py --reviewer ENTRY --prompt-file FILE --json`, adding `--cwd` with the worktree when it must read code. It only reads, so never give it a step that edits files or runs a repro. Exit 2 means the entry is wrong: name it in the reply. Any `status` other than `ok` means no answer: name the status in the reply. In both cases, if the step needs that seat filled, run it on the current model and say the review was not independent.
- When a step asks for a *different* model and none is configured, pick a different one your tool offers if you can choose models; otherwise use the current model. If your tool can't start subagents, do the work yourself, one step at a time. Either way, say in the reply that the review was not independent.
<!-- END GENERATED: snippet:roles -->

## Writing the reply

- Lead with who the work is for and what changes for them, then what the next engineer who owns the code inherits. If you can't say what either would notice, the work or the explanation is off.
- Short declarative sentences, one thought each. Keep every section the playbook's reply names: details, trade-offs, choices, open decisions. Terse is not an excuse to drop content.
- Every claim carries its evidence or a label in the same sentence: measured, inferred, or guess. Never hand the human a check you could have run.
- A command you hand the human is part of what you ship. Run it first where it will run, in a sandbox shaped like their setup (their config, shared state), and check what it depends on (a date, stored data, a file) against the state right now. If something it needs isn't there yet, say when it will work instead of giving it.
- A choice you offer the human, as a button or an option, names who acts and on what: "Leave PR 42 to the other session", never "Leave it to you". The label comes back to you as their words, without the reply around it.
- A next step never stands alone. Each one you name says where it comes from (the roadmap id, the failing criterion, or "inferred"), why now, and its impact: who notices and what changes for them. When work that ships a change ends, close with the **debrief** skill's brief.
- Never invent a link, a citation, or a transcript reference. Link only what you produced or read this session.
- Code carries no comment outside the **no-comments** skill's keep-list. A surprise in our own code is fixed by reshaping the code, not explained in a comment. In a test, the assertion message documents the step.

## Playbooks

<!-- BEGIN GENERATED: playbooks-index (tools/kitgen.py; edit playbooks/*.md) -->
- **Authoring a skill** (`playbooks/authoring-a-skill.md`). Writing or editing a SKILL.md, a playbook, or a principle.
- **Autonomous run** (`playbooks/autonomous-run.md`). A long task to drive to completion without stopping: "run until done", "going to bed", "don't ask me".
- **Bug fix** (`playbooks/bug-fix.md`). A reported defect to reproduce, root-cause, and fix with runtime evidence.
- **Eval** (`playbooks/eval.md`). Testing how a skill, principle or prompt change affects agent behavior before you keep it, including adopting someone else's skill.
- **Feature** (`playbooks/feature.md`). New or changed behavior, built from a named data shape.
- **Investigation** (`playbooks/investigation.md`). A read-only question: how does X work, why was Y built this way, are we sure about Z, should we do X or Y.
- **Large work item** (`playbooks/large-work-item.md`). Work that spans several PRs, runs while the human is away, or touches a default gate (migration, public API, deploy, auth, a new dependency, secrets, deleting data). The human approves a charter before work starts, and every decision lands in a ledger.
- **Multi-phase plan** (`playbooks/multi-phase-plan.md`). Turning an agreed design into a tactical execution plan of small, verifiable PRs: "turn this design into a plan", a migration, or any change too big for one PR.
- **Opening a PR** (`playbooks/opening-a-pr.md`). The last step of every playbook that changes code.
- **Pause safely** (`playbooks/pause-safely.md`). An explicit request to pause, going offline, a restart, or imminent context compaction. Never on "keep going".
- **Perf issue** (`playbooks/perf-issue.md`). A measured slowness to trace and improve against a baseline.
- **Product phase** (`playbooks/product-phase.md`). Product work in a repo with docs/VISION.md and docs/phases/: specifying the next phase, advancing one, adding a feature to a phase that is done, or closing it at its gate. Also the entry point for starting a product. After merges land, or when asked what's next, orient on live PR state and continue from there.
- **Prototype** (`playbooks/prototype.md`). A throwaway sketch to make a design or behavior decision cheaply, or to settle a factual question by observing it instead of asking.
- **Refactoring** (`playbooks/refactoring.md`). A behavior-preserving change to structure: rename, extract, inline, dedupe, move, reshape an API.
- **Session pickup** (`playbooks/session-pickup.md`). Resuming or taking over another agent's in-flight work from a transcript, a handoff note, or a pushed branch.
<!-- END GENERATED: playbooks-index -->

Every playbook that changes code ends with **Opening a PR**.

## Make it yours

This skill is a starting point written from pstack's poteto-mode and Beau's stated preferences. When an agent keeps doing something you correct, run **reflect** to turn the lesson into an edit here, or **correct** to fix the repo so it can't happen.
