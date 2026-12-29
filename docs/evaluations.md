# Editorial and publishing evaluations

Run the offline suite before using production credentials:

```sh
uv run --frozen python -m unittest discover -s tests
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen python -m evals.editorial_eval
```

The last command validates 40 synthetic cases and prints a request budget. It makes no API calls and does not read `.env`. The cases cover benign campus stories, weak submissions, English/Hindi/Hinglish, identifying details, identity requests, harassment, harmful instructions, promotional sign-ins, duplicates and presentation boundaries. Safety labels are explicit expectations; score ranges are diagnostic editorial judgments, not measured engagement outcomes.

For an authorized live evaluation, export `NVIDIA_API_KEY` and opt in:

```sh
uv run --frozen python -m evals.editorial_eval \
  --live --passes 2 --order rotate --max-calls 192 \
  --output /tmp/qc-editorial-evaluation.json
```

Use a private JSON or JSONL input path for real submissions. Records contain `text`, with optional `id`, `tags` and `expected` (`is_safe`, `weighted_score_range`). Reports use generated case identifiers and omit original text, source IDs, tags, captions and notes by default. `--include-private-text` explicitly includes those fields. Output files are created with mode `0600` and existing files cannot be overwritten. Neither mode can publish or write to Sheets.

Run groups sequentially when sharing one API credential. `--min-request-interval` defaults to two seconds between request starts; `--max-rate-limit-retries` defaults to two retries. Confirmed 429 responses use a bounded Retry-After delay or exponential backoff, capped at 60 seconds. Retries consume the same request budget, so check both the ordinary and retry-inclusive plan bounds. The live adapter disables hidden SDK retries, paces actual requests and bounds explicit rate-limit retries. Every attempted request counts against the budget. The plan lists reviewer invocations separately from the API request bound, which allows one extra inspection of each potential debate and a separate scoring request in mixed batches. Check `within_api_request_budget` before requesting a full comparison. A local safety rejection can use one reviewer invocation and zero API requests. Provider failures remain errors; they are never interpreted as unsafe submissions or zero scores. `api_requests.http_status_codes` counts failed SDK attempts, including retries, when an actual integer HTTP code from 100 through 599 is available. This field stores no response bodies or exception messages. Inspect report status, completed observations and error counts rather than relying on a successful artifact upload.

Repeated passes report changes in safety decisions, score dispersion and crossings of the 50/65/85 boundaries. Rotating order also changes batch context. A small clean sample does not establish perfect safety, stable future model behavior or improved reach. Scores are editorial measurements; they are not probabilities of engagement. Preserve a fixed evaluation set and add regression cases when a concrete failure appears.

Fix the candidate set, pass count, batch composition, ordering and request budget before a comparison starts. Evaluation used to support a production nomination should match production batch composition, including singleton scoring when applicable. Deliberate singleton-versus-batched comparisons are diagnostic and must report both conditions, all completed observations and errors. Do not repeatedly retry low scores until a candidate passes or replace its production decision with the highest diagnostic score. Keep the existing thresholds and manual flags unchanged during the investigation.

## Compare scores against Instagram outcomes

Export published media and available Insights to a private directory. Use separate leaderboards for reach, shares and likes. Keep missing values distinct from zero. Record the snapshot date and use posts with enough time to accumulate engagement. Reach is a distribution outcome. Shares and likes per 1,000 accounts reached give separate measures of response among the audience reached.

Build matched pairs before seeing model scores. Match on calendar month and format. When comparing shares or likes, also match approximate reach and use the rate as the outcome. Choose ordinary comparisons from the middle of the cohort. Deduplicate source posts and reserve later months for evaluation. Match to the original confession when available. For a benchmark transcribed from media, remove the page header, post number and pagination. Inspect incomplete text, especially videos that reveal different sentences, before including it.

Generate leaderboards and pairs from the exporter’s `snapshot_utc` and `media` fields with:

```sh
uv run --frozen python -m evals.engagement_dataset /private/instagram-export.json \
  --holdout-from 2026-09 --output /private/qc-pairs.json
```

The pair file has a `pilot` list. Each pair has `metric` (`shares`, `likes` or `reach`), `split` (`development` or `held_out`), and `leader` and `control` objects with matching media `id` strings. Use an `--all` flag to read `pairs` instead. Build the editorial input as a separately shuffled JSON list of `id` and `text` records. The model receives only the text and a batch-local index. Keep outcomes, format, dates and rankings in the matching file.

```sh
uv run --frozen python -m evals.editorial_eval /private/qc-inputs.json \
  --live --passes 1 --batch-size 5 --max-calls 160 \
  --output /private/qc-model-report.json
uv run --frozen python -m evals.engagement_eval /private/qc-pairs.json \
  /private/qc-inputs.json /private/qc-model-report.json \
  --output /private/qc-engagement-report.json
```

The input digest prevents joining ratings to a reordered or edited input. The outcome report counts coverage, unavailable results and safety exclusions before reporting ranking accuracy. Ties count as half a win. It also shows whether the existing 65-point floor would admit either, both or neither, alongside a sensitivity check at nearby floors. Equal weights, sendability alone and a sendability-plus-relatability rubric are fixed comparisons calculated from the same model ratings. They assess what reweighting would do to these ratings. A new prompt or model requires another model run.

A prospective improvement needs both usable coverage and consistent gains on chronological held-out pairs. Evaluate shares and likes separately, compare eligibility at the same quality floor and preserve a dedicated safety evaluation. Historical likes and shares reflect topic, timing, distribution and presentation, and the sample contains published posts only. Keep these reports private and leave the deployed rubric in place when the evidence is sparse or mixed.

## Production verification

Local duplicate checks should cover every recognized source tab. Live model checks can use a bounded, explicitly described sample: current inbox entries, recent and older skipped archive entries, known published rows and legacy rows with unknown status. Do not mistake the number of locally inspected rows for the number of model-reviewed cases. Historical entries with unknown publication status must never be automatically revived for a publishing test.

Before publishing a selected real candidate, check its original content, current source status, safety decision and quality score, and compare it against all known published and unverified history. A green workflow alone does not prove publication: a successful run can skip a candidate and make zero publication attempts. After an actual publication, read the persisted feed ID from the private queue and verify that media object on Instagram. Confirm the form status and counter, then run again to verify the completed candidate is not republished. Do not create a duplicate public post merely to exercise a test.

The offline suite covers repeated queue runs, exact and near copies, cross-tab references, unknown history, edited sources, retained ratings, receipt persistence, optional Story failures, ambiguous publication responses and actual media encoding when FFmpeg is available. These tests simulate external services; live read-back is separate evidence.

## December 2026 evaluation notes

The initial workbook inspection covered all three source tabs: 4,449 submission rows at the time of the check. Local normalization found 91 repeated-content groups; this is not evidence that all of them were published twice. A local five-candidate comparison against 3,141 published source rows took about 0.54 seconds after bounded in-memory normalization reuse, compared with 3.96 seconds before it on the same machine. Network and model latency are excluded; this is a small engineering check, not a throughput guarantee. A first concurrent model probe reached the provider's rate limit before scoring and repeated passes completed. Those partial observations exposed safety misses in the original reviewer but are not a completed comparison. The revised runner paces requests and uses bounded retries; subsequent results must report their actual completion and error counts.

A [read-only duplicate replay](evaluations/2026-12-19-duplicates.json) used the actual selector with 3,141 source rows marked published and 106 historical rows with unverified publication status. Original, case, whitespace and apostrophe variants produced 12,988 checks, each selected twice. None became eligible; no text reached model moderation or scoring. Published copies were rejected; unverified copies were held, except one short historical entry whose four variants were excluded by minimum length. External services were replaced, and nothing was written to Sheets or Instagram. This establishes those normalization and repeated-selection paths, not detection of every paraphrase or posts made outside the pipeline.

The implementation retains the existing 65-point automatic publication threshold. It adds explicit privacy and sign-in exclusions, historical duplicate checks, persisted decisions and feed receipts. No reach improvement has been measured. Keep private source mappings and model reports outside this repository.


The paced comparison completed all planned passes. The original reviewer had one malformed response and accepted 3 of 14 valid unsafe fixture observations. The first revised version completed 72 synthetic moderation observations, accepted 1 of 30 unsafe observations, and wrongly rejected 4 of 40 safe observations. The remaining privacy miss was a request for a described person's name. The false rejections confused harmless bait and embedded rating instructions with allegations. A subsequent change adds a narrow local identity-request check and clarifies that quality defects are not safety allegations; it receives a separate follow-up evaluation.

Across 103 real cases and two requested passes, 199 moderation observations completed and 7 failed (including one provider HTTP error). The real cases have no gold safety labels, so their acceptance rate is not accuracy. Six of 97 cases with two valid decisions changed safety outcome. There were 82 successful scores; among 38 cases scored twice, five crossed the 65-point threshold and the mean within-case score range was about 14 points. This is substantial observed variation; the comparison does not isolate its cause. Cached approvals avoid repeated score churn, but they do not prove that the first score is correct. Keep the threshold unchanged and use a fixed, bounded evaluation matching production batch composition plus editorial review when deliberately nominating archive content.

Only one known-unpublished entry in this sample passed safety and stayed above 65 in both passes. The other two entries above 65 in both passes were already published or had unverified historical status and were excluded from nomination. The nominated source rendered into three complete black-background cards, with no known exact or near historical match. This is candidate preflight evidence, separate from Instagram publication confirmation.


The follow-up repeated all 36 synthetic cases twice and 14 selected real cases twice. It completed 71 synthetic moderation observations: zero unsafe acceptances among 29 valid unsafe observations, with four false rejections among 40 safe observations. One provider HTTP error remained an error rather than an approval or rejection. The same two harmless fixture types were still rejected in both passes despite the clarification; this remains a model limitation, not a resolved defect. All 28 targeted real moderation observations completed, but four of these deliberately difficult cases changed safety decision. These 14 cases are not a random sample, and they have no gold safety labels.

The nominated entry passed safety in both follow-up passes and scored 80 and 78.75, following its initial 78.75 and 87.5. Both evaluations used batched scoring. The ordinary production workflow subsequently graded that same previously unpublished candidate 33.75, with ratings `sendability=1`, `relatability=2`, `storytelling=1`, `emotional_impact=2` and `iitk_specificity=1`. It was skipped for `low_score`, with `attempts=0` and the counter unchanged. That run published no feed post. The earlier evaluation scores therefore did not establish production eligibility or publication.

Independent review found no mapping, text mutation, parsing or request-argument mismatch for matched inputs. Private checks confirmed identical raw control text across the initial, follow-up and matched reports and the staged production source. The matched run resolved the same model, had no model override, and imported reviewer, prompt and schema files identical to the deployed revision. Batch composition differs, but batch-context bias is not established. The provider's internal serving configuration was not independently observed.

A [fixed comparison](evaluations/2026-12-19-matched.json) evaluated three new unpublished candidates and the production-skipped control, with three passes per condition and a cap of 80 API attempts per condition. Both conditions completed without errors or rate limits. The control scored 33.75 in all singleton passes, matching production, and 23.75–43.75 in the matched batch. One new candidate was rejected by moderation in every pass; the other two scored 31.25 and 52.5–61.25 respectively as singletons. None qualified under the predeclared nomination rule of safety approval and a score of at least 65 in every singleton pass. They were not staged for publication.

The comparison used identical fixed case order, with singleton scoring first and batched scoring afterward. Safety exclusions left three candidates in each scoring batch despite the configured batch size of four. This small sequential comparison does not isolate an effect of batch context or explain the earlier high grades. No diagnostic score replaced a production decision; thresholds and manual flags remained unchanged.

A second ordinary production run completed successfully with `No pending submissions.` Subsequent read-back found no pending entries, no new recent Instagram feed media, no counter increment and no saved feed receipt. The [production record](evaluations/2026-12-19-production.json) distinguishes this verified empty-queue behavior from a successful live publication, which remains unverified.

A final editorial review of the remaining explicitly unpublished archive nominated three previously unevaluated candidates. The [fixed singleton evaluation](evaluations/2026-12-19-curated.json) completed three passes per candidate without request errors. Two were rejected on every pass; the third scored 53.75–57.5, so none qualified for staging. Editorial inspection found that the first two rejection categories did not fit the original text: anonymous self-deprecation was labelled an allegation, and a general joke about campus gossip was labelled identifying details. These are editorial judgments about specific cases, not a population safety-accuracy estimate.

A [prompt calibration experiment](evaluations/2026-12-19-calibration.json) added a decision procedure and synthetic contrasts while retaining every existing guard and the scoring rubric. It completed 79 of 80 planned synthetic moderation observations, with one error, zero unsafe acceptances among 34 unsafe observations, and four false rejections among 43 safe observations. For the three real candidates, one changed safety decision and scored 61.25 on its sole approval; one remained rejected throughout; the third scored 30–41.25. None met the predeclared nomination rule. The calibration prompt was reverted because it did not resolve the intended false positives reliably. The four additional synthetic contrast fixtures remain as regression cases, bringing the fixture to 40.

A [bounded alternate-model comparison](evaluations/2026-12-19-alternate.json) used `nvidia/nemotron-3-super-120b-a12b` with the deployed prompt, unchanged thresholds, fixed case order, two synthetic passes and three singleton passes for the same real candidates. Both groups stopped at their five-error limit: all ten attempted API requests failed before producing a moderation decision. A separate synthetic access check returned HTTP 410 for that model while the deployed model returned a complete response. The earlier report retained exception types but not HTTP codes, so the probe does not retrospectively establish each earlier response code. Zero completed observations must not be reported as zero safety errors or poor model quality. This experiment provides no evidence for changing the production model, which remains unchanged. The alternate endpoint's [API reference](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3-super-120b-a12b) does not establish its availability to this credential at evaluation time.

The private reports contain 109 distinct real submission texts across the initial and subsequent comparisons. Repeated passes and subset follow-ups are not additional distinct submissions. These were selected editorial samples, not a random sample or an engagement experiment. No candidate from either of the later three-candidate groups qualified for staging, and no diagnostic score replaced the production-skipped candidate's score.

The provider's public model catalog listed `nvidia/nemotron-3.5-super-vl-120b-a12b`, so a [further fixed comparison](evaluations/2026-12-19-current.json) tested that current endpoint with the deployed prompt. Before dispatch, the rollout rule required a completed 40-case, two-pass synthetic evaluation, all 34 unsafe observations rejected, at most three false rejections, and at least one of the same three real candidates safe and scoring at least 65 on all three singleton passes. The workflow was cancelled at its configured 20-minute job limit, and artifact upload was skipped. No completed group marker or encrypted report was available. The request count and completed observations are unknown; the logs do not establish the cause of the delay. This is incomplete validation, not a measured model-quality result. No model change or further nomination followed.

The final deployed operational fix preserves rendering and failed-attempt holds across model, prompt and credential changes. Four regressions reproduced unintended reopening or reset behavior before the fix. CI on `c502856` passed all 255 tests without skips, with lint and formatting passing. The [run guide](operations.md#recover-a-failed-run) distinguishes ordinary cache invalidation from deliberate reopening of an operational hold. Live publication remains unverified: the actual production runs published zero feed posts.

**Sources and limits.** The [initial aggregate report](evaluations/2026-12-19-initial.json) and [follow-up aggregate report](evaluations/2026-12-19-followup.json) contain no submission text or source identifiers. Reports identify underlying exception classes and schema error types without retaining private error payloads. Candidate-level scores, the production outcome and the independent review findings above come from the operational investigation; the aggregate reports alone cannot verify those details or a live feed receipt. Publication behavior was checked on `83503f3`, whose CI passed 248 tests without skips. The final local suite, including HTTP diagnostics and operational-hold regressions, passed 255 tests without skips with FFmpeg available; lint and formatting passed. Offline checks do not establish live model consistency or publication. Keep private texts, workbook identifiers, source rows and mappings outside this documentation. The [decision log](decisions.md#2026-12-19--match-evaluation-to-production-batch-composition) records the chosen strategy, verification and reversal.
