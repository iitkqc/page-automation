# IITK Quick Confessions

[![Offline checks](https://github.com/iitkqc/page-automation/actions/workflows/ci.yml/badge.svg)](https://github.com/iitkqc/page-automation/actions/workflows/ci.yml)

The publisher for [@iitkq.c](https://www.instagram.com/iitkq.c/) reads anonymous submissions from Google Sheets, checks each one for safety and ranks the approved stories. Pillow renders the original wording on solid black cards. FFmpeg encodes short stories as Reels. Longer stories become carousels of up to 20 cards.

## Run the offline checks

Install [uv](https://docs.astral.sh/uv/) and Python 3.12. For the full media suite, install FFmpeg, FriBidi and a color emoji font. On Ubuntu, run `sudo apt-get install ffmpeg libfribidi0 fonts-noto-color-emoji`. On macOS, use `brew install ffmpeg fribidi` with the system emoji font.

```sh
uv sync --locked
uv run --frozen python -m unittest discover -s tests -v
uv run --frozen iitkqc --help
```

Tests use synthetic submissions and simulated services. No account credentials are needed. The [contributor guide](CONTRIBUTING.md) covers formatting, packaging and test fixtures.

## How a batch works

1. The runner checks manual picks first. A priority flag bypasses ranking. Every submission still needs individual safety approval.
2. During the day the reviewer considers up to five regular submissions. It prefers safe entries scoring at least 65 and can use a guarded 50-point fallback while the daily target is still open. The private `QC Queue` tab retains runners-up and stores validated review results for unchanged submissions.
3. The runner checks actual Instagram feed timestamps before each run. It attempts one feed post per run, with two hours between posts and a cap of three each day. On days without a recorded confession, nightly checks prioritize the highest-scoring safe submission from that day. Entries outside daytime eligibility need a second safety approval. Reviewed reserve entries can fill empty slots.
4. The renderer keeps the ending intact. An optional caption can add context. Media that cannot be rendered completely goes to review. Repeated publication failures also go to review so other submissions can progress.
5. After Instagram confirms publication, the runner records the post number, row status and queue state together. An uncertain publication stops subsequent runs until an operator reconciles Instagram and Sheets. Cleanup removes only the Cloudinary uploads created by that run.

The [operations guide](docs/operations.md) covers credentials, scheduling, the live command and recovery. **Publishing changes Instagram and the submission sheet.** Pushes and pull requests run offline checks only.

## Where to make changes

| Area | Code |
| --- | --- |
| Configuration, queue and publication order | [CLI](src/iitkqc/cli.py) and [pipeline](src/iitkqc/pipeline.py) |
| Safety responses and weighted ratings | [Models](src/iitkqc/models.py) |
| Prompts, captions, moderation and topic preferences | [Editorial](src/iitkqc/editorial/) |
| Typography, pagination, timing and video encoding | [Media](src/iitkqc/media/) |
| Sheets, NVIDIA, Instagram, Cloudinary and Mem0 | [Integrations](src/iitkqc/integrations/) |

Read the [editorial rules](docs/editorial.md) and [decision log](docs/decisions.md) before changing selection or presentation.

## License

The project uses the [WTFPL, version 2](LICENSE).
