import unittest
import json
from pathlib import Path
import numpy as np
import pandas as pd
from research.factors import factors
from research.legacy_daily import join_news


class ResearchTests(unittest.TestCase):
    def test_58(self):
        x = np.arange(1.0, 300.0)
        src = pd.DataFrame(dict(date=x, close=x, high=x + 1, low=x - 1, volume=x * 10))
        r = factors(src)
        defs = json.loads(Path("data/factor_definitions.json").read_text())["factors"]
        self.assertEqual(
            set(r), {f["factor_id"] for f in defs if f["route"] == "numeric"}
        )
        self.assertTrue(r["F31"].isna().all())
        self.assertEqual(r["F20"].iloc[-1], 100)
        self.assertTrue(np.isnan(r["F04"].iloc[59]))
        self.assertFalse(np.isinf(r.to_numpy()).any())
        src.loc[200:, "close"] = 99
        pd.testing.assert_frame_equal(r.iloc[:200], factors(src).iloc[:200])

    def test_asof(self):
        panel = pd.DataFrame(
            dict(
                symbol=["NVDA"] * 2,
                date=["2026-04-01", "2026-04-02"],
                cutoff_utc=["2026-04-01T20:00:00Z", "2026-04-02T20:00:00Z"],
            )
        )
        events = pd.DataFrame(
            [
                dict(
                    ticker="NVDA",
                    state="CALCULATED",
                    factor_id="F80",
                    available_at="2026-04-01T20:01:00Z",
                    factor_value=1 / 3,
                )
            ]
        )
        x = join_news(panel, events)
        self.assertTrue(pd.isna(x.iloc[0].F80))
        self.assertAlmostEqual(x.iloc[1].F80, 1 / 3)
        scores = events.assign(state="SCORED", factor_id="F76", factor_value=-0.42)
        mixed = join_news(
            panel,
            pd.concat(
                [events, scores, scores.assign(state="REVIEW", factor_value=np.nan)]
            ),
        )
        self.assertTrue(pd.isna(mixed.iloc[0].F76))
        self.assertAlmostEqual(mixed.iloc[1].F76, -0.42)
        for invalid in [
            scores.assign(factor_value=1.01),
            scores.assign(factor_id="F80"),
        ]:
            with self.assertRaises(ValueError):
                join_news(panel, invalid)
        with self.assertRaises(ValueError):
            join_news(panel.assign(symbol="000100"), events)
