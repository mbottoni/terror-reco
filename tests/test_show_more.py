"""'Show more' continues the page on screen instead of drawing a new one."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from app.models import Impression
from app.services.corpus import load_corpus
from app.services.recommender import MAX_SHARED_FILMS, with_their_franchises

MOOD = "haunted house"


def _ids(page: str) -> list[str]:
    return re.findall(r'"imdb_id": "(tt\d+)"', page)


def _more_url(page: str) -> str | None:
    link = re.search(r'class="show-more"><a class="share-btn" href="([^"]+)"', page)
    return html.unescape(link.group(1)) if link else None


def _page(client: Any, **params: Any) -> str:
    response = client.get("/recommend", params={"mood": MOOD, **params})
    assert response.status_code == 200
    return str(response.text)


@pytest.fixture()
def corpus() -> list[dict[str, Any]]:
    films = load_corpus()
    if not films:
        pytest.skip("corpus not built in this environment")
    return films


@pytest.mark.parametrize("strategy", ["unified", "semantic"])
def test_the_next_row_follows_the_first_without_repeats(
    client: Any, corpus: list[dict[str, Any]], strategy: str
) -> None:
    first = _page(client, strategy=strategy)
    shown = _ids(first)
    url = _more_url(first)
    assert len(shown) == 6 and url is not None

    second = client.get(url).text
    both = _ids(second)
    assert both[:6] == shown  # what was on screen stays, in its order
    assert len(both) == 12 and len(set(both)) == 12
    assert 'id="more"' in second  # the link lands on the first new film

    # One film per franchise across the rows, not only within one.
    by_id = {m["imdb_id"]: m for m in corpus}
    franchises = [c for i in both if (c := by_id[i].get("collection_id")) is not None]
    assert len(franchises) == len(set(franchises))


def test_the_link_keeps_the_filters_and_stops_at_the_cap(client: Any, corpus: Any) -> None:
    page = _page(client, max_year=1990, limit=8)
    for _ in range(4):
        url = _more_url(page)
        if url is None:
            break
        assert parse_qs(urlparse(url).query)["max_year"] == ["1990"]
        page = client.get(url).text
    shown = _ids(page)
    assert len(shown) == MAX_SHARED_FILMS and len(set(shown)) == MAX_SHARED_FILMS
    assert _more_url(page) is None  # a full page offers no more
    by_id = {m["imdb_id"]: m for m in load_corpus()}
    assert all(int(by_id[i]["year"]) <= 1990 for i in shown)


def test_no_link_when_the_ranking_has_no_full_row_left(client: Any, corpus: Any) -> None:
    assert _more_url(_page(client, min_year=2026, min_rating=8.5)) is None


def test_the_longer_page_is_recorded_with_every_film_at_its_rank(
    client: Any, db: Any, corpus: Any
) -> None:
    second = client.get(_more_url(_page(client))).text
    longest = max(db.query(Impression).all(), key=lambda row: len(row.imdb_ids))
    assert longest.imdb_ids == _ids(second) and len(longest.imdb_ids) == 12


def test_a_franchise_on_screen_rules_out_its_other_entries(corpus: list[dict[str, Any]]) -> None:
    in_franchise = next(m for m in corpus if m.get("collection_id") is not None)
    siblings = {
        m["imdb_id"] for m in corpus if m.get("collection_id") == in_franchise["collection_id"]
    }
    alone = next(m for m in corpus if m.get("collection_id") is None)
    assert with_their_franchises([in_franchise, alone]) == siblings | {alone["imdb_id"]}
