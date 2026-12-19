"""Measure and draw a Pillow line with inline system color emoji."""

import re
from functools import cache, lru_cache
from pathlib import Path

from PIL import Image, ImageFont

from text_layout import graphemes

_EMOJI = re.compile(r"[\u2600-\u27bf\U0001f000-\U0001faff]|.\ufe0f")


@cache
def _emoji_font():
    # These bitmap fonts are only available at specific pixel sizes.
    for path, size in (
        ("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf", 109),
        ("/System/Library/Fonts/Apple Color Emoji.ttc", 160),
    ):
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return None


@lru_cache(maxsize=128)
def _sprite(font, cluster: str, size: int) -> Image.Image | None:
    mask = font.getmask(cluster, mode="RGBA")
    if not mask.getbbox():
        return None
    image = Image.new("RGBA", mask.size)
    image.putdata(mask)
    width = max(1, round(size * image.width / image.height))
    return image.resize((width, size), Image.Resampling.LANCZOS)


def _runs(draw, text, font):
    """Keep each stretch of normal text intact for kerning and shaping."""
    if not _EMOJI.search(text) or (emoji_font := _emoji_font()) is None:
        yield 0, 0, text
        return

    x = start = end = 0
    for cluster in graphemes(text):
        end += len(cluster)
        if not _EMOJI.match(cluster) or "\ufe0e" in cluster or len(cluster) > 32:
            continue
        icon = _sprite(emoji_font, cluster, font.size)
        if icon is None:
            continue
        if run := text[start : end - len(cluster)]:
            yield x, 0, run
            x += round(draw.textlength(run, font=font))
        # Place the bottom of the icon just below the text baseline.
        yield x, font.getmetrics()[0] - round(font.size * 0.88), icon
        x += icon.width
        start = end
    if start < len(text):
        yield x, 0, text[start:]


def line_bbox(draw, text, font) -> tuple[int, int, int, int]:
    """Return line bounds relative to Pillow's default text origin."""
    boxes = []
    for x, y, run in _runs(draw, text, font):
        if isinstance(run, str):
            boxes.append(draw.textbbox((x, y), run, font=font))
        else:
            boxes.append((x, y, x + run.width, y + run.height))
    left, top, right, bottom = zip(*boxes)
    return min(left), min(top), max(right), max(bottom)


def draw_line(draw, xy, text, font, fill) -> None:
    """Draw at the same origin used by line_bbox."""
    for dx, dy, run in _runs(draw, text, font):
        pos = xy[0] + dx, xy[1] + dy
        if isinstance(run, str):
            draw.text(pos, run, font=font, fill=fill)
        elif draw._image.mode == "RGBA":
            draw._image.alpha_composite(run, pos)
        else:
            draw._image.paste(run, pos, run)
