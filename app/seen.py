"""Films a user has seen, so they can be left out of that user's results.

A like keeps being recommended, a dislike is demoted and a save means "not
yet"; none of them says "I have watched this, show me something else".
Marking a film seen does, and carries no opinion: it never feeds the taste
vector. A film the user rated either way counts as seen as well, since nobody
rates what they have not watched.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .auth import get_current_user
from .db import get_db
from .models import MovieFeedback, SeenFilm, User
from .schemas import SeenIn, SeenOut
from .security import require_csrf

router = APIRouter()


def marked_seen(db: Session, user: User) -> set[str]:
    """Films *user* marked as seen (not the ones they rated)."""
    return {row.imdb_id for row in db.query(SeenFilm.imdb_id).filter(SeenFilm.user_id == user.id)}


def seen_ids(db: Session, user: User) -> set[str]:
    """Every film *user* has seen: marked so, liked or disliked."""
    rated = db.query(MovieFeedback.imdb_id).filter(
        MovieFeedback.user_id == user.id, MovieFeedback.rating != 0
    )
    return marked_seen(db, user) | {row.imdb_id for row in rated}


@router.post("/api/seen", response_model=SeenOut, dependencies=[Depends(require_csrf)])
async def toggle_seen(
    payload: SeenIn,
    user: User | None = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Mark a film as seen, or take the mark back if it is there."""
    if not user:
        raise HTTPException(status_code=401, detail="Sign in to mark films as seen")
    existing = (
        db.query(SeenFilm)
        .filter(SeenFilm.user_id == user.id, SeenFilm.imdb_id == payload.imdb_id)
        .first()
    )
    if existing:
        db.delete(existing)
    else:
        db.add(SeenFilm(user_id=user.id, imdb_id=payload.imdb_id))
    db.commit()
    return {"imdb_id": payload.imdb_id, "seen": existing is None}
