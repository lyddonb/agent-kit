# Dry runs on a made-up repo (2026-12-28)

One fresh subagent per skill, on a small fixture with a README, two scripts and seven decisions. Below is the docs/VISION.md each one wrote.

## design-principles

### Vision

#### Goals

#### Non-goals (for now)

#### Principles

- **Trusted list over complete list.** Keep the report to links we are confident need fixing, even when a real dead link shows up a day late or not at all. (draft, from D1, D3, D6)
- **Writers can run it over speed and flexibility.** Keep it working on a writer's locked-down laptop and hard to break, even when that means slower crawling and fewer options. (draft, from D2, D5)

Asked to decide whether to accept a Flask dashboard, it returned the call to the owner because no principle was confirmed, and recommended declining because an accepted decision allows the standard library only.

## project-goals

### Vision

#### The problem

A docs site collects dead links, and the docs team needs to know which ones to fix (draft, from README.md).

#### Goals

| # | Goal | Good looks like | Measure | Lever | First move |
|---|---|---|---|---|---|
| G1 | The report lists the dead links on the site (draft, from README.md) | Not known (draft) | Share of known-dead links in a labelled set that the report lists (draft, from README.md). `not measured`: the repo has no labelled set (2026-12-28) | How pages are fetched and classified, including what is left out (D3, D6) (draft, from docs/DECISIONS.md) | Build a labelled set of live, dead, flaky, login-walled and redirecting links, and score the report against it (draft, from D1, D3, D6) |
| G2 | Every link the report lists is really dead (draft, from D1) | Not known (draft) | Share of listed links that are dead in the same labelled set (draft, from D1). `not measured` (2026-12-28) | The second-failure rule (D1) and dropping unclassifiable links (D3) (draft, from docs/DECISIONS.md) | Score the same labelled set over two runs, so a one-day failure is covered (draft, from D1) |
| G3 | The docs team can act on the report from one page on Monday (draft, from README.md, D4, D6) | Not known (draft) | Listed links fixed or removed before the next Monday's report (draft, from README.md). `not measured`: the repo keeps no past reports (2026-12-28) | What the report shows and leaves out (D6) (draft, from docs/DECISIONS.md) | Keep each Monday's report, so two weeks can be compared (draft, from README.md) |

#### Subsystems

| Subsystem | Serves | Measure | Good looks like | Must not get worse |
|---|---|---|---|---|
| Crawler (`crawl.py`) | G1, G2 | Precision and recall of its classification on the labelled set, scored before anything is left out of the report: `not measured`. `python3 crawl.py` prints `{"checked": 4, "dead": ["/b", "/d"], "seconds": 0.0}` from the fixed statuses in `data/pages.json` (2026-12-28), which shows it runs, not how accurate it is | Not known (draft) | Runs on the standard library alone (D2); the number of links left out as unclassifiable (D3) or hidden (D6): `not measured`, no such count is printed (2026-12-28) (draft, from docs/DECISIONS.md) |
| Reporter (`report.py`) | G3 | Listed links fixed within a week: `not measured`. `python3 report.py` prints `2 dead of 4`, then `/b` and `/d`, from the same fixture (2026-12-28) | Not known (draft) | No dead link is hidden just to shorten the page, beyond what D3 and D6 accept (draft, from docs/DECISIONS.md) |

#### Non-goals (for now)

- **Slack alerts or a daily email digest.** The team reads one page on Mondays (draft, from D4 and D7).
- **A config file.** Flags with defaults; writers broke the YAML config (draft, from D5).

#### Principles

- **Fewer false alarms over speed of reporting.** A real dead link may show up a day late (draft, from D1).
- **Runs on a locked-down laptop.** Standard library only, even at the cost of async crawling (draft, from D2).
- **Leave out what can't be classified, and say how many.** The list misses some dead links (draft, from D3).

## empirical-research

The idea: "loading pages.json with a streaming line-by-line JSONL reader instead of json.load makes this kind of tool much faster and use less memory on big sites".

First run: it rejected the idea because no goal asked for speed, though every goal was an unconfirmed draft. It measured nothing and wrote a decision nobody asked for. The skill was changed so that only confirmed goals can reject, and files are edited only on request.

Second run, a new agent on the changed skill: it wrote its bar first, then measured on generated data. The line reader was slower at 100,000 and 1,000,000 rows and used much less memory. Cut at a line boundary, the file loaded with no error and lost half its rows, where `json.load` failed. Verdict: reject. It edited nothing in the repo.
