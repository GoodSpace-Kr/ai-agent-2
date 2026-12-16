import csv
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app import database
from app.main import app
from scripts.research_db import export_market

OHLCV = dict(ticker="NVDA", open=100, high=103, low=99, close=101.5, volume=12345)
DAY = dict(OHLCV, date="2025-01-03", availableAt="2025-01-03T21:05:00Z")
MINUTE = dict(OHLCV, timestamp="2025-01-06T10:00:00+09:00")
FIN = dict(
    ticker="NVDA",
    fiscalYear=2024,
    fiscalQuarter=4,
    currency="USD",
    publishedAt="2025-01-03T21:00:00Z",
    availableAt="2025-01-03T21:01:00Z",
    revenue=1000,
    operatingProfit=150,
    totalEquity=500,
    eps=1.25,
)
ENDPOINTS = {
    "/v1/prices/daily": (DAY, "daily_prices"),
    "/v1/prices/minute": (MINUTE, "minute_prices"),
    "/v1/financials": (FIN, "financials"),
}


class MarketTests(TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    @patch("app.database.insert_versions", return_value=1)
    def test_single_and_bulk(self, write):
        for url, (item, table) in ENDPOINTS.items():
            for body in (item, [item, item], dict(data=[item, item])):
                resp = self.client.post(url, json=body)
                self.assertEqual(resp.status_code, 200, resp.text)
                n = 1 if body is item else 2
                self.assertEqual(
                    resp.json(), dict(received=n, inserted=1, duplicates=n - 1)
                )
                name, records = write.call_args.args
                self.assertEqual(name, table)
                self.assertEqual(len(records), 1)
                row = records[0]
                if table == "minute_prices":
                    self.assertEqual(row["available_at"], "2025-01-06T10:01:00+09:00")
                elif table == "financials":
                    self.assertEqual(row["body"]["equity"], 500)
                    self.assertEqual(row["body"]["operating_profit"], 150)
                    self.assertNotIn("eps_ttm", row["body"])

    @patch("app.database.insert_versions")
    def test_reject_invalid_before_writing(self, write):
        for url, (item, _) in ENDPOINTS.items():
            for body in (
                [],
                {"data": []},
                {"mode": "live", "data": [item]},
                [item, dict(item, ticker="")],
                dict(item, availableAt="2025-03-01T00:00:00"),
            ):
                self.assertEqual(self.client.post(url, json=body).status_code, 422)
        for url, body in [
            ("/v1/prices/daily", dict(DAY, low=102)),
            ("/v1/prices/daily", dict(DAY, volume=-1)),
            ("/v1/prices/daily", dict(DAY, availableAt="2025-01-02T10:00:00Z")),
            ("/v1/prices/minute", dict(MINUTE, timestamp="2025-01-06T01:00:01Z")),
            ("/v1/prices/minute", dict(MINUTE, availableAt="2025-01-06T01:00:59Z")),
            ("/v1/prices/minute", dict(MINUTE, open=True)),
            ("/v1/financials", dict(FIN, fiscalQuarter=0)),
            ("/v1/financials", dict(FIN, publishedAt="2025-01-04T21:00:00Z")),
            (
                "/v1/financials",
                dict(
                    FIN, revenue=None, operatingProfit=None, totalEquity=None, eps=None
                ),
            ),
        ]:
            self.assertEqual(self.client.post(url, json=body).status_code, 422, body)
        write.assert_not_called()

    @patch("app.database.insert_versions")
    def test_retries_and_failures(self, write):
        path = "/v1/prices/minute"
        clash = dict(MINUTE, timestamp="2025-01-06T01:00:00Z", close=102)
        self.assertEqual(self.client.post(path, json=[MINUTE, clash]).status_code, 409)
        write.assert_not_called()
        write.return_value = 0
        self.assertEqual(self.client.post(path, json=MINUTE).json()["duplicates"], 1)
        for error, code in [
            (database.EventConflict("conflict"), 409),
            (RuntimeError("DB"), 503),
        ]:
            write.side_effect = error
            self.assertEqual(self.client.post(path, json=MINUTE).status_code, code)

    def test_openapi(self):
        spec = self.client.get("/openapi.json").json()
        for url in ENDPOINTS:
            op = spec["paths"][url]["post"]
            self.assertTrue({"200", "409", "422", "503"} <= set(op["responses"]))
            self.assertNotIn("parameters", op)


@skipUnless(os.getenv("TEST_MARKET_DATABASE_URL"), "Requires isolated PostgreSQL")
class MarketDatabaseTests(TestCase):
    def test_real_batch_rollback_revisions_and_export(self):
        symbol = "T" + uuid4().hex[:10].upper()
        with (
            patch.dict(os.environ, DATABASE_URL=os.environ["TEST_MARKET_DATABASE_URL"]),
            TestClient(app) as client,
        ):
            for url, (item, table) in ENDPOINTS.items():
                item = dict(item, ticker=symbol)
                changed = dict(
                    item,
                    **({"revenue": 2000} if table == "financials" else {"close": 102}),
                )
                revised = dict(changed, availableAt="2025-01-08T04:00:00Z")
                response = client.post(url, json={"data": [item, item]})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(
                    response.json(), dict(received=2, inserted=1, duplicates=1)
                )
                self.assertEqual(
                    client.post(url, json=[revised, changed]).status_code, 409
                )
                self.assertEqual(
                    client.post(url, json=[revised, item]).json(),
                    dict(received=2, inserted=1, duplicates=1),
                )
                self.assertEqual(client.post(url, json=item).json()["duplicates"], 1)
            for at, amount in [
                ("2025-01-06T10:00Z", 1000),
                ("2025-01-08T04:00Z", 2000),
            ]:
                self.assertEqual(
                    database.financials_at([symbol], at)[symbol]["metrics"]["revenue"],
                    amount,
                )
            with TemporaryDirectory() as path, database.connection() as conn:
                export_market(conn, Path(path))
                for name in ("financials", "prices", "bars"):
                    with (Path(path) / "market" / (name + ".csv")).open() as f:
                        versions = [
                            r for r in csv.DictReader(f) if r["ticker"] == symbol
                        ]
                        self.assertEqual(len(versions), 2)
