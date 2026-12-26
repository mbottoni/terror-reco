"""Reading a query into what it wants, what it excludes, and when."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from app.services import unified_recommender as ur
from app.services.query_understanding import Intent, aspect_scores, understand

TAGS = [
    "slasher",
    "very gory",
    "little to no gore",
    "campy",
    "horror comedy",
    "genuinely terrifying",
    "not too scary",
    "jump scares",
    "atmospheric",
    "zombies",
    "slow burn",
    "fast-paced",
    "korean horror",
    "outer space",
    "bleak",
    "melancholy",
    "ghosts",
]


def read(query: str) -> Intent:
    return understand(query, TAGS)


class TestWants:
    def test_a_tag_named_outright(self) -> None:
        assert read("campy slasher").want == {"campy": 1.0, "slasher": 1.0}

    def test_plain_words_for_a_tag(self) -> None:
        assert read("campy fun with lots of blood").want == {"campy": 1.0, "very gory": 1.0}
        assert "zombies" in read("a zombie movie").want

    def test_hyphens_and_tag_names_of_several_words(self) -> None:
        assert "slow burn" in read("slow-burn dread").want
        assert "outer space" in read("trapped in outer space").want

    def test_nothing_recognised_is_an_empty_intent(self) -> None:
        intent = read("something to watch tonight")
        assert not intent and intent.want == {} and intent.years is None

    def test_a_loose_phrase_counts_by_its_closeness(self) -> None:
        def matcher(phrases: list[str]) -> dict[str, tuple[str, float]]:
            return {p: ("ghosts", 0.8 if p == "spectral" else 0.3) for p in phrases}

        assert understand("spectral visitors", TAGS, matcher).want == {"ghosts": 0.8}

    def test_a_word_matched_exactly_is_not_also_matched_loosely(self) -> None:
        asked: list[str] = []

        def matcher(phrases: list[str]) -> dict[str, tuple[str, float]]:
            asked.extend(phrases)
            return {p: ("slasher", 0.9) for p in phrases}

        assert understand("very gory", TAGS, matcher).want == {"very gory": 1.0}
        assert asked == []


class TestExclusions:
    def test_no_gore_avoids_gore_and_wants_its_opposite(self) -> None:
        intent = read("scary but with no gore")
        assert intent.avoid == {"very gory"}
        assert intent.want == {"genuinely terrifying": 1.0, "little to no gore": 0.8}

    def test_not_a_comedy(self) -> None:
        intent = read("zombies but not a comedy")
        assert intent.want == {"zombies": 1.0} and intent.avoid == {"horror comedy"}

    def test_more_than_names_the_thing_wanted_less(self) -> None:
        intent = read("funny more than scary")
        assert "horror comedy" in intent.want and intent.avoid == {"genuinely terrifying"}

    def test_a_negation_stops_at_but_and_at_a_comma(self) -> None:
        assert read("not gory but campy").want.get("campy") == 1.0
        intent = read("no jump scares, just atmosphere")
        assert intent.avoid == {"jump scares"} and "atmospheric" in intent.want

    def test_a_tag_whose_name_starts_with_not_is_wanted_not_excluded(self) -> None:
        intent = read("a ghost story that is not too scary")
        assert "not too scary" in intent.want and "not too scary" not in intent.avoid


class TestDecades:
    @pytest.mark.parametrize(
        ("query", "years"),
        [
            ("80s slasher", (1980, 1989)),
            ("horror from the 1930s", (1930, 1939)),
            ("something from the 2020s", (2020, 2029)),
            ("the eighties", (1980, 1989)),
            ("the 20s", (2020, 2029)),
            ("slasher", None),
        ],
    )
    def test_decades(self, query: str, years: tuple[int, int] | None) -> None:
        assert read(query).years == years

    def test_the_decade_is_not_also_read_as_a_quality(self) -> None:
        assert read("80s slasher").want == {"slasher": 1.0}


def test_place_adjectives_add_the_country_for_keyword_matching() -> None:
    assert read("korean horror").extra_terms == ("korea",)
    assert read("slasher").extra_terms == ()


class TestPeople:
    PEOPLE = frozenset({"john carpenter", "vincent price", "guillermo del toro"})

    def test_a_full_name_from_the_credits_is_recognised(self) -> None:
        intent = understand("horror with Vincent Price", TAGS, known_people=self.PEOPLE)
        assert intent.people == ("vincent price",) and intent
        assert understand("Guillermo del Toro ghosts", TAGS, known_people=self.PEOPLE).people == (
            "guillermo del toro",
        )

    def test_a_first_name_alone_is_not_a_person(self) -> None:
        assert (
            understand("a film about a man called john", TAGS, known_people=self.PEOPLE).people
            == ()
        )

    def test_films_without_the_person_are_marked(self) -> None:
        films = [
            {"director": "John Carpenter", "actors": "Kurt Russell"},
            {"director": "Roger Corman", "actors": "Vincent Price, Hazel Court"},
            {"director": None},
        ]
        coverage, violates = aspect_scores(Intent(people=("vincent price",)), films)
        assert coverage == pytest.approx([0.0, 1.0, 0.0]) and violates == [True, False, True]


class TestAspectScores:
    FILMS = [
        {"tags": "campy, very gory", "year": 1985},
        {"tags": "campy", "year": 1985},
        {"tags": "very gory, bleak", "year": 2015},
        {"tags": "", "year": None},
    ]

    def test_coverage_is_the_share_of_what_was_asked_for(self) -> None:
        coverage, violates = aspect_scores(
            Intent(want={"campy": 1.0, "very gory": 1.0}), self.FILMS
        )
        assert coverage == pytest.approx([1.0, 0.5, 0.5, 0.0])
        assert violates == [False] * 4

    def test_an_avoided_tag_or_the_wrong_decade_is_a_violation(self) -> None:
        intent = Intent(want={"very gory": 1.0}, avoid=frozenset({"bleak"}), years=(1980, 1989))
        coverage, violates = aspect_scores(intent, self.FILMS)
        assert coverage == pytest.approx([1.0, 0.5, 0.5, 0.0])
        assert violates == [False, False, True, True]


class TestInTheRanker:
    """The ranker's side: caching, the penalty, and never failing a request."""

    @pytest.fixture(autouse=True)
    def small_vocabulary(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ur, "tag_definition_texts", lambda: (TAGS, [t + ": x" for t in TAGS]))
        monkeypatch.setattr(
            ur, "_embed_sbert", lambda texts: np.tile([1.0, 0, 0, 0], (len(texts), 1)).astype("f")
        )
        monkeypatch.setattr(ur, "_TAG_VECTOR_CACHE", {})
        ur._INTENT_CACHE.clear()

    def test_intent_is_cached_and_survives_a_broken_embedder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = ur.query_intent("80s slasher")
        assert first.years == (1980, 1989) and ur.query_intent("80s slasher") is first

        def broken(texts: list[str]) -> np.ndarray:
            raise RuntimeError("no model")

        monkeypatch.setattr(ur, "_embed_sbert", broken)
        assert not ur.query_intent("a query whose phrases need the model")

    def test_a_film_from_the_wrong_decade_ranks_below_one_from_the_right_one(self) -> None:
        def film(imdb_id: str, year: int) -> dict[str, Any]:
            return {
                "imdb_id": imdb_id,
                "title": imdb_id,
                "overview": "x",
                "tags": "slasher",
                "year": year,
            }

        items = [film("tt-wrong", 2015), film("tt-right", 1984)]
        ranked = ur.recommend_unified_semantic(
            mood="80s slasher", items=items, limit=2, temperature=0.0
        )
        assert [m["imdb_id"] for m in ranked] == ["tt-right", "tt-wrong"]

    def test_switched_off_it_reads_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ur, "QUERY_UNDERSTANDING", False)
        assert not ur.query_intent("80s slasher")


class TestStatedFacts:
    """Years, length and certification: facts the corpus holds (#145)."""

    @pytest.mark.parametrize(
        ("query", "years"),
        [
            ("horror after 2010", (2011, 9999)),
            ("zombies before 1980", (0, 1979)),
            ("horror from 2018", (2018, 2018)),
            ("found footage 2010 to 2015", (2010, 2015)),
            ("recent slasher", (2021, 9999)),
            ("new releases", (2021, 9999)),
            ("horror from the 2000s", (2000, 2009)),  # a decade, as before
            ("classic horror", None),  # no agreed cut-off: left to the search
        ],
    )
    def test_years(self, query: str, years: tuple[int, int] | None) -> None:
        assert understand(query, TAGS, this_year=2026).years == years

    @pytest.mark.parametrize(
        ("query", "runtime"),
        [
            ("short horror under 90 minutes", (0, 90)),
            ("less than 100 minutes", (0, 100)),
            ("a slow burn over 2 hours", (120, 9999)),
            ("something short", (0, 90)),
            ("anthology of short scary stories", None),
            ("a short film about ghosts", None),
        ],
    )
    def test_runtime(self, query: str, runtime: tuple[int, int] | None) -> None:
        assert read(query).runtime == runtime

    def test_certification_asked_for_and_ruled_out(self) -> None:
        assert read("PG-13 horror for teens").rated == {"PG-13"}
        assert read("something rated R").rated == {"R"}
        ruled_out = read("ghosts but not R-rated")
        assert ruled_out.not_rated == {"R"} and not ruled_out.rated

    @pytest.mark.parametrize(
        ("query", "asked", "ruled_out"),
        [
            ("ghost stories in Japanese", {"ja"}, set()),
            ("Spanish-language horror", {"es"}, set()),
            ("French language vampires", {"fr"}, set()),
            ("horror in Chinese", {"zh", "cn"}, set()),
            ("foreign horror", set(), {"en"}),
            ("zombies, subtitled", set(), {"en"}),
            ("a vampire film not in English", set(), {"en"}),
            ("slasher with no subtitles", {"en"}, set()),
            # Where a film is from, not what is spoken in it: left to the tags.
            ("Japanese ghost story", set(), set()),
            ("a haunting in Connecticut", set(), set()),
        ],
    )
    def test_language(self, query: str, asked: set[str], ruled_out: set[str]) -> None:
        intent = read(query)
        assert (intent.language, intent.not_language) == (asked, ruled_out)

    def test_a_fact_is_not_also_read_as_a_quality(self) -> None:
        assert read("short zombies").want == {"zombies": 1.0}

    def test_films_are_held_to_every_stated_fact(self) -> None:
        films = [
            {"year": "2019", "runtime": "85 min", "rated": "PG-13", "original_language": "en"},
            {"year": "2019", "runtime": "125 min", "rated": "R", "original_language": "ko"},
            {"year": "1975", "runtime": None, "rated": None, "original_language": None},
        ]

        def broken(query: str) -> list[bool]:
            return aspect_scores(understand(query, TAGS, this_year=2026), films)[1]

        assert broken("horror after 2010") == [False, False, True]
        assert broken("under 90 minutes") == [False, True, True]  # unknown length does not pass
        assert broken("PG-13 horror") == [False, True, True]
        assert broken("not R-rated") == [False, True, True]
        assert broken("horror in Korean") == [True, False, True]
        assert broken("foreign horror") == [True, False, True]  # unknown language does not pass

    def test_the_switch_restores_the_old_reading(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import app.services.query_understanding as qu

        monkeypatch.setattr(qu, "READ_FACTS", False)
        assert not read("short PG-13 horror after 2010, in French")
        assert read("horror from the 2000s").years == (2000, 2009)
