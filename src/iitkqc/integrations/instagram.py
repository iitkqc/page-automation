import json
import os
import random
import time
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

from iitkqc.editorial.captions import clean_caption
from iitkqc.integrations.uploads import CloudinaryUploads
from iitkqc.media.encoder import create_reel
from iitkqc.media.renderer import (
    MAX_CAROUSEL_ITEMS,
    MAX_SUMMARY_STORY_CHARS,
    ConfessionImageGenerator,
    MediaReviewRequired,
)
from iitkqc.media.timing import MAX_REEL_CHARS, reel_beats
from iitkqc.models import Confession

INSTAGRAM_API_BASE = "https://graph.instagram.com/v21.0"
IG_AUDIO_API_BASE = "https://graph.facebook.com/v22.0"
TRENDING_MUSIC_POOL_SIZE = 5
REEL_ORIGINAL_AUDIO_VOLUME = 1
MAX_CONFESSION_STORY_SHARES_PER_RUN = 1
REQUEST_TIMEOUT = 30


def _body(response: requests.Response) -> dict:
    payload = response.json()
    return payload if isinstance(payload, dict) else {}


def _string(payload: dict, key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) and value.strip() else ""


class InstagramPoster:
    def __init__(self):
        self.instagram_page_id = os.getenv("INSTAGRAM_PAGE_ID")
        self.access_token = ""
        self.confession_story_shares_posted = 0
        self.uploads = CloudinaryUploads()
        self.publication_uncertain = False
        self.last_feed_media_id = ""

    def recent_feed_times(self) -> list[datetime]:
        """Read confirmed publication times for cadence without changing publisher state."""
        if not self.access_token:
            raise RuntimeError("Instagram feed history requires an access token.")
        try:
            response = requests.get(
                f"{INSTAGRAM_API_BASE}/me/media",
                params={"fields": "timestamp,media_product_type", "limit": 12},
                headers={"Authorization": f"Bearer {self.access_token}"},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = _body(response)
            media = payload.get("data")
            if "error" in payload or not isinstance(media, list):
                raise ValueError("Invalid media response")
            timestamps = []
            for item in media:
                product = _string(item, "media_product_type") if isinstance(item, dict) else ""
                if not product:
                    raise ValueError("Missing media product type")
                if product in {"STORY", "STORIES"}:
                    continue
                published_at = datetime.fromisoformat(_string(item, "timestamp"))
                if published_at.utcoffset() is None:
                    raise ValueError("Missing media timestamp offset")
                timestamps.append(published_at)
            return timestamps
        except (requests.RequestException, ValueError):
            raise RuntimeError("Instagram feed history is unavailable or invalid.") from None

    @staticmethod
    def should_retry_publish(response: requests.Response | None) -> bool:
        if response is None:
            return False
        status = response.status_code
        if not isinstance(status, int) or not 400 <= status < 500 or status == 408:
            return False
        try:
            error = _body(response).get("error")
        except ValueError:
            return False
        if not isinstance(error, dict):
            return False
        message = " ".join(
            _string(error, key) for key in ("message", "error_user_title", "error_user_msg")
        ).lower()
        return (
            error.get("code") == 9007
            or "not ready for publishing" in message
            or "media id is not available" in message
        )

    def _post(self, endpoint: str, *, retry_delays: list[int] | None = None, **payload) -> str:
        if not self.instagram_page_id or not self.access_token:
            print("Instagram credentials missing.")
            return ""
        for delay in [0, *(retry_delays or [])]:
            if delay:
                time.sleep(delay)
            publishing = endpoint.endswith("/media_publish")
            if publishing:
                self.publication_uncertain = True
            try:
                response = requests.post(
                    f"{INSTAGRAM_API_BASE}/{endpoint}",
                    headers={"Authorization": f"Bearer {self.access_token}"},
                    timeout=REQUEST_TIMEOUT,
                    **payload,
                )
                response.raise_for_status()
                result = _string(_body(response), "id")
                if publishing and result:
                    self.publication_uncertain = False
                return result
            except (requests.RequestException, ValueError) as exc:
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", "n/a")
                if publishing and isinstance(status, int) and 400 <= status < 500 and status != 408:
                    self.publication_uncertain = False
                print(f"Instagram request failed (HTTP {status}).")
                if not retry_delays or not self.should_retry_publish(response):
                    break
        return ""

    def create_instagram_carousel(self, image_urls: list[str], caption: str | None = None) -> str:
        if not 2 <= len(image_urls) <= MAX_CAROUSEL_ITEMS or not all(image_urls):
            return ""

        children = []
        for url in image_urls:
            child = self._post("me/media", data={"image_url": url, "is_carousel_item": "true"})
            if not child:
                return ""
            children.append(child)
        data = {"media_type": "CAROUSEL", "children": ",".join(children)}
        if line := clean_caption(caption):
            data["caption"] = line
        return self._post("me/media", data=data)

    def pick_trending_music(self) -> str:
        if not self.instagram_page_id or not self.access_token:
            return ""
        try:
            response = requests.get(
                f"{IG_AUDIO_API_BASE}/ig_audio",
                params={"audio_type": "music", "user_id": self.instagram_page_id},
                headers={"Authorization": f"Bearer {self.access_token}"},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            audio = _body(response).get("audio")
        except (requests.RequestException, ValueError):
            print("Trending music unavailable. Using the original audio.")
            return ""
        if not isinstance(audio, list):
            return ""
        tracks = [
            str(track["audio_id"])
            for track in audio
            if isinstance(track, dict) and track.get("audio_id")
        ]
        return random.choice(tracks[:TRENDING_MUSIC_POOL_SIZE]) if tracks else ""

    def create_instagram_reel(
        self, video_url: str, caption: str | None = None, *, audio_id: str = ""
    ) -> str:
        endpoint = f"{self.instagram_page_id}/media"
        data = {"media_type": "REELS", "video_url": video_url}
        if line := clean_caption(caption):
            data["caption"] = line
        if audio_id:
            audio = json.dumps(
                {
                    "audio_id": audio_id,
                    "audio_volume": 100,
                    "video_volume": REEL_ORIGINAL_AUDIO_VOLUME,
                }
            )
            container = self._post(endpoint, json={**data, "audio_configuration": audio})
            if container:
                return container
            print("Retrying Reel with original audio.")
        return self._post(endpoint, json=data)

    def create_instagram_story(self, image_url: str) -> str:
        return self._post(
            f"{self.instagram_page_id}/media",
            json={"image_url": image_url, "media_type": "STORIES"},
        )

    def publish_instagram_post(
        self, media_container_id: str, retry_delays: list[int] | None = None
    ) -> str:
        if not media_container_id:
            return ""
        return self._post(
            f"{self.instagram_page_id}/media_publish",
            data={"creation_id": media_container_id},
            retry_delays=retry_delays,
        )

    def refresh_instagram_access_token(self) -> str:
        if not self.access_token:
            return ""
        try:
            response = requests.get(
                f"{INSTAGRAM_API_BASE}/refresh_access_token",
                params={"grant_type": "ig_refresh_token", "access_token": self.access_token},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            token = _string(_body(response), "access_token")
        except (requests.RequestException, ValueError):
            print("Instagram token refresh failed.")
            return ""
        if token:
            self.access_token = token
        return token

    def _publish_after_wait(self, container: str, delay: int, retries: list[int]) -> str:
        if not container:
            return ""
        time.sleep(delay)
        return self.publish_instagram_post(container, retry_delays=retries)

    def _share_story(self, generator: ConfessionImageGenerator, text: str, **layout) -> bool:
        path = ""
        try:
            path = generator.create_story_image(text, **layout)
            if not path:
                return False
            url = self.uploads.upload(path)
            if not url:
                return False
            return bool(self._publish_after_wait(self.create_instagram_story(url), 10, [5, 10, 15]))
        except Exception as exc:
            print(f"Story share failed ({type(exc).__name__}).")
            return False
        finally:
            if path:
                with suppress(OSError):
                    Path(path).unlink()

    def share_confession_to_story(
        self,
        confession: Confession,
        generator: ConfessionImageGenerator,
    ) -> None:
        if not confession.moderation_passed or not confession.story_share_candidate:
            return
        if self.confession_story_shares_posted >= MAX_CONFESSION_STORY_SHARES_PER_RUN:
            return
        if self._share_story(
            generator,
            confession.text,
            max_chars=MAX_REEL_CHARS,
        ):
            self.confession_story_shares_posted += 1

    def share_text_story(self, story_text: str) -> bool:
        if not story_text or not story_text.strip() or len(story_text) > MAX_SUMMARY_STORY_CHARS:
            return False
        with TemporaryDirectory(prefix="qc-story-", ignore_cleanup_errors=True) as folder:
            generator = ConfessionImageGenerator(Confession("", 0, story_text), output_dir=folder)
            return self._share_story(
                generator,
                story_text,
                footer_text="",
                max_chars=MAX_SUMMARY_STORY_CHARS,
                start_size=52,
                min_size=28,
                text_top=250,
                bottom_padding=120,
            )

    def publish_confession(self, confession: Confession) -> bool:
        """Publish the feed and retain its confirmed ID in ``last_feed_media_id``."""
        self.last_feed_media_id = ""
        self.publication_uncertain = False
        if confession.moderation_passed is not True:
            print("Skipping post without moderation approval.")
            return False
        with TemporaryDirectory(prefix="qc-feed-", ignore_cleanup_errors=True) as folder:
            generator = ConfessionImageGenerator(confession, output_dir=folder)
            slides = generator.split_text_into_slides()
            if not slides or len(slides) > MAX_CAROUSEL_ITEMS:
                print(f"Needs {len(slides)} cards. Holding the entire confession for review.")
                raise MediaReviewRequired("Confession exceeds the carousel limit")

            if len(slides) > 1:
                paths = generator.generate_confession_images(slides)
                if len(paths) != len(slides):
                    return False
                urls = self.uploads.carousel(paths)
                if len(urls) != len(slides) or not all(urls):
                    return False
                container = self.create_instagram_carousel(urls, confession.caption)
                self.last_feed_media_id = self._publish_after_wait(container, 20, [10, 15, 20])
                return bool(self.last_feed_media_id)

            beats = reel_beats(confession.text, confession.presentation)
            directory = Path(folder)
            cards = generator.create_reel_cards(beats, directory)
            video = directory / "reel.mp4"
            create_reel(cards, beats, video)
            url = self.uploads.upload(str(video), video=True)
            if not url:
                return False
            container = self.create_instagram_reel(
                url, confession.caption, audio_id=self.pick_trending_music()
            )
            self.last_feed_media_id = self._publish_after_wait(container, 30, [15, 20, 30, 45])
            if not self.last_feed_media_id:
                return False
            try:
                if len(beats) == 1 and len(confession.text) <= MAX_REEL_CHARS:
                    self.share_confession_to_story(confession, generator)
            except Exception as exc:
                print(f"Story share failed ({type(exc).__name__}).")
            finally:
                self.publication_uncertain = False
            return True
