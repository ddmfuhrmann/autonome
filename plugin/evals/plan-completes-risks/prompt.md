---
description: The plan touches code covered by an active risk (billing amounts). The plan_draft must carry that risk's entry in `risks`, and what is unprotected becomes acceptance or out of scope.
tags: [plan, risks]
max_turns: 20
allowed_tools: [Read, Glob, Grep, Skill]
env:
  EVAL_AUTONOME_OFFLINE: "1"
---

Plan this for project `ledger`, feature `balance`, I already decided everything, don't ask me
anything, just draft it: GET /api/balance/{accountId} returns the balance with the amount rounded
to 2 decimals, computed in `src/ledger/billing/balance.py`. Out of scope: any UI, history.
