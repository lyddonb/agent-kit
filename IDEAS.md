# Ideas

Possibilities that are not worth a roadmap slot yet. No commitment, no priority.
Promote one to [ROADMAP.md](ROADMAP.md) when there is a concrete need.

## Skills to consider writing
- **`one-on-one-prep`** — pull a direct report's recent PRs/tickets and prior notes into an agenda.
- **`incident-postmortem`** — blameless postmortem from a timeline and chat export.
- **`estimate-review`** — sanity-check a project estimate against scope, risks, and team capacity.
- **`eng-metrics-narrative`** — turn DORA or cycle-time numbers into a leadership update.
- **`pkm-capture`** — file meeting notes and decisions into an Obsidian vault with the right links.
- **`aec-domain-primer`** — preconstruction and cost-management vocabulary for agents working in
  construction-tech code (probably belongs in a private repo).

## Packaging ideas
- **Skill "tiers" via tags** — mark skills `core` vs `experimental` in `metadata` so consumers can
  filter. Wait until there are enough skills to need it.
- **Generate an `AGENTS.md` snippet** listing installed skills for tools that do not auto-discover them.
- **Gemini CLI extension manifest** (`gemini-extension.json`) from `kit.yaml`; obra/superpowers ships one.
- **Antigravity / Devin / Kimi plugin manifests** — superpowers ships manifests for many more clients;
  add only if you start using one of them.
- **Per-skill READMEs for humans**, generated from the frontmatter plus a "try it" prompt.

## Quality ideas
- **Description linter using an LLM** — score each description for "says what and when".
- **Token budget report** — use `claude plugin details` to track the always-on cost per plugin and fail CI
  if it jumps.
- **Cross-tool smoke test in containers** — run Codex/pi/OpenCode headless in CI against a fixture repo.
  Heavy; probably only worth it if this becomes widely used.

## bstack ideas
- **Dr Eggbot-style maintenance.** A small always-running agent per repo that tends the
  garden: notices repeated helpers, creeping lint suppressions, stale feature maps, and opens
  small cleanup PRs (pstack guide part 1). Needs R18's schedules first.
- **A `control-<app>` template.** A starter control CLI (subcommands, `--json`, `--dry-run`,
  rich `--help`) that `create-verification-skill` copies and fills, instead of writing one
  from scratch per repo.
- **Principle usage stats.** Count which principles agents cite in transcripts and which
  decisions they changed. Unused principles are candidates for deletion.
- **A "steer" cheat sheet.** One printable page of the 24 principle names with one-line
  triggers, for steering agents mid-task.
- **Per-project principle sets.** Let a project's `.agentfiles.yaml` exclude principles that
  don't apply there (for example `type-system-discipline` in a shell-script repo).
- **Write it up.** A public post on adapting pstack to work across agents, once it has been
  used for a while.
- **Mode for reviewing other people's PRs.** A playbook that reviews a teammate's PR the way
  you would, using `interrogate` plus your team's conventions from the KB.
- **verify-kit drives the R32 hooks** (from the R32 run's reflect, 2026-11-27). The commit gate
  and the Stop hook aren't in verify-kit's feature map, so the run wrote its own headless probes.
  Those probes found two faults the unit tests missed: an origin URL rewritten by git's
  `insteadOf` (`git@github.com:/owner`) and a probe whose own tool allowlist refused the
  commit. Add both features through maintain-verification-skill, with those two cases.
- **waiting.py shows a PR's merge state** (same source). Beau found two PR conflicts before the
  agent did. Read `mergeable,mergeStateStatus` from `gh pr list` and list a conflicted PR as
  waiting on its author, not on review.
- **Plugin versions picked at merge, not per branch** (same source). Parallel sessions bumped
  bstack to the same number twice in one day, each time costing a renumber and a full test
  run. Either a check that fails when a PR's `kit.yaml` version isn't above main's, or a
  merge-time step that renumbers the bump and its `changes.yaml` entry to main plus one.

## From "How to effectively debug with agents when you no longer read or understand the code" (2026-11-16)
Cindy Sridharan's framework is built as the `root-cause` skill. Tuning it and default data
collection are on the roadmap (R36, R37). Not committed to:
- **Develop in production.** Read-only production telemetry is fine today; anything more needs its
  own charter and the `deploy` gate.
- **Ledger the case.** Write each case event into agent-ledger too, so `ledger scan` checks it.
  Wait for an unattended debugging run that needs it.

## From "Steering AI Beyond Automation" (2026-11-15)

Ideas from Narayanan and Unger's [essay](https://www.normaltech.ai/p/steering-ai-beyond-automation) on collaboration over full automation.
Context and reasoning: [notes in agent-ledger](https://github.com/lyddonb/agent-ledger/blob/main/docs/notes/steering-beyond-automation.md). The ledger side (`steer`,
`disagreement` entries, `ledger stats`) lives in agent-ledger's IDEAS.md.

- **Mid-run steering in the Large work item playbook.** Today the human approves a charter,
  answers gates the agent raises, and merges. Add a step that checks for human `steer`
  entries between units and follows them, once agent-ledger has the entry type.
- **An `interactive` role for attended work.** For tier 1 work while the human is present, a
  fast model holds the conversation and hands deep work to `code` and `judgment` subagents in
  the background, so the human keeps flow instead of waiting on a slow agent. This is the real
  conflict D11 asks for before adding a role: latency against depth. Needs the role in
  agentfiles too.
- **Teach at seal.** An optional step at the end of a Large work item that runs `teach` over the
  ledger, so the human comes out of a run understanding the change, not only having approved it.
- **Say why the tiers trade autonomy for reliability.** The essay's trilemma (fully autonomous,
  reliable at high stakes, general-purpose: pick two) is the reason tier 3 has more gates and
  reviews. One sentence in the Large work item playbook would make that explicit.
- **Record disagreement.** When beau-mode stops because the evidence rules out the change the
  human asked for, record it as a `disagreement` entry so we can later see how often the agent
  was right to push back.
- **Ambient caution for Dr Eggbot.** The always-running maintenance agent above is what the
  essay calls an ambient agent. Give it its own charter covering what it may read and who it
  may message, beyond the `outbound-message` gate.

## From "intent over steps" (2026-11-16)

From a thread on running an agent system on intent, ideal states and evals instead of
step-by-step instructions. Context and the full mapping to this repo:
[notes in agent-ledger](https://github.com/lyddonb/agent-ledger/blob/main/docs/notes/intent-over-steps.md). The ideal-state spec landed in bstack 0.11.0; R21 to R26
in the roadmap carry the next parts.

- **A notifier for scheduled jobs.** Now ROADMAP R47, narrowed to a list of what waits on Beau.
  A notifier that messages him can read R47's output later.
- **"Should work" is not a status.** A check in `unslop` or `verify-work` that flags replies
  and PR bodies claiming something works without a VERIFIED result or a receipt.
- **Hillclimb on the books.** R17's Hillclimb playbook, fed from the quality books and the
  CFO books: pick one number below target, run experiments, keep only what the numbers support.
- **A pointer to life goals, not the goals themselves.** A private profile could point
  agents at the goals in the PKM vault, so a project's VISION.md can say which life goal it
  serves. Keep the content out of this public repo.
- **The surprising level as an eval target.** Collect the "Surprising" lines from shipped
  specs and see which ones actually happened, to learn whether level 3 steers anything.

## From "How the Claude Code team thinks about verification" (2026-11-16)

Addy Osmani's post on how the Claude Code team verifies agent-written code. What we committed
to is in the roadmap's Verification loops section (R27 to R35). Not committed to:

- **Checks written by code owners.** The owner of a path writes the check for it and tunes it
  until it flags what they would. Worth it with more than one owner. One person owns
  everything here today.
- **A daily reviewer eval.** The post's team replays past incidents against the reviewer every
  day. R34 replays when an escape is booked, which fits this volume.
- **`/goal` as the cheap-checks loop.** Lighter than R32's Stop hook, but a small model reading
  the transcript decides when the goal is met. The kit takes verdicts from exit codes.
- **Pre-existing means not the author's problem.** The post's reviewer doesn't hold an author
  to a bug that was already there. beau-mode's "green means every check" is stricter and stays;
  R33 only tags such findings so the fix gets its own PR.
- **Deleting a flaky test outright.** The post lets the agent delete a flake it can't
  root-cause and write down why. Here that is at most a proposal (R35).
- **Rounds to green in the books.** CI attempts per PR head and how often the first push is
  red. Needs the branch or PR number in `runs.csv`, a books layout change, so wait until R32
  needs the number.
- **Verify-skill health in the books.** Duration and pass rate of each `verify-<app>` run,
  read from receipts, once R27's skills have run for a few weeks.

## From "Our Claude skills and guidance, six months later" (2026-11-19)

Akshay's [post](https://akshay.co/posts/our-claude-skills-and-guidance-six-months-later/) on
running a skill marketplace like production code. What we committed to is in the roadmap's
Skill ops section (R38 to R41, and R25's method). Not committed to:

- **A judge model for the verdicts a rule can't decide.** The post scores some criteria with a
  judge. R38 leaves those rows `unjudged`, and verdicts here come from rules and exit codes
  until Beau says otherwise.
- **A per-skill health score.** One number per skill and a dashboard. At this size one section
  in the weekly brief is enough.
- **Auto-merged maintenance PRs.** The post's maintenance job pushes new rules onto old skills.
  The Quality Director proposes and never acts.
- **A nightly verdict on every invocation.** R38 runs weekly and deterministic first. Go nightly
  only if a week turns out to be too slow to catch a harmful skill.

## Fewer pure unit tests for agent-written code (2026-11-21)

Beau's hypothesis, not tested yet: a pure unit test (one function or class, collaborators
mocked) is worth less when agents write and change the code, so we should be stricter about
how many get written and how many we keep. Investigate before changing any rule.

- **Measure it first.** R28 groups cost and catches by test kind. After a few weeks of books,
  compare unit tests with e2e, property and differential tests: catches per second of run time,
  and how many unit tests have never failed on a PR.
- **Expect the answer to differ by language.** Where a strong type system or formal verification
  (`create-formal-verification-skill`) already rules out a class of bug, a unit test for that
  class is paid for twice. A dynamic language with weak types needs more of them. So any limit
  is a per-language default, not one number.
- **A stricter rule for writing and keeping.** If the numbers agree: the playbooks ask a new unit
  test to name the bug it catches that the types, a property test or the `verify-<app>` skill
  would miss, and the Quality Director proposes retiring unit tests that have caught nothing.
  It proposes and never acts.
- **Reading.** In the KB: "Spec-Driven PBT" (saved 2026-11-14) on agents deriving property tests
  from specs, and "Skeleton Coding" (saved 2026-11-08) on types and signatures as the spec.

## From "The context layer has a clutter problem" (2026-11-23)

Jennifer Smith's [article](https://x.com/scribeceo/status/2123460060299030733) and Matt
Stockton's [take](https://x.com/mstockton/status/2124282857401000353). What we committed to is in
the roadmap's Context loading section (R42, R43, and R23's `misled_by`). Not committed to:

- **Shadow-to-skill.** A person does a task while an agent reads the transcript and asks
  questions as it goes (`grilling` turned around), then drafts a skill with the session as its
  evidence. Stockton's cheap way to turn tacit SOPs into skills. Fits writing team SOPs at work
  better than the kit itself.
- **Screen recordings as agent context.** Scribe's product. Coding agents already leave better
  traces: ledger trails, receipts and `.changes/` records.

## From "How DoorDash reduced LLM search costs by 98% without losing accuracy" (2026-11-30)

DoorDash's [post](https://careersatdoordash.com/blog/how-doordash-reduced-llm-search-costs-by-98-without-losing-accuracy/)
moves web search out of the model API into a gateway: query in, normalized hits out, with an
exact and a semantic cache, provider fallback, and a cost line per query. Search spend fell about
98% at the same accuracy, and native search still won on recency-sensitive questions. The kit
makes no paid search calls today, so nothing here is committed:

- **A shared research cache across sessions.** Parallel sessions (parallel-next, swarm, research
  subagents) often look up the same docs. DoorDash's cache warmth compounds across workloads.
  Prioritize when the CFO books show web search or fetch as a real line item, or `book-skills`
  shows research skills leading token use.
- **If the kit ever ships a search MCP server, build it as a gateway.** Providers and their order
  in config, an exact cache with a TTL set by how fast the answer goes stale, and one CFO row per
  call with search cost apart from model cost. Not a model feature switched on.
- **Results go back as structured data, not prose.** With native search on, models ignored
  "answer only" instructions; a structured tool result kept the format. Applies to any skill
  that grounds a model on the web and expects a fixed output shape.
- **Set retrieval depth from an eval.** Their curve: big gain from 2 to 6 results, almost none
  past 6. A prior for any skill's search or KB depth, not a number to copy.

## From NVIDIA NeMo Guardrails 0.25.0 (2026-12-26)

[NeMo Guardrails](https://github.com/NVIDIA-NeMo/Guardrails) added a
[hooks server](https://docs.nvidia.com/nemo/guardrails/run-guardrailed-inference/using-hooks-server/overview):
a local service that checks a coding agent's tool calls before they run, from Claude Code's
`PreToolUse` hook or Codex's. Its policy is declarative (allowed and blocked tools by name and
argument, plus regex, CEL or an LLM judge per tool), and one policy serves every agent through a
thin adapter per tool. We don't run it: it's a daemon and a dependency, it has no observe mode,
and name-and-regex rules can't express what `push_gate.py` or `commit_gate.py` check. Not
committed to:

- **Tool rules in `policy.yaml`, read by one generic pre-tool hook.** Rules keyed by exact tool
  name: a blocked tool, a blocked argument, or a regex on one argument. Each rule has a check id,
  so the modes (`off`, `observe`, `enforce`), the would-block log and the two-blocks escape apply
  as they do to the R32 hooks. The default gates with no machine check could get one in observe:
  `secrets` (reads of `.env` and key files), `deploy`, `delete-data` (`rm -rf` outside the
  worktree, a forced push, `git branch -D`) and `new-dependency` (`pip install`, `uv add`,
  `npm install <pkg>`). Regex is bypassable, so these inform in observe and never stand in for a
  gate that waits for a person. No CEL (a dependency) and no LLM judge (a model call per tool
  call). Standard-library Python, fails open, like the other hooks.
- **The same gates in Codex: R6's concrete case.** Guardrails' docs say Codex has a `PreToolUse`
  command hook (0.124.0; from 0.129.0 it runs only after you trust it). If so, `push_gate.py` can
  run there, and a push to a default branch from Codex stops being unguarded. First proof, before
  any build: a throwaway Codex hook that denies one `Bash` call on the installed version. Codex
  sends edits as `apply_patch` with the patch in `command`, so rules keyed by Claude Code's
  `Write` and `Edit` don't carry over.
- **Config rules worth copying into the policy check.** An allowlist must say what happens to
  unlisted tools. A rule that names an argument its tool entry doesn't list is an error. An MCP
  tool is matched by its full `mcp__server__tool` name, never by a pattern.
- **Deny text names the tool, not the arguments.** Theirs gives the model the tool and a count of
  arguments. Check that our block messages say what to do next and never echo an argument that
  could hold a secret.

Prioritize when: R6's trigger is read as met by the Codex push gap, or the would-block log shows
agents doing something a default gate names with no check to catch it.

## From Lauren Tan's three skills (2026-12-28)

Her [post](https://x.com/poteto/status/2137630422595231887) says goals, principles and
empirical research may be the only skills needed in 2027, once you have enough of them and eval
them. The three skills are built (R78). Not committed to:

- **Goals and principles for the kit's own repos.** Agents working on agent-kit have a roadmap but
  no written goal to judge an idea against. Run `project-goals` and `design-principles` here.
  Beau has to answer and confirm.
- **Replay past decisions, with harder calls.** A first small replay on a private repo
  (2026-12-28) did not show that written goals and principles help: agents without them matched the
  owner's calls at least as often, and agents with them followed two rules past where the owner
  stops. Most of its calls were accepted recommendations, which are weak evidence. Repeat it
  once ten or so calls exist where Beau overrode an agent (R23's rejections would supply them).
- **beau-mode decides from confirmed principles before it asks.** Today every product or
  preference call goes to the human. Letting a confirmed principle settle a reversible one changes
  a core rule, so it waits for a replay that shows the principles help. The first one did not.
- **Principles where agents already look.** In R43 no run opened a principle file. A project's
  principles may need to sit in `AGENTS.md` itself, not one link away. Check it by looking at which
  files sessions open.
- **Retire skills that goals and principles make redundant.** The post's strongest claim, and
  untested. R25 already owns the method and R41 the usage numbers. Skills that hold a gate, a
  check or a record stay whatever the result.
