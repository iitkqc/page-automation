import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from iitkqc.media.emoji import _emoji_font, draw_line, line_bbox
from iitkqc.media.renderer import FONT_PATH


class InlineEmojiTests(unittest.TestCase):
    def setUp(self):
        self.font = ImageFont.truetype(FONT_PATH, 48)

    def assert_matches_pillow(self, text):
        image = Image.new("RGB", (650, 100))
        expected = image.copy()
        draw = ImageDraw.Draw(image)
        self.assertEqual(
            line_bbox(draw, text, self.font), draw.textbbox((0, 0), text, font=self.font)
        )
        draw_line(draw, (15, 12), text, self.font, "white")
        ImageDraw.Draw(expected).text((15, 12), text, font=self.font, fill="white")
        self.assertEqual(image, expected)

    def test_normal_text_uses_original_font_and_origin(self):
        for text in ("", "  AV café  ", "नमस्ते दोस्त", "❤︎"):
            self.assert_matches_pillow(text)

    def test_missing_color_font_uses_pillow(self):
        with patch("iitkqc.media.emoji._emoji_font", return_value=None):
            self.assert_matches_pillow("OK 😂❤️")

    def test_common_emoji_are_visible_at_text_size(self):
        if _emoji_font() is None:
            self.skipTest("No system color emoji font")
        for text in ("❤️", "😂", "😭", "💀"):
            with self.subTest(text=text):
                image = Image.new("RGB", (140, 100))
                draw = ImageDraw.Draw(image)
                left, top, right, bottom = line_bbox(draw, text, self.font)
                self.assertEqual(bottom - top, self.font.size)
                self.assertLessEqual(right - left, self.font.size * 1.5)
                self.assertLess(top, self.font.getmetrics()[0])
                self.assertGreater(bottom, self.font.getmetrics()[0])
                draw_line(draw, (10, 10), text, self.font, "white")
                self.assertIsNotNone(image.getbbox())
                if text != "💀":
                    self.assertTrue(any(r > b + 50 for r, g, b in image.getdata()))

    def test_mixed_line_fits_measured_bounds(self):
        if _emoji_font() is None:
            self.skipTest("No system color emoji font")
        image = Image.new("RGBA", (640, 150))
        draw = ImageDraw.Draw(image)
        text = "j नमस्ते 😂❤️ yay"
        left, top, right, bottom = line_bbox(draw, text, self.font)
        draw_line(draw, (30, 20), text, self.font, "white")
        x1, y1, x2, y2 = image.getbbox()
        self.assertGreaterEqual(x1, 30 + left)
        self.assertGreaterEqual(y1, 20 + top)
        self.assertLessEqual(x2, 30 + right)
        self.assertLessEqual(y2, 20 + bottom)
        self.assertLess(30 + right - x2, 8)
