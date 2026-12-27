import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BeforeValidator, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import Response

from .account import router as account_router
from .auth import get_current_user
from .auth import router as auth_router
from .db import get_db, init_db
from .email_verification import router as email_verification_router
from .google_auth import google_enabled
from .google_auth import router as google_router
from .history import router as history_router
from .history import save_history
from .middleware import RateLimitMiddleware, SecurityHeadersMiddleware
from .models import Impression, Interaction, MovieFeedback, SetFeedback, User, WatchlistItem
from .observability import configure_error_tracking, configure_logging
from .onboarding import router as onboarding_router
from .password_reset import router as password_reset_router
from .schemas import (
    FeedbackIn,
    FeedbackOut,
    InteractionIn,
    InteractionOut,
    SetFeedbackIn,
    SetFeedbackOut,
)
from .security import poster_variant, require_csrf, safe_url, session_csrf_token
from .seen import marked_seen, seen_ids
from .seen import router as seen_router
from .services.corpus import CorpusNotBuiltError
from .services.personalization import UserTaste, explain_by_liked_films, load_user_taste
from .services.providers import DEFAULT_REGION
from .services.recommender import (
    MAX_SHARED_FILMS,
    explain_match,
    films_by_ids,
    films_without_each_filter,
    recommend_movies_advanced,
    similar_movies,
    with_their_franchises,
)
from .services.unified_recommender import DEFAULT_WEIGHTS, recommend_unified_semantic
from .settings import get_settings
from .static_assets import CachedStaticFiles, static_url
from .stripe_payments import router as stripe_router
from .watchlist import public_router as public_list_router
from .watchlist import router as watchlist_router

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

settings = get_settings()
# Before anything logs: without this the app's INFO lines were dropped.
configure_logging(settings.LOG_LEVEL)
configure_error_tracking(settings)


def _warm_model_and_corpus() -> None:
    """Load the model and the corpus before the first request needs them.

    Every step is best-effort: booting without the model (CI, offline) or
    without a corpus is deliberate, and /healthz reports the latter.
    """
    log = logging.getLogger(__name__)
    try:
        from .services.unified_recommender import _get_sbert

        _get_sbert()
    except Exception:  # noqa: BLE001
        log.warning(
            "Could not pre-load sentence-transformer model at startup; "
            "it will be loaded lazily on the first request."
        )
    try:
        from .services.corpus import (
            get_corpus_and_embeddings,
            load_cached_embeddings,
            load_corpus,
        )

        # Only warm from a valid on-disk cache. Without one,
        # get_corpus_and_embeddings() would re-encode the whole corpus here
        # and hold up startup; that case stays lazy.
        if load_cached_embeddings(load_corpus()) is not None:
            corpus, _ = get_corpus_and_embeddings()
            log.info("Corpus warmed: %d films", len(corpus))
    except Exception:  # noqa: BLE001
        log.warning("Could not warm the corpus at startup", exc_info=True)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_db()
    _warm_model_and_corpus()
    yield


app = FastAPI(title=settings.APP_NAME, debug=settings.DEBUG, lifespan=lifespan)

_https_only = not settings.DEBUG
logger = logging.getLogger(__name__)
logger.info("DEBUG=%s, session https_only=%s", settings.DEBUG, _https_only)

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.SECRET_KEY,
    session_cookie=settings.SESSION_COOKIE_NAME,
    https_only=_https_only,
    same_site="lax",
    max_age=60 * 60 * 24 * 30,
)
# Added after the session middleware, so these wrap it: a rate-limited request
# is refused before any session or database work, and every response --
# including that refusal -- carries the security headers.
if settings.RATE_LIMIT_ENABLED:
    app.add_middleware(RateLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware, hsts=_https_only)
app.mount("/static", CachedStaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
# Autoescaping makes a value safe as text but says nothing about a URL scheme,
# so every poster URL rendered into a src/href goes through this first.
templates.env.filters["safe_url"] = safe_url
templates.env.globals["static_url"] = static_url


def public_url(request: Request, path: str) -> str:
    """Absolute URL for *path*: link previews need them, relative ones fail.

    Built from PUBLIC_BASE_URL (always set in production); in development the
    request's own origin stands in.
    """
    base = settings.PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    return f"{base}{path}"


def page_url(request: Request) -> str:
    """This page's canonical absolute URL, query string included."""
    query = f"?{request.url.query}" if request.url.query else ""
    return public_url(request, f"{request.url.path}{query}")


templates.env.globals["public_url"] = public_url
templates.env.globals["page_url"] = page_url

# Link-preview fetchers and crawlers. They load result pages without anyone
# looking at them, so they must not count as a film having been "shown".
_BOT_MARKERS = (
    "bot",
    "crawler",
    "spider",
    "preview",
    "facebookexternalhit",
    "slurp",
    "embedly",
    "whatsapp",
    "curl/",
    "python-requests",
    "httpx",
)


def looks_like_bot(request: Request) -> bool:
    agent = request.headers.get("user-agent", "").lower()
    return not agent or any(marker in agent for marker in _BOT_MARKERS)


templates.env.filters["poster_variant"] = poster_variant
# Every page embeds the session's CSRF token (see _base.html), so forms and
# fetch() calls on any page can send it back.
templates.env.globals["csrf_token"] = session_csrf_token
templates.env.globals["google_enabled"] = google_enabled
app.state.templates = templates


def _wants_json(request: Request) -> bool:
    """True for the JSON API, which must keep answering in JSON."""
    return request.url.path.startswith("/api/")


def _error_page(
    request: Request, *, status_code: int, icon: str, heading: str, message: str
) -> Response:
    resp: Response = templates.TemplateResponse(
        request,
        "error.html",
        {"icon": icon, "heading": heading, "message": message, "user": None},
        status_code=status_code,
    )
    return resp


@app.exception_handler(CorpusNotBuiltError)
async def _corpus_not_built_handler(request: Request, exc: Exception) -> Response:
    """A missing corpus is a deployment problem, not a bad query.

    ``/api/recommendations`` already turned this into a clean 503, but the HTML
    route let it escape as a 500 traceback -- so the same server-side condition
    looked like two different failures depending on which door you came in.
    ``/healthz`` reports it as ``degraded``; this makes the user-facing pages
    agree with the probe.
    """
    logger.error("Recommendation requested with no corpus: %s", exc)
    if _wants_json(request):
        return JSONResponse(status_code=503, content={"detail": str(exc)})
    return _error_page(
        request,
        status_code=503,
        icon="\U0001f9ea",
        heading="The film corpus is not available",
        message=(
            "Nothing is wrong with your search -- this server has no film data loaded "
            "yet. It is a deployment problem on our side, not something you can fix by "
            "trying a different mood."
        ),
    )


@app.exception_handler(StarletteHTTPException)
async def _http_exception_handler(request: Request, exc: Exception) -> Response:
    """Render 404s as a page; everything else keeps its default behaviour."""
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 404 and not _wants_json(request):
        return _error_page(
            request,
            status_code=404,
            icon="\U0001f573\ufe0f",
            heading="Page not found",
            message="That page does not exist. It may have been moved or never existed.",
        )
    return await http_exception_handler(request, exc)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception) -> Response:
    """Last resort: an HTML page instead of a bare plain-text 500."""
    logger.exception("Unhandled error serving %s", request.url.path)
    if _wants_json(request):
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})
    return _error_page(
        request,
        status_code=500,
        icon="\U0001f480",
        heading="Something went wrong",
        message="An unexpected error occurred. It has been logged.",
    )


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    """Liveness/readiness probe.

    Reports corpus availability so a deploy that shipped without one is
    visible from the platform rather than only from a failing user request.
    """
    from .services.corpus import get_corpus_and_embeddings

    try:
        corpus, embeddings = get_corpus_and_embeddings()
        corpus_ok = bool(corpus) and embeddings.shape[0] == len(corpus)
        return {
            "status": "ok" if corpus_ok else "degraded",
            "corpus_films": len(corpus),
            "embeddings_ready": corpus_ok,
        }
    except Exception as exc:  # noqa: BLE001 - a probe must always answer
        return {"status": "degraded", "corpus_films": 0, "error": str(exc)}


_CATALOGUE_CACHE: dict[str, Any] = {}
SHOWCASE_SIZE = 8


def _catalogue() -> dict[str, Any]:
    """What the home page says about the corpus, and a shelf of well-known
    films to start from. Each shelf film links to a search by its id
    (`like=`), so nothing has to recognise its title. Decoration: any
    failure yields an empty shelf, never a broken home page."""
    import random

    try:
        from .services.corpus import get_corpus_and_embeddings

        corpus, _ = get_corpus_and_embeddings()
        if _CATALOGUE_CACHE.get("corpus") is not corpus:
            years = sorted(
                int(str(m["year"])[:4]) for m in corpus if str(m.get("year") or "")[:4].isdigit()
            )

            def votes(movie: dict[str, Any]) -> int:
                raw = str(movie.get("imdbVotes") or "0").replace(",", "")
                return int(raw) if raw.isdigit() else 0

            pool = [
                {k: movie[k] for k in ("title", "poster_url", "imdb_id")}
                for movie in sorted(corpus, key=votes, reverse=True)[:120]
                if movie.get("imdb_id") and safe_url(movie.get("poster_url") or "")
            ]
            _CATALOGUE_CACHE.update(
                corpus=corpus,
                count=len(corpus),
                first_year=years[0] if years else None,
                last_year=years[-1] if years else None,
                pool=pool,
            )
        pool = _CATALOGUE_CACHE["pool"]
        return {
            "count": _CATALOGUE_CACHE["count"],
            "first_year": _CATALOGUE_CACHE["first_year"],
            "last_year": _CATALOGUE_CACHE["last_year"],
            "shelf": random.sample(pool, min(SHOWCASE_SIZE, len(pool))),
        }
    except Exception:  # noqa: BLE001
        logger.warning("Could not build the home page shelf", exc_info=True)
        return {"count": 0, "first_year": None, "last_year": None, "shelf": []}


@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    user: User | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    from .stripe_payments import supporter_since

    flash = request.session.pop("flash", None)
    flash_type = request.session.pop("flash_type", "success")
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "flash": flash,
            "flash_type": flash_type,
            "user": user,
            # Someone who has already given is thanked, not asked again.
            "supporter": supporter_since(db, user) is not None,
            "catalogue": _catalogue(),
            "watch_region": visitor_region(request),
        },
    )


def _load_taste(db: Session, user: User | None) -> UserTaste:
    """Look up a signed-in user's taste, degrading to neutral on any failure."""
    if not user or not settings.PERSONALIZATION_ENABLED:
        return UserTaste()
    try:
        from .services.corpus import load_corpus

        return load_user_taste(db, user.id, load_corpus())
    except Exception:  # noqa: BLE001 - personalisation must never break search
        logging.getLogger(__name__).warning("Could not load user taste", exc_info=True)
        return UserTaste()


def refine_context(
    *,
    mood: str,
    strategy: str,
    min_year: int | None,
    max_year: int | None,
    min_rating: float | None,
    limit: int,
    english: bool,
    tilt: str | None = None,
    years: list[int] | None = None,
    stream_region: str | None = None,
) -> dict[str, Any]:
    """What the results page needs to adjust a search without starting over.

    ``params`` are the active, non-default query parameters (never ``seed``:
    refining wants a fresh draw). Each chip names one active filter and links
    to the same search without it. ``shuffle_url`` repeats the search as is.
    ``suggestions`` are one-click nudges ("Older", "More obscure") relative to
    the films on screen; *years* are those films' release years.
    """
    from statistics import median
    from urllib.parse import urlencode

    params: dict[str, str] = {"mood": mood, "strategy": strategy}
    labels: dict[str, str] = {}
    if min_year is not None:
        params["min_year"] = str(min_year)
        labels["min_year"] = f"From {min_year}"
    if max_year is not None:
        params["max_year"] = str(max_year)
        labels["max_year"] = f"Up to {max_year}"
    if min_rating is not None:
        params["min_rating"] = f"{min_rating:g}"
        labels["min_rating"] = f"IMDb {min_rating:g}+"
    if english:
        params["english"] = "1"
        labels["english"] = "English only"
    if stream_region:
        params["stream"] = "1"
        labels["stream"] = f"Streaming in {stream_region}"
    if limit != DEFAULT_RESULT_LIMIT:
        params["limit"] = str(limit)
        labels["limit"] = f"{limit} results"
    if tilt in TILT_POPULARITY:
        params["tilt"] = str(tilt)
        labels["tilt"] = TILT_LABELS[str(tilt)]

    def url(changes: dict[str, str | None]) -> str:
        merged = {**params, **{k: v for k, v in changes.items() if v is not None}}
        for key, value in changes.items():
            if value is None:
                merged.pop(key, None)
        return "/recommend?" + urlencode(merged)

    suggestions: list[dict[str, str]] = []
    if years:
        middle = int(median(years))
        # "Older" means older than what is on screen, not older than some
        # fixed year: on a page of 1970s films it should reach further back.
        # A bound that would contradict the opposite filter drops that filter.
        older: dict[str, str | None] = {"max_year": str(middle - 1)}
        if min_year is not None and min_year > middle - 1:
            older["min_year"] = None
        newer: dict[str, str | None] = {"min_year": str(middle + 1)}
        if max_year is not None and max_year < middle + 1:
            newer["max_year"] = None
        suggestions.append(
            {"label": "Older", "url": url(older), "title": f"Films from before {middle}"}
        )
        suggestions.append(
            {"label": "Newer", "url": url(newer), "title": f"Films from after {middle}"}
        )
    for value, label in TILT_LABELS.items():
        if value != tilt:
            # The popularity signal only exists in the unified ranking.
            suggestions.append(
                {
                    "label": label,
                    "url": url({"tilt": value, "strategy": "unified"}),
                    "title": TILT_TITLES[value],
                }
            )

    chips = [
        {
            "key": key,
            "label": label,
            "remove_url": "/recommend?" + urlencode({k: v for k, v in params.items() if k != key}),
        }
        for key, label in labels.items()
    ]
    return {
        "clear_url": "/recommend?" + urlencode({"mood": mood, "strategy": strategy}),
        "params": {k: v for k, v in params.items() if k != "mood"},
        "chips": chips,
        "suggestions": suggestions,
        "shuffle_url": "/recommend?" + urlencode(params),
    }


DEFAULT_RESULT_LIMIT = 6


def visitor_region(request: Request, asked: str | None = None) -> str:
    """Where this visitor watches films: the region they asked for (which is
    then remembered for the session), else the one remembered, else a guess
    from the browser's language. The guess is often wrong (an English-language
    browser anywhere reads as US), which is why it can be corrected."""
    from .services.providers import REGIONS, region_from_accept_language

    if asked:
        # Kept as asked even when it is not a stored region: the caller then
        # finds nothing for it, which is the truth.
        if asked.upper() in REGIONS:
            request.session["region"] = asked.upper()
        return asked.upper()
    stored = request.session.get("region")
    if stored in REGIONS:
        return str(stored)
    return region_from_accept_language(request.headers.get("accept-language"))


def _blank_to(default: Any) -> BeforeValidator:
    return BeforeValidator(lambda v: default if isinstance(v, str) and not v.strip() else v)


# A browser submits every field of a GET form, filled in or not, so the home
# page's search arrives as ``min_year=&max_year=&min_rating=``. Read literally,
# an empty string is not a number and the whole search was answered with a 422.
# A filter left blank means "no filter".
_BLANK_IS_UNSET = _blank_to(None)
_BLANK_IS_DEFAULT_LIMIT = _blank_to(DEFAULT_RESULT_LIMIT)
# The bounds sit on the inner type: placed on the optional one, they are
# applied to the None a blank field becomes.
_Year = Annotated[int, Field(ge=1900, le=2100)]
_Rating = Annotated[float, Field(ge=0, le=10)]

# One-click nudges to how much fame counts. The value replaces the unified
# ranking's popularity weight (0.20 by default). Measured on the corpus: the
# median IMDb vote count of results is about 136k at 0.0, 194k at the default
# and 271k at 0.45.
TILT_POPULARITY: dict[str, float] = {"obscure": 0.0, "mainstream": 0.45}
TILT_LABELS: dict[str, str] = {"mainstream": "More mainstream", "obscure": "More obscure"}
TILT_TITLES: dict[str, str] = {
    "mainstream": "Favour widely seen films",
    "obscure": "Stop favouring widely seen films",
}

# Valid strategy values accepted by the UI. Both search the local corpus; an
# unknown value (including the retired "keyword") falls back to the default.
STRATEGY_LABELS: dict[str, str] = {
    "semantic": "Semantic Search",
    "unified": "Unified (AI + Diversity)",
}


# Bumped by hand whenever the text of the privacy page changes.
PRIVACY_UPDATED = "20 November 2026"


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    """Browsers ask for this path whatever the page links to (and so do feed
    readers and bookmarks), so it is served here and not only under /static."""
    return FileResponse(
        STATIC_DIR / "favicon.ico",
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/film/{imdb_id}", response_class=HTMLResponse)
async def film_page(
    imdb_id: str,
    request: Request,
    region: str | None = Query(default=None, min_length=2, max_length=2),
    user: User | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """One film: what the dialog on a results page shows, at an address of
    its own. Read from the corpus and the providers snapshot; no network.
    A film that is not in the corpus (or has left it) answers 404."""
    from .services.providers import REGIONS, providers_for

    found = await run_in_threadpool(films_by_ids, [imdb_id])
    if not found:
        raise HTTPException(status_code=404, detail="No such film")
    film = found[0]
    chosen = visitor_region(request, region)
    year = str(film.get("year") or "")[:4]
    rating, saved = 0, False
    if user:
        row = (
            db.query(MovieFeedback.rating)
            .filter(MovieFeedback.user_id == user.id, MovieFeedback.imdb_id == imdb_id)
            .first()
        )
        rating = row.rating if row else 0
        saved = (
            db.query(WatchlistItem.id)
            .filter(WatchlistItem.user_id == user.id, WatchlistItem.imdb_id == imdb_id)
            .first()
            is not None
        )
    return templates.TemplateResponse(
        request,
        "film.html",
        {
            "film": film,
            "year": year,
            "tags": [t.strip() for t in str(film.get("tags") or "").split(",") if t.strip()],
            "providers": providers_for(imdb_id, chosen),
            "watch_region": chosen,
            "regions": list(REGIONS),
            "similar": await run_in_threadpool(similar_movies, imdb_id=imdb_id, limit=6),
            # The search the title detector reads as "films like this one".
            "like_url": "/recommend?" + urlencode({"like": imdb_id, "via": "film"}),
            "rating": rating,
            "saved": saved,
            "seen": user is not None and imdb_id in marked_seen(db, user),
            "user": user,
        },
    )


@app.get("/sitemap.xml", include_in_schema=False)
async def sitemap(request: Request) -> Response:
    """The home page and every film page. Result pages are left out: they
    are searches, and each is a random draw."""
    from .services.corpus import get_corpus_and_embeddings

    try:
        corpus, _ = await run_in_threadpool(get_corpus_and_embeddings)
    except CorpusNotBuiltError:
        corpus = []
    paths = ["/"] + [f"/film/{m['imdb_id']}" for m in corpus if m.get("imdb_id")]
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"<url><loc>{public_url(request, path)}</loc></url>\n" for path in paths)
        + "</urlset>\n"
    )
    return Response(
        body, media_type="application/xml", headers={"Cache-Control": "public, max-age=86400"}
    )


@app.get("/robots.txt", include_in_schema=False)
def robots(request: Request) -> Response:
    """Film pages are for search engines; searches and accounts are not."""
    body = (
        "User-agent: *\n"
        "Disallow: /recommend\nDisallow: /api/\nDisallow: /auth/\nDisallow: /account\n"
        f"Sitemap: {public_url(request, '/sitemap.xml')}\n"
    )
    return Response(body, media_type="text/plain")


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page(request: Request, user: User | None = Depends(get_current_user)) -> HTMLResponse:
    """What the site stores and how to remove it. Google's OAuth consent
    screen requires a public URL for this before it can leave testing."""
    return templates.TemplateResponse(
        request, "privacy.html", {"user": user, "updated": PRIVACY_UPDATED}
    )


_FILM_ID = re.compile(r"tt\d{5,10}")
# `like=`: up to three films named by id.
_LIKE = re.compile(r"tt\d{5,10}(,tt\d{5,10}){0,2}")
# Where a search by film came from, when the link says so (`via=`).
_SOURCES = frozenset({"suggest", "shelf", "film"})


def query_with_films(mood: str, like: str | None) -> str:
    """The text that gets ranked: the ids from `like=`, then the words.

    A film's id in the query is read by the title detector as that film, with
    no guessing, so the rest of the request path is the same as for a typed
    "like Hereditary but less bleak"."""
    mood = mood.strip()
    if like:
        if not _LIKE.fullmatch(like):
            raise HTTPException(status_code=422, detail="`like` takes a film's IMDb id.")
        named = like.split(",")
        if len(films_by_ids(named)) != len(set(named)):
            raise HTTPException(status_code=404, detail="We do not have that film.")
        mood = " ".join([*named, mood])
    if not mood:
        raise HTTPException(status_code=422, detail="Describe a mood or pick a film.")
    return mood


def split_films_from(query: str) -> tuple[list[dict[str, Any]], str]:
    """The films a query names by id, and its other words, for display."""
    words = query.split()
    films = films_by_ids([w for w in words if _FILM_ID.fullmatch(w)])
    known = {f["imdb_id"] for f in films}
    return films, " ".join(w for w in words if w not in known)


def _titled(film: dict[str, Any]) -> str:
    year = str(film.get("year") or "")[:4]
    return f"{film.get('title')} ({year})" if year else str(film.get("title"))


def readable_query(query: str) -> str:
    """A query as a person would write it: "tt0077651 but slower" becomes
    "like Halloween (1978) but slower". Display only; never breaks a page."""
    try:
        films, words = split_films_from(query)
    except Exception:  # noqa: BLE001
        return query
    return " ".join([*(f"like {_titled(f)}" for f in films), words]).strip()


templates.env.filters["readable_query"] = readable_query


def _unrecognised_title(mood: str) -> str | None:
    """A film the query asks about that the catalogue lacks; see
    `title_reference.unrecognised_title`. Display only."""
    try:
        from .services.corpus import get_corpus_and_embeddings
        from .services.title_reference import unrecognised_title

        return unrecognised_title(mood, get_corpus_and_embeddings()[0])
    except Exception:  # noqa: BLE001
        logger.warning("Could not check the query for a missing title", exc_info=True)
        return None


def _named_films(mood: str) -> list[str]:
    """Titles the query names ("like Hereditary"), for the note above the
    results. The search itself resolves them again; this is display only and
    must never break the page."""
    try:
        from .services.corpus import get_corpus_and_embeddings
        from .services.title_reference import find_title_references

        corpus, _ = get_corpus_and_embeddings()
        reference = find_title_references(mood, corpus)
        return list(reference.titles) if reference else []
    except Exception:  # noqa: BLE001
        logger.warning("Could not check the query for film titles", exc_info=True)
        return []


def _strategy_and_tilt(strategy: str | None, tilt: str | None) -> tuple[str, str | None]:
    """The strategy a request gets: unknown values fall back to the default,
    and a tilt needs the unified ranking, the only one with a popularity signal."""
    default_strategy = "unified" if settings.USE_UNIFIED_RECOMMENDER else "semantic"
    strategy_key = strategy if strategy in STRATEGY_LABELS else default_strategy
    tilt = tilt if tilt in TILT_POPULARITY else None
    return ("unified" if tilt else strategy_key), tilt


async def _rank_films(
    *,
    mood: str,
    strategy_key: str,
    limit: int,
    min_year: int | None,
    max_year: int | None,
    min_rating: float | None,
    english: bool,
    seed: int | None,
    tilt: str | None,
    taste: UserTaste,
    just_seen: set[str],
    stream_region: str | None = None,
    hidden: set[str] | None = None,
) -> list[dict[str, Any]]:
    """The films for a search. The results page and ``/api/recommendations``
    both call this, so the API is the page's data and cannot drift from it.

    Both stages are CPU-bound (sbert forward pass + numpy) and do no I/O, so
    they run in a worker thread; on the event loop they would block every
    other request for the duration.
    """
    temperature = 0.0 if seed is not None else 1.0
    if strategy_key != "unified":
        semantic: list[dict[str, Any]] = await run_in_threadpool(
            recommend_movies_advanced,
            mood=mood,
            limit=limit,
            min_year=min_year,
            max_year=max_year,
            min_rating=min_rating,
            english_only=english,
            stream_region=stream_region,
            seed=seed,
            temperature=temperature,
            demote_ids=just_seen,
            hidden_ids=hidden,
        )
        return semantic

    # Full pipeline: corpus semantic search, then unified re-ranking with MMR.
    pool = await run_in_threadpool(
        recommend_movies_advanced,
        mood=mood,
        limit=max(limit * 10, 60),
        min_year=min_year,
        max_year=max_year,
        min_rating=min_rating,
        english_only=english,
        stream_region=stream_region,
        seed=seed,
        temperature=temperature,
        hidden_ids=hidden,
        keep_internal=True,  # preserves _embedding_row so unified reuses cached vectors
    )
    weights = dict(settings.UNIFIED_WEIGHTS) if settings.UNIFIED_WEIGHTS else None
    if tilt:
        weights = {**(weights or DEFAULT_WEIGHTS), "popularity": TILT_POPULARITY[tilt]}
    if taste.taste_vector is not None:
        # Blend the taste signal in without renormalising the others: it
        # is an additive nudge, not a replacement for relevance.
        weights = dict(weights or DEFAULT_WEIGHTS)
        weights["taste"] = settings.PERSONALIZATION_TASTE_WEIGHT

    unified: list[dict[str, Any]] = await run_in_threadpool(
        recommend_unified_semantic,
        mood=mood,
        items=pool,
        limit=limit,
        diversity_lambda=settings.UNIFIED_DIVERSITY_LAMBDA,
        weights=weights,
        seed=seed,
        temperature=temperature,
        taste_vector=taste.taste_vector,
        demote_ids=taste.demote_ids | just_seen,
        use_cross_encoder=settings.UNIFIED_USE_CROSS_ENCODER,
    )
    return unified


# The film fields the results page's dialog shows.
_DIALOG_FIELDS = (
    "title",
    "overview",
    "poster_url",
    "imdb_id",
    "year",
    "vote_average",
    "genre",
    "director",
    "actors",
    "writer",
    "runtime",
    "language",
    "country",
    "rated",
    "awards",
)


@app.get("/recommend", response_class=HTMLResponse)
async def ui_recommendations(
    request: Request,
    mood: str = Query(default="", max_length=600),
    like: Annotated[
        str | None,
        _BLANK_IS_UNSET,
        Query(description="IMDb id of a film to find films like"),
    ] = None,
    via: str | None = Query(default=None, max_length=16, description="where the link was"),
    strategy: str | None = Query(default=None),
    min_year: Annotated[_Year | None, _BLANK_IS_UNSET, Query()] = None,
    max_year: Annotated[_Year | None, _BLANK_IS_UNSET, Query()] = None,
    min_rating: Annotated[_Rating | None, _BLANK_IS_UNSET, Query()] = None,
    limit: Annotated[int, _BLANK_IS_DEFAULT_LIMIT, Query(ge=1, le=20)] = DEFAULT_RESULT_LIMIT,
    english: Annotated[int | None, _BLANK_IS_UNSET, Query()] = None,
    stream: Annotated[
        int | None, _BLANK_IS_UNSET, Query(description="1: only films streaming in the region")
    ] = None,
    region: Annotated[
        str | None, _BLANK_IS_UNSET, Query(min_length=2, max_length=2, description="e.g. GB")
    ] = None,
    seed: Annotated[
        int | None,
        _BLANK_IS_UNSET,
        Query(description="reproducible results; also disables sampling noise"),
    ] = None,
    tilt: str | None = Query(
        default=None, description="'mainstream' or 'obscure': how much popularity counts"
    ),
    ids: str | None = Query(
        default=None,
        max_length=400,
        description="comma-separated IMDb ids: show exactly these films (shared links)",
    ),
    after: str | None = Query(
        default=None,
        max_length=400,
        description="comma-separated IMDb ids already on screen: keep them and add the next films",
    ),
    user: User | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    mood = query_with_films(mood, like)
    strategy_key, tilt = _strategy_and_tilt(strategy, tilt)
    watch_region = visitor_region(request, region)
    stream_region = watch_region if stream else None

    # A shared link names the films themselves. A seed cannot do this job:
    # the set on screen is a random draw, possibly personalised, and replaying
    # a seed gives the recipient a different one.
    shared = await run_in_threadpool(films_by_ids, ids.split(",")) if ids else []

    # A repeat of the same search should bring different films. Not applied
    # to a seeded request, which must stay reproducible.
    just_seen = recently_shown(request, mood) if seed is None and not shared else set()

    # "Show more": the films already on screen stay, in their order, and the
    # ranking is asked for the next ones. They are named in the link because
    # the page is a random draw; a second request could not reproduce it.
    kept = await run_in_threadpool(films_by_ids, after.split(",")) if after and not shared else []
    # Films this user has seen are left out, unless they turned that off.
    hidden = seen_ids(db, user) if user and user.hide_seen and not shared else set()
    wanted = min(limit, MAX_SHARED_FILMS - len(kept))
    fresh: list[dict[str, Any]] = []

    if shared:
        movies = shared
    elif wanted <= 0:
        movies = kept
    else:
        # Not those films again, nor another entry of a franchise among them.
        off_page = await run_in_threadpool(with_their_franchises, kept) if kept else set()
        fresh = await _rank_films(
            mood=mood,
            strategy_key=strategy_key,
            limit=wanted,
            min_year=min_year,
            max_year=max_year,
            min_rating=min_rating,
            english=bool(english),
            seed=seed,
            tilt=tilt,
            taste=_load_taste(db, user) if strategy_key == "unified" else UserTaste(),
            just_seen=just_seen | off_page,
            stream_region=stream_region,
            hidden=hidden,
        )
        # Demoted films still fill a page when little else fits; here they must not.
        fresh = [m for m in fresh if str(m.get("imdb_id") or "") not in off_page]
        movies = kept + fresh

    if movies and seed is None and not shared:
        remember_shown(request, mood, movies)

    # When ranking was personalised, say which liked film a result resembles.
    # Like every other part of personalisation, this must never break search.
    if movies and not shared and strategy_key == "unified":
        try:
            taste_for_page = _load_taste(db, user)
            if taste_for_page.taste_vector is not None:
                from .services.corpus import get_corpus_and_embeddings

                corpus_now, embeddings_now = get_corpus_and_embeddings()
                because = explain_by_liked_films(
                    movies, taste_for_page.liked_ids, corpus_now, embeddings_now
                )
                for movie in movies:
                    movie["because_liked"] = because.get(str(movie.get("imdb_id") or ""))
        except Exception:  # noqa: BLE001
            logger.warning("Could not explain results by liked films", exc_info=True)

    # Nothing came back and filters were on: work out which filter did it, so
    # the page can say so instead of blaming the mood.
    relief: dict[str, int] = {}
    if not movies and (min_year or max_year or min_rating is not None or english or stream):
        try:
            relief = await run_in_threadpool(
                films_without_each_filter,
                min_year=min_year,
                max_year=max_year,
                min_rating=min_rating,
                english_only=bool(english),
                stream_region=stream_region,
            )
        except Exception:  # noqa: BLE001 - an explanation must never break the page
            relief = {}

    # Explain each result in the user's own words: which of the film's
    # keywords the query actually hit.
    from .services.providers import REGIONS, load_providers, streams_in

    for movie in movies:
        movie["match_terms"] = explain_match(mood, movie)
        movie["streams_on"] = streams_in(str(movie.get("imdb_id") or ""), watch_region)

    # Save history if logged in. Opening someone's shared set is not a search
    # the viewer made, so it is not recorded as one.
    # Nor is asking for more of the same search a new one.
    if user and not shared and not kept:
        save_history(db, user.id, mood, strategy_key, movies)
    # Load existing feedback for this user so the UI can show active states
    user_feedback: dict[str, int] = {}
    if user:
        rows = (
            db.query(MovieFeedback.imdb_id, MovieFeedback.rating)
            .filter(MovieFeedback.user_id == user.id)
            .all()
        )
        user_feedback = {r.imdb_id: r.rating for r in rows}

    saved_ids: list[str] = []
    if user:
        saved_ids = [
            row.imdb_id
            for row in db.query(WatchlistItem.imdb_id).filter(WatchlistItem.user_id == user.id)
        ]

    refine = refine_context(
        mood=mood,
        strategy=strategy_key,
        min_year=min_year,
        max_year=max_year,
        min_rating=min_rating,
        limit=limit,
        english=bool(english),
        tilt=tilt,
        years=[int(str(m["year"])[:4]) for m in movies if str(m.get("year") or "")[:4].isdigit()],
        stream_region=stream_region,
    )
    # A film named by id shows as a chip beside the filters, and the search
    # box holds only the words: the id is not something to read or edit.
    liked_films, words = split_films_from(mood)
    if liked_films:
        rest = {**refine["params"], "mood": words}
        refine["chips"].insert(
            0,
            {
                "key": "like",
                "label": "Like " + " and ".join(_titled(f) for f in liked_films),
                "remove_url": "/recommend?" + urlencode(rest) if words else "/",
            },
        )
    named_films = [] if shared else _named_films(mood)

    # Offered while the ranking still had a full row to give and the page has room.
    more_url = None
    if fresh and len(fresh) == wanted and len(movies) < MAX_SHARED_FILMS:
        on_screen = ",".join(str(m["imdb_id"]) for m in movies if m.get("imdb_id"))
        more_url = (
            "/recommend?"
            + urlencode({"mood": mood, **refine["params"], "after": on_screen})
            + "#more"
        )

    # "Sign in to save" on a card comes back to these films, which only a
    # list of them can do: the page is a random draw.
    signin_url = "/auth/login"
    if movies and not user:
        here = urlencode(
            {
                "mood": mood,
                "strategy": strategy_key,
                "ids": ",".join(str(m["imdb_id"]) for m in movies if m.get("imdb_id")),
            }
        )
        signin_url += "?" + urlencode({"next": "/recommend?" + here})

    # A shared set was chosen by someone else, so what a viewer does with it
    # says nothing about the ranker; it is not measured.
    result_key = (
        None
        if shared or looks_like_bot(request)
        else record_impression(
            db,
            request,
            mood,
            strategy_key,
            movies,
            source=via if via in _SOURCES else ("named" if named_films else "typed"),
        )
    )
    return templates.TemplateResponse(
        request,
        "results.html",
        {
            "mood": mood,
            "more_url": more_url,
            "hidden_count": len(hidden),
            # Everything the page's script needs, rendered as JSON and never
            # as script: the Content-Security-Policy allows no inline code.
            "page_data": {
                "movies": [
                    {
                        **{field: m.get(field) or "" for field in _DIALOG_FIELDS},
                        "match_terms": m.get("match_terms") or [],
                    }
                    for m in movies
                ],
                "logged_in": bool(user),
                "saved": saved_ids,
                "seen": sorted(marked_seen(db, user)) if user else [],
                "feedback": user_feedback,
                "mood": mood,
                "strategy": strategy_key,
                "regions": list(REGIONS),
                "watch_region": watch_region,
                "result_key": result_key,
            },
            "watch_region": watch_region,
            "providers_as_of": str(load_providers().get("fetched_at") or "")[:10],
            "signin_url": signin_url,
            "kept_count": len(kept),
            "movies": movies,
            "strategy": strategy_key,
            "strategy_label": STRATEGY_LABELS[strategy_key],
            "strategy_labels": STRATEGY_LABELS,
            "is_shared": bool(shared),
            "named_films": named_films,
            "like": ",".join(f["imdb_id"] for f in liked_films),
            "words": words,
            # Asked for by name and not in the catalogue: say so, since the
            # page below is only a match on the words.
            "unknown_title": None if shared or named_films else _unrecognised_title(mood),
            "relief": relief,
            "refine": refine,
            "user": user,
        },
    )


@app.get("/api/recommendations")
async def api_recommendations(
    mood: str = Query(default="", max_length=600),
    like: str | None = Query(
        default=None, max_length=40, description="IMDb id of a film to find films like"
    ),
    strategy: str | None = Query(default=None),
    min_year: _Year | None = Query(default=None),
    max_year: _Year | None = Query(default=None),
    min_rating: _Rating | None = Query(default=None),
    limit: int = Query(default=DEFAULT_RESULT_LIMIT, ge=1, le=20),
    english: int | None = Query(default=None),
    stream: int | None = Query(default=None, description="1: only films streaming in `region`"),
    region: str | None = Query(default=None, min_length=2, max_length=2),
    seed: int | None = Query(default=None),
    tilt: str | None = Query(default=None),
) -> dict[str, Any]:
    """The results page's films as JSON: the same parameters, the same default
    strategy and the same ranking call, without what belongs to a visitor
    (personal taste, films already shown this session)."""
    mood = query_with_films(mood, like)
    strategy_key, tilt = _strategy_and_tilt(strategy, tilt)
    try:
        movies = await _rank_films(
            mood=mood,
            strategy_key=strategy_key,
            limit=limit,
            min_year=min_year,
            max_year=max_year,
            min_rating=min_rating,
            english=bool(english),
            seed=seed,
            tilt=tilt,
            taste=UserTaste(),
            just_seen=set(),
            stream_region=(region or DEFAULT_REGION).upper() if stream else None,
        )
    except CorpusNotBuiltError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # pragma: no cover
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    for movie in movies:
        movie["match_terms"] = explain_match(mood, movie)
    return {
        "mood": mood,
        "strategy": strategy_key,
        "named_films": _named_films(mood),
        "count": len(movies),
        "results": movies,
    }


_TITLES_CACHE: dict[str, Any] = {}


@app.get("/api/titles")
async def api_titles() -> JSONResponse:
    """Every film's id, title and year, best known first: what the search
    box suggests from. Built once per corpus; a browser keeps it for an hour."""
    from .services.corpus import get_corpus_and_embeddings

    corpus, _ = get_corpus_and_embeddings()
    if _TITLES_CACHE.get("corpus") is not corpus:

        def votes(movie: dict[str, Any]) -> int:
            raw = str(movie.get("imdbVotes") or "0").replace(",", "")
            return int(raw) if raw.isdigit() else 0

        _TITLES_CACHE.update(
            corpus=corpus,
            titles=[
                [m["imdb_id"], m["title"], str(m.get("year") or "")[:4]]
                for m in sorted(corpus, key=votes, reverse=True)
                if m.get("imdb_id") and m.get("title")
            ],
        )
    return JSONResponse(
        {"titles": _TITLES_CACHE["titles"]}, headers={"Cache-Control": "public, max-age=3600"}
    )


@app.get("/api/similar/{imdb_id}")
async def api_similar(imdb_id: str, limit: int = Query(default=6, ge=1, le=20)) -> dict[str, Any]:
    """Films most like a given one ("more like this").

    Answered as a "like <title>" search: the film's franchise is left out and
    no series appears twice. No query is encoded; it is numpy over cached vectors.
    """
    movies = await run_in_threadpool(similar_movies, imdb_id=imdb_id, limit=limit)
    if not movies:
        raise HTTPException(status_code=404, detail="Unknown film, or corpus not built")
    return {"imdb_id": imdb_id, "count": len(movies), "results": movies}


@app.get("/api/providers/{imdb_id}")
async def api_providers(
    imdb_id: str,
    request: Request,
    region: str | None = Query(default=None, min_length=2, max_length=2),
) -> dict[str, Any]:
    """Where a film can be streamed, rented or bought, from the stored snapshot.

    The region is the one asked for, or a guess from the browser's language.
    Answers 404 when nothing is known, so the page simply shows no section.
    """
    from .services.providers import providers_for

    found = providers_for(imdb_id, visitor_region(request, region))
    if found is None:
        raise HTTPException(status_code=404, detail="No availability data for this film")
    return found


@app.post("/api/feedback", response_model=FeedbackOut, dependencies=[Depends(require_csrf)])
async def submit_feedback(
    payload: FeedbackIn,
    user: User | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Record a like (+1) or dislike (-1) for a movie.

    Upserts: if the user already rated this movie, the rating is updated.
    Sending the same rating again removes the feedback (toggle off).
    """
    if not user:
        raise HTTPException(status_code=401, detail="Sign in to rate movies")

    imdb_id = payload.imdb_id
    rating: int = payload.rating
    # Free text is clipped to the column widths rather than rejected: a long
    # mood is a legitimate query, and Postgres would refuse the overflow.
    title = payload.title[:512]
    mood = payload.mood[:512] if payload.mood else payload.mood
    strategy = payload.strategy[:64] if payload.strategy else payload.strategy

    existing = (
        db.query(MovieFeedback)
        .filter(MovieFeedback.user_id == user.id, MovieFeedback.imdb_id == imdb_id)
        .first()
    )

    if existing:
        if existing.rating == rating:
            # Toggle off: same button pressed again -> remove feedback
            db.delete(existing)
            db.commit()
            return {"status": "removed", "imdb_id": imdb_id, "rating": 0}
        # Switch rating
        existing.rating = rating
        existing.mood = mood
        existing.strategy = strategy
        db.commit()
        return {"status": "updated", "imdb_id": imdb_id, "rating": rating}

    fb = MovieFeedback(
        user_id=user.id,
        imdb_id=imdb_id,
        title=title,
        rating=rating,
        mood=mood,
        strategy=strategy,
    )
    db.add(fb)
    db.commit()
    return {"status": "created", "imdb_id": imdb_id, "rating": rating}


# How many recently shown films are remembered per mood, and for how many
# moods. Three pages' worth: a film sits out about three repeats of a search,
# then becomes eligible again. Small on purpose, because this lives in the
# session cookie.
RECENT_FILMS_PER_MOOD = 18
RECENT_MOODS = 3


def _mood_key(mood: str) -> str:
    import hashlib

    return hashlib.sha256(mood.strip().lower().encode()).hexdigest()[:16]


def recently_shown(request: Request, mood: str) -> set[str]:
    """Films this visitor was just shown for this same mood.

    Scoped to the mood on purpose. Searching again for the same thing should
    bring different films; searching for something else should not be denied
    its best match because it happened to appear a minute ago.
    """
    seen = request.session.get("seen")
    if not isinstance(seen, dict):
        return set()
    ids = seen.get(_mood_key(mood))
    return {str(i) for i in ids} if isinstance(ids, list) else set()


def remember_shown(request: Request, mood: str, movies: list[dict[str, Any]]) -> None:
    """Add the films just shown to the session's short per-mood memory."""
    seen = request.session.get("seen")
    if not isinstance(seen, dict):
        seen = {}
    key = _mood_key(mood)
    previous = seen.pop(key, [])
    previous = previous if isinstance(previous, list) else []
    shown = [str(m["imdb_id"]) for m in movies if m.get("imdb_id")]
    merged = [i for i in previous if i not in shown] + shown
    seen[key] = merged[-RECENT_FILMS_PER_MOOD:]
    # Dicts keep insertion order, so the oldest moods are first.
    while len(seen) > RECENT_MOODS:
        seen.pop(next(iter(seen)))
    request.session["seen"] = seen


def visitor_id_for(request: Request) -> str:
    """A random id for this browser session; not tied to an account or an IP."""
    import secrets as _secrets

    visitor_id = request.session.get("vid")
    if not visitor_id:
        visitor_id = _secrets.token_hex(16)
        request.session["vid"] = visitor_id
    return str(visitor_id)


def record_impression(
    db: Session,
    request: Request,
    mood: str,
    strategy: str,
    movies: list[dict[str, Any]],
    source: str | None = None,
) -> str | None:
    """Note which films were shown, and return the set's key for the page.

    Best-effort: this is measurement, and it must never cost a visitor their
    search results. Any failure is logged and the page renders without it.
    """
    imdb_ids = [str(m["imdb_id"]) for m in movies if m.get("imdb_id")]
    if not imdb_ids:
        return None
    key = set_result_key(mood, imdb_ids)
    try:
        visitor_id = visitor_id_for(request)
        seen = (
            db.query(Impression.id)
            .filter(Impression.visitor_id == visitor_id, Impression.result_key == key)
            .first()
        )
        if not seen:
            db.add(
                Impression(
                    visitor_id=visitor_id,
                    result_key=key,
                    mood=mood[:512],
                    strategy=strategy[:64],
                    imdb_ids=imdb_ids,
                    source=source,
                )
            )
            db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.warning("Could not record the impression", exc_info=True)
    return key


def set_result_key(mood: str, imdb_ids: list[str]) -> str:
    """Identifies one result set for one mood, order included."""
    import hashlib

    return hashlib.sha256("\x00".join([mood.strip().lower(), *imdb_ids]).encode()).hexdigest()


@app.post("/api/set-feedback", response_model=SetFeedbackOut, dependencies=[Depends(require_csrf)])
async def submit_set_feedback(
    payload: SetFeedbackIn,
    request: Request,
    user: User | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Record "good picks" (+1) or not (-1) for a whole result set.

    Open to signed-out visitors: that is most of the audience, and the point
    is to collect any signal at all. Pressing the same verdict again removes
    it; pressing the other one switches it.

    The films are taken on trust from the page. Nothing here proves they were
    really shown for that mood, so the export treats this as weak evidence and
    keeps only ids that exist in the corpus.
    """
    visitor_id = visitor_id_for(request)
    key = set_result_key(payload.mood, payload.imdb_ids)
    existing = (
        db.query(SetFeedback)
        .filter(SetFeedback.visitor_id == visitor_id, SetFeedback.result_key == key)
        .first()
    )
    if existing:
        if existing.verdict == payload.verdict:
            db.delete(existing)
            db.commit()
            return {"status": "removed", "verdict": 0}
        existing.verdict = payload.verdict
        db.commit()
        return {"status": "updated", "verdict": payload.verdict}

    db.add(
        SetFeedback(
            visitor_id=visitor_id,
            result_key=key,
            user_id=user.id if user else None,
            mood=payload.mood[:512],
            strategy=payload.strategy[:64] if payload.strategy else None,
            imdb_ids=list(payload.imdb_ids),
            verdict=payload.verdict,
        )
    )
    db.commit()
    return {"status": "created", "verdict": payload.verdict}


@app.post("/api/interaction", response_model=InteractionOut, dependencies=[Depends(require_csrf)])
async def record_interaction(
    payload: InteractionIn, request: Request, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Record that this visitor opened, clicked through to, or saved a film.

    Accepted only for a set this same visitor was actually shown, and only
    for a film in it. That keeps the table to things that happened on a real
    page, and lets the server fill in the rank itself instead of trusting it.
    """
    from sqlalchemy.exc import IntegrityError

    visitor_id = visitor_id_for(request)
    impression = (
        db.query(Impression)
        .filter(Impression.visitor_id == visitor_id, Impression.result_key == payload.result_key)
        .first()
    )
    if impression is None or payload.imdb_id not in impression.imdb_ids:
        return {"status": "ignored"}

    db.add(
        Interaction(
            visitor_id=visitor_id,
            result_key=payload.result_key,
            imdb_id=payload.imdb_id,
            kind=payload.kind,
            position=impression.imdb_ids.index(payload.imdb_id),
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # already recorded: the same action twice is one signal
        return {"status": "duplicate"}
    return {"status": "recorded"}


# Routers
app.include_router(auth_router)
app.include_router(email_verification_router)
app.include_router(google_router)
app.include_router(account_router)
app.include_router(onboarding_router)
app.include_router(password_reset_router)
app.include_router(history_router)
app.include_router(stripe_router)
app.include_router(watchlist_router)
app.include_router(seen_router)
app.include_router(public_list_router)
