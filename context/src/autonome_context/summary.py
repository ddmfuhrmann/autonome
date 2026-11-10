"""The summary of a wave, or of what happened since a date, built only from what is already stored:
what got ready, what the triage decided for the human by risk, what was undone, what got past and what
waits on the human. No model is called."""
from datetime import datetime

from psycopg import AsyncConnection

from . import history, risks, store, web
from .insights import parse_since


def _first_line(spec: str | None) -> str:
    return next((line.strip() for line in (spec or "").splitlines() if line.strip()), "")


async def _window(conn: AsyncConnection, project: str, wave_id: int | None,
                  since: datetime | str | None) -> tuple[datetime | None, datetime | None, dict | None]:
    """`(start, end, wave)`: a wave spans from its creation to its last change once finished."""
    wave = None
    if wave_id is not None:
        wave = await store.get_document(conn, wave_id)
        if not wave or wave["type"] != "wave" or wave["project"] != project:
            raise ValueError(f"wave {wave_id} is not a wave of {project}")
        end = parse_since(wave["updated_at"]) if wave["status"] == "done" else None
        return parse_since(wave["created_at"]), end, wave
    return parse_since(since), None, None


async def _decision_risks(conn: AsyncConnection, project: str, d: dict) -> list[dict]:
    """The active risks a decision touches: by the files of the task its handoff reports on, and by its feature."""
    paths: list[str] = []
    for h in await store.links_of(conn, d["id"]):
        if h["kind"] != "records":
            continue
        for t in await store.links_of(conn, h["id"]):
            if t["kind"] == "reports" and t["direction"] == "out" and t["type"] == "task":
                task = await store.get_document(conn, t["id"])
                paths += risks.touched_paths(((task or {}).get("body", {}).get("runs") or [{}])[-1])
    found = await risks.risks_for(conn, project, paths=paths) if paths else []
    if d["feature"]:
        found += await risks.risks_for(conn, project, features=[d["feature"]])
    return list({r["id"]: r for r in found}.values())


async def build(conn: AsyncConnection, project: str, wave_id: int | None = None,
                since: datetime | str | None = None) -> dict:
    start, end, wave = await _window(conn, project, wave_id, since)
    inside = lambda at: (start is None or (parse_since(at) or start) >= start) and (end is None or (parse_since(at) or end) <= end)
    docs = lambda type, **kw: store.list_documents(conn, project, type=type, limit=None, **kw)

    tasks = await docs("task")
    if wave:
        ready_tasks = [t for t in tasks if t["status"] == "done" and t["body"].get("wave_id") == wave["id"]]
    else:
        ready_tasks = [t for t in tasks if t["status"] == "done" and inside(t["updated_at"])]
    ready = [{"task_id": t["id"], "title": t["body"]["title"], "what": _first_line(t["body"].get("spec")),
              "feature": t["feature"]} for t in reversed(ready_tasks)]

    shows: dict[int, dict] = {}
    decides = no_risk = 0
    for d in await docs("decision"):
        entry = history.triage_entry(d)
        if d["status"] not in ("accepted", "rejected") or not entry or not inside(d["created_at"]):
            continue
        found = await _decision_risks(conn, project, d)
        item = {"decision_id": d["id"], "title": d["body"].get("title"), "status": d["status"],
                "judged_by": entry.get("backend")}
        listed = [r for r in found if r["body"].get("level") == "shows"]
        for r in listed:
            shows.setdefault(r["id"], {"risk_id": r["id"], "risk": r["body"].get("title"), "decisions": []})["decisions"].append(item)
        if not listed:
            if found:
                decides += 1
            else:
                no_risk += 1

    undone = [{"task_id": t["id"], "title": t["body"]["title"], "status": t["status"], "source": t["body"]["source"]}
              for t in reversed(tasks)
              if str(t["body"].get("source", "")).startswith(("decision:", "after_merge:")) and inside(t["created_at"])]

    item = lambda e: {"escape_id": e["id"], "title": e["body"]["title"], "source": e["body"]["source"]}
    escaped = []
    for r in await docs("risk"):
        mine = [item(e) for e in await risks.escapes_of(conn, project, r["id"]) if inside(e["created_at"])]
        if mine:
            escaped.append({"risk_id": r["id"], "risk": r["body"].get("title"), "escapes": mine})
    loose = [item(e) for e in await docs("escape") if not e["body"].get("risks") and inside(e["created_at"])]
    if loose:
        escaped.append({"risk_id": None, "risk": None, "escapes": loose})

    return {"ready": ready,
            "decided": {"shows": list(shows.values()), "decides": decides, "no_risk": no_risk},
            "undone": undone,
            "escaped": escaped,
            "needs_you": [{"kind": i["kind"], "id": i["doc"]["id"], "title": i["doc"]["body"].get("title")}
                          for i in await web._queue(conn, project)]}
