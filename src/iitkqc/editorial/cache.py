"""Authenticate approved editorial metadata held in a writable worksheet."""

import hmac
import json

from iitkqc.editorial.captions import clean_caption
from iitkqc.editorial.prompts import (
    DEBATE_CHECK_PROMPT,
    DEBATE_SCORING_PROMPT,
    MODERATION_PROMPT,
    SCORING_PROMPT,
)
from iitkqc.editorial.topics import IITK_CONTENT_CATEGORIES, normalize_category
from iitkqc.media.timing import timing_sentences
from iitkqc.models import Confession, ConfessionScore, ModelResponse, PunchlinePlan

SCHEMA = "qc-review-v1"
ANGLES = ("debate", "humour", "discussion", "heartfelt", "other")


class _Approval(ModelResponse):
    category: str
    angle: str
    caption: str
    story_share_candidate: bool
    presentation: PunchlinePlan | None
    score: ConfessionScore


class ReviewCache:
    def __init__(self, secret: str, model: str):
        if not secret or not secret.strip() or not model or not model.strip():
            raise ValueError("Review cache requires a credential and model")
        self._key = secret.encode()
        self._model = model

    def _tag(self, post: Confession, payload: str) -> str:
        binding = [
            SCHEMA,
            self._model,
            MODERATION_PROMPT,
            DEBATE_CHECK_PROMPT,
            DEBATE_SCORING_PROMPT,
            SCORING_PROMPT,
            post.text,
            post.timestamp,
            post.row_num,
            post.force_post,
            payload,
        ]
        message = json.dumps(binding, ensure_ascii=False).encode()
        return hmac.digest(self._key, message, "sha256").hex()

    def encode(self, post: Confession, score: ConfessionScore) -> str:
        if post.moderation_passed is not True or post.force_post or post.story_review_reason:
            raise ValueError("Only approved regular submissions can be cached")
        if not isinstance(score, ConfessionScore):
            raise ValueError("Expected a validated score")
        approval = _Approval(
            category=normalize_category(post.category),
            angle=post.angle if post.angle in ANGLES else "other",
            caption="" if post.presentation else clean_caption(post.caption, source=post.text),
            story_share_candidate=post.story_share_candidate,
            presentation=post.presentation.model_dump() if post.presentation else None,
            score=score.model_dump(),
        )
        payload = approval.model_dump_json()
        return f"{self._tag(post, payload)}.{payload}"

    def restore(self, post: Confession, token: str) -> ConfessionScore | None:
        if post.force_post or not isinstance(token, str):
            return None
        tag, separator, payload = token.partition(".")
        try:
            if not separator or not hmac.compare_digest(tag, self._tag(post, payload)):
                return None
            approval = _Approval.model_validate_json(payload)
        except (TypeError, ValueError):
            return None

        if approval.category not in IITK_CONTENT_CATEGORIES or approval.angle not in ANGLES:
            return None
        plan = approval.presentation
        if plan and plan.reveal_start_sentence > len(timing_sentences(post.text)):
            return None
        caption = "" if plan else clean_caption(approval.caption, source=post.text)

        post.category = approval.category
        post.angle = approval.angle
        post.caption = caption
        post.presentation = plan
        post.story_share_candidate = approval.story_share_candidate
        post.story_review_reason = ""
        post.moderation_passed = True
        return approval.score
