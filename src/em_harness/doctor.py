"""`emh doctor`: is this instance fit to run a skill right now?

Checks the operational failures unit tests cannot see: a config that no longer
validates, a credential that will not resolve (a locked password manager, an
unset variable), a store that was never created, and collectors whose newest run
failed, came back partial or is stale. Read-only, apart from whatever prompt a
password manager shows while a credential is resolved.

`--for <skill>` narrows the source checks to what that skill reads. A source the
skill uses but the config leaves out is a warning, not a failure: skills skip
sections whose source is not configured.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from . import config as configmod
from . import secrets as secretsmod
from .collectors import CollectorContext, registry
from .identity import Identity
from .home import Home
from .storage import db

Status = Literal["ok", "warn", "fail", "skip"]

# Which sources.* sections each skill reads.
SKILL_SOURCES: dict[str, tuple[str, ...]] = {
    "radar": ("tracker", "code", "chat", "paging", "observability"),
    "team-weekly": ("tracker", "code", "chat", "paging", "observability"),
    "one-on-one": ("tracker", "code", "chat"),
    "backlog-gardener": ("tracker",),
    "capacity-review": ("tracker",),
    "status-updates": ("tracker",),
    "group-board": ("tracker",),
    "implement-issues": ("tracker", "code"),
    "weekly-cadence": ("tracker", "code", "chat"),
    "weekly-win": ("tracker", "code", "observability"),
    "weekly-polish": ("chat",),
    "intake": (),
    "delegate": ("tracker", "code"),
    "one-on-one-notes": (),
    "read-slack": ("chat",),
    "search": (),
    # names used by `emh context`
    "backlog": ("tracker",),
    "capacity": ("tracker", "paging"),
    "ritual": ("tracker", "code", "chat"),
}
SECTIONS = ("tracker", "code", "chat", "paging", "observability")


@dataclass
class Check:
    name: str
    status: Status
    detail: str = ""


def run(home: Home, skill: str | None = None,
        resolve: Callable[..., str] | None = None,
        install: Callable[[], list[Check]] | None = None) -> list[Check]:
    """`install` supplies the install rows (`setup.doctor_rows`); they come first because
    a config failure returns early and the install may be why the config is missing."""
    resolve = resolve or secretsmod.resolve
    if skill is not None and skill not in SKILL_SOURCES:
        raise KeyError(f"unknown skill {skill!r} (known: {', '.join(sorted(SKILL_SOURCES))})")
    checks: list[Check] = list(install()) if install else []

    try:
        cfg = configmod.load(home.config)
    except configmod.ConfigError as e:
        first = e.errors[0] if e.errors else "invalid"
        more = f" (+{len(e.errors) - 1} more; run `emh config validate`)" if len(e.errors) > 1 else ""
        return checks + [Check("config", "fail", first + more)]
    checks.append(Check("config", "warn" if cfg.warnings else "ok",
                        f"{len(cfg.warnings)} warning(s); run `emh config validate`" if cfg.warnings else "valid"))

    wanted = SKILL_SOURCES[skill] if skill else SECTIONS
    configured = cfg.harness.sources.configured()
    sections = [s for s in wanted if s in configured]
    for s in wanted:
        if s not in configured and skill:
            checks.append(Check(f"source {s}", "warn", f"not configured; {skill} skips what needs it"))

    # Credentials: what the config names, plus any a collector falls back to
    # (e.g. the local gh login when no code-host credential is configured).
    ctx = CollectorContext(home=home, config=cfg, identity=Identity(cfg.harness))
    for s in sections:
        refs = configmod.secret_refs(configured[s], f"sources.{s}")
        for cls, settings in registry.enabled(cfg):
            if cls.section == s:
                refs += [r for r in cls(ctx, settings).credential_refs() if r not in refs]
        if not refs:
            checks.append(Check(f"credentials {s}", "ok", "none configured (tool's own login)"))
        for path, ref in refs:
            try:
                resolve(ref, label=path)
                checks.append(Check(f"credential {path}", "ok", "resolved"))
            except secretsmod.SecretError as e:
                checks.append(Check(f"credential {path}", "fail", str(e)))

    # Store.
    latest: dict[str, dict] = {}
    if not home.db_path.exists():
        checks.append(Check("store", "fail", f"missing; run `emh db init` ({home.db_path})"))
    else:
        try:
            conn = db.connect(home.db_path, read_only=True)
        except Exception as e:
            checks.append(Check("store", "fail", f"cannot open: {e}"))
        else:
            try:
                version = db.schema_version(conn)
                if version is None or version < db.SCHEMA_VERSION:
                    checks.append(Check("store", "fail", f"schema {version} is behind {db.SCHEMA_VERSION}; run `emh db migrate`"))
                else:
                    checks.append(Check("store", "ok", f"schema {version}"))
                    latest = db.latest_runs(conn)
            finally:
                conn.close()

    # Freshness of each collector the selected sections enable.
    enabled = [(cls, st) for cls, st in registry.enabled(cfg) if cls.section in sections]
    for section, kind in registry.unmatched(cfg):
        if section in sections:
            checks.append(Check(f"collect {section}", "warn", f"no collector installed for kind '{kind}'"))
    for cls, _ in enabled:
        run_ = latest.get(cls.name)
        name = f"collect {cls.name}"
        if run_ is None:
            checks.append(Check(name, "warn", "never collected; run `emh collect`"))
            continue
        age = run_["age_minutes"]
        detail = f"{run_['status']}, {_age(age)} old, {run_['rows']} rows"
        with_err = detail + (f": {run_['error']}" if run_["error"] else "")
        if run_["status"] == "error":
            checks.append(Check(name, "fail", with_err))
        elif run_["status"] == "partial":
            checks.append(Check(name, "warn", with_err))
        elif age is not None and age > cls.max_age_minutes:
            checks.append(Check(name, "warn", f"{detail} (stale; limit {_age(cls.max_age_minutes)})"))
        else:
            checks.append(Check(name, "ok", detail))
    return checks


def _age(minutes: int | None) -> str:
    if minutes is None:
        return "?"
    if minutes < 120:
        return f"{minutes}m"
    if minutes < 48 * 60:
        return f"{minutes // 60}h"
    return f"{minutes // (24 * 60)}d"


def exit_code(checks: list[Check]) -> int:
    return 1 if any(c.status == "fail" for c in checks) else 0
