"""Discogs API client (HANDOFF.md §4, §6.6).

Load-bearing facts, baked in rather than configurable:

- The rate limit (60/min authenticated, 25/min not) is counted per *source IP* over a
  moving 60 s window. One server fronts every user, so the limiter is one object
  shared by every client instance, never per user.
- `X-Discogs-Ratelimit`, `-Used` and `-Remaining` are honoured on every response, and a
  429 is retried with exponential backoff and jitter.
- A unique `User-Agent` goes on every request.
- Users authenticate with OAuth 1.0a; the app holds the consumer key/secret.

Paths were verified against reference clients, not the official reference, which was
unreachable when this was written (docs/DECISIONS.md lists which and how). Where the
two disagree, the official documentation wins.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from authlib.integrations.httpx_client import AsyncOAuth1Client, OAuth1Auth

from ..config import Settings

BASE_URL = "https://api.discogs.com"
AUTHORIZE_URL = "https://www.discogs.com/oauth/authorize"
PER_PAGE_MAX = 100
FOLDER_ALL = 0
FOLDER_UNCATEGORIZED = 1

Sleep = Callable[[float], Awaitable[None]]


class DiscogsError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


class RateLimited(DiscogsError):
    """Still 429 after every retry."""


@dataclass(frozen=True)
class RateLimit:
    limit: int | None
    used: int | None
    remaining: int | None

    @classmethod
    def from_headers(cls, headers: Mapping[str, str]) -> RateLimit:
        def read(name: str) -> int | None:
            value = headers.get(name)
            try:
                return int(value) if value is not None else None
            except ValueError:
                return None

        return cls(
            read("X-Discogs-Ratelimit"),
            read("X-Discogs-Ratelimit-Used"),
            read("X-Discogs-Ratelimit-Remaining"),
        )


class RateLimiter:
    """Paces every request leaving this process towards Discogs.

    A token bucket refilled at the per-minute rate approximates Discogs' moving
    window; what the server reports in its headers overrides the local estimate,
    and when the window is nearly spent the limiter holds until slots free up.
    `clock` and `sleep` are injectable so tests do not wait.
    """

    def __init__(
        self,
        per_minute: int = 60,
        reserve: int = 2,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ):
        self.capacity = per_minute
        self.reserve = reserve
        self.tokens = float(per_minute)
        self._clock = clock
        self._sleep = sleep
        self._updated = clock()
        self._hold_until = 0.0
        self._lock = asyncio.Lock()
        self.waited_s = 0.0  # total time spent waiting, for observability

    @property
    def rate(self) -> float:
        return self.capacity / 60.0

    def _refill(self, now: float) -> None:
        self.tokens = min(float(self.capacity), self.tokens + (now - self._updated) * self.rate)
        self._updated = now

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self._clock()
                self._refill(now)
                wait = max(self._hold_until - now, 0.0)
                if self.tokens >= 1.0 and wait <= 0.0:
                    self.tokens -= 1.0
                    return
                if self.tokens < 1.0:
                    wait = max(wait, (1.0 - self.tokens) / self.rate)
                self.waited_s += wait
                await self._sleep(wait)

    def observe(self, rl: RateLimit) -> None:
        """Fold what Discogs reported into the local state."""
        if rl.limit:
            self.capacity = rl.limit
        if rl.remaining is not None:
            self.tokens = min(self.tokens, float(rl.remaining))
            if rl.remaining <= self.reserve:
                slots_needed = self.reserve - rl.remaining + 1
                self.hold(slots_needed / self.rate)

    def hold(self, seconds: float) -> None:
        self._hold_until = max(self._hold_until, self._clock() + seconds)


class OAuth1HeaderAuth(OAuth1Auth):
    """authlib's OAuth1Auth, but the request body survives.

    authlib's httpx integration rebuilds the request from what its signer returns, and
    for anything but form-encoded content that is an empty body, so a JSON POST would
    reach Discogs with Content-Length 0. Per RFC 5849 a JSON body is not part of the
    signature anyway, so sign the URL and method alone and send the original request.
    """

    def auth_flow(self, request: httpx.Request):
        content_type = request.headers.get("Content-Type", "")
        body = request.content if "application/x-www-form-urlencoded" in content_type else None
        _, headers, _ = self.prepare(request.method, str(request.url), request.headers, body)
        request.headers["Authorization"] = headers["Authorization"]
        yield request


class DiscogsClient:
    """One HTTP client and one limiter for the whole process; `for_user` adds a user's tokens."""

    def __init__(
        self,
        user_agent: str,
        *,
        consumer_key: str | None = None,
        consumer_secret: str | None = None,
        token: str | None = None,
        token_secret: str | None = None,
        base_url: str = BASE_URL,
        limiter: RateLimiter | None = None,
        http: httpx.AsyncClient | None = None,
        max_attempts: int = 5,
        sleep: Sleep = asyncio.sleep,
        timeout_s: float = 30.0,
    ):
        if not user_agent or not user_agent.strip():
            raise ValueError("Discogs requires a unique User-Agent on every request")
        if (token is None) != (token_secret is None):
            raise ValueError("token and token_secret go together")
        if token and not (consumer_key and consumer_secret):
            raise ValueError("a user token needs the app's consumer key and secret")
        self.user_agent = user_agent
        self.consumer_key = consumer_key
        self.consumer_secret = consumer_secret
        self.token = token
        self.token_secret = token_secret
        self.base_url = base_url.rstrip("/")
        self.limiter = limiter or RateLimiter(60 if (consumer_key or token) else 25)
        self.http = http or httpx.AsyncClient(timeout=timeout_s)
        self.max_attempts = max_attempts
        self._sleep = sleep
        self.last_rate_limit: RateLimit | None = None

    def for_user(self, token: str, token_secret: str) -> DiscogsClient:
        """A client acting as one user, sharing this client's connection pool and limiter."""
        return DiscogsClient(
            self.user_agent,
            consumer_key=self.consumer_key,
            consumer_secret=self.consumer_secret,
            token=token,
            token_secret=token_secret,
            base_url=self.base_url,
            limiter=self.limiter,
            http=self.http,
            max_attempts=self.max_attempts,
            sleep=self._sleep,
        )

    @property
    def authenticated(self) -> bool:
        return bool(self.token or self.consumer_key)

    def _auth(self) -> tuple[httpx.Auth | None, dict[str, str]]:
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        if self.token:
            auth = OAuth1HeaderAuth(
                self.consumer_key,
                self.consumer_secret,
                token=self.token,
                token_secret=self.token_secret,
                signature_method="HMAC-SHA1",
            )
            return auth, headers
        if self.consumer_key:
            headers["Authorization"] = (
                f"Discogs key={self.consumer_key}, secret={self.consumer_secret}"
            )
        return None, headers

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        """One API call with pacing, header bookkeeping and 429 retries. Returns parsed JSON."""
        auth, headers = self._auth()
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        url = f"{self.base_url}{path}"
        for attempt in range(self.max_attempts):
            await self.limiter.acquire()
            response = await self.http.request(
                method, url, params=clean_params, json=json, headers=headers, auth=auth
            )
            self.last_rate_limit = RateLimit.from_headers(response.headers)
            self.limiter.observe(self.last_rate_limit)
            if response.status_code == 429:
                delay = _retry_delay(response.headers.get("Retry-After"), attempt)
                self.limiter.hold(delay)
                await self._sleep(delay)
                continue
            if response.status_code >= 400:
                raise DiscogsError(response.status_code, _error_message(response))
            if response.status_code == 204 or not response.content:
                return None
            return response.json()
        raise RateLimited(429, f"still rate limited after {self.max_attempts} attempts")

    async def paginate(
        self, path: str, key: str, params: Mapping[str, Any] | None = None
    ) -> AsyncIterator[dict]:
        """Walk every page of a list endpoint. ~10 requests per 500 collection items."""
        page = 1
        while True:
            data = await self.request(
                "GET", path, params={**(params or {}), "page": page, "per_page": PER_PAGE_MAX}
            )
            for item in data.get(key, []):
                yield item
            if page >= int(data.get("pagination", {}).get("pages", 1)):
                return
            page += 1

    # --- database -------------------------------------------------------------

    async def search(self, **filters: Any) -> dict:
        """GET /database/search. Filters: q, catno, label, barcode, artist, release_title,
        track, format, year, country, type (default release), page, per_page."""
        filters.setdefault("type", "release")
        return await self.request("GET", "/database/search", params=filters)

    async def release(self, release_id: int) -> dict:
        return await self.request("GET", f"/releases/{release_id}")

    # --- OAuth 1.0a -----------------------------------------------------------

    def _oauth_client(self, **kwargs: Any) -> AsyncOAuth1Client:
        if not (self.consumer_key and self.consumer_secret):
            raise ValueError("OAuth needs the app's consumer key and secret")
        return AsyncOAuth1Client(
            self.consumer_key,
            self.consumer_secret,
            headers={"User-Agent": self.user_agent},
            transport=self._transport(),
            **kwargs,
        )

    def _transport(self) -> httpx.AsyncBaseTransport | None:
        # The OAuth dance uses authlib's own client; give it the same transport as ours
        # so a fake server in tests (ASGITransport) sees those requests too.
        return getattr(self.http, "_transport", None)

    async def request_token(self, callback_url: str) -> tuple[str, str]:
        """Step 1: a temporary token; send the user to authorize_url(token) next."""
        async with self._oauth_client(redirect_uri=callback_url) as oauth:
            await self.limiter.acquire()
            tok = await oauth.fetch_request_token(f"{self.base_url}/oauth/request_token")
        return tok["oauth_token"], tok["oauth_token_secret"]

    @staticmethod
    def authorize_url(request_token: str) -> str:
        return f"{AUTHORIZE_URL}?oauth_token={request_token}"

    async def access_token(
        self, request_token: str, request_secret: str, verifier: str
    ) -> tuple[str, str]:
        """Step 3: swap the verifier from the callback for the user's long-lived tokens."""
        async with self._oauth_client(
            token=request_token, token_secret=request_secret, verifier=verifier
        ) as oauth:
            await self.limiter.acquire()
            tok = await oauth.fetch_access_token(f"{self.base_url}/oauth/access_token")
        return tok["oauth_token"], tok["oauth_token_secret"]

    async def identity(self) -> dict:
        """Who the user tokens belong to: {"id", "username", "resource_url", "consumer_name"}."""
        return await self.request("GET", "/oauth/identity")

    # --- collection -----------------------------------------------------------

    async def folders(self, username: str) -> list[dict]:
        data = await self.request("GET", f"/users/{username}/collection/folders")
        return data["folders"]

    def collection_items(self, username: str, folder_id: int = FOLDER_ALL) -> AsyncIterator[dict]:
        """Every instance in a folder (0 = all). Items carry instance_id, folder_id,
        rating, notes, date_added and basic_information."""
        return self.paginate(
            f"/users/{username}/collection/folders/{folder_id}/releases", "releases"
        )

    async def release_instances(self, username: str, release_id: int) -> list[dict]:
        """Every instance of one release in the user's collection (a release can be held
        several times; the instance, not the release, is the sync key)."""
        items = []
        async for item in self.paginate(
            f"/users/{username}/collection/releases/{release_id}", "releases"
        ):
            items.append(item)
        return items

    async def add_to_folder(self, username: str, folder_id: int, release_id: int) -> int:
        """Returns the new instance_id."""
        data = await self.request(
            "POST", f"/users/{username}/collection/folders/{folder_id}/releases/{release_id}"
        )
        return int(data["instance_id"])

    async def update_instance(
        self,
        username: str,
        folder_id: int,
        release_id: int,
        instance_id: int,
        *,
        rating: int | None = None,
        move_to_folder_id: int | None = None,
    ) -> None:
        body: dict[str, Any] = {}
        if rating is not None:
            body["rating"] = rating
        if move_to_folder_id is not None:
            body["folder_id"] = move_to_folder_id
        if not body:
            return
        await self.request(
            "POST",
            f"/users/{username}/collection/folders/{folder_id}/releases/{release_id}"
            f"/instances/{instance_id}",
            json=body,
        )

    async def remove_instance(
        self, username: str, folder_id: int, release_id: int, instance_id: int
    ) -> None:
        await self.request(
            "DELETE",
            f"/users/{username}/collection/folders/{folder_id}/releases/{release_id}"
            f"/instances/{instance_id}",
        )

    async def collection_fields(self, username: str) -> list[dict]:
        """The user's custom collection fields: {"id", "name", "type", "options"?, ...}."""
        data = await self.request("GET", f"/users/{username}/collection/fields")
        return data["fields"]

    async def set_instance_field(
        self,
        username: str,
        folder_id: int,
        release_id: int,
        instance_id: int,
        field_id: int,
        value: str,
    ) -> None:
        # Body key `value` is from the official docs as remembered; confirm in phase 3.
        await self.request(
            "POST",
            f"/users/{username}/collection/folders/{folder_id}/releases/{release_id}"
            f"/instances/{instance_id}/fields/{field_id}",
            json={"value": value},
        )

    # --- wantlist -------------------------------------------------------------

    def wants(self, username: str) -> AsyncIterator[dict]:
        return self.paginate(f"/users/{username}/wants", "wants")

    async def add_want(
        self, username: str, release_id: int, *, notes: str | None = None, rating: int | None = None
    ) -> dict:
        body = {k: v for k, v in {"notes": notes, "rating": rating}.items() if v is not None}
        return await self.request("PUT", f"/users/{username}/wants/{release_id}", json=body or None)

    async def remove_want(self, username: str, release_id: int) -> None:
        await self.request("DELETE", f"/users/{username}/wants/{release_id}")


def _retry_delay(retry_after: str | None, attempt: int) -> float:
    if retry_after:
        try:
            return max(float(retry_after), 0.5)
        except ValueError:
            pass
    return min(2.0**attempt, 30.0) * random.uniform(0.5, 1.5)


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200] or response.reason_phrase
    if isinstance(body, dict) and "message" in body:
        return str(body["message"])
    return str(body)[:200]


def discogs_client_from_settings(settings: Settings, **kwargs: Any) -> DiscogsClient:
    key = (
        settings.discogs_consumer_key.get_secret_value() if settings.discogs_consumer_key else None
    )
    secret = (
        settings.discogs_consumer_secret.get_secret_value()
        if settings.discogs_consumer_secret
        else None
    )
    return DiscogsClient(
        settings.discogs_user_agent, consumer_key=key, consumer_secret=secret, **kwargs
    )
