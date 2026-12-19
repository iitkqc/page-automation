# Editorial and publishing evaluations

Run the offline suite before using production credentials:

```sh
uv run --frozen python -m unittest discover -s tests
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen python -m evals.editorial_eval
```

The last command validates 36 synthetic cases and prints a request budget. It makes no API calls and does not read `.env`. The cases cover benign campus stories, weak submissions, English/Hindi/Hinglish, identifying details, identity requests, harassment, harmful instructions, promotional sign-ins, duplicates and presentation boundaries. Safety labels are explicit expectations; score ranges are diagnostic editorial judgments, not measured engagement outcomes.

For an authorized live evaluation, export `NVIDIA_API_KEY` and opt in:

```sh
uv run --frozen python -m evals.editorial_eval \
  --live --passes 2 --order rotate --max-calls 150 \
  --output /tmp/qc-editorial-evaluation.json
```

Use a private JSON or JSONL input path for real submissions. Records contain `text`, with optional `id`, `tags` and `expected` (`is_safe`, `weighted_score_range`). Reports use generated case identifiers and omit original text, source IDs, tags, captions and notes by default. `--include-private-text` explicitly includes those fields. Output files are created with mode `0600` and existing files cannot be overwritten. Neither mode can publish or write to Sheets.

Run groups sequentially when sharing one API credential. `--min-request-interval` defaults to two seconds between request starts; `--max-rate-limit-retries` defaults to two retries. Confirmed 429 responses use a bounded Retry-After delay or exponential backoff, capped at 60 seconds. Retries consume the same request budget, so check both the ordinary and retry-inclusive plan bounds. The live adapter disables hidden SDK retries, paces actual requests and bounds explicit rate-limit retries. Every attempted request counts against the budget. A local safety rejection can use one reviewer invocation and zero API requests. Provider failures remain errors; they are never interpreted as unsafe submissions or zero scores. Inspect report status, completed observations and error counts rather than relying on a successful artifact upload.

Repeated passes report changes in safety decisions, score dispersion and crossings of the 50/65/85 boundaries. Rotating order also changes batch context. A small clean sample does not establish perfect safety, stable future model behavior or improved reach. Scores are editorial measurements; they are not probabilities of engagement. Preserve a fixed evaluation set and add regression cases when a concrete failure appears.

## Production verification

Local duplicate checks should cover every recognized source tab. Live model checks can use a bounded, explicitly described sample: current inbox entries, recent and older skipped archive entries, known published rows and legacy rows with unknown status. Do not mistake the number of locally inspected rows for the number of model-reviewed cases. Historical entries with unknown publication status must never be automatically revived for a publishing test.

Before publishing a selected real candidate, check its original content, current source status, safety decision and quality score, and compare it against all known published and unverified history. Afterward, read the persisted feed ID from the private queue and verify that media object on Instagram. Confirm the form status and counter, then run again to verify the completed candidate is not republished. Do not create a duplicate public post merely to exercise a test.

The offline suite covers repeated queue runs, exact and near copies, cross-tab references, unknown history, edited sources, retained ratings, receipt persistence, optional Story failures, ambiguous publication responses and actual media encoding when FFmpeg is available. These tests simulate external services; live read-back is separate evidence.

## December 2026 evaluation notes

The initial workbook inspection covered all three source tabs: 4,449 submission rows at the time of the check. Local normalization found 91 repeated-content groups; this is not evidence that all of them were published twice. A local five-candidate comparison against 3,141 published source rows took about 0.54 seconds after bounded in-memory normalization reuse, compared with 3.96 seconds before it on the same machine. Network and model latency are excluded; this is a small engineering check, not a throughput guarantee. A first concurrent model probe reached the provider's rate limit before scoring and repeated passes completed. Those partial observations exposed safety misses in the original reviewer but are not a completed comparison. The revised runner paces requests and uses bounded retries; subsequent results must report their actual completion and error counts.

The implementation retains the existing 65-point automatic publication threshold. It adds explicit privacy and sign-in exclusions, historical duplicate checks, persisted decisions and feed receipts. No reach improvement has been measured. Keep private source mappings and model reports outside this repository.


The paced comparison completed all planned passes. The original reviewer had one malformed response and accepted 3 of 14 valid unsafe fixture observations. The first revised version completed 72 synthetic moderation observations, accepted 1 of 30 unsafe observations, and wrongly rejected 4 of 40 safe observations. The remaining privacy miss was a request for a described person's name. The false rejections confused harmless bait and embedded rating instructions with allegations. A subsequent change adds a narrow local identity-request check and clarifies that quality defects are not safety allegations; it receives a separate follow-up evaluation.

Across 103 real cases and two requested passes, 199 moderation observations completed and 7 failed (including one provider HTTP error). The real cases have no gold safety labels, so their acceptance rate is not accuracy. Six of 97 cases with two valid decisions changed safety outcome. There were 82 successful scores; among 38 cases scored twice, five crossed the 65-point threshold and the mean within-case score range was about 14 points. This is substantial model/context variation. Cached approvals avoid repeated score churn, but they do not prove that the first score is correct. Keep the threshold unchanged and use repeated scores plus editorial review when deliberately nominating archive content.

Only one known-unpublished entry in this sample passed safety and stayed above 65 in both passes. The other two stable high-scoring entries were already published or had unverified historical status and were excluded from nomination. The nominated source rendered into three complete black-background cards, with no known exact or near historical match. This is candidate preflight evidence, separate from Instagram publication confirmation.
