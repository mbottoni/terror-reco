"""Guards on how film text reaches the page.

Film data comes from TMDB/OMDb. Every fragment the detail modal builds used to
be raw string concatenation into ``innerHTML``, which renders wrong for any
title containing ``&`` or a quote and is an injection path as soon as that text
becomes user-influenced.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app.security import safe_url

# The results page's script, which builds the dialog's markup.
RESULTS_SCRIPT = Path(main_mod.TEMPLATES_DIR).parent / "static" / "results.js"

HOSTILE_TITLE = "<script>alert('xss')</script> & \"quotes\""


class TestNoRawInterpolation:
    def test_film_fields_are_never_concatenated_into_markup_unescaped(self) -> None:
        """Only ``imdb_id`` may be spliced in raw, and only because it is validated.

        ``isImdbId()`` rejects anything that is not ``tt<digits>``, which is a
        stronger guarantee than escaping. Every other field must go through
        ``esc()``, ``safeUrl()`` or the DOM API.
        """
        source = RESULTS_SCRIPT.read_text()
        raw = re.findall(r"\+\s*(?:m|f)\.(\w+)\s*\+", source)
        offenders = sorted({field for field in raw if field != "imdb_id"})
        assert not offenders, f"film fields concatenated into markup unescaped: {offenders}"

    def test_the_escaping_helpers_exist(self) -> None:
        source = RESULTS_SCRIPT.read_text()
        for helper in ("function esc(", "function safeUrl(", "function isImdbId("):
            assert helper in source


class TestResultsPageRendering:
    @pytest.fixture()
    def _hostile_film(self, monkeypatch: pytest.MonkeyPatch) -> None:
        film: dict[str, Any] = {
            "imdb_id": "tt0000001",
            "title": HOSTILE_TITLE,
            "overview": "A plot with <b>markup</b> in it.",
            "poster_url": "javascript:alert(1)",
            "director": "Ridley & Tony",
            "keywords": "isolation",
            "year": "1979",
        }

        def _fake(**kwargs: Any) -> list[dict[str, Any]]:
            return [film]

        monkeypatch.setattr(main_mod, "recommend_movies_advanced", _fake)

    def test_hostile_film_text_is_escaped_server_side(
        self, client: TestClient, _hostile_film: Any
    ) -> None:
        resp = client.get("/recommend", params={"mood": "anything", "strategy": "semantic"})
        assert resp.status_code == 200
        # Jinja escapes it in the card markup and JSON-escapes it in the page
        # data; either way the raw tag must not survive into the document.
        assert "<script>alert" not in resp.text

    def test_a_hostile_poster_url_never_reaches_an_attribute(
        self, client: TestClient, _hostile_film: Any
    ) -> None:
        """The URL may appear as JS *data* -- it must not appear as a *URL*.

        ``safeUrl()`` gates it client-side before any assignment to ``.src``,
        and the ``safe_url`` Jinja filter gates the server-rendered card.
        """
        resp = client.get("/recommend", params={"mood": "anything", "strategy": "semantic"})
        assert 'src="javascript:' not in resp.text
        assert 'href="javascript:' not in resp.text
        # With no usable poster the card must fall back to the placeholder.
        assert "card-no-poster" in resp.text


class TestSafeUrl:
    """Autoescaping protects text, not URL schemes -- this covers the gap."""

    @pytest.mark.parametrize(
        "url",
        [
            "https://image.tmdb.org/t/p/w500/abc.jpg",
            "http://example.com/poster.jpg",
            "/static/assets/spooky.gif",
        ],
    )
    def test_allows_http_and_same_origin(self, url: str) -> None:
        assert safe_url(url) == url

    @pytest.mark.parametrize(
        "url",
        [
            "javascript:alert(1)",
            "JavaScript:alert(1)",
            "  javascript:alert(1)  ",
            "data:text/html;base64,PHNjcmlwdD4=",
            "vbscript:msgbox(1)",
            "//evil.example.com/poster.jpg",  # protocol-relative: another origin
            "",
            None,
        ],
    )
    def test_rejects_everything_else(self, url: str | None) -> None:
        assert safe_url(url) == ""


class TestResultsAccessibility:
    """Cards are operable from the keyboard and the modal is a real dialog."""

    @pytest.fixture()
    def page(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> str:
        film: dict[str, Any] = {
            "imdb_id": "tt0000002",
            "title": "A Film",
            "overview": "Plot.",
            "poster_url": "https://example.com/p.jpg",
            "keywords": "isolation",
            "year": "1979",
        }
        monkeypatch.setattr(main_mod, "recommend_movies_advanced", lambda **kw: [film])
        resp = client.get("/recommend", params={"mood": "anything", "strategy": "semantic"})
        assert resp.status_code == 200
        return resp.text

    def test_a_card_opens_from_a_real_button_with_no_control_nested_in_it(self, page: str) -> None:
        """The card was role="button" with links inside it; the save and rate
        controls could not have gone there. The title is the button now."""
        card = page[page.index('<li class="card"') :]
        card = card[: card.index("</li>")]
        assert "role=" not in card[: card.index(">")]
        opener = card[card.index('<button type="button" class="card-open"') :]
        opener = opener[: opener.index("</button>")]
        assert 'aria-haspopup="dialog"' in opener and 'data-index="0"' in opener
        assert "<a " not in opener and opener.count("<button") == 1

    def test_modal_has_dialog_semantics(self, page: str) -> None:
        assert 'role="dialog"' in page
        assert 'aria-modal="true"' in page
        assert 'aria-labelledby="modal-title"' in page
        assert 'id="modal-title"' in page

    def test_modal_script_manages_focus(self, page: str) -> None:
        # Focus moves in on open, is trapped while open, and returns on close.
        for needle in (
            "_lastFocus.focus()",
            "e.key !== 'Tab'",
            "modal-dialog').focus()",
        ):
            assert needle in RESULTS_SCRIPT.read_text()


class TestPosterVariant:
    TMDB = "https://image.tmdb.org/t/p/w500/abc123.jpg"

    def test_rewrites_the_size_segment(self) -> None:
        from app.security import poster_variant

        assert poster_variant(self.TMDB, "w342") == "https://image.tmdb.org/t/p/w342/abc123.jpg"
        assert poster_variant(self.TMDB, "w185") == "https://image.tmdb.org/t/p/w185/abc123.jpg"

    @pytest.mark.parametrize(
        "url",
        ["https://m.media-amazon.com/images/M/x.jpg", "/static/p.jpg", "https://example.com/w500/"],
    )
    def test_leaves_other_hosts_alone(self, url: str) -> None:
        from app.security import poster_variant

        assert poster_variant(url, "w342") == url

    @pytest.mark.parametrize("url", ["javascript:alert(1)", "//evil.example/x.jpg", None, ""])
    def test_still_refuses_unsafe_urls(self, url: str | None) -> None:
        from app.security import poster_variant

        assert poster_variant(url, "w342") == ""

    def test_ignores_a_bogus_size(self) -> None:
        from app.security import poster_variant

        assert poster_variant(self.TMDB, "../../x") == self.TMDB

    def test_grid_cards_request_the_small_rendition(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        film: dict[str, Any] = {
            "imdb_id": "tt0000003",
            "title": "A Film",
            "overview": "Plot.",
            "poster_url": self.TMDB,
            "keywords": "isolation",
            "year": "1979",
        }
        monkeypatch.setattr(main_mod, "recommend_movies_advanced", lambda **kw: [film])
        page = client.get("/recommend", params={"mood": "x", "strategy": "semantic"}).text
        card = page[page.index('class="card-poster"') :]
        card = card[: card.index(">")]
        assert 'src="https://image.tmdb.org/t/p/w342/abc123.jpg"' in card
        assert "w500/abc123.jpg 500w" in card


def _form(client: Any, path: str, **fields: str) -> Any:
    """Post an auth form the way a browser would, with the page's own token."""
    token = re.search(r'name="csrf" value="([^"]+)"', client.get(path).text)
    assert token is not None
    return client.post(path, data={**fields, "csrf": token.group(1)}, follow_redirects=False)


def _register(client: Any, email: str) -> None:
    _form(
        client, "/auth/register", email=email, password="Passw0rd!x", confirm_password="Passw0rd!x"
    )


class TestCardActions:
    """Saving and rating from the card, not only from the dialog (#147)."""

    FILM = {"imdb_id": "tt0000001", "title": "The Film", "overview": "p", "keywords": "k"}

    @pytest.fixture(autouse=True)
    def _ranker(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import app.main as main_mod

        monkeypatch.setattr(main_mod, "recommend_movies_advanced", lambda **kw: [dict(self.FILM)])

    def _page(self, client: Any) -> str:
        resp = client.get("/recommend", params={"mood": "anything", "strategy": "semantic"})
        assert resp.status_code == 200
        return str(resp.text)

    def test_signed_out_the_control_is_a_sign_in_link_back_to_these_films(
        self, client: Any
    ) -> None:
        page = self._page(client)
        assert 'class="card-act card-rate' not in page
        link = re.search(r'<a class="card-act card-save" href="([^"]+)"', page)
        assert link is not None
        target = html.unescape(link.group(1))
        assert target.startswith("/auth/login?next=")
        back = parse_qs(urlparse(target).query)["next"][0]
        assert back.startswith("/recommend?") and "tt0000001" in back

    def test_signed_in_each_card_has_save_like_and_dislike(self, client: Any) -> None:
        _register(client, "a@example.com")
        markup = self._page(client)
        actions = markup[markup.index('<div class="card-actions" data-id="tt0000001">') :]
        actions = actions[: actions.index("</div>")]
        assert actions.count("<button") == 4
        for name in ("card-save", "card-like", "card-dislike", "card-seen"):
            assert name in actions
        assert actions.count("aria-label=") == 4 and "Sign in" not in actions


class TestSignInReturnsToTheResults:
    BACK = "/recommend?mood=x&ids=tt0000001"

    def _sign_in(self, client: Any, next_path: str) -> str:
        _register(client, "b@example.com")
        client.post("/auth/logout")
        client.get("/auth/login", params={"next": next_path})
        resp = _form(client, "/auth/login", email="b@example.com", password="Passw0rd!x")
        assert resp.status_code == 303
        return str(resp.headers["location"])

    def test_back_to_the_results_page(self, client: Any) -> None:
        assert self._sign_in(client, self.BACK) == self.BACK

    @pytest.mark.parametrize(
        "elsewhere",
        ["https://evil.example/recommend?x", "//evil.example/recommend?x", "/account", "/\\evil"],
    )
    def test_never_anywhere_else(self, client: Any, elsewhere: str) -> None:
        assert self._sign_in(client, elsewhere) == "/"
