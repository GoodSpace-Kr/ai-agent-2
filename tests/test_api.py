import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.catalog import DATA, FACTORS, search_documents
from app.main import app
from app.schemas import Proposals


def sample(name):
    return json.loads((DATA / "samples" / f"{name}.json").read_text(encoding="utf-8"))


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def post(self, data):
        return self.client.post("/v1/factor-mappings", json=data)

    def test_catalog(self):
        self.assertEqual(len(self.client.get("/v1/factors").json()), 80)
        self.assertEqual(len({f["field"] for f in FACTORS.values()}), 80)
        self.assertEqual(len(search_documents()), 11)

    @patch("app.main.MODE", "rules")
    def test_direct_and_unknown(self):
        mapping = self.post(sample("product")).json()["mappings"][0]
        self.assertEqual((mapping["ticker"], mapping["factor_id"]), ("TSLA", "F58"))
        self.assertIsNone(mapping["value"])
        self.assertEqual(self.post(sample("unmapped")).json()["status"], "UNMAPPED")

    @patch("app.main.MODE", "rules")
    def test_capex(self):
        row = self.post(sample("capex")).json()["mappings"][0]
        self.assertEqual(
            (row["ticker"], row["factor_id"], row["value"]), ("NVDA", "F80", 0.2)
        )

    @patch("app.main.MODE", "rules")
    def test_missing_data(self):
        event = sample("capex")
        event["metric"]["previous"] = 0
        self.assertEqual(self.post(event).json()["status"], "PENDING_EVIDENCE")
        event = sample("capex")
        event["topic"] = "other"
        self.assertEqual(self.post(event).json()["mappings"], [])

    @patch("app.main.MODE", "rules")
    def test_time_cutoff(self):
        event = sample("capex")
        event["as_of"] = "2026-01-10T00:00:00Z"
        self.assertEqual(self.post(event).status_code, 422)
        event["published_at"] = event["available_at"] = event["as_of"]
        self.assertEqual(self.post(event).json()["mappings"], [])

    @patch("app.main.MODE", "rag")
    @patch("app.database.save_event")
    @patch("app.database.search", return_value=[])
    @patch("app.rag.embed", return_value="[0.1,0.2]")
    @patch("app.rag.propose")
    def test_rag_contract(self, propose, embed, search, save):
        ok = dict(
            value=None,
            ticker="TSLA",
            factor_id="F58",
            reason="출시",
            evidence_ids=["sample-doc-001"],
        )
        propose.return_value = Proposals(
            mappings=[
                ok,
                ok,
                {**ok, "factor_id": "F01"},
                {**ok, "ticker": "MSFT"},
                {**ok, "evidence_ids": ["unknown"]},
            ]
        )
        result = self.post(sample("product")).json()
        self.assertEqual(len(result["mappings"]), 1)
        self.assertEqual(result["mappings"][0]["ticker"], "TSLA")
        save.assert_called_once()
