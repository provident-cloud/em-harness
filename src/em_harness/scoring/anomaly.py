"""Rolling baselines and anomaly flags.

A baseline is computed from the `window` observations before the one being
checked (never including it), with one of two methods:

    mean_std    center = mean, spread = sample standard deviation
    median_mad  center = median, spread = 1.4826 * median absolute deviation
                (comparable to a standard deviation for normal data, but a single
                wild week does not drag it)

The deviation is (value - center) / spread. A value is anomalous when the
deviation passes the threshold in a watched direction (`up`, `down` or `both`).
With fewer than `min_samples` prior observations there is no baseline and no
verdict, which is reported as such rather than as normal. A flat history
(spread 0) flags any value that differs from it.

Drift is separate: `drift_points` consecutive rises, even when every point is
inside the band.
"""
from __future__ import annotations

import math
import statistics
from typing import Any, Iterable, Sequence

from ..config.schema import AnomalyScoring

MAD_SCALE = 1.4826


def baseline(values: Sequence[float], method: str = "mean_std", min_samples: int = 4) -> dict[str, Any] | None:
    vals = [float(v) for v in values if v is not None]
    if len(vals) < max(2, min_samples):
        return None
    if method == "mean_std":
        center, spread = statistics.fmean(vals), statistics.stdev(vals)
    elif method == "median_mad":
        center = statistics.median(vals)
        spread = MAD_SCALE * statistics.median(abs(v - center) for v in vals)
    else:
        raise ValueError(f"unknown baseline method {method!r}")
    return {"method": method, "center": round(center, 4), "spread": round(spread, 4), "n": len(vals)}


def check(value: float, base: dict[str, Any] | None, *, threshold: float, direction: str = "both",
          key: str = "value", unit: str | None = None) -> dict[str, Any]:
    u = f" {unit}" if unit else ""
    if base is None:
        return {"key": key, "value": value, "status": "no_baseline", "anomalous": False, "deviation": None,
                "explanation": f"{key}: not enough history for a baseline"}
    center, spread = base["center"], base["spread"]
    diff = value - center
    if spread == 0:
        dev = 0.0 if diff == 0 else math.copysign(math.inf, diff)
    else:
        dev = diff / spread
    watched = (direction in ("up", "both") and dev > 0) or (direction in ("down", "both") and dev < 0)
    anomalous = watched and abs(dev) >= threshold
    if anomalous:
        status = "high" if dev > 0 else "low"
    else:
        status = "normal"
    dev_text = "flat history" if math.isinf(dev) else f"{dev:+.1f} deviations"
    explanation = (f"{key} {value:g}{u} vs baseline {center:g}{u} ± {spread:g} "
                   f"({base['method']}, n={base['n']}): {dev_text}")
    if anomalous:
        explanation += f", past the {threshold:g} threshold"
    return {"key": key, "value": value, "status": status, "anomalous": anomalous,
            "deviation": None if math.isinf(dev) else round(dev, 2), "baseline": base, "explanation": explanation}


def drift(values: Sequence[float], points: int = 3) -> bool:
    """True when the last `points` steps were all rises."""
    vals = [v for v in values if v is not None]
    if points < 1 or len(vals) < points + 1:
        return False
    tail = vals[-(points + 1):]
    return all(b > a for a, b in zip(tail, tail[1:]))


def evaluate(key: str, series: Sequence[float], cfg: AnomalyScoring, unit: str | None = None) -> dict[str, Any]:
    """Check the newest value of a series against the `window` values before it."""
    if not series:
        return {"key": key, "value": None, "status": "no_data", "anomalous": False, "deviation": None,
                "explanation": f"{key}: no observations"}
    override = cfg.keys.get(key)
    threshold = override.threshold if override and override.threshold is not None else cfg.threshold
    direction = override.direction if override else "both"
    history = list(series[:-1])[-cfg.window:]
    base = baseline(history, cfg.method, cfg.min_samples)
    out = check(series[-1], base, threshold=threshold, direction=direction, key=key, unit=unit)
    out["drift"] = drift(series, cfg.drift_points)
    if out["drift"]:
        out["explanation"] += f"; rising {cfg.drift_points} points in a row"
    return out


def evaluate_all(series: dict[str, Sequence[float]], cfg: AnomalyScoring,
                 units: dict[str, str] | None = None) -> list[dict[str, Any]]:
    units = units or {}
    return [evaluate(k, v, cfg, units.get(k)) for k, v in sorted(series.items())]


def weekly_counts(timestamps: Iterable[Any], week_starts: Sequence[Any]) -> list[int]:
    """Bucket instants into consecutive weeks starting at each of week_starts
    (ascending); the last bucket is open-ended."""
    starts = list(week_starts)
    counts = [0] * len(starts)
    for ts in timestamps:
        for i in range(len(starts) - 1, -1, -1):
            if ts >= starts[i]:
                counts[i] += 1
                break
    return counts
