"""`emh slack read <url> | --channel ID [--ts TS]`: read a thread or channel live."""
from __future__ import annotations

import argparse

from .. import secrets
from ..cliutil import emit, err, load_config
from ..collectors.http import HttpClient, HttpError, TransportError
from ..identity import Identity
from ..slackread import API, MIN_INTERVAL_S, SlackReader, SlackReadError, Target, parse_url, render


def make_client(token: str) -> HttpClient:
    """The Slack Web API client. Tests replace this."""
    return HttpClient(API, headers={"Authorization": f"Bearer {token}"}, min_interval=MIN_INTERVAL_S)


def cmd_read(args: argparse.Namespace) -> int:
    if bool(args.url) == bool(args.channel):
        err("pass a chat link, or --channel (with --ts for a thread)")
        return 1
    if args.ts and not args.channel:
        err("--ts goes with --channel")
        return 1
    cfg = load_config(args)
    if cfg is None:
        return 1
    chat = cfg.harness.sources.chat
    if chat is None or chat.kind != "slack":
        err("no sources.chat of kind slack is configured")
        return 1
    if not chat.credential:
        err("sources.chat.credential is not set")
        return 1
    try:
        target = parse_url(args.url) if args.url else Target(args.channel, args.ts)
        token = secrets.resolve(chat.credential, label="sources.chat.credential")
        identity = Identity(cfg.harness)
        reader = SlackReader(make_client(token), lookup=lambda raw: identity.resolve(raw, "chat"))
        doc = reader.read(target, limit=args.limit)
    except (SlackReadError, secrets.SecretError, HttpError, TransportError) as e:
        err(str(e))
        return 1
    if args.json:
        emit(doc, True)
    else:
        print(render(doc), end="")
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("slack", help="live chat reads (Slack Web API)")
    ssub = p.add_subparsers(dest="slack_cmd", required=True)
    r = ssub.add_parser("read", help="print a thread or a channel's recent messages; stores nothing")
    r.add_argument("url", nargs="?", help="a message permalink or channel archive link")
    r.add_argument("--channel", help="channel id")
    r.add_argument("--ts", help="thread root timestamp, e.g. 1700000000.000100")
    r.add_argument("--limit", type=int, default=50, help="most messages to fetch (default 50)")
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_read)
