# Operating the publisher

## Configure a deployment

Use a private spreadsheet. Give the service account edit access. Restrict access to the first tab because the header contains a live Instagram token. For local use, copy [the example](../.env.example) to `.env` in the working directory. Exported environment variables take precedence.

| Name | Value | GitHub Actions |
| --- | --- | --- |
| `GOOGLE_SHEET_URL` | URL of the response spreadsheet | Secret |
| `GOOGLE_SHEETS_CREDENTIALS_FILE` | Base64-encoded service account JSON, decoded in memory | Secret |
| `INSTAGRAM_PAGE_ID` | Instagram account ID used by the publishing API | Secret |
| `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` | Temporary media hosting credentials | Secrets |
| `NVIDIA_API_KEY` | Moderation and ranking credential | Secret |
| `MAX_CONFESSION_PER_RUN` | Optional integer, clamped to 1 or 2. Default 2 | Secret |
| `ENABLE_FEED_DIVERSITY` | Set to `false` to use base ranking and skip both histories | Repository variable |
| `MEM0_API_KEY` | Optional recovery for the last three topic labels | Secret |
| `MODEL_NAME` | Optional local override of the [default NVIDIA model](../src/iitkqc/integrations/nvidia.py) | Workflow uses the code default |

NVIDIA receives the original submissions for moderation, including rejected ones. Review the [provider limits](editorial.md#checking-quality) before enabling live use. Cloudinary hosts the rendered media for Instagram to fetch. Only category labels go to the optional Mem0 service.

## Prepare the first worksheet

Use this column order. The last two header cells contain values. Use the current count and an actual token in the private sheet.

| A | B | C | D | E | F |
| --- | --- | --- | --- | --- | --- |
| Timestamp | Your Confession | Status | Post | 0 | Instagram token |

A blank status means pending, `1` means published and `0` means skipped. A pending row with `Post = 1` takes priority in sheet order. Success clears that flag. Rejected manual rows stay pending for review. The older layout without a Post column uses D and E for count and token.

Regular selection examines the contiguous pending rows at the bottom of the sheet. It takes the oldest five regular entries in that group and needs at least five. A newer processed row can hide an older pending one, including after a partial failure or a manual post. Check such rows before applying priority.

The runner manages a separate `QC feed history` tab. Missing, unreadable or unknown history falls back to optional Mem0, then to same-run successes. A failed history update leaves the published post intact.

## Run a live batch

The [publishing workflow](../.github/workflows/automater.yml) requests runs at 09:37, 13:07 and 18:07 IST. Starts can be delayed. The scheduled time gate allows 09:00 through 20:59 IST. A manual dispatch bypasses that gate. Both share the same GitHub concurrency group. The runner attempts a token refresh on the 28th in India.

After setup, an operator can deliberately publish from the repository root with `uv run --locked --no-dev iitkqc publish`. A local command bypasses the GitHub concurrency group. Avoid running it alongside the scheduled job. The command checks required settings before opening the sheet.

## Recover a failed run

1. **Check Instagram first.** A timeout can occur after Instagram accepted the post. Avoid a blind rerun.
2. If the post is live and the sheet update failed, reconcile the row, counter and priority flag before resuming. Instagram and Sheets do not share a transaction.
3. If a failed row is absent from Instagram, check the reason. An oversized story stays on hold. After review, use the priority flag if a newer processed row has hidden a pending submission.
4. A missing setting, failed token setup, failed mandatory service or unconfirmed feed attempt makes the command exit unsuccessfully. An empty queue succeeds. Optional history and Story publishing failures do not undo a feed success.
5. Cleanup uses the asset IDs confirmed during this run. An interrupted process or unconfirmed upload can leave media behind. Check the individual assets in the Cloudinary `confessions/` folder before removing anything.
