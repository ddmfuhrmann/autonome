"""Server-rendered UI: the human side of the context (queue, approvals, memory, setup)."""

import difflib
import json
import logging
import re
from dataclasses import asdict
from collections import Counter
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import markdown as md
import markupsafe
import yaml
from jinja2 import pass_context
from markupsafe import Markup

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from . import cards, evaluation, i18n, insights, plans, risks, rules, services, settings_form, settings_proposal, store
from .chunking import DEFAULT_STRATEGY, STRATEGIES
from .gates import (DEFAULT_MODELS, Budget, Check, Gate, GateConfig,
                    Merge, Retries, Review, RoleModel, Schedule, SmokeTest, TaskSize, Triage)

log = logging.getLogger(__name__)
_HERE = Path(__file__).parent
templates = Jinja2Templates(directory=_HERE / "templates")
templates.env.filters["pretty"] = lambda v: json.dumps(v, indent=2, ensure_ascii=False, default=str)


def _state_text(v) -> str:
    """A triage `state` (JSON in a string) formatted for reading; anything else as it is."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return v
    return json.dumps(v, indent=2, ensure_ascii=False, default=str)


templates.env.filters["state_text"] = _state_text
_LIST_ITEM = re.compile(r"^( *)([-*+]|\d+[.)]) ")


def _loose_lists(text: str) -> str:
    """Agents write lists right under a paragraph and nest them by 2-3 spaces; Python-Markdown needs a
    blank line before a list and 4 spaces per level, or the list melts into the paragraph."""
    out: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        m = None if fenced else _LIST_ITEM.match(line)
        if m:
            depth = len(m[1])
            if 0 < depth < 4 or depth % 4:
                line = "    " * max(1, round(depth / 3)) + line.lstrip()
            prev = out[-1] if out else ""
            if prev.strip() and not _LIST_ITEM.match(prev) and not prev.startswith(" "):
                out.append("")
        out.append(line)
    return "\n".join(out)


# Agent-written markdown: escape raw HTML, then render.
class _EscapeHtml(md.Extension):
    """Raw HTML in agent text is plain text: the renderer escapes it once, code spans included (escaping
    `<` before rendering would be escaped again inside code)."""

    def extendMarkdown(self, m):
        m.preprocessors.deregister("html_block")
        m.inlinePatterns.deregister("html")


templates.env.filters["md"] = lambda v: Markup(md.markdown(
    _loose_lists(str(v or "")), extensions=["tables", "fenced_code", "sane_lists", _EscapeHtml()]))


def _md_inline(v) -> Markup:
    """One line of agent-written markdown (a list item, a criterion): `code`, **bold**, links."""
    html = md.markdown(str(v or ""), extensions=[_EscapeHtml()])
    return Markup(html[3:-4] if html.startswith("<p>") and html.endswith("</p>") and html.count("<p>") == 1 else html)


templates.env.filters["mdi"] = _md_inline


def spec_parts(spec) -> tuple[str, str]:
    """A task spec as (summary, details): the first non-empty line is the product sentence, the rest is for the agent."""
    lines = str(spec or "").strip().splitlines()
    return (lines[0].strip(), "\n".join(lines[1:]).strip()) if lines else ("", "")


templates.env.filters["spec_parts"] = spec_parts


def _table_cols(rows: list) -> list[tuple[str, str]]:
    """Columns of a list of objects as (key, width): `short` (never wraps), `mid` or `long` (takes the
    room left). JSONB sorts keys by length, so order them for reading: known keys first, then the text, the rest."""
    keys = list(dict.fromkeys(k for r in rows if isinstance(r, dict) for k in r))

    def width(k: str) -> str:
        lens = [len(str(r.get(k) or "")) for r in rows if isinstance(r, dict)] or [0]
        if max(lens) <= 28:
            return "short"
        return "mid" if k in ("title", "name") or sum(lens) / len(lens) <= 60 else "long"

    cols = [(k, width(k)) for k in keys]
    lead = ("id", "seq", "at", "by", "item", "field", "title", "name", "old", "new")
    rank = lambda c: (lead.index(c[0]),) if c[0] in lead else (len(lead) + {"mid": 0, "long": 1, "short": 2}[c[1]],)
    return sorted(cols, key=rank)


templates.env.filters["table_cols"] = _table_cols

DOC_TYPES = ["handoff", "plan", "task", "decision", "convention", "gate_config", "design", "feature_doc", "wave", "backlog", "risk"]
MODES = ["vector", "hybrid", "fts"]
REF_PREFIX = {"task": "T", "plan": "P", "wave": "W", "decision": "D", "handoff": "H", "convention": "C", "risk": "R"}
SEVERITY = {"high": "blocker", "medium": "major", "low": "minor"}


def ref(v, type: str | None = None) -> str:
    """T-21, P-15, W-18: the short id a human reads; other documents keep #id."""
    doc_id, type = (v["id"], v["type"]) if isinstance(v, dict) else (v, type)
    prefix = REF_PREFIX.get(type or "")
    return f"{prefix}-{doc_id}" if prefix else f"#{doc_id}"


def label(status, lang: str = i18n.DEFAULT) -> str:
    s = str(status or "")
    return i18n.t(f"status.{s}", lang) if i18n.has(f"status.{s}") else s.replace("_", " ").capitalize()


TZ_NAME = re.compile(r"[A-Za-z0-9_+\-/]{1,64}")


def _when(v) -> datetime | None:
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def ago(v) -> str:
    t = _when(v)
    if t is None:
        return ""
    s = int((datetime.now(UTC) - t).total_seconds())
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    if s < 7 * 86400:
        return f"{s // 86400}d ago"
    return Markup(_time_tag(t, "day", "%b %d"))


def _time_tag(t: datetime, fmt: str, pattern: str) -> str:
    """A <time> in UTC: the text is the no-JS fallback, the page script rewrites it in the viewer's zone."""
    u = t.astimezone(UTC)
    return (f'<time datetime="{u.strftime("%Y-%m-%dT%H:%M:%SZ")}" data-fmt="{fmt}">'
            f'{markupsafe.escape(u.strftime(pattern))}</time>')


def _timed(fmt: str, pattern: str):
    def fn(v) -> Markup:
        t = _when(v)
        return Markup(_time_tag(t, fmt, pattern)) if t else Markup("")
    return fn


when = _timed("when", "%b %d, %H:%M")
clock = _timed("clock", "%H:%M:%S")
hm = _timed("hm", "%H:%M")


def when_text(v) -> str:
    """Plain UTC text, for attributes such as title="" where a tag cannot go."""
    t = _when(v)
    return t.astimezone(UTC).strftime("%b %d, %H:%M") if t else ""


def viewer_tz(request: Request) -> tzinfo:
    """The viewer's zone from the `tz` cookie; anything but a loadable zone name is UTC."""
    name = request.cookies.get("tz", "")
    if TZ_NAME.fullmatch(name):
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    return UTC


def tokens(n) -> str:
    n = n or 0
    return f"{n / 1e6:.2f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e3 else str(n)


def money(x) -> str:
    return f"${x or 0:.2f}"


def parse_diff(text: str | None) -> list[dict]:
    """A unified diff, split into files with numbered rows for the .diff table."""
    files: list[dict] = []
    f = None
    old = new = 0
    for line in (text or "").splitlines():
        if line.startswith("diff --git"):
            f = {"path": line.split(" b/", 1)[-1], "add": 0, "del": 0, "rows": []}
            files.append(f)
        elif f is None or line.startswith(("index ", "--- ", "+++ ", "new file", "deleted file", "similarity",
                                            "rename ", "old mode", "new mode", "Binary files")):
            if f is not None and line.startswith("Binary files"):
                f["rows"].append(("hunk", "", "binary file"))
        elif line.startswith("@@"):
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", line)
            old, new = (int(m[1]), int(m[2])) if m else (0, 0)
            f["rows"].append(("hunk", "", line))
        elif line.startswith("+"):
            f["rows"].append(("add", new, line[1:]))
            f["add"] += 1
            new += 1
        elif line.startswith("-"):
            f["rows"].append(("del", old, line[1:]))
            f["del"] += 1
            old += 1
        elif not line.startswith("\\"):
            f["rows"].append(("ctx", new, line[1:]))
            old += 1
            new += 1
    return files


for _name, _fn in {"ref": ref, "ago": ago, "when": when, "clock": clock, "hm": hm, "when_text": when_text, "tokens": tokens, "money": money,
                   "diff_files": parse_diff, "spent": lambda t: _cost(t), "sev": lambda s: SEVERITY.get(s, "minor")}.items():
    templates.env.filters[_name] = _fn
templates.env.filters["label"] = pass_context(lambda ctx, status: label(status, ctx.get("lang", i18n.DEFAULT)))


# --- what is waiting on the human ----------------------------------------------------------------

QUEUE_KINDS = ("plans", "held", "smoke_test", "in_pr", "paused", "blocked", "after_merge", "decision",
               "convention")


# What holds up the queue. Decisions and conventions are reviewed when the human likes.
BLOCKING = {"plans", "held", "smoke_test", "in_pr", "paused", "blocked"}


async def _queue(conn, project: str) -> list[dict]:
    """Everything only a human can move, most blocking first."""
    docs = lambda type, status: store.list_documents(conn, project, type=type, status=status)
    items = [{"kind": "held", "doc": d} for d in await docs("plan", "held")]
    items += [{"kind": "smoke_test", "doc": d} for d in await docs("plan", "blocked")]
    items += [{"kind": "in_pr", "doc": d} for d in await docs("task", "in_pr") if store.task_pr(d)[1] != "auto"]  # auto: GitHub merges
    items += [{"kind": "paused", "doc": d} for d in await docs("task", "paused")]
    items += [{"kind": "blocked", "doc": d} for d in await docs("task", "blocked")]
    items += [{"kind": "plans", "doc": d} for d in await docs("wave", "draft")]
    items += [{"kind": "plans", "doc": d} for d in await docs("plan", "draft") if not await plans.wave_of(conn, d)]
    items += [{"kind": "after_merge", "doc": t} for t in await docs("task", "done")
              if (t["body"].get("after_merge_review") or {}).get("status") == "pending"]
    triage = await _triage_on(conn, project)  # with triage on, the classifier judges deviations only
    items += [{"kind": "decision", "doc": d} for d in await docs("decision", "proposed")
              if not (triage and d["body"].get("deviation")) or _escalated(d)]
    items += [{"kind": "convention", "doc": d} for d in await docs("convention", "proposed")]
    return items


def _escalated(d: dict) -> bool:
    """The triage sent this deviation to the human: a rule conflict, or one it gave up on."""
    return bool(d["body"].get("triage_conflict") or d["body"].get("triage_exhausted"))


def revision_triage_line(triage: dict | None, lang: str = i18n.DEFAULT) -> str:
    """The classifier's verdict on a held revision, with the flag that weighed most: `triage: hold (flag 0.93)`."""
    if not triage:
        return ""
    def score(a):
        try:
            return float(a[1])
        except ValueError:
            return -1.0
    top = max((triage.get("answers") or {}).items(), key=score, default=None)
    return i18n.t("pf.triage_line", lang, verdict=triage["verdict"]) + (f" ({top[0]} {top[1]})" if top else "")


templates.env.filters["revision_triage"] = pass_context(lambda ctx, triage: revision_triage_line(triage, ctx.get("lang", i18n.DEFAULT)))


def preflight_outcome(preflight: dict | None, lang: str = i18n.DEFAULT) -> str | None:
    """Who settled a preflight revision. Only the runner accepts without the human, and only on the triage's `accept`."""
    verdict = (preflight or {}).get("verdict")
    if verdict == "revised":
        if ((preflight or {}).get("triage") or {}).get("verdict") == "accept":
            return i18n.t("pf.accepted_by_triage", lang)
        return i18n.t("pf.you_accepted", lang)
    # a held plan still stores the preflight's own verdict, `revise`
    key = {"kept": "pf.you_kept", "held": "pf.waiting", "revise": "pf.waiting"}.get(verdict)
    return i18n.t(key, lang) if key else None


templates.env.filters["preflight_outcome"] = pass_context(lambda ctx, pf: preflight_outcome(pf, ctx.get("lang", i18n.DEFAULT)))


def _triage_enabled(cfg: GateConfig | None) -> bool:
    return bool(cfg and cfg.triage and cfg.triage.model != "off")


async def _triage_on(conn, project: str) -> bool:
    return _triage_enabled(await _gate_config(conn, project))


async def _side(conn, project: str) -> dict:
    """The sidebar's live part: what waits on the human and what the runner is running."""
    tasks = await store.list_documents(conn, project, type="task", limit=500)
    status = Counter(t["status"] for t in tasks)
    waves = await store.list_documents(conn, project, type="wave", status="approved", limit=5)
    queue = await _queue(conn, project)
    # what blocks, plus the deviations the triage handed to the human (a conflict or given up): the top counter shows them
    waiting = [i for i in queue if i["kind"] in BLOCKING or (i["kind"] == "decision" and _escalated(i["doc"]))]
    handoffs, last_handoff, last_activity = await (await conn.execute(
        "select count(*) filter (where d.type = 'handoff'), max(d.created_at) filter (where d.type = 'handoff'),"
        " max(d.created_at) from document d join project p on p.id = d.project_id where p.slug = %s",
        (project,))).fetchone()
    return {"waiting": len(waiting), "to_review": sum(i["kind"] == "after_merge" for i in queue), "running": status["running"],
            "pending": status["pending"], "wave": waves[0] if waves else None,
            "paused": await store.project_pause(conn, project),
            "handoffs": handoffs, "last_handoff": last_handoff, "last_activity": last_activity}


async def render(request: Request, name: str, **ctx) -> Response:
    project = request.path_params.get("project")
    side = None
    lang = i18n.DEFAULT
    if project:
        pool, _ = await services.get()
        async with pool.connection() as conn:
            side = await _side(conn, project)
            lang = i18n.lang_of(await _gate_config(conn, project))
    return templates.TemplateResponse(request, name, {"project": project, "side": side, "lang": lang, **ctx})


# --- decisions: the buttons a human gets, and what each one does ----------------------------------

DANGER = {"abandoned", "rejected", "superseded"}
APPROVE = {"approved", "accepted", "released", "revised", "active"}


def _action_label(key: str, to: str, lang: str) -> str:
    for k in (f"action.{key}", f"verb.{to}"):
        if i18n.has(k):
            return i18n.t(k, lang)
    return label(to, lang)


def actions(doc: dict, in_wave: dict | None = None, lang: str = i18n.DEFAULT) -> list[dict]:
    type_, status = doc["type"], doc["status"] or ""
    if type_ == "plan" and status == "held":
        tos = ["revised", "approved", "abandoned"] if doc["body"].get("preflight", {}).get("plan") \
            else ["approved", "abandoned"]
    elif in_wave and status == "draft":
        tos = []  # approved with its wave
    else:
        tos = [to for (t, frm, to), actors in rules.TRANSITIONS.items()
               if t == type_ and frm == status and "human" in actors]
    out = []
    for to in tos:
        key = f"{type_}.{status}.{to}"
        text = i18n.t(f"effect.{key}", lang) if i18n.has(f"effect.{key}") else ""
        if key == "convention.proposed.active" and doc["body"].get("replaces"):
            text += i18n.t("effect.replaces", lang, id=doc["body"]["replaces"])
        out.append({"to": to, "label": _action_label(key, to, lang), "effect": text,
                    "style": "danger" if to in DANGER else "approve" if to in APPROVE else ""})
    # One recommended choice: the first approving one, else the first non-destructive one.
    for a in [a for a in out if a["style"] == "approve"][1:]:
        a["style"] = ""
    if out and not any(a["style"] == "approve" for a in out):
        for a in out:
            if a["style"] == "":
                a["style"] = "primary"
                break
    return out


async def _retire_replaced(conn, convention: dict) -> None:
    """Adopting a convention that replaces another archives the old one: two active rules that
    contradict each other leave every agent guessing which one holds."""
    old_id = convention["body"].get("replaces")
    old = await store.get_document(conn, int(old_id)) if old_id else None
    if old and old["type"] == "convention" and old["project"] == convention["project"] and old["status"] == "active":
        await store.set_status(conn, old["id"], "archived")


async def decide(conn, indexer, doc: dict, to: str, option: str | None = None, note: str = "") -> str:
    """Applies a human's decision, from the UI or confirmed in a session (approval_resolve). Returns
    the new status. `option` (with `note` for "other") picks what should hold instead when rejecting a
    decision; an id that is not one of its options raises cards.BadOption before anything changes."""
    doc_id = doc["id"]
    acceptance = cards.chosen_acceptance(doc, option, note) if doc["type"] == "decision" and to == "rejected" else None
    if doc["type"] == "plan" and doc["status"] == "held" and to in ("revised", "approved"):
        await plans.resolve_preflight(conn, indexer, doc_id, accept=to == "revised")
    elif doc["type"] == "plan" and doc["status"] == "blocked" and to == "approved":
        await plans.retry_smoke_test(conn, indexer, doc_id)
    elif doc["type"] == "plan" and doc["status"] == "blocked" and to == "done":
        await plans.accept_as_is(conn, doc_id)
    elif doc["type"] == "plan" and to == "approved":
        await plans.approve(conn, indexer, doc_id)
    elif doc["type"] == "wave" and to == "approved":
        await plans.approve_wave(conn, indexer, doc_id)
    elif doc["type"] == "decision" and doc["status"] in ("proposed", "accepted") and to == "rejected":
        await plans.reject_decision(conn, indexer, doc_id, acceptance=acceptance)
    elif doc["type"] == "plan" and to == "abandoned":
        async with conn.transaction():
            await rules.transition(conn, doc_id, "abandoned", "human")
            if doc["status"] != "draft":
                await plans.mark_backlog(conn, doc, "next")
    elif doc["type"] == "task" and to == "abandoned":
        async with conn.transaction():
            await rules.transition(conn, doc_id, "abandoned", "human")
            plan_id = doc["body"]["plan_id"]
            if await store.finish_plan_if_complete(conn, plan_id):
                await plans.finish_wave_if_complete(conn, plan_id)
    elif doc["type"] == "convention" and doc["status"] == "proposed" and to == "active":
        async with conn.transaction():
            await rules.transition(conn, doc_id, "active", "human")
            await _retire_replaced(conn, doc)
    else:
        await rules.transition(conn, doc_id, to, "human")
    return (await store.get_document(conn, doc_id))["status"]


def _asset_version() -> str:
    """Changes whenever a static file does, so browsers fetch the new CSS after a deploy."""
    import hashlib
    h = hashlib.sha1()
    for f in sorted((_HERE / "static").rglob("*")):
        if f.is_file():
            h.update(f.read_bytes())
    return h.hexdigest()[:10]


templates.env.globals["asset_v"] = _asset_version()


@pass_context
def _t(ctx, key: str, **kw) -> str:
    """The catalog text in the page's language (`lang`, set by render; en when the page has none)."""
    lang = ctx.get("lang", i18n.DEFAULT)
    if any(hasattr(v, "__html__") for v in kw.values()):  # a <time> tag in a text: keep it, escape the rest
        return Markup(markupsafe.escape(i18n.text(key, lang))).format(**kw)
    return i18n.t(key, lang, **kw)


templates.env.globals["t"] = _t
def question(doc: dict, lang: str = i18n.DEFAULT) -> str | None:
    key = f"question.{doc['type']}.{doc['status'] or ''}"
    return i18n.t(key, lang) if i18n.has(key) else None


templates.env.globals["question"] = pass_context(lambda ctx, doc: question(doc, ctx.get("lang", i18n.DEFAULT)))


# --- reading tasks and plans ---------------------------------------------------------------------


def _cost(t: dict) -> tuple[int, float]:
    runs = t["body"].get("runs") or []
    return sum(r.get("tokens") or 0 for r in runs), sum(r.get("cost_usd") or 0 for r in runs)


def duration(seconds: float) -> str:
    seconds = int(seconds or 0)
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


templates.env.filters["duration"] = duration


def _progress(tasks: list[dict]) -> dict:
    """Counts and bar widths (in %) of a group of tasks."""
    live = [t for t in tasks if t["status"] != "abandoned"]
    c = Counter(t["status"] for t in live)
    n = len(live) or 1
    tok, usd = (sum(x) for x in zip(*[_cost(t) for t in tasks])) if tasks else (0, 0.0)
    return {"total": len(live), "counts": c, "done": c["done"], "tokens": tok, "cost": usd,
            "bar": {"done": 100 * c["done"] / n, "running": 100 * (c["running"] + c["released"]) / n,
                    "blocked": 100 * c["blocked"] / n}}


async def _tasks_of(conn, plan_id: int) -> list[dict]:
    ids = [l["id"] for l in await store.links_of(conn, plan_id) if l["kind"] == "has_task" and l["direction"] == "out"]
    tasks = [await store.get_document(conn, i) for i in ids]
    return sorted(tasks, key=lambda t: t["body"].get("seq", 0))


async def _gate_config(conn, project: str) -> GateConfig | None:
    doc = await store.latest_of_type(conn, project, "gate_config")
    try:
        return GateConfig.from_yaml(doc["body"]["yaml"]) if doc else None
    except Exception:
        return None


def _mermaid(tasks: list[dict]) -> str:
    lines = ["graph LR"]
    for t in tasks:
        lines.append(f'  T{t["id"]}["{ref(t)}"]')
        lines += [f'  T{d} --> T{t["id"]}' for d in t["body"].get("depends_on", [])]
    return "\n".join(lines)


def _stages(run: dict | None, status: str) -> list[tuple[str, str]]:
    """session → gates → review rN → merge, as far as the last run got."""
    if not run:
        return []
    review = run.get("review")
    names = ["session", "gates"] + ([f"review r{run.get('review_rounds') or 1}"] if review else []) + ["merge"]
    outcome = run.get("outcome")
    if outcome == "merged":
        return [(n, "is-done") for n in names]
    if status == "released":
        return [(n, "is-done") for n in names[:-1]] + [(names[-1], "is-current")]
    if review and review.get("verdict") == "fail":
        return [(n, "is-done") for n in names[:2]] + [(names[2], "is-failed"), (names[3], "")]
    return []


# --- pages ---------------------------------------------------------------------------------------


HOME_SUMMARIES = 10


async def home(request: Request) -> Response:
    from . import summary  # summary reads from this module
    now = datetime.now(UTC)
    since = _last_visit(request.cookies.get("last_visit"), now)
    pool, _ = await services.get()
    async with pool.connection() as conn:
        projects = [{"slug": p, **await _side(conn, p)} for p in await store.list_projects(conn)]
        projects.sort(key=lambda p: p["last_activity"] or datetime.min.replace(tzinfo=UTC), reverse=True)
        for i, p in enumerate(projects):
            p["since"] = None
            if i >= HOME_SUMMARIES or not (p["last_activity"] and _when(p["last_activity"]) >= since):
                continue  # the most recently active projects only; the rest have nothing new
            s = await summary.build(conn, p["slug"], since=since)
            p["since"] = s if (s["ready"] or s["undone"] or s["escaped"] or s["needs_you"]
                               or s["decided"]["shows"] or s["decided"]["decides"] or s["decided"]["no_risk"]) else None
    response = await render(request, "home.html", projects=projects, since=since)
    if request.headers.get("X-Refresh"):
        return response  # the page's own auto-refresh is not a new visit: the window stays the cookie's
    response.set_cookie("last_visit", now.isoformat(), max_age=365 * 24 * 3600, samesite="lax")
    return response


def _last_visit(cookie: str | None, now: datetime) -> datetime:
    """When the viewer last opened the home (the `last_visit` cookie); the last 24 hours without a usable one."""
    at = _when(cookie) if cookie else None
    at = at if at is None or at.tzinfo else at.replace(tzinfo=UTC)
    return at if at and at <= now else now - timedelta(hours=24)


async def _readable(conn, hits: list) -> list[dict]:
    """Hits with their document's title and status, and the chunk text without its context prefix."""
    out = []
    for hit in hits:
        h = asdict(hit)
        d = await store.get_document(conn, h["document_id"])
        h["title"] = (d["body"].get("title") or d["body"].get("summary") or "") if d else ""
        h["status"] = d["status"] if d else None
        _, sep, rest = h["text"].partition("\nsection: ")
        h["snippet"] = rest.partition("\n")[2] if sep else h["text"]
        out.append(h)
    return out


async def search_page(request: Request) -> Response:
    p = request.query_params
    q = p.get("q", "").strip()
    mode = p.get("mode") if p.get("mode") in MODES else "vector"
    strategy = p.get("strategy") if p.get("strategy") in STRATEGIES else DEFAULT_STRATEGY
    hits = []
    if q:
        pool, indexer = await services.get()
        async with pool.connection() as conn:
            hits = await store.search(
                conn, q, request.path_params["project"], STRATEGIES[strategy], indexer.embedder,
                feature=p.get("feature") or None, layer=p.get("layer") or None,
                doc_type=p.get("type") or None, mode=mode, k=20,
            )
    if hits:
        pool, _ = await services.get()
        async with pool.connection() as conn:
            hits = await _readable(conn, hits)
    return await render(request, "search.html", q=q, mode=mode, strategy=strategy, hits=hits,
                        strategies=list(STRATEGIES), modes=MODES, types=DOC_TYPES, filters=p)


async def lab_page(request: Request) -> Response:
    project = request.path_params["project"]
    q = request.query_params.get("q", "").strip()
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        counts = {
            r[0]: r[1] for r in await (await conn.execute(
                "select s.name, count(c.id) filter (where p.slug = %s) from strategy s"
                " left join chunk c on c.strategy_id = s.id"
                " left join document_version dv on dv.id = c.document_version_id"
                " left join document d on d.id = dv.document_id"
                " left join project p on p.id = d.project_id group by s.name", (project,))).fetchall()
        }
        compare = {}
        if q:
            for name, strategy in STRATEGIES.items():
                compare[name] = await _readable(conn, await store.search(conn, q, project, strategy, indexer.embedder, k=5))
        questions = await evaluation.questions(conn, project)
        runs = await evaluation.runs(conn, project, limit=500)
    strategies = [{"name": n, "params": s.params, "chunks": counts.get(n, 0)} for n, s in STRATEGIES.items()]
    best = {m: max((r[m] for r in runs), default=None) for m in ("recall", "mrr", "ndcg")}
    # The leaderboard: the latest run of each strategy × mode, and the one before it for the delta.
    latest: dict[tuple, dict] = {}
    previous: dict[tuple, dict] = {}
    for r in runs:  # newest first
        key = (r["strategy"], r["mode"])
        (previous if key in latest else latest).setdefault(key, r)
    board = {n: sorted((r for (s, _), r in latest.items() if s == n), key=lambda r: MODES.index(r["mode"]))
             for n in STRATEGIES if any(s == n for s, _ in latest)}
    top = max(latest.values(), key=lambda r: r["ndcg"], default=None)
    asked = next((x for x in questions if q and x["question"].strip().lower() == q.lower()), None)
    return await render(request, "lab.html", q=q, strategies=strategies, compare=compare,
                        questions=questions, runs=runs, best=best, board=board, top=top,
                        top_before=previous.get((top["strategy"], top["mode"])) if top else None,
                        default=latest.get((DEFAULT_STRATEGY, MODES[0])), default_strategy=DEFAULT_STRATEGY,
                        default_mode=MODES[0], asked=asked)


async def lab_eval(request: Request) -> Response:
    project = request.path_params["project"]
    k = int((await request.form()).get("k", 5))
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        for strategy in STRATEGIES.values():
            for mode in MODES:
                await evaluation.run(conn, project, strategy, indexer.embedder, mode, k)
    return RedirectResponse(f"/ui/p/{project}/lab", status_code=303)


async def lab_question(request: Request) -> Response:
    project = request.path_params["project"]
    form = await request.form()
    expected = [int(x) for x in str(form.get("expected", "")).replace(",", " ").split() if x.isdigit()]
    if form.get("question") and expected:
        pool, _ = await services.get()
        async with pool.connection() as conn:
            await evaluation.add_question(conn, project, str(form["question"]), expected, "manual")
    return RedirectResponse(f"/ui/p/{project}/lab", status_code=303)


DOC_FACETS = ("type", "status", "feature", "layer")
PEEK_HIDDEN = {"title", "project", "feature", "layers", "session_id", "plan_id", "seq", "wave_id", "kind",
               "yaml", "diff", "diff_stat", "output", "mermaid", "last_output", "transcript"}


def query_url(request: Request, *, toggle: tuple[str, str] | None = None, put: dict | None = None,
              drop: tuple[str, ...] = ()) -> str:
    """This page's URL with one query change: toggle a facet value, put (replace) keys, or drop keys.
    Changing a filter closes the drawer, since the open document may no longer be in the list."""
    items = [(k, v) for k, v in request.query_params.multi_items() if k not in drop]
    if toggle:
        items = [(k, v) for k, v in items if k != "doc"]
        items.remove(toggle) if toggle in items else items.append(toggle)
    for k, v in (put or {}).items():
        items = [(a, b) for a, b in items if a != k]
        if v not in (None, ""):
            items.append((k, str(v)))
    q = urlencode(items)
    return request.url.path + (f"?{q}" if q else "")


def day_groups(docs: list[dict], now: datetime | None = None,
               tz: tzinfo = UTC) -> list[tuple[str, list[dict]]]:
    """Today, Yesterday, then one group per date in `tz`; docs keep their order (newest first)."""
    today = _when(now or datetime.now(UTC)).astimezone(tz).date()
    groups: list[tuple[str, list[dict]]] = []
    for d in docs:
        day = _when(d["created_at"]).astimezone(tz).date()
        delta = (today - day).days
        name = "Today" if delta == 0 else "Yesterday" if delta == 1 else day.strftime("%a, %b %d")
        if not groups or groups[-1][0] != name:
            groups.append((name, []))
        groups[-1][1].append(d)
    return groups


def excerpt(body: dict, limit: int = 3) -> list[tuple[str, str]]:
    """The first few prose fields of a body, summary first, for the drawer."""
    keys = (["summary"] if body.get("summary") else []) + [k for k in body if k != "summary"]
    out = []
    for k in keys:
        v = body.get(k)
        if k in PEEK_HIDDEN or not isinstance(v, str) or not v.strip():
            continue
        out.append((k.replace("_", " ").capitalize(), v if len(v) <= 600 else v[:600].rsplit(" ", 1)[0] + "…"))
        if len(out) == limit:
            break
    return out


async def documents_page(request: Request) -> Response:
    """Facets on the left, the list grouped by day, and the picked document in a drawer (?doc=ID)."""
    project = request.path_params["project"]
    p = request.query_params
    f = store.DocFilter(types=tuple(p.getlist("type")), statuses=tuple(p.getlist("status")),
                        features=tuple(p.getlist("feature")), layers=tuple(p.getlist("layer")),
                        q=p.get("q", ""))
    pool, _ = await services.get()
    async with pool.connection() as conn:
        docs = await store.browse_documents(conn, project, f)
        facets = await store.document_facets(conn, project, f)
        peek = None
        if (pick := p.get("doc", "")).isdigit():
            doc = await store.get_document(conn, int(pick))
            if doc and doc["project"] == project:
                links = await store.links_of(conn, doc["id"])
                names = await store.titles(conn, [l["id"] for l in links])
                ids = [d["id"] for d in docs]
                i = ids.index(doc["id"]) if doc["id"] in ids else None
                peek = {"doc": doc, "links": [{**l, "title": names.get(l["id"], "")} for l in links],
                        "excerpt": excerpt(doc["body"]),
                        "prev": ids[i - 1] if i else None,
                        "next": ids[i + 1] if i is not None and i + 1 < len(ids) else None}
    selected = {k: p.getlist(k) for k in DOC_FACETS}
    return await render(request, "documents.html", groups=day_groups(docs, tz=viewer_tz(request)), total=len(docs), facets=facets,
                        selected=selected, q=f.q, peek=peek, url=lambda **kw: query_url(request, **kw))


async def document_page(request: Request) -> Response:
    project = request.path_params["project"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        doc = await store.get_document(conn, int(request.path_params["doc_id"]))
        if not doc or doc["project"] != project:
            return Response("not found", status_code=404)
        links = await store.links_of(conn, doc["id"])
        in_wave = await plans.wave_of(conn, doc) if doc["type"] == "plan" else None
        cfg = await _gate_config(conn, project)
        lang = i18n.lang_of(cfg)
        ctx = {"doc": doc, "links": links, "in_wave": in_wave, "actions": actions(doc, in_wave, lang),
               "nav_section": NAV_SECTION.get(doc["type"], "documents")}
        if doc["type"] == "decision":
            ctx["card"] = cards.decision_card(doc, cfg.triage.reject_at if cfg and cfg.triage else None, lang)
            ctx["reject_options"] = cards.reject_options(doc) if doc["status"] == "proposed" else []
        if doc["type"] == "task" and (doc["body"].get("after_merge_review") or {}).get("status") == "pending":
            ctx["review_card"], ctx["fix_options"] = cards.review_card(doc, lang), cards.fix_options(doc)
        if doc["type"] == "wave":
            return await render(request, "wave.html", **ctx, **await _wave(conn, doc))
        if doc["type"] == "plan":
            return await render(request, "plan.html", **ctx, **await _plan(conn, doc))
        if doc["type"] == "task":
            return await render(request, "task.html", **ctx, **await _task(conn, doc))
    return await render(request, "document.html", **ctx)


NAV_SECTION = {"wave": "waves", "plan": "waves", "task": "queue", "convention": "conventions",
               "risk": "risks", "gate_config": "settings"}


async def _wave(conn, wave: dict) -> dict:
    feats = []
    for i, f in enumerate(wave["body"]["features"], start=1):
        plan = await store.get_document(conn, f["plan_id"])
        tasks = await _tasks_of(conn, f["plan_id"]) if plan else []
        feats.append({"pos": i, "plan": plan, "tasks": tasks, "progress": _progress(tasks),
                      "after": [wave["body"]["features"][d - 1]["plan_id"] for d in f.get("depends_on", [])
                                if 0 < d <= len(wave["body"]["features"])]})
    all_tasks = [t for f in feats for t in f["tasks"]]
    failures = Counter(g["task_id"] for g in await store.gate_runs(conn, project=wave["project"], limit=5000)
                       if not g["passed"])
    from . import summary  # summary reads from this module
    return {"features": feats, "progress": _progress(all_tasks), "summary": _run_summary(feats, failures),
            "wave_summary": await summary.build(conn, wave["project"], wave_id=wave["id"])}


def _run_summary(feats: list[dict], gate_failures: Counter) -> dict:
    """How the wave played, task by task: what the runner prints when it stops, kept on the page."""
    rows = []
    for f in feats:
        for t in f["tasks"]:
            runs = t["body"].get("runs") or []
            last = runs[-1] if runs else {}
            tokens, cost = _cost(t)
            rows.append({
                "task": t, "feature": f["plan"]["feature"] if f["plan"] else None, "sessions": len(runs),
                "retries": gate_failures.get(t["id"], 0),
                "review_rounds": max((r.get("review_rounds") or 0 for r in runs), default=0),
                "duration_s": sum(r.get("duration_s") or 0 for r in runs), "tokens": tokens, "cost": cost,
                "reason": last.get("reason") if t["status"] == "blocked" else None,
                "after_merge": t["body"].get("after_merge_review"),
            })
    totals = {k: sum(r[k] for r in rows) for k in ("sessions", "retries", "review_rounds", "duration_s", "tokens", "cost")}
    counts = Counter(r["task"]["status"] for r in rows)
    return {"rows": rows, "totals": totals, "merged": counts["done"], "blocked": counts["blocked"]}


async def _plan(conn, plan: dict) -> dict:
    tasks = await _tasks_of(conn, plan["id"])
    failures = Counter(g["task_id"] for g in await store.gate_runs(conn, project=plan["project"], limit=5000)
                       if not g["passed"])
    cfg = await _gate_config(conn, plan["project"])
    risk_titles = {}
    for r in plan["body"].get("risks") or []:
        if isinstance(r, dict) and (d := await store.get_document(conn, r["risk_id"])) and d["type"] == "risk":
            risk_titles[r["risk_id"]] = d["body"]["title"]
    return {"tasks": tasks, "progress": _progress(tasks), "retries": failures, "cfg": cfg, "risk_titles": risk_titles,
            "graph": _mermaid(tasks) if tasks else None,
            "after": sorted({p for t in tasks for p in t["body"].get("after_plans", [])})}


async def _task(conn, task: dict) -> dict:
    runs = task["body"].get("runs") or []
    gate_runs = await store.gate_runs(conn, task_id=task["id"], limit=500)
    by_session: dict[str, list] = {}
    for g in reversed(gate_runs):
        by_session.setdefault(g["session_id"], []).append(g)
    plan = await store.get_document(conn, task["body"]["plan_id"]) if task["body"].get("plan_id") else None
    last = runs[-1] if runs else None
    diff_run = next((r for r in reversed(runs) if r.get("diff")), None)
    summary = {}
    for sid, gs in by_session.items():
        per: dict[str, dict] = {}
        for g in gs:  # oldest first: the last one wins
            s = per.setdefault(g["gate"], {"gate": g["gate"], "runs": 0, "failures": 0, "ms": 0})
            s.update(runs=s["runs"] + 1, failures=s["failures"] + (not g["passed"]), passed=g["passed"],
                     ms=g["duration_ms"], at=g["created_at"], output=g["output"] if not g["passed"] else s.get("output"))
        summary[sid] = list(per.values())
    return {"runs": runs, "gates_by_session": summary, "plan": plan, "last": last, "diff_run": diff_run,
            "stages": _stages(last, task["status"]), "cfg": await _gate_config(conn, task["project"]),
            "retries": sum(1 for g in gate_runs if not g["passed"]),
            "events": await store.events(conn, task_id=task["id"], limit=400)}


def _field_info(lang: str = i18n.DEFAULT) -> dict[str, tuple[str, str]]:
    """(label, one line) of each config field by path: the catalog's `field.<path>` first, else the schema's own description."""
    info: dict[str, tuple[str, str]] = {}
    for prefix, model in (("", GateConfig), ("gates", Gate), ("retries", Retries), ("budget", Budget),
                          ("task_size", TaskSize), ("merge", Merge),
                          ("schedules", Schedule), ("review", Review), ("smoke_test", SmokeTest),
                          ("smoke_test.checks", Check), ("triage", Triage), ("models", RoleModel)):
        for name, f in model.model_fields.items():
            info[f"{prefix}.{name}" if prefix else name] = (name.replace("_", " ").capitalize(), f.description or "")
    for key in i18n.CATALOG[i18n.DEFAULT]:
        if key.startswith("field.") and key.endswith(".label"):
            path = key[len("field."):-len(".label")]
            info[path] = (i18n.t(key, lang), i18n.t(f"field.{path}.help", lang))
    return info


FIELD_INFO = {lang: _field_info(lang) for lang in i18n.CATALOG}


def _doc_lang(doc: dict | None) -> str:
    """The language of a saved gate config version (en when there is none or it no longer parses)."""
    try:
        return i18n.lang_of(GateConfig.from_yaml(doc["body"]["yaml"])) if doc else i18n.DEFAULT
    except Exception:
        return i18n.DEFAULT
SETTINGS_SECTIONS = ["Gates", "Execution", "Review", "Triage", "Smoke test", "Schedules",
                     "Agents", "Other"]


_GATE_ROW = ("name", "run", "mode", "fast", "when", "timeout_s")
_SCHEDULE_ROW = ("name", "kind", "every_hours", "run", "task", "max_tasks")
_CHECK_ROW = ("name", "run", "timeout_s")
_ROW_LISTS = {"gates": _GATE_ROW, "schedules": _SCHEDULE_ROW, "smoke_test-checks": _CHECK_ROW}
_ROW_IDENTITY = ("name", "run", "task", "when")  # a row with none of these filled is the blank one to add

_SECTION_OF = {"gates": "Gates", "permissions": "Execution", "retries": "Execution", "budget": "Execution",
               "task_size": "Execution", "merge": "Execution", "allowed_commands": "Execution", "interactive": "Execution",
               "review": "Review", "triage": "Triage", "smoke_test": "Smoke test", "schedules": "Schedules",
               "models": "Agents"}
_LIST_FIELDS = ("allowed_commands",)
_ACTION_FIELDS = ("action", "yaml", "reset", "move", "remove")


def _form_rows(form: dict[str, str], prefix: str, fields: tuple[str, ...]) -> list[dict[str, str]]:
    """The rows of a list in index order, each with its form index as `i`; blank rows (nothing to say) are dropped."""
    rows = []
    for i in settings_form._indexes(form, prefix):
        row = {f: form.get(f"{prefix}-{i}-{f}", "") for f in fields}
        if any(row.get(f) for f in _ROW_IDENTITY):
            rows.append({"i": i, **row})
    return rows


def _section_of(key: str) -> str:
    return _SECTION_OF.get(key.split("-")[0], "Other")


def _anchor(key: str, known: dict) -> str:
    """Where a problem's link goes: the field, its row, or else its section."""
    if m := settings_form._ROW_INDEX.match(key):
        return f"f-{m.group(1)}-{m.group(2)}"
    return f"f-{key}" if key in known else _section_of(key).lower().replace(" ", "-")


def _posted(data) -> dict[str, str | list[str]]:
    out: dict[str, str | list[str]] = {}
    for key in dict.fromkeys(data.keys()):
        values = [str(v) for v in data.getlist(key)]
        out[key] = values[0] if len(values) == 1 else values
    return out


def _apply_row_buttons(posted: dict, defaults: dict[str, str]) -> dict:
    """The posted fields after a row button without JS: `remove=gates-1`, `move=gates-1-up|down`, `reset=<field>`."""
    out = dict(posted)

    def rename(prefix: str, src: int, dst: int) -> dict:
        return {f"{prefix}-{dst}-{k[len(f'{prefix}-{src}-'):]}": v for k, v in out.items()
                if k.startswith(f"{prefix}-{src}-")}

    def take(prefix: str, i: int) -> None:
        for k in [k for k in out if k.startswith(f"{prefix}-{i}-")]:
            del out[k]

    if m := re.fullmatch(r"(gates|schedules|smoke_test-checks)-(\d+)", str(out.get("remove", ""))):
        take(m.group(1), int(m.group(2)))
    if m := re.fullmatch(r"(gates|schedules|smoke_test-checks)-(\d+)-(up|down)", str(out.get("move", ""))):
        prefix, i = m.group(1), int(m.group(2))
        order = settings_form._indexes(out, prefix)
        at = order.index(i) if i in order else -1
        j = at + (-1 if m.group(3) == "up" else 1)
        if at >= 0 and 0 <= j < len(order):
            other = order[j]
            a, b = rename(prefix, i, other), rename(prefix, other, i)
            take(prefix, i), take(prefix, other)
            out |= a | b
    reset = str(out.get("reset", ""))
    if reset.startswith("models-") and reset.count("-") == 1:
        out |= {k: v for k, v in defaults.items() if k.startswith(f"{reset}-")}
    elif reset in defaults:
        out[reset] = defaults[reset]
    return out


def _draft_form(posted: dict, defaults: dict[str, str]) -> dict[str, str]:
    """The posted fields as the page shows them: text as typed, lists joined by lines, unposted fields empty."""
    form = dict.fromkeys(defaults, "")
    for key, value in posted.items():
        if key not in _ACTION_FIELDS:
            form[key] = "\n".join(value) if isinstance(value, list) else value
    return form


def _signature(form: dict[str, str]) -> dict[str, object]:
    """What a section holds, for comparing a draft with the saved version: lists of items, rows without the blank one."""
    sig: dict[str, object] = {}
    for key, value in form.items():
        if key.split("-")[0] in ("gates", "schedules") or key.startswith("smoke_test-checks-"):
            continue
        sig[key] = settings_form._items({key: value}, key) if key in _LIST_FIELDS else value.strip()
    for prefix, fields in _ROW_LISTS.items():
        sig[prefix] = [tuple(r[f].strip() if f != "when" else tuple(settings_form._items({"w": r[f]}, "w", False))
                             for f in fields) for r in _form_rows(form, prefix, fields)]
    return sig


def _changed_sections(saved: dict[str, str], draft: dict[str, str]) -> list[str]:
    a, b = _signature(saved), _signature(draft)
    return [s for s in SETTINGS_SECTIONS
            if any(a.get(k) != b.get(k) for k in {*a, *b} if _section_of(k) == s
                   and (a.get(k) not in (None, "", []) or b.get(k) not in (None, "", [])))]


def _parse_yaml(text: str, catalog: set[str], lang: str = i18n.DEFAULT) -> tuple[GateConfig | None, str | None, int | None, dict[str, str]]:
    """(config, error, line of a syntax error, extra checks by field): the config is None when the text is not valid."""
    try:
        cfg = GateConfig.from_yaml(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        line = mark.line + 1 if mark else None
        problem = getattr(e, "problem", None) or str(e)
        key = "settings.invalid_yaml_at" if line else "settings.invalid_yaml"
        return None, i18n.t(key, lang, line=line, problem=problem), line, {}
    except Exception as e:  # schema error
        return None, str(e), None, {}
    return cfg, None, None, settings_form.extra_checks(cfg, catalog, lang)


def _version_origin(body: dict) -> str | None:
    source = body.get("source")
    if source == "human":
        return "you"
    if isinstance(source, dict) and source.get("plan_id"):
        return f"plan #{source['plan_id']}"
    return None


NOTE_MAX = 500


def _note_error(note: str) -> str | None:
    if len(note) > NOTE_MAX:
        return f"The note has {len(note)} characters; the maximum is {NOTE_MAX}."
    if settings_form._bad_name(note):
        return "The note has a control character."
    return None


def _canonical(cfg: GateConfig) -> str:
    return yaml.safe_dump(settings_form._prune(cfg), sort_keys=False, allow_unicode=True)


def _review_context(doc: dict | None, new_cfg: GateConfig, text: str, origin: str, note: str,
                    note_error: str | None, stale: bool, lang: str = i18n.DEFAULT) -> dict:
    """What the review page shows: the changes in words, the diff of the canonical YAML, and what will be saved."""
    old_text, old_cfg = "", None
    if doc:
        old_text = doc["body"]["yaml"]
        try:
            old_cfg = GateConfig.from_yaml(old_text)
            old_text = _canonical(old_cfg)
        except Exception:  # a version saved before the schema changed: diff its text as it is
            pass
    new_text = _canonical(new_cfg)
    changes = settings_form.field_changes(old_cfg, new_cfg, lang) if old_cfg or not doc else []
    diff = list(difflib.unified_diff(old_text.splitlines(), new_text.splitlines(),
                                     f"v{doc['version']}" if doc else "defaults", "draft", lineterm=""))
    return {"changes": changes, "diff": diff, "text": text, "origin": origin, "note": note,
            "note_error": note_error, "stale": stale, "base_version": doc["version"] if doc else 0,
            "nothing_changed": bool(doc) and not changes and not diff, "doc": doc}


RUNNER_STALE_AFTER = timedelta(hours=24)


def _key_status(cfg: GateConfig | None, runner: dict) -> dict | None:
    """What the Triage section says about the Jev key: None with triage off, else
    {state: found | missing | unknown | stale, seen_at}."""
    if not _triage_enabled(cfg):
        return None
    seen = _when(runner["seen_at"]) if runner["seen_at"] else None
    if seen is None or runner["triage_key"] is None:
        return {"state": "unknown", "seen_at": None}
    if datetime.now(UTC) - seen > RUNNER_STALE_AFTER:
        return {"state": "stale", "seen_at": seen}
    return {"state": "found" if runner["triage_key"] else "missing", "seen_at": seen}


async def settings_page(request: Request) -> Response:
    """A POST never saves from the form directly: it turns the posted fields into a draft shown in the requested
    view (`action`: view_form, view_yaml, validate) or in the review (`review`). `save` writes a new version
    only from the review, when the config has not changed since it was shown."""
    project = request.path_params["project"]
    error, error_line, text = None, None, None
    view = "yaml" if request.query_params.get("view") == "yaml" else "form"
    posted, draft_cfg, draft_dict, errors, notice = None, None, None, {}, None
    review: tuple[GateConfig, str, str] | None = None  # (draft, text to save, origin: form | yaml)
    note, note_error, stale, base_version = "", None, False, None
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        if not await store.project_exists(conn, project):
            return Response("not found", status_code=404)
        catalog = [f["slug"] for f in await store.catalog(conn, project)]
        doc = await store.latest_of_type(conn, project, "gate_config")
        lang = _doc_lang(doc)
        has_proposal = await settings_proposal.get(conn, project) is not None
        if request.method == "POST":
            data = await request.form()
            action = str(data.get("action", ""))
            if action == "setup":  # gone: the first config comes from /autonome:init
                return Response("Unknown action: setup. Nothing was saved.", status_code=400)
            if action == "start_empty":
                if doc:  # the first config only: a project with one goes on in the form
                    return RedirectResponse(f"/ui/p/{project}/settings", status_code=303)
                empty_cfg = GateConfig()
                review = (empty_cfg, _canonical(empty_cfg), "form")
                return await render(request, "settings_review.html",
                                    **_review_context(None, *review, "", None, False, lang))
            if "yaml" in data:
                text, view = str(data["yaml"]), "yaml"
                parsed, error, error_line, checks = _parse_yaml(text, set(catalog), lang)
                if parsed is not None and action == "view_form":
                    view, draft_cfg, errors = "form", parsed, checks
                elif checks:
                    error = "\n".join(checks.values())
                elif parsed is not None and action in ("", "review", "save"):
                    origin = "form" if data.get("origin") == "form" else "yaml"
                    review = (parsed, text, origin)
                elif parsed is not None:
                    notice = i18n.t("settings.valid_nothing_saved", lang)
            else:
                posted, view = _apply_row_buttons(_posted(data), settings_form.config_to_form(GateConfig())), "form"
                draft_dict, errors = settings_form.form_to_config(posted, set(catalog), lang)
                if action == "view_yaml" and not errors:
                    text, view = yaml.safe_dump(draft_dict, sort_keys=False, allow_unicode=True), "yaml"
                elif not errors and action in ("review", "save"):
                    cfg = GateConfig.model_validate(draft_dict)
                    review = (cfg, yaml.safe_dump(draft_dict, sort_keys=False, allow_unicode=True), "form")
                elif not errors and action == "validate":
                    notice = i18n.t("settings.valid_nothing_saved", lang)
            if review is not None:
                note = str(data.get("note", ""))
                base_version = str(data.get("base_version", ""))
                current = doc["version"] if doc else 0
                if action == "save":
                    note_error = _note_error(note)
                    stale = (base_version or "0") != str(current)  # empty: the first setup, from no version
                    if not note_error and not stale:
                        body = {"yaml": review[1], "source": "human"}
                        if note.strip():
                            body["note"] = note.strip()
                        try:  # the check above is only for the message; this one is atomic with the write
                            await store.save_singleton(conn, indexer, project, "gate_config", body,
                                                       base_version=int(base_version or 0))
                            return RedirectResponse(f"/ui/p/{project}/settings", status_code=303)
                        except store.StaleVersion:
                            stale = True
                            doc = await store.latest_of_type(conn, project, "gate_config")
                    review_ctx = _review_context(doc, review[0], review[1], review[2], note, note_error, stale, lang)
                    return await render(request, "settings_review.html", **review_ctx)
                review_ctx = _review_context(doc, review[0], review[1], review[2], "", None, False, lang)
                return await render(request, "settings_review.html", **review_ctx)
        pending = await store.pending_gates(conn, project)
        runner = await store.runner_status(conn, project)
    saved_cfg = GateConfig()
    if doc:
        try:
            saved_cfg = GateConfig.from_yaml(doc["body"]["yaml"])
        except Exception as e:  # a version saved before the schema changed: only the YAML can be shown
            saved_cfg = None
            if posted is None and draft_cfg is None:
                view, error = "yaml", error or str(e)
    if not doc:
        return await render(request, "settings_none.html", has_proposal=has_proposal)
    if text is None:
        text = doc["body"]["yaml"]
    ctx: dict = {"doc": doc, "view": view, "text": text, "error": error, "error_line": error_line,
                 "notice": notice, "pending": pending, "origin": _version_origin(doc["body"]) if doc else None,
                 "sections": SETTINGS_SECTIONS, "errors": {}, "problems": [], "bad_sections": [],
                 "changed_sections": [], "runner_status": _key_status(saved_cfg, runner),
                 "has_proposal": has_proposal}
    if view == "form":
        defaults = settings_form.config_to_form(GateConfig())
        saved_form = settings_form.config_to_form(saved_cfg or GateConfig())
        if posted is not None:
            form = _draft_form(posted, defaults)
            # a draft the schema accepts is compared by what it means, so "400k" and "400000" are the same
            same = settings_form.config_to_form(GateConfig.model_validate(draft_dict)) if not errors else form
        elif draft_cfg is not None:
            form = same = settings_form.config_to_form(draft_cfg)
        else:
            form = same = saved_form
        problems = [{"key": k, "message": m, "anchor": _anchor(k, form)} for k, m in errors.items()]
        ctx |= {"form": form, "defaults": defaults, "info": FIELD_INFO[lang], "errors": errors, "problems": problems,
                "bad_sections": sorted({_section_of(k) for k in errors}),
                "bad_rows": {f"{m.group(1)}-{m.group(2)}" for k in errors
                             if (m := re.match(r"^(gates|schedules|smoke_test-checks|models)-(\w+?)-", k))},
                "changed_sections": _changed_sections(saved_form, same), "features": catalog,
                "roles": [(r, i18n.t(f"role.{r}", lang) if i18n.has(f"role.{r}") else "") for r in DEFAULT_MODELS],
                "gates": _form_rows(form, "gates", _GATE_ROW),
                "schedules": _form_rows(form, "schedules", _SCHEDULE_ROW),
                "checks": _form_rows(form, "smoke_test-checks", _CHECK_ROW)}
    return await render(request, "settings.html", **ctx)


async def settings_proposal_page(request: Request) -> Response:
    """The init's proposal, reviewed like any draft. `save` writes it as a human version (validated again, against
    the `base_version` shown) and clears it; `discard` clears it without writing."""
    project = request.path_params["project"]
    settings_url = f"/ui/p/{project}/settings"
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        if not await store.project_exists(conn, project):
            return Response("not found", status_code=404)
        proposal = await settings_proposal.get(conn, project)
        if proposal is None:
            return RedirectResponse(settings_url, status_code=303)
        doc = await store.latest_of_type(conn, project, "gate_config")
        lang = _doc_lang(doc)
        catalog = {f["slug"] for f in await store.catalog(conn, project)}
        text, note, stale, note_error = proposal["yaml"], proposal.get("note", ""), False, None
        action, base_version = "", ""
        if request.method == "POST":
            data = await request.form()
            action = str(data.get("action", ""))
            if action == "discard":
                await settings_proposal.clear(conn, project)
                return RedirectResponse(settings_url, status_code=303)
            note, base_version = str(data.get("note", "")), str(data.get("base_version", ""))
        cfg, error, _, checks = _parse_yaml(text, catalog, lang)
        if cfg is None or checks:
            ctx = {"changes": [], "diff": [], "text": text, "origin": "yaml", "note": note, "note_error": None,
                   "stale": False, "base_version": doc["version"] if doc else 0, "nothing_changed": False,
                   "doc": doc, "proposal": True,
                   "proposal_error": error or "\n".join(checks.values())}
            page = await render(request, "settings_review.html", **ctx)
            page.status_code = 422 if request.method == "POST" else 200
            return page
        if request.method == "POST" and action == "save":
            note_error = _note_error(note)
            current = doc["version"] if doc else 0
            stale = (base_version or "0") != str(current)
            if not note_error and not stale:
                body = {"yaml": text, "source": "human"}
                if note.strip():
                    body["note"] = note.strip()
                try:
                    await store.save_singleton(conn, indexer, project, "gate_config", body,
                                               base_version=int(base_version or 0))
                    await settings_proposal.clear(conn, project)
                    return RedirectResponse(settings_url, status_code=303)
                except store.StaleVersion:
                    stale = True
                    doc = await store.latest_of_type(conn, project, "gate_config")
    ctx = _review_context(doc, cfg, text, "yaml", note, note_error, stale, lang) | {"proposal": True}
    return await render(request, "settings_review.html", **ctx)


def _readable_cfg(text: str) -> GateConfig | None:
    """The config a version's YAML means today, or None when the current schema does not read it."""
    try:
        return GateConfig.from_yaml(text)
    except Exception:  # a version saved before the schema changed
        return None


def _version_rows(versions: list[dict], lang: str = i18n.DEFAULT) -> list[dict]:
    """Newest first: each version with its origin, note and what changed against the previous one."""
    ordered = sorted(versions, key=lambda v: v["version"])
    rows, prev = [], None
    for v in ordered:
        cfg = _readable_cfg(v["body"].get("yaml", ""))
        if cfg is None:
            changes = None
        elif prev is None:
            changes = settings_form.field_changes(None, cfg, lang)
        elif prev[1] is None:
            changes = [i18n.t("changes.prev_unreadable", lang)]
        else:
            changes = settings_form.field_changes(prev[1], cfg, lang)
        rows.append({"version": v["version"], "created_at": v["created_at"], "readable": cfg is not None,
                     "origin": _version_origin(v["body"]), "note": v["body"].get("note"), "changes": changes})
        prev = (v["version"], cfg)
    return rows[::-1]


def _leaving_gates(versions: list[dict], n: int) -> list[dict]:
    """Gates of the latest config that a restore of version n drops and that a plan brought in after n."""
    by_n = {v["version"]: v for v in versions}

    def raw_gates(v: dict) -> list[dict] | None:
        # read without the schema, so a newest version it no longer reads still shows what would leave
        try:
            gates = (yaml.safe_load(v["body"].get("yaml", "")) or {}).get("gates", [])
        except (yaml.YAMLError, AttributeError):
            return None
        if not isinstance(gates, list) or not all(isinstance(g, dict) and g.get("name") for g in gates):
            return None
        return gates

    target = raw_gates(by_n[n])
    if target is None:
        return []
    have = {g["name"] for g in target}
    from_plans: set[str] = set()
    prev_names: set[str] | None = None
    for v in sorted(versions, key=lambda v: v["version"]):
        gates = raw_gates(v)
        names = {g["name"] for g in gates} if gates is not None else None
        if v["version"] > n and isinstance(v["body"].get("source"), dict) and names is not None:
            from_plans |= names - (prev_names or set())
        prev_names = names if names is not None else prev_names
    latest = raw_gates(by_n[max(by_n)]) or []
    return [g for g in latest if g["name"] in from_plans and g["name"] not in have]


def _versions_lang(versions: list[dict]) -> str:
    return _doc_lang(max(versions, key=lambda v: v["version"]) if versions else None)


async def _version_of(conn, project: str, n: int) -> tuple[list[dict], dict | None]:
    versions = await store.gate_config_versions(conn, project)
    return versions, next((v for v in versions if v["version"] == n), None)


async def settings_versions_page(request: Request) -> Response:
    project = request.path_params["project"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        if not await store.project_exists(conn, project):
            return Response("not found", status_code=404)
        versions = await store.gate_config_versions(conn, project)
    return await render(request, "settings_versions.html", rows=_version_rows(versions, _versions_lang(versions)), detail=None)


async def settings_version_page(request: Request) -> Response:
    project, n = request.path_params["project"], request.path_params["n"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        if not await store.project_exists(conn, project):
            return Response("not found", status_code=404)
        versions, v = await _version_of(conn, project, n)
    if v is None:
        return Response("not found", status_code=404)
    param = request.query_params.get("against")
    if param is None:
        against_n = n - 1 if n > 1 else None
    elif param.isdigit():
        against_n = int(param)
    else:
        return Response("not found", status_code=404)
    against = next((x for x in versions if x["version"] == against_n), None) if against_n else None
    if against_n and against is None:
        return Response("not found", status_code=404)
    text = v["body"].get("yaml", "")
    old_text = against["body"].get("yaml", "") if against else ""
    cfg, old_cfg = _readable_cfg(text), _readable_cfg(old_text) if against else None
    changes = settings_form.field_changes(old_cfg, cfg, _versions_lang(versions)) if cfg and (old_cfg or not against) else None
    diff = list(difflib.unified_diff(old_text.splitlines(), text.splitlines(),
                                     f"v{against_n}" if against else "empty", f"v{n}", lineterm=""))
    detail = {"version": n, "created_at": v["created_at"], "origin": _version_origin(v["body"]),
              "note": v["body"].get("note"), "text": text, "readable": cfg is not None, "against": against_n,
              "changes": changes, "diff": diff, "leaving": _leaving_gates(versions, n) if cfg else []}
    return await render(request, "settings_versions.html", rows=None, detail=detail)


async def settings_restore(request: Request) -> Response:
    """Loads version n as a draft and shows the review. Gates a plan added after n are listed as leaving; each
    `keep` puts one back in the draft. Nothing is saved here: the review's save writes a new version."""
    project, n = request.path_params["project"], request.path_params["n"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        if not await store.project_exists(conn, project):
            return Response("not found", status_code=404)
        versions, v = await _version_of(conn, project, n)
        catalog = {f["slug"] for f in await store.catalog(conn, project)}
        latest_doc = await store.latest_of_type(conn, project, "gate_config")
    if v is None:
        return Response("not found", status_code=404)
    text = v["body"].get("yaml", "")
    if _readable_cfg(text) is None:
        return Response(i18n.t("settings.version_unreadable", _doc_lang(latest_doc)), status_code=409)
    data = await request.form()
    leaving = _leaving_gates(versions, n)
    kept = {str(k) for k in data.getlist("keep")} & {g["name"] for g in leaving}
    if kept:
        raw = yaml.safe_load(text) or {}
        raw["gates"] = list(raw.get("gates", [])) + [g for g in leaving if g["name"] in kept]
        text = yaml.safe_dump(raw, sort_keys=False, allow_unicode=True)
    lang = _doc_lang(latest_doc)
    cfg, error, _, checks = _parse_yaml(text, catalog, lang)
    if cfg is None or checks:
        message = error or "\n".join(checks.values())
        return await render(request, "settings_versions.html", rows=None, restore_error=message,
                            detail={"version": n, "created_at": v["created_at"], "origin": _version_origin(v["body"]),
                                    "note": v["body"].get("note"), "text": text, "readable": True, "against": None,
                                    "changes": None, "diff": [], "leaving": leaving})
    ctx = _review_context(latest_doc, cfg, text, "yaml", i18n.t("settings.restored_note", lang, n=n), None, False, lang)
    ctx |= {"restore_n": n, "leaving": [{"name": g["name"], "kept": g["name"] in kept} for g in leaving],
            "kept": sorted(kept)}
    return await render(request, "settings_review.html", **ctx)


async def approvals_page(request: Request) -> Response:
    project = request.path_params["project"]
    kind = request.query_params.get("kind")
    pool, _ = await services.get()
    async with pool.connection() as conn:
        lang = i18n.lang_of(await _gate_config(conn, project))
        everything = await _queue(conn, project)
        items = [i for i in everything if i["kind"] in BLOCKING]
        review = [i for i in everything if i["kind"] not in BLOCKING]
        counts = Counter(i["kind"] for i in everything)
        shown = [i for i in everything if i["kind"] == kind] if kind else items
        for item in shown + (review if not kind else []):
            doc = item["doc"]
            item["actions"] = actions(doc, lang=lang)
            if doc["type"] == "wave":
                item["plans"] = [await store.get_document(conn, f["plan_id"]) for f in doc["body"]["features"]]
            elif doc["type"] == "plan":
                item["tasks_count"] = len(await _tasks_of(conn, doc["id"])) or len(doc["body"].get("tasks", []))
            elif doc["type"] == "task":
                item["plan"] = await store.get_document(conn, doc["body"]["plan_id"])
                item["gate_failures"] = sum(not g["passed"] for g in await store.gate_runs(conn, task_id=doc["id"], limit=200))
                item["last"] = (doc["body"].get("runs") or [None])[-1]
                if item["kind"] == "after_merge":
                    item["gates"] = await store.last_gate_results(conn, doc["id"])
                    item["card"], item["fix_options"] = cards.review_card(doc, lang), cards.fix_options(doc)
                if doc["status"] == "blocked":
                    item["failed_gate"] = next((g for g in await store.gate_runs(conn, task_id=doc["id"], limit=50)
                                                if not g["passed"]), None)
            elif doc["type"] == "plan" and doc["status"] == "held":
                item["tasks"] = await _tasks_of(conn, doc["id"])
    oldest = min(items, key=lambda i: i["doc"]["created_at"]) if items else None
    return await render(request, "approvals.html", items=shown, review=review, total=len(items), counts=counts,
                        kind=kind, kinds={k: i18n.t(f"queue_kind.{k}", lang) for k in QUEUE_KINDS}, oldest=oldest)


async def after_merge(request: Request) -> Response:
    """The human's review after merge: reviewed, or a fix queued as a new task. Never blocks anything."""
    project, doc_id = request.path_params["project"], int(request.path_params["doc_id"])
    form = await request.form()
    verdict, reason = str(form.get("verdict") or ""), str(form.get("reason") or "")
    back = str(form.get("next") or "")
    if not back.startswith(f"/ui/p/{project}/"):
        back = f"/ui/p/{project}/documents/{doc_id}"
    from_script = request.headers.get("x-requested-with") == "fetch"

    def answer(payload: dict, status: int = 200) -> Response:
        if from_script:
            return JSONResponse(payload, status_code=status)
        if status != 200:
            return Response(f"{payload['error']}\n\nNothing changed. Go back: {back}", status_code=status)
        sep = "&" if "?" in back else "?"
        return RedirectResponse(f"{back}{sep}{urlencode({'done': payload['notice']})}", status_code=303)

    try:
        pool, indexer = await services.get()
        async with pool.connection() as conn:
            doc = await store.get_document(conn, doc_id)
            if not doc or doc["project"] != project:
                return answer({"error": "not found"}, 404)
            if verdict == "reviewed":
                await plans.after_merge_reviewed(conn, indexer, doc_id)
                notice = f"#{doc_id}: looks right"
            elif verdict == "fix":
                lang = i18n.lang_of(await _gate_config(conn, project))
                chosen = cards.fix_request(doc, str(form.get("option") or ""), reason, lang=lang)
                fix = await plans.after_merge_fix(conn, indexer, doc_id, *(chosen or (reason, None)),
                                                  risk_ids=cards.fix_risk_ids(doc, str(form.get("option") or "")))
                notice = f"#{doc_id}: fix queued as #{fix['task_id']}" + (
                    " (approve the maintenance plan once for it to play)" if fix.get("plan_status") == "draft" else "")
            else:
                return answer({"error": "the review did not reach the context (no verdict was sent)"}, 400)
    except cards.BadOption as e:
        return answer({"error": str(e)}, 400)
    except rules.Forbidden as e:
        return answer({"error": str(e)}, 409)
    except Exception as e:
        log.exception("after-merge review of #%s failed", doc_id)
        return answer({"error": f"the context could not save it ({type(e).__name__}); try again in a moment"}, 503)
    return answer({"status": verdict, "notice": notice, "location": back})


async def transition(request: Request) -> Response:
    """The human gate. Only reachable from the UI. The page script posts with X-Requested-With: fetch
    and gets JSON, so it can show the outcome and only then reflect the new status; a plain form post
    is redirected with a notice."""
    project, doc_id = request.path_params["project"], int(request.path_params["doc_id"])
    form = await request.form()
    to = str(form.get("to") or "")
    back = str(form.get("next") or "")
    if not back.startswith(f"/ui/p/{project}/"):
        back = f"/ui/p/{project}/documents/{doc_id}"
    from_script = request.headers.get("x-requested-with") == "fetch"

    def failed(message: str, status: int) -> Response:
        if from_script:
            return JSONResponse({"error": message}, status_code=status)
        return Response(f"{message}\n\nNothing changed. Go back: {back}", status_code=status)

    if not to:
        return failed("the decision did not reach the context (no target status was sent)", 400)
    try:
        pool, indexer = await services.get()
        async with pool.connection() as conn:
            doc = await store.get_document(conn, doc_id)
            if not doc or doc["project"] != project:
                return failed("not found", 404)
            now = await decide(conn, indexer, doc, to, str(form.get("option") or ""), str(form.get("note") or ""))
    except cards.BadOption as e:
        return failed(str(e), 400)
    except rules.Forbidden as e:
        return failed(str(e), 409)
    except Exception as e:  # the database or the context restarting: say so, never pretend it worked
        log.exception("transition of #%s to %s failed", doc_id, to)
        return failed(f"the context could not save it ({type(e).__name__}); try again in a moment", 503)
    notice = f"#{doc_id} is now {now}"
    if from_script:
        return JSONResponse({"status": now, "notice": notice, "location": back})
    sep = "&" if "?" in back else "?"
    return RedirectResponse(f"{back}{sep}{urlencode({'done': notice})}", status_code=303)


async def conventions_page(request: Request) -> Response:
    project = request.path_params["project"]
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        if request.method == "POST":
            form = await request.form()
            title, rule = str(form.get("title", "")).strip(), str(form.get("rule", "")).strip()
            layers = [l.strip() for l in str(form.get("layers", "")).split(",") if l.strip()]
            if title and rule:
                async with conn.transaction():
                    await store.create_document(conn, indexer, project=project, type="convention", status="active",
                                                body={"title": title, "rule": rule}, layers=layers)
            return RedirectResponse(f"/ui/p/{project}/conventions", status_code=303)
        conventions = await store.list_documents(conn, project, type="convention")
    layer = request.query_params.get("layer")
    layers = Counter(l or "all" for c in conventions if c["status"] != "proposed" for l in (c["layers"] or [None]))
    shown = [c for c in conventions if c["status"] != "proposed"
             and (not layer or layer in (c["layers"] or ["all"]))]
    proposed = [c for c in conventions if c["status"] == "proposed"]
    return await render(request, "conventions.html", conventions=shown, proposed=proposed, layers=layers,
                        layer=layer, total=sum(1 for c in conventions if c["status"] != "proposed"))


async def convention_edit(request: Request) -> Response:
    project, doc_id = request.path_params["project"], int(request.path_params["doc_id"])
    form = await request.form()
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        doc = await store.get_document(conn, doc_id)
        if not doc or doc["project"] != project or doc["type"] != "convention":
            return Response("not found", status_code=404)
        if form.get("archive"):
            await store.set_status(conn, doc_id, "archived" if doc["status"] == "active" else "active")
        else:
            async with conn.transaction():
                # Only title and rule are edited here; why, replaces and evidence stay.
                await store.add_version(conn, indexer, doc_id, {**doc["body"], "title": str(form["title"]).strip(),
                                                                "rule": str(form["rule"]).strip()})
    return RedirectResponse(f"/ui/p/{project}/conventions", status_code=303)


async def risks_page(request: Request) -> Response:
    project = request.path_params["project"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        docs = await store.list_documents(conn, project, type="risk", limit=500)
        shown = []
        for r in docs:
            if r["status"] == "proposed":
                continue
            shown.append({"doc": r, "coverage": await risks.coverage(conn, project, r),
                          "escapes": await risks.escapes_of(conn, project, r["id"])})
    proposed = [r for r in docs if r["status"] == "proposed"]
    return await render(request, "risks.html", risks=shown, proposed=proposed)


async def risk_edit(request: Request) -> Response:
    project, doc_id = request.path_params["project"], int(request.path_params["doc_id"])
    form = await request.form()
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        doc = await store.get_document(conn, doc_id)
        if not doc or doc["project"] != project or doc["type"] != "risk":
            return Response("not found", status_code=404)
        if form.get("archive"):
            await store.set_status(conn, doc_id, "archived" if doc["status"] == "active" else "active")
        else:
            paths = [p.strip() for p in str(form.get("paths", "")).replace(",", "\n").splitlines() if p.strip()]
            try:
                async with conn.transaction():
                    body = await risks.validate(
                        conn, project, title=str(form.get("title", "")), where=str(form.get("where", "")),
                        what_can_go_wrong=str(form.get("what_can_go_wrong", "")),
                        features=doc["body"].get("features") or [], paths=paths, level=str(form.get("level", "")),
                        protection=doc["body"].get("protection", ""))
                    await store.add_version(conn, indexer, doc_id, {**doc["body"], **body})
            except rules.Forbidden as e:
                return Response(str(e), status_code=400)
    return RedirectResponse(f"/ui/p/{project}/risks", status_code=303)


async def queue_pause(request: Request) -> Response:
    """Pause the project's queue from the UI; the runner stops the task in progress and keeps it."""
    project = request.path_params["project"]
    reason = " ".join(str((await request.form()).get("reason") or "").split())[:500]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        paused = await store.pause_project(conn, project, "human:ui", reason or None)
    if paused is None:
        return Response("not found", status_code=404)
    return RedirectResponse(f"/ui/p/{project}/queue?{urlencode({'done': 'the queue is paused'})}", status_code=303)


async def queue_resume(request: Request) -> Response:
    """Resume the queue: only here or in a dialog the human answers; paused tasks go back to pending."""
    project = request.path_params["project"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        resumed = await store.resume_project(conn, project)
    if resumed is None:
        return Response("not found", status_code=404)
    notice = "the queue is running" + (f"; {len(resumed)} paused task{'s' if len(resumed) > 1 else ''} back to pending" if resumed else "")
    return RedirectResponse(f"/ui/p/{project}/queue?{urlencode({'done': notice})}", status_code=303)


QUEUE_COLUMNS = ["pending", "running", "released", "in_pr", "paused", "blocked", "done"]
COLUMN_LIMIT = {"pending": 12, "done": 12}


async def queue_page(request: Request) -> Response:
    project = request.path_params["project"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        tasks = await store.list_documents(conn, project, type="task", limit=500)
        plans_ = {d["id"]: d for d in await store.list_documents(conn, project, type="plan", limit=200)}
        waves = await store.list_documents(conn, project, type="wave", status="approved", limit=5)
    tasks.sort(key=lambda t: (t["body"].get("plan_id", 0), t["body"].get("seq", 0)))
    columns = {c: [t for t in tasks if t["status"] == c] for c in QUEUE_COLUMNS}
    columns["done"].reverse()
    totals = {c: len(ts) for c, ts in columns.items()}
    for c, n in COLUMN_LIMIT.items():
        columns[c] = columns[c][:n]
    status_of = {t["id"]: t["status"] for t in tasks} | {p["id"]: p["status"] for p in plans_.values()}
    async with pool.connection() as conn:
        now_doing = await store.last_events(conn, [t["id"] for t in tasks if t["status"] == "running"])
    return await render(request, "queue.html", columns=columns, totals=totals, plans=plans_, status_of=status_of,
                        wave=waves[0] if waves else None, progress=_progress(tasks),
                        running=[t for t in tasks if t["status"] == "running"], now_doing=now_doing)


async def waves_page(request: Request) -> Response:
    project = request.path_params["project"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        waves = []
        for w in await store.list_documents(conn, project, type="wave"):
            tasks = [t for f in w["body"]["features"] for t in await _tasks_of(conn, f["plan_id"])]
            waves.append({"doc": w, "progress": _progress(tasks)})
        backlog = sorted(await store.list_documents(conn, project, type="backlog", limit=100),
                         key=lambda b: b["body"].get("wave", 0))
    return await render(request, "waves.html", waves=waves, backlog=backlog)


async def features_page(request: Request) -> Response:
    project = request.path_params["project"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        feats = await store.features(conn, project)
        overview = await store.feature_doc(conn, project, None)
        latest_plan = {}
        for p in await store.list_documents(conn, project, type="plan", limit=500):
            latest_plan.setdefault(p["feature"], p)  # newest first
        docs = {f["slug"]: await store.feature_doc(conn, project, f["slug"]) for f in feats if f["documented"]}
    tooling = [slug for slug, d in docs.items() if d and d["body"].get("kind") == "tooling"]
    return await render(request, "features.html", features=feats, overview=overview, latest_plan=latest_plan,
                        docs=docs, tooling_slugs=tooling)


async def feature_page(request: Request) -> Response:
    project, feature = request.path_params["project"], request.path_params["feature"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        doc = await store.feature_doc(conn, project, feature)
        timeline = [d for d in await store.list_documents(conn, project, feature=feature, limit=300)
                    if d["type"] in ("plan", "handoff", "decision", "task")]
        entry = next((c for c in await store.catalog(conn, project) if c["slug"] == feature), {})
    return await render(request, "feature.html", feature=feature, doc=doc, timeline=timeline,
                        description=entry.get("description"), paths=entry.get("paths") or [])


async def export_doc(request: Request) -> Response:
    """A living doc alone, as a self-contained HTML file to download (the overview when there is no feature)."""
    project, feature = request.path_params["project"], request.path_params.get("feature")
    pool, _ = await services.get()
    async with pool.connection() as conn:
        doc = await store.feature_doc(conn, project, feature)
        entry = next((c for c in await store.catalog(conn, project) if c["slug"] == feature), {}) if feature else {}
        lang = i18n.lang_of(await _gate_config(conn, project))
    if not doc:
        return PlainTextResponse("No living doc yet.", status_code=404)
    title = feature or "Overview"
    html = templates.get_template("doc_export.html").render(
        title=title, project=project, lang=lang, doc=doc, description=entry.get("description"),
        css=Markup((_HERE / "static" / "app.css").read_text()), has_diagrams=bool(re.search(r"mermaid", json.dumps(doc["body"]))))
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{project}-{title}") + ".html"
    return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="{name}"'})


async def triage_page(request: Request) -> Response:
    """Deviations the runner's classifier judged, newest first, with the answers behind each verdict."""
    project = request.path_params["project"]
    pool, _ = await services.get()
    async with pool.connection() as conn:
        undo = {}
        for t in await store.list_documents(conn, project, type="task", limit=None):
            src = str(t["body"].get("source", ""))
            if src.startswith("decision:"):
                undo.setdefault(src.split(":", 1)[1], t)
        rows = []
        waiting = []  # proposed deviations the classifier has not judged (no key, backend down, runner crash)
        for d in await store.list_documents(conn, project, type="decision", limit=None):
            if not d["body"].get("triage_history"):
                if d["status"] == "proposed" and d["body"].get("deviation"):
                    waiting.append(d)
            else:
                rows.append({"doc": d, "triage": d["body"]["triage_history"][-1],
                             "exhausted": bool(d["body"].get("triage_exhausted")),
                             "conflict": bool(d["body"].get("triage_conflict")), "undo": undo.get(str(d["id"]))})
        revisions = [p for p in await store.list_documents(conn, project, type="plan", limit=None)
                     if ((p["body"].get("preflight") or {}).get("triage"))]
        on = await _triage_on(conn, project)
    rows.sort(key=lambda r: r["triage"].get("at") or "", reverse=True)
    revisions.sort(key=lambda p: p["body"]["preflight"]["triage"].get("at") or "", reverse=True)
    return await render(request, "triage.html", rows=rows, on=on, waiting=waiting if on else [], revisions=revisions)


async def insights_page(request: Request) -> Response:
    pool, indexer = await services.get()
    async with pool.connection() as conn:
        data = await insights.build(conn, request.path_params["project"], indexer.embedder)
    scored = [a for a in data["adherence"]]
    avg = sum(a["avg"] * a["n"] for a in scored) / sum(a["n"] for a in scored) if scored else None
    layers = sorted({a["layer"] for a in scored})
    grid: dict[str, dict] = {}
    for a in scored:
        grid.setdefault(a["feature"], {})[a["layer"]] = a["avg"]
    return await render(request, "insights.html", i=data, avg_adherence=avg, layers=layers, grid=grid,
                        gate_failures=sum(g["failures"] for g in data["gates"]))


def routes() -> list:
    return [
        Route("/", lambda r: RedirectResponse("/ui")),
        Route("/ui", home),
        Route("/ui/p/{project}", lambda r: RedirectResponse(f"/ui/p/{r.path_params['project']}/queue")),
        Route("/ui/p/{project}/search", search_page),
        Route("/ui/p/{project}/lab", lab_page),
        Route("/ui/p/{project}/lab/eval", lab_eval, methods=["POST"]),
        Route("/ui/p/{project}/lab/questions", lab_question, methods=["POST"]),
        Route("/ui/p/{project}/documents", documents_page),
        Route("/ui/p/{project}/documents/{doc_id:int}", document_page),
        Route("/ui/p/{project}/config",
              lambda r: RedirectResponse(f"/ui/p/{r.path_params['project']}/settings", status_code=301)),
        Route("/ui/p/{project}/settings", settings_page, methods=["GET", "POST"]),
        Route("/ui/p/{project}/settings/proposal", settings_proposal_page, methods=["GET", "POST"]),
        Route("/ui/p/{project}/settings/versions", settings_versions_page),
        Route("/ui/p/{project}/settings/versions/{n:int}", settings_version_page),
        Route("/ui/p/{project}/settings/versions/{n:int}/restore", settings_restore, methods=["POST"]),
        Route("/ui/p/{project}/approvals", approvals_page),
        Route("/ui/p/{project}/queue", queue_page),
        Route("/ui/p/{project}/queue/pause", queue_pause, methods=["POST"]),
        Route("/ui/p/{project}/queue/resume", queue_resume, methods=["POST"]),
        Route("/ui/p/{project}/waves", waves_page),
        Route("/ui/p/{project}/features", features_page),
        Route("/ui/p/{project}/insights", insights_page),
        Route("/ui/p/{project}/triage", triage_page),
        Route("/ui/p/{project}/features/{feature}", feature_page),
        Route("/ui/p/{project}/features/{feature}/export", export_doc),
        Route("/ui/p/{project}/overview/export", export_doc),
        Route("/ui/p/{project}/documents/{doc_id:int}/transition", transition, methods=["POST"]),
        Route("/ui/p/{project}/documents/{doc_id:int}/after-merge-review", after_merge, methods=["POST"]),
        Route("/ui/p/{project}/conventions", conventions_page, methods=["GET", "POST"]),
        Route("/ui/p/{project}/conventions/{doc_id:int}", convention_edit, methods=["POST"]),
        Route("/ui/p/{project}/risks", risks_page, methods=["GET"]),
        Route("/ui/p/{project}/risks/{doc_id:int}", risk_edit, methods=["POST"]),
        Mount("/static", StaticFiles(directory=_HERE / "static"), name="static"),
    ]
