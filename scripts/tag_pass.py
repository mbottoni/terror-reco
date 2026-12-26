"""Replace predicted tags with a proper pass.

A film added by ``grow_corpus.py`` carries tags guessed from its neighbours
(``tag_predictor.py``) and is listed under ``predicted`` in
``data/film_tags.json``. This script is the repeatable step that replaces the
guesses with tags written by an AI model that knows the films:

    python scripts/tag_pass.py export          # brief + batches in data/tag_pass/
    ... an AI model answers each batch, following the brief ...
    python scripts/tag_pass.py apply data/tag_pass/answers_*.json

``export`` calls no model and costs nothing: the brief (``BRIEF`` below, with
the vocabulary appended) is the prompt, and the batches are what it is asked
about. ``apply`` checks every answer against the vocabulary, writes the tags,
takes the films out of ``predicted`` and records in ``data/corpus_growth.json``
how many of the predicted tags the pass confirmed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.grow_corpus import GROWTH_FILE, load_growth  # noqa: E402
from scripts.tag_predictor import write_tag_file  # noqa: E402

OUT_DIR = ROOT / "data" / "tag_pass"
MAX_TAGS = 10
FIELDS = ("imdb_id", "title", "year", "director", "country", "genre", "keywords", "overview")

BRIEF = """\
# Tagging brief

You are tagging horror films for a recommender. For each film in the batch,
choose the tags from the vocabulary below that plainly describe it.

- Use your own knowledge of the film first. The overview and keywords are
  there to identify it and to help when you do not know it.
- 5 to 10 tags a film, most important first. Fewer when you do not know the
  film: tag only what the overview and keywords support, never guess.
- Only tags from the vocabulary, spelled exactly. Read each tag's meaning;
  the name alone can mislead.
- Cover what applies across the facets (subgenre, tone, threat, setting,
  theme, style, audience); do not force a facet that does not fit.
- Say how gory it is when you know ("very gory", "little to no gore"):
  searches such as "no gore" depend on it.

Answer with one JSON object, film id to list of tags, and nothing else:

    {"tt0000001": ["slasher", "suspenseful"], "tt0000002": [...]}
"""


def vocabulary_text(data: dict[str, Any]) -> str:
    lines = ["# Vocabulary", ""]
    for facet, entries in data["vocabulary"].items():
        lines.append(f"## {facet}")
        lines += [f"- {e['tag']}: {e['means']}" for e in entries]
        lines.append("")
    return "\n".join(lines)


def export(data: dict[str, Any], corpus: list[dict[str, Any]], out: Path, batch: int) -> int:
    predicted = set(data.get("predicted", []))
    films = [{k: m.get(k) for k in FIELDS} for m in corpus if str(m["imdb_id"]) in predicted]
    out.mkdir(parents=True, exist_ok=True)
    (out / "brief.md").write_text(BRIEF + "\n" + vocabulary_text(data))
    for n, start in enumerate(range(0, len(films), batch), 1):
        (out / f"batch_{n:02d}.json").write_text(
            json.dumps(films[start : start + batch], indent=1, ensure_ascii=False) + "\n"
        )
    return len(films)


def apply(data: dict[str, Any], answers: dict[str, list[str]]) -> dict[str, Any]:
    """Write *answers* into *data*. Returns the record of the pass; raises
    ``ValueError`` listing every bad answer, having changed nothing."""
    allowed = {e["tag"] for facet in data["vocabulary"].values() for e in facet}
    problems = []
    for imdb_id, tags in answers.items():
        if imdb_id not in data["tags"]:
            problems.append(f"{imdb_id}: not in the tag file")
        elif not 1 <= len(tags) <= MAX_TAGS or len(tags) != len(set(tags)):
            problems.append(f"{imdb_id}: needs 1 to {MAX_TAGS} distinct tags, has {len(tags)}")
        elif set(tags) - allowed:
            problems.append(f"{imdb_id}: not in the vocabulary: {sorted(set(tags) - allowed)}")
    if problems:
        raise ValueError("\n".join(problems))
    predicted = set(data.get("predicted", []))
    replaced = [i for i in answers if i in predicted]
    guessed = sum(len(data["tags"][i]) for i in replaced)
    confirmed = sum(len(set(data["tags"][i]) & set(answers[i])) for i in replaced)
    data["tags"].update(answers)
    data["predicted"] = sorted(predicted - set(answers))
    return {
        "on": date.today().isoformat(),
        "films": len(answers),
        "predicted_replaced": len(replaced),
        "predicted_tags": guessed,
        "confirmed": confirmed,
        "share_confirmed": round(confirmed / guessed, 3) if guessed else None,
        "still_predicted": len(data["predicted"]),
    }


def main() -> int:
    from app.services.corpus import TAGS_FILE, load_corpus

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_export = sub.add_parser("export")
    p_export.add_argument("--batch", type=int, default=80)
    p_export.add_argument("--out", type=Path, default=OUT_DIR)
    p_apply = sub.add_parser("apply")
    p_apply.add_argument("answers", type=Path, nargs="+")
    args = parser.parse_args()

    data = json.loads(TAGS_FILE.read_text())
    if args.command == "export":
        count = export(data, load_corpus(), args.out, args.batch)
        print(f"{count} films with predicted tags written to {args.out}; the prompt is brief.md")
        return 0

    answers: dict[str, list[str]] = {}
    for path in args.answers:
        answers.update(json.loads(path.read_text()))
    try:
        record = apply(data, answers)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    write_tag_file(TAGS_FILE, data)
    growth = load_growth()
    growth.setdefault("tag_passes", []).append(record)
    GROWTH_FILE.write_text(json.dumps(growth, indent=1, ensure_ascii=False) + "\n")
    print(record)
    return 0


if __name__ == "__main__":
    sys.exit(main())
