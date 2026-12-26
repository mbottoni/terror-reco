"""'Seen it': leave a film out of one's results without rating it (#155)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from app.models import SeenFilm, User
from app.services.recommender import recommend_movies_advanced


def _form(client: Any, path: str, **fields: str) -> Any:
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/auth/register").text)
    if token is None:  # signed in: the register page redirects, any page has the token
        token = re.search(r'name="csrf" value="([^"]+)"', client.get("/account/").text)
    assert token is not None
    return client.post(path, data={**fields, "csrf": token.group(1)}, follow_redirects=False)


@pytest.fixture()
def signed_in(client: Any) -> Any:
    _form(
        client,
        "/auth/register",
        email="seen@example.com",
        password="Passw0rd!x",
        confirm_password="Passw0rd!x",
    )
    return client


def _ids(page: str) -> list[str]:
    return re.findall(r'"imdb_id": "(tt\d+)"', page)


def _search(client: Any) -> list[str]:
    return _ids(client.get("/recommend", params={"mood": "haunted house", "seed": 4}).text)


def test_signed_out_it_is_refused(client: Any) -> None:
    assert client.post("/api/seen", json={"imdb_id": "tt0000001"}).status_code == 401


def test_marking_is_a_toggle_and_stores_no_opinion(signed_in: Any, db: Any) -> None:
    assert signed_in.post("/api/seen", json={"imdb_id": "tt0000001"}).json() == {
        "imdb_id": "tt0000001",
        "seen": True,
    }
    assert [row.imdb_id for row in db.query(SeenFilm)] == ["tt0000001"]
    assert signed_in.post("/api/seen", json={"imdb_id": "tt0000001"}).json()["seen"] is False
    assert db.query(SeenFilm).count() == 0
    assert signed_in.post("/api/seen", json={"imdb_id": "t" * 21}).status_code == 422


class TestHiding:
    @pytest.fixture(autouse=True)
    def _corpus(self) -> None:
        from app.services.corpus import load_corpus

        if not load_corpus():
            pytest.skip("corpus not built in this environment")

    def test_a_seen_film_leaves_the_results_and_the_page_still_fills(self, signed_in: Any) -> None:
        before = _search(signed_in)
        assert len(before) == 6
        signed_in.post("/api/seen", json={"imdb_id": before[0]})
        after_page = signed_in.get("/recommend", params={"mood": "haunted house", "seed": 4}).text
        after = _ids(after_page)
        assert before[0] not in after and len(after) == 6
        assert "Films you have seen are left out" in after_page

    def test_a_rated_film_counts_as_seen(self, signed_in: Any) -> None:
        before = _search(signed_in)
        signed_in.post(
            "/api/feedback",
            json={"imdb_id": before[1], "title": "x", "rating": 1, "mood": "m", "strategy": "s"},
        )
        assert before[1] not in _search(signed_in)

    def test_the_setting_turns_hiding_off(self, signed_in: Any, db: Any) -> None:
        before = _search(signed_in)
        signed_in.post("/api/seen", json={"imdb_id": before[0]})
        assert _form(signed_in, "/account/hide-seen").status_code == 303  # box unticked
        assert db.query(User).one().hide_seen is False
        assert before[0] in _search(signed_in)

    def test_the_ranker_leaves_hidden_films_out_before_ranking(self) -> None:
        first = [m["imdb_id"] for m in recommend_movies_advanced(mood="ghosts", temperature=0)]
        again = recommend_movies_advanced(mood="ghosts", temperature=0, hidden_ids=set(first))
        assert len(again) == 6 and not set(first) & {m["imdb_id"] for m in again}

    def test_the_account_lists_seen_films_with_an_undo_and_exports_them(
        self, signed_in: Any, db: Any
    ) -> None:
        film = _search(signed_in)[0]
        signed_in.post("/api/seen", json={"imdb_id": film})
        account = signed_in.get("/account/").text
        assert f'href="/film/{film}"' in account and "Not seen" in account
        export = signed_in.get("/account/export").json()
        assert [s["imdb_id"] for s in export["seen"]] == [film]
        assert export["settings"] == {"hide_seen": True}
        assert _form(signed_in, "/account/seen/remove", imdb_id=film).status_code == 303
        assert db.query(SeenFilm).count() == 0
