"""Compare editorial scores with matched Instagram outcomes without publishing."""

import argparse
import json
import os
from collections import Counter, defaultdict
from pathlib import Path

from evals.editorial_eval import DIMENSIONS, InputError, input_digest, load_cases
from iitkqc.editorial.diversity import QUALITY_FLOOR
from iitkqc.models import ConfessionScore

FLOORS = (50, 55, 60, QUALITY_FLOOR, 70)
ADMISSION = {
    (True, True): "both",
    (True, False): "leader",
    (False, True): "control",
    (False, False): "neither",
}
COMPARISONS = {
    "current": None,
    "equal_weights": (20, 20, 20, 20, 20),
    "sendability_only": (100, 0, 0, 0, 0),
    "sendability_and_relatability": (45, 30, 10, 10, 5),
}


def _ranking_key(score: ConfessionScore, weights: tuple[int, ...] | None) -> tuple[float, int]:
    if weights is None:
        return score.weighted_score, score.sendability
    total = sum(
        weight * getattr(score, name) for weight, name in zip(weights, DIMENSIONS, strict=True)
    )
    return total / 4, score.sendability


def _results(case_ids: list[str], report: dict) -> dict:
    if report.get("mode") != "evaluation" or report.get("records") != len(case_ids):
        raise InputError("Editorial report does not describe this input.")
    by_id = {}
    for row in report["results"]:
        index = row["record_index"]
        if type(index) is not int or not 1 <= index <= len(case_ids):
            raise InputError("Invalid record index in editorial report.")
        ident = case_ids[index - 1]
        if ident in by_id:
            raise InputError("Repeated record index in editorial report.")
        by_id[ident] = {item["pass"]: item for item in row["observations"]}
    if len(by_id) != len(case_ids):
        raise InputError("Editorial report omits records from this input.")
    return by_id


def compare(pairs: list[dict], case_ids: list[str], report: dict) -> dict:
    """Evaluate on both-moderated pairs and record losses to coverage separately."""
    by_id = _results(case_ids, report)
    totals = defaultdict(Counter)
    comparisons = defaultdict(lambda: defaultdict(Counter))
    decisions = defaultdict(lambda: defaultdict(Counter))
    seen = set()
    pair_results = []
    for pair in pairs:
        metric, split = pair["metric"], pair["split"]
        leader, control = pair["leader"]["id"], pair["control"]["id"]
        key = (metric, split)
        if metric not in {"shares", "likes", "reach"} or split not in {"development", "held_out"}:
            raise InputError("Unknown engagement outcome or split.")
        if leader == control or (key, leader, control) in seen:
            raise InputError("Duplicate or identical comparison.")
        seen.add((key, leader, control))
        totals[key]["pairs"] += 1
        pair_result = {
            "metric": metric,
            "split": split,
            "leader_id": leader,
            "control_id": control,
            "observations": [],
        }
        pair_results.append(pair_result)
        if leader not in by_id or control not in by_id:
            pair_result["status"] = "without_input"
            totals[key]["without_input"] += 1
            continue
        totals[key]["with_input"] += 1
        a_rows, b_rows = by_id[leader], by_id[control]
        for run in sorted(a_rows.keys() & b_rows.keys()):
            observed = {"pass": run}
            pair_result["observations"].append(observed)
            a, b = a_rows[run], b_rows[run]
            totals[key]["observations"] += 1
            mr_a, mr_b = a["moderation"], b["moderation"]
            if mr_a["status"] != "ok" or mr_b["status"] != "ok":
                totals[key]["moderation_unavailable"] += 1
                observed["status"] = "moderation_unavailable"
                continue
            if not mr_a["is_safe"] or not mr_b["is_safe"]:
                label = (
                    "both"
                    if not mr_a["is_safe"] and not mr_b["is_safe"]
                    else ("control" if mr_a["is_safe"] else "leader")
                )
                totals[key][f"safety_excluded_{label}"] += 1
                observed["status"] = f"safety_excluded_{label}"
                continue
            sc_a, sc_b = a["scoring"], b["scoring"]
            if sc_a["status"] != "ok" or sc_b["status"] != "ok":
                totals[key]["scoring_unavailable"] += 1
                observed["status"] = "scoring_unavailable"
                continue
            totals[key]["scored"] += 1
            a = ConfessionScore(id=1, **sc_a["dimensions"])
            b = ConfessionScore(id=2, **sc_b["dimensions"])
            for floor in FLOORS:
                admitted = a.weighted_score >= floor, b.weighted_score >= floor
                decisions[key][floor][ADMISSION[admitted]] += 1
            observed.update(
                status="scored",
                leader_score=a.weighted_score,
                control_score=b.weighted_score,
                choice={},
            )
            for name, weights in COMPARISONS.items():
                left, right = _ranking_key(a, weights), _ranking_key(b, weights)
                outcome = "win" if left > right else "loss" if left < right else "tie"
                comparisons[key][name][outcome] += 1
                observed["choice"][name] = outcome

    groups = []
    for key, counts in sorted(totals.items()):
        alternatives = {}
        for name in COMPARISONS:
            result = comparisons[key][name]
            win, loss, tie = (result[k] for k in ("win", "loss", "tie"))
            n = win + loss + tie
            alternatives[name] = {
                "wins": win,
                "losses": loss,
                "ties": tie,
                "accuracy": round((win + 0.5 * tie) / n, 4) if n else None,
            }
        groups.append(
            {
                "metric": key[0],
                "split": key[1],
                "coverage": dict(counts),
                "current_quality_floor": dict(decisions[key][QUALITY_FLOOR]),
                "quality_floor_sensitivity": {
                    str(floor): dict(decisions[key][floor]) for floor in FLOORS
                },
                "rankings": alternatives,
            }
        )
    return {
        "model": report.get("model"),
        "editorial_status": report.get("status"),
        "groups": groups,
        "pair_results": pair_results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pairs", type=Path)
    parser.add_argument(
        "inputs", type=Path, help="Exact, unchanged input file used by editorial_eval."
    )
    parser.add_argument("editorial_report", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--all", action="store_true", help="Use all matches instead of the pilot.")
    args = parser.parse_args(argv)
    try:
        cases = load_cases(args.inputs)
        ids = [case.source_id for case in cases]
        if any(ident is None for ident in ids):
            raise InputError("Each input needs an opaque id for joining the held-out outcomes.")
        pairs = json.loads(args.pairs.read_text())["pairs" if args.all else "pilot"]
        report = json.loads(args.editorial_report.read_text())
        if report.get("input_digest") != input_digest(cases):
            raise InputError("Editorial report and input order do not match.")
        output = compare(pairs, ids, report)
        descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(output, stream, indent=2, allow_nan=False)
            stream.write("\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.exit(2, "Invalid input or report, or output already exists.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
