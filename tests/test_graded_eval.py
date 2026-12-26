"""The graded benchmark's arithmetic and its data files.

The scores themselves need the model and are produced by
``scripts/graded_eval.py score``; these tests cover what CI can check: the
metric definitions, and that the committed moods and judgments are well formed.
"""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from app.services.corpus import load_corpus
from scripts import graded_eval
from scripts.graded_eval import (
    JUDGMENTS_FILE,
    bootstrap_ci,
    gain,
    graded_ndcg,
    holes,
    load_judgments,
    load_moods,
    precision_at,
)

GRADES = {"a": 2, "b": 2, "c": 1, "d": 0, "e": 1}


def test_gain_makes_a_square_fit_worth_three_partial_ones() -> None:
    assert (gain(0), gain(1), gain(2)) == (0.0, 1.0, 3.0)


def test_the_ideal_ordering_scores_one() -> None:
    assert graded_ndcg(["a", "b", "c", "e", "d"], GRADES) == pytest.approx(1.0)


def test_a_worse_ordering_of_the_same_films_scores_less() -> None:
    best = graded_ndcg(["a", "b", "c"], GRADES, k=3)
    worse = graded_ndcg(["c", "b", "a"], GRADES, k=3)
    assert worse < best


def test_ndcg_matches_a_hand_computation() -> None:
    # Top 2 are a film graded 1 and an unjudged film; the ideal top 2 is 2, 2.
    expected = (1.0 / math.log2(2)) / (3.0 / math.log2(2) + 3.0 / math.log2(3))
    assert graded_ndcg(["c", "zz"], GRADES, k=2) == pytest.approx(expected)


def test_unjudged_films_gain_nothing_and_are_counted_as_holes() -> None:
    assert graded_ndcg(["x", "y"], GRADES) == 0.0
    assert holes(["x", "a", "y"], GRADES) == 2
    assert holes(["a", "d"], GRADES) == 0  # a judged 0 is not a hole


def test_a_mood_with_no_relevant_film_scores_zero_not_an_error() -> None:
    assert graded_ndcg(["a"], {"a": 0}) == 0.0
    assert graded_ndcg(["a"], {}) == 0.0


def test_precision_counts_grades_at_or_above_the_floor() -> None:
    ranked = ["a", "c", "d", "x", "b", "e"]
    assert precision_at(ranked, GRADES, floor=1) == pytest.approx(4 / 6)
    assert precision_at(ranked, GRADES, floor=2) == pytest.approx(2 / 6)


def test_bootstrap_interval_contains_the_mean_and_is_reproducible() -> None:
    values = [0.1, 0.4, 0.5, 0.9, 0.3, 0.6]
    lo, hi = bootstrap_ci(values)
    assert lo < sum(values) / len(values) < hi
    assert bootstrap_ci(values) == (lo, hi)


def test_moods_are_distinct_and_the_hand_ones_match_the_notebook() -> None:
    from scripts.eval_gate import gold_cases

    moods = load_moods()
    everything = (
        moods["hand"] + moods["pooled"] + moods["null"] + moods["title"] + moods["constraint"]
    )
    assert len(everything) == len(set(everything))
    assert moods["hand"] == [case["mood"] for case in gold_cases()]
    assert len(moods["pooled"]) >= 30


@pytest.mark.skipif(not JUDGMENTS_FILE.exists(), reason="no judgments committed")
def test_judgments_are_well_formed() -> None:
    raw = json.loads(JUDGMENTS_FILE.read_text())
    assert raw["judge"], "the file must say who judged"
    moods = load_moods()
    known_moods = set(moods["hand"] + moods["pooled"] + moods["title"] + moods["constraint"])
    corpus_ids = {m["imdb_id"] for m in load_corpus()}
    judgments = load_judgments()
    assert set(judgments) <= known_moods
    for mood, rows in raw["judgments"].items():
        ids = [row["imdb_id"] for row in rows]
        assert len(ids) == len(set(ids)), f"duplicate film under {mood!r}"
        assert set(ids) <= corpus_ids, f"film not in the corpus under {mood!r}"
        assert {row["grade"] for row in rows} <= {0, 1, 2}


@pytest.mark.skipif(not JUDGMENTS_FILE.exists(), reason="no judgments committed")
def test_every_scoreable_mood_was_judged() -> None:
    moods = load_moods()
    judgments = load_judgments()
    missing = [m for m in moods["hand"] + moods["pooled"] if not judgments.get(m)]
    assert not missing, f"moods with no judgments: {missing}"


def test_every_arm_goes_through_the_request_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """The deterministic arms once called the search directly and skipped pool
    widening, so they measured a ranker nobody is served (#142)."""
    import app.services.recommender as recommender
    import app.services.unified_recommender as unified

    calls: list[dict[str, Any]] = []

    def fake_request_path(**kwargs: Any) -> list[dict[str, Any]]:
        calls.append(kwargs)
        return [{"imdb_id": "tt1"}]

    monkeypatch.setattr(recommender, "recommend_movies_advanced", fake_request_path)
    monkeypatch.setattr(unified, "recommend_unified_semantic", lambda **kwargs: kwargs["items"])
    rankers = graded_eval.make_rankers()
    rankers["semantic"]("a mood")
    rankers["unified"]("a mood")
    rankers["served"]("a mood", "unified", 3)
    assert [c["temperature"] for c in calls] == [0.0, 0.0, 1.0]
    assert [c.get("keep_internal", False) for c in calls] == [False, True, True]


def test_as_of_ranks_over_the_films_present_on_that_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """Growth adds unjudged films; a dated catalogue keeps them out of a
    comparison of rankers (#144)."""
    import numpy as np

    import app.services.corpus as corpus_mod
    import app.services.unified_recommender as unified

    films = [
        {"imdb_id": "tt1", "title": "Old", "added_on": "2026-08-16"},
        {"imdb_id": "tt2", "title": "Grown", "added_on": "2026-12-01"},
        {"imdb_id": "tt3", "title": "Older", "added_on": "2026-08-16"},
    ]
    vectors = np.eye(3, dtype=np.float32)
    monkeypatch.setattr(corpus_mod, "get_corpus_and_embeddings", lambda: (films, vectors))
    monkeypatch.setattr(corpus_mod, "_RUNTIME_CACHE", {})
    monkeypatch.setattr(unified, "_CORPUS_STATS_CACHE", {})

    corpus, embeddings = graded_eval.load_ranking_inputs("2026-11-20")
    assert [m["imdb_id"] for m in corpus] == ["tt1", "tt3"]
    assert embeddings.tolist() == [[1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]
    assert corpus_mod._RUNTIME_CACHE["corpus"] == corpus  # what the request path will read
    assert len(graded_eval.load_ranking_inputs()[0]) == 3


def test_every_corpus_film_says_when_it_was_added() -> None:
    corpus = load_corpus()
    if not corpus:
        pytest.skip("corpus not built in this environment")
    unspoken = [m["title"] for m in corpus if not m.get("original_language")]
    assert not unspoken, f"films without original_language: {unspoken[:5]}"
    undated = [m["title"] for m in corpus if not m.get("added_on")]
    assert not undated, f"films without added_on: {undated[:5]}"
