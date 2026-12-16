"""58 numeric candidates. Missing columns and zero denominators remain missing."""

import numpy as np
import pandas as pd


def div(a, b):
    return a / b.replace(0, np.nan)


def change(x, n=1):
    return div(x, x.shift(n)) - 1


def slope(x, n):
    weights = np.arange(n) - (n - 1) / 2
    return div(
        x.rolling(n).apply(lambda v: (v @ weights) / (weights @ weights), raw=True),
        x.rolling(n).mean(),
    )


def factors(g):
    if not g.date.is_monotonic_increasing or g.date.duplicated().any():
        raise ValueError("sort one symbol by unique trading dates")

    def col(k):
        return g[k].astype(float) if k in g else pd.Series(np.nan, index=g.index)

    c, h, l, v = map(col, ["close", "high", "low", "volume"])
    f = {n: change(c, d) for n, d in enumerate([1, 5, 20, 60], 1)}
    f[5] = f[2] - f[2].shift(5)
    for n, d in enumerate([5, 20, 60], 6):
        f[n] = div(c, c.rolling(d).mean()) - 1
    f[9] = div(c.rolling(5).mean(), c.rolling(20).mean()) - 1
    f[10] = slope(c, 20)
    f[11] = f[1].rolling(5).std()
    f[12] = f[1].rolling(20).std()
    f[13] = div(f[11], f[12])
    f[14] = div((h - l).shift(), c.shift())
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(
        axis=1, skipna=False
    )
    f[15] = div(tr.rolling(14).mean(), c)
    for n, d in [(16, 20), (17, 60)]:
        lo = l.rolling(d).min()
        f[n] = div(c - lo, h.rolling(d).max() - lo)
    f[18] = div(c, h.rolling(252).max()) - 1
    f[19] = div(c, l.rolling(252).min()) - 1
    gain = c.diff().clip(lower=0).rolling(14).mean()
    loss = (-c.diff()).clip(lower=0).rolling(14).mean()
    f[20] = 100 * div(gain, gain + loss)
    f[21] = div(v, v.shift().rolling(5).mean())
    f[22] = div(v, v.shift().rolling(20).mean())
    f[23] = change(v)
    f[24] = slope(v, 5)
    f[25] = div(v, col("shares"))
    f[26] = col("trading_value")
    f[27] = f[26].rolling(20).mean()
    bid, ask = col("bid"), col("ask")
    f[28] = div(ask - bid, (ask + bid) / 2)
    f[29] = col("bid_size") + col("ask_size")
    f[30] = div(f[1].abs(), f[26]).rolling(20).mean()
    f[31] = div(col("buy_volume"), v)
    for n, a, b in [
        (32, "buy_volume", "sell_volume"),
        (33, "bid_size", "ask_size"),
        (34, "large_buy", "large_sell"),
    ]:
        f[n] = div(col(a) - col(b), col(a) + col(b))
    f[35] = div(col("short_interest"), v.rolling(20).mean())
    for n, k in [
        (36, "sp500"),
        (37, "nasdaq"),
        (38, "dow"),
        (41, "sector_index"),
        (68, "oil"),
    ]:
        f[n] = change(col(k))
    f[39] = col("vix")
    f[40] = div(col("advancing"), col("universe_size"))
    f[42] = change(col("sector_index"), 5)
    f[43] = f[41] - f[36]
    for n, k, j in [
        (46, "revenue", "revenue_yoy_base"),
        (47, "operating_profit", "profit_yoy_base"),
        (56, "earnings_actual", "earnings_consensus"),
    ]:
        f[n] = div(col(k) - col(j), col(j).abs())
    f[48] = div(col("operating_profit"), col("revenue"))
    f[49] = div(col("debt"), col("equity"))
    f[50] = div(col("income_ttm"), col("avg_equity"))
    f[51] = div(c, col("eps_ttm").where(col("eps_ttm") > 0))
    f[52] = div(c, col("book_value_per_share"))
    f[53] = div(col("market_cap"), col("revenue_ttm"))
    f[54] = div(col("dividend_ttm"), c)
    f[55] = div(f[51], col("sector_per"))
    f[66] = col("policy_rate").diff()
    f[67] = col("treasury10y").diff()
    f[69] = col("inflation_actual") - col("inflation_consensus")
    return pd.DataFrame({f"F{n:02d}": f[n] for n in sorted(f)}).replace(
        [np.inf, -np.inf], np.nan
    )
