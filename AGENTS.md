# Working on IITK Quick Confessions

- Keep all QC backgrounds solid black (`#000000`), including every stage of a Reel.
- When changing an editorial rule, publishing behavior or strategy, update `docs/decisions.md` in the same change. Include sources and limitations, the chosen rule, how to verify it and how to reverse it. Keep longer research under `docs/` and link it from the log.
- Keep credentials, private submissions, sheet identifiers and personal identities out of commits and documentation.
- Use only the repository owner's Git identity and verified `iitkqc` GitHub credential for commits and pushes. Never fall back to a personal account.
- Use `PYTHONPATH=src uv run --frozen python -m unittest discover -s tests` for offline checks. Running the automator can publish real posts.
