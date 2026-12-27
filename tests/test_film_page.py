"""A page per film: an address for what the dialog shows (#148)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from app.services.corpus import load_corpus


@pytest.fixture()
def film() -> dict[str, Any]:
    corpus = load_corpus()
    if not corpus:
        pytest.skip("corpus not built in this environment")
    return next(m for m in corpus if m["title"] == "Hereditary")


def test_the_page_shows_the_film_from_the_corpus(client: Any, film: dict[str, Any]) -> None:
    page = client.get(f"/film/{film['imdb_id']}")
    assert page.status_code == 200
    text = page.text
    assert "<h1" in text and "Hereditary" in text and film["director"] in text
    # Its tags, each a search; "films like this" searches by the film's id.
    first_tag = film["tags"].split(",")[0].strip()
    assert f'title="Search for {first_tag}"' in text
    assert f'/recommend?like={film["imdb_id"]}&amp;via=film' in text
    # A link preview shows the poster, not the site's card.
    assert re.search(r'property="og:image" content="https://image\.tmdb\.org/', text)
    assert "og.png" not in text


def test_more_like_this_links_to_other_film_pages_not_to_itself(
    client: Any, film: dict[str, Any]
) -> None:
    text = client.get(f"/film/{film['imdb_id']}").text
    others = set(re.findall(r'class="similar-item" href="/film/(tt\d+)"', text))
    assert len(others) == 6 and film["imdb_id"] not in others


@pytest.mark.parametrize("imdb_id", ["tt0000000", "nonsense", "tt1' OR 1=1"])
def test_a_film_that_is_not_in_the_corpus_is_404(client: Any, film: Any, imdb_id: str) -> None:
    assert client.get(f"/film/{imdb_id}").status_code == 404


def test_signed_out_there_is_no_script_and_no_rating_control(client: Any, film: Any) -> None:
    text = client.get(f"/film/{film['imdb_id']}").text
    assert "film-feedback" not in text and "Sign in to save or rate" in text


def test_the_sitemap_lists_every_film_and_robots_points_to_it(client: Any, film: Any) -> None:
    sitemap = client.get("/sitemap.xml")
    assert sitemap.headers["content-type"].startswith("application/xml")
    listed = re.findall(r"<loc>[^<]*/film/(tt\d+)</loc>", sitemap.text)
    assert len(listed) == len(load_corpus()) and film["imdb_id"] in listed
    assert "/recommend" not in sitemap.text
    robots = client.get("/robots.txt").text
    assert "Disallow: /recommend" in robots and "/sitemap.xml" in robots
