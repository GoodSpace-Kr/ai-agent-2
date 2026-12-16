"""Deterministic synthetic fixtures. Never backfill a live project with these."""

import numpy as np
import pandas as pd
from pathlib import Path
from research.overnight import calendar, ET


def generate(out, backfill=False):
    out = Path(out)
    if out.exists() and any(out.iterdir()) and not (out / "SYNTHETIC").exists():
        raise ValueError("Use an empty demo directory")
    out.mkdir(parents=True, exist_ok=True)
    (out / "SYNTHETIC").write_text("Mock prices, companies and events. No market data.")
    cal = calendar("2025-01-01" if backfill else "2026-01-01", "2026-12-15")
    rng = np.random.default_rng(125)
    prices = []
    bars = []
    events = []
    financials = []
    coverage = []
    for n, sym in enumerate(["SIM1", "SIM2", "SIM3", "SIM4"]):
        price = 100.0 + n * 12
        for d in cal.itertuples():
            day = d.trade_date.date()
            stamp = pd.Timestamp(day, tz=ET) + pd.Timedelta(hours=16, minutes=5)
            old = price
            price *= np.exp(rng.normal(0, 0.015))
            prices.append(
                dict(
                    date=day,
                    ticker=sym,
                    available_at=stamp,
                    close=price,
                    high=max(old, price) * 1.01,
                    low=min(old, price) * 0.99,
                    volume=rng.integers(1e5, 1e6),
                )
            )
            if d.session % 63 == 0:
                financials.append(
                    dict(
                        ticker=sym,
                        available_at=stamp,
                        revenue=100 + n + d.session / 10,
                        revenue_yoy_base=92 + n * 2,
                        operating_profit=18 + (n % 3) + d.session / 70,
                    )
                )
            coverage.append(dict(trade_date=day, ticker=sym, complete=1))
            strength = 0.0
            for f in ["F61", "F76", "F79"]:
                if rng.random() < 0.53:
                    v = rng.uniform(-1, 1)
                    if f == "F76":
                        strength = v
                    ts = d.cutoff_at - pd.Timedelta(hours=float(rng.uniform(0.25, 19)))
                    events.append(
                        dict(
                            ticker=sym,
                            event_id=f"{sym}-{day}-{f}",
                            available_at=ts,
                            scored_at=ts + pd.Timedelta(seconds=5),
                            factor_id=f,
                            factor_value=v,
                            state="SCORED",
                        )
                    )
            if not d.reopen:
                continue
            p = old * np.exp(rng.normal(0, 0.012))
            for m in range(15):
                q = p * np.exp(rng.normal(0.00035 * strength, 0.0016))
                bars.append(
                    dict(
                        ticker=sym,
                        timestamp=d.open_at.tz_convert("Asia/Seoul")
                        + pd.Timedelta(minutes=m),
                        open=p,
                        high=max(p, q) * 1.0003,
                        low=min(p, q) * 0.9997,
                        close=q,
                        volume=rng.integers(1, 15000),
                    )
                )
                p = q
    if backfill:
        for event in events:
            event.update(
                published_at=event["available_at"],
                available_at="2026-12-16T00:00:00Z",
                scored_at="2026-12-16T00:01:00Z",
                timeline="backfill",
            )
    for name, data in dict(
        bars=bars,
        financials=financials,
        coverage=coverage,
        events=events,
        prices=prices,
    ).items():
        pd.DataFrame(data).to_csv(out / (name + ".csv"), index=False)
    cal[["trade_date", "open_at"]].to_csv(out / "calendar.csv", index=False)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--backfill", action="store_true")
    if parser.parse_args().backfill:
        generate("results/backfill_demo/input", backfill=True)
    else:
        generate("data/reopen_demo")
