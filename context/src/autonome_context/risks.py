"""Risks: what matters to the human, in product language. A risk is a document that an agent proposes and
the human adopts (proposed -> active), like a convention. Active risks are matched to the work by the
paths (globs) and features they name."""

import re
from fnmatch import fnmatchcase
from typing import Literal

from psycopg import AsyncConnection

from . import store
from .rules import Forbidden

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
