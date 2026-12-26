"""Choosing a region, and searching only films one can stream there (#151)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

import app.services.providers as providers_mod
from app.services.recommender import _passes_filters, films_without_each_filter

SNAPSHOT = {
    "fetched_at": "2026-12-26T00:00:00+00:00",
    "films": {
        "tt0000001": {"tmdb": 1, "US": {"stream": ["Shudder"]}, "BR": {"rent": ["Apple TV"]}},
        "tt0000002": {"tmdb": 2, "BR": {"stream": ["Netflix", "Max"]}},
    },
}
NO_FILTERS: dict[str, Any] = {
    "min_year": None,
    "max_year": None,
    "min_rating": None,
    "english_only": False,
}


@pytest.fixture()
def snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "watch_providers.json"
    path.write_text(json.dumps(SNAPSHOT))
    monkeypatch.setattr(providers_mod, "PROVIDERS_FILE", path)
    providers_mod._CACHE.clear()
    yield
    providers_mod._CACHE.clear()


def test_streams_in_is_sure_or_empty(snapshot: None) -> None:
    assert providers_mod.streams_in("tt0000001", "US") == ["Shudder"]
    assert providers_mod.streams_in("tt0000001", "BR") == []  # rent only
    assert providers_mod.streams_in("tt0000009", "US") == []  # nothing known
    assert providers_mod.streams_in("tt0000001", "XX") == []  # not a stored region


def test_the_filter_passes_only_films_that_stream_in_the_region(snapshot: None) -> None:
    def passes(imdb_id: str, region: str | None) -> bool:
        return _passes_filters({"imdb_id": imdb_id}, **NO_FILTERS, stream_region=region)

    assert passes("tt0000001", "US") and not passes("tt0000002", "US")
    assert passes("tt0000002", "BR") and not passes("tt0000001", "BR")
    assert passes("tt0000009", None) and not passes("tt0000009", "US")  # unknown is not a yes


class TestOnTheRealCatalogue:
    @pytest.fixture(autouse=True)
    def _corpus(self) -> None:
        from app.services.corpus import load_corpus

        if not load_corpus() or not providers_mod.load_providers().get("films"):
            pytest.skip("corpus or providers snapshot not present")

    def test_every_film_on_a_filtered_page_streams_in_the_region(self, client: Any) -> None:
        body = client.get(
            "/api/recommendations", params={"mood": "haunted house", "stream": 1, "region": "gb"}
        ).json()
        assert body["count"] == 6
        assert all(providers_mod.streams_in(m["imdb_id"], "GB") for m in body["results"])

    def test_the_page_names_the_filter_marks_the_cards_and_credits_the_data(
        self, client: Any
    ) -> None:
        page = client.get(
            "/recommend", params={"mood": "haunted house", "stream": 1, "region": "BR"}
        ).text
        assert "Streaming in BR" in page  # the removable chip
        assert page.count('class="card-stream"') == 6
        assert "Data by JustWatch, via TMDB" in page
        assert 'name="stream" value="1"' in page  # a new mood keeps the filter

    def test_a_chosen_region_is_remembered_for_the_session(self, client: Any) -> None:
        film = next(iter(providers_mod.load_providers()["films"]))
        headers = {"Accept-Language": "en-US"}
        client.get(f"/film/{film}", params={"region": "FR"}, headers=headers)
        page = client.get(f"/film/{film}", headers=headers).text
        assert "Where to watch in FR" in page
        assert re.search(r'region-current"[^>]*>FR<', page)
        # The search form says which region the filter will use.
        assert "(in FR;" in client.get("/", headers=headers).text

    def test_an_empty_page_says_how_many_films_the_filter_is_hiding(self, client: Any) -> None:
        relief = films_without_each_filter(**{**NO_FILTERS, "min_rating": 9.9}, stream_region="US")
        assert relief["stream_region"] == 0 and relief["min_rating"] > 100
        page = client.get(
            "/recommend", params={"mood": "x", "stream": 1, "region": "US", "min_rating": 9.9}
        ).text
        assert "No films pass these filters" in page
