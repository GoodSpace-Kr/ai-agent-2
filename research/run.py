"""CSV-first overnight reopening research and live snapshots."""

import argparse, json, hashlib
from pathlib import Path
import numpy as np
import pandas as pd
from research.overnight import (
    DELTA_POLICY,
    apply_deltas,
    calendar,
    frame,
    paths,
    labels_at,
    validate_bars,
    build_panel,
    score_history,
    ET,
    WINDOW,
    aware,
)
from research.study import evaluate, DEFAULT
from research.report import render


class InsufficientHistory(ValueError):
    """The selected tickers and dates cannot yet form a reopening sample."""


def prepare_panel(src, asof, ev, mode, delay_minutes, market_db):
    """Shared point-in-time market inputs and calendar for overnight studies."""
    market = src / "market" if market_db else src

    def market_frame(name):
        data = frame(market, name)
        if market_db and data is None:
            raise ValueError("Export the DB market snapshot before running research")
        return None if market_db and data.empty else data

    bars = market_frame("bars")
    if bars is not None:
        bars = validate_bars(bars)
        if bars.empty:
            raise ValueError("bars.csv needs at least one bar")
    elif mode == "live":
        raise ValueError("Live requires bars.csv")
    schedule = frame(src, "calendar")
    tickers = set(bars.ticker) if bars is not None else set()
    first = bars.timestamp.min() if bars is not None else ev.published_at.min()
    if mode == "backfill":
        first = min(first, ev.published_at.min())
        if bars is not None and tickers.isdisjoint(ev.ticker):
            raise InsufficientHistory("No matching ticker between bars.csv and events.csv")
        tickers.update(ev.ticker)
    start = (first.tz_convert(ET) - pd.Timedelta(days=100)).date()
    if mode == "live" and start.year == 2025 and first.year == 2026:
        start = "2026-01-01"
    elif start.year < 2024 and first.year == 2024:
        start = "2024-01-01"
    cal = calendar(start, (asof.tz_convert(ET) + pd.Timedelta(days=1)).date(), schedule)
    cal = cal[cal.cutoff_at <= asof].copy()
    if cal.empty:
        raise InsufficientHistory("No signal cutoff reached")
    symbols = sorted(tickers)
    px = market_frame("prices")
    fin = market_frame("financials")
    coverage = frame(src, "coverage")
    panel = build_panel(cal, symbols, ev, px, fin, coverage, mode)
    if mode == "backfill":
        # Retain the warm-up sessions for rolling calculations only.
        start_date = pd.Timestamp(first.tz_convert(ET).date())
        panel = panel[panel.trade_date >= start_date]
        cal = cal[cal.trade_date >= start_date]
        if cal.empty:
            raise InsufficientHistory("No trading dates in the requested backfill period")
    demo = (src / "SYNTHETIC").is_file() or any(
        sym.startswith("SIM") and sym[3:].isdigit() for sym in symbols
    )
    inputs = [
        p for p in src.glob("*.csv") if p.stem not in {"prices", "financials", "bars"}
    ]
    inputs += [market / f"{name}.csv" for name in ("prices", "financials", "bars")]
    summary = dict(
        market_source="postgresql" if market_db else "csv",
        synthetic=demo,
        mode=mode,
        delay_minutes=delay_minutes if mode == "backfill" else None,
        coverage=(
            "explicit"
            if coverage is not None
            else (
                "assumed_from_first_ready_per_ticker"
                if mode == "backfill"
                else "unknown"
            )
        ),
        asof=asof.isoformat(),
        factors_only=bars is None,
        default_half_life_hours=72,
        calendar="custom" if schedule is not None else "US holiday template",
        tickers=symbols,
        trade_sessions=len(cal),
        news_available=ev is not None and bool(panel.news_complete.any()),
        inputs={
            str(p.relative_to(src)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in inputs
            if p.exists()
        },
    )
    return cal, panel, bars, summary


def training_samples(cal, panel, bars, asof):
    versions = {}
    target = paths(cal, bars, sorted(bars.ticker.unique()), asof, versions)
    if not len(target):
        raise InsufficientHistory("No weekend or holiday reopening on calendar")
    samples = panel.merge(target, on=["session", "ticker"], validate="1:1")
    if not (samples.bars_seen > 0).any():
        raise InsufficientHistory(
            "No overlapping bars. Verify venue, calendar and timestamp offsets."
        )
    # Lag variables use only the preceding reopening, never today's bars.
    lag_source = samples.sort_values("session")
    if versions:
        cutoffs = lag_source.groupby("ticker").cutoff_at.shift(-1)
        lag_source = pd.concat(
            labels_at(group, cutoff, versions)
            for cutoff, group in lag_source.groupby(cutoffs.fillna(asof))
        ).sort_values("session")
    prev = lag_source.groupby("ticker")
    for minutes in (5, 10, 15):
        samples[f"prev_{minutes}m"] = (
            prev[f"r{minutes:02d}"].shift().where(prev["status"].shift() == "COMPLETE")
        )
    return samples, versions


def study(
    input_dir,
    out,
    asof,
    features=DEFAULT,
    use_qlib=False,
    *,
    mode="live",
    delay_minutes=3,
    market_db=False,
):
    src = Path(input_dir)
    out = Path(out)
    if src.resolve() == out.resolve():
        raise ValueError("Keep input and output separate")
    if mode == "backfill" and out.resolve().name == "live":
        raise ValueError("Use a separate backfill output directory")
    ev = score_history(frame(src, "events"), mode, delay_minutes)
    policy = None
    if ev is not None and not ev.empty and "score_policy" in ev:
        if (
            not ev.score_policy.eq(DELTA_POLICY).all()
            or ev.run_id.isna().any()
            or ev.run_id.nunique() != 1
        ):
            raise ValueError("Expected one consistent production delta run")
        if mode == "backfill" and not ev.delay_minutes.eq(delay_minutes).all():
            raise ValueError("Re-export Backfill for the specified delay")
        ev = apply_deltas(ev, mode)
        policy = DELTA_POLICY
    cal, panel, bars, summary = prepare_panel(
        src, asof, ev, mode, delay_minutes, market_db
    )
    if policy:
        summary.update(score_policy=policy, decision_run=str(ev.run_id.iloc[0]))
    demo = summary["synthetic"]
    out.mkdir(exist_ok=True, parents=True)
    if bars is None:
        panel.to_csv(out / "daily_factors.csv", index=False)
        ev.to_csv(out / "event_timing.csv", index=False)
        summary.update(test_rows=0, test_dates=0)
        (out / "summary.json").write_text(json.dumps(summary, indent=2))
        (out / "latest.json").write_text(json.dumps(dict(summary, predictions=[])))
        (out / "report.html").write_text(
            '<meta charset="utf-8"><h1>Backfill · 일별 팩터 저장 완료</h1>'
            "<p>백테스트를 실행하려면 bars.csv를 추가하고 다시 실행하세요.</p>"
        )
        return summary
    samples, versions = training_samples(cal, panel, bars, asof)
    features = list(features) + ["prev_5m", "prev_10m", "prev_15m"]
    if use_qlib:
        from research.qlib_run import use_handler

        samples = use_handler(samples, features, out)
    reports = evaluate(samples, features, versions)
    reports.update(daily_factors=panel, training_matrix=samples)
    if mode == "backfill":
        reports["event_timing"] = ev
    if use_qlib:
        from research.qlib_run import qlib_diagnostics

        reports["qlib_ic"] = qlib_diagnostics(samples, features)
    pred = reports["predictions"]
    valid = pred[pred.abs_error.notna()].copy()
    summary.update(
        venue="Blue Ocean ATS",
        engine="qlib+sklearn" if use_qlib else "sklearn",
        window_sessions=WINDOW,
        cutoff_minutes=5,
        horizon_minutes=15,
        half_life_candidates_hours=[24, 72, 120],
        features=list(features),
        eligible_reopens=int(cal.reopen.sum()),
        complete=int((samples.status == "COMPLETE").sum()),
        incomplete=int((samples.status == "INCOMPLETE").sum()),
        test_dates=int(valid.trade_date.nunique()),
        test_rows=len(valid),
        latest_window_dates=int(reports["windows"].iloc[-1].training_dates),
        unrecognized_bar_rows=len(bars.drop_duplicates(["ticker", "timestamp"]))
        - int(samples.bars_seen.sum()),
    )
    for col in ["abs_error", "zero_abs_error", "mean_abs_error", "ols_abs_error"]:
        summary[col] = (
            float(valid[col].mean())
            if len(valid) and col in valid and valid[col].notna().any()
            else None
        )
    summary["ols_test_rows"] = (
        int(valid.ols_abs_error.notna().sum()) if "ols_abs_error" in valid else 0
    )
    summary["direction_accuracy"] = (
        float((np.sign(valid.expected_return) == np.sign(valid.actual_return)).mean())
        if len(valid)
        else None
    )
    for k, v in reports.items():
        v.to_csv(out / (k + ".csv"), index=False)
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False)
    )
    latest = reports["predictions"].merge(
        samples[["trade_date", "ticker", "open_at", "cutoff_at"]],
        on=["trade_date", "ticker"],
    )
    latest = latest[latest.trade_date == latest.trade_date.max()].copy()
    latest["trade_date"] = latest.trade_date.dt.strftime("%Y-%m-%d")
    latest["open_at"] = latest.open_at.astype(str)
    latest["cutoff_at"] = latest.cutoff_at.astype(str)
    staging = out / "latest.json.staging"
    staging.write_text(
        json.dumps(
            dict(
                synthetic=demo,
                score_policy=policy,
                mode=mode,
                delay_minutes=summary["delay_minutes"],
                as_of=asof.isoformat(),
                target="BOATS_15M",
                predictions=json.loads(latest.to_json(orient="records")),
            ),
            indent=2,
        )
    )
    staging.replace(out / "latest.json")
    render(out, summary, reports)
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=["live", "backfill"], default="live")
    parser.add_argument("--delay-minutes", type=int, default=3)
    parser.add_argument("--as-of", help="Offset-aware timestamp, defaults to now")
    parser.add_argument(
        "--features",
        default="all",
        help="Comma-separated factor IDs or all (default: all catalog factors)",
    )
    parser.add_argument("--qlib", action="store_true")
    parser.add_argument(
        "--market-db", action="store_true", help="Read the exported market/ DB snapshot"
    )
    args = parser.parse_args()
    features = DEFAULT if args.features == "all" else args.features.split(",")
    if len(features) != len(set(features)) or not set(features).issubset(DEFAULT):
        raise SystemExit("Use distinct F01 to F80")
    stamp = (
        aware(pd.Series([args.as_of])).iloc[0]
        if args.as_of
        else pd.Timestamp.now(tz="UTC")
    )
    summary = study(
        args.input,
        args.out,
        stamp,
        features,
        args.qlib,
        mode=args.mode,
        delay_minutes=args.delay_minutes,
        market_db=args.market_db,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except InsufficientHistory as exc:
        print(str(exc))
        raise SystemExit(3) from exc
