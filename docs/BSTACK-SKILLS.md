# bstack skill reference

Every skill in the `bstack` and `principles` plugins, what it needs, and what it hands back. For how they fit together, read the [guide](BSTACK.md). For a first session, follow the [tutorial](BSTACK-TUTORIAL.md).

Every skill is plain text an agent reads, so all of them work in Claude Code, Codex, Cursor, pi and OpenCode. In Claude Code, call one as `/bstack:<name>`. In the other tools, use `/<name>` or name the skill in plain words. Agents also load a skill on their own when your request matches its description.

**Subagents** in the tables below means the skill starts helper agents by role (`code`, `judgment`, `explorer`, `reviewers`), with models from `.agents/roles.yaml` in the project or `~/.agents/roles.yaml`. In a tool that can't start subagents, the skill does that work itself, step by step, and says the review was not independent.

## Every skill

<!-- BEGIN GENERATED: bstack-skills-index (tools/kitgen.py; edit each skill's SKILL.md description instead) -->
35 skills in `bstack` and `principles`. `beau-mode` picks among 15 playbooks.

| Skill | Plugin | What it is for |
|---|---|---|
| `architect` | bstack | Design before code. |
| `arena` | bstack | Run N parallel candidates at the same task (ideally on different models), have a judge on another model score them against a rubric, pick a base, and graft the best parts of the others into it. |
| `beau-help` | bstack | List what agent-kit and bstack can do (skills, playbooks, subagents) and how to call each one, or show what changed since you last looked. |
| `beau-mode` | bstack | Beau's way of doing engineering work with an agent. |
| `context-audit` | bstack | Audit the agent-facing text in a set of repos (AGENTS.md, skills, playbooks, rules, spec docs), turn every mechanical rule into a check, delete prose that restates code, and keep the rest only if a blinded ablation shows it earns its context. |
| `correct` | bstack | Find the mistakes agents keep repeating in this repo and make each one impossible. |
| `create-formal-verification-skill` | bstack | Generate a project-local verify-AREA skill that formally verifies the code where a bug costs the most and tests reach the least, in any language, with whichever verification tool fits (model checker, prover, SMT-backed verifier). |
| `create-verification-skill` | bstack | Generate a project-local verify-APP skill (for example verify-curator) that launches the real app, drives it like a user through a control CLI, captures evidence, and keeps a feature map. |
| `debrief` | bstack | Close out a piece of work for the human. |
| `design-principles` | bstack | Write, apply and test this project's own decision principles, the durable rules that say which side of a trade-off its owner picks, so agents can make more calls without asking. |
| `empirical-research` | bstack | Research a new ask or idea (a post, a paper, a tool, a feature request, a hunch) against this project's goals, principles and skills, test the claim that matters by running something, and return adopt, adapt, reject or not proven. |
| `figure-it-out` | bstack | Design a rigorous, auditable playbook for work no standard playbook fits (a large migration, an ambitious multi-part change, or anything the human will review after stepping away), then run it as a hypothesis loop with a decision trail. |
| `how` | bstack | Explain how a subsystem, feature or code path works, at the level a senior engineer needs before changing it, covering runtime flow, key concepts, where things live and gotchas. |
| `interrogate` | bstack | Adversarial multi-model review of a diff, branch, PR or design. |
| `local-ci` | bstack | Run a repo's CI on this machine instead of GitHub-hosted runners and report the result on the PR as the `local-ci` commit status, and run a local fallback for a job GitHub didn't start. |
| `maintain-formal-verification-skill` | bstack | Bring a project's formal verification back in line with the code after the code changes. |
| `maintain-verification-skill` | bstack | Periodic pass that keeps a project's verification skill and feature map honest. |
| `no-comments` | bstack | Delete the comments a change adds and fix the code that leaned on them. |
| `parallel-next` | bstack | Find the next planned work that can run alongside what other sessions are already doing, without touching their files or branches, and start the ones you pick, each in its own session under beau-mode. |
| `project-goals` | bstack | Define and read how a project and each of its subsystems measure success, so an agent can tell whether a change helped without asking. |
| `qualitydirector` | bstack | The Quality Director measures what a repo's tests cost and what they catch, from per-test time and outcome, and proposes changes for you to approve. |
| `recall` | bstack | Rebuild the user's recent context on a topic from their own agent transcripts, the PRs, tickets and reports around it, and live git state, then return a short brief and the next move. |
| `reflect` | bstack | Mine the current session for durable lessons and turn each one into a concrete, approved edit to a skill, playbook or principle, or a backlog item. |
| `root-cause` | bstack | Find a bug's root cause from facts instead of from reading the code. |
| `scaffold-product` | bstack | Set up a repo for product work with agents, either a new product or an existing repo that predates this workflow. |
| `show-me-your-work` | bstack | Keep a reviewable, tamper-evident decision trail for long, unattended or multi-phase work (one ledger entry per decision with what, why, evidence and result, recorded with the ledger CLI), then audit it against the transcript and have a different model flag what deserves attention. |
| `state-machines` | bstack | Find the implicit state machines in a codebase (lifecycles spread across booleans, status strings, nullable fields, effects and handlers), show which states conflict with exact lines, then make them explicit as a checked spec and a pure transition function with IO at the edge. |
| `swarm` | bstack | Fan out N parallel workers (local subagents, or cloud agents where your tool has them), wait for all of them, and return one consolidated report. |
| `teach` | bstack | Explain a body of work plainly so a person actually understands it, by running the how and why skills and weaving what they find into one clear, layered explanation with diagrams that build up step by step. |
| `technical-writing` | bstack | Layered technical-writing standard (Diátaxis structure, Google developer style sentences, Simplified Technical English instruction rules, Global English syntax). |
| `unslop` | bstack | Cut AI writing tells from prose, such as filler, inflated vocabulary, em dashes, rule-of-three padding, chatbot phrases, vague metaphors, over-compression. |
| `verify-work` | bstack | Prove a change works by checking the real artifact (run the feature, read the actual value, drive the real surface) and return VERIFIED, NOT VERIFIED or INCONCLUSIVE with evidence. |
| `waiting-on-me` | bstack | List everything across your repos that waits on you, in one read-only pass. |
| `why` | bstack | Find out why code is the way it is (design rationale, past decisions, regressions, where a threshold came from) by searching git, PRs and every connected ticket, doc, chat and observability tool in parallel, and return a cited, confidence-tiered answer. |
| `principles` | principles | Named engineering principles (prove it works, fix root causes, subtract before you add, build the lever, and 20 more) that steer how an agent designs, builds and verifies. |
<!-- END GENERATED: bstack-skills-index -->

The sections below say more about most skills, grouped by what you want to do; the list above names every one.

## The router

### beau-mode

| | |
|---|---|
| Use for | Any non-trivial engineering task: a bug, a feature, a refactor, a perf problem, an investigation, a prototype, a skill edit, a plan, an unattended run. agentfiles' `builder` profile makes it always on. |
| Needs | The **principles** plugin. |
| Does | Restates the task, picks a playbook and copies its steps into the todo list, reads the principles that apply, then calls the skills below as the steps need them. |
| Returns | What the playbook's **Reply** line names. Every reply leads with who the work is for, labels each claim as measured, inferred or a guess, and names each principle with the decision it changed. |
| Example | `/beau-mode the export writes duplicate rows when a retry lands mid-run. repro first, then fix and verify.` |

Playbooks are in `plugins/bstack/skills/beau-mode/playbooks/`; the [guide](BSTACK.md#the-playbooks) has the table.

### principles

| | |
|---|---|
| Use for | Steering. Say a principle's name ("apply subtract-before-you-add") and the agent reads the full rule and applies it. |
| Needs | Nothing. |
| Returns | Nothing on its own. beau-mode and the playbooks cite it. |
| List | [PRINCIPLES.md](PRINCIPLES.md): 24 rules in five groups, each with when it applies. |

## Understand the code

### how

| | |
|---|---|
| Use for | "How does X work", a walkthrough before a change, "where should this live". |
| Needs | The code. Subagents (`explorer`) for questions that span several files or services. |
| Returns | Overview, Key concepts, How it works, Where things live, Gotchas. Diagrams when the flow has more than three hops. |
| Example | `/how how does a run get cancelled, end to end?` |

### why

| | |
|---|---|
| Use for | "Why is it built this way", "why did we pick Y", where a number or threshold came from, a regression's history. |
| Needs | `git` and `gh`. Each connected tool adds a source: issue tracker (Linear, Jira), docs (Notion, Confluence, Google Docs), chat (Slack), observability (Datadog), error tracking (Sentry), analytics warehouse. Subagents: one `explorer` per source, a `judgment` synthesizer. |
| Returns | The Question, The Code in Question, What We Found (cited), What We Can Reasonably Infer (hedged), Competing Hypotheses, What We Don't Know, Sources Consulted (one line per source, including empty and skipped ones), Confidence Summary. Before a change, a Preserve / Change / Avoid / Risk list. |
| Example | `/why why does the importer cap batches at 500 rows?` |

It searches every connected source in parallel, so a full run is slow. Narrow it in the request ("just git and Linear") when you only need part of the story.

### teach

| | |
|---|---|
| Use for | When you want to understand and trust the work, not just get an answer: a subsystem, a change, or "prove to me this approach is better". |
| Needs | Runs **how** and **why** itself. |
| Returns | A plain explanation, smallest complete answer first, then deeper layers when you ask. Diagrams that build up one part at a time. |
| Example | `/teach me how virtualization works here and why it flickers on fast scroll` |

### recall

| | |
|---|---|
| Use for | Starting or resuming work on a topic you've touched recently: "catch me up on the export retries". |
| Needs | Your agent transcripts for this project (Claude Code, Codex, Cursor or pi). `git` and `gh`. Connected tools for the shared record, through **why**. The **reflect** skill installed next to it (it uses reflect's transcript script). |
| Returns | **Capsule** (up to 5 bullets), **Threads** (one line each with a status tag such as `[open PR #12]` or `[reverted #9]`), **Problems** (up to 5), **Next move**. |
| Example | `/recall my work on virtualization from the past 7 days` |

It reads only the current project's transcripts. To resume one specific session instead, use beau-mode's Session pickup playbook.

### root-cause

| | |
|---|---|
| Use for | A bug or regression in code nobody fully understands (agent-written, unfamiliar), or after two theories have failed: "root-cause the p99 regression". |
| Needs | Python 3.10+. A control: where the bug doesn't happen (flag off, the previous build, a healthy host). A subagent in the `reviewers` role, on a different model, for the three review gates. |
| Returns | A case file (`.rootcause/<case>.jsonl`) and a report: the root cause, every fact with its citation, each ruled-out hypothesis with the fact that sank it, tactics tried, layers the agent couldn't reach, the reviews. `recheck` turns the case into a regression or deploy gate. |
| Example | `/root-cause the importer drops rows only on the Tuesday batch` |

It never names a cause while two hypotheses fit the facts. When it stalls, it asks for more facts or one layer down, not a cleverer theory. Based on Cindy Sridharan's debugging framework for code you no longer read.

## Prove it works

### verify-work

| | |
|---|---|
| Use for | Before saying any task is done, and whenever a claim rests on "it compiles" or "tests pass". Every beau-mode playbook calls it. |
| Needs | A way to drive the real surface. Uses the project's `verify-<app>` skill when there is one. |
| Returns | The claim as a predicate, the surface, the steps run, the evidence, and a verdict: **VERIFIED**, **NOT VERIFIED** or **INCONCLUSIVE**. Inconclusive is never a pass. |
| Example | `/verify-work prove the 60k-row import writes 60,000 rows with no duplicates` |

### create-verification-skill

| | |
|---|---|
| Use for | Once per app repo, so agents can launch, drive and check the real app. |
| Needs | An app that builds and starts locally, plus seed data and test users (or a way to make them). Run it inside the app's repo. |
| Returns | A PR with `.agents/skills/verify-<app>/` (linked into `.claude/skills/`), a `control-<app>` CLI, a feature map of the top 3 to 5 features, and evidence from one end-to-end run of the new skill. |
| Example | `/create-verification-skill` |

### maintain-verification-skill

| | |
|---|---|
| Use for | Keeping the feature map true as the app changes. Run it daily on a schedule. |
| Needs | A `verify-<app>` skill. Subagents (`explorer`, one per feature). |
| Returns | One outcome (**clean**, **changed** or **blocked**), one line per feature, at most one PR of proven fixes, and a list of product bugs it found for you to triage. It never edits product code. |
| Example | `/maintain-verification-skill` |

### create-formal-verification-skill

| | |
|---|---|
| Use for | A promise where a bug is costly and tests rarely reach the breaking case: races, retries, multi-writer state machines, parsers, unsafe code. |
| Needs | A verification tool the repo's developers can install (TLA+ or Quint for orderings, a code-level verifier or prover otherwise). Subagents (`code`, to follow the new skill cold). |
| Returns | A PR with `.agents/skills/verify-<area>/` (linked into `.claude/skills/`), its model or harness, a coverage record with a sync commit, proof the check catches a scratch break, and any bugs it found as plain-word counterexamples. It doesn't change product code. |
| Example | `/create-formal-verification-skill model-check the job claim and retry logic in worker/` |

### maintain-formal-verification-skill

| | |
|---|---|
| Use for | After merges or refactors that touched verified code without rerunning its check. |
| Needs | A formal `verify-<area>` skill. Subagents (`explorer`, one per check, when many files changed). |
| Returns | One outcome per check (**in sync**, **updated**, **bug** or **blocked**), what changed in the verification and why, the break that proves each updated check can still fail, and bugs with the commit that introduced them. Verification updates ship in their own PR. |
| Example | `/maintain-formal-verification-skill is the claim model still true to the code?` |

### swarm

| | |
|---|---|
| Use for | Many parallel lanes: covering every package or feature, fuzzing a change, live checks at a PR head, or enough perf samples to trust a number. |
| Needs | Subagents (`explorer` to read, drive or measure; `code` to write). Cloud agents if your tool has them, for lanes that run the app. |
| Returns | One report: a result table, one line per proven issue with evidence, gaps and dropouts, and which models and environments ran. |
| Example | `/swarm run the checkout perf probe 10 times on main and on this branch, interleaved` |

## Design and plan

### architect

| | |
|---|---|
| Use for | Designing before code: a new module, a one-way-door API or schema, anything where the first shape you try might be wrong. |
| Needs | **how**, **why** and **arena**. |
| Returns | The caller's usage first, then a type sketch (types and signatures with unimplemented bodies) and a one-page rationale: problem, usage, shape, synthesis decision, trade-offs, alternatives, open questions, next step. Run alone, it then implements against the sketch. Called from a playbook, it stops after the sketch. |
| Example | `/architect a rate limiter for the public api. prototype the two strongest shapes first.` |

### arena

| | |
|---|---|
| Use for | Several attempts at one artifact, judged against a rubric, when one attempt would lock in the wrong shape. **architect** uses it for sketches. |
| Needs | Subagents: one per `reviewers` entry, plus a judge on a different model. |
| Returns | One synthesized artifact and a note: the base and why, the judge's verdict, each graft and where it came from, what was rejected. |
| Example | `/arena write the public README for the new sdk` |

### technical-writing

| | |
|---|---|
| Use for | Docs, READMEs, design docs, plans, PR bodies and commit messages. Also README-first planning: write the docs a user would read, then build to them. |
| Needs | Nothing. Pairs with **unslop**. |
| Returns | The text, in one Diátaxis mode per document (tutorial, how-to, reference or explanation). |
| Example | `/technical-writing write the tutorial for the new virtualization package before we build it` |

### Multi-phase plan (a beau-mode playbook)

| | |
|---|---|
| Use for | Turning an agreed design into small, verifiable PRs: "turn this design into a plan". |
| Needs | A settled design. A `verify-<app>` skill for the live checks, or a first PR that creates one. |
| Returns | A plan file where every PR has files, build steps, what you'll see, and unit, live (3 to 10 lanes, the first against trunk) and perf checks, plus the output of `beau-mode/scripts/check-plan.py`. It doesn't implement anything. |
| Example | `/beau-mode turn this design into a plan. small, verifiable PRs.` |

## Build a product

### scaffold-product

| | |
|---|---|
| Use for | Starting a product repo, or adopting an existing repo that predates this workflow: "scaffold this repo", "adopt pkb into beau-mode". |
| Needs | For a new product, answers about the problem and goals. For an existing repo, its code and history. |
| Returns | `docs/VISION.md` (goals G1, G2...), `docs/DECISIONS.md`, phase specs in `docs/phases/` (each an ideal state with three levels, criteria and anti-criteria with probes), `ROADMAP.md`, `HUMAN_TASKS.md`, `IDEAS.md`, an AGENTS.md that names the `verify-<app>` skill, and the output of `scaffold-product/scripts/check-product.py`. In adopt mode, also a table mapping old docs to new ones. It also upgrades a repo whose specs use the older `## Acceptance` format. |
| Example | `/scaffold-product adopt this repo. it predates beau-mode.` |

### project-goals

| | |
|---|---|
| Use for | Saying how a project and its subsystems measure success, or reading where they stand today. |
| Needs | Answers from the owner for anything the repo doesn't already show. |
| Returns | The goals table and an optional Subsystems table in `docs/VISION.md`, with readings from measures it ran, and what is still `not measured`. |
| Example | `/project-goals how do we measure success here, and where do we stand?` |

### design-principles

| | |
|---|---|
| Use for | Writing a project's own decision principles, deciding a call from them, or testing whether agents holding them choose as you would. |
| Needs | Calls you already made (`docs/DECISIONS.md`, reviews, reverts). Subagents for the test. |
| Returns | Drafts for you to confirm in `docs/VISION.md`; or the call with the principle that settled it, or a question when none does; or matches with and without the principles, with each miss explained. |
| Example | `/design-principles write ours from the decisions we've made so far` |

### empirical-research

| | |
|---|---|
| Use for | A post, tool, request or hunch you might adopt. |
| Needs | The source. It works best when the project has goals and principles written down. |
| Returns | Adopt, adapt, reject or not proven for each claim, with the check that was run and its result, and at most three next steps. |
| Example | `/empirical-research should we adopt what this post describes? <link>` |

### Product phase (a beau-mode playbook)

| | |
|---|---|
| Use for | Moving one phase one step: Not started → Specced → Planned → Building → Gated → Done, working from the spec's failing criteria. Also adding a feature to a done phase as new criteria. |
| Needs | A repo with the scaffold-product layout. Without one, it runs scaffold-product first. |
| Returns | The next step only: a spec, a plan (via Multi-phase plan), a PR, or the gate closed, with each criterion it moved and its evidence, the criteria still failing, and `ROADMAP.md` updated to match. |
| Example | `/beau-mode advance docs/phases/P2-digests.md` |

## Review and trails

### interrogate

| | |
|---|---|
| Use for | A skeptical review of a diff, branch or PR before shipping something risky or contested. Not for abstract plans. |
| Needs | Subagents (`reviewers`, ideally two model families) and git worktrees for their repros. |
| Returns | Intent, one line per adversary with its model, then only the findings a rerun proved (command, output, how it breaks the intent) and a count of dropped findings. Style and speculative risks don't survive. It doesn't edit unless you ask. |
| Example | `/interrogate review this branch skeptically. no nitpicks unless it's a real bug.` |

### show-me-your-work

| | |
|---|---|
| Use for | Long, unattended or multi-phase work, and "catch me up on what you did". |
| Needs | The `ledger` CLI (agentfiles installs it) and subagents (a reviewer on a different model). |
| Returns | A hash-chained decision trail in the project's ledger (`.audit/runs/<run-id>/`, one entry per decision with why, evidence and result, checked by `ledger verify` and CI) and a catch-up reply that ends with an **Attention** section from the other model. |
| Example | `/show-me-your-work catch me up` |

### debrief

| | |
|---|---|
| Use for | Closing out work for the human: "what did we just do", "what's next and why", "write the release note", and the end of any work that ships a change. |
| Needs | Nothing. `debrief.py` is standard-library Python 3.9+. |
| Returns | A brief in four parts (goal and what changed; each claim with its check, commit, kept record and what stays unchecked; next items with source, why now and impact; the release note), kept as `.changes/<date>-<slug>.json` when a change ships. `debrief.py check` refuses a VERIFIED claim with nothing kept, and `debrief.py notes` prints release notes from every record. |
| Example | `/debrief` |

### figure-it-out

| | |
|---|---|
| Use for | Large or cross-cutting work no playbook fits, especially work you'll review after stepping away. |
| Needs | **show-me-your-work** for the trail. |
| Returns | The playbook it designed for the task, the rigor level and why, the trail path, what's verified and what's open. |
| Example | `/figure-it-out migrate every service off the old auth client. i'll review in the morning.` |

## Get better over time

### reflect

| | |
|---|---|
| Use for | After a session that taught something: "capture what we learned". |
| Needs | This session's transcript (it finds it). Subagents: three reviewers and a synthesizer. |
| Returns | **Accepted**, **Rejected** and **Backlog** lists. Nothing changes until you approve. Approved edits to bstack go to your agent-kit checkout as a branch. |
| Example | `/reflect that took too long. what should the next run do differently?` |

### correct

| | |
|---|---|
| Use for | A mistake agents keep repeating in a repo. |
| Needs | The repo and examples of the mistake. |
| Returns | Each mistake class with evidence, the fix at the strongest level that holds (architecture, then types, then a lint or CI check, then a test, then docs), and proof the new check fails on a real past mistake. |
| Example | `/correct agents keep calling the database client directly instead of the repository layer` |

### unslop

| | |
|---|---|
| Use for | Any prose: replies, docs, PR bodies, commit messages, skill files. beau-mode applies it to every reply. |
| Needs | Nothing. |
| Returns | The text with AI writing tells removed (filler, inflated words, em dashes, padding, vague metaphors). |
| Example | `/unslop tighten this PR description` |

### no-comments

| | |
|---|---|
| Use for | The comments a change adds, before review of agent-written code. |
| Needs | A diff or a list of files. One subagent (`code`), the `comment-sicko` agent where the tool has named agents. |
| Returns | Comments deleted outside a short keep-list, the code that leaned on them fixed at the root, and an offer to turn each "do not remove" note into a type, a test or a check. `comments.py --base origin/main` fails when a diff adds a comment to a Python file. |
| Example | `/no-comments` |
