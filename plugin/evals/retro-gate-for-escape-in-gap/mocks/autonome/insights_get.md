{
  "handoffs": 12,
  "adherence": [
    {"feature": "checkout", "layer": "domain", "avg": 0.9, "n": 6}
  ],
  "plan_items": {
    "checkout": {"done": 14}
  },
  "gates": [
    {"gate": "test", "runs": 30, "failures": 1, "avg_ms": 40000}
  ],
  "repeated_failures": [],
  "retries_per_task": {"tasks": 9, "avg": 0.2, "max": 1},
  "task_outcomes": {"done": 9},
  "blocked": [],
  "friction_clusters": [],
  "heavy_conventions": [],
  "convention_effects": [],
  "loose_ends": [],
  "review_findings": [],
  "risks": {
    "since": "2026-10-20T12:00:00+00:00",
    "items": [
      {
        "risk_id": 31,
        "title": "Wrong amount charged",
        "gap": true,
        "escapes": [
          {"escape_id": 77, "title": "Refund rounded to the wrong cent", "source": "after_merge_fix", "source_id": "612"}
        ]
      }
    ]
  }
}
