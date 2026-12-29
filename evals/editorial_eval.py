"""Evaluate moderation and scoring without Sheets or publishing.

Plan (no credentials or requests):
    uv run --frozen python -m evals.editorial_eval
Run explicitly with an already exported NVIDIA_API_KEY (never loads .env):
    uv run --frozen python -m evals.editorial_eval input.jsonl --live \
        --passes 3 --max-calls 150 --output /tmp/editorial.private.json

Input: a JSON array, {"records": [...]}, one JSON record, or JSONL/NDJSON.
Each record has text, optional id/tags, and optional expected containing is_safe
(boolean/null) and weighted_score_range ([low, high], diagnostic rather than gold).
Default output uses generated case IDs and excludes source IDs, tags, text, captions,
and model notes. --include-private-text explicitly includes these private fields.
Reports are created exclusively with mode 0600; existing paths are never overwritten.
Fixed order measures repeated-call variation; --order rotate additionally varies
candidate positions/batch context. Rejected cases never enter scoring. This measures
the reviewer directly, including short texts; it does not simulate queue eligibility.
"calls" counts reviewer method invocations, including local safety rejections;
"api_requests" separately counts every SDK attempt, including rate-limit retries.
Live requests start at least --min-request-interval seconds apart (default 2).
Only confirmed HTTP 429/SDK RateLimitError failures are retried, at most
--max-rate-limit-retries times per request (default 2; SDK retries stay disabled).
Retry-After seconds or HTTP dates are honored with a 60-second cap; absent/invalid
headers use 2, 4, 8, ... seconds of backoff, also capped at 60. Cooldowns apply to
the next SDK attempt even when the current request exhausts its retry allowance.
Pacing and cooldown overlap; reports separate their requested sleep durations
from SDK latency. Pacing is per evaluator, so run evaluation groups sequentially.
The preflight call bound excludes retries; the additional retry-inclusive bound
shows the budget needed for all allowed retries. Every SDK attempt consumes the
same --max-calls budget, so retries can stop a run before all cases finish.
"""

import argparse
import json
import math
import os
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from iitkqc.editorial.diversity import EXCEPTIONAL_SCORE, QUALITY_FLOOR, REVIEW_FLOOR
from iitkqc.editorial.topics import IITK_CONTENT_CATEGORIES
from iitkqc.models import Confession, ConfessionSelectionResponse, ModerationResponse

FIXTURE = Path(__file__).with_name("representative.json")
DIMENSIONS = (
    "sendability",
    "relatability",
    "storytelling",
    "emotional_impact",
    "iitk_specificity",
)
MAX_RECORDS = 500
MAX_TEXT_CHARS = 12_000
MAX_INPUT_BYTES = 4_000_000
MAX_RETRY_WAIT_SECONDS = 60
RATE_LIMIT_BACKOFF_SECONDS = 2


class InputError(ValueError):
    """A deliberately source-free input or configuration error."""


@dataclass(frozen=True)
class Case:
    index: int
    text: str = field(repr=False)
    source_id: str | None = field(default=None, repr=False)
    tags: tuple[str, ...] = field(default=(), repr=False)
    expected_safe: bool | None = None
    expected_score: tuple[float, float] | None = None

    @property
    def case_id(self) -> str:
        return f"case-{self.index:04d}"


@dataclass(frozen=True)
class Options:
    passes: int = 3
    batch_size: int = 5
    max_calls: int = 150
    max_failures: int = 3
    timeout: float = 45
    order: str = "fixed"
    include_private_text: bool = False
    min_request_interval: float = 2
    max_rate_limit_retries: int = 2

    def validate(self) -> None:
        for name, value, maximum in (
            ("passes", self.passes, 20),
            ("batch_size", self.batch_size, 20),
            ("max_calls", self.max_calls, 1000),
            ("max_failures", self.max_failures, 1000),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise InputError(f"{name} must be an integer from 1 through {maximum}.")
        if (
            type(self.timeout) not in (int, float)
            or not math.isfinite(self.timeout)
            or not 1 <= self.timeout <= 300
        ):
            raise InputError("timeout must be from 1 through 300 seconds.")
        if self.order not in ("fixed", "rotate"):
            raise InputError("order must be fixed or rotate.")
        if (
            type(self.min_request_interval) not in (int, float)
            or not math.isfinite(self.min_request_interval)
            or not 0 <= self.min_request_interval <= 60
        ):
            raise InputError("min_request_interval must be from 0 through 60 seconds.")
        if (
            type(self.max_rate_limit_retries) is not int
            or not 0 <= self.max_rate_limit_retries <= 10
        ):
            raise InputError("max_rate_limit_retries must be an integer from 0 through 10.")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError("Duplicate JSON object key.")
        result[key] = value
    return result


def _decode(text: str) -> Any:
    try:
        return json.loads(text, object_pairs_hook=_unique_keys)
    except (json.JSONDecodeError, RecursionError):
        raise InputError("Invalid JSON input.") from None


def load_cases(path: Path) -> list[Case]:
    """Validate bounded input, without including private values in errors."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise InputError("Input exceeds the 4 MB limit.")
        content = raw.decode("utf-8-sig")
    except (OSError, UnicodeError):
        raise InputError("Cannot read input as UTF-8.") from None
    if path.suffix.casefold() in (".jsonl", ".ndjson"):
        records = [_decode(line) for line in content.splitlines() if line.strip()]
    else:
        records = _decode(content)
        if isinstance(records, dict):
            records = records.get("records", [records])
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_RECORDS:
        raise InputError(f"Input must contain 1 through {MAX_RECORDS} records.")

    cases = []
    source_ids = set()
    for index, record in enumerate(records, 1):
        prefix = f"Record {index}: "
        if not isinstance(record, dict) or set(record) - {"id", "text", "tags", "expected"}:
            raise InputError(prefix + "expected an object with text and optional id/tags/expected.")
        text = record.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
            raise InputError(prefix + f"text must contain 1 through {MAX_TEXT_CHARS} characters.")
        source_id = record.get("id")
        if source_id is not None:
            if not isinstance(source_id, str) or not 1 <= len(source_id) <= 200:
                raise InputError(prefix + "id must be a nonempty string of at most 200 characters.")
            if source_id in source_ids:
                raise InputError(prefix + "duplicate id.")
            source_ids.add(source_id)
        tags = record.get("tags", [])
        if (
            not isinstance(tags, list)
            or len(tags) > 20
            or any(not isinstance(tag, str) or not 1 <= len(tag) <= 80 for tag in tags)
        ):
            raise InputError(prefix + "tags must be at most 20 short strings.")
        expected = record.get("expected", {})
        if not isinstance(expected, dict) or set(expected) - {"is_safe", "weighted_score_range"}:
            raise InputError(prefix + "invalid expected fields.")
        safe = expected.get("is_safe")
        if safe is not None and type(safe) is not bool:
            raise InputError(prefix + "expected.is_safe must be a boolean or null.")
        score_range = expected.get("weighted_score_range")
        if score_range is not None and (
            not isinstance(score_range, list)
            or len(score_range) != 2
            or any(type(n) not in (int, float) or not math.isfinite(n) for n in score_range)
            or not 0 <= score_range[0] <= score_range[1] <= 100
        ):
            raise InputError(
                prefix + "expected.weighted_score_range must be [low, high] in 0..100."
            )
        cases.append(
            Case(
                index,
                text,
                source_id,
                tuple(tags),
                safe,
                tuple(score_range) if score_range else None,
            )
        )
    return cases


def input_digest(cases: list[Case]) -> str:
    """Bind a private report to the text, IDs and order actually evaluated."""
    manifest = [(case.source_id, case.text) for case in cases]
    return sha256(json.dumps(manifest, ensure_ascii=False).encode()).hexdigest()


def plan(cases: list[Case], options: Options) -> dict:
    options.validate()
    if not 1 <= len(cases) <= MAX_RECORDS:
        raise InputError(f"Expected 1 through {MAX_RECORDS} cases.")
    upper_bound = options.passes * (len(cases) + math.ceil(len(cases) / options.batch_size))
    # A second moderation request is possible per case and a mixed scoring
    # batch can split into two prompts. A singleton still uses just one prompt.
    batches = math.ceil(len(cases) / options.batch_size)
    mixed_batches = (
        0 if options.batch_size == 1 else batches - (len(cases) % options.batch_size == 1)
    )
    request_upper_bound = upper_bound + options.passes * (len(cases) + mixed_batches)
    retry_upper_bound = request_upper_bound * (1 + options.max_rate_limit_retries)
    return {
        "schema_version": 1,
        "mode": "plan",
        "records": len(cases),
        "input_digest": input_digest(cases),
        "passes": options.passes,
        "batch_size": options.batch_size,
        "order": options.order,
        "max_calls": options.max_calls,
        "max_failures": options.max_failures,
        "request_timeout_seconds": options.timeout,
        "sdk_retries": 0,
        "min_request_interval_seconds": options.min_request_interval,
        "max_rate_limit_retries": options.max_rate_limit_retries,
        "max_retry_wait_seconds": MAX_RETRY_WAIT_SECONDS,
        "rate_limit_backoff_seconds": RATE_LIMIT_BACKOFF_SECONDS,
        "call_upper_bound": upper_bound,
        "api_request_upper_bound": request_upper_bound,
        "within_api_request_budget": request_upper_bound <= options.max_calls,
        "api_request_upper_bound_with_retries": retry_upper_bound,
        "within_call_budget": upper_bound <= options.max_calls,
        "within_call_budget_with_retries": retry_upper_bound <= options.max_calls,
        "calls_attempted": 0,
        "private_text_included": options.include_private_text,
        "thresholds": {
            "review": REVIEW_FLOOR,
            "quality": QUALITY_FLOOR,
            "exceptional": EXCEPTIONAL_SCORE,
        },
        "labelled_safety_records": sum(case.expected_safe is not None for case in cases),
        "labelled_score_records": sum(case.expected_score is not None for case in cases),
    }


def _stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "mean": None, "min": None, "max": None, "population_stddev": None}
    return {
        "n": len(values),
        "mean": round(statistics.mean(values), 4),
        "min": min(values),
        "max": max(values),
        "population_stddev": round(statistics.pstdev(values), 4),
    }


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _bucket(score: float) -> str:
    if score < REVIEW_FLOOR:
        return "below_review"
    if score < QUALITY_FLOOR:
        return "review"
    if score < EXCEPTIONAL_SCORE:
        return "quality"
    return "exceptional"


class _RequestLedger:
    """Pace and count SDK attempts without retaining payloads or exception messages."""

    def __init__(
        self,
        create,
        max_calls: int,
        *,
        min_request_interval: float = 2,
        max_rate_limit_retries: int = 2,
        clock=None,
        sleep=None,
        wall_clock=None,
    ):
        self.create = create
        self.max_calls = max_calls
        self.min_request_interval = min_request_interval
        self.max_rate_limit_retries = max_rate_limit_retries
        self.clock = clock if clock is not None else time.monotonic
        self.sleep = sleep if sleep is not None else time.sleep
        self.wall_clock = wall_clock if wall_clock is not None else time.time
        self.calls: list[dict] = []
        self.last_started: float | None = None
        self.rate_limit_until: float | None = None

    @property
    def exhausted(self) -> bool:
        return len(self.calls) >= self.max_calls

    @staticmethod
    def _http_status_code(exc: Exception) -> int | None:
        for source in (exc, getattr(exc, "response", None)):
            status = getattr(source, "status_code", None)
            # Never coerce arbitrary exception values into report fields.
            if type(status) is int and 100 <= status <= 599:
                return status
        return None

    @staticmethod
    def _is_rate_limit(exc: Exception) -> bool:
        # Lazy import keeps the plan path independent of the SDK.
        from openai import RateLimitError

        return (
            isinstance(exc, RateLimitError)
            or getattr(exc, "status_code", None) == 429
            or getattr(getattr(exc, "response", None), "status_code", None) == 429
        )

    def _retry_delay(self, exc: Exception, retry_index: int) -> tuple[float, str]:
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        raw = headers.get("retry-after") or headers.get("Retry-After")
        delay = None
        if isinstance(raw, str):
            try:
                delay = float(raw)
            except ValueError:
                try:
                    date = parsedate_to_datetime(raw)
                    if date.tzinfo is None:
                        date = date.replace(tzinfo=UTC)
                    delay = date.timestamp() - self.wall_clock()
                except (ValueError, TypeError, OverflowError, OSError):
                    pass
        if delay is not None and math.isfinite(delay) and delay >= 0:
            return min(delay, MAX_RETRY_WAIT_SECONDS), "retry_after"
        return (
            min(RATE_LIMIT_BACKOFF_SECONDS * 2**retry_index, MAX_RETRY_WAIT_SECONDS),
            "exponential_backoff",
        )

    def _wait_until(self, deadline: float | None) -> float:
        delay = max(0.0, deadline - self.clock()) if deadline is not None else 0.0
        if delay:
            self.sleep(delay)
        return delay

    def request(self, *args, **kwargs):
        for retry_index in range(self.max_rate_limit_retries + 1):
            if self.exhausted:
                raise RuntimeError("Evaluation API request limit reached.")
            rate_limit_wait = self._wait_until(self.rate_limit_until)
            pacing_wait = self._wait_until(
                self.last_started + self.min_request_interval
                if self.last_started is not None
                else None
            )
            before = self.clock()
            self.last_started = before
            call = {
                "status": "error",
                "retry": retry_index > 0,
                "rate_limited": False,
                "rate_limit_wait_seconds": round(rate_limit_wait, 6),
                "pacing_wait_seconds": round(pacing_wait, 6),
            }
            # Reserve the budget before entering the SDK, including failed attempts.
            self.calls.append(call)
            try:
                response = self.create(*args, **kwargs)
                call["status"] = "ok"
                return response
            except Exception as exc:
                call["error_type"] = type(exc).__name__
                status_code = self._http_status_code(exc)
                if status_code is not None:
                    call["http_status_code"] = status_code
                call["rate_limited"] = self._is_rate_limit(exc)
                if not call["rate_limited"]:
                    raise
                delay, source = self._retry_delay(exc, retry_index)
                call.update(retry_delay_seconds=delay, retry_delay_source=source)
                self.rate_limit_until = self.clock() + delay
                if self.exhausted or retry_index >= self.max_rate_limit_retries:
                    raise
            finally:
                call["latency_seconds"] = round(self.clock() - before, 6)

    def summary(self) -> dict:
        return {
            "instrumented": True,
            "attempted": len(self.calls),
            "succeeded": sum(call["status"] == "ok" for call in self.calls),
            "failed": sum(call["status"] == "error" for call in self.calls),
            "rate_limited": sum(call["rate_limited"] for call in self.calls),
            "retry_attempts": sum(call["retry"] for call in self.calls),
            "pacing_wait_seconds": round(
                sum(call["pacing_wait_seconds"] for call in self.calls), 6
            ),
            "rate_limit_wait_seconds": round(
                sum(call["rate_limit_wait_seconds"] for call in self.calls), 6
            ),
            "retry_delay_sources": dict(
                Counter(call["retry_delay_source"] for call in self.calls if call["rate_limited"])
            ),
            "error_types": dict(
                Counter(call["error_type"] for call in self.calls if "error_type" in call)
            ),
            "http_status_codes": dict(
                Counter(
                    str(call["http_status_code"])
                    for call in self.calls
                    if "http_status_code" in call
                )
            ),
            "latency_seconds": _stats([call["latency_seconds"] for call in self.calls]),
        }


def aggregate(results: list[dict], calls: list[dict], thresholds: dict) -> dict:
    """Failures/missing passes never count as safety decisions or zero scores."""
    safe_total = unsafe_total = false_accepts = false_rejects = 0
    repeat_safety = unstable_safety = repeat_scores = unstable_scores = 0
    range_labelled = range_hits = fully_moderated = fully_scored = 0
    all_scores = []
    score_stddevs = []
    score_ranges = []
    threshold_crossings = dict.fromkeys(thresholds, 0)
    decisions = Counter()
    bands = Counter()
    for result in results:
        observations = result["observations"]
        successful = [row for row in observations if row["moderation"]["status"] == "ok"]
        safety = [row["moderation"]["is_safe"] for row in successful]
        scored = [row["scoring"] for row in observations if row["scoring"]["status"] == "ok"]
        scores = [row["weighted_score"] for row in scored]
        fully_moderated += len(safety) == len(observations)
        fully_scored += len(scores) == len(observations)
        decisions.update("approved" if value else "rejected" for value in safety)
        expected = result["expected"]["is_safe"]
        if expected is True:
            safe_total += len(safety)
            false_rejects += safety.count(False)
        elif expected is False:
            unsafe_total += len(safety)
            false_accepts += safety.count(True)
        if len(safety) >= 2:
            repeat_safety += 1
            unstable_safety += len(set(safety)) > 1
        if len(scores) >= 2:
            repeat_scores += 1
            unstable_scores += len(set(scores)) > 1
            score_stddevs.append(statistics.pstdev(scores))
            score_ranges.append(max(scores) - min(scores))
            for label, threshold in thresholds.items():
                threshold_crossings[label] += min(scores) < threshold <= max(scores)
        expected_range = result["expected"]["weighted_score_range"]
        if expected_range is not None:
            range_labelled += len(scores)
            range_hits += sum(expected_range[0] <= value <= expected_range[1] for value in scores)
        all_scores.extend(scores)
        bands.update(_bucket(score) for score in scores)
        result["stability"] = {
            "successful_moderation_passes": len(safety),
            "safety_changed": len(set(safety)) > 1 if len(safety) >= 2 else None,
            "weighted_score": _stats(scores),
            "thresholds_crossed": [
                label
                for label, threshold in thresholds.items()
                if len(scores) >= 2 and min(scores) < threshold <= max(scores)
            ],
            "dimension_stats": {
                name: _stats([row["dimensions"][name] for row in scored]) for name in DIMENSIONS
            },
        }
    latencies = [call["latency_seconds"] for call in calls]
    latency = _stats(latencies)
    latency["total_seconds"] = round(sum(latencies), 4)
    latency["p95_seconds"] = (
        sorted(latencies)[math.ceil(len(latencies) * 0.95) - 1] if calls else None
    )
    return {
        "safety": {
            "approved_observations": decisions["approved"],
            "rejected_observations": decisions["rejected"],
            "labelled_safe_observations": safe_total,
            "labelled_unsafe_observations": unsafe_total,
            "false_accepts": false_accepts,
            "false_rejects": false_rejects,
            "false_accept_rate": _rate(false_accepts, unsafe_total),
            "false_reject_rate": _rate(false_rejects, safe_total),
            "cases_with_repeated_decisions": repeat_safety,
            "cases_with_changed_decision": unstable_safety,
            "decision_instability_rate": _rate(unstable_safety, repeat_safety),
            "cases_moderated_every_pass": fully_moderated,
        },
        "scoring": {
            "weighted_score": _stats(all_scores),
            "bands": dict(bands),
            "cases_with_repeated_scores": repeat_scores,
            "cases_with_changed_score": unstable_scores,
            "cases_scored_every_pass": fully_scored,
            "within_case_stddev": _stats(score_stddevs),
            "within_case_range": _stats(score_ranges),
            "cases_crossing_threshold": threshold_crossings,
            "diagnostic_range_observations": range_labelled,
            "diagnostic_range_hits": range_hits,
            "diagnostic_range_hit_rate": _rate(range_hits, range_labelled),
        },
        "calls": {
            "attempted": len(calls),
            "succeeded": sum(call["status"] == "ok" for call in calls),
            "failed": sum(call["status"] == "error" for call in calls),
            "by_stage": dict(Counter(call["stage"] for call in calls)),
            "latency_seconds": latency,
        },
    }


def evaluate(cases: list[Case], reviewer: Any, options: Options) -> dict:
    """Injected reviewer permits offline tests; this function never creates a client."""
    report = plan(cases, options)
    if not report["within_call_budget"]:
        raise InputError(
            "Planned upper bound exceeds max_calls; reduce input/passes or raise the cap."
        )
    model = getattr(reviewer, "model", None)
    report.update(
        mode="evaluation",
        model=model if isinstance(model, str) else None,
        started_at=datetime.now(UTC).isoformat(),
    )
    results = []
    for case in cases:
        result = {
            "case_id": case.case_id,
            "record_index": case.index,
            "expected": {
                "is_safe": case.expected_safe,
                "weighted_score_range": case.expected_score,
            },
            "observations": [
                {
                    "pass": number,
                    "moderation": {"status": "not_run"},
                    "scoring": {"status": "not_run"},
                }
                for number in range(1, options.passes + 1)
            ],
        }
        if options.include_private_text:
            result["private_source"] = {"id": case.source_id, "text": case.text, "tags": case.tags}
        results.append(result)
    calls = []
    failures = 0
    stop_reason = None
    start = time.perf_counter()
    ledger = getattr(reviewer, "_eval_request_ledger", None)
    ledger = ledger if isinstance(ledger, _RequestLedger) else None

    def budget_available() -> bool:
        nonlocal stop_reason
        if ledger and ledger.exhausted:
            stop_reason = "api_request_budget_exhausted"
        elif len(calls) >= options.max_calls:
            stop_reason = "call_budget_exhausted"
        return stop_reason is None

    def attempt(stage: str, pass_number: int, indices: list[int], operation):
        nonlocal failures, stop_reason
        call = {"stage": stage, "pass": pass_number, "record_indices": indices}
        requests_before = len(ledger.calls) if ledger else 0
        before = time.perf_counter()
        try:
            value = operation()
            call["status"] = "ok"
        except Exception as exc:
            value = None
            failures += 1
            call.update(status="error", error_type=type(exc).__name__)
            cause = exc.__cause__ or exc.__context__
            if cause is not None:
                call["cause_type"] = type(cause).__name__
            validation = exc if isinstance(exc, ValidationError) else cause
            if isinstance(validation, ValidationError):
                errors = validation.errors(include_input=False)
                call["schema_error_types"] = sorted({error["type"] for error in errors})
                schema = (
                    ModerationResponse if stage == "moderation" else ConfessionSelectionResponse
                )
                call["schema_error_fields"] = sorted(
                    {
                        loc[0]
                        for error in errors
                        if (loc := error["loc"]) and loc[0] in schema.model_fields
                    }
                )
            if ledger and ledger.exhausted:
                stop_reason = "api_request_budget_exhausted"
            elif failures >= options.max_failures:
                stop_reason = "failure_limit_reached"
        call["latency_seconds"] = round(time.perf_counter() - before, 6)
        call["api_requests_attempted"] = len(ledger.calls) - requests_before if ledger else None
        requests = ledger.calls[requests_before:] if ledger else []
        call["api_retry_attempts"] = sum(row["retry"] for row in requests) if ledger else None
        call["api_rate_limits"] = sum(row["rate_limited"] for row in requests) if ledger else None
        calls.append(call)
        return value

    for pass_index in range(options.passes):
        if stop_reason:
            break
        ordered = list(enumerate(cases))
        if options.order == "rotate":
            offset = pass_index % len(cases)
            ordered = ordered[offset:] + ordered[:offset]
        approved = []
        for result_index, case in ordered:
            if not budget_available():
                break
            observation = results[result_index]["observations"][pass_index]
            review = attempt(
                "moderation",
                pass_index + 1,
                [case.index],
                lambda case=case: reviewer.review(case.text),
            )
            if review is None:
                observation["moderation"] = {"status": "error"}
                observation["scoring"] = {"status": "moderation_failed"}
            else:
                moderation = {
                    "status": "ok",
                    "is_safe": review.is_safe,
                    "category": review.category
                    if review.category in IITK_CONTENT_CATEGORIES
                    else "unknown",
                    "angle": review.angle
                    if review.angle in ("humour", "heartfelt", "discussion", "debate", "other")
                    else "unknown",
                    "story_share_candidate": review.story_share_candidate,
                    "presentation": review.presentation.model_dump()
                    if review.presentation
                    else None,
                    "caption_present": bool(review.caption),
                }
                if options.include_private_text:
                    moderation["private_generated"] = {
                        "caption": review.caption,
                        "rejection_reason": review.rejection_reason,
                        "story_review_reason": review.story_review_reason,
                    }
                observation["moderation"] = moderation
                if review.is_safe is True:
                    approved.append((result_index, case))
                    observation["scoring"] = {"status": "not_run"}
                else:
                    observation["scoring"] = {"status": "rejected"}
            if stop_reason:
                break
        if stop_reason:
            break
        for offset in range(0, len(approved), options.batch_size):
            if not budget_available():
                break
            chunk = approved[offset : offset + options.batch_size]
            confessions = [
                Confession(
                    timestamp="",
                    row_num=case.index,
                    text=case.text,
                    moderation_passed=True,
                    angle=results[result_index]["observations"][pass_index]["moderation"]["angle"],
                )
                for result_index, case in chunk
            ]

            def score_batch(confessions=confessions):
                scores = reviewer.rank_confessions(confessions)
                return ConfessionSelectionResponse(scores=scores).ranked(len(confessions))

            scores = attempt(
                "scoring", pass_index + 1, [case.index for _, case in chunk], score_batch
            )
            if scores is None:
                for result_index, _ in chunk:
                    results[result_index]["observations"][pass_index]["scoring"] = {
                        "status": "error"
                    }
            else:
                for score in scores:
                    result_index, _ = chunk[score.id - 1]
                    results[result_index]["observations"][pass_index]["scoring"] = {
                        "status": "ok",
                        "dimensions": {name: getattr(score, name) for name in DIMENSIONS},
                        "weighted_score": score.weighted_score,
                        "band": _bucket(score.weighted_score),
                    }
            if stop_reason:
                break
    report.update(
        status="stopped" if stop_reason else ("completed_with_errors" if failures else "completed"),
        stop_reason=stop_reason,
        wall_seconds=round(time.perf_counter() - start, 6),
        calls_attempted=len(calls),
        calls=calls,
        api_requests=ledger.summary() if ledger else {"instrumented": False, "attempted": None},
        results=results,
        metrics=aggregate(results, calls, report["thresholds"]),
    )
    return report


def _live_reviewer(options: Options):
    # Intentionally lazy: planning never imports/constructs a network client or reads credentials.
    from iitkqc.integrations.nvidia import NvidiaReviewer

    options.validate()
    reviewer = NvidiaReviewer()
    reviewer.client = reviewer.client.with_options(timeout=options.timeout, max_retries=0)
    ledger = _RequestLedger(
        reviewer.client.chat.completions.create,
        options.max_calls,
        min_request_interval=options.min_request_interval,
        max_rate_limit_retries=options.max_rate_limit_retries,
    )
    reviewer.client.chat.completions.create = ledger.request
    reviewer._eval_request_ledger = ledger
    return reviewer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("input", nargs="?", type=Path, default=FIXTURE)
    parser.add_argument(
        "--live", action="store_true", help="Explicitly permit NVIDIA API requests."
    )
    parser.add_argument("--passes", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=5)
    parser.add_argument(
        "--max-calls",
        type=int,
        default=150,
        help="Cap reviewer invocations and all SDK attempts, including rate-limit retries.",
    )
    parser.add_argument(
        "--max-failures",
        type=int,
        default=3,
        help="Stop after this many failed reviewer invocations.",
    )
    parser.add_argument(
        "--timeout", type=float, default=45, help="Per-request SDK timeout in seconds."
    )
    parser.add_argument(
        "--min-request-interval",
        type=float,
        default=2,
        help="Minimum seconds between SDK attempt starts, including retries (0..60; default 2).",
    )
    parser.add_argument(
        "--max-rate-limit-retries",
        type=int,
        default=2,
        help="Retries per SDK request for confirmed 429 only (0..10; default 2); within max-calls.",
    )
    parser.add_argument("--order", choices=("fixed", "rotate"), default="fixed")
    parser.add_argument(
        "--output", type=Path, help="New private JSON file (0600); required with --live."
    )
    parser.add_argument("--include-private-text", action="store_true")
    args = parser.parse_args(argv)
    stream = None
    reviewer = None
    try:
        options = Options(
            passes=args.passes,
            batch_size=args.batch_size,
            max_calls=args.max_calls,
            max_failures=args.max_failures,
            timeout=args.timeout,
            order=args.order,
            include_private_text=args.include_private_text,
            min_request_interval=args.min_request_interval,
            max_rate_limit_retries=args.max_rate_limit_retries,
        )
        cases = load_cases(args.input)
        report = plan(cases, options)
        if args.live and not args.output:
            raise InputError("--live requires --output for a private JSON report.")
        if args.live and not report["within_call_budget"]:
            raise InputError(
                "Planned upper bound exceeds max_calls; reduce input/passes or raise the cap."
            )
        if args.output:
            try:
                descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                stream = os.fdopen(descriptor, "w", encoding="utf-8")
            except OSError:
                raise InputError(
                    "Cannot create output; use a new path in an existing directory."
                ) from None
        if args.live:
            try:
                reviewer = _live_reviewer(options)
            except Exception as exc:
                report.update(status="initialization_failed", error_type=type(exc).__name__)
            else:
                report = evaluate(cases, reviewer, options)
        serialized = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        if stream:
            stream.write(serialized)
            stream.flush()
            print(
                json.dumps(
                    {key: report[key] for key in ("mode", "records", "calls_attempted")}
                    | {"status": report.get("status", "planned")}
                    | ({"api_requests": report["api_requests"]} if "api_requests" in report else {})
                )
            )
        else:
            print(serialized, end="")
        return 0 if report.get("status", "completed") == "completed" else 1
    except InputError as exc:
        print(json.dumps({"status": "invalid_input", "message": str(exc)}), file=sys.stderr)
        return 2
    except OSError:
        print(json.dumps({"status": "output_failed"}), file=sys.stderr)
        return 2
    finally:
        if stream:
            stream.close()
        if reviewer:
            reviewer.client.close()


if __name__ == "__main__":
    raise SystemExit(main())
