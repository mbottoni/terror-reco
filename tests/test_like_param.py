"""Searching by a film's id, title suggestions, and titles we lack (#149)."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from app.models import Impression
from app.services.corpus import load_corpus
from app.services.title_reference import find_title_references, unrecognised_title

pytestmark = pytest.mark.skipif(not load_corpus(), reason="corpus not built in this environment")


@pytest.fixture(scope="module")
def corpus() -> list[dict[str, Any]]:
    return load_corpus()


def _film(corpus: list[dict[str, Any]], title: str) -> dict[str, Any]:
    return max(
        (m for m in corpus if m["title"] == title),
        key=lambda m: int(str(m.get("imdbVotes") or "0").replace(",", "") or 0),
    )


def _data(page: str) -> dict[str, Any]:
    block = re.search(r'<script type="application/json" id="page-data">(.*?)</script>', page, re.S)
    assert block is not None
    parsed: dict[str, Any] = json.loads(block.group(1))
    return parsed


class TestTheDetectorReadsAnId:
    def test_an_id_is_the_same_reference_as_the_title_after_a_cue(self, corpus: Any) -> None:
        typed = find_title_references("like Hereditary but less bleak", corpus)
        assert typed is not None
        by_id = find_title_references(f"{typed.imdb_ids[0]} but less bleak", corpus)
        assert by_id is not None
        assert (by_id.rows, by_id.residual, by_id.exclude_ids, by_id.titles) == (
            typed.rows,
            typed.residual,
            typed.exclude_ids,
            typed.titles,
        )

    @pytest.mark.parametrize("title", ["It", "Smile", "Halloween", "Us"])
    def test_a_title_that_is_an_ordinary_word_needs_no_guessing(
        self, corpus: Any, title: str
    ) -> None:
        film = _film(corpus, title)
        assert find_title_references(title.lower(), corpus) is None  # typed alone: a mood
        by_id = find_title_references(film["imdb_id"], corpus)
        assert by_id is not None and by_id.imdb_ids == (film["imdb_id"],)

    def test_an_id_of_no_film_here_is_just_a_word(self, corpus: Any) -> None:
        assert find_title_references("tt0000001 ghosts", corpus) is None


class TestTheLikeParameter:
    def test_it_searches_by_the_film_and_leaves_it_out(self, client: Any, corpus: Any) -> None:
        film = _film(corpus, "It")
        page = client.get("/recommend", params={"like": film["imdb_id"]}).text
        data = _data(page)
        assert len(data["movies"]) == 6
        assert film["imdb_id"] not in [m["imdb_id"] for m in data["movies"]]
        assert "Films like <strong>It (2017)</strong>" in page
        # The heading and the box show words, never the id.
        assert "<q>like It (2017)</q>" in page
        box = re.search(r'<input id="refine-mood"[^>]*>', page)
        assert box is not None and 'value=""' in box.group(0) and "required" not in box.group(0)
        assert f'<input type="hidden" name="like" value="{film["imdb_id"]}">' in page

    def test_words_ride_along(self, client: Any, corpus: Any) -> None:
        film = _film(corpus, "Hereditary")
        by_id = client.get(
            "/api/recommendations",
            params={"like": film["imdb_id"], "mood": "less bleak", "seed": 3},
        ).json()
        typed = client.get(
            "/api/recommendations", params={"mood": "like Hereditary but less bleak", "seed": 3}
        ).json()
        assert by_id["named_films"] == typed["named_films"] == ["Hereditary (2018)"]
        assert [m["imdb_id"] for m in by_id["results"]] == [m["imdb_id"] for m in typed["results"]]

    def test_the_chip_removes_the_film_and_keeps_the_words(self, client: Any, corpus: Any) -> None:
        film = _film(corpus, "Hereditary")
        page = client.get("/recommend", params={"like": film["imdb_id"], "mood": "less bleak"}).text
        chip = re.search(
            r'<a class="filter-chip" href="([^"]+)"[^>]*>Like Hereditary \(2018\)', page
        )
        assert chip is not None
        assert "like=" not in chip.group(1) and "mood=less+bleak" in chip.group(1)
        alone = client.get("/recommend", params={"like": film["imdb_id"]}).text
        assert re.search(r'<a class="filter-chip" href="/"[^>]*>Like Hereditary', alone)

    @pytest.mark.parametrize(
        ("params", "status"),
        [
            ({"like": "tt0000001"}, 404),  # no such film here
            ({"like": "not-an-id"}, 422),
            ({}, 422),  # neither a mood nor a film
            ({"mood": "   "}, 422),
        ],
    )
    def test_bad_requests(self, client: Any, params: dict[str, str], status: int) -> None:
        assert client.get("/recommend", params=params).status_code == status
        assert client.get("/api/recommendations", params=params).status_code == status

    def test_a_blank_like_from_a_form_is_ignored(self, client: Any) -> None:
        assert client.get("/recommend", params={"mood": "ghosts", "like": ""}).status_code == 200

    def test_the_shelf_and_the_film_page_link_by_id(self, client: Any, corpus: Any) -> None:
        shelf = re.findall(r'class="shelf-item" href="([^"]+)"', client.get("/").text)
        assert shelf and all(
            re.fullmatch(r"/recommend\?like=tt\d+&amp;via=shelf", u) for u in shelf
        )
        film = _film(corpus, "It")
        page = client.get(f"/film/{film['imdb_id']}").text
        assert f'href="/recommend?like={film["imdb_id"]}&amp;via=film"' in page


class TestHowTheSearchWasMade:
    @pytest.mark.parametrize(
        ("params", "source"),
        [
            ({"mood": "a ghost in the attic"}, "typed"),
            ({"mood": "like Hereditary"}, "named"),
            ({"like": "It", "via": "suggest"}, "suggest"),
            ({"like": "It", "via": "shelf"}, "shelf"),
            ({"like": "It", "via": "film"}, "film"),
            ({"like": "It", "via": "anything-else"}, "named"),
        ],
    )
    def test_the_impression_says_so(
        self, client: Any, db: Any, corpus: Any, params: dict[str, str], source: str
    ) -> None:
        if "like" in params:
            params = {**params, "like": _film(corpus, params["like"])["imdb_id"]}
        assert client.get("/recommend", params=params).status_code == 200
        assert [row.source for row in db.query(Impression)] == [source]


class TestTitlesForTheSearchBox:
    def test_every_film_best_known_first(self, client: Any, corpus: Any) -> None:
        answer = client.get("/api/titles")
        titles = answer.json()["titles"]
        assert len(titles) == len(corpus) and "max-age" in answer.headers["Cache-Control"]
        assert all(re.fullmatch(r"tt\d+", t[0]) and t[1] for t in titles)
        best = max(corpus, key=lambda m: int(str(m.get("imdbVotes") or "0").replace(",", "") or 0))
        assert titles[0][0] == best["imdb_id"]

    def test_both_search_boxes_ask_for_suggestions(self, client: Any) -> None:
        for page in (client.get("/").text, client.get("/recommend", params={"mood": "x"}).text):
            assert "data-suggest" in page and "/static/suggest.js" in page


class TestATitleWeDoNotHave:
    @pytest.mark.parametrize(
        ("query", "name"),
        [
            ("like Paddington", "Paddington"),
            ("movies like The Godfather but scarier", "The Godfather"),
            ("like Hereditary", None),  # we have it
            ("something like a fever dream", None),  # lower case: a mood
            ("like Japanese ghost stories", None),  # a language
            ("fans of John Carpenter", None),  # a person
            ("a haunted house", None),
        ],
    )
    def test_only_a_capitalised_name_after_a_cue(
        self, corpus: Any, query: str, name: str | None
    ) -> None:
        assert unrecognised_title(query, corpus) == name

    def test_no_benchmark_query_is_called_a_missing_film(self, corpus: Any) -> None:
        with open("eval/moods.json") as handle:
            groups = json.load(handle)
        queries = [q for key in ("hand", "pooled", "title", "constraint") for q in groups[key]]
        assert [q for q in queries if unrecognised_title(q, corpus)] == []

    def test_the_page_says_so(self, client: Any) -> None:
        page = client.get("/recommend", params={"mood": "like Paddington"}).text
        assert "We do not have a film called <strong>Paddington</strong> yet" in page
        assert "We do not have" not in client.get("/recommend", params={"mood": "ghosts"}).text


def test_history_shows_a_search_by_film_in_words(client: Any, corpus: Any) -> None:
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/auth/register").text)
    assert token is not None
    client.post(
        "/auth/register",
        data={
            "email": "like@example.com",
            "password": "Passw0rd!x",
            "confirm_password": "Passw0rd!x",
            "csrf": token.group(1),
        },
    )
    film = _film(corpus, "Hereditary")
    client.get("/recommend", params={"like": film["imdb_id"], "mood": "but funnier"})
    page = client.get("/history/").text
    assert "like Hereditary (2018) but funnier" in page and f">{film['imdb_id']}" not in page
