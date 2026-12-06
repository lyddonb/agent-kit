# Quality brief 2026-11-22

## Headline

Week 2026-11-23: `alpha` job p95 is 612000 ms and 3 jobs have no timeout.

## Proposals

1. Set a timeout of 21 minutes on the `test` job of `alpha`: twice the larger `job_ms.p95` (612000 ms), rounded up. Asks Q5.
2. Cancel superseded pull-request runs in `ci`; about 43% of runs are superseded. Asks Q6.
3. Cache the install step. Asks Q7.
4. Move `tests.test_sync.SyncTest.test_big` (`mean_ms` 8484 ms) to a nightly job. Asks Q8.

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
