"""Collectors pull a tool's records into the canonical store tables.

Concrete collectors live in this package and register with `registry.register`.
"""
from .base import Collector, CollectorContext, EmptySnapshot, Fetched, RunResult, UnitResult
from .registry import capabilities, enabled, register, select, unmatched

__all__ = ["Collector", "CollectorContext", "EmptySnapshot", "Fetched", "RunResult", "UnitResult",
           "capabilities", "enabled", "register", "select", "unmatched"]

# Importing a collector module registers it.
from . import datadog, github, github_issues, jira, linear, pagerduty, slack  # noqa: E402,F401
