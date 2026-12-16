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
            self.assertEqual(
                stats["features"], [f"F{i:02d}" for i in range(1, 81)] + feat
            )
            # With only minute bars the other candidates remain unobserved.
            trained = pd.read_csv(path / "out/weights.csv")
            self.assertEqual(set(trained.factor_id), set(feat))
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


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.cal = calendar("2025-01-02", "2025-01-10")
        self.events = pd.DataFrame(
            {
                "ticker": "NVDA",
                "event_id": ["a", "b", "c"],
                "published_at": [
                    "2025-01-03T12:00:00Z",
                    "2025-01-04T15:00:00Z",
                    "2025-01-05T18:00:00Z",
                ],
                "available_at": "2026-12-16T01:00:00Z",
                "scored_at": "2026-12-16T01:01:00Z",
                "factor_id": ["F76", "F61", "F79"],
                "factor_value": [0.8, 0.5, -0.3],
                "state": "SCORED",
            }
        )

    def test_weekend_reconstruction_and_live_exclusion(self):
        self.assertNotIn(pd.Timestamp("2025-01-09"), self.cal.trade_date.tolist())
        covered = pd.DataFrame(
            [dict(ticker="NVDA", trade_date="2025-01-06", complete=1)]
        )
        for mode in ("live", "backfill"):
            panel = daily_panel(
                self.cal, ["NVDA"], self.events, coverage=covered, mode=mode
            )
            monday = panel.set_index("trade_date").loc["2025-01-06"]
            self.assertEqual(monday.event_count, 3 if mode == "backfill" else 0)
            for e in self.events.itertuples():
                hours = (
                    monday.cutoff_at - pd.Timestamp(e.published_at)
                ).total_seconds() / 3600
                expected = (
                    e.factor_value * 2 ** (-hours / 72) if mode == "backfill" else 0
                )
                self.assertAlmostEqual(monday[e.factor_id], expected)
            self.assertTrue(pd.isna(panel.F61.iloc[-1]))

    def test_delay_cutoff_and_review(self):
        at = self.cal.cutoff_at.iloc[2]
        events = self.events.assign(
            published_at=[at - pd.Timedelta(seconds=s) for s in [180, 179, 181]],
            factor_id=["F76", "F61", "F80"],
            state=["SCORED", "SCORED", "CALCULATED"],
        )

        def panel(delay):
            return daily_panel(
                self.cal, ["NVDA"], events, mode="backfill", delay_minutes=delay
            )

        d = panel(3)
        self.assertEqual(d.event_count.iloc[2], 2)
        self.assertGreater(d.F76.iloc[2], 0)
        self.assertEqual(d.F61.iloc[2], 0)
        self.assertGreater(d.F61.iloc[3], 0)
        self.assertEqual(d.F80.iloc[2], -0.3)
        self.assertTrue(pd.isna(d.F80.iloc[3]))
        self.assertEqual(panel(0).event_count.iloc[2], 3)
        self.assertTrue(pd.isna(panel(4).F76.iloc[2]))
        events.loc[0, ["state", "factor_value"]] = ["REVIEW", np.nan]
        self.assertTrue(pd.isna(panel(3).F76.iloc[2]))

    def test_bad_input(self):
        for bad in [
            self.events.drop(columns="published_at"),
            self.events.drop(columns="scored_at"),
            self.events.assign(published_at="2025-01-03 12:00:00"),
            self.events.assign(scored_at=None),
        ]:
            with self.assertRaises(ValueError):
                daily_panel(self.cal, ["NVDA"], bad, mode="backfill")
        with self.assertRaises(ValueError):
            daily_panel(
                self.cal, ["NVDA"], self.events, mode="backfill", delay_minutes=-1
            )
        with self.assertRaises(ValueError):
            daily_panel(self.cal, ["NVDA"], self.events.assign(timeline="backfill"))

    def test_news_only_then_backtest(self):
        with TemporaryDirectory() as folder:
            src = Path(folder)
            out = src / "out"
            self.events.to_csv(src / "events.csv", index=False)
            stats = study(src, out, pd.Timestamp("2025-01-06T01:00Z"), mode="backfill")
            self.assertTrue(stats["factors_only"])
            self.assertEqual(stats["delay_minutes"], 3)
            audit = pd.read_csv(out / "event_timing.csv")
            self.assertEqual(
                pd.Timestamp(audit.ready_at[0]), pd.Timestamp("2025-01-03T12:03Z")
            )
            self.assertEqual(
                pd.Timestamp(audit.scored_at[0]), pd.Timestamp("2026-12-16T01:01Z")
            )
            self.assertEqual(
                pd.read_csv(out / "daily_factors.csv").event_count.iloc[-1], 3
            )
            bars = pd.read_csv(DATA / "bars.csv")
            bars.to_csv(src / "bars.csv", index=False)
            (src / "prices.csv").write_bytes((DATA / "prices.csv").read_bytes())
            ev = pd.read_csv(DATA / "events.csv")
            ev["published_at"] = ev.available_at
            ev["available_at"] = ev["scored_at"] = "2026-12-16T01:01:00Z"
            ev.to_csv(src / "events.csv", index=False)
            stats = study(src, out, pd.Timestamp("2026-12-15T22:00Z"), mode="backfill")
            self.assertGreater(stats["test_rows"], 0)
            self.assertEqual(stats["mode"], "backfill")
            trained = set(pd.read_csv(out / "weights.csv").factor_id)
            self.assertTrue({"F03", "F20", "F76"} <= trained)
            self.assertNotIn("F46", trained)  # No financials in this run.


class MarketRevisionTests(unittest.TestCase):
    def test_revised_daily_price_only_changes_later_windows(self):
        cal = calendar("2025-01-02", "2025-01-08")
        prices = pd.DataFrame(
            [
                dict(
                    ticker="NVDA",
                    date="2025-01-02",
                    available_at="2025-01-02T21:00:00Z",
                    close=100,
                ),
                dict(
                    ticker="NVDA",
                    date="2025-01-03",
                    available_at="2025-01-03T21:00:00Z",
                    close=110,
                ),
                dict(
                    ticker="NVDA",
                    date="2025-01-06",
                    available_at="2025-01-06T21:00:00Z",
                    close=132,
                ),
                dict(
                    ticker="NVDA",
                    date="2025-01-03",
                    available_at="2025-01-06T23:00:00Z",
                    close=120,
                ),
            ]
        )
        fin = pd.DataFrame(
            [
                dict(
                    ticker="NVDA",
                    available_at="2025-01-03T21:00:00Z",
                    revenue=100,
                    operating_profit=10,
                ),
                dict(
                    ticker="NVDA",
                    available_at="2025-01-06T23:00:00Z",
                    revenue=100,
                    operating_profit=20,
                ),
            ]
        )
        panel = daily_panel(cal, ["NVDA"], prices=prices, financials=fin).set_index(
            "trade_date"
        )
        self.assertAlmostEqual(panel.loc["2025-01-06", "F01"], 0.10)
        self.assertAlmostEqual(panel.loc["2025-01-07", "F01"], 0.10)
        self.assertAlmostEqual(panel.loc["2025-01-06", "F48"], 0.10)
        self.assertAlmostEqual(panel.loc["2025-01-07", "F48"], 0.20)

    def test_late_minute_versions_are_hidden_from_earlier_predictions(self):
        raw = pd.read_csv(DATA / "bars.csv")
        raw["available_at"] = pd.to_datetime(raw.timestamp, utc=True) + pd.Timedelta(
            minutes=1
        )
        initial = raw[
            (raw.ticker == "SIM1") & (raw.timestamp.str.startswith("2026-11-23"))
        ]
        self.assertEqual(len(initial), 15)
        correction = initial.tail(1).copy()
        correction["close"] *= 1.5
        correction["high"] = correction.close
        correction["available_at"] = pd.Timestamp("2026-12-02T00:00Z")
        with TemporaryDirectory() as folder:
            src = Path(folder)
            matrices = []
            estimates = []
            for bars in (raw, pd.concat([raw, correction])):
                bars.to_csv(src / "bars.csv", index=False)
                study(src, src / "out", pd.Timestamp("2026-12-15T23:00Z"))
                matrices.append(
                    pd.read_csv(src / "out/training_matrix.csv").set_index(
                        ["trade_date", "ticker"]
                    )
                )
                estimates.append(
                    pd.read_csv(src / "out/predictions.csv").set_index(
                        ["trade_date", "ticker"]
                    )
                )
            key = ("2026-11-30", "SIM1")
            self.assertAlmostEqual(
                matrices[0].loc[key, "prev_15m"], matrices[1].loc[key, "prev_15m"]
            )
            self.assertAlmostEqual(
                estimates[0].loc[key, "expected_return"],
                estimates[1].loc[key, "expected_return"],
            )
            self.assertNotAlmostEqual(
                estimates[0].loc[("2026-12-07", "SIM1"), "expected_return"],
                estimates[1].loc[("2026-12-07", "SIM1"), "expected_return"],
            )
