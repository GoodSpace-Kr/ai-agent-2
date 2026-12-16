import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.catalog import DATA, read_json
from app.database import EventConflict
from app.extract import Article, process
from app.main import app
from app.schemas import Proposals
from scripts.backfill import replay


class BackfillTests(TestCase):
    def setUp(self):
        self.body = dict(
            read_json(DATA / "samples/extract-v1.json"),
            source="fixture",
            publishedAt="2025-01-03T12:00:00Z",
            availableAt="2026-12-15T00:00:00Z",
        )

    @patch("app.main.MODE", "rules")
    def test_separate_api_timelines(self):
        with TestClient(app) as client:
            live = client.post("/v1/news", json=self.body).json()
            url = "/v1/news?timeline=backfill"
            hist = client.post(url, json=self.body).json()
            self.assertEqual(live["timeline"], "live")
            self.assertEqual(hist["timeline"], "backfill")
            self.assertEqual(hist["availableAt"], live["availableAt"])
            self.assertNotEqual(hist["batchId"], live["batchId"])
            self.assertNotEqual(
                hist["events"][0]["eventId"], live["events"][0]["eventId"]
            )
            # The bundled Meta relationship was unknown in January 2025.
            self.assertTrue(live["events"][0]["mappings"])
            self.assertFalse(hist["events"][0]["mappings"])
            self.assertNotEqual(hist["scoredAt"], hist["contextAsOf"])
            self.body.pop("publishedAt")
            self.assertEqual(client.post(url, json=self.body).status_code, 422)

    @patch("app.database.news_stats", return_value=[])
    @patch("app.database.financials_at", return_value={})
    @patch("app.database.search", return_value=[])
    @patch("app.database.relationships", return_value=[])
    @patch("app.rag.embed", return_value="[1]")
    @patch("app.rag.propose", return_value=Proposals(mappings=[]))
    def test_rag_uses_historical_context(
        self, propose, embed, links, search, fin, stats
    ):
        article = Article.model_validate(self.body)
        process(article, "rag", timeline="backfill")
        for call in search.call_args_list:
            event, _, timeline = call.args
            self.assertEqual(timeline, "backfill")
            self.assertEqual(event.as_of, article.publishedAt)
            self.assertEqual(event.available_at, article.publishedAt)
        self.assertEqual(fin.call_args.args[1], article.publishedAt)
        self.assertEqual(stats.call_args.args[2], "backfill")

    @patch("scripts.backfill.process")
    def test_archive_preflight_sort_and_deduplication(self, score):
        with TemporaryDirectory() as folder:
            archive = Path(folder) / "news.jsonl"
            early = dict(
                self.body, newsId="early", publishedAt="2025-01-03T18:00:00+09:00"
            )
            archive.write_text("\n".join(map(json.dumps, [self.body, early, early])))
            replay(archive)
            self.assertEqual(
                [call.args[0].newsId for call in score.call_args_list],
                ["early", self.body["newsId"]],
            )
            self.assertEqual(
                score.call_args.kwargs, dict(timeline="backfill", persist=True)
            )
            score.reset_mock()
            archive.write_text(
                json.dumps(early) + "\n" + json.dumps(dict(early, events=[]))
            )
            with self.assertRaises(EventConflict):
                replay(archive)
            score.assert_not_called()

    @patch("scripts.backfill.process")
    @patch("scripts.backfill.extract_raw")
    def test_raw_publication_cannot_be_changed_by_extractor(self, extract, score):
        with TemporaryDirectory() as folder:
            archive = Path(folder) / "raw.jsonl"
            raw = {k: self.body[k] for k in ("source", "newsId", "publishedAt")}
            archive.write_text(json.dumps(dict(raw, title="Title", content="News")))
            extract.return_value = dict(self.body, publishedAt="2025-01-05T00:00:00Z")
            with self.assertRaises(ValueError):
                replay(archive, raw=True)
            score.assert_not_called()
            extract.return_value = self.body
            replay(archive, raw=True)
            self.assertEqual(score.call_args.args[0], Article.model_validate(self.body))
