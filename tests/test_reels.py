"""Model-to-renderer checks using synthetic confessions and offline provider replies."""

import io
import json
import os
import shutil
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from PIL import Image, ImageChops, ImageStat

from confession_image_generator import ConfessionImageGenerator
from gemini_processor import GeminiProcessor
from insta_poster import InstagramPoster
from main import ConfessionAutomation
from model import Confession, PunchlinePlan
from reel_generator import create_reel
from reel_timing import FPS, reel_beats

TEXT = "“Midsem ke liye padha?!”  Haan...\nGalat subject tha। 💀"
PLAN = {
    "format": "punchline_reel",
    "opening_end_sentence": 1,
    "reveal_start_sentence": 3,
    "suggested_duration_seconds": 12,
    "tone": "sarcastic",
}


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, {"NVIDIA_API_KEY": "offline"}))
        self.enterContext(patch("gemini_processor.OpenAI"))
        self.app = ConfessionAutomation()
        self.processor = self.app.gemini_processor = GeminiProcessor()
        self.request = self.processor.client.chat.completions.create
        self.choice = self.request.return_value.choices[0]
        self.choice.finish_reason = "stop"

    def reply(self, plan, **changes):
        self.choice.message.content = json.dumps(
            {
                "is_safe": True,
                "rejection_reason": "",
                "sentiment": "Mixed",
                "category": "exam_endsem_panic",
                "story_share_candidate": False,
                "story_review_reason": "",
                "caption": "A syllabus of surprises.",
                "presentation": plan,
                **changes,
            }
        )

    def test_indices_refer_to_exact_original_sentences_in_one_call(self):
        self.reply(PLAN)
        post = Confession("test", 1, TEXT, force_post=True)
        self.assertEqual(self.app.moderate_confessions([post]), [post])
        self.request.assert_called_once()
        payload = json.loads(self.request.call_args.kwargs["messages"][1]["content"])
        self.assertEqual(payload["text"], TEXT)
        self.assertEqual("".join(payload["sentences"]), TEXT)
        self.assertEqual(post.caption, "")
        self.assertEqual(post.presentation, PunchlinePlan(**PLAN))
        self.assertEqual(post.text, TEXT)

    def test_bad_timing_is_optional_but_bad_safety_still_fails_closed(self):
        for plan in (
            None,
            "just a joke",
            {},
            {**PLAN, "extra": "new copy"},
            {**PLAN, "opening_end_sentence": True},
            {**PLAN, "reveal_start_sentence": 1},
            {**PLAN, "reveal_start_sentence": 22},
            {**PLAN, "tone": "payload"},
            {**PLAN, "suggested_duration_seconds": 700},
            {**PLAN, "format": "something_else"},
        ):
            with self.subTest(plan=plan):
                self.reply(plan)
                result = self.processor.moderate_and_shortlist_confession(TEXT)
                self.assertTrue(result.is_safe)
                self.assertIsNone(result.presentation)
                self.assertEqual(result.caption, "A syllabus of surprises.")
        self.reply({"invalid": 1}, is_safe="true")
        with self.assertRaises(RuntimeError):
            self.processor.moderate_and_shortlist_confession(TEXT)
        self.reply(PLAN, is_safe=False, rejection_reason="Unsafe")
        rejected = self.processor.moderate_and_shortlist_confession(TEXT)
        self.assertFalse(rejected.is_safe)
        self.assertIsNone(rejected.presentation)

    def test_no_hints_for_long_text_or_for_review_stories(self):
        for text, allow_reel in ((TEXT * 10, True), (TEXT, False), ("One line.", True)):
            self.reply(PLAN)
            result = self.processor.moderate_and_shortlist_confession(text, allow_reel=allow_reel)
            payload = json.loads(self.request.call_args.kwargs["messages"][1]["content"])
            self.assertEqual(payload, {"text": text})
            self.assertIsNone(result.presentation)


class ReelTests(unittest.TestCase):
    def test_no_rewrite_or_dropped_tail_with_two_or_three_beats(self):
        text = "What?!  “मुझे नहीं मालूम।”\nTurns out...  It was me! Again."
        for end, expected in ((1, 3), (2, 2)):
            beats = reel_beats(text, PunchlinePlan(**{**PLAN, "opening_end_sentence": end}))
            self.assertEqual(len(beats), expected)
            self.assertEqual("".join(b.text for b in beats), text)
            self.assertEqual(beats[-1].text, "Turns out...  It was me! Again.")
            self.assertEqual(sum(b.frames for b in beats), FPS * 12)

    def test_minimum_reading_time_protects_the_reveal(self):
        long_ending = "This is the ending. " * 9
        text = "First? Second! " + long_ending
        beats = reel_beats(text, PunchlinePlan(**{**PLAN, "suggested_duration_seconds": 6}))
        self.assertEqual(beats[-1].text, long_ending)
        self.assertGreater(beats[-1].frames, 13 * FPS)
        for normal in ("Only this.", TEXT):
            plain = reel_beats(normal, None)
            self.assertEqual([b.text for b in plain], [normal])
            self.assertGreaterEqual(plain[0].frames, 6 * FPS)
        self.assertEqual(len(reel_beats("Only one!", PunchlinePlan(**PLAN))), 1)

    @unittest.skipUnless(shutil.which("ffmpeg"), "Needs the runner's FFmpeg")
    def test_mp4_has_every_timed_card_in_order_and_the_whole_last_hold(self):
        # Use small, solid cards to check decoded timing independent of language and fonts.
        with TemporaryDirectory() as directory:
            root = Path(directory)
            colors = ["red", "green", "blue"]
            paths = [root / f"{name}.png" for name in colors]
            for path, color in zip(paths, colors, strict=True):
                Image.new("RGB", (90, 160), color).save(path)
            for plan in (None, {**PLAN, "opening_end_sentence": 2}, PLAN):
                beats = reel_beats(TEXT, PunchlinePlan(**plan) if plan else None)
                output = root / "clip.mp4"
                create_reel(paths[: len(beats)], beats, output)
                pixels = subprocess.check_output(
                    [
                        "ffmpeg",
                        "-loglevel",
                        "error",
                        "-i",
                        str(output),
                        "-vf",
                        "scale=1:1",
                        "-fps_mode",
                        "passthrough",
                        "-f",
                        "rawvideo",
                        "-pix_fmt",
                        "rgb24",
                        "pipe:1",
                    ]
                )
                self.assertEqual(len(pixels), sum(b.frames for b in beats) * 3)
                offset = 0
                for expected, beat in enumerate(beats):
                    for frame in (offset + 9, offset + beat.frames - 1):
                        rgb = pixels[frame * 3 : frame * 3 + 3]
                        self.assertEqual(rgb.index(max(rgb)), expected)
                    offset += beat.frames

    def test_every_format_keeps_the_classic_black_background(self):
        with TemporaryDirectory() as folder:
            post = Confession("test", 1, TEXT, count=123, sentiment="Positive")
            generator = ConfessionImageGenerator(post, folder)
            paths = [generator.create_slide_image(TEXT, 1, 2), generator.create_story_image(TEXT)]
            for name, plan in (("plain", None), ("timed", PunchlinePlan(**PLAN))):
                directory = Path(folder) / name
                directory.mkdir()
                paths.extend(generator.create_reel_cards(reel_beats(TEXT, plan), directory))
            for path in paths:
                with self.subTest(card=path), Image.open(path) as image:
                    # This margin is outside all text, numbering and progress bars.
                    self.assertIsNone(image.crop((0, 0, 16, image.height)).getbbox())

    def test_rendered_card_has_no_premature_reveal(self):
        post = Confession("test", 1, TEXT, count=123)
        beats = reel_beats(post.text, PunchlinePlan(**PLAN))
        with TemporaryDirectory() as folder:
            paths = ConfessionImageGenerator(post).create_reel_cards(beats, Path(folder))
            self.assertEqual(len(paths), 3)
            with Image.open(paths[0]) as first, Image.open(paths[2]) as last:
                self.assertEqual(first.size, (1080, 1920))
                self.assertIsNotNone(ImageChops.difference(first, last).getbbox())
                for image, highlighted in ((first, False), (last, True)):
                    r, _, b = image.crop((0, 410, 1080, 1500)).split()
                    self.assertEqual(
                        ImageStat.Stat(ImageChops.subtract(r, b)).extrema[0][1] > 90, highlighted
                    )

    def test_failed_upload_cleans_all_cards_and_video(self):
        poster = InstagramPoster()
        post = Confession(
            "test", 1, TEXT, moderation_passed=True, presentation=PunchlinePlan(**PLAN)
        )
        poster.upload_video_to_cloudinary = Mock(return_value="")
        poster.create_instagram_reel = Mock()
        with patch("insta_poster.create_reel") as encode:
            encode.side_effect = lambda cards, beats, output: output.touch()
            self.assertFalse(poster.schedule_instagram_post(post))
        paths, _, output = encode.call_args.args
        self.assertEqual(len(paths), 3)
        self.assertFalse(output.parent.exists())
        poster.create_instagram_reel.assert_not_called()
