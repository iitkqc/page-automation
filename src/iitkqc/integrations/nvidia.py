import json
import os

from openai import OpenAI, OpenAIError

from iitkqc.editorial.cache import ReviewCache
from iitkqc.editorial.captions import clean_caption
from iitkqc.editorial.diversity import RankedPost
from iitkqc.editorial.prompts import (
    DEBATE_CHECK_PROMPT,
    DEBATE_SCORING_PROMPT,
    MODERATION_PROMPT,
    SCORING_PROMPT,
)
from iitkqc.editorial.safety import safety_issue
from iitkqc.editorial.topics import normalize_category
from iitkqc.media.timing import timing_sentences
from iitkqc.models import (
    Confession,
    ConfessionScore,
    ConfessionSelectionResponse,
    DebateReview,
    ModelResponse,
    ModerationResponse,
)

DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    """Reject ambiguous JSON, e.g. two conflicting is_safe decisions."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Repeated JSON key")
        result[key] = value
    return result


class NvidiaReviewer:
    """Use the existing NVIDIA endpoint for separate moderation and scoring calls."""

    def __init__(self):
        api_key = os.getenv("NVIDIA_API_KEY")
        if not api_key:
            raise ValueError("NVIDIA_API_KEY environment variable not set.")
        self.client = OpenAI(base_url="https://integrate.api.nvidia.com/v1", api_key=api_key)
        self.model = os.getenv("MODEL_NAME") or DEFAULT_MODEL
        self.cache = ReviewCache(api_key, self.model)

    def _request_json[T: ModelResponse](self, prompt: str, data: dict, schema: type[T]) -> T:
        options = {}
        if self.model == DEFAULT_MODEL:
            options["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
                ],
                response_format={"type": "json_object"},
                temperature=0.1,
                **options,
            )
            choice = response.choices[0]
            if choice.finish_reason != "stop" or not choice.message.content:
                raise ValueError("Incomplete model response")
            payload = json.loads(choice.message.content, object_pairs_hook=_unique_keys)
            return schema.model_validate(payload)
        except (OpenAIError, ValueError, TypeError, IndexError, AttributeError) as exc:
            raise RuntimeError(
                f"{schema.__name__} failed ({type(exc).__name__}). Batch left pending."
            ) from None

    def review(self, confession_text: str, *, allow_reel: bool = True) -> ModerationResponse:
        if issue := safety_issue(confession_text):
            return ModerationResponse(
                is_safe=False,
                rejection_reason=issue.replace("_", " "),
                sentiment="Neutral",
                category="campus_life",
                story_share_candidate=False,
                story_review_reason="",
                safety_issues=[issue],
            )
        data = {"text": confession_text}
        sentences = timing_sentences(confession_text) if allow_reel else []
        if sentences:
            data["sentences"] = sentences
        result = self._request_json(MODERATION_PROMPT, data, ModerationResponse)
        if (
            result.is_safe
            and not result.safety_issues
            and (result.angle or "").strip().casefold() in {"discussion", "debate"}
        ):
            check = self._request_json(DEBATE_CHECK_PROMPT, {"text": confession_text}, DebateReview)
            if not check.is_safe:
                result.safety_issues = ["unclear_safety"]
            result.angle = "debate" if check.is_safe and check.has_competing_views else "discussion"
            if result.angle == "debate":
                result.caption = ""
                result.presentation = None
                result.story_share_candidate = False
        if result.safety_issues:
            result.is_safe = False
            result.rejection_reason = result.safety_issues[0].replace("_", " ")
            result.story_share_candidate = False
            result.story_review_reason = ""
        if result.presentation and (
            not result.is_safe or result.presentation.reveal_start_sentence > len(sentences)
        ):
            result.presentation = None
        result.category = normalize_category(result.category)
        result.caption = (
            clean_caption(result.caption, source=confession_text)
            if result.is_safe and result.presentation is None
            else ""
        )
        return result

    def rank_confessions(self, confessions: list[Confession]) -> list[ConfessionScore]:
        """Request one rating per approved text. Apply weights and ties locally."""
        if not confessions:
            return []
        if any(item.moderation_passed is not True for item in confessions):
            raise RuntimeError("Cannot rank a submission without moderation approval.")

        groups = {}
        for index, item in enumerate(confessions, start=1):
            prompt = DEBATE_SCORING_PROMPT if item.angle == "debate" else SCORING_PROMPT
            groups.setdefault(prompt, []).append((index, item.text))

        scores = []
        for prompt, group in groups.items():
            candidates = [
                {"id": local_id, "text": text} for local_id, (_, text) in enumerate(group, start=1)
            ]
            result = self._request_json(
                prompt, {"candidates": candidates}, ConfessionSelectionResponse
            )
            for score in result.ranked(len(group)):
                original_id, _ = group[score.id - 1]
                scores.append(score.model_copy(update={"id": original_id}))
        return ConfessionSelectionResponse(scores=scores).ranked(len(confessions))

    def rank_eligible(self, confessions: list[Confession]) -> list[RankedPost]:
        """Validate the full batch before pairing approved texts with positive scores."""
        return [
            RankedPost(confessions[score.id - 1], score)
            for score in self.rank_confessions(confessions)
            if score.weighted_score > 0
        ]
