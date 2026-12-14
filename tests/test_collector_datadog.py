import json
from datetime import datetime, timezone

import pytest

from em_harness.collectors.datadog import (api_base, budget_remaining_pct, series_dims, timeframe_seconds,
                                           with_group_by)

from collector_kit import NOW, collector, make_ctx, q
from http_fake import fixture

SLI = {("slo-api-avail", 7 * 86400): 99.95, ("slo-api-avail", 30 * 86400): 99.8, ("slo-ingest", 30 * 86400): 100.0}


def _route(fake, p95=None):
    fake.add("GET", "/api/v1/monitor/search",
             lambda s: fixture(f"datadog/monitors_page{s.q('page')}.json"))
    fake.add("GET", "/api/v1/slo", fixture("datadog/slos.json"))
    def history(seen):
        slo = seen.path.split("/")[-2]
        window = int(seen.q("to_ts")) - int(seen.q("from_ts"))
        return {"data": {"overall": {"sli_value": SLI[(slo, window)]}}}
    fake.add("GET", "/history", history)
    fake.add("GET", "/api/v1/query", lambda s: p95 if (p95 and "duration" in s.q("query"))
             else fixture("datadog/query_p95.json" if "duration" in s.q("query") else "datadog/query_5xx.json"))


@pytest.fixture
def ran(tmp_path):
    ctx, fake = make_ctx(tmp_path, secrets={"env:DD_API_KEY": "api-key", "env:DD_APP_KEY": "app-key"})
    _route(fake)
    return ctx, fake, collector(ctx, "datadog").run()


def test_units_and_auth(ran):
    ctx, fake, res = ran
    assert res.status == "ok", res.summary()
    assert [u.unit for u in res.units] == ["monitors", "slos", "metric:api_p95_ms", "metric:api_5xx"]
    assert fake.seen[0].url.startswith("https://api.datadoghq.com/api/v1/monitor/search")
    assert (fake.seen[0].headers["DD-API-KEY"], fake.seen[0].headers["DD-APPLICATION-KEY"]) == ("api-key", "app-key")


def test_monitors(ran):
    ctx, fake, _ = ran
    mons = {m["name"]: m for m in q(ctx, "SELECT * FROM monitors")}
    assert len(mons) == 4  # both pages
    hot = mons["API p95 latency high"]
    assert (hot["status"], hot["priority"], hot["tags"]) == ("alert", 2, ["team:platform", "service:api"])
    assert hot["muted_until"] == datetime(2026, 3, 10, 16, tzinfo=timezone.utc)
    assert mons["Worker heartbeat"]["status"] == "no_data" and mons["Ingest lag"]["muted_until"] is None
    # "muted forever" comes as the largest 64-bit integer: kept as muted, far in the future
    assert mons["Queue depth"]["muted_until"] == datetime(9999, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
    assert fake.calls("/monitor/search")[0].q("query") == "team:platform"


def test_slos_append_observations(ran):
    ctx, fake, _ = ran
    rows = {r["source_id"]: r for r in q(ctx, "SELECT * FROM slos")}
    assert set(rows) == {"slo-api-avail:7d", "slo-api-avail:30d", "slo-ingest:30d"}
    assert rows["slo-api-avail:7d"]["budget_remaining_pct"] == pytest.approx(50.0)
    assert rows["slo-api-avail:30d"]["budget_remaining_pct"] == pytest.approx(-100.0)
    assert rows["slo-ingest:30d"]["budget_remaining_pct"] is None
    assert rows["slo-api-avail:7d"]["ts"] == NOW
    assert fake.calls("/api/v1/slo")[0].q("tags_query") == "team:platform"
    collector(ctx, "datadog").run()
    assert q(ctx, "SELECT count(*) AS n FROM slos")[0]["n"] == 6  # the trend accrues


def test_scope_tag(tmp_path):
    from collector_kit import example_raw
    raw = example_raw()
    raw["sources"]["observability"]["slos"]["scope_tag"] = "region"
    ctx, fake = make_ctx(tmp_path, raw)
    _route(fake)
    collector(ctx, "datadog").run()
    scopes = {r["source_id"]: r["scope"] for r in q(ctx, "SELECT source_id, scope FROM slos")}
    assert scopes == {"slo-api-avail:7d": "us-east", "slo-api-avail:30d": "us-east", "slo-ingest:30d": None}


def test_metric_points_dims_cursor_and_incomplete_buckets(ran):
    ctx, fake, _ = ran
    pts = q(ctx, "SELECT key, ts, dims_json, value, unit FROM metric_points ORDER BY key, ts, dims_json")
    p95 = [p for p in pts if p["key"] == "api_p95_ms"]
    # the bucket still filling (at NOW) and the null point are skipped
    assert [(json.loads(p["dims_json"]), p["value"]) for p in p95] == \
        [({"region": "us"}, 210.5), ({"region": "eu"}, 180.25), ({"region": "us"}, 230.0)]
    assert {p["unit"] for p in p95} == {"ms"}
    errs = [p for p in pts if p["key"] == "api_5xx"]
    assert [(json.loads(p["dims_json"]), p["value"]) for p in errs] == [({}, 4.0), ({}, 0.0)]

    call = [s for s in fake.calls("/api/v1/query") if "duration" in s.q("query")][0]
    assert call.q("query") == "p95:http.request.duration{service:api} by {region}"
    assert int(call.q("to")) - int(call.q("from")) == 86400

    collector(ctx, "datadog").run()  # same answer again: nothing new is appended
    assert q(ctx, "SELECT count(*) AS n FROM metric_points")[0]["n"] == 5
    second = [s for s in fake.calls("/api/v1/query") if "duration" in s.q("query")][-1]
    assert int(second.q("from")) == 1773143700  # resumes at the stored cursor


def test_metric_query_error_fails_only_that_unit(tmp_path):
    ctx, fake = make_ctx(tmp_path)
    _route(fake, p95={"status": "error", "error": "Rule parse error", "series": []})
    res = collector(ctx, "datadog").run()
    assert res.status == "partial"
    assert [u.unit for u in res.units if u.status == "error"] == ["metric:api_p95_ms"]


def test_helpers():
    assert api_base("datadoghq.eu") == "https://api.datadoghq.eu"
    assert budget_remaining_pct(99.95, 99.9) == pytest.approx(50.0)
    assert budget_remaining_pct(None, 99.9) is None
    assert [timeframe_seconds(t) for t in ("7d", "12h", "30m", None, "x", "weekly")] == \
        [604800, 43200, 1800, 604800, 604800, 604800]
    assert with_group_by("sum:http.requests{a:b}.as_count()", ["region"]) == "sum:http.requests{a:b} by {region}.as_count()"
    assert with_group_by("avg:x{*} by {host}", ["region"]) == "avg:x{*} by {host}"
    assert with_group_by("avg:x{*}", []) == "avg:x{*}"
    assert series_dims({"scope": "region:us,service:api"}, ["region"]) == {"region": "us"}
