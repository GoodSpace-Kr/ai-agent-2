"""US overnight reopening study. All bar timestamps are start-labelled and offset-aware."""

from pathlib import Path
from datetime import timedelta
import json, math
import numpy as np
import pandas as pd
from research.factors import factors

ROOT = Path(__file__).resolve().parents[1]
CATALOG = json.loads((ROOT / "data/factor_definitions.json").read_text())["factors"]
SEM = sorted(x["factor_id"] for x in CATALOG if x["route"] == "semantic")
DER = ["F62", "F63", "F80"]
FIN_FIELDS = {
    "revenue",
    "revenue_yoy_base",
    "operating_profit",
    "profit_yoy_base",
    "debt",
    "equity",
    "income_ttm",
    "avg_equity",
    "eps_ttm",
    "book_value_per_share",
    "revenue_ttm",
    "dividend_ttm",
    "sector_per",
    "earnings_actual",
    "earnings_consensus",
}
TARGET = [f"r{i:02d}" for i in range(1, 16)]
HALVES = (24, 72, 120)
WINDOW = 60
ET = "America/New_York"
HOLIDAYS = {
    2026: "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25",
    2027: "01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 12-24",
    2028: "01-17 02-21 04-14 05-29 06-19 07-04 09-04 11-23 12-25",
}
HOLDS = {f"{y}-{day}" for y, days in HOLIDAYS.items() for day in days.split()}


def aware(series):
    if not series.astype(str).str.contains(r"(?:Z|[+-]\d\d:?\d\d)$").all():
        raise ValueError("timestamp must include Z or an offset such as +09:00")
    return pd.to_datetime(series, utc=True, format="mixed", errors="raise")


def calendar(start, end, override=None):
    """An explicit venue calendar supersedes the bundled US holiday approximation."""
    start, end = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    if override is None:
        if start.year < 2026 or end.year > 2028:
            raise ValueError("Provide calendar.csv outside 2026–28")
        days = pd.bdate_range(start, end)
        days = days[~days.strftime("%Y-%m-%d").isin(HOLDS)]
        times = (days - pd.Timedelta(hours=4)).tz_localize(ET).tz_convert("UTC")
        cal = pd.DataFrame({"trade_date": days, "open_at": times})
    else:
        cal = override[["trade_date", "open_at"]].copy()
        cal["trade_date"] = pd.to_datetime(cal.trade_date, format="%Y-%m-%d")
        cal["open_at"] = aware(cal.open_at)
        if not (
            cal.open_at.dt.tz_convert(ET).dt.tz_localize(None).dt.normalize()
            + pd.Timedelta(days=1)
            == cal.trade_date
        ).all():
            raise ValueError(
                "night session must be the evening before trade_date in New York"
            )
    if (
        cal.empty
        or not cal.trade_date.is_monotonic_increasing
        or cal.trade_date.duplicated().any()
    ):
        raise ValueError("provide one row per trading day in order")
    cal["reopen"] = cal.trade_date.diff().dt.days.gt(1)
    cal["cutoff_at"] = cal.open_at - pd.Timedelta(minutes=5)
    cal["session"] = np.arange(len(cal))
    return cal


def validate_bars(bars):
    required = ["ticker", "timestamp", "open", "high", "low", "close", "volume"]
    if set(required) - set(bars):
        raise ValueError("bars.csv needs " + ",".join(required))
    bars = bars[required].copy()
    if bars.ticker.isna().any():
        raise ValueError("empty ticker")
    bars["ticker"] = bars.ticker.str.strip().str.upper()
    if not bars.ticker.str.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}").all():
        raise ValueError("ticker")
    bars["timestamp"] = aware(bars.timestamp)
    if (
        not bars.timestamp.dt.floor("min").equals(bars.timestamp)
        or bars.duplicated(["ticker", "timestamp"]).any()
    ):
        raise ValueError("duplicate or unaligned minute")
    for c in required[2:]:
        bars[c] = pd.to_numeric(bars[c])
    if (
        not np.isfinite(bars[required[2:]].values).all()
        or (bars.low <= 0).any()
        or (bars.volume < 0).any()
        or (bars.low > bars[["open", "close"]].min(axis=1)).any()
        or (bars.high < bars[["open", "close"]].max(axis=1)).any()
    ):
        raise ValueError("invalid OHLCV")
    return bars.sort_values(["ticker", "timestamp"])


def frame(path, name):
    f = path / (name + ".csv")
    return pd.read_csv(f, dtype={"ticker": str}) if f.exists() else None


def timed(df, key):
    if df is None:
        return pd.DataFrame()
    df = df.copy()
    df[key] = aware(df[key])
    df["ticker"] = df.ticker.str.upper().str.strip()
    return df.sort_values(key)


def paths(cal, bars, symbols, asof):
    samples = []
    for symbol in symbols:
        indexed = bars[bars.ticker == symbol].set_index("timestamp")
        for day in cal[cal.reopen].itertuples():
            idx = pd.date_range(day.open_at, periods=15, freq="min")
            b = indexed.reindex(idx)
            completed = idx + pd.Timedelta(minutes=1) <= asof
            ok = (b.volume > 0) & completed
            first = b.open.iloc[0] if ok.iloc[0] else np.nan
            curve = b.close.where(ok) / first - 1
            if asof < day.open_at + pd.Timedelta(minutes=15):
                status = "AWAITING" if asof < day.open_at else "TRACKING"
            else:
                status = "COMPLETE" if ok.all() else "INCOMPLETE"
            samples.append(
                dict(
                    session=day.session,
                    ticker=symbol,
                    status=status,
                    first_open=first,
                    bars_seen=int(ok.sum()),
                    **dict(zip(TARGET, curve)),
                )
            )
    return pd.DataFrame(
        samples,
        columns=["session", "ticker", "status", "first_open", "bars_seen", *TARGET],
    )


def score_history(events):
    if events is None:
        return None
    ev = timed(events, "available_at")
    if "scored_at" in ev:
        ev["ready_at"] = pd.concat([ev.available_at, aware(ev.scored_at)], axis=1).max(
            axis=1
        )
    else:
        ev["ready_at"] = ev.available_at
    if (
        ev.event_id.isna().any()
        or ev.duplicated(["ticker", "event_id", "factor_id"]).any()
    ):
        raise ValueError("missing or duplicate event_id")
    ev["factor_value"] = pd.to_numeric(ev.factor_value, errors="raise")
    valid = (
        (
            (ev.state == "SCORED")
            & ev.factor_id.isin(SEM)
            & ev.factor_value.between(-1, 1)
        )
        | (
            (ev.state == "CALCULATED")
            & ev.factor_id.isin(DER)
            & np.isfinite(ev.factor_value)
        )
        | ((ev.state == "REVIEW") & ev.factor_value.isna())
    )
    if not valid.all():
        raise ValueError("invalid factor state, id or value")
    return ev.sort_values(["available_at", "ready_at", "event_id"])


def daily_panel(cal, symbols, events=None, prices=None, financials=None, coverage=None):
    """One point-in-time feature row per symbol x exchange trading date, including ordinary days."""
    ev = score_history(events)
    fin = timed(financials, "available_at")
    prices = timed(prices, "available_at")
    if coverage is not None:
        if coverage.duplicated(["ticker", "trade_date"]).any():
            raise ValueError("duplicate coverage")
        cover = coverage.set_index(["ticker", "trade_date"]).complete.to_dict()
    else:
        cover = {}
    if not prices.empty:
        prices["date"] = pd.to_datetime(prices.date)
        if prices.duplicated(["ticker", "date"]).any():
            raise ValueError("duplicate daily price")
    parts = []
    for sym in symbols:
        rows = cal.copy()
        rows["ticker"] = sym
        if not prices.empty:
            market = prices.loc[prices.ticker == sym].sort_values("date")
            if not market.empty:
                if not market.available_at.is_monotonic_increasing:
                    raise ValueError("daily bars out of order")
                if not (
                    market.available_at.dt.tz_convert(ET).dt.date >= market.date.dt.date
                ).all():
                    raise ValueError("daily price available before price date")
                allowed = [
                    c
                    for c in market
                    if c not in FIN_FIELDS
                    and c
                    not in {
                        "ticker",
                        "session",
                        "cutoff_at",
                        "trade_date",
                        "open_at",
                        "reopen",
                    }
                ]
                rows = pd.merge_asof(
                    rows,
                    market[allowed],
                    left_on="cutoff_at",
                    right_on="available_at",
                    direction="backward",
                )
                fresh = rows.date.eq(cal.trade_date.shift(1))
                rows.loc[
                    ~fresh, [c for c in allowed if c not in {"date", "available_at"}]
                ] = np.nan
                rows = rows.drop(columns=["available_at", "date"])
        if not fin.empty:
            fs = fin[fin.ticker == sym]
            if fs.available_at.duplicated().any():
                raise ValueError("duplicate financial version")
            if not fs.empty:
                rows = pd.merge_asof(
                    rows,
                    fs[["available_at", *sorted(FIN_FIELDS.intersection(fs))]],
                    left_on="cutoff_at",
                    right_on="available_at",
                    direction="backward",
                ).drop(columns="available_at")
        numeric = factors(rows.assign(date=rows.trade_date))
        rows = pd.concat([rows[[*cal.columns, "ticker"]], numeric], axis=1)
        if ev is not None:
            selected = ev[ev.ticker == sym]
            out = []
            last_cutoff = None
            for day in cal.itertuples():
                # A score exists only once both the event and computation are available.
                known = selected[selected.ready_at <= day.cutoff_at]
                item = {}
                complete = cover.get((sym, str(day.trade_date.date())), False) in (
                    True,
                    1,
                    "true",
                    "True",
                )
                item["news_complete"] = bool(complete)
                interval_start = (
                    last_cutoff
                    if last_cutoff is not None
                    else day.cutoff_at - pd.Timedelta(hours=24)
                )
                last_cutoff = day.cutoff_at
                item["event_count"] = (
                    int(
                        known.loc[known.ready_at > interval_start, "event_id"].nunique()
                    )
                    if complete
                    else None
                )
                for fid, group in known.groupby("factor_id"):
                    if not complete or group.iloc[-1].state == "REVIEW":
                        continue
                    group = group[group.state != "REVIEW"]
                    if fid in SEM:
                        age = (
                            day.cutoff_at - group.available_at
                        ).dt.total_seconds().to_numpy() / 3600
                        for h in HALVES:
                            item[f"{fid}_h{h}"] = float(
                                group.factor_value.to_numpy() @ np.exp2(-age / h)
                            )
                    elif group.ready_at.iloc[-1] > interval_start:
                        item[fid] = float(group.factor_value.iloc[-1])
                if complete:
                    pending = set(
                        known.drop_duplicates("factor_id", keep="last")
                        .query("state=='REVIEW'")
                        .factor_id
                    )
                    for fid in SEM:
                        for h in HALVES:
                            if fid not in pending:
                                item.setdefault(f"{fid}_h{h}", 0.0)
                out.append(item)
            rows = pd.concat([rows, pd.DataFrame(out)], axis=1)
            for fid in SEM:
                k = fid + "_h72"
                rows[fid] = rows[k] if k in rows else np.nan
        parts.append(rows)
    panel = (
        pd.concat(parts, ignore_index=True)
        .sort_values(["session", "ticker"])
        .reset_index(drop=True)
    )
    for f in SEM + DER:
        if f not in panel:
            panel[f] = np.nan
    return panel
