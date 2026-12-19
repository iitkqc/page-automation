"""Optional Mem0 backup of the latest QC topics. Never store a confession."""

from uuid import UUID

import requests

from content_taxonomy import IITK_CONTENT_CATEGORIES
from feed_diversity import HISTORY_SIZE

BASE = "https://api.mem0.ai"
SCOPE = "iitkqc-feed-v1"
PREFIX = "IITK QC feed topics, newest first: "


def _valid(topics: list[str]) -> bool:
    return 1 <= len(topics) <= HISTORY_SIZE and all(t in IITK_CONTENT_CATEGORIES for t in topics)


class FeedMemory:
    """One scoped read and at most one write per run. Any failure stops remote access."""

    def __init__(self, key: str | None):
        self._key = key
        self._topics: list[str] | None = None
        self._record_id: UUID | None = None

    def _request(self, method: str, path: str, payload: dict) -> requests.Response:
        response = requests.request(
            method,
            BASE + path,
            json=payload,
            headers={"Authorization": f"Token {self._key}"},
            timeout=(2, 3),
            allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            raise ValueError("Mem0 unavailable")
        return response

    def load(self) -> list[str]:
        if not self._key:
            return []
        if self._topics is not None:
            return self._topics
        try:
            page = self._request(
                "POST", "/v3/memories/?page_size=2", {"filters": {"user_id": SCOPE}}
            ).json()
            if page["count"] == 0 and page["results"] == []:
                self._topics = []
                return []
            if page["count"] != 1:
                raise ValueError("Ambiguous snapshot")
            [record] = page["results"]
            text = record["memory"]
            topics = text.removeprefix(PREFIX).split(", ")
            if record["user_id"] != SCOPE or not text.startswith(PREFIX) or not _valid(topics):
                raise ValueError("Unrecognized snapshot")
            self._record_id = UUID(record["id"])
            self._topics = topics
            return topics
        except Exception:  # noqa: BLE001 - memory is optional, never log the key or response
            self._key = None
            print("Mem0 read unavailable. Continuing without remote memory for this run.")
            return []

    def save(self, recent: list[str]) -> None:
        if not self._key or not _valid(recent):
            return
        previous = self.load()
        if not self._key or recent == previous:
            return
        text = PREFIX + ", ".join(recent)
        try:
            if self._record_id:
                self._request("PUT", f"/v1/memories/{self._record_id}/", {"text": text})
            else:
                self._request(
                    "POST",
                    "/v3/memories/add/",
                    {
                        "user_id": SCOPE,
                        "infer": False,
                        "messages": [{"role": "user", "content": text}],
                    },
                )
        except Exception:  # noqa: BLE001 - publication already succeeded
            self._key = None
            print("Mem0 backup unavailable. Publication status is unchanged.")
