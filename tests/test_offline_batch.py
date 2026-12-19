"""Run the live command against simulated services and real media tools."""

import base64
import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from iitkqc.cli import REQUIRED, main


@unittest.skipUnless(shutil.which("ffmpeg"), "Requires FFmpeg")
class OfflineBatchTests(unittest.TestCase):
    def test_reel_and_carousel_from_sheet_through_cleanup(self):
        env = dict.fromkeys(REQUIRED, "offline")
        env.update(
            GOOGLE_SHEETS_CREDENTIALS_FILE=base64.b64encode(b"{}").decode(),
            ENABLE_FEED_DIVERSITY="false",
            PATH=os.environ["PATH"],
        )
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch("iitkqc.cli.load_dotenv"))
        self.enterContext(patch("iitkqc.cli.datetime")).now.return_value.day = 17
        self.enterContext(patch("iitkqc.integrations.instagram.time.sleep"))
        auth = self.enterContext(patch("gspread.service_account_from_dict"))
        sheet = auth.return_value.open_by_url.return_value.get_worksheet.return_value
        header = ["Timestamp", "Confession", "Status", "Post", "12", "sheet-token"]
        sheet.row_values.return_value = header
        sheet.get_all_values.return_value = [
            header,
            ["day 1", "I found the pen. It was in my own bag!", "", "1"],
            ["day 2", "We tried another path across campus. " * 11, "", "1"],
        ]

        def apply_update(updates):
            header[4] = str(updates[0]["values"][0][0])

        sheet.batch_update.side_effect = apply_update
        client = self.enterContext(patch("iitkqc.integrations.nvidia.OpenAI"))
        review = client.return_value.chat.completions.create
        choice = review.return_value.choices[0]
        choice.finish_reason = "stop"
        choice.message.content = json.dumps(
            {
                "is_safe": True,
                "sentiment": "Positive",
                "category": "campus_life",
                "story_share_candidate": False,
                "rejection_reason": "",
                "story_review_reason": "",
            }
        )
        files = []

        def upload(path, **options):
            files.append(Path(path))
            self.assertGreater(files[-1].stat().st_size, 0)
            if options["resource_type"] == "video":
                self.assertEqual(files[-1].read_bytes()[4:8], b"ftyp")
            else:
                with Image.open(path) as card:
                    self.assertEqual(card.size, (1080, 1080))
                    self.assertIsNone(card.crop((0, 0, 16, card.height)).getbbox())
            n = len(files)
            return {"asset_id": f"file-{n}", "secure_url": f"https://media.invalid/{n}"}

        self.enterContext(patch("cloudinary.uploader.upload", side_effect=upload))
        cleanup = self.enterContext(patch("cloudinary.api.delete_resources_by_asset_ids"))
        self.enterContext(patch("requests.get")).return_value.json.return_value = {"audio": []}
        post = self.enterContext(patch("requests.post"))
        post.side_effect = [
            Mock(**{"json.return_value": {"id": key}})
            for key in ("reel", "live-1", "first", "last", "carousel", "live-2")
        ]
        logs = io.StringIO()
        with redirect_stdout(logs), redirect_stderr(logs):
            result = main(["publish"])
        self.assertEqual(result, 0, logs.getvalue())
        self.assertNotIn("sheet-token", logs.getvalue())
        self.assertNotIn("my own bag", logs.getvalue())
        self.assertEqual(review.call_count, 2)
        self.assertEqual([path.suffix for path in files], [".mp4", ".jpg", ".jpg"])
        self.assertTrue(all(not path.exists() for path in files))
        calls = post.call_args_list
        self.assertEqual(calls[0].kwargs["json"]["media_type"], "REELS")
        self.assertEqual(calls[1].kwargs["data"]["creation_id"], "reel")
        self.assertEqual(calls[4].kwargs["data"]["children"], "first,last")
        self.assertEqual(calls[5].kwargs["data"]["creation_id"], "carousel")
        for request in calls:
            self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer sheet-token")
        self.assertEqual(sheet.batch_update.call_count, 2)
        for index, update in enumerate(sheet.batch_update.call_args_list, start=2):
            self.assertEqual(
                update.args[0],
                [
                    {"range": "E1", "values": [[index + 11]]},
                    {"range": f"C{index}", "values": [[1]]},
                    {"range": f"D{index}", "values": [[""]]},
                ],
            )
        cleanup.assert_called_once()
        self.assertEqual(cleanup.call_args.args[0], ["file-1", "file-2", "file-3"])
