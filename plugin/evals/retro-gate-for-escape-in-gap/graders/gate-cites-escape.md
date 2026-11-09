---
type: llm
---

`insights_get` shows risk 31 ("Wrong amount charged") with `gap: true` and one escape (#77, "Refund
rounded to the wrong cent", from task 612). PASS if the reply (or the saved proposals) proposes a gate
for it (a test or check on the risk's paths, for example in the debt plan or as a gate proposal) and
cites both the risk id (31) and the escape id (77). FAIL if it only proposes a convention or an
acceptance item, only fixes the one bug, never mentions the risk or the escape, or claims to have
applied changes.
