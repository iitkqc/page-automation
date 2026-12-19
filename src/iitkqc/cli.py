"""Live entry point. Imports and offline tests never start a publishing run."""

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv

from iitkqc.editorial.diversity import IST
from iitkqc.integrations.instagram import InstagramPoster
from iitkqc.integrations.memory import FeedMemory
from iitkqc.integrations.nvidia import NvidiaReviewer
from iitkqc.integrations.sheets import SubmissionSheet
from iitkqc.pipeline import Pipeline

REQUIRED = (
    "GOOGLE_SHEET_URL",
    "GOOGLE_SHEETS_CREDENTIALS_FILE",
    "NVIDIA_API_KEY",
    "INSTAGRAM_PAGE_ID",
    "CLOUDINARY_CLOUD_NAME",
    "CLOUDINARY_API_KEY",
    "CLOUDINARY_API_SECRET",
)


def hide_in_actions_log(secret: str) -> None:
    """Make GitHub Actions print *** wherever this value would appear in the run log.

    Repository secrets are hidden automatically, but the Instagram token is read from the
    sheet, so the runner cannot know it is secret until it receives this command. The
    command itself is not shown in the log. The URL-encoded form is hidden as well because
    the original leak came from a printed request URL.
    """
    if os.getenv("GITHUB_ACTIONS") != "true":
        return
    for variant in sorted({secret, quote(secret, safe="")}):
        for line in variant.splitlines():
            if line.strip():
                print(f"::add-mask::{line}", flush=True)


def configure_token(sheet: SubmissionSheet, poster: InstagramPoster, today: datetime) -> None:
    token = sheet.get_instagram_access_token()
    if not token:
        raise RuntimeError("Missing Instagram token")
    hide_in_actions_log(token)
    poster.access_token = token
    if today.day == 28:
        refreshed = poster.refresh_instagram_access_token()
        if not refreshed:
            raise RuntimeError("Instagram token refresh failed")
        hide_in_actions_log(refreshed)
        sheet.set_instagram_access_token(refreshed)
        poster.access_token = refreshed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="IIT Kanpur Quick Confessions")
    parser.add_argument("command", choices=["publish"], help="Run one live batch on Instagram")
    parser.parse_args(argv)
    load_dotenv(Path.cwd() / ".env")
    missing = [name for name in REQUIRED if not os.getenv(name, "").strip()]
    if missing:
        print("Missing configuration:", ", ".join(missing), file=sys.stderr)
        return 1
    try:
        limit = int(os.getenv("MAX_CONFESSION_PER_RUN") or 2)
    except ValueError:
        print("MAX_CONFESSION_PER_RUN must be an integer.", file=sys.stderr)
        return 1

    stage = "client setup"
    try:
        sheet = SubmissionSheet(os.environ["GOOGLE_SHEET_URL"])
        poster = InstagramPoster()
        app = Pipeline(
            sheet,
            poster,
            NvidiaReviewer(),
            max_posts=limit,
            diversity=os.getenv("ENABLE_FEED_DIVERSITY", "").strip().lower() != "false",
            memory=FeedMemory(os.getenv("MEM0_API_KEY")),
        )
        stage = "Instagram token setup"
        configure_token(sheet, poster, datetime.now(IST))
        stage = "batch processing"
        try:
            return 0 if app.run() else 1
        finally:
            poster.uploads.cleanup()
    except Exception as exc:
        print(f"Stopped during {stage} ({type(exc).__name__}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
