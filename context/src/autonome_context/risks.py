"""Risks: what matters to the human, in product language. A risk is a document that an agent proposes and
the human adopts (proposed -> active), like a convention. Active risks are matched to the work by the
paths (globs) and features they name."""

import hashlib
import logging
import re
from fnmatch import fnmatchcase
from typing import Literal

import yaml
from psycopg import AsyncConnection

from . import store
from .gates import REMOVED_KEYS, GateConfig
from .rules import Forbidden

log = logging.getLogger(__name__)

LEVELS = ("decides", "shows")
MAX_TEXT = 500
MAX_LIST = 30
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _text(name: str, value: str | None, required: bool = True) -> str:
    value = (value or "").strip()
    if required and not value:
        raise Forbidden(f"risk {name} is required")
    if _CONTROL.search(value):
        raise Forbidden(f"risk {name} must not have control characters")
    if len(value) > MAX_TEXT:
        raise Forbidden(f"risk {name} must have at most {MAX_TEXT} characters")
    return value


async def validate(conn: AsyncConnection, project: str, *, title: str, where: str, what_can_go_wrong: str,
                   features: list[str], paths: list[str], level: str, protection: str = "") -> dict:
    """The body of a risk, or Forbidden with the reason. Creates nothing."""
    if level not in LEVELS:
        raise Forbidden(f"risk level must be one of {', '.join(LEVELS)}")
    if len(features) > MAX_LIST or len(paths) > MAX_LIST:
        raise Forbidden(f"risk features and paths are at most {MAX_LIST} each")
    paths = [_text("path", p) for p in paths]
    known = {f["slug"] for f in await store.catalog(conn, project)}
    unknown = [f for f in features if f not in known]
    if unknown:
        raise Forbidden(f"features not in the catalog: {', '.join(unknown)}; catalog: {', '.join(sorted(known)) or '(empty)'}")
    return {
        "title": _text("title", title), "where": _text("where", where),
        "what_can_go_wrong": _text("what_can_go_wrong", what_can_go_wrong),
        "features": list(dict.fromkeys(features)), "paths": paths, "level": level,
        "protection": _text("protection", protection, required=False),
    }


async def propose(conn: AsyncConnection, indexer, project: str, *, title: str, where: str, what_can_go_wrong: str,
                  features: list[str], paths: list[str], level: Literal["decides", "shows"]) -> int:
    """A risk in `proposed`; only the human makes it active. Call inside a transaction."""
    body = await validate(conn, project, title=title, where=where, what_can_go_wrong=what_can_go_wrong,
                          features=features, paths=paths, level=level)
    return await store.create_document(conn, indexer, project=project, type="risk", status="proposed", body=body)


async def migrate_legacy(conn: AsyncConnection) -> int:
    """The config keys `hold_before_merge` and `review_after_merge` no longer exist: for each project whose latest
    config still has them, every catalog feature named by `review_after_merge.features` (a slug or a glob) becomes a
    proposed risk at the `shows` level, and a new config version is saved without the keys. Safe to run again:
    once the keys are gone there is nothing to do. Returns how many risks it proposed."""
    proposed = 0
    for project in await store.list_projects(conn):
        for task in await store.list_documents(conn, project, type="task", status="on_hold", limit=None):
            async with conn.transaction():
                body = {**task["body"], "migration_note": "was on_hold; nothing waits before the merge any more, "
                                                          "back to pending"}
                body.pop("hold_before_merge", None)
                await store.add_version(conn, None, task["id"], body)
                await store.set_status(conn, task["id"], "pending")
        doc = await store.latest_of_type(conn, project, "gate_config")
        if not doc:
            continue
        try:
            cfg = yaml.safe_load(doc["body"]["yaml"]) or {}
        except yaml.YAMLError as e:
            log.warning("migrate_legacy: project %s: gate config is not valid YAML, left as it is: %s", project, e)
            continue
        if not isinstance(cfg, dict) or not (REMOVED_KEYS & set(cfg)):
            continue
        patterns = (cfg.get("review_after_merge") or {}).get("features") or []
        async with conn.transaction():
            catalog = await store.catalog(conn, project)
            have = {d["body"].get("title") for d in await store.list_documents(conn, project, type="risk", limit=None)}
            for f in catalog:
                if f["slug"] in have or not any(fnmatchcase(f["slug"], str(p)) for p in patterns):
                    continue
                await store.create_document(
                    conn, None, project=project, type="risk", status="proposed",
                    body={"title": f["slug"], "where": (f["description"] or f["slug"]).strip()[:MAX_TEXT],
                          "what_can_go_wrong": "A definir pelo humano", "features": [f["slug"]], "paths": [],
                          "level": "shows", "protection": ""})
                proposed += 1
            slugs = [f["slug"] for f in catalog]
            unmatched = [str(p) for p in patterns if not any(fnmatchcase(s, str(p)) for s in slugs)]
            hold = (cfg.get("hold_before_merge") or {}).get("features") or []
            if unmatched:
                log.warning("migrate_legacy: project %s: review_after_merge patterns matching no catalog feature, "
                            "no risk proposed: %s", project, ", ".join(unmatched))
            if hold:
                log.warning("migrate_legacy: project %s: hold_before_merge features dropped, no risk proposed "
                            "(nothing waits before the merge any more): %s", project, ", ".join(map(str, hold)))
            rest = {k: v for k, v in cfg.items() if k not in REMOVED_KEYS}
            text = yaml.safe_dump(rest, sort_keys=False, allow_unicode=True)
            await store.save_singleton(conn, None, project, "gate_config", {**doc["body"], "yaml": text})
    return proposed


ESCAPE_SOURCES = ("after_merge_fix", "decision_reversed", "red_main", "smoke_test", "reported")


def touched_paths(run: dict | None) -> list[str]:
    """The files a task's last run changed, read from its kept diff (or its stat); empty when none was kept."""
    run = run or {}
    paths = re.findall(r"^diff --git a/(\S+) b/", run.get("diff") or "", re.M)
    if not paths:
        paths = re.findall(r"^\s*(\S+)\s+\|\s+\d", run.get("diff_stat") or "", re.M)
    return list(dict.fromkeys(paths))


async def record_escape(conn: AsyncConnection, indexer, project: str, title: str, source: str, paths: list[str],
                        source_id: str, risk_ids: list[int] = (), feature: str | None = None) -> int | None:
    """What got past, tied to the risks matched by `paths` (plus `risk_ids` the caller names) and to where it came
    from. The same source and source_id never make two escapes: the second call returns None."""
    if source not in ESCAPE_SOURCES:
        raise Forbidden(f"escape source must be one of {', '.join(ESCAPE_SOURCES)}")
    source_id = str(source_id)
    async with conn.transaction():
        # one writer per project at a time, so two calls with the same origin cannot both pass the check
        await conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"escape:{project}",))
        async with conn.cursor() as cur:
            await cur.execute(
                """select 1 from document d join project p on p.id = d.project_id
                   join lateral (select body from document_version v where v.document_id = d.id
                                 order by v.version desc limit 1) dv on true
                   where p.slug = %s and d.type = 'escape' and dv.body->>'source' = %s and dv.body->>'source_id' = %s""",
                (project, source, source_id))
            if await cur.fetchone():
                return None
        ids = list(dict.fromkeys([*risk_ids, *(d["id"] for d in await risks_for(conn, project, paths=paths))]))
        return await store.create_document(
            conn, indexer, project=project, type="escape", status="active", feature=feature,
            body={"title": _text("title", title), "source": source, "source_id": source_id,
                  "paths": list(paths), "risks": ids})


async def escape_counts(conn: AsyncConnection, project: str) -> dict:
    """Escapes by risk id and by source; the ones with no matching risk count under `no_risk` ('sem risco')."""
    by_risk: dict[int, int] = {}
    by_source: dict[str, int] = {}
    no_risk = 0
    for doc in await store.list_documents(conn, project, type="escape", limit=None):
        b = doc["body"]
        by_source[b["source"]] = by_source.get(b["source"], 0) + 1
        if not b.get("risks"):
            no_risk += 1
        for r in b.get("risks") or []:
            by_risk[r] = by_risk.get(r, 0) + 1
    return {"by_risk": by_risk, "by_source": by_source, "no_risk": no_risk}


def _literal_prefix(glob: str) -> str:
    return re.split(r"[*?\[]", glob, maxsplit=1)[0]


def _globs_meet(a: str, b: str) -> bool:
    """Whether two path globs can name the same file: one matches the other, or one's fixed prefix leads the other's."""
    if fnmatchcase(a, b) or fnmatchcase(b, a):
        return True
    pa, pb = _literal_prefix(a), _literal_prefix(b)
    if not pa or not pb:  # a glob that starts with a wildcard (**/*.py) only meets what it matches, never by prefix
        return False
    return pa.startswith(pb) or pb.startswith(pa)


async def coverage(conn: AsyncConnection, project: str, risk: dict) -> dict:
    """What protects a risk: `controls` (gates whose `when` meets one of its paths, or with no `when`, marked
    deterministic; active conventions of its layers and features, marked reviewer-only) and `gap`, true when no gate
    with a `when` meets its paths."""
    body = risk["body"]
    paths = body.get("paths") or []
    cfg_doc = await store.latest_of_type(conn, project, "gate_config")
    try:
        gates = GateConfig.from_yaml(cfg_doc["body"]["yaml"]).gates if cfg_doc else []
    except Exception:  # an unreadable config (yaml or schema) leaves no gate to count
        gates = []
    controls, gap = [], True
    for g in gates:
        by_when = any(_globs_meet(w, p) for w in g.when for p in paths)
        if by_when or not g.when:
            controls.append({"kind": "gate", "name": g.name, "mark": "deterministic"})
        if by_when:
            gap = False
    layers, features = set(risk.get("layers") or []), set(body.get("features") or [])
    for c in await store.list_documents(conn, project, type="convention", status="active", limit=500):
        if layers & set(c["layers"] or []) or (c.get("feature") and c["feature"] in features):
            controls.append({"kind": "convention", "name": c["body"]["title"], "id": c["id"], "mark": "reviewer"})
    return {"controls": controls, "gap": gap}


async def escapes_of(conn: AsyncConnection, project: str, risk_id: int) -> list[dict]:
    """The escapes tied to a risk, most recent first."""
    docs = await store.list_documents(conn, project, type="escape", limit=None)
    return [d for d in docs if risk_id in (d["body"].get("risks") or [])]


async def risks_for(conn: AsyncConnection, project: str, paths: list[str] = (), features: list[str] = ()) -> list[dict]:
    """Active risks of the project whose path globs match one of `paths`, or whose features include one of `features`."""
    out = []
    for doc in await store.list_documents(conn, project, type="risk", status="active", limit=500):
        body = doc["body"]
        by_feature = bool(set(body.get("features") or []) & set(features))
        by_path = any(fnmatchcase(p, g) for g in body.get("paths") or [] for p in paths)
        if by_feature or by_path:
            out.append(doc)
    return out


def basis_of(cov: dict, escapes: list[dict]) -> str:
    """A fingerprint of what the protection text describes: the controls that cover the risk and its escapes."""
    parts = [f"{c['kind']}:{c['name']}" for c in cov["controls"]] + [f"gap:{cov['gap']}"] + [f"escape:{e['id']}" for e in escapes]
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()[:16]


async def stale_protections(conn: AsyncConnection, project: str) -> list[dict]:
    """The active risks whose controls or escapes changed since their protection text was written (or that never
    had one), with what the docs role needs to write it again."""
    out = []
    for doc in await store.list_documents(conn, project, type="risk", status="active", limit=500):
        cov = await coverage(conn, project, doc)
        escapes = await escapes_of(conn, project, doc["id"])
        basis = basis_of(cov, escapes)
        if doc["body"].get("protection_basis") == basis:
            continue
        b = doc["body"]
        out.append({"id": doc["id"], "title": b["title"], "where": b["where"], "what_can_go_wrong": b["what_can_go_wrong"],
                    "controls": cov["controls"], "gap": cov["gap"],
                    "escapes": [{"title": e["body"]["title"], "source": e["body"]["source"]} for e in escapes],
                    "basis": basis})
    return out


async def set_protection(conn: AsyncConnection, indexer, risk_id: int, protection: str, basis: str) -> int:
    """A new version of the risk with the text and the basis it was written from. Call inside a transaction."""
    doc = await store.get_document(conn, risk_id)
    if not doc or doc["type"] != "risk":
        raise LookupError(risk_id)
    body = {**doc["body"], "protection": _text("protection", protection), "protection_basis": _text("basis", basis)}
    await store.add_version(conn, indexer, risk_id, body)
    return risk_id
