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
| `ENABLE_FEED_DIVERSITY` | Set to `false` to use quality and age priority without topic history | Repository variable |
| `MEM0_API_KEY` | Optional recovery for the last three topic labels | Secret |
| `MODEL_NAME` | Optional local override of the [default NVIDIA model](../src/iitkqc/integrations/nvidia.py) | Workflow uses the code default |

NVIDIA receives the original submissions for moderation, including rejected ones. Review the [provider limits](editorial.md#checking-quality) before enabling live use. Cloudinary hosts the rendered media for Instagram to fetch. Only category labels go to the optional Mem0 service.

## Prepare the first worksheet

Use this column order. The last two header cells contain values. Use the current count and an actual token in the private sheet.

| A | B | C | D | E | F |
| --- | --- | --- | --- | --- | --- |
| Timestamp | Your Confession | Status | Post | 0 | Instagram token |

A blank status means pending, `1` means published and `0` means skipped. A pending row with `Post = 1` takes priority in sheet order. Success clears that flag. Rejected manual rows stay pending for review. The older layout without a Post column uses D and E for count and token.

## Maintain the queue

The runner creates a private `QC Queue` tab automatically. On its first successful queue save, it records the first row after the newest existing processed row as the regular queue boundary. Older blank rows remain untouched. An explicit `Post = 1` can still nominate an older blank row for fresh moderation. Subsequent runs use the saved boundary and retain pending entries across newer processed rows.

Each run examines up to five of the oldest open regular entries. Cached review holds do not occupy that window. A single safe confession scoring at least 65 is eligible. Scores from 50 to below 65 stay in review, and scores below 50 are skipped. Good runners-up remain available for later runs. The [editorial guide](editorial.md#what-happens-on-each-run) describes the batch limits and waiting-time priority.

The queue stores the source row number, submission time, state, attempt count, last evaluation time, score, category and an authenticated approval token. The token contains approved publication metadata and ratings. It contains no copy of the original confession or API credential. The queue shares the spreadsheet's access permissions. Keep it private and leave its first two rows unchanged.

Keep response rows in place while using this queue. Sorting, inserting or deleting response rows changes the row references. Use a filter view to inspect the sheet. New form responses can append normally. The runner rechecks the source text, timestamp, status and priority before each publication attempt and before marking a row processed. An unfamiliar or malformed queue stops the run without overwriting that tab.

| Queue state | Meaning | Operator action |
| --- | --- | --- |
| `pending` | Awaiting evaluation | Let a scheduled run evaluate it |
| `ready` | Eligible and retained | Let selection choose it |
| `review` | Below the automatic quality threshold, unrenderable media, or three failed attempts with a known outcome | Inspect the score and run log, then follow the review steps below |
| `retry` | A confirmed failed attempt can run again | Check and resolve the reported service failure |
| `publishing` | An attempt was reserved but its result was not fully recorded | Reconcile Instagram and the counter before resuming |
| `uncertain` | Instagram may have accepted the publication | Reconcile Instagram and the counter before resuming |
| `published` | Feed publication was recorded | Leave the record intact |
| `skipped` | The regular submission was rejected or excluded | Leave the record intact unless deliberately reopening it |

A review hold remains outside automatic selection while its cached approval is valid. To reconsider a changed submission, edit its source text in place. Fresh moderation and scoring will run. After fixing a media or service problem for an unchanged eligible entry, set its queue `state` to `pending` and `attempts` to `0`, keeping the form status blank. Cached approval can be reused. A score below 65 returns to review unless an editor explicitly uses `Post = 1`. Manual priority always receives fresh safety moderation and bypasses the quality threshold and automatic retry cap.

To deliberately reopen a skipped entry, first confirm it is absent from Instagram. Clear its form status, set its queue state to `pending`, clear its queue `token`, and reset `attempts` to `0`. A historical row below the saved boundary also needs `Post = 1`. Clearing the form status alone does not reopen a terminal queue record.

The runner manages a separate `QC feed history` tab. Missing, unreadable or unknown history falls back to optional Mem0, then to same-run successes. A failed history update leaves the published post intact.

## Run a live batch

The [publishing workflow](../.github/workflows/automater.yml) requests runs at 09:37, 13:07 and 18:07 IST. Starts can be delayed. The scheduled time gate allows 09:00 through 20:59 IST. A manual dispatch bypasses that gate. Both share the same GitHub concurrency group. The runner attempts a token refresh on the 28th in India.

After setup, an operator can deliberately publish from the repository root with `uv run --locked --no-dev iitkqc publish`. A local command bypasses the GitHub concurrency group. Avoid running it alongside the scheduled job. The command checks required settings before opening the sheet.

## Recover a failed run

1. **Check Instagram first.** A timeout can occur after Instagram accepted the post. An unresolved `publishing` or `uncertain` record blocks the whole run because that attempt may already have used the next post number. Pause publishing while reconciling the sheet.
2. If the post is live, set its form status to `1`, reconcile the counter with the latest actual feed post, and clear its `Post` flag. Set the matching queue record to `published` and clear its `token`. Instagram and Sheets do not share a transaction.
3. If the post is definitely absent, leave its form status blank and confirm the counter still matches the latest actual post. Set its queue state to `retry`. Reset `attempts` to `0` if an editor has resolved a problem that exhausted automatic retries. If the entry should be abandoned, set form status to `0`, queue state to `skipped` and clear its token. Resume only after resolving every uncertain attempt.
4. A deterministic media failure sends a regular entry straight to `review`. Other confirmed failures receive at most three automatic attempts before review. The hold keeps later submissions moving. Check the relevant run log before reopening a held entry. Manual priority continues to require operator attention after repeated failures.
5. A missing setting, failed token setup, failed mandatory service or unsuccessful feed attempt makes the command exit unsuccessfully. An empty queue or a queue containing only review holds succeeds. Optional history and Story publishing failures do not undo a feed success.
6. Cleanup uses the asset IDs confirmed during this run. An interrupted process or unconfirmed upload can leave media behind. Check the individual assets in the Cloudinary `confessions/` folder before removing anything.

## Change or reverse the policy

Quality thresholds, batch limits and age bonuses live in [the selector](../src/iitkqc/editorial/selection.py) and [priority rules](../src/iitkqc/editorial/diversity.py). Changing `ENABLE_FEED_DIVERSITY` only disables topic and time preferences. Queue retention, quality thresholds and waiting-time priority still apply.

Model, prompt, approval-schema or NVIDIA credential changes invalidate cached approvals. This can trigger fresh reviews, including for held entries. There is no separate cache credential to rotate. Check the new evaluations before interpreting score changes as a shift in submission quality.

Before reverting to an older queue implementation, pause publishing and back up both the form and `QC Queue` in private storage. Reconcile unfinished attempts and identify retained entries that the old reader would miss behind processed rows. Keep the queue tab for recovery. Deleting it would lose the saved migration boundary and publication state. Review the [decision log](decisions.md) before changing the policy.
