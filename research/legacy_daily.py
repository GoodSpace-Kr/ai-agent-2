"""Daily out-of-sample validation, with optional timestamped event features."""

import argparse, json
from pathlib import Path
import pandas as pd
import numpy as np
from sklearn.linear_model import LinearRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from research.factors import factors

BASE = ["F01", "F02", "F03", "F06", "F11", "F12", "F14", "F20", "F21", "F23"]
DEFAULT = Path.home() / "Downloads/KOSPI100_qlib_experiment/qlib_data"


_catalog = json.loads(
    (Path(__file__).resolve().parents[1] / "data/factor_definitions.json").read_text()
)
SEMANTIC = {f["factor_id"] for f in _catalog["factors"] if f["route"] == "semantic"}
DERIVED = {"F62", "F63", "F80"}


def read_bins(folder):
    cal = pd.to_datetime((folder / "calendars/day.txt").read_text().splitlines())
    parts = []
    for line in (folder / "instruments/all.txt").read_text().splitlines():
        symbol, start, end = line.split()
        fields = {}
        for name in ["open", "high", "low", "close", "volume", "factor"]:
            arr = np.fromfile(
                folder / "features" / symbol.lower() / (name + ".day.bin"), dtype="<f4"
            )
            if arr.size < 2 or arr[0] != int(arr[0]) or arr[0] < 0:
                raise ValueError(f"Invalid Qlib data {symbol} {name}")
            idx = int(arr[0])
            fields[name] = pd.Series(
                arr[1:].astype(float), index=cal[idx : idx + len(arr) - 1]
            )
        frame = pd.DataFrame(fields).rename_axis("date").reset_index()
        if frame.date.min() != pd.Timestamp(start) or frame.date.max() != pd.Timestamp(
            end
        ):
            raise ValueError("Qlib calendar and feature dates differ")
        parts.append(frame.assign(symbol=symbol))
    return pd.concat(parts, ignore_index=True)


def join_news(panel, events):
    if "cutoff_utc" not in panel:
        raise ValueError("news join needs per-session cutoff_utc")
    panel = panel.copy()
    panel["cutoff_utc"] = pd.to_datetime(panel.cutoff_utc, utc=True)
    sample = events[
        events.state.isin(["CALCULATED", "SCORED"]) & events.ticker.isin(panel.symbol)
    ].copy()
    sample["available_at"] = pd.to_datetime(sample.available_at, utc=True)
    if sample.empty:
        raise ValueError(
            "no matching calculated or scored news. Do not mix US tickers with KOSPI codes"
        )
    sample["factor_value"] = pd.to_numeric(sample.factor_value, errors="raise")
    valid = (sample.state.eq("CALCULATED") & sample.factor_id.isin(DERIVED)) | (
        sample.state.eq("SCORED")
        & sample.factor_id.isin(SEMANTIC)
        & sample.factor_value.between(-1, 1)
    )
    if not valid.all() or not np.isfinite(sample.factor_value).all():
        raise ValueError("invalid event factor or value")
    for fid, rows in sample.groupby("factor_id"):
        rows = rows.groupby(
            ["ticker", "available_at"], as_index=False
        ).factor_value.mean()
        right = rows.rename(
            columns={"ticker": "symbol", "factor_value": fid}
        ).sort_values("available_at")
        panel = pd.merge_asof(
            panel.sort_values("cutoff_utc"),
            right,
            by="symbol",
            left_on="cutoff_utc",
            right_on="available_at",
            direction="backward",
            tolerance=pd.Timedelta(days=1),
        ).drop(columns="available_at")
    return panel.sort_values(["symbol", "date"])


def run(prices, out, news=None):
    out.mkdir(exist_ok=True, parents=True)
    prices = prices.sort_values(["symbol", "date"]).reset_index(drop=True)
    if prices.duplicated(["symbol", "date"]).any() or not (prices.close > 0).all():
        raise ValueError("invalid price panel")
    dates = pd.DatetimeIndex(sorted(prices.date.unique()))
    if any(
        not pd.DatetimeIndex(g.date).equals(dates) for _, g in prices.groupby("symbol")
    ):
        raise ValueError(
            "provide aligned sessions. Missing observations require a suspension policy"
        )
    z = pd.concat([factors(g) for _, g in prices.groupby("symbol")])
    panel = pd.concat([prices, z], axis=1)
    columns = list(BASE)
    if news is not None:
        panel = join_news(panel, news)
        columns.extend(c for c in sorted(SEMANTIC | DERIVED) if c in panel)
    groups = panel.groupby("symbol")
    panel["target"] = groups.close.shift(-2) / groups.close.shift(-1) - 1
    panel["trade_date"] = groups.date.shift(-1)
    panel["label_date"] = groups.date.shift(-2)
    if len(dates) < 45:
        raise ValueError("at least 45 aligned sessions required")
    first = dates[-12]
    train = panel[panel.label_date < first].dropna(subset=columns + ["target"])
    test = (
        panel[(panel.date >= first) & panel.label_date.notna()]
        .dropna(subset=columns + ["target"])
        .copy()
    )
    if len(train) < len(columns) * 2 or test.empty:
        raise ValueError("insufficient complete history for the selected factors")
    model = make_pipeline(StandardScaler(), LinearRegression())
    model.fit(train[columns], train.target)
    test["score"] = model.predict(test[columns])
    daily = []
    for date, g in test.groupby("date"):
        top = g.nlargest(min(10, len(g)), "score")
        daily.append(
            dict(
                signal=date.date().isoformat(),
                observations=len(g),
                rank_ic=g.score.rank().corr(g.target.rank()) if len(g) > 1 else None,
                top10_gross=top.target.mean(),
                universe_gross=g.target.mean(),
            )
        )
    daily = pd.DataFrame(daily)
    summary = dict(
        input_rows=len(prices),
        symbols=prices.symbol.nunique(),
        sessions=len(dates),
        feature_names=columns,
        calculable_columns=z.notna().any().sum().item(),
        news_joined=news is not None,
        train_rows=len(train),
        test_rows=len(test),
        last_train_label=str(train.label_date.max().date()),
        first_test_signal=str(first.date()),
        last_test_signal=str(test.date.max().date()),
        test_mae_pp=float(100 * (test.score - test.target).abs().mean()),
        zero_mae_pp=float(100 * test.target.abs().mean()),
        mean_rank_ic=(
            float(daily.rank_ic.mean()) if daily.rank_ic.notna().any() else None
        ),
        top10_gross=float((1 + daily.top10_gross).prod() - 1),
        universe_gross=float((1 + daily.universe_gross).prod() - 1),
        limitations="No fees or slippage in gross returns. Unverified adjustment factors. Fixed panel, short sample.",
    )
    test[["symbol", "date", "trade_date", "label_date", "target", "score"]].to_csv(
        out / "predictions.csv", index=False
    )
    daily.to_csv(out / "daily.csv", index=False)
    (out / "metrics.json").write_text(json.dumps(summary, indent=2, allow_nan=False))
    pd.DataFrame(
        {"factor": columns, "standardized_coefficient": model[-1].coef_}
    ).to_csv(out / "coefficients.csv", index=False)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--provider", type=Path, default=DEFAULT)
    p.add_argument("--csv", type=Path)
    p.add_argument("--news", type=Path)
    p.add_argument("--out", type=Path, default=Path("results/market"))
    args = p.parse_args()
    prices = (
        pd.read_csv(args.csv, dtype={"symbol": str}, parse_dates=["date"])
        if args.csv
        else read_bins(args.provider)
    )
    run(
        prices,
        args.out,
        pd.read_csv(args.news, dtype={"ticker": str}) if args.news else None,
    )
