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
        self.assertFalse(self.poster.publication_uncertain)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(10)])

        self.post.side_effect = None
        self.post.return_value = response({"error": {"message": "Not ready for publishing"}}, 400)
        self.assertFalse(self.poster.publish_instagram_post("item", [15]))
        self.assertFalse(self.poster.publication_uncertain)
        self.assertEqual(self.post.call_count, 5)

    def test_unconfirmed_publish_responses_require_reconciliation_without_retry(self):
        invalid_json = response(None)
        invalid_json.json.side_effect = ValueError(PRIVATE)
        for failure in (
            requests.Timeout(PRIVATE),
            requests.ConnectionError(PRIVATE),
            response({}, 408),
            response({}, 500),
            response({}, 503),
            invalid_json,
            response([]),
            response({}),
            response({"id": " "}),
            response({"id": 123}),
            response({"id": None}),
            response({"error": {"code": 9007}}, 408),
            response({"error": {"code": 9007}}, 500),
            response({"error": {"message": "Not ready for publishing"}}, 503),
        ):
            with self.subTest(failure=failure):
                self.poster.publication_uncertain = False
                self.post.reset_mock()
                self.post.side_effect = [failure]
                self.assertFalse(self.poster.publish_instagram_post("item", [5, 10]))
                self.assertTrue(self.poster.publication_uncertain)
                self.post.assert_called_once()
                self.sleep.assert_not_called()

    def test_unknown_outcome_after_processing_rejection_stops_retries(self):
        self.post.side_effect = [
            response({"error": {"code": 9007}}, 400),
            requests.Timeout(PRIVATE),
            response({"id": "must-not-publish"}),
        ]
        self.assertEqual(self.poster.publish_instagram_post("item", [5, 10]), "")
        self.assertTrue(self.poster.publication_uncertain)
        self.assertEqual(self.post.call_count, 2)
        self.sleep.assert_called_once_with(5)
        for attempt in self.post.call_args_list:
            self.assertEqual(attempt.kwargs["data"], {"creation_id": "item"})

    def test_explicit_publish_rejections_are_confirmed_failures_without_retry(self):
        for status in (400, 401, 403, 404, 429):
            with self.subTest(status=status):
                self.poster.publication_uncertain = True
                self.post.reset_mock()
                self.post.return_value = response({"error": {"code": 190}}, status)
                self.assertFalse(self.poster.publish_instagram_post("item", [5, 10]))
                self.assertFalse(self.poster.publication_uncertain)
                self.post.assert_called_once()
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
        self.assertFalse(self.poster.publication_uncertain)
        self.assertEqual(self.poster.last_feed_media_id, "published")
        self.assertEqual(self.poster.confession_story_shares_posted, 0)
        self.sleep.assert_called_once_with(30)

    def test_story_publish_timeout_keeps_the_feed_publication_confirmed(self):
        post = Confession(PRIVATE, 1, PRIVATE, moderation_passed=True, story_share_candidate=True)
        self.upload.side_effect = [
            {"asset_id": "clip", "secure_url": PRIVATE},
            {"asset_id": "story", "secure_url": PRIVATE},
        ]
        self.post.side_effect = [
            response({"id": "feed-container"}),
            response({"id": "published-feed"}),
            response({"id": "story-container"}),
            requests.Timeout(PRIVATE),
        ]
        with (
            patch("iitkqc.integrations.instagram.ConfessionImageGenerator") as generator,
            patch("iitkqc.integrations.instagram.create_reel"),
        ):
            renderer = generator.return_value
            renderer.split_text_into_slides.return_value = [post.text]

            def story_path(*args, **kwargs):
                return str(Path(generator.call_args.kwargs["output_dir"]) / "story.jpg")

            renderer.create_story_image.side_effect = story_path
            self.assertTrue(self.poster.publish_confession(post))
        self.assertFalse(self.poster.publication_uncertain)
        self.assertEqual(self.poster.last_feed_media_id, "published-feed")
        self.assertEqual(self.poster.confession_story_shares_posted, 0)
        self.assertEqual(self.post.call_count, 4)
        self.assertEqual(
            [
                attempt.kwargs["data"]["creation_id"]
                for attempt in self.post.call_args_list
                if attempt.args[0].endswith("/media_publish")
            ],
            ["feed-container", "story-container"],
        )
        self.assertEqual(self.sleep.call_args_list, [call(30), call(10)])

    def test_successful_story_cannot_replace_the_feed_receipt(self):
        post = Confession(PRIVATE, 1, PRIVATE, moderation_passed=True, story_share_candidate=True)
        self.upload.side_effect = [
            {"asset_id": "clip", "secure_url": PRIVATE},
            {"asset_id": "story", "secure_url": PRIVATE},
        ]
        self.post.side_effect = [
            response({"id": "feed-container"}),
            response({"id": "published-feed"}),
            response({"id": "story-container"}),
            response({"id": "published-story"}),
        ]
        with (
            patch("iitkqc.integrations.instagram.ConfessionImageGenerator") as generator,
            patch("iitkqc.integrations.instagram.create_reel"),
        ):
            renderer = generator.return_value
            renderer.split_text_into_slides.return_value = [post.text]
            renderer.create_story_image.side_effect = lambda *args, **kwargs: str(
                Path(generator.call_args.kwargs["output_dir"]) / "story.jpg"
            )
            self.assertIs(self.poster.publish_confession(post), True)
        self.assertEqual(self.poster.last_feed_media_id, "published-feed")
        self.assertFalse(self.poster.publication_uncertain)
        self.assertEqual(self.poster.confession_story_shares_posted, 1)
        self.assertEqual(self.post.call_count, 4)

    def test_optional_story_exception_cannot_invalidate_the_feed_receipt(self):
        post = Confession(PRIVATE, 1, PRIVATE, moderation_passed=True, story_share_candidate=True)
        self.upload.return_value = {"asset_id": "clip", "secure_url": PRIVATE}
        self.post.side_effect = [response({"id": "container"}), response({"id": "published"})]
        with (
            patch("iitkqc.integrations.instagram.ConfessionImageGenerator") as generator,
            patch("iitkqc.integrations.instagram.create_reel"),
            patch.object(
                self.poster, "share_confession_to_story", side_effect=RuntimeError(PRIVATE)
            ) as story,
        ):
            generator.return_value.split_text_into_slides.return_value = [post.text]
            self.assertIs(self.poster.publish_confession(post), True)
        story.assert_called_once()
        self.assertEqual(self.poster.last_feed_media_id, "published")
        self.assertFalse(self.poster.publication_uncertain)

    def test_carousel_receipt_is_the_published_parent_not_a_container_or_child(self):
        post = Confession(PRIVATE, 1, PRIVATE, moderation_passed=True)
        self.upload.side_effect = [
            {"asset_id": "first", "secure_url": "first-url"},
            {"asset_id": "second", "secure_url": "second-url"},
        ]
        self.post.side_effect = [
            response({"id": "first-child"}),
            response({"id": "second-child"}),
            response({"id": "carousel-container"}),
            response({"error": {"code": 9007}}, 400),
            response({"id": "published-carousel"}),
        ]
        with patch("iitkqc.integrations.instagram.ConfessionImageGenerator") as generator:
            renderer = generator.return_value
            renderer.split_text_into_slides.return_value = ["first", "second"]
            renderer.generate_confession_images.return_value = ["first.jpg", "second.jpg"]
            self.assertIs(self.poster.publish_confession(post), True)
        self.assertEqual(self.poster.last_feed_media_id, "published-carousel")
        self.assertFalse(self.poster.publication_uncertain)
        self.assertEqual(self.sleep.call_args_list, [call(20), call(10)])
        self.assertEqual(self.post.call_args.kwargs["data"], {"creation_id": "carousel-container"})

    def test_receipt_and_uncertainty_are_cleared_before_each_confession_attempt(self):
        approved = Confession(PRIVATE, 1, PRIVATE, moderation_passed=True)
        unapproved = Confession(PRIVATE, 2, PRIVATE)
        self.upload.return_value = {"asset_id": "clip", "secure_url": PRIVATE}
        with (
            patch("iitkqc.integrations.instagram.ConfessionImageGenerator") as generator,
            patch("iitkqc.integrations.instagram.create_reel"),
        ):
            generator.return_value.split_text_into_slides.return_value = [approved.text]
            for failure in ("moderation", "upload", "container", "publish", "unknown", "render"):
                with self.subTest(failure=failure):
                    self.post.side_effect = [
                        response({"id": "container"}),
                        response({"id": "previous-feed"}),
                    ]
                    self.assertIs(self.poster.publish_confession(approved), True)
                    self.assertEqual(self.poster.last_feed_media_id, "previous-feed")
                    self.post.reset_mock()
                    self.post.side_effect = []
                    self.poster.publication_uncertain = True

                    if failure == "moderation":
                        self.assertIs(self.poster.publish_confession(unapproved), False)
                    elif failure == "upload":
                        with patch.object(self.poster.uploads, "upload", return_value=""):
                            self.assertIs(self.poster.publish_confession(approved), False)
                    elif failure == "render":
                        with (
                            patch.object(
                                generator.return_value,
                                "split_text_into_slides",
                                side_effect=ValueError,
                            ),
                            self.assertRaises(ValueError),
                        ):
                            self.poster.publish_confession(approved)
                    else:
                        self.post.side_effect = (
                            [response({}, 400)]
                            if failure == "container"
                            else [
                                response({"id": "container"}),
                                requests.Timeout(PRIVATE)
                                if failure == "unknown"
                                else response({}, 400),
                            ]
                        )
                        self.assertIs(self.poster.publish_confession(approved), False)
                    self.assertEqual(self.poster.last_feed_media_id, "")
                    self.assertIs(self.poster.publication_uncertain, failure == "unknown")
                    if failure in ("moderation", "upload", "render"):
                        self.post.assert_not_called()
