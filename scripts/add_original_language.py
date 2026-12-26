#!/usr/bin/env python3
"""Add TMDB's ``original_language`` to the films already in the corpus.

``language`` lists every language spoken in a film, in no reliable order, so
nothing said which language a film is *in*. The corpus builder now keeps
TMDB's ``original_language`` (``map_tmdb_to_corpus``); this script backfills it
without a rebuild. Films that already have it are skipped, so it can be rerun.

The embedded text does not change, so cached embeddings stay valid.

Usage (needs TMDB credentials in the environment):
    python scripts/add_original_language.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services.corpus import CORPUS_FILE  # noqa: E402
from app.services.tmdb_client import get_tmdb_client  # noqa: E402


async def main() -> int:
    # Read raw rather than through load_corpus(), which attaches tags.
    corpus: list[dict[str, Any]] = json.loads(CORPUS_FILE.read_text())
    client = await get_tmdb_client()
    updated = failed = 0
    try:
        for movie in corpus:
            if movie.get("original_language") or not movie.get("tmdb_id"):
                continue
            try:
                detail: dict[str, Any] = await client.get_movie(int(movie["tmdb_id"]))
            except Exception as exc:  # noqa: BLE001 - keep going; report at the end
                failed += 1
                print(f"  ! {movie.get('title')}: {exc}")
                continue
            movie["original_language"] = detail.get("original_language") or None
            updated += 1
            if updated % 100 == 0:
                print(f"  {updated}")
    finally:
        await client.aclose()

    # Written directly rather than through save_corpus(): that deletes the
    # embedding cache, and nothing that gets embedded has changed.
    CORPUS_FILE.write_text(json.dumps(corpus, indent=2, ensure_ascii=False))
    have = sum(1 for m in corpus if m.get("original_language"))
    print(f"updated {updated}, failed {failed}; {have} of {len(corpus)} have a language")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
