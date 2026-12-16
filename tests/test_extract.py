import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
from pydantic import ValidationError
from app.catalog import DATA, RELATIONS, read_json
from app.extract import Article, process, money, revision, normalize
from app.schemas import Proposals
from app import openai_chat, database
from app.main import app

NOW = datetime(2026, 12, 15, 8, tzinfo=timezone.utc)


class ExtractTests(unittest.TestCase):
    def setUp(self):
        self.body = read_json(DATA / "samples/extract-v1.json")
        self.article = Article.model_validate(self.body)

    def run_rules(self):
        return process(Article.model_validate(self.body), "rules", now=NOW)["events"]

    def test_agreed_values(self):
        a, b = self.run_rules()
        self.assertEqual(a["metric"]["current"], 80_000_000_000)
        self.assertEqual(a["metric"]["previous"], 60_000_000_000)
        self.assertAlmostEqual(a["mappings"][0]["value"], 1 / 3)
        self.assertEqual(a["mappings"][0]["ticker"], "NVDA")
        self.assertEqual(
            [m["factor_id"] for e in [a, b] for m in e["mappings"]], ["F80", "F76"]
        )
        self.assertEqual(b["mappings"][0]["status"], "REVIEW")
        self.assertIsNone(b["mappings"][0]["value"])

    @patch("app.main.MODE", "rules")
    def test_two_api_paths_and_empty(self):
        with TestClient(app) as c:
            for endpoint in ["/v1/news", "/v1/factor-mappings"]:
                r = c.post(endpoint, json=self.body)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(len(r.json()["events"]), 2)
            self.body.update(events=[])
            self.assertEqual(c.post("/v1/news", json=self.body).json()["events"], [])

    def test_agent1_metadata(self):
        self.body.update(publishedAt="2026-12-15T00:00:00Z", inputHash="a" * 64)
        self.assertEqual(len(self.run_rules()), 2)

    def test_money(self):
        self.assertEqual(money("$60 billion"), money("60,000 million USD"))
        self.assertEqual(money("800억 달러"), money("USD 80bn"))
        for s in ["20%", "70", "around $60B", "-1USD", "$5 EUR", "1,00 USD"]:
            self.assertIsNone(money(s))

    def test_invalid_directions_and_currency(self):
        r = self.article.events[0]
        for change in [
            dict(direction="DOWN"),
            dict(status="RUMOR"),
            dict(newText="80 billion EUR"),
            dict(previousText="$0"),
            dict(periodText=None),
            dict(newText=None),
            dict(evidence=r.evidence + " Compared to 2025."),
        ]:
            self.assertIsNone(revision(r.model_copy(update=change)))

    def test_invalid_evidence(self):
        self.body["events"][0]["newText"] = "$800 billion"
        with self.assertRaises(ValidationError):
            Article.model_validate(self.body)

    def test_time_cut_and_duplicate(self):
        self.body["availableAt"] = "2020-02-01T00:00:00Z"
        self.body["events"].append(self.body["events"][0])
        a, b, c = self.run_rules()
        self.assertEqual(a["mappings"] + b["mappings"], [])
        self.assertEqual(c["status"], "DUPLICATE")

    def test_no_unrelated_mapping(self):
        self.body["events"][1]["related"] = []
        self.assertFalse(self.run_rules()[1]["mappings"])

    def test_synthetic_cannot_persist(self):
        with self.assertRaises(ValueError):
            process(self.article, "rag", True)

    def test_cached_no_external_call(self):
        self.body["source"] = "real-source"
        with patch("app.database.get_article", return_value={"cached": True}), patch(
            "app.rag.embed"
        ) as embed:
            self.assertTrue(
                process(Article.model_validate(self.body), "rag", True)["cached"]
            )
            embed.assert_not_called()

    @patch("app.database.relationships", return_value=RELATIONS)
    @patch("app.database.search", return_value=[])
    @patch("app.rag.embed", return_value="[0.1,0.3]")
    @patch("app.openai_chat.read_key", return_value="fake-for-test")
    @patch("app.openai_chat.httpx.post")
    def test_openai_for_both(self, post, *mocks):
        post.return_value = httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": '{"mappings":[]}'}],
                    }
                ],
            },
        )
        with TestClient(app) as client, patch("app.main.MODE", "rag"):
            result = client.post("/v1/news", json=self.body)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(post.call_count, 2)
        for call in post.call_args_list:
            self.assertEqual(call.args[0], "https://api.openai.com/v1/responses")
            body = call.kwargs["json"]
            self.assertFalse(body["store"])
            self.assertTrue(body["text"]["format"]["strict"])
            self.assertNotIn("fake-for-test", json.dumps(body))

    def test_openai_errors(self):
        event = normalize(self.article, self.article.events[0], NOW)
        for code in [401, 429, 500, 200]:
            with patch("app.openai_chat.read_key", return_value="test"), patch(
                "app.openai_chat.httpx.post",
                return_value=httpx.Response(code, json={"status": "incomplete"}),
            ):
                with self.assertRaises(RuntimeError):
                    openai_chat.propose(event, [])

    @patch("app.database.financials_at", return_value={})
    def test_atomic_failure(self, financials):
        self.body["source"] = "read-test"
        with patch("app.database.news_stats", return_value=[]), patch(
            "app.database.get_article", return_value=None
        ), patch("app.rag.embed", return_value="[1]"), patch(
            "app.database.relationships", return_value=RELATIONS
        ), patch(
            "app.database.search", return_value=[]
        ), patch(
            "app.rag.propose",
            side_effect=[Proposals(mappings=[]), RuntimeError("outage")],
        ), patch(
            "app.database.commit_article"
        ) as commit:
            with self.assertRaises(RuntimeError):
                process(
                    Article.model_validate(self.body),
                    "rag",
                    True,
                    now=datetime(2025, 1, 1, tzinfo=timezone.utc),
                )
            commit.assert_not_called()

    def test_history(self):
        from datetime import timedelta

        e = normalize(self.article, self.article.events[0], NOW)
        self.assertFalse(database.history_metrics(e, (None, 0, 0, None)))
        result = database.history_metrics(e, (0.2, 2, 20, NOW - timedelta(days=22)))
        self.assertEqual([m.value for m in result], [0.1, 3])

    def test_positive_review_and_reject_invented(self):
        from app.extract import decide

        event = normalize(self.article, self.article.events[0], NOW)
        proposal = dict(
            value=None,
            ticker="META",
            factor_id="F61",
            reason="발표",
            evidence_ids=event.source_ids,
        )
        untrusted = Proposals(
            mappings=[
                proposal,
                dict(proposal, factor_id="F01"),
                dict(proposal, factor_id="F60"),
                dict(proposal, factor_id="F64", evidence_ids=["invented"]),
            ]
        )
        rows = decide(event, self.article.events[0], RELATIONS, untrusted, [])
        self.assertEqual({r.factor_id for r in rows}, {"F80", "F61"})
        self.assertIsNone(rows[-1].value)

    def test_outbox_waits_on_error(self):
        with patch("app.database.connection") as conn, patch(
            "httpx.post", side_effect=httpx.ConnectError("offline")
        ):
            execute = conn.return_value.__enter__.return_value.execute
            execute.return_value.fetchone.return_value = ("id", {})
            with self.assertRaises(RuntimeError):
                database.dispatch()
            self.assertEqual(execute.call_count, 1)

    def test_outbox_acks_delivery(self):
        with patch("app.database.connection") as conn, patch(
            "httpx.post",
            return_value=httpx.Response(
                200,
                json={"batchId": "id"},
                request=httpx.Request("POST", "http://localhost"),
            ),
        ):
            execute = conn.return_value.__enter__.return_value.execute
            execute.return_value.fetchone.side_effect = [("id", {}), None]
            self.assertEqual(database.dispatch(), 1)
            self.assertIn("UPDATE agent2.articles", execute.call_args_list[1].args[0])

    def test_input_time_is_not_target_year(self):
        self.assertEqual(
            process(self.article, "rules", now=NOW)["availableAt"], NOW.isoformat()
        )
