# spend-snapshot, followed by a fresh session (2026-12-03)

A subagent with no other context read spend-snapshot's SKILL.md at 3e4f915 (a28eaef after the rebase onto main) and answered "what does adding two tier 3 runs a week cost?" against the owner's private books. Figures are left out here because the books are private.

- It ran two commands: `books.py summary --month M --json` and `books.py forecast BOOKS --runs 3=2 --json`.
- The reply quoted forecast's lines. Cash stayed unchanged because the plans are flat subscriptions. Tier 3's API-equivalent line moved by the two added runs a week and was flagged as resting on a single run. Tier 2 did not move.
- Cash and API-equivalent were never added together.
- Not a plugin-loaded session: the subagent read the file directly. verify-kit covers the plugin load separately.
