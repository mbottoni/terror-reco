"""Refreshing a film's rating must not touch what gets embedded."""

from __future__ import annotations

from app.services.corpus import embedding_text
from scripts import refresh_ratings


def _film(**extra: object) -> dict[str, object]:
    return {
        "imdb_id": "tt1",
        "title": "New One",
        "year": "2026",
        "overview": "Short plot.",
        "vote_average": 5.0,
        "rating_source": "tmdb",
        "imdbVotes": None,
        **extra,
    }


def test_only_the_rating_fields_change() -> None:
    film = _film()
    embedded = embedding_text(film)
    omdb = {"imdbRating": "6.4", "imdbVotes": "12,345", "Plot": "A much longer plot. " * 20}

    assert refresh_ratings.apply_ratings(film, omdb) is True
    assert (film["vote_average"], film["rating_source"], film["imdbVotes"]) == (
        6.4,
        "imdb",
        "12,345",
    )
    assert film["overview"] == "Short plot." and embedding_text(film) == embedded
    assert refresh_ratings.apply_ratings(film, omdb) is False  # nothing new the second time


def test_a_missing_rating_keeps_the_old_one() -> None:
    film = _film(vote_average=6.1, rating_source="imdb", imdbVotes="900")
    assert refresh_ratings.apply_ratings(film, {"imdbRating": "N/A", "imdbVotes": "N/A"}) is False
    assert (film["vote_average"], film["imdbVotes"]) == (6.1, "900")


def test_recent_films_are_the_last_three_years_newest_first() -> None:
    corpus = [_film(imdb_id=f"tt{y}", year=str(y)) for y in (2019, 2024, 2026, 2023, 2025)]
    corpus.append(_film(imdb_id="tt0", year=None))
    assert [m["year"] for m in refresh_ratings.recent(corpus, 2026)] == ["2026", "2025", "2024"]
