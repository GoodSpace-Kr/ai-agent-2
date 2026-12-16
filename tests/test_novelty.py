import json
import unittest
from unittest.mock import patch

import httpx

from app.novelty import CLASSIFIER_VERSION, classify, contract_ids


def event(eid="now", amount="10만 개", contract="A", change="ordered", old=None):
    facts = dict(
        kind="PURCHASE_CHANGE",
        subject="Meta",
        related=["NVDA"],
        topic="GPU",
        status="OBSERVED",
        direction="UP",
        periodText="2026",
        previousText=old,
        newText=amount,
        evidence=f"Meta {change} {old or ''} {amount} NVDA GPU, contract {contract}, 2026.",
    )
    return dict(
        event_id=eid,
        facts=facts,
        ticker="NVDA",
        factor_id="F76",
        ready_at="2026-01-03T00:00:00Z",
        raw_score=-0.3,
    )


def candidate(**kwargs):
    return dict(
        event(**kwargs),
        group_id="group",
        similarity=0.9999,
        state_score=0.6,
        is_latest=True,
        ready_at="2026-01-01T00:00:00Z",
    )


class NoveltyTests(unittest.TestCase):
    def setUp(self):
        self.prior = candidate(eid="prior")
        self.current = event(amount="30만 개", change="revised from", old="10만 개")
        self.reply = dict(
            classification="UPDATE",
            matched_event_id="prior",
            previous_quote=self.prior["facts"]["evidence"],
            current_quote=self.current["facts"]["evidence"],
            changed_fields=["quantity"],
            state_score=0.8,
            reason="동일 계약 수량 정정",
        )

    def decide(self, **overrides):
        reply = json.dumps({**self.reply, **overrides})
        response = httpx.Response(
            200,
            json=dict(
                status="completed",
                usage=dict(input_tokens=150, output_tokens=40),
                output=[
                    dict(type="message", content=[dict(type="output_text", text=reply)])
                ],
            ),
        )
        with (
            patch("app.openai_chat.read_key", return_value="fake"),
            patch("app.openai_chat.httpx.post", return_value=response) as post,
        ):
            result = classify(self.current, [self.prior], use_llm=True)
            if post.called:
                body = post.call_args.kwargs["json"]
                self.assertFalse(body["store"])
                self.assertTrue(body["text"]["format"]["strict"])
                self.assertNotIn("raw_score", body["input"])
        return result

    def test_initial_and_independent(self):
        for candidates in ([], [candidate(eid="b", contract="B")]):
            result = classify(event(), candidates)
            self.assertEqual(result["classification"], "NEW")
            self.assertEqual(result["state_score"], -0.3)
            self.assertEqual(result["classifier_version"], CLASSIFIER_VERSION)
        self.assertEqual(
            contract_ids(dict(evidence="계약 A, contract #PO-123")), {"A", "PO-123"}
        )
        self.assertFalse(contract_ids(dict(evidence="contract was signed")))

    def test_deterministic_match_and_old_version(self):
        latest = candidate(eid="latest", amount="30만 개")
        self.prior["is_latest"] = False
        latest["state_score"] = 0.8
        for amount, label in (("100,000개", "STALE"), ("30만 개", "REPEAT")):
            result = classify(event(amount=amount), [self.prior, latest], use_llm=True)
            self.assertEqual(result["classification"], label)
            self.assertEqual(result["state_score"], 0.8)
        self.assertEqual(
            classify(self.current, [self.prior, latest])["classification"], "UNRESOLVED"
        )

    def test_unmatched_revision_is_not_an_initial_score(self):
        for item in [self.current, event(change="cancelled"), event(change="정정")]:
            for history in ([], [candidate(contract="B")]):
                self.assertEqual(
                    classify(item, history)["classification"], "UNRESOLVED"
                )

    def test_similarity_is_not_proof(self):
        for item in (
            self.current,
            event(change="ordered an additional"),
            event(amount="10만 달러"),
        ):
            self.assertEqual(
                classify(item, [self.prior])["classification"], "UNRESOLVED"
            )

    def test_comparable_full_state(self):
        result = self.decide()
        self.assertEqual(result["classification"], "UPDATE")
        self.assertEqual(result["state_score"], 0.8)
        self.assertEqual(result["changed_fields"], ["quantity"])
        self.assertEqual(result["quantity_change"]["difference"], "200000")
        self.assertEqual(result["usage"]["input_tokens"], 150)
        json.dumps(result, allow_nan=False)

    def test_unsupported_claims(self):
        for invalid in (
            dict(previous_quote="missing"),
            dict(current_quote="Meta"),
            dict(matched_event_id="other"),
            dict(state_score=2),
            dict(changed_fields=[]),
            dict(classification="REPEAT", changed_fields=[]),
            dict(classification="REVERSAL", changed_fields=["cancellation"]),
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.decide(**invalid)["classification"], "UNRESOLVED")
        for change in (
            dict(amount="30만 달러"),
            dict(amount="30만 개", old="20만 개"),
            dict(amount="30만 개", change="ordered"),
        ):
            self.current = event(**change)
            self.assertEqual(
                self.decide(current_quote=self.current["facts"]["evidence"])[
                    "classification"
                ],
                "UNRESOLVED",
            )

    def test_paraphrase_and_cancellation(self):
        for text, label, fields, state in (
            ("purchased", "REPEAT", [], 0.6),
            ("cancelled", "REVERSAL", ["cancellation"], 0.0),
        ):
            self.current = event(change=text)
            result = self.decide(
                current_quote=self.current["facts"]["evidence"],
                classification=label,
                changed_fields=fields,
                state_score=state,
            )
            self.assertEqual(result["classification"], label)
            self.assertEqual(result["state_score"], state)

    def test_api_failure_is_unresolved(self):
        with patch("app.openai_chat.read_key", side_effect=RuntimeError("secret")):
            result = classify(self.current, [self.prior], use_llm=True)
        self.assertEqual(result["classification"], "UNRESOLVED")
        self.assertIsNone(result["state_score"])
        self.assertNotIn("secret", str(result))

    def test_numbers_are_not_contracts(self):
        self.assertFalse(contract_ids(dict(evidence="GPU 계약 10만 개")))
        self.assertEqual(contract_ids(dict(evidence="계약 번호 1003")), {"1003"})

    def test_model_cannot_turn_ambiguous_claim_into_fact(self):
        for change, label, fields, score in (
            ("revised to an additional", "UPDATE", ["quantity"], 0.8),
            (
                "did not cancel but later denied it was cancelled",
                "REVERSAL",
                ["cancellation"],
                0,
            ),
            ("ordered an additional", "REPEAT", [], None),
        ):
            amount = "30만 개" if label == "UPDATE" else "10만 개"
            self.current = event(change=change, amount=amount)
            result = self.decide(
                classification=label,
                changed_fields=fields,
                state_score=score,
                current_quote=self.current["facts"]["evidence"],
            )
            self.assertEqual(result["classification"], "UNRESOLVED")

    def test_status_transition_and_future_candidate(self):
        self.prior["facts"]["status"] = "PLANNED"
        self.current = event(change="confirmed")
        response = dict(
            changed_fields=["status"], current_quote=self.current["facts"]["evidence"]
        )
        self.assertEqual(self.decide(**response)["classification"], "UPDATE")
        self.prior["ready_at"] = "2026-01-10T00:00:00Z"
        self.assertEqual(self.decide(**response)["classification"], "UNRESOLVED")

    def test_unrelated_buyers_and_known_periods(self):
        current = event(contract="")
        for key, new in (("subject", "Microsoft"), ("periodText", "2027")):
            prior = candidate(eid="prior", contract="")
            facts = prior["facts"]
            facts["evidence"] = facts["evidence"].replace(facts[key], new)
            facts[key] = new
            self.assertEqual(classify(current, [prior])["classification"], "NEW")
        self.assertEqual(
            classify(current, [prior, candidate(eid="alias", contract="")])[
                "classification"
            ],
            "REPEAT",
        )

    def test_independent_transaction_without_word_separate(self):
        self.current = event(change="signed a second order for", contract="")
        self.prior = candidate(eid="prior", contract="")
        result = self.decide(
            classification="NEW",
            matched_event_id=None,
            previous_quote=None,
            current_quote=self.current["facts"]["evidence"],
            state_score=None,
            changed_fields=[],
        )
        self.assertEqual(result["classification"], "NEW")
