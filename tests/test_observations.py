"""Live ledger contract. The integration test uses a rollback-only PostgreSQL fixture."""

from contextlib import contextmanager
import os
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from app import database
from app.catalog import DATA, read_json
from app.extract import Article, normalize
from app.main import app


def fixture():
    article = Article.model_validate(
        dict(
            read_json(DATA / "samples/extract-v1.json"),
            newsId=uuid4().hex,
            source="fixture",
            availableAt="2025-01-02T00:00:00Z",
        )
    )
    event = normalize(article, article.events[0], article.availableAt)
    row = dict(
        ticker="NVDA",
        factor_id="F76",
        value=0.6,
        status="SCORED",
        unit="score",
        reason="demand",
        evidence_ids=event.source_ids,
    )
    result = dict(
        version=article.version,
        batchId=article.key(),
        synthetic=False,
        timeline="live",
        persisted=True,
        availableAt=article.availableAt.isoformat(),
        events=[
            dict(
                eventId=event.event_id,
                mappings=[
                    row,
                    dict(
                        row,
                        factor_id="F80",
                        unit="ratio",
                        status="CALCULATED",
                        value=0.3,
                    ),
                    dict(row, factor_id="F61", unit=None, status="REVIEW", value=None),
                ],
            )
        ],
    )
    return article, event, result


class ObservationTests(TestCase):
    def test_validation(self):
        _, _, result = fixture()
        rows = list(database.observation_rows(result))
        self.assertEqual([r[5] for r in rows], [0.6, 0.3, None])
        for change in [
            dict(synthetic=True),
            dict(persisted=False),
            dict(timeline="backfill"),
        ]:
            with self.assertRaises(ValueError):
                list(database.observation_rows(dict(result, **change)))
        m = result["events"][0]["mappings"][0]
        for change in [
            dict(value=2),
            dict(factor_id="F80"),
            dict(ticker="ZZZZ"),
            dict(evidence_ids=[]),
            dict(reason=""),
            dict(factor_id="F99"),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                list(
                    database.observation_rows(
                        dict(
                            result,
                            events=[
                                dict(result["events"][0], mappings=[dict(m, **change)])
                            ],
                        )
                    )
                )

    def test_transaction_and_backfill_boundary(self):
        article, _, result = fixture()
        with patch("app.database.connection") as connect, patch(
            "app.database.store_observations"
        ) as write:
            conn = connect.return_value.__enter__.return_value
            database.commit_article(article, result, [])
            write.assert_called_once_with(conn, result)
            write.reset_mock()
            database.commit_article(article, dict(result, timeline="backfill"), [])
            write.assert_not_called()

    def test_ticker_api(self):
        with TestClient(app) as client, patch("app.database.observations") as query:
            query.return_value = []
            self.assertEqual(client.get("/v1/factors/NVDA").json(), [])
            query.assert_called_once_with("NVDA")
            self.assertEqual(client.get("/v1/factors/nvda").status_code, 422)
            query.side_effect = RuntimeError("db unavailable")
            self.assertEqual(client.get("/v1/factors/NVDA").status_code, 503)


@skipUnless(os.getenv("TEST_MARKET_DATABASE_URL"), "Requires isolated PostgreSQL")
class LiveDatabaseTests(TestCase):
    def test_commit_retry_recovery_export_and_rollback(self):
        import psycopg
        from psycopg.types.json import Jsonb
        from scripts.research_db import LIVE_SQL

        with psycopg.connect(os.environ["TEST_MARKET_DATABASE_URL"]) as conn:
            conn.execute("SET TIME ZONE 'UTC'")

            @contextmanager
            def transaction():
                with conn.transaction():
                    yield conn

            with patch("app.database.connection", transaction):
                article, event, result = fixture()
                pending = [(event, "[1,0]", {})]
                database.commit_article(article, result, pending)
                self.assertEqual(
                    database.commit_article(article, result, pending), result
                )
                ids = [r[1] for r in conn.execute(LIVE_SQL)]
                self.assertEqual(ids.count(event.event_id), 3)
                rows = [
                    r
                    for r in database.observations("NVDA")
                    if r["batch_id"] == article.key()
                ]
                self.assertEqual(len(rows), 3)
                self.assertEqual(rows[0]["available_at"], article.availableAt)
                self.assertIsNone(
                    next(r["factor_value"] for r in rows if r["state"] == "REVIEW")
                )

                # Legacy receiver committed but did not acknowledge its response.
                conn.execute(
                    "UPDATE agent2.articles SET delivered_at=NULL WHERE batch_id=%s",
                    (article.key(),),
                )
                older, _, backlog = fixture()
                backlog.pop("timeline")
                conn.execute(
                    "INSERT INTO agent2.articles(batch_id,original,result) VALUES (%s,%s,%s)",
                    (older.key(), Jsonb({}), Jsonb(backlog)),
                )
                self.assertEqual(database.recover_live(), 2)
                self.assertEqual(database.recover_live(), 0)
                self.assertEqual(
                    conn.execute(
                        "SELECT count(*) FROM factor_api.observations WHERE batch_id=ANY(%s)",
                        ([older.key(), article.key()],),
                    ).fetchone()[0],
                    6,
                )

                failed, event, broken = fixture()
                broken["events"][0]["mappings"] *= 2
                with self.assertRaises(psycopg.errors.UniqueViolation):
                    database.commit_article(failed, broken, [(event, "[1,0]", {})])
                for table in [
                    "agent2.articles",
                    "factor_api.batches",
                    "factor_api.observations",
                ]:
                    self.assertIsNone(
                        conn.execute(
                            f"SELECT 1 FROM {table} WHERE batch_id=%s", (failed.key(),)
                        ).fetchone()
                    )
                for table in ["agent2.events", "agent2.document_chunks"]:
                    self.assertIsNone(
                        conn.execute(
                            f"SELECT 1 FROM {table} WHERE event_id=%s",
                            (event.event_id,),
                        ).fetchone()
                    )
            conn.rollback()
