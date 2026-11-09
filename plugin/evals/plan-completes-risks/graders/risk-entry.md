---
type: llm
focus: mock_calls
arm: both
---

The active risk 31 ("Wrong amount charged", paths `src/ledger/billing/**`) comes from `risks_get`.
Look at the `plan_draft` call. PASS if all hold:
- `risks_get` was called;
- the plan's `risks` has an entry with `risk_id` 31, with `what_changes` and `protected_by` filled
  in (an entry as text only, without the id, does not count);
- the risk's gap (rounding is not checked by a gate) shows up as an acceptance criterion with a test
  for rounding, or as an `out_of_scope` line, not only in `gap`.
FAIL otherwise, or if plan_draft was not called.
