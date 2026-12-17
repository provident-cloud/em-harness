"""Plan files: proposed changes to an external system, waiting for a person.

A skill never writes to a tracker itself. It writes a plan file to
`<home>/data/plans/<timestamp>-<skill>.json`, a person reads it (`emh plan show`),
approves some or all items (`emh plan approve`), and `emh apply` executes the
approved ones. The file is JSON so any harness can produce and inspect it:

    {
      "schema_version": 1,
      "id": "20260310T120000Z-gardener",       # the file stem
      "skill": "gardener",
      "tracker": "linear",                     # sources.tracker.kind when written
      "created_at": "...", "expires_at": "...",
      "summary": "...",
      "context": {...},                        # free-form, for the reviewer
      "items": [
        {
          "id": "i1",
          "action": "set_state",               # one of ACTIONS
          "target": "ENG-123",                 # issue key, project, initiative or team
          "params": {"category": "canceled"},
          "rationale": "why",
          "provenance": {"skill": "gardener", "derived_from_untrusted_text": true},
          "preconditions": [{"state_category_in": ["backlog"]}],
          "needs": [],                         # params still to be filled in
          "evidence": {...},                   # optional, for the reviewer
          "comments_read_at": null,            # stamped by `emh tracker comments`
          "approval": null | {"by", "at", "digest", "explicit"},
          "status": "proposed" | "approved" | "applied" | "failed",
          "applied_at": null, "result": null
        }
      ]
    }

Rules the code enforces, here and in plans/apply.py:

- An item is applied only when approved, and only while its action, target, params
  and preconditions are what was approved (the approval carries a digest of them).
- An item whose content came from ingested text (ticket, chat or document text) is
  untrusted. It is approved only when named explicitly, never by a blanket approve,
  and nothing applies it automatically. An item that does not say is untrusted.
- An item with unfilled `needs` cannot be approved.
- A plan expires (default seven days). An expired plan is neither approved nor applied.
- Closing or canceling an issue needs a live read of its comments inside the plan's
  lifetime (`comments_read_at`), so a reply that changed the picture is not missed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1
DEFAULT_TTL = timedelta(days=7)
CLOSING_CATEGORIES = frozenset({"done", "canceled"})
STATUSES = ("proposed", "approved", "applied", "failed")

# action -> (required params, optional params)
ACTIONS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "comment": (frozenset({"body"}), frozenset()),
    "delete_own_comment": (frozenset({"comment_id"}), frozenset()),
    "add_labels": (frozenset({"labels"}), frozenset()),
    "remove_labels": (frozenset({"labels"}), frozenset()),
    "set_state": (frozenset(), frozenset({"category", "state"})),
    "set_priority": (frozenset({"priority"}), frozenset()),
    "set_assignee": (frozenset({"assignee"}), frozenset()),
    "set_due_date": (frozenset({"due_date"}), frozenset()),
    "set_project": (frozenset({"project"}), frozenset({"milestone"})),
    "create_issue": (frozenset({"title"}), frozenset({"body", "labels", "priority", "assignee", "state",
                                                      "project", "milestone", "due_date"})),
    "project_update": (frozenset({"body"}), frozenset({"health", "target_date"})),
    "initiative_update": (frozenset({"body"}), frozenset({"health"})),
    # chat, not tracker: routed to the chat writer by `emh apply` (see publish.py)
    "chat_canvas": (frozenset({"title", "body"}), frozenset()),
    "chat_message": (frozenset({"text"}), frozenset({"thread_ts"})),
}
PRECONDITIONS = ("state_category_in", "labels_include", "labels_exclude")
_STEM_RE = re.compile(r"[^a-z0-9_-]+")


class PlanError(ValueError):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def plans_dir(home) -> Path:
    return home.data / "plans"


# ------------------------------------------------------------------ building


def normalize_item(raw: dict[str, Any], skill: str, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PlanError(f"items[{index}]: expected an object")
    prov = dict(raw.get("provenance") or {})
    prov.setdefault("skill", skill)
    # Unknown provenance is treated as untrusted: the safe default.
    prov["derived_from_untrusted_text"] = prov.get("derived_from_untrusted_text") is not False
    return {
        "id": str(raw.get("id") or f"i{index + 1}"),
        "action": raw.get("action"),
        "target": raw.get("target") or "",
        "params": dict(raw.get("params") or {}),
        "rationale": raw.get("rationale") or "",
        "provenance": prov,
        "preconditions": list(raw.get("preconditions") or []),
        "needs": list(raw.get("needs") or []),
        "evidence": raw.get("evidence"),
        "comments_read_at": raw.get("comments_read_at"),
        "approval": None,
        "status": "proposed",
        "applied_at": None,
        "result": None,
    }


def new_plan(skill: str, items: Iterable[dict[str, Any]], *, now: datetime | None = None,
             ttl: timedelta = DEFAULT_TTL, tracker: str | None = None, summary: str = "",
             context: dict[str, Any] | None = None) -> dict[str, Any]:
    now = now or utcnow()
    if not skill or not _STEM_RE.sub("", skill.lower()):
        raise PlanError("a plan needs a skill name")
    plan = {
        "schema_version": SCHEMA_VERSION,
        "id": None,
        "skill": skill,
        "tracker": tracker,
        "created_at": _iso(now),
        "expires_at": _iso(now + ttl),
        "summary": summary,
        "context": context or {},
        "items": [normalize_item(it, skill, i) for i, it in enumerate(items)],
    }
    errors = validate(plan)
    if errors:
        raise PlanError("; ".join(errors))
    return plan


def validate(plan: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if plan.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version: expected {SCHEMA_VERSION}, got {plan.get('schema_version')!r}")
    for k in ("skill", "created_at", "expires_at"):
        if not plan.get(k):
            errors.append(f"{k}: required")
    seen: set[str] = set()
    for i, it in enumerate(plan.get("items") or []):
        here = f"items[{i}]"
        if it["id"] in seen:
            errors.append(f"{here}.id: duplicate {it['id']!r}")
        seen.add(it["id"])
        action = it.get("action")
        if action not in ACTIONS:
            errors.append(f"{here}.action: unknown {action!r} (one of {', '.join(sorted(ACTIONS))})")
            continue
        required, optional = ACTIONS[action]
        params = it.get("params") or {}
        missing = required - set(params) - set(it.get("needs") or [])
        if missing:
            errors.append(f"{here}.params: missing {', '.join(sorted(missing))}")
        unknown = set(params) - required - optional
        if unknown:
            errors.append(f"{here}.params: unknown {', '.join(sorted(unknown))} for {action}")
        if action == "set_state" and len({"category", "state"} & set(params)) != 1:
            errors.append(f"{here}.params: set_state takes exactly one of category or state")
        if action != "create_issue" and not it.get("target"):
            errors.append(f"{here}.target: required for {action}")
        for j, pre in enumerate(it.get("preconditions") or []):
            if not isinstance(pre, dict) or len(pre) != 1 or next(iter(pre)) not in PRECONDITIONS:
                errors.append(f"{here}.preconditions[{j}]: expected one of {', '.join(PRECONDITIONS)}")
        if it.get("status") not in STATUSES:
            errors.append(f"{here}.status: unknown {it.get('status')!r}")
    return errors


# ------------------------------------------------------------------ files


def write(home, plan: dict[str, Any]) -> Path:
    """Write a new plan file and return its path. The plan id is the file stem."""
    d = plans_dir(home)
    d.mkdir(parents=True, exist_ok=True)
    stamp = parse_ts(plan["created_at"]).strftime("%Y%m%dT%H%M%SZ")
    stem = f"{stamp}-{_STEM_RE.sub('-', plan['skill'].lower()).strip('-')}"
    path, n = d / f"{stem}.json", 1
    while path.exists():
        n += 1
        path = d / f"{stem}-{n}.json"
    plan["id"] = path.stem
    save(path, plan)
    return path


def save(path: Path, plan: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(plan, indent=2, default=str) + "\n")
    os.replace(tmp, path)


def load(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    try:
        plan = json.loads(p.read_text())
    except FileNotFoundError:
        raise PlanError(f"no plan file at {p}") from None
    except json.JSONDecodeError as e:
        raise PlanError(f"{p}: not valid JSON ({e})") from None
    if not isinstance(plan, dict):
        raise PlanError(f"{p}: expected a JSON object")
    plan.setdefault("id", p.stem)
    errors = validate(plan)
    if errors:
        raise PlanError(f"{p}: " + "; ".join(errors))
    return plan


def resolve_path(home, ref: str) -> Path:
    """A path as given, or a plan id / file name under the plans directory."""
    p = Path(ref).expanduser()
    if p.exists():
        return p
    for cand in (plans_dir(home) / ref, plans_dir(home) / f"{ref}.json"):
        if cand.exists():
            return cand
    raise PlanError(f"no plan file {ref!r} (looked in {plans_dir(home)})")


def list_plans(home) -> list[Path]:
    d = plans_dir(home)
    return sorted(d.glob("*.json")) if d.exists() else []


# ------------------------------------------------------------------ rules


def digest(item: dict[str, Any]) -> str:
    body = {k: item.get(k) for k in ("action", "target", "params", "preconditions")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:16]


def untrusted(item: dict[str, Any]) -> bool:
    return (item.get("provenance") or {}).get("derived_from_untrusted_text") is not False


def expired(plan: dict[str, Any], now: datetime) -> bool:
    return now >= parse_ts(plan["expires_at"])


def item(plan: dict[str, Any], item_id: str) -> dict[str, Any]:
    for it in plan["items"]:
        if it["id"] == item_id:
            return it
    raise PlanError(f"plan {plan.get('id')} has no item {item_id!r} "
                    f"(items: {', '.join(i['id'] for i in plan['items']) or 'none'})")


def approve(plan: dict[str, Any], ids: list[str] | None, *, by: str,
            now: datetime | None = None) -> tuple[list[str], list[str], list[str]]:
    """Approve the named items, or every trusted, filled-in pending item when `ids`
    is empty. Returns (approved ids, untrusted ids left pending because they were
    not named, ids left pending because they still have `needs`). Naming an item
    that still has needs is an error."""
    now = now or utcnow()
    if not by:
        raise PlanError("an approval needs an approver (--by)")
    if expired(plan, now):
        raise PlanError(f"plan {plan.get('id')} expired at {plan['expires_at']}; draft a new one")
    explicit = bool(ids)
    chosen = [item(plan, i) for i in ids] if explicit else [
        it for it in plan["items"] if it["status"] in ("proposed", "failed")]
    done, held, unfilled = [], [], []
    for it in chosen:
        if it["status"] == "applied":
            if explicit:
                raise PlanError(f"item {it['id']} was already applied")
            continue
        if it.get("needs"):
            if not explicit:
                unfilled.append(it["id"])
                continue
            raise PlanError(f"item {it['id']} still needs {', '.join(it['needs'])}; "
                            f"fill them with `emh plan edit` before approving")
        if untrusted(it) and not explicit:
            held.append(it["id"])
            continue
        it["approval"] = {"by": by, "at": _iso(now), "digest": digest(it), "explicit": explicit}
        it["status"] = "approved"
        done.append(it["id"])
    return done, held, unfilled


def edit(plan: dict[str, Any], item_id: str, sets: dict[str, Any]) -> dict[str, Any]:
    """Set params on an item. Any change withdraws the item's approval."""
    it = item(plan, item_id)
    if it["status"] == "applied":
        raise PlanError(f"item {item_id} was already applied; edit a new plan instead")
    required, optional = ACTIONS[it["action"]]
    unknown = set(sets) - required - optional
    if unknown:
        raise PlanError(f"{it['action']} has no param {', '.join(sorted(unknown))} "
                        f"(params: {', '.join(sorted(required | optional))})")
    it["params"].update(sets)
    it["needs"] = [n for n in it.get("needs") or [] if n not in sets]
    it["approval"] = None
    it["status"] = "proposed"
    errors = validate(plan)
    if errors:
        raise PlanError("; ".join(errors))
    return it


def stamp_comments(plan: dict[str, Any], item_id: str, at: datetime) -> dict[str, Any]:
    it = item(plan, item_id)
    it["comments_read_at"] = _iso(at)
    return it


def comments_fresh(plan: dict[str, Any], it: dict[str, Any], now: datetime) -> bool:
    """True when the item's comments were read live after the plan was drafted and
    the plan has not expired since."""
    read = parse_ts(it.get("comments_read_at"))
    if read is None:
        return False
    return parse_ts(plan["created_at"]) <= read <= now and not expired(plan, now)


def gate(plan: dict[str, Any], it: dict[str, Any], now: datetime) -> str | None:
    """Why this item may not be applied now, or None when it may."""
    if expired(plan, now):
        return f"plan expired at {plan['expires_at']}"
    if it.get("needs"):
        return f"still needs {', '.join(it['needs'])}"
    appr = it.get("approval")
    if not appr or it["status"] not in ("approved", "failed"):
        return "not approved"
    if appr.get("digest") != digest(it):
        return "changed after it was approved; approve it again"
    if untrusted(it) and not appr.get("explicit"):
        return "derived from untrusted text; approve it by id"
    return None


def counts(plan: dict[str, Any]) -> dict[str, int]:
    out = {s: 0 for s in STATUSES}
    for it in plan["items"]:
        out[it["status"]] = out.get(it["status"], 0) + 1
    return out
