"""Provisional 15-minute return for each ticker in a Live article."""

import logging
import math

import pandas as pd

from app import database
from app.catalog import ROOT
from research.factors import factors
from research.overnight import (
    DELTA_POLICY,
    LIVE_RUN,
    apply_deltas,
    ET,
    FIN_FIELDS,
    calendar,
    frame,
    news_rows,
    paths,
    score_history,
    validate_bars,
)

logger = logging.getLogger(__name__)

# Use one complete Ridge fold. Never mix dates, runs, synthetic or Live weights.
WEIGHTS = f"""
WITH chosen AS (
    SELECT w.run_id, w.trade_date
    FROM agent2.factor_weights w JOIN agent2.research_runs r USING (run_id)
    WHERE w.model='ridge' AND w.trade_date <= %s
      AND r.summary->>'mode'='backfill' AND r.summary->>'synthetic'='false'
      AND r.summary->>'score_policy'='{DELTA_POLICY}'
      AND NOT (r.summary ? 'novelty_variant')
      AND (r.summary->>'test_rows')::int > 0
      AND (r.summary->>'asof')::timestamptz <= %s AND r.recorded_at <= %s
    ORDER BY w.trade_date DESC, r.recorded_at DESC, w.run_id DESC LIMIT 1
)
SELECT w.run_id, w.trade_date, w.factor_id, w.coefficient, w.details
FROM chosen JOIN agent2.factor_weights w USING (run_id, trade_date)
WHERE w.model='ridge' ORDER BY w.factor_id
"""

# Read committed scores directly from the original Live results.
HISTORY = f"""
SELECT m->>'ticker', e->>'eventId', a.result->>'availableAt',
       coalesce(a.result->>'scoredAt', to_jsonb(a.stored_at) #>> '{{}}'),
       m->>'factor_id', m->>'status', m->>'value',
       d.classification, f.delta_score, to_jsonb(d.decided_at) #>> '{{}}'
FROM agent2.articles a
CROSS JOIN LATERAL jsonb_array_elements(a.result->'events') e
CROSS JOIN LATERAL jsonb_array_elements(e->'mappings') m
LEFT JOIN agent2.novelty_decisions d ON d.run_id='{LIVE_RUN}'
   AND d.event_id=e->>'eventId' AND d.ticker=m->>'ticker' AND d.factor_id=m->>'factor_id'
LEFT JOIN agent2.factor_deltas f ON (f.run_id,f.event_id,f.ticker,f.factor_id)
    = (d.run_id,d.event_id,d.ticker,d.factor_id)
WHERE coalesce(a.result->>'timeline','live')='live'
  AND a.result->>'synthetic'='false' AND a.batch_id <> %s
  AND a.stored_at <= %s AND m->>'ticker'=ANY(%s)
"""


def live_scores(conn, article, tickers, now):
    rows = conn.execute(HISTORY, (article["batchId"], now, tickers)).fetchall()
    changes = {
        (d["eventId"], d["ticker"], d["factorId"]): (
            d["classification"],
            d["deltaScore"],
        )
        for d in article.get("factorDeltas", [])
    }
    rows.extend(
        (
            m["ticker"],
            e["eventId"],
            article["availableAt"],
            article["scoredAt"],
            m["factor_id"],
            m["status"],
            m["value"],
            *changes.get((e["eventId"], m["ticker"], m["factor_id"]), (None, None)),
            article["scoredAt"],
        )
        for e in article["events"]
        for m in e["mappings"]
    )
    scores = score_history(
        pd.DataFrame(
            rows,
            columns=[
                "ticker",
                "event_id",
                "available_at",
                "scored_at",
                "factor_id",
                "state",
                "factor_value",
                "classification",
                "delta_score",
                "novelty_ready_at",
            ],
        )
    )
    scores = apply_deltas(scores[scores.ready_at <= now], "live")
    return scores[scores.ready_at <= now]


def market_values(conn, ticker, cal, now):
    """Use the latest known close, financial report and previous complete reopening."""
    dates = cal.trade_date.iloc[:-1]
    prices = conn.execute(
        """
        SELECT DISTINCT ON (date) date, body FROM agent2.daily_prices
        WHERE ticker=%s AND date BETWEEN %s AND %s AND available_at<=%s
        ORDER BY date,available_at DESC
    """,
        (ticker, dates.iloc[0].date(), dates.iloc[-1].date(), now),
    ).fetchall()
    report = conn.execute(
        """
        SELECT body FROM agent2.financials WHERE ticker=%s AND available_at<=%s
        ORDER BY available_at DESC LIMIT 1
    """,
        (ticker, now),
    ).fetchone()
    # Preserve missing trading days inside rolling windows.
    trading_days = set(dates)
    prices = {
        pd.Timestamp(d): body for d, body in prices if pd.Timestamp(d) in trading_days
    }
    last = max(prices, default=None)
    index = dates[dates <= last] if last is not None else dates.tail(1)
    data = pd.DataFrame([prices.get(d, {}) for d in index], index=index.index)
    data["date"] = index
    if report:
        for key in FIN_FIELDS.intersection(report[0]):
            data[key] = report[0][key]
    values = factors(data).iloc[-1].to_dict()
    previous = cal.iloc[:-1].query("reopen").tail(1)
    if not previous.empty:
        start = previous.open_at.iloc[0]
        bars = conn.execute(
            """
            SELECT timestamp, available_at, body FROM agent2.minute_prices
            WHERE ticker=%s AND timestamp >= %s AND timestamp < %s AND available_at<=%s
        """,
            (ticker, start, start + pd.Timedelta(minutes=15), now),
        ).fetchall()
        if bars:
            raw = pd.DataFrame(
                [
                    dict(
                        body,
                        ticker=ticker,
                        timestamp=t.isoformat(),
                        available_at=a.isoformat(),
                    )
                    for t, a, body in bars
                ]
            )
            path = paths(previous, validate_bars(raw), [ticker], now).iloc[0]
            if path.status == "COMPLETE":
                for minute in (5, 10, 15):
                    values[f"prev_{minute}m"] = path[f"r{minute:02d}"]
    return values, last.date().isoformat() if last is not None else None


def predict(weights, values):
    intercept = float(weights[0][4]["intercept"])
    result = intercept
    missing = []
    for _, _, key, coefficient, detail in weights:
        value = values.get(key)
        if pd.isna(value):
            missing.append(key)
            value = float(detail["impute"])
        scale = float(detail["scale"])
        if (
            not math.isfinite(scale)
            or scale <= 0
            or float(detail["intercept"]) != intercept
        ):
            raise ValueError("Invalid Ridge parameters")
        result += coefficient * (value - float(detail["mean"])) / scale
    if not math.isfinite(result):
        raise ValueError("Non-finite prediction")
    return (None if len(missing) == len(weights) else result), missing


def forecast(article):
    tickers = sorted({m["ticker"] for e in article["events"] for m in e["mappings"]})
    response = dict(
        scorePolicy=DELTA_POLICY,
        target="BOATS_15M",
        asOf=article["scoredAt"],
        provisional=True,
    )

    def unavailable(reason):
        return dict(
            response,
            reason=reason,
            predictions=[dict(ticker=t, expectedReturn=None) for t in tickers],
        )

    if not tickers:
        return unavailable("NO_MAPPED_TICKER")
    if article["synthetic"] or article["mode"] != "rag":
        return unavailable("NOT_REAL_NEWS")
    try:
        now = pd.Timestamp(article["scoredAt"])
        if pd.Timestamp(article["availableAt"]) > now:
            return unavailable("NOT_AVAILABLE_YET")
        date = now.tz_convert(ET).tz_localize(None).normalize()
        cal = calendar(
            max(date - pd.Timedelta(days=410), pd.Timestamp("2024-01-01")),
            min(date + pd.Timedelta(days=14), pd.Timestamp("2028-12-31")),
            frame(ROOT / "data/live", "calendar"),
        )
        upcoming = cal[cal.reopen & (cal.cutoff_at >= now)]
        if upcoming.empty:
            return unavailable("NO_UPCOMING_SESSION")
        target = upcoming.iloc[0]
        cal = cal[cal.session <= target.session]
        trade_date = target.trade_date.date()
        response.update(
            tradeDate=str(trade_date),
            openAt=target.open_at.isoformat(),
            cutoffAt=target.cutoff_at.isoformat(),
        )
        with database.connection() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            weights = conn.execute(WEIGHTS, (trade_date, now, now)).fetchall()
            if not weights:
                return unavailable("NO_BACKFILL_WEIGHTS")
            response.update(runId=weights[0][0], weightsDate=str(weights[0][1]))
            scores = live_scores(conn, article, tickers, now)
            predictions = []
            for ticker in tickers:
                values, last = market_values(conn, ticker, cal, now)
                selected = scores[scores.ticker == ticker]
                news = list(
                    news_rows(
                        cal.tail(2), ticker, selected, None, "live", observed_only=True
                    )
                )[-1]
                values.update(
                    {k[:-4]: v for k, v in news.items() if k.endswith("_h72")}
                )
                values.update(
                    {
                        k: v
                        for k, v in news.items()
                        if k.startswith("F") and "_" not in k
                    }
                )
                expected, missing = predict(weights, values)
                predictions.append(
                    dict(
                        ticker=ticker,
                        expectedReturn=expected,
                        imputedFactors=missing,
                        priceDate=last,
                        reason="NO_INPUTS" if expected is None else None,
                    )
                )
        return dict(response, predictions=predictions)
    except (RuntimeError, ValueError, TypeError, KeyError, ArithmeticError, OSError):
        logger.exception("Live forecast unavailable for batch %s", article["batchId"])
        return unavailable("FORECAST_UNAVAILABLE")
