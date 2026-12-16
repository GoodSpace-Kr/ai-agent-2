import json
import unittest
from unittest.mock import patch, MagicMock
import httpx
from app import rag, database
from app.extract import Article
from app.catalog import read_json, DATA


class Embeddings(unittest.TestCase):
    def call(self, response):
        with patch("app.openai_chat.read_key", return_value="dummy"), patch(
            "app.rag.httpx.post", return_value=response
        ) as body:
            value = rag.embed("GPU")
        self.assertEqual(body.call_args.args[0], "https://api.openai.com/v1/embeddings")
        args = body.call_args.kwargs
        self.assertFalse(args["follow_redirects"])
        self.assertEqual(args["json"]["model"], "text-embedding-3-small")
        self.assertNotIn("dummy", str(args["json"]))
        self.assertEqual(args["json"]["dimensions"], 1536)
        return json.loads(value)

    def test_dimensions(self):
        self.assertEqual(
            self.call(
                httpx.Response(
                    200,
                    json={"model": rag.MODEL, "data": [{"embedding": [0.1] * 1536}]},
                )
            ),
            [0.1] * 1536,
        )

    def test_reject_local_dimension_and_wrong_model(self):
        for model, values in [
            (rag.MODEL, [1] * 1024),
            ("other", [1] * 1536),
            (rag.MODEL, [0] * 1536),
        ]:
            with self.assertRaises(RuntimeError):
                self.call(
                    httpx.Response(
                        200, json={"model": model, "data": [{"embedding": values}]}
                    )
                )

    def test_untrusted_error_text(self):
        with self.assertRaisesRegex(RuntimeError, "429") as ctx:
            self.call(httpx.Response(429, text="server secret"))
        self.assertNotIn("secret", str(ctx.exception))

    def test_reindex_existing_documents(self):
        with patch("app.database.connection") as c, patch(
            "app.database.embed", return_value="[1]"
        ), patch("app.database.write_chunk") as put:
            c.return_value.__enter__.return_value.execute.return_value.fetchall.return_value = [
                ("d", "text", None, None, "event")
            ]
            self.assertEqual(database.reindex_missing(), 1)
            self.assertEqual(put.call_args.kwargs["event"], "event")

    def test_tesla(self):
        for kind in ["DELIVERY_CHANGE", "FACILITY_EXPANSION"]:
            raw = read_json(DATA / "samples/extract-v1.json")
            raw["events"][0]["kind"] = kind
            self.assertEqual(Article.model_validate(raw).events[0].kind, kind)
