import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from pydantic import ValidationError
from app.catalog import DATA, RELATIONS, read_json
from app.extract import Article, decide, normalize
from app.schemas import Proposal, Proposals
from app.main import app


class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.article = Article.model_validate(
            read_json(DATA / "samples/extract-v1.json")
        )
        self.record = self.article.events[1]
        self.event = normalize(
            self.article, self.record, datetime(2026, 12, 15, tzinfo=timezone.utc)
        )
        self.doc_id = "meta-nvda-gpu-20260217"
        self.row = dict(
            ticker="NVDA",
            factor_id="F76",
            reason="구매 확대 계획이며 규모는 미공개",
            evidence_ids=[*self.event.source_ids, self.doc_id],
        )

    def decide(self, **kw):
        proposed = Proposals(mappings=[{**self.row, **kw}])
        return decide(self.event, self.record, RELATIONS, proposed, RELATIONS)

    def test_signed_scores_and_abstention(self):
        for value in [1, -1, -0.4, 0, 0.63, None]:
            with self.subTest(value=value):
                (row,) = self.decide(value=value)
                self.assertEqual(row.value, value)
                self.assertEqual(row.status, "REVIEW" if value is None else "SCORED")
                self.assertEqual(row.unit, None if value is None else "score")

    def test_invalid_model_values(self):
        for val in [True, False, "0.7", -1.01, 1.01, float("nan"), float("inf")]:
            with self.assertRaises(ValidationError):
                Proposal(**self.row, value=val)
        with self.assertRaises(ValidationError):
            Proposal(**self.row)

    def test_relationship_required(self):
        for ids in [
            self.event.source_ids,
            [self.doc_id],
            [*self.event.source_ids, "bogus"],
            [*self.event.source_ids, "nvda-meta-infrastructure"],
        ]:
            (row,) = self.decide(value=0.8, evidence_ids=ids)
            self.assertIsNone(row.value)
        self.record.related = []
        self.assertEqual(self.decide(value=0.8), [])

    def test_no_model_override(self):
        for fid in ["F80", "F62", "F63", "F01"]:
            (row,) = self.decide(value=0.8, factor_id=fid)
            self.assertEqual(row.factor_id, "F76")
            self.assertIsNone(row.value)

    def test_http_score_round_trip(self):
        def respond(url, **kwargs):
            request = kwargs["json"]
            data = json.loads(request["input"])
            self.assertEqual(len(data["definitions"]), 19)
            schema = request["text"]["format"]["schema"]["$defs"]["Proposal"]
            self.assertIn("value", schema["required"])
            self.assertNotIn("F80", schema["properties"]["factor_id"]["enum"])
            rows = []
            if data["facts"]["kind"] == "PURCHASE_CHANGE":
                self.assertEqual(
                    data["facts"]["scoring_targets"],
                    [
                        dict(
                            ticker="NVDA",
                            factor_id="F76",
                            relationship_doc_id=self.doc_id,
                        )
                    ],
                )
                rows = [dict(self.row, value=0.63)]
            content = dict(type="output_text", text=json.dumps(dict(mappings=rows)))
            return httpx.Response(
                200,
                json=dict(
                    status="completed", output=[dict(type="message", content=[content])]
                ),
            )

        with TestClient(app) as client, patch("app.main.MODE", "rag"), patch(
            "app.rag.embed", return_value="[1]"
        ), patch("app.database.relationships", return_value=RELATIONS), patch(
            "app.database.search", return_value=[]
        ), patch(
            "app.openai_chat.read_key", return_value="mock"
        ), patch(
            "app.openai_chat.httpx.post", side_effect=respond
        ) as post:
            response = client.post(
                "/v1/news", json=self.article.model_dump(mode="json")
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post.call_count, 2)
        data = response.json()
        self.assertEqual(data["scoringVersion"], "semantic-v1")
        capex, purchase = data["events"]
        self.assertAlmostEqual(capex["mappings"][0]["value"], 1 / 3)
        self.assertEqual(
            purchase["mappings"],
            [dict(self.row, value=0.63, unit="score", status="SCORED")],
        )
