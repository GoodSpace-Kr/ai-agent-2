"""Offline, read-only A/B/C Ridge study on one exported novelty run."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from research.overnight import SEM, WINDOW, aware, news_rows, score_history
from research.run import prepare_panel, training_samples
from research.study import DEFAULT, KEY, evaluate

DELTA = [f"{f}_delta" for f in SEM]
LAGS = ["prev_5m", "prev_10m", "prev_15m"]
FEATURES = {
    "A": DEFAULT + LAGS,
    "B": [f"{f}_delta" if f in SEM else f for f in DEFAULT] + LAGS,
    "C": DEFAULT + DELTA + LAGS,
}


def decisions(events, mode, delay_minutes):
    """Validate raw scores before substituting any decision values."""
    required = {
        "timeline",
        "run_id",
        "classification",
        "delta_score",
        "novelty_ready_at",
    }
    if events is None or required - set(events):
        raise ValueError("Provide events.csv with " + ", ".join(sorted(required)))
    if not events.timeline.eq(mode).all():
        raise ValueError("Novelty timeline must match mode")
    raw = score_history(events, mode, delay_minutes)
    rows = raw.loc[raw.state.eq("SCORED")].copy()
    if (
        rows.empty
        or rows.run_id.isna().any()
        or rows.run_id.nunique() != 1
        or not str(rows.run_id.iloc[0]).strip()
    ):
        raise ValueError("Supply SCORED mappings from exactly one run_id")
    rows["delta_score"] = pd.to_numeric(rows.delta_score, errors="raise")
    label, delta = rows.classification, rows.delta_score
    valid = (
        (label.isin(["NEW", "UPDATE", "REVERSAL"]) & delta.between(-2, 2))
        | (label.isin(["REPEAT", "STALE"]) & delta.eq(0))
        | (label.eq("UNRESOLVED") & delta.isna())
    )
    if not valid.all():
        raise ValueError("Invalid classification or delta_score")
    rows["raw_ready_at"] = rows.ready_at
    found = rows.novelty_ready_at.notna()
    if mode == "live" and not found.all():
        raise ValueError("Live decisions require novelty_ready_at")
    if found.any():
        when = aware(rows.loc[found, "novelty_ready_at"])
        rows.loc[found, "ready_at"] = pd.concat(
            [rows.loc[found, "ready_at"], when], axis=1
        ).max(axis=1)
    return rows.sort_values(["ready_at", "event_id"])


def with_deltas(panel, rows, mode):
    """Carry the raw panel's coverage and REVIEW masks into each delta column."""
    parts = []
    for sym, daily in panel.groupby("ticker"):
        selected = rows[rows.ticker == sym]
        known = selected[selected.delta_score.notna()]
        # Reuse the production decay clock, never the raw score range check.
        history = known.assign(factor_value=known.delta_score)
        values = pd.DataFrame(
            list(news_rows(daily, sym, history, None, mode, observed_only=True)),
            index=daily.index,
        )
        cut = daily.cutoff_at
        first = selected.groupby("factor_id").raw_ready_at.min()
        result = {}
        for f in SEM:
            # Only a covered interval with no prior observation can default to zero.
            # An unresolved or pending first observation must remain missing.
            seen = cut.ge(first[f]) if f in first else pd.Series(False, index=cut.index)
            total = values.get(f + "_h72", pd.Series(np.nan, index=cut.index))
            result[f + "_delta"] = total.where(seen, 0.0).where(daily[f].notna())

        def count_at(times):
            return times.sort_values().searchsorted(cut, side="right")

        ready = count_at(selected.ready_at)
        unresolved = count_at(selected.loc[selected.delta_score.isna(), "ready_at"])
        result["novelty_pending"] = count_at(selected.raw_ready_at) - ready
        result["novelty_decisions"] = np.diff(ready, prepend=0)
        result["novelty_unresolved"] = np.diff(unresolved, prepend=0)
        parts.append(pd.DataFrame(result, index=daily.index))
    return panel.join(pd.concat(parts))


def metrics(table):
    complete = table.status.eq("COMPLETE")
    valid = table[complete & table[list(FEATURES)].notna().all(axis=1)]
    result = dict(
        common_rows=len(valid),
        complete_rows=int(complete.sum()),
        coverage=len(valid) / int(complete.sum()) if complete.any() else None,
        pending_rows=int(table.novelty_pending.gt(0).sum()),
        unresolved=int(table.novelty_unresolved.sum()),
        decisions=int(table.novelty_decisions.sum()),
    )
    result["unresolved_rate"] = (
        result["unresolved"] / result["decisions"] if result["decisions"] else None
    )
    result["variants"] = {}
    for variant in FEATURES:
        error = (valid[variant] - valid.actual_return).abs()
        correct = np.sign(valid[variant]) == np.sign(valid.actual_return)
        result["variants"][variant] = dict(
            mae=float(error.mean()) if len(valid) else None,
            direction_accuracy=float(correct.mean()) if len(valid) else None,
            predicted_rows=int(table.loc[complete, variant].notna().sum()),
            coverage=(
                float(table.loc[complete, variant].notna().mean())
                if complete.any()
                else None
            ),
        )
    return result


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def review_counts(rows, path):
    keys = ["event_id", "ticker", "factor_id"]
    labels = pd.read_csv(path, dtype=str)
    if not labels.expected.isin(["NEW", "UPDATE", "REVERSAL", "REPEAT", "STALE"]).all():
        raise ValueError("Review labels must be resolved classifications")
    joined = labels.merge(
        rows[keys + ["classification"]], on=keys, how="left", validate="1:1"
    )
    if joined.classification.isna().any():
        raise ValueError("Review has unknown or unavailable mappings")
    expected = joined.expected.isin(["REPEAT", "STALE"])
    actual = joined.classification.isin(["REPEAT", "STALE"])
    return dict(
        reviewed=len(joined),
        false_repeats=int((~expected & actual).sum()),
        missed_repeats=int((expected & ~actual).sum()),
    )


def compare(
    input_dir,
    out,
    asof,
    *,
    mode,
    delay_minutes=3,
    market_db=False,
    evaluation_start=None,
):
    src, out = Path(input_dir), Path(out)
    if src.resolve() == out.resolve() or (out.exists() and any(out.iterdir())):
        raise ValueError("Use a separate, empty experimental output directory")
    events = pd.read_csv(
        src / "events.csv", dtype={"ticker": str, "event_id": str, "run_id": str}
    )
    rows = decisions(events, mode, delay_minutes)
    manifest = src / "novelty.json"
    if manifest.exists():
        meta = json.loads(manifest.read_text())
        if (
            meta.get("run_id") != rows.run_id.iloc[0]
            or meta.get("timeline") != mode
            or (mode == "backfill" and meta.get("delay_minutes") != delay_minutes)
        ):
            raise ValueError("Novelty run, timeline or delay differs from export")
    raw = score_history(events, mode, delay_minutes)
    cal, panel, bars, summary = prepare_panel(
        src, asof, raw, mode, delay_minutes, market_db
    )
    if bars is None:
        raise ValueError("A/B/C comparison requires bars.csv")
    panel = with_deltas(panel, rows, mode)
    samples, versions = training_samples(cal, panel, bars, asof)
    common = samples[
        KEY + ["status", "novelty_pending", "novelty_unresolved", "novelty_decisions"]
    ].copy()
    common["actual_return"] = samples.r15.where(samples.status.eq("COMPLETE"))
    summary["news_coverage"] = summary.pop("coverage")
    summary.update(
        run_id=rows.run_id.iloc[0],
        window_sessions=WINDOW,
        horizon_minutes=15,
        cutoff_minutes=5,
    )
    out.mkdir(parents=True, exist_ok=True)
    panel.to_csv(out / "daily_factors.csv", index=False)
    for name, features in FEATURES.items():
        report = evaluate(samples, features, versions, diagnostics=False)
        folder = out / name
        folder.mkdir()
        for key in ("predictions", "windows"):
            report[key].to_csv(folder / (key + ".csv"), index=False)
        pred = report["predictions"][KEY + ["expected_return"]].rename(
            columns={"expected_return": name}
        )
        common = common.merge(pred, how="left", on=KEY, validate="1:1")

    common.to_csv(out / "comparison.csv", index=False)
    dates = []
    for date, group in common.groupby("trade_date"):
        row = metrics(group)
        for variant, stats in row.pop("variants").items():
            row.update({variant + "_" + k: v for k, v in stats.items()})
        dates.append(dict(trade_date=date.date(), **row))
    pd.DataFrame(dates).to_csv(out / "by_date.csv", index=False)
    result = metrics(common)
    result["pending_cutoffs"] = metrics(common[common.novelty_pending.gt(0)])
    result["unresolved_cutoffs"] = metrics(common[common.novelty_unresolved.gt(0)])
    # Overall decision rates include ordinary trading days and exclude future decisions.
    ready = rows[rows.ready_at <= cal.cutoff_at.max()]
    result.update(
        summary,
        decisions=len(ready),
        unresolved=int(ready.delta_score.isna().sum()),
        unresolved_rate=float(ready.delta_score.isna().mean()) if len(ready) else None,
    )
    if manifest.exists():
        result["llm_usage_this_export"] = meta.get("llm_usage_this_export")
    if evaluation_start:
        start = pd.to_datetime(evaluation_start, format="%Y-%m-%d")
        result["evaluation_start"] = str(start.date())
        result["holdout"] = metrics(common[common.trade_date >= start])
    if (src / "review.csv").exists():
        result["review"] = review_counts(ready, src / "review.csv")
    for name, features in FEATURES.items():
        write_json(
            out / name / "summary.json",
            dict(
                summary,
                novelty_variant=name,
                features=features,
                common_rows=result["common_rows"],
                common_coverage=result["coverage"],
                **result["variants"][name],
            ),
        )
    write_json(out / "comparison.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=["live", "backfill"], required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument(
        "--evaluation-start", help="First held-out trade date (YYYY-MM-DD)"
    )
    parser.add_argument("--delay-minutes", type=int, default=3)
    parser.add_argument(
        "--market-db", action="store_true", help="Use exported market/ CSVs"
    )
    args = parser.parse_args()
    stamp = aware(pd.Series([args.as_of])).iloc[0]
    result = compare(
        args.input,
        args.out,
        stamp,
        mode=args.mode,
        delay_minutes=args.delay_minutes,
        market_db=args.market_db,
        evaluation_start=args.evaluation_start,
    )
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
