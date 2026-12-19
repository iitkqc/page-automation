"""Temporary public media for one publishing run."""

import os
from uuid import uuid4

import cloudinary.api
import cloudinary.uploader


class CloudinaryUploads:
    def __init__(self):
        self._credentials = {
            "cloud_name": os.getenv("CLOUDINARY_CLOUD_NAME"),
            "api_key": os.getenv("CLOUDINARY_API_KEY"),
            "api_secret": os.getenv("CLOUDINARY_API_SECRET"),
        }
        self._asset_ids: list[str] = []

    def upload(self, path: str, *, video: bool = False) -> str:
        try:
            result = cloudinary.uploader.upload(
                path,
                public_id=f"confessions/{uuid4().hex}",
                overwrite=False,
                resource_type="video" if video else "image",
                timeout=60,
                **self._credentials,
            )
            asset_id = result.get("asset_id")
            if not isinstance(asset_id, str) or not asset_id.strip() or result.get("existing"):
                print("Cloudinary did not confirm a new upload.")
                return ""
            self._asset_ids.append(asset_id)
            url = result.get("secure_url")
            return url if isinstance(url, str) and url.strip() else ""
        except Exception as exc:
            print(f"Cloudinary upload failed ({type(exc).__name__}).")
            return ""

    def carousel(self, paths: list[str]) -> list[str]:
        urls = []
        for path in paths:
            url = self.upload(path)
            if not url:
                return []
            urls.append(url)
        return urls

    def cleanup(self) -> None:
        if not self._asset_ids:
            return
        try:
            cloudinary.api.delete_resources_by_asset_ids(
                self._asset_ids, invalidate=True, timeout=30, **self._credentials
            )
            self._asset_ids = []
        except Exception as exc:
            print(f"Cloudinary cleanup failed ({type(exc).__name__}).")
