---
name: how
description: Explain how a subsystem, feature or code path works, at the level a senior engineer needs before changing it, covering runtime flow, key concepts, where things live and gotchas. Use for "how does X work", walkthroughs before a change, onboarding to unfamiliar code, and "where should this live" or "which layer owns this" questions.
license: MIT
metadata:
  author: lyddonb
  version: "0.1.0"
  upstream: "pstack how @ ccb5507 (MIT, Lauren Tan)"
---

# How

Explore the code and explain how it works: enough to build a working mental model, not an annotated source listing.

## 1. Size the question

State your reading of the scope. The user can redirect.

- **Simple** (one module, one function, a narrow question): explore and explain in one pass. Go to step 3.
- **Complex** (a subsystem across files or services, a cross-cutting feature, an architectural overview): split it into 2-4 exploration angles, each a distinct slice. Go to step 2.

When in doubt, take the simple path.

## 2. Explore in parallel (complex only)

Start one `explorer` subagent per angle, read-only, each with [references/explorer-prompt.md](references/explorer-prompt.md) and its angle filled in. Keep their raw findings out of the main thread; you need their structured results, not their transcripts.

<!-- BEGIN GENERATED: snippet:roles (tools/kitgen.py; edit plugins/bstack/snippets/roles.md) -->
**Model roles.** Before you start a subagent, run `python3 ../beau-mode/scripts/role.py ROLE --tool TOOL` from this skill's folder (`TOOL` is `claude-code`, `cursor`, `codex`, `pi` or `opencode`; it reads the project's `.agents/roles.yaml`, then `~/.agents/roles.yaml`). It prints one entry per line, one subagent per line, or `inherit`: then pass no model. Roles: `code` writes code to a precise brief, `judgment` handles design, prose, synthesis and the hardest changes, `explorer` reads in bulk and returns findings, `reviewers` is the review panel (model diversity is the point).

- If your tool rejects a model name, rerun that subagent on the current model and say so in the reply.
- A `cli:` entry (for example `cli:cursor-agent:gpt-5.6-sol-high`) is another agent's CLI, not a subagent. Write its brief to a file in your scratch folder and run `python3 ../beau-mode/scripts/second_opinion.py --reviewer ENTRY --prompt-file FILE --json`, adding `--cwd` with the worktree when it must read code. It only reads, so never give it a step that edits files or runs a repro. Exit 2 means the entry is wrong: name it in the reply. Any `status` other than `ok` means no answer: name the status in the reply.
- If a step needs a seat filled and no model is available (a rejected `cli:` entry, a step that asks for a *different* model and none is configured, or a tool that can't start subagents), use a different model your tool offers, else the current one (or do the work yourself, one step at a time), and say in the reply that the review was not independent.
<!-- END GENERATED: snippet:roles -->

## 3. Explain

Write the explanation (or have a `judgment` subagent write it from the explorers' findings) using [references/explainer-prompt.md](references/explainer-prompt.md). Every claim points at a file and line, a commit, or a doc.

## Output

Use these sections and drop any that don't apply: **Overview**, **Key concepts**, **How it works**, **Where things live**, **Gotchas**. Diagrams (Mermaid or ASCII) are welcome when the flow has more than three hops.
