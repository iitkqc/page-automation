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

The runner creates a private `QC Queue` tab automatically. On initial setup, it records the first row after the newest processed row and associates older blank rows with a historical hold. In a queue created by the former row-number system, blank rows before the old boundary can enter normal review if their timestamps are newer than the first recorded evaluation. This restores recent responses that moved above the old boundary after archiving. Other older blank rows stay in history. An explicit `Post = 1` can nominate a historical blank row for fresh moderation.

Each daytime run considers up to five distinct open regular entries, scanning at most 50 rows. Short entries and local duplicate exclusions do not consume model-review slots. Cached review holds stay outside the window unless the daily fallback can use them. Safe confessions scoring at least 65 are preferred. While fewer than two posts have gone live that day, the best safe 50–64.99 entry can fill an empty opportunity if both sendability and relatability are at least 2 of 4. Positive scores below 50 from today stay in review as `nightly_hold` until the evening decision. Expired holds close on the next regular scan. Zero scores and older low scores are skipped. Good runners-up remain available for later runs. The [editorial guide](editorial.md#what-happens-on-each-run) describes the batch limits and waiting-time priority.

The queue stores a fingerprint of the form timestamp and exact confession text, the last known row number, submission time, state, attempt count, last evaluation time, score, category and an authenticated approval token. It also retains a machine-readable decision, the five component ratings, confirmed feed media ID, publication time, normalized source key and duplicate source-row reference. A reference of `0` means another source tab or an unavailable row reference. Scores below 50 retain their component ratings after the approval token is cleared. Unsafe entries have a decision code and no quality score. The token contains approved publication metadata and ratings. It contains no copy of the original confession or API credential. The queue shares the spreadsheet's access permissions. Keep it private and leave its first two rows unchanged.

The runner matches stored decisions to the timestamp and source text, so a different confession cannot inherit the decision from whoever previously occupied its row. Use filter views when possible, keep each full row intact when sorting or archiving, and avoid moving rows during a publishing run. The runner rechecks the text, timestamp, status and priority before reserving publication and before writing the result. A reservation that no longer matches a source requires reconciliation. An unfamiliar or malformed queue stops the run.

| Queue state | Meaning | Operator action |
| --- | --- | --- |
| `historical` | Blank response protected by the legacy boundary | Nominate individually with `Post = 1` after checking its history |
| `pending` | Awaiting evaluation | Let a scheduled run evaluate it |
| `ready` | Eligible and retained | Let selection choose it |
| `review` | Below the quality threshold, a near-copy or uncertain historical copy, unrenderable media, or three confirmed failed attempts | Inspect the score and run log, then follow the review steps below |
| `retry` | A confirmed failed attempt can run again | Check and resolve the reported service failure |
| `publishing` | An attempt was reserved but its result was not fully recorded | Reconcile Instagram and the counter before resuming |
| `uncertain` | Instagram may have accepted the publication | Reconcile Instagram and the counter before resuming |
| `published` | Feed publication was recorded | Leave the record intact |
| `skipped` | The regular submission was rejected or excluded | Leave the record intact unless deliberately reopening it |

A quality-review hold can enter the daily fallback with valid cached approval and the required ratings. Operational holds for media failures or exhausted retries remain held even when the model, prompts or credential change. The same applies to legacy review records with no decision code and a saved score of at least 65. An edit to the timestamp or confession text changes the submission fingerprint and requires fresh review. Confirmed publications still block normalized copies. Legacy operational holds without a source key need deliberate reopening. After fixing a media or service problem for an unchanged eligible entry, set its queue `state` to `pending` and `attempts` to `0`, keeping the form status blank. Cached approval can be reused. A score from 50 to below 65 stays in review when the daily fallback is unavailable. Manual priority always receives fresh safety moderation and bypasses the quality threshold and automatic retry cap. It does not bypass duplicate or uncertain-history holds.

To deliberately reopen a skipped entry, first confirm it is absent from Instagram. Clear its form status, set its queue state to `pending`, clear its queue `token`, and reset `attempts` to `0`. Historical holds need `Post = 1`. Clearing the form status alone does not reopen a terminal queue record.

The runner manages a separate `QC feed history` tab. Missing, unreadable or unknown history falls back to optional Mem0, then to same-run successes. A failed history update leaves the published post intact.

## Check all source tabs for repeats

The first worksheet remains the publishing inbox. Other recognized submission tabs supply publication history, including headerless legacy date/text tabs. History discovery runs once when pending entries exist; `QC ` metadata tabs are excluded. Published rows (`1`) block matching copies. Skipped rows (`0`) do not establish prior publication. `RESTORED`, missing or unfamiliar statuses are unverified history and hold matching copies for review. Historical rows never automatically enter the publishing queue.

The same rule protects unknown historical rows in the active form that were protected by the initial queue boundary. Current pending entries are not treated as historical copies of themselves. Case, spacing, Unicode width, punctuation and intraword apostrophes are normalized locally. Almost identical long texts enter review; sharing a topic is insufficient. This is a conservative text comparison, not semantic duplicate detection. Edited or paraphrased copies can still need an editor's judgment.

If a historical match was definitely never published, correct that source's status to `0`. An unchanged `publication_unverified` hold is then reevaluated automatically. A `near_duplicate` hold needs an editor to inspect both versions and reopen the queue state explicitly. Do not clear published receipts merely to get an entry selected. Unreadable recognized history stops processing before publication.

## Run a live batch

The [publishing workflow](../.github/workflows/automater.yml) requests checks at 09:37, 11:17, 13:07, 15:17, 18:07, 20:17, 21:13 and 22:37 IST. GitHub can [delay or drop scheduled runs](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule). All dispatches share one publisher concurrency group. Actual time in India determines whether a run uses daytime selection (09:00–20:59) or the nightly fallback (21:00–23:44). Each run attempts at most one feed post, with two hours between successful feed posts, up to one before 13:00, two before 18:00 and three by close. The gate reads Instagram feed publication times and includes posts made directly in Instagram. A failed feed-history read stops publishing. The original three scheduled checks and manual dispatches can attempt token refresh on the 28th.

Nightly checks stop when a published queue receipt has today's IST publication date. This includes receipts left after archiving. Direct Instagram posts count toward spacing and the daily cap. A direct confession without a queue receipt cannot be distinguished from a special post. After manual priority, the nightly run compares today's open entries by score, using a second moderation pass for candidates outside daytime eligibility. If today's pool is empty or fails review, the ordinary backlog and then one reserve entry can fill the gap. At night, queued reserve copies must match both the timestamp and text in the active inbox to qualify for the same two-pass exception. This can admit a newly staged copy of a prior low-score skip with no attempts. A new feed item during selection defers the attempt. Inspect the run warning if no eligible confession is available.

After a 72-hour gap the runner logs a feed gap alert. A private `QC Reserve` tab with the exact headers `Timestamp`, `Confession` and `State` holds reviewed, known-unpublished entries. Use `ready` only for evergreen submissions cleared by editorial review. When the first two daily slots lack an eligible active submission, the runner can stage one reserve in the active inbox, mark its reserve row `queued` in the same Sheets batch, and run ordinary moderation, duplicate checks, quality selection and publication. Daytime runs retain one distinct ready reserve for a gap of 72 hours or more. The nightly fallback may use that last entry. The reserve never sets manual priority. Track ready inventory and restock from confirmed unpublished material. Neither empty inventory nor a runner outage can satisfy a five-day publication target.

After setup, an operator can deliberately publish from the repository root with `uv run --locked --no-dev iitkqc publish`. A local command bypasses the GitHub concurrency group. Avoid running it alongside the scheduled job. The command checks required settings before opening the sheet.

## Replace the Instagram token

The token in the first tab's last header cell is not a GitHub secret, so GitHub cannot hide it automatically, and this repository's Actions logs are public. The publisher registers the token with the runner as a masked value before using it, and again after the refresh on the 28th. Instagram requests send it in a header, and failures print status codes, never request URLs or exception text. Keep it that way.

Replacing the token is the owner's decision. To replace it:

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
