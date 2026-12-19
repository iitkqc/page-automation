"""Build timed beats exclusively from slices of the approved source."""

from dataclasses import dataclass
from math import ceil

from iitkqc.media.layout import sentence_spans
from iitkqc.models import PunchlinePlan

FPS = 30
MAX_REEL_CHARS = 360


@dataclass(frozen=True)
class Beat:
    text: str
    frames: int


def timing_sentences(text: str) -> list[str]:
    if len(text) > MAX_REEL_CHARS:
        return []
    sentences = sentence_spans(text)
    return sentences if 2 <= len(sentences) <= 12 else []


def _reading_frames(text: str) -> int:
    visible = " ".join(text.split())
    seconds = max(2, len(visible) / 16, len(visible.split()) * 60 / 160)
    return ceil((seconds + 0.5) * FPS)


def reel_beats(text: str, plan: PunchlinePlan | None) -> list[Beat]:
    sentences = timing_sentences(text)
    if not plan or plan.reveal_start_sentence > len(sentences):
        return [Beat(text, max(6 * FPS, _reading_frames(text)))]

    opening = plan.opening_end_sentence
    reveal = plan.reveal_start_sentence - 1
    parts = [
        "".join(chunk)
        for chunk in (sentences[:opening], sentences[opening:reveal], sentences[reveal:])
        if chunk
    ]
    if "".join(parts) != text:
        raise ValueError("Incomplete Reel text")

    frames = [_reading_frames(part) for part in parts]
    if plan.tone in {"dry", "sarcastic"}:
        frames[-2] += FPS // 3
    frames[-1] += FPS
    minimum = sum(frames)
    extra = max(0, plan.suggested_duration_seconds * FPS - minimum)
    for i, count in enumerate(frames):
        frames[i] += extra * count // minimum
    frames[-1] += max(0, minimum + extra - sum(frames))
    return [Beat(part, count) for part, count in zip(parts, frames, strict=True)]
