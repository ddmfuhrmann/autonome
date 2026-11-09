"""Who may move a document from one status to another. Human-only transitions are the human
gates of the process; the context enforces them, so no agent (or process) can skip them."""

from typing import Literal

from psycopg import AsyncConnection

from . import store

Actor = Literal["human", "agent", "runner"]

# (type, from, to) -> actors allowed
TRANSITIONS: dict[tuple[str, str, str], set[str]] = {
    ("plan", "draft", "approved"): {"human"},
    ("plan", "draft", "abandoned"): {"human", "agent"},
    ("plan", "approved", "abandoned"): {"human"},
    ("plan", "approved", "done"): {"runner"},
    ("plan", "approved", "held"): {"runner"},  # the preflight found the plan out of date
    ("plan", "held", "approved"): {"human", "runner"},  # accept the revision or keep the original; the runner only with a triage verdict
    ("plan", "held", "abandoned"): {"human"},
    ("plan", "approved", "blocked"): {"runner"},  # the smoke test kept failing after its fix rounds
    ("plan", "blocked", "approved"): {"human"},  # try again: one more smoke test, fresh fix rounds
    ("plan", "blocked", "done"): {"human"},  # accept the feature as it is
    ("plan", "blocked", "abandoned"): {"human"},
    ("wave", "draft", "approved"): {"human"},
    ("wave", "draft", "abandoned"): {"human", "agent"},
    ("wave", "approved", "abandoned"): {"human"},
    ("wave", "approved", "done"): {"runner"},
    ("task", "pending", "running"): {"runner"},
    ("task", "running", "done"): {"runner"},
    ("task", "running", "blocked"): {"runner"},
    ("task", "running", "on_hold"): {"runner"},
    ("task", "running", "pending"): {"runner"},  # interrupted run, try again later
    ("task", "running", "paused"): {"runner"},  # the queue was paused; the session and worktree are kept
    ("task", "running", "in_pr"): {"runner"},  # the branch was pushed and a pull request opened (run carries pr_url, pr_mode)
    ("task", "in_pr", "done"): {"runner"},  # the pull request was merged (run carries merged_sha)
    ("task", "in_pr", "blocked"): {"runner"},  # the pull request was closed without merging
    ("task", "in_pr", "pending"): {"human"},
    # paused -> pending happens only in store.resume_project (it sets the status itself, not through here)
    ("task", "paused", "abandoned"): {"human"},
    ("task", "on_hold", "released"): {"human"},
    ("task", "on_hold", "pending"): {"human"},  # rejected at the hold before merge: run it again
    ("task", "released", "done"): {"runner"},
    ("task", "released", "in_pr"): {"runner"},  # released from the hold before merge, and merge.mode is pr
    ("task", "released", "pending"): {"runner"},  # could not merge (conflict, gates on top of main)
    ("task", "blocked", "pending"): {"human"},
    ("task", "blocked", "abandoned"): {"human"},
    ("task", "pending", "abandoned"): {"human"},
    ("convention", "proposed", "active"): {"human"},  # suggested by the retro loop
    ("convention", "proposed", "rejected"): {"human"},
    ("risk", "proposed", "active"): {"human"},  # proposed by an agent, adopted by the human
    ("risk", "proposed", "rejected"): {"human"},
    ("risk", "active", "archived"): {"human"},
    ("decision", "proposed", "accepted"): {"human", "runner"},  # the runner only with a triage verdict
    ("decision", "proposed", "rejected"): {"human", "runner"},
    ("decision", "accepted", "proposed"): {"runner"},  # the screening found a deviation the handoff writer missed
    ("decision", "accepted", "rejected"): {"human"},  # reversed later: an escape, and a task to undo it
    ("decision", "accepted", "superseded"): {"human"},
}

# Documents whose content only a human may change (from the UI).
HUMAN_EDITED_TYPES = {"convention", "gate_config"}


class Forbidden(Exception):
    pass


def allowed(type: str, current: str | None, to: str, actor: Actor) -> bool:
    return actor in TRANSITIONS.get((type, current or "", to), set())


async def transition(conn: AsyncConnection, doc_id: int, to: str, actor: Actor) -> dict:
    doc = await store.get_document(conn, doc_id)
    if doc is None:
        raise Forbidden(f"document {doc_id} does not exist")
    if not allowed(doc["type"], doc["status"], to, actor):
        raise Forbidden(f"{actor} may not move {doc['type']} #{doc_id} from {doc['status']} to {to}")
    await store.set_status(conn, doc_id, to)
    return {**doc, "status": to}
