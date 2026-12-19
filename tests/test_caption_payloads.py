"""Check Instagram container requests without contacting Instagram."""

import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

import requests

from iitkqc.integrations.instagram import InstagramPoster

CAPTION = "Three semesters of character development for this ending."


class CaptionPayloadTests(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.poster = InstagramPoster()
        self.poster.instagram_page_id = "offline-page"
        self.poster.access_token = "offline-token"
        self.post = self.enterContext(patch("iitkqc.integrations.instagram.requests.post"))
        self.post.return_value.json.return_value = {"id": "container"}

    def feed_payloads(self, **kwargs):
        self.post.reset_mock()
        self.assertEqual(self.poster.create_instagram_reel("clip.mp4", **kwargs), "container")
        self.assertEqual(
            self.poster.create_instagram_carousel(["one.jpg", "two.jpg"], **kwargs), "container"
        )
        reel, first, second, parent = self.post.call_args_list

        for item in (first, second):
            self.assertNotIn("caption", item.kwargs["data"])
        self.assertEqual(parent.kwargs["data"]["media_type"], "CAROUSEL")
        return reel.kwargs["json"], parent.kwargs["data"]

    def test_only_reel_and_carousel_parent_receive_exact_caption(self):
        for line in (
            CAPTION,
            "Every wing has that one person who knows everybody’s business.",
            "Chai peene gaye the, viva kaise ho gaya?",
            "इस बार चाय के साथ वाइवा भी मिल गया।",
        ):
            with self.subTest(line=line):
                for payload in self.feed_payloads(caption=line):
                    self.assertEqual(payload["caption"], line)

    def test_missing_or_invalid_caption_is_omitted(self):
        for kwargs in (
            {},
            {"caption": None},
            {"caption": ""},
            {"caption": "  \n "},
            {"caption": f"{CAPTION} #iitk"},
            {"caption": f"Admin reply: {CAPTION}"},
            {"caption": "AI admin reply: This hits hard!"},
            {"caption": "So relatable 😂"},
            {"caption": "Tag   your wingie"},
            {"caption": "Hello @wingie"},
            {"caption": "Ask me on 00000 00000"},
            {"caption": "More at example.org/wing"},
            {"caption": "One line\nPlus an extra line."},
            {"caption": "word " * 15},
            {"caption": "a" * 101},
        ):
            with self.subTest(kwargs=kwargs):
                for payload in self.feed_payloads(**kwargs):
                    self.assertNotIn("caption", payload)

    def test_audio_rejection_preserves_caption_on_retry(self):
        rejected = Mock()
        rejected.status_code = 400
        rejected.text = CAPTION
        rejected.raise_for_status.side_effect = requests.HTTPError(CAPTION, response=rejected)
        self.post.side_effect = [rejected, self.post.return_value]
        result = self.poster.create_instagram_reel("clip.mp4", CAPTION, audio_id="track")
        self.assertEqual(result, "container")
        first, retry = (call.kwargs["json"] for call in self.post.call_args_list)
        self.assertIn("audio_configuration", first)
        self.assertNotIn("audio_configuration", retry)
        self.assertEqual(first["caption"], CAPTION)
        self.assertEqual(retry["caption"], CAPTION)
        self.assertNotIn(CAPTION, self.output.getvalue())

    def test_carousel_error_does_not_echo_caption_or_token(self):
        ok = self.post.return_value
        rejected = Mock(status_code=400, text=CAPTION)
        rejected.raise_for_status.side_effect = requests.HTTPError(CAPTION, response=rejected)
        self.post.side_effect = [ok, ok, rejected]
        self.assertEqual(self.poster.create_instagram_carousel(["a", "b"], CAPTION), "")
        self.assertNotIn(CAPTION, self.output.getvalue())
        self.assertNotIn(self.poster.access_token, self.output.getvalue())
