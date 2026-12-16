import json
import io
import sys
from contextlib import redirect_stdout
from unittest import TestCase
from unittest.mock import patch
import httpx
from app.catalog import DATA,read_json
from scripts.ingest import main


class IngressTest(TestCase):
    def test_raw_extraction(self):
        example=read_json(DATA/"samples/extract-v1.json")
        raw=dict(newsId=example["newsId"], source="synthetic", title="Investment",
                 publishedAt="2026-12-15T00:00:00Z",
                 content=" ".join(r["evidence"] for r in example["events"]))
        url="http://127.0.0.1:8000/v1/extract"
        response=httpx.Response(200,request=httpx.Request("POST",url),
                                json=dict(example,publishedAt=raw["publishedAt"],inputHash="a"*64))
        buf=io.StringIO()
        with patch.object(sys,"argv",["ingest","-","--raw"]),patch("sys.stdin",io.StringIO(json.dumps(raw))),patch("httpx.post",return_value=response) as post,redirect_stdout(buf):
            main()
        self.assertEqual(post.call_args.args[0],url)
        result=json.loads(buf.getvalue())
        self.assertEqual(result["extractorModel"],"qwen3-8b")
        self.assertEqual(len(result["events"]),2)
