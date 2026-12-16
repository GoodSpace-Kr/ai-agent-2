"""CSV-first overnight reopening research and live snapshots."""

import argparse, json, hashlib
from pathlib import Path
import numpy as np
import pandas as pd
from research.overnight import (
    calendar,
    frame,
    paths,
    validate_bars,
    daily_panel,
    ET,
    SEM,
    DER,
    TARGET,
    WINDOW,
    aware,
)
from research.study import evaluate, DEFAULT
from research.report import render


def study(input_dir, out, asof, features=DEFAULT, use_qlib=False):
    src = Path(input_dir)
    out = Path(out)
    bars = validate_bars(pd.read_csv(src / "bars.csv", dtype={"ticker": str}))
    if bars.empty:
        raise ValueError("bars.csv needs at least one bar")
    if src.resolve() == out.resolve():
        raise ValueError("Keep input and output separate")
    schedule = frame(src, "calendar")
    start = (bars.timestamp.min().tz_convert(ET) - pd.Timedelta(days=100)).date()
    if start.year == 2025 and bars.timestamp.min().year == 2026:
        start = "2026-01-01"
    cal = calendar(start, (asof.tz_convert(ET) + pd.Timedelta(days=1)).date(), schedule)
    cal = cal[cal.cutoff_at <= asof].copy()
    if cal.empty:
        raise ValueError("No signal cutoff reached")
    symbols = sorted(bars.ticker.unique())
    px = frame(src, "prices")
    ev = frame(src, "events")
    fin = frame(src, "financials")
    coverage = frame(src, "coverage")
    panel = daily_panel(cal, symbols, ev, px, fin, coverage)
    target = paths(cal, bars, symbols, asof)
    if not len(target):
        raise ValueError("No weekend or holiday reopening on calendar")
    samples = panel.merge(target, on=["session", "ticker"], validate="1:1")
    if not (samples.bars_seen > 0).any():
        raise ValueError(
            "No overlapping bars. Verify venue, calendar and timestamp offsets."
        )
    out.mkdir(exist_ok=True, parents=True)
    # Lag variables use only the preceding reopening, never today's bars.
    prev = samples.sort_values("session").groupby("ticker")
    for minutes in (5, 10, 15):
        samples[f"prev_{minutes}m"] = (
            prev[f"r{minutes:02d}"].shift().where(prev["status"].shift() == "COMPLETE")
        )
    features = list(features) + ["prev_5m", "prev_10m", "prev_15m"]
    if use_qlib:
        from research.qlib_run import use_handler

        samples = use_handler(samples, features, out)
    reports = evaluate(samples, features)
    reports.update(daily_factors=panel, training_matrix=samples)
    if use_qlib:
        from research.qlib_run import qlib_diagnostics

        reports["qlib_ic"] = qlib_diagnostics(samples, features)
    pred = reports["predictions"]
    valid = pred[pred.abs_error.notna()].copy()
    demo = (src / "SYNTHETIC").is_file() or any(
        sym.startswith("SIM") and sym[3:].isdigit() for sym in symbols
    )
    summary = dict(
        synthetic=demo,
        asof=asof.isoformat(),
        venue="Blue Ocean ATS",
        engine="qlib+sklearn" if use_qlib else "sklearn",
        window_sessions=WINDOW,
        cutoff_minutes=5,
        horizon_minutes=15,
        default_half_life_hours=72,
        half_life_candidates_hours=[24, 72, 120],
        features=list(features),
        calendar="custom" if schedule is not None else "US holiday template",
        inputs={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in src.glob("*.csv")
        },
        tickers=symbols,
        trade_sessions=len(cal),
        eligible_reopens=int(cal.reopen.sum()),
        complete=int((samples.status == "COMPLETE").sum()),
        incomplete=int((samples.status == "INCOMPLETE").sum()),
        test_dates=int(valid.trade_date.nunique()),
        test_rows=len(valid),
        latest_window_dates=int(reports["windows"].iloc[-1].training_dates),
        unrecognized_bar_rows=len(bars) - int(samples.bars_seen.sum()),
        news_available=ev is not None and coverage is not None,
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
    parser.add_argument("--as-of", help="Offset-aware timestamp, defaults to now")
    parser.add_argument(
        "--features",
        default=",".join(DEFAULT),
        help="Comma-separated factor IDs or all",
    )
    parser.add_argument("--qlib", action="store_true")
    args = parser.parse_args()
    features = (
        [f"F{i:02d}" for i in range(1, 81)]
        if args.features == "all"
        else args.features.split(",")
    )
    if len(features) != len(set(features)) or not set(features) <= {
        f"F{i:02d}" for i in range(1, 81)
    }:
        raise SystemExit("Use distinct F01 to F80")
    stamp = (
        aware(pd.Series([args.as_of])).iloc[0]
        if args.as_of
        else pd.Timestamp.now(tz="UTC")
    )
    summary = study(args.input, args.out, stamp, features, args.qlib)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
