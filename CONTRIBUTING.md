# Contributing to IITK Quick Confessions

Use Python 3.12 and the native media tools listed in the [README](README.md#run-the-offline-checks). Run these commands from the repository root.

```sh
uv sync --locked
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen python -m unittest discover -s tests -v
uv build --no-sources
```

To work on a single area, use a discovery pattern such as `uv run --frozen python -m unittest discover -s tests -p 'test_sheets.py'`. Use `uv run --frozen ruff format .` to apply formatting. Include the updated `uv.lock` when changing dependencies.

## Before opening a pull request

- Reproduce the problem with a synthetic example. Add a test for the failure and confirm the fix with the full suite. Check the output for skipped media tests.
- Keep model requests, uploads, social posts and spreadsheet writes simulated. The separate [model check](scripts/check_model.py) uses real NVIDIA quota. The publisher can post to Instagram.
- Keep credentials, personal account details, private text, sheet links and generated media out of commits, logs, screenshots and issue reports.
- Preserve the solid black background and complete source text. For editorial or operational changes, add the reasoning, limitations, verification and rollback to [the decision log](docs/decisions.md).
- Describe what changed for readers or operators and list the checks you ran. If a change touches publishing, explain how a failed or partial run is handled.

Use a fork and a focused pull request for public contributions. Report suspected credential leaks privately to the page operator without including the credential.
