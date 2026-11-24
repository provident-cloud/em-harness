"""Subcommand groups beyond the core ones in cli.py. Each module exposes `register(sub)`."""
from __future__ import annotations

import argparse
import importlib

MODULES = ("beliefs", "notes", "delegate", "one_on_one", "snapshot", "context", "search", "backup", "board", "repo", "plans", "status_updates", "slack", "ritual", "publish", "radar", "render", "setup")


def register_all(sub: argparse._SubParsersAction) -> None:
    for name in MODULES:
        importlib.import_module(f"{__name__}.{name}").register(sub)
