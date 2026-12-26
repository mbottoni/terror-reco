"""The proper tagging pass that replaces predicted tags (scripts/tag_pass.py)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import tag_pass


def _data() -> dict[str, Any]:
    return {
        "about": "x",
        "vocabulary": {
            "tone": [{"tag": "campy", "means": "knowingly silly"}],
            "threat": [
                {"tag": "zombies", "means": "the dead"},
                {"tag": "ghosts", "means": "spirits"},
            ],
        },
        "tags": {"tt1": ["campy"], "tt2": ["campy", "ghosts"], "tt3": ["ghosts"]},
        "predicted": ["tt2", "tt3"],
    }


def test_export_writes_the_prompt_and_only_predicted_films(tmp_path: Path) -> None:
    corpus = [{"imdb_id": f"tt{i}", "title": f"Film {i}", "overview": "o"} for i in (1, 2, 3)]
    assert tag_pass.export(_data(), corpus, tmp_path, batch=1) == 2
    brief = (tmp_path / "brief.md").read_text()
    assert "- zombies: the dead" in brief and "never guess" in brief
    batches = sorted(tmp_path.glob("batch_*.json"))
    assert [json.loads(b.read_text())[0]["imdb_id"] for b in batches] == ["tt2", "tt3"]


def test_apply_replaces_tags_and_records_how_many_guesses_held() -> None:
    data = _data()
    record = tag_pass.apply(data, {"tt2": ["zombies", "campy"]})
    assert data["tags"]["tt2"] == ["zombies", "campy"]
    assert data["predicted"] == ["tt3"]
    assert (record["predicted_tags"], record["confirmed"]) == (2, 1)
    assert record["share_confirmed"] == 0.5 and record["still_predicted"] == 1


@pytest.mark.parametrize(
    "answers",
    [
        {"tt2": ["gory"]},  # not in the vocabulary
        {"tt9": ["campy"]},  # not a film in the file
        {"tt2": []},
        {"tt2": ["campy", "campy"]},
    ],
)
def test_apply_refuses_a_bad_answer_and_changes_nothing(answers: dict[str, list[str]]) -> None:
    data = _data()
    with pytest.raises(ValueError):
        tag_pass.apply(data, {"tt3": ["zombies"], **answers})
    assert data == _data()
