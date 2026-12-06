# Architecture brief 2026-12-06

## Headline

2 live risks: 1 at P0 and 1 at P1. Heartbeat 2026-12-04.

## Risks

- `A7`, score 48, tier P0: the `nightly` job has no alert.
- `A9`, score 20, tier P1.

<details><summary>summary.json</summary>

```json
{
  "version": 1,
  "counts": {
    "live": 2,
    "by_tier": {
      "P0": 1,
      "P1": 1
    }
  },
  "observations": {
    "heartbeat": "2026-12-04"
  },
  "risks": [
    {
      "id": "A7",
      "score": 48,
      "tier": "P0"
    },
    {
      "id": "A9",
      "score": 20,
      "tier": "P1"
    }
  ]
}
```

</details>
