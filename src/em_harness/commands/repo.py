"""`emh repo match` and `emh worktree plan`: map a tracker item to a checkout."""
from __future__ import annotations

import argparse
import sys

from .. import home as homemod
from .. import repomap
from ..cliutil import emit, err, load_config


def _issue(args) -> repomap.Issue:
    issue = None
    if args.issue:
        h = homemod.resolve(args.home)
        if h.db_path.exists():
            from ..storage import db
            conn = db.connect(h.db_path, read_only=True)
            try:
                issue = repomap.from_store(conn, args.issue)
            finally:
                conn.close()
    issue = issue or repomap.Issue(key=args.issue)
    if args.labels:
        issue.labels = [x.strip() for x in args.labels.split(",") if x.strip()]
    if args.project:
        issue.project = args.project
    if args.team:
        issue.team = args.team
    if getattr(args, "title", None):
        issue.title = args.title
    return issue


def cmd_match(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    if not (args.issue or args.labels or args.project or args.team):
        err("give an item key, or --labels / --project / --team")
        return 1
    issue = _issue(args)
    if args.issue and not issue.in_store and not (args.labels or args.project):
        print(f"note: {args.issue} is not in the store; matching on its team prefix only "
              f"(run `emh collect tracker` or pass --labels/--project)", file=sys.stderr)
    out = repomap.match(cfg.repos, issue)
    if args.json:
        emit(out, True)
    elif out["repo"] is None:
        print("no repo matched; ask which checkout to use")
    else:
        print(f"{out['repo']}  {out['path']}  ({out['rule']})")
        if not out["exists"]:
            print(f"warning: {out['path']} does not exist on this machine", file=sys.stderr)
        elif not out["guidance"]:
            print("note: no AGENTS.md, CLAUDE.md or .claude/skills in that checkout", file=sys.stderr)
        if out["also_matched"]:
            print(f"note: also matched {', '.join(out['also_matched'])}; the first listed in repos.yaml wins",
                  file=sys.stderr)
    return 0 if out["repo"] else 3


def cmd_plan(args: argparse.Namespace) -> int:
    cfg = load_config(args)
    if cfg is None:
        return 1
    issue = _issue(args)
    repo = args.repo
    if repo is None:
        repo = repomap.match(cfg.repos, issue)["repo"]
        if repo is None:
            err(f"no repo matched {args.issue}; pass --repo")
            return 3
    try:
        out = repomap.plan(cfg.repos, repo, issue, roles=cfg.harness.labels, kind=args.type, slug=args.slug)
    except repomap.RepoMapError as e:
        err(str(e))
        return 1
    if args.json:
        emit(out, True)
        return 0
    print(f"repo      {out['repo']}  {out['repo_path']}" + ("" if out["repo_exists"] else "  (missing)"))
    print(f"base      {out['base']}")
    print(f"branch    {out['branch']}")
    print(f"worktree  {out['worktree']}" + ("  (already exists)" if out["worktree_exists"] else ""))
    print(f"command   {out['command']}")
    return 0


def _item_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--labels", help="comma-separated labels (replace the stored ones)")
    p.add_argument("--project", help="project name (replaces the stored one)")
    p.add_argument("--team", help="team key (default: the item key's prefix)")
    p.add_argument("--json", action="store_true")


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("repo", help="map tracker items to local checkouts (repos.yaml)")
    s = p.add_subparsers(dest="repo_cmd", required=True)
    m = s.add_parser("match", help="which checkout an item belongs to (exit 3 = no match)")
    m.add_argument("issue", nargs="?", help="an item key such as ENG-123 (read from the store when present)")
    _item_options(m)
    m.set_defaults(fn=cmd_match)

    w = sub.add_parser("worktree", help="branch and worktree conventions for an item (prints, never runs git)")
    ws = w.add_subparsers(dest="worktree_cmd", required=True)
    pl = ws.add_parser("plan", help="print the branch name, worktree path and git command for an item")
    pl.add_argument("issue", help="an item key such as ENG-123")
    pl.add_argument("--repo", help="the repos.yaml entry (default: emh repo match)")
    pl.add_argument("--type", help=f"branch prefix: {', '.join(repomap.BRANCH_TYPES)} (default from labels)")
    pl.add_argument("--slug", help="words for the branch name (default: the item title)")
    pl.add_argument("--title", help="the item title, when it is not in the store")
    _item_options(pl)
    pl.set_defaults(fn=cmd_plan)
