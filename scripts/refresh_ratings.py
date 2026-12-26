#!/usr/bin/env python3
"""Refresh the IMDb rating and vote count of recent corpus films.

A film's rating is fetched from OMDb once, when the film is added. For a film
released this year both the rating and the votes are still moving, and they
feed the popularity signal and the minimum-rating filter. This re-reads them
for films of the last ``RECENT_YEARS`` calendar years.

Only the rating fields change. The plot is left alone on purpose: it is part
of the embedded text, and replacing it would invalidate the embeddings and
turn the eval gate red.

OMDb's free key allows 1,000 requests a day and the growth job spends up to
200 of them, so a run asks about at most ``--omdb-budget`` films (newest
first) and stops cleanly if OMDb says the quota is gone.

Usage (needs OMDB_API_KEY in the environment):
    python scripts/refresh_ratings.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.corpus import CORPUS_FILE, apply_omdb_enrichment  # noqa: E402

RECENT_YEARS = 3
DEFAULT_OMDB_BUDGET = 300
RATING_FIELDS = ("vote_average", "rating_source", "imdbVotes", "Metascore", "awards")


def recent(corpus: list[dict[str, Any]], this_year: int) -> list[dict[str, Any]]:
    """Films of the last ``RECENT_YEARS`` calendar years, newest first."""
    first = this_year - RECENT_YEARS + 1
    films = [m for m in corpus if str(m.get("year") or "").isdigit() and int(m["year"]) >= first]
    return sorted(films, key=lambda m: str(m.get("release_date") or m["year"]), reverse=True)


def apply_ratings(record: dict[str, Any], omdb: dict[str, Any]) -> bool:
    """Copy OMDb's rating fields onto *record*; say whether anything changed."""
    fresh = apply_omdb_enrichment(dict(record), omdb)
    changed = any(record.get(f) != fresh.get(f) for f in RATING_FIELDS)
    record.update({f: fresh.get(f) for f in RATING_FIELDS})
    return changed


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--omdb-budget", type=int, default=DEFAULT_OMDB_BUDGET)
    args = parser.parse_args()

    from app.services.omdb_client import get_omdb_client
    from app.settings import get_settings

    if not get_settings().OMDB_API_KEY:
        print("OMDB_API_KEY is not set. Nothing refreshed.")
        return 1

    # Read raw rather than through load_corpus(), which attaches tags.
    corpus: list[dict[str, Any]] = json.loads(CORPUS_FILE.read_text())
    films = recent(corpus, date.today().year)[: args.omdb_budget]
    omdb = await get_omdb_client()
    asked = changed = failed = 0
    stopped = ""
    try:
        for movie in films:
            try:
                asked += 1
                data = await omdb.get_by_id(movie["imdb_id"])
            except Exception as exc:  # noqa: BLE001 - keep going; report at the end
                failed += 1
                print(f"  ! {movie.get('title')}: {exc}")
                continue
            if str(data.get("Response")) == "False":
                if "limit" in str(data.get("Error", "")).lower():
                    stopped = f"; stopped early, OMDb says: {data.get('Error')}"
                    break
                failed += 1
                continue
            changed += apply_ratings(movie, data)
    finally:
        await omdb.aclose()

    # Written directly rather than through save_corpus(): that deletes the
    # embedding cache, and nothing that gets embedded has changed.
    if changed:
        CORPUS_FILE.write_text(json.dumps(corpus, indent=2, ensure_ascii=False))
    print(f"refreshed {changed} of {asked} recent films asked about, failed {failed}{stopped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
