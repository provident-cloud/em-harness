"""Writers that change a tracker. Only `emh apply` (approved plan items) and
`emh tracker comments` (a live read) use them. See protocol.py for the guardrails."""
from __future__ import annotations

from ..collectors import CollectorContext
from .protocol import BaseWriter, IssueView, NotSupported, TrackerWriteError, TrackerWriter, WriteResult

__all__ = ["BaseWriter", "IssueView", "NotSupported", "TrackerWriteError", "TrackerWriter", "WriteResult",
           "open_writer"]


def open_writer(ctx: CollectorContext, *, dry_run: bool = False) -> BaseWriter:
    """The writer for `sources.tracker`, authenticated exactly as its collector is."""
    from ..collectors.github_issues import GithubIssuesCollector
    from ..collectors.jira import JiraCollector
    from ..collectors.linear import LinearCollector
    from .github_issues_writer import GithubIssuesWriter
    from .jira_writer import JiraWriter
    from .linear_writer import LinearWriter

    settings = ctx.config.harness.sources.tracker
    if settings is None:
        raise TrackerWriteError("no sources.tracker is configured")
    pairs = {"linear": (LinearWriter, LinearCollector), "jira": (JiraWriter, JiraCollector),
             "github_issues": (GithubIssuesWriter, GithubIssuesCollector)}
    if settings.kind not in pairs:
        raise NotSupported(f"no writer for tracker kind {settings.kind!r}")
    writer_cls, collector_cls = pairs[settings.kind]
    client = collector_cls(ctx, settings)._client()
    kw = {}
    if settings.kind == "github_issues":
        code = ctx.config.harness.sources.code
        kw["default_owner"] = settings.workspace or (code.org if code else "")
    return writer_cls(client, settings=settings, identity=ctx.identity, dry_run=dry_run, **kw)
