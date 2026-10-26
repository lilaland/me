import httpx
import pytest
from authlib.integrations.base_client.errors import OAuthError

from fake_discogs import FakeDiscogs, make_app
from vinyl.config import Settings
from vinyl.discogs.client import (
    DiscogsClient,
    DiscogsError,
    RateLimit,
    RateLimited,
    RateLimiter,
    discogs_client_from_settings,
)

UA = "VinylCatalogTests/0.1"


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps: list[float] = []

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


@pytest.fixture
def state():
    return FakeDiscogs()


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def http(state):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(state)), base_url="https://api.discogs.com"
    )


@pytest.fixture
def client(http, clock):
    limiter = RateLimiter(60, clock=clock, sleep=clock.sleep)
    return DiscogsClient(
        UA, consumer_key="ck", consumer_secret="cs", http=http, limiter=limiter, sleep=clock.sleep
    )


@pytest.fixture
def user_client(client):
    return client.for_user("utok", "usec")


def test_user_agent_is_mandatory():
    with pytest.raises(ValueError):
        DiscogsClient("  ")


def test_token_needs_consumer_credentials():
    with pytest.raises(ValueError):
        DiscogsClient(UA, token="t", token_secret="s")
    with pytest.raises(ValueError):
        DiscogsClient(UA, consumer_key="k", consumer_secret="s", token="t")


async def test_consumer_auth_header_and_user_agent(client, state):
    await client.search(catno="STA-0009")
    req = state.requests[-1]
    assert req["headers"]["user-agent"] == UA
    assert req["headers"]["authorization"] == "Discogs key=ck, secret=cs"
    assert req["params"]["type"] == "release"


async def test_user_requests_are_oauth1_signed(user_client, state):
    me = await user_client.identity()
    assert me["username"] == "lila"
    auth = state.requests[-1]["headers"]["authorization"]
    assert auth.startswith("OAuth ")
    for part in (
        'oauth_consumer_key="ck"',
        'oauth_token="utok"',
        'oauth_signature_method="HMAC-SHA1"',
        "oauth_signature=",
    ):
        assert part in auth, auth
    assert user_client.limiter is user_client.for_user("a", "b").limiter  # one limiter per process


async def test_signed_requests_keep_their_json_body(user_client, state):
    state.add_instance(2345, folder_id=1)
    await user_client.update_instance("lila", 1, 2345, 1000, rating=5)
    req = state.requests[-1]
    assert req["body"] == b'{"rating":5}' and req["headers"]["authorization"].startswith("OAuth ")


async def test_oauth_dance(client, state):
    tok, sec = await client.request_token("http://localhost:8000/discogs/callback")
    assert (tok, sec) == ("reqtok", "reqsec")
    assert client.authorize_url(tok) == "https://www.discogs.com/oauth/authorize?oauth_token=reqtok"
    assert state.requests[-1]["headers"]["user-agent"] == UA
    assert await client.access_token(tok, sec, "ok123") == ("utok", "usec")
    with pytest.raises(OAuthError):  # wrong verifier is refused
        await client.access_token(tok, sec, "nope")
    assert client.limiter.tokens < 60  # the dance is paced like everything else


async def test_search_filters_and_result_shape(client):
    page = await client.search(catno="sta 0009", format='7"')
    ids = sorted(r["id"] for r in page["results"])
    assert ids == [1234, 5678]
    r = page["results"][0]
    assert r["title"] == "Johnnie Taylor - Who's Making Love" and r["label"] == ["Stax"]
    assert client.last_rate_limit == RateLimit(60, 1, 59)


async def test_release_and_not_found(client):
    r = await client.release(2345)
    assert r["labels"][0]["catno"] == "45-2202"
    with pytest.raises(DiscogsError) as e:
        await client.release(999)
    assert e.value.status == 404 and e.value.message == "Release not found."


async def test_collection_pagination_walks_every_page(user_client, state):
    for _ in range(150):
        state.add_instance(1234, folder_id=2)
    items = [i async for i in user_client.collection_items("lila")]
    assert len(items) == 150
    assert {i["instance_id"] for i in items} == set(range(1000, 1150))
    pages = [r for r in state.requests if r["path"].endswith("/folders/0/releases")]
    assert [p["params"]["page"] for p in pages] == ["1", "2"] and pages[0]["params"][
        "per_page"
    ] == "100"
    assert items[0]["basic_information"]["labels"][0]["name"] == "Stax"


async def test_add_move_rate_field_and_remove_instance(user_client, state):
    iid = await user_client.add_to_folder("lila", 1, 2345)
    assert iid == 1000
    assert (await user_client.folders("lila"))[0]["count"] == 1
    await user_client.update_instance("lila", 1, 2345, iid, rating=4, move_to_folder_id=2)
    inst = state.instances[0]
    assert inst["rating"] == 4 and inst["folder_id"] == 2
    fields = await user_client.collection_fields("lila")
    assert [f["name"] for f in fields] == ["Media Condition", "Notes"]
    await user_client.set_instance_field("lila", 2, 2345, iid, 3, "scanned 2026-10-26")
    assert state.field_values[(iid, 3)] == "scanned 2026-10-26"
    assert len(await user_client.release_instances("lila", 2345)) == 1
    await user_client.remove_instance("lila", 2, 2345, iid)
    assert state.instances == []


async def test_collection_writes_need_a_user(client):
    with pytest.raises(DiscogsError) as e:
        await client.add_to_folder("lila", 1, 2345)
    assert e.value.status == 401


async def test_wantlist_roundtrip(user_client, state):
    want = await user_client.add_want("lila", 4567, notes="heard on the radio", rating=3)
    assert want["id"] == 4567 and want["notes"] == "heard on the radio"
    assert [w["id"] async for w in user_client.wants("lila")] == [4567]
    await user_client.remove_want("lila", 4567)
    assert state.wants == {}
    body_req = next(r for r in state.requests if r["method"] == "PUT")
    assert body_req["path"] == "/users/lila/wants/4567"


async def test_429_is_retried_with_backoff(client, state, clock):
    state.fail_429_times = 2
    r = await client.release(1234)
    assert r["id"] == 1234
    assert len([q for q in state.requests if q["path"] == "/releases/1234"]) == 3
    assert len(clock.sleeps) >= 2 and all(s >= 0.5 for s in clock.sleeps)


async def test_429_eventually_gives_up(client, state):
    state.fail_429_times = 99
    with pytest.raises(RateLimited):
        await client.release(1234)
    assert len(state.requests) == client.max_attempts


async def test_limiter_paces_at_capacity(clock):
    limiter = RateLimiter(60, clock=clock, sleep=clock.sleep)
    for _ in range(60):
        await limiter.acquire()
    assert clock.sleeps == []
    await limiter.acquire()
    assert len(clock.sleeps) == 1 and 0.9 <= clock.sleeps[0] <= 1.1  # one slot per second at 60/min


async def test_limiter_holds_when_server_says_window_is_nearly_spent(clock):
    limiter = RateLimiter(60, reserve=2, clock=clock, sleep=clock.sleep)
    limiter.observe(RateLimit(60, 59, 1))
    await limiter.acquire()
    assert clock.sleeps and clock.sleeps[0] >= 2.0  # wait for (reserve - remaining + 1) slots
    limiter.observe(RateLimit(60, 30, 30))
    assert limiter.tokens <= 30


async def test_limiter_trusts_lower_server_count(clock):
    limiter = RateLimiter(60, clock=clock, sleep=clock.sleep)
    limiter.observe(RateLimit(60, 55, 5))
    assert limiter.tokens == 5.0


def test_factory_reads_settings():
    s = Settings(discogs_consumer_key="k", discogs_consumer_secret="s", discogs_user_agent="X/1")
    c = discogs_client_from_settings(s)
    assert c.consumer_key == "k" and c.user_agent == "X/1" and c.authenticated
    assert discogs_client_from_settings(Settings()).limiter.capacity == 25  # unauthenticated rate
