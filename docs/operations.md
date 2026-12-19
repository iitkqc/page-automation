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

A blank status means pending, `1` means published and `0` means skipped. A pending row with `Post = 1` takes priority in sheet order. Success clears that flag. Rejected manual rows are marked skipped; copies with uncertain publication history stay in review. The older layout without a Post column uses D and E for count and token.

## Maintain the queue

The runner creates a private `QC Queue` tab automatically. On its first successful queue save, it records the first row after the newest existing processed row as the regular queue boundary. Older blank rows remain untouched. An explicit `Post = 1` can still nominate an older blank row for fresh moderation. Subsequent runs use the saved boundary and retain pending entries across newer processed rows.

Each run considers up to five distinct open regular entries, scanning at most 50 rows. Short entries and local duplicate exclusions do not consume model-review slots. Cached review holds do not occupy that window. A single safe confession scoring at least 65 is eligible. Scores from 50 to below 65 stay in review, and scores below 50 are skipped. Good runners-up remain available for later runs. The [editorial guide](editorial.md#what-happens-on-each-run) describes the batch limits and waiting-time priority.

The queue stores the source row number, submission time, state, attempt count, last evaluation time, score, category and an authenticated approval token. It also retains a machine-readable decision, the five component ratings, confirmed feed media ID, publication time, normalized source key and duplicate source-row reference. A reference of `0` means another source tab or an unavailable row reference. Scores below 50 retain their component ratings after the approval token is cleared. Unsafe entries have a decision code and no quality score. The token contains approved publication metadata and ratings. It contains no copy of the original confession or API credential. The queue shares the spreadsheet's access permissions. Keep it private and leave its first two rows unchanged.

Keep response rows in place while using this queue. Sorting, inserting or deleting response rows changes the row references. Use a filter view to inspect the sheet. New form responses can append normally. The runner rechecks the source text, timestamp, status and priority before each publication attempt and before marking a row processed. An unfamiliar or malformed queue stops the run without overwriting that tab.

| Queue state | Meaning | Operator action |
| --- | --- | --- |
| `pending` | Awaiting evaluation | Let a scheduled run evaluate it |
| `ready` | Eligible and retained | Let selection choose it |
| `review` | Below the quality threshold, a near-copy or uncertain historical copy, unrenderable media, or three confirmed failed attempts | Inspect the score and run log, then follow the review steps below |
| `retry` | A confirmed failed attempt can run again | Check and resolve the reported service failure |
| `publishing` | An attempt was reserved but its result was not fully recorded | Reconcile Instagram and the counter before resuming |
| `uncertain` | Instagram may have accepted the publication | Reconcile Instagram and the counter before resuming |
| `published` | Feed publication was recorded | Leave the record intact |
| `skipped` | The regular submission was rejected or excluded | Leave the record intact unless deliberately reopening it |

A quality-review hold remains outside automatic selection while its cached approval is valid. Operational holds for media failures or exhausted retries remain held even when the model, prompts or credential change. The same applies to legacy review records with no decision code and a saved score of at least 65. A known change to normalized source content permits fresh moderation and scoring and resets attempts; whitespace or punctuation variants do not. Legacy operational holds without a source key need deliberate reopening. After fixing a media or service problem for an unchanged eligible entry, set its queue `state` to `pending` and `attempts` to `0`, keeping the form status blank. Cached approval can be reused. A score below 65 returns to review unless an editor explicitly uses `Post = 1`. Manual priority always receives fresh safety moderation and bypasses the quality threshold and automatic retry cap. It does not bypass duplicate or uncertain-history holds.

To deliberately reopen a skipped entry, first confirm it is absent from Instagram. Clear its form status, set its queue state to `pending`, clear its queue `token`, and reset `attempts` to `0`. A historical row below the saved boundary also needs `Post = 1`. Clearing the form status alone does not reopen a terminal queue record.

The runner manages a separate `QC feed history` tab. Missing, unreadable or unknown history falls back to optional Mem0, then to same-run successes. A failed history update leaves the published post intact.

## Check all source tabs for repeats

The first worksheet remains the publishing inbox. Other recognized submission tabs supply publication history, including headerless legacy date/text tabs. History discovery runs once when pending entries exist; `QC ` metadata tabs are excluded. Published rows (`1`) block matching copies. Skipped rows (`0`) do not establish prior publication. `RESTORED`, missing or unfamiliar statuses are unverified history and hold matching copies for review. Historical rows never automatically enter the publishing queue.

The same rule protects unknown historical rows in the active form before its saved queue boundary. Current pending entries are not treated as historical copies of themselves. Case, spacing, Unicode width, punctuation and intraword apostrophes are normalized locally. Almost identical long texts enter review; sharing a topic is insufficient. This is a conservative text comparison, not semantic duplicate detection. Edited or paraphrased copies can still need an editor's judgment.

If a historical match was definitely never published, correct that source's status to `0`. An unchanged `publication_unverified` hold is then reevaluated automatically. A `near_duplicate` hold needs an editor to inspect both versions and reopen the queue state explicitly. Do not clear published receipts merely to get an entry selected. Unreadable recognized history stops processing before publication.

## Run a live batch

The [publishing workflow](../.github/workflows/automater.yml) requests runs at 09:37, 13:07 and 18:07 IST. Starts can be delayed. The scheduled time gate allows 09:00 through 20:59 IST. A manual dispatch bypasses that gate. Both share the same GitHub concurrency group. The runner attempts a token refresh on the 28th in India.

After setup, an operator can deliberately publish from the repository root with `uv run --locked --no-dev iitkqc publish`. A local command bypasses the GitHub concurrency group. Avoid running it alongside the scheduled job. The command checks required settings before opening the sheet.

## Replace the Instagram token

The token in the first tab's last header cell is not a GitHub secret, so GitHub cannot hide it automatically, and this repository's Actions logs are public. The publisher registers the token with the runner as a masked value before using it, and again after the refresh on the 28th. Instagram requests send it in a header, and failures print status codes, never request URLs or exception text. Keep it that way.

If a log, screenshot or message may have contained the token:

1. Remove the app's access to the Instagram account. In the Instagram app this is under **Website permissions › Apps and websites**. A new token alone is not enough, because anyone holding a copied long-lived token can keep refreshing it while it remains valid.
2. In the Meta App Dashboard, open **Instagram › API setup with Instagram business login** and click **Generate token** for the account. Add the account again first if it is no longer listed. Dashboard tokens are long-lived (60 days).
3. Paste the new token over the old value in that header cell, with no spaces or quotes. The next run reads it from there.
4. Delete every Actions log that contains the old value (`DELETE /repos/{owner}/{repo}/actions/runs/{run_id}/logs`). Check the account's recent posts, comments and messages for activity nobody on the team made.
5. Confirm that the next run does not stop during `Instagram token setup`, and that its log shows `***` rather than the token.

## Recover a failed run

1. **Check Instagram first.** A timeout can occur after Instagram accepted the post. An unresolved `publishing` or `uncertain` record blocks the whole run because that attempt may already have used the next post number. Pause publishing while reconciling the sheet.
2. If the post is live, set its form status to `1`, reconcile the counter with the latest actual feed post, and clear its `Post` flag. Set the matching queue record to `published`, set its decision to `published`, preserve its `content_key`, and clear its `token`. Record the verified feed media ID and timezone-aware publication timestamp when available. Even before the queue state is corrected, a reconciled form status of `1` preserves the reserved original-text key. Instagram and Sheets do not share a transaction.
3. If the post is definitely absent, leave its form status blank and confirm the counter still matches the latest actual post. Set its queue state to `retry`. Reset `attempts` to `0` if an editor has resolved a problem that exhausted automatic retries. If the entry should be abandoned, set form status to `0`, queue state to `skipped` and clear its token. Resume only after resolving every uncertain attempt.
4. A deterministic media failure sends a regular entry straight to `review`. Other confirmed failures receive at most three automatic attempts before review. The hold keeps later submissions moving. Check the relevant run log before reopening a held entry. Manual priority continues to require operator attention after repeated failures.
5. A missing setting, failed token setup, failed mandatory service or unsuccessful feed attempt makes the command exit unsuccessfully. An empty queue or a queue containing only review holds succeeds. Optional history and Story publishing failures do not undo a feed success.
6. Cleanup uses the asset IDs confirmed during this run. An interrupted process or unconfirmed upload can leave media behind. Check the individual assets in the Cloudinary `confessions/` folder before removing anything.

## Verify an actual publication

A green workflow can mean an empty or ineligible queue. Look for `Feed publication confirmed and recorded.`, then check the queue's feed media ID against Instagram and its permalink. Read back the form status `1`, queue state `published`, receipt and counter increment. A Story or container ID is not a feed receipt. Optional Story failure leaves a successful feed receipt intact.

A timeout or HTTP 408/5xx during the final publish request may have an unknown outcome, even if its body mentions media processing. These responses are not automatically retried. Only a definite eligible 4xx processing rejection permits bounded retry. Reconcile unknown outcomes before another attempt.

Use the [evaluation guide](evaluations.md) for repeated offline and explicitly enabled live model checks. Keep real submission reports outside version control.

## Change or reverse the policy

Quality thresholds, batch limits and age bonuses live in [the selector](../src/iitkqc/editorial/selection.py) and [priority rules](../src/iitkqc/editorial/diversity.py). Changing `ENABLE_FEED_DIVERSITY` only disables topic and time preferences. Queue retention, quality thresholds and waiting-time priority still apply.

Model, prompt, approval-schema or NVIDIA credential changes invalidate cached approvals. This can trigger fresh reviews for ready entries and quality-review holds, but does not reopen operational holds or reset publication attempts for unchanged content. There is no separate cache credential to rotate. Check the new evaluations before interpreting score changes as a shift in submission quality.

Before reverting to an older queue implementation, pause publishing and back up both the form and `QC Queue` in private storage. Reconcile unfinished attempts and identify retained entries that the old reader would miss behind processed rows. Keep the queue tab for recovery. Deleting it would lose the saved migration boundary and publication state. Review the [decision log](decisions.md) before changing the policy.
