# Working on IITK Quick Confessions

- Keep all QC backgrounds solid black (`#000000`), including every stage of a Reel.
- When changing an editorial rule, publishing behavior or strategy, update `docs/decisions.md` in the same change. Include sources and limitations, the chosen rule, how to verify it and how to reverse it. Keep longer research under `docs/` and link it from the log.
- Keep credentials, private submissions, sheet identifiers and personal identities out of commits and documentation.
- Use only the repository owner's Git identity and verified `iitkqc` GitHub credential for commits and pushes. Never fall back to a personal account.
- Use `uv run --frozen python -m unittest discover -s tests` for offline checks. Run `uv run --frozen ruff check .` and `uv run --frozen ruff format --check .` as well. The `iitkqc publish` command can publish real posts.
