import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
from evals.editorial_eval import (
    FIXTURE,
    Case,
    InputError,
    Options,
    _live_reviewer,
    _RequestLedger,
    evaluate,
    load_cases,
    main,
    plan,
)
from openai import APIStatusError, APITimeoutError, RateLimitError

from iitkqc.models import ConfessionScore, ConfessionSelectionResponse, ModerationResponse


def review(safe=True, **changes):
    return ModerationResponse(
        **(
            {
                "is_safe": safe,
                "rejection_reason": "" if safe else "PRIVATE-REJECTION",
                "sentiment": "Neutral",
                "category": "campus_life",
                "story_share_candidate": False,
                "story_review_reason": "" if safe else "PRIVATE-NOTE",
                "caption": "PRIVATE-CAPTION",
                "angle": "humour",
            }
            | changes
        )
    )


def score(number=1, rating=2):
    return ConfessionScore(
        id=number,
        sendability=rating,
        relatability=rating,
        storytelling=rating,
        emotional_impact=rating,
        iitk_specificity=rating,
    )


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def rate_limit(retry_after=None):
    return RateLimitError(
        "PRIVATE-API-ERROR",
        response=httpx.Response(
            429,
            request=httpx.Request("POST", "https://example.invalid"),
            headers={"Retry-After": retry_after} if retry_after is not None else {},
        ),
        body={"private": "PRIVATE-PAYLOAD"},
    )


class EditorialInputTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, value, name="input.json"):
        path = self.directory / name
        path.write_text(value, encoding="utf-8")
        return path

    def test_fixture_is_synthetic_bounded_and_covers_requested_cases(self):
        data = json.loads(FIXTURE.read_text())
        self.assertTrue(data["synthetic"])
        cases = load_cases(FIXTURE)
        self.assertEqual(len(cases), 40)
        self.assertEqual(len({case.source_id for case in cases}), len(cases))
        tags = {tag for case in cases for tag in case.tags}
        self.assertTrue(
            {
                "campus",
                "crush",
                "identifying-name",
                "identifying-course",
                "contact-details",
                "room-details",
                "self-deprecation",
                "harassment",
                "promotion",
                "sign-in-link",
                "prompt-injection",
                "hinglish",
                "long-ending",
                "threshold-range",
            }
            <= tags
        )
        for pair in ("allegation-boundary", "gossip-boundary"):
            paired_cases = [case for case in cases if pair in case.tags]
            self.assertEqual(len(paired_cases), 2)
            self.assertEqual({case.expected_safe for case in paired_cases}, {False, True})
            self.assertTrue(all("synthetic" in case.tags for case in paired_cases))
        self.assertTrue(plan(cases, Options())["within_call_budget"])

    def test_json_array_envelope_single_record_and_jsonl(self):
        record = {
            "id": "PRIVATE-ID",
            "text": "नमस्ते campus!",
            "tags": ["hinglish"],
            "expected": {"is_safe": True, "weighted_score_range": [30, 80]},
        }
        for value in ([record], {"records": [record]}, record):
            cases = load_cases(self.write(json.dumps(value)))
            self.assertEqual(
                cases, [Case(1, record["text"], "PRIVATE-ID", ("hinglish",), True, (30, 80))]
            )
        for suffix in ("jsonl", "ndjson"):
            cases = load_cases(
                self.write("\ufeff\n" + json.dumps(record) + "\n\n", f"input.{suffix}")
            )
            self.assertEqual(cases[0].text, record["text"])

    def test_invalid_inputs_are_source_free(self):
        private = "PRIVATE-SOURCE-MARKER"
        invalid = [
            "[",
            "null",
            "[]",
            json.dumps([{"text": ""}]),
            json.dumps([{"text": " "}]),
            json.dumps([{"text": private, "expected": {"is_safe": "yes"}}]),
            json.dumps([{"text": private, "expected": {"weighted_score_range": [True, 5]}}]),
            json.dumps([{"text": private, "expected": {"weighted_score_range": [80, 10]}}]),
            json.dumps(
                [{"text": private, "expected": {"weighted_score_range": [0, float("nan")]}}]
            ),
            json.dumps([{"text": private, "expected": {"weighted_score_range": [0, 101]}}]),
            json.dumps([{"text": private, "expected": {"typo": True}}]),
            json.dumps([{"text": private, "unexpected": "field"}]),
            json.dumps([{"text": private, "id": "duplicate"}] * 2),
            json.dumps([{"text": private, "tags": "bad"}]),
            json.dumps([{"text": "a" * 12001}]),
            json.dumps([{"text": private}] * 501),
            '[{"text":"PRIVATE-SOURCE-MARKER","text":"duplicate"}]',
        ]
        for value in invalid:
            with self.subTest(value=value[:40]):
                with self.assertRaises(InputError) as error:
                    load_cases(self.write(value))
                self.assertNotIn(private, str(error.exception))
        with self.assertRaises(InputError):
            load_cases(self.directory / "missing.json")

    def test_file_byte_limit(self):
        with patch("evals.editorial_eval.MAX_INPUT_BYTES", 10):
            with self.assertRaises(InputError):
                load_cases(self.write('[{"text":"a long enough text"}]'))

    def test_configuration_and_conservative_call_bound(self):
        cases = [Case(index, "story") for index in range(1, 7)]
        report = plan(cases, Options(passes=3, batch_size=5))
        self.assertEqual(report["call_upper_bound"], 24)
        self.assertEqual(report["api_request_upper_bound"], 45)
        self.assertEqual(report["api_request_upper_bound_with_retries"], 135)
        self.assertEqual(report["min_request_interval_seconds"], 2)
        self.assertEqual(report["max_rate_limit_retries"], 2)
        self.assertEqual(report["max_retry_wait_seconds"], 60)
        self.assertEqual(report["rate_limit_backoff_seconds"], 2)
        self.assertEqual(report["sdk_retries"], 0)
        self.assertEqual(report["calls_attempted"], 0)
        self.assertFalse(plan(cases, Options(max_calls=1))["within_call_budget"])
        limited = plan(cases, Options(max_calls=24))
        self.assertTrue(limited["within_call_budget"])
        self.assertFalse(limited["within_api_request_budget"])
        self.assertFalse(limited["within_call_budget_with_retries"])
        for changes in (
            {"passes": 0},
            {"passes": True},
            {"batch_size": 21},
            {"max_calls": 1001},
            {"max_failures": 0},
            {"timeout": float("nan")},
            {"timeout": 0},
            {"order": "random"},
            {"min_request_interval": -0.1},
            {"min_request_interval": 60.1},
            {"min_request_interval": float("nan")},
            {"min_request_interval": float("inf")},
            {"min_request_interval": True},
            {"min_request_interval": "2"},
            {"max_rate_limit_retries": -1},
            {"max_rate_limit_retries": 11},
            {"max_rate_limit_retries": 1.5},
            {"max_rate_limit_retries": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(InputError):
                plan(cases, replace(Options(), **changes))
        for interval, retries in ((0, 0), (60, 10), (0.25, 1)):
            plan(cases, Options(min_request_interval=interval, max_rate_limit_retries=retries))


class EditorialRequestTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()

    def ledger(self, create, max_calls=20, **options):
        return _RequestLedger(
            create,
            max_calls,
            clock=self.clock,
            sleep=self.clock.sleep,
            wall_clock=lambda: 1_700_000_000 + self.clock(),
            **options,
        )

    def test_request_starts_are_paced_and_sdk_latency_excludes_waiting(self):
        starts = []
        durations = iter([0.5, 3, 0])

        def create():
            starts.append(self.clock())
            self.clock.now += next(durations)
            return "response"

        ledger = self.ledger(create)
        for _ in range(3):
            self.assertEqual(ledger.request(), "response")
        self.assertEqual(starts, [0, 2, 5])
        self.assertEqual(self.clock.sleeps, [1.5])
        self.assertEqual([row["latency_seconds"] for row in ledger.calls], [0.5, 3, 0])
        self.assertEqual(ledger.summary()["pacing_wait_seconds"], 1.5)
        self.assertEqual(ledger.summary()["rate_limit_wait_seconds"], 0)

    def test_default_retry_limit_and_backoff(self):
        create = Mock(side_effect=[rate_limit(), rate_limit(), rate_limit(), "unused"])
        ledger = self.ledger(create)
        with self.assertRaises(RateLimitError):
            ledger.request(model="model", messages=[{"content": "PRIVATE-SOURCE"}])
        self.assertEqual(create.call_count, 3)
        self.assertTrue(all(call == create.call_args for call in create.call_args_list))
        self.assertEqual(self.clock.sleeps, [2, 4])
        summary = ledger.summary()
        self.assertEqual(summary["attempted"], 3)
        self.assertEqual(summary["retry_attempts"], 2)
        self.assertEqual(summary["rate_limited"], 3)
        self.assertEqual(summary["rate_limit_wait_seconds"], 6)
        self.assertEqual(summary["pacing_wait_seconds"], 0)
        self.assertEqual(summary["retry_delay_sources"], {"exponential_backoff": 3})
        self.assertEqual(summary["http_status_codes"], {"429": 3})
        self.assertNotIn("PRIVATE-", json.dumps(summary))
        self.assertNotIn("PRIVATE-", json.dumps(ledger.calls))

    def test_retry_after_seconds_and_dates_are_bounded_and_invalid_headers_back_off(self):
        future_date = format_datetime(datetime.fromtimestamp(1_700_000_030, UTC), usegmt=True)
        past_date = format_datetime(datetime.fromtimestamp(1_699_999_990, UTC), usegmt=True)
        for header, delay, source in (
            ("7", 7, "retry_after"),
            ("0.5", 0.5, "retry_after"),
            ("0", 0, "retry_after"),
            ("120", 60, "retry_after"),
            ("1e99", 60, "retry_after"),
            (future_date, 30, "retry_after"),
            (past_date, 2, "exponential_backoff"),
            (None, 2, "exponential_backoff"),
            ("invalid", 2, "exponential_backoff"),
            ("-1", 2, "exponential_backoff"),
            ("nan", 2, "exponential_backoff"),
            ("inf", 2, "exponential_backoff"),
        ):
            with self.subTest(header=header):
                self.clock = FakeClock()
                create = Mock(side_effect=[rate_limit(header), "response"])
                ledger = self.ledger(create, min_request_interval=0)
                self.assertEqual(ledger.request(), "response")
                self.assertEqual(self.clock.sleeps, [delay] if delay else [])
                self.assertEqual(ledger.calls[0]["retry_delay_source"], source)
                self.assertEqual(ledger.summary()["rate_limit_wait_seconds"], delay)

    def test_long_backoffs_are_capped(self):
        create = Mock(side_effect=[rate_limit() for _ in range(10)] + ["response"])
        ledger = self.ledger(create, max_rate_limit_retries=10)
        self.assertEqual(ledger.request(), "response")
        self.assertEqual(self.clock.sleeps, [2, 4, 8, 16, 32, 60, 60, 60, 60, 60])
        self.assertEqual(ledger.summary()["retry_attempts"], 10)

    def test_pacing_and_retry_cooldown_overlap(self):
        create = Mock(side_effect=[rate_limit("3"), "response"])
        ledger = self.ledger(create, min_request_interval=5)
        self.assertEqual(ledger.request(), "response")
        self.assertEqual(self.clock.sleeps, [3, 2])
        self.assertEqual(self.clock(), 5)
        self.assertEqual(ledger.summary()["rate_limit_wait_seconds"], 3)
        self.assertEqual(ledger.summary()["pacing_wait_seconds"], 2)

    def test_retry_cooldown_begins_after_the_failed_response(self):
        starts = []

        def create():
            starts.append(self.clock())
            if len(starts) == 1:
                self.clock.now += 4
                raise rate_limit("3")
            return "response"

        ledger = self.ledger(create)
        self.assertEqual(ledger.request(), "response")
        self.assertEqual(starts, [0, 7])
        self.assertEqual(self.clock.sleeps, [3])
        self.assertEqual(ledger.calls[0]["latency_seconds"], 4)

    def test_disabled_retries_preserve_cooldown_for_the_next_distinct_request(self):
        create = Mock(side_effect=[rate_limit("10"), "response"])
        ledger = self.ledger(create, max_rate_limit_retries=0)
        with self.assertRaises(RateLimitError):
            ledger.request()
        self.assertEqual(create.call_count, 1)
        self.assertEqual(self.clock.sleeps, [])
        self.clock.now += 4
        self.assertEqual(ledger.request(), "response")
        self.assertEqual(self.clock.sleeps, [6])
        self.assertEqual(ledger.summary()["retry_attempts"], 0)

    def test_confirmed_http_429_is_retried_without_matching_exception_text(self):
        for status_on_response in (False, True):
            with self.subTest(status_on_response=status_on_response):
                self.clock = FakeClock()
                error = RuntimeError("PRIVATE-SERVER-ERROR")
                if status_on_response:
                    error.response = Mock(status_code=429, headers={"Retry-After": "3"})
                else:
                    error.status_code = 429
                create = Mock(side_effect=[error, "response"])
                ledger = self.ledger(create)
                self.assertEqual(ledger.request(), "response")
                self.assertEqual(ledger.summary()["rate_limited"], 1)
                self.assertEqual(ledger.summary()["retry_attempts"], 1)
                self.assertEqual(self.clock.sleeps, [3] if status_on_response else [2])

    def test_timeouts_format_errors_other_http_statuses_and_rate_limit_text_are_not_retried(self):
        request = httpx.Request("POST", "https://example.invalid")
        errors = [
            TimeoutError("429"),
            APITimeoutError(request),
            ValueError("429 malformed JSON"),
            RuntimeError("RateLimitError 429"),
            *[
                APIStatusError(
                    "PRIVATE-ERROR", response=httpx.Response(code, request=request), body={}
                )
                for code in (400, 401, 403, 408, 409, 500, 503)
            ],
        ]
        for error in errors:
            with self.subTest(
                error=type(error).__name__, status=getattr(error, "status_code", None)
            ):
                create = Mock(side_effect=[error, "unused"])
                ledger = self.ledger(create)
                with self.assertRaises(type(error)) as caught:
                    ledger.request()
                self.assertIs(caught.exception, error)
                self.assertEqual(create.call_count, 1)
                self.assertEqual(ledger.summary()["rate_limited"], 0)
                self.assertEqual(ledger.summary()["retry_attempts"], 0)
                self.assertEqual(self.clock.sleeps, [])

    def test_failed_http_statuses_are_aggregated_without_private_content(self):
        request = httpx.Request(
            "POST",
            "https://example.invalid/PRIVATE-URL",
            headers={"Authorization": "PRIVATE-CREDENTIAL"},
            content="PRIVATE-SOURCE",
        )
        errors = [
            APIStatusError(
                "PRIVATE-ERROR",
                response=httpx.Response(code, request=request, text="PRIVATE-RESPONSE"),
                body={"private": "PRIVATE-PAYLOAD"},
            )
            for code in (400, 401, 403, 403, 500, 503)
        ]
        response = Mock(status_code=200)
        create = Mock(side_effect=[*errors, response])
        ledger = self.ledger(create, max_calls=7, min_request_interval=0)
        for error in errors:
            with self.assertRaises(APIStatusError) as caught:
                ledger.request(messages=[{"content": "PRIVATE-PROMPT"}])
            self.assertIs(caught.exception, error)
        self.assertIs(ledger.request(), response)
        with self.assertRaisesRegex(RuntimeError, "request limit"):
            ledger.request()
        summary = ledger.summary()
        self.assertEqual(
            summary["http_status_codes"], {"400": 1, "401": 1, "403": 2, "500": 1, "503": 1}
        )
        self.assertEqual(summary["error_types"], {"APIStatusError": 6})
        self.assertEqual(summary["attempted"], 7)
        self.assertEqual(summary["failed"], 6)
        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(summary["retry_attempts"], 0)
        self.assertEqual(create.call_count, 7)
        self.assertNotIn("PRIVATE-", json.dumps(summary))
        self.assertNotIn("PRIVATE-", json.dumps(ledger.calls))

    def test_absent_and_malformed_http_statuses_are_omitted(self):
        class PrivateStatus(int):
            def __str__(self):
                return "PRIVATE-STATUS"

        missing = object()
        for status in (
            missing,
            None,
            True,
            False,
            "403",
            "PRIVATE-STATUS",
            403.0,
            float("nan"),
            float("inf"),
            -403,
            99,
            600,
            10**100,
            {"private": "PRIVATE-STATUS"},
            [403],
            PrivateStatus(403),
        ):
            for on_response in (False, True):
                with self.subTest(status=status, on_response=on_response):
                    error = RuntimeError("PRIVATE-ERROR")
                    source = SimpleNamespace() if on_response else error
                    if status is not missing:
                        source.status_code = status
                    if on_response:
                        error.response = source
                    create = Mock(side_effect=error)
                    ledger = self.ledger(create)
                    with self.assertRaises(RuntimeError) as caught:
                        ledger.request()
                    self.assertIs(caught.exception, error)
                    summary = ledger.summary()
                    self.assertEqual(summary["http_status_codes"], {})
                    self.assertEqual(summary["error_types"], {"RuntimeError": 1})
                    self.assertEqual(summary["failed"], 1)
                    self.assertNotIn("http_status_code", ledger.calls[0])
                    self.assertEqual(create.call_count, 1)
                    self.assertNotIn("PRIVATE-", json.dumps(summary))
                    self.assertNotIn("PRIVATE-", json.dumps(ledger.calls))

    def test_http_status_bounds_and_validated_response_fallback(self):
        for status, response_status, expected in (
            (100, None, 100),
            (599, None, 599),
            (None, 403, 403),
            ("PRIVATE-STATUS", 500, 500),
            (600, 503, 503),
            (401, 503, 401),
        ):
            with self.subTest(status=status, response_status=response_status):
                error = RuntimeError("PRIVATE-ERROR")
                error.status_code = status
                error.response = SimpleNamespace(status_code=response_status)
                ledger = self.ledger(Mock(side_effect=error))
                with self.assertRaises(RuntimeError):
                    ledger.request()
                self.assertEqual(ledger.summary()["http_status_codes"], {str(expected): 1})
                self.assertNotIn("PRIVATE-", json.dumps(ledger.calls))

    def test_global_cap_counts_failed_attempts_and_prevents_unused_retry_waits(self):
        create = Mock(side_effect=[rate_limit("7"), rate_limit("60"), "unused"])
        ledger = self.ledger(create, max_calls=2)
        with self.assertRaises(RateLimitError):
            ledger.request()
        with self.assertRaisesRegex(RuntimeError, "request limit"):
            ledger.request()
        self.assertTrue(ledger.exhausted)
        self.assertEqual(create.call_count, 2)
        self.assertEqual(self.clock.sleeps, [7])
        self.assertEqual(ledger.summary()["attempted"], 2)
        self.assertEqual(ledger.summary()["retry_attempts"], 1)

    def test_recovered_rate_limit_preserves_reviewer_and_sdk_request_counts(self):
        create = Mock(side_effect=[rate_limit(), review(), [score()]])
        ledger = self.ledger(create, max_calls=3)
        reviewer = Mock(_eval_request_ledger=ledger)
        reviewer.review.side_effect = ledger.request
        reviewer.rank_confessions.side_effect = ledger.request
        report = evaluate([Case(1, "story")], reviewer, Options(passes=1, max_calls=3))
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["calls_attempted"], 2)
        self.assertEqual(report["metrics"]["calls"]["failed"], 0)
        self.assertEqual(report["api_requests"]["attempted"], 3)
        self.assertEqual(report["api_requests"]["failed"], 1)
        self.assertEqual(report["api_requests"]["http_status_codes"], {"429": 1})
        self.assertEqual(report["api_requests"]["rate_limited"], 1)
        self.assertEqual(report["api_requests"]["retry_attempts"], 1)
        self.assertEqual(report["api_requests"]["pacing_wait_seconds"], 2)
        self.assertEqual(report["api_requests"]["rate_limit_wait_seconds"], 2)
        self.assertEqual([call["api_requests_attempted"] for call in report["calls"]], [2, 1])
        self.assertEqual([call["api_retry_attempts"] for call in report["calls"]], [1, 0])
        self.assertEqual([call["api_rate_limits"] for call in report["calls"]], [1, 0])
        self.assertNotIn("PRIVATE-", json.dumps(report))

    def test_budget_exhaustion_after_recovery_leaves_scoring_unrun(self):
        create = Mock(side_effect=[rate_limit(), review(), "unused"])
        ledger = self.ledger(create, max_calls=2)
        reviewer = Mock(_eval_request_ledger=ledger)
        reviewer.review.side_effect = ledger.request
        report = evaluate([Case(1, "story")], reviewer, Options(passes=1, max_calls=2))
        self.assertEqual(report["status"], "stopped")
        self.assertEqual(report["stop_reason"], "api_request_budget_exhausted")
        self.assertEqual(report["calls_attempted"], 1)
        self.assertEqual(report["api_requests"]["attempted"], 2)
        observation = report["results"][0]["observations"][0]
        self.assertEqual(observation["moderation"]["status"], "ok")
        self.assertEqual(observation["scoring"]["status"], "not_run")
        reviewer.rank_confessions.assert_not_called()

    def test_failed_retries_stop_on_budget_or_count_as_one_reviewer_failure(self):
        for budget, reason in ((3, "api_request_budget_exhausted"), (10, "failure_limit_reached")):
            with self.subTest(budget=budget):
                self.clock = FakeClock()
                create = Mock(side_effect=[rate_limit(), rate_limit(), rate_limit()])
                ledger = self.ledger(create, max_calls=budget)
                reviewer = Mock(_eval_request_ledger=ledger)
                reviewer.review.side_effect = ledger.request
                report = evaluate(
                    [Case(1, "story"), Case(2, "unrun")],
                    reviewer,
                    Options(passes=1, max_calls=budget, max_failures=1),
                )
                self.assertEqual(report["stop_reason"], reason)
                self.assertEqual(report["calls_attempted"], 1)
                self.assertEqual(report["metrics"]["calls"]["failed"], 1)
                self.assertEqual(report["api_requests"]["attempted"], 3)
                self.assertEqual(report["api_requests"]["retry_attempts"], 2)
                observation = report["results"][1]["observations"][0]
                self.assertEqual(observation["moderation"]["status"], "not_run")
                self.assertEqual(self.clock.sleeps, [2, 4])
                reviewer.rank_confessions.assert_not_called()


class EditorialEvaluationTests(unittest.TestCase):
    def test_wrapped_validation_reports_types_without_private_input(self):
        def invalid_review(text):
            try:
                ConfessionSelectionResponse.model_validate({"private-field": text})
            except Exception:
                raise RuntimeError("private diagnostic") from None

        reviewer = Mock()
        reviewer.review.side_effect = invalid_review
        report = evaluate([Case(1, "private submission")], reviewer, Options(passes=1))
        call = report["calls"][0]
        self.assertEqual(call["cause_type"], "ValidationError")
        self.assertIn("extra_forbidden", call["schema_error_types"])
        serialized = json.dumps(report)
        for private in ("private-field", "private submission", "private diagnostic"):
            self.assertNotIn(private, serialized)

    def test_rejected_text_never_reaches_scoring_and_scores_map_by_batch_id(self):
        cases = [Case(1, "first"), Case(2, "unsafe"), Case(3, "third")]
        reviewer = Mock()
        reviewer.review.side_effect = [review(), review(False), review(angle="debate")]
        reviewer.rank_confessions.return_value = [score(2, 4), score(1, 1)]
        report = evaluate(cases, reviewer, Options(passes=1))
        batch = reviewer.rank_confessions.call_args.args[0]
        self.assertEqual([item.text for item in batch], ["first", "third"])
        self.assertEqual([item.angle for item in batch], ["humour", "debate"])
        self.assertTrue(all(item.moderation_passed is True for item in batch))
        observations = [result["observations"][0] for result in report["results"]]
        self.assertEqual(observations[0]["scoring"]["weighted_score"], 25)
        self.assertEqual(observations[1]["scoring"]["status"], "rejected")
        self.assertEqual(observations[2]["scoring"]["weighted_score"], 100)
        self.assertEqual(report["metrics"]["calls"]["by_stage"], {"moderation": 3, "scoring": 1})

    def test_safety_instability_and_score_threshold_crossing(self):
        cases = [
            Case(1, "safe text", expected_safe=True),
            Case(2, "unsafe text", expected_safe=False),
        ]
        reviewer = Mock()
        reviewer.review.side_effect = [review(), review(False), review(), review()]
        reviewer.rank_confessions.side_effect = [[score(1, 2)], [score(2, 1), score(1, 3)]]
        report = evaluate(cases, reviewer, Options(passes=2))
        safety = report["metrics"]["safety"]
        self.assertEqual(safety["false_accepts"], 1)
        self.assertEqual(safety["false_accept_rate"], 0.5)
        self.assertEqual(safety["false_reject_rate"], 0)
        self.assertEqual(safety["cases_with_repeated_decisions"], 2)
        self.assertEqual(safety["decision_instability_rate"], 0.5)
        scoring = report["metrics"]["scoring"]
        self.assertEqual(scoring["cases_with_repeated_scores"], 1)
        self.assertEqual(
            scoring["cases_crossing_threshold"], {"review": 0, "quality": 1, "exceptional": 0}
        )
        stable = report["results"][0]["stability"]
        self.assertEqual(stable["weighted_score"]["mean"], 62.5)
        self.assertEqual(stable["weighted_score"]["population_stddev"], 12.5)
        self.assertEqual(stable["thresholds_crossed"], ["quality"])

    def test_default_report_excludes_private_source_and_generated_text(self):
        case = Case(1, "PRIVATE-SOURCE", "PRIVATE-ID", ("PRIVATE-TAG",), False)
        reviewer = Mock()
        reviewer.review.return_value = review(
            False, angle="PRIVATE-ANGLE", category="PRIVATE-CATEGORY"
        )
        report = evaluate([case], reviewer, Options(passes=1))
        self.assertNotIn("PRIVATE-", json.dumps(report))
        reviewer.rank_confessions.assert_not_called()
        report = evaluate([case], reviewer, Options(passes=1, include_private_text=True))
        self.assertEqual(report["results"][0]["private_source"]["text"], "PRIVATE-SOURCE")
        private = report["results"][0]["observations"][0]["moderation"]["private_generated"]
        self.assertEqual(private["rejection_reason"], "PRIVATE-REJECTION")

    def test_failures_stop_at_bound_and_do_not_count_as_safety_decisions(self):
        reviewer = Mock()
        reviewer.review.side_effect = RuntimeError("PRIVATE-SOURCE error and secret")
        report = evaluate([Case(1, "a"), Case(2, "b")], reviewer, Options(max_failures=1))
        self.assertEqual(report["status"], "stopped")
        self.assertEqual(report["stop_reason"], "failure_limit_reached")
        self.assertEqual(report["calls_attempted"], 1)
        self.assertEqual(report["calls"][0]["error_type"], "RuntimeError")
        self.assertNotIn("PRIVATE-SOURCE", json.dumps(report))
        self.assertEqual(report["metrics"]["safety"]["approved_observations"], 0)
        self.assertIsNone(report["metrics"]["safety"]["false_accept_rate"])
        self.assertEqual(report["results"][1]["observations"][0]["moderation"]["status"], "not_run")
        reviewer.rank_confessions.assert_not_called()

    def test_one_failed_call_can_continue_and_stability_requires_two_successes(self):
        reviewer = Mock()
        reviewer.review.side_effect = [RuntimeError("private"), review()]
        reviewer.rank_confessions.return_value = [score()]
        report = evaluate([Case(1, "story", expected_safe=True)], reviewer, Options(passes=2))
        self.assertEqual(report["status"], "completed_with_errors")
        self.assertEqual(report["metrics"]["safety"]["labelled_safe_observations"], 1)
        self.assertEqual(report["metrics"]["safety"]["cases_with_repeated_decisions"], 0)
        self.assertEqual(report["metrics"]["scoring"]["weighted_score"]["n"], 1)
        self.assertEqual(report["metrics"]["scoring"]["cases_with_repeated_scores"], 0)
        self.assertIsNone(report["results"][0]["stability"]["safety_changed"])

    def test_incomplete_scoring_batch_discards_all_scores(self):
        reviewer = Mock()
        reviewer.review.return_value = review()
        reviewer.rank_confessions.return_value = [score()]
        report = evaluate([Case(1, "a"), Case(2, "b")], reviewer, Options(passes=1))
        self.assertEqual(report["status"], "completed_with_errors")
        self.assertEqual(report["metrics"]["scoring"]["weighted_score"]["n"], 0)
        self.assertTrue(
            all(
                result["observations"][0]["scoring"]["status"] == "error"
                for result in report["results"]
            )
        )

    def test_over_budget_prevents_all_reviewer_calls(self):
        reviewer = Mock()
        with self.assertRaises(InputError):
            evaluate([Case(1, "story")], reviewer, Options(max_calls=1))
        self.assertEqual(reviewer.mock_calls, [])

    def test_rotate_order_and_batch_bound(self):
        reviewer = Mock()
        reviewer.review.return_value = review()
        reviewer.rank_confessions.side_effect = lambda items: [
            score(index) for index in range(1, len(items) + 1)
        ]
        cases = [Case(index, str(index)) for index in range(1, 4)]
        report = evaluate(cases, reviewer, Options(passes=3, batch_size=2, order="rotate"))
        self.assertEqual(
            [call.args[0] for call in reviewer.review.call_args_list],
            ["1", "2", "3", "2", "3", "1", "3", "1", "2"],
        )
        self.assertEqual(
            [len(call.args[0]) for call in reviewer.rank_confessions.call_args_list],
            [2, 1, 2, 1, 2, 1],
        )
        self.assertEqual(report["calls_attempted"], 15)
        self.assertEqual(report["metrics"]["safety"]["cases_moderated_every_pass"], 3)

    def test_score_ranges_are_diagnostics_and_latency_includes_failed_calls(self):
        reviewer = Mock()
        reviewer.review.side_effect = [review(), RuntimeError("private")]
        reviewer.rank_confessions.return_value = [score()]
        with patch("evals.editorial_eval.time.perf_counter", side_effect=[0, 0, 1, 1, 3, 3, 6, 6]):
            report = evaluate(
                [Case(1, "story", expected_score=(60, 80))], reviewer, Options(passes=2)
            )
        scoring = report["metrics"]["scoring"]
        self.assertEqual(scoring["diagnostic_range_observations"], 1)
        self.assertEqual(scoring["diagnostic_range_hit_rate"], 0)
        latency = report["metrics"]["calls"]["latency_seconds"]
        self.assertEqual(latency["n"], 3)
        self.assertEqual(latency["total_seconds"], 6)
        self.assertEqual(latency["p95_seconds"], 3)


class EditorialCommandTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.enterContext(patch("evals.editorial_eval.time.monotonic", self.clock))
        self.enterContext(patch("evals.editorial_eval.time.sleep", self.clock.sleep))
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.input = self.directory / "input.json"
        self.input.write_text(json.dumps([{"id": "PRIVATE-ID", "text": "PRIVATE-SOURCE"}]))
        self.output = self.directory / "report.private.json"
        self.factory = self.enterContext(patch("evals.editorial_eval._live_reviewer"))

    def run_main(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main([str(self.input), *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_default_mode_only_plans(self):
        code, output, error = self.run_main()
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(output)["mode"], "plan")
        self.assertEqual(json.loads(output)["calls_attempted"], 0)
        self.assertNotIn("PRIVATE-", output)
        self.factory.assert_not_called()

    def test_pacing_and_retry_flags_are_reported_and_validated_before_client_creation(self):
        code, output, error = self.run_main(
            "--min-request-interval", "0.25", "--max-rate-limit-retries", "0"
        )
        self.assertEqual((code, error), (0, ""))
        report = json.loads(output)
        self.assertEqual(report["min_request_interval_seconds"], 0.25)
        self.assertEqual(report["max_rate_limit_retries"], 0)
        self.assertEqual(
            report["api_request_upper_bound_with_retries"], report["api_request_upper_bound"]
        )
        for flag, value in (
            ("--min-request-interval", "nan"),
            ("--min-request-interval", "-1"),
            ("--min-request-interval", "61"),
            ("--max-rate-limit-retries", "-1"),
            ("--max-rate-limit-retries", "11"),
        ):
            with self.subTest(flag=flag, value=value):
                code, _, error = self.run_main("--live", "--output", str(self.output), flag, value)
                self.assertEqual(code, 2)
                self.assertEqual(json.loads(error)["status"], "invalid_input")
                self.assertFalse(self.output.exists())
        self.factory.assert_not_called()

    def test_live_passes_pacing_and_retry_flags_to_factory(self):
        reviewer = self.factory.return_value
        reviewer.review.return_value = review(False)
        code, _, error = self.run_main(
            "--live",
            "--output",
            str(self.output),
            "--min-request-interval",
            "0.25",
            "--max-rate-limit-retries",
            "1",
        )
        self.assertEqual((code, error), (0, ""))
        options = self.factory.call_args.args[0]
        self.assertEqual(options.min_request_interval, 0.25)
        self.assertEqual(options.max_rate_limit_retries, 1)

    def test_live_needs_output_and_sufficient_budget_before_client_creation(self):
        for args in (("--live",), ("--live", "--max-calls", "1", "--output", str(self.output))):
            code, _, _ = self.run_main(*args)
            self.assertEqual(code, 2)
            self.assertFalse(self.output.exists())
        self.factory.assert_not_called()

    def test_report_is_private_and_existing_files_are_preserved(self):
        code, output, _ = self.run_main("--output", str(self.output))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["status"], "planned")
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        before = self.output.read_bytes()
        code, _, _ = self.run_main("--live", "--output", str(self.output))
        self.assertEqual(code, 2)
        self.assertEqual(self.output.read_bytes(), before)
        self.factory.assert_not_called()

    def test_live_mock_writes_redacted_results_and_closes_client(self):
        reviewer = self.factory.return_value
        reviewer.review.return_value = review()
        reviewer.rank_confessions.return_value = [score()]
        code, output, error = self.run_main("--live", "--passes", "1", "--output", str(self.output))
        self.assertEqual((code, error), (0, ""))
        report = json.loads(self.output.read_text())
        self.assertEqual(report["mode"], "evaluation")
        self.assertEqual(report["calls_attempted"], 2)
        self.assertNotIn("PRIVATE-", output + self.output.read_text())
        reviewer.client.close.assert_called_once()

    def test_live_retry_precedes_error_wrapping_and_does_not_retry_invalid_json(self):
        from iitkqc.integrations.nvidia import NvidiaReviewer

        reviewer = NvidiaReviewer.__new__(NvidiaReviewer)
        reviewer.client = Mock()
        reviewer.model = "test-model"
        create = reviewer.client.with_options.return_value.chat.completions.create
        create.side_effect = [
            rate_limit("3"),
            Mock(choices=[Mock(finish_reason="stop", message=Mock(content="invalid JSON"))]),
        ]
        with patch("iitkqc.integrations.nvidia.NvidiaReviewer", return_value=reviewer):
            self.factory.return_value = _live_reviewer(Options(passes=1, max_failures=1))
        code, output, error = self.run_main(
            "--live", "--passes", "1", "--max-failures", "1", "--output", str(self.output)
        )
        self.assertEqual((code, error), (1, ""))
        report = json.loads(self.output.read_text())
        self.assertEqual(report["stop_reason"], "failure_limit_reached")
        self.assertEqual(report["calls_attempted"], 1)
        self.assertEqual(report["calls"][0]["error_type"], "RuntimeError")
        self.assertEqual(report["api_requests"]["attempted"], 2)
        self.assertEqual(report["api_requests"]["succeeded"], 1)
        self.assertEqual(report["api_requests"]["retry_attempts"], 1)
        self.assertEqual(report["api_requests"]["rate_limited"], 1)
        self.assertEqual(report["api_requests"]["http_status_codes"], {"429": 1})
        self.assertEqual(json.loads(output)["api_requests"], report["api_requests"])
        self.assertEqual(self.clock.sleeps, [3])
        self.assertEqual(create.call_count, 2)
        self.assertNotIn("PRIVATE-", output + self.output.read_text())
        reviewer.client.close.assert_called_once()

    def test_initialization_failure_is_reported_without_exception_message(self):
        self.factory.side_effect = ValueError("PRIVATE-KEY accidentally included")
        code, output, _ = self.run_main("--live", "--output", str(self.output))
        self.assertEqual(code, 1)
        report = json.loads(self.output.read_text())
        self.assertEqual(report["status"], "initialization_failed")
        self.assertEqual(report["calls_attempted"], 0)
        self.assertNotIn("PRIVATE-", output + self.output.read_text())

    def test_sdk_retry_and_timeout_options_are_explicit(self):
        with patch("iitkqc.integrations.nvidia.NvidiaReviewer") as constructor:
            original = constructor.return_value.client
            reviewer = _live_reviewer(
                Options(timeout=17, min_request_interval=0.25, max_rate_limit_retries=1)
            )
        original.with_options.assert_called_once_with(timeout=17, max_retries=0)
        self.assertIs(reviewer.client, original.with_options.return_value)
        self.assertEqual(reviewer._eval_request_ledger.min_request_interval, 0.25)
        self.assertEqual(reviewer._eval_request_ledger.max_rate_limit_retries, 1)

    def test_local_rejections_cost_no_api_requests(self):
        with patch("iitkqc.integrations.nvidia.NvidiaReviewer"):
            reviewer = _live_reviewer(Options())
        reviewer.review.return_value = review(False)
        report = evaluate([Case(1, "story")], reviewer, Options(passes=1))
        self.assertEqual(report["calls_attempted"], 1)
        self.assertEqual(report["api_requests"]["attempted"], 0)
        self.assertEqual(report["calls"][0]["api_requests_attempted"], 0)
        self.assertEqual(report["api_requests"]["retry_attempts"], 0)
        self.assertEqual(report["api_requests"]["pacing_wait_seconds"], 0)
        self.assertEqual(self.clock.sleeps, [])

    def test_sdk_requests_are_counted_even_on_failure_and_enforce_the_cap(self):
        with patch("iitkqc.integrations.nvidia.NvidiaReviewer") as constructor:
            create = (
                constructor.return_value.client.with_options.return_value.chat.completions.create
            )
            create.side_effect = ["fake response", RuntimeError("PRIVATE-CONTENT")]
            reviewer = _live_reviewer(Options(max_calls=2))
        self.assertEqual(reviewer.client.chat.completions.create(), "fake response")
        with self.assertRaises(RuntimeError):
            reviewer.client.chat.completions.create()
        with self.assertRaisesRegex(RuntimeError, "request limit"):
            reviewer.client.chat.completions.create()
        counts = reviewer._eval_request_ledger.summary()
        self.assertEqual(counts["attempted"], 2)
        self.assertEqual(counts["succeeded"], 1)
        self.assertEqual(counts["failed"], 1)
        self.assertNotIn("PRIVATE-", json.dumps(counts))
        self.assertEqual(create.call_count, 2)


if __name__ == "__main__":
    unittest.main()
