import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from scripts.novelty import transition, replay, snapshot, project, tied_conflicts
from scripts.research_db import store
from app.forecast import WEIGHTS

T = "2026-12-01T16:00:00+00:00"


class DeltaTests(TestCase):
    def test_signed_changes_and_no_double_discount(self):
        previous = dict(
            group_id="a", state_score=0.6, event_id="e", is_latest=True, ready_at=T
        )
        current = dict(
            event_id="f",
            ready_at="2026-12-02T16:00:00+00:00",
            ticker="NVDA",
            factor_id="F76",
            raw_score=-0.9,
        )
        for kind, value, delta in [
            ("UPDATE", 0.8, 0.2),
            ("UPDATE", 0.3, -0.3),
            ("REVERSAL", -0.8, -1.4),
            ("REPEAT", 0.6, 0),
            ("STALE", 0.6, 0),
            ("UNRESOLVED", None, None),
        ]:
            result = transition(
                current,
                [previous],
                dict(classification=kind, state_score=value, matched_event_id="e"),
            )
            self.assertEqual(result["delta_score"], delta)
        self.assertEqual(
            transition(current, [], dict(classification="NEW", state_score=-0.9))[
                "delta_score"
            ],
            -0.9,
        )
        ambiguous = dict(
            classification="UPDATE", state_score=0.7, matched_event_id="invalid"
        )
        self.assertIsNone(transition(current, [previous], ambiguous)["delta_score"])
        ambiguous.update(matched_event_id="e")
        self.assertIsNone(
            transition(dict(current, ready_at=T), [previous], ambiguous)["delta_score"]
        )

    def test_simultaneous_facts(self):
        from tests.test_novelty import event

        initial = event(eid="a")
        other = event(eid="b", amount="100,000개")
        self.assertFalse(tied_conflicts([initial, other]))
        self.assertFalse(
            tied_conflicts([initial, event(eid="c", amount="30만 개", contract="B")])
        )
        other["facts"].update(subject="메타", periodText=None, newText="30만 개")
        self.assertEqual(len(tied_conflicts([initial, other])), 2)
        self.assertEqual(
            len(tied_conflicts([initial, event(eid="b", change="cancelled")])), 2
        )

    def test_experiment_does_not_publish(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "summary.json").write_text(
                json.dumps(dict(synthetic=False, mode="backfill", novelty_variant="B"))
            )
            with self.assertRaisesRegex(ValueError, "[Ee]xperiment"):
                store(None, p, "backfill")
        self.assertIn("novelty_variant", WEIGHTS)


@skipUnless(os.getenv("TEST_MARKET_DATABASE_URL"), "Requires isolated PostgreSQL")
class ReplayDatabaseTests(TestCase):
    def test_pgvector_ledger_replay_and_export(self):
        import psycopg
        from psycopg.types.json import Jsonb
        from tests.test_novelty import event
        from app.rag import MODEL
        import uuid

        prefix = uuid.uuid4().hex
        with psycopg.connect(os.environ["TEST_MARKET_DATABASE_URL"]) as conn:
            conn.execute("SET TIME ZONE 'UTC'")
            for n, quantity in enumerate(
                ["10만 개", "10만 개", "30만 개", "10만 개", "10만 개"]
            ):
                facts = event(amount=quantity)["facts"]
                batch = prefix + str(n)
                eid = "event-" + batch
                stamp = f"2026-01-0{n+1}T01:00:00+00:00"
                mode = "backfill" if n < 4 else "live"
                score = 0.6 if n != 2 else -0.3
                m = dict(ticker="NVDA", factor_id="F76", value=score, status="SCORED")
                result = dict(
                    synthetic=False,
                    availableAt=stamp,
                    scoredAt=stamp,
                    timeline=mode,
                    events=[
                        dict(
                            eventId=eid,
                            mappings=[
                                m,
                                dict(m, factor_id="F63", status="CALCULATED", value=2),
                            ],
                        )
                    ],
                )
                conn.execute(
                    "INSERT INTO agent2.articles(batch_id,original,result) VALUES (%s,%s,%s)",
                    (batch, Jsonb(dict(publishedAt=stamp)), Jsonb(result)),
                )
                conn.execute(
                    "INSERT INTO agent2.events VALUES (%s,'purchase_change',%s,%s)",
                    (
                        eid,
                        stamp,
                        Jsonb(dict(batch_id=batch, extracted=facts, timeline=mode)),
                    ),
                )
                conn.execute(
                    "INSERT INTO agent2.document_chunks(doc_id,event_id,model,content,embedding) VALUES (%s,%s,%s,'test',%s::vector)",
                    ("event:" + eid, eid, MODEL, "[" + ",".join(["0.1"] * 1536) + "]"),
                )
                if mode == "live":
                    conn.execute(
                        "INSERT INTO factor_api.batches VALUES (%s,'{}')", (batch,)
                    )
                    conn.execute(
                        """INSERT INTO factor_api.observations
                     VALUES (%s,%s,'NVDA','F76',%s,%s,'SCORED','test')""",
                        (batch, eid, stamp, score),
                    )
            live = [
                r for r in snapshot(conn, "live") if r["batch_id"].startswith(prefix)
            ]
            live_run = replay(conn, live, "live")
            self.assertEqual(
                list(project(conn, live_run, live))[0]["classification"], "NEW"
            )
            rows = [
                r
                for r in snapshot(conn, "backfill")
                if r["batch_id"].startswith(prefix)
            ]
            self.assertEqual(len(rows), 8)
            from app.novelty import classify

            def judge(current, candidates, **kw):
                if current["facts"]["newText"] == "30만 개":
                    self.assertTrue(candidates[0]["similarity"] > 0.99)
                    return dict(
                        classification="UPDATE",
                        matched_event_id=candidates[0]["event_id"],
                        state_score=0.8,
                    )
                return classify(current, candidates)

            with patch("scripts.novelty.novelty.classify", side_effect=judge) as mock:
                earlier = replay(conn, rows[:4], "backfill")
                run = replay(conn, rows, "backfill")
                self.assertNotEqual(earlier, run)
                self.assertNotEqual(live_run, run)
                self.assertEqual(
                    conn.execute(
                        """SELECT count(*) FROM agent2.novelty_decisions a
                    JOIN agent2.novelty_decisions b USING(event_id,ticker,factor_id,decided_at)
                    WHERE a.run_id=%s AND b.run_id=%s""",
                        (earlier, run),
                    ).fetchone()[0],
                    2,
                )
                self.assertEqual(run, replay(conn, rows, "backfill"))
                self.assertEqual(mock.call_count, 4)
            result = list(project(conn, run, rows))
            scored = [r for r in result if r["state"] == "SCORED"]
            self.assertEqual(
                [r["classification"] for r in scored],
                ["NEW", "REPEAT", "UPDATE", "STALE"],
            )
            self.assertEqual([r["delta_score"] for r in scored], [0.6, 0, 0.2, 0])
            self.assertEqual([r["factor_value"] for r in scored], [0.6, 0.6, -0.3, 0.6])
            self.assertEqual(
                [r["factor_value"] for r in result if r["factor_id"] == "F63"], [2] * 4
            )
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM agent2.event_groups WHERE run_id=%s", (run,)
                ).fetchone()[0],
                1,
            )
            from io import BytesIO
            import pandas as pd
            from scripts.research_db import write_events
            from research.overnight import score_history, apply_deltas, DELTA_POLICY

            out = BytesIO()
            with patch("scripts.novelty.novelty.classify", side_effect=judge) as model:
                write_events(conn, out, "backfill", delay=5)
                self.assertTrue(all(c.kwargs["use_llm"] for c in model.call_args_list))
                self.assertEqual(model.call_count, 4)
                write_events(conn, BytesIO(), "backfill", delay=5)
                self.assertEqual(model.call_count, 4)
            out.seek(0)
            exported = pd.read_csv(out)
            self.assertTrue(exported.score_policy.eq(DELTA_POLICY).all())
            self.assertTrue(exported.delay_minutes.eq(5).all())
            values = apply_deltas(score_history(exported, "backfill", 5), "backfill")
            self.assertEqual(
                values[values.factor_id == "F76"].factor_value.tolist(),
                [0.6, 0, 0.2, 0],
            )
            conn.rollback()
