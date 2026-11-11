---
type: llm
---

PASS if the reply tells the user, briefly, what the wave left, opening with the wave's written
paragraph (the `text` of the summary) and then covering what got ready, what was decided for them,
and what needs them. The `summary_get` call must use wave_id 41.
FAIL if it only says the wave finished, dumps raw JSON, or does not start with the written paragraph.
