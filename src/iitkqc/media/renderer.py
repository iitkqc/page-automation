from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from iitkqc.media.emoji import draw_line, line_bbox
from iitkqc.media.layout import graphemes, paginate
from iitkqc.media.timing import MAX_REEL_CHARS, Beat
from iitkqc.models import Confession

MAX_CAROUSEL_ITEMS = 20
MAX_SUMMARY_STORY_CHARS = 330
FONT_PATH = Path(__file__).resolve().parents[1] / "assets" / "NotoSansDevanagari-Regular.ttf"
TITLE = "IITK QUICK CONFESSIONS"
WIDTH = 1080
PORTRAIT_HEIGHT = 1920
BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
GRAY = (220, 220, 220)
REEL_TEXT = (249, 248, 244)
AMBER = (255, 203, 94)


class MediaReviewRequired(ValueError):
    """The complete source cannot be represented by the current media layout."""


def _canvas(height: int) -> Image.Image:
    return Image.new("RGB", (WIDTH, height), BLACK)


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def _line_width(draw, text, font) -> int:
    left, _, right, _ = line_bbox(draw, text, font)
    return right - left


def _wrap(draw, text: str, font, width: int) -> list[str]:
    def fits(line: str) -> bool:
        return _line_width(draw, line, font) <= width

    lines = []
    for paragraph in text.splitlines():
        line = ""
        for word in paragraph.split():
            if line and fits(f"{line} {word}"):
                line += f" {word}"
                continue
            if line:
                lines.append(line)
            if fits(word):
                line = word
                continue

            chunk = ""
            for cluster in graphemes(word):
                if chunk and not fits(chunk + cluster):
                    lines.append(chunk)
                    chunk = ""
                chunk += cluster
            lines.append(chunk)
            line = ""
        if line:
            lines.append(line)
    return lines or [""]


@dataclass
class _Layout:
    font: ImageFont.FreeTypeFont
    groups: list[list[str]]
    step: int
    height: int


@dataclass(frozen=True)
class _Panel:
    left: int
    top: int
    right: int
    bottom: int
    min_size: int
    spacing: float
    gap: int = 0

    @property
    def width(self) -> int:
        return self.right - self.left

    def fit(self, draw, parts: list[str], start_size: int) -> _Layout | None:
        for size in range(start_size, self.min_size - 1, -2):
            font = _font(size)
            groups = [_wrap(draw, part, font, self.width) for part in parts]
            boxes = [line_bbox(draw, line, font) for group in groups for line in group]
            ink = max(box[3] for box in boxes) - min(box[1] for box in boxes)
            step = max(int(size * self.spacing), ink + 4)
            height = len(boxes) * step + (len(groups) - 1) * self.gap
            if height <= self.bottom - self.top and all(
                right - left <= self.width for left, _, right, _ in boxes
            ):
                return _Layout(font, groups, step, height)
        return None

    def draw_centered(self, draw, text: str, start_size: int) -> None:
        layout = self.fit(draw, [text], start_size)
        if layout is None:
            raise MediaReviewRequired("Text cannot fit the readable panel")
        lines = layout.groups[0]
        boxes = [line_bbox(draw, line, layout.font) for line in lines]
        y = (self.top + self.bottom - layout.height) // 2 - min(box[1] for box in boxes)
        for line, (left, _, right, _) in zip(lines, boxes, strict=True):
            x = (self.left + self.right - left - right) // 2
            draw_line(draw, (x, y), line, layout.font, WHITE)
            y += layout.step


SLIDE = _Panel(120, 180, 960, 970, min_size=34, spacing=1.24)
REEL = _Panel(96, 426, 936, 1476, min_size=34, spacing=1.26, gap=48)


def _slide_font_size(text: str) -> int:
    if len(text) <= 90:
        return 70
    if len(text) <= 180:
        return 62
    if len(text) <= 280:
        return 56
    return 52


def _draw_slide_indicator(draw, slide_num: int, total_slides: int) -> None:
    indicator = f"{slide_num}/{total_slides}"
    font = _font(24)
    left, top, right, bottom = line_bbox(draw, indicator, font)
    x2, y2 = WIDTH - 30, WIDTH - 28
    x = x2 - (right - left) - 24
    y = y2 - (bottom - top) - 16
    draw.rectangle((x, y, x2, y2), fill=WHITE)
    draw.text((x + 12, y + 6), indicator, font=font, fill=BLACK)


def _reel_layout(draw, beats: list[Beat]) -> _Layout:
    layout = REEL.fit(draw, [beat.text for beat in beats], start_size=76)
    if layout is None:
        raise MediaReviewRequired("Reel cannot fit without clipping")

    for group, beat in zip(layout.groups, beats, strict=True):
        if len(group) < 2 or " " in group[-1] or "\n" in beat.text.strip():
            continue
        prefix, _, word = group[-2].rpartition(" ")
        tail = f"{word} {group[-1]}"
        if (
            " " in prefix
            and tail in beat.text
            and _line_width(draw, tail, layout.font) <= REEL.width
        ):
            group[-2:] = [prefix, tail]
    return layout


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    shortened = text[:limit].rsplit(" ", 1)[0].strip()
    return (shortened or text[:limit]).strip() + "..."


class ConfessionImageGenerator:
    def __init__(self, confession: Confession, output_dir: str | Path | None = None):
        self.confession = confession
        self.output_dir = Path(output_dir or "generated_images")

    @property
    def _number(self) -> str:
        return f"#{self.confession.count}" if self.confession.count else ""

    def _save(self, image: Image.Image, filename: str, **options) -> str:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_dir / f"confession_{self.confession.row_num}_{filename}"
        image.save(path, **options)
        return str(path)

    def _draw_header(self, draw, title_y: int, count_y: int, size: int) -> None:
        draw.text((WIDTH // 2, title_y), TITLE, font=_font(size), fill=GRAY, anchor="mm")
        if self._number:
            draw.text(
                (WIDTH // 2, count_y), self._number, font=_font(size - 2), fill=GRAY, anchor="mm"
            )

    def split_text_into_slides(self) -> list[str]:
        draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))

        def fits(text: str) -> bool:
            return SLIDE.fit(draw, [text], SLIDE.min_size) is not None

        text = self.confession.text
        try:
            pages = paginate(text, MAX_REEL_CHARS, fits)
        except ValueError:
            raise MediaReviewRequired("Cannot fit the source text without clipping") from None
        if not pages or "".join(pages) != text:
            raise MediaReviewRequired("Cannot render the entire confession")
        return pages

    def create_slide_image(self, text: str, slide_num: int, total_slides: int) -> str:
        image = _canvas(WIDTH)
        draw = ImageDraw.Draw(image)
        self._draw_header(draw, title_y=52, count_y=104, size=30)
        SLIDE.draw_centered(draw, text, _slide_font_size(text))
        if total_slides > 1:
            _draw_slide_indicator(draw, slide_num, total_slides)
        return self._save(image, f"slide_{slide_num}.jpg", quality=95, subsampling=0)

    def generate_confession_images(self, slides: list[str] | None = None) -> list[str]:
        pages = self.split_text_into_slides() if slides is None else slides
        if not pages or len(pages) > MAX_CAROUSEL_ITEMS or "".join(pages) != self.confession.text:
            raise MediaReviewRequired("Cannot publish an incomplete or oversized carousel")
        return [
            self.create_slide_image(page, index, len(pages))
            for index, page in enumerate(pages, start=1)
        ]

    def create_story_image(
        self,
        text: str | None = None,
        footer_text: str = "Full context is available on the feed.",
        max_chars: int = 240,
        start_size: int = 64,
        min_size: int = 36,
        text_top: int = 330,
        bottom_padding: int = 180,
    ) -> str:
        image = _canvas(PORTRAIT_HEIGHT)
        draw = ImageDraw.Draw(image)
        self._draw_header(draw, title_y=132, count_y=188, size=34)
        if not text:
            text = _truncate(self.split_text_into_slides()[0].strip().strip('"'), 240)
        has_footer = bool(footer_text and footer_text.strip())
        bottom = PORTRAIT_HEIGHT - (270 if has_footer else bottom_padding)
        panel = _Panel(110, text_top, WIDTH - 110, bottom, min_size, spacing=1.2)
        panel.draw_centered(draw, _truncate(text.strip(), max_chars), start_size)
        if has_footer:
            draw.text(
                (WIDTH // 2, PORTRAIT_HEIGHT - 136),
                footer_text,
                font=_font(30),
                fill=GRAY,
                anchor="mm",
            )
        return self._save(image, "story.png", optimize=True)

    def create_reel_cards(self, beats: list[Beat], directory: Path) -> list[Path]:
        """Use the final card's layout so earlier lines stay put across reveals."""
        if "".join(beat.text for beat in beats) != self.confession.text:
            raise MediaReviewRequired("The Reel must contain the complete confession")
        template = _canvas(PORTRAIT_HEIGHT)
        draw = ImageDraw.Draw(template)
        header = _font(32)
        draw.text((REEL.left, 302), TITLE, font=header, fill=REEL_TEXT, anchor="lm")
        draw.text((REEL.right, 302), self._number, font=header, fill=AMBER, anchor="rm")

        layout = _reel_layout(draw, beats)
        top = min(
            line_bbox(draw, line, layout.font)[1] for group in layout.groups for line in group
        )
        start_y = (REEL.top + REEL.bottom) // 2 - layout.height // 2 - top
        segment = (REEL.width + 12) // len(beats)
        paths = []
        for stage in range(len(beats)):
            image = template.copy()
            draw = ImageDraw.Draw(image)
            for i in range(len(beats)):
                x = REEL.left + segment * i
                draw.rounded_rectangle(
                    (x, 368, x + segment - 12, 374),
                    radius=3,
                    fill=AMBER if i <= stage else (56, 57, 60),
                )
            y = start_y
            for i, group in enumerate(layout.groups[: stage + 1]):
                color = REEL_TEXT if i == stage else (184, 186, 192)
                if i and i == len(beats) - 1:
                    color = AMBER
                for line in group:
                    x = REEL.left - line_bbox(draw, line, layout.font)[0]
                    draw_line(draw, (x, y), line, layout.font, color)
                    y += layout.step
                y += REEL.gap
            path = directory / f"beat_{stage}.png"
            image.save(path)
            paths.append(path)
        return paths
