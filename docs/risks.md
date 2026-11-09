# Risks

A risk is something that matters to you in the product, in product language: "a wrong amount is
charged", "a customer sees another customer's data". Conventions say how to build; risks say what
matters, and are read by you.

## What a risk has

- **Where**: the paths (globs) and features it lives in. Written by you, or proposed by an agent and
  accepted by you.
- **What can go wrong**: the failure in a sentence. Same authorship.
- **How we are protected**: written by the docs role, from the gates and conventions that cover the
  risk and the escapes it had. The calculated list of controls sits beside it as the source; a risk
  with no gate whose `when` meets its paths is marked as a **gap**.
- **Already slipped through**: the escapes tied to it.

A risk starts `proposed` and only you make it active, like a convention.

## Levels

- **decides**: the agents decide alone; the summary only counts what happened.
- **shows**: every decision and escape on the risk is shown to you, afterwards.

No risk and no level ever holds up a merge.

## Escapes

An escape is a correction that was born after the merge: a task that needs a fix (after-merge
review), an accepted decision you rejected later, a red main or a failed smoke test, or a bug brought
to the plan. Each one keeps its source and source id, and the same source never makes two escapes.
Its risks come from the files it touched.

## How the agents use them

- **Plan**: every plan that touches an active risk has a section for it.
- **Handoff**: each decision recorded from a session carries the ids of the risks whose paths the
  session changed (`risks`). The handoff writer writes no new text for it; the hook sends the files
  from git.
- **Retro**: reads `insights_get` -> `risks`, per active risk the escapes since the last wave began
  and whether it has a gap. An escape in a risk with a gap becomes a gate proposal; an escape in a
  risk with no gap becomes a convention or an acceptance item. Always citing the risk and escape ids.

## Where to see them

The Risks page of the UI lists each risk with its controls, gaps and escapes.
