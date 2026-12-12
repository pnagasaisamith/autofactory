"""Instagram publishing adapter (official Graph API only: no scraping, no password sharing, no fake engagement).

Rules checked against Meta's documentation on 2026-10-28 (developers.facebook.com/docs/instagram-platform/content-publishing):
  * the account must be an Instagram professional (Business or Creator) account;
  * permissions: instagram_content_publish (+ instagram_basic) via Facebook Login, or instagram_business_content_publish
    via Instagram Login; a Page that requires Page Publishing Authorization blocks publishing until it is completed;
  * a Reel is created with POST /<ig-id>/media (media_type=REELS, video_url=...). The video_url MUST be publicly reachable
    at that moment, because Meta fetches it. Resumable upload exists only for Facebook-Login-for-Business apps;
  * then GET /<container>?fields=status_code until FINISHED, then POST /<ig-id>/media_publish (creation_id);
  * limit about 100 API-published posts per rolling 24 h (the docs also mention 50 for carousels; check
    GET /<ig-id>/content_publishing_limit before publishing). Containers expire after 24 h.
  * is_ai_generated=true discloses AI use; this adapter always sets it because the voice is synthetic.
Required config: FACTORY_IG_TOKEN, FACTORY_IG_USER_ID, FACTORY_PUBLIC_MEDIA_BASE_URL (where the owner hosts rendered
videos; the factory has no hosting, so without it publishing is BLOCKED and the item stays READY_TO_PUBLISH).
Cost: the API is free; hosting for the video is the owner's. Testing: MOCK GRAPH API ONLY. NEVER RUN AGAINST INSTAGRAM.
Duplicate protection: the Graph API has no idempotency key. The container id and media id are saved the moment they
exist, and before media_publish the recent media list is checked for the same caption.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ..agents import BlockedError, PermanentError
from ..config import Settings


class InstagramPublisher:
    name = "instagram"

    def __init__(self, settings: Settings, sleep=time.sleep):
        self.s = settings
        self._sleep = sleep

    def blockers(self, item: dict) -> list[str]:
        out = []
        if not self.s.instagram_token:
            out.append("no Instagram access token (FACTORY_IG_TOKEN)")
        if not self.s.instagram_user_id:
            out.append("no Instagram account id (FACTORY_IG_USER_ID); a Business or Creator account is required")
        if not self.s.public_media_base_url:
            out.append("no public URL for the video (FACTORY_PUBLIC_MEDIA_BASE_URL): Instagram fetches the file, so it must be hosted publicly")
        return out

    def video_url(self, item: dict) -> str:
        return self.s.public_media_base_url.rstrip("/") + "/" + Path(item["media_path"]).name.replace("reel.mp4", f"{item['id']}.mp4")

    def _call(self, method: str, path: str, params: dict | None = None) -> dict:
        params = dict(params or {})
        url = self.s.instagram_graph_url.rstrip("/") + path
        data = None
        if method == "POST":
            data = urllib.parse.urlencode({**params, "access_token": self.s.instagram_token}).encode()  # token in the body, not the URL
        else:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, data=data, method=method, headers={"Authorization": f"Bearer {self.s.instagram_token}"} if method == "GET" else {})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read() or b"{}").get("error", {})
            except ValueError:
                err = {}
            msg = str(err.get("message", ""))[:200]
            if e.code in (401, 403) or err.get("code") in (190, 10, 200):
                raise BlockedError(f"Instagram rejected the credential or permission ({e.code}): {msg}") from None
            if e.code == 400:
                raise PermanentError(f"Instagram rejected the request: {msg}") from None
            raise RuntimeError(f"Instagram API {e.code}") from None  # 5xx / rate limit: retry later

    def quota_ok(self) -> bool:
        d = self._call("GET", f"/{self.s.instagram_user_id}/content_publishing_limit", {"fields": "quota_usage,config"})
        row = (d.get("data") or [{}])[0]
        total = (row.get("config") or {}).get("quota_total", 100)
        return int(row.get("quota_usage", 0)) < int(total)

    def create_container(self, item: dict, caption: str) -> str:
        r = self._call("POST", f"/{self.s.instagram_user_id}/media", {
            "media_type": "REELS", "video_url": self.video_url(item), "caption": caption, "is_ai_generated": "true"})
        return r["id"]

    def wait_finished(self, container: str, polls: int = 5, interval: float | None = None) -> None:
        interval = self.s.instagram_poll_interval if interval is None else interval
        for _ in range(polls):
            st = self._call("GET", f"/{container}", {"fields": "status_code"}).get("status_code")
            if st == "FINISHED":
                return
            if st in ("ERROR", "EXPIRED"):
                raise PermanentError(f"Instagram could not process the video (status {st})")
            self._sleep(interval)
        raise RuntimeError("Instagram is still processing the video; will retry")

    def already_posted(self, caption: str) -> dict | None:
        d = self._call("GET", f"/{self.s.instagram_user_id}/media", {"fields": "id,caption,permalink", "limit": "10"})
        return next((m for m in d.get("data", []) if m.get("caption") == caption), None)

    def publish_container(self, container: str) -> str:
        return self._call("POST", f"/{self.s.instagram_user_id}/media_publish", {"creation_id": container})["id"]

    def permalink(self, media_id: str) -> str | None:
        return self._call("GET", f"/{media_id}", {"fields": "permalink"}).get("permalink")

    def insights(self, media_id: str, metrics: list[str]) -> dict[str, float | None]:
        """Per-metric: a number if the API returned it, None if it is unavailable. Never invents a value."""
        out: dict[str, float | None] = {}
        for m in metrics:
            try:
                d = self._call("GET", f"/{media_id}/insights", {"metric": m})
                out[m] = float(d["data"][0]["values"][0]["value"])
            except (KeyError, IndexError, PermanentError, RuntimeError, ValueError):
                out[m] = None
        return out
