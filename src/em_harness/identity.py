"""Map the handle a tool reports to a roster member id.

Every tool names people differently: a code host login, a chat user id or display
name, a tracker email, a pager user name. Resolution uses only what the config
lists explicitly (handles, aliases and the display name). It never guesses
an email from a name or fuzzy-matches, because a wrong attribution is worse than
an unresolved one: unknown handles return None and the caller keeps the raw value.

Former members (active: false) still resolve, so history stays attributed.
A handle claimed by two people resolves to nobody and is listed in `conflicts`.
"""
from __future__ import annotations

from .config.schema import Harness, Person

# Which handle fields a source's raw values may match, in priority order.
SOURCE_FIELDS: dict[str, tuple[str, ...]] = {
    "code": ("github",),
    "github": ("github",),
    "chat": ("slack",),
    "slack": ("slack",),
    "tracker": ("tracker", "email"),
    "linear": ("tracker", "email"),
    "jira": ("tracker", "email"),
    "github_issues": ("github", "tracker"),
    "paging": ("pager", "email"),
    "pagerduty": ("pager", "email"),
    "email": ("email",),
}
HANDLE_FIELDS = ("github", "slack", "tracker", "pager", "email")
GENERIC = "generic"  # display name and aliases; matched for every source


def normalize(raw: str) -> str:
    return raw.strip().lstrip("@").strip().casefold()


class Identity:
    def __init__(self, harness: Harness):
        self._people: dict[str, Person] = {p.id: p for p in harness.people()}
        self._index: dict[str, dict[str, str | None]] = {f: {} for f in (*HANDLE_FIELDS, GENERIC)}
        self.conflicts: dict[tuple[str, str], set[str]] = {}
        for p in harness.people():
            for f in HANDLE_FIELDS:
                v = getattr(p.handles, f)
                if v:
                    self._add(f, v, p.id)
            # Not the id: ids are short config keys ("alice") and would claim any
            # stranger whose login happens to match.
            for v in (p.display, *p.handles.aliases):
                self._add(GENERIC, v, p.id)

    def _add(self, field: str, raw: str, pid: str) -> None:
        key = normalize(raw)
        if not key:
            return
        bucket = self._index[field]
        held = bucket.get(key, pid)
        if key in bucket and held != pid:
            self.conflicts.setdefault((field, key), {held} if held else set()).add(pid)
            bucket[key] = None  # ambiguous: resolve to nobody
        else:
            bucket[key] = held

    def resolve(self, raw: str | None, source: str | None = None) -> str | None:
        """Member id for `raw`, or None. With `source`, that source's handle fields
        are tried first; the display name and aliases are always tried last."""
        if not raw:
            return None
        key = normalize(raw)
        if source is not None:
            order = (*SOURCE_FIELDS.get(source, ()), GENERIC)
        else:
            order = (*HANDLE_FIELDS, GENERIC)
        for f in order:
            bucket = self._index[f]
            if key in bucket:
                return bucket[key]  # None when ambiguous; a conflict is not a fallthrough
        return None

    def lookup(self, raw: str | None) -> str | None:
        """For input a person typed on purpose (a CLI flag): a roster id as written,
        else any handle, alias or display name. Never used for ingested handles."""
        if raw and raw.strip() in self._people:
            return raw.strip()
        return self.resolve(raw)

    def person(self, member_id: str) -> Person | None:
        return self._people.get(member_id)
