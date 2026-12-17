"""Production path from extract-v1 to a committed Live decision and training inputs."""

from datetime import datetime, timezone
from io import BytesIO
import os
from unittest import TestCase, skipUnless
from unittest.mock import patch, MagicMock
from uuid import uuid4

import pandas as pd
from fastapi.testclient import TestClient
from app import database, live_delta
from app.extract import Article, normalize
from app.main import app
from app.novelty import Judgment
from app.schemas import Proposals, NewsResponse
from research.overnight import apply_deltas, score_history
from scripts.research_db import write_events
from tests.test_novelty import event


def request(facts):
    return dict(
        newsId=uuid4().hex,
        source="fixture",
        model="extractor",
        version="extract-v1",
        events=[facts],
    )


def proposal(e, docs, facts):
    return Proposals(
        mappings=[
            dict(
                ticker="META",
                factor_id="F61",
                value=0.6,
                evidence_ids=e.source_ids,
                reason="주문 증가",
            )
        ]
    )


class LiveTests(TestCase):
    def test_preview_exposes_delta_and_no_writes(self):
        body = request(event()["facts"])
        with (
            TestClient(app) as client,
            patch("app.main.MODE", "rag"),
            patch("app.database.connection"),
            patch("app.database.commit_article") as commit,
            patch("app.database.financials_at", return_value={}),
            patch("app.database.news_stats", return_value=[]),
            patch("app.database.relationships", return_value=[]),
            patch("app.database.search", return_value=[]),
            patch("app.rag.propose", side_effect=proposal),
            patch("app.rag.embed", return_value="[1,0]"),
            patch("app.live_delta.forecast", return_value=None),
            patch("scripts.novelty.candidates", return_value=[]),
            patch("app.novelty._judge") as judge,
        ):
            resp = client.post("/v1/news", json=body)
            self.assertEqual(resp.status_code, 200)
            item = NewsResponse.model_validate(resp.json())
            self.assertEqual(item.factorDeltas[0].deltaScore, 0.6)
            self.assertEqual(item.factorDeltas[0].classification, "NEW")
            judge.assert_not_called()
            commit.assert_not_called()

    def test_conflicting_same_time_and_normalized_copy(self):
        def row(eid, amount):
            return dict(event(eid=eid, amount=amount), factor_value=0.6)

        with (
            patch("scripts.novelty.candidates", side_effect=lambda *a: []),
            patch("app.novelty._judge") as judge,
        ):
            for amount, expected in [
                ("100,000개", [0.6, 0]),
                ("30만 개", [None, None]),
            ]:
                values = live_delta.compare_bucket(
                    MagicMock(), [row("a", "10만 개"), row("b", amount)]
                )
                self.assertEqual([x["delta_score"] for _, _, x in values], expected)
            judge.assert_not_called()


@skipUnless(os.getenv("TEST_MARKET_DATABASE_URL"), "Requires isolated PostgreSQL")
class LiveDeltaDatabaseTests(TestCase):
    def test_real_ledger_and_export(self):
        import psycopg
        from contextlib import contextmanager

        initial = event()["facts"]
        changed = event(change="revised from", amount="30만 개", old="10만 개")["facts"]
        cancelled = event(change="cancelled", amount="30만 개")["facts"]

        def judge(current, candidates, usage):
            self.assertEqual(current["factor_id"], "F61")
            head = next(x for x in candidates if x["is_latest"])
            revoke = current["facts"] == cancelled
            return Judgment(
                classification="REVERSAL" if revoke else "UPDATE",
                matched_event_id=head["event_id"],
                previous_quote=head["facts"]["evidence"],
                current_quote=current["facts"]["evidence"],
                changed_fields=["cancellation" if revoke else "quantity"],
                state_score=0.0 if revoke else 0.8,
                reason="contract A",
            )

        with psycopg.connect(
            os.environ["TEST_MARKET_DATABASE_URL"], autocommit=True
        ) as conn:

            @contextmanager
            def transaction():
                with conn.transaction():
                    yield conn

            with (
                conn.transaction(force_rollback=True),
                patch.object(database, "connection", transaction),
                patch("app.novelty._judge", side_effect=judge) as compare,
                patch("app.live_delta.forecast", return_value=None),
                patch.object(live_delta, "lock_session", return_value=None),
            ):
                items = []
                for facts in [initial, initial, changed, initial, cancelled]:
                    a = Article.model_validate(request(facts))
                    stamp = datetime.now(timezone.utc)
                    e = normalize(a, a.events[0], stamp)
                    mapping = proposal(e, [], {}).mappings[0].model_dump()
                    mapping.update(status="SCORED", unit="score")
                    result = dict(
                        version=a.version,
                        batchId=a.key(),
                        availableAt=stamp.isoformat(),
                        timeline="live",
                        synthetic=False,
                        persisted=True,
                        events=[dict(eventId=e.event_id, mappings=[mapping])],
                    )
                    pending = [(e, "[1,0]", facts)]
                    items.append(live_delta.finish_live(a, result, pending))
                    self.assertEqual(
                        live_delta.finish_live(a, result, pending), items[-1]
                    )
                self.assertEqual(compare.call_count, 2)
                self.assertEqual(
                    [b["factorDeltas"][0]["classification"] for b in items],
                    ["NEW", "REPEAT", "UPDATE", "STALE", "REVERSAL"],
                )
                table = database.observations("META")
                self.assertEqual(
                    [r["delta_score"] for r in reversed(table)], [0.6, 0, 0.2, 0, -0.8]
                )
                self.assertTrue(all(r["factor_value"] == 0.6 for r in table))
                out = BytesIO()
                write_events(conn, out, "live")
                out.seek(0)
                rows = pd.read_csv(out)
                values = apply_deltas(score_history(rows), "live")
                self.assertEqual(list(values.factor_value), [0.6, 0, 0.2, 0, -0.8])
