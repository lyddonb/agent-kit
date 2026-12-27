---
id: opening-a-pr
title: Opening a PR
when: "The last step of every playbook that changes code."
source: pstack/skills/poteto-mode/playbooks/opening-a-pr.md @ ccb5507, goal in Why from 246bc50
---

# Opening a PR

1. **Branch.** Work on a branch or worktree off the default branch, never on it. Give parallel subagents their own worktrees.
2. **Commits.** Commit as you go, then rebase into small ordered commits that each tell one step of the story and each pass checks. Subjects are Conventional Commits (`type(scope): subject`).
3. **Review once, at the size the diff calls for.** When the change works and its tests pass, read `git diff --stat` yourself for files that don't belong. Then run `python3 <beau-mode skill folder>/scripts/review_size.py` in the worktree and do what it answers. Add `--risk KIND` when the change is risky in a way its paths don't show, such as a check that refuses bad input (`guard`) or code that runs at the same time as other writers (`concurrency`).
   - `none`: start no reviewer. The tests and **verify-work** are the proof.
   - `one`: one subagent on the first `reviewers` entry, with the printed brief, its blanks filled in and nothing added. A list of things to hunt for gets you findings to match the list.
   - `panel`: the **interrogate** skill.

   Rerun each finding. Fix it only when the rerun proves that this change breaks its goal, and add a test that fails without the fix. That test is the check on the fix, so don't start a second review. Drop everything else, latent risks included. A failure the base has too gets one line in your reply. If the reviewer hasn't answered by the time everything else is done, go on without it and say so. Review more than this only when the user or an approved charter asks for it.
4. **Stamp each commit.** Once the commits are final, each one carries exactly one `Verified:` git trailer. It names the strongest check that passed on what that commit changes:
   - `Verified: receipt <run-id>`: a receipt's probe ran on this commit, and that ledger run holds its VERIFIED receipt.
   - `Verified: verify-work`: **verify-work** returned VERIFIED for the behavior the commit changes.
   - `Verified: tests`: the project's tests passed with the commit, and nothing stronger ran.
   - `Verified: none <reason>`: nothing checked it. An honest `none` is fine. A stamp that claims more than ran is not.

   Add it with `git commit --trailer 'Verified: tests'`. A receipt names its commit, so stamp that commit `receipt <run-id>` before you run its probe and don't rewrite it afterward. If the probe fails, fix the stamp along with the code, then run the probe again. Before you push, run `debrief.py check --base <base>` (step 5): it lints every commit's subject and trailer and prints the amend command for each one it fails.
5. **Write the change record** with the **debrief** skill: one `.changes/<date>-<slug>.json` per PR (none when the PR changes only bookkeeping files), written now that the hashes are final, passing its `check`, in its own commit (`docs(changes): record <slug>`, stamped `Verified: none record only`).
6. **Clean up before opening.** Remove debug leftovers. When the diff adds comments, run **no-comments** on it. Run **unslop** over the PR title, body and commit messages. In a public repo, run the **qualitydirector** skill's `leak-check` over the diff, PR body and commit messages when you have the books, and remove figures and paths read from your own machine or a private repo (leak-check doesn't match numbers). Report a proof as pass or fail, not as counts from your setup. A commit message can't be changed once it merges.
7. **Description.** A briefing, not a lab notebook. A reviewer with the diff should learn in under a minute why it exists, what it leaves out, what it could break and how you proved it. Use these `##` sections in order and drop any with nothing to say:
   - `## Why`: open with the user's goal, then the problem and approach, in one to three sentences.
   - `## What changed`: one to three bullets.
   - `## Scope`: what it covers and what it deliberately leaves out.
   - `## Trade-offs`: only rejected alternatives a reviewer would ask about.
   - `## Blast radius`: who or what it touches and why that is safe or risky.
   - `## Verification`: one to three bullets naming the real run and its outcome. One primary number for performance work. When the PR moves spec criteria, paste the output of `ledger receipts <run-id>` here as it is. Don't retype or trim the table: it is the record of which probes ran, and a criterion missing from it has no receipt.
   Link bulky evidence (logs, decision trails, screenshots) instead of pasting it. The record's claims and this section say the same thing: a claim the record marks `UNCHECKED` is not in Verification as proven.
8. **Size.** Prefer several narrow PRs to one wide one. Stack dependent PRs on each other's branches.
9. **Tracker.** Open a PR only when it is linked to an active tracker task. When that task completes, unlink the agent from it.
10. **Open it ready for review** only after every step above is done: opening hands the PR to a human who may merge it at once. A fix found after opening goes in a new PR, not a force-push. When main moves under an open PR, merge `origin/main` into the branch; never rebase and force-push it. When the PR bumps a version other sessions also bump (a plugin version, a changelog entry), fetch main and pick the number last, just before the PR goes ready. Open it not as a draft, with `gh pr create` or the tool's built-in PR feature. The exception is a unit PR in a Large work item run, which stays a draft until its review, if it gets one, is in. Post the URL and keep going; don't wait on CI unless asked. "Don't wait on CI" when opening does not mean call the tree green if the repo's post-merge deploy (or equivalent workflow on main) is red: after a merge to main, check that deploy once.
11. **Before any merge-ready or ready-to-merge claim**, run `python3 <beau-mode skill folder>/scripts/pr_ready.py <n>` (add `--repo OWNER/NAME` outside the checkout) and speak only from its output. It reads the live PR from `gh` and exits 0 only when the PR is open, not a draft, `mergeStateStatus` is `CLEAN`, and every check finished green. Otherwise it exits 1 and names each pending or red check and the merge state. Call a PR ready only after an exit 0, and quote its output in the reply. On exit 1, quote the lines it printed and say the PR is not ready. Exit 2 means `gh` failed, which is not a verdict, so make no claim about readiness. Run it again for each later claim, because the state moves.

**Reply:** the PR URL, a one-line summary, and the brief the **debrief** skill's `show` prints.
