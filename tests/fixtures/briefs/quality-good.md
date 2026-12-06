# Quality brief 2026-11-29

## Headline

Week 2026-11-23: `alpha` suite median is 41200 ms, nothing needs attention.

## Time

| repo | median | p95 |
|---|---|---|
| `alpha` | 41200 ms | 58000 ms |

Slowest: `tests.test_sync.SyncTest.test_big` (`mean_ms` 8484 ms). The suite moved -12% against the prior four weeks (see Q3).

## Proposals

1. Move `tests.test_sync.SyncTest.test_big` (`mean_ms` 8484 ms) to a nightly job. Asks Q4.
2. Set a timeout on the `test` job of `alpha`; `job_ms.p95` is 612000 ms. Asks Q5.

## Questions

- Q4, Q5

<details><summary>summary.json</summary>

```json
{
  "week": "2026-11-23",
  "repos": {
    "alpha": {
      "suite_ms": {
        "median": 41200,
        "p95": 58000
      },
      "lifecycle": {
        "runs": 14,
        "billed_ms": 9120000,
        "job_ms": {
          "p95": 612000
        }
      },
      "over_threshold": false,
      "flaky": []
    }
  },
  "slowest_tests": [
    {
      "id": "tests.test_sync.SyncTest.test_big",
      "mean_ms": 8484
    }
  ],
  "suite_ms_change": -12
}
```

</details>
