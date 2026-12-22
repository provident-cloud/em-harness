"""Typed schema for the instance config files.

Three files live in `<home>/config/`:

    harness.yaml  who the manager and team are, which sources to collect from, and
                  the knobs the skills read (labels, triage thresholds, scoring,
                  cadence, publishing rules)
    groups.yaml   the current period's working groups (pods, workstreams, project teams)
    repos.yaml    how tracker items map to local checkouts

Each file is a tree of dataclasses. `build()` turns parsed YAML into those
dataclasses and reports every problem with a precise path, for example
`team.members[2].handles.github: expected string, got int`.

Only `schema_version`, `manager` and `team` are required in harness.yaml.
Everything else has a default, and a source section that is absent simply means
that source is not collected.

Fields that hold credential references carry `metadata={"secret": True}`. They
hold a reference such as `env:VAR` or `op://vault/item/field`, never the secret.
"""
from __future__ import annotations

import datetime as dt
import re
import types
import typing
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEMA_VERSION = 1
SECRET = {"secret": True}
SECRET_SCHEMES = ("env:", "cmd:", "op:", "op://", "keychain:")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

Scope = Literal["internal", "cross-team", "members", "stealth"]
StateCategory = Literal["triage", "backlog", "todo", "in_progress", "in_review", "done", "canceled"]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class Errors(list):
    """Accumulates `path: message` strings so one pass reports every problem."""

    def add(self, path: str, msg: str) -> None:
        self.append(f"{path}: {msg}" if path else msg)


def _join(path: str, key: str | int) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    return f"{path}.{key}" if path else key


def _check_id(value: str, path: str, errors: Errors) -> None:
    if not _ID_RE.match(value):
        errors.add(path, f"'{value}' is not a valid id (lowercase letters, digits, '.', '_', '-')")


def _check_secret_ref(value: str | None, path: str, errors: Errors) -> None:
    if value is not None and not value.startswith(SECRET_SCHEMES):
        errors.add(path, "expected a credential reference (env:, cmd:, op:, keychain:), not a literal value")


def _unique(items: list, attr: str, path: str, errors: Errors) -> None:
    seen: set = set()
    for i, it in enumerate(items):
        v = getattr(it, attr)
        if v in seen:
            errors.add(_join(_join(path, i), attr), f"duplicate {attr} '{v}'")
        seen.add(v)


# --------------------------------------------------------------------------- people


@dataclass(kw_only=True)
class Handles:
    """How this person appears in each tool. Identity resolution uses only these."""
    github: str | None = None
    slack: str | None = None      # user id or user name
    tracker: str | None = None    # tracker user id, name or login
    pager: str | None = None
    email: str | None = None
    aliases: list[str] = field(default_factory=list)


@dataclass(kw_only=True)
class Person:
    id: str
    display: str
    role: str | None = None
    handles: Handles = field(default_factory=Handles)

    def validate(self, path: str, errors: Errors) -> None:
        _check_id(self.id, _join(path, "id"), errors)


@dataclass(kw_only=True)
class Member(Person):
    discipline: str = "engineering"
    active: bool = True
    left_on: dt.date | None = None
    focus: list[str] = field(default_factory=list)

    def validate(self, path: str, errors: Errors) -> None:
        super().validate(path, errors)
        if not self.active and self.left_on is None:
            errors.add(_join(path, "left_on"), "required when active is false")


@dataclass(kw_only=True)
class Team:
    name: str
    members: list[Member] = field(default_factory=list)

    def active_members(self) -> list[Member]:
        return [m for m in self.members if m.active]


@dataclass(kw_only=True)
class StakeholderTier:
    name: str
    impact: float
    members: list[str] = field(default_factory=list)


@dataclass(kw_only=True)
class Stakeholders:
    tiers: list[StakeholderTier] = field(default_factory=list)
    default_impact: float = 1.0

    def validate(self, path: str, errors: Errors) -> None:
        _unique(self.tiers, "name", _join(path, "tiers"), errors)


# --------------------------------------------------------------------------- sources


@dataclass(kw_only=True)
class TrackerSource:
    kind: Literal["linear", "github_issues", "jira"]
    credential: str | None = field(default=None, metadata=SECRET)
    account: str | None = field(default=None, metadata=SECRET)  # jira: the login email, as a reference
    team_key: str | None = None        # e.g. ENG; issue keys look like ENG-123
    team_id: str | None = None
    workspace: str | None = None
    base_url: str | None = None        # jira
    project: str | None = None         # jira project key
    repos: list[str] = field(default_factory=list)  # github_issues; empty = sources.code.repos
    lookback_days: int = 21
    views: dict[str, str] = field(default_factory=dict)
    # Started states whose name means "waiting for review" (state_category in_review).
    review_states: list[str] = field(default_factory=lambda: ["In Review", "Code Review", "Review"])
    # Label-driven workflows (github_issues): label -> workflow category of an open item.
    state_labels: dict[str, StateCategory] = field(default_factory=dict)
    # Label -> priority 1 urgent .. 4 low, on top of the built-in P0-P3 and "priority: high" forms.
    priority_labels: dict[str, int] = field(default_factory=dict)
    # jira: semantic field -> the site's field id, for fields that are custom per site.
    # Keys: estimate, sprint, start_date, target_date (e.g. estimate: customfield_10016).
    field_map: dict[str, str] = field(default_factory=dict)

    def validate(self, path: str, errors: Errors) -> None:
        for label, value in self.priority_labels.items():
            if not 0 <= value <= 4:
                errors.add(_join(_join(path, "priority_labels"), label), "expected 0 (none) to 4 (low)")
        if self.kind == "linear" and not self.team_key:
            errors.add(_join(path, "team_key"), "required for kind 'linear'")
        if self.kind == "jira":
            for k in ("base_url", "project", "credential", "account"):
                if not getattr(self, k):
                    errors.add(_join(path, k), "required for kind 'jira'")
        unknown = set(self.field_map) - {"estimate", "sprint", "start_date", "target_date"}
        for k in sorted(unknown):
            errors.add(_join(_join(path, "field_map"), k), "unknown field (estimate, sprint, start_date, target_date)")


@dataclass(kw_only=True)
class CodeSource:
    kind: Literal["github"]
    org: str
    repos: list[str]
    credential: str | None = field(default=None, metadata=SECRET)  # None = the gh CLI's own login
    api_url: str | None = None
    merged_window_days: int = 14

    def validate(self, path: str, errors: Errors) -> None:
        if not self.repos:
            errors.add(_join(path, "repos"), "list at least one repository")


@dataclass(kw_only=True)
class ChatChannel:
    key: str
    id: str
    scope: Scope = "internal"
    purpose: str | None = None


@dataclass(kw_only=True)
class ChatSource:
    kind: Literal["slack"]
    credential: str | None = field(default=None, metadata=SECRET)
    workspace_host: str | None = None
    window_days: int = 7
    channels: list[ChatChannel] = field(default_factory=list)

    def validate(self, path: str, errors: Errors) -> None:
        _unique(self.channels, "key", _join(path, "channels"), errors)
        _unique(self.channels, "id", _join(path, "channels"), errors)

    def channel(self, key: str) -> ChatChannel | None:
        return next((c for c in self.channels if c.key == key), None)


@dataclass(kw_only=True)
class NoiseRule:
    match: str     # case-insensitive regex tested against the page title
    reason: str

    def validate(self, path: str, errors: Errors) -> None:
        try:
            re.compile(self.match)
        except re.error as e:
            errors.add(_join(path, "match"), f"invalid regex: {e}")


@dataclass(kw_only=True)
class PagingSource:
    kind: Literal["pagerduty"]
    credential: str | None = field(default=None, metadata=SECRET)
    service_ids: list[str] = field(default_factory=list)
    schedule_ids: list[str] = field(default_factory=list)
    escalation_policy_id: str | None = None
    window_days: int = 30
    noise_rules: list[NoiseRule] = field(default_factory=list)


@dataclass(kw_only=True)
class QueryScope:
    query: str
    scope_tag: str | None = None  # slos: the tag whose value fills slos.scope (e.g. region)


@dataclass(kw_only=True)
class MetricSpec:
    key: str
    query: str
    group_by: list[str] = field(default_factory=list)
    unit: str | None = None


@dataclass(kw_only=True)
class ObservabilitySource:
    kind: Literal["datadog"]
    site: str = "datadoghq.com"
    api_key: str | None = field(default=None, metadata=SECRET)
    app_key: str | None = field(default=None, metadata=SECRET)
    monitors: QueryScope | None = None
    slos: QueryScope | None = None
    metrics: list[MetricSpec] = field(default_factory=list)
    dashboards: dict[str, str] = field(default_factory=dict)

    def validate(self, path: str, errors: Errors) -> None:
        _unique(self.metrics, "key", _join(path, "metrics"), errors)


@dataclass(kw_only=True)
class Sources:
    tracker: TrackerSource | None = None
    code: CodeSource | None = None
    chat: ChatSource | None = None
    paging: PagingSource | None = None
    observability: ObservabilitySource | None = None

    def configured(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self) if getattr(self, f.name) is not None}


# --------------------------------------------------------------------------- policy


@dataclass(kw_only=True)
class Commitments:
    label: str | None = None
    legacy_labels: list[str] = field(default_factory=list)
    estimate_buffer_weeks: float = 1.0
    warn_horizon_weeks: float = 2.0
    estimate_to_weeks: dict[str, float] = field(default_factory=dict)


@dataclass(kw_only=True)
class Lane:
    name: str
    match_label: str
    action: Literal["separate_lane", "reroute"] = "separate_lane"
    notify: str | None = None
    escalate_after_days: int | None = None
    escalate_to: str | None = None


@dataclass(kw_only=True)
class Routing:
    lanes: list[Lane] = field(default_factory=list)


@dataclass(kw_only=True)
class Triage:
    min_title_length: int = 10
    min_description_length: int = 50
    needs_info_followup_days: int = 7
    needs_info_auto_close_days: int = 14
    stale_threshold_days: int = 28
    auto_close_review_threshold_days: int = 84
    # Completeness: dimensions an item of each class must pass to be ready.
    # Dimensions: problem, impact, end_state, context, reproduction.
    required_dimensions: dict[str, list[str]] = field(default_factory=lambda: {
        "bug": ["problem", "impact", "end_state", "context", "reproduction"],
        "feature": ["problem", "impact", "end_state", "context"],
        "tech_debt": ["problem", "end_state", "context"],
        "operational": ["problem", "end_state", "context"],
    })
    partial_pass_min: int = 3      # passing this many dimensions makes a near miss, not a rewrite

    def validate(self, path: str, errors: Errors) -> None:
        known = {"problem", "impact", "end_state", "context", "reproduction"}
        for cls, dims in self.required_dimensions.items():
            for d in sorted(set(dims) - known):
                errors.add(_join(_join(path, "required_dimensions"), cls), f"unknown dimension '{d}'")


@dataclass(kw_only=True)
class DecayStep:
    max_days: int
    multiplier: float


def _default_backlog_weights() -> dict[str, float]:
    return {"impact": 1.0, "urgency": 1.0, "alignment": 0.8, "effort_divisor": 1.0}


@dataclass(kw_only=True)
class BacklogScoring:
    weights: dict[str, float] = field(default_factory=_default_backlog_weights)
    decay: list[DecayStep] = field(default_factory=list)
    watch_score_threshold: float = 5.0   # a top-tier bug scoring at least this joins the watch list
    agent_ready_effort_delta: int = -1   # effort change for an agent-ready item (floor 1)
    revenue_bonus: int = 2               # impact added for a revenue or data-loss signal (cap 5)
    # Effort factor (1-5) -> working days, for plan-mode capacity accounting.
    effort_days: dict[str, float] = field(default_factory=lambda: {"1": 0.5, "2": 1.5, "3": 4.0, "4": 7.5, "5": 15.0})

    def validate(self, path: str, errors: Errors) -> None:
        days = [s.max_days for s in self.decay]
        if days != sorted(days):
            errors.add(_join(path, "decay"), "steps must be in ascending max_days order")


@dataclass(kw_only=True)
class Force:
    key: str
    weight: float = 1.0
    description: str | None = None


@dataclass(kw_only=True)
class PriorityTier:
    key: str
    label: str
    min_score: float


def _default_forces() -> list[Force]:
    return [
        Force(key="strategic", description="moves a goal or a commitment"),
        Force(key="risk", description="what breaks if this is ignored"),
        Force(key="leverage", description="unblocks other people"),
        Force(key="decay", description="gets worse with time"),
        Force(key="surprise", description="departs from the baseline"),
    ]


def _default_tiers() -> list[PriorityTier]:
    return [
        PriorityTier(key="act_now", label="Act now", min_score=10),
        PriorityTier(key="strategic", label="Strategic", min_score=6),
        PriorityTier(key="maintain", label="Maintain", min_score=3),
        PriorityTier(key="noted", label="Noted", min_score=0),
    ]


@dataclass(kw_only=True)
class RadarScoring:
    forces: list[Force] = field(default_factory=_default_forces)
    tiers: list[PriorityTier] = field(default_factory=_default_tiers)

    def validate(self, path: str, errors: Errors) -> None:
        _unique(self.forces, "key", _join(path, "forces"), errors)
        _unique(self.tiers, "key", _join(path, "tiers"), errors)
        scores = [t.min_score for t in self.tiers]
        if scores != sorted(scores, reverse=True):
            errors.add(_join(path, "tiers"), "tiers must be in descending min_score order")


@dataclass(kw_only=True)
class AnomalyKey:
    direction: Literal["up", "down", "both"] = "both"
    threshold: float | None = None


@dataclass(kw_only=True)
class AnomalyScoring:
    """Rolling baselines: the last `window` observations before the one checked."""
    method: Literal["mean_std", "median_mad"] = "mean_std"
    window: int = 8
    min_samples: int = 4
    threshold: float = 1.5           # deviations (stdev or scaled MAD) that count as unusual
    drift_points: int = 3            # this many consecutive rises is a drift, even inside the band
    keys: dict[str, AnomalyKey] = field(default_factory=dict)


@dataclass(kw_only=True)
class FlowScoring:
    window_days: int = 28
    wip_limit: int = 3               # more than this in progress per person is over the limit
    stale_wip_days: int = 7
    cycle_time_target_days: float = 7
    cycle_time_critical_days: float = 14
    critical_over_limit: int = 3
    critical_stale_wip: int = 3
    age_buckets: list[int] = field(default_factory=lambda: [7, 14, 28, 56])
    exclude_labels: list[str] = field(default_factory=list)  # routed lanes outside team flow


@dataclass(kw_only=True)
class CapacityScoring:
    horizon_weeks: int = 2
    oncall_tax_weeks: float = 0.5
    over_wip_threshold: int = 4
    over_wip_penalty_weeks: float = 1.0
    interrupt_buffer_pct: float = 0.2
    big_rock_share: float = 0.5
    excluded_members: list[str] = field(default_factory=list)  # e.g. on loan to another team
    decision_queue_max: int = 8
    pull_list_max: int = 10


@dataclass(kw_only=True)
class MemberScoring:
    """One-on-one prep thresholds. Every comparison is strictly greater than."""
    window_days: int = 14
    cross_stack_days: int = 7
    cross_stack_repos: int = 3
    large_change_lines: int = 1000
    high_wip: int = 4
    changes_requested_days: int = 14
    stale_draft_days: int = 21
    ancient_change_days: int = 90
    false_wip_days: int = 21
    stale_ready_days: int = 7
    ready_states: list[str] = field(default_factory=list)   # state names meaning "waiting to release"
    fix_keywords: list[str] = field(default_factory=lambda: ["fix", "bug", "security", "hotfix"])


@dataclass(kw_only=True)
class RadarPatterns:
    silent_working_days: int = 2
    review_wait_hours: int = 48
    stale_change_days: int = 14
    mute_expiry_hours: int = 24
    escalations_per_primary: int = 2
    commitment_window_days: int = 14
    unverified_after_days: int = 7


@dataclass(kw_only=True)
class WeeklyScoring:
    max_themes: int = 4
    low_velocity_items: int = 10
    exclude_labels: list[str] = field(default_factory=list)   # counted on their own line, not in totals
    category_labels: dict[str, str] = field(default_factory=dict)  # label -> feat|fix|chore|refactor|perf|test


@dataclass(kw_only=True)
class WinScoring:
    lookback_days: int = 60
    ledger_expiry_days: int = 90
    savings_to_revenue_multiplier: float = 10
    max_nominations: int = 2


@dataclass(kw_only=True)
class RitualScoring:
    could_slip_age_days: int = 14
    change_stall_days: int = 2
    project_update_stale_days: int = 7
    scope_states: list[str] = field(default_factory=lambda: ["scop"])  # substrings of a scoping state
    scope_labels: list[str] = field(default_factory=lambda: ["spec", "scope"])


@dataclass(kw_only=True)
class Scoring:
    backlog: BacklogScoring = field(default_factory=BacklogScoring)
    radar: RadarScoring = field(default_factory=RadarScoring)
    patterns: RadarPatterns = field(default_factory=RadarPatterns)
    anomaly: AnomalyScoring = field(default_factory=AnomalyScoring)
    flow: FlowScoring = field(default_factory=FlowScoring)
    capacity: CapacityScoring = field(default_factory=CapacityScoring)
    member: MemberScoring = field(default_factory=MemberScoring)
    weekly: WeeklyScoring = field(default_factory=WeeklyScoring)
    win: WinScoring = field(default_factory=WinScoring)
    rituals: RitualScoring = field(default_factory=RitualScoring)


@dataclass(kw_only=True)
class Ritual:
    key: str
    day: Weekday
    time: str
    duration_minutes: int = 30
    audience: Literal["team", "group", "manager"] = "team"
    description: str | None = None

    def validate(self, path: str, errors: Errors) -> None:
        if not _HHMM_RE.match(self.time):
            errors.add(_join(path, "time"), f"expected HH:MM (24h), got '{self.time}'")


@dataclass(kw_only=True)
class StatusUpdates:
    view: str | None = None
    rollup: str | None = None
    due_day: Weekday = "thu"
    also_post: list[str] = field(default_factory=list)
    never_post: list[str] = field(default_factory=list)


@dataclass(kw_only=True)
class Cadence:
    timezone: str = "UTC"
    rituals: list[Ritual] = field(default_factory=list)
    status_updates: StatusUpdates | None = None

    def validate(self, path: str, errors: Errors) -> None:
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            errors.add(_join(path, "timezone"), f"unknown time zone '{self.timezone}'")
        _unique(self.rituals, "key", _join(path, "rituals"), errors)


@dataclass(kw_only=True)
class PublishTarget:
    key: str
    kind: Literal["chat", "file", "stdout"]
    channel_key: str | None = None
    path: str | None = None

    def validate(self, path: str, errors: Errors) -> None:
        if self.kind == "chat" and not self.channel_key:
            errors.add(_join(path, "channel_key"), "required for kind 'chat'")
        if self.kind == "file" and not self.path:
            errors.add(_join(path, "path"), "required for kind 'file'")


@dataclass(kw_only=True)
class Publish:
    never_publish_scopes: list[Scope] = field(default_factory=lambda: ["stealth"])
    targets: list[PublishTarget] = field(default_factory=list)


@dataclass(kw_only=True)
class Notes:
    """The captured-notes log (`emh note`)."""
    max_age_days: int = 30          # consumers ignore notes older than this


@dataclass(kw_only=True)
class Delegations:
    """Delegated actions (`emh delegate`)."""
    default_due_business_days: int = 2   # due date when none is given
    due_soon_days: int = 1               # due within this many days (0 = today only) is due-soon
    flag_on_time_below: float = 0.5      # responsiveness: flag a person below this on-time share
    flag_response_hours_above: float = 48.0


# The context documents a principle can be scoped to (`emh context <skill>`).
CONTEXT_SKILLS = ("radar", "backlog", "capacity", "group-board", "one-on-one", "team-weekly", "weekly-win", "ritual")


@dataclass(kw_only=True)
class Principle:
    """A working rule of the team, carried into context documents so skills apply it.

    `applies_to` names the contexts that carry it; empty means every context.
    """
    id: str
    title: str
    rule: str
    why: str | None = None
    applies_to: list[str] = field(default_factory=list)

    def validate(self, path: str, errors: Errors) -> None:
        _check_id(self.id, _join(path, "id"), errors)
        for i, name in enumerate(self.applies_to):
            if name not in CONTEXT_SKILLS:
                errors.add(_join(_join(path, "applies_to"), i),
                           f"unknown context '{name}' ({', '.join(CONTEXT_SKILLS)})")

    def applies(self, skill: str) -> bool:
        return not self.applies_to or skill in self.applies_to


@dataclass(kw_only=True)
class Search:
    """The optional semantic search index (`emh search`, needs the `search` extra
    for the chroma store; the file store works without it)."""
    embedder: Literal["ollama"] = "ollama"
    model: str = "nomic-embed-text"
    url: str = "http://localhost:11434"
    store: Literal["auto", "chroma", "file"] = "auto"   # auto: chroma when installed, else file
    chunk_chars: int = 2000
    chunk_overlap: int = 200
    batch_size: int = 32

    def validate(self, path: str, errors: Errors) -> None:
        if self.chunk_chars < 200:
            errors.add(_join(path, "chunk_chars"), "must be at least 200")
        if not 0 <= self.chunk_overlap < self.chunk_chars:
            errors.add(_join(path, "chunk_overlap"), "must be between 0 and chunk_chars")
        if self.batch_size < 1:
            errors.add(_join(path, "batch_size"), "must be at least 1")


# --------------------------------------------------------------------------- files


@dataclass(kw_only=True)
class Harness:
    schema_version: int
    manager: Person
    team: Team
    stakeholders: Stakeholders = field(default_factory=Stakeholders)
    sources: Sources = field(default_factory=Sources)
    labels: dict[str, str] = field(default_factory=dict)
    commitments: Commitments = field(default_factory=Commitments)
    routing: Routing = field(default_factory=Routing)
    triage: Triage = field(default_factory=Triage)
    scoring: Scoring = field(default_factory=Scoring)
    cadence: Cadence = field(default_factory=Cadence)
    publish: Publish = field(default_factory=Publish)
    notes: Notes = field(default_factory=Notes)
    delegations: Delegations = field(default_factory=Delegations)
    search: Search = field(default_factory=Search)
    principles: list[Principle] = field(default_factory=list)

    def validate(self, path: str, errors: Errors) -> None:
        if self.schema_version != SCHEMA_VERSION:
            errors.add("schema_version", f"unsupported version {self.schema_version} (this engine reads {SCHEMA_VERSION})")
        _unique(self.principles, "id", "principles", errors)
        seen = {self.manager.id: "manager.id"}
        for i, m in enumerate(self.team.members):
            here = f"team.members[{i}].id"
            if m.id in seen:
                errors.add(here, f"duplicate id '{m.id}' (also {seen[m.id]})")
            seen.setdefault(m.id, here)
        chat = self.sources.chat
        for i, t in enumerate(self.publish.targets):
            if t.channel_key and (chat is None or chat.channel(t.channel_key) is None):
                errors.add(f"publish.targets[{i}].channel_key", f"no chat channel with key '{t.channel_key}'")
        tr = self.sources.tracker
        if tr and tr.kind == "github_issues" and not tr.repos and self.sources.code is None:
            errors.add("sources.tracker.repos", "required for kind 'github_issues' when sources.code is not set")
        if tr and tr.kind == "github_issues" and self.sources.code is None and not tr.workspace:
            for i, r in enumerate(tr.repos):
                if "/" not in r:
                    errors.add(f"sources.tracker.repos[{i}]",
                               "write owner/name, or set sources.tracker.workspace (or sources.code.org) to the owner")

    def people(self) -> list[Person]:
        """Manager first, then every member, former members included."""
        return [self.manager, *self.team.members]


@dataclass(kw_only=True)
class Quarter:
    start: dt.date
    end: dt.date

    def validate(self, path: str, errors: Errors) -> None:
        if self.end <= self.start:
            errors.add(_join(path, "end"), "must be after start")


@dataclass(kw_only=True)
class GroupLeads:
    primary: str | None = None
    secondary: str | None = None


@dataclass(kw_only=True)
class Okr:
    project: str | None = None
    tracker_ref: str | None = None
    north_star: str | None = None
    definition_of_done: str | None = None
    status: str | None = None


@dataclass(kw_only=True)
class Group:
    name: str
    pm: str | None = None
    leads: GroupLeads = field(default_factory=GroupLeads)
    members: list[str] = field(default_factory=list)
    okr: Okr | None = None
    standing: bool = False   # a standing function, carried across periods


@dataclass(kw_only=True)
class Groups:
    period: str | None = None
    quarter: Quarter | None = None
    pm_default: str | None = None
    groups: list[Group] = field(default_factory=list)

    def validate(self, path: str, errors: Errors) -> None:
        _unique(self.groups, "name", "groups", errors)


@dataclass(kw_only=True)
class RepoEntry:
    path: str | None = None
    match_projects: list[str] = field(default_factory=list)
    match_labels: list[str] = field(default_factory=list)
    default_for_team: str | None = None
    base_branch: str = "main"
    worktree_root: str | None = None   # default: <checkout>.worktrees beside the checkout


@dataclass(kw_only=True)
class Repos:
    repos: dict[str, RepoEntry] = field(default_factory=dict)


# --------------------------------------------------------------------------- builder


def _type_name(tp: Any) -> str:
    names = {str: "string", int: "integer", float: "number", bool: "boolean",
             dt.date: "date (YYYY-MM-DD)", list: "list", dict: "mapping"}
    if tp in names:
        return names[tp]
    if is_dataclass(tp):
        return "mapping"
    return getattr(tp, "__name__", str(tp))


def _got(value: Any) -> str:
    return {bool: "boolean", int: "integer", float: "number", str: "string", list: "list",
            dict: "mapping", type(None): "null"}.get(type(value), type(value).__name__)


def _coerce(tp: Any, value: Any, path: str, errors: Errors) -> Any:
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)

    if origin in (typing.Union, types.UnionType):
        if value is None and type(None) in args:
            return None
        inner = [a for a in args if a is not type(None)]
        if len(inner) == 1:
            return _coerce(inner[0], value, path, errors)
        for a in inner:  # first member type that accepts the value wins
            trial = Errors()
            out = _coerce(a, value, path, trial)
            if not trial:
                return out
        errors.add(path, f"expected one of {', '.join(_type_name(a) for a in inner)}, got {_got(value)}")
        return None

    if origin is Literal:
        if value not in args:
            errors.add(path, f"expected one of {', '.join(repr(a) for a in args)}, got {value!r}")
        return value

    if origin is list:
        if not isinstance(value, list):
            errors.add(path, f"expected list, got {_got(value)}")
            return []
        return [_coerce(args[0], v, _join(path, i), errors) for i, v in enumerate(value)]

    if origin is dict:
        if not isinstance(value, dict):
            errors.add(path, f"expected mapping, got {_got(value)}")
            return {}
        out = {}
        for k, v in value.items():
            if not isinstance(k, str):
                errors.add(path, f"keys must be strings, got {_got(k)} {k!r}")
                continue
            out[k] = _coerce(args[1], v, _join(path, k), errors)
        return out

    if is_dataclass(tp):
        return build(tp, value, path, errors)

    if tp is Any:
        return value
    if tp is bool:
        if not isinstance(value, bool):
            errors.add(path, f"expected boolean, got {_got(value)}")
        return value
    if tp is int:
        if isinstance(value, bool) or not isinstance(value, int):
            errors.add(path, f"expected integer, got {_got(value)}")
        return value
    if tp is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.add(path, f"expected number, got {_got(value)}")
            return value
        return float(value)
    if tp is str:
        if not isinstance(value, str):
            errors.add(path, f"expected string, got {_got(value)}")
        return value
    if tp is dt.date:
        if isinstance(value, dt.datetime):
            return value.date()
        if isinstance(value, dt.date):
            return value
        if isinstance(value, str):
            try:
                return dt.date.fromisoformat(value)
            except ValueError:
                pass
        errors.add(path, f"expected date (YYYY-MM-DD), got {value!r}")
        return None
    raise TypeError(f"schema type not supported: {tp!r}")  # programming error, not user error


def build(cls: type, raw: Any, path: str = "", errors: Errors | None = None) -> Any:
    """Build dataclass `cls` from parsed YAML, appending problems to `errors`.

    Returns the instance even when there are errors (with best-effort values) so
    validation can continue into nested sections and report everything at once.
    """
    errors = Errors() if errors is None else errors
    start = len(errors)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        errors.add(path, f"expected mapping, got {_got(raw)}")
        raw = {}
    hints = typing.get_type_hints(cls)
    known = {f.name for f in fields(cls)}
    for key in raw:
        if key not in known:
            errors.add(_join(path, str(key)), "unknown key")
    kwargs: dict[str, Any] = {}
    failed = False
    for f in fields(cls):
        here = _join(path, f.name)
        if f.name not in raw:
            if f.default is MISSING and f.default_factory is MISSING:
                errors.add(here, "required")
                failed = True
            continue
        before = len(errors)
        kwargs[f.name] = _coerce(hints[f.name], raw[f.name], here, errors)
        if f.metadata.get("secret") and len(errors) == before:
            _check_secret_ref(kwargs[f.name], here, errors)
    if failed:
        return None
    obj = cls(**kwargs)
    # Cross-field checks assume a structurally sound object, so they run only when
    # nothing under this node has failed already.
    check = getattr(obj, "validate", None)
    if check is not None and len(errors) == start:
        check(path, errors)
    return obj


def secret_refs(obj: Any, path: str = "") -> list[tuple[str, str]]:
    """Every (path, credential reference) set anywhere under `obj`."""
    out: list[tuple[str, str]] = []
    if is_dataclass(obj):
        for f in fields(obj):
            v = getattr(obj, f.name)
            here = _join(path, f.name)
            if f.metadata.get("secret"):
                if v is not None:
                    out.append((here, v))
            else:
                out += secret_refs(v, here)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += secret_refs(v, _join(path, i))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out += secret_refs(v, _join(path, k))
    return out
