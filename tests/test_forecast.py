import os
from datetime import datetime, timedelta, timezone
from unittest import TestCase, skipUnless
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import database
from app.catalog import DATA, read_json
from app.forecast import forecast, predict, WEIGHTS, HISTORY
from app.main import app
from app.schemas import NewsResponse

NOW = datetime(2026, 12, 21, 0, 55, tzinfo=timezone.utc)


def article(now=NOW, value=0.8):
    return dict(
        mode="rag",
        synthetic=False,
        timeline="live",
        batchId="current",
        factorDeltas=[
            dict(
                eventId="current:0",
                ticker="NVDA",
                factorId="F76",
                classification="NEW",
                deltaScore=value,
            )
        ],
        availableAt=now.isoformat(),
        scoredAt=now.isoformat(),
        events=[
            dict(
                eventId="current:0",
                mappings=[
                    dict(ticker="NVDA", factor_id="F76", status="SCORED", value=value)
                ],
            )
        ],
    )


def weight(key, coefficient, **params):
    return (
        "run",
        "2026-12-14",
        key,
        coefficient,
        dict(dict(intercept=0.001, mean=0, scale=1, impute=0), **params),
    )


class ForecastTests(TestCase):
    def test_live_api_saves_the_return_with_the_original_batch(self):
        data = dict(read_json(DATA / "samples/extract-v1.json"), source="fixture")
        prediction = dict(
            target="BOATS_15M",
            provisional=True,
            asOf=NOW.isoformat(),
            predictions=[dict(ticker="NVDA", expectedReturn=0.012)],
        )
        with (
            TestClient(app) as client,
            patch("app.main.MODE", "rag"),
            patch("app.database.get_article", return_value=None) as cached,
            patch(
                "app.database.commit_article", side_effect=lambda a, r, p: r
            ) as commit,
            patch("app.database.financials_at", return_value={}),
            patch("app.database.news_stats", return_value=[]),
            patch("app.database.relationships", return_value=[]),
            patch("app.database.search", return_value=[]),
            patch("app.rag.embed", return_value="[1]"),
            patch("app.rag.propose", return_value=None),
            patch("app.forecast.forecast", return_value=prediction) as estimate,
        ):
            url = "/v1/news?timeline=live&persist=true"
            body = client.post(url, json=data).json()
            NewsResponse.model_validate(body)
            self.assertEqual(body["returnForecast"], prediction)
            self.assertEqual(commit.call_args.args[1], body)
            cached.return_value = body
            self.assertEqual(client.post(url, json=data).json(), body)
            estimate.assert_called_once()
            commit.assert_called_once()

    def test_scaled_return_and_missing(self):
        weights = [
            weight("F76", 0.02, mean=0.2, scale=0.4),
            weight("F01", -0.01, impute=0.1),
        ]
        value, missing = predict(weights, {"F76": 0.6})
        self.assertAlmostEqual(value, 0.02)
        self.assertEqual(missing, ["F01"])
        self.assertIsNone(predict(weights, {})[0])
        with self.assertRaises(ValueError):
            predict([weight("F76", 0.01, scale=0)], {"F76": 0.5})

    def test_timeline_and_preview(self):
        data = read_json(DATA / "samples/extract-v1.json")
        data["publishedAt"] = "2025-01-03T12:00:00Z"
        with patch("app.main.MODE", "rules"), TestClient(app) as client:
            body = client.post("/v1/news", json=data).json()
            self.assertEqual(body["returnForecast"]["reason"], "NOT_REAL_NEWS")
            self.assertIsNone(
                body["returnForecast"]["predictions"][0]["expectedReturn"]
            )
            self.assertNotIn(
                "returnForecast",
                client.post("/v1/news?timeline=backfill", json=data).json(),
            )

    @patch("app.forecast.database.connection")
    def test_cutoff_and_missing_model(self, connection):
        conn = connection.return_value.__enter__.return_value
        conn.execute.return_value.fetchall.return_value = []
        at = forecast(article())
        self.assertEqual(at["tradeDate"], "2026-12-21")
        self.assertEqual(at["reason"], "NO_BACKFILL_WEIGHTS")
        late = forecast(article(NOW + timedelta(seconds=1)))
        self.assertEqual(late["tradeDate"], "2026-12-28")
        summer = forecast(article(datetime(2026, 9, 5, tzinfo=timezone.utc)))
        self.assertEqual(summer["openAt"], "2026-09-08T00:00:00+00:00")

    @patch("app.forecast.database.connection")
    def test_freshness_and_available_time(self, connection):
        conn = connection.return_value.__enter__.return_value

        def execute(sql, *args):
            cur = MagicMock()
            cur.fetchall.return_value = []
            cur.fetchone.return_value = None
            if sql == WEIGHTS:
                cur.fetchall.return_value = [weight("F76", 0.01)]
            if sql == HISTORY:
                old = (NOW - timedelta(hours=72)).isoformat()
                future = (NOW + timedelta(seconds=1)).isoformat()
                cur.fetchall.return_value = [
                    ("NVDA", "old", old, old, "F76", "SCORED", "0.8", "NEW", 0.8, old),
                    (
                        "NVDA",
                        "late",
                        old,
                        future,
                        "F76",
                        "SCORED",
                        "0.9",
                        "NEW",
                        0.9,
                        future,
                    ),
                ]
            return cur

        conn.execute.side_effect = execute
        for label, delta in [
            ("REPEAT", 0),
            ("STALE", 0),
            ("UPDATE", 0.2),
            ("REVERSAL", -1.4),
            ("UNRESOLVED", None),
        ]:
            current = article()
            current["factorDeltas"][0].update(classification=label, deltaScore=delta)
            with self.subTest(label=label):
                obj = forecast(current)
                self.assertEqual(obj["scorePolicy"], "delta-v1")
                self.assertAlmostEqual(
                    obj["predictions"][0]["expectedReturn"],
                    0.001 + (0.4 + (delta or 0)) * 0.01,
                )
        prediction = forecast(article())["predictions"][0]
        self.assertAlmostEqual(
            prediction["expectedReturn"], 0.001 + (0.8 + 0.8 / 2) * 0.01
        )


@skipUnless(os.getenv("TEST_MARKET_DATABASE_URL"), "Requires isolated PostgreSQL")
class ForecastDatabaseTests(TestCase):
    def test_real_query_with_revisions_and_history(self):
        import psycopg

        with psycopg.connect(os.environ["TEST_MARKET_DATABASE_URL"]) as conn:
            for run, mode, synthetic, age in [
                ("valid", "backfill", False, 4),
                ("legacy", "backfill", False, 1),
                ("experimental", "backfill", False, 1),
                ("wrong", "live", False, 3),
                ("demo", "backfill", True, 2),
                ("future", "backfill", False, -1),
            ]:
                date = NOW - timedelta(days=age)
                summary = dict(
                    mode=mode, synthetic=synthetic, asof=date.isoformat(), test_rows=1
                )
                if run != "legacy":
                    summary["score_policy"] = "delta-v1"
                if run == "experimental":
                    summary["novelty_variant"] = "B"
                conn.execute(
                    "INSERT INTO agent2.research_runs VALUES (%s,%s,%s)",
                    (run, date, Jsonb(summary)),
                )
                for key in ("F01", "F48", "F76", "prev_15m"):
                    conn.execute(
                        "INSERT INTO agent2.factor_weights VALUES (%s,'2026-12-14',%s,'ridge',.01,%s)",
                        (run, key, Jsonb(weight(key, 0.01)[4])),
                    )
            for day, price, age in [(17, 100, 3), (18, 110, 2), (18, 150, -1)]:
                conn.execute(
                    "INSERT INTO agent2.daily_prices VALUES ('NVDA',%s,%s,%s)",
                    (
                        f"2026-12-{day}",
                        NOW - timedelta(days=age),
                        Jsonb(dict(close=price)),
                    ),
                )
            conn.execute(
                "INSERT INTO agent2.financials VALUES ('NVDA',%s,%s)",
                (NOW, Jsonb(dict(operating_profit=20, revenue=100))),
            )
            for i in range(15):
                t = NOW - timedelta(days=7) + timedelta(minutes=5 + i)
                conn.execute(
                    "INSERT INTO agent2.minute_prices VALUES ('NVDA',%s,%s,%s)",
                    (
                        t,
                        t + timedelta(minutes=1),
                        Jsonb(dict(open=100, high=105, low=100, close=105, volume=1)),
                    ),
                )
            for batch, timeline in [
                ("old", "live"),
                ("current", "live"),
                ("archive", "backfill"),
            ]:
                news = article(NOW - timedelta(hours=72))
                news.update(batchId=batch, timeline=timeline)
                news["events"][0]["eventId"] = batch + ":0"
                conn.execute(
                    "INSERT INTO agent2.articles(batch_id,original,result,stored_at) VALUES (%s,'{}',%s,%s)",
                    (batch, Jsonb(news), NOW - timedelta(hours=72)),
                )
            from app.live_delta import save_changes
            from tests.test_novelty import event
            from scripts.novelty import transition

            old = (NOW - timedelta(hours=72)).isoformat()
            row = dict(
                event(eid="old:0"),
                batch_id="old",
                ready_at=old,
                base_at=old,
                factor_value=0.8,
            )
            conn.execute(
                "INSERT INTO agent2.events VALUES ('old:0','purchase_change',%s,'{}')",
                (old,),
            )
            decision = dict(classification="NEW", state_score=0.8)
            save_changes(conn, [(row, decision, transition(row, [], decision))], old)
            # Exercise the same SELECTs inside the fixture's uncommitted transaction.
            with patch.object(database, "connection") as connection:
                session = connection.return_value.__enter__.return_value
                session.execute.side_effect = lambda sql, *args: (
                    None if sql.startswith("SET ") else conn.execute(sql, *args)
                )
                result = forecast(article())
            conn.rollback()
            self.assertEqual(result["runId"], "valid")
            pred = result["predictions"][0]
            self.assertEqual(pred["imputedFactors"], [])
            self.assertAlmostEqual(
                pred["expectedReturn"], 0.001 + 0.01 * (0.1 + 0.2 + 0.8 + 0.4 + 0.05)
            )
