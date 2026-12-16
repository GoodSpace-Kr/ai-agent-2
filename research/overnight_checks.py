from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import pandas as pd
import numpy as np
from research.overnight import calendar, paths, daily_panel, validate_bars, ROOT
from research.run import study
from research.study import evaluate

DATA = ROOT / "data/reopen_demo"


class NightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cal = calendar("2026-01-01", "2026-12-15")
        cls.raw = pd.read_csv(DATA / "bars.csv")
        cls.bars = validate_bars(cls.raw)
        cls.asof = pd.Timestamp("2026-12-15T22:00Z")

    def test_dst_and_holiday(self):
        t = self.cal.set_index("trade_date")
        self.assertEqual(
            t.loc["2026-12-14", "open_at"].tz_convert("Asia/Seoul").hour, 10
        )
        self.assertEqual(
            t.loc["2026-03-09", "open_at"].tz_convert("Asia/Seoul").hour, 9
        )
        self.assertNotIn(pd.Timestamp("2026-09-07"), t.index)
        self.assertTrue(t.loc["2026-09-08", "reopen"])
        self.assertFalse(t.loc["2026-09-09", "reopen"])

    def test_missing_and_no_fill(self):
        b = self.bars.iloc[:15].copy()
        c = self.cal.head(4)
        x = paths(c, b, ["SIM1"], self.asof).iloc[0]
        self.assertAlmostEqual(x.r15, b.iloc[14].close / b.iloc[0].open - 1)
        y = paths(c, b.drop(index=b.index[4]), ["SIM1"], self.asof).iloc[0]
        self.assertEqual(y.status, "INCOMPLETE")
        self.assertTrue(np.isnan(y.r05))
        z = paths(c, b, ["SIM1"], b.iloc[3].timestamp).iloc[0]
        self.assertEqual(z.status, "TRACKING")
        self.assertEqual(z.bars_seen, 3)
        self.assertTrue(np.isnan(z.r04))

    def test_bad_bars(self):
        for bad in [
            pd.concat([self.raw.head(2)] * 2),
            self.raw.head(1).assign(timestamp="2026-01-05 10:00"),
            self.raw.head(1).assign(high=-1),
        ]:
            with self.assertRaises(ValueError):
                validate_bars(bad)

    def test_decay_coverage_and_publication(self):
        c = self.cal.head(4)
        at = c.cutoff_at.iloc[1]
        ev = pd.DataFrame(
            [
                dict(
                    event_id="a",
                    ticker="SIM1",
                    available_at=at - pd.Timedelta(hours=72),
                    scored_at=at,
                    factor_id="F76",
                    factor_value=0.8,
                    state="SCORED",
                ),
                dict(
                    event_id="b",
                    ticker="SIM1",
                    available_at=at,
                    scored_at=at + pd.Timedelta(seconds=1),
                    factor_id="F76",
                    factor_value=0.9,
                    state="SCORED",
                ),
            ]
        )
        coverage = pd.DataFrame(
            dict(
                ticker="SIM1",
                trade_date=c.trade_date.dt.strftime("%Y-%m-%d"),
                complete=[1, 1, 0, 1],
            )
        )
        fin = pd.DataFrame(
            [
                dict(
                    ticker="SIM1",
                    available_at=at + pd.Timedelta(seconds=1),
                    revenue=5,
                    operating_profit=1,
                )
            ]
        )
        d = daily_panel(c, ["SIM1"], ev, financials=fin, coverage=coverage)
        self.assertEqual(d.F76.iloc[0], 0)
        self.assertAlmostEqual(d.F76.iloc[1], 0.4)
        self.assertTrue(np.isnan(d.F76.iloc[2]))
        self.assertTrue(np.isnan(d.F48.iloc[1]))
        self.assertAlmostEqual(d.F48.iloc[2], 0.2)
        self.assertAlmostEqual(d.F76.iloc[3], 1.3 * 2 ** (-48 / 72))

    def test_csv_only_forward(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            self.raw.to_csv(path / "bars.csv", index=False)
            stats = study(path, path / "out", self.asof)
            self.assertGreater(stats["test_rows"], 0)
            self.assertTrue(stats["synthetic"])
            x = pd.read_csv(
                path / "out/training_matrix.csv",
                parse_dates=["trade_date", "open_at", "cutoff_at"],
            )
            self.assertTrue((x.status == "COMPLETE").all())
            feat = ["prev_5m", "prev_10m", "prev_15m"]
            first = evaluate(x, feat)
            last = x.session.max()
            train = x[(x.session < last) & (x.session >= last - 60)]
            self.assertEqual(first["windows"].iloc[-1].rows, len(train))
            self.assertEqual(first["windows"].iloc[-1].history_sessions, 60)
            x.loc[x.session == last, "r15"] = 3.0
            x.loc[x.session < last - 60, "r15"] = 4.0
            second = evaluate(x, feat)
            np.testing.assert_allclose(
                first["predictions"].expected_return.tail(4),
                second["predictions"].expected_return.tail(4),
            )
            w = (
                first["predictions"]
                .dropna(subset=["expected_return"])
                .set_index(["trade_date", "ticker"])
            )
            effects = (
                first["contributions"]
                .groupby(["trade_date", "ticker"])
                .contribution.sum()
            )
            np.testing.assert_allclose(w.expected_return, w.intercept + effects)

    def test_one_day_no_model(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            self.raw.head(15).to_csv(path / "bars.csv", index=False)
            result = study(path, path / "out", pd.Timestamp("2026-01-05T12:00Z"))
            self.assertEqual(result["test_rows"], 0)
            self.assertEqual(result["complete"], 1)
            self.assertTrue((path / "out/report.html").exists())
