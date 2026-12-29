"""The phone page signs in with a link that works once, for ten minutes (ADR-CV-028).

`page-secret new` puts the link in a code the phone scans. The link is a random number, an end
time and a keyed hash of both under the page secret. The bridge takes it once, while the time
holds, and only under the secret it was made from.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import string
import threading
from pathlib import Path

import httpx
import pytest
from fakes import FakeClaude
from test_live import TRANSCRIPT, live, root  # noqa: F401  (fixtures)
from test_page_secret import write

from claude_voice import page_secret
from claude_voice.oauth import OAuthProvider
from claude_voice.server import build_app, build_server
from claude_voice.sessions import SessionManager
from claude_voice.store import Store

TOKEN = "the-bridges-own-login-token-0123456789"
PAGE = "the-pages-own-secret-0123456789abcdef"
HOST = "http://127.0.0.1:8811"
NEW = "claude-voice page-secret new"


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def secret_file(tmp_path: Path) -> Path:
    return write(tmp_path / "page-secret", PAGE)


def make_bridge(tmp_path, root, live, secret_file, clock):  # noqa: F811
    store = Store(tmp_path / "b.db", clock=clock)
    secret = page_secret.PageSecret(secret_file)
    oauth = OAuthProvider(store, TOKEN, HOST, static_token=TOKEN, page_secret=secret)
    m = SessionManager(store, project_root=root, client_factory=FakeClaude())
    server = build_server(
        m, oauth=oauth, conversations=lambda **k: [], live_dir=live, read_transcript=lambda sid, d: TRANSCRIPT
    )
    return build_app(server)


@pytest.fixture
def bridge(tmp_path, root, live, secret_file, clock):  # noqa: F811
    return make_bridge(tmp_path, root, live, secret_file, clock)


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST)


def test_a_sign_in_link_fits_after_the_hash_of_an_address_as_it_is():
    code = page_secret.link_code(PAGE, now=1_800_000_000.0)
    number, end, mac = code.split(".")
    assert set(code) <= set(string.ascii_letters + string.digits + "-_.")
    assert int(end) == 1_800_000_000 + page_secret.LINK_SECONDS and number and mac
    assert page_secret.link_code(PAGE, now=1_800_000_000.0) != code  # a new number each time


async def test_a_sign_in_link_works_once(bridge, clock):
    code = page_secret.link_code(PAGE, now=clock())
    async with client(bridge) as c:
        first = await c.post("/api/v1/signin", json={"link": code})
        page = await c.get("/api/v1/sessions")
        again = await c.post("/api/v1/signin", json={"link": code})
    assert first.status_code == 204 and page.status_code == 200
    assert again.status_code == 401 and NEW in again.json()["error"]


async def test_a_sign_in_link_works_for_ten_minutes_and_no_longer(bridge, clock):
    code = page_secret.link_code(PAGE, now=clock())
    clock.t += page_secret.LINK_SECONDS + 1
    async with client(bridge) as c:
        late = await c.post("/api/v1/signin", json={"link": code})
        page = await c.get("/api/v1/sessions")
    assert late.status_code == 401 and NEW in late.json()["error"] and page.status_code == 401


@pytest.mark.parametrize(
    "made",
    [
        lambda now: page_secret.link_code("an-older-page-secret-0123456789abcdef", now=now),
        lambda now: page_secret.link_code(PAGE, now=now)[:-2] + "AA",
        lambda now: "x" + page_secret.link_code(PAGE, now=now),
        lambda now: page_secret.link_code(PAGE, now=now + 3600),
        lambda now: "not-a-link",
        lambda now: "",
    ],
)
async def test_a_sign_in_link_works_only_under_the_secret_it_was_made_from(bridge, clock, made):
    async with client(bridge) as c:
        tried = await c.post("/api/v1/signin", json={"link": made(clock())})
        page = await c.get("/api/v1/sessions")
    # A refused link says how to get a new one, the same words whatever was wrong with it.
    assert tried.status_code == 401 and NEW in tried.json()["error"] and page.status_code == 401


@pytest.mark.parametrize("end", ["²", "1²", "٣"])
async def test_a_sign_in_link_whose_end_time_is_not_plain_digits_is_refused(bridge, clock, end):
    """'²' counts as a digit to str.isdigit, though int() can't read it, so it must not get
    past the parser and fail as a server error."""
    async with client(bridge) as c:
        tried = await c.post("/api/v1/signin", json={"link": f"n.{end}.x"})
    assert tried.status_code == 401 and NEW in tried.json()["error"]


async def test_a_wrong_sign_in_link_counts_against_the_same_five_tries(bridge, clock):
    async with client(bridge) as c:
        codes = [(await c.post("/api/v1/signin", json={"link": "not-a-link"})).status_code for _ in range(5)]
        right = await c.post("/api/v1/signin", json={"link": page_secret.link_code(PAGE, now=clock())})
        secret = await c.post("/api/v1/signin", json={"secret": PAGE})
    assert codes == [401] * 5 and right.status_code == 429 and secret.status_code == 429


async def test_a_used_link_stays_used_after_the_bridge_starts_again(tmp_path, root, live, secret_file, clock):  # noqa: F811
    code = page_secret.link_code(PAGE, now=clock())
    async with client(make_bridge(tmp_path, root, live, secret_file, clock)) as c:
        first = await c.post("/api/v1/signin", json={"link": code})
    async with client(make_bridge(tmp_path, root, live, secret_file, clock)) as c:
        again = await c.post("/api/v1/signin", json={"link": code})
    assert first.status_code == 204 and again.status_code == 401


async def test_a_link_is_marked_used_only_after_its_hash_and_end_time_hold(bridge, clock):
    """A forged or late link with the real link's number leaves that number free."""
    code = page_secret.link_code(PAGE, now=clock())
    number, end, mac = code.split(".")
    forged = f"{number}.{end}.{mac[:-1]}{'B' if mac.endswith('A') else 'A'}"
    late = f"{number}.{int(end) + 3600}.{mac}"
    async with client(bridge) as c:
        bad = [(await c.post("/api/v1/signin", json={"link": link})).status_code for link in (forged, late)]
        real = await c.post("/api/v1/signin", json={"link": code})
    assert bad == [401, 401] and real.status_code == 204


def test_a_sign_in_link_is_keyed_by_a_key_made_from_the_page_secret_for_links_alone():
    """The page secret signs in by itself too, so a link's hash is never made with it directly,
    only with a key drawn from it for this use. The number is 128 random bits."""
    number, end, mac = page_secret.link_code(PAGE, now=1_800_000_000.0).split(".")
    key = hmac.new(PAGE.encode(), b"qr-link-v1", hashlib.sha256).digest()
    keyed = hmac.new(key, f"page sign-in link {number} {end}".encode(), hashlib.sha256).digest()
    assert mac == base64.urlsafe_b64encode(keyed).rstrip(b"=").decode()
    assert len(base64.urlsafe_b64decode(number + "==")) == 16


@pytest.mark.parametrize("stores", [1, 2], ids=["one connection", "two connections"])
def test_two_sign_ins_with_one_link_at_the_same_time_let_only_one_in(tmp_path, clock, stores):
    """Taking a link and marking it used is one insert, so sign-ins that race each other,
    on one connection or on two, let exactly one through."""
    opened = [Store(tmp_path / "b.db", clock=clock) for _ in range(stores)]
    start, passed = threading.Barrier(8), []

    def sign_in(i: int) -> None:
        start.wait()
        passed.append(opened[i % stores].use_link("n1", clock() + 600))

    racers = [threading.Thread(target=sign_in, args=(i,)) for i in range(8)]
    for racer in racers:
        racer.start()
    for racer in racers:
        racer.join()
    assert sorted(passed) == [False] * 7 + [True]


def test_used_link_numbers_are_kept_only_until_their_link_would_have_ended(tmp_path, clock):
    store = Store(tmp_path / "b.db", clock=clock)
    assert store.use_link("n1", clock() + 600) and not store.use_link("n1", clock() + 600)
    clock.t += 601
    store.use_link("n2", clock() + 600)
    assert [r[0] for r in store.db.execute("SELECT number FROM used_links")] == ["n2"]
