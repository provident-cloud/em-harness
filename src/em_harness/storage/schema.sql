-- Canonical store. DuckDB. Source-neutral: every collector maps its tool's records
-- onto these tables, so a skill reads `work_items` whether the tracker is Linear,
-- GitHub Issues or Jira.
--
-- Conventions
--   source        the collector that wrote the row (e.g. 'linear', 'github').
--                 Snapshot collectors replace only their own rows, so several
--                 sources can share a table.
--   source_id     the record's id in that tool. (source, source_id) identifies a row.
--   *_raw         the person exactly as the tool reported them.
--   *_id          (person columns) the roster member id, resolved from explicit
--                 config handles; NULL when the handle is not on the roster.
--   timestamps    TIMESTAMPTZ, absolute instants. Calendar dates are DATE.
--   ingested_at   when the collector wrote the row.
--
-- Applied idempotently by `emh db migrate`: every statement is IF NOT EXISTS or
-- OR REPLACE. Columns added later go through the additive migration list in
-- storage/db.py, never through an edit that would only reach fresh stores.

CREATE TABLE IF NOT EXISTS schema_meta (
  version    INTEGER,
  applied_at TIMESTAMPTZ
);

-- ---------------------------------------------------------------- provenance

-- One row per unit per run, plus one row per run with unit = '*' carrying the
-- overall status. status: ok | partial | error. `partial` means some units loaded
-- and some failed; consumers treat the failed units as missing.
CREATE TABLE IF NOT EXISTS ingest_runs (
  run_id      VARCHAR,
  source      VARCHAR,
  unit        VARCHAR,
  status      VARCHAR,
  started_at  TIMESTAMPTZ,
  finished_at TIMESTAMPTZ,
  rows        INTEGER,
  error       VARCHAR,
  detail      VARCHAR
);

-- Incremental watermark per source and unit (e.g. the newest updated_at seen).
CREATE TABLE IF NOT EXISTS ingest_cursors (
  source     VARCHAR,
  unit       VARCHAR,
  value      VARCHAR,
  updated_at TIMESTAMPTZ
);

-- Every write `emh apply` attempted on an external system, one row per plan item
-- per attempt. result: ok | noop (nothing to change) | error | refused (a guardrail
-- stopped it). An item with an ok or noop row is never applied again.
CREATE TABLE IF NOT EXISTS mutations (
  plan_id  VARCHAR,
  item_id  VARCHAR,
  action   VARCHAR,
  target   VARCHAR,
  tracker  VARCHAR,
  request  VARCHAR,     -- what was sent: method, URL and body, truncated
  result   VARCHAR,
  detail   VARCHAR,
  actor    VARCHAR,     -- who approved the item
  ts       TIMESTAMPTZ
);

-- ---------------------------------------------------------------- tracker

-- Tracker items: active ones plus anything updated inside the lookback window.
CREATE TABLE IF NOT EXISTS work_items (
  source          VARCHAR,
  source_id       VARCHAR,
  key             VARCHAR,     -- human key, e.g. ENG-123
  team_key        VARCHAR,
  title           VARCHAR,
  state           VARCHAR,     -- the tool's own state name
  state_type      VARCHAR,     -- triage | backlog | unstarted | started | completed | canceled
  priority        INTEGER,     -- 0 none | 1 urgent | 2 high | 3 medium | 4 low
  estimate        DOUBLE,
  assignee_id     VARCHAR,
  assignee_raw    VARCHAR,
  assignee_email  VARCHAR,
  project         VARCHAR,
  project_id      VARCHAR,
  parent_key      VARCHAR,
  labels          VARCHAR[],
  cycle_number    INTEGER,
  due_date        DATE,
  sla_breaches_at TIMESTAMPTZ,
  created_at      TIMESTAMPTZ,
  updated_at      TIMESTAMPTZ,
  started_at      TIMESTAMPTZ,
  completed_at    TIMESTAMPTZ,
  canceled_at     TIMESTAMPTZ,
  url             VARCHAR,
  ingested_at     TIMESTAMPTZ,
  state_category  VARCHAR      -- triage | backlog | todo | in_progress | in_review | done | canceled
);

-- Iterations (cycles, sprints). Scope histories are JSON arrays, one point per day.
CREATE TABLE IF NOT EXISTS work_cycles (
  source                  VARCHAR,
  source_id               VARCHAR,
  team_key                VARCHAR,
  number                  INTEGER,
  name                    VARCHAR,
  starts_at               TIMESTAMPTZ,
  ends_at                 TIMESTAMPTZ,
  progress                DOUBLE,      -- 0.0-1.0
  scope_history           VARCHAR,
  completed_scope_history VARCHAR,
  is_current              BOOLEAN,
  ingested_at             TIMESTAMPTZ
);

-- Projects. `health` is what the owner self-reported; `rag` is derived from dates
-- and progress so a stale self-report cannot hide a slipping project.
-- first_target_date is the original estimate, recovered from project_date_changes:
--   slip_days     = target_date - first_target_date
--   accuracy_days = completion date - first_target_date (NULL until completed)
CREATE TABLE IF NOT EXISTS projects (
  source            VARCHAR,
  source_id         VARCHAR,
  name              VARCHAR,
  url               VARCHAR,
  status            VARCHAR,
  status_type       VARCHAR,     -- backlog | planned | started | paused | completed | canceled
  health            VARCHAR,     -- self-reported: on_track | at_risk | off_track | NULL
  health_updated_at TIMESTAMPTZ,
  rag               VARCHAR,     -- derived: red | amber | green | done
  rag_reason        VARCHAR,
  lead_id           VARCHAR,
  lead_raw          VARCHAR,
  lead_secondary_id VARCHAR,     -- from groups.yaml; trackers have one lead
  group_name        VARCHAR,     -- the groups.yaml group this project belongs to, if any
  progress          DOUBLE,
  scope             INTEGER,
  start_date        DATE,
  target_date       DATE,
  first_target_date DATE,
  target_date_moves INTEGER,
  slip_days         INTEGER,
  accuracy_days     INTEGER,
  team_keys         VARCHAR[],
  issues_total      INTEGER,
  issues_done       INTEGER,
  issues_wip        INTEGER,
  issues_open       INTEGER,
  last_update_body  VARCHAR,
  last_update_at    TIMESTAMPTZ,
  created_at        TIMESTAMPTZ,
  updated_at        TIMESTAMPTZ,
  started_at        TIMESTAMPTZ,
  completed_at      TIMESTAMPTZ,
  canceled_at       TIMESTAMPTZ,
  ingested_at       TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS project_milestones (
  source            VARCHAR,
  source_id         VARCHAR,
  project_source_id VARCHAR,
  name              VARCHAR,
  sort_order        DOUBLE,
  target_date       DATE,
  issues_total      INTEGER,
  issues_done       INTEGER,
  issues_wip        INTEGER,
  issues_open       INTEGER,
  ingested_at       TIMESTAMPTZ
);

-- Every recorded move of a project's target date, re-read from the tool each run.
CREATE TABLE IF NOT EXISTS project_date_changes (
  source            VARCHAR,
  project_source_id VARCHAR,
  changed_at        TIMESTAMPTZ,
  from_date         DATE,        -- NULL on the first assignment
  to_date           DATE,
  actor_raw         VARCHAR,
  actor_id          VARCHAR,
  ingested_at       TIMESTAMPTZ
);

-- ---------------------------------------------------------------- code

-- Open change requests (pull/merge requests), current snapshot.
CREATE TABLE IF NOT EXISTS code_reviews (
  source              VARCHAR,
  source_id           VARCHAR,
  repo                VARCHAR,
  number              INTEGER,
  title               VARCHAR,
  author_id           VARCHAR,
  author_raw          VARCHAR,
  review_state        VARCHAR,   -- approved | changes_requested | review_required | none
  is_draft            BOOLEAN,
  requested_reviewers VARCHAR[], -- raw handles
  additions           INTEGER,
  deletions           INTEGER,
  created_at          TIMESTAMPTZ,
  updated_at          TIMESTAMPTZ,
  url                 VARCHAR,
  ingested_at         TIMESTAMPTZ,
  requested_reviewer_ids VARCHAR[], -- roster ids of requested reviewers that resolve
  reviewed_by         VARCHAR[],    -- raw handles that submitted a review (author excluded)
  reviewer_ids        VARCHAR[],    -- roster ids among reviewed_by
  first_review_at     TIMESTAMPTZ
);

-- Merged change requests over a rolling window (throughput, "what shipped").
CREATE TABLE IF NOT EXISTS code_merged (
  source      VARCHAR,
  source_id   VARCHAR,
  repo        VARCHAR,
  number      INTEGER,
  title       VARCHAR,
  author_id   VARCHAR,
  author_raw  VARCHAR,
  additions   INTEGER,
  deletions   INTEGER,
  created_at  TIMESTAMPTZ,
  merged_at   TIMESTAMPTZ,
  url         VARCHAR,
  ingested_at TIMESTAMPTZ,
  reviewed_by     VARCHAR[],
  reviewer_ids    VARCHAR[],
  first_review_at TIMESTAMPTZ
);

-- ---------------------------------------------------------------- on-call

-- Pages: automated alerts that notified the on-call engineer, rolling window.
-- noise_reason is set when a configured noise rule matched; NULL means genuine.
CREATE TABLE IF NOT EXISTS pages (
  source           VARCHAR,
  source_id        VARCHAR,
  number           INTEGER,
  title            VARCHAR,
  status           VARCHAR,    -- triggered | acknowledged | resolved
  urgency          VARCHAR,
  service          VARCHAR,
  dedup_key        VARCHAR,
  assignee_id      VARCHAR,
  assignee_raw     VARCHAR,
  first_assignee   VARCHAR,
  acked_at         TIMESTAMPTZ,
  ack_by           VARCHAR,
  ack_latency_sec  INTEGER,
  escalated        BOOLEAN,
  escalation_count INTEGER,
  escalated_to     VARCHAR[],
  resolved_by      VARCHAR,
  noise_reason     VARCHAR,
  created_at       TIMESTAMPTZ,
  resolved_at      TIMESTAMPTZ,
  ingested_at      TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS oncall_shifts (
  source      VARCHAR,
  schedule_id VARCHAR,
  level       INTEGER,         -- escalation level; 1 = primary
  member_id   VARCHAR,
  member_raw  VARCHAR,
  starts_at   TIMESTAMPTZ,
  ends_at     TIMESTAMPTZ,
  ingested_at TIMESTAMPTZ
);

-- ---------------------------------------------------------------- observability

-- Monitor status snapshot. A muted monitor still evaluates and can be alerting;
-- muted_until keeps "nothing is firing" distinguishable from "nobody is told".
CREATE TABLE IF NOT EXISTS monitors (
  source         VARCHAR,
  source_id      VARCHAR,
  name           VARCHAR,
  status         VARCHAR,       -- ok | alert | warn | no_data | ...
  type           VARCHAR,
  tags           VARCHAR[],
  priority       INTEGER,
  muted_until    TIMESTAMPTZ,
  last_triggered TIMESTAMPTZ,
  ingested_at    TIMESTAMPTZ
);

-- SLO observations, appended each run; the trend accrues from repeated runs.
-- budget_remaining_pct is derived and goes negative when the budget is overspent.
CREATE TABLE IF NOT EXISTS slos (
  source               VARCHAR,
  source_id            VARCHAR,
  ts                   TIMESTAMPTZ,
  name                 VARCHAR,
  scope                VARCHAR,  -- e.g. a region or cluster tag
  timeframe            VARCHAR,
  target_pct           DOUBLE,
  sli_value            DOUBLE,
  budget_remaining_pct DOUBLE,
  ingested_at          TIMESTAMPTZ
);

-- Configured metric series (observability.metrics[].key), appended.
CREATE TABLE IF NOT EXISTS metric_points (
  source      VARCHAR,
  key         VARCHAR,
  ts          TIMESTAMPTZ,
  dims_json   VARCHAR,         -- JSON object of group-by values; '{}' when ungrouped
  value       DOUBLE,
  ingested_at TIMESTAMPTZ,
  unit        VARCHAR          -- observability.metrics[].unit, e.g. ms or count
);

-- ---------------------------------------------------------------- chat

-- Channel messages and thread replies over a rolling window. `scope` carries the
-- channel's publishing rule from config, so "never publish stealth" is a WHERE.
CREATE TABLE IF NOT EXISTS chat_messages (
  source       VARCHAR,
  channel_id   VARCHAR,
  channel_key  VARCHAR,
  scope        VARCHAR,        -- internal | cross-team | members | stealth
  ts           VARCHAR,        -- the tool's message id; Slack ts kept as exact text
  thread_ts    VARCHAR,
  is_reply     BOOLEAN,
  user_id      VARCHAR,        -- roster member id
  user_raw     VARCHAR,
  is_bot       BOOLEAN,
  text         VARCHAR,
  reply_count  INTEGER,
  latest_reply VARCHAR,
  permalink    VARCHAR,
  posted_at    TIMESTAMPTZ,
  ingested_at  TIMESTAMPTZ
);

-- ---------------------------------------------------------------- beliefs
--
-- What the manager (or a skill, with the manager's approval) believes about the
-- team, as typed rows instead of free-form JSON. Unlike the tables above these
-- are not collected: they are written through `emh belief` and are the system of
-- record, so `emh backup` must include them.
--
-- Every belief table shares these columns:
--   id           short id with a type prefix, e.g. risk-3
--   status       open while it holds; a terminal status once resolved or expired
--   source       where it came from: manual, note:<id>, radar, a URL ...
--   created_at   when it was recorded
--   review_by    the date by which it should be looked at again (stays open)
--   expires_at   the instant it stops being true by itself; the expiry sweep closes it
--   resolved_at  when it left the open status
--   resolution   free text: how it ended

CREATE TABLE IF NOT EXISTS risks (
  id          VARCHAR PRIMARY KEY,
  status      VARCHAR,       -- open | mitigated | accepted | closed | expired
  source      VARCHAR,
  created_at  TIMESTAMPTZ,
  review_by   DATE,
  expires_at  TIMESTAMPTZ,
  resolved_at TIMESTAMPTZ,
  resolution  VARCHAR,
  title       VARCHAR,
  detail      VARCHAR,
  severity    VARCHAR,       -- low | medium | high | critical
  likelihood  VARCHAR,       -- low | medium | high
  subject     VARCHAR,       -- a work item key, project, person or system
  owner_id    VARCHAR
);

-- Promises made to someone outside the team (a stakeholder, another team).
CREATE TABLE IF NOT EXISTS commitments (
  id          VARCHAR PRIMARY KEY,
  status      VARCHAR,       -- open | kept | missed | dropped | expired
  source      VARCHAR,
  created_at  TIMESTAMPTZ,
  review_by   DATE,
  expires_at  TIMESTAMPTZ,
  resolved_at TIMESTAMPTZ,
  resolution  VARCHAR,
  title       VARCHAR,
  stakeholder VARCHAR,
  owner_id    VARCHAR,
  due_date    DATE,
  subject     VARCHAR
);

-- Forecasts with a stated probability, resolved later for calibration.
CREATE TABLE IF NOT EXISTS predictions (
  id          VARCHAR PRIMARY KEY,
  status      VARCHAR,       -- open | resolved | expired
  source      VARCHAR,
  created_at  TIMESTAMPTZ,
  review_by   DATE,
  expires_at  TIMESTAMPTZ,
  resolved_at TIMESTAMPTZ,
  resolution  VARCHAR,
  statement   VARCHAR,
  probability DOUBLE,        -- 0.0-1.0, the stated chance the statement comes true
  subject     VARCHAR,
  resolve_by  DATE,
  outcome     BOOLEAN        -- NULL until resolved
);

-- What "normal" looks like for a metric. Written by hand or by the anomaly scorer;
-- a new open baseline for a key supersedes the previous one.
CREATE TABLE IF NOT EXISTS baselines (
  id          VARCHAR PRIMARY KEY,
  status      VARCHAR,       -- open | superseded | expired
  source      VARCHAR,
  created_at  TIMESTAMPTZ,
  review_by   DATE,
  expires_at  TIMESTAMPTZ,
  resolved_at TIMESTAMPTZ,
  resolution  VARCHAR,
  key         VARCHAR,
  method      VARCHAR,       -- mean_std | median_mad | manual
  center      DOUBLE,
  spread      DOUBLE,
  n           INTEGER,
  unit        VARCHAR,
  window_days INTEGER
);

-- Facts about the team or a member that change slowly: focus, time off, load.
-- A new open row for the same (member_id, aspect) supersedes the previous one.
CREATE TABLE IF NOT EXISTS team_state (
  id          VARCHAR PRIMARY KEY,
  status      VARCHAR,       -- open | superseded | closed | expired
  source      VARCHAR,
  created_at  TIMESTAMPTZ,
  review_by   DATE,
  expires_at  TIMESTAMPTZ,
  resolved_at TIMESTAMPTZ,
  resolution  VARCHAR,
  member_id   VARCHAR,       -- NULL for the whole team
  aspect      VARCHAR,
  value       VARCHAR
);

-- ---------------------------------------------------------------- notes
--
-- Captured notes. The JSONL files under <home>/data/notes/ are the system of
-- record (append-only); these tables are a disposable index rebuilt from them by
-- every `emh note` command and context build.

CREATE TABLE IF NOT EXISTS notes (
  id                 VARCHAR PRIMARY KEY,
  ts                 TIMESTAMPTZ,
  local_date         DATE,         -- capture date in cadence.timezone; names the file
  flag               VARCHAR,      -- decision | signal | kudos | risk | cost | context
  text               VARCHAR,
  issues             VARCHAR[],
  person_ids         VARCHAR[],    -- roster ids that resolved
  people_raw         VARCHAR[],    -- as typed
  source             VARCHAR,      -- who reported it, when not the manager
  confidence         VARCHAR,      -- self-reported: a first-person account, routed not dropped
  tags               VARCHAR[],
  cost_metric        VARCHAR,      -- cost notes only (see notes/intake.py COST_METRICS)
  cost_value         DOUBLE,
  cost_unit          VARCHAR,
  cost_baseline_date DATE,
  cost_source        VARCHAR,
  cost_customer      VARCHAR,
  cost_reconstructed BOOLEAN,      -- baseline more than 7 days before capture
  file               VARCHAR,
  line               INTEGER
);

-- One row per (note, consumer, period): which skill has already used a note.
CREATE TABLE IF NOT EXISTS note_consumption (
  note_id     VARCHAR,
  consumer    VARCHAR,
  period      VARCHAR,           -- e.g. a date or an ISO week the consumer worked on
  consumed_at TIMESTAMPTZ
);

-- ---------------------------------------------------------------- delegations
--
-- Actions the manager handed to someone, with a due date. System of record
-- (written by `emh delegate`), like the belief tables.

CREATE TABLE IF NOT EXISTS delegations (
  id                 VARCHAR PRIMARY KEY,  -- d-<4 hex>
  assignee_id        VARCHAR,
  assignee_raw       VARCHAR,
  action             VARCHAR,
  issue_key          VARCHAR,
  priority           VARCHAR,              -- high | normal | low
  created_at         TIMESTAMPTZ,
  due_date           DATE,
  status             VARCHAR,              -- open | closed
  closed_at          TIMESTAMPTZ,
  closed_by          VARCHAR,              -- manual | auto
  outcome            VARCHAR,              -- delivered | returned | dropped | superseded
  close_note         VARCHAR,
  response_hours     DOUBLE,               -- delivered only; never 0 for "not delivered"
  on_time            BOOLEAN,              -- delivered only
  days_late          DOUBLE,               -- delivered only; 0 when on time
  source             VARCHAR               -- manual, note:<id>, a meeting ...
);

-- ---------------------------------------------------------------- weekly snapshots
--
-- One row per (ISO week, metric key), written by `emh snapshot save` (computed)
-- or `emh snapshot set` (manual, for figures no collector provides). Numbers go
-- in value; lists and maps go in json. Week over week reads the previous week here.

CREATE TABLE IF NOT EXISTS weekly_snapshots (
  week     VARCHAR,      -- YYYY-Www
  key      VARCHAR,
  value    DOUBLE,
  json     VARCHAR,
  saved_at TIMESTAMPTZ,
  source   VARCHAR       -- computed | manual
);

-- ---------------------------------------------------------------- backlog scores
--
-- The gardener's judgments per work item (factor values) and the score code
-- computed from them (scoring/backlog.py). One current row per key; rescoring
-- replaces it. Written by `emh backlog score`.

CREATE TABLE IF NOT EXISTS backlog_scores (
  key                VARCHAR PRIMARY KEY,
  impact             INTEGER,
  urgency            INTEGER,
  alignment          INTEGER,
  effort             INTEGER,
  agent_ready        BOOLEAN,
  classification     VARCHAR,     -- bug | feature | tech_debt | operational
  stakeholder        VARCHAR,
  age_days           INTEGER,
  decay              DOUBLE,
  computed           DOUBLE,
  override           DOUBLE,      -- a human's score; wins over computed
  score              DOUBLE,
  flagged_for_review BOOLEAN,
  first_scored_at    TIMESTAMPTZ,
  scored_at          TIMESTAMPTZ,
  source             VARCHAR
);

-- ---------------------------------------------------------------- skill bookkeeping

-- Items radar keeps scoring until they close. The gardener adds `auto` entries
-- when a score crosses a watch rule (scoring/backlog.watch_reason) and prunes
-- them when the item reaches done or canceled; `manual` entries are removed
-- only by hand. Written by `emh backlog watch` and `emh backlog score`.
CREATE TABLE IF NOT EXISTS watch_list (
  key          VARCHAR PRIMARY KEY,
  title        VARCHAR,
  reason       VARCHAR,
  radar_force  VARCHAR,     -- the force the score hint loads first
  score_hint   INTEGER,     -- spread over forces by scoring/radar.watch_forces
  added_by     VARCHAR,     -- auto | manual
  related      VARCHAR[],
  note         VARCHAR,
  added_at     TIMESTAMPTZ,
  updated_at   TIMESTAMPTZ
);

-- One row per backlog-gardener run, any mode, dry runs included. The newest
-- triage row is `last_triage_run`, which radar's staleness check reads.
CREATE TABLE IF NOT EXISTS triage_runs (
  id           VARCHAR PRIMARY KEY,
  mode         VARCHAR,     -- triage | health | plan | review
  status       VARCHAR,     -- ok | partial | error
  dry_run      BOOLEAN,
  model        VARCHAR,     -- the model tier the run used
  processed    INTEGER,
  deferred     VARCHAR[],   -- items left for a stronger model
  plan_id      VARCHAR,     -- the plan the run proposed, if any
  report_path  VARCHAR,
  summary      VARCHAR,
  started_at   TIMESTAMPTZ,
  finished_at  TIMESTAMPTZ
);

-- One row per recorded radar run, with the scored items it showed, so a later
-- check or close can diff against the morning scan. Written by `emh radar record`.
CREATE TABLE IF NOT EXISTS radar_runs (
  id           VARCHAR PRIMARY KEY,
  mode         VARCHAR,     -- scan | check | close | review
  local_date   DATE,
  items        VARCHAR,     -- JSON list of {kind, ref, title, tier, score}
  brief_path   VARCHAR,
  ran_at       TIMESTAMPTZ
);

-- ---------------------------------------------------------------- views

-- Latest overall run per source.
CREATE OR REPLACE VIEW latest_runs AS
SELECT source, status, rows, error, started_at, finished_at,
       date_diff('minute', finished_at, current_timestamp) AS age_minutes
FROM ingest_runs r
WHERE unit = '*'
  AND finished_at = (SELECT max(finished_at) FROM ingest_runs
                     WHERE source = r.source AND unit = '*');
