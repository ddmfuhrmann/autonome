"""What the history says about the process itself: the retro loop's input.

Facts come from data (gate runs, task outcomes, plan adherence in handoffs). Friction is free text,
so it is grouped by meaning: each item is embedded and similar items are clustered.
"""

import math
from collections import Counter, defaultdict
from datetime import UTC, datetime

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from . import briefing, risks, store
from .embed import Embedder
from .history import triage_entry

_SIMILAR = 0.82  # cosine similarity above which two friction items count as the same problem
_MAX_CLUSTER = 50  # a cluster stops growing here, so one blob cannot swallow every subject
_TOP = 20  # each list in the payload keeps this many items; `totals` has the full counts


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)) or 1)


async def _friction_clusters(items: list[dict], embedder: Embedder) -> list[dict]:
    """Each item joins the cluster whose first item (the seed) it is most like, else seeds a new one.
    Comparing with the seed, not a centroid that drifts with every item, keeps a cluster to one subject."""
    if not items:
        return []
    vectors = await embedder.embed([i["text"] for i in items], "document")
    clusters: list[dict] = []
    for item, vec in zip(items, vectors):
        open_ = [c for c in clusters if len(c["items"]) < _MAX_CLUSTER]
        best = max(open_, key=lambda c: _cosine(c["seed"], vec), default=None)
        if best and _cosine(best["seed"], vec) >= _SIMILAR:
            best["items"].append(item)
        else:
            clusters.append({"seed": vec, "items": [item]})
    repeated = [c for c in clusters if len({i["handoff_id"] for i in c["items"]}) >= 2]
    repeated.sort(key=lambda c: -len(c["items"]))
    return [{"size": len(c["items"]), "example": c["items"][0]["text"][:100],
             "features": sorted({i["feature"] for i in c["items"] if i["feature"]}),
             "handoffs": sorted({i["handoff_id"] for i in c["items"]})[:3]} for c in repeated]


def _when(value) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def _convention_effects(conventions: list[dict], tasks: list[dict], friction: list[dict],
                              embedder: Embedder) -> list[dict]:
    """For each active convention: did what it targets drop after it was adopted?"""
    if not conventions:
        return []
    rules = [f"{c['body'].get('title', '')}\n{c['body'].get('rule', '')}".strip() for c in conventions]
    rule_vecs = await embedder.embed(rules, "document") if friction else [[] for _ in conventions]
    friction_vecs = await embedder.embed([i["text"] for i in friction], "document") if friction else []
    effects = []
    for c, vec in zip(conventions, rule_vecs):
        since = _when(c["created_at"])
        title = (c["body"].get("title") or "").lower()
        if since is None or not title:
            continue
        before = after = tasks_after = 0
        for t in tasks:
            runs = t["body"].get("runs") or []
            if any((at := _when(r.get("at"))) and at > since for r in runs):
                tasks_after += 1
            for r in runs:
                at = _when(r.get("at"))
                if at is None:
                    continue
                for round_ in r.get("reviews") or [r.get("review") or {}]:
                    for f in round_.get("findings", []):
                        if (f.get("convention") or "").lower() == title or title in f.get("issue", "").lower():
                            if at > since:
                                after += 1
                            else:
                                before += 1
        f_before = f_after = 0
        for item, ivec in zip(friction, friction_vecs):
            at = _when(item["created_at"])
            if at is None or _cosine(vec, ivec) < _SIMILAR:
                continue
            if at > since:
                f_after += 1
            else:
                f_before += 1
        recurrences = after + f_after
        holding = True if tasks_after >= 3 and recurrences == 0 else False if recurrences >= 2 else None
        effects.append({"convention_id": c["id"], "title": c["body"].get("title"), "since": since.isoformat(),
                        "findings_before": before, "findings_after": after,
                        "friction_before": f_before, "friction_after": f_after,
                        "tasks_after": tasks_after, "holding": holding})
    effects.sort(key=lambda e: -(e["findings_after"] + e["friction_after"]))
    return effects[:30]


async def _triage(conn: AsyncConnection, project: str, tasks: list[dict]) -> dict:
    """How the triage judged deviations and what happened next."""
    decisions = {d["id"]: d for d in await store.list_documents(conn, project, type="decision", limit=None)
                 if d["body"].get("deviation")}
    judged = [e for d in decisions.values() if (e := triage_entry(d))]
    exhausted = [{"decision_id": d["id"], "title": d["body"].get("title"), "feature": d["feature"]}
                 for d in decisions.values() if d["body"].get("triage_exhausted")]
    conflicts = [{"decision_id": d["id"], "title": d["body"].get("title"), "feature": d["feature"],
                  "rule_conflict": ((d["body"].get("triage_history") or [{}])[-1].get("answers") or {}).get("rule_conflict")}
                 for d in decisions.values() if d["body"].get("triage_conflict")]
    undone = []
    for t in tasks:
        source = str(t["body"].get("source", ""))
        if t["status"] != "done" or not source.startswith("decision:") or not source[9:].isdigit():
            continue
        d = decisions.get(int(source[9:]))
        if not d or d["status"] != "rejected":
            continue
        runs = sorted(await store.gate_runs(conn, task_id=t["id"]), key=lambda r: r["id"])
        # The task's last run: the newest session's gates, the latest result of each.
        last = {r["gate"]: r["passed"] for r in runs if r["session_id"] == runs[-1]["session_id"]}
        undone.append({"decision_id": d["id"], "title": d["body"].get("title"), "feature": d["feature"],
                       "task_id": t["id"], "judged_by": (triage_entry(d) or {}).get("backend", "human"),
                       "gates_passed": all(last.values()) if last else None})
    rejected = Counter(d["feature"] for d in decisions.values() if d["status"] == "rejected" and d["feature"])
    return {"by_verdict": dict(Counter(j["verdict"] for j in judged)),
            "by_backend": dict(Counter(j["backend"] for j in judged)),
            "exhausted": exhausted, "conflicts": conflicts, "undone": undone,
            "recurring": [{"feature": f, "rejected": n} for f, n in rejected.most_common() if n >= 2]}


async def _risks(conn: AsyncConnection, project: str) -> dict:
    """Per active risk: the escapes since the last wave began and whether no gate covers it (`gap`)."""
    waves = await store.list_documents(conn, project, type="wave", limit=1)
    since = _when(waves[0]["created_at"]) if waves else None
    escapes = await store.list_documents(conn, project, type="escape", limit=None)
    out = []
    for r in await store.list_documents(conn, project, type="risk", status="active", limit=500):
        mine = [e for e in escapes if r["id"] in (e["body"].get("risks") or [])
                and (since is None or (_when(e["created_at"]) or since) >= since)]
        cov = await risks.coverage(conn, project, r)
        out.append({"risk_id": r["id"], "title": r["body"]["title"], "gap": cov["gap"],
                    "escapes": [{"escape_id": e["id"], "title": e["body"]["title"], "source": e["body"]["source"],
                                 "source_id": e["body"]["source_id"]} for e in mine]})
    return {"since": since.isoformat() if since else None, "items": out}


def parse_since(since: datetime | str | None) -> datetime | None:
    """`since` as a datetime; None when unset. A malformed value raises ValueError, never reads as no limit."""
    if not since:
        return None
    if (at := _when(since)) is None:
        raise ValueError(f"since must be an ISO date or datetime, got {since!r}")
    return at


async def _default_since(conn: AsyncConnection, project: str) -> datetime | None:
    """When the last finished wave began."""
    waves = await store.list_documents(conn, project, type="wave", status="done", limit=1)
    return _when(waves[0]["created_at"]) if waves else None


async def build(conn: AsyncConnection, project: str, embedder: Embedder, limit: int = 200,
                since: datetime | str | None = None) -> dict:
    """The process's recent history: from `since` (default: the start of the last finished wave) on.
    Lists keep their first `_TOP` items; `totals` has each list's full size."""
    since_at = parse_since(since) or await _default_since(conn, project)
    after = lambda d: since_at is None or (_when(d["created_at"]) or since_at) >= since_at
    all_handoffs = await store.list_documents(conn, project, type="handoff", limit=limit)
    handoffs = [h for h in all_handoffs if after(h)]

    adherence: dict[tuple, list[float]] = defaultdict(list)
    plan_items: dict[str, Counter] = defaultdict(Counter)
    friction: list[dict] = []
    all_friction = [{"text": f, "feature": h["feature"], "handoff_id": h["id"], "created_at": h["created_at"]}
                    for h in all_handoffs for f in h["body"].get("friction", [])]
    for h in handoffs:
        b = h["body"]
        for layer in h["layers"] or ["-"]:
            if b.get("adherence_score") is not None:
                adherence[(h["feature"] or "-", layer)].append(b["adherence_score"])
        for item in b.get("plan_adherence", []):
            plan_items[h["feature"] or "-"][item["status"]] += 1
        friction += [{"text": f, "feature": h["feature"], "handoff_id": h["id"],
                      "created_at": h["created_at"]} for f in b.get("friction", [])]

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """select g.gate, count(*) as runs, count(*) filter (where not g.passed) as failures,
                      avg(g.duration_ms)::int as avg_ms
               from gate_run g join project p on p.id = g.project_id and p.slug = %s
               and (%s::timestamptz is null or g.created_at >= %s)
               group by g.gate order by failures desc""", (project, since_at, since_at))
        gates = await cur.fetchall()
        await cur.execute(
            """select g.gate, g.signature, count(*) as times, count(distinct g.session_id) as sessions,
                      (array_agg(right(g.output, 400) order by g.created_at desc))[1] as last_output
               from gate_run g join project p on p.id = g.project_id and p.slug = %s
               where not g.passed and g.signature is not null
                 and (%s::timestamptz is null or g.created_at >= %s)
               group by g.gate, g.signature having count(distinct g.session_id) >= 2
               order by count(*) desc limit 10""", (project, since_at, since_at))
        repeated_failures = await cur.fetchall()
        await cur.execute(
            """select g.task_id, count(*) filter (where not g.passed) as failures
               from gate_run g join project p on p.id = g.project_id and p.slug = %s
               where g.task_id is not null and (%s::timestamptz is null or g.created_at >= %s)
               group by g.task_id""", (project, since_at, since_at))
        gate_failures = {r["task_id"]: r["failures"] for r in await cur.fetchall()}

    all_tasks = await store.list_documents(conn, project, type="task", limit=500)
    tasks = [t for t in all_tasks if after(t)]
    # A retry is any trip back to the implementer: a failed gate, or a review round after the first.
    runs_of = lambda t: t["body"].get("runs") or []
    review_retries = {t["id"]: sum(max((r.get("review_rounds") or 1) - 1, 0) for r in runs_of(t)) for t in tasks}
    played = [t["id"] for t in tasks if runs_of(t)]
    retries = [gate_failures.get(i, 0) + review_retries.get(i, 0) for i in played]
    outcomes = Counter(t["status"] for t in tasks)
    # What the reviewer noticed but did not block on: the raw material for new conventions.
    findings = [{"task_id": t["id"], "feature": t["feature"], "kind": f.get("kind"), "severity": f["severity"],
                 "convention": f.get("convention"), "issue": f["issue"][:80]}
                for t in tasks for r in (t["body"].get("runs") or [])[-1:]
                for f in ((r.get("reviews") or [r.get("review") or {}])[-1]).get("findings", [])
                if f.get("severity") != "high"]
    # What merged as it was: the medium and low findings of a merged task's last round. Loose ends keep
    # only the medium ones for the human; the low ones would otherwise be nobody's (gastos: 64 merged).
    open_debt = [{"task_id": t["id"], "plan_id": t["body"].get("plan_id"), "wave_id": t["body"].get("wave_id"),
                  "feature": t["feature"], "severity": f["severity"], "kind": f.get("kind"), "file": f.get("file"),
                  "issue": f["issue"][:80]}
                 for t in tasks if t["status"] == "done" for r in runs_of(t)[-1:] if not r.get("satisfied_by")
                 for f in ((r.get("reviews") or [r.get("review") or {}])[-1]).get("findings", [])
                 if f.get("severity") in ("medium", "low")]
    loose_ends = [{"task_id": t["id"], "title": t["body"]["title"], "feature": t["feature"],
                   "loose_ends": [str(x)[:80] for x in t["body"]["after_merge_review"]["loose_ends"]][:1]}
                  for t in tasks if (t["body"].get("after_merge_review") or {}).get("status") == "pending"
                  and t["body"]["after_merge_review"].get("loose_ends")]
    already_satisfied = [{"task_id": t["id"], "title": t["body"]["title"], "satisfied_by": r["satisfied_by"]}
                         for t in tasks if t["status"] == "done" for r in runs_of(t)[-1:] if r.get("satisfied_by")]
    spent = sorted(({"task_id": t["id"], "title": t["body"]["title"],
                     "tokens": sum(r.get("tokens") or 0 for r in runs_of(t)),
                     "cost_usd": round(sum(r.get("cost_usd") or 0 for r in runs_of(t)), 2),
                     "review_rounds": sum(r.get("review_rounds") or 0 for r in runs_of(t))} for t in tasks if runs_of(t)),
                   key=lambda s: -s["cost_usd"])
    # A convention that eats a big share of the briefing crowds out the task, the plan and the rest.
    conventions = await store.list_documents(conn, project, type="convention", status="active", limit=200)
    heavy = [{"convention_id": c["id"], "title": c["body"].get("title"), "chars": len(c["body"].get("rule", "")),
              "briefing_share": round(len(c["body"].get("rule", "")) / briefing.MAX_CHARS, 2)}
             for c in conventions if len(c["body"].get("rule", "")) > briefing.MAX_CHARS // 4]
    blocked = [{"task_id": t["id"], "title": t["body"]["title"], "feature": t["feature"],
                "reason": (t["body"].get("runs") or [{}])[-1].get("reason", "")[:80]}
               for t in tasks if t["status"] == "blocked"]
    oversize = [{"task_id": t["id"], "title": t["body"]["title"], "feature": t["feature"],
                 "code_lines": r["code_lines"], "max_lines": r.get("max_lines")}
                for t in tasks for r in runs_of(t)[-1:] if r.get("oversize") and t["status"] == "done"]

    top = lambda items: items[:_TOP]
    adherence_rows = sorted(
        ({"feature": f, "layer": l, "avg": sum(v) / len(v), "n": len(v)} for (f, l), v in adherence.items()),
        key=lambda r: r["avg"])
    triage = await _triage(conn, project, tasks)
    clusters = await _friction_clusters(friction, embedder)
    effects = await _convention_effects(conventions, all_tasks, all_friction, embedder)
    risk_data = await _risks(conn, project)
    totals = {"oversize_tasks": len(oversize), "adherence": len(adherence_rows), "repeated_failures": len(repeated_failures),
              "loose_ends": len(loose_ends), "open_debt": len(open_debt), "already_satisfied": len(already_satisfied),
              "heavy_conventions": len(heavy), "convention_effects": len(effects), "blocked": len(blocked),
              "review_findings": len(findings), "friction_clusters": len(clusters), "risks": len(risk_data["items"]),
              "triage_exhausted": len(triage["exhausted"]), "triage_conflicts": len(triage["conflicts"]),
              "triage_undone": len(triage["undone"]), "triage_recurring": len(triage["recurring"])}
    for key in ("exhausted", "conflicts", "undone", "recurring"):
        triage[key] = top(triage[key])
    risk_data["items"] = top(risk_data["items"])

    return {
        "since": since_at.isoformat() if since_at else None,
        "totals": totals,
        "handoffs": len(handoffs),
        "oversize_tasks": top(oversize),
        "adherence": top(adherence_rows),
        "plan_items": {f: dict(c) for f, c in plan_items.items()},
        "gates": gates,
        "repeated_failures": top(repeated_failures),
        "retries_per_task": {"tasks": len(retries), "avg": sum(retries) / len(retries) if retries else 0,
                             "max": max(retries, default=0)},
        "spent": {"tokens": sum(s["tokens"] for s in spent), "cost_usd": round(sum(s["cost_usd"] for s in spent), 2),
                  "costliest": spent[:5],
                  # implementer and reviewer are the task's runs above; every other role is recorded apart
                  "other_roles": await store.spend_by_role(conn, project)},
        "loose_ends": top(loose_ends),
        "open_debt": top(open_debt),  # newest first
        "already_satisfied": top(already_satisfied),
        "heavy_conventions": top(heavy),
        "convention_effects": top(effects),
        "task_outcomes": dict(outcomes),
        "blocked": top(blocked),
        "review_findings": top(findings),
        "triage": triage,
        "risks": risk_data,
        "friction_clusters": top(clusters),
    }
