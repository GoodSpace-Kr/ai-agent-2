"""Opt-in checks for the isolated A/B/C reopening experiment."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

from research.novelty import compare, decisions, with_deltas, metrics
from research.overnight import ROOT, SEM, calendar, daily_panel
from research.run import study

DATA = ROOT / "data/reopen_demo"


class DeltaTests(unittest.TestCase):
    def setUp(self):
        self.cal = calendar("2026-01-02", "2026-01-06")
        self.cut = self.cal.cutoff_at.iloc[1]
        self.events = pd.DataFrame(
            dict(
                ticker="NVDA",
                timeline="backfill",
                run_id="demo",
                event_id=list("abcdefgh"),
                state=["SCORED"] * 6 + ["REVIEW", "CALCULATED"],
                factor_id=["F76"] * 4 + ["F61", "F79", "F60", "F63"],
                published_at=[
                    self.cut - pd.Timedelta(hours=h) for h in (3, 2, 1, 0.5, 1, 1, 1, 1)
                ],
                available_at=self.cut,
                scored_at=self.cut,
                factor_value=[0.6, 0.6, 0.8, -0.6, 0.7, 0.2, np.nan, 7],
                classification=[
                    "NEW",
                    "REPEAT",
                    "UPDATE",
                    "REVERSAL",
                    "UNRESOLVED",
                    "STALE",
                    None,
                    None,
                ],
                delta_score=[0.6, 0, 0.2, -1.4, np.nan, 0, 42, 42],
                novelty_ready_at=[
                    None,
                    None,
                    None,
                    self.cut + pd.Timedelta(seconds=1),
                    None,
                    None,
                    None,
                    None,
                ],
            )
        )

    def panel(self, events, mode="backfill", delay=3):
        coverage = pd.DataFrame(
            dict(
                ticker="NVDA",
                trade_date=self.cal.trade_date.dt.strftime("%Y-%m-%d"),
                complete=1,
            )
        )
        raw = daily_panel(
            self.cal,
            ["NVDA"],
            events,
            mode=mode,
            coverage=coverage,
            delay_minutes=delay,
        )
        return with_deltas(raw, decisions(events, mode, delay), mode)

    def test_cutoff_range_missing_and_decay(self):
        data = self.panel(self.events)
        day = data.iloc[1]
        expected = 0.6 * 2 ** (-3 / 72) + 0.2 * 2 ** (-1 / 72)
        self.assertAlmostEqual(day.F76_delta, expected)
        self.assertAlmostEqual(
            day.F76,
            expected + 0.6 * (2 ** (-2 / 72) + 2 ** (-1 / 72) - 2 ** (-0.5 / 72)),
        )
        self.assertEqual(day.novelty_pending, 1)
        self.assertEqual(day.novelty_unresolved, 1)
        self.assertTrue(pd.isna(day.F61_delta))
        self.assertTrue(pd.isna(day.F60_delta))
        self.assertEqual(day.F79_delta, 0)
        self.assertEqual(day.F63, 7)
        self.assertNotIn("F63_delta", data)
        self.assertAlmostEqual(
            data.iloc[2].F76_delta,
            (expected - 1.4 * 2 ** (-0.5 / 72)) * 2 ** (-24 / 72),
        )

    def test_repeated_updates_and_clocks(self):
        single = self.events.head(1)
        copies = [
            single.assign(classification="REPEAT", delta_score=0, event_id=str(i))
            for i in range(100)
        ]
        self.assertAlmostEqual(
            self.panel(pd.concat([single, *copies], ignore_index=True))
            .iloc[1]
            .F76_delta,
            0.6 * 2 ** (-3 / 72),
        )
        self.assertEqual(self.panel(single, delay=181).iloc[1].F76_delta, 0)
        live = single.assign(
            timeline="live",
            available_at=self.cut - pd.Timedelta(hours=72),
            scored_at=self.cut,
        )
        with self.assertRaises(ValueError):
            self.panel(live, "live")
        live = live.assign(novelty_ready_at=self.cut)
        self.assertAlmostEqual(self.panel(live, "live").iloc[1].F76_delta, 0.3)
        late = live.assign(novelty_ready_at=self.cut + pd.Timedelta(seconds=1))
        self.assertTrue(pd.isna(self.panel(late, "live").iloc[1].F76_delta))
        self.assertEqual(
            self.panel(
                live.assign(scored_at=self.cut + pd.Timedelta(seconds=1)), "live"
            )
            .iloc[1]
            .F76_delta,
            0,
        )

    def test_invalid_rows(self):
        raw = self.events
        for bad in (
            raw.assign(timeline="live"),
            raw.assign(delta_score=2.1),
            raw.assign(factor_value=1.1),
            raw.assign(classification="REPEAT"),
            raw.assign(classification="UNRESOLVED"),
            raw.assign(run_id=list("abcdefgh")),
            raw.assign(novelty_ready_at="2025-01-01"),
        ):
            with self.assertRaises(ValueError):
                decisions(bad, "backfill", 3)

    def test_production_model_reads_only_confirmed_changes(self):
        from research.overnight import apply_deltas, score_history, news_rows

        ev = apply_deltas(score_history(self.events, "backfill"), "backfill")
        self.assertEqual(
            ev[ev.factor_id == "F76"].factor_value.tolist(), [0.6, 0, 0.2, -1.4]
        )
        self.assertEqual(ev[ev.factor_id == "F63"].factor_value.tolist(), [7])
        day = list(news_rows(self.cal, "NVDA", ev, None, "backfill"))[1]
        self.assertTrue("F61" not in day or pd.isna(day["F61"]))
        expected = 0.6 * 2 ** (-3 / 72) + 0.2 * 2 ** (-1 / 72) - 1.4 * 2 ** (-0.5 / 72)
        self.assertAlmostEqual(day["F76_h72"], expected)

    def test_live_decision_clock_and_backfill_version(self):
        from research.overnight import apply_deltas, score_history, DELTA_POLICY

        live = self.events.head(1).assign(
            timeline="live", novelty_ready_at=self.cut + pd.Timedelta(seconds=1)
        )
        self.assertGreater(
            apply_deltas(score_history(live), "live").ready_at.iloc[0], self.cut
        )
        with TemporaryDirectory() as temp:
            src = Path(temp)
            self.events.assign(score_policy=DELTA_POLICY, delay_minutes=3).to_csv(
                src / "events.csv", index=False
            )
            result = study(
                src, src / "out", self.cut + pd.Timedelta(days=3), mode="backfill"
            )
            self.assertEqual(result["score_policy"], DELTA_POLICY)
            self.assertEqual(result["decision_run"], "demo")
            with self.assertRaises(ValueError):
                study(
                    src,
                    src / "out",
                    self.cut + pd.Timedelta(days=3),
                    mode="backfill",
                    delay_minutes=5,
                )


class ComparisonTests(unittest.TestCase):
    def test_intersection_requires_all_predictions_and_final_labels(self):
        table = pd.DataFrame(
            dict(
                A=[0.4, 0.2, 0.9],
                B=[0.1, np.nan, 0.9],
                C=[-0.3, 0.1, 0.8],
                actual_return=[0.3, 0.2, np.nan],
                status=["COMPLETE", "COMPLETE", "TRACKING"],
                novelty_pending=0,
                novelty_unresolved=0,
                novelty_decisions=0,
            )
        )
        stats = metrics(table)
        self.assertEqual(stats["common_rows"], 1)
        self.assertEqual(stats["coverage"], 0.5)
        self.assertAlmostEqual(stats["variants"]["A"]["mae"], 0.1)
        self.assertAlmostEqual(stats["variants"]["C"]["direction_accuracy"], 0.0)
        self.assertEqual(stats["variants"]["A"]["coverage"], 1.0)

    def test_production_backfill_trains_on_deltas(self):
        from research.overnight import DELTA_POLICY

        with TemporaryDirectory() as folder:
            src = Path(folder)
            for name in ("calendar.csv", "coverage.csv", "bars.csv"):
                (src / name).write_bytes((DATA / name).read_bytes())
            ev = pd.read_csv(DATA / "events.csv")
            ev = ev.assign(
                timeline="backfill",
                published_at=ev.available_at,
                run_id="fixture",
                classification="NEW",
                delta_score=ev.factor_value,
                delay_minutes=3,
                score_policy=DELTA_POLICY,
            )
            ev.loc[ev.index[1::2], ["classification", "delta_score"]] = ["REPEAT", 0.0]
            ev.to_csv(src / "events.csv", index=False)
            result = study(
                src, src / "out", pd.Timestamp("2026-12-15T23:00Z"), mode="backfill"
            )
            self.assertEqual(result["score_policy"], DELTA_POLICY)
            self.assertGreater(result["test_rows"], 0)
            self.assertFalse(pd.read_csv(src / "out/weights.csv").empty)
            data = pd.read_csv(src / "out/event_timing.csv")
            self.assertTrue(
                data.loc[data.event_id.isin(ev.event_id.iloc[1::2]), "factor_value"]
                .eq(0)
                .all()
            )

    def test_common_reopens_and_isolation(self):
        with TemporaryDirectory() as folder:
            src = Path(folder)
            out = src / "experiment"
            for name in ("calendar", "coverage", "bars"):
                file = name + ".csv"
                (src / file).write_bytes((DATA / file).read_bytes())
            ev = pd.read_csv(DATA / "events.csv")
            ev = ev.assign(
                run_id="demo",
                timeline="live",
                classification="NEW",
                delta_score=ev.factor_value,
                novelty_ready_at=ev.scored_at,
            )
            ev.loc[ev.index[0], ["classification", "delta_score"]] = [
                "UNRESOLVED",
                np.nan,
            ]
            ev.to_csv(src / "events.csv", index=False)
            asof = pd.Timestamp("2026-12-15T23:00Z")
            baseline = study(src, src / "ordinary", asof)
            meta = src / "novelty.json"
            meta.write_text(
                json.dumps(dict(run_id="other", timeline="live", delay_minutes=3))
            )
            with self.assertRaises(ValueError):
                compare(src, out, asof, mode="live")
            meta.write_text(
                json.dumps(dict(run_id="demo", timeline="live", delay_minutes=3))
            )
            ev.head(1).assign(expected="REPEAT")[
                ["event_id", "ticker", "factor_id", "expected"]
            ].to_csv(src / "review.csv", index=False)
            result = compare(src, out, asof, mode="live", evaluation_start="2026-09-01")
            self.assertGreater(result["holdout"]["common_rows"], 0)
            self.assertLess(result["holdout"]["common_rows"], result["common_rows"])
            self.assertEqual(result["review"]["missed_repeats"], 1)
            self.assertEqual(result["common_rows"], baseline["test_rows"])
            self.assertAlmostEqual(
                result["variants"]["A"]["mae"], baseline["abs_error"]
            )
            self.assertEqual(result["unresolved"], 1)
            self.assertGreater(result["coverage"], 0)
            self.assertFalse(list(out.rglob("weights.csv")))
            self.assertFalse(list(out.rglob("latest.json")))
            for name in "ABC":
                summary = json.loads((out / name / "summary.json").read_text())
                self.assertEqual(summary["novelty_variant"], name)
                self.assertEqual("F76_delta" in summary["features"], name != "A")
                self.assertEqual("F76" in summary["features"], name != "B")
                self.assertIn("prev_15m", summary["features"])
                self.assertEqual(
                    len(summary["features"]), 83 + (len(SEM) if name == "C" else 0)
                )
            dates = pd.read_csv(out / "by_date.csv")
            self.assertEqual(dates.common_rows.sum(), result["common_rows"])
