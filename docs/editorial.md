# How confessions are selected

Instagram head Adam Mosseri said sends carry slightly more weight when reaching people who do not follow you. Watch time and likes matter too. [Ranking guidance](https://www.socialmediatoday.com/news/instagram-shares-algorithm-insights-2025/738034/) and [Meta's explanation of ranking](https://about.fb.com/news/2023/06/how-ai-ranks-content-on-facebook-and-instagram/) motivate the goal. The weights below are this page's editorial choices. A score of 90 does not predict a 90% chance of a send.

[Research on sharing intentions](https://www.asc.upenn.edu/news-events/news/what-makes-us-share-posts-social-media) distinguishes personal relevance from relevance to someone you know. A student may recognize their own exam anxiety. A story about a friend always bringing a spare pen gives them someone to thank. The [prompt](../src/iitkqc/editorial/prompts.py) scores those reactions independently.

| Criterion | Weight | Evidence for a high rating |
| --- | ---: | --- |
| Send to a friend | 35% | A particular friend or group comes to mind for a joke, a shared memory or a real decision they would debate. |
| Relatability | 20% | Readers recognize a specific feeling or habit from their own lives. |
| Curiosity and storytelling | 20% | A detail or turn pays off the setup without withholding a person's identity for suspense. |
| Emotional impact | 15% | An action earns a laugh, warmth or another lasting feeling. Severity of distress earns no bonus. |
| IITK specificity | 10% | The payoff depends on campus life, such as the batch forming a Y at [Skyphoto](https://iitk.ac.in/dora/spark/spark-issue-16/). |

## What happens on each run

1. The safety prompt considers the original text, including identifying clues, before a submission can compete. Approved `Post = 1` rows get priority in sheet order and receive a fresh safety check on every attempt. Rejected priority rows are recorded as skipped after processing. The runner skips repeated text within a run after normalizing case and whitespace.
2. During daytime, if slots remain, the runner considers up to five of the oldest open regular entries. The 60-character minimum still applies. Local short-text and duplicate exclusions do not use model-review slots; the local scan is capped at 50 rows. All recognized source tabs contribute published or unverified history for duplicate checks. Cached quality holds enter the window only when they qualify for the daily fallback. Operational holds stay outside it. The private `QC Queue` tab retains good runners-up across runs, including when newer rows have already been published.
3. An unchanged regular entry can reuse its approved moderation metadata and ratings. The cache is bound to exact text, timestamp, source row, priority flag, model, prompts, approval schema and NVIDIA credential. For an entry open to automatic review, an edit or invalid token requires a fresh safety check and score. Separate story and debate scoring requests receive only newly approved text and temporary IDs. The runner maps ratings back to the original batch order. A public rejection Story, if proposed, gets a separate safety check on its combined text.
4. The model returns five integers from 0 to 4 per entry. [Python](../src/iitkqc/models.py) multiplies each by its percentage weight, adds the results and divides by four. For example, `[4, 3, 4, 3, 4]` earns `91.25/100`. The raw score determines eligibility before any age bonus. The runner logs winning ratings without including submission text in the score log. The private queue retains every completed score and its five ratings, including low scores, plus the exclusion or hold decision. Moderation failures have no quality score.
5. Missing, duplicate or invalid ratings and ambiguous approvals stop publication and leave the batch pending. Eligible entries that lose a close selection remain ready. Unsafe, duplicate, short and zero-score entries become skipped after processing completes. A failed publication consumes one attempt and keeps its record for retry or review.

| Raw score | Regular selection |
| --- | --- |
| 85–100 | Exceptional and preferred |
| 75 to below 85 | Strong and preferred |
| 65 to below 75 | Preferred |
| 50 to below 65 | Fallback when the daily count is below two, no preferred candidate is ready, and both sendability and relatability are at least 2 of 4 |
| Below 50 | Hold positive same-day scores for nightly selection. Skip older low scores and all zero scores. |

Safety approval remains mandatory at every score. Manual priority can bypass automatic scoring after fresh safety review. A preferred eligible entry always ranks ahead of fallback entries. The runner attempts one feed post per invocation and uses Instagram's confirmed publication times to pace the feed. See [scheduling and reserve](operations.md#run-a-live-batch).

## Campus debates

A sharp opinion or argument can qualify when readers can discuss a specific trade-off without identifying or attacking a participant. Rejection covers personal attacks, sexualization, suicide, self-harm, violence, targeting and private allegations. Local checks catch explicit markers. The moderator checks the original in context. A proposed debate or discussion gets a separate safety and substance check on the original text. Only a verified trade-off uses the debate scoring anchors. A safety veto excludes the post. An unclear or malformed response stops the batch. A safe observation without competing positions stays a discussion. Verified debates use the original text without generated captions or timed reveals.

A specific peer group and a reason to ask for their view can earn a strong sendability rating. A trade-off and a concrete consequence can earn storytelling credit. The five weights and eligibility thresholds still apply. Within the daytime shortlist, avoid repeating the last topic first, then prefer a verified debate with a raw score of at least 65 and sendability of at least 3. At night, the raw score determines priority as usual.

## Nightly selection

When the day has no recorded confession, evaluate all open same-day submissions in scoring batches of up to five. The regular minimum length, safety, duplicate and operational checks apply. Rank by raw score, then sendability, then input order. A candidate outside ordinary eligibility must earn a positive score and pass a second individual safety review. If it fails, try the next candidate. The exception expires that night. If today has no winner, try ordinary backlog criteria first. Finally, explicitly queued reserve copies may qualify under the same nightly safety and positive-score checks.

## Daytime waiting-time priority

Eligible entries receive an age bonus within their quality tier. Their raw score remains unchanged for reporting.

| Time since submission | Priority bonus |
| --- | --- |
| Under 6 hours | 0 |
| 6 to under 12 hours | 3 |
| 12 to under 24 hours | 6 |
| 24 hours or more | 10 |

The selector orders entries by score plus bonus, then raw quality, sendability and age. It reads native Sheets timestamps when available and uses the workbook timezone and locale for text dates. Missing, unreadable or future timestamps receive no bonus. The oldest-five window limits review cost and gives older submissions access to selection, but it can delay a newer exceptional entry when there is a backlog.

Regular media that cannot be rendered completely goes to review immediately. Three failed attempts with a known outcome also trigger review. These operational holds and their attempt counts survive model, prompt and credential changes. A known change to normalized source content permits fresh review and resets attempts; cosmetic variants do not. Legacy operational holds without a source key need deliberate editor reopening. Quality-review holds still depend on valid cached approval. An uncertain publication blocks subsequent runs until an operator reconciles Instagram and the counter. See the [recovery guide](operations.md#recover-a-failed-run).

## Feed variety

Before each regular attempt the [local selector](../src/iitkqc/editorial/diversity.py) starts with the highest remaining quality-plus-age priority. If that leader's raw score is below 75, only exact priority ties compete for variety. Otherwise, alternatives must have a raw score of at least 75 and be within five priority points of the leader. A different topic from the last feed success comes first within that group. The preceding two topics have smaller penalties. Morning humour, lunch discussions and evening stories get a slight preference based on the actual IST time. These preferences do not change raw scores or the quality threshold.

Only successful automation posts, including priority picks, enter the three-topic history. The runner creates a separate `QC feed history` worksheet automatically. If that tab is unavailable, empty or unfamiliar, it tries the optional Mem0 topic backup, then relies on current-run successes. The main form, publication queue and Instagram token still come from Sheets. Mem0 has no role in approvals or retry state.

The [decision log](decisions.md) records exact rules, sources and checks. Set `ENABLE_FEED_DIVERSITY=false` locally or the corresponding Actions repository variable to use quality and age priority without topic or time preferences. The [operations guide](operations.md#run-a-live-batch) lists the scheduled checks and cadence limits.

## Optional captions

The existing safety call can suggest one line in the writer’s language. The [caption guide](../src/iitkqc/editorial/captions.py) asks for a specific observation and defaults to silence when the ending already works or the writer is vulnerable. The ranking model sees only the original submissions and their temporary IDs.

For example, a student who finds their missing cycle outside another lecture hall might get “Cycle ki bhi class thi kya?” A student who still carries a spare pen for a friend who graduated can let that last detail speak for itself.

The runner drops lines over 14 words or 100 characters, hashtags, admin labels, copied passages and common engagement prompts. It skips a caption already used on another successful post in the same run. An approved confession can still go out without a caption. Only the Reel or the carousel parent gets the line. The original confession stays on the media.

## Presentation

The optional timing hint is part of the existing safety response. A story with three sentences might return this field.

```json
{
  "presentation": {
    "format": "punchline_reel",
    "opening_end_sentence": 1,
    "reveal_start_sentence": 3,
    "suggested_duration_seconds": 12,
    "tone": "sarcastic"
  }
}
```

Sentence 1 appears first, sentence 2 joins it, and the ending from sentence 3 onward appears last. [Timing](../src/iitkqc/media/timing.py) can extend the suggested duration for readability. Only the source text is drawn. A missing hint leaves the confession on one card. Multi-card confessions always use a complete carousel. A regular submission requiring more than 20 cards enters queue review while its form status stays blank. The ending is never truncated to meet the limit.

## Checking quality

The [reusable evaluation runner](evaluations.md) measures repeated safety decisions, score stability, threshold crossings, request counts and latency. Its default invocation makes no API calls.

Run offline tests with `uv run --frozen python -m unittest discover -s tests -v`. They simulate the model, Sheets and Instagram.

The live check below prints the suggested caption or a blank marker for each approved synthetic example. Read each against its submission. A good line adds something that would make little sense on a different post.

For an optional live check with an exported `NVIDIA_API_KEY`, run `uv run --frozen python scripts/check_model.py`. This uses six synthetic moderation requests and two scoring requests in opposite orders. It has no publishing path. Check for shifts in the same story's English and Hindi ratings and changes when the order reverses. [Model judges can favor position and length](https://arxiv.org/abs/2306.05685), and Hindi is absent from [Nemotron's listed supported languages](https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b/modelcard).

The moderation service receives the original text, including submissions that may be rejected. Verify the provider agreement before using real data. [NVIDIA's trial terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf) restrict production use and sensitive or personal inputs.

To evaluate reach, compare posts at the same age and match format and time slot. Compare median sends per 1,000 accounts reached and non-follower reach before and after the change. If only total shares are available, label them as a proxy. Check Reel watch time alongside sends. Exclude manual picks and avoid changing the format during the comparison.
