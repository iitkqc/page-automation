## How confessions are selected

Instagram head Adam Mosseri said sends carry slightly more weight when reaching people who do not follow you. Watch time and likes matter too. [Ranking guidance](https://www.socialmediatoday.com/news/instagram-shares-algorithm-insights-2025/738034/) and [Meta's explanation of ranking](https://about.fb.com/news/2023/06/how-ai-ranks-content-on-facebook-and-instagram/) motivate the goal. The weights below are this page's editorial choices. A score of 90 does not predict a 90% chance of a send.

[Research on sharing intentions](https://www.asc.upenn.edu/news-events/news/what-makes-us-share-posts-social-media) distinguishes personal relevance from relevance to someone you know. A student may recognize their own exam anxiety. A story about a friend always bringing a spare pen gives them someone to thank. The [prompt](src/selection_prompt.py) scores those reactions independently.

| Criterion | Weight | Evidence for a high rating |
| --- | ---: | --- |
| Send to a friend | 35% | A particular friend comes to mind and the text gives a kind or funny reason to send it. |
| Relatability | 20% | Readers recognize a specific feeling or habit from their own lives. |
| Curiosity and storytelling | 20% | A detail or turn pays off the setup without withholding a person's identity for suspense. |
| Emotional impact | 15% | An action earns a laugh, warmth or another lasting feeling. Severity of distress earns no bonus. |
| IITK specificity | 10% | The payoff depends on campus life, such as the batch forming a Y at [Skyphoto](https://iitk.ac.in/dora/spark/spark-issue-16/). |

### What happens on each run

1. The runner checks each eligible submission separately. The safety prompt considers the original text, including identifying clues, before it can compete. Approved `Post = 1` rows get priority in sheet order. Rejected priority rows stay pending. The runner skips repeated text within a run after normalizing case and whitespace.
2. If slots remain, the regular queue still needs five pending entries and the 60-character minimum still applies to each. One ranking call receives only approved text and temporary IDs. There are no per-criterion calls. A public rejection Story, if proposed, gets a separate safety check on its combined text.
3. The model returns five integers from 0 to 4 per entry. [Python](src/model.py) multiplies each by its percentage weight, adds the results and divides by four. For example, `[4, 3, 4, 3, 4]` earns `91.25/100`. Higher sendability breaks ties, then input order. All-zero entries cannot fill a spare slot. The runner logs the winning ratings without including submission text in the score log.
4. Missing, duplicate or invalid ratings and ambiguous approvals stop publication and leave the batch pending. If all selected posts fail, the batch stays pending. After a completed selection with no winners, regular rows get `Status = 0` so the same five cannot block newer submissions.

### Feed variety

Before each regular attempt the [local selector](src/feed_diversity.py) starts with the best remaining positive score. Exact ties and strong alternatives (at least 75 and at most five points behind) may change order. A different topic from the last feed success comes first within that group. The preceding two topics have smaller penalties. Morning humour, lunch discussions and evening stories get a slight preference based on the actual IST time. The three scheduled opportunities stay the same.

Only successful automation posts, including priority picks, enter the three-topic history. The runner creates a separate `QC feed history` worksheet automatically. If that tab is unavailable, empty or unfamiliar, it tries the optional Mem0 topic backup, then relies on current-run successes. The main form and token still come from Sheets. A failed publication still uses one attempt. A blank row behind a processed row may require a manual priority flag to be picked up again. Verify that the post is absent before retrying.

The [decision log](docs/decisions.md) records exact rules, sources and checks. Set `ENABLE_FEED_DIVERSITY=false` locally or the corresponding Actions repository variable to restore base ranking.

### Optional captions

The existing safety call can suggest one line in the writer’s language. The [caption guide](src/captions.py) asks for a specific observation and defaults to silence when the ending already works or the writer is vulnerable. The ranking model sees only the original submissions and their temporary IDs.

For example, a student who finds their missing cycle outside another lecture hall might get “Cycle ki bhi class thi kya?” A student who still carries a spare pen for a friend who graduated can let that last detail speak for itself.

The runner drops lines over 14 words or 100 characters, hashtags, admin labels, copied passages and common engagement prompts. It skips a caption already used on another successful post in the same run. An approved confession can still go out without a caption. Only the Reel or the carousel parent gets the line. The original confession stays on the media.

### Presentation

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

Sentence 1 appears first, sentence 2 joins it, and the ending from sentence 3 onward appears last. [Timing](src/reel_timing.py) can extend the suggested duration for readability. Only the source text is drawn. A missing hint leaves the confession on one card. Multi-card confessions always use a complete carousel. Anything requiring more than 20 cards stays pending for review.

### Checking quality

Run offline tests with `PYTHONPATH=src uv run --frozen python -m unittest discover -s tests -v`. They simulate the model, Sheets and Instagram.

The live check below prints the suggested caption or a blank marker for each approved synthetic example. Read each against its submission. A good line adds something that would make little sense on a different post.

For an optional live check with an exported `NVIDIA_API_KEY`, run `PYTHONPATH=src uv run --frozen python tests/check_model.py`. This uses six synthetic moderation requests and two scoring requests in opposite orders. It has no publishing path. Check for shifts in the same story's English and Hindi ratings and changes when the order reverses. [Model judges can favor position and length](https://arxiv.org/abs/2306.05685), and Hindi is absent from [Nemotron's listed supported languages](https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b/modelcard).

The moderation service receives the original text, including submissions that may be rejected. Verify the provider agreement before using real data. [NVIDIA's trial terms](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf) restrict production use and sensitive or personal inputs.

To evaluate reach, compare posts at the same age and match format and time slot. Compare median sends per 1,000 accounts reached and non-follower reach before and after the change. If only total shares are available, label them as a proxy. Check Reel watch time alongside sends. Exclude manual picks and avoid changing the format during the comparison.

## File Documentation

### 1. `GeminiProcessor` (gemini_processor.py)
The class retains its historical name and uses NVIDIA's API for moderation and scoring.

**Key Methods**:
- `__init__()` initializes the NVIDIA client
- `rank_confessions(confessions)` validates and orders scores for approved submissions
- `rank_eligible(confessions)` pairs each approved submission with its positive score for the feed selector
- `select_top_confessions(confessions, max_count=4)` returns the highest scoring eligible submissions in base order
- `moderate_and_shortlist_confession(confession_text)` moderates content for safety

**Usage**:
```python
processor = GeminiProcessor()
result = processor.moderate_and_shortlist_confession("Some confession text")
```

### 2. `GoogleFormReader` (google_form_reader.py)
**Purpose**: Manages all Google Sheets operations and Instagram token management.

**Key Methods**:
- `__init__(sheet_url, credentials_path)`: Initializes with sheet URL and credentials
- `get_latest_confessions_from_sheet()`: Fetches new confessions
- `mark_confession_as_processed(row, status, clear_manual_post=False)`: Marks confessions as processed and can clear the manual override cell
- `get_count()` and `increment_count()` read and update the confession count
- `get_instagram_access_token()`: Retrieves Instagram token
- `set_instagram_access_token(token)`: Updates Instagram token

**Sheet note**:
- Add a `Post` column after `Status` to enable manual priority. Writing `1` there skips ranking only. All posts require moderation and share the same one-to-two-post limit.
- After a successful post, the automation clears the `Post` cell and writes `1` to the `Status` column.

**Usage**:
```python
reader = GoogleFormReader(sheet_url, credentials_path)
confessions = reader.get_latest_confessions_from_sheet()
```

### 3. `InstagramPoster` (insta_poster.py)
**Purpose**: Handles all Instagram posting operations and image uploads.

**Key Methods**:
- `__init__()`: Initializes with Instagram configuration
- `schedule_instagram_post(confession)` checks moderation approval before rendering
- `upload_images_to_cloudinary(image_paths, row_num)`: Uploads images
- `refresh_instagram_access_token()`: Refreshes access token

**Usage**:
```python
poster = InstagramPoster()
success = poster.schedule_instagram_post(approved_confession)
```

### 4. `ConfessionImageGenerator` (confession_image_generator.py)
**Purpose**: Generates confession images for Instagram posts.

**Key Methods**:
- `generate_confession_images()` creates images
- `split_text_into_slides()` splits long text into slides
- `create_slide_image(...)`: Creates individual slide images

### 5. `ConfessionAutomation` (main.py)
**Purpose**: Main orchestrator class that coordinates all components.

**Key Methods**:
- `__init__()`: Initializes all configuration
- `process_confessions()`: Main workflow method
- `setup_components()`: Initializes all component classes
- `moderate_confessions(confessions)`: Processes moderation
- `schedule_posts(manual, ranked)` checks all approvals, selects each attempt and returns separate sets of attempted and successful rows

**Usage**:
```python
automation = ConfessionAutomation()
automation.process_confessions()
```
