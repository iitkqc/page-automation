"""Build outcome leaderboards and matched pairs from a private Instagram export."""

import argparse
import json
import os
import random
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from iitkqc.editorial.diversity import IST

METRICS = {"like_count": "likes", "shares": "shares", "reach": "reach"}
DETAILS = ("permalink", "qc_post_number", "comments_count", "views", "saved", "total_interactions")


def _format(row: dict) -> str:
    if row["media_product_type"] == "REELS":
        return "Reel"
    return {"IMAGE": "Image", "CAROUSEL_ALBUM": "Carousel"}.get(
        row["media_type"], row["media_type"]
    )


def _rate(row: dict, metric: str) -> float | None:
    if metric not in row:
        return None
    if metric == "reach":
        return row["reach"]
    return 1000 * row[metric] / row["reach"]


def _public_fields(row: dict) -> dict:
    fields = ("id", "format", "timestamp", "month", *METRICS, *DETAILS)
    result = {key: row[key] for key in fields if key in row}
    if row.get("reach", 0) > 0:
        for metric in ("shares", "like_count"):
            if metric in row:
                result[f"{metric}_per_1000"] = round(_rate(row, metric), 4)
    return result


def build(export: dict, *, holdout_from: str) -> dict:
    """Fix leader and control identities before seeing any model predictions."""
    date = datetime.fromisoformat(holdout_from + "-01")
    if date.strftime("%Y-%m") != holdout_from:
        raise ValueError("Invalid hold-out month.")
    snapshot = datetime.fromisoformat(export["snapshot_utc"])
    if snapshot.utcoffset() is None:
        raise ValueError("Snapshot timestamp needs a time zone.")
    all_posts = {}
    cohorts = defaultdict(list)
    for source in export["media"]:
        row = dict(source)
        if not isinstance(row["id"], str) or row["id"] in all_posts:
            raise ValueError("Invalid or repeated media ID.")
        for key in METRICS:
            if key in row and (type(row[key]) is not int or row[key] < 0):
                raise ValueError("Invalid engagement count.")
        published = datetime.fromisoformat(row["timestamp"])
        if published.utcoffset() is None:
            raise ValueError("Publication timestamp needs a time zone.")
        row.update(month=published.astimezone(IST).strftime("%Y-%m"), format=_format(row))
        all_posts[row["id"]] = row
        if row.get("reach", 0) >= 500 and snapshot - published >= timedelta(days=7):
            cohorts[row["month"], row["format"]].append(row)

    tops = {
        metric: sorted(
            (row for row in all_posts.values() if metric in row),
            key=lambda row: (-row[metric], row["id"]),
        )[:100]
        for metric in METRICS
    }
    leaders = {row["id"] for bucket in tops.values() for row in bucket}
    pairs = []
    for metric, bucket in tops.items():
        used = set()
        for rank, leader in enumerate(bucket, start=1):
            cohort = [
                row
                for row in cohorts[leader["month"], leader["format"]]
                if _rate(row, metric) is not None
            ]
            if len(cohort) < 12 or leader not in cohort:
                continue
            cohort.sort(key=lambda row: _rate(row, metric))
            middle = cohort[len(cohort) * 30 // 100 : len(cohort) * 70 // 100]
            controls = [
                row
                for row in middle
                if row["id"] not in used
                and row["id"] not in leaders
                and row[metric] < leader[metric]
                and _rate(row, metric) < _rate(leader, metric)
                and (metric == "reach" or 0.55 <= row["reach"] / leader["reach"] <= 1.8)
            ]
            if not controls:
                continue
            if metric == "reach":
                typical = statistics.median(row["reach"] for row in middle)
                control = min(controls, key=lambda row: (abs(row["reach"] - typical), row["id"]))
            else:
                control = min(
                    controls, key=lambda row: (abs(row["reach"] / leader["reach"] - 1), row["id"])
                )
            used.add(control["id"])
            pairs.append(
                {
                    "metric": METRICS[metric],
                    "rank": rank,
                    "split": "held_out" if leader["month"] >= holdout_from else "development",
                    "leader": _public_fields(leader),
                    "control": _public_fields(control),
                }
            )

    generator = random.Random(8124)
    pilot = []
    for metric in ("shares", "likes", "reach"):
        for split, limit in (("held_out", 18), ("development", 22)):
            group = [pair for pair in pairs if pair["metric"] == metric and pair["split"] == split]
            group.sort(
                key=lambda pair: (
                    pair["leader"]["month"][:4] != holdout_from[:4],
                    generator.random(),
                )
            )
            pilot.extend(group[:limit])
    return {
        "snapshot_utc": export["snapshot_utc"],
        "holdout_from": holdout_from,
        "posts": len(all_posts),
        "leaderboards": {
            METRICS[metric]: [
                dict(_public_fields(row), rank=rank) for rank, row in enumerate(bucket, 1)
            ]
            for metric, bucket in tops.items()
        },
        "pairs": pairs,
        "pilot": pilot,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--holdout-from", required=True, metavar="YYYY-MM")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = build(json.loads(args.export.read_text()), holdout_from=args.holdout_from)
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(result, stream, indent=2, allow_nan=False)
            stream.write("\n")
    except (KeyError, ValueError, TypeError, OSError):
        parser.exit(2, "Invalid export, invalid month, or output already exists.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
