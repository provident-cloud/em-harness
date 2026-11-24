"""How well stated probabilities matched what happened.

Only resolved predictions count. The Brier score is the mean squared gap between
the stated probability and the outcome (0 is perfect; always saying 0.5 scores
0.25). Predictions are grouped into probability bins so a reader can see, for
example, that "80%" calls came true only half the time. `overconfidence` is the
mean stated probability minus the observed hit rate: positive means the
forecasts were too sure.
"""
from __future__ import annotations

from typing import Any, Iterable

DEFAULT_BINS = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def summarize(predictions: Iterable[dict[str, Any]], bins: tuple[float, ...] = DEFAULT_BINS) -> dict[str, Any]:
    done = [(float(p["probability"]), bool(p["outcome"])) for p in predictions
            if p.get("status") == "resolved" and p.get("outcome") is not None]
    out: dict[str, Any] = {"resolved": len(done), "brier": None, "hit_rate": None,
                           "mean_probability": None, "overconfidence": None, "bins": []}
    if not done:
        return out
    n = len(done)
    out["brier"] = round(sum((p - float(o)) ** 2 for p, o in done) / n, 4)
    out["hit_rate"] = round(sum(o for _, o in done) / n, 4)
    out["mean_probability"] = round(sum(p for p, _ in done) / n, 4)
    out["overconfidence"] = round(out["mean_probability"] - out["hit_rate"], 4)
    for i, (lo, hi) in enumerate(zip(bins, bins[1:])):
        last = i == len(bins) - 2
        hits = [(p, o) for p, o in done if lo <= p < hi or (last and p == hi)]
        if not hits:
            continue
        out["bins"].append({
            "range": [lo, hi],
            "n": len(hits),
            "mean_probability": round(sum(p for p, _ in hits) / len(hits), 4),
            "observed_rate": round(sum(o for _, o in hits) / len(hits), 4),
        })
    return out
