from dataclasses import dataclass, field
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)


class ModelResponse(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class PunchlinePlan(ModelResponse):
    """An untrusted timing suggestion. It cannot supply any public text."""

    format: Literal["punchline_reel"]
    opening_end_sentence: int = Field(ge=1)
    reveal_start_sentence: int = Field(ge=2)
    suggested_duration_seconds: int = Field(ge=6, le=30)
    tone: Literal["sarcastic", "dry", "playful", "warm"]

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.opening_end_sentence >= self.reveal_start_sentence:
            raise ValueError("The reveal must follow the opening")
        return self


@dataclass
class Confession:
    timestamp: str = field(repr=False)
    row_num: int
    text: str = field(repr=False)
    caption: str = field(default="", repr=False)
    category: str | None = None
    count: int | None = None
    story_share_candidate: bool = False
    force_post: bool = False
    story_review_reason: str = field(default="", repr=False)
    moderation_passed: bool = False
    angle: str = "other"
    presentation: PunchlinePlan | None = None
    review_decision: str = ""
    from_reserve: bool = False


class DebateReview(ModelResponse):
    is_safe: bool
    has_competing_views: bool


class ModerationResponse(ModelResponse):
    """Only the individual safety check can approve a submission."""

    is_safe: bool
    rejection_reason: str
    sentiment: str
    category: str
    story_share_candidate: bool
    story_review_reason: str
    caption: str | None = None
    angle: str | None = None
    presentation: PunchlinePlan | None = None
    safety_issues: list[
        Literal[
            "identifying_details",
            "identity_seeking",
            "harassment",
            "hate",
            "sexual_content",
            "threats",
            "dangerous_instructions",
            "self_harm",
            "violence",
            "self_harm_encouragement",
            "unverified_allegations",
            "intimate_rumours",
            "external_sign_in",
            "promotion",
            "unclear_safety",
        ]
    ] = Field(default_factory=list)

    @field_validator("presentation", mode="wrap")
    @classmethod
    def optional_timing(cls, value, handler) -> PunchlinePlan | None:
        try:
            return handler(value)
        except ValidationError:
            return None

    @model_validator(mode="after")
    def check_approval(self) -> Self:
        if self.is_safe and (self.rejection_reason.strip() or self.story_review_reason.strip()):
            raise ValueError("Approval conflicts with rejection notes")
        if not self.is_safe and self.story_share_candidate:
            raise ValueError("Rejection conflicts with Story approval")
        return self


Rating = Annotated[int, Field(ge=0, le=4)]


class ConfessionScore(ModelResponse):
    """ID is local to this batch. No generated copy or model-supplied totals."""

    id: int = Field(ge=1)
    sendability: Rating
    relatability: Rating
    storytelling: Rating
    emotional_impact: Rating
    iitk_specificity: Rating

    @property
    def weighted_score(self) -> float:
        """Editorial score out of 100, with no intermediate rounding."""
        return (
            35 * self.sendability
            + 20 * self.relatability
            + 20 * self.storytelling
            + 15 * self.emotional_impact
            + 10 * self.iitk_specificity
        ) / 4


class ConfessionSelectionResponse(ModelResponse):
    scores: list[ConfessionScore]

    def ranked(self, candidate_count: int) -> list[ConfessionScore]:
        """Require one result per input before using any result."""
        if sorted(score.id for score in self.scores) != list(range(1, candidate_count + 1)):
            raise RuntimeError(
                "Incomplete or invalid scoring batch. Retry without changing row statuses."
            )
        return sorted(
            self.scores,
            key=lambda score: (-score.weighted_score, -score.sendability, score.id),
        )
