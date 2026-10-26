"""An in-memory stand-in for api.discogs.com, served in-process over httpx's ASGI transport.

Response shapes follow the reference clients listed in docs/DECISIONS.md and the
official documentation as remembered; `tests/test_discogs_client.py` is therefore a
test of *our* client against *our* understanding of the API, and the first real run
against api.discogs.com (phase 3) must re-check every shape here. It also serves as
the development stand-in while the real API is unreachable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

RELEASES: dict[int, dict[str, Any]] = {
    1234: {
        "id": 1234,
        "title": "Who's Making Love",
        "artists": [{"name": "Johnnie Taylor", "id": 1}],
        "labels": [{"name": "Stax", "catno": "STA-0009", "id": 10}],
        "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ['7"', "45 RPM", "Single"]}],
        "year": 1968,
        "country": "US",
        "tracklist": [
            {"position": "A", "title": "Who's Making Love", "duration": "2:48"},
            {"position": "B", "title": "I'm Trying", "duration": "2:40"},
        ],
    },
    5678: {  # same single, promo pressing: the "right song, wrong pressing" case
        "id": 5678,
        "title": "Who's Making Love",
        "artists": [{"name": "Johnnie Taylor", "id": 1}],
        "labels": [{"name": "Stax", "catno": "STA-0009", "id": 10}],
        "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ['7"', "45 RPM", "Promo"]}],
        "year": 1968,
        "country": "US",
        "tracklist": [{"position": "A", "title": "Who's Making Love", "duration": "2:48"}],
    },
    2345: {
        "id": 2345,
        "title": "Let's Stay Together",
        "artists": [{"name": "Al Green", "id": 2}],
        "labels": [{"name": "Hi Records", "catno": "45-2202", "id": 11}],
        "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ['7"', "45 RPM"]}],
        "year": 1971,
        "country": "US",
        "tracklist": [{"position": "A", "title": "Let's Stay Together", "duration": "3:15"}],
    },
    3456: {
        "id": 3456,
        "title": "Hot Buttered Soul",
        "artists": [{"name": "Isaac Hayes", "id": 3}],
        "labels": [{"name": "Enterprise", "catno": "ENS-1001", "id": 12}],
        "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ["LP", "Album"]}],
        "year": 1969,
        "country": "US",
        "tracklist": [{"position": "A1", "title": "Walk On By", "duration": "12:03"}],
    },
    4567: {
        "id": 4567,
        "title": "Ain't No Sunshine",
        "artists": [{"name": "Bill Withers", "id": 4}],
        "labels": [{"name": "Sussex", "catno": "SUX 219", "id": 13}],
        "formats": [{"name": "Vinyl", "qty": "1", "descriptions": ['7"', "45 RPM"]}],
        "year": 1971,
        "country": "US",
        "barcode": "0012345678905",
        "tracklist": [{"position": "A", "title": "Ain't No Sunshine", "duration": "2:04"}],
    },
}


def _artist(release: dict) -> str:
    return release["artists"][0]["name"]


def _formats(release: dict) -> list[str]:
    f = release["formats"][0]
    return [f["name"], *f.get("descriptions", [])]


def search_result(release: dict) -> dict:
    return {
        "id": release["id"],
        "type": "release",
        "title": f"{_artist(release)} - {release['title']}",
        "label": [lb["name"] for lb in release["labels"]],
        "catno": release["labels"][0]["catno"],
        "year": str(release["year"]),
        "format": _formats(release),
        "country": release["country"],
        "barcode": [release["barcode"]] if release.get("barcode") else [],
        "thumb": f"https://img.example/{release['id']}-150.jpg",
        "cover_image": f"https://img.example/{release['id']}.jpg",
        "resource_url": f"https://api.discogs.com/releases/{release['id']}",
    }


def basic_information(release: dict) -> dict:
    return {
        "id": release["id"],
        "title": release["title"],
        "year": release["year"],
        "artists": release["artists"],
        "labels": release["labels"],
        "formats": release["formats"],
        "thumb": f"https://img.example/{release['id']}-150.jpg",
        "cover_image": f"https://img.example/{release['id']}.jpg",
        "resource_url": f"https://api.discogs.com/releases/{release['id']}",
    }


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", s.lower())


@dataclass
class FakeDiscogs:
    """Mutable server state; one per test."""

    username: str = "lila"
    folders: dict[int, str] = field(
        default_factory=lambda: {0: "All", 1: "Uncategorized", 2: "Soul"}
    )
    instances: list[dict] = field(default_factory=list)
    wants: dict[int, dict] = field(default_factory=dict)
    fields: list[dict] = field(
        default_factory=lambda: [
            {
                "id": 1,
                "name": "Media Condition",
                "type": "dropdown",
                "position": 1,
                "public": True,
                "options": ["Mint (M)", "Near Mint (NM or M-)", "Very Good Plus (VG+)"],
            },
            {
                "id": 3,
                "name": "Notes",
                "type": "textarea",
                "position": 3,
                "public": False,
                "lines": 3,
            },
        ]
    )
    field_values: dict[tuple[int, int], str] = field(default_factory=dict)
    requests: list[dict] = field(default_factory=list)  # method, path, headers, params, json
    used: int = 0
    fail_429_times: int = 0  # the next N requests answer 429
    next_instance_id: int = 1000

    def rate_headers(self, authenticated: bool) -> dict[str, str]:
        limit = 60 if authenticated else 25
        return {
            "X-Discogs-Ratelimit": str(limit),
            "X-Discogs-Ratelimit-Used": str(self.used),
            "X-Discogs-Ratelimit-Remaining": str(max(limit - self.used, 0)),
        }

    def add_instance(self, release_id: int, folder_id: int = 1, **extra: Any) -> dict:
        inst = {
            "id": release_id,
            "instance_id": self.next_instance_id,
            "folder_id": folder_id,
            "rating": 0,
            "notes": [],
            "date_added": datetime.now(UTC).isoformat(),
            "basic_information": basic_information(RELEASES[release_id]),
            **extra,
        }
        self.next_instance_id += 1
        self.instances.append(inst)
        return inst


def _paginate(items: list, page: int, per_page: int, key: str) -> dict:
    per_page = max(1, min(per_page, 100))
    pages = max(1, -(-len(items) // per_page))
    start = (page - 1) * per_page
    return {
        "pagination": {
            "page": page,
            "pages": pages,
            "per_page": per_page,
            "items": len(items),
            "urls": {},
        },
        key: items[start : start + per_page],
    }


def _matches(release: dict, q: dict[str, str]) -> bool:
    r = search_result(release)
    if "catno" in q and _norm(q["catno"]) != _norm(r["catno"]):
        return False
    if "label" in q and q["label"].lower() not in " ".join(r["label"]).lower():
        return False
    if "barcode" in q and re.sub(r"\D", "", q["barcode"]) not in r["barcode"]:
        return False
    if "artist" in q and _norm(q["artist"]) not in _norm(_artist(release)):
        return False
    if "release_title" in q and _norm(q["release_title"]) not in _norm(release["title"]):
        return False
    if "track" in q and not any(
        _norm(q["track"]) in _norm(t["title"]) for t in release["tracklist"]
    ):
        return False
    if "format" in q and q["format"].lower() not in [f.lower() for f in r["format"]]:
        return False
    if "q" in q:
        hay = _norm(r["title"] + " ".join(r["label"]) + r["catno"])
        if not all(_norm(tok) in hay for tok in q["q"].split()):
            return False
    return True


def make_app(state: FakeDiscogs) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def bookkeeping(request: Request, call_next):
        ua = request.headers.get("user-agent", "")
        auth = request.headers.get("authorization", "")
        # Level 2 (acting as a user): OAuth or a personal token. App key/secret alone is
        # level 1: full search rate, but no access to anyone's collection.
        authenticated = (
            auth.startswith("OAuth ")
            or auth.startswith("Discogs token=")
            or "token" in request.query_params
        )
        has_credentials = bool(auth) or "token" in request.query_params  # level 1 or 2: 60/min
        state.requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "params": dict(request.query_params),
                "headers": dict(request.headers),
                "body": await request.body(),
            }
        )
        if not ua.strip():
            return JSONResponse({"message": "A User-Agent header is required."}, status_code=400)
        state.used += 1
        if state.fail_429_times > 0:
            state.fail_429_times -= 1
            return JSONResponse(
                {"message": "You are making requests too quickly."},
                status_code=429,
                headers={**state.rate_headers(has_credentials), "Retry-After": "1"},
            )
        request.state.authenticated = authenticated
        request.state.oauth = auth.startswith("OAuth ")
        response: Response = await call_next(request)
        for k, v in state.rate_headers(has_credentials).items():
            response.headers[k] = v
        return response

    def need_auth(request: Request) -> JSONResponse | None:
        if not request.state.authenticated:
            return JSONResponse(
                {"message": "You must authenticate to access this resource."}, status_code=401
            )
        return None

    @app.get("/database/search")
    def search(request: Request):
        q = {k: v for k, v in request.query_params.items() if k not in ("page", "per_page", "type")}
        page = int(request.query_params.get("page", 1))
        per_page = int(request.query_params.get("per_page", 50))
        hits = [search_result(r) for r in RELEASES.values() if _matches(r, q)]
        return _paginate(hits, page, per_page, "results")

    @app.get("/releases/{release_id}")
    def release(release_id: int):
        if release_id not in RELEASES:
            return JSONResponse({"message": "Release not found."}, status_code=404)
        r = RELEASES[release_id]
        return {
            **r,
            "resource_url": f"https://api.discogs.com/releases/{release_id}",
            "thumb": f"https://img.example/{release_id}-150.jpg",
        }

    @app.post("/oauth/request_token")
    def request_token(request: Request):
        auth = request.headers.get("authorization", "")
        if "oauth_consumer_key=" not in auth or "oauth_callback=" not in auth:
            return JSONResponse({"message": "Invalid consumer."}, status_code=401)
        return Response(
            "oauth_token=reqtok&oauth_token_secret=reqsec&oauth_callback_confirmed=true",
            media_type="application/x-www-form-urlencoded",
        )

    @app.post("/oauth/access_token")
    def access_token(request: Request):
        auth = request.headers.get("authorization", "")
        if 'oauth_token="reqtok"' not in auth or 'oauth_verifier="ok123"' not in auth:
            return JSONResponse({"message": "Invalid verifier."}, status_code=401)
        return Response(
            "oauth_token=utok&oauth_token_secret=usec",
            media_type="application/x-www-form-urlencoded",
        )

    @app.get("/oauth/identity")
    def identity(request: Request):
        if not request.state.oauth:
            return JSONResponse(
                {"message": "You must authenticate to access this resource."}, status_code=401
            )
        return {
            "id": 1,
            "username": state.username,
            "resource_url": f"https://api.discogs.com/users/{state.username}",
            "consumer_name": "VinylCatalog",
        }

    @app.get("/users/{username}/collection/folders")
    def folders(username: str):
        counts = {fid: 0 for fid in state.folders}
        for inst in state.instances:
            counts[inst["folder_id"]] += 1
            counts[0] += 1
        return {
            "folders": [
                {
                    "id": fid,
                    "name": name,
                    "count": counts[fid],
                    "resource_url": f"https://api.discogs.com/users/{username}/collection/folders/{fid}",
                }
                for fid, name in state.folders.items()
            ]
        }

    @app.get("/users/{username}/collection/folders/{folder_id}/releases")
    def folder_releases(request: Request, username: str, folder_id: int):
        if folder_id != 0 and (denied := need_auth(request)):
            return denied
        items = [i for i in state.instances if folder_id == 0 or i["folder_id"] == folder_id]
        return _paginate(
            items,
            int(request.query_params.get("page", 1)),
            int(request.query_params.get("per_page", 50)),
            "releases",
        )

    @app.get("/users/{username}/collection/releases/{release_id}")
    def release_instances(request: Request, username: str, release_id: int):
        items = [i for i in state.instances if i["id"] == release_id]
        return _paginate(
            items,
            int(request.query_params.get("page", 1)),
            int(request.query_params.get("per_page", 50)),
            "releases",
        )

    @app.post(
        "/users/{username}/collection/folders/{folder_id}/releases/{release_id}", status_code=201
    )
    def add_release(request: Request, username: str, folder_id: int, release_id: int):
        if denied := need_auth(request):
            return denied
        if release_id not in RELEASES:
            return JSONResponse({"message": "Release not found."}, status_code=404)
        inst = state.add_instance(release_id, folder_id)
        return {
            "instance_id": inst["instance_id"],
            "resource_url": f"https://api.discogs.com/users/{username}/collection/folders/{folder_id}/releases/{release_id}/instances/{inst['instance_id']}",
        }

    def _find(folder_id: int, release_id: int, instance_id: int) -> dict | None:
        return next(
            (
                i
                for i in state.instances
                if i["instance_id"] == instance_id
                and i["id"] == release_id
                and i["folder_id"] == folder_id
            ),
            None,
        )

    @app.post(
        "/users/{username}/collection/folders/{folder_id}/releases/{release_id}/instances/{instance_id}",
        status_code=204,
    )
    async def edit_instance(
        request: Request, username: str, folder_id: int, release_id: int, instance_id: int
    ):
        if denied := need_auth(request):
            return denied
        inst = _find(folder_id, release_id, instance_id)
        if inst is None:
            return JSONResponse({"message": "Instance not found."}, status_code=404)
        body = await request.json()
        if "rating" in body:
            inst["rating"] = int(body["rating"])
        if "folder_id" in body:
            inst["folder_id"] = int(body["folder_id"])
        return Response(status_code=204)

    @app.delete(
        "/users/{username}/collection/folders/{folder_id}/releases/{release_id}/instances/{instance_id}",
        status_code=204,
    )
    def delete_instance(
        request: Request, username: str, folder_id: int, release_id: int, instance_id: int
    ):
        if denied := need_auth(request):
            return denied
        inst = _find(folder_id, release_id, instance_id)
        if inst is None:
            return JSONResponse({"message": "Instance not found."}, status_code=404)
        state.instances.remove(inst)
        return Response(status_code=204)

    @app.get("/users/{username}/collection/fields")
    def fields(request: Request, username: str):
        if denied := need_auth(request):
            return denied
        return {"fields": state.fields}

    @app.post(
        "/users/{username}/collection/folders/{folder_id}/releases/{release_id}/instances/{instance_id}/fields/{field_id}",
        status_code=204,
    )
    async def set_field(
        request: Request,
        username: str,
        folder_id: int,
        release_id: int,
        instance_id: int,
        field_id: int,
    ):
        if denied := need_auth(request):
            return denied
        if _find(folder_id, release_id, instance_id) is None:
            return JSONResponse({"message": "Instance not found."}, status_code=404)
        if field_id not in {f["id"] for f in state.fields}:
            return JSONResponse({"message": "Field not found."}, status_code=404)
        body = await request.json()
        state.field_values[(instance_id, field_id)] = str(body["value"])
        return Response(status_code=204)

    @app.get("/users/{username}/wants")
    def wants(request: Request, username: str):
        items = list(state.wants.values())
        return _paginate(
            items,
            int(request.query_params.get("page", 1)),
            int(request.query_params.get("per_page", 50)),
            "wants",
        )

    @app.put("/users/{username}/wants/{release_id}", status_code=201)
    async def add_want(request: Request, username: str, release_id: int):
        if denied := need_auth(request):
            return denied
        if release_id not in RELEASES:
            return JSONResponse({"message": "Release not found."}, status_code=404)
        body = await request.json() if await request.body() else {}
        want = {
            "id": release_id,
            "rating": int(body.get("rating", 0)),
            "notes": body.get("notes", ""),
            "basic_information": basic_information(RELEASES[release_id]),
            "resource_url": f"https://api.discogs.com/users/{username}/wants/{release_id}",
        }
        state.wants[release_id] = want
        return want

    @app.delete("/users/{username}/wants/{release_id}", status_code=204)
    def remove_want(request: Request, username: str, release_id: int):
        if denied := need_auth(request):
            return denied
        if release_id not in state.wants:
            return JSONResponse({"message": "Release not in wantlist."}, status_code=404)
        del state.wants[release_id]
        return Response(status_code=204)

    return app
