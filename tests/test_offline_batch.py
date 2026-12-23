"""Run the live command against simulated services and real media tools."""

import base64
import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, call, patch

import gspread
from gspread.utils import rowcol_to_a1
from PIL import Image

from iitkqc.cli import REQUIRED, main
from iitkqc.editorial.diversity import IST
from iitkqc.integrations.queue_tab import QUEUE_TAB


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
        clock = self.enterContext(patch("iitkqc.cli.datetime")).now
        pipeline_clock = self.enterContext(patch("iitkqc.pipeline.datetime")).now
        first = datetime(2026, 12, 17, 12, 30, tzinfo=IST)
        clock.return_value = pipeline_clock.return_value = first
        self.enterContext(patch("iitkqc.integrations.instagram.time.sleep"))
        auth = self.enterContext(patch("gspread.service_account_from_dict"))
        book = auth.return_value.open_by_url.return_value
        book.timezone = "Asia/Kolkata"
        book.locale = "en_IN"
        book.worksheet.side_effect = gspread.WorksheetNotFound
        sheet = book.get_worksheet.return_value
        sheet.id = 0
        header = ["Timestamp", "Confession", "Status", "Post", "12", "sheet-token"]
        sheet.row_values.return_value = header
        rows = [
            header,
            ["day 1", "I found the pen. It was in my own bag!", "", "1"],
            ["day 2", "We tried another path across campus. " * 11, "", "1"],
        ]
        sheet.get_all_values.return_value = rows
        sheet.col_values.return_value = ["Timestamp", 46374.5, 46375.5]
        sheet.batch_get.side_effect = lambda ranges: [
            [rows[int(spec.split(":")[0]) - 1]] for spec in ranges
        ]
        form_writes = []
        queue_states = []

        def apply_update(body):
            edits = {}
            for request in body["requests"]:
                if "addSheet" in request:
                    self.assertEqual(request["addSheet"]["properties"]["title"], QUEUE_TAB)
                    continue
                update = request["updateCells"]
                start = update["start"]
                for index, row in enumerate(update["rows"], start["rowIndex"]):
                    cells = row["values"]
                    if start["sheetId"] == sheet.id:
                        column = start["columnIndex"]
                        value = next(iter(cells[0]["userEnteredValue"].values()))
                        edits[rowcol_to_a1(index + 1, column + 1)] = value
                        rows[index][column] = str(value)
                    elif index >= 2:
                        number = cells[0]["userEnteredValue"]["numberValue"]
                        state = cells[2]["userEnteredValue"]["stringValue"]
                        queue_states.append((number, state))
            if edits:
                form_writes.append(edits)

        book.batch_update.side_effect = apply_update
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

        def get(url, **kwargs):
            if url.endswith("/me/media"):
                payload = {"data": []}
                if clock.return_value != first:
                    payload["data"].append(
                        {
                            "media_product_type": "REELS",
                            "timestamp": first.isoformat(),
                        }
                    )
            else:
                payload = {"audio": []}
            return Mock(**{"json.return_value": payload})

        self.enterContext(patch("requests.get", side_effect=get))
        post = self.enterContext(patch("requests.post"))
        post.side_effect = [
            Mock(**{"json.return_value": {"id": key}})
            for key in ("reel", "live-1", "first", "last", "carousel", "live-2")
        ]
        logs = io.StringIO()
        with redirect_stdout(logs), redirect_stderr(logs):
            result1 = main(["publish"])
            clock.return_value = pipeline_clock.return_value = first.replace(hour=16)
            result2 = main(["publish"])
        self.assertEqual((result1, result2), (0, 0), logs.getvalue())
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
        sheet.batch_update.assert_not_called()
        self.assertEqual(book.worksheet.call_args_list, [call(QUEUE_TAB), call(QUEUE_TAB)])
        self.assertEqual(
            sheet.batch_get.call_args_list,
            [call(["2:2"]), call(["2:2"]), call(["3:3"]), call(["3:3"])],
        )
        self.assertEqual(
            queue_states,
            [
                (2, "ready"),
                (3, "pending"),
                (2, "publishing"),
                (2, "published"),
                (3, "ready"),
                (3, "publishing"),
                (3, "published"),
            ],
        )
        self.assertEqual(
            form_writes,
            [{"E1": 13, "C2": 1, "D2": ""}, {"E1": 14, "C3": 1, "D3": ""}],
        )
        self.assertEqual(
            [request.args[0] for request in cleanup.call_args_list],
            [["file-1"], ["file-2", "file-3"]],
        )
