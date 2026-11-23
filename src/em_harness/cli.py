"""`emh` command line. The CLI is the primary interface; skills and the MCP server call it."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from importlib import resources
from pathlib import Path

import yaml

from . import config as configmod
from . import home as homemod
from . import leakcheck


def _repo_root() -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("ERROR: not inside a git work tree")
    return Path(out.stdout.strip())


def cmd_paths(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    print(f"home      {h.root}")
    for name in ("config", "store", "data", "private", "backups", "db_path", "denylist"):
        print(f"{name:<9} {getattr(h, name)}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    try:
        created = homemod.init(h)
    except homemod.HomeInsideRepo as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"instance home ready at {h.root}")
    for p in created:
        print(f"  created {p}")
    if args.example:
        src = resources.files("em_harness") / "examples" / "config"
        for name in configmod.FILES:
            dest = h.config / name
            if dest.exists():
                print(f"  kept    {dest} (already exists)")
                continue
            dest.write_text((src / name).read_text())
            print(f"  example {dest}")
    return 0


def _load_config(args: argparse.Namespace) -> configmod.Config | None:
    h = homemod.resolve(args.home)
    try:
        return configmod.load(h.config)
    except configmod.ConfigError as e:
        for err in e.errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return None


def cmd_config_validate(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    errors, warnings = configmod.validate(h.config)
    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    if errors:
        print(f"config: {len(errors)} error(s) in {h.config}", file=sys.stderr)
        return 1
    print(f"config: ok ({h.config}; {len(warnings)} warning(s))")
    return 0


def _emit(value, as_json: bool) -> None:
    if as_json:
        print(json.dumps(value, indent=2, default=str))
    elif isinstance(value, (dict, list)):
        print(yaml.safe_dump(value, sort_keys=False).rstrip())
    elif value is None:
        print("null")
    else:
        print(value)


def _table(rows: list[tuple]) -> None:
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip())


def cmd_config_get(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    if cfg is None:
        return 1
    try:
        value = configmod.get(cfg, args.key)
    except KeyError as e:
        print(f"ERROR: no config key {e.args[0]!r}", file=sys.stderr)
        return 1
    _emit(value, args.json)
    return 0


def cmd_roster(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    if cfg is None:
        return 1
    team = cfg.harness.team
    members = team.members if args.all else team.active_members()
    if args.json:
        _emit({"team": team.name,
               "manager": configmod.to_plain(cfg.harness.manager),
               "members": configmod.to_plain(members)}, True)
        return 0
    mgr = cfg.harness.manager
    rows = [("id", "display", "role", "discipline", "status", "github"),
            (mgr.id, mgr.display, mgr.role or "", "manager", "active", mgr.handles.github or "")]
    for m in members:
        status = "active" if m.active else f"left {m.left_on}"
        rows.append((m.id, m.display, m.role or "", m.discipline, status, m.handles.github or ""))
    _table(rows)
    return 0


def cmd_db(args: argparse.Namespace) -> int:
    from .storage import db

    h = homemod.resolve(args.home)
    if not h.root.exists():
        print(f"ERROR: no instance home at {h.root}; run `emh init` first", file=sys.stderr)
        return 1
    if args.db_cmd == "migrate" and not h.db_path.exists():
        print(f"ERROR: no store at {h.db_path}; run `emh db init`", file=sys.stderr)
        return 1
    conn = db.connect(h.db_path)
    try:
        version = db.migrate(conn)
    finally:
        conn.close()
    print(f"store ready at {h.db_path} (schema {version})")
    return 0


def parse_since(text: str) -> datetime:
    """`7d`, `12h`, `30m`, an ISO date or an ISO datetime -> aware UTC datetime."""
    units = {"d": "days", "h": "hours", "m": "minutes"}
    if len(text) > 1 and text[-1] in units and text[:-1].isdigit():
        return datetime.now(timezone.utc) - timedelta(**{units[text[-1]]: int(text[:-1])})
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _collector_context(args: argparse.Namespace):
    from .collectors import CollectorContext
    from .identity import Identity

    cfg = _load_config(args)
    if cfg is None:
        return None
    return CollectorContext(home=homemod.resolve(args.home), config=cfg, identity=Identity(cfg.harness))


def cmd_collect(args: argparse.Namespace) -> int:
    from . import secrets
    from .collectors import registry

    try:
        since = parse_since(args.since) if args.since else None
    except ValueError:
        print(f"ERROR: --since expects 7d, 12h, 30m or an ISO date, got {args.since!r}", file=sys.stderr)
        return 1
    ctx = _collector_context(args)
    if ctx is None:
        return 1
    try:
        chosen = registry.select(ctx, args.sources)
    except KeyError as e:
        print(f"ERROR: {e.args[0]}", file=sys.stderr)
        return 1
    for section, kind in registry.unmatched(ctx.config):
        print(f"note: sources.{section} (kind '{kind}') has no installed collector; skipped", file=sys.stderr)
    if not chosen:
        print("nothing to collect: no configured source has an installed collector")
        return 0
    # Resolve every credential first, so a locked password manager prompts once up
    # front instead of failing whichever collector happens to run first.
    refs = [(path, ref) for c in chosen for path, ref in c.credential_refs()]
    for path, ref in dict(refs).items():
        try:
            secrets.resolve(ref, label=path)
        except secrets.SecretError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            return 1
    statuses = set()
    for c in chosen:
        result = c.run(since=since, dry_run=args.dry_run, force=args.force)
        print(result.summary())
        statuses.add(result.status)
    if "error" in statuses:
        return 1
    return 2 if "partial" in statuses else 0


def cmd_doctor(args: argparse.Namespace) -> int:
    from . import doctor

    h = homemod.resolve(args.home)
    try:
        checks = doctor.run(h, args.skill)
    except KeyError as e:
        print(f"ERROR: {e.args[0]}", file=sys.stderr)
        return 1
    if args.json:
        _emit([vars(c) for c in checks], True)
    else:
        _table([("check", "status", "detail")] + [(c.name, c.status, c.detail) for c in checks])
        fails = sum(c.status == "fail" for c in checks)
        warns = sum(c.status == "warn" for c in checks)
        print(f"\ndoctor: {fails} failing, {warns} warning(s)" + (f" for {args.skill}" if args.skill else ""))
    return doctor.exit_code(checks)


def cmd_capabilities(args: argparse.Namespace) -> int:
    from .collectors import registry
    from .storage import db

    cfg = _load_config(args)
    if cfg is None:
        return 1
    h = homemod.resolve(args.home)
    caps = registry.capabilities(cfg)
    counts: dict[str, int] = {}
    if h.db_path.exists():
        conn = db.connect(h.db_path, read_only=True)
        try:
            if db.schema_version(conn) is not None:
                for t in caps:
                    counts[t] = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        finally:
            conn.close()
    out = {
        "tables": {t: {"populated_by": names, "available": bool(names), "rows": counts.get(t)}
                   for t, names in caps.items()},
        "unmatched_sources": [{"section": s, "kind": k} for s, k in registry.unmatched(cfg)],
    }
    if args.json:
        _emit(out, True)
        return 0
    rows = [("table", "collectors", "rows")]
    for t, info in out["tables"].items():
        rows.append((t, ", ".join(info["populated_by"]) or "-", "" if info["rows"] is None else info["rows"]))
    _table(rows)
    for u in out["unmatched_sources"]:
        print(f"note: sources.{u['section']} (kind '{u['kind']}') has no installed collector")
    return 0


def cmd_leak_check(args: argparse.Namespace) -> int:
    h = homemod.resolve(args.home)
    rules = leakcheck.load_rules(h.config)
    if args.path:
        findings, scope = leakcheck.scan_dir(Path(args.path), rules), f"directory {args.path}"
    elif args.message:
        findings, scope = leakcheck.scan_message(Path(args.message).read_text(), rules), "commit message"
    elif args.history:
        findings, scope = leakcheck.scan_history(_repo_root(), rules), "full history"
    else:
        findings = leakcheck.scan(_repo_root(), staged=args.staged, terms=rules)
        scope = "staged changes" if args.staged else "tracked files"
    layers = "patterns + instance rules" if rules else "patterns only (no instance denylist found)"
    blocking = [f for f in findings if not f.warn]
    warnings = [f for f in findings if f.warn]
    if args.summary:
        from collections import Counter
        by = Counter((f.rule, f.detail.lower()) for f in findings)
        for (rule, detail), n in by.most_common(args.summary):
            print(f"{n:6d}  {rule:<14} {detail}")
    else:
        for f in findings:
            print(f, file=sys.stderr)
    if blocking:
        print(f"\nleak-check: {len(blocking)} blocking, {len(warnings)} warning(s) in {scope} [{layers}]", file=sys.stderr)
        return 1
    print(f"leak-check: clean ({scope}, {layers}; {len(warnings)} warning(s))")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="emh")
    p.add_argument("--home", help=f"instance home (default: ${homemod.ENV_VAR} or XDG data dir)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("paths", help="show where the instance lives").set_defaults(fn=cmd_paths)
    ini = sub.add_parser("init", help="create the instance home")
    ini.add_argument("--example", action="store_true", help="also copy the example config files (never overwrites)")
    ini.set_defaults(fn=cmd_init)

    cfg = sub.add_parser("config", help="validate or read the instance config")
    cfg_sub = cfg.add_subparsers(dest="config_cmd", required=True)
    cfg_sub.add_parser("validate", help="check every config file and report all problems").set_defaults(fn=cmd_config_validate)
    get = cfg_sub.add_parser("get", help="print one value, e.g. team.members.alice.handles.github")
    get.add_argument("key")
    get.add_argument("--json", action="store_true")
    get.set_defaults(fn=cmd_config_get)

    ros = sub.add_parser("roster", help="list the manager and team members")
    ros.add_argument("--json", action="store_true")
    ros.add_argument("--all", action="store_true", help="include former members")
    ros.set_defaults(fn=cmd_roster)

    dbp = sub.add_parser("db", help="create or migrate the local store")
    dbp.add_argument("db_cmd", choices=["init", "migrate"],
                     help="init creates the store if needed; migrate requires it to exist. Both are idempotent.")
    dbp.set_defaults(fn=cmd_db)

    col = sub.add_parser("collect", help="pull configured sources into the store (exit 2 = partial)")
    col.add_argument("sources", nargs="*", help="collector names, source sections or kinds (default: all enabled)")
    col.add_argument("--since", help="ignore cursors and fetch from here: 7d, 12h, 30m or an ISO date")
    col.add_argument("--dry-run", action="store_true", help="fetch and count, write nothing")
    col.add_argument("--force", action="store_true", help="allow a snapshot to replace existing rows with none")
    col.set_defaults(fn=cmd_collect)

    doc = sub.add_parser("doctor", help="check config, credentials, store and collector freshness")
    doc.add_argument("--for", dest="skill", help="only what this skill needs")
    doc.add_argument("--json", action="store_true")
    doc.set_defaults(fn=cmd_doctor)

    cap = sub.add_parser("capabilities", help="which store tables the configured sources populate")
    cap.add_argument("--json", action="store_true")
    cap.set_defaults(fn=cmd_capabilities)

    lc = sub.add_parser("leak-check", help="refuse instance data or identifying text in the repo")
    mode = lc.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="check the staged diff (pre-commit)")
    mode.add_argument("--path", help="check any directory, git or not")
    mode.add_argument("--message", help="check a commit message file (commit-msg hook)")
    mode.add_argument("--history", action="store_true", help="check every blob, message, author and ref (pre-push)")
    lc.add_argument("--summary", type=int, metavar="N", help="print the N most frequent hits instead of every line")
    lc.set_defaults(fn=cmd_leak_check)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
