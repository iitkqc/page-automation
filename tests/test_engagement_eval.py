import unittest

from evals.editorial_eval import Case, input_digest
from evals.engagement_dataset import build
from evals.engagement_eval import compare


def _result(index, *, safe, ratings=None):
    score = {"status": "not_run"}
    if ratings is not None:
        score = {
            "status": "ok",
            "dimensions": dict(
                zip(
                    (
                        "sendability",
                        "relatability",
                        "storytelling",
                        "emotional_impact",
                        "iitk_specificity",
                    ),
                    ratings,
                    strict=True,
                )
            ),
        }
    return {
        "record_index": index,
        "observations": [
            {
                "pass": 1,
                "moderation": {"status": "ok", "is_safe": safe},
                "scoring": score,
            }
        ],
    }


def _pair(a, b):
    return {"metric": "shares", "split": "held_out", "leader": {"id": a}, "control": {"id": b}}


class EngagementEvalTests(unittest.TestCase):
    def test_joins_by_id_and_separates_quality_floor_from_ranking(self):
        report = {
            "mode": "evaluation",
            "records": 3,
            "results": [
                _result(1, safe=True, ratings=(1, 2, 2, 2, 2)),
                _result(2, safe=True, ratings=(3, 3, 3, 2, 2)),
                _result(3, safe=False),
            ],
        }
        result = compare(
            [
                _pair("winner", "ordinary"),
                _pair("excluded", "ordinary"),
                _pair("missing", "ordinary"),
            ],
            ["ordinary", "winner", "excluded"],
            report,
        )
        [group] = result["groups"]
        self.assertEqual(group["coverage"]["scored"], 1)
        self.assertEqual(group["coverage"]["safety_excluded_leader"], 1)
        self.assertEqual(group["coverage"]["without_input"], 1)
        self.assertEqual(group["rankings"]["current"]["accuracy"], 1)
        self.assertEqual(group["current_quality_floor"], {"leader": 1})

    def test_ties_are_neutral_and_record_order_changes_the_digest(self):
        cases = [Case(1, "first", "a"), Case(2, "second", "b")]
        self.assertNotEqual(input_digest(cases), input_digest(cases[::-1]))
        score = (2, 2, 2, 2, 2)
        report = {
            "mode": "evaluation",
            "records": 2,
            "results": [_result(1, safe=True, ratings=score), _result(2, safe=True, ratings=score)],
        }
        [group] = compare([_pair("a", "b")], ["a", "b"], report)["groups"]
        self.assertEqual(group["rankings"]["current"]["accuracy"], 0.5)
        self.assertEqual(group["current_quality_floor"], {"neither": 1})


class EngagementDatasetTests(unittest.TestCase):
    def test_ranks_metrics_independently_and_preserves_missing_values(self):
        common = {
            "timestamp": "2026-10-15T12:00:00+00:00",
            "media_type": "CAROUSEL_ALBUM",
            "media_product_type": "FEED",
            "caption": "omit caption",
        }
        media = [
            dict(common, id="a", reach=1000, shares=90, like_count=15),
            dict(common, id="b", reach=1300, shares=10, like_count=20),
            dict(common, id="c", like_count=1),
        ]
        result = build(
            {"snapshot_utc": "2026-11-01T00:00:00+00:00", "media": media},
            holdout_from="2026-09",
        )
        top = result["leaderboards"]
        self.assertEqual(top["reach"][0]["id"], "b")
        self.assertEqual(top["shares"][0]["shares_per_1000"], 90)
        self.assertEqual(top["likes"][0]["id"], "b")
        self.assertNotIn("reach", top["likes"][-1])
        self.assertNotIn("caption", top["likes"][0])
        self.assertEqual(result["pairs"], [])
