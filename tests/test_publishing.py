import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

import requests

from iitkqc.integrations.instagram import InstagramPoster
from iitkqc.models import Confession

PRIVATE = "private-value"


def response(payload, status=200):
    result = Mock(status_code=status, text=PRIVATE)
    result.json.return_value = payload
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(PRIVATE, response=result)
    return result


class PublishingTests(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        env = {"INSTAGRAM_PAGE_ID": "offline"}
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.poster = InstagramPoster()
        self.poster.access_token = PRIVATE
        self.post = self.enterContext(patch("iitkqc.integrations.instagram.requests.post"))
        self.get = self.enterContext(patch("iitkqc.integrations.instagram.requests.get"))
        self.upload = self.enterContext(
            patch("iitkqc.integrations.uploads.cloudinary.uploader.upload")
        )
        self.api = self.enterContext(patch("iitkqc.integrations.uploads.cloudinary.api"))
        self.sleep = self.enterContext(patch("iitkqc.integrations.instagram.time.sleep"))

    def tearDown(self):
        self.assertNotIn(PRIVATE, self.output.getvalue())
        for request in (self.post, self.get, self.upload, self.api.delete_resources_by_asset_ids):
            for attempt in request.call_args_list:
                self.assertGreater(attempt.kwargs["timeout"], 0)

    def test_only_new_uploads_from_this_run_are_removed_even_on_partial_failure(self):
        self.upload.side_effect = [
            {"asset_id": "unrelated", "existing": True, "secure_url": PRIVATE},
            {"asset_id": "video", "secure_url": PRIVATE},
            {"asset_id": "page", "secure_url": PRIVATE},
            {"asset_id": "missing-url"},
        ]
        self.assertFalse(self.poster.uploads.upload("file"))
        self.assertEqual(self.poster.uploads.upload("file", video=True), PRIVATE)
        self.assertEqual(self.poster.uploads.carousel(["a", "b", "c"]), [])
        self.assertTrue(all(not item.kwargs["overwrite"] for item in self.upload.call_args_list))

        InstagramPoster().uploads.cleanup()
        self.api.delete_resources_by_asset_ids.assert_not_called()
        self.poster.uploads.cleanup()
        self.poster.uploads.cleanup()
        self.api.resources.assert_not_called()
        delete = self.api.delete_resources_by_asset_ids
        delete.assert_called_once()
        self.assertEqual(delete.call_args.args[0], ["video", "page", "missing-url"])
        self.assertTrue(delete.call_args.kwargs["invalidate"])

    def test_cleanup_error_leaves_only_this_runs_assets_for_retry(self):
        self.upload.return_value = {"asset_id": "own", "secure_url": PRIVATE}
        self.poster.uploads.upload("file")
        delete = self.api.delete_resources_by_asset_ids
        delete.side_effect = [RuntimeError(PRIVATE), {}]
        self.poster.uploads.cleanup()
        self.poster.uploads.cleanup()
        self.assertEqual([c.args[0] for c in delete.call_args_list], [["own"], ["own"]])

    def test_publish_retries_only_while_processing_and_stops_at_the_limit(self):
        self.post.side_effect = [
            response({"error": {"code": 9007}}, 400),
            response({"error": {"error_user_title": "Media ID is not available"}}, 400),
            response({"id": "published"}),
        ]
        self.assertEqual(self.poster.publish_instagram_post("item", [5, 10]), "published")
        self.assertEqual(self.sleep.call_args_list, [call(5), call(10)])

        self.post.side_effect = None
        self.post.return_value = response({"error": {"message": "Not ready for publishing"}}, 400)
        self.assertFalse(self.poster.publish_instagram_post("item", [15]))
        self.assertEqual(self.post.call_count, 5)

    def test_no_publish_retry_on_timeout_or_unrecognized_response(self):
        for failure in (
            requests.Timeout(PRIVATE),
            response({"error": {"code": 190}}, 401),
            response({"error": None}, 400),
            response([]),
            response({"id": " "}),
        ):
            with self.subTest(failure=failure):
                self.post.side_effect = [failure]
                self.assertFalse(self.poster.publish_instagram_post("item", [5, 10]))
                self.sleep.assert_not_called()

    def test_audio_selection_uses_first_five_available_tracks_and_falls_back(self):
        tracks = [{"audio_id": i} for i in range(1, 8)]
        self.get.side_effect = [response({"audio": [None, {}, *tracks]}), requests.Timeout(PRIVATE)]
        with patch("iitkqc.integrations.instagram.random.choice", return_value="3") as choose:
            self.assertEqual(self.poster.pick_trending_music(), "3")
            choose.assert_called_once_with(["1", "2", "3", "4", "5"])
        self.assertEqual(self.poster.pick_trending_music(), "")

    def test_refresh_keeps_previous_token_on_error(self):
        self.get.side_effect = [response({}, 400), response({"access_token": "renewed"})]
        self.assertEqual(self.poster.refresh_instagram_access_token(), "")
        self.assertEqual(self.poster.access_token, PRIVATE)
        self.assertEqual(self.poster.refresh_instagram_access_token(), "renewed")
        self.assertEqual(self.poster.access_token, "renewed")

    def test_summary_renders_the_exact_reviewed_text_or_nothing(self):
        text = "A" * 164 + "\n\n" + "B" * 164
        with patch("iitkqc.integrations.instagram.ConfessionImageGenerator") as generator:
            self.assertFalse(self.poster.share_text_story(text + "!"))
            generator.assert_not_called()
            image = generator.return_value.create_story_image
            image.return_value = ""
            self.assertFalse(self.poster.share_text_story(text))
            self.assertEqual(image.call_args.args, (text,))
            self.assertEqual(image.call_args.kwargs["max_chars"], len(text))
            self.assertFalse(Path(generator.call_args.kwargs["output_dir"]).exists())

    def test_only_a_confirmed_story_uses_the_single_story_slot(self):
        post = Confession(PRIVATE, 1, PRIVATE, moderation_passed=True, story_share_candidate=True)
        self.upload.side_effect = [
            {"asset_id": "first", "secure_url": PRIVATE},
            {"asset_id": "second", "secure_url": PRIVATE},
        ]
        self.post.side_effect = [
            response({}, 400),
            response({"id": "story"}),
            response({"id": "shared"}),
        ]
        generator = Mock()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "story.jpg"
            generator.create_story_image.return_value = str(path)
            for _ in range(2):
                path.touch()
                self.poster.share_confession_to_story(post, generator)
                self.assertFalse(path.exists())
            self.poster.share_confession_to_story(post, generator)
        self.assertEqual(self.poster.confession_story_shares_posted, 1)
        self.assertEqual(generator.create_story_image.call_count, 2)
        self.sleep.assert_called_once_with(10)

    def test_story_render_failure_cannot_undo_a_published_reel(self):
        post = Confession(PRIVATE, 1, PRIVATE, moderation_passed=True, story_share_candidate=True)
        self.upload.return_value = {"asset_id": "clip", "secure_url": PRIVATE}
        self.post.side_effect = [response({"id": "container"}), response({"id": "published"})]
        with (
            patch("iitkqc.integrations.instagram.ConfessionImageGenerator") as generator,
            patch("iitkqc.integrations.instagram.create_reel"),
        ):
            renderer = generator.return_value
            renderer.split_text_into_slides.return_value = [post.text]
            renderer.create_story_image.side_effect = RuntimeError(PRIVATE)
            self.assertTrue(self.poster.publish_confession(post))
            renderer.create_story_image.assert_called_once()
        self.assertEqual(self.poster.confession_story_shares_posted, 0)
        self.sleep.assert_called_once_with(30)
