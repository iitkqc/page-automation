import io
import os
import unittest
from contextlib import redirect_stderr
from datetime import datetime
from unittest.mock import Mock, patch

from iitkqc.cli import REQUIRED, configure_token, main


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.sheet = Mock()
        self.sheet.get_instagram_access_token.return_value = "from-sheet"
        self.poster = Mock()
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_sheet_token_is_local_to_poster(self):
        configure_token(self.sheet, self.poster, datetime(2026, 1, 27))
        self.assertEqual(self.poster.access_token, "from-sheet")
        self.assertNotIn("INSTAGRAM_ACCESS_TOKEN", os.environ)
        self.poster.refresh_instagram_access_token.assert_not_called()
        self.sheet.set_instagram_access_token.assert_not_called()

    def test_refresh_on_28th_is_saved_before_processing(self):
        self.poster.refresh_instagram_access_token.return_value = "renewed"
        configure_token(self.sheet, self.poster, datetime(2026, 1, 28))
        self.sheet.set_instagram_access_token.assert_called_once_with("renewed")
        self.assertEqual(self.poster.access_token, "renewed")

    def test_failed_refresh_cannot_replace_a_token_with_empty_text(self):
        self.poster.refresh_instagram_access_token.return_value = ""
        with self.assertRaises(RuntimeError):
            configure_token(self.sheet, self.poster, datetime(2026, 1, 28))
        self.sheet.set_instagram_access_token.assert_not_called()


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {key: "offline" for key in REQUIRED}, clear=True))
        self.enterContext(patch("iitkqc.cli.load_dotenv"))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))
        self.reader = self.enterContext(patch("iitkqc.cli.SubmissionSheet"))
        self.poster = self.enterContext(patch("iitkqc.cli.InstagramPoster")).return_value
        self.enterContext(patch("iitkqc.cli.NvidiaReviewer"))
        self.batch = self.enterContext(patch("iitkqc.cli.Pipeline")).return_value

    def test_no_arguments_cannot_start_a_live_batch(self):
        with self.assertRaises(SystemExit):
            main([])
        self.reader.assert_not_called()

    def test_configuration_fails_before_creating_clients(self):
        os.environ["MAX_CONFESSION_PER_RUN"] = "invalid"
        self.assertEqual(main(["publish"]), 1)
        del os.environ["NVIDIA_API_KEY"]
        self.assertEqual(main(["publish"]), 1)
        self.assertIn("NVIDIA_API_KEY", self.errors.getvalue())
        self.reader.assert_not_called()

    def test_missing_sheet_token_stops_the_run(self):
        self.reader.return_value.get_instagram_access_token.return_value = ""
        self.assertEqual(main(["publish"]), 1)
        self.batch.run.assert_not_called()

    def test_error_never_exposes_provider_text_and_releases_uploads(self):
        self.batch.run.side_effect = RuntimeError("private data")
        self.assertEqual(main(["publish"]), 1)
        self.assertNotIn("private data", self.errors.getvalue())
        self.poster.uploads.cleanup.assert_called_once_with()

    def test_exit_code_reflects_feed_publication_and_cleanup_always_runs(self):
        self.batch.run.side_effect = [True, False]
        self.assertEqual(main(["publish"]), 0)
        self.assertEqual(main(["publish"]), 1)
        self.assertEqual(self.poster.uploads.cleanup.call_count, 2)
