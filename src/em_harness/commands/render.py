"""`emh render brief <md> [--out PATH|-]`: a brief as one self-contained HTML page."""
from __future__ import annotations

import argparse
from pathlib import Path

from .. import htmlrender
from ..cliutil import err


def cmd_brief(args: argparse.Namespace) -> int:
    src = Path(args.markdown)
    if not src.is_file():
        err(f"no such file: {src}")
        return 1
    doc = htmlrender.page(src.read_text(encoding="utf-8"), title=args.title)
    if args.out == "-":
        print(doc, end="")
        return 0
    out = Path(args.out) if args.out else src.with_suffix(".html")
    out.write_text(doc, encoding="utf-8")
    print(out)
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("render", help="render a Markdown brief or report as HTML")
    rsub = p.add_subparsers(dest="render_cmd", required=True)
    b = rsub.add_parser("brief", help="Markdown file to a self-contained HTML page (stdlib only)")
    b.add_argument("markdown")
    b.add_argument("--out", help="output path (default: beside the input, .html); - for stdout")
    b.add_argument("--title", help="page title (default: the first # heading)")
    b.set_defaults(fn=cmd_brief)
