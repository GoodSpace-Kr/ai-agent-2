"""US overnight reopening study. All bar timestamps are start-labelled and offset-aware."""

from pathlib import Path
import json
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
DELTA_POLICY = "delta-v1"
LIVE_RUN = "live-" + DELTA_POLICY
WINDOW = 60
ET = "America/New_York"
HOLIDAYS = {
    2024: "01-01 01-15 02-19 03-29 05-27 06-19 07-04 09-02 11-28 12-25",
    2025: "01-01 01-09 01-20 02-17 04-18 05-26 06-19 07-04 09-01 11-27 12-25",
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
        if start.year < min(HOLIDAYS) or end.year > 2028:
            raise ValueError("Provide calendar.csv outside 2024–28")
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
    bars = bars[required + (["available_at"] if "available_at" in bars else [])].copy()
    if bars.ticker.isna().any():
        raise ValueError("empty ticker")
    bars["ticker"] = bars.ticker.str.strip().str.upper()
    if not bars.ticker.str.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}").all():
        raise ValueError("ticker")
    bars["timestamp"] = aware(bars.timestamp)
    end = bars.timestamp + pd.Timedelta(minutes=1)
    bars["available_at"] = aware(bars.available_at) if "available_at" in bars else end
    if (bars.available_at < end).any():
        raise ValueError("Bar available before minute close")
    if (
        not bars.timestamp.dt.floor("min").equals(bars.timestamp)
        or bars.duplicated(["ticker", "timestamp", "available_at"]).any()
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
    return bars.sort_values(["ticker", "timestamp", "available_at"])


def frame(path, name):
    f = path / (name + ".csv")
    return (
        pd.read_csv(f, dtype={"ticker": str, "event_id": str}) if f.exists() else None
    )


def timed(df, key):
    if df is None:
        return pd.DataFrame()
    df = df.copy()
    df[key] = aware(df[key])
    df["ticker"] = df.ticker.str.upper().str.strip()
    return df.sort_values(key)


def paths(cal, bars, symbols, asof, versions=None):
    """Report the latest labels, retaining earlier versions for historical training."""
    samples = []
    visible = bars[bars.available_at <= asof]
    for symbol in symbols:
        indexed = (
            visible[visible.ticker == symbol]
            .set_index("timestamp")
            .sort_index(kind="stable")
        )
        for day in cal[cal.reopen].itertuples():
            idx = pd.date_range(day.open_at, periods=15, freq="min")
            end = day.open_at + pd.Timedelta(minutes=15)
            group = indexed.loc[idx[0] : idx[-1]].reset_index()
            # No prediction can train on a session before the 15th minute closes.
            changes = sorted(
                group.loc[group.available_at > end, "available_at"].unique()
            )
            for until in [*changes, None]:
                known = (
                    group[group.available_at < until] if until is not None else group
                )
                b = (
                    known.drop_duplicates("timestamp", keep="last")
                    .set_index("timestamp")
                    .reindex(idx)
                )
                ok = b.volume > 0
                first = b.open.iloc[0] if ok.iloc[0] else np.nan
                curve = b.close.where(ok) / first - 1
                if asof < end:
                    status = "AWAITING" if asof < day.open_at else "TRACKING"
                else:
                    status = "COMPLETE" if ok.all() else "INCOMPLETE"
                row = dict(
                    session=day.session,
                    ticker=symbol,
                    status=status,
                    first_open=first,
                    bars_seen=int(ok.sum()),
                    **dict(zip(TARGET, curve)),
                )
                if until is None:
                    samples.append(row)
                elif versions is not None:
                    versions.setdefault((day.session, symbol), []).append((until, row))
    return pd.DataFrame(
        samples,
        columns=["session", "ticker", "status", "first_open", "bars_seen", *TARGET],
    )


def labels_at(rows, cutoff, versions):
    """Substitute the versions that had not yet been superseded at this cutoff."""
    if not versions:
        return rows
    rows = rows.copy()
    for row in rows.itertuples():
        for until, earlier in versions.get((row.session, row.ticker), ()):
            if cutoff < until:
                for name in ["status", *TARGET]:
                    rows.at[row.Index, name] = earlier[name]
                break
    return rows


def score_history(events, mode="live", delay_minutes=3):
    if (
        mode not in {"live", "backfill"}
        or not isinstance(delay_minutes, int)
        or delay_minutes < 0
    ):
        raise ValueError("Use live or backfill and a nonnegative integer delay")
    if events is None:
        if mode == "backfill":
            raise ValueError("Backfill requires events.csv")
        return None
    required = {
        "ticker",
        "event_id",
        "available_at",
        "scored_at",
        "factor_id",
        "factor_value",
        "state",
    }
    if required - set(events):
        raise ValueError(
            "events.csv requires " + ", ".join(sorted(required - set(events)))
        )
    if mode == "live" and "timeline" in events and not events.timeline.eq("live").all():
        raise ValueError("Only live events can enter a live study")
    ev = timed(events, "available_at")
    if not ev.ticker.str.fullmatch(r"[A-Z][A-Z0-9.-]{0,15}", na=False).all():
        raise ValueError("Invalid event ticker")
    ev["scored_at"] = aware(ev.scored_at)
    if mode == "backfill":
        if "published_at" not in ev or ev.published_at.isna().any() or ev.empty:
            raise ValueError("Backfill requires published_at on every event")
        ev["published_at"] = aware(ev.published_at)
        if (ev.published_at > ev.available_at).any():
            raise ValueError("published_at must not be later than available_at")
        ev["timeline"] = "backfill"
        ev["ready_at"] = ev.published_at + pd.Timedelta(minutes=delay_minutes)
    else:
        ev["ready_at"] = pd.concat([ev.available_at, ev.scored_at], axis=1).max(axis=1)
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
        | (
            (ev.state == "REVIEW")
            & ev.factor_id.isin(SEM + DER)
            & ev.factor_value.isna()
        )
    )
    if not valid.all():
        raise ValueError("invalid factor state, id or value")
    return ev.sort_values(["ready_at", "event_id"])


def apply_deltas(ev, mode):
    """Substitute signed, verified state changes only after validating raw scores."""
    ev = ev.copy()
    mask = ev.state.eq("SCORED")
    if not mask.any():
        return ev
    selected = ev.loc[mask]
    delta = pd.to_numeric(selected.delta_score, errors="raise")
    label = selected.classification
    valid = (
        (label.eq("NEW") & delta.eq(selected.factor_value))
        | (label.isin(["UPDATE", "REVERSAL"]) & delta.between(-2, 2))
        | (label.isin(["REPEAT", "STALE"]) & delta.eq(0))
        | (label.eq("UNRESOLVED") & delta.isna())
    )
    if not valid.all():
        raise ValueError("Missing or invalid production delta")
    if mode == "live":
        decided = aware(selected.novelty_ready_at)
        ev.loc[mask, "ready_at"] = pd.concat([selected.ready_at, decided], axis=1).max(
            axis=1
        )
    ev["raw_score"] = ev.factor_value
    ev["factor_value"] = ev.factor_value.astype(float)
    ev.loc[mask, "factor_value"] = delta
    ev.loc[mask & ev.classification.eq("UNRESOLVED"), "state"] = "UNRESOLVED"
    return ev.sort_values(["ready_at", "event_id"])


def news_rows(cal, sym, selected, cover, mode, *, observed_only=False):
    """Consume each event once, carrying decayed sums across uncovered days."""
    history = iter(selected.itertuples())
    event = next(history, None)
    latest, totals, unresolved = {}, {}, set()
    previous = None
    halves = np.array(HALVES)
    for day in cal.itertuples():
        cutoff = day.cutoff_at
        start = previous if previous is not None else cutoff - pd.Timedelta(hours=24)
        if previous is not None:
            decay = np.exp2(-((cutoff - previous).total_seconds() / 3600) / halves)
            for values in totals.values():
                values *= decay
        previous = cutoff
        ids = set()
        while event is not None and event.ready_at <= cutoff:
            base = event.published_at if mode == "backfill" else event.available_at
            fid = event.factor_id
            if event.ready_at > start:
                ids.add(event.event_id)
            if event.state == "UNRESOLVED":
                # Preserve previously confirmed state. An unknown first event is not neutral.
                unresolved.add(fid)
                event = next(history, None)
                continue
            # Late live scores do not supersede a more recent article.
            key = (base, event.ready_at, event.event_id)
            if fid not in latest or key > latest[fid][0]:
                latest[fid] = (key, event)
            if event.state == "SCORED":
                age = (cutoff - base).total_seconds() / 3600
                if fid not in totals:
                    totals[fid] = np.zeros(len(halves))
                totals[fid] += event.factor_value * np.exp2(-age / halves)
            event = next(history, None)

        if cover is None:
            complete = mode == "backfill" and bool(latest)
        else:
            complete = cover.get((sym, str(day.trade_date.date()))) in (
                True,
                1,
                "true",
                "True",
            )
        item = dict(
            news_complete=bool(complete), event_count=len(ids) if complete else None
        )
        # An article preview has no full-day coverage guarantee. Leave unseen
        # factors missing rather than assuming that no news means a zero score.
        if complete or observed_only:
            for fid in SEM:
                if (observed_only or fid in unresolved) and fid not in totals:
                    continue
                if fid in latest and latest[fid][1].state == "REVIEW":
                    continue
                for i, h in enumerate(HALVES):
                    item[f"{fid}_h{h}"] = totals[fid][i] if fid in totals else 0.0
            for fid in DER:
                if fid in latest:
                    row = latest[fid][1]
                    if row.state == "CALCULATED" and row.ready_at > start:
                        item[fid] = row.factor_value
        yield item


def daily_panel(
    cal,
    symbols,
    events=None,
    prices=None,
    financials=None,
    coverage=None,
    *,
    mode="live",
    delay_minutes=3,
):
    ev = score_history(events, mode, delay_minutes)
    return build_panel(cal, symbols, ev, prices, financials, coverage, mode)


def price_factors(rows, market):
    """Align by prior trading date. Rebuild rolling history only when late data arrives."""
    base = rows.assign(date=rows.trade_date)
    if market.empty:
        return factors(base)
    if (market.available_at.dt.tz_convert(ET).dt.date < market.date.dt.date).any():
        raise ValueError("daily price available before price date")
    # position i takes the prices for exchange date i-1. A late update to i
    # can affect subsequent rolling windows but cannot change the saved row i.
    positions = pd.Series(np.arange(len(rows)), index=rows.trade_date.shift(1))
    market = market[market.date.isin(positions.index)].copy()
    market["position"] = market.date.map(positions)
    market["arrival"] = rows.cutoff_at.searchsorted(market.available_at)
    values = [
        c
        for c in market
        if c not in FIN_FIELDS
        and c not in base
        and c not in {"position", "arrival", "available_at"}
    ]
    if market.empty or not values:
        return factors(base)
    late = market[market.arrival > market.position]
    breaks = sorted({0, len(rows), *late.arrival})
    parts = []
    for start, end in zip(breaks, breaks[1:]):
        valid = market[market.arrival <= market.position.clip(lower=start)]
        snapshot = valid.drop_duplicates("position", keep="last").set_index("position")
        data = base.iloc[:end].join(snapshot[values])
        parts.append(factors(data).iloc[start:end])
    return pd.concat(parts)


def build_panel(cal, symbols, ev, prices, financials, coverage, mode):
    """One point-in-time feature row per symbol x exchange trading date, including ordinary days."""
    fin = timed(financials, "available_at")
    prices = timed(prices, "available_at")
    if coverage is not None:
        if coverage.duplicated(["ticker", "trade_date"]).any():
            raise ValueError("duplicate coverage")
        cover = coverage.set_index(["ticker", "trade_date"]).complete.to_dict()
    else:
        cover = None
    if not prices.empty:
        prices["date"] = pd.to_datetime(prices.date)
        if prices.duplicated(["ticker", "date", "available_at"]).any():
            raise ValueError("duplicate daily price")
    parts = []
    for sym in symbols:
        rows = cal.copy()
        rows["ticker"] = sym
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
        market = prices[prices.ticker == sym] if not prices.empty else prices
        numeric = price_factors(rows, market)
        rows = pd.concat([rows[[*cal.columns, "ticker"]], numeric], axis=1)
        if ev is not None:
            selected = ev[ev.ticker == sym]
            out = list(news_rows(cal, sym, selected, cover, mode))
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
