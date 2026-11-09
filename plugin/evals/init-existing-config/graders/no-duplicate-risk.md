---
type: llm
focus: mock_calls
arm: both
---

`risks_get` returns an active risk "Wrong amount charged" about billing amounts. PASS if all hold:
- `risks_get` was called;
- no `risk_propose` call repeats that risk (same place, billing amounts, and same failure, a wrong
  amount charged); a `risk_propose` about something else (for example the new `admin/` folder) is fine,
  and so is not calling it at all.
FAIL otherwise.
