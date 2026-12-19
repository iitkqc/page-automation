import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from iitkqc.media.renderer import ConfessionImageGenerator
from iitkqc.media.timing import MAX_REEL_CHARS, Beat
from iitkqc.models import Confession


class RenderingTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def test_story_preview_and_footer_are_optional(self):
        opening = "The hall was quiet. " * 11 + "Then the room "
        text = opening + "exploded with laughter."
        generator = ConfessionImageGenerator(Confession("test", 1, text), self.folder)

        def story(**options):
            with Image.open(generator.create_story_image(**options)) as image:
                return image.copy()

        preview = story()
        self.assertEqual(preview, story(text=opening.strip() + "..."))
        full = story(text=text, max_chars=MAX_REEL_CHARS)
        self.assertNotEqual(full, preview)
        self.assertIsNotNone(full.crop((0, 1750, 1080, 1920)).getbbox())
        summary = story(text=text, footer_text="")
        self.assertIsNone(summary.crop((0, 1750, 1080, 1920)).getbbox())

    def test_reveal_keeps_the_setup_in_place(self):
        beats = [Beat("Got a cycle. ", 90), Beat("Lost the key.", 90)]
        post = Confession("test", 1, "".join(beat.text for beat in beats))
        paths = ConfessionImageGenerator(post).create_reel_cards(beats, self.folder)
        with Image.open(paths[0]) as setup, Image.open(paths[1]) as reveal:
            area = (0, 400, 1080, 951)
            bounds = setup.crop(area).getbbox()
            self.assertIsNotNone(bounds)
            self.assertEqual(reveal.crop(area).getbbox(), bounds)
