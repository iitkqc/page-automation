# IITKQC - IIT Kanpur Confessions Instagram Automation

[![Instagram](https://img.shields.io/badge/Instagram-%23E4405F.svg?style=for-the-badge&logo=Instagram&logoColor=white)](https://www.instagram.com/iitkq.c/)

An automated pipeline for processing, moderating, and posting confessions to the IIT Kanpur Confessions Instagram page.

## Overview

This project automates the process of:
1. Fetching confessions from Google Sheets
2. Moderating each submission and ranking approved stories with NVIDIA Nemotron
3. Adding a short caption when it gives the story a fresh angle
4. Scheduling posts to Instagram using the Graph API

## Features

- 🔄 Automated confession processing pipeline
- 🤖 Separate safety checks and weighted confession ranking
- 📝 Optional English, Hindi or Hinglish captions with no automatic hashtags or admin replies
- 📅 Automated Instagram post scheduling
- ✅ Duplicate prevention system
- 📊 Google Sheets integration for confession management

The [selection rubric](Documentation.md#how-confessions-are-selected) gives the most weight to stories a reader would privately send to a friend. Manual picks get priority and still require safety approval.

When scores are close, the runner checks the last three successful feed topics and the time in India. See [editorial decisions and research](docs/decisions.md) for the rules, evidence, evaluation and rollback.

Short stories with a twist can reveal the ending in stages. The [rendering rules](docs/decisions.md#2026-12-19--preserve-endings-and-time-the-reveal) preserve the submitted wording, allow reading time and hold stories that need more than 20 carousel cards. Local rendering requires FFmpeg. Install FriBidi and a supported emoji font for Hindi and emoji. The workflow installs these automatically.

## Tech Stack

- Python 3.12+
- Google Sheets API
- Instagram Graph API
- NVIDIA's OpenAI-compatible inference API
- GitHub Actions (for automation)

## Setup

1. Clone the repository:
```bash
git clone https://github.com/iitkqc/page-automation.git
cd page-automation
```

2. Install dependencies:
```bash
uv sync --frozen
```

3. Set up environment variables:
```bash
NVIDIA_API_KEY="YOUR_NVIDIA_API_KEY"
MODEL_NAME="nvidia/nemotron-3.5-lightning-30b-a3b"
GOOGLE_SHEET_URL="YOUR_GOOGLE_FORMS_ID"
GOOGLE_SHEETS_CREDENTIALS_FILE="google_sheet_credentials_file_base64_encoded"
INSTAGRAM_PAGE_ID="YOUR_INSTAGRAM_PAGE_ID"
INSTAGRAM_APP_ID="YOUR_INSTAGRAM_APP_ID"
INSTAGRAM_APP_SECRET="YOUR_INSTAGRAM_APP_SECRET"
CLOUDINARY_CLOUD_NAME="YOUR_CLOUDINARY_CLOUD_NAME"
CLOUDINARY_API_KEY="YOUR_CLOUDINARY_API_KEY"
CLOUDINARY_API_SECRET="YOUR_CLOUDINARY_API_SECRET"
MAX_CONFESSION_PER_RUN=2
ENABLE_FEED_DIVERSITY=true
```

## Google form response sheet header should look like

| Timestamp | Your Confession |	Status	| Post | {{Confession count}} | {{INSTAGRAM_ACCESS_TOKEN}} |
|-----------|-----------------|---------|------|----------------------|----------------------------|

Write `1` in the `Post` column to give a submission priority. Approved priority rows take the first available slots. The run limit is one or two posts in total. Successful publication clears the priority flag and sets `Status` to `1`. A rejected priority row stays pending for admin review.

The first successful feed post creates a separate `QC feed history` tab. Leave it to the runner. It stores only a version marker and up to three categories. Set the Actions **variable** `ENABLE_FEED_DIVERSITY` to `false` for the original score order without history access.

### Optional Mem0 backup

Add `MEM0_API_KEY` as an Actions secret for the QC project to back up the last three feed topics. When the history tab is unavailable, QC tries this snapshot, then continues with current-run successes. Missing credentials, exhausted quota and timeouts leave publishing enabled. No personal memories, captions or confessions go to Mem0. See the [decision log](docs/decisions.md#2026-12-19--optional-mem0-recovery-for-feed-topics).

## File Structure
```
src/
├── gemini_processor.py      # NVIDIA moderation and ranking client
├── feed_diversity.py       # Topic and IST preferences for near-ties
├── selection_prompt.py      # Scoring criteria and examples
├── captions.py              # Optional caption guidance and filtering
├── model.py                 # Validated responses and weighted totals
├── google_form_reader.py    # GoogleFormReader class
├── insta_poster.py         # InstagramPoster + ConfessionImageGenerator classes
└── main.py                 # ConfessionAutomation orchestrator class
```

## Contributing

We welcome contributions to improve the project! Here are some areas where you can help:

1. Enhance the AI moderation system
2. Improve caption generation
3. Add new features to the automation pipeline
4. Optimize the posting schedule
5. Add better error handling and logging
6. Improve the documentation

To contribute:
1. Fork the repository
2. Create a new branch for your feature
3. Make your changes
4. Submit a pull request

## License

This project is open source and available under the MIT License.

## Contact

For any questions or suggestions, please reach out through:
- Instagram: [@iitkq.c](https://www.instagram.com/iitkq.c/)
- GitHub Issues

## Acknowledgments

- Thanks to all contributors who help maintain and improve this project
