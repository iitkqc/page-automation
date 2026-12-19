"""Offline rendering and publication checks for complete stories."""

import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests
from PIL import Image

from iitkqc.integrations.instagram import InstagramPoster
from iitkqc.media.renderer import ConfessionImageGenerator, MediaReviewRequired
from iitkqc.media.timing import reel_beats
from iitkqc.models import Confession

LONG = "Never saw this coming! " * 160 + "और फिर? “वो मैं था!”"


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.folder = self.enterContext(TemporaryDirectory())
        self.post = Confession("test", 1, LONG, moderation_passed=True)
        self.poster = InstagramPoster()
        self.poster.instagram_page_id = "test"
        self.poster.access_token = "private-token"
        self.enterContext(patch("iitkqc.integrations.instagram.time.sleep"))
        self.request = self.enterContext(patch("iitkqc.integrations.instagram.requests.post"))

    def test_real_render_keeps_every_page_after_ten(self):
        generator = ConfessionImageGenerator(self.post, self.folder)
        slides = generator.split_text_into_slides()
        self.assertGreater(len(slides), 10)
        self.assertEqual("".join(slides), LONG)
        self.assertTrue(slides[-1].endswith("“वो मैं था!”"))
        images = generator.generate_confession_images(slides)
        self.assertEqual(len(images), len(slides))
        with Image.open(images[-1]) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertIsNotNone(image.crop((120, 180, 960, 970)).getbbox())
        with self.assertRaises(ValueError):
            generator.generate_confession_images(slides[:-1])

    def test_height_and_wide_words_cannot_clip(self):
        for text in ("Line?!\n" * 48, "W" * 500, " ".join(["W" * 26] * 13)):
            with self.subTest(length=len(text)):
                self.post.text = text
                generator = ConfessionImageGenerator(self.post, self.folder)
                slides = generator.split_text_into_slides()
                self.assertEqual("".join(slides), text)
                if len(slides) == 1:
                    generator.create_reel_cards(reel_beats(text, None), Path(self.folder))
                else:
                    self.assertEqual(len(generator.generate_confession_images(slides)), len(slides))

    def test_over_twenty_holds_everything_before_upload(self):
        self.post.text = LONG * 2
        self.poster.uploads.carousel = Mock()
        with self.assertRaises(MediaReviewRequired):
            self.poster.publish_confession(self.post)
        self.poster.uploads.carousel.assert_not_called()
        self.request.assert_not_called()
        self.assertIn("Holding", self.output.getvalue())

    def test_exactly_twenty_children_in_source_order(self):
        self.request.return_value.raise_for_status.return_value = None
        ids = [str(i) for i in range(20)]
        self.request.return_value.json.side_effect = [{"id": i} for i in ids + ["parent"]]
        self.assertEqual(self.poster.create_instagram_carousel(ids), "parent")
        self.assertEqual(self.request.call_count, 21)
        self.assertEqual(self.request.call_args.kwargs["data"]["children"], ",".join(ids))

    def test_unrenderable_grapheme_goes_to_review_before_upload(self):
        self.poster.uploads.carousel = Mock()
        with (
            patch("iitkqc.media.renderer.paginate", side_effect=ValueError),
            self.assertRaises(MediaReviewRequired),
        ):
            self.poster.publish_confession(self.post)
        self.poster.uploads.carousel.assert_not_called()
        self.request.assert_not_called()

    def test_missing_upload_never_becomes_a_partial_carousel(self):
        self.poster.uploads.carousel = Mock(return_value=["first", "second"])
        self.poster.create_instagram_carousel = Mock()
        with patch.object(
            ConfessionImageGenerator,
            "generate_confession_images",
            side_effect=lambda slides: ["file"] * len(slides),
        ):
            self.assertFalse(self.poster.publish_confession(self.post))
        self.poster.create_instagram_carousel.assert_not_called()

    def test_missing_child_id_stops_parent_creation(self):
        for urls in (["first"], ["first", ""], ["first"] * 21):
            self.assertFalse(self.poster.create_instagram_carousel(urls))
        self.request.assert_not_called()
        self.request.return_value.json.side_effect = [{"id": "one"}, {}]
        self.assertFalse(self.poster.create_instagram_carousel(["first", "second"]))
        self.assertEqual(self.request.call_count, 2)

    def test_upload_and_publication_logs_do_not_leak_urls_or_tokens(self):
        sensitive = "https://example.invalid/?access_token=private-token"
        response = Mock(status_code=400, text=sensitive)
        failure = requests.HTTPError(sensitive, response=response)
        with patch("iitkqc.integrations.instagram.requests.get", side_effect=failure):
            self.assertFalse(self.poster.pick_trending_music())
        self.request.side_effect = failure
        self.assertFalse(self.poster.publish_instagram_post("test"))
        with patch(
            "iitkqc.integrations.uploads.cloudinary.uploader.upload",
            return_value={"secure_url": sensitive},
        ):
            self.poster.uploads.carousel(["file"])
            self.poster.uploads.upload("file", video=True)
        self.assertNotIn("private-token", self.output.getvalue())
